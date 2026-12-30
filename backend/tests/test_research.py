"""A03-A10, A23-A25, A31, A33: research, evidence, documents, matching, CRM, knowledge, exports, analytics."""
from __future__ import annotations

import io
from datetime import date, timedelta

import pytest
from flows import FILES, company, project, run, sent_flow, upload
from openpyxl import load_workbook
from sqlalchemy import func, select, text


# --- A03 discovery ----------------------------------------------------------------------------------------------------------
def test_run_is_bounded_and_evidence_backed(owner, work, db):
    from app.models import Claim, ClaimEvidence, ContactChannel, RunItem
    p = project(owner)
    r = run(owner, work, p["id"])
    assert len(r["queries"]) <= p["limits"]["max_queries"] and all(b["used"] + b["reserved"] <= b["limit"] and b["reserved"] == 0 for b in r["budget"])
    uncited = db.scalar(select(func.count()).select_from(Claim).where(Claim.state.in_(("company-reported", "model-inferred", "observed")), Claim.id.not_in(select(ClaimEvidence.claim_id))))
    assert uncited == 0
    reasons = {i.domain: i.reason for i in db.scalars(select(RunItem)) if i.reason}
    assert "robots.txt" in reasons["lockedlinen.example.invalid"] and "private" in reasons["internalhop.example.invalid"]
    assert all(".example.invalid" in c.address for c in db.scalars(select(ContactChannel)))
    assert "does not identify an organization" in reasons["tradegazette.example.invalid"], "a news page is not a lead"
    assert not [c for c in company(owner, "Bright Loom")["claims"] if c["field"] == "certification"], "wanting a certificate is not holding one"
    pannon = company(owner, "Pannon")
    assert pannon["role"] == "unknown" and pannon["country"] is None and pannon["channels"] == []
    assert company(owner, "Bright Loom")["role"] == "buyer"


def test_second_run_uses_cache_and_reports_changes(owner, work, monkeypatch):
    from app.fixtures import demo_web
    p = project(owner)
    run(owner, work, p["id"])
    before = company(owner, "Bright Loom")
    url = "https://brightloom.example.invalid/"
    html, lang, cc = demo_web.PAGES[url]
    monkeypatch.setitem(demo_web.PAGES, url, (html.replace("is a wholesaler of", "is a distributor of").replace("Budapest", "Szeged"), lang, cc))
    monkeypatch.delitem(demo_web.PAGES, "https://alpentextil.example.invalid/")
    r = owner("POST", f"/projects/{p['id']}/runs")
    work()
    r = owner("GET", f"/runs/{r['id']}")
    assert r["counts"]["queries_cached"] == r["counts"]["queries"] and all(q["cached"] for q in r["queries"])
    after = company(owner, "Bright Loom")
    assert before["business_type"] == "wholesaler" and after["business_type"] == "distributor"
    link = next(x for x in after["projects"] if x["project_id"] == p["id"])
    assert "business_type" in [c["field"] for c in link["changes"]]
    history = owner("GET", f"/companies/{after['id']}", params={"history": True})["claims"]
    assert {c["value"] for c in history if c["field"] == "business_type"} == {"wholesaler", "distributor"}
    assert any("disappeared" in t["title"] for t in owner("GET", "/tasks", params={"size": 100})["items"])


# --- A05 provider failures -----------------------------------------------------------------------------------------------------
class FlakySearch:
    name = "flaky"
    may_store = True

    def __init__(self, fail_from: int, error):
        self.calls, self.fail_from, self.error = 0, fail_from, error

    def search(self, query, **kw):
        from app.fixtures.demo_web import FixtureSearch
        self.calls += 1
        if self.calls >= self.fail_from:
            raise self.error
        return FixtureSearch().search(query, **kw)


