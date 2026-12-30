"""A11-A19, A26, A27: approval, gates, dispatch safety, replies, suppression, privacy."""
from __future__ import annotations

import threading
from datetime import date, timedelta

import pytest
from flows import approve_channel, campaign, company, draft, due_now, project, run, sent_flow
from sqlalchemy import func, select, text

from app.db.base import utcnow


@pytest.fixture
def ready(owner, work):
    run(owner, work, project(owner)["id"])
    return owner


def item_of(api, c):
    return api("GET", f"/campaigns/{c['id']}")["items"][0]


# --- A11 / A13 content and approval ----------------------------------------------------------------------------------------
def test_fabricated_claims_block_approval(ready):
    c = company(ready, "Bright Loom")
    d = draft(ready, c, approve=False)
    body = d["body"].replace("We are exploring", "We are GOTS certified with 20 years of experience. We are exploring")
    d = ready("PATCH", f"/drafts/{d['id']}", {"body": body, "revision": 1})
    r = ready("POST", f"/drafts/{d['id']}/approve", {"revision": 2}, status=409)
    assert r["error"]["code"] == "draft_flags" and {x["code"] for x in r["error"]["details"]} >= {"certification", "experience"}


@pytest.mark.parametrize("cut", ["STOP", "Demo Owner", "privacy"])
def test_signature_notice_and_opt_out_are_mandatory(ready, cut):
    d = draft(ready, company(ready, "Bright Loom"), approve=False)
    ready("PATCH", f"/drafts/{d['id']}", {"body": "\n".join(x for x in d["body"].split("\n") if cut not in x), "revision": 1})
    ready("POST", f"/drafts/{d['id']}/approve", {"revision": 2}, status=409)


def test_any_change_voids_approval(ready, db):
    c = company(ready, "Bright Loom")
    approve_channel(ready, c)
    d = draft(ready, c)
    camp = campaign(ready, [d], schedule=False)
    assert item_of(ready, camp)["state"] == "authorized"
    d2 = ready("PATCH", f"/drafts/{d['id']}", {"subject": "A different subject", "revision": 1})
    assert not d2["approval_valid"] and d2["state"] == "drafted"
    assert item_of(ready, camp)["block_code"] == "approval_invalid"
    ready("POST", f"/campaigns/{camp['id']}/schedule", {}, status=409)
    ready("PATCH", f"/drafts/{d['id']}", {"subject": "Stale edit", "revision": 1}, status=409)
    # The sender identity and an approved claim are part of the approved payload too.
    d = ready("POST", f"/drafts/{d['id']}/approve", {"revision": 2})
    claim = ready("GET", "/approved-claims")[0]
    assert d["approval_valid"] and str(claim["id"]) in [x["id"] for x in d["claims"]]
    ready("PATCH", f"/approved-claims/{claim['id']}", {"wording": "We sell everything to everyone.", "evidence_note": "x"})
    assert not ready("GET", f"/drafts/{d['id']}")["approval_valid"]


def test_identity_change_voids_approval(ready):
    d = draft(ready, company(ready, "Bright Loom"))
    i = ready("GET", "/identities")[0]
    ready("PATCH", f"/identities/{i['id']}", {"display_name": "Someone Else", "from_address": i["from_address"], "reply_to": i["reply_to"], "signature": i["signature"], "mailbox_id": i["mailbox_id"]})
    assert not ready("GET", f"/drafts/{d['id']}")["approval_valid"]


def test_channel_of_other_company_is_refused(ready):
    a, b = company(ready, "Bright Loom"), company(ready, "Alpen")
    ready("POST", "/drafts", {"company_id": a["id"], "purpose": "buyer_inquiry", "channel_id": b["channels"][0]["id"]}, status=422)


# --- A12 gates -------------------------------------------------------------------------------------------------------------------
def test_high_fit_does_not_make_a_contact_eligible(ready, work):
    c = company(ready, "Bright Loom")
    assert float(c["projects"][0]["assessment"]["score"]) >= 75
    assert c["channels"][0]["eligibility"]["buyer_inquiry"]["state"] == "research-only"
    camp = campaign(ready, [draft(ready, c)], authorize=False)
    r = ready("POST", f"/campaigns/{camp['id']}/authorize", {"item_ids": [camp["items"][0]["id"]], "confirm": True}, status=409)
    assert r["error"]["code"] == "nothing_sendable"
    ready("POST", f"/campaigns/{camp['id']}/schedule", {}, status=409)
    work()
    assert ready("GET", "/demo/sent")["total"] == 0


