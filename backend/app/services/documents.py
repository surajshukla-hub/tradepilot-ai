"""Uploads, isolated parsing, reviewed product extraction and mapped company imports."""
from __future__ import annotations

import json
import re
import subprocess
import sys

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.config import get_settings
from ..core.errors import AppError, Conflict, ValidationFailed
from ..db.base import SessionLocal, utcnow
from ..models import (
    Company,
    CompanyOffer,
    Document,
    DocumentChunk,
    ExtractionRow,
    ImportBatch,
    ImportRow,
    Product,
    ProductCategory,
    Project,
    ProjectCompany,
    Rfq,
    Source,
)
from ..providers.llm.rules import CERTS, INCOTERMS, parse_number
from ..providers.storage.local import storage
from . import companies, evidence, jobs
from .common import audit, ensure_task, get_scoped, jsonable, optional_scoped
from .search_index import index
from .textutil import find_country, fold, normalize_country, sha, tokens, valid_email

TYPES = {"pdf": (b"%PDF-", "application/pdf"), "xlsx": (b"PK\x03\x04", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
         "csv": (None, "text/csv"), "txt": (None, "text/plain")}
KINDS = ("catalogue", "company_list", "quote", "other")


def safe_name(name: str) -> str:
    name = re.sub(r"[^\w.\- ()]", "_", (name or "file").replace("\\", "/").rsplit("/", 1)[-1]).strip(". ")
    return name[-150:] or "file"


def upload(db: Session, org_id, actor_id, *, filename: str, data: bytes, kind: str, authorized: bool, company_id=None, rfq_id=None, synthetic=False) -> Document:
    if kind not in KINDS:
        raise ValidationFailed("Unknown document kind")
    if not authorized:
        raise ValidationFailed("Confirm that you are allowed to use this document", "use_not_authorized", fields={"use_authorized": "Required"})
    if not data:
        raise ValidationFailed("The file is empty")
    if len(data) > get_settings().max_upload_bytes:
        raise ValidationFailed("The file is larger than the limit", "too_large")
    name = safe_name(filename)
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext not in TYPES:
        raise ValidationFailed("Supported files: PDF, XLSX, CSV and TXT", "unsupported_type")
    magic, mime = TYPES[ext]
    if (magic and not data.startswith(magic)) or (not magic and (data[:4] in (b"PK\x03\x04", b"%PDF") or data[:2] == b"MZ" or b"\x00" in data[:4000])):
        raise ValidationFailed("The file's content does not match its name", "unsupported_type")
    optional_scoped(db, Company, company_id, org_id)
    optional_scoped(db, Rfq, rfq_id, org_id)
    d = Document(organization_id=org_id, filename=name, kind=kind, mime=mime, size=len(data), sha256=sha(data), storage_key=storage().put("uploads", data), company_id=company_id,
                 rfq_id=rfq_id, use_authorized=True, uploaded_by=actor_id, synthetic=synthetic)
    db.add(d)
    db.flush()
    jobs.enqueue(db, org_id, "document.parse", {"document_id": str(d.id)}, requested_by=actor_id, key=f"parse:{d.id}")
    audit(db, org_id, actor_id, "document.upload", d, detail={"kind": kind, "size": len(data)})
    return d


def _limits() -> None:  # runs in the child before the parser starts
    import resource

    resource.setrlimit(resource.RLIMIT_AS, (1_000_000_000, 1_000_000_000))
    resource.setrlimit(resource.RLIMIT_CPU, (60, 60))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def parse_isolated(ext: str, path) -> dict:
    script = __file__.replace("documents.py", "docparse.py")
    try:
        r = subprocess.run([sys.executable, "-I", script, ext, str(path)], capture_output=True, timeout=90, preexec_fn=_limits,
                           env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}, cwd="/", check=False)
        return json.loads(r.stdout) if r.returncode == 0 else {"state": "failed", "diagnostic": "The file could not be read within the safety limits", "chunks": [], "tables": []}
    except (subprocess.TimeoutExpired, ValueError):
        return {"state": "failed", "diagnostic": "Reading the file took too long", "chunks": [], "tables": []}


