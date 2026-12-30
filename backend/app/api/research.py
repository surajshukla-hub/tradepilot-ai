"""Projects, plans, runs, companies, evidence, assessments."""
from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import Field
from sqlalchemy import func, or_, select

from ..core import permissions as P
from ..core.errors import Conflict, NotFound, ValidationFailed
from ..models import (
    Assessment,
    Claim,
    Company,
    CompanyAlias,
    CompanyMergeEvent,
    CompanyOffer,
    CompanyRelationship,
    ContactChannel,
    DuplicateSuggestion,
    EvidenceItem,
    MarketStatistic,
    Note,
    Opportunity,
    OpportunityParty,
    Product,
    Project,
    ProjectCompany,
    ProjectRevision,
    Quote,
    ResearchPlan,
    ResearchRun,
    Rfq,
    RunItem,
    SearchQuery,
    SendingIdentity,
    Source,
    Task,
    Thread,
)
from ..services import assessment, companies, discovery, evidence, policy, projects
from ..services.common import audit, check_version, get_scoped, to_dict
from ..services.textutil import normalize_country, normalize_url
from .deps import Body, Ctx, Out, PageArgs, PageOut, order, scoped

router = APIRouter(tags=["research"])
View, Edit = Depends(scoped(P.VIEW)), Depends(scoped(P.RESEARCH))


class ProjectIn(Body):
    title: str = Field(min_length=3, max_length=200)
    mode: projects.MODES
    objective: str = Field("", max_length=4000)
    criteria: projects.Criteria = projects.Criteria()
    limits: projects.Limits = projects.Limits()
    requirement_id: uuid.UUID | None = None
    document_id: uuid.UUID | None = None
    is_template: bool = False
    notes: str | None = None


class ProjectPatch(Body):
    title: str | None = Field(None, min_length=3, max_length=200)
    mode: projects.MODES | None = None
    objective: str | None = None
    criteria: projects.Criteria | None = None
    limits: projects.Limits | None = None
    requirement_id: uuid.UUID | None = None
    document_id: uuid.UUID | None = None
    status: Literal["active", "paused", "archived"] | None = None
    notes: str | None = None
    version: int


def _values(body) -> dict:
    data = body.model_dump(exclude_unset=isinstance(body, ProjectPatch), exclude={"version"})
    data = {k: v for k, v in data.items() if v is not None or k in ("notes", "requirement_id", "document_id")}
    if body.limits is not None:
        data["limits"] = body.limits.clamped()
    return data


@router.get("/projects", response_model=PageOut(Project))
def list_projects(q: str | None = None, mode: str | None = None, status: str | None = None, sort: str | None = None, page: PageArgs = Depends(), c: Ctx = View):
    stmt = select(Project).where(Project.organization_id == c.org_id)
    if q:
        stmt = stmt.where(Project.title.icontains(q, autoescape=True))
    if mode:
        stmt = stmt.where(Project.mode == mode)
    stmt = stmt.where(Project.status == status) if status else stmt.where(Project.status != "archived")

    def render(p):
        run = c.db.scalar(select(ResearchRun).where(ResearchRun.project_id == p.id).order_by(ResearchRun.created_at.desc()).limit(1))
        n = c.db.scalar(select(func.count()).select_from(ProjectCompany).where(ProjectCompany.project_id == p.id))
        return to_dict(p, companies=n, last_run_state=run.state if run else None, last_run_at=run.created_at if run else None)
    return c.page(stmt.order_by(*order(Project, sort, {"title": Project.title, "updated": Project.updated_at}, Project.updated_at.desc())), page.page, page.size, render)


@router.post("/projects", status_code=201, response_model=Out(Project))
def create_project(body: ProjectIn, c: Ctx = Edit):
    return c.done(projects.create(c.db, c.org_id, c.user.id, _values(body)))


