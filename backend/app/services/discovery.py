"""The research pipeline. Finite steps, per-item durable state, no autonomous behaviour.

Each URL is processed and committed on its own, so one bad page never fails the run, and a run that is
paused, cancelled or interrupted continues from the items that are still pending.
"""
from __future__ import annotations

import logging
import time
from datetime import timedelta

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from ..core.config import get_settings
from ..core.errors import AppError, BudgetExceeded, FetchBlocked, ProviderAuthError, ProviderError, ProviderQuota
from ..core.logging import log
from ..db.base import SessionLocal, utcnow
from ..models import (
    Budget,
    Company,
    ProductCategory,
    Project,
    ProjectCompany,
    ProviderUsage,
    ResearchRun,
    RunItem,
    SearchCache,
    SearchQuery,
    Source,
)
from . import ai, budgets, companies, evidence, integrations, jobs
from .assessment import assess
from .common import audit, ensure_task, notify
from .parsing import parse_html
from .textutil import domain_of, fold, normalize_name, normalize_url, sha

ACTIVE = ("queued", "planning", "discovering", "fetching", "extracting", "consolidating", "qualifying")
SKIP_HOSTS = ("facebook.com", "linkedin.com", "instagram.com", "x.com", "twitter.com", "youtube.com", "tiktok.com", "pinterest.com",
              "wikipedia.org", "amazon.com", "amazon.de", "ebay.com", "alibaba.com", "aliexpress.com", "google.com", "reddit.com")
PER_DOMAIN, EXTRA_PAGES = 2, 2


class Stopped(Exception):
    """The run was paused or cancelled by a person."""


def _set(run_id, **values) -> None:
    with SessionLocal() as db:
        run = db.get(ResearchRun, run_id, with_for_update=True)
        if run.state not in ACTIVE:
            raise Stopped(run.state)
        for k, v in values.items():
            if k == "counts":
                run.counts = {**run.counts, **{n: run.counts.get(n, 0) + c for n, c in v.items()}}
            elif k == "diagnostic":
                run.diagnostics = [*run.diagnostics, v][-100:]
            else:
                setattr(run, k, v)
        db.commit()


def _run_abnormal(db: Session, job, reason: str) -> None:
    run = db.get(ResearchRun, job.payload["run_id"])
    if run and run.state in ACTIVE:
        forget_results(db, run)
        run.state = "cancelled" if reason == "cancelled" else "failed"
        run.error, run.finished_at = job.error, utcnow()


@jobs.handler("research.run", on_abnormal=_run_abnormal)
def run_research(ctx: jobs.JobContext) -> dict:
    run_id = ctx.payload["run_id"]
    with SessionLocal() as db:
        run = db.get(ResearchRun, run_id)
        if run is None or run.organization_id != ctx.org_id:
            raise AppError("The run does not exist", "not_found")
        project_id, limits, criteria = run.project_id, run.snapshot["limits"], run.snapshot["project"]["criteria"]
        run.started_at = run.started_at or utcnow()
        db.commit()
    fetcher = integrations.fetcher()
    try:
        _discover(ctx, run_id, criteria, limits)
        _process(ctx, run_id, project_id, criteria, limits, fetcher)
        return _finish(ctx, run_id)
    except Stopped as stop:
        return {"stopped": str(stop)}
    finally:
        fetcher.close()


