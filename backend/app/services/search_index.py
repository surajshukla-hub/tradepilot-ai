from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from ..db.base import utcnow
from ..models import SearchEntry


def index(db: Session, org_id, entity_type: str, entity_id, *, title: str, body: str, link: str, part: str = "",
          company_id=None, dated: datetime | None = None) -> None:
    values = dict(title=title[:500], body=body[:20000], link=link, company_id=company_id, dated=dated or utcnow())
    db.execute(insert(SearchEntry).values(id=uuid.uuid4(), organization_id=org_id, entity_type=entity_type,
                                          entity_id=entity_id, part=part, **values)
               .on_conflict_do_update(index_elements=["entity_type", "entity_id", "part"], set_=values))


def unindex(db: Session, entity_type: str, entity_id) -> None:
    db.execute(delete(SearchEntry).where(SearchEntry.entity_type == entity_type, SearchEntry.entity_id == entity_id))