@router.get("/projects/{pid}", response_model=Out(Project))
def get_project(pid: uuid.UUID, c: Ctx = View):
    p = get_scoped(c.db, Project, pid, c.org_id)
    plan = c.db.scalar(select(ResearchPlan).where(ResearchPlan.project_id == p.id, ResearchPlan.status != "superseded").order_by(ResearchPlan.created_at.desc()).limit(1))
    states = dict(c.db.execute(select(ProjectCompany.state, func.count()).where(ProjectCompany.project_id == p.id).group_by(ProjectCompany.state)).all())
    return to_dict(p, plan=to_dict(plan) if plan else None, company_states=states)


@router.patch("/projects/{pid}", response_model=Out(Project))
def patch_project(pid: uuid.UUID, body: ProjectPatch, c: Ctx = Edit):
    p = get_scoped(c.db, Project, pid, c.org_id, lock=True)
    return c.done(projects.update(c.db, p, c.user.id, _values(body), body.version))


@router.post("/projects/{pid}/duplicate", status_code=201, response_model=Out(Project))
def duplicate_project(pid: uuid.UUID, c: Ctx = Edit):
    p = get_scoped(c.db, Project, pid, c.org_id)
    return c.done(projects.create(c.db, c.org_id, c.user.id, {"title": f"{p.title} (copy)"[:200], "mode": p.mode, "objective": p.objective, "criteria": p.criteria, "limits": p.limits, "requirement_id": p.requirement_id, "document_id": p.document_id, "notes": p.notes}))


@router.get("/projects/{pid}/revisions")
def project_revisions(pid: uuid.UUID, c: Ctx = View):
    p = get_scoped(c.db, Project, pid, c.org_id)
    return [{"number": r.number, "created_at": r.created_at, "snapshot": r.snapshot} for r in c.db.scalars(select(ProjectRevision).where(ProjectRevision.project_id == p.id).order_by(ProjectRevision.number.desc()))]


@router.post("/projects/{pid}/plan", status_code=201, response_model=Out(ResearchPlan))
def make_plan(pid: uuid.UUID, c: Ctx = Edit):
    p = get_scoped(c.db, Project, pid, c.org_id)
    return c.done(projects.propose_plan(c.db, p, c.user.id))


class PlanQuery(Body):
    text: str = Field(min_length=3, max_length=200)
    language: str | None = Field(None, max_length=5)
    country: str | None = Field(None, max_length=40)
    purpose: str | None = Field(None, max_length=200)


class PlanPatch(Body):
    queries: list[PlanQuery]


@router.patch("/plans/{plan_id}", response_model=Out(ResearchPlan))
def patch_plan(plan_id: uuid.UUID, body: PlanPatch, c: Ctx = Edit):
    return c.done(projects.edit_plan(c.db, get_scoped(c.db, ResearchPlan, plan_id, c.org_id, lock=True), c.user.id, [q.model_dump() for q in body.queries]))


@router.post("/plans/{plan_id}/approve", response_model=Out(ResearchPlan))
def approve_plan(plan_id: uuid.UUID, c: Ctx = Edit):
    return c.done(projects.approve_plan(c.db, get_scoped(c.db, ResearchPlan, plan_id, c.org_id, lock=True), c.user.id))


@router.post("/projects/{pid}/runs", status_code=202, response_model=Out(ResearchRun))
def start_run(pid: uuid.UUID, c: Ctx = Edit):
    return c.done(projects.start_run(c.db, get_scoped(c.db, Project, pid, c.org_id), c.user.id))


@router.get("/runs", response_model=PageOut(ResearchRun))
def list_runs(project_id: uuid.UUID | None = None, page: PageArgs = Depends(), c: Ctx = View):
    stmt = select(ResearchRun).where(ResearchRun.organization_id == c.org_id)
    if project_id:
        stmt = stmt.where(ResearchRun.project_id == project_id)
    return c.page(stmt.order_by(ResearchRun.created_at.desc()), page.page, page.size, lambda r: to_dict(r, exclude={"snapshot"}))


