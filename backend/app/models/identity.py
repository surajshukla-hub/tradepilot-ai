from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import Index, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from ..db.base import Base, Id, OrgScoped, Times, fk


class Workspace(Times, Base):
    __tablename__ = "workspaces"
    name: Mapped[str]


class User(Times, Base):
    __tablename__ = "users"
    workspace_id: Mapped[uuid.UUID] = fk("workspaces.id")
    email: Mapped[str] = mapped_column(unique=True)
    display_name: Mapped[str]
    password_hash: Mapped[str]
    status: Mapped[str] = mapped_column(default="active")
    is_workspace_admin: Mapped[bool] = mapped_column(default=False)
    last_login_at: Mapped[datetime | None]


class Membership(Times, Base):
    __tablename__ = "memberships"
    __table_args__ = (UniqueConstraint("user_id", "organization_id"),)
    user_id: Mapped[uuid.UUID] = fk("users.id")
    organization_id: Mapped[uuid.UUID] = fk("organizations.id")
    roles: Mapped[list] = mapped_column(default=list)
    extra_permissions: Mapped[list] = mapped_column(default=list)


class UserSession(Id, Base):
    __tablename__ = "sessions"
    user_id: Mapped[uuid.UUID] = fk("users.id")
    token_hash: Mapped[str] = mapped_column(unique=True)
    csrf_token: Mapped[str]
    expires_at: Mapped[datetime]
    revoked_at: Mapped[datetime | None]


class LoginAttempt(Id, Base):
    __tablename__ = "login_attempts"
    __table_args__ = (Index("ix_login_attempts_key_time", "key", "created_at"),)
    key: Mapped[str]
    success: Mapped[bool]


class Organization(Times, Base):
    __tablename__ = "organizations"
    workspace_id: Mapped[uuid.UUID] = fk("workspaces.id")
    display_name: Mapped[str]
    legal_name: Mapped[str | None]
    country: Mapped[str | None]
    address: Mapped[str | None]
    website: Mapped[str | None]
    registration_id: Mapped[str | None]
    vat_id: Mapped[str | None]
    contact_channels: Mapped[list] = mapped_column(default=list)
    brand_voice: Mapped[str | None]
    default_language: Mapped[str] = mapped_column(default="en")
    timezone: Mapped[str] = mapped_column(default="Europe/Budapest")
    product_scope: Mapped[list] = mapped_column(default=list)
    business_model: Mapped[str | None]
    approved_description: Mapped[str | None]
    privacy_notice: Mapped[str | None]
    signature: Mapped[str | None]
    status: Mapped[str] = mapped_column(default="active")
    # retention days, external AI switch, organization-level daily caps, AI price table
    settings: Mapped[dict] = mapped_column(default=dict)
    synthetic: Mapped[bool] = mapped_column(default=False)
    version: Mapped[int] = mapped_column(default=1)


class SendingIdentity(OrgScoped, Times, Base):
    __tablename__ = "sending_identities"
    __table_args__ = (UniqueConstraint("organization_id", "from_address"),)
    display_name: Mapped[str]
    from_address: Mapped[str]
    reply_to: Mapped[str | None]
    signature: Mapped[str]
    status: Mapped[str] = mapped_column(default="pending")  # pending | verified | disabled
    mailbox_id: Mapped[uuid.UUID | None] = fk("mailboxes.id", null=True)
    verified_by: Mapped[uuid.UUID | None] = fk("users.id", null=True)
    verified_at: Mapped[datetime | None]


class ApprovedClaim(OrgScoped, Times, Base):
    """Register of statements about our own organization that outbound text may use."""

    __tablename__ = "approved_claims"
    wording: Mapped[str]
    category: Mapped[str] = mapped_column(default="general")
    evidence_note: Mapped[str | None]
    purposes: Mapped[list] = mapped_column(default=list)
    effective_from: Mapped[date | None]
    expires_on: Mapped[date | None]
    status: Mapped[str] = mapped_column(default="draft")  # draft | approved | revoked
    approved_by: Mapped[uuid.UUID | None] = fk("users.id", null=True)
    approved_at: Mapped[datetime | None]
    revision: Mapped[int] = mapped_column(default=1)


class ProviderConfig(OrgScoped, Times, Base):
    """Search and AI adapters. Only the name of the secret's environment variable is stored."""

    __tablename__ = "provider_configs"
    __table_args__ = (UniqueConstraint("organization_id", "kind"),)
    kind: Mapped[str]  # search | llm
    adapter: Mapped[str]
    enabled: Mapped[bool] = mapped_column(default=False)
    config: Mapped[dict] = mapped_column(default=dict)
    secret_ref: Mapped[str | None]
    status: Mapped[str] = mapped_column(default="untested")
    last_test_at: Mapped[datetime | None]
    last_error: Mapped[str | None]
