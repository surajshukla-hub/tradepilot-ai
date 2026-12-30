"""Durable queue on PostgreSQL: SKIP LOCKED claims, leases with heartbeats, capped backoff."""
from __future__ import annotations

import random
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from ..core.config import get_settings
from ..core.errors import AppError, Cancelled, Conflict
from ..db.base import SessionLocal, utcnow
from ..models import Job, JobAttempt, WorkerHeartbeat

HANDLERS: dict[str, Callable[[JobContext], dict | None]] = {}
# Runs when a job of this type ends abnormally: (db, job, reason) with reason failed|cancelled|lost.
ON_ABNORMAL: dict[str, Callable] = {}


def handler(job_type: str, *, on_abnormal: Callable | None = None):
    def wrap(fn):
        HANDLERS[job_type] = fn
        if on_abnormal:
            ON_ABNORMAL[job_type] = on_abnormal
        return fn
    return wrap


@dataclass
class JobContext:
    job_id: uuid.UUID
    org_id: uuid.UUID
    payload: dict
    requested_by: uuid.UUID | None
    attempt: int

    def cancelled(self) -> bool:
        with SessionLocal() as db:
            return bool(db.scalar(select(Job.cancel_requested).where(Job.id == self.job_id)))

    def check(self) -> None:
        if self.cancelled():
            raise Cancelled("Cancelled by the operator")

    def progress(self, **values) -> None:
        with SessionLocal() as db:
            job = db.get(Job, self.job_id)
            job.progress = {**(job.progress or {}), **values}
            db.commit()


def enqueue(db: Session, org_id, job_type: str, payload: dict, *, key: str | None = None, run_at: datetime | None = None,
            requested_by=None, max_attempts: int = 3, priority: int = 100, schedule_id=None) -> Job:
    """Enqueued in the caller's transaction, so a job exists only if the business change committed."""
    if job_type not in HANDLERS:
        raise AppError(f"Unknown job type {job_type}", "unknown_job")
    job_id = uuid.uuid4()
    values = dict(id=job_id, organization_id=org_id, type=job_type, payload=payload, state="queued", priority=priority,
                  attempts=0, max_attempts=max_attempts, run_at=run_at or utcnow(), cancel_requested=False, progress={},
                  result={}, idempotency_key=key, requested_by=requested_by, schedule_id=schedule_id)
    db.execute(insert(Job).values(**values).on_conflict_do_nothing(index_elements=["idempotency_key"]))
    db.flush()
    return db.scalar(select(Job).where(Job.idempotency_key == key) if key else select(Job).where(Job.id == job_id))


def claim(worker: str) -> Job | None:
    with SessionLocal() as db:
        now = utcnow()
        job = db.scalar(select(Job).where(Job.state == "queued", Job.run_at <= now)
                        .order_by(Job.priority, Job.run_at).limit(1).with_for_update(skip_locked=True))
        if job is None:
            return None
        job.state, job.lease_owner = "running", worker
        job.lease_until = now + timedelta(seconds=get_settings().worker_lease_seconds)
        job.attempts += 1
        job.started_at = job.started_at or now
        db.add(JobAttempt(job_id=job.id, number=job.attempts, worker=worker))
        db.commit()
        return job


def renew(job_id, worker: str) -> bool:
    with SessionLocal() as db:
        n = db.execute(update(Job).where(Job.id == job_id, Job.lease_owner == worker, Job.state == "running")
                       .values(lease_until=utcnow() + timedelta(seconds=get_settings().worker_lease_seconds))).rowcount  # type: ignore[attr-defined]
        db.commit()
        return bool(n)


def _close_attempt(db: Session, job: Job, outcome: str, code=None, error=None) -> None:
    db.execute(update(JobAttempt).where(JobAttempt.job_id == job.id, JobAttempt.number == job.attempts)
               .values(outcome=outcome, error_code=code, error=error, finished_at=utcnow()))


def backoff(attempt: int) -> timedelta:
    return timedelta(seconds=min(900, 10 * 3 ** (attempt - 1)) * random.uniform(0.8, 1.2))


