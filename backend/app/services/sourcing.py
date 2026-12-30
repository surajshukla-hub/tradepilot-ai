from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.errors import Conflict, ValidationFailed
from ..db.base import utcnow
from ..models import (
    Company,
    CompanyOffer,
    ComparisonRecord,
    Document,
    DocumentChunk,
    Draft,
    ExchangeRate,
    InboundMessage,
    Opportunity,
    Product,
    ProductCategory,
    Quote,
    QuoteRevision,
    Requirement,
    RequirementRevision,
    Rfq,
    RfqSupplier,
)
from . import ai, crm
from .common import audit, dec_str, ensure_task, get_scoped, jsonable, notify, optional_scoped, to_dict, transition
from .scoring import _spec_check
from .search_index import index

RFQ_STATES = {
    "created": {"seeking", "cancelled"}, "seeking": {"drafted", "requested", "evaluating", "cancelled"}, "drafted": {"requested", "seeking", "evaluating", "cancelled"},
    "requested": {"evaluating", "closed", "cancelled"}, "evaluating": {"selected", "requested", "closed", "cancelled"}, "selected": {"evaluating", "closed"}, "closed": set(), "cancelled": set(),
}
FIELDS = ("attributes", "quantity", "unit", "packaging", "certifications", "destination", "delivery_target", "currency", "incoterm", "target_price", "payment_terms", "notes")
SECRET_BY_DEFAULT = {"target_price", "payment_terms", "notes"}
UNITS = {"piece": Decimal(1), "pair": None, "dozen": Decimal(12), "hundred": Decimal(100), "thousand": Decimal(1000), "kg": None, "tonne": None, "metre": None, "set": None}
SAME = {("tonne", "kg"): Decimal(1000)}


def save_requirement(db: Session, org_id, actor_id, data: dict, req: Requirement | None = None) -> Requirement:
    for model, key in ((Company, "buyer_company_id"), (Opportunity, "opportunity_id"), (ProductCategory, "category_id")):
        optional_scoped(db, model, data.get(key), org_id)
    if set(data.get("disclosable") or []) - set(FIELDS):
        raise ValidationFailed("Unknown disclosable field")
    if req is None:
        req = Requirement(organization_id=org_id, revision=0, **data)
        db.add(req)
    else:
        for k, v in data.items():
            setattr(req, k, v)
    req.revision += 1
    req.state, req.confirmed_by, req.confirmed_at = "draft", None, None  # any change needs a new confirmation
    db.flush()
    db.add(RequirementRevision(requirement_id=req.id, number=req.revision, snapshot=to_dict(req), actor_id=actor_id))
    audit(db, org_id, actor_id, "requirement.save", req, detail={"revision": req.revision})
    return req


def confirm_requirement(db: Session, req: Requirement, actor_id) -> Requirement:
    if not req.data.get("attributes"):
        raise ValidationFailed("Add at least one specification before confirming")
    req.state, req.confirmed_by, req.confirmed_at = "confirmed", actor_id, utcnow()
    audit(db, req.organization_id, actor_id, "requirement.confirm", req, detail={"revision": req.revision})
    return req


def requirement_text(db: Session, rfq: Rfq) -> str:
    """Supplier-facing text. Contains only fields marked as disclosable, and never the buyer's name."""
    req = db.get(Requirement, rfq.requirement_id)
    snap = db.scalar(select(RequirementRevision).where(RequirementRevision.requirement_id == req.id, RequirementRevision.number == rfq.requirement_revision)).snapshot
    data, show, lines = snap["data"], set(req.disclosable) & set(snap["disclosable"]), []
    if "attributes" in show:
        for a in data.get("attributes", []):
            if a.get("value"):
                lines.append(f"{a['name']}: {a['value']}{' ' + a['unit'] if a.get('unit') else ''} ({a.get('level', 'unknown')})")
            else:
                lines.append(f"{a['name']}: open, please propose")
    if "quantity" in show and data.get("quantity"):
        lines.append(f"Quantity{' (exploratory, not a commitment)' if snap['exploratory'] else ''}: {data['quantity']} {data.get('unit') or 'units'}")
    for key, label in (("packaging", "Packaging"), ("destination", "Destination"), ("delivery_target", "Delivery target"), ("currency", "Preferred currency"), ("incoterm", "Preferred Incoterm"), ("target_price", "Target price"), ("payment_terms", "Payment terms")):
        if key in show and data.get(key):
            lines.append(f"{label}: {data[key]}")
    if "certifications" in show and data.get("certifications"):
        lines.append("Requested documents: " + ", ".join(data["certifications"]))
    return "\n".join(lines)


