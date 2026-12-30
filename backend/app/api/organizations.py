"""Organizations, identities, approved claims, integrations, policies, suppression, privacy, audit."""
from __future__ import annotations

import uuid
from datetime import date
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Response
from pydantic import Field
from sqlalchemy import select

from ..core import permissions as P
from ..core.config import SECRET_REF, get_settings, resolve_secret
from ..core.errors import Conflict, Forbidden, ValidationFailed
from ..db.base import utcnow
from ..models import (
    ApprovedClaim,
    AuditEvent,
    ContactPolicy,
    Mailbox,
    Membership,
    Organization,
    PrivacyRequest,
    ProviderConfig,
    ScoringPolicy,
    SendingIdentity,
    Suppression,
    User,
)
from ..services import campaigns, integrations, jobs, mailboxes, policy, privacy, scoring, suppression
from ..services.common import audit, check_version, get_scoped, optional_scoped, set_state, to_dict
from ..services.schedules import zone
from ..services.search_index import index, unindex
from ..services.textutil import normalize_country, valid_email
from .deps import Body, Ctx, Identity, ListOut, Out, PageArgs, PageOut, current_user, scoped

router = APIRouter(tags=["organization"])
Admin = Depends(scoped(P.ADMIN))
View = Depends(scoped(P.VIEW))


class OrgIn(Body):
    display_name: str = Field(min_length=2, max_length=200)
    legal_name: str | None = None
    country: str | None = None
    address: str | None = None
    website: str | None = None
    registration_id: str | None = None
    vat_id: str | None = None
    contact_channels: list[str] = []
    brand_voice: str | None = None
    default_language: Literal["en", "hu", "de"] = "en"
    timezone: str = "Europe/Budapest"
    product_scope: list[str] = []
    business_model: str | None = None
    approved_description: str | None = None
    privacy_notice: str | None = None
    signature: str | None = None


class OrgPatch(OrgIn):
    display_name: str | None = Field(None, min_length=2, max_length=200)  # type: ignore[assignment]
    status: Literal["active", "disabled"] | None = None
    version: int | None = None


class OrgSettings(Body):
    external_ai_allowed: bool | None = None
    stale_source_days: int | None = Field(None, ge=1, le=3650)
    daily_caps: dict[Literal["queries", "pages", "ai_requests", "ai_tokens", "outbound"], int] | None = None
    retention: dict[Literal["inbound_body_days", "search_cache_days", "finished_job_days", "rejected_lead_contact_days", "notification_days"], int] | None = None
    ai_prices: dict[str, dict[str, Any]] | None = None


def _org_values(body: OrgIn) -> dict:
    data = body.model_dump(exclude_unset=True, exclude={"version"})
    if data.get("timezone"):
        zone(data["timezone"])
    if data.get("country"):
        data["country"] = normalize_country(data["country"]) or data["country"]
    return data


@router.get("/organizations", response_model=ListOut(Organization))
def list_orgs(ident: Identity = Depends(current_user)):
    return [to_dict(o) for o in ident.db.scalars(select(Organization).join(Membership, Membership.organization_id == Organization.id).where(Membership.user_id == ident.user.id).order_by(Organization.created_at))]


@router.post("/organizations", status_code=201, response_model=Out(Organization))
def create_org(body: OrgIn, ident: Identity = Depends(current_user)):
    if not ident.user.is_workspace_admin:
        raise Forbidden("Only the workspace owner can add an organization")
    o = Organization(workspace_id=ident.user.workspace_id, synthetic=get_settings().is_demo, **_org_values(body))
    ident.db.add(o)
    ident.db.flush()
    ident.db.add(Membership(user_id=ident.user.id, organization_id=o.id, roles=["owner"]))
    ident.db.add(ScoringPolicy(organization_id=o.id, name="Default", version=1, weights=scoring.DEFAULT_WEIGHTS))
    if get_settings().is_demo:
        ident.db.add(Mailbox(organization_id=o.id, name="Demo mailbox", adapter="fake", enabled=True, status="ok"))
    audit(ident.db, o.id, ident.user.id, "organization.create", o)
    ident.db.commit()
    return to_dict(o)