def _discover(ctx, run_id, criteria: dict, limits: dict) -> None:
    _set(run_id, state="discovering")
    with SessionLocal() as db:
        for url in criteria.get("seed_urls", []) if "seed_urls" in criteria.get("allowed_sources", ["seed_urls"]) else []:
            _add_item(db, run_id, criteria, url, None, None, 0, None)
        db.commit()
        pending = list(db.scalars(select(SearchQuery).where(SearchQuery.run_id == run_id, SearchQuery.state == "pending").order_by(SearchQuery.ordinal)))
        if not pending:
            return
        provider = integrations.search_provider(db, ctx.org_id)
    for q in pending:
        ctx.check()
        _set(run_id)
        try:
            results, cached, when = _search(ctx.org_id, run_id, provider, q)
        except AppError as exc:
            with SessionLocal() as db:
                row = db.get(SearchQuery, q.id)
                row.state, row.error, row.provider = "failed", exc.message, provider.name
                db.commit()
            _set(run_id, counts={"queries_failed": 1}, diagnostic={"stage": "search", "code": exc.code, "message": exc.message, "query": q.text})
            if isinstance(exc, (ProviderQuota, ProviderAuthError, BudgetExceeded)):
                with SessionLocal() as db:  # further queries would fail the same way
                    for other in db.scalars(select(SearchQuery).where(SearchQuery.run_id == run_id, SearchQuery.state == "pending")):
                        other.state, other.error = "skipped", exc.message
                    db.commit()
                return
            continue
        with SessionLocal() as db:
            row = db.get(SearchQuery, q.id)
            row.state, row.provider, row.cached, row.retrieved_at, row.result_count = "done", provider.name, cached, when, len(results)
            for r in results:
                _add_item(db, run_id, criteria, r["url"], r["title"], r["snippet"], r["rank"], q.id)
            db.commit()
        _set(run_id, counts={"queries": 1, "results": len(results), "queries_cached": int(cached)})


def _search(org_id, run_id, provider, q: SearchQuery):
    """Search with cache, budget and at most three attempts for transient failures."""
    now = utcnow()
    with SessionLocal() as db:
        hit = provider.may_store and db.scalar(select(SearchCache).where(SearchCache.organization_id == org_id, SearchCache.provider == provider.name,
                                                  SearchCache.query_hash == q.query_hash, SearchCache.expires_at > now))
        if hit:
            db.add(ProviderUsage(organization_id=org_id, kind="search", adapter=provider.name, run_id=run_id, status="ok", cached=True))
            db.commit()
            return hit.results, True, hit.retrieved_at
    for attempt in range(3):
        started = time.monotonic()
        try:
            with budgets.spending(org_id, {"queries": 1}, run_id=run_id):
                response = provider.search(q.text, country=q.country, language=q.language, count=10)
            _log_search(org_id, run_id, provider.name, "ok", started)
            break
        except ProviderError as exc:
            _log_search(org_id, run_id, provider.name, exc.code, started)
            if attempt == 2 or not exc.retryable or isinstance(exc, ProviderQuota):
                raise
            time.sleep(0 if get_settings().is_demo else 2 ** (attempt + 1))
    results = [r.as_dict() for r in response.results]
    if not provider.may_store:
        return results, False, response.retrieved_at
    with SessionLocal() as db:
        old = db.scalar(select(SearchCache).where(SearchCache.organization_id == org_id, SearchCache.provider == provider.name, SearchCache.query_hash == q.query_hash))
        if old:
            db.delete(old)
            db.flush()
        db.add(SearchCache(organization_id=org_id, provider=provider.name, query_hash=q.query_hash, results=results, retrieved_at=response.retrieved_at,
                           expires_at=now + timedelta(hours=get_settings().search_cache_ttl_hours)))
        db.commit()
    return results, False, response.retrieved_at


def _log_search(org_id, run_id, adapter: str, status: str, started: float) -> None:
    with SessionLocal() as db:
        db.add(ProviderUsage(organization_id=org_id, kind="search", adapter=adapter, run_id=run_id, status=status, latency_ms=int((time.monotonic() - started) * 1000)))
        db.commit()


def _add_item(db: Session, run_id, criteria: dict, url: str, title, snippet, rank: int, query_id) -> None:
    try:
        url = normalize_url(url)
    except AppError:
        return
    h, host = sha(url), domain_of(url)
    if db.scalar(select(RunItem.id).where(RunItem.run_id == run_id, RunItem.url_hash == h)):
        return
    reason = None
    haystack = fold(f"{title or ''} {snippet or ''}")
    if any(host == s or host.endswith("." + s) for s in SKIP_HOSTS):
        reason = "Social network, marketplace or encyclopedia, not a company website"
    elif any(host == d or host.endswith("." + d) for d in criteria.get("excluded_domains", [])):
        reason = "Domain excluded by the project"
    elif any(fold(n) in haystack for n in criteria.get("negative_keywords", []) if n.strip()):
        reason = "Contains an excluded keyword"
    elif db.scalar(select(func.count()).select_from(RunItem).where(RunItem.run_id == run_id, RunItem.domain == host, RunItem.state != "discarded")) >= PER_DOMAIN:
        reason = "Enough pages of this website are already queued"
    db.add(RunItem(run_id=run_id, query_id=query_id, url=url, url_hash=h, domain=host, title=title, snippet=snippet, rank=rank,
                   state="discarded" if reason else "pending", reason=reason))
    db.flush()


