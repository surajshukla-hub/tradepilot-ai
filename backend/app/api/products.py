"""Categories, products, offers, documents, catalogue review, imports."""
from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, Depends, File, Form, Response, UploadFile
from pydantic import Field
from sqlalchemy import func, select

from ..core import permissions as P
from ..core.config import get_settings
from ..core.errors import Conflict, NotFound, ValidationFailed
from ..db.base import utcnow
from ..models import Company, CompanyOffer, Document, ExtractionRow, ImportBatch, ImportRow, Product, ProductCategory, ProductVariant
from ..providers.storage.local import storage
from ..services import documents, evidence
from ..services.common import audit, check_version, get_scoped, optional_scoped, to_dict
from ..services.economics import CURRENCIES, INCLUDED
from ..services.textutil import normalize_country, slugify
from .deps import Body, Ctx, ListOut, Out, PageArgs, PageOut, order, scoped

router = APIRouter(tags=["products"])
View, Edit = Depends(scoped(P.VIEW)), Depends(scoped(P.RESEARCH))


class CategoryIn(Body):
    name: str = Field(min_length=2, max_length=100)
    keywords: list[str] = Field([], max_length=40)
    attribute_names: list[str] = Field([], max_length=40)


@router.get("/categories", response_model=ListOut(ProductCategory))
def categories(c: Ctx = View):
    return [to_dict(x) for x in c.db.scalars(select(ProductCategory).where(ProductCategory.organization_id == c.org_id).order_by(ProductCategory.name))]


@router.post("/categories", status_code=201, response_model=Out(ProductCategory))
def add_category(body: CategoryIn, c: Ctx = Edit):
    slug = slugify(body.name)
    if not slug or c.db.scalar(select(ProductCategory.id).where(ProductCategory.organization_id == c.org_id, ProductCategory.slug == slug)):
        raise Conflict("A category with this name exists", "duplicate")
    x = ProductCategory(organization_id=c.org_id, slug=slug, **body.model_dump())
    c.db.add(x)
    c.db.flush()
    audit(c.db, c.org_id, c.user.id, "category.create", x)
    return c.done(x)


@router.patch("/categories/{cid}", response_model=Out(ProductCategory))
def edit_category(cid: uuid.UUID, body: CategoryIn, c: Ctx = Edit):
    x = get_scoped(c.db, ProductCategory, cid, c.org_id)  # the slug stays, because projects refer to it
    for k, v in body.model_dump().items():
        setattr(x, k, v)
    audit(c.db, c.org_id, c.user.id, "category.edit", x)
    return c.done(x)


class Attribute(Body):
    value: str = Field(max_length=500)
    unit: str | None = Field(None, max_length=30)


class ProductIn(Body):
    name: str = Field(min_length=2, max_length=200)
    category_id: uuid.UUID
    supplier_id: uuid.UUID | None = None
    description: str | None = None
    attributes: dict[str, Attribute] = {}
    unit: str | None = None
    origin_country: str | None = None
    hs_code: str | None = Field(None, pattern=r"^\d[\d. ]{1,14}$")
    hs_state: Literal["unverified", "operator-verified"] = "unverified"


class ProductPatch(ProductIn):
    version: int


def _product(c: Ctx, body: ProductIn) -> dict:
    get_scoped(c.db, ProductCategory, body.category_id, c.org_id)
    optional_scoped(c.db, Company, body.supplier_id, c.org_id)
    data = body.model_dump(exclude={"version"})
    if data["origin_country"]:
        data["origin_country"] = normalize_country(data["origin_country"])
        if not data["origin_country"]:
            raise ValidationFailed("Unknown country", fields={"origin_country": "Unknown"})
    return data


def _render(c: Ctx, p: Product, **extra) -> dict:
    cat, sup = c.db.get(ProductCategory, p.category_id) if p.category_id else None, c.db.get(Company, p.supplier_id) if p.supplier_id else None
    return to_dict(p, category=cat.name if cat else None, category_slug=cat.slug if cat else None, supplier=sup.name if sup else None, **extra)