def create_rfq(db: Session, org_id, actor_id, *, title: str, requirement_id, opportunity_id=None, response_due=None) -> Rfq:
    req = get_scoped(db, Requirement, requirement_id, org_id)
    if req.state != "confirmed":
        raise Conflict("Confirm the buyer requirement first", "requirement_not_confirmed")
    optional_scoped(db, Opportunity, opportunity_id, org_id)
    r = Rfq(organization_id=org_id, title=title, requirement_id=req.id, requirement_revision=req.revision, opportunity_id=opportunity_id or req.opportunity_id, response_due=response_due)
    db.add(r)
    db.flush()
    if r.opportunity_id:
        o = db.get(Opportunity, r.opportunity_id)
        if "sourcing" in crm.STAGE_MATRIX[o.stage]:
            crm.move(db, o, "sourcing", actor_id=actor_id)
    audit(db, org_id, actor_id, "rfq.create", r)
    return r


def match_offer(req: Requirement, product: Product, offer: CompanyOffer | None) -> dict:
    """Requirement against an approved product: matched, mismatched and unknown are kept apart."""
    data = req.data
    wanted = {a["name"]: a["value"] for a in data.get("attributes", []) if a.get("value")}
    levels = {a["name"]: a.get("level", "unknown") for a in data.get("attributes", [])}
    ok, bad, unknown = _spec_check(wanted, product.attributes)
    if data.get("quantity") and offer and offer.moq is not None:
        (ok if offer.moq <= Decimal(str(data["quantity"])) else bad).append(f"MOQ: needs {data['quantity']}, supplier minimum {dec_str(offer.moq)}")
    elif data.get("quantity"):
        unknown.append("MOQ")
    for cert in data.get("certifications") or []:
        unknown.append(f"{cert} (claimed, document not seen)" if offer and cert in offer.certifications else f"{cert} (not documented)")
    hard = [b for b in bad if b.startswith("MOQ") or levels.get(b.split(":")[0]) == "required"]
    total = len(ok) + len(bad) + len(unknown)
    return {"product_id": str(product.id), "product": product.name, "matched": ok, "mismatched": bad, "unknown": unknown, "hard_mismatch": bool(hard), "score": round(100 * len(ok) / total) if total else 0,
            "questions": [f"Please confirm {u}" for u in unknown]}


def candidates(db: Session, rfq: Rfq) -> list[dict]:
    req = db.get(Requirement, rfq.requirement_id)
    stmt = select(Product, Company, CompanyOffer).join(Company, Company.id == Product.supplier_id).join(CompanyOffer, CompanyOffer.product_id == Product.id, isouter=True).where(
        Product.organization_id == rfq.organization_id, Product.approval == "approved", Company.status == "active")
    if req.category_id:
        stmt = stmt.where(Product.category_id == req.category_id)
    best: dict = {}
    for product, company, offer in db.execute(stmt):
        m = {**match_offer(req, product, offer), "company_id": str(company.id), "company": company.name, "country": company.country}
        key = (not m["hard_mismatch"], m["score"])
        if company.id not in best or key > (not best[company.id]["hard_mismatch"], best[company.id]["score"]):
            best[company.id] = m
    if req.category_id:  # suppliers known only from research: relevant, but with no approved product data
        slug = db.get(ProductCategory, req.category_id).slug
        for c in db.scalars(select(Company).where(Company.organization_id == rfq.organization_id, Company.status == "active", Company.role.in_(("supplier", "both")), Company.product_tags.contains([slug]))):
            if c.id not in best and c.id != req.buyer_company_id:
                names = [a["name"] for a in req.data.get("attributes", [])]
                best[c.id] = {"company_id": str(c.id), "company": c.name, "country": c.country, "product": None, "product_id": None, "matched": [], "mismatched": [], "unknown": names, "hard_mismatch": False, "score": 0,
                              "questions": ["No approved product data. Ask for a catalogue."]}
    return sorted(best.values(), key=lambda m: (m["hard_mismatch"], -m["score"], m["company"]))


