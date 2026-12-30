"""Transparent cost scenarios. Pure decimal arithmetic; a missing input is reported and never treated as zero.

This is an informational calculator. It does not determine tariffs, customs value, origin or tax treatment.
"""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext

from ..core.errors import ValidationFailed

FORMULA_VERSION = "landed-cost-1"
CENT = Decimal("0.01")
CURRENCIES = {"EUR", "USD", "INR", "HUF", "GBP", "PLN", "CZK", "RON", "CHF", "TRY", "BDT", "CNY", "PKR", "VND", "SEK", "DKK", "JPY"}
COMPONENTS = ("packing", "origin_transport", "export_charges", "freight", "insurance", "destination_transport", "brokerage", "clearance", "warehouse", "commission", "overhead", "contingency", "other")
# What the seller's price already contains under each Incoterm (goods-in-hand simplification, shown to the user as a warning).
INCLUDED = {
    "EXW": set(), "FCA": {"origin_transport", "export_charges"}, "FAS": {"origin_transport", "export_charges"}, "FOB": {"origin_transport", "export_charges"},
    "CFR": {"origin_transport", "export_charges", "freight"}, "CPT": {"origin_transport", "export_charges", "freight"},
    "CIF": {"origin_transport", "export_charges", "freight", "insurance"}, "CIP": {"origin_transport", "export_charges", "freight", "insurance"},
    "DAP": {"origin_transport", "export_charges", "freight", "destination_transport"}, "DPU": {"origin_transport", "export_charges", "freight", "destination_transport"},
    "DDP": {"origin_transport", "export_charges", "freight", "destination_transport", "clearance", "brokerage"},
}


def number(value, name: str, *, positive: bool = False, maximum: Decimal | None = None) -> Decimal | None:
    if value is None or value == "":
        return None
    if isinstance(value, float):
        raise ValidationFailed(f"{name} must be sent as text to keep it exact", fields={name: "Use a decimal string"})
    try:
        d = Decimal(str(value).strip())
    except InvalidOperation as exc:
        raise ValidationFailed(f"{name} is not a number", fields={name: "Not a number"}) from exc
    if not d.is_finite() or d < 0 or (positive and d == 0) or d > Decimal("1e15") or (maximum is not None and d > maximum):
        raise ValidationFailed(f"{name} is outside the allowed range", fields={name: "Out of range"})
    return d


def currency(value, name: str) -> str:
    if value not in CURRENCIES:
        raise ValidationFailed(f"{name}: unsupported currency '{value}'", fields={name: "Unsupported"})
    return value


def money(d: Decimal | None) -> str | None:
    return None if d is None else str(d.quantize(CENT, ROUND_HALF_UP))


def calculate(inputs: dict) -> dict:
    """Amounts keep full precision internally and are rounded half-up to 0.01 only for display."""
    with localcontext() as ctx:
        ctx.prec = 40
        return _calculate(inputs)


