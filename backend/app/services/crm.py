from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.errors import InvalidTransition, ValidationFailed
from ..db.base import utcnow
from ..models import Company, Opportunity, OpportunityParty, Product, StageEvent
from .common import audit, get_scoped, optional_scoped

STAGES = ["discovered", "needs-review", "qualified", "research-only", "outreach-planned", "authorized-draft", "awaiting-response", "responded",
          "requirements", "sourcing", "quotation-received", "negotiation", "won", "lost", "on-hold", "disqualified"]
CLOSED = {"won", "lost", "disqualified"}
_EXIT = {"lost", "on-hold", "disqualified"}
STAGE_MATRIX: dict[str, set[str]] = {
    "discovered": {"needs-review", "qualified", "research-only"} | _EXIT,
    "needs-review": {"qualified", "research-only"} | _EXIT,
    "qualified": {"research-only", "outreach-planned", "responded", "requirements", "sourcing"} | _EXIT,
    "research-only": {"needs-review", "qualified", "responded"} | _EXIT,
    "outreach-planned": {"authorized-draft", "research-only", "qualified", "responded"} | _EXIT,
    "authorized-draft": {"awaiting-response", "outreach-planned", "research-only", "responded"} | _EXIT,
    "awaiting-response": {"responded", "research-only"} | _EXIT,
    "responded": {"requirements", "sourcing", "quotation-received", "negotiation", "awaiting-response"} | _EXIT,
    "requirements": {"sourcing", "responded", "negotiation"} | _EXIT,
    "sourcing": {"quotation-received", "requirements"} | _EXIT,
    "quotation-received": {"negotiation", "sourcing"} | _EXIT,
    "negotiation": {"won", "sourcing", "quotation-received"} | _EXIT,
    "on-hold": {"needs-review", "qualified", "responded", "requirements", "sourcing", "negotiation", "lost", "disqualified"},
    "won": {"negotiation"}, "lost": {"needs-review"}, "disqualified": {"needs-review"},
}
# Stages an automatic event may set. Commercial outcomes always need a person.
AUTOMATIC = {"outreach-planned", "authorized-draft", "awaiting-response", "responded"}
NEEDS_REASON = {"lost", "disqualified", "on-hold", "research-only", "won"}


def create(db: Session, org_id, actor_id, *, title: str, parties: list[dict], origin: str = "manual", stage: str = "needs-review", **fields) -> Opportunity:
    if not parties:
        raise ValidationFailed("Choose at least one company")
    optional_scoped(db, Company, None, org_id)
    o = Opportunity(organization_id=org_id, title=title, stage=stage, origin=origin, last_activity_at=utcnow(), **fields)
    db.add(o)
    db.flush()
    seen = set()
    for p in parties:
        company = get_scoped(db, Company, p["company_id"], org_id)
        product = optional_scoped(db, Product, p.get("product_id"), org_id)
        key = (company.id, product.id if product else None)
        if key in seen:
            continue
        seen.add(key)
        db.add(OpportunityParty(organization_id=org_id, opportunity_id=o.id, company_id=company.id, product_id=key[1], role=p.get("role") or "buyer"))
    db.add(StageEvent(organization_id=org_id, opportunity_id=o.id, from_stage=None, to_stage=stage, actor_id=actor_id))
    audit(db, org_id, actor_id, "opportunity.create", o)
    db.flush()
    return o


def move(db: Session, o: Opportunity, to: str, *, actor_id=None, reason: str | None = None, automatic_ref: str | None = None) -> bool:
    if to not in STAGES:
        raise ValidationFailed(f"Unknown stage '{to}'")
    if o.stage == to:
        return False
    if to not in STAGE_MATRIX[o.stage]:
        raise InvalidTransition(f"Cannot move from '{o.stage}' to '{to}'", details={"from": o.stage, "allowed": sorted(STAGE_MATRIX[o.stage])})
    if actor_id is None and to not in AUTOMATIC:
        raise InvalidTransition("Only a person can set this stage")
    if actor_id is not None and to in NEEDS_REASON and not (reason or "").strip():
        raise ValidationFailed(f"Give a reason for '{to}'", fields={"reason": "Required"})
    db.add(StageEvent(organization_id=o.organization_id, opportunity_id=o.id, from_stage=o.stage, to_stage=to, reason=reason, actor_id=actor_id, automatic_ref=automatic_ref))
    audit(db, o.organization_id, actor_id, "opportunity.stage", o, detail={"from": o.stage, "to": to, "ref": automatic_ref}, reason=reason)
    o.stage, o.last_activity_at = to, utcnow()
    o.version += 1
    db.flush()
    return True


def move_if_allowed(db: Session, o: Opportunity | None, to: str, ref: str) -> None:
    """Used by automatic events: never forces a transition and never touches a closed deal's outcome."""
    if o is not None and o.stage != to and to in STAGE_MATRIX[o.stage] and to in AUTOMATIC:
        move(db, o, to, automatic_ref=ref)


def open_for_company(db: Session, org_id, company_id) -> Opportunity | None:
    return db.scalar(select(Opportunity).join(OpportunityParty, OpportunityParty.opportunity_id == Opportunity.id)
                     .where(Opportunity.organization_id == org_id, OpportunityParty.company_id == company_id, Opportunity.stage.not_in(CLOSED))
                     .order_by(Opportunity.last_activity_at.desc()).limit(1))


def soon(days: int = 1):
    return utcnow() + timedelta(days=days)
