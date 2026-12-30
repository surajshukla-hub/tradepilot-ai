from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import Field
from sqlalchemy import func, select

from ..core import permissions as P
from ..core.errors import ValidationFailed
from ..db.base import utcnow
from ..models import Budget, Job, JobAttempt, Mailbox, Project, Schedule, ScheduleRun
from ..services import jobs, schedules
from ..services.common import audit, get_scoped, get_state, set_state, to_dict
from .deps import Body, Ctx, ListOut, Out, PageArgs, PageOut, scoped

router = APIRouter(tags=["operations"])
View, Edit = Depends(scoped(P.VIEW)), Depends(scoped(P.AUTOMATION))


@router.get("/jobs", response_model=PageOut(Job))
def list_jobs(state: str | None = None, type: str | None = None, page: PageArgs = Depends(), c: Ctx = View):
    stmt = select(Job).where(Job.organization_id == c.org_id)
    if state:
        stmt = stmt.where(Job.state == state)
    if type:
        stmt = stmt.where(Job.type == type)
    return c.page(stmt.order_by(Job.created_at.desc(), Job.id), page.page, page.size)


@router.get("/jobs/{jid}", response_model=Out(Job))
def get_job(jid: uuid.UUID, c: Ctx = View):
    j = get_scoped(c.db, Job, jid, c.org_id)
    return to_dict(j, attempt_history=[to_dict(a, exclude={"worker"}) for a in c.db.scalars(select(JobAttempt).where(JobAttempt.job_id == j.id).order_by(JobAttempt.number))])


@router.post("/jobs/{jid}/{action}", response_model=Out(Job))
def act(jid: uuid.UUID, action: Literal["cancel", "pause", "resume", "retry"], c: Ctx = Edit):
    j = get_scoped(c.db, Job, jid, c.org_id, lock=True)
    if j.type == "outreach.dispatch":
        raise ValidationFailed("Control messages from their campaign", "use_campaign")
    if action == "cancel":
        jobs.cancel(c.db, j)
    elif action == "retry":
        if j.type == "research.run":
            raise ValidationFailed("Retry the run from its project page", "use_run")
        jobs.retry(c.db, j)
    else:
        jobs.pause(c.db, j, action == "pause")
    audit(c.db, c.org_id, c.user.id, f"job.{action}", j)
    return c.done(j)


class ScheduleIn(Body):
    name: str = Field(min_length=3, max_length=200)
    job_type: Literal["research.refresh", "mailbox.sync", "retention.run"]
    project_id: uuid.UUID | None = None
    mailbox_id: uuid.UUID | None = None
    every_hours: int = Field(ge=1, le=24 * 90)
    at_time: str | None = Field(None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    timezone: str = "Europe/Budapest"
    enabled: bool = True


def _apply(c: Ctx, s: Schedule, body: ScheduleIn) -> None:
    schedules.zone(body.timezone)
    payload = {}
    if body.job_type == "research.refresh":
        if not body.project_id:
            raise ValidationFailed("Choose a project", fields={"project_id": "Required"})
        if body.every_hours < 24:
            raise ValidationFailed("Research can be refreshed once a day at most", fields={"every_hours": "At least 24"})
        payload["project_id"] = str(get_scoped(c.db, Project, body.project_id, c.org_id).id)
    if body.job_type == "retention.run" and P.ADMIN not in c.permissions:
        raise ValidationFailed("Only an owner can schedule retention")
    if body.mailbox_id:
        payload["mailbox_id"] = str(get_scoped(c.db, Mailbox, body.mailbox_id, c.org_id).id)
    s.name, s.job_type, s.payload, s.every_hours, s.at_time, s.timezone, s.enabled, s.approved_by = body.name, body.job_type, payload, body.every_hours, body.at_time, body.timezone, body.enabled, c.user.id
    s.next_run_at = None
    s.next_run_at = schedules.next_occurrence(s, utcnow()) if s.at_time and s.every_hours % 24 == 0 else utcnow() + timedelta(hours=s.every_hours)


@router.get("/schedules", response_model=ListOut(Schedule))
def list_schedules(c: Ctx = View):
    return [to_dict(s, runs=[to_dict(r) for r in c.db.scalars(select(ScheduleRun).where(ScheduleRun.schedule_id == s.id).order_by(ScheduleRun.occurrence.desc()).limit(5))]) for s in c.db.scalars(select(Schedule).where(Schedule.organization_id == c.org_id).order_by(Schedule.created_at))]


@router.post("/schedules", status_code=201, response_model=Out(Schedule))
def add_schedule(body: ScheduleIn, c: Ctx = Edit):
    s = Schedule(organization_id=c.org_id)
    _apply(c, s, body)
    c.db.add(s)
    c.db.flush()
    audit(c.db, c.org_id, c.user.id, "schedule.create", s)
    return c.done(s)


@router.put("/schedules/{sid}", response_model=Out(Schedule))
def edit_schedule(sid: uuid.UUID, body: ScheduleIn, c: Ctx = Edit):
    s = get_scoped(c.db, Schedule, sid, c.org_id, lock=True)
    _apply(c, s, body)
    audit(c.db, c.org_id, c.user.id, "schedule.edit", s)
    return c.done(s)


@router.delete("/schedules/{sid}", status_code=204)
def delete_schedule(sid: uuid.UUID, c: Ctx = Edit):
    s = get_scoped(c.db, Schedule, sid, c.org_id)
    audit(c.db, c.org_id, c.user.id, "schedule.delete", s, detail={"name": s.name})
    c.db.delete(s)
    c.done()


class Pause(Body):
    paused: bool


@router.get("/automation")
def automation(c: Ctx = View):
    counts = dict(c.db.execute(select(Job.state, func.count()).where(Job.organization_id == c.org_id).group_by(Job.state)).all())
    budgets = c.db.scalars(select(Budget).where(Budget.organization_id == c.org_id, Budget.scope.like("day:%")).order_by(Budget.scope.desc(), Budget.metric).limit(60))
    return {"paused": get_state(c.db, "automation").get("paused", False), "jobs": counts, "worker_age_seconds": jobs.worker_age_seconds(c.db), "budgets": [to_dict(b) for b in budgets]}


@router.post("/automation")
def pause_automation(body: Pause, c: Ctx = Depends(scoped(P.ADMIN))):
    set_state(c.db, "automation", {"paused": body.paused})
    audit(c.db, c.org_id, c.user.id, "automation.pause" if body.paused else "automation.resume")
    return c.done({"paused": body.paused})
