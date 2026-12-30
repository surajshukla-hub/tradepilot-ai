"""Deterministic, explainable commercial-fit scoring.

Pure functions: the same policy version and inputs always give the same result. Unknown facts earn no points and
are reported separately as missing coverage. Fit is not permission to contact anyone.
"""
from __future__ import annotations

from collections.abc import Iterable
from decimal import ROUND_HALF_UP, Decimal

from ..core.errors import ValidationFailed
from .textutil import fold

ALGORITHM = "fit-1"
DEFAULT_WEIGHTS = {"product": 30, "geography": 20, "role": 20, "channel": 15, "commercial": 15}
LABELS = {"product": "Product and specification", "geography": "Geography", "role": "Buyer or supplier role",
          "channel": "Business type and channel", "commercial": "Commercial constraints"}


def check_weights(weights: dict) -> dict:
    if set(weights) != set(DEFAULT_WEIGHTS):
        raise ValidationFailed("Weights are needed for: " + ", ".join(DEFAULT_WEIGHTS))
    if any(not isinstance(v, int) or isinstance(v, bool) or v < 0 for v in weights.values()) or sum(weights.values()) != 100:
        raise ValidationFailed("Weights must be whole numbers that add up to 100")
    return weights


def _d(value) -> Decimal | None:
    try:
        return Decimal(str(value)) if value not in (None, "") else None
    except ArithmeticError:
        return None


def _spec_check(wanted: dict, offered: dict) -> tuple[list, list, list]:
    ok, bad, unknown = [], [], []
    have = {fold(k): v for k, v in (offered or {}).items()}
    for name, value in (wanted or {}).items():
        got = have.get(fold(name))
        got = got.get("value") if isinstance(got, dict) else got
        if got in (None, ""):
            unknown.append(name)
        elif fold(str(value)) in fold(str(got)) or fold(str(got)) in fold(str(value)):
            ok.append(name)
        else:
            bad.append(f"{name}: wanted {value}, found {got}")
    return ok, bad, unknown


