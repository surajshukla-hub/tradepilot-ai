"""Pure logic: economics, scoring, normalization, text checks, redaction, configuration."""
from __future__ import annotations

import copy
from decimal import Decimal

import pytest

from app.core.errors import ValidationFailed
from app.services import economics, scoring
from app.services.economics import SYNTHETIC_FIXTURE, calculate


# --- A22 economics -------------------------------------------------------------------------------------------------------
def test_reference_fixture_is_exact():
    r = calculate(SYNTHETIC_FIXTURE)
    assert r["complete"] and r["label"] == "Estimate"
    assert r["totals"] == {"merchandise": "1000.00", "charges": "140.00", "duty": "110.00", "tax": "250.00", "cash_outlay": "1500.00", "recoverable_tax": "250.00", "economic_cost": "1250.00", "cost_per_unit": "12.50", "revenue": "2000.00",
                           "gross_profit": "750.00", "gross_margin_percent": "37.50", "markup_percent": "60.00", "target_price": "20.00"}


@pytest.mark.parametrize("change,missing", [
    (lambda x: x["duty"].pop("rate_percent"), "Customs duty"), (lambda x: x["duty"].update(confirmed=False), "Customs duty"), (lambda x: x.pop("tax"), "tax"), (lambda x: x["tax"].pop("recoverable_percent"), "Recoverable"),
    (lambda x: x["components"][0].update(amount=None), "Freight"), (lambda x: x["components"].pop(0), "Freight"), (lambda x: x.pop("quantity"), "Quantity"), (lambda x: x.update(unit_price=None), "Unit price"),
    (lambda x: x.update(price_currency="USD"), "Exchange rate USD"), (lambda x: x.update(not_applicable=[]), "Insurance")])
def test_missing_inputs_never_become_zero(change, missing):
    x = copy.deepcopy(SYNTHETIC_FIXTURE)
    change(x)
    r = calculate(x)
    assert not r["complete"] and r["label"] == "Incomplete estimate"
    assert any(missing in m for m in r["missing"]), r["missing"]
    assert r["totals"]["cash_outlay"] is None and r["totals"]["cost_per_unit"] is None and r["totals"]["gross_profit"] is None


def test_undefined_ratios_and_rounding():
    x = {**copy.deepcopy(SYNTHETIC_FIXTURE), "sale_price": "0"}
    assert calculate(x)["totals"]["gross_margin_percent"] is None
    zero = {"base_currency": "EUR", "quantity": "1", "unit_price": "0", "not_applicable": ["freight", "insurance"], "duty": {"not_applicable": True}, "tax": {"not_applicable": True}, "sale_price": "5"}
    assert calculate(zero)["totals"]["markup_percent"] is None
    third = calculate({**zero, "unit_price": "1", "quantity": "3", "price_currency": "USD", "rates": [{"currency": "USD", "rate": "0.335", "date": "2026-01-01", "source": "x"}]})
    assert third["totals"]["merchandise"] == "1.01"  # 1.005 rounds half-up


def test_rate_direction_tiers_and_loss():
    x = {"base_currency": "EUR", "quantity": "1000", "unit_price": "2", "price_currency": "HUF", "rates": [{"currency": "HUF", "rate": "400", "direction": "from_base"}], "not_applicable": ["freight", "insurance"], "duty": {"not_applicable": True}, "tax": {"not_applicable": True},
         "tiers": [{"min_quantity": "500", "unit_price": "1.8"}, {"min_quantity": "2000", "unit_price": "1"}], "use_tiers": True, "loss_percent": "10"}
    r = calculate(x)
    assert r["totals"]["merchandise"] == "4.50" and r["totals"]["cost_per_unit"] == "0.01"
    assert any("500 units" in s["formula"] for s in r["steps"])


def test_double_counting_is_refused():
    x = {**copy.deepcopy(SYNTHETIC_FIXTURE), "incoterm": "CIF"}
    with pytest.raises(ValidationFailed) as e:
        calculate(x)
    assert e.value.code == "double_count"
    x["components"][0]["included_in_price"] = True
    assert calculate(x)["totals"]["charges"] == "40.00"


