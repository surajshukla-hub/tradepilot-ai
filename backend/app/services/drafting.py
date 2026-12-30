"""Draft creation, revisions, text checks and exact-payload approval."""
from __future__ import annotations

import re
from datetime import date

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..core.errors import Conflict, PolicyBlocked, ValidationFailed
from ..core.security import canonical_hash
from ..db.base import utcnow
from ..models import (
    ApprovedClaim,
    CampaignItem,
    Claim,
    ClaimEvidence,
    Company,
    ContactChannel,
    Draft,
    DraftApproval,
    DraftRevision,
    EvidenceItem,
    InboundMessage,
    Opportunity,
    Organization,
    Product,
    ProductCategory,
    Project,
    Rfq,
    SendingIdentity,
)
from . import ai, crm
from .common import audit, get_scoped, optional_scoped
from .textutil import fold

PURPOSES = ("buyer_inquiry", "supplier_inquiry", "product_offer", "rfq", "reply")
LANGUAGES = ("en", "hu", "de")
OPT_OUT = {
    "en": "If you do not wish to hear from us, reply with STOP and we will not contact you again.",
    "hu": "Ha nem szeretne több megkeresést kapni tőlünk, válaszoljon a STOP szóval, és nem keressük többé.",
    "de": "Wenn Sie keine weiteren Nachrichten wünschen, antworten Sie mit STOP; wir kontaktieren Sie dann nicht mehr.",
}
# Statements that need an approved claim behind them. (code, pattern, message)
RISKY = [
    ("certification", r"\b(?:ISO ?\d{4,5}|GOTS|OEKO[- ]?TEX|BSCI|SA ?8000|certifi(?:ed|cate|cation)s?|tanúsít\w*|zertifizier\w*)\b", "Certification statement without an approved claim"),
    ("experience", r"\b(?:\d+\+? (?:years|év|jahre)|decades of|market leader|leading (?:supplier|company)|piacvezető|marktführer)\b", "Experience or market position without an approved claim"),
    ("exclusivity", r"\b(?:exclusive|sole (?:agent|distributor)|kizárólagos|exklusiv)\w*", "Exclusivity without an approved claim"),
    ("guarantee", r"\b(?:guarantee[ds]?|garant\w+|risk[- ]free|100 ?%)\b", "Guarantee"),
    ("discount", r"\b(?:discount|best price|lowest price|cheapest|kedvezmény|legjobb ár|rabatt|bester preis)\w*", "Price promise"),
    ("urgency", r"\b(?:act now|urgent(?:ly)?|limited time|last chance|only today|sürgős|dringend|nur heute)\b", "Pressure or false urgency"),
    ("familiarity", r"\b(?:as (?:we )?discussed|our (?:previous|last) (?:call|meeting|conversation)|as agreed|korábbi megbeszélés\w*|wie besprochen)\b", "Refers to an earlier contact"),
    ("stock", r"\b(?:in stock|ready to ship|immediate delivery|raktáron|sofort lieferbar)\b", "Availability statement without an approved claim"),
    ("price", r"(?:€|£|\$|₹|\b(?:EUR|USD|HUF|INR|GBP))\s?\d|\b\d[\d.,]*\s?(?:EUR|USD|HUF|INR|GBP|€|£|₹|Ft)(?!\w)", "Price without an approved claim"),
]


def usable_claims(db: Session, org_id, purpose: str) -> list[ApprovedClaim]:
    today = date.today()
    rows = db.scalars(select(ApprovedClaim).where(ApprovedClaim.organization_id == org_id, ApprovedClaim.status == "approved").order_by(ApprovedClaim.created_at))
    return [c for c in rows if (not c.expires_on or c.expires_on >= today) and (not c.effective_from or c.effective_from <= today)
            and (not c.purposes or purpose in c.purposes)]