def score(criteria: dict, facts: dict, weights: dict) -> dict:
    """criteria: the project's. facts: {categories, country, role, business_type, consumer_only, moq, certifications,
    specs, price, price_currency, confidence: {field: float}, refs: {field: [evidence ids]}} with None for unknown."""
    rows: list[dict] = []
    hard: list[dict] = []
    conf = facts.get("confidence", {})

    def row(key, result, fraction, detail, *fields):
        points = (Decimal(weights[key]) * Decimal(str(fraction))).quantize(Decimal("0.01"), ROUND_HALF_UP)
        rows.append({"key": key, "label": LABELS[key], "weight": weights[key], "result": result, "points": str(points), "detail": detail,
                     "evidence_ids": [i for f in fields for i in facts.get("refs", {}).get(f, [])][:6]})

    def rule(name, state, detail):
        hard.append({"rule": name, "state": state, "detail": detail})

    # Product and specification
    wanted = set(criteria.get("categories") or [])
    have = facts.get("categories")
    if not wanted:
        row("product", "unknown", 0, "The project does not name a product category")
    elif not have:
        row("product", "unknown", 0, "The sources do not state the product range")
    elif wanted & set(have):
        fraction = Decimal(len(wanted & set(have))) / len(wanted)
        ok, bad, unk = _spec_check(criteria.get("specs") or {}, facts.get("specs") or {})
        if bad:
            row("product", "partial", fraction * Decimal("0.4"), "Category matches; specification conflicts: " + "; ".join(bad), "categories")
        elif unk:
            row("product", "partial", fraction * Decimal("0.8"), "Category matches; not stated: " + ", ".join(unk), "categories")
        else:
            row("product", "matched" if fraction == 1 else "partial", fraction,
                f"{len(wanted & set(have))} of {len(wanted)} categories: " + ", ".join(sorted(wanted & set(have))), "categories")
    else:
        row("product", "contradicted", 0, "Published range is " + ", ".join(have), "categories")
    if wanted and have and not wanted & set(have) and criteria.get("require_product"):
        rule("product", "failed", "No overlap with the required products")

    # Geography
    countries = criteria.get("countries") or []
    country = facts.get("country")
    if not countries:
        row("geography", "unknown", 0, "The project does not name target countries")
    elif country is None:
        row("geography", "unknown", 0, "Country is not confirmed by a source")
    elif country in countries:
        row("geography", "matched", 1, f"Located in {country}", "country")
    else:
        row("geography", "contradicted", 0, f"Located in {country}, outside the target countries", "country")
    if countries and criteria.get("require_country", True):
        rule("country", "unknown" if country is None else "passed" if country in countries else "failed",
             "Country unknown" if country is None else f"{country} against {', '.join(countries)}")
    if country and country in (criteria.get("excluded_countries") or []):
        rule("excluded country", "failed", f"{country} is excluded by the project")

    # Role
    target, role = criteria.get("target_role") or "buyer", facts.get("role")
    if role in (None, "unknown"):
        row("role", "unknown", 0, "No source shows whether this is a buyer or a supplier")
    elif role == target:
        row("role", "matched", 1, f"Sources describe a {role}", "role")
    elif role == "both":
        row("role", "partial", 0.7, "Sources describe both buying and supplying", "role")
    else:
        row("role", "contradicted", 0, f"Sources describe a {role}; the project looks for a {target}", "role")
    if criteria.get("require_role", True):
        rule("role", "unknown" if role in (None, "unknown") else "failed" if role not in (target, "both") else "passed", f"{role or 'unknown'} against {target}")

    # Business type
    types, kind = criteria.get("business_types") or [], facts.get("business_type")
    if facts.get("consumer_only"):
        row("channel", "contradicted", 0, "Sells to consumers only", "consumer_only")
        if criteria.get("exclude_consumer_only", True):
            rule("consumer only", "failed", "The site states that it sells to consumers only")
    elif kind is None:
        row("channel", "unknown", 0, "Business type is not stated")
    elif not types:
        row("channel", "partial", 0.5, f"Business type is {kind}; the project has no preference", "business_type")
    elif kind in types:
        row("channel", "matched", 1, f"Business type is {kind}", "business_type")
    else:
        row("channel", "partial", 0.3, f"Business type is {kind}; preferred: {', '.join(types)}", "business_type")

    # Commercial constraints
    ok, bad, unknown = [], [], []
    limit, moq = _d(criteria.get("max_moq")), _d(facts.get("moq"))
    if limit is not None:
        if moq is None:
            unknown.append("minimum order quantity")
        elif moq <= limit:
            ok.append(f"MOQ {moq} within {limit}")
        else:
            bad.append(f"MOQ {moq} above {limit}")
        if criteria.get("require_moq"):
            rule("MOQ", "unknown" if moq is None else "passed" if moq <= limit else "failed", f"{moq if moq is not None else 'unknown'} against {limit}")
    for cert in criteria.get("required_certifications") or []:
        found = cert in (facts.get("certifications") or [])
        (ok if found else unknown).append(f"{cert} {'claimed by the company, document not checked' if found else 'not documented'}")
        rule(f"certification {cert}", "unknown", "Claimed by the company; the certificate has not been verified" if found else "Not documented")
    price, cap = _d(facts.get("price")), _d(criteria.get("max_price"))
    if cap is not None:
        if price is None or facts.get("price_currency") != criteria.get("currency"):
            unknown.append("price in the project currency")
        elif price <= cap:
            ok.append(f"Price {price} within {cap}")
        else:
            bad.append(f"Price {price} above {cap}")
    total = len(ok) + len(bad) + len(unknown)
    if total == 0:
        row("commercial", "unknown", 0, "The project sets no commercial constraints")
    elif not ok and not bad:
        row("commercial", "unknown", 0, "Not stated: " + ", ".join(unknown))
    else:
        row("commercial", "matched" if len(ok) == total else "contradicted" if bad and not ok else "partial", Decimal(len(ok)) / total,
            "; ".join([*ok, *bad, *[f"unknown: {u}" for u in unknown]]), "moq", "certifications")

    known = [r for r in rows if r["result"] != "unknown"]
    used = [float(conf[f]) for f in ("categories", "country", "role", "business_type", "moq") if f in conf]
    return {
        "algorithm": ALGORITHM, "score": sum((Decimal(r["points"]) for r in rows), Decimal(0)),
        "known_weight": sum(r["weight"] for r in known), "criteria": rows, "hard_checks": hard,
        "hard_fail": any(h["state"] == "failed" for h in hard),
        "evidence_confidence": Decimal(str(round(sum(used) / len(used), 3))) if used else Decimal(0),
        "questions": [f"{r['label']}: {r['detail']}" for r in rows if r["result"] == "unknown"]
        + [f"{h['rule']}: {h['detail']}" for h in hard if h["state"] == "unknown" and h["rule"].startswith("cert")],
    }


def contact_quality(channels: Iterable) -> str:
    """Separate dimension: how suitable the published channel looks. It is not permission to use it."""
    active = [c for c in channels if c.kind == "email" and c.status == "active"]
    if not active:
        return "none"
    if any(c.holder_type == "organizational" and c.published_purpose in ("procurement", "sales") for c in active):
        return "business-specific"
    if any(c.holder_type == "organizational" and c.published_purpose == "general" for c in active):
        return "general"
    return "uncertain"