@router.get("/organization", response_model=Out(Organization))
def get_org(c: Ctx = View):
    hide = set() if P.ADMIN in c.permissions else {"settings", "registration_id", "vat_id"}
    return to_dict(c.org, exclude=hide)


@router.patch("/organization", response_model=Out(Organization))
def patch_org(body: OrgPatch, c: Ctx = Admin):
    check_version(c.org, body.version)
    data = _org_values(body)
    before = {k: getattr(c.org, k) for k in data}
    for k, v in data.items():
        if v is not None or k not in ("display_name", "status", "timezone", "default_language"):
            setattr(c.org, k, v)
    c.org.version += 1
    audit(c.db, c.org_id, c.user.id, "organization.update", c.org, detail={"before": before, "after": data})
    return c.done(c.org)


@router.patch("/organization/settings", response_model=Out(Organization))
def patch_settings(body: OrgSettings, c: Ctx = Admin):
    data = body.model_dump(exclude_none=True)
    for group in ("daily_caps", "retention"):
        if any(v < 0 or v > 100_000_000 for v in data.get(group, {}).values()):
            raise ValidationFailed("Limits must be zero or more")
    for model, price in data.get("ai_prices", {}).items():
        from ..services.economics import number
        if number(price.get("input"), f"{model} input") is None or number(price.get("output"), f"{model} output") is None:
            raise ValidationFailed("Enter the input and output price per million tokens as text")
    before = c.org.settings
    c.org.settings = {**before, **{k: {**before.get(k, {}), **v} if isinstance(v, dict) and k != "ai_prices" else v for k, v in data.items()}}
    audit(c.db, c.org_id, c.user.id, "organization.settings", c.org, detail={"before": before, "after": c.org.settings})
    return c.done(c.org)


# ---- Approved claims ------------------------------------------------------------------------------------------------
class ClaimIn(Body):
    wording: str = Field(min_length=5, max_length=500)
    category: str = "general"
    evidence_note: str | None = None
    purposes: list[Literal["buyer_inquiry", "supplier_inquiry", "product_offer", "rfq", "reply"]] = []
    effective_from: date | None = None
    expires_on: date | None = None


@router.get("/approved-claims", response_model=ListOut(ApprovedClaim))
def claims(c: Ctx = View):
    return [to_dict(x) for x in c.db.scalars(select(ApprovedClaim).where(ApprovedClaim.organization_id == c.org_id).order_by(ApprovedClaim.created_at))]


@router.post("/approved-claims", status_code=201, response_model=Out(ApprovedClaim))
def add_claim(body: ClaimIn, c: Ctx = Admin):
    x = ApprovedClaim(organization_id=c.org_id, **body.model_dump())
    c.db.add(x)
    c.db.flush()
    audit(c.db, c.org_id, c.user.id, "claim.create", x)
    return c.done(x)


@router.patch("/approved-claims/{claim_id}", response_model=Out(ApprovedClaim))
def edit_claim(claim_id: uuid.UUID, body: ClaimIn, c: Ctx = Admin):
    """Any edit returns the claim to draft and raises its revision, which voids approvals of drafts that use it."""
    x = get_scoped(c.db, ApprovedClaim, claim_id, c.org_id)
    before = to_dict(x)
    for k, v in body.model_dump().items():
        setattr(x, k, v)
    x.status, x.revision, x.approved_by, x.approved_at = "draft", x.revision + 1, None, None
    unindex(c.db, "approved_claim", x.id)
    audit(c.db, c.org_id, c.user.id, "claim.edit", x, detail={"before": before})
    return c.done(x)


