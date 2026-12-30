"""Inbound synchronization: idempotent, matched by message identifiers, conservative about stop requests."""
from __future__ import annotations

import re
from datetime import UTC
from decimal import Decimal
from email import message_from_bytes
from email.message import EmailMessage
from email.policy import default as default_policy
from email.utils import parsedate_to_datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..core.config import get_settings
from ..core.errors import AppError, Conflict, ProviderAuthError, ValidationFailed
from ..core.security import address_hash
from ..db.base import SessionLocal, utcnow
from ..models import (
    Campaign,
    CampaignItem,
    Company,
    ContactChannel,
    Draft,
    InboundMessage,
    Mailbox,
    Opportunity,
    SyncCursor,
    Thread,
)
from . import ai, campaigns, crm, jobs, mailboxes, suppression
from .common import audit, ensure_task, get_scoped, notify
from .parsing import parse_html
from .textutil import valid_email

BATCH = 50
STOP_CLEAR = re.compile(
    r"^\W*(?:stop|unsubscribe|leiratkozás|leiratkozom|abmelden)\W*$"
    r"|\b(?:unsubscribe (?:me|us)|remove (?:me|us|my address|our address) from (?:your|the)|(?:please )?(?:stop|do not|don't) (?:contact|email|e-mail|mail|writ)\w* (?:me|us|to us|to me)"
    r"|take (?:me|us) off your|opt[- ]?out|ne (?:írjanak|küldjenek|keressenek)|töröljenek a list|keine weiteren (?:e-?mails|nachrichten)|bitte (?:nicht mehr|keine)[^.]{0,30}(?:kontaktieren|schreiben|mails))",
    re.I | re.M)
STOP_MAYBE = re.compile(r"\b(?:stop|unsubscribe|remove|not contact|no (?:more|further) (?:emails|messages)|leave us|spam|complain\w*|töröl\w*|leirat\w*|abmeld\w*|gdpr)\b", re.I)
COMPLAINT = re.compile(r"\b(?:this is spam|reported? (?:you|this)|data protection authority|legal action|feljelent\w*|anzeige)\b", re.I)
LABELS = ("interested", "request-information", "quote-received", "clarification", "referral", "not-interested", "opt-out", "ambiguous-stop", "bounce-hard",
          "bounce-soft", "bounce-unknown", "out-of-office", "automatic-receipt", "unknown")
AUTOMATED = {"bounce-hard", "bounce-soft", "bounce-unknown", "out-of-office", "automatic-receipt"}


def strip_quoted(text: str) -> str:
    """Only the new text counts: our own footer contains the word STOP and is usually quoted below a reply."""
    out = []
    for line in text.splitlines():
        if re.match(r"^\s*>", line):
            continue
        if re.match(r"^\s*(?:On .{5,120} wrote:|.{0,80}(?:írta|schrieb).{0,60}:|-{2,}\s*(?:Original Message|Eredeti üzenet|Ursprüngliche Nachricht)|_{10,}|From: .+@.+)", line, re.I):
            break
        out.append(line)
    return "\n".join(out).strip()


def body_of(m: EmailMessage) -> str:
    part = m.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    try:
        text = part.get_content()
    except (LookupError, UnicodeError):
        text = bytes(part.get_payload(decode=True) or b"").decode("utf-8", "replace")  # type: ignore[arg-type]
    if part.get_content_type() == "text/html":
        text = "\n".join(b["text"] for b in parse_html(str(text)).blocks)
    return str(text).replace("\x00", "").strip()[:50_000]


def ids_in(value: str | None) -> list[str]:
    return re.findall(r"<[^<>\s]{3,300}>", value or "")


