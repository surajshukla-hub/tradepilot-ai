"""Adds a larger synthetic dataset for performance checks. Demo mode only."""
from __future__ import annotations

import random

from sqlalchemy import select

from ..core.config import get_settings
from ..db.base import SessionLocal, utcnow
from ..models import Organization, Project, Source
from ..services import companies, crm, evidence
from ..services.assessment import assess
from ..services.textutil import sha

A = ["Alfa", "Borostyan", "Csillag", "Duna", "Erdo", "Folyo", "Gerle", "Harmat", "Ibolya", "Jazmin", "Korall", "Liget", "Mandula", "Narancs", "Orgona", "Patak", "Rezeda", "Sziget", "Tulipan", "Viola"]
B = ["Textil", "Trade", "Import", "Handel", "Casa", "Home", "Weave", "Pack", "Depot", "Union", "Center", "Partner", "Market", "Line", "Works"]


def load(n: int = 600) -> dict:
    if not get_settings().is_demo:
        raise SystemExit("Test data can only be loaded in demo mode")
    rng, made, claims = random.Random(7), 0, 0
    with SessionLocal() as db:
        org = db.scalar(select(Organization).where(Organization.display_name == "Example Trade Company"))
        project = db.scalar(select(Project).where(Project.organization_id == org.id, Project.title.like("Home-textile%")))
        for i in range(n):
            name, country = f"{rng.choice(A)} {rng.choice(B)} {i} Kft", rng.choice(["HU", "AT", "DE", "RO", "IN"])
            url = f"https://load{i}.example.invalid/"
            c, created = companies.create_or_get(db, org.id, name=name, website=url, country=country, origin="research", synthetic=True)
            if not created:
                continue
            made += 1
            s = Source(organization_id=org.id, kind="web", url=url, url_hash=sha(url), title=name, content_hash=sha(name), retrieved_at=utcnow(), adapter="fixture", synthetic=True)
            db.add(s)
            db.flush()
            facts = [("country", country), ("role", rng.choice(["buyer", "buyer", "supplier", "both"])), ("business_type", rng.choice(["wholesaler", "distributor", "importer", "manufacturer"])),
                     ("product_category", "home-textiles"), ("product_category", rng.choice(["jute-packaging", "leather-goods"])), ("description", f"{name} trades home textiles, towels and bed linen."), ("name", name), ("moq", str(rng.choice([100, 500, 1000, 3000])))]
            for field, value in facts:
                e = evidence.add_evidence(db, org.id, s, f"{name}: {field} {value}", field, company_id=c.id)
                evidence.record_claim(db, org.id, "company", c.id, field, value, state="company-reported", evidence=[e], confidence=0.7, method="load-test")
                claims += 1
            companies.refresh_from_claims(db, org.id, c.id)
            companies.add_channel(db, org.id, c, kind="email", address=f"info@load{i}.example.invalid", context="Contact")
            assess(db, project, c)
            if i % 4 == 0:
                crm.create(db, org.id, None, title=f"{name} deal", parties=[{"company_id": c.id}], stage="qualified")
            if i % 50 == 49:
                db.commit()
        db.commit()
    return {"companies": made, "claims": claims}
