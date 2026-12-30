from __future__ import annotations

import hashlib
import hmac
import json
import secrets

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from .config import get_settings
from .errors import ValidationFailed

_ph = PasswordHasher()  # Argon2id, library defaults
_DUMMY = _ph.hash("dummy-password-for-constant-work")


def hash_password(password: str) -> str:
    if len(password) < 12:
        raise ValidationFailed("Password must have at least 12 characters", "weak_password")
    if len(password) > 256:
        raise ValidationFailed("Password is too long", "weak_password")
    return _ph.hash(password)


def verify_password(password: str, hashed: str | None) -> bool:
    """Always does the hashing work, so unknown users are not distinguishable by timing."""
    try:
        ok = _ph.verify(hashed or _DUMMY, password[:256])
    except (VerificationError, InvalidHashError):
        return False
    return bool(ok and hashed)


def new_token() -> str:
    return secrets.token_urlsafe(32)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def keyed_hash(value: str, purpose: str) -> str:
    """HMAC used for suppression keys, so an erased address can still be honoured without being stored."""
    key = get_settings().secret_key.encode()
    return hmac.new(key, f"{purpose}:{value}".encode(), hashlib.sha256).hexdigest()


def normalize_email(address: str) -> str:
    local, _, domain = address.strip().rpartition("@")
    try:
        domain = domain.strip().lower().encode("idna").decode()
    except UnicodeError:
        domain = domain.lower()
    return f"{local.lower()}@{domain}"


def address_hash(address: str) -> str:
    return keyed_hash(normalize_email(address), "address")


def canonical_hash(payload) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()
