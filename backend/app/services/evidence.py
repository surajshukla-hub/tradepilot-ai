"""Sources, excerpts and claims. A claim always says how it is known and points to its excerpts."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.errors import ValidationFailed
from ..db.base import utcnow
from ..models import CLAIM_STATES, Claim, ClaimEvidence, EvidenceItem, Source
from .common import audit, ensure_task, to_dict
from .search_index import index
from .textutil import domain_of, sha

MULTI = {"product_category", "certification", "related_company"}  # several values can be true at once
HUMAN = {"user-confirmed", "user-entered assumption"}


def add_evidence(db: Session, org_id, source: Source, excerpt: str, location: str | None, *, company_id=None,
                 link: str | None = None) -> EvidenceItem:
    excerpt = excerpt.strip()[:900]
    checksum = sha(excerpt)
    item = db.scalar(select(EvidenceItem).where(EvidenceItem.source_id == source.id, EvidenceItem.checksum == checksum))
    if item is None:
        item = EvidenceItem(organization_id=org_id, source_id=source.id, excerpt=excerpt, location=location, checksum=checksum)
        db.add(item)
        db.flush()
        index(db, org_id, "evidence", item.id, title=source.title or source.url or "Source", body=excerpt, company_id=company_id,
              link=link or (f"/companies/{company_id}" if company_id else "/knowledge"), dated=source.retrieved_at)
    return item


def record_claim(db: Session, org_id, subject_type: str, subject_id, field: str, value, *, state: str, evidence: list[EvidenceItem],
                 confidence: float = 0.5, method: str, model_revision: str | None = None, original_text: str | None = None,
                 unit: str | None = None, reviewer_id=None) -> tuple[Claim, str]:
    """Returns (claim, change) with change in new|confirmed|changed|disputed.

    Human-confirmed values are never overwritten: contradicting evidence is stored as disputed for review.
    """
    if state not in CLAIM_STATES:
        raise ValidationFailed(f"Unknown claim state '{state}'")
    if state in ("observed", "company-reported", "model-inferred") and not evidence:
        raise ValidationFailed("A sourced claim needs at least one piece of evidence", "missing_evidence")
    now = utcnow()
    current = list(db.scalars(select(Claim).where(Claim.organization_id == org_id, Claim.subject_type == subject_type,
                                                  Claim.subject_id == subject_id, Claim.field == field, Claim.is_current)))
    same = next((c for c in current if c.value.get("v") == value), None)
    if same is not None:
        same.last_verified_at = now
        if state in HUMAN:
            same.state, same.reviewer_id, same.confidence = state, reviewer_id, Decimal(1)
        else:
            same.confidence = max(same.confidence, Decimal(str(round(confidence, 3))))
        _link(db, same, evidence)
        return same, "confirmed"
    change, revision = "new", 1
    rivals = [] if field in MULTI else current
    if rivals:
        revision = max(c.revision for c in rivals) + 1
        source_ids = {e.source_id for e in evidence}
        if state in HUMAN:
            for c in rivals:
                c.is_current = False
            change = "changed"
        elif any(c.state in HUMAN for c in rivals) or not _same_origin(db, rivals, source_ids):
            state, change = "disputed", "disputed"
            for c in rivals:
                if c.state not in HUMAN:
                    c.state = "disputed"
        else:  # the same page now says something else: keep the old value as history
            for c in rivals:
                c.is_current = False
            change = "changed"
    claim = Claim(organization_id=org_id, subject_type=subject_type, subject_id=subject_id, field=field, value={"v": value},
                  original_text=original_text, unit=unit, state=state, confidence=Decimal(str(round(confidence, 3))), method=method,
                  model_revision=model_revision, revision=revision, last_verified_at=now, reviewer_id=reviewer_id)
    db.add(claim)
    db.flush()
    _link(db, claim, evidence)
    return claim, change


def _same_origin(db: Session, rivals: list[Claim], source_ids: set) -> bool:
    """True when old and new evidence come from the same website (a refresh), so it is a change and not a conflict."""
    if not source_ids:
        return False
    hosts = lambda urls: {domain_of(u) for u in urls if u}  # noqa: E731
    new_urls = hosts(db.scalars(select(Source.url).where(Source.id.in_(source_ids))))
    old_urls = hosts(db.scalars(select(Source.url).join(EvidenceItem, EvidenceItem.source_id == Source.id)
                              .join(ClaimEvidence, ClaimEvidence.evidence_id == EvidenceItem.id)
                              .where(ClaimEvidence.claim_id.in_([c.id for c in rivals]))))
    return bool(new_urls & old_urls)


def _link(db: Session, claim: Claim, evidence: list[EvidenceItem]) -> None:
    have = set(db.scalars(select(ClaimEvidence.evidence_id).where(ClaimEvidence.claim_id == claim.id)))
    for e in evidence:
        if e.id not in have:
            db.add(ClaimEvidence(claim_id=claim.id, evidence_id=e.id))
            have.add(e.id)
    db.flush()


def review_claim(db: Session, claim: Claim, action: str, actor_id, *, value=None, notes: str | None = None) -> Claim:
    from .companies import refresh_from_claims

    before = {"state": claim.state, "value": claim.value}
    if action == "confirm":
        claim.state, claim.confidence = "user-confirmed", Decimal(1)
        if claim.field not in MULTI:
            for other in db.scalars(select(Claim).where(Claim.subject_type == claim.subject_type, Claim.subject_id == claim.subject_id,
                                                        Claim.field == claim.field, Claim.is_current, Claim.id != claim.id)):
                other.is_current = False
    elif action == "dispute":
        claim.state, claim.confidence = "disputed", Decimal(0)
    elif action == "retire":
        claim.is_current = False
    else:
        raise ValidationFailed("Unknown review action")
    claim.reviewer_id, claim.reviewer_notes, claim.last_verified_at = actor_id, notes, utcnow()
    audit(db, claim.organization_id, actor_id, f"claim.{action}", claim, detail={"before": before, "field": claim.field}, reason=notes)
    db.flush()
    if claim.subject_type == "company":
        refresh_from_claims(db, claim.organization_id, claim.subject_id)
    return claim


def claims_for(db: Session, org_id, subject_type: str, subject_id, *, history: bool = False) -> list[dict]:
    stmt = select(Claim).where(Claim.organization_id == org_id, Claim.subject_type == subject_type, Claim.subject_id == subject_id)
    if not history:
        stmt = stmt.where(Claim.is_current)
    claims = list(db.scalars(stmt.order_by(Claim.field, Claim.created_at)))
    rows = db.execute(select(ClaimEvidence.claim_id, EvidenceItem, Source).join(EvidenceItem, EvidenceItem.id == ClaimEvidence.evidence_id)
                      .join(Source, Source.id == EvidenceItem.source_id)
                      .where(ClaimEvidence.claim_id.in_([c.id for c in claims]))).all()
    ev: dict = {}
    for claim_id, item, source in rows:
        ev.setdefault(claim_id, []).append(evidence_dict(item, source))
    return [to_dict(c, value=c.value.get("v"), evidence=ev.get(c.id, [])) for c in claims]


def evidence_dict(item: EvidenceItem, source: Source) -> dict:
    return {"id": str(item.id), "excerpt": item.excerpt, "location": item.location, "source_id": str(source.id), "url": source.url,
            "title": source.title, "retrieved_at": source.retrieved_at.isoformat(), "adapter": source.adapter, "kind": source.kind,
            "synthetic": source.synthetic, "document_id": str(source.document_id) if source.document_id else None,
            "checksum": item.checksum[:16]}


def stale_before(org_settings: dict) -> datetime:
    from datetime import timedelta

    return utcnow() - timedelta(days=int((org_settings or {}).get("stale_source_days", 180)))


def dispute_task(db: Session, org_id, company, field: str) -> None:
    ensure_task(db, org_id, title=f"Resolve conflicting {field.replace('_', ' ')} for {company.name}", kind="verify-details",
                dedupe_key=f"dispute:{company.id}:{field}", subject=company)