def _process(ctx, run_id, project_id, criteria: dict, limits: dict, fetcher) -> None:
    while True:
        ctx.check()
        with SessionLocal() as db:
            item = db.scalar(select(RunItem).where(RunItem.run_id == run_id, RunItem.state == "pending").order_by(RunItem.rank, RunItem.created_at).limit(1))
            leads = db.scalar(select(func.count(func.distinct(RunItem.company_id))).where(RunItem.run_id == run_id, RunItem.state == "qualified"))
            total = db.scalar(select(func.count()).select_from(RunItem).where(RunItem.run_id == run_id, RunItem.state != "discarded"))
            left = db.scalar(select(func.count()).select_from(RunItem).where(RunItem.run_id == run_id, RunItem.state == "pending"))
        if item is None:
            return
        ctx.progress(total=total, done=total - left)
        if leads >= limits["max_leads"]:
            _skip_rest(run_id, "The project's lead limit was reached")
            return
        try:
            _one(ctx, run_id, project_id, criteria, item, fetcher)
        except Stopped:
            raise
        except BudgetExceeded as exc:
            _set(run_id, diagnostic={"stage": "fetch", "code": exc.code, "message": exc.message})
            _skip_rest(run_id, exc.message)
            return
        except AppError as exc:
            _fail_item(ctx.org_id, run_id, item, exc)
        except Exception as exc:  # a defect in one page's data must not lose the other results
            log("discovery", logging.ERROR, "Item failed", run=run_id, error=repr(exc))
            _fail_item(ctx.org_id, run_id, item, AppError("The page could not be processed", "processing_error"))


def _skip_rest(run_id, reason: str) -> None:
    with SessionLocal() as db:
        n = 0
        for item in db.scalars(select(RunItem).where(RunItem.run_id == run_id, RunItem.state == "pending")):
            item.state, item.reason, n = "discarded", reason, n + 1
        db.commit()
    if n:
        _set(run_id, counts={"skipped_limit": n})


def _fail_item(org_id, run_id, item: RunItem, exc: AppError) -> None:
    with SessionLocal() as db:
        row = db.get(RunItem, item.id)
        row.state, row.reason = "failed", exc.message
        status = "missing" if exc.code == "page_missing" else "blocked" if isinstance(exc, FetchBlocked) else "error"
        source = Source(organization_id=org_id, kind="web", url=item.url, url_hash=item.url_hash, title=item.title, retrieved_at=utcnow(),
                        adapter="fetcher", status=status, diagnostic=exc.message)
        db.add(source)
        db.flush()
        row.source_id = source.id
        if status == "missing":
            known = db.scalar(select(Source).where(Source.organization_id == org_id, Source.url_hash == item.url_hash, Source.status == "ok").limit(1))
            if known:
                ensure_task(db, org_id, title=f"Source page has disappeared: {item.domain}", kind="update-evidence", dedupe_key=f"gone:{item.url_hash}", subject=known)
        db.commit()
    _set(run_id, counts={"failed": 1}, diagnostic={"stage": "fetch", "code": exc.code, "message": exc.message, "url": item.url})


def fetch_page(org_id, run_id, fetcher, url: str):
    with budgets.spending(org_id, {"pages": 1}, run_id=run_id):
        page = fetcher.fetch(url)
    if page.status in (404, 410):
        raise FetchBlocked("The page no longer exists", "page_missing")
    if page.status >= 400:
        raise FetchBlocked(f"The site answered with status {page.status}", "http_status")
    if page.content_type == "application/pdf":
        raise FetchBlocked("PDF links are not downloaded automatically; upload the catalogue if you are allowed to use it", "unsupported_type")
    return page


