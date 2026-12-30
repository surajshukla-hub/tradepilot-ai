from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.config import get_settings
from ..core.errors import Conflict, ValidationFailed
from ..db.base import utcnow
from ..models import Document, ProductCategory, Project, ProjectRevision, Requirement, ResearchPlan, ResearchRun, SearchQuery
from . import ai, budgets, jobs
from .common import audit, check_version, optional_scoped, to_dict
from .textutil import domain_of, normalize_country, normalize_url, sha

MODES = Literal["buyer-first", "supplier-first", "exploration", "network-expansion", "rfq-sourcing", "catalogue-to-market"]


class Criteria(BaseModel):
    model_config = ConfigDict(extra="forbid")
    categories: list[str] = []
    product_terms: list[str] = Field([], max_length=20)
    origin_country: str | None = None
    countries: list[str] = Field([], max_length=30)
    excluded_countries: list[str] = []
    regions: list[str] = []
    languages: list[str] = ["en"]
    target_role: Literal["buyer", "supplier"] = "buyer"
    business_types: list[str] = []
    channels: list[str] = []
    specs: dict[str, str] = {}
    max_moq: str | None = None
    max_price: str | None = None
    currency: str | None = Field(None, pattern="^[A-Z]{3}$")
    required_certifications: list[str] = []
    delivery: str | None = None
    keywords: list[str] = Field([], max_length=30)
    negative_keywords: list[str] = []
    excluded_domains: list[str] = []
    seed_urls: list[str] = Field([], max_length=50)
    allowed_sources: list[Literal["search", "seed_urls"]] = ["search", "seed_urls"]
    require_country: bool = True
    require_role: bool = True
    require_product: bool = False
    require_moq: bool = False
    exclude_consumer_only: bool = True
    assumptions: str | None = None

    @field_validator("countries", "excluded_countries")
    @classmethod
    def _countries(cls, v):
        out = []
        for c in v:
            code = normalize_country(c)
            if not code:
                raise ValueError(f"Unknown country '{c}'")
            out.append(code)
        return list(dict.fromkeys(out))

    @field_validator("excluded_domains")
    @classmethod
    def _domains(cls, v):
        return [domain_of(d) for d in v if d.strip()]

    @field_validator("seed_urls")
    @classmethod
    def _urls(cls, v):
        try:
            return list(dict.fromkeys(normalize_url(u) for u in v if u.strip()))
        except ValidationFailed as exc:
            raise ValueError(exc.message) from exc

    @field_validator("max_moq", "max_price", mode="before")
    @classmethod
    def _numbers(cls, v):
        from decimal import Decimal, InvalidOperation
        if v in (None, ""):
            return None
        try:
            d = Decimal(str(v))
        except InvalidOperation as exc:
            raise ValueError("Must be a number") from exc
        if not d.is_finite() or d < 0:
            raise ValueError("Must be zero or more")
        return format(d, "f")


