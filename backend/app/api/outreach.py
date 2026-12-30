"""Eligibility, drafts, campaigns, messages, inbox."""
from __future__ import annotations

import difflib
import uuid
from datetime import date, datetime
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import Field
from sqlalchemy import func, select

from ..core import permissions as P
from ..core.config import get_settings
from ..core.errors import NotFound, ValidationFailed
from ..models import (
    Campaign,
    CampaignItem,
    Company,
    ContactAuthorization,
    ContactChannel,
    ContactPolicy,
    Draft,
    DraftRevision,
    FakeSentMessage,
    InboundMessage,
    Mailbox,
    MessageEvent,
    SendAttempt,
    SendingIdentity,
    Thread,
)
from ..services import analytics, campaigns, dispatch, drafting, inbox, jobs, policy
from ..services.common import audit, get_scoped, optional_scoped, to_dict
from .crm import _user, names
from .deps import Body, Ctx, Out, PageArgs, PageOut, scoped

router = APIRouter(tags=["outreach"])
View, Write = Depends(scoped(P.VIEW)), Depends(scoped(P.DRAFT))
Approve, Send, Inbox = Depends(scoped(P.APPROVE)), Depends(scoped(P.CAMPAIGN)), Depends(scoped(P.INBOX))
Purpose = Literal["buyer_inquiry", "supplier_inquiry", "product_offer", "rfq", "reply"]


# ---- Contact eligibility ------------------------------------------------------------------------------------------------
class EligibilityIn(Body):
    channel_id: uuid.UUID
    policy_id: uuid.UUID
    identity_id: uuid.UUID
    purpose: Purpose
    approve: bool
    basis: str = ""
    evidence: str = Field("", max_length=4000)
    valid_until: date | None = None
    reason: str | None = Field(None, max_length=1000)


@router.get("/eligibility/bases")
def bases(c: Ctx = View):
    return policy.BASES


@router.get("/eligibility", response_model=PageOut(ContactAuthorization))
def list_eligibility(channel_id: uuid.UUID | None = None, page: PageArgs = Depends(), c: Ctx = View):
    stmt = select(ContactAuthorization).where(ContactAuthorization.organization_id == c.org_id)
    if channel_id:
        stmt = stmt.where(ContactAuthorization.channel_id == channel_id)
    people = names(c)
    return c.page(stmt.order_by(ContactAuthorization.decided_at.desc()), page.page, page.size, lambda a: to_dict(a, decided_by_name=people.get(a.decided_by)))


@router.post("/eligibility", status_code=201, response_model=Out(ContactAuthorization))
def decide(body: EligibilityIn, c: Ctx = Approve):
    return c.done(policy.decide_eligibility(c.db, c.org_id, c.user.id, **body.model_dump()))


# ---- Drafts ----------------------------------------------------------------------------------------------------------------
class DraftIn(Body):
    company_id: uuid.UUID
    purpose: Purpose
    language: Literal["en", "hu", "de"] = "en"
    channel_id: uuid.UUID | None = None
    identity_id: uuid.UUID | None = None
    project_id: uuid.UUID | None = None
    opportunity_id: uuid.UUID | None = None
    rfq_id: uuid.UUID | None = None
    reply_to_message_id: uuid.UUID | None = None
    product_ids: list[uuid.UUID] = Field([], max_length=10)
    subject: str | None = Field(None, max_length=200)
    body: str | None = Field(None, max_length=10000)


class DraftPatch(Body):
    subject: str | None = Field(None, max_length=200)
    body: str | None = Field(None, max_length=10000)
    channel_id: uuid.UUID | None = None
    identity_id: uuid.UUID | None = None
    language: Literal["en", "hu", "de"] | None = None
    note: str | None = Field(None, max_length=300)
    revision: int