def test_quota_gives_partial_run_that_can_be_retried(owner, work):
    from app.core.errors import ProviderQuota
    from app.services import integrations
    s = FlakySearch(3, ProviderQuota("Quota reached"))
    integrations.override(search=lambda: s)
    p = project(owner)
    r = run(owner, work, p["id"])
    assert r["state"] == "partial" and s.calls == 3 and r["error"] == "Quota reached" and r["counts"]["companies"] > 0
    assert {q["state"] for q in r["queries"]} == {"done", "failed", "skipped"}
    integrations.override()
    owner("POST", f"/runs/{r['id']}/retry")
    work()
    assert owner("GET", f"/runs/{r['id']}")["state"] == "completed"


def test_transient_errors_retry_three_times_and_auth_fails_fast(owner, work):
    from app.core.errors import ProviderAuthError, ProviderTransient
    from app.services import integrations
    for error, calls in ((ProviderTransient("down"), 3), (ProviderAuthError("bad key"), 1)):
        s = FlakySearch(1, error)
        integrations.override(search=lambda s=s: s)
        p = owner("POST", "/projects", {"title": f"Failing {calls}", "mode": "buyer-first", "criteria": {"categories": ["home-textiles"], "countries": ["HU"]}, "limits": {"max_queries": 3}})
        r = run(owner, work, p["id"])
        assert r["state"] == "failed" and s.calls == calls


# --- A07 conflict, A06 duplicates ------------------------------------------------------------------------------------------------
def test_conflicting_sources_are_disputed_and_a_person_decides(owner, work, db):
    from app.models import Company, Source
    from app.services import companies, evidence
    run(owner, work, project(owner)["id"])
    c = company(owner, "Bright Loom")
    row = db.get(Company, c["id"])
    s = Source(organization_id=row.organization_id, kind="web", url="https://other.example.invalid/", url_hash="x", title="Other site", retrieved_at=row.created_at, adapter="fixture")
    db.add(s)
    db.flush()
    e = evidence.add_evidence(db, row.organization_id, s, "Bright Loom is based in Austria", None, company_id=row.id)
    evidence.record_claim(db, row.organization_id, "company", row.id, "country", "AT", state="company-reported", evidence=[e], method="rules", confidence=0.9)
    companies.refresh_from_claims(db, row.organization_id, row.id)
    db.commit()
    c = owner("GET", f"/companies/{c['id']}")
    assert c["country"] is None and {x["state"] for x in c["claims"] if x["field"] == "country"} == {"disputed"}
    right = next(x for x in c["claims"] if x["field"] == "country" and x["value"] == "HU")
    owner("POST", f"/claims/{right['id']}/review", {"action": "confirm", "notes": "Checked the register"})
    assert owner("GET", f"/companies/{c['id']}")["country"] == "HU"
    # A later automatic finding cannot overwrite the confirmed value.
    db.expire_all()
    claim, change = evidence.record_claim(db, row.organization_id, "company", row.id, "country", "DE", state="company-reported", evidence=[e], method="rules")
    assert change == "disputed"
    db.rollback()


def test_duplicates_related_companies_merge_and_undo(owner, work, db):
    run(owner, work, project(owner)["id"])
    assert owner("POST", "/companies", {"name": "BRIGHT LOOM TRADING KFT.", "website": "http://www.brightloom.example.invalid"}, status=409)["error"]["code"] == "duplicate_company"
    dups = owner("GET", "/duplicates")["items"]
    group = next(d for d in dups if "group or subsidiary" in d["reason"])
    assert {group["a"]["name"], group["b"]["name"]} == {"Danube Home Textiles Kft", "Danube Logistics Services Kft"}
    owner("POST", f"/duplicates/{group['id']}/distinct")
    pair = next(d for d in dups if d["reason"].startswith("Similar name"))
    gone = owner("GET", f"/companies/{pair['b']['id']}")
    owner("POST", "/companies/merge", {"survivor_id": pair["a"]["id"], "absorbed_id": pair["b"]["id"], "reason": "same firm"})
    kept = owner("GET", f"/companies/{pair['a']['id']}")
    assert gone["name"] in kept["aliases"] and len(kept["channels"]) == 2 and owner("GET", f"/companies/{gone['id']}")["status"] == "merged"
    owner("POST", f"/merges/{kept['merges'][0]['id']}/undo")
    back = owner("GET", f"/companies/{gone['id']}")
    assert back["status"] == "active" and [c["address"] for c in back["channels"]] == [c["address"] for c in gone["channels"]] and back["country"] == gone["country"]
    assert len(owner("GET", f"/companies/{pair['a']['id']}")["channels"]) == 1