@router.post("/approved-claims/{claim_id}/{action}", response_model=Out(ApprovedClaim))
def decide_claim(claim_id: uuid.UUID, action: Literal["approve", "revoke"], c: Ctx = Admin):
    x = get_scoped(c.db, ApprovedClaim, claim_id, c.org_id)
    if action == "approve":
        if not (x.evidence_note or "").strip():
            raise ValidationFailed("Record how this statement was verified before approving it", fields={"evidence_note": "Required"})
        x.status, x.approved_by, x.approved_at = "approved", c.user.id, utcnow()
        index(c.db, c.org_id, "approved_claim", x.id, title="Approved claim", body=x.wording, link="/settings/claims")
    else:
        x.status = "revoked"
        unindex(c.db, "approved_claim", x.id)
    audit(c.db, c.org_id, c.user.id, f"claim.{action}", x)
    return c.done(x)


# ---- Sending identities and mailboxes ---------------------------------------------------------------------------------
class IdentityIn(Body):
    display_name: str = Field(min_length=2, max_length=120, pattern=r"^[^\r\n<>\"]+$")
    from_address: str
    reply_to: str | None = None
    signature: str = Field(min_length=5, max_length=2000)
    mailbox_id: uuid.UUID | None = None


def _identity_values(c: Ctx, body: IdentityIn) -> dict:
    for f in ("from_address", "reply_to"):
        if getattr(body, f) and not valid_email(getattr(body, f)):
            raise ValidationFailed("Enter a valid email address", fields={f: "Invalid"})
    if get_settings().is_demo and not body.from_address.endswith(".invalid"):
        raise ValidationFailed("Demo identities must use an address ending in .invalid", fields={"from_address": "Demo only"})
    optional_scoped(c.db, Mailbox, body.mailbox_id, c.org_id)
    return body.model_dump()


@router.get("/identities", response_model=ListOut(SendingIdentity))
def identities(c: Ctx = View):
    return [to_dict(x) for x in c.db.scalars(select(SendingIdentity).where(SendingIdentity.organization_id == c.org_id).order_by(SendingIdentity.created_at))]


@router.post("/identities", status_code=201, response_model=Out(SendingIdentity))
def add_identity(body: IdentityIn, c: Ctx = Admin):
    x = SendingIdentity(organization_id=c.org_id, **_identity_values(c, body))
    c.db.add(x)
    c.db.flush()
    audit(c.db, c.org_id, c.user.id, "identity.create", x)
    return c.done(x)


@router.patch("/identities/{identity_id}", response_model=Out(SendingIdentity))
def edit_identity(identity_id: uuid.UUID, body: IdentityIn, c: Ctx = Admin):
    x = get_scoped(c.db, SendingIdentity, identity_id, c.org_id)
    for k, v in _identity_values(c, body).items():
        setattr(x, k, v)
    x.status, x.verified_by, x.verified_at = "pending", None, None
    audit(c.db, c.org_id, c.user.id, "identity.edit", x)
    return c.done(x)


@router.post("/identities/{identity_id}/{action}", response_model=Out(SendingIdentity))
def decide_identity(identity_id: uuid.UUID, action: Literal["verify", "disable"], c: Ctx = Admin):
    x = get_scoped(c.db, SendingIdentity, identity_id, c.org_id)
    if action == "verify":
        if not x.mailbox_id:
            raise ValidationFailed("Connect a mailbox first", fields={"mailbox_id": "Required"})
        x.status, x.verified_by, x.verified_at = "verified", c.user.id, utcnow()
    else:
        x.status = "disabled"
    audit(c.db, c.org_id, c.user.id, f"identity.{action}", x)
    return c.done(x)


class MailboxIn(Body):
    name: str = Field(min_length=2, max_length=120)
    adapter: Literal["fake", "smtp_imap"]
    config: dict[str, Any] = {}
    secret_ref: str | None = None
    enabled: bool = False
    folder: str = Field("INBOX", max_length=200)
    daily_cap: int = Field(20, ge=0, le=200)


