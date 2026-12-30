from __future__ import annotations

import re

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..core.errors import ValidationFailed
from ..core.security import canonical_hash
from ..models import (
    Assessment,
    Claim,
    ClaimEvidence,
    Company,
    CompanyOffer,
    ContactChannel,
    Product,
    ProductCategory,
    Project,
    ProjectCompany,
    Requirement,
    ScoringPolicy,
)
from . import scoring
from .common import audit, get_scoped, jsonable

HARD_STATES = ("disputed", "unknown")


def policy_for(db: Session, project: Project) -> ScoringPolicy:
    if project.scoring_policy_id:
        return get_scoped(db, ScoringPolicy, project.scoring_policy_id, project.organization_id)
    policy = db.scalar(select(ScoringPolicy).where(ScoringPolicy.organization_id == project.organization_id, ScoringPolicy.active)
                       .order_by(ScoringPolicy.version.desc()))
    if policy is None:
        policy = ScoringPolicy(organization_id=project.organization_id, name="Default", version=1, weights=scoring.DEFAULT_WEIGHTS)
        db.add(policy)
        db.flush()
    return policy


def number(value) -> str | None:
    m = re.search(r"\d+(?:\.\d+)?", str(value or "").replace(",", ""))
    return m.group(0) if m else None


def company_facts(db: Session, company: Company, criteria: dict) -> dict:
    """Current, undisputed claims plus the best matching product offer."""
    claims = db.scalars(select(Claim).where(Claim.organization_id == company.organization_id, Claim.subject_type == "company",
                                            Claim.subject_id == company.id, Claim.is_current)).all()
    refs: dict[str, list[str]] = {}
    links = db.execute(select(ClaimEvidence).where(ClaimEvidence.claim_id.in_([c.id for c in claims]))).scalars().all()
    by_claim: dict = {}
    for link in links:
        by_claim.setdefault(link.claim_id, []).append(str(link.evidence_id))
    facts: dict = {"categories": None, "country": None, "role": None, "business_type": None, "consumer_only": False, "moq": None,
                   "certifications": [], "specs": {}, "price": None, "price_currency": None, "confidence": {}, "refs": refs}
    names = {"product_category": "categories", "certification": "certifications"}
    for c in claims:
        if c.state in HARD_STATES:
            continue
        key, value = names.get(c.field, c.field), c.value.get("v")
        if c.field == "product_category":
            facts["categories"] = sorted({*(facts["categories"] or []), value})
        elif c.field == "certification":
            facts["certifications"] = sorted({*facts["certifications"], value})
        elif c.field == "consumer_only":
            facts["consumer_only"] = value == "true"
        elif c.field == "moq":
            facts["moq"] = number(value)
        elif c.field in ("country", "role", "business_type"):
            facts[c.field] = value
        else:
            continue
        refs.setdefault(key, []).extend(by_claim.get(c.id, []))
        facts["confidence"][key] = max(float(c.confidence), facts["confidence"].get(key, 0))
    # Manually maintained columns count when no claim exists (imported or hand-entered records).
    for field in ("country", "role", "business_type"):
        if facts[field] is None and getattr(company, field) not in (None, "unknown") and not any(c.field == field for c in claims):
            facts[field] = getattr(company, field)
            facts["confidence"][field] = 0.5
    wanted = set(criteria.get("categories") or [])
    rows = db.execute(select(Product, ProductCategory.slug, CompanyOffer).join(ProductCategory, ProductCategory.id == Product.category_id, isouter=True)
                      .join(CompanyOffer, CompanyOffer.product_id == Product.id, isouter=True)
                      .where(Product.supplier_id == company.id, Product.approval == "approved").order_by(Product.name)).all()
    best = next((r for r in rows if r[1] in wanted), None)
    if rows:
        facts["categories"] = sorted({*(facts["categories"] or []), *[r[1] for r in rows if r[1]]}) or None
        facts["confidence"].setdefault("categories", 0.9)
    if best:
        facts["specs"] = best[0].attributes
        if best[2]:
            facts["moq"] = jsonable(best[2].moq) or facts["moq"]
            facts["price"], facts["price_currency"] = jsonable(best[2].unit_price), best[2].currency
    return facts


