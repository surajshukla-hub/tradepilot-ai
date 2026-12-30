"""Production modes on an empty, separate database. The only mail server is a stub on this machine."""
from __future__ import annotations

import uuid
from datetime import date, timedelta

import pytest
from conftest import PASSWORD, TEMPLATE, Api, admin, bind
from flows import ALWAYS, due_now
from test_providers import mailbox, smtp, tls  # noqa: F401  (fixtures)

OWNER = "owner@company.example"


@pytest.fixture
def production(template, monkeypatch):
    """Switches the process to a fresh database in the given mode, as a new installation would start."""
    names = []

    def start(mode: str, sending: bool = False) -> Api:
        name = f"tp_p_{uuid.uuid4().hex[:10]}"
        admin(f'CREATE DATABASE "{name}"')
        names.append(name)
        monkeypatch.delenv("TP_DEMO_PASSWORD", raising=False)
        monkeypatch.setenv("TP_APP_MODE", mode)
        monkeypatch.setenv("TP_LIVE_SENDING_ENABLED", str(sending).lower())
        bind(name)
        from app.cli import create_owner, migrate
        from app.db.guard import check_database
        migrate()
        check_database(initialize=True)
        assert create_owner(OWNER, PASSWORD) and not create_owner(OWNER, PASSWORD)
        api = Api(None)
        r = api.http.post("/api/v1/auth/login", json={"email": OWNER, "password": PASSWORD}).json()
        api.headers = {"X-CSRF-Token": r["csrf_token"], "X-Organization-ID": r["organizations"][0]["id"]}
        return api
    yield start
    from app.services import mailboxes
    mailboxes.override(None)
    monkeypatch.undo()
    bind(TEMPLATE)
    for n in names:
        admin(f'DROP DATABASE IF EXISTS "{n}" WITH (FORCE)')


def prepare(api):
    """Everything an operator must do by hand before one message can leave."""
    api("PATCH", "/organization", {"legal_name": "Example Kft", "privacy_notice": "Privacy: https://company.example/privacy"})
    box = api("POST", "/mailboxes", {"name": "Business mail", "adapter": "smtp_imap", "secret_ref": "TP_SECRET_MAIL", "enabled": True, "config": {"smtp_host": "smtp.company.example", "imap_host": "imap.company.example", "username": "u"}})
    i = api("POST", "/identities", {"display_name": "Example Kft", "from_address": "trade@company.example", "signature": "Regards,\nA Person\nExample Kft, 1 Street, Budapest", "mailbox_id": box["id"]})
    api("POST", f"/identities/{i['id']}/verify")
    p = api("POST", "/contact-policies", {"name": "Hungary", "jurisdictions": ["HU"], "recipient_types": ["organizational"], "purposes": ["buyer_inquiry"], "rules_text": "Only documented consent is accepted.", "references": ["Reviewed advice"], "review_due": str(date.today() + timedelta(days=90))})
    api("POST", f"/contact-policies/{p['id']}/activate", {}, status=422)
    api("POST", f"/contact-policies/{p['id']}/activate", {"confirmation": "Reviewed by an adviser, December 2026"})
    c = api("POST", "/companies", {"name": "Recipient Kft", "country": "HU", "role": "buyer"})
    ch = api("POST", f"/companies/{c['id']}/channels", {"address": "procurement@recipient.example", "publication_context": "Consent form", "holder_type": "organizational"})
    api("POST", "/eligibility", {"channel_id": ch["id"], "policy_id": p["id"], "identity_id": i["id"], "purpose": "buyer_inquiry", "approve": True, "basis": "consent", "evidence": "Signed consent, 1 December 2026, file A", "valid_until": str(date.today() + timedelta(days=30))})
    d = api("POST", "/drafts", {"company_id": c["id"], "purpose": "buyer_inquiry", "channel_id": ch["id"]})
    api("POST", f"/drafts/{d['id']}/approve", {"revision": 1})
    x = api("POST", "/campaigns", {"name": "One message", "purpose": "buyer_inquiry", "identity_id": i["id"], "policy_id": p["id"], **ALWAYS})
    api("POST", f"/campaigns/{x['id']}/drafts", {"draft_ids": [d["id"]]})
    x = api("POST", f"/campaigns/{x['id']}/submit", {})
    return api("POST", f"/campaigns/{x['id']}/authorize", {"item_ids": [x["items"][0]["id"]], "confirm": True})