def _mailbox_values(body: MailboxIn) -> dict:
    data, demo = body.model_dump(), get_settings().is_demo
    if (body.adapter == "fake") != demo:
        raise ValidationFailed("Demo mode only uses the demo mailbox" if demo else "The demo mailbox only exists in demo mode", fields={"adapter": "Not available"})
    if body.adapter == "smtp_imap":
        from ..providers.email.smtp_imap import validate_config
        data["config"] = validate_config(body.config)
        _check_ref(body.secret_ref)
    elif set(body.config) - {"simulate"} or body.config.get("simulate") not in (None, "", "reject", "transient", "auth", "timeout_after_accept", "timeout_unknown"):
        raise ValidationFailed("Unknown demo mailbox option")
    return data


def _check_ref(ref: str | None) -> None:
    if not ref or not SECRET_REF.match(ref):
        raise ValidationFailed("Enter the name of a server variable that starts with TP_SECRET_ (never the secret itself)", fields={"secret_ref": "Must look like TP_SECRET_MAIL"})


def _mailbox(m: Mailbox) -> dict:
    return to_dict(m, secret_available=bool(resolve_secret(m.secret_ref)))


@router.get("/mailboxes")
def list_mailboxes(c: Ctx = View):
    if P.ADMIN in c.permissions:
        return [_mailbox(m) for m in c.db.scalars(select(Mailbox).where(Mailbox.organization_id == c.org_id).order_by(Mailbox.created_at))]
    return [to_dict(m, exclude={"config", "secret_ref"}) for m in c.db.scalars(select(Mailbox).where(Mailbox.organization_id == c.org_id))]


@router.post("/mailboxes", status_code=201)
def add_mailbox(body: MailboxIn, c: Ctx = Admin):
    m = Mailbox(organization_id=c.org_id, **_mailbox_values(body))
    c.db.add(m)
    c.db.flush()
    audit(c.db, c.org_id, c.user.id, "mailbox.create", m, detail={"adapter": m.adapter})
    c.db.commit()
    return _mailbox(m)


@router.patch("/mailboxes/{mailbox_id}")
def edit_mailbox(mailbox_id: uuid.UUID, body: MailboxIn, c: Ctx = Admin):
    m = get_scoped(c.db, Mailbox, mailbox_id, c.org_id)
    for k, v in _mailbox_values(body).items():
        setattr(m, k, v)
    m.status, m.last_error = "ok" if m.adapter == "fake" else "untested", None
    audit(c.db, c.org_id, c.user.id, "mailbox.edit", m)
    c.db.commit()
    return _mailbox(m)


@router.post("/mailboxes/{mailbox_id}/test")
def test_mailbox(mailbox_id: uuid.UUID, c: Ctx = Admin):
    """Signs in and out. No message is sent."""
    from ..core.errors import AppError
    m = get_scoped(c.db, Mailbox, mailbox_id, c.org_id)
    try:
        message = mailboxes.adapter(m).test()
        m.status, m.last_error = "ok", None
    except AppError as exc:
        m.status, m.last_error, message = "auth_failed" if exc.code == "provider_auth" else "error", exc.message, exc.message
    audit(c.db, c.org_id, c.user.id, "mailbox.test", m, detail={"status": m.status})
    return c.done({"ok": m.status == "ok", "message": message})


# ---- Search and AI integrations -----------------------------------------------------------------------------------------
class ProviderIn(Body):
    adapter: str
    enabled: bool = False
    config: dict[Literal["model", "storage_rights"], str | bool] = {}
    secret_ref: str | None = None


@router.get("/integrations")
def get_integrations(c: Ctx = View):
    rows = {x.kind: to_dict(x, secret_available=x.adapter == "rules" or bool(resolve_secret(x.secret_ref))) for x in c.db.scalars(select(ProviderConfig).where(ProviderConfig.organization_id == c.org_id))} if P.ADMIN in c.permissions else {}
    return {"status": integrations.status(c.db, c.org), "configs": rows, "adapters": {k: sorted(v) for k, v in integrations.ADAPTERS.items()}, "external_ai_allowed": bool(c.org.settings.get("external_ai_allowed")), "app_mode": get_settings().app_mode}


