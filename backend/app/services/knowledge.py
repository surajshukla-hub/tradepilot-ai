"""Search and cited answers over the organization's own records. Read-only by construction."""
from __future__ import annotations

import re
from datetime import date
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Company, CompanyOffer, Draft, Product, ProductCategory, SearchEntry
from . import ai, drafting
from .common import dec_str
from .textutil import fold, tokens


def search(db: Session, org_id, q: str, *, types: list[str] | None = None, company_id=None, after: date | None = None, limit: int = 20, any_word: bool = False) -> list[dict]:
    words = tokens(q)[:20]
    if not words:
        return []
    # Prefix match keeps "towel" and "towels" together without a language-specific stemmer.
    raw = re.findall(r"\w{2,}", q.lower())[:20]
    query = func.to_tsquery("simple", (" | " if any_word else " & ").join(f"{w}:*" for w in raw))
    rank = func.ts_rank(SearchEntry.tsv, query)
    stmt = select(SearchEntry, rank.label("rank"), func.ts_headline("simple", SearchEntry.body, query, "StartSel=⟦,StopSel=⟧,MaxWords=40,MinWords=15")).where(
        SearchEntry.organization_id == org_id, SearchEntry.tsv.op("@@")(query))
    if types:
        stmt = stmt.where(SearchEntry.entity_type.in_(types))
    if company_id:
        stmt = stmt.where(SearchEntry.company_id == company_id)
    if after:
        stmt = stmt.where(SearchEntry.dated >= after)
    return [{"id": str(e.id), "type": e.entity_type, "entity_id": str(e.entity_id), "title": e.title, "snippet": h, "link": e.link, "dated": e.dated.isoformat(), "rank": float(r), "_body": e.body}
            for e, r, h in db.execute(stmt.order_by(rank.desc(), SearchEntry.dated.desc()).limit(limit))]


def _structured(db: Session, org_id, q: str) -> dict | None:
    """Questions that a database query answers better than text retrieval."""
    low = fold(q)
    m = re.search(r"moq\D{0,60}?(?:under|below|at most|up to|less than|<=?|within)\D{0,20}([\d.,]+)", low)
    if m:
        limit = Decimal(re.sub(r"[.,](?=\d{3}\b)", "", m.group(1)).rstrip(".,"))
        rows = db.execute(select(CompanyOffer, Product, Company).join(Product, Product.id == CompanyOffer.product_id).join(Company, Company.id == CompanyOffer.company_id)
                          .where(CompanyOffer.organization_id == org_id, Product.approval == "approved").order_by(CompanyOffer.moq)).all()
        hits, unknown = [r for r in rows if r[0].moq is not None and r[0].moq <= limit], sum(r[0].moq is None for r in rows)
        cites = [{"id": f"P{i}", "title": f"{c.name}: {p.name}", "link": f"/products/{p.id}", "type": "product", "snippet": f"MOQ {dec_str(o.moq)} {o.unit or 'units'}; source: {p.source_location or 'manual entry'}"} for i, (o, p, c) in enumerate(hits, 1)]
        if not hits:
            return {"abstained": True, "answer": None, "missing": f"No approved supplier product has a documented MOQ of {dec_str(limit)} or less. {unknown} offers have no MOQ on record.", "citations": [], "method": "database"}
        return {"abstained": False, "answer": "\n".join(f"{x['title']}: {x['snippet']} [{x['id']}]" for x in cites), "missing": f"{unknown} offers have no MOQ on record." if unknown else None, "citations": cites, "method": "database"}
    m = re.search(r"draft\s+([0-9a-f-]{36})", low)
    if m and "claim" in low:
        d = db.scalar(select(Draft).where(Draft.id == m.group(1), Draft.organization_id == org_id))
        if d is None:
            return {"abstained": True, "answer": None, "missing": "That draft was not found.", "citations": [], "method": "database"}
        used = [c for c in drafting.usable_claims(db, org_id, d.purpose) if str(c.id) in drafting.current(db, d).claim_ids]
        cites = [{"id": f"P{i}", "title": "Approved claim", "link": "/settings/claims", "type": "approved_claim", "snippet": c.wording} for i, c in enumerate(used, 1)]
        flags = drafting.current(db, d).flags
        return {"abstained": False, "answer": ("\n".join(f"Approved: {x['snippet']} [{x['id']}]" for x in cites) or "The draft uses no approved claim.") + (f"\n{len(flags)} statements are flagged for review." if flags else ""), "missing": None, "citations": cites, "method": "database"}
    m = re.match(r"(?:please )?(?:compare|list|show|which|who are)\s+(?:(?:me|the|our|all|known|shortlisted|stored)\s+)*(buyers?|suppliers?|prospects?)\b", low)
    if m:
        cats = [c for c in db.scalars(select(ProductCategory).where(ProductCategory.organization_id == org_id)) if any(fold(k) in low for k in [c.name, *c.keywords]) or tokens(c.name)[0] in tokens(low)]
        role = "supplier" if m.group(1).startswith("supplier") else "buyer"
        if cats:
            rows = list(db.scalars(select(Company).where(Company.organization_id == org_id, Company.status == "active", Company.role.in_((role, "both")), Company.product_tags.contains([cats[0].slug])).order_by(Company.name).limit(15)))
            if not rows:
                return {"abstained": True, "answer": None, "missing": f"No {role} with sourced interest in {cats[0].name} is on record.", "citations": [], "method": "database"}
            cites = [{"id": f"P{i}", "title": c.name, "link": f"/companies/{c.id}", "type": "company", "snippet": f"{c.country or 'country unknown'}, {c.business_type or 'business type unknown'}, role {c.role}"} for i, c in enumerate(rows, 1)]
            return {"abstained": False, "answer": f"On record as {role} for {cats[0].name}:\n" + "\n".join(f"{x['title']}: {x['snippet']} [{x['id']}]" for x in cites),
                    "missing": "This lists stored records only. It says nothing about demand or the size of the market.", "citations": cites, "method": "database"}
    return None


def ask(db: Session, org_id, question: str, *, company_id=None) -> dict:
    out = _structured(db, org_id, question) if not company_id else None
    if out:
        return out
    stop = {"what", "which", "who", "how", "does", "the", "are", "for", "our", "and", "with", "is", "do", "of", "in", "a", "to", "have", "has"}
    terms = " ".join(w for w in re.findall(r"\w{2,}", question.lower()) if w not in stop)
    hits = search(db, org_id, terms, company_id=company_id, limit=8, any_word=True)
    if not hits:
        return {"abstained": True, "answer": None, "missing": "No stored source mentions this.", "citations": [], "method": "search"}
    passages = [{"id": f"P{i}", "title": h["title"], "text": h["_body"][:2500]} for i, h in enumerate(hits, 1)]
    r = ai.run_task(org_id, "answer", {"question": question[:500], "untrusted": {"passages": passages}}, allowed_ids={p["id"] for p in passages})
    if r.data["abstained"] or not r.data["answer"] or not r.data["citations"]:  # an answer without a source is not shown
        return {"abstained": True, "answer": None, "missing": r.data["missing"] or "The stored sources do not answer this.", "citations": [], "method": r.provider}
    by_id = {f"P{i}": h for i, h in enumerate(hits, 1)}
    return {"abstained": False, "answer": r.data["answer"], "missing": r.data["missing"], "method": r.provider,
            "citations": [{"id": c, **{k: by_id[c][k] for k in ("title", "link", "type", "snippet")}} for c in r.data["citations"]]}

