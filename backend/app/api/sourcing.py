"""Requirements, RFQs, quotes, exchange rates, cost scenarios."""
from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, Depends
from pydantic import Field
from sqlalchemy import select

from ..core import permissions as P
from ..core.config import get_settings
from ..core.errors import ValidationFailed
from ..models import CalculationRun, Company, ComparisonRecord, CostScenario, ExchangeRate, Opportunity, Quote, QuoteRevision, Requirement, RequirementRevision, Rfq, RfqSupplier
from ..services import economics, sourcing
from ..services.common import audit, dec_str, get_scoped, optional_scoped, to_dict
from ..services.economics import CURRENCIES, INCLUDED
from .deps import Body, Ctx, ListOut, Out, PageArgs, PageOut, scoped

router = APIRouter(tags=["sourcing"])
View, Edit, Econ = Depends(scoped(P.VIEW)), Depends(scoped(P.RFQ)), Depends(scoped(P.ECONOMICS))
Money = Field(None, ge=0, allow_inf_nan=False, max_digits=20)


class Spec(Body):
    name: str = Field(min_length=1, max_length=100)
    value: str | None = Field(None, max_length=300)
    unit: str | None = Field(None, max_length=30)
    level: Literal["required", "preferred", "unknown"] = "required"


class RequirementData(Body):
    attributes: list[Spec] = Field([], max_length=50)
    quantity: str | None = Field(None, pattern=r"^\d+(\.\d+)?$")
    unit: str | None = None
    packaging: str | None = None
    certifications: list[str] = []
    destination: str | None = None
    delivery_target: str | None = None
    currency: str | None = Field(None, pattern="^[A-Z]{3}$")
    incoterm: str | None = None
    target_price: str | None = None
    payment_terms: str | None = None
    notes: str | None = None


class RequirementIn(Body):
    title: str = Field(min_length=3, max_length=200)
    buyer_company_id: uuid.UUID | None = None
    opportunity_id: uuid.UUID | None = None
    category_id: uuid.UUID | None = None
    exploratory: bool = True
    data: RequirementData
    disclosable: list[str] = ["attributes", "quantity", "unit", "packaging", "certifications", "currency", "incoterm"]


@router.get("/requirements", response_model=PageOut(Requirement))
def requirements(state: str | None = None, page: PageArgs = Depends(), c: Ctx = View):
    stmt = select(Requirement).where(Requirement.organization_id == c.org_id)
    if state:
        stmt = stmt.where(Requirement.state == state)
    return c.page(stmt.order_by(Requirement.updated_at.desc()), page.page, page.size, lambda r: to_dict(r, buyer=c.db.get(Company, r.buyer_company_id).name if r.buyer_company_id else None))


@router.post("/requirements", status_code=201, response_model=Out(Requirement))
def add_requirement(body: RequirementIn, c: Ctx = Edit):
    return c.done(sourcing.save_requirement(c.db, c.org_id, c.user.id, body.model_dump()))


@router.get("/requirements/{rid}", response_model=Out(Requirement))
def get_requirement(rid: uuid.UUID, c: Ctx = View):
    r = get_scoped(c.db, Requirement, rid, c.org_id)
    return to_dict(r, buyer=c.db.get(Company, r.buyer_company_id).name if r.buyer_company_id else None, fields=list(sourcing.FIELDS), confidential_by_default=sorted(sourcing.SECRET_BY_DEFAULT),
                   revisions=[{"number": x.number, "created_at": x.created_at.isoformat(), "data": x.snapshot["data"]} for x in c.db.scalars(select(RequirementRevision).where(RequirementRevision.requirement_id == r.id).order_by(RequirementRevision.number.desc()))])


@router.put("/requirements/{rid}", response_model=Out(Requirement))
def edit_requirement(rid: uuid.UUID, body: RequirementIn, c: Ctx = Edit):
    return c.done(sourcing.save_requirement(c.db, c.org_id, c.user.id, body.model_dump(), get_scoped(c.db, Requirement, rid, c.org_id, lock=True)))