def add_suppliers(db: Session, rfq: Rfq, company_ids: list, actor_id) -> None:
    if rfq.state not in ("created", "seeking", "drafted", "requested"):
        raise Conflict("Suppliers can no longer be added", "invalid_transition")
    found = {m["company_id"]: m for m in candidates(db, rfq)}
    for cid in company_ids:
        c = get_scoped(db, Company, cid, rfq.organization_id)
        if not db.scalar(select(RfqSupplier.id).where(RfqSupplier.rfq_id == rfq.id, RfqSupplier.company_id == c.id)):
            db.add(RfqSupplier(organization_id=rfq.organization_id, rfq_id=rfq.id, company_id=c.id, match=found.get(str(c.id), {})))
    if rfq.state == "created":
        transition(rfq, "seeking", RFQ_STATES)
    db.flush()
    audit(db, rfq.organization_id, actor_id, "rfq.suppliers", rfq, detail={"count": len(company_ids)})


def link_draft(db: Session, d: Draft) -> None:
    s = db.scalar(select(RfqSupplier).where(RfqSupplier.rfq_id == d.rfq_id, RfqSupplier.company_id == d.company_id))
    if s is None:
        raise ValidationFailed("Add this company to the RFQ first")
    s.draft_id = d.id
    if s.state == "candidate":
        s.state = "drafted"
    r = db.get(Rfq, d.rfq_id)
    if r.state == "seeking":
        transition(r, "drafted", RFQ_STATES)


def on_request_sent(db: Session, d: Draft) -> None:
    s = db.scalar(select(RfqSupplier).where(RfqSupplier.rfq_id == d.rfq_id, RfqSupplier.company_id == d.company_id))
    if s and s.state in ("candidate", "drafted"):
        s.state = "requested"
    r = db.get(Rfq, d.rfq_id)
    if r.state in ("seeking", "drafted"):
        transition(r, "requested", RFQ_STATES)


QUOTE_FIELDS = ("product_name", "specification", "unit_price", "currency", "unit", "quantity", "moq", "tiers", "packing", "incoterm", "incoterm_place", "lead_time_days", "origin_country", "shipment_mode", "payment_terms",
                "certifications", "included", "excluded", "issued_on", "valid_until", "notes")


def save_quote(db: Session, rfq: Rfq, actor_id, data: dict, quote: Quote | None = None, *, origin="manual", **links) -> Quote:
    if rfq.state in ("closed", "cancelled"):
        raise Conflict("The RFQ is closed", "invalid_transition")
    if rfq.state == "created":
        transition(rfq, "seeking", RFQ_STATES)
    if quote is None:
        company = get_scoped(db, Company, data.pop("company_id"), rfq.organization_id)
        s = db.scalar(select(RfqSupplier).where(RfqSupplier.rfq_id == rfq.id, RfqSupplier.company_id == company.id))
        if s is None:
            s = RfqSupplier(organization_id=rfq.organization_id, rfq_id=rfq.id, company_id=company.id)
            db.add(s)
        s.state = "quoted"
        quote = Quote(organization_id=rfq.organization_id, rfq_id=rfq.id, company_id=company.id, origin=origin, revision=0, **links)
        db.add(quote)
    if quote.id and rfq.selected_quote_id == quote.id:
        raise Conflict("This quote is selected. Reopen the evaluation before you change it.", "quote_selected")
    for k in QUOTE_FIELDS:
        if k in data:
            setattr(quote, k, data[k])
    if quote.unit and quote.unit not in UNITS:
        raise ValidationFailed("Unknown unit", fields={"unit": "Unknown"})
    quote.revision += 1
    quote.state, quote.confirmed_by, quote.confirmed_at = "proposed", None, None
    db.flush()
    db.refresh(quote)
    db.add(QuoteRevision(quote_id=quote.id, number=quote.revision, snapshot=to_dict(quote), actor_id=actor_id))
    audit(db, rfq.organization_id, actor_id, "quote.save", quote, detail={"revision": quote.revision, "origin": origin})
    return quote