def _draft(c: Ctx, d: Draft, full: bool = False) -> dict:
    rev = drafting.current(c.db, d)
    channel = c.db.get(ContactChannel, d.channel_id) if d.channel_id else None
    valid, why = drafting.approval_status(c.db, d)
    out = to_dict(d, company=c.db.get(Company, d.company_id).name, recipient=channel.address if channel else None, subject=rev.subject, flags=rev.flags, approval_valid=valid is not None, approval_problem=why if d.state in ("approved", "sent") else None,
                  eligibility=policy.eligibility(c.db, c.org_id, channel, d.purpose, d.identity_id) if channel else {"state": "research-only", "reason": "No recipient chosen"})
    if full:
        identity, people = c.db.get(SendingIdentity, d.identity_id) if d.identity_id else None, names(c)
        revs = c.db.scalars(select(DraftRevision).where(DraftRevision.draft_id == d.id).order_by(DraftRevision.number)).all()
        history = []
        for prev, r in zip([None, *revs], revs, strict=False):
            diff = [x for x in difflib.unified_diff((prev.body if prev else "").splitlines(), r.body.splitlines(), lineterm="", n=1) if not x.startswith(("---", "+++", "@@"))] if prev else []
            if prev and prev.subject != r.subject:
                diff = [f"-Subject: {prev.subject}", f"+Subject: {r.subject}", *diff]
            history.append({"number": r.number, "note": r.change_note, "created_at": r.created_at.isoformat(), "actor": people.get(r.actor_id, "System"), "generator": r.generator, "diff": diff})
        claims = [x for x in drafting.usable_claims(c.db, c.org_id, d.purpose) if str(x.id) in rev.claim_ids]
        out.update(body=rev.body, original_body=rev.original_body, evidence=drafting.evidence_for(c.db, c.org_id, rev.evidence_ids), claims=[to_dict(x) for x in claims], identity=to_dict(identity) if identity else None, history=history[::-1], generator=rev.generator)
    return out


@router.get("/drafts", response_model=PageOut(Draft))
def list_drafts(state: str | None = None, company_id: uuid.UUID | None = None, project_id: uuid.UUID | None = None, purpose: str | None = None, page: PageArgs = Depends(), c: Ctx = View):
    stmt = select(Draft).where(Draft.organization_id == c.org_id)
    for col, val in ((Draft.state, state), (Draft.company_id, company_id), (Draft.project_id, project_id), (Draft.purpose, purpose)):
        if val:
            stmt = stmt.where(col == val)
    return c.page(stmt.order_by(Draft.updated_at.desc(), Draft.id), page.page, page.size, lambda d: _draft(c, d))


@router.post("/drafts", status_code=201, response_model=Out(Draft))
def add_draft(body: DraftIn, c: Ctx = Write):
    from ..services.sourcing import link_draft
    d = drafting.create(c.db, c.org_id, c.user.id, **body.model_dump())
    if d.rfq_id:
        link_draft(c.db, d)
    c.db.commit()
    return _draft(c, d, True)


@router.get("/drafts/{did}", response_model=Out(Draft))
def get_draft(did: uuid.UUID, c: Ctx = View):
    return _draft(c, get_scoped(c.db, Draft, did, c.org_id), True)


@router.patch("/drafts/{did}", response_model=Out(Draft))
def edit_draft(did: uuid.UUID, body: DraftPatch, c: Ctx = Write):
    d = get_scoped(c.db, Draft, did, c.org_id, lock=True)
    drafting.edit(c.db, d, c.user.id, body.model_dump(exclude_unset=True, exclude={"revision"}), body.revision)
    audit(c.db, c.org_id, c.user.id, "draft.edit", d, detail={"revision": d.current_revision})
    c.db.commit()
    return _draft(c, d, True)


@router.post("/drafts/{did}/regenerate", response_model=Out(Draft))
def regenerate(did: uuid.UUID, c: Ctx = Write):
    d = get_scoped(c.db, Draft, did, c.org_id, lock=True)
    drafting.generate(c.db, d, c.user.id, note="Generated again")
    c.db.commit()
    return _draft(c, d, True)


class TranslateIn(Body):
    language: Literal["en", "hu", "de"]


@router.post("/drafts/{did}/translate", response_model=Out(Draft))
def translate(did: uuid.UUID, body: TranslateIn, c: Ctx = Write):
    d = get_scoped(c.db, Draft, did, c.org_id, lock=True)
    drafting.translate(c.db, d, c.user.id, body.language)
    c.db.commit()
    return _draft(c, d, True)


class ApproveIn(Body):
    revision: int


@router.post("/drafts/{did}/approve", response_model=Out(Draft))
def approve(did: uuid.UUID, body: ApproveIn, c: Ctx = Approve):
    d = get_scoped(c.db, Draft, did, c.org_id)
    drafting.approve(c.db, d, c.user.id, body.revision)
    c.db.commit()
    return _draft(c, d, True)


class ReasonIn(Body):
    reason: str | None = Field(None, max_length=1000)


