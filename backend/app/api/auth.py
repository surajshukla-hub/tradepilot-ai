from __future__ import annotations

import uuid
from datetime import timedelta

from fastapi import APIRouter, Depends, Request, Response
from pydantic import Field
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from ..core import permissions as P
from ..core.config import get_settings
from ..core.errors import Conflict, NotFound, RateLimited, Unauthorized, ValidationFailed
from ..core.security import hash_password, new_token, token_hash, verify_password
from ..db.base import utcnow
from ..models import LoginAttempt, Membership, Organization, User, UserSession
from ..services import policy
from ..services.common import audit
from ..services.textutil import valid_email
from .deps import COOKIE, Body, Ctx, Identity, current_user, get_db, scoped

router = APIRouter(tags=["auth"])
WINDOW, MAX_FAILURES = timedelta(minutes=15), 8


class Login(Body):
    email: str = Field(max_length=320)
    password: str = Field(max_length=256)


@router.post("/auth/login")
def login(body: Login, request: Request, response: Response, db: Session = Depends(get_db)):
    email, ip = body.email.lower(), request.client.host if request.client else "unknown"
    keys = [f"user:{email}", f"ip:{ip}"]
    for key, limit in zip(keys, (MAX_FAILURES, MAX_FAILURES * 4), strict=True):
        n = db.scalar(select(func.count()).select_from(LoginAttempt).where(LoginAttempt.key == key, LoginAttempt.success.is_(False), LoginAttempt.created_at > utcnow() - WINDOW))
        if n >= limit:
            raise RateLimited("Too many failed attempts. Wait 15 minutes and try again.")
    user = db.scalar(select(User).where(User.email == email))
    ok = verify_password(body.password, user.password_hash if user else None) and user is not None and user.status == "active"
    db.add_all([LoginAttempt(key=k, success=ok) for k in keys])
    if not ok:
        audit(db, None, None, "auth.login_failed")
        db.commit()
        raise Unauthorized("The email address or password is not correct")
    s, token = get_settings(), new_token()
    session = UserSession(user_id=user.id, token_hash=token_hash(token), csrf_token=new_token(), expires_at=utcnow() + timedelta(hours=s.session_hours))
    user.last_login_at = utcnow()
    db.add(session)
    audit(db, None, user.id, "auth.login")
    db.commit()
    response.set_cookie(COOKIE, token, httponly=True, secure=s.cookie_secure, samesite="strict", max_age=s.session_hours * 3600, path="/")
    return _me(db, user, session)


def _me(db: Session, user: User, session: UserSession) -> dict:
    rows = db.execute(select(Membership, Organization).join(Organization, Organization.id == Membership.organization_id).where(Membership.user_id == user.id).order_by(Organization.created_at)).all()
    return {"user": {"id": str(user.id), "email": user.email, "display_name": user.display_name, "is_workspace_admin": user.is_workspace_admin}, "csrf_token": session.csrf_token,
            "organizations": [{"id": str(o.id), "display_name": o.display_name, "status": o.status, "synthetic": o.synthetic, "timezone": o.timezone, "roles": m.roles, "permissions": sorted(P.permissions_for(m.roles, m.extra_permissions))} for m, o in rows],
            "sending": policy.sending_mode(db), "version": "1.0.0"}


@router.get("/auth/me")
def me(ident: Identity = Depends(current_user)):
    return _me(ident.db, ident.user, ident.session)


@router.post("/auth/logout", status_code=204)
def logout(response: Response, ident: Identity = Depends(current_user)):
    ident.session.revoked_at = utcnow()
    ident.db.commit()
    response.delete_cookie(COOKIE, path="/")


class ChangePassword(Body):
    current_password: str = Field(max_length=256)
    new_password: str = Field(max_length=256)


@router.post("/auth/password", status_code=204)
def change_password(body: ChangePassword, ident: Identity = Depends(current_user)):
    if not verify_password(body.current_password, ident.user.password_hash):
        raise ValidationFailed("The current password is not correct", fields={"current_password": "Wrong"})
    ident.user.password_hash = hash_password(body.new_password)
    ident.db.execute(update(UserSession).where(UserSession.user_id == ident.user.id, UserSession.id != ident.session.id).values(revoked_at=utcnow()))
    audit(ident.db, None, ident.user.id, "auth.password_changed")
    ident.db.commit()


