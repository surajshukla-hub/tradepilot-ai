"""Message dispatch with an explicit uncertainty state.

Order: (1) lock item, address and mailbox; evaluate every gate; reserve budget; store a 'reserved' attempt; COMMIT.
(2) Re-check stop and suppression, then talk to the transport. (3) Store the outcome.
A database and a mail server cannot commit together. If anything fails between (1) and (3) in a way that could mean
"accepted but not recorded", the item becomes 'uncertain' and is never re-sent automatically.
"""
from __future__ import annotations

from email.headerregistry import Address
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import format_datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..core.errors import AppError, BudgetExceeded, Conflict, SendRejected, UncertainDispatch, ValidationFailed
from ..db.base import SessionLocal, utcnow
from ..models import Campaign, CampaignItem, Draft, DraftApproval, InboundMessage, Job, Mailbox, Opportunity, SendAttempt, SendingIdentity
from . import budgets, campaigns, crm, jobs, mailboxes, policy, suppression
from .common import audit, ensure_task, get_state


def compose(p: dict, item: CampaignItem, reply_to_id: str | None = None) -> EmailMessage:
    """Built only from the approved payload, never from live fields."""
    m = EmailMessage(policy=SMTP)
    s, to = p["sender"], p["recipient"]["address"]
    local, _, domain = s["from"].rpartition("@")
    m["From"] = Address(s["name"], local, domain)
    m["To"] = Address(addr_spec=to)
    if s["reply_to"]:
        m["Reply-To"] = Address(addr_spec=s["reply_to"])
    m["Subject"] = p["subject"]
    m["Date"] = format_datetime(utcnow())
    m["Message-ID"] = item.message_id
    m["List-Unsubscribe"] = f"<mailto:{s['reply_to'] or s['from']}?subject=STOP>"
    if reply_to_id:
        m["In-Reply-To"] = m["References"] = reply_to_id
    m.set_content(p["body"] + "\n")
    return m


def _lost(db: Session, job, reason: str) -> None:
    item = db.get(CampaignItem, job.payload["item_id"], with_for_update=True)
    if item is None:
        return
    if item.state == "dispatching":
        mark_uncertain(db, item, "The worker stopped while sending")
    elif reason == "failed" and item.state == "queued":
        item.state, item.block_code, item.block_reason = "failed", job.error_code, job.error
    db.flush()
    campaigns.settle_campaign(db, item.campaign_id)


@jobs.handler("outreach.dispatch", on_abnormal=_lost)
def dispatch(ctx: jobs.JobContext) -> dict:
    prepared = _prepare(ctx)
    if isinstance(prepared, dict):
        return prepared
    message, adapter, item_id = prepared
    with SessionLocal() as db:  # last look before the network
        item = db.get(CampaignItem, item_id, with_for_update=True)
        stop = get_state(db, "global_stop").get("active")
        campaign_state = db.get(Campaign, item.campaign_id).state
        hit = suppression.find(db, item.organization_id, h=item.address_hash)
        if item.state != "dispatching" or stop or hit or campaign_state not in ("scheduled", "running"):
            _abort(db, item, "suppressed" if hit else "stopped", "Suppressed just before sending" if hit else "Stopped just before sending")
            db.commit()
            return {"outcome": "aborted"}
        db.commit()
    try:
        receipt = adapter.send(message)
    except SendRejected as exc:
        return _rejected(ctx, item_id, exc)
    except Exception as exc:  # including UncertainDispatch: anything unexpected may have happened after acceptance
        detail = str(exc) if isinstance(exc, UncertainDispatch) else f"Unexpected transport error ({type(exc).__name__})"
        with SessionLocal() as db:
            mark_uncertain(db, db.get(CampaignItem, item_id, with_for_update=True), detail)
            db.commit()
        _settle(item_id)
        return {"outcome": "uncertain"}
    with SessionLocal() as db:
        item = db.get(CampaignItem, item_id, with_for_update=True)
        _close_attempt(db, item, "accepted", detail=receipt[:200])
        accepted(db, item, "transport")
        db.commit()
    _settle(item_id)
    return {"outcome": "accepted"}


