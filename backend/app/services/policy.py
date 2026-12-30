"""The send gate. Every condition is evaluated on the server from live data, at planning, at scheduling and again
immediately before dispatch. Missing information blocks. This records human decisions; it is not legal advice."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..core.config import get_settings, resolve_secret
from ..core.errors import ValidationFailed
from ..core.permissions import CAMPAIGN, permissions_for
from ..db.base import utcnow
from ..models import (
    Campaign,
    CampaignItem,
    Company,
    ContactAuthorization,
    ContactChannel,
    ContactPolicy,
    Draft,
    InboundMessage,
    Mailbox,
    Membership,
    Organization,
    ProjectCompany,
    SendingIdentity,
    User,
)
from . import drafting, suppression
from .common import audit, get_scoped, get_state
from .schedules import zone

BASES = {"consent": "Documented consent", "existing-relationship": "Documented existing business relationship",
         "inbound-inquiry": "They contacted us first", "reviewed-legal-basis": "Other legal basis confirmed in a documented review"}
SENT_STATES = ("dispatching", "accepted", "uncertain", "replied", "bounced")


@dataclass
class Check:
    gate: str
    ok: bool
    code: str
    message: str
    retry_at: datetime | None = None  # a timing or cap limit: wait, do not block

    def as_dict(self) -> dict:
        return {"gate": self.gate, "ok": self.ok, "code": self.code, "message": self.message, "retry_at": self.retry_at.isoformat() if self.retry_at else None}


def sending_mode(db: Session) -> dict:
    s, live = get_settings(), get_state(db, "live_sending")
    stop = get_state(db, "global_stop")
    if s.is_demo:
        mode, detail = "simulated", "Demo mode: messages are written to a local table and never leave this computer"
    elif s.app_mode == "research":
        mode, detail = "disabled", "Research mode: sending is switched off on the server"
    elif not s.live_sending_enabled:
        mode, detail = "disabled", "TP_LIVE_SENDING_ENABLED is not set on the server"
    elif not live.get("enabled"):
        mode, detail = "disabled", "Live sending has not been switched on by an administrator"
    else:
        mode, detail = "live", "LIVE: approved messages are delivered to real recipients"
    return {"mode": mode, "detail": detail, "stopped": bool(stop.get("active")), "stop_reason": stop.get("reason"), "app_mode": s.app_mode}


def current_authorization(db: Session, channel_id, purpose: str, identity_id) -> ContactAuthorization | None:
    """The most recent decision counts, so a later denial or revocation always wins."""
    return db.scalar(select(ContactAuthorization).where(ContactAuthorization.channel_id == channel_id, ContactAuthorization.purpose == purpose,
                                                        ContactAuthorization.identity_id == identity_id).order_by(ContactAuthorization.decided_at.desc()).limit(1))


def policy_problem(policy: ContactPolicy | None, *, purpose: str, country: str | None, holder_type: str) -> tuple[str, str] | None:
    today = date.today()
    if policy is None or policy.state != "active":
        return "policy_inactive", "No active contact policy covers this message"
    if policy.effective_from and policy.effective_from > today:
        return "policy_not_effective", "The contact policy is not in effect yet"
    if not policy.review_due or policy.review_due < today:
        return "policy_expired", "The contact policy is past its review date"
    if purpose not in policy.purposes:
        return "policy_purpose", "The contact policy does not cover this purpose"
    if holder_type == "uncertain":
        return "recipient_uncertain", "It is not known whether this address belongs to an organization or a person"
    if holder_type not in policy.recipient_types:
        return "policy_recipient_type", f"The contact policy does not cover {holder_type} addresses"
    if not country:
        return "jurisdiction_unknown", "The recipient's country is unknown"
    if country not in policy.jurisdictions:
        return "policy_jurisdiction", f"The contact policy does not cover {country}"
    if get_settings().is_demo != policy.synthetic:
        return "policy_synthetic", "A demonstration policy cannot authorize real messages, and the reverse"
    return None


def decide_eligibility(db: Session, org_id, actor_id, *, channel_id, policy_id, identity_id, purpose: str, approve: bool, basis: str, evidence: str,
                       valid_until: date | None, reason: str | None = None) -> ContactAuthorization:
    channel = get_scoped(db, ContactChannel, channel_id, org_id)
    policy = get_scoped(db, ContactPolicy, policy_id, org_id)
    identity = get_scoped(db, SendingIdentity, identity_id, org_id)
    company = db.get(Company, channel.company_id)
    if approve:
        if channel.kind != "email" or channel.status != "active":
            raise ValidationFailed("This channel cannot receive email")
        if basis not in BASES:
            raise ValidationFailed("Choose the documented basis for this contact", fields={"basis": "Required"})
        if len((evidence or "").strip()) < 15:
            raise ValidationFailed("Describe the evidence for this decision: what it is, its date and where it is kept", fields={"evidence": "Too short"})
        if valid_until is None or not date.today() <= valid_until <= date.today() + timedelta(days=730):
            raise ValidationFailed("Set an expiry date within the next two years", fields={"valid_until": "Invalid"})
        problem = policy_problem(policy, purpose=purpose, country=company.country, holder_type=channel.holder_type)
        if problem:
            raise ValidationFailed(problem[1], problem[0])
        if suppression.find(db, org_id, address=channel.address, company=company):
            raise ValidationFailed("This recipient is suppressed", "suppressed")
    elif len((reason or "").strip()) < 3:
        raise ValidationFailed("Give a reason", fields={"reason": "Required"})
    a = ContactAuthorization(organization_id=org_id, channel_id=channel.id, policy_id=policy.id, policy_version=policy.version, identity_id=identity.id, purpose=purpose,
                             state="approved" if approve else "denied", basis=basis or "none", basis_evidence=evidence or "", valid_until=valid_until, decided_by=actor_id,
                             decided_at=utcnow(), reason=reason)
    db.add(a)
    db.flush()
    audit(db, org_id, actor_id, f"eligibility.{a.state}", a, detail={"channel": channel.id, "purpose": purpose, "basis": basis}, reason=reason)
    return a


def eligibility(db: Session, org_id, channel: ContactChannel, purpose: str, identity_id) -> dict:
    """Status shown on company and draft pages."""
    company = db.get(Company, channel.company_id)
    if channel.status == "erased":
        return {"state": "suppressed", "reason": "Erased after a privacy request"}
    hit = suppression.find(db, org_id, address=channel.address if channel.kind == "email" else None, company=company)
    if hit:
        return {"state": "suppressed" if hit.state == "active" else "review-required", "reason": f"Suppressed ({hit.source})"}
    if channel.kind != "email" or channel.status != "active":
        return {"state": "research-only", "reason": "Not an active email channel"}
    a = current_authorization(db, channel.id, purpose, identity_id) if identity_id else None
    if a is None:
        return {"state": "research-only", "reason": "No one has reviewed whether this address may be contacted for this purpose"}
    if a.state != "approved":
        return {"state": "denied", "reason": a.reason or "Denied"}
    if a.valid_until and a.valid_until < date.today():
        return {"state": "expired", "reason": f"The approval expired on {a.valid_until}"}
    problem = policy_problem(db.get(ContactPolicy, a.policy_id), purpose=purpose, country=company.country, holder_type=channel.holder_type)
    if problem:
        return {"state": "review-required", "reason": problem[1]}
    return {"state": "approved", "reason": f"{BASES[a.basis]}, valid until {a.valid_until}", "authorization_id": str(a.id)}


def in_window(c: Campaign, now: datetime) -> datetime | None:
    """None when sending is allowed now, otherwise the next allowed moment."""
    tz = zone(c.timezone)
    start, end = time.fromisoformat(c.window_start), time.fromisoformat(c.window_end)
    if c.start_at and now < c.start_at:
        now = c.start_at
        moved = True
    else:
        moved = False
    local = now.astimezone(tz)
    for _ in range(9):
        if local.weekday() in c.weekdays and local.time() < end:
            if local.time() < start:
                local, moved = local.replace(hour=start.hour, minute=start.minute, second=0, microsecond=0), True
            return local.astimezone(UTC) if moved else None
        local, moved = (local + timedelta(days=1)).replace(hour=start.hour, minute=start.minute, second=0, microsecond=0), True
    return None


def sent_today(db: Session, *, campaign_id=None, mailbox_id=None, tz: str = "UTC") -> int:
    midnight = utcnow().astimezone(zone(tz)).replace(hour=0, minute=0, second=0, microsecond=0)
    stmt = select(func.count()).select_from(CampaignItem).where(CampaignItem.state.in_(SENT_STATES), CampaignItem.updated_at >= midnight,
                                                                func.coalesce(CampaignItem.accepted_at, CampaignItem.updated_at) >= midnight)
    if campaign_id:
        stmt = stmt.where(CampaignItem.campaign_id == campaign_id)
    if mailbox_id:
        stmt = stmt.join(Campaign, Campaign.id == CampaignItem.campaign_id).join(SendingIdentity, SendingIdentity.id == Campaign.identity_id).where(SendingIdentity.mailbox_id == mailbox_id)
    return db.scalar(stmt) or 0


def evaluate(db: Session, item: CampaignItem, stage: str) -> list[Check]:
    """stage: plan (before authorization), schedule, dispatch."""
    out: list[Check] = []

    def add(gate, ok, code, message, retry_at=None):
        out.append(Check(gate, bool(ok), "ok" if ok else code, "Passed" if ok else message, retry_at))

    c = db.get(Campaign, item.campaign_id, populate_existing=True)
    d = db.get(Draft, item.draft_id, populate_existing=True)
    org = db.get(Organization, item.organization_id, populate_existing=True)
    identity = db.get(SendingIdentity, c.identity_id, populate_existing=True)
    mailbox = db.get(Mailbox, identity.mailbox_id, populate_existing=True) if identity.mailbox_id else None
    channel = db.get(ContactChannel, item.channel_id, populate_existing=True)
    company = db.get(Company, item.company_id, populate_existing=True)
    policy = db.get(ContactPolicy, c.policy_id, populate_existing=True)
    demo, mode = get_settings().is_demo, sending_mode(db)

    # 1. Sender and mode
    add("sender", org.status == "active", "organization_inactive", "The organization is disabled")
    add("sender", identity.status == "verified", "identity_unverified", "The sending identity is not verified")
    add("sender", mailbox is not None and mailbox.enabled, "mailbox_disabled", "The sending identity has no enabled mailbox")
    if mailbox is not None:
        add("sender", (mailbox.adapter == "fake") == demo, "adapter_mode", "This mailbox type does not belong to the current operating mode")
        if mailbox.adapter != "fake" and stage != "plan":
            add("sender", bool(resolve_secret(mailbox.secret_ref)), "mailbox_secret", "The mailbox secret is not set on the server")
            add("sender", mailbox.status != "auth_failed", "mailbox_auth", "The mail server refused the last sign-in")
    if stage != "plan":
        add("sender", mode["mode"] != "disabled", "sending_disabled", mode["detail"])
        member = db.scalar(select(Membership).join(User, User.id == Membership.user_id).where(Membership.organization_id == org.id, Membership.user_id == c.authorized_by, User.status == "active"))
        add("sender", member is not None and CAMPAIGN in permissions_for(member.roles, member.extra_permissions), "authorizer_revoked", "The person who authorized the campaign no longer has that permission")

    # 2. Campaign and policy
    allowed = {"plan": ("draft", "review-required", "authorized"), "schedule": ("authorized", "scheduled", "running", "paused"), "dispatch": ("scheduled", "running")}[stage]
    add("campaign", c.state in allowed, "campaign_state", f"The campaign is {c.state}")
    if stage != "plan":
        snap = {x["item_id"]: x["payload_hash"] for x in c.authorization_snapshot.get("items", [])}
        add("campaign", snap.get(str(item.id)) == item.payload_hash, "not_in_authorization", "This message was not part of the authorized campaign")
        add("campaign", c.authorization_snapshot.get("policy_version") == policy.version, "policy_changed", "The contact policy changed after the campaign was authorized")
    add("campaign", d.purpose == c.purpose, "purpose_mismatch", "The draft's purpose differs from the campaign's")
    problem = policy_problem(policy, purpose=c.purpose, country=company.country, holder_type=channel.holder_type)
    add("policy", problem is None, *(problem or ("", "")))

    # 3. Recipient eligibility for this sender and purpose
    a = current_authorization(db, channel.id, c.purpose, identity.id)
    if a is None:
        add("eligibility", False, "not_authorized", "No one has approved contacting this address for this purpose")
    else:
        ok = a.state == "approved" and (a.valid_until or date.min) >= date.today() and a.policy_id == policy.id and a.policy_version == policy.version
        why = "Contact was denied or revoked" if a.state != "approved" else "The approval expired" if (a.valid_until or date.min) < date.today() else "The approval refers to a different policy version"
        add("eligibility", ok, "authorization_invalid", why)
    add("eligibility", channel.kind == "email" and channel.status == "active", "channel_invalid", "The address is no longer active")

    # 4. Suppression, replies, duplicates, exclusions
    hit = suppression.find(db, org.id, address=channel.address, h=item.address_hash, company=company)
    add("suppression", hit is None, "suppressed", f"The recipient is suppressed ({hit.source})" if hit else "")
    dup = db.scalar(select(func.count()).select_from(CampaignItem).where(CampaignItem.organization_id == org.id, CampaignItem.address_hash == item.address_hash,
                                                                         CampaignItem.id != item.id, CampaignItem.state.in_(SENT_STATES)))
    if item.parent_item_id is None and c.purpose != "reply":
        add("duplicates", not dup, "duplicate_contact", "This address already received or may have received a message")
    elif item.parent_item_id is not None:
        parent = db.get(CampaignItem, item.parent_item_id, populate_existing=True)
        add("duplicates", item.sequence - 1 <= policy.max_followups, "followup_not_allowed", "The contact policy does not allow a further message")
        add("duplicates", parent.state == "accepted", "followup_blocked", f"The first message is '{parent.state}', so no follow-up may be sent")
    if c.purpose != "reply":
        replied = db.scalar(select(InboundMessage.id).where(InboundMessage.organization_id == org.id, InboundMessage.from_hash == item.address_hash).limit(1))
        add("duplicates", replied is None, "reply_received", "They have already written back. Answer from the inbox instead.")
    if c.project_id:
        link = db.scalar(select(ProjectCompany.state).where(ProjectCompany.project_id == c.project_id, ProjectCompany.company_id == company.id))
        add("exclusions", link not in ("excluded", "rejected"), "project_excluded", "The company is excluded from this project")

    # 5. Exact approved content
    approval, why = drafting.approval_status(db, d)
    add("content", approval is not None, "approval_invalid", why or "")
    add("content", approval is not None and approval.payload_hash == item.payload_hash, "payload_changed", "The approved text differs from the planned message")
    add("content", str(d.channel_id) == str(channel.id) and str(d.identity_id) == str(identity.id), "payload_changed", "The draft's recipient or sender differs from the campaign's")

    # 6. Timing, caps, stop
    add("limits", not mode["stopped"], "global_stop", "The emergency stop is active")
    if stage == "dispatch":
        now = utcnow()
        add("limits", not (c.end_at and now > c.end_at), "campaign_ended", "The campaign's end date has passed")
        wait = in_window(c, now)
        add("limits", wait is None, "outside_window", "Outside the allowed sending hours", wait)
        tomorrow = now + timedelta(hours=12)
        if mailbox is not None:
            add("limits", sent_today(db, mailbox_id=mailbox.id, tz=c.timezone) < mailbox.daily_cap, "mailbox_cap", "The mailbox's daily limit is reached", tomorrow)
        add("limits", sent_today(db, campaign_id=c.id, tz=c.timezone) < c.daily_cap, "campaign_cap", "The campaign's daily limit is reached", tomorrow)
    return out


def blocking(checks: list[Check]) -> list[Check]:
    return [c for c in checks if not c.ok and c.retry_at is None]


def deferred(checks: list[Check]) -> list[Check]:
    return [c for c in checks if not c.ok and c.retry_at is not None]