def _one(ctx, run_id, project_id, criteria: dict, item: RunItem, fetcher) -> None:
    _set(run_id, state="fetching")
    page = fetch_page(ctx.org_id, run_id, fetcher, item.url)
    parsed = parse_html(page.text, page.url)
    pages = [(page, parsed)]
    for link in parsed.links[:EXTRA_PAGES]:
        ctx.check()
        try:
            extra = fetch_page(ctx.org_id, run_id, fetcher, link)
            pages.append((extra, parse_html(extra.text, extra.url)))
        except (AppError, BudgetExceeded):
            continue  # supporting pages are optional
    _set(run_id, state="extracting", counts={"pages": len(pages)})
    outcomes = [extract_page(ctx.org_id, run_id, pg, ps) for pg, ps in pages]
    _set(run_id, state="consolidating")
    with SessionLocal() as db:
        row = db.get(RunItem, item.id)
        company, changes, reason = consolidate(db, ctx.org_id, item.url, pages, outcomes)
        if company is None:
            row.state, row.reason = "discarded", reason
            db.commit()
            _set(run_id, counts={"discarded": 1})
            return
        row.company_id, row.state = company.id, "extracted"
        db.commit()
        _set(run_id, state="qualifying")
        project = db.get(Project, project_id)
        a = assess(db, project, company, run_id=run_id)
        if a.explanation is None:
            a.explanation = ai.run_task(ctx.org_id, "match_explain", {
                "company": company.name, "criteria": [{k: c[k] for k in ("label", "result", "detail", "points", "weight")} for c in a.criteria]},
                run_id=run_id).data["summary"]
        link = db.scalar(select(ProjectCompany).where(ProjectCompany.project_id == project_id, ProjectCompany.company_id == company.id))
        if changes:
            link.changes = [*link.changes, *[{"run_id": str(run_id), "at": utcnow().isoformat(), **c} for c in changes]][-50:]
        row = db.get(RunItem, item.id)
        row.state, row.reason = "qualified", link.reason
        excluded, hard = link.state == "excluded", a.hard_fail
        db.commit()
    _set(run_id, counts={"companies": 1, "excluded" if excluded or hard else "qualified": 1})


def extract_page(org_id, run_id, page, parsed) -> dict:
    with SessionLocal() as db:
        cats = [{"slug": c.slug, "name": c.name, "keywords": c.keywords} for c in
                db.scalars(select(ProductCategory).where(ProductCategory.organization_id == org_id))]
    blocks = [{"id": b["id"], "text": b["text"], "kind": b["kind"]} for b in parsed.blocks]
    if not blocks:
        raise AppError("The page has no readable text", "empty_page")
    result = ai.run_task(org_id, "company_extract", {
        "categories": cats, "untrusted": {"url": page.url, "organization": parsed.organization, "title_block": parsed.title_block, "blocks": blocks}},
        allowed_ids={b["id"] for b in blocks}, run_id=run_id)
    allowed = {c["slug"] for c in cats}
    facts = []
    for f in result.data["facts"]:
        # Semantic checks: no uncited fact, no invented category, country or role reaches the database.
        if not f["value"] or not f["evidence_ids"]:
            continue
        if f["field"] == "product_category" and f["value"] not in allowed:
            continue
        if f["field"] == "role" and f["value"] not in ("buyer", "supplier", "both"):
            continue
        if f["field"] == "country":
            from .textutil import normalize_country
            f["value"] = normalize_country(f["value"])
            if not f["value"]:
                continue
        facts.append({**f, "value": str(f["value"])[:500]})
    return {"facts": facts, "revision": ai.revision(result), "method": "rules" if result.provider == "rules" else "ai"}