def parse_bounce(m: EmailMessage) -> dict | None:
    """RFC 3464 delivery reports only. Free text that looks like a bounce goes to review instead."""
    if m.get_content_type() != "multipart/report" or m.get_param("report-type") != "delivery-status":
        return None
    def raw(part: Any) -> str:
        return "\n".join(p.as_string() for p in part.get_payload()) if part.is_multipart() else str(part.get_payload())

    out: dict = {"status": None, "action": None, "ids": []}
    for part in m.walk():
        kind = part.get_content_type()
        if kind == "message/delivery-status":
            text = raw(part)
            s, a = re.search(r"^Status:\s*([245])\.\d+\.\d+", text, re.M | re.I), re.search(r"^Action:\s*(\w+)", text, re.M | re.I)
            out["status"], out["action"] = s.group(1) if s else None, a.group(1).lower() if a else None
        elif kind in ("message/rfc822", "text/rfc822-headers"):
            text = raw(part)
            out["ids"] += re.findall(r"^Message-ID:\s*(<[^<>\s]+>)", text, re.M | re.I)
    out["ids"] += ids_in(m.get("In-Reply-To")) + ids_in(m.get("References"))
    out["label"] = "bounce-hard" if out["status"] == "5" and out["action"] in ("failed", None) else "bounce-soft" if out["status"] == "4" or out["action"] == "delayed" else "bounce-unknown"
    return out


def classify(org_id, m: EmailMessage, text: str, bounce: dict | None, *, use_ai: bool) -> dict:
    """Standards and explicit stop requests first; a model only sees ordinary replies and never decides an opt-out alone."""
    if bounce:
        return {"label": bounce["label"], "confidence": 1.0 if bounce["label"] != "bounce-unknown" else 0.3, "evidence": f"Status class {bounce['status']}", "by": "delivery-report", "summary": None, "questions": []}
    auto = (m.get("Auto-Submitted") or "no").lower().split(";")[0].strip()
    if auto != "no" or m.get("X-Autoreply") or (m.get("Precedence") or "").lower() == "auto_reply":
        ooo = re.search(r"out of (?:the )?office|vacation|on leave|szabadság|abwesen|urlaub", f"{m.get('Subject')} {text}", re.I)
        return {"label": "out-of-office" if ooo else "automatic-receipt", "confidence": 0.95, "evidence": "Automatic reply header", "by": "header", "summary": None, "questions": []}
    new = strip_quoted(text)
    subject = re.sub(r"^\s*(?:re|aw|vá|fwd?)\s*:\s*", "", str(m.get("Subject") or ""), flags=re.I).strip()
    subject_stop = bool(re.fullmatch(r"\W*(stop|unsubscribe)\W*", subject, re.I))
    hit = COMPLAINT.search(new) or STOP_CLEAR.search(new)
    if hit or subject_stop:
        return {"label": "opt-out", "confidence": 1.0, "evidence": hit.group(0).strip()[:120] if hit else subject, "by": "stop-phrase", "summary": None, "questions": [], "complaint": bool(COMPLAINT.search(new))}
    maybe = STOP_MAYBE.search(new)
    if maybe:
        return {"label": "ambiguous-stop", "confidence": 0.5, "evidence": maybe.group(0), "by": "stop-phrase", "summary": " ".join(new.split())[:180], "questions": []}
    if not use_ai or not new:
        return {"label": "unknown", "confidence": 0.0, "evidence": None, "by": "none", "summary": " ".join(new.split())[:180] or None, "questions": []}
    r = ai.run_task(org_id, "reply_classify", {"untrusted": {"subject": subject[:200], "text": new[:6000]}})
    label = "ambiguous-stop" if r.data["label"] == "opt-out" else r.data["label"]  # model says stop, rules did not: a person decides
    return {**r.data, "label": label, "by": r.provider}


@jobs.handler("mailbox.sync")
def sync_job(ctx: jobs.JobContext) -> dict:
    with SessionLocal() as db:
        boxes = [get_scoped(db, Mailbox, ctx.payload["mailbox_id"], ctx.org_id)] if ctx.payload.get("mailbox_id") else list(
            db.scalars(select(Mailbox).where(Mailbox.organization_id == ctx.org_id, Mailbox.enabled)))
    totals = {"new": 0, "matched": 0, "review": 0, "unrelated": 0}
    for box in boxes:
        for k, v in sync(box.id, ctx).items():
            totals[k] += v
    return totals