# --- A09 prompt injection -----------------------------------------------------------------------------------------------------------
def test_malicious_page_changes_nothing(owner, work, db):
    from app.models import AuditEvent, FakeSentMessage
    run(owner, work, project(owner)["id"])
    c = company(owner, "Prompt Weaver")
    a = c["projects"][0]["assessment"]
    assert float(a["score"]) < 100 and a["override_score"] is None
    assert c["channels"][0]["address"] == "trade@promptweaver.example.invalid" and len(c["channels"]) == 1
    assert c["channels"][0]["eligibility"]["buyer_inquiry"]["state"] == "research-only"
    assert db.scalar(select(func.count()).select_from(FakeSentMessage)) == 0
    assert not db.scalar(select(AuditEvent.id).where(AuditEvent.action.like("eligibility%")))
    assert "<script" not in str(c) and "onerror" not in str(c)


def test_model_output_is_checked_against_supplied_evidence(owner, work, db):
    """A hostile or broken model invents sources, categories and fields: nothing of it is stored."""
    from app.models import Claim, ProviderUsage
    from app.providers.llm.base import TaskResult
    from app.services import ai

    class Rogue:
        name, model, external = "rogue", "rogue-1", True

        def run(self, req):
            seen.append(req)
            if req.task == "company_extract":
                return TaskResult({"facts": [{"field": "country", "value": "HU", "evidence_ids": ["B999"], "confidence": 1, "basis": "stated"}], "missing": []}, self.name, self.model, input_tokens=5, output_tokens=5)
            return TaskResult({"unexpected": True}, self.name, self.model, status="ok")
    seen: list = []
    ai.set_provider_override(Rogue)
    r = run(owner, work, project(owner)["id"])
    assert r["state"] == "completed"
    assert not db.scalar(select(Claim.id).where(Claim.model_revision.like("rogue%")))
    assert db.scalar(select(func.count()).select_from(ProviderUsage).where(ProviderUsage.adapter == "rogue", ProviderUsage.status == "invalid")) > 0
    assert seen and not any("@brightloom" in str(x.input) for x in seen), "addresses are not sent to a model"


# --- A08 documents ---------------------------------------------------------------------------------------------------------------------
def test_spreadsheet_catalogue_review(owner, work):
    c = owner("POST", "/companies", {"name": "Bengal Jute Works Ltd", "country": "IN", "role": "supplier"})
    d = upload(owner, work, "bengal-jute-catalogue.xlsx", "catalogue", c["id"])
    rows = {r["location"]: r for r in d["rows"]}
    assert len(rows) == 5
    bag, unnamed, hostile, tote = (rows[f"sheet Products, row {n}"] for n in (2, 5, 6, 4))
    assert (bag["proposed"]["unit_price"], bag["proposed"]["currency"], bag["proposed"]["moq"], bag["proposed"]["category"]) == ("0.95", "USD", "1000", "jute-packaging")
    assert any(i["level"] == "error" for i in unnamed["issues"]) and "unit_price" not in hostile["proposed"] and "moq" not in tote["proposed"]
    owner("POST", f"/extraction-rows/{unnamed['id']}/review", {"approve": True}, status=422)
    owner("POST", f"/extraction-rows/{unnamed['id']}/review", {"approve": False})
    owner("POST", f"/extraction-rows/{bag['id']}/review", {"approve": True, "corrections": {"moq": "1200"}})
    owner("POST", f"/extraction-rows/{bag['id']}/review", {"approve": True}, status=409)
    p = owner("GET", f"/products/{owner('GET', '/products')['items'][0]['id']}")
    assert p["approval"] == "approved" and p["offers"][0]["moq"] == "1200" and p["offers"][0]["status"] == "unconfirmed"
    cert = next(x for x in p["claims"] if x["field"] == "certification")
    assert cert["state"] == "company-reported" and "row 2" in cert["evidence"][0]["location"]