@router.get("/runs/{rid}", response_model=Out(ResearchRun))
def get_run(rid: uuid.UUID, c: Ctx = View):
    from ..models import Budget
    r = get_scoped(c.db, ResearchRun, rid, c.org_id)
    budget = c.db.scalars(select(Budget).where(Budget.organization_id == c.org_id, Budget.scope == f"run:{r.id}").order_by(Budget.metric))
    states = dict(c.db.execute(select(RunItem.state, func.count()).where(RunItem.run_id == r.id).group_by(RunItem.state)).all())
    return to_dict(r, queries=[to_dict(q) for q in c.db.scalars(select(SearchQuery).where(SearchQuery.run_id == r.id).order_by(SearchQuery.ordinal))], item_states=states,
                   budget=[{"metric": b.metric, "used": b.used, "reserved": b.reserved, "limit": b.limit} for b in budget])


@router.get("/runs/{rid}/items", response_model=PageOut(RunItem))
def run_items(rid: uuid.UUID, state: str | None = None, page: PageArgs = Depends(), c: Ctx = View):
    r = get_scoped(c.db, ResearchRun, rid, c.org_id)
    stmt = select(RunItem).where(RunItem.run_id == r.id)
    if state:
        stmt = stmt.where(RunItem.state == state)
    return c.page(stmt.order_by(RunItem.state, RunItem.rank, RunItem.id), page.page, page.size)


@router.post("/runs/{rid}/{action}", response_model=Out(ResearchRun))
def control_run(rid: uuid.UUID, action: Literal["pause", "resume", "cancel", "retry"], c: Ctx = Edit):
    return c.done(discovery.control(c.db, get_scoped(c.db, ResearchRun, rid, c.org_id), action, c.user.id))


# ---- Companies in a project ------------------------------------------------------------------------------------------
def _assessment(a: Assessment | None) -> dict | None:
    return to_dict(a, effective_score=a.override_score if a.override_score is not None else a.score) if a else None


@router.get("/projects/{pid}/companies")
def project_companies(pid: uuid.UUID, state: str | None = None, page: PageArgs = Depends(), c: Ctx = View):
    p = get_scoped(c.db, Project, pid, c.org_id)
    stmt = select(ProjectCompany).join(Assessment, (Assessment.project_id == ProjectCompany.project_id) & (Assessment.company_id == ProjectCompany.company_id) & Assessment.is_current, isouter=True).where(ProjectCompany.project_id == p.id)
    if state:
        stmt = stmt.where(ProjectCompany.state == state)

    def render(link):
        a = c.db.scalar(select(Assessment).where(Assessment.project_id == p.id, Assessment.company_id == link.company_id, Assessment.is_current))
        return to_dict(link, company=to_dict(c.db.get(Company, link.company_id)), assessment=_assessment(a))
    return c.page(stmt.order_by(func.coalesce(Assessment.override_score, Assessment.score).desc().nulls_last(), ProjectCompany.id), page.page, page.size, render)


class LinkState(Body):
    state: Literal["candidate", "shortlisted", "accepted", "rejected", "excluded"]
    reason: str | None = None


@router.post("/projects/{pid}/companies/{cid}", response_model=Out(ProjectCompany))
def set_link(pid: uuid.UUID, cid: uuid.UUID, body: LinkState, c: Ctx = Edit):
    p, company = get_scoped(c.db, Project, pid, c.org_id), get_scoped(c.db, Company, cid, c.org_id)
    link = c.db.scalar(select(ProjectCompany).where(ProjectCompany.project_id == p.id, ProjectCompany.company_id == company.id))
    if link is None:
        assessment.assess(c.db, p, company)
        link = c.db.scalar(select(ProjectCompany).where(ProjectCompany.project_id == p.id, ProjectCompany.company_id == company.id))
    if body.state in ("rejected", "excluded") and not body.reason:
        raise ValidationFailed("Give a reason", fields={"reason": "Required"})
    before, link.state, link.reason = link.state, body.state, body.reason
    audit(c.db, c.org_id, c.user.id, "project_company.state", link, detail={"before": before, "after": body.state}, reason=body.reason)
    return c.done(link)