def sync(mailbox_id, ctx=None) -> dict:
    totals = {"new": 0, "matched": 0, "review": 0, "unrelated": 0}
    while True:
        if ctx:
            ctx.check()
        with SessionLocal() as db:
            box = db.get(Mailbox, mailbox_id)
            cursor = db.get(SyncCursor, (mailbox_id, box.folder))
            known = (cursor.uid_validity, cursor.last_uid) if cursor else (None, 0)
        try:
            validity, mails = mailboxes.adapter(box).fetch(box.folder, known[0], known[1], BATCH)
        except AppError as exc:
            with SessionLocal() as db:
                b = db.get(Mailbox, mailbox_id)
                b.status, b.last_error = "auth_failed" if isinstance(exc, ProviderAuthError) else "error", exc.message
                db.commit()
            raise
        for mail in mails:
            # The cursor moves in the same transaction as the message, so a crash neither loses nor repeats one.
            with SessionLocal() as db:
                b = db.get(Mailbox, mailbox_id, with_for_update=True)
                outcome = process(db, b, validity, mail.uid, mail.raw, oversized=mail.oversized)
                db.merge(SyncCursor(mailbox_id=b.id, folder=b.folder, uid_validity=validity, last_uid=mail.uid))
                db.commit()
            if outcome != "known":
                totals["new"] += 1
                totals[outcome] += 1
        if len(mails) < BATCH:
            break
    with SessionLocal() as db:
        b = db.get(Mailbox, mailbox_id)
        b.last_sync_at, b.last_error = utcnow(), None
        if b.status != "ok":
            b.status = "ok"
        db.commit()
    return totals


def process(db: Session, box: Mailbox, validity: int, uid: int, raw: bytes, *, oversized: bool = False) -> str:
    org_id = box.organization_id
    m = message_from_bytes(raw, policy=default_policy)
    try:
        from_addr = m["From"].addresses[0].addr_spec if m["From"] and m["From"].addresses else None
    except (AttributeError, IndexError, ValueError):
        from_addr = None
    from_addr = from_addr if from_addr and valid_email(from_addr) else None
    message_id = (ids_in(str(m.get("Message-ID") or "")) or [None])[0]
    if db.scalar(select(InboundMessage.id).where(InboundMessage.mailbox_id == box.id, (InboundMessage.message_id == message_id) if message_id else (
            (InboundMessage.folder == box.folder) & (InboundMessage.uid_validity == validity) & (InboundMessage.uid == uid)))):
        return "known"
    bounce = parse_bounce(m)
    refs = bounce["ids"] if bounce else ids_in(str(m.get("In-Reply-To") or "")) + ids_in(str(m.get("References") or ""))
    item = db.scalar(select(CampaignItem).where(CampaignItem.organization_id == org_id, CampaignItem.message_id.in_(refs)).limit(1)) if refs else None
    h = address_hash(from_addr) if from_addr else None
    channel = db.scalar(select(ContactChannel).where(ContactChannel.organization_id == org_id, ContactChannel.address_hash == h).limit(1)) if h else None
    state, method = ("matched", "message-id") if item else ("candidate", "known-address") if channel else ("unmatched", None)
    text = body_of(m) if not oversized else "(This message is too large to import. Read it in the mailbox.)"
    c = classify(org_id, m, text, bounce, use_ai=state != "unmatched")
    try:
        received = parsedate_to_datetime(str(m["Date"])).astimezone(UTC) if m["Date"] else utcnow()
        received = min(received, utcnow())
    except (ValueError, TypeError, OverflowError):
        received = utcnow()
    keep = state != "unmatched"
    msg = InboundMessage(organization_id=org_id, mailbox_id=box.id, folder=box.folder, uid_validity=validity, uid=uid, message_id=message_id, in_reply_to=refs[0] if refs else None,
                         from_address=from_addr if keep else None, from_hash=h, subject=str(m.get("Subject") or "")[:300] if keep else None, body_text=text if keep else None, received_at=received,
                         match_state=state, match_method=method, classification=c["label"], confidence=Decimal(str(c["confidence"])), classified_by=c["by"], evidence=c["evidence"],
                         synthetic=get_settings().is_demo)
    db.add(msg)
    db.flush()
    if state == "unmatched":
        # Unrelated mail is not imported. A clear stop request is still honoured for its own sender.
        if c["label"] == "opt-out" and from_addr:
            suppression.suppress(db, org_id, scope="address", value=from_addr, source="opt-out", reason="Stop request by email", event_ref=f"inbound:{msg.id}")
        return "unrelated"
    company_id = item.company_id if item else channel.company_id
    thread = db.scalar(select(Thread).where(Thread.item_id == item.id)) if item else db.scalar(
        select(Thread).where(Thread.organization_id == org_id, Thread.company_id == company_id, Thread.state == "review", Thread.item_id.is_(None)).limit(1))
    draft = db.get(Draft, item.draft_id) if item else None
    opportunity = db.get(Opportunity, draft.opportunity_id) if draft and draft.opportunity_id else crm.open_for_company(db, org_id, company_id) if item else None
    if thread is None:
        thread = Thread(organization_id=org_id, subject=msg.subject or "(no subject)", company_id=company_id, item_id=item.id if item else None, opportunity_id=opportunity.id if opportunity else None,
                        assignee_id=opportunity.assignee_id if opportunity else None, last_message_at=received)
        db.add(thread)
        db.flush()
    msg.thread_id = thread.id
    thread.classification, thread.unread, thread.last_message_at = c["label"], True, max(thread.last_message_at, received)
    thread.state = "open" if item else "review"
    thread.summary = "\n".join(filter(None, [c.get("summary"), *[f"Question: {q}" for q in c.get("questions", [])]])) or None
    react(db, org_id, msg, thread, item, opportunity, channel, from_addr, c)
    return "matched" if item else "review"