def _calculate(x: dict) -> dict:
    base = currency(x.get("base_currency"), "base_currency")
    missing, warnings, steps = [], [], []
    rates: dict[str, Decimal] = {base: Decimal(1)}
    for r in x.get("rates") or []:
        cur = currency(r.get("currency"), "rates")
        value = number(r.get("rate"), f"rate_{cur}", positive=True)
        if value is None:
            continue
        if r.get("direction", "to_base") not in ("to_base", "from_base"):
            raise ValidationFailed("The rate direction must be to_base or from_base")
        if not r.get("date") or not r.get("source"):
            warnings.append(f"The {cur} rate has no date or source")
        rates[cur] = value if r.get("direction", "to_base") == "to_base" else Decimal(1) / value

    def convert(amount: Decimal | None, cur: str, label: str) -> Decimal | None:
        if amount is None:
            return None
        if cur not in rates:
            missing.append(f"Exchange rate {cur} to {base} (needed for {label})")
            return None
        return amount * rates[cur]

    def step(key, label, formula, value, *, unit=base, shown=None):
        steps.append({"key": key, "label": label, "formula": formula, "value": shown if shown is not None else money(value), "unit": unit})

    qty = number(x.get("quantity"), "quantity", positive=True)
    if qty is None:
        missing.append("Quantity")
    price, p_cur, tier_note = number(x.get("unit_price"), "unit_price"), currency(x.get("price_currency") or base, "price_currency"), "entered price"
    tiers = sorted(((number(t.get("min_quantity"), "tier quantity", positive=True), number(t.get("unit_price"), "tier price")) for t in x.get("tiers") or []), key=lambda t: t[0] or 0)
    if tiers and qty is not None and x.get("use_tiers"):
        fit = [t for t in tiers if t[0] is not None and t[1] is not None and t[0] <= qty]
        if fit:
            price, tier_note = fit[-1][1], f"price tier from {fit[-1][0]} units"
        else:
            warnings.append("The quantity is below the lowest price tier; the entered price is used")
    if price is None:
        missing.append("Unit price")
    moq = number(x.get("moq"), "moq")
    if moq and qty and qty < moq:
        warnings.append(f"The quantity {qty} is below the minimum order quantity {moq}")
    goods = convert(price * qty, p_cur, "merchandise") if price is not None and qty is not None else None
    step("merchandise", "Merchandise", f"{price if price is not None else '?'} {p_cur} × {qty if qty is not None else '?'} ({tier_note})", goods)

    incoterm = x.get("incoterm") or None
    if incoterm and incoterm not in INCLUDED:
        raise ValidationFailed(f"Unknown Incoterm '{incoterm}'", fields={"incoterm": "Unknown"})
    if not incoterm:
        warnings.append("No Incoterm is given, so costs already contained in the price cannot be checked")
    charges, charges_ok, seen = Decimal(0), True, set()
    for c in x.get("components") or []:
        kind, label = c.get("kind"), c.get("label") or str(c.get("kind", "")).replace("_", " ").capitalize()
        if kind not in COMPONENTS:
            raise ValidationFailed(f"Unknown cost component '{kind}'")
        if kind in seen and kind != "other":
            raise ValidationFailed(f"'{label}' is entered twice", "double_count")
        seen.add(kind)
        amount, cur = number(c.get("amount"), label), currency(c.get("currency") or base, label)
        inside = c.get("included_in_price", False)
        if inside:
            step(f"component:{kind}", label, "already included in the quoted price; not added", Decimal(0))
            continue
        if incoterm and kind in INCLUDED[incoterm] and not c.get("confirmed_additional"):
            raise ValidationFailed(f"Under {incoterm} the price normally already contains '{label}'. Mark it as included in the price, or confirm that it is additional.", "double_count", fields={kind: "Possible double count"})
        if amount is None:
            missing.append(label)
            charges_ok = False
            step(f"component:{kind}", label, "amount unknown", None)
            continue
        value = convert(amount, cur, label)
        charges_ok = charges_ok and value is not None
        charges += value or 0
        step(f"component:{kind}", label, f"{amount} {cur}" + (f" × {rates[cur]}" if cur != base and cur in rates else ""), value)
    for kind in ("freight", "insurance"):
        if kind not in seen and not (incoterm and kind in INCLUDED[incoterm]) and kind not in (x.get("not_applicable") or []):
            missing.append(f"{kind.capitalize()} (add it, or mark it as not applicable)")
            charges_ok = False

    def levy(name: str, label: str) -> tuple[Decimal | None, bool]:
        """(amount, known). A levy counts only when an operator confirmed base and rate, or marked it as not applicable."""
        v = x.get(name) or {}
        if v.get("not_applicable"):
            step(name, label, "marked as not applicable by the operator", Decimal(0))
            return Decimal(0), True
        fixed = convert(number(v.get("fixed_amount"), f"{name}_fixed"), currency(v.get("currency") or base, name), label) if v.get("fixed_amount") not in (None, "") else None
        amount_base = number(v.get("base"), f"{name}_base")
        rate = number(v.get("rate_percent"), f"{name}_rate", maximum=Decimal(1000))
        if fixed is not None and rate is None:
            step(name, label, "fixed amount entered by the operator", fixed)
            value = fixed
        elif amount_base is None or rate is None:
            missing.append(f"{label}: confirmed {'base' if amount_base is None else 'rate'}")
            step(name, label, "base or rate unknown", None)
            return None, False
        else:
            value = convert(amount_base, currency(v.get("currency") or base, name), label)
            value = value * rate / 100 + (fixed or 0) if value is not None else None
            step(name, label, f"{amount_base} {v.get('currency') or base} × {rate}%" + (f" + {money(fixed)}" if fixed else ""), value)
        if not v.get("confirmed"):
            missing.append(f"{label}: operator confirmation of base and rate")
            return value, False
        if not v.get("source"):
            warnings.append(f"{label}: no source is recorded for the rate")
        return value, value is not None

    duty, duty_ok = levy("duty", "Customs duty")
    tax, tax_ok = levy("tax", "Import VAT / tax")
    share = number((x.get("tax") or {}).get("recoverable_percent"), "recoverable_percent", maximum=Decimal(100))
    if tax == 0 and tax_ok:
        share = Decimal(0)
    if tax_ok and share is None:
        missing.append("Recoverable share of the tax")
        tax_ok = False
    complete = goods is not None and charges_ok and duty_ok and tax_ok
    known = [v for v in (goods, charges, duty, tax) if v is not None]
    cash = goods + charges + duty + tax if complete else None
    recoverable = tax * share / 100 if tax_ok and tax is not None and share is not None else None
    economic = cash - recoverable if complete else None
    step("cash_outlay", "Cash outlay", "merchandise + charges + duty + tax", cash)
    step("recoverable_tax", "Recoverable tax (timing effect only)", f"tax × {share if share is not None else '?'}%", recoverable)
    step("economic_cost", "Economic landed cost", "cash outlay − recoverable tax", economic)
    loss = number(x.get("loss_percent"), "loss_percent", maximum=Decimal("99.99")) or Decimal(0)
    salable = qty * (1 - loss / 100) if qty is not None else None
    per_unit = economic / salable if economic is not None and salable else None
    step("cost_per_unit", "Landed cost per salable unit", f"economic cost ÷ {salable.normalize():f}" if salable is not None else "quantity unknown", per_unit)
    sale = number(x.get("sale_price"), "sale_price")
    sale_base = convert(sale, currency(x.get("sale_currency") or base, "sale_currency"), "sale price")
    revenue = sale_base * salable if sale_base is not None and salable is not None else None
    profit = revenue - economic if revenue is not None and economic is not None else None
    margin = profit / revenue * 100 if profit is not None and revenue else None
    markup = profit / economic * 100 if profit is not None and economic else None
    if sale is not None:
        step("revenue", "Projected revenue", f"{sale} {x.get('sale_currency') or base} × salable quantity", revenue)
        step("gross_profit", "Gross profit", "revenue − economic landed cost", profit)
        step("gross_margin", "Gross margin", "gross profit ÷ revenue", margin, unit="%")
        step("markup", "Markup", "gross profit ÷ economic cost", markup, unit="%")
    target = number(x.get("target_margin_percent"), "target_margin_percent")
    if target is not None and target >= 100:
        raise ValidationFailed("The target margin must be below 100%", fields={"target_margin_percent": "Must be below 100"})
    target_price = per_unit / (1 - target / 100) if per_unit is not None and target is not None else None
    if target is not None:
        step("target_price", "Selling price for the target margin", f"cost per unit ÷ (1 − {target}%)", target_price)
    if complete:
        warnings.append("Rates, customs base and tax treatment are the operator's inputs. Have them verified before you rely on this estimate.")
    return {
        "formula_version": FORMULA_VERSION, "base_currency": base, "complete": complete, "label": "Estimate" if complete else "Incomplete estimate",
        "missing": list(dict.fromkeys(missing)), "warnings": warnings, "steps": steps, "rounding": "Half-up to 0.01 for display; full precision inside the calculation",
        "known_subtotal": money(sum(known, Decimal(0))) if known else None,
        "totals": {"merchandise": money(goods), "charges": money(charges) if charges_ok else None, "duty": money(duty) if duty_ok else None, "tax": money(tax) if tax_ok else None, "cash_outlay": money(cash),
                   "recoverable_tax": money(recoverable), "economic_cost": money(economic), "cost_per_unit": money(per_unit), "revenue": money(revenue), "gross_profit": money(profit),
                   "gross_margin_percent": money(margin), "markup_percent": money(markup), "target_price": money(target_price)},
    }


