from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from ..core.errors import ValidationFailed
from ..db.base import SessionLocal, utcnow
from ..models import Project, Schedule, ScheduleRun
from . import jobs
from .common import get_state

# A schedule that is later than this (laptop asleep, stack stopped) is skipped, not replayed.
MISSED_AFTER = timedelta(minutes=30)
ALLOWED = {"research.refresh", "mailbox.sync", "retention.run"}


def zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValidationFailed(f"Unknown timezone '{name}'", "bad_timezone") from exc


def next_occurrence(s: Schedule, after: datetime) -> datetime:
    if s.at_time and s.every_hours % 24 == 0:
        tz = zone(s.timezone)
        hour, minute = (int(x) for x in s.at_time.split(":"))
        base = (s.last_run_at or after).astimezone(tz)
        days = s.every_hours // 24
        candidate = base.replace(hour=hour, minute=minute, second=0, microsecond=0)
        while candidate <= after.astimezone(tz):
            candidate += timedelta(days=days if s.last_run_at else 1)
        return candidate.astimezone(ZoneInfo("UTC"))
    step = timedelta(hours=s.every_hours)
    nxt = s.next_run_at or after
    while nxt <= after:
        nxt += step
    return nxt


def tick() -> int:
    """Enqueue due schedules. The unique (schedule, occurrence) row makes this safe with several workers."""
    count = 0
    with SessionLocal() as db:
        now = utcnow()
        paused = get_state(db, "automation").get("paused", False)
        due = db.scalars(select(Schedule).where(Schedule.enabled, Schedule.next_run_at <= now)
                         .with_for_update(skip_locked=True)).all()
        for s in due:
            occurrence = s.next_run_at
            outcome = "enqueued"
            if paused:
                outcome = "skipped_paused"
            elif now - occurrence > MISSED_AFTER:
                outcome = "skipped_missed"
            elif s.payload.get("project_id"):
                project = db.get(Project, uuid.UUID(s.payload["project_id"]))
                if project is None or project.status != "active":
                    outcome = "skipped_paused"
            inserted = db.execute(insert(ScheduleRun).values(id=uuid.uuid4(), schedule_id=s.id, occurrence=occurrence,
                                                             outcome=outcome)
                                  .on_conflict_do_nothing().returning(ScheduleRun.id)).scalar()
            if inserted and outcome == "enqueued":
                job = jobs.enqueue(db, s.organization_id, s.job_type, {**s.payload, "schedule_id": str(s.id)},
                                   key=f"schedule:{s.id}:{occurrence.isoformat()}", schedule_id=s.id,
                                   requested_by=s.approved_by)
                db.get(ScheduleRun, inserted).job_id = job.id
                s.last_run_at = now
                count += 1
            s.next_run_at = next_occurrence(s, now)
        db.commit()
    return count
