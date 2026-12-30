"""Data-subject requests and retention. The operator decides; these tools carry the decision out completely."""
from __future__ import annotations

import re
from datetime import date, timedelta

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from ..core.errors import Conflict, ValidationFailed
from ..core.security import address_hash
from ..db.base import SessionLocal, utcnow
from ..models import (
    CampaignItem,
    Claim,
    ContactAuthorization,
    ContactChannel,
    DocumentChunk,
    Draft,
    DraftApproval,
    DraftRevision,
    EvidenceItem,
    ExportFile,
    ExtractionRow,
    FakeInboundMessage,
    FakeSentMessage,
    ImportBatch,
    ImportRow,
    InboundMessage,
    LoginAttempt,
    Notification,
    OpportunityParty,
    Organization,
    PrivacyRequest,
    ProjectCompany,
    SearchCache,
    SearchEntry,
    Suppression,
    Task,
    Thread,
    UserSession,
)
from ..providers.storage.local import storage
from . import jobs, suppression
from .common import audit, get_scoped, to_dict
from .textutil import valid_email

KINDS = ("access", "correction", "erasure", "objection", "restriction")
ERASED = "[erased after a privacy request]"
RETENTION_DEFAULTS = {"inbound_body_days": 365, "search_cache_days": 30, "finished_job_days": 90, "rejected_lead_contact_days": 180, "notification_days": 90}


def receive(db: Session, org_id, actor_id, *, kind: str, address: str, notes: str | None) -> PrivacyRequest:
    if kind not in KINDS or not valid_email(address):
        raise ValidationFailed("Choose the kind of request and enter the person's email address")
    r = PrivacyRequest(organization_id=org_id, kind=kind, subject_hash=address_hash(address), subject_display=address, notes=notes, due_on=date.today() + timedelta(days=30))
    db.add(r)
    db.flush()
    if kind in ("objection", "erasure", "restriction"):  # stop contact at once; the rest waits for review
        suppression.suppress(db, org_id, scope="address", value=address, source="privacy-request", reason=f"Privacy request: {kind}", actor_id=actor_id, event_ref=f"privacy:{r.id}")
    audit(db, org_id, actor_id, "privacy.receive", r, detail={"kind": kind})
    return r


def collect(db: Session, org_id, h: str) -> dict:
    """Everything held about one address."""
    channels = db.scalars(select(ContactChannel).where(ContactChannel.organization_id == org_id, ContactChannel.address_hash == h)).all()
    ids = [c.id for c in channels]
    drafts = db.scalars(select(Draft).where(Draft.organization_id == org_id, Draft.channel_id.in_(ids))).all() if ids else []
    return {"channels": channels, "drafts": drafts, "inbound": db.scalars(select(InboundMessage).where(InboundMessage.organization_id == org_id, InboundMessage.from_hash == h)).all(),
            "items": db.scalars(select(CampaignItem).where(CampaignItem.organization_id == org_id, CampaignItem.address_hash == h)).all(),
            "authorizations": db.scalars(select(ContactAuthorization).where(ContactAuthorization.channel_id.in_(ids))).all() if ids else [],
            "suppressions": db.scalars(select(Suppression).where(Suppression.organization_id == org_id, Suppression.key_hash == h)).all()}


def access_report(db: Session, r: PrivacyRequest) -> dict:
    d = collect(db, r.organization_id, r.subject_hash)
    revs = db.scalars(select(DraftRevision).where(DraftRevision.draft_id.in_([x.id for x in d["drafts"]]))).all() if d["drafts"] else []
    return {"address": r.subject_display, "created": utcnow().isoformat(), "contact_records": [to_dict(x) for x in d["channels"]], "messages_received_from_them": [to_dict(x) for x in d["inbound"]],
            "messages_written_to_them": [{"subject": x.subject, "body": x.body, "written": x.created_at.isoformat()} for x in revs], "sending_records": [to_dict(x) for x in d["items"]],
            "contact_decisions": [to_dict(x) for x in d["authorizations"]], "suppression": [to_dict(x) for x in d["suppressions"]]}


def _scrub(db: Session, model, column, org_id, address: str) -> int:
    n = 0
    pattern = re.compile(re.escape(address), re.I)
    stmt = select(model).where(getattr(model, column).ilike("%" + address.replace("%", r"\%").replace("_", r"\_") + "%"))
    if hasattr(model, "organization_id"):
        stmt = stmt.where(model.organization_id == org_id)
    for row in db.scalars(stmt):
        setattr(row, column, pattern.sub(ERASED, getattr(row, column)))
        n += 1
    return n


