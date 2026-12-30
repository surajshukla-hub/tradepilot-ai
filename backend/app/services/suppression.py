"""Suppression list. Checked by hash, so it survives re-imports, new projects and erasure of the address itself."""
from __future__ import annotations

from sqlalchemy import or_, select, text, update
from sqlalchemy.orm import Session

from ..core.errors import Forbidden, ValidationFailed
from ..core.security import address_hash, keyed_hash
from ..models import CampaignItem, Company, ContactChannel, Organization, Suppression
from .common import audit, ensure_task, get_scoped
from .textutil import domain_of, valid_email

WORKSPACE_WIDE = {"opt-out", "complaint", "hard-bounce", "privacy-request"}
PERMANENT = {"opt-out", "complaint", "privacy-request"}  # the recipient's decision; no operator can lift it
OPEN_STATES = ("planned", "authorized", "queued")


def lock_address(db: Session, h: str) -> None:
    """Serializes 'suppress this address' with 'send to this address'."""
    db.execute(text("select pg_advisory_xact_lock(hashtextextended(:k, 1))"), {"k": f"address:{h}"})


def key_for(scope: str, value) -> str:
    if scope == "address":
        return address_hash(value)
    return keyed_hash(str(value).lower(), scope)


def find(db: Session, org_id, *, address: str | None = None, h: str | None = None, company: Company | None = None) -> Suppression | None:
    """Active or under-review suppression that applies. 'review' blocks too: uncertainty fails closed."""
    keys = []
    if address:
        h = h or address_hash(address)
        keys.append(("domain", key_for("domain", domain_of(address.rpartition("@")[2]))))
    if h:
        keys.append(("address", h))
    if company is not None:
        keys.append(("company", key_for("company", company.id)))
        if company.domain:
            keys.append(("domain", key_for("domain", company.domain)))
    if not keys:
        return None
    workspace = select(Organization.id).where(Organization.workspace_id == select(Organization.workspace_id).where(Organization.id == org_id).scalar_subquery())
    return db.scalar(select(Suppression).where(
        Suppression.state.in_(("active", "review")),
        or_(*[(Suppression.scope == s) & (Suppression.key_hash == k) for s, k in keys]),
        or_(Suppression.organization_id == org_id, Suppression.workspace_wide & Suppression.organization_id.in_(workspace)))
        .order_by(Suppression.state).limit(1))


def suppress(db: Session, org_id, *, scope: str, value, source: str, reason: str | None = None, actor_id=None, state: str = "active",
             event_ref: str | None = None) -> Suppression:
    if scope not in ("address", "domain", "company"):
        raise ValidationFailed("Unknown suppression scope")
    if scope == "address" and not valid_email(str(value)):
        raise ValidationFailed("This is not a valid email address", fields={"value": "Invalid"})
    display = str(value)
    if scope == "domain":
        value = display = domain_of(str(value))
    if scope == "company":
        display = get_scoped(db, Company, value, org_id).name
    key = key_for(scope, value)
    if scope == "address":
        lock_address(db, key)
    wide = source in WORKSPACE_WIDE and scope == "address"
    row = db.scalar(select(Suppression).where(Suppression.organization_id == org_id, Suppression.scope == scope, Suppression.key_hash == key,
                                              Suppression.state != "lifted"))
    if row is None:
        row = Suppression(organization_id=org_id, scope=scope, key_hash=key, display=display, workspace_wide=wide, source=source, state=state,
                          reason=reason, event_ref=event_ref, actor_id=actor_id)
        db.add(row)
    else:  # only ever strengthen an existing entry
        if state == "active":
            row.state = "active"
        if source in PERMANENT or row.source not in PERMANENT:
            row.source, row.reason, row.event_ref = source, reason or row.reason, event_ref or row.event_ref
        row.workspace_wide = row.workspace_wide or wide
    db.flush()
    n = stop_items(db, org_id, scope, key, value, wide, "suppressed" if state == "active" else "blocked",
                   "suppressed" if state == "active" else "suppression_review", f"Suppressed: {source}")
    if state == "review":
        ensure_task(db, org_id, title=f"Decide whether to suppress {display}", kind="review-suppression", dedupe_key=f"supp:{key}", subject=row, detail=reason)
    audit(db, org_id, actor_id, "suppression.add", row, detail={"scope": scope, "source": source, "state": state, "stopped_messages": n}, reason=reason)
    return row


def stop_items(db: Session, org_id, scope: str, key: str, value, wide: bool, to_state: str, code: str, why: str) -> int:
    """Immediately stop unsent messages that the entry covers."""
    stmt = select(CampaignItem.id).where(CampaignItem.state.in_((*OPEN_STATES, "blocked") if to_state == "suppressed" else OPEN_STATES))
    if scope == "address":
        stmt = stmt.where(CampaignItem.address_hash == key)
    elif scope == "company":
        stmt = stmt.where(CampaignItem.company_id == value)
    else:
        channels = select(ContactChannel.id).where(ContactChannel.kind == "email", ContactChannel.address.ilike(f"%@{value}"))
        companies = select(Company.id).where(Company.domain == value)
        stmt = stmt.where(or_(CampaignItem.channel_id.in_(channels), CampaignItem.company_id.in_(companies)))
    if not wide:
        stmt = stmt.where(CampaignItem.organization_id == org_id)
    ids = list(db.scalars(stmt.with_for_update()))
    if ids:
        db.execute(update(CampaignItem).where(CampaignItem.id.in_(ids)).values(state=to_state, block_code=code, block_reason=why))
    return len(ids)


def decide(db: Session, row: Suppression, action: str, actor_id, reason: str) -> Suppression:
    if len((reason or "").strip()) < 5:
        raise ValidationFailed("Give a reason", fields={"reason": "Required"})
    if action == "confirm":
        row.state = "active"
        stop_items(db, row.organization_id, row.scope, row.key_hash, row.display, row.workspace_wide, "suppressed", "suppressed", f"Suppressed: {row.source}")
    elif action == "lift":
        if row.source in PERMANENT and row.state == "active":
            raise Forbidden("The recipient asked not to be contacted. This entry cannot be lifted.", "permanent_suppression")
        row.state = "lifted"
    else:
        raise ValidationFailed("Unknown action")
    row.reason = reason
    audit(db, row.organization_id, actor_id, f"suppression.{action}", row, reason=reason)
    return row