def _prepare(ctx: jobs.JobContext):
    with SessionLocal() as db:
        item = db.scalar(select(CampaignItem).where(CampaignItem.id == ctx.payload["item_id"], CampaignItem.organization_id == ctx.org_id).with_for_update())
        if item is None:
            raise AppError("The message no longer exists", "not_found")
        if item.state == "dispatching" and item.dispatch_job_id != ctx.job_id:
            owner = db.get(Job, item.dispatch_job_id) if item.dispatch_job_id else None
            if owner and owner.state == "running" and owner.lease_until > utcnow():
                return {"outcome": "skipped", "state": "another worker is sending this message"}
        if item.state == "dispatching":  # an earlier attempt never reported back
            mark_uncertain(db, item, "An earlier attempt was interrupted while sending")
            db.commit()
            _settle(item.id)
            return {"outcome": "uncertain"}
        if item.state != "queued":
            return {"outcome": "skipped", "state": item.state}
        c = db.get(Campaign, item.campaign_id, with_for_update=True)
        suppression.lock_address(db, item.address_hash)
        identity = db.get(SendingIdentity, c.identity_id)
        mailbox = db.get(Mailbox, identity.mailbox_id, with_for_update=True) if identity.mailbox_id else None  # serializes the caps
        if item.scheduled_at and (utcnow() - item.scheduled_at).total_seconds() > 2 * 3600:
            # The computer slept or the stack was down. Old intentions are not sent without a fresh look.
            return _hold(db, c, item, ctx, "overdue", "The scheduled time passed while the system was not running. Resume the campaign to continue.")
        checks = policy.evaluate(db, item, "dispatch")
        bad = policy.blocking(checks)
        if bad:
            code = bad[0].code
            if code in ("global_stop", "campaign_state", "sending_disabled", "mailbox_auth", "mailbox_secret", "mailbox_disabled"):
                return _hold(db, c, item, ctx, code, bad[0].message)
            item.state, item.block_code, item.block_reason = ("suppressed" if code == "suppressed" else "blocked"), code, bad[0].message
            campaigns.event(db, item, "blocked", {"code": code, "message": bad[0].message})
            db.commit()
            _settle(item.id)
            return {"outcome": "blocked", "code": code}
        wait = policy.deferred(checks)
        if wait:
            return _defer(db, item, ctx, max(w.retry_at for w in wait), wait[0].code)
        try:
            group = budgets.reserve(db, item.organization_id, {"outbound": 1})
        except BudgetExceeded:
            db.rollback()
            item = db.get(CampaignItem, ctx.payload["item_id"], with_for_update=True)
            from datetime import timedelta
            return _defer(db, item, ctx, utcnow() + timedelta(hours=12), "organization_cap")
        budgets.settle(db, group, None)  # an attempt counts, whatever its outcome
        approval = db.scalar(select(DraftApproval).where(DraftApproval.draft_id == item.draft_id, DraftApproval.payload_hash == item.payload_hash, DraftApproval.invalidated_at.is_(None)))
        d = db.get(Draft, item.draft_id)
        replied = db.get(InboundMessage, d.reply_to_message_id).message_id if d.reply_to_message_id else None
        message, adapter = compose(approval.payload, item, replied), mailboxes.adapter(mailbox)
        n = (db.scalar(select(func.max(SendAttempt.number)).where(SendAttempt.item_id == item.id)) or 0) + 1
        db.add(SendAttempt(item_id=item.id, number=n, state="reserved", transport=adapter.name))
        item.state, item.dispatch_job_id = "dispatching", ctx.job_id
        if c.state == "scheduled":
            c.state = "running"
        db.commit()
        return message, adapter, item.id


def _hold(db: Session, c: Campaign, item: CampaignItem, ctx, code: str, message: str) -> dict:
    """Back to 'authorized' and pause: a person must resume."""
    item.state, item.block_code, item.block_reason = "authorized", code, message
    if c.state in ("scheduled", "running"):
        c.state = "paused"
        ensure_task(db, c.organization_id, title=f"Campaign paused: {c.name}", kind="campaign", dedupe_key=f"paused:{c.id}", subject=c, detail=message)
        audit(db, c.organization_id, None, "campaign.auto_pause", c, reason=message)
    campaigns.event(db, item, "held", {"code": code})
    db.commit()
    return {"outcome": "held", "code": code}


def _defer(db: Session, item: CampaignItem, ctx, at, code: str) -> dict:
    item.scheduled_at = at
    campaigns.event(db, item, "deferred", {"code": code, "until": at.isoformat()})
    campaigns._enqueue(db, item, at, ctx.requested_by)
    db.commit()
    return {"outcome": "deferred", "code": code}


def _close_attempt(db: Session, item: CampaignItem, state: str, *, code: str | None = None, detail: str | None = None) -> None:
    a = db.scalar(select(SendAttempt).where(SendAttempt.item_id == item.id).order_by(SendAttempt.number.desc()).limit(1))
    if a and a.state == "reserved":
        a.state, a.error_code, a.detail, a.finished_at = state, code, detail, utcnow()