class Limits(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_leads: int = Field(25, ge=1)
    max_queries: int = Field(8, ge=1)
    max_pages: int = Field(40, ge=1)
    max_ai_requests: int = Field(60, ge=0)
    max_ai_tokens: int = Field(200_000, ge=0)

    def clamped(self) -> dict:
        s = get_settings()
        return {k: min(v, getattr(s, k)) for k, v in self.model_dump().items()}


def _snapshot(p: Project) -> dict:
    return to_dict(p, exclude={"created_at", "updated_at"})


def _check_links(db: Session, org_id, data: dict) -> None:
    optional_scoped(db, Requirement, data.get("requirement_id"), org_id)
    optional_scoped(db, Document, data.get("document_id"), org_id)
    slugs = set(db.scalars(select(ProductCategory.slug).where(ProductCategory.organization_id == org_id)))
    missing = [c for c in (data.get("criteria") or {}).get("categories", []) if c not in slugs]
    if missing:
        raise ValidationFailed(f"Unknown product category: {', '.join(missing)}", fields={"categories": "Unknown category"})


def create(db: Session, org_id, actor_id, data: dict) -> Project:
    _check_links(db, org_id, data)
    if data["mode"] == "rfq-sourcing" and not data.get("requirement_id"):
        raise ValidationFailed("An RFQ-driven project needs a buyer requirement", fields={"requirement_id": "Required"})
    p = Project(organization_id=org_id, created_by=actor_id, **data)
    db.add(p)
    db.flush()
    db.add(ProjectRevision(project_id=p.id, number=1, snapshot=_snapshot(p), actor_id=actor_id))
    audit(db, org_id, actor_id, "project.create", p, detail={"mode": p.mode})
    return p


def update(db: Session, p: Project, actor_id, changes: dict, expected_version: int | None) -> Project:
    check_version(p, expected_version)
    _check_links(db, p.organization_id, changes)
    for k, v in changes.items():
        setattr(p, k, v)
    p.version += 1
    db.flush()
    db.add(ProjectRevision(project_id=p.id, number=p.version, snapshot=_snapshot(p), actor_id=actor_id))
    audit(db, p.organization_id, actor_id, "project.update", p, detail={"fields": sorted(changes)})
    return p


def propose_plan(db: Session, p: Project, actor_id) -> ResearchPlan:
    limits = p.limits
    cats = db.scalars(select(ProductCategory).where(ProductCategory.organization_id == p.organization_id,
                                                    ProductCategory.slug.in_(p.criteria.get("categories") or [""]))).all()
    terms = list(dict.fromkeys([*p.criteria.get("product_terms", []), *p.criteria.get("keywords", [])]))
    data = {"objective": p.objective, "categories": [{"slug": c.slug, "name": c.name, "keywords": c.keywords} for c in cats],
            "product_terms": terms, "countries": p.criteria.get("countries"), "languages": p.criteria.get("languages"),
            "target_role": p.criteria.get("target_role"), "business_types": p.criteria.get("business_types"),
            "max_queries": limits["max_queries"]}
    result = ai.run_task(p.organization_id, "query_plan", data)
    queries = clean_queries(result.data["queries"], limits["max_queries"])
    pages = min(limits["max_pages"], limits["max_leads"] * 3)
    plan = ResearchPlan(organization_id=p.organization_id, project_id=p.id, project_version=p.version, generated_by=ai.revision(result), queries=queries,
                        summary={"notes": result.data["notes"] + result.notes, "seed_urls": len(p.criteria.get("seed_urls", [])),
                                 "estimate": {"queries": len(queries), "pages_at_most": pages, "ai_requests_at_most": min(limits["max_ai_requests"], pages)},
                                 "coverage_note": "Results depend on the search provider's index. A run is a sample and never a complete list of a market."})
    db.add(plan)
    db.flush()
    audit(db, p.organization_id, actor_id, "plan.propose", plan)
    return plan


def clean_queries(items: list[dict], cap: int) -> list[dict]:
    out, seen = [], set()
    for q in items:
        text = " ".join(str(q.get("text", "")).split())[:200]
        key = (text.lower(), q.get("country"))
        if len(text) < 3 or key in seen:
            continue
        seen.add(key)
        out.append({"text": text, "language": q.get("language") or None, "country": normalize_country(q.get("country")), "purpose": str(q.get("purpose") or "")[:200]})
    if len(out) > cap:
        raise ValidationFailed(f"The plan has {len(out)} queries; this project allows {cap}", "too_many_queries")
    return out


def edit_plan(db: Session, plan: ResearchPlan, actor_id, queries: list[dict]) -> ResearchPlan:
    if plan.status != "proposed":
        raise Conflict("Only a proposed plan can be edited", "invalid_transition")
    p = db.get(Project, plan.project_id)
    plan.queries = clean_queries(queries, p.limits["max_queries"])
    plan.summary = {**plan.summary, "estimate": {**plan.summary.get("estimate", {}), "queries": len(plan.queries)}}
    audit(db, plan.organization_id, actor_id, "plan.edit", plan)
    return plan


def approve_plan(db: Session, plan: ResearchPlan, actor_id) -> ResearchPlan:
    p = db.get(Project, plan.project_id)
    if plan.status != "proposed":
        raise Conflict("This plan is not waiting for approval", "invalid_transition")
    if plan.project_version != p.version:
        raise Conflict("The project changed after this plan was made. Create a new plan.", "stale_plan")
    if not plan.queries and not p.criteria.get("seed_urls"):
        raise ValidationFailed("The plan needs at least one query or website address")
    for old in db.scalars(select(ResearchPlan).where(ResearchPlan.project_id == p.id, ResearchPlan.status == "approved")):
        old.status = "superseded"
    plan.status, plan.approved_by, plan.approved_at = "approved", actor_id, utcnow()
    audit(db, plan.organization_id, actor_id, "plan.approve", plan)
    return plan


def start_run(db: Session, p: Project, actor_id, *, trigger: str = "manual") -> ResearchRun:
    from .integrations import search_provider

    db.refresh(p, with_for_update=True)
    if p.status != "active":
        raise Conflict("The project is not active", "project_inactive")
    plan = db.scalar(select(ResearchPlan).where(ResearchPlan.project_id == p.id, ResearchPlan.status == "approved").order_by(ResearchPlan.created_at.desc()))
    if plan is None or plan.project_version != p.version:
        raise Conflict("Approve a research plan for the current version of the project first", "plan_required")
    if db.scalar(select(ResearchRun.id).where(ResearchRun.project_id == p.id, ResearchRun.state.in_(
            ("queued", "planning", "discovering", "fetching", "extracting", "consolidating", "qualifying", "paused")))):
        raise Conflict("A run of this project is already active", "run_active")
    use_search = bool(plan.queries) and "search" in p.criteria.get("allowed_sources", ["search"])
    provider = search_provider(db, p.organization_id) if use_search else None
    adapter = provider.name if provider else None
    policy = None
    from .assessment import policy_for
    policy = policy_for(db, p)
    run = ResearchRun(organization_id=p.organization_id, project_id=p.id, plan_id=plan.id, trigger=trigger, created_by=actor_id,
                      snapshot={"project": _snapshot(p), "queries": plan.queries if use_search else [], "limits": p.limits, "app_version": "1.0.0",
                                "search_adapter": adapter, "keep_results": provider.may_store if provider else True, "scoring": {"name": policy.name, "version": policy.version}, "mode": get_settings().app_mode},
                      counts={})
    db.add(run)
    db.flush()
    budgets.set_run_limits(db, p.organization_id, run.id, {"queries": p.limits["max_queries"], "pages": p.limits["max_pages"],
                                                           "ai_requests": p.limits["max_ai_requests"], "ai_tokens": p.limits["max_ai_tokens"]})
    for i, q in enumerate(run.snapshot["queries"]):  # stored before anything is executed
        db.add(SearchQuery(run_id=run.id, ordinal=i, query_hash=sha(f"{q['text'].lower()}|{q['country']}|{q['language']}"), **q))
    jobs.enqueue(db, p.organization_id, "research.run", {"run_id": str(run.id)}, key=f"run:{run.id}:0", requested_by=actor_id)
    audit(db, p.organization_id, actor_id, "run.start", run, detail={"trigger": trigger})
    return run