@router.get("/products", response_model=PageOut(Product))
def list_products(q: str | None = None, category: str | None = None, approval: str | None = None, supplier_id: uuid.UUID | None = None, sort: str | None = None, page: PageArgs = Depends(), c: Ctx = View):
    stmt = select(Product).where(Product.organization_id == c.org_id)
    if q:
        stmt = stmt.where(Product.name.icontains(q, autoescape=True))
    if category:
        stmt = stmt.where(Product.category_id.in_(select(ProductCategory.id).where(ProductCategory.organization_id == c.org_id, ProductCategory.slug == category)))
    if approval:
        stmt = stmt.where(Product.approval == approval)
    if supplier_id:
        stmt = stmt.where(Product.supplier_id == supplier_id)
    return c.page(stmt.order_by(*order(Product, sort, {"name": Product.name, "updated": Product.updated_at}, Product.name)), page.page, page.size, lambda p: _render(c, p))


@router.post("/products", status_code=201, response_model=Out(Product))
def add_product(body: ProductIn, c: Ctx = Edit):
    p = Product(organization_id=c.org_id, synthetic=get_settings().is_demo, **_product(c, body))
    c.db.add(p)
    c.db.flush()
    documents.index_product(c.db, p)
    audit(c.db, c.org_id, c.user.id, "product.create", p)
    c.db.commit()
    return _render(c, p)


@router.get("/products/{pid}", response_model=Out(Product))
def get_product(pid: uuid.UUID, c: Ctx = View):
    p = get_scoped(c.db, Product, pid, c.org_id)
    return _render(c, p, claims=evidence.claims_for(c.db, c.org_id, "product", p.id), variants=[to_dict(v) for v in c.db.scalars(select(ProductVariant).where(ProductVariant.product_id == p.id))],
                   offers=[to_dict(o, company=c.db.get(Company, o.company_id).name) for o in c.db.scalars(select(CompanyOffer).where(CompanyOffer.product_id == p.id))])


@router.patch("/products/{pid}", response_model=Out(Product))
def edit_product(pid: uuid.UUID, body: ProductPatch, c: Ctx = Edit):
    p = get_scoped(c.db, Product, pid, c.org_id, lock=True)
    check_version(p, body.version)
    for k, v in _product(c, body).items():
        setattr(p, k, v)
    p.version += 1
    p.approval, p.approved_by, p.approved_at = "draft", None, None  # changed facts need a new approval
    documents.index_product(c.db, p)
    audit(c.db, c.org_id, c.user.id, "product.edit", p)
    c.db.commit()
    return _render(c, p)


@router.post("/products/{pid}/{action}", response_model=Out(Product))
def decide_product(pid: uuid.UUID, action: Literal["approve", "reject"], c: Ctx = Edit):
    p = get_scoped(c.db, Product, pid, c.org_id)
    p.approval, p.approved_by, p.approved_at = ("approved" if action == "approve" else "rejected"), c.user.id, utcnow()
    audit(c.db, c.org_id, c.user.id, f"product.{action}", p)
    c.db.commit()
    return _render(c, p)


class VariantIn(Body):
    name: str = Field(min_length=1, max_length=200)
    sku: str | None = None
    attributes: dict[str, Attribute] = {}


@router.post("/products/{pid}/variants", status_code=201, response_model=Out(ProductVariant))
def add_variant(pid: uuid.UUID, body: VariantIn, c: Ctx = Edit):
    p = get_scoped(c.db, Product, pid, c.org_id)
    v = ProductVariant(organization_id=c.org_id, product_id=p.id, **body.model_dump())
    c.db.add(v)
    c.db.flush()
    return c.done(v)


class OfferIn(Body):
    company_id: uuid.UUID
    status: Literal["unconfirmed", "confirmed", "withdrawn"] = "unconfirmed"
    unit_price: Decimal | None = Field(None, ge=0, allow_inf_nan=False)
    currency: str | None = None
    unit: str | None = None
    moq: Decimal | None = Field(None, ge=0, allow_inf_nan=False)
    capacity: str | None = None
    lead_time_days: int | None = Field(None, ge=0, le=2000)
    incoterm: str | None = None
    incoterm_place: str | None = None
    certifications: list[str] = []
    valid_until: date | None = None
    disclosure_authorized: bool = False
    notes: str | None = None