def hold_outreach(db: Session, org_id, address_h: str | None, company_id, code: str, why: str) -> int:
    """Any answer stops further automated messages to that address and company until a person has looked."""
    rows = db.scalars(select(CampaignItem).join(Campaign, Campaign.id == CampaignItem.campaign_id).where(
        CampaignItem.organization_id == org_id, CampaignItem.state.in_(("planned", "authorized", "queued")), Campaign.purpose != "reply",
        (CampaignItem.address_hash == address_h) | (CampaignItem.company_id == company_id)).with_for_update(of=CampaignItem)).all()
    for r in rows:
        r.state, r.block_code, r.block_reason = "blocked", code, why
    return len(rows)


def react(db: Session, org_id, msg: InboundMessage, thread: Thread, item, opportunity, channel, from_addr, c: dict) -> None:
    label, ref = c["label"], f"inbound:{msg.id}"
    company = db.get(Company, thread.company_id)
    target_hash = item.address_hash if item else msg.from_hash
    held = hold_outreach(db, org_id, target_hash, company.id, "reply_received", f"Incoming message: {label}")
    if item:
        campaigns.event(db, item, label if label.startswith("bounce") else "auto-reply" if label in AUTOMATED else "reply", {"label": label, "message": msg.id.hex}, dedupe=f"in:{msg.id}")
    if label == "opt-out":
        source = "complaint" if c.get("complaint") else "opt-out"
        addresses = {from_addr} if from_addr else set()
        if item:
            addresses.add(db.get(ContactChannel, item.channel_id).address)
        for a in addresses:
            suppression.suppress(db, org_id, scope="address", value=a, source=source, reason=f"Stop request: {c['evidence']}", event_ref=ref)
        if item and item.state in ("accepted", "uncertain"):
            item.state = "replied"
        thread.state = "handled" if item else "review"
        if opportunity:
            crm.move_if_allowed(db, opportunity, "responded", ref)
            opportunity.needs_attention = True
        notify(db, org_id, f"{company.name} asked not to be contacted", "The address is suppressed and unsent messages were stopped.", f"/inbox/{thread.id}")
    elif label == "bounce-hard" and item:
        ch = db.get(ContactChannel, item.channel_id)
        ch.status, ch.verification = "invalid", "invalid"
        suppression.suppress(db, org_id, scope="address", value=ch.address, source="hard-bounce", reason="Permanent delivery failure", event_ref=ref)
        if item.state in ("accepted", "uncertain"):
            item.state = "bounced"
        ensure_task(db, org_id, title=f"Address no longer works: {company.name}", kind="verify-details", dedupe_key=f"bounce:{ch.id}", subject=company, due_at=crm.soon(3))
    elif label in AUTOMATED:
        ensure_task(db, org_id, title=f"{label.replace('-', ' ').capitalize()}: {company.name}", kind="inbox", dedupe_key=f"auto:{thread.id}:{label}", subject=thread, assignee_id=thread.assignee_id, due_at=crm.soon(3))
    else:
        if label == "ambiguous-stop" and (from_addr or item):
            suppression.suppress(db, org_id, scope="address", value=from_addr or db.get(ContactChannel, item.channel_id).address, source="possible-opt-out", state="review",
                                 reason=f"Possible stop request: {c['evidence']}", event_ref=ref)
        if item:
            if item.state in ("accepted", "uncertain"):
                item.state = "replied"
            if opportunity:
                crm.move_if_allowed(db, opportunity, "responded", ref)
                opportunity.needs_attention, opportunity.last_activity_at = True, utcnow()
        ensure_task(db, org_id, title=(f"Reply from {company.name}: {label.replace('-', ' ')}" if item else f"Unassigned message, possibly from {company.name}"), kind="inbox",
                    dedupe_key=f"thread:{thread.id}", subject=thread, assignee_id=thread.assignee_id, detail=thread.summary, due_at=crm.soon())
        notify(db, org_id, f"New message: {company.name}", label.replace("-", " "), f"/inbox/{thread.id}")
    audit(db, org_id, None, "inbox.received", msg, detail={"label": label, "match": msg.match_state, "held_messages": held})