@router.post("/projects/{pid}/assessments")
def reassess(pid: uuid.UUID, c: Ctx = Edit):
    """Recalculate every company of the project with the current criteria and scoring version."""
    p = get_scoped(c.db, Project, pid, c.org_id)
    ids = c.db.scalars(select(ProjectCompany.company_id).join(Company, Company.id == ProjectCompany.company_id).where(ProjectCompany.project_id == p.id, Company.status == "active").limit(1000)).all()
    for cid in ids:
        assessment.assess(c.db, p, c.db.get(Company, cid))
    audit(c.db, c.org_id, c.user.id, "project.reassess", p, detail={"companies": len(ids)})
    return c.done({"assessed": len(ids)})


@router.post("/projects/{pid}/match")
def match_known(pid: uuid.UUID, c: Ctx = Edit):
    """Assess companies already in the workspace that share a product category with the project."""
    p = get_scoped(c.db, Project, pid, c.org_id)
    cats = p.criteria.get("categories") or []
    if not cats:
        raise ValidationFailed("The project needs at least one product category")
    found = c.db.scalars(select(Company).where(Company.organization_id == c.org_id, Company.status == "active", or_(*[Company.product_tags.contains([x]) for x in cats],
                         Company.id.in_(select(Product.supplier_id).where(Product.organization_id == c.org_id, Product.approval == "approved")))).limit(500)).all()
    for company in found:
        assessment.assess(c.db, p, company)
    audit(c.db, c.org_id, c.user.id, "project.match", p, detail={"companies": len(found)})
    return c.done({"assessed": len(found)})


@router.get("/projects/{pid}/compare")
def compare(pid: uuid.UUID, ids: list[uuid.UUID] = Query(min_length=2, max_length=6), c: Ctx = View):
    p, out = get_scoped(c.db, Project, pid, c.org_id), []
    for cid in ids:
        company = get_scoped(c.db, Company, cid, c.org_id)
        a = c.db.scalar(select(Assessment).where(Assessment.project_id == p.id, Assessment.company_id == cid, Assessment.is_current))
        out.append({"company": to_dict(company), "assessment": _assessment(a), "claims": evidence.claims_for(c.db, c.org_id, "company", cid), "offers": _offers(c, cid),
                    "notes": [to_dict(n) for n in c.db.scalars(select(Note).where(Note.organization_id == c.org_id, Note.subject_type == "company", Note.subject_id == cid).order_by(Note.created_at.desc()).limit(3))]})
    return out


class OverrideIn(Body):
    score: Decimal | None = Field(None, ge=0, le=100)
    reason: str


@router.post("/assessments/{aid}/override", response_model=Out(Assessment))
def override(aid: uuid.UUID, body: OverrideIn, c: Ctx = Edit):
    a = assessment.override(c.db, get_scoped(c.db, Assessment, aid, c.org_id), body.score, body.reason, c.user.id)
    c.db.commit()
    return _assessment(a)


# ---- Companies ----------------------------------------------------------------------------------------------------------
@router.get("/companies", response_model=PageOut(Company))
def list_companies(q: str | None = Query(None, max_length=200), country: str | None = None, role: str | None = None, category: str | None = None, tag: str | None = None, owner_id: uuid.UUID | None = None, status: str = "active", sort: str | None = None,
                   page: PageArgs = Depends(), c: Ctx = View):
    stmt = select(Company).where(Company.organization_id == c.org_id, Company.status == status)
    if q:
        stmt = stmt.where(or_(Company.name.icontains(q, autoescape=True), Company.domain.icontains(q, autoescape=True), Company.description.icontains(q, autoescape=True),
                              Company.id.in_(select(CompanyAlias.company_id).where(CompanyAlias.name.icontains(q, autoescape=True)))))
    if country:
        stmt = stmt.where(Company.country.is_(None) if country == "unknown" else Company.country == country)
    if role:
        stmt = stmt.where(Company.role == role)
    if category:
        stmt = stmt.where(Company.product_tags.contains([category]))
    if tag:
        stmt = stmt.where(Company.tags.contains([tag]))
    if owner_id:
        stmt = stmt.where(Company.owner_id == owner_id)
    return c.page(stmt.order_by(*order(Company, sort, {"name": Company.name, "country": Company.country, "updated": Company.updated_at}, Company.name)), page.page, page.size)