def check_text(subject: str, body: str, claims: list[ApprovedClaim], *, allowed_text: str = "") -> list[dict]:
    """Rule-based review. A sentence is accepted only if it is an approved claim's exact wording or quoted from allowed_text
    (the confirmed requirement of an RFQ, or approved product data)."""
    flags = []
    approved = [fold(" ".join(c.wording.split())).rstrip(".") for c in claims]
    allowed = fold(allowed_text)
    for part in re.split(r"(?<=[.!?])\s+|\n+", f"{subject}\n{body}"):
        plain = fold(" ".join(part.split())).rstrip(".")
        if not plain or any(plain == a or a in plain for a in approved) or (allowed and plain in allowed):
            continue
        for code, pattern, message in RISKY:
            m = re.search(pattern, part, re.I)
            if m:
                flags.append({"code": code, "severity": "block", "message": message, "text": m.group(0)})
    if re.search(r"^\s*(?:re|fwd?|aw|vá)\s*:", subject, re.I):
        flags.append({"code": "deceptive_subject", "severity": "block", "message": "The subject pretends to be a reply", "text": subject[:40]})
    if re.search(r"\[(?!address removed)[^\]]{2,60}\]|\{\w+\}", body):
        flags.append({"code": "placeholder", "severity": "block", "message": "The text still contains a placeholder", "text": re.search(r"\[[^\]]+\]|\{\w+\}", body).group(0)})
    if re.search(r"https?://", body):
        flags.append({"code": "link", "severity": "warn", "message": "Check every link before approving", "text": ", ".join(re.findall(r"https?://\S+", body))[:200]})
    if len(body) > 2500:
        flags.append({"code": "length", "severity": "warn", "message": "Long message; consider shortening it", "text": f"{len(body)} characters"})
    return flags


def footer(org: Organization, identity: SendingIdentity, language: str) -> str:
    parts = [identity.signature.strip()]
    if org.privacy_notice:
        parts.append(org.privacy_notice.strip())
    parts.append(OPT_OUT.get(language, OPT_OUT["en"]))
    return "\n\n".join(parts)


def _label(db: Session, org_id, slug: str) -> str:
    return db.scalar(select(ProductCategory.name).where(ProductCategory.organization_id == org_id, ProductCategory.slug == slug)) or slug


def recipient_facts(db: Session, org_id, company_id, preferred: list[str]) -> list[dict]:
    """Company-level, undisputed and evidenced facts only. Weakly supported values are left out."""
    facts = []
    for c in db.scalars(select(Claim).where(Claim.organization_id == org_id, Claim.subject_type == "company", Claim.subject_id == company_id, Claim.is_current,
                                            Claim.field.in_(("product_category", "business_type", "country")), Claim.state != "disputed", Claim.confidence >= 0.6)):
        ids = [str(i) for i in db.scalars(select(ClaimEvidence.evidence_id).where(ClaimEvidence.claim_id == c.id))]
        if ids or c.state == "user-confirmed":
            facts.append({"field": c.field, "value": c.value["v"], "label": _label(db, org_id, c.value["v"]) if c.field == "product_category" else c.value["v"], "evidence_ids": ids})
    facts.sort(key=lambda f: (f["field"] != "product_category", f["value"] not in preferred))
    return facts


def create(db: Session, org_id, actor_id, *, company_id, purpose: str, language: str = "en", channel_id=None, identity_id=None, project_id=None,
           opportunity_id=None, rfq_id=None, reply_to_message_id=None, product_ids: list | None = None, subject: str | None = None, body: str | None = None) -> Draft:
    if purpose not in PURPOSES:
        raise ValidationFailed("Unknown purpose")
    if language not in LANGUAGES:
        raise ValidationFailed("Drafts are supported in English, Hungarian and German")
    org = db.get(Organization, org_id)
    company = get_scoped(db, Company, company_id, org_id)
    channel = optional_scoped(db, ContactChannel, channel_id, org_id)
    if channel and channel.company_id != company.id:
        raise ValidationFailed("This contact channel belongs to a different company", fields={"channel_id": "Mismatch"})
    identity = optional_scoped(db, SendingIdentity, identity_id, org_id) or db.scalar(
        select(SendingIdentity).where(SendingIdentity.organization_id == org_id, SendingIdentity.status == "verified").order_by(SendingIdentity.created_at))
    if identity is None:
        raise ValidationFailed("Add a verified sending identity in Settings first", "no_identity")
    project = optional_scoped(db, Project, project_id, org_id)
    opportunity = optional_scoped(db, Opportunity, opportunity_id, org_id)
    rfq = optional_scoped(db, Rfq, rfq_id, org_id)
    if purpose == "rfq" and rfq is None:
        raise ValidationFailed("Choose the RFQ this request belongs to")
    if purpose == "reply":
        message = get_scoped(db, InboundMessage, reply_to_message_id, org_id)
        channel = channel or db.scalar(select(ContactChannel).where(ContactChannel.company_id == company.id, ContactChannel.address_hash == message.from_hash))
        if channel is None or channel.address_hash != message.from_hash:
            raise ValidationFailed("A reply can only go to the address the message came from", "reply_recipient")
    d = Draft(organization_id=org_id, company_id=company.id, channel_id=channel.id if channel else None, identity_id=identity.id,
              project_id=project.id if project else None, opportunity_id=opportunity.id if opportunity else None, rfq_id=rfq.id if rfq else None,
              reply_to_message_id=reply_to_message_id, purpose=purpose, language=language, created_by=actor_id, current_revision=0)
    db.add(d)
    db.flush()
    if subject and body:
        add_revision(db, d, actor_id, subject=subject, body=body, generator={"provider": "person"}, note="Written by hand")
    else:
        generate(db, d, actor_id, org=org, product_ids=product_ids or [])
    audit(db, org_id, actor_id, "draft.create", d, detail={"purpose": purpose})
    return d


