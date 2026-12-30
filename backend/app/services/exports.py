from __future__ import annotations

import csv
import io
from datetime import timedelta
from decimal import Decimal

from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.errors import NotFound, ValidationFailed
from ..core.permissions import EXPORT_CONTACTS, permissions_for
from ..db.base import SessionLocal, utcnow
from ..models import (
    Assessment,
    Campaign,
    CampaignItem,
    Claim,
    ClaimEvidence,
    Company,
    CompanyOffer,
    ContactChannel,
    CostScenario,
    EvidenceItem,
    ExportFile,
    Membership,
    Opportunity,
    OpportunityParty,
    Organization,
    Product,
    ProductCategory,
    Project,
    ProjectCompany,
    Quote,
    Rfq,
    Source,
    Task,
)
from ..providers.storage.local import storage
from . import economics, jobs, policy
from .common import audit, dec_str

SHEETS = ("companies", "projects", "products", "matches", "opportunities", "rfqs", "quotes", "scenarios", "outreach", "sources", "tasks")
CONTACT_COLUMNS = {"contact_channel", "contact_type", "contact_context"}
KEEP_DAYS = 7


def safe_cell(value):
    """Stops spreadsheet programs from treating stored text as a formula. Real numbers stay numbers."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (int, Decimal)):
        return value
    text = "".join(c for c in str(value) if c in "\n\t" or ord(c) >= 32)[:32000]
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r", "\n", "|", "%") or text.lstrip()[:1] in ("=", "+", "-", "@") else text


def _companies(db: Session, org_id, f: dict):
    stmt = select(Company).where(Company.organization_id == org_id, Company.status == "active")
    for key in ("country", "role"):
        if f.get(key):
            stmt = stmt.where(getattr(Company, key) == f[key])
    if f.get("category"):
        stmt = stmt.where(Company.product_tags.contains([f["category"]]))
    if f.get("project_id"):
        stmt = stmt.where(Company.id.in_(select(ProjectCompany.company_id).where(ProjectCompany.project_id == f["project_id"], ProjectCompany.organization_id == org_id)))
    if f.get("q"):
        stmt = stmt.where(Company.name.ilike(f"%{f['q']}%"))
    return db.scalars(stmt.order_by(Company.name))


def rows(db: Session, org_id, sheet: str, f: dict) -> list[dict]:
    from sqlalchemy import func
    out: list[dict] = []
    if sheet == "companies":
        for c in _companies(db, org_id, f):
            claims = db.scalars(select(Claim).where(Claim.subject_type == "company", Claim.subject_id == c.id, Claim.is_current)).all()
            urls = db.execute(select(Source.url, func.max(Source.retrieved_at)).join(EvidenceItem, EvidenceItem.source_id == Source.id).join(ClaimEvidence, ClaimEvidence.evidence_id == EvidenceItem.id)
                              .where(ClaimEvidence.claim_id.in_([x.id for x in claims]), Source.url.is_not(None)).group_by(Source.url)).all()
            a = db.scalar(select(Assessment).where(Assessment.company_id == c.id, Assessment.is_current, *([Assessment.project_id == f["project_id"]] if f.get("project_id") else [])).order_by(Assessment.score.desc()).limit(1))
            ch = db.scalar(select(ContactChannel).where(ContactChannel.company_id == c.id, ContactChannel.kind == "email", ContactChannel.status == "active").order_by(ContactChannel.created_at).limit(1))
            out.append({"name": c.name, "website": c.website, "country": c.country, "role": c.role, "business_type": c.business_type, "product_categories": ", ".join(c.product_tags), "fit_score": a.override_score if a and a.override_score is not None else a.score if a else None,
                        "known_weight": a.known_weight if a else None, "excluded": a.hard_fail if a else None, "fit_reasons": "; ".join(f"{x['label']}: {x['result']}" for x in a.criteria) if a else None, "claim_states": "; ".join(f"{x.field}={x.state} ({x.confidence})" for x in claims),
                        "contact_eligibility": best_eligibility(db, org_id, ch) if ch else "no channel", "source_urls": " ".join(u for u, _ in urls), "last_source_date": max((d for _, d in urls), default=None), "origin": c.origin, "synthetic": c.synthetic,
                        "contact_channel": ch.address if ch else None, "contact_type": ch.holder_type if ch else None, "contact_context": ch.publication_context if ch else None})
    elif sheet == "projects":
        for p in db.scalars(select(Project).where(Project.organization_id == org_id).order_by(Project.created_at)):
            out.append({"title": p.title, "mode": p.mode, "status": p.status, "objective": p.objective, "countries": ", ".join(p.criteria.get("countries", [])), "categories": ", ".join(p.criteria.get("categories", [])), "version": p.version, "created": p.created_at})
    elif sheet == "products":
        for p, cat, sup, o in db.execute(select(Product, ProductCategory.name, Company.name, CompanyOffer).join(ProductCategory, ProductCategory.id == Product.category_id, isouter=True).join(Company, Company.id == Product.supplier_id, isouter=True)
                                         .join(CompanyOffer, CompanyOffer.product_id == Product.id, isouter=True).where(Product.organization_id == org_id).order_by(Product.name)):
            out.append({"name": p.name, "category": cat, "supplier": sup, "approval": p.approval, "attributes": "; ".join(f"{k}: {v.get('value') if isinstance(v, dict) else v}" for k, v in p.attributes.items()), "unit_price": o.unit_price if o else None,
                        "currency": o.currency if o else None, "unit": o.unit if o else p.unit, "moq": o.moq if o else None, "terms_status": o.status if o else None, "hs_code": p.hs_code, "hs_state": p.hs_state if p.hs_code else None, "source": p.source_location, "synthetic": p.synthetic})
    elif sheet == "matches":
        for a, c, title, link in db.execute(select(Assessment, Company.name, Project.title, ProjectCompany.state).join(Company, Company.id == Assessment.company_id).join(Project, Project.id == Assessment.project_id)
                                     .join(ProjectCompany, (ProjectCompany.project_id == Assessment.project_id) & (ProjectCompany.company_id == Assessment.company_id)).where(Assessment.organization_id == org_id, Assessment.is_current,
                                     *([Assessment.project_id == f["project_id"]] if f.get("project_id") else [])).order_by(Project.title, Assessment.score.desc())):
            out.append({"project": title, "company": c, "state": link, "calculated_score": a.score, "override_score": a.override_score, "override_reason": a.override_reason, "known_weight": a.known_weight, "evidence_confidence": a.evidence_confidence,
                        "contact_quality": a.contact_quality, "hard_fail": a.hard_fail, "reasons": "; ".join(f"{x['label']}: {x['detail']}" for x in a.criteria), "open_questions": "; ".join(a.questions), "policy_version": a.policy_version})
    elif sheet == "opportunities":
        for o in db.scalars(select(Opportunity).where(Opportunity.organization_id == org_id, *([Opportunity.stage == f["stage"]] if f.get("stage") else [])).order_by(Opportunity.created_at)):
            names = db.scalars(select(Company.name).join(OpportunityParty, OpportunityParty.company_id == Company.id).where(OpportunityParty.opportunity_id == o.id)).all()
            out.append({"title": o.title, "stage": o.stage, "companies": ", ".join(names), "value": o.value_amount, "currency": o.currency, "next_action": o.next_action, "next_action_due": o.next_action_due, "last_activity": o.last_activity_at})
    elif sheet == "rfqs":
        for r in db.scalars(select(Rfq).where(Rfq.organization_id == org_id).order_by(Rfq.created_at)):
            out.append({"title": r.title, "state": r.state, "requirement_revision": r.requirement_revision, "response_due": r.response_due, "decision_reason": r.decision_reason})
    elif sheet == "quotes":
        for q, r, c in db.execute(select(Quote, Rfq.title, Company.name).join(Rfq, Rfq.id == Quote.rfq_id).join(Company, Company.id == Quote.company_id).where(Quote.organization_id == org_id, *([Quote.rfq_id == f["rfq_id"]] if f.get("rfq_id") else [])).order_by(Rfq.title)):
            out.append({"rfq": r, "supplier": c, "state": q.state, "product": q.product_name, "unit_price": q.unit_price, "currency": q.currency, "unit": q.unit, "moq": q.moq, "incoterm": q.incoterm, "place": q.incoterm_place, "lead_time_days": q.lead_time_days, "valid_until": q.valid_until,
                        "payment_terms": q.payment_terms, "certifications_claimed": ", ".join(q.certifications)})
    elif sheet == "scenarios":
        for s in db.scalars(select(CostScenario).where(CostScenario.organization_id == org_id, *([CostScenario.id == f["scenario_id"]] if f.get("scenario_id") else [])).order_by(CostScenario.created_at)):
            r = economics.calculate(s.inputs)
            for step in r["steps"]:
                out.append({"scenario": s.name, "revision": s.revision, "status": r["label"], "line": step["label"], "formula": step["formula"], "value": Decimal(step["value"]) if step["value"] is not None else "unknown", "unit": step["unit"], "missing": "; ".join(r["missing"]), "synthetic": s.synthetic})
    elif sheet == "outreach":
        for i, camp, comp in db.execute(select(CampaignItem, Campaign.name, Company.name).join(Campaign, Campaign.id == CampaignItem.campaign_id).join(Company, Company.id == CampaignItem.company_id).where(CampaignItem.organization_id == org_id).order_by(Campaign.name)):
            out.append({"campaign": camp, "company": comp, "state": i.state, "block_reason": i.block_reason, "accepted_by_transport_at": i.accepted_at})
    elif sheet == "sources":
        for s in db.scalars(select(Source).where(Source.organization_id == org_id).order_by(Source.retrieved_at.desc()).limit(5000)):
            out.append({"kind": s.kind, "title": s.title, "url": s.url, "retrieved": s.retrieved_at, "status": s.status, "diagnostic": s.diagnostic, "synthetic": s.synthetic})
    elif sheet == "tasks":
        for t in db.scalars(select(Task).where(Task.organization_id == org_id).order_by(Task.created_at)):
            out.append({"title": t.title, "kind": t.kind, "status": t.status, "due": t.due_at})
    else:
        raise ValidationFailed("Unknown export")
    return out


def best_eligibility(db: Session, org_id, ch: ContactChannel) -> str:
    from ..models import ContactAuthorization
    a = db.scalar(select(ContactAuthorization).where(ContactAuthorization.channel_id == ch.id).order_by(ContactAuthorization.decided_at.desc()).limit(1))
    return policy.eligibility(db, org_id, ch, a.purpose, a.identity_id)["state"] if a else policy.eligibility(db, org_id, ch, "buyer_inquiry", None)["state"]


def request(db: Session, org_id, actor_id, permissions: set[str], *, sheets: list[str], fmt: str, filters: dict, columns: list[str] | None, include_contacts: bool) -> ExportFile:
    if not sheets or set(sheets) - set(SHEETS):
        raise ValidationFailed("Choose what to export")
    if fmt not in ("csv", "xlsx"):
        raise ValidationFailed("Choose CSV or XLSX")
    if fmt == "csv" and len(sheets) != 1:
        raise ValidationFailed("A CSV file holds one table. Choose XLSX for several.")
    if include_contacts and EXPORT_CONTACTS not in permissions:
        from ..core.errors import Forbidden
        raise Forbidden("You may not export contact details")
    e = ExportFile(organization_id=org_id, kind=",".join(sheets), format=fmt, params={"filters": filters, "columns": columns, "include_contacts": include_contacts}, requested_by=actor_id, expires_at=utcnow() + timedelta(days=KEEP_DAYS))
    db.add(e)
    db.flush()
    jobs.enqueue(db, org_id, "report.export", {"export_id": str(e.id)}, requested_by=actor_id, key=f"export:{e.id}")
    audit(db, org_id, actor_id, "export.request", e, detail={"sheets": sheets, "contacts": include_contacts, "filters": filters})
    return e


def _failed(db: Session, job, reason: str) -> None:
    e = db.get(ExportFile, job.payload["export_id"])
    if e:
        e.state, e.error = "failed", job.error


@jobs.handler("report.export", on_abnormal=_failed)
def export_job(ctx: jobs.JobContext) -> dict:
    with SessionLocal() as db:
        e = db.scalar(select(ExportFile).where(ExportFile.id == ctx.payload["export_id"], ExportFile.organization_id == ctx.org_id))
        if e is None:
            raise NotFound("Export not found")
        contacts = e.params["include_contacts"]
        if contacts:  # the permission is checked again when the file is made
            m = db.scalar(select(Membership).where(Membership.user_id == e.requested_by, Membership.organization_id == ctx.org_id))
            contacts = bool(m and EXPORT_CONTACTS in permissions_for(m.roles, m.extra_permissions))
        org, tables = db.get(Organization, ctx.org_id), {}
        for sheet in e.kind.split(","):
            data = rows(db, ctx.org_id, sheet, e.params["filters"])
            drop = set() if contacts else CONTACT_COLUMNS
            want = e.params.get("columns")
            tables[sheet] = [{k: v for k, v in r.items() if k not in drop and (not want or k in want)} for r in data]
        meta = [("Organization", org.display_name), ("Created (UTC)", utcnow().strftime("%Y-%m-%d %H:%M")), ("Filters", "; ".join(f"{k}={v}" for k, v in e.params["filters"].items() if v) or "none"),
                ("Contact details", "included" if contacts else "left out"), ("Note", "Fit scores and listings describe stored research. They do not show demand, consent to contact or verified certification.")]
        blob = to_csv(tables[e.kind], meta) if e.format == "csv" else to_xlsx(tables, meta)
        e.storage_key, e.state, e.row_count = storage().put("exports", blob), "ready", sum(len(t) for t in tables.values())
        e.filename = f"tradepilot-{'-'.join(list(tables)[:2])}-{utcnow():%Y%m%d-%H%M}.{e.format}"
        db.commit()
        return {"rows": e.row_count}


def _plain(v):
    return v.strftime("%Y-%m-%d %H:%M") if hasattr(v, "hour") else v.isoformat() if hasattr(v, "isoformat") else v


def to_csv(table: list[dict], meta) -> bytes:
    f = io.StringIO()
    w = csv.writer(f)
    for k, v in meta:
        w.writerow([safe_cell(f"# {k}: {v}")])
    if table:
        w.writerow(list(table[0]))
        for r in table:
            w.writerow([dec_str(c) if isinstance(c, Decimal) else c for c in (safe_cell(_plain(v)) for v in r.values())])
    else:
        w.writerow(["No records match the filters"])
    return b"\xef\xbb\xbf" + f.getvalue().encode()


def to_xlsx(tables: dict[str, list[dict]], meta) -> bytes:
    wb = Workbook()
    info = wb.active
    info.title = "About"
    for k, v in meta:
        info.append([k, safe_cell(v)])
    info.column_dimensions["A"].width, info.column_dimensions["B"].width = 20, 100
    for name, table in tables.items():
        ws = wb.create_sheet(name.capitalize())
        if not table:
            ws.append(["No records match the filters"])
            continue
        ws.append([h.replace("_", " ").capitalize() for h in table[0]])
        for r in table:
            ws.append([safe_cell(_plain(v)) for v in r.values()])
        for c in ws[1]:
            c.font = Font(bold=True)
        for row in ws.iter_rows(min_row=2):
            for c in row:
                if c.data_type == "f":  # belt and braces: nothing user-controlled may be a formula
                    c.data_type = "s"
        ws.freeze_panes, ws.auto_filter.ref = "A2", ws.dimensions
        for i, h in enumerate(table[0], 1):
            ws.column_dimensions[get_column_letter(i)].width = min(60, max(12, len(h) + 2, *[len(str(r[h] or "")) + 2 for r in table[:50]]))
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()