class CompanyIn(Body):
    name: str = Field(min_length=2, max_length=200)
    website: str | None = None
    country: str | None = None
    city: str | None = None
    registration_id: str | None = None
    role: Literal["buyer", "supplier", "both", "unknown"] = "unknown"
    business_type: str | None = None
    product_tags: list[str] = []
    note: str | None = None


@router.post("/companies", status_code=201, response_model=Out(Company))
def add_company(body: CompanyIn, c: Ctx = Edit):
    if body.country and not normalize_country(body.country):
        raise ValidationFailed("Unknown country", fields={"country": "Unknown"})
    from ..core.config import get_settings
    company, created = companies.create_or_get(c.db, c.org_id, name=body.name, website=normalize_url(body.website) if body.website else None, country=body.country, city=body.city, registration_id=body.registration_id, synthetic=get_settings().is_demo)
    if not created:
        raise Conflict(f"This company is already recorded as {company.name}", "duplicate_company", details={"company_id": str(company.id)})
    for field, value in (("country", company.country), ("role", body.role if body.role != "unknown" else None), ("business_type", body.business_type), *[("product_category", t) for t in body.product_tags]):
        if value:
            evidence.record_claim(c.db, c.org_id, "company", company.id, field, value, state="user-entered assumption", evidence=[], confidence=0.6, method="manual", reviewer_id=c.user.id)
    companies.refresh_from_claims(c.db, c.org_id, company.id)
    if body.note:
        c.db.add(Note(organization_id=c.org_id, subject_type="company", subject_id=company.id, body=body.note, author_id=c.user.id))
    audit(c.db, c.org_id, c.user.id, "company.create", company)
    return c.done(company)


def _offers(c: Ctx, cid) -> list[dict]:
    return [to_dict(o, product=p.name) for o, p in c.db.execute(select(CompanyOffer, Product).join(Product, Product.id == CompanyOffer.product_id).where(CompanyOffer.company_id == cid, CompanyOffer.organization_id == c.org_id))]


@router.get("/companies/{cid}", response_model=Out(Company))
def get_company(cid: uuid.UUID, history: bool = False, c: Ctx = View):
    co = get_scoped(c.db, Company, cid, c.org_id)
    identity = c.db.scalar(select(SendingIdentity).where(SendingIdentity.organization_id == c.org_id, SendingIdentity.status == "verified").order_by(SendingIdentity.created_at).limit(1))
    channels = []
    for ch in c.db.scalars(select(ContactChannel).where(ContactChannel.company_id == co.id, ContactChannel.organization_id == c.org_id).order_by(ContactChannel.created_at)):
        purposes = {x: policy.eligibility(c.db, c.org_id, ch, x, identity.id if identity else None) for x in ("buyer_inquiry", "supplier_inquiry", "product_offer", "rfq")}
        channels.append(to_dict(ch, eligibility=purposes))
    links = c.db.execute(select(ProjectCompany, Project).join(Project, Project.id == ProjectCompany.project_id).where(ProjectCompany.company_id == co.id)).all()
    rel = c.db.scalars(select(CompanyRelationship).where(or_(CompanyRelationship.from_company_id == co.id, CompanyRelationship.to_company_id == co.id))).all()
    name = lambda i: c.db.get(Company, i).name  # noqa: E731
    merges = c.db.scalars(select(CompanyMergeEvent).where(CompanyMergeEvent.survivor_id == co.id, CompanyMergeEvent.undone_at.is_(None))).all()
    return to_dict(co, aliases=list(c.db.scalars(select(CompanyAlias.name).where(CompanyAlias.company_id == co.id))), claims=evidence.claims_for(c.db, c.org_id, "company", co.id, history=history), channels=channels, offers=_offers(c, co.id),
                   projects=[{"project_id": str(p.id), "title": p.title, "state": lk.state, "reason": lk.reason, "changes": lk.changes, "assessment": _assessment(c.db.scalar(select(Assessment).where(Assessment.project_id == p.id, Assessment.company_id == co.id, Assessment.is_current)))} for lk, p in links],
                   relationships=[to_dict(r, from_name=name(r.from_company_id), to_name=name(r.to_company_id)) for r in rel], merges=[to_dict(m, exclude={"moved", "before"}, absorbed_name=m.before["absorbed"]["name"]) for m in merges],
                   opportunities=[to_dict(o) for o in c.db.scalars(select(Opportunity).where(Opportunity.id.in_(select(OpportunityParty.opportunity_id).where(OpportunityParty.company_id == co.id))))],
                   threads=[to_dict(t) for t in c.db.scalars(select(Thread).where(Thread.company_id == co.id, Thread.organization_id == c.org_id).order_by(Thread.last_message_at.desc()).limit(20))],
                   quotes=[to_dict(q, rfq=title) for q, title in c.db.execute(select(Quote, Rfq.title).join(Rfq, Rfq.id == Quote.rfq_id).where(Quote.company_id == co.id))],
                   tasks=[to_dict(t) for t in c.db.scalars(select(Task).where(Task.organization_id == c.org_id, Task.subject_type == "Company", Task.subject_id == co.id, Task.status == "open"))])


