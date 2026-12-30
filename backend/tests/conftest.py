"""Every test gets its own PostgreSQL database, copied from a migrated and seeded template.

Set TP_TEST_ADMIN_URL to a role that may create databases. Outgoing sockets to anything but this
machine are refused for the whole session, so a test can never reach a real provider or recipient.
"""
from __future__ import annotations

import os
import socket
import tempfile
import uuid
from pathlib import Path

import psycopg
import pytest

ADMIN = os.environ.get("TP_TEST_ADMIN_URL", "postgresql://tradepilot:tradepilot@localhost:5432/postgres")
BASE, RUN = ADMIN.rsplit("/", 1)[0], uuid.uuid4().hex[:8]
FILES_ROOT = Path(__file__).parents[1]
TEMPLATE, PASSWORD = f"tp_tpl_{RUN}", "demo-password-for-tests"
for k in [k for k in os.environ if k.startswith("TP_") and k != "TP_TEST_ADMIN_URL"]:
    del os.environ[k]
os.environ.update(TP_APP_MODE="demo", TP_SECRET_KEY="test-only-" + "k" * 40, TP_STORAGE_DIR=tempfile.mkdtemp(prefix="tp-test-"), TP_LOG_LEVEL="ERROR", TP_ALLOWED_HOSTS="testserver,localhost,127.0.0.1", TP_DEMO_PASSWORD=PASSWORD,
                  TP_FETCH_HOST_DELAY_SECONDS="0", TP_DATABASE_URL=f"{BASE.replace('postgresql://', 'postgresql+psycopg://')}/{TEMPLATE}")

_real_connect = socket.socket.connect


def _guarded(self, address):
    if self.family in (socket.AF_INET, socket.AF_INET6) and address[0] not in ("127.0.0.1", "::1", "localhost"):
        raise RuntimeError(f"External network access attempted in a test: {address[0]}")
    return _real_connect(self, address)


socket.socket.connect = _guarded  # type: ignore[method-assign]


def admin(sql: str) -> None:
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute(sql)


def bind(name: str) -> None:
    from app.core.config import get_settings
    from app.db import base
    if base._engine is not None:
        base._engine.dispose()
    base._engine = base._factory = None
    os.environ["TP_DATABASE_URL"] = f"{BASE.replace('postgresql://', 'postgresql+psycopg://')}/{name}"
    get_settings.cache_clear()


@pytest.fixture(scope="session", autouse=True)
def template():
    admin(f'CREATE DATABASE "{TEMPLATE}"')
    bind(TEMPLATE)
    from app.cli import migrate
    from app.db.guard import check_database
    from app.fixtures.seed import seed
    migrate()
    check_database(initialize=True)
    ids = seed(PASSWORD, quiet=True)
    bind(TEMPLATE)
    yield ids
    bind(TEMPLATE)
    admin(f'DROP DATABASE IF EXISTS "{TEMPLATE}" WITH (FORCE)')


@pytest.fixture
def database(template):
    name = f"tp_t_{uuid.uuid4().hex[:12]}"
    admin(f'CREATE DATABASE "{name}" TEMPLATE "{TEMPLATE}"')
    bind(name)
    from app.services import ai, integrations, mailboxes
    yield template
    ai.set_provider_override(None)
    integrations.override()
    mailboxes.override(None)
    bind(TEMPLATE)
    admin(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


class Api:
    """A signed-in client. Calls assert the expected status and return the decoded body."""

    def __init__(self, email: str | None, org_id=None):
        from fastapi.testclient import TestClient

        from app.api.main import create_app
        self.http = TestClient(create_app(), raise_server_exceptions=False)
        self.http.__enter__()
        self.headers: dict[str, str] = {}
        if email:
            r = self.http.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
            assert r.status_code == 200, r.text
            self.me = r.json()
            self.headers = {"X-CSRF-Token": self.me["csrf_token"], "X-Organization-ID": str(org_id or self.me["organizations"][0]["id"])}

    def __call__(self, method: str, path: str, json=None, status: int | tuple = (200, 201, 202, 204), **kw):
        r = self.http.request(method, "/api/v1" + path, json=json, headers={**self.headers, **kw.pop("headers", {})}, **kw)
        expected = status if isinstance(status, tuple) else (status,)
        assert r.status_code in expected, f"{method} {path}: {r.status_code} {r.text[:1200]}"
        return r.json() if r.content and "json" in r.headers.get("content-type", "") else r


@pytest.fixture
def owner(database):
    return Api("owner@demo.example.invalid", database["organization_id"])


@pytest.fixture
def login(database):
    return lambda who, org=None: Api(f"{who}@demo.example.invalid", org or database["organization_id"])


@pytest.fixture
def db(database):
    from app.db.base import SessionLocal
    with SessionLocal() as s:
        yield s


@pytest.fixture
def work():
    from app.workers.main import drain
    return drain