@router.post("/requirements/{rid}/confirm", response_model=Out(Requirement))
def confirm_requirement(rid: uuid.UUID, c: Ctx = Edit):
    return c.done(sourcing.confirm_requirement(c.db, get_scoped(c.db, Requirement, rid, c.org_id), c.user.id))


# ---- RFQs ------------------------------------------------------------------------------------------------------------------
class RfqIn(Body):
    title: str = Field(min_length=3, max_length=200)
    requirement_id: uuid.UUID
    opportunity_id: uuid.UUID | None = None
    response_due: date | None = None


def _rfq(c: Ctx, r: Rfq) -> dict:
    name = lambda i: c.db.get(Company, i).name  # noqa: E731
    return to_dict(r, requirement=to_dict(c.db.get(Requirement, r.requirement_id)), supplier_text=sourcing.requirement_text(c.db, r), allowed=sorted(sourcing.RFQ_STATES[r.state] - {"selected"}),
                   suppliers=[to_dict(s, company=name(s.company_id)) for s in c.db.scalars(select(RfqSupplier).where(RfqSupplier.rfq_id == r.id).order_by(RfqSupplier.created_at))],
                   quotes=[to_dict(q, company=name(q.company_id)) for q in c.db.scalars(select(Quote).where(Quote.rfq_id == r.id).order_by(Quote.created_at))],
                   comparisons=[to_dict(x) for x in c.db.scalars(select(ComparisonRecord).where(ComparisonRecord.rfq_id == r.id).order_by(ComparisonRecord.created_at.desc()).limit(10))])


@router.get("/rfqs", response_model=PageOut(Rfq))
def rfqs(state: str | None = None, page: PageArgs = Depends(), c: Ctx = View):
    from sqlalchemy import func
    stmt = select(Rfq).where(Rfq.organization_id == c.org_id)
    if state:
        stmt = stmt.where(Rfq.state == state)
    n = lambda m, r: c.db.scalar(select(func.count()).select_from(m).where(m.rfq_id == r.id))  # noqa: E731
    return c.page(stmt.order_by(Rfq.updated_at.desc()), page.page, page.size, lambda r: to_dict(r, supplier_count=n(RfqSupplier, r), quote_count=n(Quote, r)))


@router.post("/rfqs", status_code=201, response_model=Out(Rfq))
def add_rfq(body: RfqIn, c: Ctx = Edit):
    r = sourcing.create_rfq(c.db, c.org_id, c.user.id, **body.model_dump())
    c.db.commit()
    return _rfq(c, r)


@router.get("/rfqs/{rid}", response_model=Out(Rfq))
def get_rfq(rid: uuid.UUID, c: Ctx = View):
    return _rfq(c, get_scoped(c.db, Rfq, rid, c.org_id))


@router.get("/rfqs/{rid}/candidates")
def rfq_candidates(rid: uuid.UUID, c: Ctx = View):
    return sourcing.candidates(c.db, get_scoped(c.db, Rfq, rid, c.org_id))


class SuppliersIn(Body):
    company_ids: list[uuid.UUID] = Field(min_length=1, max_length=50)


@router.post("/rfqs/{rid}/suppliers", response_model=Out(Rfq))
def add_suppliers(rid: uuid.UUID, body: SuppliersIn, c: Ctx = Edit):
    r = get_scoped(c.db, Rfq, rid, c.org_id, lock=True)
    sourcing.add_suppliers(c.db, r, body.company_ids, c.user.id)
    c.db.commit()
    return _rfq(c, r)


class RfqMove(Body):
    to: str
    reason: str | None = None


@router.post("/rfqs/{rid}/transition", response_model=Out(Rfq))
def move_rfq(rid: uuid.UUID, body: RfqMove, c: Ctx = Edit):
    r = sourcing.move_rfq(c.db, get_scoped(c.db, Rfq, rid, c.org_id, lock=True), body.to, c.user.id, body.reason)
    c.db.commit()
    return _rfq(c, r)


class SelectIn(Body):
    quote_id: uuid.UUID
    reason: str