@jobs.handler("document.parse")
def parse_job(ctx: jobs.JobContext) -> dict:
    with SessionLocal() as db:
        d = get_scoped(db, Document, ctx.payload["document_id"], ctx.org_id)
        if not d.storage_key:
            raise AppError("The file was deleted", "not_found")
        path, ext = storage().path(d.storage_key), d.filename.rsplit(".", 1)[-1].lower()
    result = parse_isolated(ext, path)
    ctx.check()
    with SessionLocal() as db:
        d = get_scoped(db, Document, ctx.payload["document_id"], ctx.org_id, lock=True)
        if d.parse_state == "parsed":
            return {"state": "parsed", "note": "already parsed"}
        d.parse_state, d.diagnostic = result["state"], result["diagnostic"]
        for i, c in enumerate(result["chunks"]):
            db.add(DocumentChunk(organization_id=d.organization_id, document_id=d.id, ordinal=i, location=c["location"], text=c["text"]))
            index(db, d.organization_id, "document", d.id, part=str(i), title=f"{d.filename}, {c['location']}", body=c["text"], link=f"/catalogue/{d.id}", company_id=d.company_id)
        n = 0
        if d.kind == "catalogue" and result["state"] == "parsed":
            n = _propose_products(db, d, result)
        if d.kind == "company_list" and result["state"] == "parsed":
            n = _start_import(db, d, result, ctx.requested_by)
        db.commit()
        return {"state": d.parse_state, "rows": n}


# ---- Catalogue extraction -------------------------------------------------------------------------------------------
COLUMNS = {
    "name": ["product", "product name", "item", "article", "termek", "produkt", "artikel"], "category": ["category", "type", "kategoria", "kategorie"],
    "description": ["description", "leiras", "beschreibung"], "unit_price": ["price", "unit price", "fob price", "indicative price", "ar", "preis"], "currency": ["currency", "penznem", "wahrung"],
    "unit": ["unit", "uom", "egyseg", "einheit"], "moq": ["moq", "minimum order", "minimum order quantity", "min order"], "lead_time_days": ["lead time", "lead time (days)", "lead time days", "delivery days"],
    "incoterm": ["incoterm", "terms", "delivery term"], "certifications": ["certification", "certifications", "certificate", "certificates"], "origin_country": ["origin", "country of origin"],
    "hs_code": ["hs code", "hs", "commodity code"], "capacity": ["capacity", "monthly capacity"], "sku": ["sku", "article no", "item code", "code"],
}


def _field(header: str) -> str | None:
    h = fold(header).strip()
    return next((f for f, names in COLUMNS.items() if h in names), None)


def _category(cats: list[ProductCategory], *texts: str) -> str | None:
    words = " " + " ".join(tokens(" ".join(t or "" for t in texts))) + " "
    for c in cats:
        for k in [c.name, c.slug.replace("-", " "), *c.keywords]:
            key = " ".join(tokens(k))
            if key and (f" {key} " in words or f" {key}s " in words):
                return c.slug
    return None