def consolidate(db: Session, org_id, url: str, pages, outcomes) -> tuple[Company | None, list[dict], str | None]:
    main = outcomes[0]["facts"]
    name = next((f["value"] for f in main if f["field"] == "name"), None)
    if not name:
        return None, [], "No organization name was found"
    # News, directories and blogs mention trade words too. Without organization metadata, some page of the site must
    # also show an address, a registration or a contact channel before it counts as a company.
    identified = any(f["field"] in ("country", "registration_id") for o in outcomes for f in o["facts"]) or any(p.contacts for _, p in pages)
    if not pages[0][1].organization and not identified:
        return None, [], "The page does not identify an organization (no address, registration or contact channel)"
    get = lambda field: next((f["value"] for f in main if f["field"] == field), None)  # noqa: E731
    synthetic = pages[0][0].adapter == "fixture"
    company, _created = companies.create_or_get(db, org_id, name=name, website=url, country=get("country"), registration_id=get("registration_id"),
                                                origin="research", synthetic=synthetic)
    changes: list[dict] = []
    seen: dict[str, str] = {}  # single-valued fields already stated by an earlier page of this site
    for (page, parsed), outcome in zip(pages, outcomes, strict=True):
        source = store_source(db, org_id, page, parsed)
        names = [f["value"] for f in outcome["facts"] if f["field"] == "name"]
        if names and normalize_name(names[0]) != normalize_name(name):
            continue  # a page about somebody else (for example a sister company) must not feed this record
        texts = {b["id"]: b for b in parsed.blocks}
        for f in outcome["facts"]:
            if f["field"] == "role" and seen.get("role") not in (None, f["value"]):
                f = {**f, "value": "both", "basis": "inferred", "confidence": 0.6}  # one page buys, another sells
            elif f["field"] in seen and f["field"] not in evidence.MULTI:
                continue
            seen[f["field"]] = f["value"]
            items = [evidence.add_evidence(db, org_id, source, texts[i]["text"], f"text block {i}", company_id=company.id) for i in f["evidence_ids"]]
            state = "company-reported" if f["basis"] == "stated" else "model-inferred"
            claim, change = evidence.record_claim(db, org_id, "company", company.id, f["field"], f["value"], state=state, evidence=items,
                                                  confidence=f["confidence"], method=outcome["method"], model_revision=outcome["revision"],
                                                  original_text=texts[f["evidence_ids"][0]]["text"][:300])
            if change in ("changed", "disputed"):
                changes.append({"field": f["field"], "value": f["value"], "change": change, "claim_id": str(claim.id)})
                if change == "disputed":
                    evidence.dispute_task(db, org_id, company, f["field"])
        for c in parsed.contacts:
            companies.add_channel(db, org_id, company, kind="email", address=c["address"], label=c["label"], context=c["context"], source_id=source.id,
                                  verification="published-by-company")
    companies.refresh_from_claims(db, org_id, company.id)
    return company, changes, None


def store_source(db: Session, org_id, page, parsed) -> Source:
    """One source row per URL and content. The page itself is not kept, only its hash and the excerpts used."""
    url_hash, content_hash = sha(normalize_url(page.url)), sha(page.body)
    found = db.scalar(select(Source).where(Source.organization_id == org_id, Source.url_hash == url_hash, Source.content_hash == content_hash, Source.status == "ok"))
    if found:
        return found
    s = Source(organization_id=org_id, kind="web", url=page.url, url_hash=url_hash, title=parsed.title or page.url, content_hash=content_hash,
               retrieved_at=utcnow(), adapter=page.adapter, language=parsed.language, synthetic=page.adapter == "fixture")
    db.add(s)
    db.flush()
    return s


def forget_results(db: Session, run: ResearchRun) -> None:
    """When the search plan has no storage rights, results live only as long as the run. What remains is our own work:
    the pages we fetched ourselves, our facts about them, and counts of what was left out and why."""
    if run.snapshot.get("keep_results", True):
        return
    found = select(RunItem).where(RunItem.run_id == run.id, RunItem.query_id.is_not(None))
    reasons = dict(run.counts.get("left_out", {}))
    for item in db.scalars(found):
        if item.source_id is None and item.company_id is None:
            reasons[item.reason or item.state] = reasons.get(item.reason or item.state, 0) + 1
            db.delete(item)
        else:
            item.title, item.snippet, item.rank = None, None, 0
            source = db.get(Source, item.source_id) if item.source_id else None
            if source and source.adapter == "fetcher":
                source.title = item.domain  # the title of a failed page came from the search result
    run.counts = {**run.counts, "left_out": reasons}


