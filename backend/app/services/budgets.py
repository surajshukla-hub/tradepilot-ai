"""Budget counters. Amounts are reserved under a row lock BEFORE a provider is called, so parallel
workers cannot overrun a cap, and reconciled with actual usage afterwards."""
from __future__ import annotations

import uuid
from contextlib import contextmanager
from datetime import UTC, datetime

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from ..core.errors import BudgetExceeded
from ..db.base import SessionLocal
from ..models import Budget, BudgetReservation, Organization

DEFAULT_DAILY = {"queries": 100, "pages": 400, "ai_requests": 500, "ai_tokens": 1_000_000, "outbound": 20}


def day_scope() -> str:
    return "day:" + datetime.now(UTC).date().isoformat()


def run_scope(run_id) -> str:
    return f"run:{run_id}"


def ensure_budget(db: Session, org_id, scope: str, metric: str, limit: int) -> None:
    db.execute(insert(Budget).values(id=uuid.uuid4(), organization_id=org_id, scope=scope, metric=metric,
                                     limit=limit, used=0, reserved=0)
               .on_conflict_do_nothing(index_elements=["organization_id", "scope", "metric"]))


def daily_limit(db: Session, org_id, metric: str) -> int:
    org = db.get(Organization, org_id)
    caps = (org.settings or {}).get("daily_caps", {}) if org else {}
    return int(caps.get(metric, DEFAULT_DAILY[metric]))


def reserve(db: Session, org_id, amounts: dict[str, int], *, run_id=None) -> uuid.UUID:
    """Reserve every amount in every applicable scope, or nothing. Caller commits."""
    group = uuid.uuid4()
    wanted: list[tuple[str, str, int]] = []
    for metric, amount in sorted(amounts.items()):
        ensure_budget(db, org_id, day_scope(), metric, daily_limit(db, org_id, metric))
        wanted.append((day_scope(), metric, amount))
        if run_id:
            wanted.append((run_scope(run_id), metric, amount))
    for scope, metric, amount in sorted(wanted):  # stable lock order avoids deadlocks
        row = db.scalar(select(Budget).where(Budget.organization_id == org_id, Budget.scope == scope,
                                             Budget.metric == metric).with_for_update()
                        .execution_options(populate_existing=True))
        if row is None:
            continue  # a run without an explicit cap for this metric
        if scope.startswith("day:"):
            row.limit = daily_limit(db, org_id, metric)
        if row.used + row.reserved + amount > row.limit:
            name = "daily" if scope.startswith("day:") else "run"
            raise BudgetExceeded(f"The {name} limit for {metric.replace('_', ' ')} is reached ({row.limit})",
                                 details={"scope": name, "metric": metric, "limit": row.limit, "used": row.used})
        row.reserved += amount
        db.add(BudgetReservation(budget_id=row.id, group_id=group, amount=amount))
    db.flush()
    return group


def settle(db: Session, group: uuid.UUID, actual: dict[str, int] | None) -> None:
    """actual=None settles the reserved amount in full (used when real usage is unknown)."""
    rows = db.execute(select(BudgetReservation, Budget).join(Budget, Budget.id == BudgetReservation.budget_id)
                      .where(BudgetReservation.group_id == group, BudgetReservation.state == "open")
                      .order_by(Budget.scope, Budget.metric).with_for_update()
                      .execution_options(populate_existing=True)).all()
    for reservation, budget in rows:
        used = reservation.amount if actual is None else actual.get(budget.metric, 0)
        budget.reserved = max(0, budget.reserved - reservation.amount)
        budget.used += used
        reservation.state = "settled" if used else "released"
    db.flush()


@contextmanager
def spending(org_id, amounts: dict[str, int], *, run_id=None):
    """Reserve in its own transaction, run the provider call, then reconcile.

    Yields a dict; the caller stores actual usage in it. If the call raises, the requests that were attempted
    count as used (conservative) unless the caller recorded otherwise.
    """
    with SessionLocal() as db:
        group = reserve(db, org_id, amounts, run_id=run_id)
        db.commit()
    actual: dict[str, int] = {}
    try:
        yield actual
    finally:
        with SessionLocal() as db:
            settle(db, group, {**amounts, **actual})
            db.commit()


def release_stale(db: Session, older_than: datetime) -> int:
    """After a crash the outcome of a provider call is unknown: count the reservation as used."""
    groups = db.scalars(select(BudgetReservation.group_id).where(
        BudgetReservation.state == "open", BudgetReservation.created_at < older_than).distinct()).all()
    for group in groups:
        settle(db, group, None)
    return len(groups)


def set_run_limits(db: Session, org_id, run_id, limits: dict[str, int]) -> None:
    for metric, limit in limits.items():
        ensure_budget(db, org_id, run_scope(run_id), metric, limit)
        db.execute(update(Budget).where(Budget.organization_id == org_id, Budget.scope == run_scope(run_id),
                                        Budget.metric == metric).values(limit=limit))