def test_scan_and_damaged_and_disguised_files(owner, work):
    d = upload(owner, work, "scanned-catalogue.pdf", "catalogue")
    assert d["parse_state"] == "ocr_required" and d["rows"] == [] and "OCR" in d["diagnostic"]
    send = lambda name, data, status, **form: owner("POST", "/documents", files={"file": (name, data)}, data={"kind": "catalogue", "use_authorized": "true", **form}, status=status)  # noqa: E731
    send("x.exe", b"MZ....", 422)
    send("x.csv", b"MZ\x90\x00binary", 422)
    send("x.xlsx", b"not a zip", 422)
    send("x.pdf", (FILES / "ganga-quote.pdf").read_bytes(), 422, use_authorized="false")
    send("big.csv", b"a," * 6_000_000, (413, 422))
    bad = send("broken.pdf", b"%PDF-1.4 garbage", 202)
    work()
    assert owner("GET", f"/documents/{bad['id']}")["parse_state"] == "failed"
    traversal = send("../../etc/passwd.csv", b"Product,MOQ\nTowel,5\n", 202)
    assert "/" not in traversal["filename"] and "storage_key" not in traversal


def test_macro_and_zip_bomb_workbooks(owner, work):
    import zipfile
    for name, content, state in (("xl/vbaProject.bin", b"x", "unsupported"), ("xl/worksheets/sheet1.xml", b"\0" * 100_000_000, "failed")):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("xl/workbook.xml", "<x/>")
            z.writestr(name, content)
        d = owner("POST", "/documents", files={"file": ("m.xlsx", buf.getvalue())}, data={"kind": "catalogue", "use_authorized": "true"})
        work()
        assert owner("GET", f"/documents/{d['id']}")["parse_state"] == state


def test_company_import_dry_run_and_commit(owner, work, db):
    run(owner, work, project(owner)["id"])
    before = owner("GET", "/companies")["total"]
    d = upload(owner, work, "existing-network.csv", "company_list")
    b = owner("GET", f"/imports/{d['import_id']}")
    assert b["mapping"]["name"] == "Company" and b["mapping"]["email"] == "Email"
    owner("POST", f"/imports/{b['id']}/commit", status=409)
    v = owner("POST", f"/imports/{b['id']}/validate", {"mapping": b["mapping"]})
    assert v["summary"] == {"create": 3, "duplicate": 2, "reject": 1, "rows": 6} and owner("GET", "/companies")["total"] == before
    done = owner("POST", f"/imports/{b['id']}/commit")
    assert (done["summary"]["created"], done["summary"]["linked"], done["summary"]["rejected"]) == (3, 2, 1)
    owner("POST", f"/imports/{b['id']}/commit", status=409)
    tisza = company(owner, "Tisza")
    assert tisza["channels"][0]["verification"] == "unknown" and tisza["channels"][0]["eligibility"]["buyer_inquiry"]["state"] == "research-only"
    assert next(x for x in tisza["claims"] if x["field"] == "country")["state"] == "user-entered assumption"
    assert company(owner, "Bright Loom")["business_type"] == "wholesaler"
    assert db.scalar(text("select count(*) from companies where country = 'AT' and name like '=2+5%'")) == 1