VARIABLES = ("unit_price", "quantity", "sale_price", "freight", "duty_rate", "exchange_rate")


def sensitivity(inputs: dict, variable: str, values: list[str]) -> list[dict]:
    """Recalculate for values the user supplies. These are what-if inputs, not forecasts."""
    import copy

    if variable not in VARIABLES:
        raise ValidationFailed("Unknown variable")
    if not 1 <= len(values) <= 15:
        raise ValidationFailed("Give between 1 and 15 values")
    out = []
    for v in values:
        x = copy.deepcopy(inputs)
        if variable in ("unit_price", "quantity", "sale_price"):
            x[variable] = v
        elif variable == "duty_rate":
            x["duty"] = {**(x.get("duty") or {}), "rate_percent": v}
        elif variable == "exchange_rate":
            if not x.get("rates"):
                raise ValidationFailed("The scenario has no exchange rate to vary")
            x["rates"][0]["rate"] = v
        else:
            rows = [c for c in x.get("components", []) if c["kind"] == "freight" and not c.get("included_in_price")]
            if not rows:
                raise ValidationFailed("The scenario has no separate freight cost to vary")
            rows[0]["amount"] = v
        r = calculate(x)
        fixed_bases = [n for n in ("duty", "tax") if (x.get(n) or {}).get("base") not in (None, "")] if variable in ("unit_price", "quantity", "freight", "exchange_rate", "duty_rate") else []
        out.append({"value": v, "complete": r["complete"], **{k: r["totals"][k] for k in ("economic_cost", "cost_per_unit", "gross_profit", "gross_margin_percent")},
                    "note": f"The entered base of {' and '.join(fixed_bases)} is unchanged" if fixed_bases else None})
    return out


SYNTHETIC_FIXTURE = {
    "base_currency": "EUR", "quantity": "100", "unit": "piece", "unit_price": "10", "price_currency": "EUR", "incoterm": "EXW", "not_applicable": ["insurance"],
    "components": [{"kind": "freight", "amount": "100", "currency": "EUR"}, {"kind": "other", "label": "Other costs", "amount": "40", "currency": "EUR"}],
    "duty": {"base": "1100", "rate_percent": "10", "confirmed": True, "source": "Fictional rate for demonstration"},
    "tax": {"base": "1250", "rate_percent": "20", "recoverable_percent": "100", "confirmed": True, "source": "Fictional rate for demonstration"},
    "sale_price": "20", "sale_currency": "EUR", "target_margin_percent": "37.5",
}
