from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import Field
from sqlalchemy import select

from ..core import permissions as P
from ..core.errors import Conflict, NotFound
from ..db.base import utcnow
from ..models import Company, Draft, Membership, Note, Notification, Opportunity, OpportunityParty, Product, Project, Requirement, Rfq, SavedView, StageEvent, Task, Thread, User
from ..services import crm
from ..services.common import audit, check_version, get_scoped, optional_scoped, to_dict
from ..services.search_index import index, unindex
from .deps import Body, Ctx, ListOut, Out, PageArgs, PageOut, order, scoped

router = APIRouter(tags=["crm"])
View, Edit = Depends(scoped(P.VIEW)), Depends(scoped(P.CRM))
SUBJECTS: dict[str, Any] = {"company": Company, "opportunity": Opportunity, "project": Project, "product": Product, "rfq": Rfq, "thread": Thread}


def _user(c: Ctx, uid) -> None:
    if uid and not c.db.scalar(select(Membership.id).where(Membership.user_id == uid, Membership.organization_id == c.org_id)):
        raise NotFound("User not found")


def names(c: Ctx) -> dict:
    return dict(c.db.execute(select(User.id, User.display_name).where(User.workspace_id == c.user.workspace_id)).all())


class Party(Body):
    company_id: uuid.UUID
    product_id: uuid.UUID | None = None
    role: Literal["buyer", "supplier"] = "buyer"


class OpportunityIn(Body):
    title: str = Field(min_length=3, max_length=200)
    parties: list[Party] = Field(min_length=1, max_length=20)
    project_id: uuid.UUID | None = None
    assignee_id: uuid.UUID | None = None
    origin: Literal["manual", "match", "existing-relationship"] = "manual"
    stage: Literal["discovered", "needs-review", "qualified"] = "needs-review"
    value_amount: Decimal | None = Field(None, ge=0, allow_inf_nan=False)
    currency: str | None = Field(None, pattern="^[A-Z]{3}$")
    next_action: str | None = None
    next_action_due: date | None = None
    tags: list[str] = []


def _row(c: Ctx, o: Opportunity) -> dict:
    parties = c.db.execute(select(OpportunityParty, Company.name, Product.name).join(Company, Company.id == OpportunityParty.company_id).join(Product, Product.id == OpportunityParty.product_id, isouter=True).where(OpportunityParty.opportunity_id == o.id)).all()
    return to_dict(o, parties=[to_dict(p, company=cn, product=pn) for p, cn, pn in parties], allowed_stages=sorted(crm.STAGE_MATRIX[o.stage], key=crm.STAGES.index))


@router.get("/opportunities", response_model=PageOut(Opportunity))
def list_opportunities(q: str | None = None, stage: str | None = None, assignee_id: uuid.UUID | None = None, company_id: uuid.UUID | None = None, country: str | None = None, category: str | None = None, due_before: date | None = None, sort: str | None = None,
                       page: PageArgs = Depends(), c: Ctx = View):
    stmt = select(Opportunity).where(Opportunity.organization_id == c.org_id)
    if q:
        stmt = stmt.where(Opportunity.title.icontains(q, autoescape=True))
    if stage:
        stmt = stmt.where(Opportunity.stage == stage)
    if assignee_id:
        stmt = stmt.where(Opportunity.assignee_id == assignee_id)
    if due_before:
        stmt = stmt.where(Opportunity.next_action_due <= due_before)
    if company_id or country or category:
        sub = select(OpportunityParty.opportunity_id).join(Company, Company.id == OpportunityParty.company_id)
        if company_id:
            sub = sub.where(Company.id == company_id)
        if country:
            sub = sub.where(Company.country == country)
        if category:
            sub = sub.where(Company.product_tags.contains([category]))
        stmt = stmt.where(Opportunity.id.in_(sub))
    cols = {"title": Opportunity.title, "due": Opportunity.next_action_due, "activity": Opportunity.last_activity_at, "stage": Opportunity.stage}
    return c.page(stmt.order_by(*order(Opportunity, sort, cols, Opportunity.last_activity_at.desc())), page.page, page.size, lambda o: _row(c, o))


@router.get("/opportunities/stages")
def stages(c: Ctx = View):
    return {"stages": crm.STAGES, "transitions": {k: sorted(v, key=crm.STAGES.index) for k, v in crm.STAGE_MATRIX.items()}, "needs_reason": sorted(crm.NEEDS_REASON)}


@router.post("/opportunities", status_code=201, response_model=Out(Opportunity))
def add_opportunity(body: OpportunityIn, c: Ctx = Edit):
    optional_scoped(c.db, Project, body.project_id, c.org_id)
    _user(c, body.assignee_id)
    data = body.model_dump(exclude={"parties"})
    o = crm.create(c.db, c.org_id, c.user.id, parties=[p.model_dump() for p in body.parties], **{**data, "assignee_id": body.assignee_id or c.user.id})
    c.db.commit()
    return _row(c, o)