def normalize_product(cells: dict[str, str], cats: list[ProductCategory]) -> tuple[dict, list[dict]]:
    p: dict = {"attributes": {}, "certifications": []}
    issues: list[dict] = []
    for header, value in cells.items():
        value = (value or "").strip()
        if not value or fold(value) in ("-", "n/a", "na", "tbd", "on request", "unknown"):
            if value:
                issues.append({"field": header, "level": "info", "message": f"'{value}' is kept as unknown"})
            continue
        f = _field(header)
        if f in ("unit_price", "moq", "lead_time_days"):
            m = re.search(r"\d[\d.,  ]*", value)
            number = parse_number(m.group(0).strip()) if m else None
            if number is None or number.startswith("-") or value.lstrip().startswith("-"):
                issues.append({"field": f, "level": "warning", "message": f"'{value}' is not a usable number; left unknown"})
            else:
                p[f] = number if f != "lead_time_days" else int(float(number))
                symbol = re.search(r"\b(EUR|USD|INR|GBP|HUF)\b|[€$£₹]", value)
                if f == "unit_price" and symbol:
                    p.setdefault("currency", {"€": "EUR", "£": "GBP", "₹": "INR"}.get(symbol.group(0), symbol.group(0)))
        elif f == "currency":
            if re.fullmatch(r"[A-Za-z]{3}", value):
                p["currency"] = value.upper()
            else:
                issues.append({"field": "currency", "level": "warning", "message": f"'{value}' is not a currency code"})
        elif f == "certifications":
            found = [c for c, pat in CERTS.items() if re.search(pat, value, re.I)]
            p["certifications"] = found or [value[:80]]
            issues.append({"field": "certifications", "level": "warning", "message": "Certification is a supplier claim. Ask for the document."})
        elif f == "origin_country":
            hit = normalize_country(value) or (find_country(value) or [None])[0]
            p["origin_country"] = hit
        elif f == "incoterm":
            m = re.search(rf"\b({INCOTERMS})\b\s*(.*)", value)
            if m:
                p["incoterm"], p["incoterm_place"] = m.group(1), m.group(2).strip() or None
            else:
                issues.append({"field": "incoterm", "level": "warning", "message": f"'{value}' is not a known Incoterm"})
        elif f:
            p[f] = value
        else:
            p["attributes"][header.strip()] = {"value": value, "unit": None}
    slug = _category(cats, p.get("category", ""), p.get("name", ""), p.get("description", ""))
    p["category"] = slug
    if not p.get("name"):
        issues.append({"field": "name", "level": "error", "message": "The product has no name"})
    if not slug:
        issues.append({"field": "category", "level": "warning", "message": "No matching category; choose one or create it"})
    if p.get("unit_price") and not p.get("currency"):
        issues.append({"field": "currency", "level": "warning", "message": "The price has no currency"})
    for f in ("unit_price", "moq"):
        if f not in p:
            issues.append({"field": f, "level": "info", "message": "Not stated"})
    return p, issues


def _propose_products(db: Session, d: Document, result: dict) -> int:
    cats = list(db.scalars(select(ProductCategory).where(ProductCategory.organization_id == d.organization_id)))
    rows = [(r["location"], r["cells"]) for t in result["tables"] if any(_field(h) == "name" for h in t["header"]) for r in t["rows"]]
    if not rows:  # fall back to "Product: ... / Key: value" text blocks
        for c in result["chunks"]:
            for i, block in enumerate(re.split(r"(?mi)^(?=product\s*:)", c["text"])):
                pairs = dict(re.findall(r"(?m)^([A-Za-z][A-Za-z ()]{1,40}):\s*(.+)$", block))
                if any(_field(k) == "name" for k in pairs):
                    rows.append((f"{c['location']}, block {i}", pairs))
    for loc, cells in rows[:1000]:
        proposed, issues = normalize_product(cells, cats)
        db.add(ExtractionRow(organization_id=d.organization_id, document_id=d.id, location=loc, raw=cells, proposed=proposed, issues=issues))
    if rows:
        ensure_task(db, d.organization_id, title=f"Review {len(rows)} extracted products from {d.filename}", kind="review-extraction", dedupe_key=f"extract:{d.id}", subject=d)
    else:
        d.diagnostic = "No product table was recognised. The text is searchable; add products by hand."
    return len(rows)


def document_source(db: Session, d: Document) -> Source:
    s = db.scalar(select(Source).where(Source.document_id == d.id))
    if s is None:
        s = Source(organization_id=d.organization_id, kind="document", title=d.filename, content_hash=d.sha256, retrieved_at=d.created_at or utcnow(), adapter="upload", document_id=d.id, synthetic=d.synthetic)
        db.add(s)
        db.flush()
    return s


