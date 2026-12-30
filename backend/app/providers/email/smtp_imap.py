"""SMTP submission and IMAP synchronization for the operator's own mailbox.

TLS certificates are always verified. Authentication is a password/app password (LOGIN/PLAIN) or XOAUTH2 with an access
token supplied by the operator's own token process. Folders are opened read-only: nothing is moved, deleted or marked.
"""
from __future__ import annotations

import base64
import imaplib
import re
import smtplib
import ssl
from email.message import EmailMessage

from ...core.config import get_settings
from ...core.errors import ProviderAuthError, ProviderBadRequest, ProviderTransient, SendRejected, UncertainDispatch, ValidationFailed
from .base import RawMail

MAX_MESSAGE = 2_000_000
_HOST = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?$")


def validate_config(c: dict) -> dict:
    out = {}
    for side, ports in (("smtp", {465, 587}), ("imap", {993})):
        host, port, security = c.get(f"{side}_host"), int(c.get(f"{side}_port") or (587 if side == "smtp" else 993)), c.get(f"{side}_security") or ("starttls" if side == "smtp" else "tls")
        if not host or not _HOST.match(host):
            raise ValidationFailed(f"The {side.upper()} host name is not valid", fields={f"{side}_host": "Invalid"})
        if security not in ("tls", "starttls"):
            raise ValidationFailed("Mail connections must use TLS or STARTTLS", fields={f"{side}_security": "Invalid"})
        if port not in ports and not get_settings().allow_private_mail_hosts:
            raise ValidationFailed(f"Port {port} is not a standard {side.upper()} submission port", fields={f"{side}_port": "Invalid"})
        out.update({f"{side}_host": host.lower(), f"{side}_port": port, f"{side}_security": security})
    if not c.get("username"):
        raise ValidationFailed("A user name is needed", fields={"username": "Required"})
    if c.get("auth", "password") not in ("password", "xoauth2"):
        raise ValidationFailed("Unknown authentication method")
    out.update(username=c["username"], auth=c.get("auth", "password"), sent_folder=c.get("sent_folder") or None)
    return out


