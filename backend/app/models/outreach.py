from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import BigInteger, ForeignKey, Index, Numeric, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from ..db.base import Base, Id, OrgScoped, Times, fk


class ContactPolicy(OrgScoped, Times, Base):
    """A human-approved record of when a kind of contact is permitted. Not a legal opinion."""

    __tablename__ = "contact_policies"
    __table_args__ = (UniqueConstraint("organization_id", "name", "version"),)
    name: Mapped[str]
    version: Mapped[int] = mapped_column(default=1)
    state: Mapped[str] = mapped_column(default="draft")  # draft | active | retired
    jurisdictions: Mapped[list] = mapped_column(default=list)
    recipient_types: Mapped[list] = mapped_column(default=list)
    purposes: Mapped[list] = mapped_column(default=list)
    rules_text: Mapped[str] = mapped_column(default="")
    references: Mapped[list] = mapped_column(default=list)
    requires_notice: Mapped[bool] = mapped_column(default=True)
    requires_opt_out: Mapped[bool] = mapped_column(default=True)
    max_followups: Mapped[int] = mapped_column(default=0)
    effective_from: Mapped[date | None]
    review_due: Mapped[date | None]
    approved_by: Mapped[uuid.UUID | None] = fk("users.id", null=True)
    approved_at: Mapped[datetime | None]
    synthetic: Mapped[bool] = mapped_column(default=False)


class ContactAuthorization(OrgScoped, Times, Base):
    """Eligibility of ONE channel for ONE purpose and sender identity, decided by a person."""

    __tablename__ = "contact_authorizations"
    __table_args__ = (Index("ix_authorization_lookup", "channel_id", "purpose", "identity_id", "state"),)
    channel_id: Mapped[uuid.UUID] = fk("contact_channels.id")
    policy_id: Mapped[uuid.UUID] = fk("contact_policies.id")
    policy_version: Mapped[int]
    identity_id: Mapped[uuid.UUID] = fk("sending_identities.id")
    purpose: Mapped[str]
    state: Mapped[str]  # approved | denied | revoked
    basis: Mapped[str]
    basis_evidence: Mapped[str]
    valid_until: Mapped[date | None]
    decided_by: Mapped[uuid.UUID | None] = fk("users.id", null=True)
    decided_at: Mapped[datetime]
    reason: Mapped[str | None]


class Suppression(OrgScoped, Times, Base):
    __tablename__ = "suppressions"
    __table_args__ = (Index("ix_suppression_lookup", "scope", "key_hash", "state"),)
    scope: Mapped[str]  # address | domain | company
    key_hash: Mapped[str]
    display: Mapped[str | None]  # removed on erasure; key_hash keeps honouring the objection
    workspace_wide: Mapped[bool] = mapped_column(default=False)
    source: Mapped[str]
    state: Mapped[str] = mapped_column(default="active")  # active | review | lifted
    reason: Mapped[str | None]
    event_ref: Mapped[str | None]
    actor_id: Mapped[uuid.UUID | None] = fk("users.id", null=True)


class PrivacyRequest(OrgScoped, Times, Base):
    __tablename__ = "privacy_requests"
    kind: Mapped[str]  # access | correction | erasure | objection | restriction
    subject_hash: Mapped[str]
    subject_display: Mapped[str | None]
    state: Mapped[str] = mapped_column(default="received")  # received | approved | completed | rejected
    notes: Mapped[str | None]
    due_on: Mapped[date | None]
    result: Mapped[dict] = mapped_column(default=dict)
    handled_by: Mapped[uuid.UUID | None] = fk("users.id", null=True)
    completed_at: Mapped[datetime | None]


class AuditEvent(Id, Base):
    __tablename__ = "audit_events"
    __table_args__ = (Index("ix_audit_org_time", "organization_id", "created_at"),
                      Index("ix_audit_subject", "subject_type", "subject_id"))
    organization_id: Mapped[uuid.UUID | None] = fk("organizations.id", null=True, ondelete="CASCADE", index=False)
    actor_id: Mapped[uuid.UUID | None] = fk("users.id", null=True)
    actor_type: Mapped[str] = mapped_column(default="user")  # user | system
    action: Mapped[str]
    subject_type: Mapped[str | None]
    subject_id: Mapped[uuid.UUID | None]
    detail: Mapped[dict] = mapped_column(default=dict)
    reason: Mapped[str | None]
    correlation_id: Mapped[str | None]


class SystemState(Base):
    __tablename__ = "system_state"
    key: Mapped[str] = mapped_column(primary_key=True)
    value: Mapped[dict]


