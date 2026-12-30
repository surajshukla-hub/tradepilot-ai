"""Metrics are always counted from stored events. Nothing here estimates opens, delivery or market size."""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from sqlalchemy import and_, case, distinct, func, or_, select
from sqlalchemy.orm import Session

from ..db.base import utcnow
from ..models import (
    Assessment,
    Budget,
    Campaign,
    CampaignItem,
    Company,
    ContactAuthorization,
    ContactChannel,
    InboundMessage,
    Job,
    MessageEvent,
    Opportunity,
    OpportunityParty,
    ProjectCompany,
    ProviderUsage,
    Quote,
    ResearchRun,
    Rfq,
    Source,
    Suppression,
    Task,
    Thread,
)
from .common import dec_str
from .crm import CLOSED
from .inbox import AUTOMATED


def _range(start: date | None, end: date | None) -> tuple[datetime, datetime]:
    end_dt = datetime.combine(end or date.today(), datetime.max.time(), UTC)
    return datetime.combine(start or (end_dt.date() - timedelta(days=30)), datetime.min.time(), UTC), end_dt


def _counts(db, column, *where, join=None) -> list[dict]:
    stmt = select(column, func.count()).where(*where).group_by(column).order_by(func.count().desc())
    if join is not None:
        stmt = stmt.join(*join)
    return [{"key": k if k is not None else "unknown", "count": n} for k, n in db.execute(stmt)]


