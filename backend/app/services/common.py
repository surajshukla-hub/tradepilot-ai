"""Helpers shared by all services: scoped lookup, audit, transitions, serialization."""
from __future__ import annotations

import uuid
from collections.abc import Collection
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

from ..core.errors import Conflict, InvalidTransition, NotFound
from ..core.logging import correlation_id
from ..models import AuditEvent, Notification, SystemState, Task


def as_uuid(value) -> uuid.UUID:
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except ValueError as exc:
        raise NotFound("Record not found") from exc


def get_scoped(db: Session, model: Any, record_id, org_id, *, lock: bool = False) -> Any:
    """The only way services load a record by ID: a foreign organization's record looks like a missing one."""
    stmt = select(model).where(model.id == as_uuid(record_id), model.organization_id == org_id)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    obj = db.scalar(stmt)
    if obj is None:
        raise NotFound(f"{model.__name__} not found")
    return obj


def optional_scoped(db: Session, model: Any, record_id, org_id) -> Any:
    return get_scoped(db, model, record_id, org_id) if record_id else None


def check_version(obj, expected: int | None) -> None:
    if expected is not None and obj.version != expected:
        raise Conflict("This record was changed by someone else. Reload it and try again.", "stale_version")


def transition(obj, to: str, matrix: dict[str, set[str]], attr: str = "state") -> str:
    current = getattr(obj, attr)
    if to not in matrix.get(current, set()):
        raise InvalidTransition(f"Cannot move from '{current}' to '{to}'",
                                details={"from": current, "allowed": sorted(matrix.get(current, set()))})
    setattr(obj, attr, to)
    return current


def audit(db: Session, org_id, actor_id, action: str, subject=None, *, detail: dict | None = None,
          reason: str | None = None) -> None:
    db.add(AuditEvent(
        organization_id=org_id, actor_id=actor_id, actor_type="user" if actor_id else "system", action=action,
        subject_type=type(subject).__name__ if subject is not None else None,
        subject_id=getattr(subject, "id", None), detail=jsonable(detail or {}), reason=reason,
        correlation_id=correlation_id.get(),
    ))


def notify(db: Session, org_id, title: str, body: str | None = None, link: str | None = None) -> None:
    db.add(Notification(organization_id=org_id, title=title, body=body, link=link))


def ensure_task(db: Session, org_id, *, title: str, kind: str, dedupe_key: str, subject=None, assignee_id=None,
                detail: str | None = None, due_at: datetime | None = None) -> Task:
    """Create a task unless the same one is already open, so automation cannot flood the list."""
    existing = db.scalar(select(Task).where(Task.organization_id == org_id, Task.dedupe_key == dedupe_key,
                                            Task.status == "open"))
    if existing:
        return existing
    task = Task(organization_id=org_id, title=title, kind=kind, dedupe_key=dedupe_key, detail=detail, due_at=due_at,
                assignee_id=assignee_id, subject_type=type(subject).__name__ if subject is not None else None,
                subject_id=getattr(subject, "id", None))
    db.add(task)
    db.flush()
    return task


def get_state(db: Session, key: str, default: dict | None = None) -> dict:
    row = db.get(SystemState, key, populate_existing=True)
    return row.value if row else (default or {})


def set_state(db: Session, key: str, value: dict) -> None:
    db.merge(SystemState(key=key, value=value))
    db.flush()


def jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [jsonable(v) for v in value]
    if isinstance(value, Decimal):
        return dec_str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    return value


def dec_str(value: Decimal | None) -> str | None:
    """Exact decimal text without exponent or padding zeros: 12.50000000 -> 12.5."""
    if value is None:
        return None
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


HIDDEN = {"password_hash", "token_hash", "csrf_token", "storage_key", "address_hash", "key_hash", "subject_hash",
          "from_hash", "tsv", "organization_id", "idempotency_key", "lease_owner"}


def to_dict(obj, *, exclude: Collection[str] = (), **extra) -> dict:
    out = {c.key: jsonable(getattr(obj, c.key)) for c in inspect(type(obj)).column_attrs
           if c.key not in HIDDEN and c.key not in exclude}
    out.update({k: jsonable(v) for k, v in extra.items()})
    return out


def paginate(db: Session, stmt, *, page: int, size: int) -> tuple[list, int]:
    from sqlalchemy import func

    total = db.scalar(select(func.count()).select_from(stmt.order_by(None).subquery())) or 0
    rows = list(db.scalars(stmt.limit(size).offset((page - 1) * size)))
    return rows, total
