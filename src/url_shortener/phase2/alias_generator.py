"""Unpredictable 8-char Base62 alias generator and custom-alias validator (ADR 0003)."""

from collections.abc import Callable
import re
import secrets

from url_shortener.phase2.errors import InvalidAliasError

BASE62_ALPHABET = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
GENERATED_ALIAS_LENGTH = 8
_CUSTOM_ALIAS_PATTERN = re.compile(r"^[0-9a-zA-Z_-]{3,64}$")

RESERVED_ALIASES = frozenset(
    {
        "admin",
        "api",
        "health",
        "healthz",
        "links",
        "metrics",
        "ready",
        "readyz",
        "shorten",
        "v1",
    }
)


def validate_custom_alias(alias: str) -> str:
    """Validate a caller-supplied custom alias against syntax and reserved paths.

    Raises:
        InvalidAliasError: If alias is not a valid 3..64 char URL-safe token or is reserved.
    """
    if not isinstance(alias, str) or not _CUSTOM_ALIAS_PATTERN.fullmatch(alias):
        raise InvalidAliasError(
            "Custom alias must be 3 to 64 characters matching [0-9a-zA-Z_-]."
        )
    if alias.lower() in RESERVED_ALIASES:
        raise InvalidAliasError(f"Custom alias {alias!r} is reserved.")
    return alias


def generate_random_alias(
    length: int = GENERATED_ALIAS_LENGTH,
    randbelow: Callable[[int], int] = secrets.randbelow,
) -> str:
    """Generate a cryptographically unpredictable case-sensitive Base62 alias."""
    if length < 1:
        raise ValueError(f"length must be >= 1, got {length!r}")
    alphabet_len = len(BASE62_ALPHABET)
    return "".join(BASE62_ALPHABET[randbelow(alphabet_len)] for _ in range(length))