def metrics(db: Session, org_id, *, start: date | None = None, end: date | None = None, project_id=None, country: str | None = None, category: str | None = None, stage: str | None = None,
            owner_id=None, provider: str | None = None) -> dict:
    lo, hi = _range(start, end)
    comp = [Company.organization_id == org_id, Company.status == "active"]
    if country:
        comp.append(Company.country == country)
    if category:
        comp.append(Company.product_tags.contains([category]))
    if project_id:
        comp.append(Company.id.in_(select(ProjectCompany.company_id).where(ProjectCompany.project_id == project_id)))
    ids = select(Company.id).where(*comp)
    narrowed = bool(country or category or project_id)
    run_where = [ResearchRun.organization_id == org_id, ResearchRun.created_at.between(lo, hi)] + ([ResearchRun.project_id == project_id] if project_id else [])
    approved = select(ContactChannel.company_id).join(ContactAuthorization, ContactAuthorization.channel_id == ContactChannel.id).where(ContactAuthorization.state == "approved", ContactAuthorization.valid_until >= date.today())
    total = db.scalar(select(func.count()).select_from(Company).where(*comp)) or 0
    eligible = db.scalar(select(func.count()).select_from(Company).where(*comp, Company.id.in_(approved))) or 0

    # Outreach cohort: messages accepted by the transport inside the period. Replies count whenever they arrive.
    item_where = [CampaignItem.organization_id == org_id, CampaignItem.accepted_at.between(lo, hi)] + ([CampaignItem.company_id.in_(ids)] if narrowed else [])
    cohort = select(CampaignItem.id).where(*item_where)
    sent = db.scalar(select(func.count()).select_from(CampaignItem).where(*item_where)) or 0
    contacted = db.scalar(select(func.count(distinct(CampaignItem.company_id))).where(*item_where)) or 0
    responded = db.scalar(select(func.count(distinct(CampaignItem.company_id))).join(MessageEvent, MessageEvent.item_id == CampaignItem.id).where(CampaignItem.id.in_(cohort), MessageEvent.type == "reply")) or 0
    bounced = db.scalar(select(func.count(distinct(MessageEvent.item_id))).where(MessageEvent.item_id.in_(cohort), MessageEvent.type.like("bounce%"))) or 0
    opted = db.scalar(select(func.count()).select_from(Suppression).where(Suppression.organization_id == org_id, Suppression.source.in_(("opt-out", "complaint")), Suppression.created_at.between(lo, hi))) or 0
    uncertain = db.scalar(select(func.count()).select_from(CampaignItem).where(CampaignItem.organization_id == org_id, CampaignItem.state == "uncertain")) or 0
    blocked = _counts(db, CampaignItem.block_code, CampaignItem.organization_id == org_id, CampaignItem.state.in_(("blocked", "suppressed")), CampaignItem.updated_at.between(lo, hi))

    opp = [Opportunity.organization_id == org_id] + ([Opportunity.stage == stage] if stage else []) + ([Opportunity.assignee_id == owner_id] if owner_id else [])
    if narrowed:
        opp.append(Opportunity.id.in_(select(OpportunityParty.opportunity_id).where(OpportunityParty.company_id.in_(ids))))
    use = [ProviderUsage.organization_id == org_id, ProviderUsage.created_at.between(lo, hi)] + ([ProviderUsage.adapter == provider] if provider else [])
    usage = [{"kind": k, "adapter": a, "requests": n, "cached": c or 0, "errors": e or 0, "input_tokens": i, "output_tokens": o, "cost_known": dec_str(cost), "cost_unknown_requests": u or 0, "currency": cur}
             for k, a, cur, n, c, e, i, o, cost, u in db.execute(select(
                 ProviderUsage.kind, ProviderUsage.adapter, ProviderUsage.cost_currency, func.count(), func.sum(case((ProviderUsage.cached, 1), else_=0)), func.sum(case((ProviderUsage.status.not_in(("ok", "fallback")), 1), else_=0)),
                 func.sum(ProviderUsage.input_tokens), func.sum(ProviderUsage.output_tokens), func.sum(ProviderUsage.cost_estimate), func.sum(case((and_(ProviderUsage.cost_estimate.is_(None), ProviderUsage.kind == "llm"), 1), else_=0)))
                 .where(*use).group_by(ProviderUsage.kind, ProviderUsage.adapter, ProviderUsage.cost_currency).order_by(ProviderUsage.kind))]
    day = func.date_trunc("day", ResearchRun.created_at)
    runs_daily = {d.date().isoformat(): n for d, n in db.execute(select(day, func.count()).where(*run_where).group_by(day))}
    rday = func.date_trunc("day", MessageEvent.created_at)
    replies_daily = {d.date().isoformat(): n for d, n in db.execute(select(rday, func.count()).where(MessageEvent.organization_id == org_id, MessageEvent.type == "reply", MessageEvent.created_at.between(lo, hi)).group_by(rday))}
    cat = func.jsonb_array_elements_text(Company.product_tags)
    categories = [{"key": k, "count": n} for k, n in db.execute(select(cat.label("c"), func.count()).where(*comp).group_by("c").order_by(func.count().desc()))]
    band = case((Assessment.score >= 75, "75-100"), (Assessment.score >= 50, "50-74"), (Assessment.score >= 25, "25-49"), else_="0-24")
    fit = _counts(db, band, Assessment.organization_id == org_id, Assessment.is_current, Assessment.company_id.in_(ids), *([Assessment.project_id == project_id] if project_id else []))
    coverage = db.scalar(select(func.avg(Assessment.known_weight)).where(Assessment.organization_id == org_id, Assessment.is_current, Assessment.company_id.in_(ids)))
    oldest = db.scalar(select(func.min(Source.retrieved_at)).where(Source.organization_id == org_id, Source.kind == "web", Source.status == "ok"))
    first_reply = select(MessageEvent.item_id, func.min(MessageEvent.created_at).label("at")).where(MessageEvent.type == "reply").group_by(MessageEvent.item_id).subquery()
    wait = db.scalar(select(func.avg(func.extract("epoch", first_reply.c.at - CampaignItem.accepted_at))).join(first_reply, first_reply.c.item_id == CampaignItem.id).where(CampaignItem.id.in_(cohort)))
    return {
        "period": {"start": lo.date().isoformat(), "end": hi.date().isoformat()},
        "research": {"runs_by_state": _counts(db, ResearchRun.state, *run_where), "runs_daily": runs_daily, "companies": total, "by_country": _counts(db, Company.country, *comp), "by_role": _counts(db, Company.role, *comp), "by_category": categories,
                     "eligible_companies": eligible, "research_only_companies": total - eligible, "fit_bands": fit, "average_known_weight": round(float(coverage)) if coverage is not None else None,
                     "sources_by_status": _counts(db, Source.status, Source.organization_id == org_id, Source.retrieved_at.between(lo, hi)), "oldest_source": oldest.isoformat() if oldest else None},
        "outreach": {"accepted_messages": sent, "contacted_companies": contacted, "responding_companies": responded, "response_rate_percent": round(100 * responded / contacted, 1) if contacted else None,
                     "response_rate_definition": "Companies with at least one non-automatic reply ÷ companies with a message accepted by the transport in the period", "bounced_messages": bounced, "opt_outs": opted, "uncertain_messages": uncertain,
                     "blocked_by_reason": blocked, "replies_daily": replies_daily, "average_hours_to_reply": round(float(wait) / 3600, 1) if wait is not None else None,
                     "note": "'Accepted' means the transport took the message. Delivery, inbox placement and reading are not measured."},
        "commercial": {"opportunities_by_stage": _counts(db, Opportunity.stage, *opp), "open_rfqs": db.scalar(select(func.count()).select_from(Rfq).where(Rfq.organization_id == org_id, Rfq.state.not_in(("closed", "cancelled")))) or 0,
                       "quotes_received": db.scalar(select(func.count()).select_from(Quote).where(Quote.organization_id == org_id, Quote.created_at.between(lo, hi))) or 0,
                       "tasks_open": db.scalar(select(func.count()).select_from(Task).where(Task.organization_id == org_id, Task.status == "open")) or 0,
                       "tasks_overdue": db.scalar(select(func.count()).select_from(Task).where(Task.organization_id == org_id, Task.status == "open", Task.due_at < utcnow())) or 0},
        "usage": usage,
        "budgets": [{"scope": b.scope, "metric": b.metric, "used": b.used, "reserved": b.reserved, "limit": b.limit} for b in db.scalars(select(Budget).where(Budget.organization_id == org_id, Budget.scope == f"day:{utcnow().date().isoformat()}").order_by(Budget.metric))],
    }


