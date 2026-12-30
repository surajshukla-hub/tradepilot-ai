from __future__ import annotations

import uuid
from datetime import time, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..core.errors import Conflict, PolicyBlocked, ValidationFailed
from ..core.security import canonical_hash
from ..db.base import utcnow
from ..models import Campaign, CampaignItem, ContactChannel, ContactPolicy, Draft, MessageEvent, Project, SendingIdentity
from . import drafting, jobs, policy
from .common import audit, get_scoped, optional_scoped, set_state, transition
from .schedules import zone

STATES = {
    "draft": {"review-required", "cancelled"}, "review-required": {"draft", "authorized", "cancelled"}, "authorized": {"scheduled", "draft", "cancelled"},
    "scheduled": {"running", "paused", "cancelled", "completed", "partial", "blocked", "failed"},
    "running": {"paused", "cancelled", "completed", "partial", "blocked", "failed"},
    "paused": {"scheduled", "cancelled"}, "completed": set(), "partial": set(), "blocked": {"draft", "cancelled"}, "failed": {"cancelled"}, "cancelled": set(),
}
FINAL = {"accepted", "uncertain", "blocked", "cancelled", "failed", "bounced", "replied", "suppressed"}


def create(db: Session, org_id, actor_id, data: dict) -> Campaign:
    identity = get_scoped(db, SendingIdentity, data["identity_id"], org_id)
    pol = get_scoped(db, ContactPolicy, data["policy_id"], org_id)
    optional_scoped(db, Project, data.get("project_id"), org_id)
    zone(data.get("timezone") or "Europe/Budapest")
    try:
        if time.fromisoformat(data["window_start"]) >= time.fromisoformat(data["window_end"]):
            raise ValueError
    except ValueError as exc:
        raise ValidationFailed("The sending window must start before it ends", fields={"window_start": "Invalid"}) from exc
    if not data.get("weekdays"):
        raise ValidationFailed("Choose at least one weekday")
    if data["purpose"] not in pol.purposes:
        raise ValidationFailed("The contact policy does not cover this purpose", "policy_purpose")
    c = Campaign(organization_id=org_id, created_by=actor_id, **{**data, "identity_id": identity.id, "policy_id": pol.id})
    db.add(c)
    db.flush()
    audit(db, org_id, actor_id, "campaign.create", c)
    return c


def add_draft(db: Session, c: Campaign, d: Draft, actor_id, parent_item_id=None) -> CampaignItem:
    if c.state != "draft":
        raise Conflict("Recipients can only be added while the campaign is a draft", "invalid_transition")
    if d.purpose != c.purpose or d.identity_id != c.identity_id:
        raise ValidationFailed("The draft's purpose or sender differs from the campaign's", "campaign_mismatch")
    if not d.channel_id:
        raise ValidationFailed("The draft has no recipient", "no_recipient")
    if d.state == "sent":
        raise Conflict("This draft was already sent", "already_sent")
    channel = db.get(ContactChannel, d.channel_id)
    parent = optional_scoped(db, CampaignItem, parent_item_id, c.organization_id)
    if parent and parent.address_hash != channel.address_hash:
        raise ValidationFailed("A follow-up must go to the same recipient")
    if db.scalar(select(CampaignItem.id).where(CampaignItem.campaign_id == c.id, CampaignItem.address_hash == channel.address_hash)):
        raise Conflict("This recipient is already in the campaign", "duplicate_recipient")
    if db.scalar(select(CampaignItem.id).where(CampaignItem.draft_id == d.id, CampaignItem.state.not_in(("cancelled", "blocked", "failed")))):
        raise Conflict("This draft is already used by another campaign", "draft_in_use")
    item_id = uuid.uuid4()
    domain = db.get(SendingIdentity, c.identity_id).from_address.rpartition("@")[2]
    h = canonical_hash(drafting.payload(db, d))
    item = CampaignItem(id=item_id, organization_id=c.organization_id, campaign_id=c.id, draft_id=d.id, company_id=d.company_id, channel_id=channel.id, address_hash=channel.address_hash,
                        revision=d.current_revision, payload_hash=h, sequence=parent.sequence + 1 if parent else 1, parent_item_id=parent.id if parent else None,
                        message_id=f"<tp-{item_id.hex}@{domain}>", idempotency_key=canonical_hash({"campaign": str(c.id), "address": channel.address_hash, "payload": h}))
    db.add(item)
    db.flush()
    return item