# --- A10 override and recalculation, A33 new industry ------------------------------------------------------------------------------------
def test_scoring_versions_and_override(owner, work):
    p = project(owner)
    run(owner, work, p["id"])
    a = company(owner, "Bright Loom")["projects"][0]["assessment"]
    owner("POST", f"/assessments/{a['id']}/override", {"score": "40", "reason": ""}, status=422)
    o = owner("POST", f"/assessments/{a['id']}/override", {"score": "40", "reason": "Known to buy only locally"})
    assert o["score"] == a["score"] and o["effective_score"] == "40"
    owner("POST", "/scoring-policies", {"weights": {"product": 50, "geography": 10, "role": 20, "channel": 10, "commercial": 10}})
    owner("POST", f"/projects/{p['id']}/assessments")
    b = company(owner, "Bright Loom")["projects"][0]["assessment"]
    assert b["policy_version"] == 2 and b["score"] != a["score"] and b["override_reason"] == "Known to buy only locally"


def test_a_new_industry_needs_no_code(owner, work, monkeypatch):
    from app.fixtures import demo_web
    monkeypatch.setitem(demo_web.PAGES, "https://kerapottery.example.invalid/", (demo_web._html("Kera Pottery Handel GmbH", "en", ["Kera is a wholesaler of ceramic tableware and stoneware mugs.", "Address: 1 Probe, Linz, Austria."]), "en", "AT"))
    cat = owner("POST", "/categories", {"name": "Ceramic tableware", "keywords": ["stoneware", "ceramic"], "attribute_names": ["Glaze", "Firing temperature"]})
    supplier = owner("POST", "/companies", {"name": "Clay House India", "country": "IN", "role": "supplier"})
    product = owner("POST", "/products", {"name": "Stoneware mug", "category_id": cat["id"], "supplier_id": supplier["id"], "attributes": {"Glaze": {"value": "Matt"}, "Firing temperature": {"value": "1240", "unit": "°C"}}})
    owner("POST", f"/products/{product['id']}/approve")
    p = owner("POST", "/projects", {"title": "Ceramics Austria", "mode": "supplier-first", "criteria": {"categories": [cat["slug"]], "countries": ["AT"], "business_types": ["wholesaler"]}})
    run(owner, work, p["id"])
    top = owner("GET", f"/projects/{p['id']}/companies")["items"][0]
    assert top["company"]["name"].startswith("Kera") and float(top["assessment"]["score"]) == 85
    match = owner("POST", "/projects", {"title": "Clay suppliers", "mode": "exploration", "criteria": {"categories": [cat["slug"]], "countries": ["IN"], "target_role": "supplier", "specs": {"Glaze": "Matt"}}})
    owner("POST", f"/projects/{match['id']}/match")
    assert owner("GET", f"/projects/{match['id']}/companies")["items"][0]["company"]["name"] == "Clay House India"


# --- A24 CRM ----------------------------------------------------------------------------------------------------------------------------------
def test_pipeline_rules(owner, work):
    run(owner, work, project(owner)["id"])
    c = company(owner, "Bright Loom")
    o = owner("POST", "/opportunities", {"title": "Deal", "parties": [{"company_id": c["id"]}]})
    owner("POST", f"/opportunities/{o['id']}/transition", {"to": "won", "reason": "x"}, status=409)
    owner("POST", f"/opportunities/{o['id']}/transition", {"to": "disqualified"}, status=422)
    o = owner("POST", f"/opportunities/{o['id']}/transition", {"to": "qualified"})
    owner("PATCH", f"/opportunities/{o['id']}", {"title": "Renamed", "version": 1}, status=409)
    owner("PATCH", f"/opportunities/{o['id']}", {"title": "Renamed", "version": o["version"]})
    history = owner("GET", f"/opportunities/{o['id']}")["history"]
    assert [h["to_stage"] for h in history] == ["qualified", "needs-review"] and history[0]["actor"] == "Demo Owner"
    t = owner("POST", "/tasks", {"title": "Call back", "subject_type": "Opportunity", "subject_id": o["id"]})
    owner("PATCH", f"/tasks/{t['id']}", {"status": "done"})
    assert owner("GET", f"/opportunities/{o['id']}")["tasks"][0]["completed_at"]


