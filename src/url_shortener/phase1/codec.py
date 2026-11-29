"""Reversible canonical Base62 slot codec for O(1) Phase 1 resolution."""

BASE62_ALPHABET = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
_BASE = len(BASE62_ALPHABET)
_CHAR_TO_VALUE = {ch: idx for idx, ch in enumerate(BASE62_ALPHABET)}


def encode_slot(slot_idx: int) -> str:
    """Encode a non-negative slot index into its canonical Base62 short code."""
    if isinstance(slot_idx, bool) or not isinstance(slot_idx, int) or slot_idx < 0:
        raise ValueError(f"slot_idx must be a non-negative integer, got {slot_idx!r}")

    if slot_idx == 0:
        return BASE62_ALPHABET[0]

    chars: list[str] = []
    n = slot_idx
    while n > 0:
        n, rem = divmod(n, _BASE)
        chars.append(BASE62_ALPHABET[rem])
    chars.reverse()
    return "".join(chars)


def decode_slot(code: str) -> int:
    """Decode a canonical Base62 short code back to its slot index.

    Non-canonical leading zeros (e.g., '00', '0a') are rejected so every slot
    maps to exactly one external short code.
    """
    if not isinstance(code, str) or not code:
        raise ValueError("Short code must be a non-empty string.")

    if len(code) > 1 and code[0] == BASE62_ALPHABET[0]:
        raise ValueError(f"Non-canonical Base62 code with leading zero: {code!r}")

    value = 0
    for ch in code:
        digit = _CHAR_TO_VALUE.get(ch)
        if digit is None:
            raise ValueError(f"Invalid Base62 character {ch!r} in code {code!r}")
        value = value * _BASE + digit
    return value
