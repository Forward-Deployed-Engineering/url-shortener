"""Fixed-capacity, deterministic linear-probing in-memory URL shortener (Phase 1)."""

from collections.abc import Callable
from dataclasses import dataclass
import hashlib

from url_shortener.phase1.codec import decode_slot, encode_slot
from url_shortener.phase1.errors import CapacityExhaustedError, ShortCodeNotFoundError
from url_shortener.phase1.normalizer import normalize_url

DEFAULT_CAPACITY = 100_000


def default_hash_fn(normalized_url: str) -> int:
    """Deterministic, cross-platform 64-bit hash derived from SHA-256."""
    digest = hashlib.sha256(normalized_url.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big")


@dataclass(frozen=True, slots=True)
class Slot:
    """Immutable mapping stored in a single table slot."""

    code: str
    normalized_url: str


@dataclass(frozen=True, slots=True)
class CreateResult:
    """Outcome of a Phase 1 create operation."""

    code: str
    normalized_url: str
    created: bool


@dataclass(frozen=True, slots=True)
class TableDiagnostics:
    """Point-in-time metrics for practitioner inspection and benchmarking."""

    size: int
    capacity: int
    collision_count: int
    max_probe_length: int


class InMemoryUrlShortener:
    """Single-process, fixed-capacity open-addressing URL shortener.

    Invariants (see src/url_shortener/phase1/phase-1-state-machine.md):
    - Every valid HTTP(S) URL is canonically normalized prior to hashing.
    - Repeat creates for the same normalized URL always return the same short code,
      even when the table is full.
    - Hash collisions linearly probe subsequent slots with wrap-around and never
      overwrite an existing occupied slot.
    - Capacity exhaustion raises CapacityExhaustedError without mutating table state.
    - resolve(code) performs O(1) direct slot indexing via reversible Base62 decoding.
    """

    def __init__(
        self,
        capacity: int = DEFAULT_CAPACITY,
        hash_fn: Callable[[str], int] | None = None,
    ) -> None:
        if isinstance(capacity, bool) or not isinstance(capacity, int) or capacity < 1:
            raise ValueError(f"capacity must be a positive integer, got {capacity!r}")

        self._capacity = capacity
        self._hash_fn: Callable[[str], int] = hash_fn or default_hash_fn
        self._slots: list[Slot | None] = [None] * capacity
        self._size = 0
        self._collision_count = 0
        self._max_probe_length = 0

    @property
    def capacity(self) -> int:
        return self._capacity

    @property
    def size(self) -> int:
        return self._size

    @property
    def is_full(self) -> bool:
        return self._size == self._capacity

    def diagnostics(self) -> TableDiagnostics:
        """Return current occupancy and linear-probing statistics."""
        return TableDiagnostics(
            size=self._size,
            capacity=self._capacity,
            collision_count=self._collision_count,
            max_probe_length=self._max_probe_length,
        )

    def create_with_metadata(self, raw_url: str) -> CreateResult:
        """Normalize and shorten raw_url, returning code, normalized URL, and created flag.

        Raises:
            InvalidUrlError: If raw_url is not a valid HTTP(S) URL.
            CapacityExhaustedError: If the table is full and raw_url is not already stored.
        """
        normalized = normalize_url(raw_url)
        capacity = self._capacity
        slots = self._slots
        start = self._hash_fn(normalized) % capacity

        for step in range(capacity):
            idx = (start + step) % capacity
            slot = slots[idx]

            if slot is None:
                code = encode_slot(idx)
                slots[idx] = Slot(code=code, normalized_url=normalized)
                self._size += 1
                self._collision_count += step
                probe_length = step + 1
                if probe_length > self._max_probe_length:
                    self._max_probe_length = probe_length
                return CreateResult(code=code, normalized_url=normalized, created=True)

            if slot.normalized_url == normalized:
                return CreateResult(code=slot.code, normalized_url=normalized, created=False)

        raise CapacityExhaustedError(
            f"Table is full ({self._size}/{capacity} active mappings); cannot insert new URL."
        )

    def create(self, raw_url: str) -> str:
        """Normalize and shorten raw_url, returning its stable short code."""
        return self.create_with_metadata(raw_url).code

    def resolve(self, code: str) -> str:
        """Resolve a short code to its normalized destination URL in O(1) time.

        Raises:
            ShortCodeNotFoundError: If the code is invalid, out of bounds, or unassigned.
        """
        try:
            slot_idx = decode_slot(code)
        except ValueError as exc:
            raise ShortCodeNotFoundError(f"Unknown short code: {code!r}") from exc

        if not (0 <= slot_idx < self._capacity):
            raise ShortCodeNotFoundError(f"Unknown short code: {code!r}")

        slot = self._slots[slot_idx]
        if slot is None:
            raise ShortCodeNotFoundError(f"Unknown short code: {code!r}")

        return slot.normalized_url