class Mailbox(OrgScoped, Times, Base):
    __tablename__ = "mailboxes"
    name: Mapped[str]
    adapter: Mapped[str]  # fake | smtp_imap
    config: Mapped[dict] = mapped_column(default=dict)
    secret_ref: Mapped[str | None]
    enabled: Mapped[bool] = mapped_column(default=False)
    folder: Mapped[str] = mapped_column(default="INBOX")
    daily_cap: Mapped[int] = mapped_column(default=20)
    status: Mapped[str] = mapped_column(default="untested")  # untested | ok | auth_failed | error
    last_error: Mapped[str | None]
    last_sync_at: Mapped[datetime | None]


class Draft(OrgScoped, Times, Base):
    __tablename__ = "drafts"
    company_id: Mapped[uuid.UUID] = fk("companies.id")
    channel_id: Mapped[uuid.UUID | None] = fk("contact_channels.id", null=True)
    identity_id: Mapped[uuid.UUID | None] = fk("sending_identities.id", null=True)
    project_id: Mapped[uuid.UUID | None] = fk("projects.id", null=True)
    opportunity_id: Mapped[uuid.UUID | None] = fk("opportunities.id", null=True)
    rfq_id: Mapped[uuid.UUID | None] = fk("rfqs.id", null=True)
    reply_to_message_id: Mapped[uuid.UUID | None]
    purpose: Mapped[str]
    language: Mapped[str] = mapped_column(default="en")
    state: Mapped[str] = mapped_column(default="drafted")  # drafted | in_review | approved | rejected | sent
    current_revision: Mapped[int] = mapped_column(default=1)
    created_by: Mapped[uuid.UUID | None] = fk("users.id", null=True)


class DraftRevision(Id, Base):
    __tablename__ = "draft_revisions"
    __table_args__ = (UniqueConstraint("draft_id", "number"),)
    draft_id: Mapped[uuid.UUID] = fk("drafts.id")
    number: Mapped[int]
    subject: Mapped[str]
    body: Mapped[str]
    original_body: Mapped[str | None]  # source-language text when this revision is a translation
    evidence_ids: Mapped[list] = mapped_column(default=list)
    claim_ids: Mapped[list] = mapped_column(default=list)
    flags: Mapped[list] = mapped_column(default=list)
    generator: Mapped[dict] = mapped_column(default=dict)
    change_note: Mapped[str | None]
    actor_id: Mapped[uuid.UUID | None] = fk("users.id", null=True)


class DraftApproval(OrgScoped, Id, Base):
    __tablename__ = "draft_approvals"
    draft_id: Mapped[uuid.UUID] = fk("drafts.id")
    revision: Mapped[int]
    payload_hash: Mapped[str]
    payload: Mapped[dict]
    approved_by: Mapped[uuid.UUID | None] = fk("users.id", null=True)
    invalidated_at: Mapped[datetime | None]
    invalidated_reason: Mapped[str | None]


class Campaign(OrgScoped, Times, Base):
    __tablename__ = "campaigns"
    name: Mapped[str]
    purpose: Mapped[str]
    project_id: Mapped[uuid.UUID | None] = fk("projects.id", null=True)
    identity_id: Mapped[uuid.UUID] = fk("sending_identities.id")
    policy_id: Mapped[uuid.UUID] = fk("contact_policies.id")
    state: Mapped[str] = mapped_column(default="draft")
    timezone: Mapped[str] = mapped_column(default="Europe/Budapest")
    window_start: Mapped[str] = mapped_column(default="09:00")
    window_end: Mapped[str] = mapped_column(default="17:00")
    weekdays: Mapped[list] = mapped_column(default=lambda: [0, 1, 2, 3, 4])
    start_at: Mapped[datetime | None]
    end_at: Mapped[datetime | None]
    daily_cap: Mapped[int] = mapped_column(default=10)
    interval_seconds: Mapped[int] = mapped_column(default=60)
    authorization_snapshot: Mapped[dict] = mapped_column(default=dict)
    authorized_by: Mapped[uuid.UUID | None] = fk("users.id", null=True)
    authorized_at: Mapped[datetime | None]
    created_by: Mapped[uuid.UUID | None] = fk("users.id", null=True)


class CampaignItem(OrgScoped, Times, Base):
    """Recipient plan and transactional outbox entry in one row."""

    __tablename__ = "campaign_items"
    __table_args__ = (UniqueConstraint("campaign_id", "draft_id"),
                      Index("ix_items_queue", "state", "scheduled_at"),
                      Index("ix_items_address", "organization_id", "address_hash", "state"))
    campaign_id: Mapped[uuid.UUID] = fk("campaigns.id")
    draft_id: Mapped[uuid.UUID] = fk("drafts.id")
    company_id: Mapped[uuid.UUID] = fk("companies.id")
    channel_id: Mapped[uuid.UUID] = fk("contact_channels.id")
    address_hash: Mapped[str]
    revision: Mapped[int]
    payload_hash: Mapped[str]
    sequence: Mapped[int] = mapped_column(default=1)
    parent_item_id: Mapped[uuid.UUID | None] = fk("campaign_items.id", null=True)
    # planned|authorized|queued|dispatching|accepted|uncertain|blocked|cancelled|failed|bounced|replied|suppressed
    state: Mapped[str] = mapped_column(default="planned")
    block_code: Mapped[str | None]
    block_reason: Mapped[str | None]
    scheduled_at: Mapped[datetime | None]
    accepted_at: Mapped[datetime | None]
    message_id: Mapped[str] = mapped_column(unique=True)
    idempotency_key: Mapped[str] = mapped_column(unique=True)
    dispatch_job_id: Mapped[uuid.UUID | None]  # the job that currently owns the attempt


