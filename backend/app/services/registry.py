"""Imports every module that registers a job handler and re-checks who asked for a job when it starts."""
from __future__ import annotations

from sqlalchemy import select

from ..core import permissions as P
from ..core.errors import Forbidden
from ..db.base import SessionLocal
from ..models import Job, Membership, Organization, User
from . import discovery, dispatch, documents, exports, inbox, privacy  # noqa: F401

REQUIRED = {"research.run": P.RESEARCH, "research.refresh": P.RESEARCH, "document.parse": P.VIEW, "report.export": P.EXPORT, "outreach.dispatch": P.CAMPAIGN, "mailbox.sync": P.VIEW, "retention.run": P.ADMIN}


def authorize(job: Job) -> None:
    """A queued job loses its authority when the person who requested it loses theirs."""
    if job.organization_id is None:
        return
    with SessionLocal() as db:
        org = db.get(Organization, job.organization_id)
        if org is None or org.status != "active":
            raise Forbidden("The organization is not active")
        if job.requested_by is None:
            return
        m = db.scalar(select(Membership).join(User, User.id == Membership.user_id).where(Membership.user_id == job.requested_by, Membership.organization_id == job.organization_id, User.status == "active"))
        if m is None or REQUIRED[job.type] not in P.permissions_for(m.roles, m.extra_permissions):
            raise Forbidden("The person who requested this job no longer has the needed permission")
