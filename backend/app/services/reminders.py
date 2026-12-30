"""Once a day: open tasks for permissions, policies and sources that need a fresh look. Creates each task only once."""
from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import func, select

from ..db.base import SessionLocal, utcnow
from ..models import Claim, ClaimEvidence, Company, ContactAuthorization, ContactChannel, ContactPolicy, EvidenceItem, Organization, Project, ProjectCompany, Source, Task
from .common import ensure_task, get_state, notify, set_state
from .evidence import stale_before
from .policy import current_authorization

AHEAD = {"permission": 14, "policy": 30}


def run(today: date | None = None) -> int:
    today, made = today or date.today(), 0
    with SessionLocal() as db:
        if get_state(db, "reminders").get("day") == today.isoformat():
            return 0
        set_state(db, "reminders", {"day": today.isoformat()})
        for org in db.scalars(select(Organization).where(Organization.status == "active")):
            due = db.execute(select(ContactAuthorization, Company).join(ContactChannel, ContactChannel.id == ContactAuthorization.channel_id).join(Company, Company.id == ContactChannel.company_id)
                             .where(ContactAuthorization.organization_id == org.id, ContactAuthorization.state == "approved", ContactAuthorization.valid_until.between(today, today + timedelta(days=AHEAD["permission"])))).all()
            for a, company in due:
                if current_authorization(db, a.channel_id, a.purpose, a.identity_id).id == a.id:
                    ensure_task(db, org.id, title=f"Permission to contact {company.name} ends on {a.valid_until}", kind="renew-eligibility", dedupe_key=f"renew:{a.id}", subject=company, due_at=utcnow() + timedelta(days=3))
                    made += 1
            for p in db.scalars(select(ContactPolicy).where(ContactPolicy.organization_id == org.id, ContactPolicy.state == "active", ContactPolicy.review_due <= today + timedelta(days=AHEAD["policy"]))):
                ensure_task(db, org.id, title=f"Review contact policy: {p.name}", kind="review-policy", dedupe_key=f"policy:{p.id}", subject=p, detail=f"Review date: {p.review_due}. An overdue policy blocks sending.")
                made += 1
            # Only companies somebody still works with are worth refreshing.
            stale = db.scalars(select(Project).where(Project.organization_id == org.id, Project.status == "active", Project.id.in_(
                select(ProjectCompany.project_id).join(Claim, (Claim.subject_id == ProjectCompany.company_id) & Claim.is_current).join(ClaimEvidence, ClaimEvidence.claim_id == Claim.id)
                .join(EvidenceItem, EvidenceItem.id == ClaimEvidence.evidence_id).join(Source, Source.id == EvidenceItem.source_id)
                .where(ProjectCompany.state.in_(("shortlisted", "accepted")), Source.kind == "web").group_by(ProjectCompany.project_id, ProjectCompany.company_id).having(func.max(Claim.last_verified_at) < stale_before(org.settings)))))
            for project in stale:
                ensure_task(db, org.id, title=f"Refresh old sources in {project.title}", kind="update-evidence", dedupe_key=f"stale:{project.id}", subject=project)
                made += 1
            late = db.scalar(select(func.count()).select_from(Task).where(Task.organization_id == org.id, Task.status == "open", Task.due_at < utcnow()))
            if late:
                notify(db, org.id, f"{late} overdue task{'s' if late != 1 else ''}", None, "/tasks?overdue=true")
        db.commit()
    return made
