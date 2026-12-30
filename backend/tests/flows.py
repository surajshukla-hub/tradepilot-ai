"""Reusable steps for tests that go through the real API and worker."""
from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

FILES = Path(__file__).parents[2] / "demo-files"
ALWAYS = {"window_start": "00:00", "window_end": "23:59", "weekdays": [0, 1, 2, 3, 4, 5, 6], "interval_seconds": 5}


def project(api, title="Home-textile buyers in Hungary and Austria"):
    return next(p for p in api("GET", "/projects")["items"] if p["title"] == title)


def run(api, work, pid):
    plan = api("POST", f"/projects/{pid}/plan")
    api("POST", f"/plans/{plan['id']}/approve")
    r = api("POST", f"/projects/{pid}/runs")
    work()
    return api("GET", f"/runs/{r['id']}")


def company(api, name):
    return api("GET", f"/companies/{next(c['id'] for c in api('GET', '/companies', params={'q': name, 'size': 100})['items'] if c['name'].startswith(name))}")


def upload(api, work, name, kind, company_id=None, rfq_id=None):
    data = {"kind": kind, "use_authorized": "true", **({"company_id": company_id} if company_id else {}), **({"rfq_id": rfq_id} if rfq_id else {})}
    d = api("POST", "/documents", files={"file": (name, (FILES / name).read_bytes())}, data=data)
    work()
    return api("GET", f"/documents/{d['id']}")


def approve_channel(api, comp, purpose="buyer_inquiry", status=201, **over):
    ch = comp["channels"][0]
    policy = next(p for p in api("GET", "/contact-policies") if p["name"] == "Demo contact policy")
    identity = api("GET", "/identities")[0]
    return api("POST", "/eligibility", {"channel_id": ch["id"], "policy_id": policy["id"], "identity_id": identity["id"], "purpose": purpose, "approve": True, "basis": "consent", "evidence": "Synthetic consent record dated today, demo file 1",
                                        "valid_until": str(date.today() + timedelta(days=90)), **over}, status=status)


def draft(api, comp, purpose="buyer_inquiry", approve=True, **extra):
    d = api("POST", "/drafts", {"company_id": comp["id"], "purpose": purpose, "channel_id": comp["channels"][0]["id"], **extra})
    return api("POST", f"/drafts/{d['id']}/approve", {"revision": d["current_revision"]}) if approve else d


def campaign(api, drafts, purpose="buyer_inquiry", schedule=True, authorize=True, parent=None, **over):
    policy = next(p for p in api("GET", "/contact-policies") if p["name"] == "Demo contact policy")
    identity = api("GET", "/identities")[0]
    c = api("POST", "/campaigns", {"name": "Test campaign", "purpose": purpose, "identity_id": identity["id"], "policy_id": policy["id"], **ALWAYS, **over})
    api("POST", f"/campaigns/{c['id']}/drafts", {"draft_ids": [d["id"] for d in drafts], **({"parent_item_id": parent} if parent else {})})
    c = api("POST", f"/campaigns/{c['id']}/submit", {})
    if authorize:
        c = api("POST", f"/campaigns/{c['id']}/authorize", {"item_ids": [i["id"] for i in c["items"]], "confirm": True})
        if schedule:
            c = api("POST", f"/campaigns/{c['id']}/schedule", {})
    return c


def due_now(db):
    """Make staggered messages due, instead of waiting for the interval."""
    from sqlalchemy import text
    db.execute(text("update jobs set run_at = now() where state = 'queued'"))
    db.commit()


def sent_flow(api, work, db, name="Bright Loom", **over):
    """Research, eligibility, draft, approval and one simulated message."""
    p = project(api)
    if not p["companies"]:
        run(api, work, p["id"])
    comp = company(api, name)
    approve_channel(api, comp)
    c = campaign(api, [draft(api, comp)], **over)
    due_now(db)
    work()
    return api("GET", f"/campaigns/{c['id']}"), comp
