from __future__ import annotations

from ..core.config import get_settings, resolve_secret
from ..core.errors import ProviderNotConfigured
from ..models import Mailbox

_override = None


def override(factory) -> None:
    """Test hook: factory(mailbox) -> adapter."""
    global _override
    _override = factory


def adapter(mailbox: Mailbox):
    if _override:
        return _override(mailbox)
    if mailbox.adapter == "fake":
        if not get_settings().is_demo:
            raise ProviderNotConfigured("The demo mailbox only exists in demo mode")
        from ..providers.email.fake import FakeMailbox
        return FakeMailbox(mailbox.id, mailbox.config.get("simulate"))
    if get_settings().is_demo:
        raise ProviderNotConfigured("Real mail servers are never contacted in demo mode")
    secret = resolve_secret(mailbox.secret_ref)
    if not secret:
        raise ProviderNotConfigured(f"The secret {mailbox.secret_ref or '(none)'} is not set on the server")
    from ..providers.email.smtp_imap import SmtpImapMailbox
    return SmtpImapMailbox(mailbox.config, secret)