def overview(db: Session, org, start: date | None, end: date | None) -> dict:
    from . import integrations, jobs, policy
    from .common import to_dict

    org_id = org.id
    m = metrics(db, org_id, start=start, end=end)
    tasks = db.scalars(select(Task).where(Task.organization_id == org_id, Task.status == "open").order_by(Task.due_at.asc().nulls_last(), Task.created_at).limit(8)).all()
    threads = db.scalars(select(Thread).where(Thread.organization_id == org_id, or_(Thread.unread, Thread.state == "review"), Thread.state != "unrelated").order_by(Thread.last_message_at.desc()).limit(6)).all()
    runs = db.scalars(select(ResearchRun).where(ResearchRun.organization_id == org_id).order_by(ResearchRun.created_at.desc()).limit(5)).all()
    age = jobs.worker_age_seconds(db)
    warnings = []
    if age is None or age > 60:
        warnings.append("The background worker is not running. Research, imports and sending are waiting.")
    failed = db.scalar(select(func.count()).select_from(Job).where(Job.organization_id == org_id, Job.state == "failed", Job.created_at >= utcnow() - timedelta(days=2)))
    if failed:
        warnings.append(f"{failed} background jobs failed in the last two days.")
    if m["outreach"]["uncertain_messages"]:
        warnings.append(f"{m['outreach']['uncertain_messages']} messages may or may not have been sent. Check them in Outreach.")
    return {"kpis": {"open_opportunities": db.scalar(select(func.count()).select_from(Opportunity).where(Opportunity.organization_id == org_id, Opportunity.stage.not_in(CLOSED))) or 0, "companies": m["research"]["companies"],
                     "open_tasks": m["commercial"]["tasks_open"], "overdue_tasks": m["commercial"]["tasks_overdue"], "inbox_attention": db.scalar(select(func.count()).select_from(Thread).where(Thread.organization_id == org_id, Thread.state.in_(("open", "review")), Thread.unread)) or 0,
                     "accepted_messages": m["outreach"]["accepted_messages"], "runs": sum(x["count"] for x in m["research"]["runs_by_state"])},
            "period": m["period"], "stages": m["commercial"]["opportunities_by_stage"], "budgets": m["budgets"], "usage": m["usage"], "tasks": [to_dict(t) for t in tasks], "threads": [to_dict(t) for t in threads],
            "runs": [to_dict(r, exclude={"snapshot", "diagnostics"}) for r in runs], "connections": integrations.status(db, org), "sending": policy.sending_mode(db), "worker_age_seconds": age, "warnings": warnings}


def human_replies(db: Session, org_id) -> int:
    return db.scalar(select(func.count()).select_from(InboundMessage).where(InboundMessage.organization_id == org_id, InboundMessage.match_state == "matched", InboundMessage.classification.not_in(AUTOMATED))) or 0


def campaign_counts(db: Session, campaign: Campaign) -> list[dict]:
    return _counts(db, CampaignItem.state, CampaignItem.campaign_id == campaign.id)
