"""Exception taxonomy. Every error returned by the API has a stable code."""
from __future__ import annotations


class AppError(Exception):
    status = 400
    code = "bad_request"
    retryable = False

    def __init__(self, message: str, code: str | None = None, *, fields: dict | None = None, details=None):
        super().__init__(message)
        self.message = message
        self.code = code or self.code
        self.fields = fields
        self.details = details


class NotFound(AppError):
    status, code = 404, "not_found"


class Unauthorized(AppError):
    status, code = 401, "unauthenticated"


class Forbidden(AppError):
    status, code = 403, "forbidden"


class Conflict(AppError):
    status, code = 409, "conflict"


class InvalidTransition(Conflict):
    code = "invalid_transition"


class ValidationFailed(AppError):
    status, code = 422, "validation_failed"


class PolicyBlocked(AppError):
    status, code = 409, "policy_blocked"


class RateLimited(AppError):
    status, code, retryable = 429, "rate_limited", True


# Provider and job failures. `retryable` drives the worker's backoff decision.
class ProviderError(AppError):
    status, code = 502, "provider_error"


class ProviderNotConfigured(ProviderError):
    status, code = 409, "provider_not_configured"


class ProviderAuthError(ProviderError):
    code = "provider_auth"


class ProviderQuota(ProviderError):
    code, retryable = "provider_quota", True


class ProviderTransient(ProviderError):
    code, retryable = "provider_transient", True


class ProviderBadRequest(ProviderError):
    code = "provider_bad_request"


class ProviderInvalidOutput(ProviderError):
    code = "provider_invalid_output"


class BudgetExceeded(AppError):
    status, code = 409, "budget_exceeded"


class Cancelled(AppError):
    status, code = 409, "cancelled"


class FetchBlocked(AppError):
    status, code = 422, "fetch_blocked"


class UncertainDispatch(Exception):
    """The transport may have accepted the message. Never retried automatically."""


class SendRejected(Exception):
    """The transport definitely did not accept the message."""

    def __init__(self, message: str, *, code: str, transient: bool = False, scope: str = "recipient"):
        super().__init__(message)
        self.code, self.transient, self.scope = code, transient, scope
