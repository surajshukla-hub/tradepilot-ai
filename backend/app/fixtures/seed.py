"""Synthetic demo workspace. Refuses to run outside demo mode and never overwrites an existing one."""
from __future__ import annotations

import secrets
from datetime import date, timedelta

from sqlalchemy import select

from ..core.config import get_settings
from ..core.security import hash_password
from ..db.base import SessionLocal, utcnow
from ..models import (
    ApprovedClaim,
    ContactPolicy,
    CostScenario,
    ExchangeRate,
    Mailbox,
    Membership,
    Organization,
    ProductCategory,
    Project,
    ScoringPolicy,
    SendingIdentity,
    User,
    Workspace,
)
from ..services import projects, suppression
from ..services.economics import SYNTHETIC_FIXTURE
from ..services.scoring import DEFAULT_WEIGHTS
from ..services.search_index import index

CATEGORIES = [
    ("Home textiles", "home-textiles", ["bed linen", "kitchen towel", "towel", "table linen", "home textile", "lakástextil", "ágynemű", "Heimtextilien", "Bettwäsche"], ["Material", "Size", "Weight", "Colour", "Weave"]),
    ("Jute and packaging", "jute-packaging", ["jute", "jute bag", "hessian", "cotton bag", "tote bag", "Verpackungen aus Naturfasern", "jutebeutel"], ["Material", "Dimensions", "Load", "Print"]),
    ("Leather goods", "leather-goods", ["leather", "leather bag", "wallet", "leather belt", "Lederwaren"], ["Leather type", "Dimensions", "Finish", "Hardware"]),
]
USERS = [("owner@demo.example.invalid", "Demo Owner", ["owner"]), ("researcher@demo.example.invalid", "Demo Researcher", ["researcher"]),
         ("reviewer@demo.example.invalid", "Demo Reviewer", ["reviewer"]), ("viewer@demo.example.invalid", "Demo Viewer", ["viewer"])]


def add_categories(db, org_id) -> None:
    for name, slug, keywords, attrs in CATEGORIES:
        db.add(ProductCategory(organization_id=org_id, name=name, slug=slug, keywords=keywords, attribute_names=attrs))


