"""Keeps demo and real data apart, and reports readiness."""
from __future__ import annotations

from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import select, text

from ..core.config import get_settings
from ..core.security import keyed_hash
from ..models import SystemState
from .base import SessionLocal


def data_class() -> str:
    return "demo" if get_settings().is_demo else "production"


def head_revision() -> str:
    return ScriptDirectory.from_config(Config(str(Path(__file__).parents[2] / "alembic.ini"))).get_current_head()


def check_database(initialize: bool = False) -> None:
    """A database is marked demo or production once. Starting it in the other mode is refused, so demo policies,
    approvals and recipients can never become real ones by changing a setting."""
    fingerprint = keyed_hash("fingerprint", "key-check")
    with SessionLocal() as db:
        key = db.get(SystemState, "key_check")
        if key is None and initialize:
            db.add(SystemState(key="key_check", value={"fingerprint": fingerprint}))
            db.commit()
        elif key is not None and key.value["fingerprint"] != fingerprint:
            raise RuntimeError("TP_SECRET_KEY differs from the key this database was created with. The do-not-contact list is stored under that key and "
                               "would stop matching. Restore the original key.")
        row = db.get(SystemState, "data_class")
        if row is None:
            if not initialize:
                raise RuntimeError("The database is not initialized. Run: python -m app.cli init")
            db.add(SystemState(key="data_class", value={"class": data_class()}))
            db.commit()
        elif row.value["class"] != data_class():
            raise RuntimeError(f"This database holds {row.value['class']} data and cannot be used with TP_APP_MODE={get_settings().app_mode}. Use a separate database.")


def readiness() -> dict:
    from ..services.jobs import worker_age_seconds

    try:
        with SessionLocal() as db:
            current = db.scalar(text("select version_num from alembic_version"))
            db.scalar(select(SystemState.key).limit(1))
            age = worker_age_seconds(db)
    except Exception:
        return {"status": "unavailable", "database": "error"}
    migrated = current == head_revision()
    worker = "ok" if age is not None and age < 60 else "not running"
    return {"status": "ok" if migrated else "unavailable", "database": "ok", "migrations": "ok" if migrated else "pending", "worker": worker}
