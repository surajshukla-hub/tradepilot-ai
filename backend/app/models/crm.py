from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Index, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from ..db.base import Base, Id, OrgScoped, Times, fk


class Opportunity(OrgScoped, Times, Base):
    __tablename__ = "opportunities"
    __table_args__ = (Index("ix_opportunity_list", "organization_id", "stage", "assignee_id"),)
    title: Mapped[str]
    stage: Mapped[str] = mapped_column(default="discovered")
    needs_attention: Mapped[bool] = mapped_column(default=False)
    origin: Mapped[str] = mapped_column(default="manual")
    project_id: Mapped[uuid.UUID | None] = fk("projects.id", null=True)
    assignee_id: Mapped[uuid.UUID | None] = fk("users.id", null=True)
    value_amount: Mapped[Decimal | None]
    currency: Mapped[str | None]
    next_action: Mapped[str | None]
    next_action_due: Mapped[date | None]
    last_activity_at: Mapped[datetime]
    tags: Mapped[list] = mapped_column(default=list)
    version: Mapped[int] = mapped_column(default=1)


class OpportunityParty(OrgScoped, Id, Base):
    __tablename__ = "opportunity_parties"
    __table_args__ = (UniqueConstraint("opportunity_id", "company_id", "product_id", postgresql_nulls_not_distinct=True),)
    opportunity_id: Mapped[uuid.UUID] = fk("opportunities.id")
    company_id: Mapped[uuid.UUID] = fk("companies.id")
    product_id: Mapped[uuid.UUID | None] = fk("products.id", null=True)
    role: Mapped[str] = mapped_column(default="buyer")


class StageEvent(OrgScoped, Id, Base):
    __tablename__ = "stage_events"
    opportunity_id: Mapped[uuid.UUID] = fk("opportunities.id")
    from_stage: Mapped[str | None]
    to_stage: Mapped[str]
    reason: Mapped[str | None]
    actor_id: Mapped[uuid.UUID | None] = fk("users.id", null=True)
    automatic_ref: Mapped[str | None]


class Note(OrgScoped, Times, Base):
    __tablename__ = "notes"
    __table_args__ = (Index("ix_notes_subject", "subject_type", "subject_id"),)
    subject_type: Mapped[str]
    subject_id: Mapped[uuid.UUID]
    body: Mapped[str]
    author_id: Mapped[uuid.UUID | None] = fk("users.id", null=True)


class Task(OrgScoped, Times, Base):
    __tablename__ = "tasks"
    __table_args__ = (
        Index("uq_task_open_dedupe", "organization_id", "dedupe_key", unique=True,
              postgresql_where="status = 'open' AND dedupe_key IS NOT NULL"),
        Index("ix_tasks_owner", "organization_id", "status", "assignee_id", "due_at"),
    )
    title: Mapped[str]
    kind: Mapped[str] = mapped_column(default="general")
    status: Mapped[str] = mapped_column(default="open")  # open | done | cancelled
    detail: Mapped[str | None]
    due_at: Mapped[datetime | None]
    assignee_id: Mapped[uuid.UUID | None] = fk("users.id", null=True)
    subject_type: Mapped[str | None]
    subject_id: Mapped[uuid.UUID | None]
    dedupe_key: Mapped[str | None]
    created_by: Mapped[uuid.UUID | None] = fk("users.id", null=True)
    completed_at: Mapped[datetime | None]


class Notification(OrgScoped, Id, Base):
    __tablename__ = "notifications"
    title: Mapped[str]
    body: Mapped[str | None]
    link: Mapped[str | None]
    read_at: Mapped[datetime | None]


class SavedView(OrgScoped, Id, Base):
    __tablename__ = "saved_views"
    user_id: Mapped[uuid.UUID] = fk("users.id")
    page: Mapped[str]
    name: Mapped[str]
    params: Mapped[str]


class Requirement(OrgScoped, Times, Base):
    __tablename__ = "requirements"
    title: Mapped[str]
    buyer_company_id: Mapped[uuid.UUID | None] = fk("companies.id", null=True)
    opportunity_id: Mapped[uuid.UUID | None] = fk("opportunities.id", null=True)
    category_id: Mapped[uuid.UUID | None] = fk("product_categories.id", null=True)
    state: Mapped[str] = mapped_column(default="draft")  # draft | confirmed
    exploratory: Mapped[bool] = mapped_column(default=True)
    data: Mapped[dict] = mapped_column(default=dict)
    disclosable: Mapped[list] = mapped_column(default=list)  # fields that may appear in a supplier-facing RFQ
    revision: Mapped[int] = mapped_column(default=1)
    confirmed_by: Mapped[uuid.UUID | None] = fk("users.id", null=True)
    confirmed_at: Mapped[datetime | None]


class RequirementRevision(Id, Base):
    __tablename__ = "requirement_revisions"
    __table_args__ = (UniqueConstraint("requirement_id", "number"),)
    requirement_id: Mapped[uuid.UUID] = fk("requirements.id")
    number: Mapped[int]
    snapshot: Mapped[dict]
    actor_id: Mapped[uuid.UUID | None] = fk("users.id", null=True)


