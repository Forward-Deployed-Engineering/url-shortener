"""Phase 1 — Single-process, fixed-capacity in-memory URL shortener core."""

from url_shortener.phase1.codec import BASE62_ALPHABET, decode_slot, encode_slot
from url_shortener.phase1.errors import (
    CapacityExhaustedError,
    InvalidUrlError,
    Phase1Error,
    ShortCodeNotFoundError,
)
from url_shortener.phase1.normalizer import normalize_url
from url_shortener.phase1.table import (
    DEFAULT_CAPACITY,
    CreateResult,
    InMemoryUrlShortener,
    Slot,
    TableDiagnostics,
    default_hash_fn,
)

__all__ = [
    "BASE62_ALPHABET",
    "DEFAULT_CAPACITY",
    "CapacityExhaustedError",
    "CreateResult",
    "InMemoryUrlShortener",
    "InvalidUrlError",
    "Phase1Error",
    "ShortCodeNotFoundError",
    "Slot",
    "TableDiagnostics",
    "decode_slot",
    "default_hash_fn",
    "encode_slot",
    "normalize_url",
]
