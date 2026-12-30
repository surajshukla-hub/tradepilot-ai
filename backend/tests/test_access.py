"""A02: authentication, roles, organization isolation, CSRF, login limits; A32 mode isolation."""
from __future__ import annotations

import uuid

import pytest
from conftest import Api
from flows import company, project, run


def test_everything_needs_a_session(database):
    from app.api.main import create_app
    anonymous, public = Api(None), {"/api/v1/auth/login"}
    checked = 0
    for path, ops in create_app().openapi()["paths"].items():
        for method in ops:
            if path in public:
                continue
            url = path
            while "{" in url:
                url = url[:url.index("{")] + str(uuid.uuid4()) + url[url.index("}") + 1:]
            r = anonymous.http.request(method.upper(), url)
            assert r.status_code == 401, f"{method} {path} answered {r.status_code}"
            checked += 1
    assert checked > 120


def test_viewer_cannot_change_anything(login):
    """Sweeps every mutating route instead of a hand-picked list."""
    from app.api.main import create_app
    viewer = login("viewer")
    allowed = {"/api/v1/auth/logout", "/api/v1/auth/password", "/api/v1/auth/login", "/api/v1/saved-views", "/api/v1/saved-views/{vid}", "/api/v1/ask", "/api/v1/economics/calculate", "/api/v1/scenarios/{sid}/sensitivity", "/api/v1/rfqs/{rid}/compare", "/api/v1/organizations"}
    for path, ops in create_app().openapi()["paths"].items():
        for method in set(ops) - {"get"}:
            if path in allowed:
                continue
            url = path
            for name, value in (("{action}", None),):
                if name in url:
                    schema = next(p["schema"] for p in ops[method]["parameters"] if p["name"] == "action")
                    url = url.replace(name, schema["enum"][0])
            while "{" in url:
                url = url[:url.index("{")] + str(uuid.uuid4()) + url[url.index("}") + 1:]
            r = viewer.http.request(method.upper(), url, headers=viewer.headers)
            assert r.status_code == 403, f"viewer {method} {path}: {r.status_code} {r.text[:200]}"
    viewer("POST", "/organizations", {"display_name": "Mine"}, status=403)


def test_role_boundaries(login, work):
    researcher, reviewer = login("researcher"), login("reviewer")
    p = project(researcher)
    run(researcher, work, p["id"])
    c = company(researcher, "Bright Loom")
    d = researcher("POST", "/drafts", {"company_id": c["id"], "purpose": "buyer_inquiry", "channel_id": c["channels"][0]["id"]})
    researcher("POST", f"/drafts/{d['id']}/approve", {"revision": 1}, status=403)
    researcher("POST", "/eligibility", {"channel_id": c["channels"][0]["id"], "policy_id": str(uuid.uuid4()), "identity_id": str(uuid.uuid4()), "purpose": "rfq", "approve": True}, status=403)
    researcher("GET", "/audit", status=403)
    reviewer("POST", f"/projects/{p['id']}/plan", status=403)
    reviewer("POST", f"/drafts/{d['id']}/approve", {"revision": 1})
    reviewer("POST", "/sending/live", {"active": True, "reason": "trying"}, status=403)
    assert "config" not in reviewer("GET", "/mailboxes")[0]


def test_other_organization_is_invisible(owner, database, work):
    """Direct object references across organizations, for a user who is a member of both and one who is not."""
    p = project(owner)
    run(owner, work, p["id"])
    c = company(owner, "Bright Loom")
    owner.headers["X-Organization-ID"] = str(database["other_id"])
    ids = {"projects": p["id"], "companies": c["id"], "runs": owner.http.get("/api/v1/projects", headers=owner.headers) and p["id"]}
    for path in (f"/projects/{p['id']}", f"/companies/{c['id']}", f"/claims/{c['claims'][0]['id']}/review", f"/sources/{c['claims'][0]['evidence'][0]['source_id']}", f"/channels/{c['channels'][0]['id']}"):
        method, body = ("POST", {"action": "confirm"}) if "review" in path else ("PATCH", {"status": "invalid"}) if "channels" in path else ("GET", None)
        owner(method, path, body, status=404)
    assert ids and owner("GET", "/companies")["total"] == 0 and owner("GET", "/search", params={"q": "textiles"})["items"] == []
    owner("POST", "/opportunities", {"title": "Cross", "parties": [{"company_id": c["id"]}]}, status=404)
    owner("POST", "/drafts", {"company_id": c["id"], "purpose": "buyer_inquiry"}, status=404)
    owner("POST", "/exports", {"sheets": ["companies"], "format": "csv", "filters": {"project_id": p["id"]}})
    work()
    e = owner("GET", "/exports")["items"][0]
    assert "Bright Loom" not in owner("GET", f"/exports/{e['id']}/file").text and "No records" in owner("GET", f"/exports/{e['id']}/file").text