def confirm_quote(db: Session, q: Quote, actor_id) -> Quote:
    if q.state != "proposed":
        raise Conflict("This quote is not waiting for confirmation", "invalid_transition")
    if q.unit_price is None or not q.currency or not q.unit:
        raise ValidationFailed("Price, currency and unit are needed before a quote can be used", fields={"unit_price": "Required"})
    q.state, q.confirmed_by, q.confirmed_at = "confirmed", actor_id, utcnow()
    r = db.get(Rfq, q.rfq_id)
    if r.state in ("seeking", "drafted", "requested"):
        transition(r, "evaluating", RFQ_STATES)
    if r.opportunity_id:
        o = db.get(Opportunity, r.opportunity_id)
        if "quotation-received" in crm.STAGE_MATRIX[o.stage]:
            crm.move(db, o, "quotation-received", actor_id=actor_id)
    c = db.get(Company, q.company_id)
    index(db, q.organization_id, "quote", q.id, title=f"Quote from {c.name}: {q.product_name or r.title}", company_id=c.id, link=f"/rfqs/{r.id}",
          body=f"Unit price {dec_str(q.unit_price)} {q.currency} per {q.unit}. MOQ {dec_str(q.moq) or 'unknown'}. {q.incoterm or 'Incoterm unknown'} {q.incoterm_place or ''}. Lead time {q.lead_time_days or 'unknown'} days.")
    audit(db, q.organization_id, actor_id, "quote.confirm", q)
    return q


def extract_quote(db: Session, rfq: Rfq, actor_id, *, document_id=None, message_id=None, company_id=None) -> list[Quote]:
    """Creates unconfirmed proposals only."""
    if document_id:
        d = get_scoped(db, Document, document_id, rfq.organization_id)
        if d.parse_state != "parsed":
            raise Conflict(d.diagnostic or "The document has not been read yet", "not_parsed")
        chunks = db.scalars(select(DocumentChunk).where(DocumentChunk.document_id == d.id).order_by(DocumentChunk.ordinal).limit(10)).all()
        blocks, company_id = [{"id": f"B{i + 1}", "text": c.text, "location": c.location} for i, c in enumerate(chunks)], company_id or d.company_id
    else:
        m = get_scoped(db, InboundMessage, message_id, rfq.organization_id)
        from ..models import Thread
        from .inbox import strip_quoted
        company_id = company_id or db.get(Thread, m.thread_id).company_id
        blocks = [{"id": "B1", "text": strip_quoted(m.body_text or ""), "location": "email text"}]
    if not company_id:
        raise ValidationFailed("Choose the supplier this quote comes from", fields={"company_id": "Required"})
    if not blocks:
        raise Conflict("There is no text to read", "not_parsed")
    r = ai.run_task(rfq.organization_id, "quote_extract", {"untrusted": {"blocks": [{"id": b["id"], "text": b["text"]} for b in blocks]}}, allowed_ids={b["id"] for b in blocks})
    if not r.data["quotes"]:
        raise ValidationFailed("No price terms were recognised. Enter the quote by hand.", "nothing_extracted")
    out = []
    for p in r.data["quotes"][:10]:
        from ..providers.llm.rules import INCOTERMS, parse_number
        data = {k: p.get(k) for k in QUOTE_FIELDS if k in p}
        data["specification"] = {s["name"]: {"value": s["value"], "unit": s["unit"]} for s in p["specification"]}
        for k in ("unit_price", "quantity", "moq"):
            data[k] = parse_number(p[k]) if p.get(k) else None
        data["unit"] = p["unit"] if p.get("unit") in UNITS else None
        data["currency"] = p["currency"] if p.get("currency") and len(p["currency"]) == 3 else None
        data["incoterm"] = p["incoterm"] if p.get("incoterm") in INCOTERMS.split("|") else None
        try:
            data["valid_until"] = date.fromisoformat(p["valid_until"]) if p.get("valid_until") else None
        except ValueError:
            data["valid_until"] = None
        q = save_quote(db, rfq, actor_id, {**data, "company_id": company_id}, origin="extracted", document_id=document_id, message_id=message_id,
                       evidence={"method": ai.revision(r), "missing": r.data["missing"], "excerpts": [{"location": b["location"], "text": b["text"][:600]} for b in blocks if b["id"] in p["evidence_ids"]]})
        ensure_task(db, rfq.organization_id, title="Check an extracted quote", kind="inspect-quote", dedupe_key=f"quote:{q.id}", subject=q)
        out.append(q)
    return out