def generate(db: Session, d: Draft, actor_id, *, org: Organization | None = None, product_ids: list | None = None, note: str = "Generated") -> DraftRevision:
    org = org or db.get(Organization, d.organization_id)
    company, identity = db.get(Company, d.company_id), db.get(SendingIdentity, d.identity_id)
    project = db.get(Project, d.project_id) if d.project_id else None
    claims = usable_claims(db, org.id, d.purpose)
    facts = recipient_facts(db, org.id, company.id, (project.criteria.get("categories") or []) if project else [])
    products = [get_scoped(db, Product, p, org.id) for p in product_ids or []]
    if any(p.approval != "approved" for p in products):
        raise ValidationFailed("Only approved products can be mentioned", "product_not_approved")
    title, requirement = None, None
    if d.rfq_id:
        from .sourcing import requirement_text
        rfq = db.get(Rfq, d.rfq_id)
        title, requirement = rfq.title, requirement_text(db, rfq)
    if d.reply_to_message_id:
        title = re.sub(r"^\s*(?:re|aw|vá)\s*:\s*", "", db.get(InboundMessage, d.reply_to_message_id).subject or "your message", flags=re.I)
    data = {"company": company.name, "sender": org.legal_name or org.display_name, "purpose": d.purpose, "language": d.language, "brand_voice": org.brand_voice,
            "recipient_facts": facts, "claims": [{"id": str(c.id), "wording": c.wording} for c in claims],
            "products": [{"name": p.name, "description": p.description} for p in products], "requirement_text": requirement, "title": title}
    allowed = {i for f in facts for i in f["evidence_ids"]} | {str(c.id) for c in claims}
    result = ai.run_task(org.id, "draft", data, allowed_ids=allowed, locale=d.language)
    body = result.data["body"].strip() + "\n\n" + footer(org, identity, d.language)
    return add_revision(db, d, actor_id, subject=result.data["subject"], body=body, evidence_ids=result.data["evidence_ids"], claim_ids=result.data["claim_ids"],
                        generator={"provider": result.provider, "model": result.model, "notes": result.notes}, note=note)


def add_revision(db: Session, d: Draft, actor_id, *, subject: str, body: str, evidence_ids=None, claim_ids=None, generator=None, note=None, original_body=None) -> DraftRevision:
    if d.state == "sent":
        raise Conflict("This message was already sent. Create a new draft.", "already_sent")
    subject, body = " ".join(subject.split()), body.replace("\r\n", "\n").strip()
    if not 3 <= len(subject) <= 200 or len(body) < 10:
        raise ValidationFailed("A message needs a subject and a text")
    prev = current(db, d) if d.current_revision else None
    evidence_ids = evidence_ids if evidence_ids is not None else (prev.evidence_ids if prev else [])
    claims = usable_claims(db, d.organization_id, d.purpose)
    if claim_ids is None:  # an edited text uses exactly the approved claims whose wording it contains
        flat = fold(" ".join(body.split()))
        claim_ids = [str(c.id) for c in claims if fold(" ".join(c.wording.split())).rstrip(".") in flat]
    allowed_text = ""
    if d.rfq_id:
        from .sourcing import requirement_text
        allowed_text = f"{requirement_text(db, db.get(Rfq, d.rfq_id))}\n{db.get(Rfq, d.rfq_id).title}"
    flags = check_text(subject if d.purpose != "reply" else re.sub(r"^\s*re\s*:", "", subject, flags=re.I), body, claims, allowed_text=allowed_text)
    d.current_revision += 1
    rev = DraftRevision(draft_id=d.id, number=d.current_revision, subject=subject, body=body, original_body=original_body, evidence_ids=[str(i) for i in evidence_ids],
                        claim_ids=[str(i) for i in claim_ids], flags=flags, generator=generator or {"provider": "person"}, change_note=note, actor_id=actor_id)
    db.add(rev)
    invalidate(db, d, "The text was changed")
    d.state = "drafted"
    db.flush()
    return rev