def test_non_member_gets_not_found(login, database):
    login("researcher", database["other_id"])("GET", "/companies", status=404)
    login("researcher", uuid.uuid4())("GET", "/companies", status=404)
    login("researcher", "nonsense")("GET", "/companies", status=403)


def test_queued_job_loses_authority_with_its_requester(owner, login, work):
    researcher, p = login("researcher"), project(owner)
    plan = researcher("POST", f"/projects/{p['id']}/plan")
    researcher("POST", f"/plans/{plan['id']}/approve")
    r = researcher("POST", f"/projects/{p['id']}/runs")
    member = next(u for u in owner("GET", "/users") if u["email"].startswith("researcher"))
    owner("PATCH", f"/users/{member['id']}", {"active": False})
    work()
    assert owner("GET", f"/runs/{r['id']}")["state"] == "failed"
    job = owner("GET", "/jobs", params={"type": "research.run"})["items"][0]
    assert job["error_code"] == "forbidden"
    researcher("GET", "/companies", status=401)  # sessions end immediately


def test_csrf_origin_and_cookie_flags(owner):
    r = owner.http.post("/api/v1/projects", json={}, headers={"X-Organization-ID": owner.headers["X-Organization-ID"]})
    assert r.status_code == 403 and r.json()["error"]["code"] == "csrf"
    owner("POST", "/tasks", {"title": "abc"}, status=403, headers={"Origin": "https://evil.example"})
    login = owner.http.post("/api/v1/auth/login", json={"email": "owner@demo.example.invalid", "password": "demo-password-for-tests"})
    cookie = login.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    assert owner.http.get("/api/v1/auth/me", headers={"Host": "evil.example"}).status_code == 400


def test_login_is_rate_limited_and_logout_revokes(database):
    a = Api("viewer@demo.example.invalid", database["organization_id"])
    a("POST", "/auth/logout")
    a("GET", "/auth/me", status=401)
    codes = [a.http.post("/api/v1/auth/login", json={"email": "owner@demo.example.invalid", "password": "wrong"}).status_code for _ in range(10)]
    assert codes[:8] == [401] * 8 and codes[8:] == [429, 429]


def test_last_owner_and_ungrantable_permission(owner):
    me = next(u for u in owner("GET", "/users") if u["roles"] == ["owner"])
    owner("PATCH", f"/users/{me['id']}", {"roles": ["viewer"]}, status=409)
    owner("POST", "/users", {"email": "x@demo.example.invalid", "display_name": "X", "password": "long-enough-password", "roles": ["viewer"], "extra_permissions": ["admin"]}, status=422)
    owner("POST", "/users", {"email": "x@demo.example.invalid", "display_name": "X", "password": "short", "roles": ["viewer"]}, status=422)


def test_errors_do_not_leak_internals(owner, monkeypatch):
    from app.services import analytics
    monkeypatch.setattr(analytics, "metrics", lambda *a, **k: 1 / 0)
    r = owner.http.get("/api/v1/analytics", headers=owner.headers)
    assert r.status_code == 500 and "Zero" not in r.text and r.json()["error"]["correlation_id"]
    assert owner("GET", "/companies/not-a-uuid", status=422)["error"]["code"] == "validation_failed"
    assert owner("GET", "/companies", status=422, params={"size": 5000})


def test_demo_database_cannot_be_used_in_another_mode(database, monkeypatch):  # A32
    from app.core.config import get_settings
    from app.db.guard import check_database
    check_database()
    monkeypatch.setenv("TP_APP_MODE", "live")
    monkeypatch.delenv("TP_DEMO_PASSWORD")
    get_settings.cache_clear()
    with pytest.raises(RuntimeError, match="demo data"):
        check_database()


def test_live_switch_needs_server_configuration(owner):
    assert owner("POST", "/sending/live", {"active": True, "reason": "attempt"}, status=409)["error"]["code"] == "live_not_allowed"
    assert owner("POST", "/mailboxes", {"name": "Real", "adapter": "smtp_imap", "config": {}, "secret_ref": "TP_SECRET_MAIL"}, status=422)


def test_changed_secret_key_is_refused(database, monkeypatch):
    """Suppression entries are keyed hashes: with another key every opt-out would silently stop matching."""
    from app.core.config import get_settings
    from app.db.guard import check_database
    monkeypatch.setenv("TP_SECRET_KEY", "another-key-" + "x" * 40)
    get_settings.cache_clear()
    with pytest.raises(RuntimeError, match="do-not-contact"):
        check_database()