def erase(db: Session, org_id, address: str) -> dict:
    """Removes the address and derived text everywhere, and keeps only a keyed hash so the objection is still honoured."""
    h, done = address_hash(address), {}  # type: ignore[var-annotated]
    d = collect(db, org_id, h)
    for ch in d["channels"]:
        ch.address, ch.label, ch.publication_context, ch.status, ch.verification = ERASED, None, None, "erased", "invalid"
    draft_ids = [x.id for x in d["drafts"]]
    if draft_ids:
        db.execute(update(DraftRevision).where(DraftRevision.draft_id.in_(draft_ids)).values(subject=ERASED, body=ERASED, original_body=None))
        db.execute(update(DraftApproval).where(DraftApproval.draft_id.in_(draft_ids)).values(payload={"erased": True}, invalidated_at=utcnow(), invalidated_reason="Erased"))
    for m in d["inbound"]:
        m.from_address, m.subject, m.body_text, m.evidence = None, ERASED, ERASED, None
        if m.thread_id:
            t = db.get(Thread, m.thread_id)
            t.subject, t.summary = ERASED, None
            db.execute(update(Task).where(Task.subject_type == "Thread", Task.subject_id == t.id).values(detail=None))
    for a in d["authorizations"]:
        a.basis_evidence, a.state = ERASED, "revoked"
    for s in d["suppressions"]:
        s.display = None
    done.update(contacts=len(d["channels"]), drafts=len(draft_ids), received_messages=len(d["inbound"]))
    from ..models import AuditEvent, Note
    done["evidence"] = _scrub(db, EvidenceItem, "excerpt", org_id, address)
    done["claims"] = _scrub(db, Claim, "original_text", org_id, address)
    done["search_index"] = _scrub(db, SearchEntry, "body", org_id, address)
    done["document_text"] = _scrub(db, DocumentChunk, "text", org_id, address)
    done["notes"] = _scrub(db, Note, "body", org_id, address)
    _scrub(db, Notification, "body", org_id, address)
    pattern = re.compile(re.escape(address), re.I)
    files = set()
    for row in db.scalars(select(ExtractionRow).where(ExtractionRow.organization_id == org_id)):
        if pattern.search(str(row.raw)):
            row.raw, row.proposed = _deep(row.raw, pattern), _deep(row.proposed, pattern)
            files.add(row.document_id)
    for row, batch in db.execute(select(ImportRow, ImportBatch).join(ImportBatch, ImportBatch.id == ImportRow.import_id).where(ImportBatch.organization_id == org_id)):
        if pattern.search(str(row.raw)) or pattern.search(str(row.normalized)):
            row.raw, row.normalized = _deep(row.raw, pattern), _deep(row.normalized, pattern)
            files.add(batch.document_id)
    files |= set(db.scalars(select(DocumentChunk.document_id).where(DocumentChunk.organization_id == org_id, DocumentChunk.text.contains(ERASED))))
    from ..models import Document, Mailbox
    from .documents import delete_file
    for doc_id in files:  # the original file cannot be edited, so it is removed
        delete_file(db, db.get(Document, doc_id))
    for e in db.scalars(select(ExportFile).where(ExportFile.organization_id == org_id, ExportFile.state == "ready")):
        storage().delete(e.storage_key)
        e.storage_key, e.state = None, "expired"
    boxes = select(Mailbox.id).where(Mailbox.organization_id == org_id)
    db.execute(delete(FakeSentMessage).where(FakeSentMessage.mailbox_id.in_(boxes), FakeSentMessage.to_address.ilike(address)))
    db.execute(delete(FakeInboundMessage).where(FakeInboundMessage.mailbox_id.in_(boxes), FakeInboundMessage.raw.ilike(f"%{address}%")))
    for ev in db.scalars(select(AuditEvent).where(AuditEvent.organization_id == org_id)):
        if pattern.search(str(ev.detail)) or pattern.search(ev.reason or ""):
            ev.detail, ev.reason = _deep(ev.detail, pattern), pattern.sub(ERASED, ev.reason or "") or None
    done["files_removed"] = len(files)
    db.flush()
    return done


def _deep(value, pattern):
    if isinstance(value, dict):
        return {k: _deep(v, pattern) for k, v in value.items()}
    if isinstance(value, list):
        return [_deep(v, pattern) for v in value]
    return pattern.sub(ERASED, value) if isinstance(value, str) else value