@router.post("/rfqs/{rid}/select", response_model=Out(Rfq))
def select_quote(rid: uuid.UUID, body: SelectIn, c: Ctx = Edit):
    r = sourcing.select_quote(c.db, get_scoped(c.db, Rfq, rid, c.org_id, lock=True), body.quote_id, body.reason, c.user.id)
    c.db.commit()
    return _rfq(c, r)


# ---- Quotes --------------------------------------------------------------------------------------------------------------------
class Tier(Body):
    min_quantity: str = Field(pattern=r"^\d+(\.\d+)?$")
    unit_price: str = Field(pattern=r"^\d+(\.\d+)?$")


class QuoteBase(Body):
    product_name: str | None = None
    specification: dict[str, Any] = {}
    unit_price: Decimal | None = Money
    currency: str | None = None
    unit: str | None = None
    quantity: Decimal | None = Money
    moq: Decimal | None = Money
    tiers: list[Tier] = []
    packing: str | None = None
    incoterm: str | None = None
    incoterm_place: str | None = None
    lead_time_days: int | None = Field(None, ge=0, le=2000)
    origin_country: str | None = None
    shipment_mode: str | None = None
    payment_terms: str | None = None
    certifications: list[str] = []
    included: list[str] = []
    excluded: list[str] = []
    issued_on: date | None = None
    valid_until: date | None = None
    notes: str | None = None


class QuoteIn(QuoteBase):
    company_id: uuid.UUID


def _quote_values(body: QuoteBase) -> dict:
    if body.currency and body.currency not in CURRENCIES:
        raise ValidationFailed("Unsupported currency", fields={"currency": "Unsupported"})
    if body.incoterm and body.incoterm not in INCLUDED:
        raise ValidationFailed("Unknown Incoterm", fields={"incoterm": "Unknown"})
    return body.model_dump()


@router.post("/rfqs/{rid}/quotes", status_code=201, response_model=Out(Quote))
def add_quote(rid: uuid.UUID, body: QuoteIn, c: Ctx = Edit):
    return c.done(sourcing.save_quote(c.db, get_scoped(c.db, Rfq, rid, c.org_id), c.user.id, _quote_values(body)))


class ExtractIn(Body):
    document_id: uuid.UUID | None = None
    message_id: uuid.UUID | None = None
    company_id: uuid.UUID | None = None


@router.post("/rfqs/{rid}/quotes/extract", status_code=201, response_model=ListOut(Quote))
def extract(rid: uuid.UUID, body: ExtractIn, c: Ctx = Edit):
    if bool(body.document_id) == bool(body.message_id):
        raise ValidationFailed("Choose either a document or a message")
    out = sourcing.extract_quote(c.db, get_scoped(c.db, Rfq, rid, c.org_id), c.user.id, **body.model_dump())
    c.db.commit()
    return [to_dict(q) for q in out]


@router.put("/quotes/{qid}", response_model=Out(Quote))
def edit_quote(qid: uuid.UUID, body: QuoteBase, c: Ctx = Edit):
    q = get_scoped(c.db, Quote, qid, c.org_id, lock=True)
    return c.done(sourcing.save_quote(c.db, c.db.get(Rfq, q.rfq_id), c.user.id, _quote_values(body), q, origin=q.origin))


@router.get("/quotes/{qid}/revisions")
def quote_revisions(qid: uuid.UUID, c: Ctx = View):
    q = get_scoped(c.db, Quote, qid, c.org_id)
    return [{"number": r.number, "created_at": r.created_at.isoformat(), "snapshot": r.snapshot} for r in c.db.scalars(select(QuoteRevision).where(QuoteRevision.quote_id == q.id).order_by(QuoteRevision.number.desc()))]


@router.post("/quotes/{qid}/{action}", response_model=Out(Quote))
def decide_quote(qid: uuid.UUID, action: Literal["confirm", "reject"], c: Ctx = Edit):
    q = get_scoped(c.db, Quote, qid, c.org_id, lock=True)
    if action == "confirm":
        return c.done(sourcing.confirm_quote(c.db, q, c.user.id))
    if c.db.get(Rfq, q.rfq_id).selected_quote_id == q.id:
        raise ValidationFailed("This quote is selected")
    q.state = "rejected"
    audit(c.db, c.org_id, c.user.id, "quote.reject", q)
    return c.done(q)


