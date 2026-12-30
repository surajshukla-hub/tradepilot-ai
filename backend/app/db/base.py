from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import Date, DateTime, ForeignKey, Numeric, Text, create_engine, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, declared_attr, mapped_column, sessionmaker

from ..core.config import get_settings


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    type_annotation_map = {
        dict: JSONB,
        list: JSONB,
        str: Text,
        Decimal: Numeric(24, 8),
        datetime: DateTime(timezone=True),
        date: Date,
    }


class Id:
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), default=utcnow)


class Times(Id):
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), default=utcnow, onupdate=utcnow)


class OrgScoped:
    """Every business record belongs to exactly one organization; the API never looks one up without it."""

    @declared_attr
    def organization_id(cls) -> Mapped[uuid.UUID]:
        return mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), index=True)


def fk(target: str, *, null: bool = False, ondelete: str | None = None, index: bool = True):
    return mapped_column(
        ForeignKey(target, ondelete=ondelete or ("SET NULL" if null else "CASCADE")), nullable=null, index=index
    )


_engine = None
_factory = None


def engine():
    global _engine
    if _engine is None:
        _engine = create_engine(get_settings().database_url, pool_pre_ping=True, pool_size=5, max_overflow=10)
    return _engine


def SessionLocal():
    global _factory
    if _factory is None:
        _factory = sessionmaker(engine(), expire_on_commit=False)
    return _factory()