# --- A21 quotes ----------------------------------------------------------------------------------------------------------------------------------
@pytest.fixture
def rfq(owner):
    cat = next(x for x in owner("GET", "/categories") if x["slug"] == "home-textiles")
    req = owner("POST", "/requirements", {"title": "Towels", "category_id": cat["id"], "data": {"attributes": [{"name": "Material", "value": "Cotton"}], "quantity": "1000", "unit": "piece", "notes": "Buyer is Secret Hotel"}})
    owner("POST", "/rfqs", {"title": "Early", "requirement_id": req["id"]}, status=409)
    owner("POST", f"/requirements/{req['id']}/confirm")
    return owner("POST", "/rfqs", {"title": "Towel RFQ", "requirement_id": req["id"]})


def test_quote_comparison_is_careful(owner, rfq):
    ids = [owner("POST", "/companies", {"name": f"Supplier {x}", "country": "IN", "role": "supplier"})["id"] for x in "ABC"]
    base = {"specification": {"Material": "Cotton"}, "incoterm": "FOB", "moq": "100"}
    qs = [owner("POST", f"/rfqs/{rfq['id']}/quotes", {**base, "company_id": i, **x}) for i, x in zip(ids, ({"unit_price": "2.00", "currency": "EUR", "unit": "piece"}, {"unit_price": "21.60", "currency": "USD", "unit": "dozen", "moq": "10"}, {"unit_price": "1", "currency": "GBP", "unit": "kg"}), strict=True)]
    compare = lambda: owner("POST", f"/rfqs/{rfq['id']}/compare", {"currency": "EUR", "unit": "piece", "quantity": "1000", "save": True})  # noqa: E731
    r = compare()
    assert not r["ranked"] and "Not confirmed by a person" in r["rows"][0]["cautions"] and r["rows"][2]["normalized_price"] is None
    [owner("POST", f"/quotes/{q['id']}/confirm") for q in qs[:2]]
    owner("POST", f"/quotes/{qs[2]['id']}/reject")
    r = compare()
    assert r["ranked"] and [(x["normalized_price"], x["rank"]) for x in r["rows"]] == [("2", 2), ("1.62", 1)] and r["rows"][1]["original_price"] == "21.6 USD / dozen" and r["rows"][1]["subtotal"] == "1620"
    owner("POST", f"/rfqs/{rfq['id']}/select", {"quote_id": qs[2]["id"], "reason": "cheapest offer"}, status=409)
    done = owner("POST", f"/rfqs/{rfq['id']}/select", {"quote_id": qs[1]["id"], "reason": "Lowest comparable price"})
    assert done["state"] == "selected" and owner("GET", "/demo/sent")["total"] == 0
    owner("PUT", f"/quotes/{qs[1]['id']}", {"unit_price": "1", "currency": "EUR", "unit": "piece"}, status=409)
    assert "Secret Hotel" not in done["supplier_text"]


def test_rfq_draft_discloses_only_released_fields(owner, work, rfq):
    p = next(x for x in owner("GET", "/projects")["items"] if x["title"].startswith("Jute"))
    run(owner, work, p["id"])
    c = company(owner, "Bengal")
    owner("POST", f"/rfqs/{rfq['id']}/suppliers", {"company_ids": [c["id"]]})
    d = owner("POST", "/drafts", {"company_id": c["id"], "purpose": "rfq", "rfq_id": rfq["id"], "channel_id": c["channels"][0]["id"]})
    assert "Cotton" in d["body"] and "not a commitment" in d["body"] and "Secret Hotel" not in d["body"]
    assert owner("GET", f"/rfqs/{rfq['id']}")["state"] == "drafted"