@router.post("/drafts/{did}/reject", response_model=Out(Draft))
def reject(did: uuid.UUID, body: ReasonIn, c: Ctx = Approve):
    d = get_scoped(c.db, Draft, did, c.org_id, lock=True)
    drafting.reject(c.db, d, c.user.id, body.reason or "")
    c.db.commit()
    return _draft(c, d, True)


# ---- Campaigns ---------------------------------------------------------------------------------------------------------------
class CampaignIn(Body):
    name: str = Field(min_length=3, max_length=200)
    purpose: Purpose
    identity_id: uuid.UUID
    policy_id: uuid.UUID
    project_id: uuid.UUID | None = None
    timezone: str = "Europe/Budapest"
    window_start: str = Field("09:00", pattern=r"^\d{2}:\d{2}$")
    window_end: str = Field("17:00", pattern=r"^\d{2}:\d{2}$")
    weekdays: list[int] = Field([0, 1, 2, 3, 4], max_length=7)
    start_at: datetime | None = None
    end_at: datetime | None = None
    daily_cap: int = Field(10, ge=1, le=100)
    interval_seconds: int = Field(60, ge=5, le=86400)


def _item(c: Ctx, i: CampaignItem, **extra) -> dict:
    return to_dict(i, company=c.db.get(Company, i.company_id).name, recipient=c.db.get(ContactChannel, i.channel_id).address, subject=drafting.current(c.db, c.db.get(Draft, i.draft_id)).subject, **extra)


def _campaign(c: Ctx, x: Campaign) -> dict:
    rows = campaigns.preview(c.db, x)
    return to_dict(x, identity=to_dict(c.db.get(SendingIdentity, x.identity_id)), policy=to_dict(c.db.get(ContactPolicy, x.policy_id)), sending=policy.sending_mode(c.db), allowed=sorted(campaigns.STATES[x.state]),
                   counts=analytics.campaign_counts(c.db, x), sendable=sum(r["sendable"] for r in rows), items=[_item(c, r["item"], sendable=r["sendable"], checks=[k.as_dict() for k in r["checks"]]) for r in rows])


@router.get("/campaigns", response_model=PageOut(Campaign))
def list_campaigns(state: str | None = None, page: PageArgs = Depends(), c: Ctx = View):
    stmt = select(Campaign).where(Campaign.organization_id == c.org_id)
    if state:
        stmt = stmt.where(Campaign.state == state)
    return c.page(stmt.order_by(Campaign.created_at.desc()), page.page, page.size, lambda x: to_dict(x, exclude={"authorization_snapshot"}, counts=analytics.campaign_counts(c.db, x)))


@router.post("/campaigns", status_code=201, response_model=Out(Campaign))
def add_campaign(body: CampaignIn, c: Ctx = Send):
    x = campaigns.create(c.db, c.org_id, c.user.id, body.model_dump())
    c.db.commit()
    return _campaign(c, x)


@router.get("/campaigns/{cid}", response_model=Out(Campaign))
def get_campaign(cid: uuid.UUID, c: Ctx = View):
    return _campaign(c, get_scoped(c.db, Campaign, cid, c.org_id))


class AddDrafts(Body):
    draft_ids: list[uuid.UUID] = Field(min_length=1, max_length=100)
    parent_item_id: uuid.UUID | None = None


@router.post("/campaigns/{cid}/drafts", response_model=Out(Campaign))
def add_drafts(cid: uuid.UUID, body: AddDrafts, c: Ctx = Send):
    x = get_scoped(c.db, Campaign, cid, c.org_id, lock=True)
    if body.parent_item_id and len(body.draft_ids) != 1:
        raise ValidationFailed("Add a follow-up one at a time")
    for did in body.draft_ids:
        campaigns.add_draft(c.db, x, get_scoped(c.db, Draft, did, c.org_id), c.user.id, body.parent_item_id)
    c.db.commit()
    return _campaign(c, x)


class AuthorizeIn(Body):
    item_ids: list[uuid.UUID] = Field(min_length=1, max_length=100)
    confirm: Literal[True]


@router.post("/campaigns/{cid}/authorize", response_model=Out(Campaign))
def authorize(cid: uuid.UUID, body: AuthorizeIn, c: Ctx = Send):
    x = get_scoped(c.db, Campaign, cid, c.org_id)
    campaigns.authorize(c.db, x, c.user.id, [str(i) for i in body.item_ids])
    c.db.commit()
    return _campaign(c, x)