def current(db: Session, d: Draft) -> DraftRevision:
    return db.scalar(select(DraftRevision).where(DraftRevision.draft_id == d.id, DraftRevision.number == d.current_revision))


def edit(db: Session, d: Draft, actor_id, changes: dict, expected_revision: int | None) -> DraftRevision:
    """Any change to text, recipient, identity or language makes a new revision and voids the approval."""
    if expected_revision is not None and expected_revision != d.current_revision:
        raise Conflict("This draft was changed by someone else. Reload it and try again.", "stale_version")
    prev = current(db, d)
    if d.state == "sent":
        raise Conflict("This message was already sent. Create a new draft.", "already_sent")
    if changes.get("channel_id"):
        ch = get_scoped(db, ContactChannel, changes["channel_id"], d.organization_id)
        if ch.company_id != d.company_id:
            raise ValidationFailed("This contact channel belongs to a different company")
        if d.purpose == "reply" and ch.id != d.channel_id:
            raise ValidationFailed("A reply can only go to the address the message came from", "reply_recipient")
        d.channel_id = ch.id
    body = changes.get("body") or prev.body
    org = db.get(Organization, d.organization_id)
    old_footer = footer(org, db.get(SendingIdentity, d.identity_id), d.language)
    if changes.get("identity_id"):
        d.identity_id = get_scoped(db, SendingIdentity, changes["identity_id"], d.organization_id).id
    if changes.get("language"):
        if changes["language"] not in LANGUAGES:
            raise ValidationFailed("Drafts are supported in English, Hungarian and German")
        d.language = changes["language"]
    body = body.replace(old_footer, footer(org, db.get(SendingIdentity, d.identity_id), d.language))
    return add_revision(db, d, actor_id, subject=changes.get("subject") or prev.subject, body=body, note=changes.get("note") or "Edited")


def translate(db: Session, d: Draft, actor_id, language: str) -> DraftRevision:
    prev = current(db, d)
    org, identity = db.get(Organization, d.organization_id), db.get(SendingIdentity, d.identity_id)
    if language not in LANGUAGES or language == d.language:
        raise ValidationFailed("Choose a different supported language")
    core = prev.body.replace(footer(org, identity, d.language), "").strip()
    result = ai.run_task(org.id, "translate", {"source_language": d.language, "target_language": language, "subject": prev.subject, "body": core})
    d.language = language
    rev = add_revision(db, d, actor_id, subject=result.data["subject"], body=result.data["body"].strip() + "\n\n" + footer(org, identity, language),
                       original_body=prev.body, generator={"provider": result.provider, "model": result.model}, note=f"Translated to {language}")
    rev.flags = [*rev.flags, {"code": "translation", "severity": "warn", "message": result.data["caution"] or "Have a fluent speaker check the terminology", "text": language}]
    return rev


def payload(db: Session, d: Draft) -> dict:
    """Everything that determines what is sent, to whom and by whom, read live. Approval is a hash of exactly this."""
    rev = current(db, d)
    identity, channel = db.get(SendingIdentity, d.identity_id) if d.identity_id else None, db.get(ContactChannel, d.channel_id) if d.channel_id else None
    claims = db.scalars(select(ApprovedClaim).where(ApprovedClaim.id.in_(rev.claim_ids)).order_by(ApprovedClaim.id)).all() if rev.claim_ids else []
    return {"organization": str(d.organization_id), "purpose": d.purpose, "language": d.language, "revision": rev.number, "subject": rev.subject, "body": rev.body,
            "sender": {"id": str(identity.id), "name": identity.display_name, "from": identity.from_address, "reply_to": identity.reply_to, "signature": identity.signature} if identity else None,
            "recipient": {"channel": str(channel.id), "address": channel.address} if channel else None,
            "claims": [{"id": str(c.id), "revision": c.revision, "wording": c.wording, "status": c.status} for c in claims], "attachments": []}