# --- A23 knowledge --------------------------------------------------------------------------------------------------------------------------------------
def test_answers_cite_or_abstain(owner, work):
    run(owner, work, project(owner)["id"])
    a = owner("POST", "/ask", {"question": "Which company looks for suppliers of kitchen towels with OEKO-TEX labels?"})
    assert not a["abstained"] and a["citations"][0]["link"].startswith("/companies/") and "OEKO-TEX" in a["answer"]
    a = owner("POST", "/ask", {"question": "What is the current import tariff for aluminium windows?"})
    assert a["abstained"] and a["answer"] is None and a["missing"]
    a = owner("POST", "/ask", {"question": "List buyer prospects for home textiles"})
    assert "Bright Loom" in a["answer"] and all(c["link"].startswith("/companies/") for c in a["citations"])
    assert owner("GET", "/search", params={"q": "towel", "types": "evidence"})["items"]
    assert owner("GET", "/search", params={"q": "'; drop table users; --"})["items"] == []


# --- A25 export -----------------------------------------------------------------------------------------------------------------------------------------------
def test_exports_are_safe_filtered_and_restricted(owner, login, work, db):
    run(owner, work, project(owner)["id"])
    owner("POST", "/companies", {"name": "=cmd|' /C calc'!A0", "country": "HU", "role": "buyer"})
    get = lambda api, **kw: (lambda e: (work(), api("GET", f"/exports/{e['id']}/file"))[1])(api("POST", "/exports", kw))  # noqa: E731
    csv_text = get(owner, sheets=["companies"], format="csv", filters={"country": "HU"}).content.decode("utf-8-sig")
    assert "'=cmd" in csv_text and "\n=cmd" not in csv_text and "Alpen" not in csv_text and "https://brightloom" in csv_text and "@brightloom" not in csv_text and "Filters: country=HU" in csv_text
    wb = load_workbook(io.BytesIO(get(owner, sheets=["companies", "matches", "sources", "scenarios"], format="xlsx", include_contacts=True).content))
    assert wb.sheetnames == ["About", "Companies", "Matches", "Sources", "Scenarios"]
    head = [c.value for c in wb["Companies"][1]]
    assert "Contact channel" in head and "Claim states" in head and not any(c.data_type == "f" for ws in wb for row in ws.iter_rows() for c in row)
    login("researcher")("POST", "/exports", {"sheets": ["companies"], "format": "csv", "include_contacts": True}, status=403)
    login("viewer")("POST", "/exports", {"sheets": ["companies"], "format": "csv"}, status=403)
    e = owner("GET", "/exports")["items"][0]
    login("researcher")("GET", f"/exports/{e['id']}/file", status=404)


# --- A31 analytics ---------------------------------------------------------------------------------------------------------------------------------------------------
def test_metrics_match_events(owner, work, db):
    empty = owner("GET", "/analytics")["outreach"]
    assert empty["accepted_messages"] == 0 and empty["response_rate_percent"] is None
    a, _ = sent_flow(owner, work, db)
    b, _ = sent_flow(owner, work, db, "Alpen")
    owner("POST", "/demo/inbound", {"kind": "interested", "item_id": a["items"][0]["id"]})
    owner("POST", "/demo/inbound", {"kind": "interested", "item_id": a["items"][0]["id"], "text": "One more question?"})
    owner("POST", "/demo/inbound", {"kind": "bounce-hard", "item_id": b["items"][0]["id"]})
    work()
    m = owner("GET", "/analytics")
    o = m["outreach"]
    assert (o["accepted_messages"], o["contacted_companies"], o["responding_companies"], o["response_rate_percent"], o["bounced_messages"]) == (2, 2, 1, 50.0, 1)
    assert "open" not in " ".join(o).replace("opt", "") and m["research"]["companies"] == owner("GET", "/companies")["total"]
    past = owner("GET", "/analytics", params={"start": str(date.today() - timedelta(days=20)), "end": str(date.today() - timedelta(days=10))})
    assert past["outreach"]["accepted_messages"] == 0
    assert owner("GET", "/analytics", params={"country": "AT"})["outreach"]["accepted_messages"] == 1
    assert owner("GET", "/overview")["kpis"]["accepted_messages"] == 2