def test_live_sending_needs_every_switch_and_sends_once(smtp, production, work, monkeypatch):  # noqa: F811
    handler, port, ctx = smtp
    api = production("live", sending=True)
    from app.db.base import SessionLocal
    from app.services import mailboxes
    mailboxes.override(lambda m: mailbox(port, ctx))
    assert api("GET", "/sending")["mode"] == "disabled"
    api("POST", "/sending/live", {"active": True, "reason": "too early"}, status=409)
    x = prepare(api)
    assert api("POST", f"/campaigns/{x['id']}/schedule", {}, status=409)["error"]["code"] == "sending_disabled"
    api("POST", "/sending/live", {"active": True, "reason": "Reviewed and approved"})
    assert api("GET", "/sending")["mode"] == "live"
    assert api("POST", f"/campaigns/{x['id']}/schedule", {}, status=409)["error"]["code"] == "nothing_sendable", "the server has no mailbox secret"
    monkeypatch.setenv("TP_SECRET_MAIL", "pw")
    api("POST", f"/campaigns/{x['id']}/schedule", {})
    with SessionLocal() as db:
        due_now(db)
    work()
    work()
    assert len(handler.box) == 1 and handler.box[0].rcpt_tos == ["procurement@recipient.example"]
    assert api("GET", f"/campaigns/{x['id']}")["items"][0]["state"] == "accepted"
    api("POST", "/demo/inbound", {"kind": "interested", "from_address": "a@b.invalid"}, status=404)
    api("GET", "/demo/sent", status=404)


def test_research_mode_never_sends_and_needs_no_keys(production, work, monkeypatch):
    api = production("research")
    monkeypatch.setenv("TP_SECRET_MAIL", "pw")
    assert api("POST", "/sending/live", {"active": True, "reason": "try"}, status=409)["error"]["code"] == "live_not_allowed"
    x = prepare(api)
    assert api("POST", f"/campaigns/{x['id']}/schedule", {}, status=409)["error"]["code"] == "sending_disabled"
    # Without a provider the application stays usable and says what is missing.
    api("POST", "/categories", {"name": "Home textiles", "keywords": ["towel"]})
    p = api("POST", "/projects", {"title": "No provider", "mode": "buyer-first", "criteria": {"categories": ["home-textiles"], "countries": ["HU"]}})
    plan = api("POST", f"/projects/{p['id']}/plan")
    api("POST", f"/plans/{plan['id']}/approve")
    assert api("POST", f"/projects/{p['id']}/runs", status=409)["error"]["code"] == "provider_not_configured"
    api("PUT", "/integrations/search", {"adapter": "brave", "enabled": True, "secret_ref": "TP_SECRET_BRAVE"})
    r = api("POST", "/integrations/search/test")
    assert not r["ok"] and "TP_SECRET_BRAVE is not set" in r["message"]
    assert {s["kind"]: s["state"] for s in api("GET", "/integrations")["status"]} == {"search": "missing-secret", "llm": "not-configured"}
    api("GET", "/companies"), api("GET", "/overview"), api("GET", "/analytics")


def test_live_research_through_stubbed_brave(production, work, monkeypatch):
    """Search adapter, safe fetcher contract and evidence storage in research mode, with recorded shapes instead of a network."""
    import httpx

    from app.core.errors import FetchBlocked
    from app.providers.fetch import Page
    from app.providers.search.brave import BraveSearch
    from app.services import integrations
    api = production("research")
    api("POST", "/categories", {"name": "Home textiles", "keywords": ["towel"]})

    class Web:
        def fetch(self, url):
            if "good" not in url:
                raise FetchBlocked("The site's robots.txt does not permit this page", "robots_disallowed")
            return Page(url, 200, "text/html", b"<html><title>Good Linen Kft | Home</title><p>Good Linen Kft is a wholesaler of home textiles and towels for hotels.</p><p>Address: 1 Utca, Budapest, Hungary</p></html>", "http", "utf-8")

        def close(self):
            pass
    shape = {"web": {"results": [{"title": "Good", "url": "https://good.example.com/?utm_source=x", "description": "towels"}, {"title": "No", "url": "https://blocked.example.com/", "description": "x"}, {"title": "FB", "url": "https://www.facebook.com/x", "description": "x"}]}}
    integrations.override(search=lambda: BraveSearch("k", transport=httpx.MockTransport(lambda r: httpx.Response(200, json=shape))), fetch=Web)
    p = api("POST", "/projects", {"title": "Live research", "mode": "buyer-first", "criteria": {"categories": ["home-textiles"], "countries": ["HU"]}, "limits": {"max_queries": 1}})
    plan = api("POST", f"/projects/{p['id']}/plan")
    api("POST", f"/plans/{plan['id']}/approve")
    r = api("POST", f"/projects/{p['id']}/runs")
    work()
    integrations.override()
    r = api("GET", f"/runs/{r['id']}")
    assert r["state"] == "completed" and r["counts"]["companies"] == 1 and r["counts"]["failed"] == 1
    # The plan has no storage rights: nothing that came only from the search provider is left.
    from app.db.base import SessionLocal
    from app.models import RunItem, SearchCache, Source
    with SessionLocal() as db:
        assert db.query(SearchCache).count() == 0 and "facebook" not in str([i.url for i in db.query(RunItem)])
        assert all(i.title is None and i.snippet is None for i in db.query(RunItem)) and {s.title for s in db.query(Source)} == {"Good Linen Kft | Home", "blocked.example.com"}
    assert list(r["counts"]["left_out"].values()) == [1]
    c = api("GET", f"/companies/{api('GET', '/companies')['items'][0]['id']}")
    assert (c["name"], c["country"], c["role"], c["synthetic"]) == ("Good Linen Kft", "HU", "buyer", False) and c["claims"][0]["evidence"][0]["url"] == "https://good.example.com/"