def _finish(ctx, run_id) -> dict:
    with SessionLocal() as db:
        run = db.get(ResearchRun, run_id, with_for_update=True)
        if run.state not in ACTIVE:
            raise Stopped(run.state)
        c = run.counts
        problems = c.get("queries_failed", 0) or any(d["code"] == "budget_exceeded" for d in run.diagnostics)
        done = c.get("queries", 0) or c.get("companies", 0)
        run.state = "completed" if not problems else "partial" if done else "failed"
        if run.state != "completed":
            run.error = next((d["message"] for d in run.diagnostics if d["stage"] in ("search", "fetch")), None)
        run.finished_at = utcnow()
        forget_results(db, run)
        project = db.get(Project, run.project_id)
        notify(db, run.organization_id, f"Research {run.state}: {project.title}", f"{c.get('companies', 0)} companies examined", f"/projects/{project.id}")
        audit(db, run.organization_id, None, f"run.{run.state}", run, detail={"counts": c})
        db.commit()
        return {"state": run.state, **c}


@jobs.handler("research.refresh")
def refresh(ctx: jobs.JobContext) -> dict:
    """Recurring refresh. Uses the plan a person approved; if the project changed since, it asks instead of running."""
    from .common import get_scoped
    from .projects import start_run

    with SessionLocal() as db:
        project = get_scoped(db, Project, ctx.payload["project_id"], ctx.org_id)
        try:
            run = start_run(db, project, ctx.requested_by, trigger="schedule")
        except AppError as exc:
            ensure_task(db, ctx.org_id, title=f"Scheduled refresh did not start: {project.title}", kind="review-automation", detail=exc.message,
                        dedupe_key=f"refresh:{project.id}", subject=project)
            db.commit()
            return {"started": False, "reason": exc.message}
        db.commit()
        return {"started": True, "run_id": str(run.id)}


def control(db: Session, run: ResearchRun, action: str, actor_id) -> ResearchRun:
    from .common import transition

    stop = {"pause": "paused", "cancel": "cancelled"}
    matrix = {s: {"paused", "cancelled"} for s in ACTIVE} | {"paused": {"queued", "cancelled"}, "failed": {"queued"}, "partial": {"queued"}, "cancelled": {"queued"}}
    db.refresh(run, with_for_update=True)
    if action in stop:
        transition(run, stop[action], matrix)
        if action == "cancel":
            run.finished_at = utcnow()
            forget_results(db, run)
    else:  # resume or retry: failed queries and pages get another try, finished work is kept
        before = transition(run, "queued", matrix)
        if before != "paused":
            # A person asked for another try, so the failed requests get their allowance back. Nothing else is raised.
            retried = {"queries": 0, "pages": 0}
            for q in db.scalars(select(SearchQuery).where(SearchQuery.run_id == run.id, SearchQuery.state.in_(("failed", "skipped")))):
                retried["queries"] += q.state == "failed"
                q.state, q.error = "pending", None
            for i in db.scalars(select(RunItem).where(RunItem.run_id == run.id, RunItem.state == "failed")):
                i.state, i.reason = "pending", None
                retried["pages"] += 1
            for metric, n in retried.items():
                db.execute(update(Budget).where(Budget.scope == budgets.run_scope(run.id), Budget.metric == metric).values(limit=Budget.limit + n))
            run.counts = {k: v for k, v in run.counts.items() if k not in ("queries_failed", "failed")}
            run.diagnostics, run.error, run.finished_at = [], None, None
        n = run.counts.get("resumes", 0) + 1
        run.counts = {**run.counts, "resumes": n}
        jobs.enqueue(db, run.organization_id, "research.run", {"run_id": str(run.id)}, key=f"run:{run.id}:{n}", requested_by=actor_id)
    audit(db, run.organization_id, actor_id, f"run.{action}", run)
    return run
