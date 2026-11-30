"""Transport-agnostic domain exceptions for Phase 1."""

from url_shortener.common.errors import InvalidUrlError, UrlShortenerError


class Phase1Error(UrlShortenerError):
    """Base exception for Phase 1 URL shortener domain errors."""


class CapacityExhaustedError(Phase1Error):
    """Raised when the fixed-capacity table is full and no existing match was found."""


class ShortCodeNotFoundError(Phase1Error):
    """Raised when a short code is malformed, out of bounds, or points to an empty slot."""


__all__ = [
    "CapacityExhaustedError",
    "InvalidUrlError",
    "Phase1Error",
    "ShortCodeNotFoundError",
]
