"""A05, A20, A26, A30: queue recovery, budgets, schedules, migrations, readiness."""
from __future__ import annotations

import threading
from datetime import timedelta

import pytest
from flows import project, run
from sqlalchemy import func, select, text

from app.db.base import utcnow


def test_migrations_match_the_models(database):
    from alembic.config import Config
    from conftest import FILES_ROOT

    from alembic import command
    command.check(Config(str(FILES_ROOT / "alembic.ini")))


def test_migration_round_trip(database):
    from alembic.config import Config
    from conftest import FILES_ROOT

    from alembic import command
    cfg = Config(str(FILES_ROOT / "alembic.ini"))
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")


def test_budget_is_not_overrun_by_parallel_reservations(owner, database):
    from app.core.errors import BudgetExceeded
    from app.db.base import SessionLocal
    from app.models import Budget
    from app.services.budgets import spending
    owner("PATCH", "/organization/settings", {"daily_caps": {"queries": 5}})
    ok, refused = [], []

    def spend():
        try:
            with spending(database["organization_id"], {"queries": 1}):
                ok.append(1)
        except BudgetExceeded:
            refused.append(1)
    ts = [threading.Thread(target=spend) for _ in range(12)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    with SessionLocal() as db:
        b = db.scalar(select(Budget).where(Budget.metric == "queries"))
        assert (len(ok), len(refused), b.used, b.reserved) == (5, 7, 5, 0)


def test_page_budget_stops_the_run(owner, work):
    p = owner("POST", "/projects", {"title": "Tiny budget", "mode": "buyer-first", "criteria": {"categories": ["home-textiles"], "countries": ["HU"]}, "limits": {"max_pages": 2, "max_queries": 2}})
    r = run(owner, work, p["id"])
    pages = next(b for b in r["budget"] if b["metric"] == "pages")
    assert r["state"] == "partial" and pages["used"] == 2 and any(d["code"] == "budget_exceeded" for d in r["diagnostics"])


def test_server_ceiling_beats_project_limits(owner):
    p = owner("POST", "/projects", {"title": "Greedy", "mode": "buyer-first", "limits": {"max_queries": 100000, "max_pages": 100000, "max_leads": 100000}})
    assert (p["limits"]["max_queries"], p["limits"]["max_pages"], p["limits"]["max_leads"]) == (40, 150, 200)


def test_interrupted_run_resumes_without_repeating_work(owner, work, db, monkeypatch):
    from app.models import RunItem
    from app.services import discovery, jobs
    real, calls = discovery._one, []

    def dies(*a, **k):
        calls.append(1)
        if len(calls) == 3:
            raise SystemExit("power loss")
        return real(*a, **k)
    monkeypatch.setattr(discovery, "_one", dies)
    monkeypatch.setattr(jobs, "finish", lambda *a, **k: "lost")
    p = project(owner)
    with pytest.raises(SystemExit):
        run(owner, work, p["id"])
    monkeypatch.undo()
    done = db.scalar(select(func.count()).select_from(RunItem).where(RunItem.state == "qualified"))
    assert done == 2
    db.execute(text("update jobs set lease_until = now() - interval '1 minute' where state='running'"))
    db.commit()
    jobs.recover_expired()
    work()
    r = owner("GET", "/runs")["items"][0]
    assert r["state"] == "completed" and db.scalar(text("select count(*) from (select company_id from project_companies group by project_id, company_id having count(*)>1) x")) == 0
    assert db.scalar(text("select max(attempts) from jobs where type='research.run'")) == 2


def test_pause_resume_cancel(owner, work):
    p = project(owner)
    plan = owner("POST", f"/projects/{p['id']}/plan")
    owner("POST", f"/projects/{p['id']}/runs", status=409)
    owner("POST", f"/plans/{plan['id']}/approve")
    r = owner("POST", f"/projects/{p['id']}/runs")
    owner("POST", f"/projects/{p['id']}/runs", status=409)
    owner("POST", f"/runs/{r['id']}/pause")
    work()
    assert owner("GET", f"/runs/{r['id']}")["state"] == "paused"
    owner("POST", f"/runs/{r['id']}/resume")
    work()
    assert owner("GET", f"/runs/{r['id']}")["state"] == "completed"
    owner("POST", f"/runs/{r['id']}/cancel", status=409)


def test_plan_goes_stale_when_the_project_changes(owner):
    p = project(owner)
    plan = owner("POST", f"/projects/{p['id']}/plan")
    owner("PATCH", f"/projects/{p['id']}", {"title": "Changed", "version": p["version"]})
    assert owner("POST", f"/plans/{plan['id']}/approve", status=409)["error"]["code"] == "stale_plan"
    assert len(owner("GET", f"/projects/{p['id']}/revisions")) == 2


def test_schedule_fires_once_and_skips_missed_runs(owner, work, db):
    from app.services import schedules
    p = project(owner)
    run(owner, work, p["id"])
    s = owner("POST", "/schedules", {"name": "Weekly refresh", "job_type": "research.refresh", "project_id": p["id"], "every_hours": 168, "at_time": "06:30"})
    owner("POST", "/schedules", {"name": "Too often", "job_type": "research.refresh", "project_id": p["id"], "every_hours": 1}, status=422)

    def due(minutes):
        db.execute(text("update schedules set next_run_at = :t"), {"t": utcnow() - timedelta(minutes=minutes)})
        db.commit()
    due(1)
    results = []
    ts = [threading.Thread(target=lambda: results.append(schedules.tick())) for _ in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sum(results) == 1
    work()
    assert owner("GET", "/runs", params={"project_id": p["id"]})["total"] == 2
    due(60 * 24 * 3)
    assert schedules.tick() == 0
    runs = next(x for x in owner("GET", "/schedules") if x["id"] == s["id"])
    assert {r["outcome"] for r in runs["runs"]} == {"enqueued", "skipped_missed"}
    from datetime import datetime
    assert datetime.fromisoformat(runs["next_run_at"]) > utcnow()


def test_schedule_keeps_local_time_over_dst():
    from datetime import UTC, datetime

    from app.models import Schedule
    from app.services.schedules import next_occurrence
    s = Schedule(every_hours=24, at_time="06:30", timezone="Europe/Budapest", last_run_at=datetime(2027, 3, 27, 5, 30, tzinfo=UTC))
    assert next_occurrence(s, datetime(2027, 3, 27, 6, 0, tzinfo=UTC)) == datetime(2027, 3, 28, 4, 30, tzinfo=UTC)


def test_health_and_unconfigured_providers(owner, db):  # A20
    from app.services import jobs
    jobs.heartbeat("w1")
    r = owner.http.get("/health/ready")
    assert r.status_code == 200 and r.json()["worker"] == "ok" and set(r.json()) == {"status", "database", "migrations", "worker"}
    owner("PUT", "/integrations/search", {"adapter": "brave", "enabled": True, "secret_ref": "a-key-pasted-by-mistake"}, status=422)
    x = owner("PUT", "/integrations/llm", {"adapter": "anthropic", "enabled": True, "secret_ref": "TP_SECRET_ANTHROPIC", "config": {"model": "some-model"}})
    assert x["secret_available"] is False
    assert owner("POST", "/integrations/llm/test", status=422)["error"]["code"] == "demo_mode"
    assert all(s["state"] == "demo" for s in owner("GET", "/integrations")["status"])


def test_backoff_is_capped():
    from app.services.jobs import backoff
    assert backoff(1).total_seconds() < 15 and backoff(20).total_seconds() <= 1100


def test_daily_reminders_open_each_task_once(owner, work, db):
    from datetime import date

    from flows import approve_channel, company

    from app.services import reminders
    run(owner, work, project(owner)["id"])
    c = company(owner, "Bright Loom")
    approve_channel(owner, c, valid_until=str(date.today() + timedelta(days=10)))
    owner("POST", f"/projects/{project(owner)['id']}/companies/{c['id']}", {"state": "shortlisted"})
    db.execute(text("update claims set last_verified_at = now() - interval '300 days'"))
    db.commit()
    assert reminders.run() == 3 and reminders.run() == 0
    kinds = [t["kind"] for t in owner("GET", "/tasks", params={"size": 100})["items"]]
    assert {"renew-eligibility", "review-policy", "update-evidence"} <= set(kinds)
    reminders.run(date.today() + timedelta(days=1))
    assert owner("GET", "/tasks", params={"size": 100, "kind": "renew-eligibility"})["total"] == 1


def test_retention_drops_contacts_of_rejected_leads_only(owner, work, db):
    from flows import company
    p = project(owner)
    run(owner, work, p["id"])
    gone, kept = company(owner, "Danube Logistics"), company(owner, "Bright Loom")
    owner("POST", f"/projects/{p['id']}/companies/{gone['id']}", {"state": "rejected", "reason": "Not a buyer"})
    db.execute(text("update project_companies set updated_at = now() - interval '200 days'"))
    db.commit()
    owner("POST", "/retention/run")
    work()
    assert company(owner, "Danube Logistics")["channels"] == [] and company(owner, "Bright Loom")["channels"] == kept["channels"]