def latest_rate(db: Session, org_id, src: str, dst: str) -> tuple[Decimal, str] | None:
    if src == dst:
        return Decimal(1), "same currency"
    for a, b, invert in ((src, dst, False), (dst, src, True)):
        r = db.scalar(select(ExchangeRate).where(ExchangeRate.organization_id == org_id, ExchangeRate.from_currency == a, ExchangeRate.to_currency == b).order_by(ExchangeRate.rate_date.desc()).limit(1))
        if r:
            return (1 / r.rate if invert else r.rate), f"1 {a} = {dec_str(r.rate)} {b}, {r.rate_date}, {r.source}"
    return None


def unit_factor(src: str | None, dst: str) -> Decimal | None:
    """How many dst units one src unit contains, or None when they cannot be compared."""
    if src is None:
        return None
    if src == dst:
        return Decimal(1)
    if (src, dst) in SAME:
        return SAME[(src, dst)]
    if (dst, src) in SAME:
        return 1 / SAME[(dst, src)]
    a, b = UNITS.get(src), UNITS.get(dst)
    return a / b if a and b else None


def compare(db: Session, rfq: Rfq, *, currency: str, unit: str, quantity: Decimal, actor_id=None, save: bool = False) -> dict:
    if unit not in UNITS:
        raise ValidationFailed("Unknown unit")
    req = db.get(Requirement, rfq.requirement_id)
    quotes = db.scalars(select(Quote).where(Quote.rfq_id == rfq.id, Quote.state != "rejected").order_by(Quote.created_at)).all()
    rows = []
    for q in quotes:
        cautions, factor = [], unit_factor(q.unit, unit)
        price, tier = q.unit_price, None
        if q.tiers and factor:
            for t in sorted(q.tiers, key=lambda t: Decimal(str(t["min_quantity"]))):
                if Decimal(str(t["min_quantity"])) <= quantity / factor:
                    price, tier = Decimal(str(t["unit_price"])), t["min_quantity"]
        rate = latest_rate(db, rfq.organization_id, q.currency, currency) if q.currency else None
        normalized = price / factor * rate[0] if price is not None and factor and rate else None
        if q.state != "confirmed":
            cautions.append("Not confirmed by a person")
        if price is None:
            cautions.append("Price unknown")
        if factor is None:
            cautions.append(f"Unit '{q.unit or 'unknown'}' cannot be converted to '{unit}'")
        if rate is None:
            cautions.append(f"No exchange rate for {q.currency or 'the unknown currency'} to {currency}")
        if q.moq is not None and factor and q.moq * factor > quantity:
            cautions.append(f"Minimum order {dec_str(q.moq)} {q.unit} is above the requested quantity")
        if q.moq is None:
            cautions.append("Minimum order quantity unknown")
        if q.incoterm is None:
            cautions.append("Incoterm unknown: included costs are unclear")
        if q.valid_until and q.valid_until < date.today():
            cautions.append(f"Expired on {q.valid_until}")
        for cert in req.data.get("certifications") or []:
            cautions.append(f"{cert}: {'claimed, document not verified' if cert in q.certifications else 'not documented'}")
        ok, bad, unknown = _spec_check({a["name"]: a["value"] for a in req.data.get("attributes", []) if a.get("value")}, q.specification)
        cautions += [f"Specification differs: {b}" for b in bad]
        rows.append({"quote": to_dict(q), "company": db.get(Company, q.company_id).name, "tier_used": tier, "original_price": f"{dec_str(price)} {q.currency} / {q.unit}" if price is not None else None,
                     "normalized_price": normalized, "subtotal": normalized * quantity if normalized is not None else None, "rate": rate[1] if rate else None, "cautions": cautions, "spec": {"matched": ok, "mismatched": bad, "unknown": unknown},
                     "_basis": q.incoterm, "_usable": normalized is not None and q.state == "confirmed" and q.incoterm is not None and not bad})
    bases = {r["_basis"] for r in rows if r["_usable"]}
    comparable = [r for r in rows if r["_usable"]]
    ranked = len(comparable) >= 2 and len(bases) == 1 and len(comparable) == len(rows)
    if len(bases) > 1:
        for r in rows:
            r["cautions"].append("Quotes use different Incoterms; prices cover different costs. Build a cost scenario for each.")
    if ranked:
        for i, r in enumerate(sorted(comparable, key=lambda r: r["normalized_price"]), 1):
            r["rank"] = i
    result = jsonable({"currency": currency, "unit": unit, "quantity": quantity, "ranked": ranked, "ranking_note": "Ranked by normalized unit price only" if ranked else "Not ranked: some terms are unknown, unconfirmed or not equivalent",
                       "rows": [{k: v if k not in ("normalized_price", "subtotal") or v is None else v.quantize(Decimal("0.0001") if k == "normalized_price" else Decimal("0.01")) for k, v in r.items() if not k.startswith("_")} for r in rows]})
    if save:
        db.add(ComparisonRecord(organization_id=rfq.organization_id, rfq_id=rfq.id, params={"currency": currency, "unit": unit, "quantity": str(quantity)}, result=result, actor_id=actor_id))
    return result


