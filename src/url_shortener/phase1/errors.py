"""Transport-agnostic domain exceptions for Phase 1."""


class Phase1Error(Exception):
    """Base exception for all Phase 1 URL shortener domain errors."""


class InvalidUrlError(Phase1Error):
    """Raised when an input URL fails HTTP(S) validation or normalization."""


class CapacityExhaustedError(Phase1Error):
    """Raised when the fixed-capacity table is full and no existing match was found."""


class ShortCodeNotFoundError(Phase1Error):
    """Raised when a short code is malformed, out of bounds, or points to an empty slot."""
