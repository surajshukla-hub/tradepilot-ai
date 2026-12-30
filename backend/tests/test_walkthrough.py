"""The complete demo journey, through the HTTP API, worker and database."""
from flows import approve_channel, campaign, company, due_now, project, run, upload


def test_full_journey(owner, work, db):
    # 1-2. Buyer-first research, sources, duplicate, qualification
    p = project(owner)
    r = run(owner, work, p["id"])
    assert r["state"] == "completed", r["diagnostics"]
    assert r["counts"]["companies"] >= 6 and r["counts"]["excluded"] >= 1
    rows = owner("GET", f"/projects/{p['id']}/companies", params={"size": 100})["items"]
    by_name = {x["company"]["name"]: x for x in rows}
    assert by_name["Kis Otthon Webshop"]["state"] == "excluded"
    bright = company(owner, "Bright Loom")
    assert all(c["evidence"] for c in bright["claims"]), "every researched claim has evidence"
    dups = owner("GET", "/duplicates")["items"]
    similar = next(d for d in dups if d["reason"].startswith("Similar name"))
    keep, gone = sorted((similar["a"], similar["b"]), key=lambda c: "danubehometextiles." not in (c["domain"] or ""))
    owner("POST", "/companies/merge", {"survivor_id": keep["id"], "absorbed_id": gone["id"], "reason": "Same address"})

    # 3. Supplier-first from an approved catalogue
    ganga = owner("POST", "/companies", {"name": "Ganga Weave Exports Pvt Ltd", "website": "https://gangaweave.example.invalid", "country": "India", "role": "supplier"})
    doc = upload(owner, work, "ganga-weave-catalogue.pdf", "catalogue", ganga["id"])
    assert doc["parse_state"] == "parsed" and len(doc["rows"]) == 3
    towel = next(x for x in doc["rows"] if "towel" in x["proposed"]["name"])
    owner("POST", f"/extraction-rows/{towel['id']}/review", {"approve": True})
    supplier_first = owner("POST", "/projects", {"title": "Buyers for the Ganga catalogue", "mode": "supplier-first", "document_id": doc["id"], "criteria": {"categories": ["home-textiles"], "countries": ["HU", "AT", "RO"], "target_role": "buyer"}})
    assert run(owner, work, supplier_first["id"])["state"] == "completed"
    cmp = owner("GET", f"/projects/{supplier_first['id']}/compare", params={"ids": [bright["id"], company(owner, "Alpen")["id"]]})
    assert len(cmp) == 2 and all(x["assessment"] for x in cmp)

    # 4. Opportunities, tasks, two distinct grounded drafts
    alpen = company(owner, "Alpen")
    product = owner("GET", "/products")["items"][0]
    o1 = owner("POST", "/opportunities", {"title": "Bright Loom towels", "origin": "match", "project_id": p["id"], "stage": "qualified", "parties": [{"company_id": bright["id"], "product_id": product["id"]}]})
    owner("POST", "/opportunities", {"title": "Alpen bed linen", "stage": "qualified", "parties": [{"company_id": alpen["id"]}]})
    owner("POST", "/tasks", {"title": "Check specification", "subject_type": "Opportunity", "subject_id": o1["id"]})
    d1 = owner("POST", "/drafts", {"company_id": bright["id"], "purpose": "buyer_inquiry", "channel_id": bright["channels"][0]["id"], "opportunity_id": o1["id"]})
    d2 = owner("POST", "/drafts", {"company_id": alpen["id"], "purpose": "buyer_inquiry", "channel_id": alpen["channels"][0]["id"], "language": "de"})
    assert d1["body"] != d2["body"] and d1["evidence"] and "STOP" in d1["body"] and not [f for f in d1["flags"] if f["severity"] == "block"]

    # 5. Research-only contact is blocked, eligible one is sent once
    d1, d2 = (owner("POST", f"/drafts/{d['id']}/approve", {"revision": 1}) for d in (d1, d2))
    approve_channel(owner, bright)
    c = campaign(owner, [d1, d2])
    states = {i["company"]: (i["state"], i["block_code"]) for i in c["items"]}
    assert states["Alpen Textilhandel GmbH"] == ("blocked", "not_authorized")
    due_now(db)
    work()
    c = owner("GET", f"/campaigns/{c['id']}")
    item = next(i for i in c["items"] if i["company"].startswith("Bright"))
    assert item["state"] == "accepted" and c["state"] == "partial"
    assert owner("GET", "/demo/sent")["total"] == 1
    assert owner("GET", f"/opportunities/{o1['id']}")["stage"] == "awaiting-response"

    # 6. Reply, then opt-out
    owner("POST", "/demo/inbound", {"kind": "interested", "item_id": item["id"]})
    work()
    t = owner("GET", "/threads")["items"][0]
    assert t["classification"] in ("interested", "request-information") and t["company"].startswith("Bright")
    o = owner("GET", f"/opportunities/{o1['id']}")
    assert o["stage"] == "responded" and o["needs_attention"]
    assert any(x["kind"] == "inbox" for x in owner("GET", "/tasks")["items"])
    owner("POST", "/demo/inbound", {"kind": "opt-out", "item_id": item["id"]})
    work()
    assert owner("GET", f"/companies/{bright['id']}")["channels"][0]["eligibility"]["buyer_inquiry"]["state"] == "suppressed"

    # 7. RFQ with two quotes, comparison and scenario
    cat = next(x for x in owner("GET", "/categories") if x["slug"] == "home-textiles")
    req = owner("POST", "/requirements", {"title": "Kitchen towels", "category_id": cat["id"], "opportunity_id": o1["id"], "data": {"attributes": [{"name": "Material", "value": "Cotton"}, {"name": "Size", "value": "50 x 70 cm"}], "quantity": "2000", "unit": "piece", "target_price": "1.50 EUR"}})
    owner("POST", f"/requirements/{req['id']}/confirm")
    rfq = owner("POST", "/rfqs", {"title": "Kitchen towels 2000", "requirement_id": req["id"]})
    cands = owner("GET", f"/rfqs/{rfq['id']}/candidates")
    assert cands[0]["company"].startswith("Ganga") and "1.50" not in owner("GET", f"/rfqs/{rfq['id']}")["supplier_text"]
    bengal = owner("POST", "/companies", {"name": "Bengal Jute Works Ltd", "website": "https://bengaljute.example.invalid", "country": "IN", "role": "supplier"})
    owner("POST", f"/rfqs/{rfq['id']}/suppliers", {"company_ids": [ganga["id"], bengal["id"]]})
    q1 = owner("POST", f"/rfqs/{rfq['id']}/quotes/extract", {"document_id": upload(owner, work, "ganga-quote.pdf", "quote", ganga["id"])["id"]})[0]
    q2 = owner("POST", f"/rfqs/{rfq['id']}/quotes/extract", {"document_id": upload(owner, work, "bengal-quote.txt", "quote", bengal["id"])["id"]})[0]
    assert (q1["unit_price"], q1["currency"], q1["unit"], q1["incoterm"]) == ("1.6", "USD", "piece", "FOB")
    assert (q2["unit_price"], q2["currency"], q2["unit"], q2["moq"], q2["lead_time_days"]) == ("1740", "INR", "dozen", "100", 49)
    for q in (q1, q2):
        assert q["state"] == "proposed"
        owner("POST", f"/quotes/{q['id']}/confirm")
    result = owner("POST", f"/rfqs/{rfq['id']}/compare", {"currency": "EUR", "unit": "piece", "quantity": "2000"})
    assert [r["normalized_price"] for r in result["rows"]] == ["1.44", "1.595"] and not result["ranked"]  # different Incoterms
    s = owner("POST", f"/scenarios/from-quote/{q1['id']}")
    assert not s["result"]["complete"] and s["result"]["totals"]["cash_outlay"] is None

    # 8. Cited answer, metrics, export
    a = owner("POST", "/ask", {"question": "Which suppliers have a documented MOQ under 1000?"})
    assert not a["abstained"] and a["citations"] and "500" in a["answer"]
    m = owner("GET", "/analytics")["outreach"]
    assert (m["accepted_messages"], m["contacted_companies"], m["responding_companies"], m["response_rate_percent"]) == (1, 1, 1, 100.0)
    e = owner("POST", "/exports", {"sheets": ["companies", "quotes"], "format": "xlsx"})
    work()
    assert owner("GET", f"/exports/{e['id']}/file").content[:2] == b"PK"