@router.post("/campaigns/{cid}/{action}", response_model=Out(Campaign))
def act(cid: uuid.UUID, action: Literal["submit", "reopen", "schedule", "resume", "pause", "cancel"], body: ReasonIn, c: Ctx = Send):
    x = get_scoped(c.db, Campaign, cid, c.org_id)
    if action == "submit":
        campaigns.submit(c.db, x, c.user.id)
    elif action == "reopen":
        campaigns.reopen(c.db, x, c.user.id)
    elif action in ("schedule", "resume"):
        campaigns.schedule(c.db, x, c.user.id)
    elif action == "pause":
        campaigns.pause(c.db, x, c.user.id)
    else:
        campaigns.cancel(c.db, x, c.user.id, body.reason)
    c.db.commit()
    return _campaign(c, x)


@router.delete("/messages/{iid}", status_code=204)
def remove_item(iid: uuid.UUID, c: Ctx = Send):
    campaigns.remove_item(c.db, get_scoped(c.db, CampaignItem, iid, c.org_id), c.user.id)
    c.done()


@router.get("/messages", response_model=PageOut(CampaignItem))
def messages(state: str | None = None, company_id: uuid.UUID | None = None, page: PageArgs = Depends(), c: Ctx = View):
    stmt = select(CampaignItem).where(CampaignItem.organization_id == c.org_id)
    if state:
        stmt = stmt.where(CampaignItem.state == state)
    if company_id:
        stmt = stmt.where(CampaignItem.company_id == company_id)
    return c.page(stmt.order_by(CampaignItem.updated_at.desc(), CampaignItem.id), page.page, page.size, lambda i: _item(c, i))


@router.get("/messages/{iid}", response_model=Out(CampaignItem))
def message(iid: uuid.UUID, c: Ctx = View):
    i = get_scoped(c.db, CampaignItem, iid, c.org_id)
    return _item(c, i, attempts=[to_dict(a) for a in c.db.scalars(select(SendAttempt).where(SendAttempt.item_id == i.id).order_by(SendAttempt.number))], events=[to_dict(e) for e in c.db.scalars(select(MessageEvent).where(MessageEvent.item_id == i.id).order_by(MessageEvent.created_at))])


class ReconcileIn(Body):
    decision: Literal["lookup", "sent", "not_sent"]
    reason: str | None = Field(None, max_length=1000)


@router.post("/messages/{iid}/reconcile", response_model=Out(CampaignItem))
def reconcile(iid: uuid.UUID, body: ReconcileIn, c: Ctx = Send):
    i = dispatch.reconcile(c.db, get_scoped(c.db, CampaignItem, iid, c.org_id), c.user.id, body.decision, body.reason)
    c.db.commit()
    return _item(c, i)


@router.get("/demo/sent")
def fake_sent(page: PageArgs = Depends(), c: Ctx = View):
    """The demo transport's outbox, to show that messages stayed local."""
    if not get_settings().is_demo:
        raise NotFound("Not found")
    return c.page(select(FakeSentMessage).join(Mailbox, Mailbox.id == FakeSentMessage.mailbox_id).where(Mailbox.organization_id == c.org_id).order_by(FakeSentMessage.created_at.desc()), page.page, page.size)


# ---- Inbox -----------------------------------------------------------------------------------------------------------------------
class SyncIn(Body):
    mailbox_id: uuid.UUID | None = None


@router.post("/inbox/sync", status_code=202)
def sync(body: SyncIn, c: Ctx = Inbox):
    m = optional_scoped(c.db, Mailbox, body.mailbox_id, c.org_id)
    return c.done(jobs.enqueue(c.db, c.org_id, "mailbox.sync", {"mailbox_id": str(m.id)} if m else {}, requested_by=c.user.id))


class SimulateIn(Body):
    kind: Literal["interested", "opt-out", "ambiguous", "out-of-office", "quote", "bounce-hard", "bounce-soft", "unrelated"]
    item_id: uuid.UUID | None = None
    from_address: str | None = None
    text: str | None = Field(None, max_length=5000)
    mailbox_id: uuid.UUID | None = None


@router.post("/demo/inbound", status_code=202)
def simulate(body: SimulateIn, c: Ctx = Inbox):
    if not get_settings().is_demo:
        raise NotFound("Not found")
    m = optional_scoped(c.db, Mailbox, body.mailbox_id, c.org_id) or c.db.scalar(select(Mailbox).where(Mailbox.organization_id == c.org_id, Mailbox.adapter == "fake").limit(1))
    if m is None:
        raise ValidationFailed("There is no demo mailbox")
    mid = inbox.simulate(c.db, c.org_id, m, kind=body.kind, item=optional_scoped(c.db, CampaignItem, body.item_id, c.org_id), text=body.text, from_address=body.from_address)
    return c.done({"message_id": mid})