@router.get("/opportunities/{oid}", response_model=Out(Opportunity))
def get_opportunity(oid: uuid.UUID, c: Ctx = View):
    o, people = get_scoped(c.db, Opportunity, oid, c.org_id), names(c)
    own = {"organization_id": c.org_id}
    q = lambda m, *w: c.db.scalars(select(m).filter_by(**own).where(*w).order_by(m.created_at.desc())).all()  # noqa: E731
    return {**_row(c, o), "history": [to_dict(e, actor=people.get(e.actor_id, "System")) for e in q(StageEvent, StageEvent.opportunity_id == o.id)],
            "notes": [to_dict(n, author=people.get(n.author_id)) for n in q(Note, Note.subject_type == "opportunity", Note.subject_id == o.id)], "tasks": [to_dict(t) for t in q(Task, Task.subject_type == "Opportunity", Task.subject_id == o.id)],
            "drafts": [to_dict(d) for d in q(Draft, Draft.opportunity_id == o.id)], "threads": [to_dict(t) for t in q(Thread, Thread.opportunity_id == o.id)], "requirements": [to_dict(r) for r in q(Requirement, Requirement.opportunity_id == o.id)],
            "rfqs": [to_dict(r) for r in q(Rfq, Rfq.opportunity_id == o.id)]}


class OpportunityPatch(Body):
    title: str | None = Field(None, min_length=3, max_length=200)
    assignee_id: uuid.UUID | None = None
    value_amount: Decimal | None = Field(None, ge=0, allow_inf_nan=False)
    currency: str | None = Field(None, pattern="^[A-Z]{3}$")
    next_action: str | None = None
    next_action_due: date | None = None
    tags: list[str] | None = None
    needs_attention: bool | None = None
    version: int


@router.patch("/opportunities/{oid}", response_model=Out(Opportunity))
def edit_opportunity(oid: uuid.UUID, body: OpportunityPatch, c: Ctx = Edit):
    o = get_scoped(c.db, Opportunity, oid, c.org_id, lock=True)
    check_version(o, body.version)
    data = body.model_dump(exclude_unset=True, exclude={"version"})
    _user(c, data.get("assignee_id"))
    for k, v in data.items():
        if v is not None or k not in ("title", "tags", "needs_attention"):
            setattr(o, k, v)
    o.version, o.last_activity_at = o.version + 1, utcnow()
    audit(c.db, c.org_id, c.user.id, "opportunity.update", o, detail=data)
    c.db.commit()
    return _row(c, o)


class Move(Body):
    to: str
    reason: str | None = Field(None, max_length=1000)
    version: int | None = None


@router.post("/opportunities/{oid}/transition", response_model=Out(Opportunity))
def transition(oid: uuid.UUID, body: Move, c: Ctx = Edit):
    o = get_scoped(c.db, Opportunity, oid, c.org_id, lock=True)
    check_version(o, body.version)
    crm.move(c.db, o, body.to, actor_id=c.user.id, reason=body.reason)
    c.db.commit()
    return _row(c, o)


# ---- Notes, tasks, notifications, saved views ------------------------------------------------------------------------------
class NoteIn(Body):
    subject_type: Literal["company", "opportunity", "project", "product", "rfq", "thread"]
    subject_id: uuid.UUID
    body: str = Field(min_length=1, max_length=8000)


@router.get("/notes", response_model=PageOut(Note))
def list_notes(subject_type: str, subject_id: uuid.UUID, page: PageArgs = Depends(), c: Ctx = View):
    people = names(c)
    return c.page(select(Note).where(Note.organization_id == c.org_id, Note.subject_type == subject_type, Note.subject_id == subject_id).order_by(Note.created_at.desc()), page.page, page.size, lambda n: to_dict(n, author=people.get(n.author_id)))


@router.post("/notes", status_code=201, response_model=Out(Note))
def add_note(body: NoteIn, c: Ctx = Edit):
    subject = get_scoped(c.db, SUBJECTS[body.subject_type], body.subject_id, c.org_id)
    n = Note(organization_id=c.org_id, author_id=c.user.id, **body.model_dump())
    c.db.add(n)
    c.db.flush()
    title = getattr(subject, "name", None) or getattr(subject, "title", None) or getattr(subject, "subject", "")
    path = {"company": "companies", "opportunity": "crm", "project": "projects", "product": "products", "rfq": "rfqs", "thread": "inbox"}[body.subject_type]
    index(c.db, c.org_id, "note", n.id, title=f"Note on {title}", body=n.body, link=f"/{path}/{subject.id}", company_id=subject.id if body.subject_type == "company" else None)
    return c.done(n)