class SendAttempt(Id, Base):
    __tablename__ = "send_attempts"
    __table_args__ = (UniqueConstraint("item_id", "number"),)
    item_id: Mapped[uuid.UUID] = fk("campaign_items.id")
    number: Mapped[int]
    state: Mapped[str]  # reserved | accepted | rejected | uncertain | aborted
    transport: Mapped[str]
    error_code: Mapped[str | None]
    detail: Mapped[str | None]
    finished_at: Mapped[datetime | None]


class MessageEvent(OrgScoped, Id, Base):
    __tablename__ = "message_events"
    __table_args__ = (Index("ix_message_events_type", "organization_id", "type", "created_at"),)
    item_id: Mapped[uuid.UUID] = fk("campaign_items.id")
    type: Mapped[str]
    detail: Mapped[dict] = mapped_column(default=dict)
    dedupe_key: Mapped[str | None] = mapped_column(unique=True)


class Thread(OrgScoped, Times, Base):
    __tablename__ = "threads"
    subject: Mapped[str]
    company_id: Mapped[uuid.UUID | None] = fk("companies.id", null=True)
    opportunity_id: Mapped[uuid.UUID | None] = fk("opportunities.id", null=True)
    item_id: Mapped[uuid.UUID | None] = fk("campaign_items.id", null=True)
    assignee_id: Mapped[uuid.UUID | None] = fk("users.id", null=True)
    state: Mapped[str] = mapped_column(default="open")  # open | review | handled | unrelated
    unread: Mapped[bool] = mapped_column(default=True)
    classification: Mapped[str] = mapped_column(default="unknown")
    summary: Mapped[str | None]
    last_message_at: Mapped[datetime]


class InboundMessage(OrgScoped, Id, Base):
    __tablename__ = "inbound_messages"
    __table_args__ = (UniqueConstraint("mailbox_id", "folder", "uid_validity", "uid"),
                      Index("uq_inbound_message_id", "mailbox_id", "message_id", unique=True,
                            postgresql_where="message_id IS NOT NULL"))
    mailbox_id: Mapped[uuid.UUID] = fk("mailboxes.id")
    folder: Mapped[str]
    uid_validity: Mapped[int] = mapped_column(BigInteger)
    uid: Mapped[int] = mapped_column(BigInteger)
    message_id: Mapped[str | None]
    in_reply_to: Mapped[str | None]
    from_address: Mapped[str | None]
    from_hash: Mapped[str | None] = mapped_column(index=True)
    subject: Mapped[str | None]
    body_text: Mapped[str | None]  # NULL for unrelated mail: only minimal metadata is kept
    received_at: Mapped[datetime]
    thread_id: Mapped[uuid.UUID | None] = fk("threads.id", null=True, ondelete="CASCADE")
    match_state: Mapped[str]  # matched | candidate | unmatched
    match_method: Mapped[str | None]
    classification: Mapped[str] = mapped_column(default="unknown")
    confidence: Mapped[Decimal] = mapped_column(Numeric(4, 3), default=Decimal(0))
    classified_by: Mapped[str | None]
    evidence: Mapped[str | None]
    overridden_by: Mapped[uuid.UUID | None] = fk("users.id", null=True)
    synthetic: Mapped[bool] = mapped_column(default=False)


class SyncCursor(Base):
    __tablename__ = "sync_cursors"
    mailbox_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("mailboxes.id", ondelete="CASCADE"), primary_key=True)
    folder: Mapped[str] = mapped_column(primary_key=True)
    uid_validity: Mapped[int] = mapped_column(BigInteger)
    last_uid: Mapped[int] = mapped_column(BigInteger, default=0)


class FakeSentMessage(Id, Base):
    """The demo transport's 'sent folder'. No row here ever leaves the machine."""

    __tablename__ = "fake_sent_messages"
    mailbox_id: Mapped[uuid.UUID] = fk("mailboxes.id")
    message_id: Mapped[str] = mapped_column(index=True)
    from_address: Mapped[str]
    to_address: Mapped[str]
    subject: Mapped[str]
    raw: Mapped[str]


class FakeInboundMessage(Base):
    __tablename__ = "fake_inbound_messages"
    uid: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    mailbox_id: Mapped[uuid.UUID] = fk("mailboxes.id")
    raw: Mapped[str]