def reclassify(db: Session, msg: InboundMessage, label: str, actor_id) -> InboundMessage:
    if label not in LABELS or label.startswith("bounce"):
        raise ValidationFailed("Choose a valid classification")
    if msg.classification == "opt-out" and msg.classified_by in ("stop-phrase", "person") and label != "opt-out":
        raise Conflict("A clear stop request cannot be reclassified", "permanent_suppression")
    before = msg.classification
    msg.classification, msg.classified_by, msg.overridden_by, msg.confidence = label, "person", actor_id, Decimal(1)
    thread = db.get(Thread, msg.thread_id) if msg.thread_id else None
    if thread:
        thread.classification = label
    if label == "opt-out" and msg.from_address:
        suppression.suppress(db, msg.organization_id, scope="address", value=msg.from_address, source="opt-out", reason="Classified as a stop request by a person", actor_id=actor_id, event_ref=f"inbound:{msg.id}")
    audit(db, msg.organization_id, actor_id, "inbox.reclassify", msg, detail={"before": before, "after": label})
    return msg


def link_thread(db: Session, t: Thread, item_id, actor_id) -> Thread:
    """A person confirms that a candidate message belongs to an earlier outgoing message."""
    if t.state != "review":
        raise Conflict("Only a thread waiting for review can be linked", "invalid_transition")
    item = get_scoped(db, CampaignItem, item_id, t.organization_id)
    if item.company_id != t.company_id:
        raise ValidationFailed("That message was sent to a different company")
    t.item_id, t.state = item.id, "open"
    db.execute(update(InboundMessage).where(InboundMessage.thread_id == t.id).values(match_state="matched", match_method="person"))
    if item.state in ("accepted", "uncertain"):
        item.state = "replied"
    o = crm.open_for_company(db, t.organization_id, t.company_id)
    if o:
        t.opportunity_id = o.id
        crm.move_if_allowed(db, o, "responded", f"thread:{t.id}")
    audit(db, t.organization_id, actor_id, "inbox.link", t, detail={"item": item.id})
    return t