@pytest.mark.parametrize("bad", [{"unit_price": "-1"}, {"quantity": "0"}, {"unit_price": "NaN"}, {"unit_price": "abc"}, {"unit_price": 1.5}, {"base_currency": "XXX"}, {"target_margin_percent": "100"}, {"incoterm": "ABC"}])
def test_invalid_inputs_are_rejected(bad):
    with pytest.raises(ValidationFailed):
        calculate({**copy.deepcopy(SYNTHETIC_FIXTURE), **bad})


def test_sensitivity_uses_given_values_only():
    rows = economics.sensitivity(SYNTHETIC_FIXTURE, "freight", ["100", "200"])
    assert [r["economic_cost"] for r in rows] == ["1250.00", "1350.00"]


# --- A10 scoring --------------------------------------------------------------------------------------------------------------
FACTS = {"categories": ["home-textiles"], "country": "HU", "role": "buyer", "business_type": "wholesaler", "consumer_only": False, "moq": None, "certifications": [], "specs": {}, "price": None, "price_currency": None, "confidence": {"country": 0.8, "role": 0.6}, "refs": {}}
CRITERIA = {"categories": ["home-textiles"], "countries": ["HU"], "target_role": "buyer", "business_types": ["wholesaler"]}


def test_known_score_is_deterministic_and_unknown_earns_nothing():
    a, b = (scoring.score(CRITERIA, FACTS, scoring.DEFAULT_WEIGHTS) for _ in range(2))
    assert a == b and a["score"] == Decimal("85.00") and a["known_weight"] == 85 and not a["hard_fail"] and a["evidence_confidence"] == Decimal("0.7")
    empty = scoring.score(CRITERIA, {k: None for k in FACTS} | {"confidence": {}, "refs": {}}, scoring.DEFAULT_WEIGHTS)
    assert empty["score"] == 0 and empty["known_weight"] == 0 and all(c["result"] == "unknown" for c in empty["criteria"])


def test_hard_rules_are_separate_from_the_score():
    r = scoring.score(CRITERIA, {**FACTS, "country": "DE"}, scoring.DEFAULT_WEIGHTS)
    assert r["hard_fail"] and r["score"] == Decimal("65.00")
    r = scoring.score({**CRITERIA, "max_moq": "500", "require_moq": True}, {**FACTS, "moq": "3000"}, scoring.DEFAULT_WEIGHTS)
    assert r["hard_fail"] and next(c for c in r["criteria"] if c["key"] == "commercial")["result"] == "contradicted"
    r = scoring.score({**CRITERIA, "required_certifications": ["GOTS"]}, {**FACTS, "certifications": ["GOTS"]}, scoring.DEFAULT_WEIGHTS)
    assert next(h for h in r["hard_checks"] if "GOTS" in h["rule"])["state"] == "unknown", "a claimed certificate is not a verified one"


def test_weights_must_total_100():
    with pytest.raises(ValidationFailed):
        scoring.check_weights({**scoring.DEFAULT_WEIGHTS, "product": 31})


# --- Normalization, text checks, redaction ---------------------------------------------------------------------------------------
def test_urls_and_names():
    from app.services.textutil import classify_address, find_country, normalize_name, normalize_url
    assert normalize_url("HTTPS://WWW.Example.com:443/a?utm_source=x&id=7&gclid=1#top") == "https://www.example.com/a?id=7"
    assert normalize_name("Danube Home Textiles Kft.") == normalize_name("DANUBE HOME TEXTILES KFT")
    assert normalize_name("Kft") == "kft"
    assert find_country("Offices in Vienna and Budapest") is None and find_country("Based in Győr")[0] == "HU"
    assert classify_address("erik.muster@x.example") == ("individual", "unknown") and classify_address("einkauf@x.example") == ("organizational", "procurement")
    for bad in ("javascript:alert(1)", "ftp://x.example", "http://user:pw@x.example", "file:///etc/passwd", "http://"):
        with pytest.raises(ValidationFailed):
            normalize_url(bad)


@pytest.mark.parametrize("text,code", [("We are GOTS certified.", "certification"), ("We have 20 years of experience.", "experience"), ("We offer the lowest price and a discount.", "discount"), ("Act now!", "urgency"), ("As discussed, here is the offer.", "familiarity"),
                                       ("Our price is EUR 4.50.", "price"), ("We guarantee supply.", "guarantee"), ("You get exclusive rights.", "exclusivity"), ("Dear [NAME]", "placeholder")])