def handle(db: Session, r: PrivacyRequest, action: str, actor_id, notes: str | None, correction: str | None = None) -> PrivacyRequest:
    db.refresh(r, with_for_update=True)
    if r.state in ("completed", "rejected"):
        raise Conflict("This request is closed", "invalid_transition")
    if action == "reject":
        if len((notes or "").strip()) < 10:
            raise ValidationFailed("Record why the request is refused", fields={"notes": "Required"})
        r.state = "rejected"
    elif action == "complete":
        address = r.subject_display
        if r.kind == "access":
            r.result = {"records": {k: len(v) for k, v in collect(db, r.organization_id, r.subject_hash).items()}}
        elif r.kind == "erasure":
            r.result, r.subject_display = erase(db, r.organization_id, address), None
        elif r.kind == "correction":
            if not correction or not valid_email(correction):
                raise ValidationFailed("Enter the corrected address", fields={"correction": "Required"})
            channels = db.scalars(select(ContactChannel).where(ContactChannel.organization_id == r.organization_id, ContactChannel.address_hash == r.subject_hash)).all()
            for ch in channels:
                ch.address, ch.address_hash, ch.verification = correction, address_hash(correction), "unknown"
            r.result = {"corrected": len(channels)}
        else:
            r.result = {"suppressed": True}
        r.state = "completed"
    else:
        raise ValidationFailed("Unknown action")
    r.notes, r.handled_by, r.completed_at = notes or r.notes, actor_id, utcnow()
    audit(db, r.organization_id, actor_id, f"privacy.{action}", r, detail={"kind": r.kind, "result": r.result})
    return r


@jobs.handler("retention.run")
def retention_job(ctx: jobs.JobContext) -> dict:
    with SessionLocal() as db:
        org = db.get(Organization, ctx.org_id)
        out = retention(db, org)
        audit(db, org.id, ctx.requested_by, "retention.run", detail=out)
        db.commit()
        return out


def retention(db: Session, org: Organization) -> dict:
    from ..models import Job
    days, now, out = {**RETENTION_DEFAULTS, **(org.settings or {}).get("retention", {})}, utcnow(), {}
    before = lambda key: now - timedelta(days=int(days[key]))  # noqa: E731
    out["message_bodies"] = db.execute(update(InboundMessage).where(InboundMessage.organization_id == org.id, InboundMessage.received_at < before("inbound_body_days"), InboundMessage.body_text.is_not(None)).values(body_text=None)).rowcount  # type: ignore[attr-defined]
    out["search_cache"] = db.execute(delete(SearchCache).where(SearchCache.organization_id == org.id, SearchCache.retrieved_at < before("search_cache_days"))).rowcount  # type: ignore[attr-defined]
    out["jobs"] = db.execute(delete(Job).where(Job.organization_id == org.id, Job.state.in_(("succeeded", "cancelled")), Job.finished_at < before("finished_job_days"))).rowcount  # type: ignore[attr-defined]
    out["notifications"] = db.execute(delete(Notification).where(Notification.organization_id == org.id, Notification.created_at < before("notification_days"))).rowcount  # type: ignore[attr-defined]
    # Contact details of leads that every project rejected, that nobody works with and that were never written to.
    kept = select(ProjectCompany.company_id).where((ProjectCompany.state.not_in(("rejected", "excluded"))) | (ProjectCompany.updated_at >= before("rejected_lead_contact_days")))
    unused = select(ContactChannel.id).where(ContactChannel.organization_id == org.id, ContactChannel.company_id.in_(select(ProjectCompany.company_id)), ContactChannel.company_id.not_in(kept),
                                             ContactChannel.company_id.not_in(select(OpportunityParty.company_id)), ContactChannel.id.not_in(select(CampaignItem.channel_id)),
                                             ContactChannel.id.not_in(select(Draft.channel_id).where(Draft.channel_id.is_not(None))))
    out["contacts_of_rejected_leads"] = db.execute(delete(ContactChannel).where(ContactChannel.id.in_(unused))).rowcount  # type: ignore[attr-defined]
    n = 0
    for e in db.scalars(select(ExportFile).where(ExportFile.organization_id == org.id, ExportFile.state == "ready", ExportFile.expires_at < now)):
        storage().delete(e.storage_key)
        e.storage_key, e.state, n = None, "expired", n + 1
    out["exports"] = n
    db.execute(delete(UserSession).where(UserSession.expires_at < now - timedelta(days=30)))
    db.execute(delete(LoginAttempt).where(LoginAttempt.created_at < now - timedelta(days=30)))
    return out


def get_request(db: Session, org_id, rid) -> PrivacyRequest:
    return get_scoped(db, PrivacyRequest, rid, org_id)