class CompareIn(Body):
    currency: str
    unit: str = "piece"
    quantity: Decimal = Field(gt=0, allow_inf_nan=False)
    save: bool = False


@router.post("/rfqs/{rid}/compare")
def compare(rid: uuid.UUID, body: CompareIn, c: Ctx = View):
    if body.currency not in CURRENCIES:
        raise ValidationFailed("Unsupported currency", fields={"currency": "Unsupported"})
    if body.save and P.RFQ not in c.permissions:
        raise ValidationFailed("Your role cannot save comparisons")
    return c.done(sourcing.compare(c.db, get_scoped(c.db, Rfq, rid, c.org_id), currency=body.currency, unit=body.unit, quantity=body.quantity, actor_id=c.user.id, save=body.save))


# ---- Exchange rates and scenarios ---------------------------------------------------------------------------------------------------
class RateIn(Body):
    from_currency: str
    to_currency: str
    rate: Decimal = Field(gt=0, allow_inf_nan=False)
    rate_date: date
    source: str = Field(min_length=3, max_length=300)


@router.get("/exchange-rates", response_model=ListOut(ExchangeRate))
def rates(c: Ctx = View):
    return [to_dict(r) for r in c.db.scalars(select(ExchangeRate).where(ExchangeRate.organization_id == c.org_id).order_by(ExchangeRate.rate_date.desc(), ExchangeRate.created_at.desc()).limit(200))]


@router.post("/exchange-rates", status_code=201, response_model=Out(ExchangeRate))
def add_rate(body: RateIn, c: Ctx = Econ):
    if {body.from_currency, body.to_currency} - CURRENCIES or body.from_currency == body.to_currency:
        raise ValidationFailed("Choose two different supported currencies")
    if body.rate_date > date.today():
        raise ValidationFailed("The rate date cannot be in the future", fields={"rate_date": "In the future"})
    r = ExchangeRate(organization_id=c.org_id, **body.model_dump())
    c.db.add(r)
    c.db.flush()
    audit(c.db, c.org_id, c.user.id, "rate.add", r)
    return c.done(r)


class ScenarioIn(Body):
    name: str = Field(min_length=2, max_length=200)
    inputs: dict[str, Any]
    quote_id: uuid.UUID | None = None
    opportunity_id: uuid.UUID | None = None


ALLOWED_INPUTS = {"base_currency", "quantity", "unit", "unit_price", "price_currency", "moq", "tiers", "use_tiers", "incoterm", "incoterm_place", "origin", "destination", "shipment_method", "hs_code", "rates", "components", "not_applicable", "duty", "tax",
                  "loss_percent", "sale_price", "sale_currency", "target_margin_percent", "notes"}


def _calc(inputs: dict) -> dict:
    if set(inputs) - ALLOWED_INPUTS:
        raise ValidationFailed("Unknown input: " + ", ".join(sorted(set(inputs) - ALLOWED_INPUTS)))
    try:
        return economics.calculate(inputs)
    except (TypeError, AttributeError, KeyError) as exc:
        raise ValidationFailed("The scenario inputs have the wrong structure") from exc


def _scenario(c: Ctx, s: CostScenario) -> dict:
    return to_dict(s, result=_calc(s.inputs))


@router.get("/economics/reference")
def reference(c: Ctx = View):
    return {"currencies": sorted(CURRENCIES), "components": list(economics.COMPONENTS), "incoterms": {k: sorted(v) for k, v in INCLUDED.items()}, "units": list(sourcing.UNITS), "variables": list(economics.VARIABLES), "example": economics.SYNTHETIC_FIXTURE}


@router.post("/economics/calculate")
def calculate(body: ScenarioIn, c: Ctx = View):
    return _calc(body.inputs)


