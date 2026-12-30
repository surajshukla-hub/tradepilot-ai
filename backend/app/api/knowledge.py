from __future__ import annotations

import uuid
from datetime import date

from fastapi import APIRouter, Depends, Query
from pydantic import Field
from sqlalchemy import select

from ..core import permissions as P
from ..core.errors import NotFound, ValidationFailed
from ..db.base import utcnow
from ..models import ExportFile
from ..providers.storage.local import storage
from ..services import analytics, exports, knowledge
from ..services.common import audit, get_scoped
from .deps import Body, Ctx, Out, PageArgs, PageOut, scoped
from .products import attachment

router = APIRouter(tags=["knowledge and reports"])
View = Depends(scoped(P.VIEW))


@router.get("/search")
def search(q: str = Query(min_length=2, max_length=300), types: list[str] | None = Query(None), company_id: uuid.UUID | None = None, after: date | None = None, limit: int = Query(20, ge=1, le=50), c: Ctx = View):
    return {"items": [{k: v for k, v in h.items() if not k.startswith("_")} for h in knowledge.search(c.db, c.org_id, q, types=types, company_id=company_id, after=after, limit=limit)]}


class Question(Body):
    question: str = Field(min_length=5, max_length=500)
    company_id: uuid.UUID | None = None


@router.post("/ask")
def ask(body: Question, c: Ctx = View):
    """Read-only: answers with citations or says that the sources do not cover the question."""
    return knowledge.ask(c.db, c.org_id, body.question, company_id=body.company_id)


@router.get("/overview")
def overview(start: date | None = None, end: date | None = None, c: Ctx = View):
    return analytics.overview(c.db, c.org, start, end)


@router.get("/analytics")
def metrics(start: date | None = None, end: date | None = None, project_id: uuid.UUID | None = None, country: str | None = None, category: str | None = None, stage: str | None = None, owner_id: uuid.UUID | None = None, provider: str | None = None, c: Ctx = View):
    if start and end and start > end:
        raise ValidationFailed("The start date is after the end date")
    return analytics.metrics(c.db, c.org_id, start=start, end=end, project_id=project_id, country=country, category=category, stage=stage, owner_id=owner_id, provider=provider)


class ExportIn(Body):
    sheets: list[str] = Field(min_length=1)
    format: str = "xlsx"
    filters: dict[str, str | None] = {}
    columns: list[str] | None = None
    include_contacts: bool = False


@router.get("/exports", response_model=PageOut(ExportFile))
def list_exports(page: PageArgs = Depends(), c: Ctx = Depends(scoped(P.EXPORT))):
    stmt = select(ExportFile).where(ExportFile.organization_id == c.org_id)
    if P.ADMIN not in c.permissions:
        stmt = stmt.where(ExportFile.requested_by == c.user.id)
    return c.page(stmt.order_by(ExportFile.created_at.desc()), page.page, page.size)


@router.post("/exports", status_code=202, response_model=Out(ExportFile))
def add_export(body: ExportIn, c: Ctx = Depends(scoped(P.EXPORT))):
    allowed = {"country", "role", "category", "project_id", "q", "stage", "rfq_id", "scenario_id"}
    if set(body.filters) - allowed:
        raise ValidationFailed("Unknown filter")
    for k in ("project_id", "rfq_id", "scenario_id"):
        if body.filters.get(k):
            try:
                uuid.UUID(body.filters[k])
            except ValueError as exc:
                raise ValidationFailed("Invalid filter", fields={k: "Invalid"}) from exc
    return c.done(exports.request(c.db, c.org_id, c.user.id, c.permissions, sheets=body.sheets, fmt=body.format, filters=body.filters, columns=body.columns, include_contacts=body.include_contacts))


@router.get("/exports/{eid}/file")
def download_export(eid: uuid.UUID, c: Ctx = Depends(scoped(P.EXPORT))):
    e = get_scoped(c.db, ExportFile, eid, c.org_id)
    if e.requested_by != c.user.id and P.ADMIN not in c.permissions:
        raise NotFound("ExportFile not found")
    if e.state != "ready" or not e.storage_key or e.expires_at < utcnow():
        raise NotFound("This export is not ready or has expired")
    audit(c.db, c.org_id, c.user.id, "export.download", e)
    c.db.commit()
    return attachment(storage().get(e.storage_key), e.filename, "text/csv; charset=utf-8" if e.format == "csv" else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