def select_quote(db: Session, rfq: Rfq, quote_id, reason: str, actor_id) -> Rfq:
    q = get_scoped(db, Quote, quote_id, rfq.organization_id)
    if q.rfq_id != rfq.id or q.state != "confirmed":
        raise Conflict("Only a confirmed quote of this RFQ can be selected", "invalid_transition")
    if len((reason or "").strip()) < 5:
        raise ValidationFailed("Record why this quote was chosen", fields={"reason": "Required"})
    transition(rfq, "selected", RFQ_STATES)
    rfq.selected_quote_id, rfq.decision_reason = q.id, reason
    audit(db, rfq.organization_id, actor_id, "rfq.select", rfq, detail={"quote": q.id}, reason=reason)
    notify(db, rfq.organization_id, f"Quote selected: {rfq.title}", "Nobody outside was informed. Contact the supplier yourself.", f"/rfqs/{rfq.id}")
    return rfq


def move_rfq(db: Session, rfq: Rfq, to: str, actor_id, reason: str | None) -> Rfq:
    if to == "selected":
        raise ValidationFailed("Choose a quote to select")
    before = transition(rfq, to, RFQ_STATES)
    if before == "selected" and to == "evaluating":
        rfq.selected_quote_id = None
    audit(db, rfq.organization_id, actor_id, "rfq.transition", rfq, detail={"from": before, "to": to}, reason=reason)
    return rfq