def finish(job_id, worker: str, *, result: dict | None = None, error: AppError | Exception | None = None) -> str:
    """Record the outcome. Ignored if this worker no longer holds the lease."""
    from ..core.logging import redact

    with SessionLocal() as db:
        job = db.scalar(select(Job).where(Job.id == job_id).with_for_update())
        if job is None or job.lease_owner != worker or job.state != "running":
            return "lost"
        job.lease_owner = job.lease_until = None
        if error is None:
            job.state, job.result, job.finished_at = "succeeded", result or {}, utcnow()
            job.error = job.error_code = None
            _close_attempt(db, job, "succeeded")
        else:
            code = getattr(error, "code", "internal_error")
            message = redact(error.message if isinstance(error, AppError) else f"{type(error).__name__}: {error}")[:1000]
            job.error_code, job.error = code, message
            if isinstance(error, Cancelled) or job.cancel_requested:
                job.state, job.finished_at = "cancelled", utcnow()
            elif getattr(error, "retryable", not isinstance(error, AppError)) and job.attempts < job.max_attempts:
                job.state, job.run_at = "queued", utcnow() + backoff(job.attempts)
            else:
                job.state, job.finished_at = "failed", utcnow()
            _close_attempt(db, job, job.state if job.state != "queued" else "retry", code, message)
            if job.state in ("failed", "cancelled") and job.type in ON_ABNORMAL:
                ON_ABNORMAL[job.type](db, job, job.state)
        db.commit()
        return job.state


def recover_expired() -> int:
    """Jobs whose worker vanished are queued again. Handlers are resumable; message dispatch treats an
    interrupted attempt as uncertain and never re-sends (see services/dispatch.py)."""
    with SessionLocal() as db:
        jobs = db.scalars(select(Job).where(Job.state == "running", Job.lease_until < utcnow())
                          .with_for_update(skip_locked=True)).all()
        for job in jobs:
            _close_attempt(db, job, "lost", "lease_expired", "The worker stopped before finishing")
            job.lease_owner = job.lease_until = None
            if job.cancel_requested:
                job.state, job.finished_at = "cancelled", utcnow()
            elif job.attempts >= job.max_attempts + 2:
                job.state, job.finished_at = "failed", utcnow()
                job.error_code, job.error = "lease_expired", "The worker stopped repeatedly while running this job"
            else:
                job.state, job.run_at = "queued", utcnow()
            if job.state != "queued" and job.type in ON_ABNORMAL:
                ON_ABNORMAL[job.type](db, job, "lost")
        db.commit()
        return len(jobs)


def cancel(db: Session, job: Job) -> Job:
    if job.state in ("queued", "paused"):
        job.state, job.finished_at, job.cancel_requested = "cancelled", utcnow(), True
        if job.type in ON_ABNORMAL:
            ON_ABNORMAL[job.type](db, job, "cancelled")
    elif job.state == "running":
        job.cancel_requested = True
    else:
        raise Conflict(f"A {job.state} job cannot be cancelled", "invalid_transition")
    return job


def retry(db: Session, job: Job) -> Job:
    if job.type == "outreach.dispatch":
        raise Conflict("Message dispatch is never retried from the job list. Use the campaign's reconcile action.",
                       "unsafe_retry")
    if job.state not in ("failed", "cancelled"):
        raise Conflict(f"A {job.state} job cannot be retried", "invalid_transition")
    job.state, job.run_at, job.cancel_requested = "queued", utcnow(), False
    job.max_attempts = job.attempts + 3
    job.error = job.error_code = job.finished_at = None
    return job


def pause(db: Session, job: Job, paused: bool) -> Job:
    if paused and job.state == "queued":
        job.state = "paused"
    elif not paused and job.state == "paused":
        job.state = "queued"
    else:
        raise Conflict("Only a queued job can be paused and only a paused job can be resumed", "invalid_transition")
    return job


def heartbeat(worker: str) -> None:
    with SessionLocal() as db:
        db.merge(WorkerHeartbeat(worker=worker, at=utcnow()))
        db.commit()


def worker_age_seconds(db: Session) -> float | None:
    last = db.scalar(select(func.max(WorkerHeartbeat.at)))
    return (utcnow() - last).total_seconds() if last else None
