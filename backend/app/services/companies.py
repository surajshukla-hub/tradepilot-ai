"""Canonical company records: cautious identity resolution, contact channels, merge and undo."""
from __future__ import annotations

import uuid
from decimal import Decimal
from difflib import SequenceMatcher
from typing import Any

from sqlalchemy import func, or_, select, text, update
from sqlalchemy.orm import Session

from ..core.errors import Conflict, ValidationFailed
from ..core.security import address_hash
from ..db.base import utcnow
from ..models import (
    Assessment,
    Claim,
    Company,
    CompanyAlias,
    CompanyMergeEvent,
    CompanyRelationship,
    ContactChannel,
    DuplicateSuggestion,
    OpportunityParty,
    ProjectCompany,
    RfqSupplier,
)
from .common import audit, ensure_task, get_scoped, to_dict
from .search_index import index, unindex
from .textutil import classify_address, domain_of, fold, normalize_country, normalize_name, valid_email

SIMILAR = 0.82
_PURPOSE_WORDS = {
    "procurement": ["procurement", "purchasing", "supplier", "einkauf", "lieferant", "beszerz", "beszállító", "sourcing", "trade enquir"],
    "sales": ["sales", "export", "quotation", "trade buyer", "vertrieb"],
    "support": ["support", "customer service", "order question", "delivery?", "complaint", "ügyfélszolgálat"],
    "privacy": ["privacy", "data protection", "datenschutz", "adatvédel"], "jobs": ["career", "job application", "karrier", "bewerbung"],
}


def index_company(db: Session, c: Company) -> None:
    index(db, c.organization_id, "company", c.id, title=c.name, link=f"/companies/{c.id}", company_id=c.id,
          body=" ".join(filter(None, [c.description, c.country, c.city, c.role, c.business_type, " ".join(c.product_tags), " ".join(c.tags)])))


def find_exact(db: Session, org_id, *, name: str, domain: str | None, country: str | None, registration_id: str | None) -> Company | None:
    """Strong identifiers only. Similar names never match here."""
    active = select(Company).where(Company.organization_id == org_id, Company.status != "merged")
    if registration_id:
        hit = db.scalar(active.where(func.lower(Company.registration_id) == registration_id.lower(),
                                     or_(Company.country.is_(None), Company.country == country) if country else text("true")))
        if hit:
            return hit
    norm = normalize_name(name)
    if domain:
        rows = list(db.scalars(active.where(Company.domain == domain)))
        for c in rows:
            alias = db.scalar(select(CompanyAlias.id).where(CompanyAlias.company_id == c.id, CompanyAlias.normalized_name == norm))
            if (c.normalized_name == norm or alias) and not (country and c.country and c.country != country):
                return c
        return None
    return db.scalar(active.where(Company.domain.is_(None), Company.normalized_name == norm, Company.country == country)) if country else None


def suggest_duplicates(db: Session, company: Company) -> int:
    rows = db.scalars(select(Company).where(
        Company.organization_id == company.organization_id, Company.id != company.id, Company.status == "active",
        or_(Company.domain == company.domain if company.domain else text("false"),
            func.similarity(Company.normalized_name, company.normalized_name) > 0.45))).all()
    made = 0
    for other in rows:
        ratio = SequenceMatcher(None, company.normalized_name, other.normalized_name).ratio()
        if company.domain and other.domain == company.domain:
            reason = "Same website, different name: possibly a group or subsidiary"
        elif ratio >= SIMILAR and not (company.country and other.country and company.country != other.country):
            reason = "Similar name" + (" in the same country" if company.country and company.country == other.country else "")
        else:
            continue
        a, b = sorted((company.id, other.id), key=str)
        if db.scalar(select(DuplicateSuggestion.id).where(DuplicateSuggestion.company_a_id == a, DuplicateSuggestion.company_b_id == b)):
            continue
        db.add(DuplicateSuggestion(organization_id=company.organization_id, company_a_id=a, company_b_id=b, reason=reason,
                                   similarity=Decimal(str(round(ratio, 3)))))
        ensure_task(db, company.organization_id, title=f"Possible duplicate: {company.name} / {other.name}", kind="resolve-duplicate",
                    dedupe_key=f"dup:{a}:{b}", subject=company)
        made += 1
    return made


def create_or_get(db: Session, org_id, *, name: str, website: str | None = None, country: str | None = None, city: str | None = None,
                  registration_id: str | None = None, origin: str = "manual", synthetic: bool = False, **fields) -> tuple[Company, bool]:
    name = " ".join((name or "").split())[:200]
    if len(name) < 2:
        raise ValidationFailed("A company needs a name", fields={"name": "Required"})
    domain = domain_of(website) if website else None
    country = normalize_country(country) if country else None
    # Serialize creation of the same identity so two workers cannot insert it twice.
    db.execute(text("select pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": f"company:{org_id}:{domain or normalize_name(name)}"})
    found = find_exact(db, org_id, name=name, domain=domain, country=country, registration_id=registration_id)
    if found:
        if normalize_name(name) != found.normalized_name:
            add_alias(db, found, name)
        return found, False
    c = Company(organization_id=org_id, name=name, normalized_name=normalize_name(name), domain=domain, website=website, country=country,
                city=city, registration_id=registration_id, origin=origin, synthetic=synthetic, **fields)
    db.add(c)
    db.flush()
    index_company(db, c)
    suggest_duplicates(db, c)
    return c, True