def test_eligibility_needs_evidence_policy_and_expiry(ready):
    c = company(ready, "Bright Loom")
    approve_channel(ready, c, evidence="ok", status=422)
    approve_channel(ready, c, basis="b2b", status=422)
    approve_channel(ready, c, valid_until=None, status=422)
    approve_channel(ready, c, valid_until=str(date.today() - timedelta(days=1)), status=422)


def test_policy_scope_is_enforced(ready, work):
    p = ready("POST", "/projects", {"title": "Leather Germany", "mode": "buyer-first", "criteria": {"categories": ["leather-goods"], "countries": ["DE"], "languages": ["de"]}})
    run(ready, work, p["id"])
    nordhof = company(ready, "Nordhof")
    assert nordhof["channels"][0]["holder_type"] == "individual"
    assert approve_channel(ready, nordhof, status=422)["error"]["code"] == "policy_recipient_type"
    ch = nordhof["channels"][0]["id"]
    ready("PATCH", f"/channels/{ch}", {"holder_type": "organizational"})
    assert approve_channel(ready, nordhof, status=422)["error"]["code"] == "policy_jurisdiction"
    expired = next(x for x in ready("GET", "/contact-policies") if x["name"].startswith("Expired"))
    assert approve_channel(ready, nordhof, policy_id=expired["id"], status=422)["error"]["code"] == "policy_expired"


def test_suppressed_recipient_cannot_be_approved(ready, work):
    p = ready("POST", "/projects", {"title": "Romania retail", "mode": "buyer-first", "criteria": {"categories": ["home-textiles"], "countries": ["RO"]}})
    run(ready, work, p["id"])
    maros = company(ready, "Maros")
    assert maros["channels"][0]["eligibility"]["buyer_inquiry"]["state"] == "suppressed"
    assert approve_channel(ready, maros, status=422)["error"]["code"] == "suppressed"


def test_revoked_eligibility_blocks_at_dispatch(ready, work, db):
    c = company(ready, "Bright Loom")
    approve_channel(ready, c)
    camp = campaign(ready, [draft(ready, c)])
    approve_channel(ready, c, approve=False, reason="Permission withdrawn")
    due_now(db)
    work()
    assert item_of(ready, camp)["block_code"] == "authorization_invalid" and ready("GET", "/demo/sent")["total"] == 0


def test_job_api_cannot_bypass_the_campaign(ready, db):
    c = company(ready, "Bright Loom")
    approve_channel(ready, c)
    campaign(ready, [draft(ready, c)])
    j = ready("GET", "/jobs", params={"type": "outreach.dispatch"})["items"][0]
    for action in ("retry", "cancel", "resume"):
        ready("POST", f"/jobs/{j['id']}/{action}", status=422)


# --- A14 / A15 dispatch ---------------------------------------------------------------------------------------------------------------
def test_one_message_with_correct_headers(ready, work, db):
    camp, c = sent_flow(ready, work, db)
    assert camp["state"] == "completed" and camp["items"][0]["state"] == "accepted"
    sent = ready("GET", "/demo/sent")["items"]
    assert len(sent) == 1 and sent[0]["to_address"] == "procurement@brightloom.example.invalid" and sent[0]["message_id"] == camp["items"][0]["message_id"]
    assert "List-Unsubscribe" in sent[0]["raw"]
    # A second campaign to the same address is a duplicate, whatever project or draft it comes from.
    again = campaign(ready, [draft(ready, c)], authorize=False)
    assert "duplicate_contact" in [k["code"] for k in again["items"][0]["checks"]]