class UserIn(Body):
    email: str
    display_name: str = Field(min_length=1, max_length=120)
    password: str | None = Field(None, max_length=256)
    roles: list[str] = Field(min_length=1)
    extra_permissions: list[str] = []


def _check_roles(roles: list[str], extra: list[str]) -> None:
    if set(roles) - set(P.ROLE_PERMISSIONS):
        raise ValidationFailed("Unknown role", fields={"roles": "Unknown"})
    if set(extra) - P.GRANTABLE:
        raise ValidationFailed("This permission cannot be granted separately", fields={"extra_permissions": "Not grantable"})


def _member(c: Ctx, m: Membership, u: User) -> dict:
    return {"id": str(m.id), "user_id": str(u.id), "email": u.email, "display_name": u.display_name, "status": u.status, "roles": m.roles, "extra_permissions": m.extra_permissions, "last_login_at": u.last_login_at.isoformat() if u.last_login_at else None}


@router.get("/users")
def users(c: Ctx = Depends(scoped(P.VIEW))):
    rows = c.db.execute(select(Membership, User).join(User, User.id == Membership.user_id).where(Membership.organization_id == c.org_id).order_by(User.display_name)).all()
    if P.ADMIN not in c.permissions:  # enough to show and assign owners of tasks
        return [{"user_id": str(u.id), "display_name": u.display_name, "status": u.status} for _, u in rows]
    return [_member(c, m, u) for m, u in rows]


@router.post("/users", status_code=201)
def add_user(body: UserIn, c: Ctx = Depends(scoped(P.ADMIN))):
    _check_roles(body.roles, body.extra_permissions)
    email = body.email.lower()
    if not valid_email(email):
        raise ValidationFailed("Enter a valid email address", fields={"email": "Invalid"})
    user = c.db.scalar(select(User).where(User.email == email, User.workspace_id == c.user.workspace_id))
    if user is None:
        user = User(workspace_id=c.user.workspace_id, email=email, display_name=body.display_name, password_hash=hash_password(body.password or ""))
        c.db.add(user)
        c.db.flush()
    elif c.db.scalar(select(Membership.id).where(Membership.user_id == user.id, Membership.organization_id == c.org_id)):
        raise Conflict("This person is already a member", "already_member")
    m = Membership(user_id=user.id, organization_id=c.org_id, roles=body.roles, extra_permissions=body.extra_permissions)
    c.db.add(m)
    c.db.flush()
    audit(c.db, c.org_id, c.user.id, "user.add", m, detail={"roles": body.roles, "extra": body.extra_permissions})
    return c.done(_member(c, m, user))


class MemberPatch(Body):
    roles: list[str] | None = Field(None, min_length=1)
    extra_permissions: list[str] | None = None
    active: bool | None = None


@router.patch("/users/{member_id}")
def update_member(member_id: uuid.UUID, body: MemberPatch, c: Ctx = Depends(scoped(P.ADMIN))):
    m = c.db.scalar(select(Membership).where(Membership.id == member_id, Membership.organization_id == c.org_id))
    if m is None:
        raise NotFound("Member not found")
    u, before = c.db.get(User, m.user_id), {"roles": m.roles, "extra": m.extra_permissions}
    _check_roles(body.roles or m.roles, body.extra_permissions or [])
    if body.roles is not None:
        m.roles = body.roles
    if body.extra_permissions is not None:
        m.extra_permissions = body.extra_permissions
    if body.active is not None:
        u.status = "active" if body.active else "disabled"
        if not body.active:
            c.db.execute(update(UserSession).where(UserSession.user_id == u.id).values(revoked_at=utcnow()))
    c.db.flush()
    owners = [x for x, y in c.db.execute(select(Membership, User).join(User, User.id == Membership.user_id).where(Membership.organization_id == c.org_id, User.status == "active")) if "owner" in x.roles]
    if not owners:
        raise Conflict("The organization needs at least one active owner", "last_owner")
    audit(c.db, c.org_id, c.user.id, "user.update", m, detail={"before": before, "after": {"roles": m.roles, "extra": m.extra_permissions, "status": u.status}})
    return c.done(_member(c, m, u))
