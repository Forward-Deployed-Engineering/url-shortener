"""Transport-agnostic domain exceptions for Phase 2."""

from typing import Literal

from url_shortener.common.errors import InvalidUrlError, UrlShortenerError


class Phase2Error(UrlShortenerError):
    """Base exception for Phase 2 production link engine errors."""


class UnauthorizedError(Phase2Error):
    """Caller is missing or failed authentication (maps to HTTP 401)."""


class ForbiddenError(Phase2Error):
    """Authenticated caller does not own the target link (maps to HTTP 403)."""


class InvalidRequestError(Phase2Error):
    """Caller omitted or malformed a required request field such as Idempotency-Key (HTTP 400)."""


class InvalidAliasError(Phase2Error):
    """Custom alias failed format or reserved-path validation (maps to HTTP 400)."""


class InvalidExpirationError(Phase2Error):
    """Expiration timestamp is malformed, timezone-naive, or not in the future (HTTP 400)."""


class AliasNotFoundError(Phase2Error):
    """Alias has never been allocated (maps to HTTP 404)."""


class AliasGoneError(Phase2Error):
    """Alias existed but is disabled or expired; never reused (maps to HTTP 410)."""

    def __init__(self, alias: str, reason: Literal["disabled", "expired"]) -> None:
        self.alias = alias
        self.reason = reason
        super().__init__(f"Alias {alias!r} is gone ({reason}).")


class AliasConflictError(Phase2Error):
    """Custom alias collides with an existing active, disabled, or expired alias (HTTP 409)."""


class IdempotencyMismatchError(Phase2Error):
    """Idempotency-Key was reused with a different canonical request payload (HTTP 409)."""


class VersionMismatchError(Phase2Error):
    """Optimistic concurrency CAS failed due to stale link_version (HTTP 409)."""

    def __init__(self, alias: str, expected_version: int, current_version: int) -> None:
        self.alias = alias
        self.expected_version = expected_version
        self.current_version = current_version
        super().__init__(
            f"Version mismatch for alias {alias!r}: expected {expected_version}, "
            f"current is {current_version}."
        )


class InvalidTransitionError(Phase2Error):
    """Requested lifecycle transition is illegal, e.g. mutating a disabled link (HTTP 409)."""


class AliasGenerationError(Phase2Error):
    """CSPRNG alias generator exhausted collision retry budget (HTTP 503)."""


__all__ = [
    "AliasConflictError",
    "AliasGenerationError",
    "AliasGoneError",
    "AliasNotFoundError",
    "ForbiddenError",
    "IdempotencyMismatchError",
    "InvalidAliasError",
    "InvalidExpirationError",
    "InvalidRequestError",
    "InvalidTransitionError",
    "InvalidUrlError",
    "Phase2Error",
    "UnauthorizedError",
    "VersionMismatchError",
]