def approval_status(db: Session, d: Draft) -> tuple[DraftApproval | None, str | None]:
    """(valid approval, None) or (None, reason)."""
    a = db.scalar(select(DraftApproval).where(DraftApproval.draft_id == d.id).order_by(DraftApproval.created_at.desc()).limit(1))
    if a is None:
        return None, "The draft has not been approved"
    if a.invalidated_at:
        return None, a.invalidated_reason or "The approval is no longer valid"
    if a.payload_hash != canonical_hash(payload(db, d)):
        return None, "The text, sender, recipient or an approved claim changed after approval"
    return a, None


def approve(db: Session, d: Draft, actor_id, expected_revision: int) -> DraftApproval:
    db.refresh(d, with_for_update=True)
    if expected_revision != d.current_revision:
        raise Conflict("The draft changed while you were reviewing it. Review the new revision.", "stale_version")
    if d.state not in ("drafted", "in_review"):
        raise Conflict(f"A draft in state '{d.state}' cannot be approved", "invalid_transition")
    if not d.channel_id:
        raise ValidationFailed("Choose the recipient channel before approving", "no_recipient")
    rev = current(db, d)
    org, identity = db.get(Organization, d.organization_id), db.get(SendingIdentity, d.identity_id)
    claims = usable_claims(db, d.organization_id, d.purpose)
    usable = {str(c.id) for c in claims}
    blocking = [f for f in rev.flags if f["severity"] == "block"]
    if set(rev.claim_ids) - usable:
        blocking.append({"code": "claim_not_approved", "message": "Uses a claim that is not currently approved"})
    if identity.signature.strip() not in rev.body:
        blocking.append({"code": "signature_missing", "message": "The approved signature is missing"})
    if OPT_OUT[d.language] not in rev.body:
        blocking.append({"code": "opt_out_missing", "message": "The opt-out sentence is missing"})
    if org.privacy_notice and org.privacy_notice.strip() not in rev.body:
        blocking.append({"code": "notice_missing", "message": "The privacy notice is missing"})
    if blocking:
        raise PolicyBlocked("Fix these points before approving: " + "; ".join(b["message"] for b in blocking), "draft_flags", details=blocking)
    p = payload(db, d)
    a = DraftApproval(organization_id=d.organization_id, draft_id=d.id, revision=rev.number, payload_hash=canonical_hash(p), payload=p, approved_by=actor_id)
    db.add(a)
    d.state = "approved"
    audit(db, d.organization_id, actor_id, "draft.approve", d, detail={"revision": rev.number, "payload_hash": a.payload_hash})
    if d.opportunity_id:
        o = db.get(Opportunity, d.opportunity_id)
        crm.move_if_allowed(db, o, "outreach-planned", f"draft:{d.id}")
        crm.move_if_allowed(db, o, "authorized-draft", f"draft:{d.id}")
    db.flush()
    return a


def reject(db: Session, d: Draft, actor_id, reason: str) -> Draft:
    if len((reason or "").strip()) < 3:
        raise ValidationFailed("Give a reason", fields={"reason": "Required"})
    if d.state == "sent":
        raise Conflict("This message was already sent", "already_sent")
    invalidate(db, d, "Rejected: " + reason)
    d.state = "rejected"
    audit(db, d.organization_id, actor_id, "draft.reject", d, reason=reason)
    return d


def invalidate(db: Session, d: Draft, reason: str) -> None:
    db.execute(update(DraftApproval).where(DraftApproval.draft_id == d.id, DraftApproval.invalidated_at.is_(None)).values(invalidated_at=utcnow(), invalidated_reason=reason))
    db.execute(update(CampaignItem).where(CampaignItem.draft_id == d.id, CampaignItem.state.in_(("planned", "authorized", "queued")))
               .values(state="blocked", block_code="approval_invalid", block_reason=reason))


def evidence_for(db: Session, org_id, ids: list[str]) -> list[dict]:
    from ..models import Source
    from .evidence import evidence_dict

    rows = db.execute(select(EvidenceItem, Source).join(Source, Source.id == EvidenceItem.source_id)
                      .where(EvidenceItem.organization_id == org_id, EvidenceItem.id.in_(ids))).all() if ids else []
    return [evidence_dict(e, s) for e, s in rows]