@router.get("/threads", response_model=PageOut(Thread))
def threads(state: str | None = None, unread: bool | None = None, classification: str | None = None, assignee_id: uuid.UUID | None = None, unassigned: bool = False, page: PageArgs = Depends(), c: Ctx = View):
    stmt = select(Thread).where(Thread.organization_id == c.org_id)
    if state:
        stmt = stmt.where(Thread.state == state)
    if unread is not None:
        stmt = stmt.where(Thread.unread == unread)
    if classification:
        stmt = stmt.where(Thread.classification == classification)
    if assignee_id:
        stmt = stmt.where(Thread.assignee_id == assignee_id)
    if unassigned:
        stmt = stmt.where(Thread.assignee_id.is_(None))
    people = names(c)
    return c.page(stmt.order_by(Thread.last_message_at.desc(), Thread.id), page.page, page.size, lambda t: to_dict(t, company=c.db.get(Company, t.company_id).name if t.company_id else None, assignee=people.get(t.assignee_id),
                  messages=c.db.scalar(select(func.count()).select_from(InboundMessage).where(InboundMessage.thread_id == t.id))))


@router.get("/threads/{tid}", response_model=Out(Thread))
def thread(tid: uuid.UUID, c: Ctx = View):
    t = get_scoped(c.db, Thread, tid, c.org_id)
    out = None
    if t.item_id:
        i = c.db.get(CampaignItem, t.item_id)
        d = c.db.get(Draft, i.draft_id)
        rev = c.db.scalar(select(DraftRevision).where(DraftRevision.draft_id == d.id, DraftRevision.number == i.revision))
        out = _item(c, i, body=rev.body)
    sent = c.db.scalars(select(CampaignItem).where(CampaignItem.organization_id == c.org_id, CampaignItem.company_id == t.company_id, CampaignItem.accepted_at.is_not(None))).all() if t.state == "review" else []
    return to_dict(t, company=c.db.get(Company, t.company_id).name if t.company_id else None, messages=[to_dict(m) for m in c.db.scalars(select(InboundMessage).where(InboundMessage.thread_id == t.id).order_by(InboundMessage.received_at))], outgoing=out,
                   replies=[_draft(c, d) for d in c.db.scalars(select(Draft).where(Draft.organization_id == c.org_id, Draft.reply_to_message_id.in_(select(InboundMessage.id).where(InboundMessage.thread_id == t.id))))], link_candidates=[_item(c, i) for i in sent])


class ThreadPatch(Body):
    unread: bool | None = None
    state: Literal["open", "handled", "unrelated"] | None = None
    assignee_id: uuid.UUID | None = None


@router.patch("/threads/{tid}", response_model=Out(Thread))
def edit_thread(tid: uuid.UUID, body: ThreadPatch, c: Ctx = Inbox):
    t = get_scoped(c.db, Thread, tid, c.org_id)
    data = body.model_dump(exclude_unset=True)
    _user(c, data.get("assignee_id"))
    if t.state == "review" and data.get("state") == "open":
        raise ValidationFailed("Link the message to an outgoing one, or mark it as unrelated")
    for k, v in data.items():
        setattr(t, k, v)
    if body.state in ("handled", "unrelated"):
        from sqlalchemy import update

        from ..db.base import utcnow
        from ..models import Task
        c.db.execute(update(Task).where(Task.organization_id == c.org_id, Task.subject_type == "Thread", Task.subject_id == t.id, Task.status == "open").values(status="done", completed_at=utcnow()))
    if set(data) - {"unread"}:
        audit(c.db, c.org_id, c.user.id, "thread.update", t, detail=data)
    return c.done(t)


class LinkIn(Body):
    item_id: uuid.UUID


@router.post("/threads/{tid}/link", response_model=Out(Thread))
def link(tid: uuid.UUID, body: LinkIn, c: Ctx = Inbox):
    return c.done(inbox.link_thread(c.db, get_scoped(c.db, Thread, tid, c.org_id), body.item_id, c.user.id))


class LabelIn(Body):
    label: str


@router.post("/inbound/{mid}/classify", response_model=Out(InboundMessage))
def classify(mid: uuid.UUID, body: LabelIn, c: Ctx = Inbox):
    return c.done(inbox.reclassify(c.db, get_scoped(c.db, InboundMessage, mid, c.org_id), body.label, c.user.id))
