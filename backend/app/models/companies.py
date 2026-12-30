from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Index, Numeric, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from ..db.base import Base, Id, OrgScoped, Times, fk


class Company(OrgScoped, Times, Base):
    __tablename__ = "companies"
    __table_args__ = (
        # A domain alone is not unique: groups and subsidiaries can share one.
        Index("uq_company_identity", "organization_id", "domain", "normalized_name", unique=True,
              postgresql_where="status <> 'merged' AND domain IS NOT NULL"),
        Index("ix_company_name_trgm", "normalized_name", postgresql_using="gin",
              postgresql_ops={"normalized_name": "gin_trgm_ops"}),
        Index("ix_company_list", "organization_id", "status", "country", "role"),
    )
    name: Mapped[str]
    normalized_name: Mapped[str]
    domain: Mapped[str | None] = mapped_column(index=True)
    website: Mapped[str | None]
    country: Mapped[str | None]
    city: Mapped[str | None]
    registration_id: Mapped[str | None]
    role: Mapped[str] = mapped_column(default="unknown")  # buyer | supplier | both | unknown
    business_type: Mapped[str | None]
    description: Mapped[str | None]
    product_tags: Mapped[list] = mapped_column(default=list)
    tags: Mapped[list] = mapped_column(default=list)
    status: Mapped[str] = mapped_column(default="active")  # active | merged | archived
    merged_into_id: Mapped[uuid.UUID | None] = fk("companies.id", null=True)
    owner_id: Mapped[uuid.UUID | None] = fk("users.id", null=True)
    origin: Mapped[str] = mapped_column(default="manual")  # research | import | manual
    synthetic: Mapped[bool] = mapped_column(default=False)
    version: Mapped[int] = mapped_column(default=1)


class CompanyAlias(OrgScoped, Id, Base):
    __tablename__ = "company_aliases"
    __table_args__ = (UniqueConstraint("company_id", "normalized_name"),)
    company_id: Mapped[uuid.UUID] = fk("companies.id")
    name: Mapped[str]
    normalized_name: Mapped[str]


class CompanyRelationship(OrgScoped, Times, Base):
    __tablename__ = "company_relationships"
    from_company_id: Mapped[uuid.UUID] = fk("companies.id")
    to_company_id: Mapped[uuid.UUID] = fk("companies.id")
    kind: Mapped[str]
    basis: Mapped[str]
    confirmed_by: Mapped[uuid.UUID | None] = fk("users.id", null=True)


class DuplicateSuggestion(OrgScoped, Times, Base):
    __tablename__ = "duplicate_suggestions"
    __table_args__ = (UniqueConstraint("company_a_id", "company_b_id"),)
    company_a_id: Mapped[uuid.UUID] = fk("companies.id")
    company_b_id: Mapped[uuid.UUID] = fk("companies.id")
    reason: Mapped[str]
    similarity: Mapped[Decimal] = mapped_column(Numeric(4, 3))
    state: Mapped[str] = mapped_column(default="open")  # open | merged | distinct


class CompanyMergeEvent(OrgScoped, Times, Base):
    __tablename__ = "company_merge_events"
    survivor_id: Mapped[uuid.UUID] = fk("companies.id")
    absorbed_id: Mapped[uuid.UUID] = fk("companies.id")
    moved: Mapped[dict]  # table -> ids that were re-pointed, so the merge can be undone
    before: Mapped[dict]
    reason: Mapped[str | None]
    actor_id: Mapped[uuid.UUID | None] = fk("users.id", null=True)
    undone_at: Mapped[datetime | None]


class ContactChannel(OrgScoped, Times, Base):
    __tablename__ = "contact_channels"
    __table_args__ = (UniqueConstraint("company_id", "kind", "address_hash"),)
    company_id: Mapped[uuid.UUID] = fk("companies.id")
    kind: Mapped[str]  # email | phone | form
    address: Mapped[str]
    address_hash: Mapped[str] = mapped_column(index=True)
    label: Mapped[str | None]
    holder_type: Mapped[str] = mapped_column(default="uncertain")  # organizational | individual | uncertain
    published_purpose: Mapped[str] = mapped_column(default="unknown")
    publication_context: Mapped[str | None]
    source_id: Mapped[uuid.UUID | None] = fk("sources.id", null=True)
    collected_at: Mapped[datetime]
    syntax_valid: Mapped[bool] = mapped_column(default=False)
    verification: Mapped[str] = mapped_column(default="unknown")  # published-by-company | operator-verified | unknown | invalid
    status: Mapped[str] = mapped_column(default="active")  # active | invalid | erased


class ProductCategory(OrgScoped, Times, Base):
    __tablename__ = "product_categories"
    __table_args__ = (UniqueConstraint("organization_id", "slug"),)
    name: Mapped[str]
    slug: Mapped[str]
    keywords: Mapped[list] = mapped_column(default=list)
    attribute_names: Mapped[list] = mapped_column(default=list)


