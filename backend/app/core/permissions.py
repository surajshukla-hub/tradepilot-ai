"""Role to permission mapping. Enforced on the server for every route and again inside jobs."""
from __future__ import annotations

VIEW = "view"
EXPORT = "export"
EXPORT_CONTACTS = "export.contacts"
RESEARCH = "research"  # projects, runs, companies, products, imports, evidence
CRM = "crm"
DRAFT = "draft"
RFQ = "rfq"
ECONOMICS = "economics"
APPROVE = "outreach.approve"  # approve drafts and channel eligibility
CAMPAIGN = "outreach.campaign"  # authorize, schedule, pause, cancel; global stop
INBOX = "inbox"
SUPPRESS = "suppress"
AUTOMATION = "automation"
ADMIN = "admin"  # organization, users, policy, integrations, identities, privacy, live switch

ALL = {VIEW, EXPORT, EXPORT_CONTACTS, RESEARCH, CRM, DRAFT, RFQ, ECONOMICS, APPROVE, CAMPAIGN, INBOX, SUPPRESS,
       AUTOMATION, ADMIN}

ROLE_PERMISSIONS: dict[str, set[str]] = {
    "owner": ALL,
    "researcher": {VIEW, EXPORT, RESEARCH, CRM, DRAFT, RFQ, ECONOMICS, SUPPRESS, AUTOMATION},
    "reviewer": {VIEW, EXPORT, CRM, DRAFT, APPROVE, CAMPAIGN, INBOX, SUPPRESS},
    "viewer": {VIEW},
}

# Permissions that may be granted on top of a role. ADMIN is deliberately absent.
GRANTABLE = {EXPORT, EXPORT_CONTACTS, APPROVE, CAMPAIGN, INBOX}


def permissions_for(roles: list[str], extra: list[str]) -> set[str]:
    out: set[str] = set()
    for role in roles:
        out |= ROLE_PERMISSIONS.get(role, set())
    return out | (set(extra) & GRANTABLE)
