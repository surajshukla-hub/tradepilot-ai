"""Administration: python -m app.cli init | create-owner | seed-demo | load-test-data | set-password | openapi"""
from __future__ import annotations

import argparse
import getpass
import json
import sys
from pathlib import Path

from alembic.config import Config
from sqlalchemy import select

from alembic import command

from .core.config import get_settings
from .core.logging import setup_logging
from .core.security import hash_password
from .db.base import SessionLocal
from .db.guard import check_database


def migrate() -> None:
    command.upgrade(Config(str(Path(__file__).parents[1] / "alembic.ini")), "head")


def create_owner(email: str, password: str, organization: str = "My organization") -> bool:
    """Creates the first owner. Does nothing when a user already exists."""
    from .models import Mailbox, Membership, Organization, ScoringPolicy, User, Workspace
    from .services.scoring import DEFAULT_WEIGHTS
    from .services.textutil import valid_email

    with SessionLocal() as db:
        if db.scalar(select(User.id).limit(1)):
            return False
        if not valid_email(email):
            raise SystemExit("Enter a valid email address")
        w = Workspace(name="Workspace")
        db.add(w)
        db.flush()
        u = User(workspace_id=w.id, email=email.lower(), display_name="Owner", password_hash=hash_password(password), is_workspace_admin=True)
        o = Organization(workspace_id=w.id, display_name=organization, synthetic=get_settings().is_demo)
        db.add_all([u, o])
        db.flush()
        db.add_all([Membership(user_id=u.id, organization_id=o.id, roles=["owner"]), ScoringPolicy(organization_id=o.id, name="Default", version=1, weights=DEFAULT_WEIGHTS)])
        if get_settings().is_demo:
            db.add(Mailbox(organization_id=o.id, name="Demo mailbox", adapter="fake", enabled=True, status="ok"))
        db.commit()
        return True


def main() -> None:
    p = argparse.ArgumentParser(prog="app.cli")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init", help="migrate and, on first use, create the owner from TP_BOOTSTRAP_OWNER_*")
    for name in ("create-owner", "set-password"):
        c = sub.add_parser(name)
        c.add_argument("--email", required=True)
        c.add_argument("--password-stdin", action="store_true")
    sub.add_parser("seed-demo", help="load the synthetic demo (demo mode only)")
    t = sub.add_parser("load-test-data", help="add many synthetic companies (demo mode only)")
    t.add_argument("--companies", type=int, default=600)
    sub.add_parser("openapi", help="print the API schema")
    a = p.parse_args()
    s = get_settings()
    setup_logging("WARNING")
    if a.cmd == "openapi":
        from .api.main import create_app
        json.dump(create_app().openapi(), sys.stdout, indent=1)
        return
    if a.cmd == "init":
        migrate()
        check_database(initialize=True)
        if s.bootstrap_owner_email and s.bootstrap_owner_password and create_owner(s.bootstrap_owner_email, s.bootstrap_owner_password):
            print(f"Owner created: {s.bootstrap_owner_email}. Remove TP_BOOTSTRAP_OWNER_PASSWORD from the configuration now.")
        print("Database ready")
        return
    check_database()
    if a.cmd == "seed-demo":
        from .fixtures.seed import seed
        seed()
        return
    if a.cmd == "load-test-data":
        from .fixtures.load import load
        print(load(a.companies))
        return
    password = sys.stdin.readline().rstrip("\n") if a.password_stdin else getpass.getpass("Password (12+ characters): ")
    if a.cmd == "create-owner":
        print("Owner created" if create_owner(a.email, password) else "Nothing done: a user already exists. Use set-password.")
    else:
        from sqlalchemy import update

        from .db.base import utcnow
        from .models import User, UserSession
        with SessionLocal() as db:
            u = db.scalar(select(User).where(User.email == a.email.lower()))
            if u is None:
                raise SystemExit("No such user")
            u.password_hash = hash_password(password)
            db.execute(update(UserSession).where(UserSession.user_id == u.id).values(revoked_at=utcnow()))
            db.commit()
        print("Password changed; all sessions of this user were ended")


if __name__ == "__main__":
    main()