class Rfq(OrgScoped, Times, Base):
    __tablename__ = "rfqs"
    title: Mapped[str]
    requirement_id: Mapped[uuid.UUID] = fk("requirements.id")
    requirement_revision: Mapped[int]
    opportunity_id: Mapped[uuid.UUID | None] = fk("opportunities.id", null=True)
    state: Mapped[str] = mapped_column(default="created")
    response_due: Mapped[date | None]
    selected_quote_id: Mapped[uuid.UUID | None]  # validated in the service; no FK, to avoid a table cycle
    decision_reason: Mapped[str | None]


class RfqSupplier(OrgScoped, Times, Base):
    __tablename__ = "rfq_suppliers"
    __table_args__ = (UniqueConstraint("rfq_id", "company_id"),)
    rfq_id: Mapped[uuid.UUID] = fk("rfqs.id")
    company_id: Mapped[uuid.UUID] = fk("companies.id")
    state: Mapped[str] = mapped_column(default="candidate")  # candidate | drafted | requested | quoted | declined
    match: Mapped[dict] = mapped_column(default=dict)
    draft_id: Mapped[uuid.UUID | None] = fk("drafts.id", null=True)


class Quote(OrgScoped, Times, Base):
    __tablename__ = "quotes"
    rfq_id: Mapped[uuid.UUID] = fk("rfqs.id")
    company_id: Mapped[uuid.UUID] = fk("companies.id")
    state: Mapped[str] = mapped_column(default="proposed")  # proposed | confirmed | rejected
    revision: Mapped[int] = mapped_column(default=1)
    origin: Mapped[str] = mapped_column(default="manual")  # manual | extracted
    document_id: Mapped[uuid.UUID | None] = fk("documents.id", null=True)
    message_id: Mapped[uuid.UUID | None]
    evidence: Mapped[dict] = mapped_column(default=dict)  # field -> excerpt
    product_name: Mapped[str | None]
    specification: Mapped[dict] = mapped_column(default=dict)
    unit_price: Mapped[Decimal | None]
    currency: Mapped[str | None]
    unit: Mapped[str | None]
    quantity: Mapped[Decimal | None]
    moq: Mapped[Decimal | None]
    tiers: Mapped[list] = mapped_column(default=list)
    packing: Mapped[str | None]
    incoterm: Mapped[str | None]
    incoterm_place: Mapped[str | None]
    lead_time_days: Mapped[int | None]
    origin_country: Mapped[str | None]
    shipment_mode: Mapped[str | None]
    payment_terms: Mapped[str | None]
    certifications: Mapped[list] = mapped_column(default=list)
    included: Mapped[list] = mapped_column(default=list)
    excluded: Mapped[list] = mapped_column(default=list)
    issued_on: Mapped[date | None]
    valid_until: Mapped[date | None]
    notes: Mapped[str | None]
    confirmed_by: Mapped[uuid.UUID | None] = fk("users.id", null=True)
    confirmed_at: Mapped[datetime | None]


class QuoteRevision(Id, Base):
    __tablename__ = "quote_revisions"
    __table_args__ = (UniqueConstraint("quote_id", "number"),)
    quote_id: Mapped[uuid.UUID] = fk("quotes.id")
    number: Mapped[int]
    snapshot: Mapped[dict]
    actor_id: Mapped[uuid.UUID | None] = fk("users.id", null=True)


class ComparisonRecord(OrgScoped, Id, Base):
    __tablename__ = "comparison_records"
    rfq_id: Mapped[uuid.UUID] = fk("rfqs.id")
    params: Mapped[dict]
    result: Mapped[dict]
    actor_id: Mapped[uuid.UUID | None] = fk("users.id", null=True)


class ExchangeRate(OrgScoped, Id, Base):
    """1 unit of from_currency = rate units of to_currency."""

    __tablename__ = "exchange_rates"
    from_currency: Mapped[str]
    to_currency: Mapped[str]
    rate: Mapped[Decimal]
    rate_date: Mapped[date]
    source: Mapped[str]


class CostScenario(OrgScoped, Times, Base):
    __tablename__ = "cost_scenarios"
    name: Mapped[str]
    quote_id: Mapped[uuid.UUID | None] = fk("quotes.id", null=True)
    opportunity_id: Mapped[uuid.UUID | None] = fk("opportunities.id", null=True)
    inputs: Mapped[dict]
    revision: Mapped[int] = mapped_column(default=1)
    synthetic: Mapped[bool] = mapped_column(default=False)
    created_by: Mapped[uuid.UUID | None] = fk("users.id", null=True)


class CalculationRun(OrgScoped, Id, Base):
    __tablename__ = "calculation_runs"
    scenario_id: Mapped[uuid.UUID] = fk("cost_scenarios.id")
    revision: Mapped[int]
    formula_version: Mapped[str]
    inputs: Mapped[dict]
    result: Mapped[dict]
