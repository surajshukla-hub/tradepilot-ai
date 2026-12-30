"""Writes docs/DATA_MODEL.md and docs/openapi.json from the code.  Run from backend/ with the backend's environment."""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "backend"))
os.environ.setdefault("TP_SECRET_KEY", "x" * 40)

from app import models
from app.api.main import create_app
from app.db.base import Base
from app.services import campaigns, crm, sourcing

docs = Path(__file__).parents[1] / "docs"
DOMAINS = {"identity": "Identity and organization", "research": "Research, evidence and scoring", "companies": "Companies, products and documents", "crm": "CRM, sourcing and economics", "outreach": "Governance, outreach and inbox", "jobs": "Jobs, budgets, exports and search"}
out = ["# Data model", "", "Generated from the models by `scripts/make_data_model.py`. Primary keys are UUIDs and times are stored in UTC. Money and quantities are `NUMERIC`. Business tables carry `organization_id`, and every lookup by ID includes it.", ""]
mappers = sorted(Base.registry.mappers, key=lambda m: m.class_.__tablename__)
for module, title in DOMAINS.items():
    out += [f"## {title}", ""]
    for m in [m for m in mappers if m.class_.__module__.endswith("models." + module)]:
        t = m.local_table
        out += [f"### {t.name}", ""]
        if m.class_.__doc__:
            out += [" ".join(m.class_.__doc__.split()), ""]
        cols = []
        for c in t.columns:
            if c.name in ("id", "created_at", "updated_at"):
                continue
            ref = next(iter(c.foreign_keys), None)
            cols.append(f"`{c.name}`" + (f" → {ref.column.table.name}" if ref else "") + ("" if c.nullable or ref else "*"))
        out += ["Columns (* = required): " + ", ".join(cols), ""]
        unique = [", ".join(c.name for c in u.columns) for u in t.constraints if type(u).__name__ == "UniqueConstraint"] + [", ".join(str(e.name) for e in i.columns) + " (partial)" for i in t.indexes if i.unique and i.dialect_options["postgresql"].get("where") is not None]
        if unique:
            out += ["Unique: " + "; ".join(sorted(unique)), ""]


def matrix(name, table):
    out.extend([f"### {name}", "", "| From | Allowed next states |", "|---|---|", *[f"| {k} | {', '.join(sorted(v)) or 'final'} |" for k, v in table.items()], ""])


out += ["## State machines", "", "Services check these tables; an invalid step returns `409 invalid_transition`.", ""]
matrix("Opportunity stages", crm.STAGE_MATRIX)
out += [f"Automatic events may only set: {', '.join(sorted(crm.AUTOMATIC))}. A reason is required for: {', '.join(sorted(crm.NEEDS_REASON))}.", ""]
matrix("Campaigns", campaigns.STATES)
matrix("RFQs", sourcing.RFQ_STATES)
out += ["### Messages (`campaign_items.state`)", "", "```", "planned → authorized → queued → dispatching → accepted → replied | bounced", "                          │          └→ uncertain → accepted | failed   (a person or a sent-folder lookup decides)", "                          └→ authorized (held by a stop or pause) | failed",
        "planned, authorized, queued → blocked | suppressed | cancelled", "```", "", "A late acknowledgement never replaces `replied`, `bounced` or `suppressed`.", "",
        "### Jobs", "", "`queued → running → succeeded | failed | cancelled`, `running → queued` for a safe retry or an expired lease, `queued ↔ paused`.", "",
        "### Research runs", "", "`queued → discovering → fetching → extracting → consolidating → qualifying` (the last four repeat per page) `→ completed | partial | failed`; active runs can be `paused` or `cancelled`, and `failed`, `partial` and `cancelled` runs can be retried.", "",
        "## Deletion", "", "Deleting an organization cascades to its records. Links to people and companies that may disappear are set to NULL. Erasure requests overwrite personal data in place (see SECURITY_AND_PRIVACY.md)."]
(docs / "DATA_MODEL.md").write_text("\n".join(out) + "\n")
(docs / "openapi.json").write_text(json.dumps(create_app().openapi(), indent=1) + "\n")
print(len(mappers), "tables;", sum(len(v) for v in create_app().openapi()["paths"].values()), "operations;", len(models.CLAIM_STATES), "claim states")
