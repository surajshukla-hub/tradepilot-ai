from __future__ import annotations

from dataclasses import dataclass
from email.message import EmailMessage
from typing import Protocol


@dataclass
class RawMail:
    uid: int
    raw: bytes
    oversized: bool = False


class MailAdapter(Protocol):
    name: str
    external: bool

    def send(self, message: EmailMessage) -> str:
        """Returns a transport receipt. Raises SendRejected (definitely not sent) or UncertainDispatch."""
        ...

    def lookup_sent(self, message_id: str) -> bool | None:
        """True when a sent copy exists, False when the lookup worked and found none, None when unsupported."""
        ...

    def fetch(self, folder: str, uid_validity: int | None, last_uid: int, limit: int) -> tuple[int, list[RawMail]]: ...

    def test(self) -> str: ...