class CompanyPatch(Body):
    name: str | None = Field(None, min_length=2, max_length=200)
    city: str | None = None
    tags: list[str] | None = None
    owner_id: uuid.UUID | None = None
    status: Literal["active", "archived"] | None = None
    facts: dict[Literal["country", "role", "business_type", "description", "registration_id"], str] | None = None  # recorded as user-confirmed claims
    version: int


@router.patch("/companies/{cid}", response_model=Out(Company))
def patch_company(cid: uuid.UUID, body: CompanyPatch, c: Ctx = Edit):
    co = get_scoped(c.db, Company, cid, c.org_id, lock=True)
    check_version(co, body.version)
    if co.status == "merged":
        raise Conflict("This record was merged into another one", "already_merged")
    if body.owner_id:
        from ..models import Membership
        if not c.db.scalar(select(Membership.id).where(Membership.user_id == body.owner_id, Membership.organization_id == c.org_id)):
            raise NotFound("User not found")
    data = body.model_dump(exclude_unset=True, exclude={"version", "facts"})
    if data.get("name") and data["name"] != co.name:
        companies.add_alias(c.db, co, co.name)
        co.normalized_name = companies.normalize_name(data["name"])
    for k, v in data.items():
        setattr(co, k, v)
    for field, value in (body.facts or {}).items():
        if field == "country":
            value = normalize_country(value) or ""
            if not value:
                raise ValidationFailed("Unknown country", fields={"country": "Unknown"})
        if field == "role" and value not in ("buyer", "supplier", "both"):
            raise ValidationFailed("Role must be buyer, supplier or both", fields={"role": "Invalid"})
        evidence.record_claim(c.db, c.org_id, "company", co.id, field, value, state="user-confirmed", evidence=[], confidence=1, method="manual", reviewer_id=c.user.id)
    companies.refresh_from_claims(c.db, c.org_id, co.id)
    co.version += 1
    audit(c.db, c.org_id, c.user.id, "company.update", co, detail=body.model_dump(exclude_unset=True))
    return c.done(co)


class ChannelIn(Body):
    kind: Literal["email", "phone", "form"] = "email"
    address: str = Field(min_length=3, max_length=320)
    label: str | None = None
    publication_context: str = Field(min_length=5, max_length=500)
    published_purpose: Literal["procurement", "sales", "general", "support", "privacy", "jobs", "unknown"] = "unknown"
    holder_type: Literal["organizational", "individual", "uncertain"] = "uncertain"


