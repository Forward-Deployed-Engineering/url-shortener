"""Hexagonal port protocols decoupling Phase 2 business logic from infrastructure."""

from datetime import UTC, datetime, timedelta
from typing import Protocol

from url_shortener.phase2.models import (
    CacheEntry,
    ClickEvent,
    IdempotencyRecord,
    LinkRecord,
    LinkStatus,
)


class Clock(Protocol):
    """UTC clock abstraction enabling deterministic expiration testing."""

    def now(self) -> datetime: ...


class SystemClock:
    """Production UTC wall clock."""

    def now(self) -> datetime:
        return datetime.now(UTC)


class ManualClock:
    """Deterministic controllable UTC clock for Layer 1 unit and property tests."""

    def __init__(self, initial: datetime | None = None) -> None:
        if initial is None:
            self._current = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)
        else:
            if initial.tzinfo is None:
                raise ValueError("ManualClock requires a timezone-aware datetime.")
            self._current = initial.astimezone(UTC)

    def now(self) -> datetime:
        return self._current

    def advance(self, seconds: float) -> datetime:
        if seconds < 0:
            raise ValueError("Cannot move ManualClock backwards.")
        self._current = self._current + timedelta(seconds=seconds)
        return self._current


class LinkRepository(Protocol):
    """Authoritative storage port for link records."""

    def insert_unique(self, record: LinkRecord) -> bool:
        """Atomically insert record iff alias has never existed. Returns True on insert."""
        ...

    def get(self, alias: str) -> LinkRecord | None:
        """Fetch link record by alias, or None if never allocated."""
        ...

    def compare_and_swap_update(
        self,
        alias: str,
        owner_id: str,
        expected_version: int,
        *,
        status: LinkStatus,
        expires_at: datetime | None,
        updated_at: datetime,
    ) -> LinkRecord | None:
        """Atomically update link and increment link_version iff expected_version matches."""
        ...


class IdempotencyRepository(Protocol):
    """TTL-bounded storage port for safe create retry keys."""

    def get(
        self,
        owner_id: str,
        idempotency_key: str,
        *,
        now: datetime,
    ) -> IdempotencyRecord | None:
        """Return non-expired idempotency record, or None if absent/expired."""
        ...

    def reserve_pending(
        self,
        record: IdempotencyRecord,
        *,
        now: datetime,
    ) -> IdempotencyRecord | None:
        """Atomically reserve PENDING record if absent/expired; else return existing record."""
        ...

    def update_reserved_alias(
        self,
        owner_id: str,
        idempotency_key: str,
        reserved_alias: str,
    ) -> None:
        """Update reserved_alias on a PENDING record after a generated-alias resample."""
        ...

    def commit_success(
        self,
        owner_id: str,
        idempotency_key: str,
        response_record: LinkRecord,
    ) -> None:
        """Mark PENDING record COMMITTED with the persisted LinkRecord."""
        ...

    def commit_failure(
        self,
        owner_id: str,
        idempotency_key: str,
        error_code: str,
    ) -> None:
        """Mark PENDING record FAILED_COMMITTED for deterministic conflict replay."""
        ...


class HotCache(Protocol):
    """Bounded hot-cache port enforcing version-monotonic writes."""

    def get(self, alias: str, *, now: datetime) -> CacheEntry | None: ...

    def put_versioned(self, entry: CacheEntry) -> bool: ...

    def put_negative_404(
        self,
        alias: str,
        *,
        ttl_seconds: float,
        now: datetime,
    ) -> bool: ...


class ClickEventPublisher(Protocol):
    """Non-blocking click-event sink decoupled from redirect availability."""

    def publish_non_blocking(self, event: ClickEvent) -> bool: ...
