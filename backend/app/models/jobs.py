from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import CheckConstraint, Computed, Index, UniqueConstraint
from sqlalchemy.dialects.postgresql import TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

from ..db.base import Base, Id, OrgScoped, Times, fk


class Job(Times, Base):
    __tablename__ = "jobs"
    __table_args__ = (Index("ix_jobs_pending", "priority", "run_at", postgresql_where="state = 'queued'"),
                      Index("ix_jobs_leases", "lease_until", postgresql_where="state = 'running'"),
                      Index("ix_jobs_org", "organization_id", "created_at"))
    organization_id: Mapped[uuid.UUID | None] = fk("organizations.id", null=True, ondelete="CASCADE", index=False)
    type: Mapped[str]
    payload: Mapped[dict] = mapped_column(default=dict)  # references only, never secrets
    state: Mapped[str] = mapped_column(default="queued")  # queued|running|succeeded|failed|cancelled|paused
    priority: Mapped[int] = mapped_column(default=100)
    attempts: Mapped[int] = mapped_column(default=0)
    max_attempts: Mapped[int] = mapped_column(default=3)
    run_at: Mapped[datetime]
    lease_owner: Mapped[str | None]
    lease_until: Mapped[datetime | None]
    cancel_requested: Mapped[bool] = mapped_column(default=False)
    progress: Mapped[dict] = mapped_column(default=dict)
    result: Mapped[dict] = mapped_column(default=dict)
    error_code: Mapped[str | None]
    error: Mapped[str | None]
    idempotency_key: Mapped[str | None] = mapped_column(unique=True)
    requested_by: Mapped[uuid.UUID | None] = fk("users.id", null=True)
    schedule_id: Mapped[uuid.UUID | None] = fk("schedules.id", null=True)
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]


class JobAttempt(Id, Base):
    __tablename__ = "job_attempts"
    job_id: Mapped[uuid.UUID] = fk("jobs.id")
    number: Mapped[int]
    worker: Mapped[str]
    outcome: Mapped[str] = mapped_column(default="running")
    error_code: Mapped[str | None]
    error: Mapped[str | None]
    finished_at: Mapped[datetime | None]


class Schedule(OrgScoped, Times, Base):
    __tablename__ = "schedules"
    name: Mapped[str]
    job_type: Mapped[str]
    payload: Mapped[dict] = mapped_column(default=dict)
    every_hours: Mapped[int]
    at_time: Mapped[str | None]  # HH:MM in `timezone`, used when every_hours is a multiple of 24
    timezone: Mapped[str] = mapped_column(default="Europe/Budapest")
    enabled: Mapped[bool] = mapped_column(default=True)
    next_run_at: Mapped[datetime] = mapped_column(index=True)
    last_run_at: Mapped[datetime | None]
    approved_by: Mapped[uuid.UUID | None] = fk("users.id", null=True)


class ScheduleRun(Id, Base):
    __tablename__ = "schedule_runs"
    __table_args__ = (UniqueConstraint("schedule_id", "occurrence"),)
    schedule_id: Mapped[uuid.UUID] = fk("schedules.id")
    occurrence: Mapped[datetime]
    outcome: Mapped[str]  # enqueued | skipped_missed | skipped_paused
    job_id: Mapped[uuid.UUID | None] = fk("jobs.id", null=True)


class WorkerHeartbeat(Base):
    __tablename__ = "worker_heartbeats"
    worker: Mapped[str] = mapped_column(primary_key=True)
    at: Mapped[datetime]


class Budget(OrgScoped, Id, Base):
    __tablename__ = "budgets"
    __table_args__ = (UniqueConstraint("organization_id", "scope", "metric"),
                      CheckConstraint("used >= 0 AND reserved >= 0", name="ck_budget_nonnegative"))
    scope: Mapped[str]  # run:<id> | day:<YYYY-MM-DD>
    metric: Mapped[str]  # queries | pages | bytes | ai_requests | ai_tokens | outbound
    limit: Mapped[int]
    used: Mapped[int] = mapped_column(default=0)
    reserved: Mapped[int] = mapped_column(default=0)


class BudgetReservation(Id, Base):
    __tablename__ = "budget_reservations"
    budget_id: Mapped[uuid.UUID] = fk("budgets.id")
    group_id: Mapped[uuid.UUID] = mapped_column(index=True)
    amount: Mapped[int]
    state: Mapped[str] = mapped_column(default="open")  # open | settled | released


class ProviderUsage(OrgScoped, Id, Base):
    __tablename__ = "provider_usage"
    kind: Mapped[str]  # search | llm | fetch
    adapter: Mapped[str]
    model: Mapped[str | None]
    task: Mapped[str | None]
    run_id: Mapped[uuid.UUID | None] = fk("research_runs.id", null=True)
    status: Mapped[str]
    cached: Mapped[bool] = mapped_column(default=False)
    input_tokens: Mapped[int | None]
    output_tokens: Mapped[int | None]
    cost_estimate: Mapped[Decimal | None]  # NULL = unknown, not free
    cost_currency: Mapped[str | None]
    latency_ms: Mapped[int | None]
    prompt_version: Mapped[str | None]


class ExportFile(OrgScoped, Times, Base):
    __tablename__ = "exports"
    kind: Mapped[str]
    format: Mapped[str]
    params: Mapped[dict] = mapped_column(default=dict)
    state: Mapped[str] = mapped_column(default="queued")  # queued | ready | failed | expired
    filename: Mapped[str | None]
    storage_key: Mapped[str | None]
    row_count: Mapped[int | None]
    error: Mapped[str | None]
    expires_at: Mapped[datetime | None]
    requested_by: Mapped[uuid.UUID | None] = fk("users.id", null=True)


class SearchEntry(OrgScoped, Id, Base):
    """Full-text index over everything the knowledge hub may cite."""

    __tablename__ = "search_entries"
    __table_args__ = (UniqueConstraint("entity_type", "entity_id", "part"),
                      Index("ix_search_tsv", "tsv", postgresql_using="gin"))
    entity_type: Mapped[str]  # evidence | document | note | company | product | quote | approved_claim
    entity_id: Mapped[uuid.UUID]
    part: Mapped[str] = mapped_column(default="")
    company_id: Mapped[uuid.UUID | None] = fk("companies.id", null=True, ondelete="CASCADE")
    title: Mapped[str]
    body: Mapped[str]
    link: Mapped[str]
    dated: Mapped[datetime]
    tsv: Mapped[str] = mapped_column(
        TSVECTOR,
        Computed("setweight(to_tsvector('simple', title), 'A') || setweight(to_tsvector('simple', body), 'B')", persisted=True),
    )