def remove_item(db: Session, item: CampaignItem, actor_id) -> None:
    if db.get(Campaign, item.campaign_id).state != "draft":
        raise Conflict("Recipients can only be removed while the campaign is a draft", "invalid_transition")
    audit(db, item.organization_id, actor_id, "campaign.item_removed", item)
    db.delete(item)


def items(db: Session, c: Campaign) -> list[CampaignItem]:
    return list(db.scalars(select(CampaignItem).where(CampaignItem.campaign_id == c.id).order_by(CampaignItem.created_at)))


def preview(db: Session, c: Campaign) -> list[dict]:
    """Per-recipient result of every gate, without changing anything."""
    stage = "plan" if c.state in ("draft", "review-required") else "schedule"
    out = []
    for item in items(db, c):
        if item.state in FINAL - {"blocked"}:
            out.append({"item": item, "sendable": False, "checks": []})
            continue
        checks = policy.evaluate(db, item, stage)
        out.append({"item": item, "sendable": not policy.blocking(checks), "checks": checks})
    return out


def submit(db: Session, c: Campaign, actor_id) -> Campaign:
    if not items(db, c):
        raise ValidationFailed("Add at least one draft first")
    transition(c, "review-required", STATES)
    audit(db, c.organization_id, actor_id, "campaign.submit", c)
    return c


def refresh_hashes(db: Session, c: Campaign) -> None:
    """Back in draft, items follow their drafts' current text; a new authorization is needed afterwards."""
    for item in items(db, c):
        d = db.get(Draft, item.draft_id)
        item.payload_hash, item.revision = canonical_hash(drafting.payload(db, d)), d.current_revision
        item.idempotency_key = canonical_hash({"campaign": str(c.id), "address": item.address_hash, "payload": item.payload_hash})
        if item.state in ("authorized", "blocked"):
            item.state, item.block_code, item.block_reason = "planned", None, None


def reopen(db: Session, c: Campaign, actor_id) -> Campaign:
    transition(c, "draft", STATES)
    c.authorization_snapshot, c.authorized_by, c.authorized_at = {}, None, None
    refresh_hashes(db, c)
    audit(db, c.organization_id, actor_id, "campaign.reopen", c)
    return c


def authorize(db: Session, c: Campaign, actor_id, item_ids: list[str]) -> dict:
    """The reviewer names every recipient they inspected. Anything not named, or blocked, is not authorized."""
    db.refresh(c, with_for_update=True)
    if c.state != "review-required":
        raise Conflict("Submit the campaign for review first", "invalid_transition")
    chosen, approved, blocked = {str(i) for i in item_ids}, [], 0
    for row in preview(db, c):
        item = row["item"]
        if str(item.id) not in chosen:
            item.state, item.block_code, item.block_reason = "blocked", "not_selected", "Not selected by the reviewer"
            blocked += 1
        elif row["sendable"]:
            item.state, item.block_code, item.block_reason = "authorized", None, None
            approved.append(item)
        else:
            first = policy.blocking(row["checks"])[0]
            item.state, item.block_code, item.block_reason = "blocked", first.code, first.message
            blocked += 1
    if not approved:
        db.rollback()
        raise PolicyBlocked("None of the selected messages can be sent. See the reason next to each recipient.", "nothing_sendable")
    pol = db.get(ContactPolicy, c.policy_id)
    c.state, c.authorized_by, c.authorized_at = "authorized", actor_id, utcnow()
    c.authorization_snapshot = {"policy_id": str(pol.id), "policy_version": pol.version, "identity_id": str(c.identity_id),
                                "items": [{"item_id": str(i.id), "payload_hash": i.payload_hash} for i in approved]}
    audit(db, c.organization_id, actor_id, "campaign.authorize", c, detail={"authorized": len(approved), "blocked": blocked})
    return {"authorized": len(approved), "blocked": blocked}