def review_row(db: Session, row: ExtractionRow, actor_id, *, approve: bool, corrections: dict | None, product_id=None) -> ExtractionRow:
    if row.state != "pending":
        raise Conflict("This row was already reviewed", "invalid_transition")
    d = db.get(Document, row.document_id)
    row.reviewed_by = actor_id
    if not approve:
        row.state = "rejected"
        audit(db, row.organization_id, actor_id, "extraction.reject", row)
        return row
    p = {**row.proposed, **(corrections or {})}
    if not p.get("name"):
        raise ValidationFailed("The product needs a name", fields={"name": "Required"})
    cat = db.scalar(select(ProductCategory).where(ProductCategory.organization_id == row.organization_id, ProductCategory.slug == p.get("category")))
    if cat is None:
        raise ValidationFailed("Choose a category", fields={"category": "Required"})
    existing = optional_scoped(db, Product, product_id, row.organization_id)
    product = existing or Product(organization_id=row.organization_id, name=p["name"])
    product.name, product.category_id, product.description = p["name"], cat.id, p.get("description")
    product.attributes = {**(product.attributes or {}), **p.get("attributes", {})}
    product.unit, product.origin_country, product.hs_code = p.get("unit"), p.get("origin_country"), p.get("hs_code")
    product.supplier_id, product.document_id, product.source_location = d.company_id, d.id, row.location
    product.approval, product.approved_by, product.approved_at, product.synthetic = "approved", actor_id, utcnow(), d.synthetic
    db.add(product)
    db.flush()
    source = document_source(db, d)
    text = "; ".join(f"{k}: {v}" for k, v in row.raw.items() if v)
    item = evidence.add_evidence(db, row.organization_id, source, text, row.location, company_id=d.company_id, link=f"/catalogue/{d.id}")
    for field in ("moq", "unit_price", "lead_time_days"):
        if p.get(field) is not None:
            evidence.record_claim(db, row.organization_id, "product", product.id, field, str(p[field]), state="company-reported", evidence=[item], confidence=0.8, method="document-table",
                                  original_text=text[:300], unit=p.get("currency") if field == "unit_price" else p.get("unit"))
    for cert in p.get("certifications") or []:
        evidence.record_claim(db, row.organization_id, "product", product.id, "certification", cert, state="company-reported", evidence=[item], confidence=0.5, method="document-table", original_text=text[:300])
    if d.company_id:
        db.add(CompanyOffer(organization_id=row.organization_id, company_id=d.company_id, product_id=product.id, unit_price=p.get("unit_price"), currency=p.get("currency"), unit=p.get("unit"),
                            moq=p.get("moq"), lead_time_days=p.get("lead_time_days"), incoterm=p.get("incoterm"), incoterm_place=p.get("incoterm_place"), capacity=p.get("capacity"),
                            certifications=p.get("certifications") or [], source_id=source.id))
    index_product(db, product, cat.name)
    row.state, row.product_id, row.proposed = "approved", product.id, jsonable(p)
    audit(db, row.organization_id, actor_id, "extraction.approve", row, detail={"product": product.id, "corrections": sorted(corrections or {})})
    return row


def index_product(db: Session, p: Product, category: str | None = None) -> None:
    attrs = "; ".join(f"{k}: {v.get('value') if isinstance(v, dict) else v}" for k, v in (p.attributes or {}).items())
    index(db, p.organization_id, "product", p.id, title=p.name, body=" ".join(filter(None, [category, p.description, attrs, p.origin_country])), link=f"/products/{p.id}", company_id=p.supplier_id)