class Product(OrgScoped, Times, Base):
    __tablename__ = "products"
    name: Mapped[str]
    category_id: Mapped[uuid.UUID | None] = fk("product_categories.id", null=True)
    description: Mapped[str | None]
    attributes: Mapped[dict] = mapped_column(default=dict)  # name -> {"value","unit"}
    unit: Mapped[str | None]
    origin_country: Mapped[str | None]
    hs_code: Mapped[str | None]
    hs_state: Mapped[str] = mapped_column(default="unverified")
    approval: Mapped[str] = mapped_column(default="draft")  # draft | approved | rejected
    approved_by: Mapped[uuid.UUID | None] = fk("users.id", null=True)
    approved_at: Mapped[datetime | None]
    supplier_id: Mapped[uuid.UUID | None] = fk("companies.id", null=True)
    document_id: Mapped[uuid.UUID | None] = fk("documents.id", null=True)
    source_location: Mapped[str | None]
    synthetic: Mapped[bool] = mapped_column(default=False)
    version: Mapped[int] = mapped_column(default=1)


class ProductVariant(OrgScoped, Times, Base):
    __tablename__ = "product_variants"
    product_id: Mapped[uuid.UUID] = fk("products.id")
    name: Mapped[str]
    sku: Mapped[str | None]
    attributes: Mapped[dict] = mapped_column(default=dict)


class CompanyOffer(OrgScoped, Times, Base):
    """A supplier's indicative terms for a product. Unknown terms are NULL, never zero."""

    __tablename__ = "company_offers"
    company_id: Mapped[uuid.UUID] = fk("companies.id")
    product_id: Mapped[uuid.UUID] = fk("products.id")
    status: Mapped[str] = mapped_column(default="unconfirmed")  # unconfirmed | confirmed | withdrawn
    unit_price: Mapped[Decimal | None]
    currency: Mapped[str | None]
    unit: Mapped[str | None]
    moq: Mapped[Decimal | None]
    capacity: Mapped[str | None]
    lead_time_days: Mapped[int | None]
    incoterm: Mapped[str | None]
    incoterm_place: Mapped[str | None]
    certifications: Mapped[list] = mapped_column(default=list)
    valid_until: Mapped[date | None]
    disclosure_authorized: Mapped[bool] = mapped_column(default=False)
    source_id: Mapped[uuid.UUID | None] = fk("sources.id", null=True)
    notes: Mapped[str | None]


class Document(OrgScoped, Times, Base):
    __tablename__ = "documents"
    filename: Mapped[str]
    kind: Mapped[str]  # catalogue | company_list | quote | other
    mime: Mapped[str]
    size: Mapped[int]
    sha256: Mapped[str]
    storage_key: Mapped[str | None]
    parse_state: Mapped[str] = mapped_column(default="pending")  # pending|parsed|ocr_required|unsupported|failed|erased
    diagnostic: Mapped[str | None]
    company_id: Mapped[uuid.UUID | None] = fk("companies.id", null=True)
    rfq_id: Mapped[uuid.UUID | None] = fk("rfqs.id", null=True)
    use_authorized: Mapped[bool] = mapped_column(default=False)
    uploaded_by: Mapped[uuid.UUID | None] = fk("users.id", null=True)
    synthetic: Mapped[bool] = mapped_column(default=False)


class DocumentChunk(OrgScoped, Id, Base):
    __tablename__ = "document_chunks"
    document_id: Mapped[uuid.UUID] = fk("documents.id")
    ordinal: Mapped[int]
    location: Mapped[str]
    text: Mapped[str]


class ExtractionRow(OrgScoped, Times, Base):
    """A proposed product taken from a document; nothing is approved until a person says so."""

    __tablename__ = "extraction_rows"
    document_id: Mapped[uuid.UUID] = fk("documents.id")
    location: Mapped[str]
    raw: Mapped[dict]
    proposed: Mapped[dict]
    issues: Mapped[list] = mapped_column(default=list)
    state: Mapped[str] = mapped_column(default="pending")  # pending | approved | rejected
    product_id: Mapped[uuid.UUID | None] = fk("products.id", null=True)
    reviewed_by: Mapped[uuid.UUID | None] = fk("users.id", null=True)


class ImportBatch(OrgScoped, Times, Base):
    __tablename__ = "imports"
    document_id: Mapped[uuid.UUID] = fk("documents.id")
    target: Mapped[str] = mapped_column(default="companies")
    project_id: Mapped[uuid.UUID | None] = fk("projects.id", null=True)
    columns: Mapped[list] = mapped_column(default=list)
    mapping: Mapped[dict] = mapped_column(default=dict)
    state: Mapped[str] = mapped_column(default="uploaded")  # uploaded | validated | committed
    summary: Mapped[dict] = mapped_column(default=dict)
    created_by: Mapped[uuid.UUID | None] = fk("users.id", null=True)


class ImportRow(Id, Base):
    __tablename__ = "import_rows"
    import_id: Mapped[uuid.UUID] = fk("imports.id")
    row_number: Mapped[int]
    raw: Mapped[dict]
    normalized: Mapped[dict] = mapped_column(default=dict)
    issues: Mapped[list] = mapped_column(default=list)
    action: Mapped[str] = mapped_column(default="pending")  # create | duplicate | reject
    company_id: Mapped[uuid.UUID | None] = fk("companies.id", null=True)