def _offer(c: Ctx, body: OfferIn) -> dict:
    get_scoped(c.db, Company, body.company_id, c.org_id)
    if body.currency and body.currency not in CURRENCIES:
        raise ValidationFailed("Unsupported currency", fields={"currency": "Unsupported"})
    if body.unit_price is not None and not body.currency:
        raise ValidationFailed("A price needs a currency", fields={"currency": "Required"})
    if body.incoterm and body.incoterm not in INCLUDED:
        raise ValidationFailed("Unknown Incoterm", fields={"incoterm": "Unknown"})
    return body.model_dump()


@router.post("/products/{pid}/offers", status_code=201, response_model=Out(CompanyOffer))
def add_offer(pid: uuid.UUID, body: OfferIn, c: Ctx = Edit):
    p = get_scoped(c.db, Product, pid, c.org_id)
    o = CompanyOffer(organization_id=c.org_id, product_id=p.id, **_offer(c, body))
    c.db.add(o)
    c.db.flush()
    audit(c.db, c.org_id, c.user.id, "offer.create", o)
    return c.done(o)


@router.put("/offers/{oid}", response_model=Out(CompanyOffer))
def edit_offer(oid: uuid.UUID, body: OfferIn, c: Ctx = Edit):
    o = get_scoped(c.db, CompanyOffer, oid, c.org_id)
    before = to_dict(o)
    for k, v in _offer(c, body).items():
        setattr(o, k, v)
    audit(c.db, c.org_id, c.user.id, "offer.edit", o, detail={"before": before})
    return c.done(o)


# ---- Documents -------------------------------------------------------------------------------------------------------------
@router.get("/documents", response_model=PageOut(Document))
def list_documents(kind: str | None = None, page: PageArgs = Depends(), c: Ctx = View):
    stmt = select(Document).where(Document.organization_id == c.org_id)
    if kind:
        stmt = stmt.where(Document.kind == kind)

    def render(d):
        pending = c.db.scalar(select(func.count()).select_from(ExtractionRow).where(ExtractionRow.document_id == d.id, ExtractionRow.state == "pending"))
        return to_dict(d, company=c.db.get(Company, d.company_id).name if d.company_id else None, pending_rows=pending, available=bool(d.storage_key))
    return c.page(stmt.order_by(Document.created_at.desc()), page.page, page.size, render)


@router.post("/documents", status_code=202, response_model=Out(Document))
def upload(file: UploadFile = File(), kind: str = Form(), use_authorized: bool = Form(False), company_id: uuid.UUID | None = Form(None), rfq_id: uuid.UUID | None = Form(None), c: Ctx = Edit):
    data = file.file.read(get_settings().max_upload_bytes + 1)
    return c.done(documents.upload(c.db, c.org_id, c.user.id, filename=file.filename or "file", data=data, kind=kind, authorized=use_authorized, company_id=company_id, rfq_id=rfq_id, synthetic=get_settings().is_demo))


@router.get("/documents/{did}", response_model=Out(Document))
def get_document(did: uuid.UUID, c: Ctx = View):
    from ..models import DocumentChunk
    d = get_scoped(c.db, Document, did, c.org_id)
    batch = c.db.scalar(select(ImportBatch).where(ImportBatch.document_id == d.id))
    return to_dict(d, available=bool(d.storage_key), company=c.db.get(Company, d.company_id).name if d.company_id else None, import_id=batch.id if batch else None,
                   rows=[to_dict(r) for r in c.db.scalars(select(ExtractionRow).where(ExtractionRow.document_id == d.id).order_by(ExtractionRow.created_at, ExtractionRow.location))],
                   text=[{"location": x.location, "text": x.text} for x in c.db.scalars(select(DocumentChunk).where(DocumentChunk.document_id == d.id).order_by(DocumentChunk.ordinal).limit(20))])