# ---- Company list import --------------------------------------------------------------------------------------------
IMPORT_FIELDS = {
    "name": ["company", "company name", "name", "cegnev", "firma", "organisation", "organization"], "website": ["website", "web", "url", "homepage", "honlap", "domain"], "country": ["country", "orszag", "land"],
    "city": ["city", "town", "varos", "ort", "stadt"], "registration_id": ["registration", "registration number", "reg no", "cegjegyzekszam"], "role": ["role", "type", "buyer/supplier"], "business_type": ["business type", "segment", "channel"],
    "email": ["email", "e-mail", "mail", "contact email"], "phone": ["phone", "telephone", "tel", "telefon"], "categories": ["products", "product category", "category", "termekek", "produkte"], "notes": ["notes", "comment", "remarks", "megjegyzes"],
    "relationship": ["relationship", "relation", "kapcsolat"],
}


def _start_import(db: Session, d: Document, result: dict, actor_id) -> int:
    if not result["tables"]:
        d.diagnostic = "No table with a header row was found"
        return 0
    t = result["tables"][0]
    mapping: dict[str, str] = {}
    for f, names in IMPORT_FIELDS.items():
        col = next((h for h in t["header"] if fold(h).strip() in names and h not in mapping.values()), None)
        if col:
            mapping[f] = col
    b = ImportBatch(organization_id=d.organization_id, document_id=d.id, columns=t["header"], mapping=mapping, created_by=actor_id, summary={"rows": len(t["rows"])})
    db.add(b)
    db.flush()
    for i, r in enumerate(t["rows"], 1):
        db.add(ImportRow(import_id=b.id, row_number=i, raw={**r["cells"], "__location": r["location"]}))
    return len(t["rows"])


def validate_import(db: Session, b: ImportBatch, mapping: dict, project_id, actor_id) -> ImportBatch:
    """Dry run: shows what would happen to each row and changes no company."""
    if b.state == "committed":
        raise Conflict("This import was already committed", "invalid_transition")
    if set(mapping) - set(IMPORT_FIELDS) or set(mapping.values()) - set(b.columns):
        raise ValidationFailed("The mapping refers to an unknown field or column")
    if "name" not in mapping:
        raise ValidationFailed("Choose the column that holds the company name", fields={"name": "Required"})
    optional_scoped(db, Project, project_id, b.organization_id)
    b.mapping, b.project_id = mapping, project_id
    cats = list(db.scalars(select(ProductCategory).where(ProductCategory.organization_id == b.organization_id)))
    counts, seen = {"create": 0, "duplicate": 0, "reject": 0}, {}  # type: ignore[var-annotated]
    for row in db.scalars(select(ImportRow).where(ImportRow.import_id == b.id).order_by(ImportRow.row_number)):
        n = {f: (row.raw.get(col) or "").strip() or None for f, col in mapping.items()}
        issues = []
        if not n.get("name"):
            issues.append({"field": "name", "level": "error", "message": "Company name is missing"})
        if n.get("country"):
            code = normalize_country(n["country"])
            if not code:
                issues.append({"field": "country", "level": "warning", "message": f"Country '{n['country']}' was not recognised; left unknown"})
            n["country"] = code
        if n.get("website"):
            from .textutil import normalize_url
            try:
                n["website"] = normalize_url(n["website"])
            except AppError:
                issues.append({"field": "website", "level": "warning", "message": "The website address is not valid; left out"})
                n["website"] = None
        if n.get("email") and not valid_email(n["email"]):
            issues.append({"field": "email", "level": "warning", "message": "The email address is not valid; left out"})
            n["email"] = None
        if n.get("role"):
            low = fold(n["role"])
            n["role"] = "both" if "both" in low else "buyer" if re.search("buy|import|customer|vevo|kunde", low) else "supplier" if re.search("suppl|manufact|export|besz|lieferant", low) else None
        if n.get("categories"):
            slug = _category(cats, n["categories"])
            if not slug:
                issues.append({"field": "categories", "level": "info", "message": "No matching product category"})
            n["categories"] = slug
        row.company_id, action = None, "reject"
        if not any(i["level"] == "error" for i in issues):
            from .textutil import domain_of, normalize_name
            key = (domain_of(n["website"]) if n.get("website") else None, normalize_name(n["name"]), n.get("country"))
            found = companies.find_exact(db, b.organization_id, name=n["name"], domain=key[0], country=n.get("country"), registration_id=n.get("registration_id"))
            action = "duplicate" if found or key in seen else "create"
            if found:
                row.company_id = found.id
                issues.append({"field": "name", "level": "info", "message": f"Matches the existing record {found.name}; it will be linked, not overwritten"})
            elif key in seen:
                issues.append({"field": "name", "level": "info", "message": f"Repeats row {seen[key]}"})
            seen.setdefault(key, row.row_number)
        row.normalized, row.issues, row.action = n, issues, action
        counts[action] += 1
    b.state, b.summary = "validated", {**counts, "rows": sum(counts.values())}
    audit(db, b.organization_id, actor_id, "import.validate", b, detail=counts)
    return b