@router.post("/companies/{cid}/channels", status_code=201, response_model=Out(ContactChannel))
def add_channel(cid: uuid.UUID, body: ChannelIn, c: Ctx = Edit):
    co = get_scoped(c.db, Company, cid, c.org_id)
    ch = companies.add_channel(c.db, c.org_id, co, kind=body.kind, address=body.address, label=body.label, context=body.publication_context, purpose=body.published_purpose, holder_type=body.holder_type)
    audit(c.db, c.org_id, c.user.id, "channel.add", ch)
    return c.done(ch)


class ChannelPatch(Body):
    holder_type: Literal["organizational", "individual", "uncertain"] | None = None
    published_purpose: Literal["procurement", "sales", "general", "support", "privacy", "jobs", "unknown"] | None = None
    verification: Literal["published-by-company", "operator-verified", "unknown", "invalid"] | None = None
    status: Literal["active", "invalid"] | None = None


@router.patch("/channels/{chid}", response_model=Out(ContactChannel))
def patch_channel(chid: uuid.UUID, body: ChannelPatch, c: Ctx = Depends(scoped(P.APPROVE))):
    ch = get_scoped(c.db, ContactChannel, chid, c.org_id)
    if ch.status == "erased":
        raise Conflict("This address was erased after a privacy request", "erased_address")
    before = {k: getattr(ch, k) for k in body.model_fields_set}
    for k, v in body.model_dump(exclude_none=True).items():
        setattr(ch, k, v)
    audit(c.db, c.org_id, c.user.id, "channel.update", ch, detail={"before": before, "after": body.model_dump(exclude_none=True)})
    return c.done(ch)


class RelationshipIn(Body):
    to_company_id: uuid.UUID
    kind: Literal["parent", "subsidiary", "distributor-of", "supplier-of", "unknown"]
    basis: str = Field(min_length=5, max_length=1000)


@router.post("/companies/{cid}/relationships", status_code=201, response_model=Out(CompanyRelationship))
def add_relationship(cid: uuid.UUID, body: RelationshipIn, c: Ctx = Edit):
    a, b = get_scoped(c.db, Company, cid, c.org_id), get_scoped(c.db, Company, body.to_company_id, c.org_id)
    if a.id == b.id:
        raise ValidationFailed("Choose a different company")
    r = CompanyRelationship(organization_id=c.org_id, from_company_id=a.id, to_company_id=b.id, kind=body.kind, basis=body.basis, confirmed_by=c.user.id)
    c.db.add(r)
    c.db.flush()
    audit(c.db, c.org_id, c.user.id, "company.relationship", r)
    return c.done(r)


@router.get("/duplicates")
def duplicates(state: str = "open", page: PageArgs = Depends(), c: Ctx = View):
    return c.page(select(DuplicateSuggestion).where(DuplicateSuggestion.organization_id == c.org_id, DuplicateSuggestion.state == state).order_by(DuplicateSuggestion.similarity.desc(), DuplicateSuggestion.id), page.page, page.size,
                  lambda s: to_dict(s, a=to_dict(c.db.get(Company, s.company_a_id)), b=to_dict(c.db.get(Company, s.company_b_id))))


@router.post("/duplicates/{sid}/distinct", status_code=204)
def distinct(sid: uuid.UUID, c: Ctx = Edit):
    companies.mark_distinct(c.db, c.org_id, sid, c.user.id)
    c.done()


class MergeIn(Body):
    survivor_id: uuid.UUID
    absorbed_id: uuid.UUID
    reason: str = Field(min_length=3, max_length=500)


@router.post("/companies/merge", response_model=Out(Company))
def merge(body: MergeIn, c: Ctx = Edit):
    return c.done(companies.merge(c.db, c.org_id, body.survivor_id, body.absorbed_id, c.user.id, body.reason))


@router.post("/merges/{mid}/undo", response_model=Out(Company))
def undo(mid: uuid.UUID, c: Ctx = Edit):
    return c.done(companies.undo_merge(c.db, c.org_id, mid, c.user.id))