def attachment(data: bytes, name: str, mime: str) -> Response:
    from urllib.parse import quote
    ascii_name = "".join(ch if ch.isascii() and ch not in '"\\' else "_" for ch in name)
    return Response(data, media_type=mime, headers={"Content-Disposition": f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name)}", "Cache-Control": "no-store", "Content-Security-Policy": "sandbox"})


@router.get("/documents/{did}/file")
def download(did: uuid.UUID, c: Ctx = Depends(scoped(P.EXPORT))):
    d = get_scoped(c.db, Document, did, c.org_id)
    if not d.storage_key:
        raise NotFound("The file was removed")
    audit(c.db, c.org_id, c.user.id, "document.download", d)
    c.db.commit()
    return attachment(storage().get(d.storage_key), d.filename, d.mime)


@router.delete("/documents/{did}/file", status_code=204)
def remove_file(did: uuid.UUID, c: Ctx = Edit):
    """Deletes the stored file. Reviewed products and their excerpts stay."""
    d = get_scoped(c.db, Document, did, c.org_id)
    documents.delete_file(c.db, d)
    audit(c.db, c.org_id, c.user.id, "document.file_deleted", d)
    c.done()


class RowReview(Body):
    approve: bool
    corrections: dict[str, Any] | None = None
    product_id: uuid.UUID | None = None


ALLOWED_CORRECTIONS = {"name", "category", "description", "unit", "unit_price", "currency", "moq", "lead_time_days", "incoterm", "incoterm_place", "origin_country", "hs_code", "certifications", "attributes", "capacity"}


@router.post("/extraction-rows/{rid}/review", response_model=Out(ExtractionRow))
def review_row(rid: uuid.UUID, body: RowReview, c: Ctx = Edit):
    from ..services.economics import number
    fix = dict(body.corrections or {})
    if set(fix) - ALLOWED_CORRECTIONS:
        raise ValidationFailed("Unknown field in the corrections")
    for f in ("unit_price", "moq"):
        if f in fix:
            v = number(fix[f], f)
            fix[f] = str(v) if v is not None else None
    if "lead_time_days" in fix and fix["lead_time_days"] not in (None, ""):
        fix["lead_time_days"] = int(number(fix["lead_time_days"], "lead_time_days"))
    if fix.get("currency") and fix["currency"] not in CURRENCIES:
        raise ValidationFailed("Unsupported currency", fields={"currency": "Unsupported"})
    return c.done(documents.review_row(c.db, get_scoped(c.db, ExtractionRow, rid, c.org_id, lock=True), c.user.id, approve=body.approve, corrections=fix, product_id=body.product_id))


# ---- Company list import -----------------------------------------------------------------------------------------------------------
@router.get("/imports/{iid}", response_model=Out(ImportBatch))
def get_import(iid: uuid.UUID, c: Ctx = View):
    b = get_scoped(c.db, ImportBatch, iid, c.org_id)
    rows = c.db.scalars(select(ImportRow).where(ImportRow.import_id == b.id).order_by(ImportRow.row_number).limit(500))
    return to_dict(b, fields=sorted(documents.IMPORT_FIELDS), rows=[to_dict(r) for r in rows])


class MappingIn(Body):
    mapping: dict[str, str]
    project_id: uuid.UUID | None = None


@router.post("/imports/{iid}/validate", response_model=Out(ImportBatch))
def validate_import(iid: uuid.UUID, body: MappingIn, c: Ctx = Edit):
    b = get_scoped(c.db, ImportBatch, iid, c.org_id, lock=True)
    return c.done(documents.validate_import(c.db, b, {k: v for k, v in body.mapping.items() if v}, body.project_id, c.user.id))


@router.post("/imports/{iid}/commit", response_model=Out(ImportBatch))
def commit_import(iid: uuid.UUID, c: Ctx = Edit):
    return c.done(documents.commit_import(c.db, get_scoped(c.db, ImportBatch, iid, c.org_id), c.user.id))