def seed(password: str | None = None, quiet: bool = False) -> dict:
    s = get_settings()
    if not s.is_demo:
        raise SystemExit("The demo data can only be loaded with TP_APP_MODE=demo")
    with SessionLocal() as db:
        if db.scalar(select(User.id).limit(1)):
            if not quiet:
                print("The demo workspace already exists; nothing was changed.")
            return {}
        password = password or s.demo_password or secrets.token_urlsafe(12)
        w = Workspace(name="Demo workspace (synthetic)")
        db.add(w)
        db.flush()
        users = [User(workspace_id=w.id, email=e, display_name=n, password_hash=hash_password(password), is_workspace_admin="owner" in r) for e, n, r in USERS]
        org = Organization(workspace_id=w.id, display_name="Example Trade Company", legal_name="Example Trade Company (fictional)", country="HU", address="1 Example Street, Budapest, Hungary (fictional)", website="https://exampletrade.example.invalid",
                           brand_voice="Plain, polite and concise", product_scope=["home-textiles", "jute-packaging", "leather-goods"], business_model="Sourcing coordination", approved_description="Fictional company used for demonstration.",
                           privacy_notice="We use your published business address only for this inquiry. Privacy information: https://exampletrade.example.invalid/privacy", synthetic=True, settings={})
        other = Organization(workspace_id=w.id, display_name="Second Example Organization", country="IN", synthetic=True, settings={})
        db.add_all([*users, org, other])
        db.flush()
        for u, (_, _, roles) in zip(users, USERS, strict=True):
            db.add(Membership(user_id=u.id, organization_id=org.id, roles=roles))
        db.add(Membership(user_id=users[0].id, organization_id=other.id, roles=["owner"]))
        owner, today = users[0], date.today()
        for o in (org, other):
            db.add(ScoringPolicy(organization_id=o.id, name="Default", version=1, weights=DEFAULT_WEIGHTS))
            add_categories(db, o.id)
        box = Mailbox(organization_id=org.id, name="Demo mailbox", adapter="fake", enabled=True, status="ok", daily_cap=20)
        db.add_all([box, Mailbox(organization_id=other.id, name="Demo mailbox", adapter="fake", enabled=True, status="ok")])
        db.flush()
        db.add(SendingIdentity(organization_id=org.id, display_name="Example Trade Company", from_address="trade@exampletrade.example.invalid", reply_to="trade@exampletrade.example.invalid", mailbox_id=box.id, status="verified", verified_by=owner.id, verified_at=utcnow(),
                               signature="Kind regards,\nDemo Owner\nExample Trade Company (fictional)\n1 Example Street, Budapest, Hungary"))
        claim = ApprovedClaim(organization_id=org.id, wording="We coordinate sourcing between suppliers and trade buyers.", category="business", evidence_note="Synthetic: confirmed by the demo owner", status="approved", approved_by=owner.id, approved_at=utcnow(), effective_from=today)
        db.add_all([claim, ApprovedClaim(organization_id=org.id, wording="We have 15 years of experience in textiles.", category="experience", evidence_note=None, status="draft")])
        db.flush()
        index(db, org.id, "approved_claim", claim.id, title="Approved claim", body=claim.wording, link="/settings/claims")
        db.add(ContactPolicy(organization_id=org.id, name="Demo contact policy", version=1, state="active", jurisdictions=["HU", "AT", "RO", "IN"], recipient_types=["organizational"], purposes=["buyer_inquiry", "supplier_inquiry", "product_offer", "rfq", "reply"],
                             rules_text="SYNTHETIC. Demonstrates the approval steps with invented recipients. It states no law and cannot be used for real messages.", references=["Demonstration only"], max_followups=1, effective_from=today, review_due=today + timedelta(days=365), approved_by=owner.id, approved_at=utcnow(), synthetic=True))
        db.add(ContactPolicy(organization_id=org.id, name="Expired demo policy", version=1, state="active", jurisdictions=["DE"], recipient_types=["organizational"], purposes=["buyer_inquiry"], rules_text="SYNTHETIC. Shows that an expired policy blocks messages.", references=["Demonstration only"],
                             effective_from=today - timedelta(days=400), review_due=today - timedelta(days=30), approved_by=owner.id, approved_at=utcnow() - timedelta(days=400), synthetic=True))
        for src, rate in (("USD", "0.90"), ("INR", "0.011"), ("HUF", "0.0025")):
            db.add(ExchangeRate(organization_id=org.id, from_currency=src, to_currency="EUR", rate=rate, rate_date=today, source="Synthetic demo rate"))
        db.add(CostScenario(organization_id=org.id, name="Synthetic landed-cost example", inputs=SYNTHETIC_FIXTURE, synthetic=True, created_by=owner.id))
        db.flush()
        suppression.suppress(db, org.id, scope="address", value="purchasing@marosretail.example.invalid", source="opt-out", reason="Synthetic earlier opt-out", actor_id=owner.id)
        limits = projects.Limits().clamped()
        for title, mode, criteria in (
            ("Home-textile buyers in Hungary and Austria", "buyer-first", {"categories": ["home-textiles"], "countries": ["HU", "AT"], "languages": ["en", "hu", "de"], "target_role": "buyer", "business_types": ["wholesaler", "distributor", "importer"], "keywords": ["kitchen towels", "bed linen"]}),
            ("Jute packaging suppliers in India", "exploration", {"categories": ["jute-packaging"], "countries": ["IN"], "languages": ["en"], "target_role": "supplier", "business_types": ["manufacturer", "exporter"]})):
            projects.create(db, org.id, owner.id, {"title": title, "mode": mode, "objective": "Synthetic sample project. Propose a plan, approve it and start a run.", "criteria": projects.Criteria(**criteria).model_dump(), "limits": limits})
        db.commit()
        assert db.scalar(select(Project.id).limit(1))
        if not quiet:
            print("Synthetic demo workspace created.\n  Sign in as: " + ", ".join(e for e, _, _ in USERS) + ("\n  Password: the value of TP_DEMO_PASSWORD" if s.demo_password else f"\n  Password (shown once): {password}"))
        return {"organization_id": org.id, "other_id": other.id, "password": password}