@router.put("/integrations/{kind}")
def put_integration(kind: Literal["search", "llm"], body: ProviderIn, c: Ctx = Admin):
    if body.adapter not in integrations.ADAPTERS[kind]:
        raise ValidationFailed("Unknown adapter", fields={"adapter": "Unknown"})
    if body.adapter != "rules":
        _check_ref(body.secret_ref)
    if kind == "llm" and body.adapter != "rules" and body.enabled and not body.config.get("model"):
        raise ValidationFailed("Enter the model name from your provider's documentation", fields={"model": "Required"})
    x = integrations.get_config(c.db, c.org_id, kind) or ProviderConfig(organization_id=c.org_id, kind=kind)
    x.adapter, x.enabled, x.config, x.secret_ref, x.status, x.last_error = body.adapter, body.enabled, dict(body.config), body.secret_ref, "untested", None
    c.db.add(x)
    c.db.flush()
    audit(c.db, c.org_id, c.user.id, "integration.update", x, detail={"kind": kind, "adapter": x.adapter, "enabled": x.enabled})
    return c.done(x, secret_available=bool(resolve_secret(x.secret_ref)))


@router.post("/integrations/{kind}/test")
def test_integration(kind: Literal["search", "llm"], c: Ctx = Admin):
    x = integrations.get_config(c.db, c.org_id, kind)
    if x is None:
        raise ValidationFailed("Save the integration first")
    result = integrations.test_config(c.db, x)
    audit(c.db, c.org_id, c.user.id, "integration.test", x, detail=result)
    return c.done(result)


# ---- Scoring policies -----------------------------------------------------------------------------------------------------
class WeightsIn(Body):
    name: str = "Default"
    weights: dict[str, int]


@router.get("/scoring-policies", response_model=ListOut(ScoringPolicy))
def scoring_policies(c: Ctx = View):
    return [to_dict(x) for x in c.db.scalars(select(ScoringPolicy).where(ScoringPolicy.organization_id == c.org_id).order_by(ScoringPolicy.name, ScoringPolicy.version.desc()))]


@router.post("/scoring-policies", status_code=201, response_model=Out(ScoringPolicy))
def add_scoring_policy(body: WeightsIn, c: Ctx = Admin):
    scoring.check_weights(body.weights)
    old = list(c.db.scalars(select(ScoringPolicy).where(ScoringPolicy.organization_id == c.org_id, ScoringPolicy.name == body.name)))
    for x in old:
        x.active = False
    p = ScoringPolicy(organization_id=c.org_id, name=body.name, version=max([x.version for x in old], default=0) + 1, weights=body.weights)
    c.db.add(p)
    c.db.flush()
    audit(c.db, c.org_id, c.user.id, "scoring.new_version", p)
    return c.done(p)


# ---- Contact policies --------------------------------------------------------------------------------------------------------
class PolicyIn(Body):
    name: str = Field(min_length=3, max_length=200)
    jurisdictions: list[str] = Field(min_length=1)
    recipient_types: list[Literal["organizational", "individual"]] = Field(min_length=1)
    purposes: list[Literal["buyer_inquiry", "supplier_inquiry", "product_offer", "rfq", "reply"]] = Field(min_length=1)
    rules_text: str = Field(min_length=20)
    references: list[str] = Field(min_length=1)
    max_followups: int = Field(0, ge=0, le=1)
    effective_from: date | None = None
    review_due: date


@router.get("/contact-policies", response_model=ListOut(ContactPolicy))
def policies(c: Ctx = View):
    return [to_dict(x) for x in c.db.scalars(select(ContactPolicy).where(ContactPolicy.organization_id == c.org_id).order_by(ContactPolicy.name, ContactPolicy.version.desc()))]


@router.post("/contact-policies", status_code=201, response_model=Out(ContactPolicy))
def add_policy(body: PolicyIn, c: Ctx = Admin):
    data = body.model_dump()
    codes = [normalize_country(x) for x in body.jurisdictions]
    if None in codes:
        raise ValidationFailed("Use known countries", fields={"jurisdictions": "Unknown country"})
    data["jurisdictions"] = codes
    versions = c.db.scalars(select(ContactPolicy.version).where(ContactPolicy.organization_id == c.org_id, ContactPolicy.name == body.name)).all()
    p = ContactPolicy(organization_id=c.org_id, version=max(versions, default=0) + 1, synthetic=get_settings().is_demo, **data)
    c.db.add(p)
    c.db.flush()
    audit(c.db, c.org_id, c.user.id, "policy.create", p)
    return c.done(p)