def commit_import(db: Session, b: ImportBatch, actor_id) -> ImportBatch:
    db.refresh(b, with_for_update=True)
    if b.state != "validated":
        raise Conflict("Validate the import first", "invalid_transition")
    d = db.get(Document, b.document_id)
    source = document_source(db, d)
    done = {"created": 0, "linked": 0, "rejected": 0}
    for row in db.scalars(select(ImportRow).where(ImportRow.import_id == b.id).order_by(ImportRow.row_number)):
        if row.action == "reject":
            done["rejected"] += 1
            continue
        n = row.normalized
        c, created = companies.create_or_get(db, b.organization_id, name=n["name"], website=n.get("website"), country=n.get("country"), city=n.get("city"), registration_id=n.get("registration_id"),
                                             origin="import", synthetic=d.synthetic)
        text = "; ".join(f"{k}: {v}" for k, v in row.raw.items() if v and k != "__location" and v != n.get("email"))
        item = evidence.add_evidence(db, b.organization_id, source, text, row.raw.get("__location"), company_id=c.id)
        for field, claim in (("country", "country"), ("role", "role"), ("business_type", "business_type"), ("categories", "product_category")):
            if n.get(field):
                has_better = any(x["field"] == claim and x["state"] != "unknown" for x in evidence.claims_for(db, b.organization_id, "company", c.id)) and claim != "product_category"
                if not has_better:
                    evidence.record_claim(db, b.organization_id, "company", c.id, claim, n[field], state="user-entered assumption", evidence=[item], confidence=0.6, method="import", reviewer_id=actor_id)
        companies.refresh_from_claims(db, b.organization_id, c.id)
        if n.get("email"):
            try:
                companies.add_channel(db, b.organization_id, c, kind="email", address=n["email"], context=f"Imported from {d.filename}, {row.raw.get('__location')}", source_id=source.id)
            except Conflict as exc:  # erased after a privacy request: stays erased
                row.issues = [*row.issues, {"field": "email", "level": "warning", "message": exc.message}]
        if n.get("relationship") or n.get("notes"):
            from ..models import Note
            db.add(Note(organization_id=b.organization_id, subject_type="company", subject_id=c.id, author_id=actor_id, body="; ".join(filter(None, [n.get("relationship"), n.get("notes")]))[:4000]))
        if b.project_id and not db.scalar(select(ProjectCompany.id).where(ProjectCompany.project_id == b.project_id, ProjectCompany.company_id == c.id)):
            db.add(ProjectCompany(organization_id=b.organization_id, project_id=b.project_id, company_id=c.id))
            db.flush()
        if b.project_id:
            from .assessment import assess
            assess(db, db.get(Project, b.project_id), c)
        row.company_id = c.id
        done["created" if created else "linked"] += 1
    b.state, b.summary = "committed", {**b.summary, **done}
    audit(db, b.organization_id, actor_id, "import.commit", b, detail=done)
    return b


def delete_file(db: Session, d: Document) -> None:
    storage().delete(d.storage_key)
    d.storage_key = None