def add_alias(db: Session, c: Company, name: str) -> None:
    norm = normalize_name(name)
    if norm != c.normalized_name and not db.scalar(select(CompanyAlias.id).where(CompanyAlias.company_id == c.id, CompanyAlias.normalized_name == norm)):
        db.add(CompanyAlias(organization_id=c.organization_id, company_id=c.id, name=name, normalized_name=norm))


def refresh_from_claims(db: Session, org_id, company_id) -> Company:
    """Company columns are a view of the best current claim; a disputed value is shown as unknown."""
    c = db.get(Company, company_id)
    rank = {"user-confirmed": 3, "user-entered assumption": 2}
    best: dict[str, Claim] = {}
    tags: list[str] = []
    for claim in db.scalars(select(Claim).where(Claim.organization_id == org_id, Claim.subject_type == "company",
                                                Claim.subject_id == company_id, Claim.is_current).order_by(Claim.created_at)):
        if claim.field == "product_category" and claim.state != "disputed":
            tags.append(claim.value["v"])
        key = (rank.get(claim.state, 1 if claim.state != "disputed" else 0), claim.confidence)
        old = best.get(claim.field)
        if old is None or key > (rank.get(old.state, 1 if old.state != "disputed" else 0), old.confidence):
            best[claim.field] = claim
    for field in ("country", "city", "role", "business_type", "description", "registration_id"):
        if field in best:
            ok = best[field].state != "disputed"
            setattr(c, field, best[field].value["v"] if ok else ("unknown" if field == "role" else None))
    if tags:
        c.product_tags = list(dict.fromkeys(tags))
    index_company(db, c)
    return c


def add_channel(db: Session, org_id, company: Company, *, kind: str, address: str, label: str | None = None, context: str | None = None,
                source_id=None, holder_type: str | None = None, purpose: str | None = None, verification: str = "unknown") -> ContactChannel:
    address = address.strip()
    if kind == "email" and not valid_email(address):
        raise ValidationFailed("This is not a valid email address", fields={"address": "Invalid"})
    guessed_type, guessed_purpose = classify_address(address) if kind == "email" else ("uncertain", "unknown")
    if purpose is None:
        low = fold(context or "")
        purpose = next((p for p, words in _PURPOSE_WORDS.items() if any(fold(w) in low for w in words)), guessed_purpose)
    h = address_hash(address)
    existing = db.scalar(select(ContactChannel).where(ContactChannel.company_id == company.id, ContactChannel.kind == kind,
                                                      ContactChannel.address_hash == h))
    if existing:
        if existing.status == "erased":
            raise Conflict("This address was erased after a privacy request and cannot be added again", "erased_address")
        return existing
    ch = ContactChannel(organization_id=org_id, company_id=company.id, kind=kind, address=address, address_hash=h, label=label,
                        holder_type=holder_type or guessed_type, published_purpose=purpose, publication_context=context, source_id=source_id,
                        collected_at=utcnow(), syntax_valid=True, verification=verification)
    db.add(ch)
    db.flush()
    return ch


# Tables whose company reference moves on a merge. (model, column, unique partner columns)
_MOVES: list[tuple[Any, str, tuple[str, ...]]] = [
    (ContactChannel, "company_id", ("kind", "address_hash")), (ProjectCompany, "company_id", ("project_id",)),
    (Assessment, "company_id", ()), (OpportunityParty, "company_id", ("opportunity_id", "product_id")),
    (RfqSupplier, "company_id", ("rfq_id",)), (CompanyRelationship, "from_company_id", ()), (CompanyRelationship, "to_company_id", ()),
    (Claim, "subject_id", ()),
]


def _simple_moves():
    from .. import models as m
    return [(m.Product, "supplier_id"), (m.CompanyOffer, "company_id"), (m.Document, "company_id"), (m.Requirement, "buyer_company_id"),
            (m.Quote, "company_id"), (m.Draft, "company_id"), (m.CampaignItem, "company_id"), (m.Thread, "company_id"),
            (m.SearchEntry, "company_id")]


