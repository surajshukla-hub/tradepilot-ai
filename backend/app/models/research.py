from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import ForeignKeyConstraint, Index, Numeric, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from ..db.base import Base, Id, OrgScoped, Times, fk


class Project(OrgScoped, Times, Base):
    __tablename__ = "projects"
    title: Mapped[str]
    mode: Mapped[str]
    status: Mapped[str] = mapped_column(default="active", index=True)
    objective: Mapped[str] = mapped_column(default="")
    criteria: Mapped[dict] = mapped_column(default=dict)
    limits: Mapped[dict] = mapped_column(default=dict)
    scoring_policy_id: Mapped[uuid.UUID | None] = fk("scoring_policies.id", null=True)
    requirement_id: Mapped[uuid.UUID | None]  # validated in the service; no FK, to avoid a table cycle
    document_id: Mapped[uuid.UUID | None]
    is_template: Mapped[bool] = mapped_column(default=False)
    notes: Mapped[str | None]
    version: Mapped[int] = mapped_column(default=1)
    created_by: Mapped[uuid.UUID | None] = fk("users.id", null=True)


class ProjectRevision(Id, Base):
    __tablename__ = "project_revisions"
    __table_args__ = (UniqueConstraint("project_id", "number"),)
    project_id: Mapped[uuid.UUID] = fk("projects.id")
    number: Mapped[int]
    snapshot: Mapped[dict]
    actor_id: Mapped[uuid.UUID | None] = fk("users.id", null=True)


class ResearchPlan(OrgScoped, Times, Base):
    __tablename__ = "research_plans"
    project_id: Mapped[uuid.UUID] = fk("projects.id")
    project_version: Mapped[int]
    status: Mapped[str] = mapped_column(default="proposed")  # proposed | approved | superseded
    generated_by: Mapped[str]
    queries: Mapped[list] = mapped_column(default=list)
    summary: Mapped[dict] = mapped_column(default=dict)
    approved_by: Mapped[uuid.UUID | None] = fk("users.id", null=True)
    approved_at: Mapped[datetime | None]


class ResearchRun(OrgScoped, Times, Base):
    __tablename__ = "research_runs"
    project_id: Mapped[uuid.UUID] = fk("projects.id")
    plan_id: Mapped[uuid.UUID] = fk("research_plans.id")
    state: Mapped[str] = mapped_column(default="queued", index=True)
    trigger: Mapped[str] = mapped_column(default="manual")
    snapshot: Mapped[dict] = mapped_column(default=dict)
    counts: Mapped[dict] = mapped_column(default=dict)
    diagnostics: Mapped[list] = mapped_column(default=list)
    error: Mapped[str | None]
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    created_by: Mapped[uuid.UUID | None] = fk("users.id", null=True)


class SearchQuery(Id, Base):
    __tablename__ = "search_queries"
    __table_args__ = (UniqueConstraint("run_id", "query_hash"),)
    run_id: Mapped[uuid.UUID] = fk("research_runs.id")
    ordinal: Mapped[int]
    text: Mapped[str]
    language: Mapped[str | None]
    country: Mapped[str | None]
    purpose: Mapped[str | None]
    query_hash: Mapped[str]
    state: Mapped[str] = mapped_column(default="pending")
    provider: Mapped[str | None]
    cached: Mapped[bool] = mapped_column(default=False)
    retrieved_at: Mapped[datetime | None]
    result_count: Mapped[int | None]
    error: Mapped[str | None]


class RunItem(Id, Base):
    """One candidate URL. Its state makes a run resumable after a crash or pause."""

    __tablename__ = "run_items"
    __table_args__ = (UniqueConstraint("run_id", "url_hash"),)
    run_id: Mapped[uuid.UUID] = fk("research_runs.id")
    query_id: Mapped[uuid.UUID | None] = fk("search_queries.id", null=True)
    url: Mapped[str]
    url_hash: Mapped[str]
    domain: Mapped[str]
    title: Mapped[str | None]
    snippet: Mapped[str | None]
    rank: Mapped[int] = mapped_column(default=0)
    state: Mapped[str] = mapped_column(default="pending")  # pending|fetched|extracted|qualified|discarded|failed
    reason: Mapped[str | None]
    source_id: Mapped[uuid.UUID | None] = fk("sources.id", null=True)
    company_id: Mapped[uuid.UUID | None] = fk("companies.id", null=True)


class SearchCache(OrgScoped, Id, Base):
    __tablename__ = "search_cache"
    __table_args__ = (UniqueConstraint("organization_id", "provider", "query_hash"),)
    provider: Mapped[str]
    query_hash: Mapped[str]
    results: Mapped[list]
    retrieved_at: Mapped[datetime]
    expires_at: Mapped[datetime]