def schedule(db: Session, c: Campaign, actor_id) -> Campaign:
    db.refresh(c, with_for_update=True)
    mode = policy.sending_mode(db)
    if mode["mode"] == "disabled":
        raise PolicyBlocked(mode["detail"], "sending_disabled")
    if mode["stopped"]:
        raise PolicyBlocked("The emergency stop is active", "global_stop")
    resume = c.state == "paused"
    transition(c, "scheduled", STATES)
    at, n = policy.in_window(c, utcnow()) or utcnow(), 0
    for item in items(db, c):
        if item.state not in ("authorized", "queued"):
            continue
        bad = policy.blocking(policy.evaluate(db, item, "schedule"))
        if bad:
            item.state, item.block_code, item.block_reason = "blocked", bad[0].code, bad[0].message
            continue
        item.state, item.scheduled_at = "queued", at
        _enqueue(db, item, at, actor_id)
        event(db, item, "queued")
        at, n = at + timedelta(seconds=c.interval_seconds), n + 1
    if n == 0:
        db.rollback()
        raise PolicyBlocked("No message in this campaign can be sent now", "nothing_sendable")
    audit(db, c.organization_id, actor_id, "campaign.resume" if resume else "campaign.schedule", c, detail={"queued": n})
    return c


def _enqueue(db: Session, item: CampaignItem, at, actor_id) -> None:
    n = db.scalar(select(func.count()).select_from(MessageEvent).where(MessageEvent.item_id == item.id, MessageEvent.type.in_(("queued", "deferred"))))
    jobs.enqueue(db, item.organization_id, "outreach.dispatch", {"item_id": str(item.id)}, key=f"dispatch:{item.id}:{n}", run_at=at, requested_by=actor_id, max_attempts=4, priority=50)


def event(db: Session, item: CampaignItem, kind: str, detail: dict | None = None, dedupe: str | None = None) -> bool:
    if dedupe and db.scalar(select(MessageEvent.id).where(MessageEvent.dedupe_key == dedupe)):
        return False
    db.add(MessageEvent(organization_id=item.organization_id, item_id=item.id, type=kind, detail=detail or {}, dedupe_key=dedupe))
    db.flush()
    return True


def pause(db: Session, c: Campaign, actor_id) -> Campaign:
    db.refresh(c, with_for_update=True)
    transition(c, "paused", STATES)
    audit(db, c.organization_id, actor_id, "campaign.pause", c, detail=_in_flight(db, c))
    return c


def cancel(db: Session, c: Campaign, actor_id, reason: str | None) -> Campaign:
    db.refresh(c, with_for_update=True)
    transition(c, "cancelled", STATES)
    for item in db.scalars(select(CampaignItem).where(CampaignItem.campaign_id == c.id, CampaignItem.state.in_(("planned", "authorized", "queued", "blocked"))).with_for_update()):
        item.state, item.block_code, item.block_reason = "cancelled", "campaign_cancelled", "The campaign was cancelled"
    audit(db, c.organization_id, actor_id, "campaign.cancel", c, detail=_in_flight(db, c), reason=reason)
    return c


def _in_flight(db: Session, c: Campaign) -> dict:
    """What a stop can no longer recall."""
    rows = dict(db.execute(select(CampaignItem.state, func.count()).where(CampaignItem.campaign_id == c.id).group_by(CampaignItem.state)).all())
    return {"already_accepted": sum(rows.get(s, 0) for s in ("accepted", "replied", "bounced")), "in_flight": rows.get("dispatching", 0), "uncertain": rows.get("uncertain", 0)}


def global_stop(db: Session, org_id, actor_id, active: bool, reason: str | None) -> dict:
    if len((reason or "").strip()) < 3:
        raise ValidationFailed("Give a reason", fields={"reason": "Required"})
    set_state(db, "global_stop", {"active": active, "reason": reason if active else None, "at": utcnow().isoformat()})
    in_flight = db.scalar(select(func.count()).select_from(CampaignItem).where(CampaignItem.state == "dispatching"))
    audit(db, org_id, actor_id, "sending.stop" if active else "sending.release", detail={"in_flight": in_flight}, reason=reason)
    return {"active": active, "in_flight": in_flight}


def settle_campaign(db: Session, campaign_id) -> None:
    """Close the campaign once no message is open."""
    c = db.get(Campaign, campaign_id, with_for_update=True, populate_existing=True)
    if c.state not in ("scheduled", "running"):
        return
    states = [i.state for i in items(db, c)]
    if any(s not in FINAL for s in states):
        return
    good = sum(s in ("accepted", "replied", "bounced") for s in states)
    c.state = "completed" if good == len(states) else "partial" if good or "uncertain" in states else "blocked"
    audit(db, c.organization_id, None, f"campaign.{c.state}", c)