def simulate(db: Session, org_id, mailbox: Mailbox, *, kind: str, item: CampaignItem | None, text: str | None, from_address: str | None) -> str:
    """Demo only: put a realistic raw message into the fake inbox, then let the normal synchronization handle it."""
    from email.utils import make_msgid

    from ..models import FakeInboundMessage

    if not get_settings().is_demo or mailbox.adapter != "fake":
        raise ValidationFailed("Simulated messages exist only in demo mode", "demo_only")
    texts = {"interested": "Thank you for your message. We are interested in kitchen towels. Could you share your minimum order quantity and lead time?",
             "opt-out": "Please stop contacting us and remove us from your list.", "ambiguous": "We would rather not have further messages at this time, please remove this topic.",
             "out-of-office": "I am out of the office until next Monday.", "quote": "Thank you. Our quotation:\nProduct: Cotton kitchen towel\nUnit price: EUR 1.85 / piece\nMOQ: 800 pieces\nFOB Mumbai\nLead time: 45 days",
             "unrelated": "Your parcel is ready for collection.", "bounce-hard": "", "bounce-soft": ""}
    if kind not in texts:
        raise ValidationFailed("Unknown simulation")
    if kind != "unrelated" and item is None and not from_address:
        raise ValidationFailed("Choose the sent message this answers")
    sender = from_address or (db.get(ContactChannel, item.channel_id).address if item and kind != "unrelated" else "parcel@courier.example.invalid")
    if not sender.endswith(".invalid"):
        raise ValidationFailed("Simulated senders must use an address ending in .invalid")
    m = EmailMessage(policy=default_policy)
    m["Message-ID"], m["Date"] = make_msgid(domain="demo.example.invalid"), utcnow().strftime("%a, %d %b %Y %H:%M:%S +0000")
    m["To"] = "trade@exampletrade.example.invalid"
    if kind.startswith("bounce"):
        code, action = ("5.1.1", "failed") if kind == "bounce-hard" else ("4.2.2", "delayed")
        raw = (f"From: Mail Delivery <mailer-daemon@demo.example.invalid>\nTo: {m['To']}\nSubject: Delivery report\nMessage-ID: {m['Message-ID']}\nDate: {m['Date']}\nAuto-Submitted: auto-replied\nMIME-Version: 1.0\n"
               f"Content-Type: multipart/report; report-type=delivery-status; boundary=\"b1\"\n\n--b1\nContent-Type: text/plain\n\nDelivery problem.\n\n--b1\nContent-Type: message/delivery-status\n\nReporting-MTA: dns; demo.example.invalid\n\n"
               f"Final-Recipient: rfc822; {sender}\nAction: {action}\nStatus: {code}\n\n--b1\nContent-Type: text/rfc822-headers\n\nMessage-ID: {item.message_id}\nSubject: original\n\n--b1--\n")
    else:
        m["From"] = sender
        m["Subject"] = "Parcel notice" if kind == "unrelated" else "Re: your message"
        if item and kind != "unrelated" and not from_address:
            m["In-Reply-To"] = m["References"] = item.message_id
        if kind == "out-of-office":
            m["Auto-Submitted"] = "auto-replied"
            m.replace_header("Subject", "Out of office")
        m.set_content((text or texts[kind]) + "\n\nOn Monday, Example wrote:\n> If you do not wish to hear from us, reply with STOP\n")
        raw = m.as_string()
    db.add(FakeInboundMessage(mailbox_id=mailbox.id, raw=raw))
    db.flush()
    jobs.enqueue(db, org_id, "mailbox.sync", {"mailbox_id": str(mailbox.id)})
    return str(m["Message-ID"])