def merge(db: Session, org_id, survivor_id, absorbed_id, actor_id, reason: str | None) -> Company:
    ids = sorted({str(survivor_id), str(absorbed_id)})
    if len(ids) != 2:
        raise ValidationFailed("Choose two different companies")
    for i in ids:  # stable lock order
        get_scoped(db, Company, i, org_id, lock=True)
    keep, gone = get_scoped(db, Company, survivor_id, org_id), get_scoped(db, Company, absorbed_id, org_id)
    if "merged" in (keep.status, gone.status):
        raise Conflict("One of these companies was already merged", "already_merged")
    moved: dict[str, list[str]] = {}
    for model, column, unique in _MOVES:
        stmt = select(model).where(getattr(model, column) == gone.id)
        if model is Claim:
            stmt = stmt.where(Claim.subject_type == "company")
        for row in db.scalars(stmt).all():
            if unique:
                clash = select(model.id).where(getattr(model, column) == keep.id, *[
                    getattr(model, u).is_not_distinct_from(getattr(row, u)) for u in unique])
                if db.scalar(clash.limit(1)):
                    continue  # the survivor already has it; the original stays on the absorbed record as history
            setattr(row, column, keep.id)
            moved.setdefault(f"{model.__tablename__}.{column}", []).append(str(row.id))
        db.flush()
    for model, column in _simple_moves():
        rows = db.execute(update(model).where(getattr(model, column) == gone.id).values({column: keep.id}).returning(model.id)).scalars().all()
        if rows:
            moved[f"{model.__tablename__}.{column}"] = [str(r) for r in rows]
    event = CompanyMergeEvent(organization_id=org_id, survivor_id=keep.id, absorbed_id=gone.id, moved=moved, reason=reason, actor_id=actor_id,
                              before={"survivor": to_dict(keep), "absorbed": to_dict(gone)})
    db.add(event)
    gone.status, gone.merged_into_id = "merged", keep.id
    add_alias(db, keep, gone.name)
    keep.tags = list(dict.fromkeys([*keep.tags, *gone.tags]))
    keep.version += 1
    unindex(db, "company", gone.id)
    a, b = sorted((keep.id, gone.id), key=str)
    db.execute(update(DuplicateSuggestion).where(DuplicateSuggestion.company_a_id == a, DuplicateSuggestion.company_b_id == b).values(state="merged"))
    _close_duplicate_task(db, org_id, a, b)
    db.flush()
    _resolve_after_merge(db, org_id, keep.id)
    audit(db, org_id, actor_id, "company.merge", keep, detail={"absorbed": gone.id, "name": gone.name}, reason=reason)
    return keep


def _resolve_after_merge(db: Session, org_id, company_id) -> None:
    """Two current values for a single-valued field: keep the stronger one, mark real conflicts as disputed."""
    from .evidence import HUMAN, MULTI

    groups: dict[str, list[Claim]] = {}
    for c in db.scalars(select(Claim).where(Claim.subject_type == "company", Claim.subject_id == company_id, Claim.is_current)):
        groups.setdefault(c.field, []).append(c)
    for field, claims in groups.items():
        values = {str(c.value["v"]) for c in claims}
        if field in MULTI or field in ("name", "description") or len(values) < 2 or any(c.state in HUMAN for c in claims):
            continue
        for c in claims:
            c.state = "disputed"
    db.flush()
    refresh_from_claims(db, org_id, company_id)


def undo_merge(db: Session, org_id, event_id, actor_id) -> Company:
    event = get_scoped(db, CompanyMergeEvent, event_id, org_id, lock=True)
    if event.undone_at:
        raise Conflict("This merge was already undone", "already_undone")
    gone = get_scoped(db, Company, event.absorbed_id, org_id, lock=True)
    tables = {f"{m.__tablename__}.{c}": (m, c) for m, c, *_ in [*_MOVES, *_simple_moves()]}
    for key, ids in event.moved.items():
        model, column = tables[key]
        db.execute(update(model).where(model.id.in_([uuid.UUID(i) for i in ids]), getattr(model, column) == event.survivor_id)
                   .values({column: gone.id}))
    gone.status, gone.merged_into_id = "active", None
    before = event.before
    keep = db.get(Company, event.survivor_id)
    for c, key in ((keep, "survivor"), (gone, "absorbed")):
        for f in ("country", "role", "business_type", "description", "registration_id", "product_tags"):
            setattr(c, f, before[key][f])
    alias = db.scalar(select(CompanyAlias).where(CompanyAlias.company_id == keep.id, CompanyAlias.normalized_name == gone.normalized_name))
    if alias:
        db.delete(alias)
    event.undone_at = utcnow()
    a, b = sorted((keep.id, gone.id), key=str)
    db.execute(update(DuplicateSuggestion).where(DuplicateSuggestion.company_a_id == a, DuplicateSuggestion.company_b_id == b).values(state="distinct"))
    index_company(db, gone)
    index_company(db, keep)
    audit(db, org_id, actor_id, "company.split", gone, detail={"survivor": keep.id})
    return gone


def _close_duplicate_task(db: Session, org_id, a, b) -> None:
    from ..models import Task

    db.execute(update(Task).where(Task.organization_id == org_id, Task.dedupe_key == f"dup:{a}:{b}", Task.status == "open")
               .values(status="done", completed_at=utcnow()))


def mark_distinct(db: Session, org_id, suggestion_id, actor_id) -> None:
    s = get_scoped(db, DuplicateSuggestion, suggestion_id, org_id)
    if s.state != "open":
        raise Conflict("This suggestion was already resolved", "invalid_transition")
    s.state = "distinct"
    _close_duplicate_task(db, org_id, s.company_a_id, s.company_b_id)
    audit(db, org_id, actor_id, "company.marked_distinct", s)
