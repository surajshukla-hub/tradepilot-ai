from __future__ import annotations

import uuid
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from fastapi import Depends, Header, Query, Request
from pydantic import BaseModel, ConfigDict, create_model
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.errors import Forbidden, NotFound, Unauthorized
from ..core.permissions import permissions_for
from ..core.security import token_hash
from ..db.base import SessionLocal, utcnow
from ..models import Membership, Organization, User, UserSession
from ..services.common import HIDDEN, paginate, to_dict

COOKIE = "tp_session"
SAFE = {"GET", "HEAD", "OPTIONS"}


def get_db():
    with SessionLocal() as db:
        yield db


@dataclass
class Identity:
    db: Session
    user: User
    session: UserSession


def current_user(request: Request, db: Session = Depends(get_db), x_csrf_token: str | None = Header(None)) -> Identity:
    import hmac

    token = request.cookies.get(COOKIE)
    if not token:
        raise Unauthorized("Sign in to continue")
    row = db.execute(select(UserSession, User).join(User, User.id == UserSession.user_id).where(UserSession.token_hash == token_hash(token), UserSession.revoked_at.is_(None), UserSession.expires_at > utcnow())).first()
    if row is None or row[1].status != "active":
        raise Unauthorized("Your session has ended. Sign in again.")
    session, user = row
    if request.method not in SAFE and not (x_csrf_token and hmac.compare_digest(x_csrf_token, session.csrf_token)):
        raise Forbidden("The security token is missing or wrong. Reload the page.", "csrf")
    return Identity(db, user, session)


@dataclass
class Ctx:
    """What a scoped handler may use. `org` was checked against the caller's membership."""

    db: Session
    user: User
    org: Organization
    permissions: set[str]

    @property
    def org_id(self) -> uuid.UUID:
        return self.org.id

    def done(self, obj: Any = None, **extra) -> Any:
        """Commit first, answer second: a client never sees success for a change that was not stored."""
        self.db.commit()
        return obj if obj is None or isinstance(obj, (dict, list)) else to_dict(obj, **extra)

    def page(self, stmt, page: int, size: int, render=to_dict) -> dict:
        rows, total = paginate(self.db, stmt, page=page, size=size)
        return {"items": [render(r) for r in rows], "total": total, "page": page, "size": size}


def scoped(permission: str):
    def dependency(ident: Identity = Depends(current_user), x_organization_id: str | None = Header(None), org_id: str | None = Query(None, include_in_schema=False)) -> Ctx:
        raw = x_organization_id or org_id  # the query form is only for file links
        try:
            oid = uuid.UUID(raw or "")
        except ValueError as exc:
            raise Forbidden("Choose an organization", "organization_required") from exc
        row = ident.db.execute(select(Membership, Organization).join(Organization, Organization.id == Membership.organization_id)
                               .where(Membership.user_id == ident.user.id, Membership.organization_id == oid, Organization.workspace_id == ident.user.workspace_id)).first()
        if row is None:
            raise NotFound("Organization not found")  # does not reveal whether it exists
        member, org = row
        perms = permissions_for(member.roles, member.extra_permissions)
        if permission not in perms:
            raise Forbidden("Your role does not allow this action")
        return Ctx(ident.db, ident.user, org, perms)

    return dependency


class PageArgs:
    def __init__(self, page: int = Query(1, ge=1, le=100_000), size: int = Query(25, ge=1, le=200)):
        self.page, self.size = page, size


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, str_max_length=20_000)


@lru_cache
def Out(model: type) -> type[BaseModel]:
    """Response schema generated from the table, minus internal columns. Composed fields are allowed as extras."""
    from sqlalchemy import inspect

    kinds = {"dict": dict, "list": list, "bool": bool, "int": int}
    fields: dict[str, Any] = {}
    for c in inspect(model).columns:  # type: ignore[var-annotated]
        if c.key in HIDDEN:
            continue
        try:
            py = c.type.python_type.__name__
        except NotImplementedError:
            py = "str"
        kind = Any if c.type.__class__.__name__ == "JSONB" else kinds.get(py, str)
        fields[c.key] = (kind | None if kind is not Any else Any, None)
    return create_model(f"{model.__name__}Out", __config__=ConfigDict(extra="allow"), **fields)


@lru_cache
def ListOut(model: type) -> Any:
    return list[Out(model)]  # type: ignore[misc]


@lru_cache
def PageOut(model: type) -> type[BaseModel]:
    return create_model(f"{model.__name__}Page", items=(ListOut(model), ...), total=(int, ...), page=(int, ...), size=(int, ...))


def order(model, sort: str | None, allowed: dict[str, Any], default):
    """Stable sorting on a fixed set of columns: sort=name or sort=-name."""
    if not sort:
        return [default, model.id]
    column = allowed.get(sort.lstrip("-"))
    if column is None:
        from ..core.errors import ValidationFailed
        raise ValidationFailed(f"Sorting is possible by: {', '.join(allowed)}")
    return [column.desc().nulls_last() if sort.startswith("-") else column.asc().nulls_last(), model.id]