def test_unsupported_statements_are_flagged(text, code):
    from app.services.drafting import check_text
    assert code in [f["code"] for f in check_text("Subject", text, [])]


def test_approved_wording_is_accepted_but_not_a_variation():
    from app.models import ApprovedClaim
    from app.services.drafting import check_text
    claim = ApprovedClaim(wording="We have 15 years of experience in textiles.")
    assert not check_text("Subject", "We have 15 years of experience in textiles.", [claim])
    assert check_text("Subject", "We have 25 years of experience in textiles.", [claim])
    assert "deceptive_subject" in [f["code"] for f in check_text("Re: our order", "Hello there", [])]


def test_logs_are_redacted():
    from app.core.logging import redact
    out = redact("user a.b@corp.example api_key=sk-abcdefghijklmnop123 password: hunter2 postgresql://u:secretpw@db/x")
    assert not any(s in out for s in ("a.b@", "hunter2", "secretpw", "sk-abcdefghijklmnop123"))


def test_spreadsheet_cells_are_neutralized():
    from app.services.exports import safe_cell
    for bad in ("=1+1", "+cmd", "-2+3", "@SUM(A1)", "\t=1", "  =1", "|calc"):
        assert safe_cell(bad).startswith("'")
    assert safe_cell("plain") == "plain" and safe_cell(Decimal("-4")) == Decimal("-4")


@pytest.mark.parametrize("env,message", [({"TP_SECRET_KEY": "short"}, "SECRET_KEY"), ({"TP_LIVE_SENDING_ENABLED": "true"}, "LIVE_SENDING"), ({"TP_PUBLIC_BASE_URL": "http://trade.example.com"}, "https"),
                                         ({"TP_PUBLIC_BASE_URL": "https://trade.example.com"}, "COOKIE_SECURE"), ({"TP_APP_MODE": "live", "TP_DEMO_PASSWORD": "x"}, "DEMO_PASSWORD")])
def test_unsafe_configuration_fails_at_startup(monkeypatch, env, message):  # A32
    from app.core.config import Settings
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    with pytest.raises(ValueError, match=message):
        Settings()


def test_secret_references_cannot_read_other_variables(monkeypatch, tmp_path):
    from app.core.config import resolve_secret
    monkeypatch.setenv("TP_SECRET_MAIL", "value")
    (tmp_path / "s").write_text("from-file\n")
    monkeypatch.setenv("TP_SECRET_AI_FILE", str(tmp_path / "s"))
    assert resolve_secret("TP_SECRET_MAIL") == "value" and resolve_secret("TP_SECRET_AI") == "from-file"
    for bad in ("TP_DATABASE_URL", "PATH", "TP_SECRET_KEY\n", "", None):
        assert resolve_secret(bad) is None


def test_quote_numbers():
    from app.providers.llm.rules import parse_number, quote_fields
    assert [parse_number(x) for x in ("1,740.00", "1.740,50", "1,000", "0,95", "12.5")] == ["1740.00", "1740.50", "1000", "0.95", "12.5"]
    q = quote_fields("Unit price: € 2,35 per piece. MOQ: 1,000 pcs. DAP Budapest. Delivery time 6 weeks. Valid until 2027-03-01")
    assert (q["unit_price"], q["currency"], q["moq"], q["incoterm"], q["lead_time_days"], q["valid_until"]) == ("2.35", "EUR", "1000", "DAP", 42, "2027-03-01")


def test_stop_phrases_ignore_our_own_quoted_footer():
    from app.services.inbox import STOP_CLEAR, STOP_MAYBE, strip_quoted
    reply = "Thanks, please send your catalogue.\n\nOn Mon, 21 Dec 2026 at 10:00, Example wrote:\n> reply with STOP and we will not contact you again"
    assert not STOP_MAYBE.search(strip_quoted(reply))
    for clear in ("STOP", "Stop.", "Please remove us from your list", "Please do not contact us again", "Kérjük, ne írjanak többet", "Bitte keine weiteren E-Mails", "unsubscribe me"):
        assert STOP_CLEAR.search(clear), clear
    for unclear in ("We may stop buying linen in spring", "Please remove the second item from the offer"):
        assert not STOP_CLEAR.search(unclear), unclear