class SmtpImapMailbox:
    name = "smtp_imap"
    external = True

    def __init__(self, config: dict, secret: str, *, ssl_context: ssl.SSLContext | None = None, timeout: float = 20):
        self.c, self._secret, self.timeout = config, secret, timeout
        self.ctx = ssl_context or ssl.create_default_context()

    def _guard(self, side: str) -> None:
        """An administrator form must not become a probe of the internal network."""
        if get_settings().allow_private_mail_hosts:
            return
        from ..fetch import resolve_public
        try:
            resolve_public(self.c[f"{side}_host"], self.c[f"{side}_port"])
        except Exception as exc:
            raise ProviderBadRequest(f"The {side.upper()} host is not a reachable public server") from exc

    def _xoauth2(self) -> str:
        return f"user={self.c['username']}\x01auth=Bearer {self._secret}\x01\x01"

    def _smtp(self) -> smtplib.SMTP:
        self._guard("smtp")
        host, port = self.c["smtp_host"], self.c["smtp_port"]
        if self.c["smtp_security"] == "tls":
            s: smtplib.SMTP = smtplib.SMTP_SSL(host, port, timeout=self.timeout, context=self.ctx)
        else:
            s = smtplib.SMTP(host, port, timeout=self.timeout)
            s.starttls(context=self.ctx)  # raises when the server does not offer it: no plaintext fallback
        s.ehlo_or_helo_if_needed()
        if self.c["auth"] == "xoauth2":
            code, _ = s.docmd("AUTH", "XOAUTH2 " + base64.b64encode(self._xoauth2().encode()).decode())
            if code != 235:
                raise smtplib.SMTPAuthenticationError(code, b"XOAUTH2 refused")
        else:
            s.login(self.c["username"], self._secret)
        return s

    def send(self, message: EmailMessage) -> str:
        sender = message["From"].addresses[0].addr_spec
        recipient = message["To"].addresses[0].addr_spec
        data = message.as_bytes(policy=message.policy.clone(linesep="\r\n"))
        try:
            s = self._smtp()
        except smtplib.SMTPAuthenticationError as exc:
            raise SendRejected("The mail server refused the sign-in", code="auth_failed", scope="mailbox") from exc
        except (ssl.SSLError, smtplib.SMTPNotSupportedError) as exc:
            raise SendRejected("A verified TLS connection could not be made", code="tls_failed", scope="mailbox") from exc
        except ProviderBadRequest as exc:
            raise SendRejected(exc.message, code="bad_host", scope="mailbox") from exc
        except (OSError, smtplib.SMTPException) as exc:
            raise SendRejected("The mail server could not be reached", code="connect_failed", transient=True) from exc
        try:
            # Until DATA is transmitted the server cannot have accepted the message, so failures here are definite.
            try:
                for step, args in ((s.mail, (sender,)), (s.rcpt, (recipient,))):
                    code, reply = step(*args)
                    if code not in (250, 251):
                        text = reply.decode(errors="replace")[:200]
                        raise SendRejected(f"Refused by the mail server ({code}): {text}", code="recipient_refused" if step == s.rcpt else "sender_refused",
                                           transient=400 <= code < 500, scope="recipient" if step == s.rcpt else "mailbox")
            except (OSError, smtplib.SMTPException) as exc:
                raise SendRejected("The connection was lost before the message was handed over", code="connect_failed", transient=True) from exc
            try:
                code, reply = s.data(data)
            except smtplib.SMTPDataError as exc:
                raise SendRejected(f"The server refused the message ({exc.smtp_code})", code="content_refused", transient=400 <= exc.smtp_code < 500) from exc
            except (OSError, smtplib.SMTPException) as exc:
                raise UncertainDispatch(f"The connection ended while the message was being handed over ({type(exc).__name__})") from exc
            if code != 250:
                raise SendRejected(f"The server refused the message ({code})", code="content_refused", transient=400 <= code < 500)
            return reply.decode(errors="replace")[:200]
        finally:
            try:
                s.quit()
            except (OSError, smtplib.SMTPException):
                s.close()

    def _imap(self) -> imaplib.IMAP4:
        self._guard("imap")
        try:
            if self.c["imap_security"] == "tls":
                box: imaplib.IMAP4 = imaplib.IMAP4_SSL(self.c["imap_host"], self.c["imap_port"], ssl_context=self.ctx, timeout=self.timeout)
            else:
                box = imaplib.IMAP4(self.c["imap_host"], self.c["imap_port"], timeout=self.timeout)
                box.starttls(self.ctx)
        except ssl.SSLError as exc:
            raise ProviderBadRequest("A verified TLS connection to the IMAP server could not be made") from exc
        except (TimeoutError, OSError, imaplib.IMAP4.error) as exc:
            raise ProviderTransient("The IMAP server could not be reached") from exc
        try:
            if self.c["auth"] == "xoauth2":
                box.authenticate("XOAUTH2", lambda _: self._xoauth2().encode())
            else:
                box.login(self.c["username"], self._secret)
        except imaplib.IMAP4.error as exc:
            raise ProviderAuthError("The IMAP server refused the sign-in") from exc
        return box

    @staticmethod
    def _quote(folder: str) -> str:
        if re.search(r'[\r\n"\\]', folder):
            raise ProviderBadRequest("The folder name contains characters that are not allowed")
        return f'"{folder}"'

    def _select(self, box, folder: str) -> int:
        status, _ = box.select(self._quote(folder), readonly=True)
        if status != "OK":
            raise ProviderBadRequest(f"The mail folder '{folder}' was not found")
        _, data = box.response("UIDVALIDITY")
        return int(data[0]) if data and data[0] else 0

    def fetch(self, folder, uid_validity, last_uid, limit):
        box = self._imap()
        try:
            validity = self._select(box, folder)
            start = last_uid + 1 if validity == uid_validity else 1
            status, data = box.uid("SEARCH", None, f"UID {start}:*")
            if status != "OK":
                raise ProviderTransient("The IMAP search failed")
            uids = sorted(u for u in (int(x) for x in (data[0] or b"").split()) if u >= start)[:limit]
            out = []
            for uid in uids:
                _, size_data = box.uid("FETCH", str(uid), "(RFC822.SIZE)")
                m = re.search(rb"RFC822\.SIZE (\d+)", b" ".join(x if isinstance(x, bytes) else x[0] for x in size_data if x))
                big = bool(m and int(m.group(1)) > MAX_MESSAGE)
                _, parts = box.uid("FETCH", str(uid), "(BODY.PEEK[HEADER])" if big else "(BODY.PEEK[])")
                raw = next((p[1] for p in parts if isinstance(p, tuple)), b"")
                if raw:
                    out.append(RawMail(uid, raw, big))
            return validity, out
        except (OSError, imaplib.IMAP4.error) as exc:
            raise ProviderTransient("The IMAP connection failed during synchronization") from exc
        finally:
            self._bye(box)

    def lookup_sent(self, message_id: str) -> bool | None:
        folder = self.c.get("sent_folder")
        if not folder or '"' in message_id:
            return None
        box = self._imap()
        try:
            self._select(box, folder)
            status, data = box.uid("SEARCH", None, f'HEADER Message-ID "{message_id}"')
            return bool(data and data[0]) if status == "OK" else None
        except (OSError, imaplib.IMAP4.error):
            return None
        finally:
            self._bye(box)

    @staticmethod
    def _bye(box) -> None:
        try:
            box.logout()
        except (OSError, imaplib.IMAP4.error):
            pass

    def test(self) -> str:
        try:
            s = self._smtp()
            s.quit()
        except smtplib.SMTPAuthenticationError as exc:
            raise ProviderAuthError("The mail server refused the sign-in") from exc
        except (OSError, smtplib.SMTPException) as exc:
            raise ProviderTransient(f"SMTP connection failed ({type(exc).__name__})") from exc
        box = self._imap()
        self._bye(box)
        return "Signed in to SMTP and IMAP over verified TLS. No message was sent."