def effective_criteria(db: Session, project: Project) -> dict:
    """RFQ projects score against the linked requirement revision."""
    criteria = dict(project.criteria)
    if project.requirement_id:
        req = get_scoped(db, Requirement, project.requirement_id, project.organization_id)
        attrs = req.data.get("attributes", [])
        criteria["specs"] = {**{a["name"]: a["value"] for a in attrs if a.get("level") == "required" and a.get("value")}, **(criteria.get("specs") or {})}
        if req.data.get("quantity") and not criteria.get("max_moq"):
            criteria["max_moq"] = req.data["quantity"]
        if req.data.get("certifications"):
            criteria["required_certifications"] = req.data["certifications"]
    return criteria


def assess(db: Session, project: Project, company: Company, *, run_id=None, explain: str | None = None) -> Assessment:
    policy = policy_for(db, project)
    criteria = effective_criteria(db, project)
    facts = company_facts(db, company, criteria)
    result = scoring.score(criteria, facts, policy.weights)
    channels = db.scalars(select(ContactChannel).where(ContactChannel.company_id == company.id)).all()
    input_hash = canonical_hash({"criteria": criteria, "facts": facts, "weights": policy.weights, "algorithm": scoring.ALGORITHM})
    old = db.scalar(select(Assessment).where(Assessment.project_id == project.id, Assessment.company_id == company.id, Assessment.is_current))
    if old and old.input_hash == input_hash:
        old.contact_quality = scoring.contact_quality(channels)
        return old
    db.execute(update(Assessment).where(Assessment.project_id == project.id, Assessment.company_id == company.id).values(is_current=False))
    a = Assessment(organization_id=project.organization_id, project_id=project.id, company_id=company.id, run_id=run_id, policy_id=policy.id,
                   policy_version=policy.version, algorithm=result["algorithm"], input_hash=input_hash, score=result["score"],
                   known_weight=result["known_weight"], evidence_confidence=result["evidence_confidence"],
                   contact_quality=scoring.contact_quality(channels), hard_fail=result["hard_fail"], hard_checks=result["hard_checks"],
                   criteria=result["criteria"], questions=result["questions"], explanation=explain)
    if old and old.override_score is not None:  # a person's decision survives recalculation, with its reason
        a.override_score, a.override_reason, a.override_by = old.override_score, old.override_reason, old.override_by
    db.add(a)
    link = db.scalar(select(ProjectCompany).where(ProjectCompany.project_id == project.id, ProjectCompany.company_id == company.id))
    if link is None:
        link = ProjectCompany(organization_id=project.organization_id, project_id=project.id, company_id=company.id, first_run_id=run_id)
        db.add(link)
    link.last_run_id = run_id or link.last_run_id
    failed = [h for h in result["hard_checks"] if h["state"] == "failed"]
    if link.state in (None, "candidate", "excluded"):
        link.state = "excluded" if failed else "candidate"
        link.reason = "; ".join(f"{h['rule']}: {h['detail']}" for h in failed) or None
    db.flush()
    return a


def override(db: Session, a: Assessment, value, reason: str, actor_id) -> Assessment:
    if not reason or len(reason.strip()) < 5:
        raise ValidationFailed("Give a reason for the override", fields={"reason": "Required"})
    if value is not None and not 0 <= value <= 100:
        raise ValidationFailed("The score must be between 0 and 100")
    before = a.override_score
    a.override_score, a.override_reason, a.override_by = value, reason, actor_id
    audit(db, a.organization_id, actor_id, "assessment.override", a, detail={"calculated": a.score, "before": before, "after": value}, reason=reason)
    return a