class PolicyDecision(Body):
    confirmation: str = ""


@router.post("/contact-policies/{policy_id}/{action}", response_model=Out(ContactPolicy))
def decide_policy(policy_id: uuid.UUID, action: Literal["activate", "retire"], body: PolicyDecision, c: Ctx = Admin):
    p = get_scoped(c.db, ContactPolicy, policy_id, c.org_id, lock=True)
    if action == "activate":
        if p.state != "draft":
            raise Conflict("Only a draft policy can be activated. Create a new version.", "invalid_transition")
        if p.review_due is None or p.review_due <= date.today():
            raise ValidationFailed("The review date must be in the future", fields={"review_due": "In the past"})
        if len(body.confirmation) < 15:
            raise ValidationFailed("Record who reviewed this policy and when", fields={"confirmation": "Required"})
        for old in c.db.scalars(select(ContactPolicy).where(ContactPolicy.organization_id == c.org_id, ContactPolicy.name == p.name, ContactPolicy.state == "active")):
            old.state = "retired"
        p.state, p.approved_by, p.approved_at = "active", c.user.id, utcnow()
    else:
        p.state = "retired"
    audit(c.db, c.org_id, c.user.id, f"policy.{action}", p, reason=body.confirmation or None)
    return c.done(p)


# ---- Sending switch and emergency stop ----------------------------------------------------------------------------------------
class Switch(Body):
    active: bool
    reason: str = Field(min_length=3, max_length=500)


@router.get("/sending")
def sending(c: Ctx = View):
    return policy.sending_mode(c.db)


@router.post("/sending/stop")
def stop(body: Switch, c: Ctx = Depends(scoped(P.CAMPAIGN))):
    if not body.active and P.ADMIN not in c.permissions:
        raise Forbidden("Only an owner can release the emergency stop")
    return c.done(campaigns.global_stop(c.db, c.org_id, c.user.id, body.active, body.reason))


@router.post("/sending/live")
def live(body: Switch, c: Ctx = Admin):
    s = get_settings()
    if body.active and (s.app_mode != "live" or not s.live_sending_enabled):
        raise Conflict("Live sending is not permitted by the server configuration", "live_not_allowed")
    if body.active and not c.db.scalar(select(ContactPolicy.id).where(ContactPolicy.organization_id == c.org_id, ContactPolicy.state == "active", ContactPolicy.synthetic.is_(False))):
        raise Conflict("Activate a reviewed contact policy first", "policy_required")
    if body.active and not c.org.privacy_notice:
        raise Conflict("Add the privacy notice text to the organization first", "notice_required")
    set_state(c.db, "live_sending", {"enabled": body.active, "at": utcnow().isoformat(), "by": str(c.user.id)})
    audit(c.db, c.org_id, c.user.id, "sending.live_on" if body.active else "sending.live_off", reason=body.reason)
    c.db.commit()
    return policy.sending_mode(c.db)


# ---- Suppression ------------------------------------------------------------------------------------------------------------------
class SuppressIn(Body):
    scope: Literal["address", "domain", "company"]
    value: str = Field(min_length=2, max_length=320)
    reason: str = Field(min_length=3, max_length=500)
    source: Literal["manual", "opt-out", "complaint"] = "manual"


@router.get("/suppressions", response_model=PageOut(Suppression))
def suppressions(state: str | None = None, page: PageArgs = Depends(), c: Ctx = View):
    stmt = select(Suppression).where(Suppression.organization_id == c.org_id)
    if state:
        stmt = stmt.where(Suppression.state == state)
    return c.page(stmt.order_by(Suppression.created_at.desc(), Suppression.id), page.page, page.size, lambda s: to_dict(s, permanent=s.source in suppression.PERMANENT))


