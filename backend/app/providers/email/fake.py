"""Demo transport. Writes to a table instead of a network; there is no code path from here to a mail server."""
from __future__ import annotations

import uuid
from email.message import EmailMessage

from sqlalchemy import select

from ...core.errors import SendRejected, UncertainDispatch
from ...db.base import SessionLocal
from ...models import FakeInboundMessage, FakeSentMessage
from .base import RawMail


class FakeMailbox:
    name = "fake"
    external = False

    def __init__(self, mailbox_id: uuid.UUID, simulate: str | None = None):
        self.mailbox_id, self.simulate = mailbox_id, simulate

    def send(self, message: EmailMessage) -> str:
        if self.simulate == "reject":
            raise SendRejected("Simulated: recipient refused", code="recipient_refused")
        if self.simulate == "transient":
            raise SendRejected("Simulated: temporary failure before acceptance", code="temporary_failure", transient=True)
        if self.simulate == "auth":
            raise SendRejected("Simulated: sign-in refused", code="auth_failed", scope="mailbox")
        with SessionLocal() as db:
            row = FakeSentMessage(mailbox_id=self.mailbox_id, message_id=message["Message-ID"], from_address=str(message["From"]),
                                  to_address=str(message["To"]), subject=str(message["Subject"]), raw=message.as_string())
            db.add(row)
            db.commit()
        if self.simulate in ("timeout_after_accept", "timeout_unknown"):
            if self.simulate == "timeout_unknown":  # the message was in fact lost
                with SessionLocal() as db:
                    db.delete(db.get(FakeSentMessage, row.id))
                    db.commit()
            raise UncertainDispatch("Simulated: the connection ended before the server's answer arrived")
        return f"fake:{row.id}"

    def lookup_sent(self, message_id: str) -> bool | None:
        with SessionLocal() as db:
            return db.scalar(select(FakeSentMessage.id).where(FakeSentMessage.mailbox_id == self.mailbox_id, FakeSentMessage.message_id == message_id).limit(1)) is not None

    def fetch(self, folder, uid_validity, last_uid, limit):
        with SessionLocal() as db:
            rows = db.scalars(select(FakeInboundMessage).where(FakeInboundMessage.mailbox_id == self.mailbox_id, FakeInboundMessage.uid > last_uid)
                              .order_by(FakeInboundMessage.uid).limit(limit)).all()
            return 1, [RawMail(r.uid, r.raw.encode()) for r in rows]

    def test(self) -> str:
        return "Demo mailbox: messages stay in this database"