def test_concurrent_workers_send_once(ready, work, db):
    from app.models import FakeSentMessage, Job
    from app.services import jobs
    from app.workers.main import drain
    c = company(ready, "Bright Loom")
    approve_channel(ready, c)
    camp = campaign(ready, [draft(ready, c)])
    item = item_of(ready, camp)
    org = db.scalar(select(Job.organization_id).where(Job.type == "outreach.dispatch"))
    for n in range(7):  # duplicate queue entries for the same message
        jobs.enqueue(db, org, "outreach.dispatch", {"item_id": item["id"]}, key=f"dup{n}")
    db.commit()
    due_now(db)
    threads = [threading.Thread(target=drain, args=(f"w{i}",)) for i in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert db.scalar(select(func.count()).select_from(FakeSentMessage)) == 1
    assert item_of(ready, camp)["state"] == "accepted"


def _simulate(api, mode):
    m = api("GET", "/mailboxes")[0]
    api("PATCH", f"/mailboxes/{m['id']}", {"name": m["name"], "adapter": "fake", "config": {"simulate": mode}, "enabled": True, "daily_cap": 20})


@pytest.mark.parametrize("mode,found", [("timeout_after_accept", True), ("timeout_unknown", False)])
def test_ambiguous_acceptance_is_never_retried(ready, work, db, mode, found):
    _simulate(ready, mode)
    camp, _ = sent_flow(ready, work, db)
    i = camp["items"][0]
    assert i["state"] == "uncertain" and camp["state"] == "partial"
    due_now(db)
    assert work() == 0, "nothing is queued for an automatic retry"
    assert any(t["kind"] == "reconcile" for t in ready("GET", "/tasks")["items"])
    _simulate(ready, None)
    after = ready("POST", f"/messages/{i['id']}/reconcile", {"decision": "lookup"})
    assert after["state"] == ("accepted" if found else "uncertain")
    if not found:
        ready("POST", f"/messages/{i['id']}/reconcile", {"decision": "not_sent"}, status=422)
        assert ready("POST", f"/messages/{i['id']}/reconcile", {"decision": "not_sent", "reason": "Checked with the provider"})["state"] == "failed"


def test_worker_crash_during_send_becomes_uncertain(ready, work, db, monkeypatch):
    """The process dies after the transport accepted the message and before the result was stored."""
    from app.providers.email.fake import FakeMailbox
    from app.services import jobs

    real = FakeMailbox.send

    def send_then_die(self, message):
        real(self, message)
        raise SystemExit("power loss")
    c = company(ready, "Bright Loom")
    approve_channel(ready, c)
    camp = campaign(ready, [draft(ready, c)])
    due_now(db)
    monkeypatch.setattr(FakeMailbox, "send", send_then_die)
    monkeypatch.setattr(jobs, "finish", lambda *a, **k: "lost")
    with pytest.raises(SystemExit):
        work()
    monkeypatch.undo()
    assert item_of(ready, camp)["state"] == "dispatching"
    db.execute(text("update jobs set lease_until = now() - interval '1 minute' where state = 'running'"))
    db.commit()
    assert jobs.recover_expired() == 1
    work()
    assert item_of(ready, camp)["state"] == "uncertain" and ready("GET", "/demo/sent")["total"] == 1


def test_transient_failure_retries_and_auth_failure_pauses(ready, work, db):
    _simulate(ready, "transient")
    camp, _ = sent_flow(ready, work, db)
    assert camp["items"][0]["state"] == "queued"
    _simulate(ready, None)
    due_now(db)
    work()
    assert item_of(ready, camp)["state"] == "accepted" and ready("GET", "/demo/sent")["total"] == 1
    _simulate(ready, "auth")
    camp2, _ = sent_flow(ready, work, db, "Alpen")
    assert camp2["state"] == "paused" and camp2["items"][0]["state"] == "authorized"


# --- A16 stop, pause, overdue ---------------------------------------------------------------------------------------------------------------
def test_emergency_stop_and_resume(ready, login, work, db):
    c = company(ready, "Bright Loom")
    approve_channel(ready, c)
    camp = campaign(ready, [draft(ready, c)])
    ready("POST", "/sending/stop", {"active": True, "reason": "Exercise"})
    due_now(db)
    work()
    got = ready("GET", f"/campaigns/{camp['id']}")
    assert got["state"] == "paused" and got["items"][0]["state"] == "authorized" and ready("GET", "/demo/sent")["total"] == 0
    ready("POST", f"/campaigns/{camp['id']}/resume", {}, status=409)
    login("reviewer")("POST", "/sending/stop", {"active": False, "reason": "release"}, status=403)
    ready("POST", "/sending/stop", {"active": False, "reason": "Exercise over"})
    ready("POST", f"/campaigns/{camp['id']}/resume", {})
    due_now(db)
    work()
    assert item_of(ready, camp)["state"] == "accepted" and ready("GET", "/demo/sent")["total"] == 1
    assert {"sending.stop", "sending.release"} <= {e["action"] for e in ready("GET", "/audit", params={"size": 200})["items"]}


def test_cancel_and_overdue(ready, work, db):
    c = company(ready, "Bright Loom")
    approve_channel(ready, c)
    camp = campaign(ready, [draft(ready, c)])
    ready("POST", f"/campaigns/{camp['id']}/cancel", {"reason": "changed plans"})
    due_now(db)
    work()
    assert item_of(ready, camp)["state"] == "cancelled" and ready("GET", "/demo/sent")["total"] == 0
    camp = campaign(ready, [draft(ready, c)])
    db.execute(text("update campaign_items set scheduled_at = now() - interval '9 hours' where state = 'queued'"))  # the laptop slept
    db.commit()
    due_now(db)
    work()
    got = ready("GET", f"/campaigns/{camp['id']}")
    assert got["state"] == "paused" and got["items"][0]["block_code"] == "overdue"


def test_window_and_caps_defer(ready, work, db):
    tomorrow = (utcnow().weekday() + 2) % 7
    camp, _ = sent_flow(ready, work, db, weekdays=[tomorrow])
    assert camp["items"][0]["state"] == "queued" and ready("GET", "/demo/sent")["total"] == 0
    ready("PATCH", "/organization/settings", {"daily_caps": {"outbound": 0}})
    camp, _ = sent_flow(ready, work, db, "Alpen")
    assert camp["items"][0]["state"] == "queued" and ready("GET", "/demo/sent")["total"] == 0


# --- A17-A19 replies ------------------------------------------------------------------------------------------------------------------------------
def test_reply_stops_followup_and_never_negotiates(ready, work, db):
    camp, c = sent_flow(ready, work, db)
    first = camp["items"][0]
    follow = campaign(ready, [draft(ready, c, subject="A short second question", body=draft(ready, c, approve=False)["body"])], parent=first["id"], start_at=(utcnow() + timedelta(hours=1)).isoformat())
    assert follow["items"][0]["state"] == "queued"
    ready("POST", "/demo/inbound", {"kind": "interested", "item_id": first["id"]})
    work()
    due_now(db)
    work()
    assert item_of(ready, follow)["block_code"] == "reply_received" and ready("GET", "/demo/sent")["total"] == 1
    assert ready("GET", "/drafts", params={"purpose": "reply"})["total"] == 0, "no automatic answer is written"


@pytest.mark.parametrize("kind", ["opt-out", "bounce-hard"])
def test_suppression_survives_relaunch_reimport_and_resync(ready, work, db, kind):
    from app.models import InboundMessage, SyncCursor
    camp, c = sent_flow(ready, work, db)
    ready("POST", "/demo/inbound", {"kind": kind, "item_id": camp["items"][0]["id"]})
    work()
    n = ready("GET", "/suppressions")["total"]
    db.execute(text("delete from sync_cursors"))  # force a full re-read of the mailbox
    db.commit()
    ready("POST", "/inbox/sync", {})
    work()
    assert db.scalar(select(func.count()).select_from(InboundMessage)) == 1 and db.scalar(select(SyncCursor.last_uid)) >= 1
    assert ready("GET", "/suppressions")["total"] == n
    p = ready("POST", "/projects", {"title": "Relaunch", "mode": "buyer-first", "criteria": {"categories": ["home-textiles"], "countries": ["HU"]}})
    run(ready, work, p["id"])
    again = campaign(ready, [draft(ready, c)], authorize=False)
    assert "suppressed" in [k["code"] for k in again["items"][0]["checks"]]
    row = next(s for s in ready("GET", "/suppressions")["items"] if "brightloom" in (s["display"] or ""))
    if kind == "opt-out":
        ready("POST", f"/suppressions/{row['id']}/decide", {"action": "lift", "reason": "please let me"}, status=403)


def test_opt_out_covers_every_organization_of_the_workspace(ready, work, db, database):
    from app.models import Suppression
    camp, _ = sent_flow(ready, work, db)
    ready("POST", "/demo/inbound", {"kind": "opt-out", "item_id": camp["items"][0]["id"]})
    work()
    from app.services.suppression import find
    assert db.scalar(select(Suppression.workspace_wide).where(Suppression.source == "opt-out", Suppression.display.like("procurement%")))
    assert find(db, database["other_id"], address="Procurement@BrightLoom.example.invalid") is not None


def test_ambiguous_stop_pauses_for_review(ready, work, db):
    camp, _ = sent_flow(ready, work, db)
    ready("POST", "/demo/inbound", {"kind": "ambiguous", "item_id": camp["items"][0]["id"]})
    work()
    t = ready("GET", "/threads")["items"][0]
    assert t["classification"] == "ambiguous-stop"
    s = next(x for x in ready("GET", "/suppressions")["items"] if x["state"] == "review")
    assert s["source"] == "possible-opt-out"


def test_unknown_sender_and_subject_match_are_not_attached(ready, work, db):
    from app.models import InboundMessage
    camp, _ = sent_flow(ready, work, db)
    ready("POST", "/demo/inbound", {"kind": "unrelated", "item_id": camp["items"][0]["id"]})
    ready("POST", "/demo/inbound", {"kind": "interested", "from_address": "stranger@elsewhere.example.invalid"})
    ready("POST", "/demo/inbound", {"kind": "interested", "from_address": "einkauf@alpentextil.example.invalid"})  # known, but nothing was sent
    work()
    rows = {m.match_state for m in db.scalars(select(InboundMessage))}
    assert rows == {"unmatched", "candidate"}
    for m in db.scalars(select(InboundMessage).where(InboundMessage.match_state == "unmatched")):
        assert m.body_text is None and m.from_address is None and m.subject is None, "unrelated mail is not imported"
    threads = ready("GET", "/threads")["items"]
    assert len(threads) == 1 and threads[0]["state"] == "review" and item_of(ready, camp)["state"] == "accepted"


def test_out_of_office_and_soft_bounce(ready, work, db):
    camp, _ = sent_flow(ready, work, db)
    iid = camp["items"][0]["id"]
    ready("POST", "/demo/inbound", {"kind": "out-of-office", "item_id": iid})
    ready("POST", "/demo/inbound", {"kind": "bounce-soft", "item_id": iid})
    work()
    assert item_of(ready, camp)["state"] == "accepted" and ready("GET", "/analytics")["outreach"]["responding_companies"] == 0
    assert all("brightloom" not in (s["display"] or "") for s in ready("GET", "/suppressions")["items"])


def test_reviewed_manual_reply(ready, work, db):
    camp, c = sent_flow(ready, work, db)
    ready("POST", "/demo/inbound", {"kind": "interested", "item_id": camp["items"][0]["id"]})
    work()
    t = ready("GET", f"/threads/{ready('GET', '/threads')['items'][0]['id']}")
    d = ready("POST", "/drafts", {"company_id": c["id"], "purpose": "reply", "reply_to_message_id": t["messages"][0]["id"]})
    d = ready("POST", f"/drafts/{d['id']}/approve", {"revision": 1})
    approve_channel(ready, company(ready, "Bright Loom"), purpose="reply", basis="inbound-inquiry")
    r = campaign(ready, [d], purpose="reply")
    due_now(db)
    work()
    assert item_of(ready, r)["state"] == "accepted"
    assert "In-Reply-To" in ready("GET", "/demo/sent")["items"][0]["raw"]


# --- A27 privacy --------------------------------------------------------------------------------------------------------------------------------------
def test_erasure_removes_the_address_everywhere_and_keeps_the_objection(ready, work, db):
    camp, c = sent_flow(ready, work, db)
    address = c["channels"][0]["address"]
    ready("POST", "/demo/inbound", {"kind": "interested", "item_id": camp["items"][0]["id"], "text": f"Write to me at {address}, please."})
    work()
    ready("POST", "/notes", {"subject_type": "company", "subject_id": c["id"], "body": f"Contact is {address}"})
    acc = ready("POST", "/privacy-requests", {"kind": "access", "address": address})
    report = ready("GET", f"/privacy-requests/{acc['id']}/report")
    assert report["contact_records"] and report["messages_received_from_them"]
    ready("POST", f"/privacy-requests/{acc['id']}", {"action": "complete"})
    r = ready("POST", "/privacy-requests", {"kind": "erasure", "address": address})
    ready("POST", f"/privacy-requests/{r['id']}", {"action": "complete"})
    left = []
    for (table,) in db.execute(text("select tablename from pg_tables where schemaname = 'public'")):
        n = db.scalar(text(f'select count(*) from "{table}" t where t::text ilike :a'), {"a": f"%{address}%"})
        if n:
            left.append((table, n))
    assert left == [("privacy_requests", 1)], left  # the separate access request still names its subject until retention removes it
    again = company(ready, "Bright Loom")
    assert again["channels"][0]["status"] == "erased"
    ready("POST", f"/companies/{c['id']}/channels", {"address": address, "publication_context": "Trying again"}, status=409)
    other = ready("POST", "/companies", {"name": "New Record Kft", "country": "HU"})
    ready("POST", f"/companies/{other['id']}/channels", {"address": address, "publication_context": "Imported again", "holder_type": "organizational"})
    assert company(ready, "New Record")["channels"][0]["eligibility"]["buyer_inquiry"]["state"] == "suppressed"


def test_retention_job(ready, work, db):
    camp, _ = sent_flow(ready, work, db)
    ready("POST", "/demo/inbound", {"kind": "interested", "item_id": camp["items"][0]["id"]})
    work()
    db.execute(text("update inbound_messages set received_at = now() - interval '400 days'"))
    db.commit()
    ready("POST", "/retention/run")
    work()
    assert ready("GET", "/jobs", params={"type": "retention.run"})["items"][0]["result"]["message_bodies"] == 1