@router.get("/scenarios", response_model=PageOut(CostScenario))
def scenarios(page: PageArgs = Depends(), c: Ctx = View):
    return c.page(select(CostScenario).where(CostScenario.organization_id == c.org_id).order_by(CostScenario.updated_at.desc()), page.page, page.size, lambda s: _scenario(c, s))


def _save(c: Ctx, s: CostScenario) -> dict:
    result = _calc(s.inputs)
    c.db.flush()
    c.db.add(CalculationRun(organization_id=c.org_id, scenario_id=s.id, revision=s.revision, formula_version=economics.FORMULA_VERSION, inputs=s.inputs, result=result))
    audit(c.db, c.org_id, c.user.id, "scenario.save", s, detail={"revision": s.revision, "complete": result["complete"]})
    c.db.commit()
    return to_dict(s, result=result)


@router.post("/scenarios", status_code=201, response_model=Out(CostScenario))
def add_scenario(body: ScenarioIn, c: Ctx = Econ):
    optional_scoped(c.db, Quote, body.quote_id, c.org_id)
    optional_scoped(c.db, Opportunity, body.opportunity_id, c.org_id)
    s = CostScenario(organization_id=c.org_id, created_by=c.user.id, synthetic=get_settings().is_demo, **body.model_dump())
    c.db.add(s)
    return _save(c, s)


@router.get("/scenarios/{sid}", response_model=Out(CostScenario))
def get_scenario(sid: uuid.UUID, c: Ctx = View):
    s = get_scoped(c.db, CostScenario, sid, c.org_id)
    return {**_scenario(c, s), "runs": [to_dict(r) for r in c.db.scalars(select(CalculationRun).where(CalculationRun.scenario_id == s.id).order_by(CalculationRun.created_at.desc()).limit(20))]}


@router.put("/scenarios/{sid}", response_model=Out(CostScenario))
def edit_scenario(sid: uuid.UUID, body: ScenarioIn, c: Ctx = Econ):
    s = get_scoped(c.db, CostScenario, sid, c.org_id, lock=True)
    s.name, s.inputs, s.revision = body.name, body.inputs, s.revision + 1
    return _save(c, s)


@router.post("/scenarios/from-quote/{qid}", status_code=201, response_model=Out(CostScenario))
def from_quote(qid: uuid.UUID, c: Ctx = Econ):
    """Copies the confirmed terms of a quote. Costs, duty and tax stay unknown until someone enters them."""
    q = get_scoped(c.db, Quote, qid, c.org_id)
    if q.state != "confirmed":
        raise ValidationFailed("Confirm the quote first")
    base = "EUR"
    rate = sourcing.latest_rate(c.db, c.org_id, q.currency, base)
    rates = [{"currency": q.currency, "rate": dec_str(rate[0].quantize(Decimal("0.00000001"))), "direction": "to_base", "source": rate[1], "date": rate[1].split(", ")[1] if ", " in rate[1] else None}] if rate and q.currency != base else []
    inputs = {"base_currency": base, "quantity": dec_str(q.quantity or q.moq), "unit": q.unit, "unit_price": dec_str(q.unit_price), "price_currency": q.currency, "moq": dec_str(q.moq), "tiers": q.tiers, "use_tiers": bool(q.tiers), "incoterm": q.incoterm, "incoterm_place": q.incoterm_place,
              "origin": q.origin_country, "rates": rates, "components": [], "duty": {}, "tax": {}}
    s = CostScenario(organization_id=c.org_id, name=f"{c.db.get(Company, q.company_id).name}: {q.product_name or 'quote'}"[:200], quote_id=q.id, inputs=inputs, created_by=c.user.id, synthetic=get_settings().is_demo)
    c.db.add(s)
    return _save(c, s)


class SensitivityIn(Body):
    variable: str
    values: list[str]


@router.post("/scenarios/{sid}/sensitivity")
def sensitivity(sid: uuid.UUID, body: SensitivityIn, c: Ctx = View):
    return economics.sensitivity(get_scoped(c.db, CostScenario, sid, c.org_id).inputs, body.variable, body.values)