# ---- Evidence --------------------------------------------------------------------------------------------------------------
@router.get("/sources", response_model=PageOut(Source))
def sources(status: str | None = None, kind: str | None = None, page: PageArgs = Depends(), c: Ctx = View):
    stmt = select(Source).where(Source.organization_id == c.org_id)
    if status:
        stmt = stmt.where(Source.status == status)
    if kind:
        stmt = stmt.where(Source.kind == kind)
    stale = evidence.stale_before(c.org.settings)
    return c.page(stmt.order_by(Source.retrieved_at.desc(), Source.id), page.page, page.size, lambda s: to_dict(s, stale=s.retrieved_at < stale))


@router.get("/sources/{sid}", response_model=Out(Source))
def source(sid: uuid.UUID, c: Ctx = View):
    s = get_scoped(c.db, Source, sid, c.org_id)
    return to_dict(s, stale=s.retrieved_at < evidence.stale_before(c.org.settings), excerpts=[to_dict(e) for e in c.db.scalars(select(EvidenceItem).where(EvidenceItem.source_id == s.id).order_by(EvidenceItem.location))])


class ClaimReview(Body):
    action: Literal["confirm", "dispute", "retire"]
    notes: str | None = Field(None, max_length=2000)


@router.get("/claims", response_model=PageOut(Claim))
def claims(state: str | None = None, field: str | None = None, page: PageArgs = Depends(), c: Ctx = View):
    stmt = select(Claim).where(Claim.organization_id == c.org_id, Claim.is_current)
    if state:
        stmt = stmt.where(Claim.state == state)
    if field:
        stmt = stmt.where(Claim.field == field)
    return c.page(stmt.order_by(Claim.updated_at.desc(), Claim.id), page.page, page.size, lambda x: to_dict(x, value=x.value.get("v")))


@router.post("/claims/{claim_id}/review", response_model=Out(Claim))
def review_claim(claim_id: uuid.UUID, body: ClaimReview, c: Ctx = Edit) -> Any:
    return c.done(evidence.review_claim(c.db, get_scoped(c.db, Claim, claim_id, c.org_id), body.action, c.user.id, notes=body.notes))


# ---- Imported market statistics ----------------------------------------------------------------------------------------------
class StatIn(Body):
    period: str = Field(min_length=4, max_length=20)
    reporter_country: str
    partner_country: str | None = None
    commodity_code: str = Field(min_length=2, max_length=12, pattern=r"^\d[\d.]*$")
    flow: Literal["import", "export"]
    value: Decimal = Field(ge=0, allow_inf_nan=False)
    unit: str = Field(min_length=1, max_length=30)
    source: str = Field(min_length=5, max_length=500)
    definition: str | None = None


@router.get("/market-statistics", response_model=PageOut(MarketStatistic))
def stats(commodity_code: str | None = None, page: PageArgs = Depends(), c: Ctx = View):
    stmt = select(MarketStatistic).where(MarketStatistic.organization_id == c.org_id)
    if commodity_code:
        stmt = stmt.where(MarketStatistic.commodity_code == commodity_code)
    return c.page(stmt.order_by(MarketStatistic.period.desc(), MarketStatistic.id), page.page, page.size)


@router.post("/market-statistics", status_code=201, response_model=Out(MarketStatistic))
def add_stat(body: StatIn, c: Ctx = Edit):
    data = body.model_dump()
    for k in ("reporter_country", "partner_country"):
        if data[k]:
            data[k] = normalize_country(data[k])
            if not data[k]:
                raise ValidationFailed("Unknown country", fields={k: "Unknown"})
    m = MarketStatistic(organization_id=c.org_id, **data)
    c.db.add(m)
    c.db.flush()
    audit(c.db, c.org_id, c.user.id, "statistic.add", m)
    return c.done(m)


@router.delete("/market-statistics/{sid}", status_code=204)
def delete_stat(sid: uuid.UUID, c: Ctx = Edit):
    m = get_scoped(c.db, MarketStatistic, sid, c.org_id)
    audit(c.db, c.org_id, c.user.id, "statistic.delete", m, detail={"source": m.source})
    c.db.delete(m)
    c.done()