def accepted(db: Session, item: CampaignItem, how: str) -> None:
    if item.state in ("dispatching", "uncertain"):  # a late acknowledgement never overwrites a reply, bounce or suppression
        item.state = "accepted"
    item.accepted_at = item.accepted_at or utcnow()
    item.block_code = item.block_reason = None
    d = db.get(Draft, item.draft_id)
    d.state = "sent"
    campaigns.event(db, item, "accepted", {"by": how}, dedupe=f"accepted:{item.id}")
    o = db.get(Opportunity, d.opportunity_id) if d.opportunity_id else crm.open_for_company(db, item.organization_id, item.company_id)
    crm.move_if_allowed(db, o, "awaiting-response", f"message:{item.id}")
    if d.rfq_id:
        from .sourcing import on_request_sent
        on_request_sent(db, d)
    audit(db, item.organization_id, None, "message.accepted", item, detail={"by": how})


def mark_uncertain(db: Session, item: CampaignItem, why: str) -> None:
    _close_attempt(db, item, "uncertain", code="uncertain", detail=why)
    item.state, item.block_code, item.block_reason = "uncertain", "uncertain", why
    db.get(Draft, item.draft_id).state = "sent"  # it may have left, so the draft must not be edited and sent again
    campaigns.event(db, item, "uncertain", {"reason": why})
    ensure_task(db, item.organization_id, title="Check whether a message was sent", kind="reconcile", dedupe_key=f"uncertain:{item.id}", subject=item, detail=why)
    audit(db, item.organization_id, None, "message.uncertain", item, reason=why)


def _abort(db: Session, item: CampaignItem, code: str, why: str) -> None:
    _close_attempt(db, item, "aborted", code=code, detail=why)
    if code == "suppressed":
        item.state = "suppressed"
    elif item.state == "dispatching":
        item.state = "authorized"
        c = db.get(Campaign, item.campaign_id)
        if c.state in ("scheduled", "running"):
            c.state = "paused"
        elif c.state == "cancelled":
            item.state = "cancelled"
    item.block_code, item.block_reason = code, why
    campaigns.event(db, item, "aborted", {"code": code})


def _rejected(ctx, item_id, exc: SendRejected) -> dict:
    with SessionLocal() as db:
        item = db.get(CampaignItem, item_id, with_for_update=True)
        _close_attempt(db, item, "rejected", code=exc.code, detail=str(exc))
        c = db.get(Campaign, item.campaign_id)
        if exc.scope == "mailbox":
            identity = db.get(SendingIdentity, c.identity_id)
            mailbox = db.get(Mailbox, identity.mailbox_id)
            mailbox.status, mailbox.last_error = "auth_failed" if exc.code == "auth_failed" else "error", str(exc)
            return _hold(db, c, item, ctx, exc.code, str(exc))
        if exc.transient and ctx.attempt < 4:
            item.state = "queued"
            item.scheduled_at = utcnow() + jobs.backoff(ctx.attempt)
            campaigns.event(db, item, "retry", {"code": exc.code})
            db.commit()
            retry = AppError(str(exc), exc.code)
            retry.retryable = True
            raise retry
        item.state, item.block_code, item.block_reason = "failed", exc.code, str(exc)
        campaigns.event(db, item, "failed", {"code": exc.code})
        db.commit()
    _settle(item_id)
    return {"outcome": "failed", "code": exc.code}


def _settle(item_id) -> None:
    with SessionLocal() as db:
        campaigns.settle_campaign(db, db.get(CampaignItem, item_id).campaign_id)
        db.commit()


def reconcile(db: Session, item: CampaignItem, actor_id, decision: str, reason: str | None) -> CampaignItem:
    """Resolve an uncertain message: look in the sent folder, or record what the operator found."""
    db.refresh(item, with_for_update=True)
    if item.state != "uncertain":
        raise Conflict("Only an uncertain message can be reconciled", "invalid_transition")
    if decision == "lookup":
        c = db.get(Campaign, item.campaign_id)
        found = mailboxes.adapter(db.get(Mailbox, db.get(SendingIdentity, c.identity_id).mailbox_id)).lookup_sent(item.message_id)
        if found:
            accepted(db, item, "sent-folder")
        else:
            campaigns.event(db, item, "lookup", {"found": found})
            item.block_reason = "The mailbox cannot be searched for sent messages" if found is None else "No sent copy was found. That is not proof that it was not delivered; decide by hand."
    elif decision in ("sent", "not_sent"):
        if len((reason or "").strip()) < 5:
            raise ValidationFailed("Describe how you checked", fields={"reason": "Required"})
        if decision == "sent":
            accepted(db, item, "operator")
        else:
            item.state, item.block_code, item.block_reason = "failed", "not_sent", reason
            db.get(Draft, item.draft_id).state = "drafted"  # a new review and approval is needed to use it again
            campaigns.event(db, item, "failed", {"code": "not_sent"})
    else:
        raise ValidationFailed("Unknown decision")
    audit(db, item.organization_id, actor_id, "message.reconcile", item, detail={"decision": decision, "state": item.state}, reason=reason)
    db.flush()
    campaigns.settle_campaign(db, item.campaign_id)
    return item