@router.post("/suppressions", status_code=201, response_model=Out(Suppression))
def add_suppression(body: SuppressIn, c: Ctx = Depends(scoped(P.SUPPRESS))):
    return c.done(suppression.suppress(c.db, c.org_id, scope=body.scope, value=body.value, source=body.source, reason=body.reason, actor_id=c.user.id))


class Decision(Body):
    action: Literal["confirm", "lift"]
    reason: str


@router.post("/suppressions/{sid}/decide", response_model=Out(Suppression))
def decide_suppression(sid: uuid.UUID, body: Decision, c: Ctx = Depends(scoped(P.APPROVE))):
    row = get_scoped(c.db, Suppression, sid, c.org_id, lock=True)
    if body.action == "lift" and P.ADMIN not in c.permissions:
        raise Forbidden("Only an owner can lift a suppression")
    return c.done(suppression.decide(c.db, row, body.action, c.user.id, body.reason))


# ---- Privacy requests and audit -------------------------------------------------------------------------------------------------------
class PrivacyIn(Body):
    kind: Literal["access", "correction", "erasure", "objection", "restriction"]
    address: str
    notes: str | None = None


class PrivacyAction(Body):
    action: Literal["complete", "reject"]
    notes: str | None = None
    correction: str | None = None


@router.get("/privacy-requests", response_model=PageOut(PrivacyRequest))
def privacy_requests(page: PageArgs = Depends(), c: Ctx = Admin):
    return c.page(select(PrivacyRequest).where(PrivacyRequest.organization_id == c.org_id).order_by(PrivacyRequest.created_at.desc()), page.page, page.size)


@router.post("/privacy-requests", status_code=201, response_model=Out(PrivacyRequest))
def add_privacy(body: PrivacyIn, c: Ctx = Admin):
    return c.done(privacy.receive(c.db, c.org_id, c.user.id, **body.model_dump()))


@router.get("/privacy-requests/{rid}/report")
def privacy_report(rid: uuid.UUID, response: Response, c: Ctx = Admin):
    r = privacy.get_request(c.db, c.org_id, rid)
    if r.subject_display is None:
        raise Conflict("The data was erased", "erased")
    audit(c.db, c.org_id, c.user.id, "privacy.report", r)
    response.headers["Content-Disposition"] = 'attachment; filename="access-report.json"'
    return c.done(privacy.access_report(c.db, r))


@router.post("/privacy-requests/{rid}", response_model=Out(PrivacyRequest))
def act_privacy(rid: uuid.UUID, body: PrivacyAction, c: Ctx = Admin):
    r = privacy.get_request(c.db, c.org_id, rid)
    return c.done(privacy.handle(c.db, r, body.action, c.user.id, body.notes, body.correction))


@router.post("/retention/run", status_code=202)
def run_retention(c: Ctx = Admin):
    return c.done(jobs.enqueue(c.db, c.org_id, "retention.run", {}, requested_by=c.user.id))


@router.get("/audit", response_model=PageOut(AuditEvent))
def audit_log(action: str | None = Query(None, max_length=80), subject_type: str | None = None, subject_id: uuid.UUID | None = None, actor_id: uuid.UUID | None = None, page: PageArgs = Depends(), c: Ctx = Admin):
    stmt = select(AuditEvent).where(AuditEvent.organization_id == c.org_id)
    if action:
        stmt = stmt.where(AuditEvent.action.startswith(action, autoescape=True))
    for col, val in ((AuditEvent.subject_type, subject_type), (AuditEvent.subject_id, subject_id), (AuditEvent.actor_id, actor_id)):
        if val:
            stmt = stmt.where(col == val)
    names = dict(c.db.execute(select(User.id, User.display_name).where(User.workspace_id == c.user.workspace_id)).all())
    return c.page(stmt.order_by(AuditEvent.created_at.desc(), AuditEvent.id), page.page, page.size, lambda e: to_dict(e, actor=names.get(e.actor_id, "System")))