class ProjectCompany(OrgScoped, Times, Base):
    __tablename__ = "project_companies"
    __table_args__ = (UniqueConstraint("project_id", "company_id"),)
    project_id: Mapped[uuid.UUID] = fk("projects.id")
    company_id: Mapped[uuid.UUID] = fk("companies.id")
    state: Mapped[str] = mapped_column(default="candidate")  # candidate|shortlisted|accepted|rejected|excluded
    reason: Mapped[str | None]
    first_run_id: Mapped[uuid.UUID | None] = fk("research_runs.id", null=True)
    last_run_id: Mapped[uuid.UUID | None] = fk("research_runs.id", null=True)
    changes: Mapped[list] = mapped_column(default=list)


class Source(OrgScoped, Id, Base):
    __tablename__ = "sources"
    kind: Mapped[str]  # web | document | email | manual
    url: Mapped[str | None]
    url_hash: Mapped[str | None] = mapped_column(index=True)
    title: Mapped[str | None]
    content_hash: Mapped[str | None]
    retrieved_at: Mapped[datetime]
    adapter: Mapped[str]
    language: Mapped[str | None]
    status: Mapped[str] = mapped_column(default="ok")  # ok | blocked | error | missing
    diagnostic: Mapped[str | None]
    document_id: Mapped[uuid.UUID | None] = fk("documents.id", null=True, ondelete="CASCADE")
    synthetic: Mapped[bool] = mapped_column(default=False)


class EvidenceItem(OrgScoped, Id, Base):
    __tablename__ = "evidence_items"
    __table_args__ = (UniqueConstraint("source_id", "checksum"),)
    source_id: Mapped[uuid.UUID] = fk("sources.id")
    excerpt: Mapped[str]
    location: Mapped[str | None]
    checksum: Mapped[str]


CLAIM_STATES = (
    "observed", "company-reported", "model-inferred", "user-confirmed", "user-entered assumption", "disputed", "unknown",
)


class Claim(OrgScoped, Times, Base):
    __tablename__ = "claims"
    __table_args__ = (Index("ix_claims_subject", "organization_id", "subject_type", "subject_id", "field"),)
    subject_type: Mapped[str]
    subject_id: Mapped[uuid.UUID]
    field: Mapped[str]
    value: Mapped[dict]  # {"v": normalized value or null}
    original_text: Mapped[str | None]
    unit: Mapped[str | None]
    state: Mapped[str]
    confidence: Mapped[Decimal] = mapped_column(Numeric(4, 3), default=Decimal("0.5"))
    method: Mapped[str]
    model_revision: Mapped[str | None]
    is_current: Mapped[bool] = mapped_column(default=True)
    revision: Mapped[int] = mapped_column(default=1)
    last_verified_at: Mapped[datetime | None]
    reviewer_id: Mapped[uuid.UUID | None] = fk("users.id", null=True)
    reviewer_notes: Mapped[str | None]


class ClaimEvidence(Base):
    __tablename__ = "claim_evidence"
    claim_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    evidence_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    __table_args__ = (
        ForeignKeyConstraint(["claim_id"], ["claims.id"], ondelete="CASCADE"),
        ForeignKeyConstraint(["evidence_id"], ["evidence_items.id"], ondelete="CASCADE"),
    )


class ScoringPolicy(OrgScoped, Times, Base):
    __tablename__ = "scoring_policies"
    __table_args__ = (UniqueConstraint("organization_id", "name", "version"),)
    name: Mapped[str]
    version: Mapped[int] = mapped_column(default=1)
    weights: Mapped[dict]
    active: Mapped[bool] = mapped_column(default=True)


class Assessment(OrgScoped, Times, Base):
    __tablename__ = "assessments"
    __table_args__ = (Index("ix_assessments_current", "project_id", "company_id", "is_current"),)
    project_id: Mapped[uuid.UUID] = fk("projects.id")
    company_id: Mapped[uuid.UUID] = fk("companies.id")
    run_id: Mapped[uuid.UUID | None] = fk("research_runs.id", null=True)
    policy_id: Mapped[uuid.UUID | None] = fk("scoring_policies.id", null=True)
    policy_version: Mapped[int]
    algorithm: Mapped[str]
    input_hash: Mapped[str]
    score: Mapped[Decimal] = mapped_column(Numeric(5, 2))
    known_weight: Mapped[int]  # weight of criteria that have evidence, out of 100
    evidence_confidence: Mapped[Decimal] = mapped_column(Numeric(4, 3))
    contact_quality: Mapped[str]
    hard_fail: Mapped[bool] = mapped_column(default=False)
    hard_checks: Mapped[list] = mapped_column(default=list)
    criteria: Mapped[list] = mapped_column(default=list)
    questions: Mapped[list] = mapped_column(default=list)
    explanation: Mapped[str | None]
    override_score: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    override_reason: Mapped[str | None]
    override_by: Mapped[uuid.UUID | None] = fk("users.id", null=True)
    is_current: Mapped[bool] = mapped_column(default=True)


class MarketStatistic(OrgScoped, Times, Base):
    __tablename__ = "market_statistics"
    period: Mapped[str]
    reporter_country: Mapped[str]
    partner_country: Mapped[str | None]
    commodity_code: Mapped[str]
    flow: Mapped[str]
    value: Mapped[Decimal]
    unit: Mapped[str]
    source: Mapped[str]
    definition: Mapped[str | None]