@router.delete("/notes/{nid}", status_code=204)
def delete_note(nid: uuid.UUID, c: Ctx = Edit):
    n = get_scoped(c.db, Note, nid, c.org_id)
    if n.author_id != c.user.id and P.ADMIN not in c.permissions:
        raise Conflict("Only the author can delete this note", "not_author")
    unindex(c.db, "note", n.id)
    audit(c.db, c.org_id, c.user.id, "note.delete", n)
    c.db.delete(n)
    c.done()


class TaskIn(Body):
    title: str = Field(min_length=3, max_length=300)
    kind: str = Field("general", max_length=40)
    detail: str | None = None
    due_at: datetime | None = None
    assignee_id: uuid.UUID | None = None
    subject_type: Literal["Company", "Opportunity", "Project", "Rfq", "Thread"] | None = None
    subject_id: uuid.UUID | None = None


class TaskPatch(Body):
    title: str | None = Field(None, min_length=3, max_length=300)
    status: Literal["open", "done", "cancelled"] | None = None
    due_at: datetime | None = None
    assignee_id: uuid.UUID | None = None


@router.get("/tasks", response_model=PageOut(Task))
def list_tasks(status: str = "open", kind: str | None = None, assignee_id: uuid.UUID | None = None, overdue: bool = False, page: PageArgs = Depends(), c: Ctx = View):
    stmt = select(Task).where(Task.organization_id == c.org_id, Task.status == status)
    if kind:
        stmt = stmt.where(Task.kind == kind)
    if assignee_id:
        stmt = stmt.where(Task.assignee_id == assignee_id)
    if overdue:
        stmt = stmt.where(Task.due_at < utcnow())
    people = names(c)
    return c.page(stmt.order_by(Task.due_at.asc().nulls_last(), Task.created_at, Task.id), page.page, page.size, lambda t: to_dict(t, assignee=people.get(t.assignee_id)))


@router.post("/tasks", status_code=201, response_model=Out(Task))
def add_task(body: TaskIn, c: Ctx = Edit):
    _user(c, body.assignee_id)
    if body.subject_type:
        get_scoped(c.db, SUBJECTS[body.subject_type.lower()], body.subject_id, c.org_id)
    t = Task(organization_id=c.org_id, created_by=c.user.id, **body.model_dump())
    c.db.add(t)
    c.db.flush()
    return c.done(t)


@router.patch("/tasks/{tid}", response_model=Out(Task))
def edit_task(tid: uuid.UUID, body: TaskPatch, c: Ctx = Edit):
    t = get_scoped(c.db, Task, tid, c.org_id)
    data = body.model_dump(exclude_unset=True)
    _user(c, data.get("assignee_id"))
    for k, v in data.items():
        setattr(t, k, v)
    if body.status:
        t.completed_at = utcnow() if body.status != "open" else None
    audit(c.db, c.org_id, c.user.id, "task.update", t, detail=data)
    return c.done(t)


@router.get("/notifications", response_model=PageOut(Notification))
def notifications(unread: bool = False, page: PageArgs = Depends(), c: Ctx = View):
    stmt = select(Notification).where(Notification.organization_id == c.org_id)
    if unread:
        stmt = stmt.where(Notification.read_at.is_(None))
    return c.page(stmt.order_by(Notification.created_at.desc()), page.page, page.size)


@router.post("/notifications/read", status_code=204)
def read_notifications(c: Ctx = Edit):
    from sqlalchemy import update
    c.db.execute(update(Notification).where(Notification.organization_id == c.org_id, Notification.read_at.is_(None)).values(read_at=utcnow()))
    c.done()


class ViewIn(Body):
    page: str = Field(max_length=60)
    name: str = Field(min_length=1, max_length=80)
    params: str = Field(max_length=2000)


@router.get("/saved-views", response_model=ListOut(SavedView))
def saved_views(page: str = Query(max_length=60), c: Ctx = View):
    return [to_dict(v) for v in c.db.scalars(select(SavedView).where(SavedView.organization_id == c.org_id, SavedView.user_id == c.user.id, SavedView.page == page).order_by(SavedView.name))]


@router.post("/saved-views", status_code=201, response_model=Out(SavedView))
def save_view(body: ViewIn, c: Ctx = View):
    v = SavedView(organization_id=c.org_id, user_id=c.user.id, **body.model_dump())
    c.db.add(v)
    c.db.flush()
    return c.done(v)


@router.delete("/saved-views/{vid}", status_code=204)
def delete_view(vid: uuid.UUID, c: Ctx = View):
    v = c.db.scalar(select(SavedView).where(SavedView.id == vid, SavedView.user_id == c.user.id, SavedView.organization_id == c.org_id))
    if v is None:
        raise NotFound("View not found")
    c.db.delete(v)
    c.done()
