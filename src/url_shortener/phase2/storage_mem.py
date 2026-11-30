"""Thread-safe in-memory storage adapters for Phase 2 Layer 1 testing."""

from dataclasses import replace
from datetime import datetime
import threading

from url_shortener.phase2.models import (
    IdempotencyRecord,
    IdempotencyStatus,
    LinkRecord,
    LinkStatus,
)


class InMemoryLinkRepository:
    """In-memory LinkRepository enforcing never-reuse uniqueness and atomic CAS."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._links: dict[str, LinkRecord] = {}

    def insert_unique(self, record: LinkRecord) -> bool:
        with self._lock:
            if record.alias in self._links:
                return False
            self._links[record.alias] = record
            return True

    def get(self, alias: str) -> LinkRecord | None:
        with self._lock:
            return self._links.get(alias)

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
        with self._lock:
            current = self._links.get(alias)
            if current is None:
                return None
            if current.owner_id != owner_id or current.link_version != expected_version:
                return None

            updated = replace(
                current,
                status=status,
                expires_at=expires_at,
                link_version=current.link_version + 1,
                updated_at=updated_at,
            )
            self._links[alias] = updated
            return updated

    def count(self) -> int:
        with self._lock:
            return len(self._links)


class InMemoryIdempotencyRepository:
    """Thread-safe TTL-bounded in-memory IdempotencyRepository."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._records: dict[tuple[str, str], IdempotencyRecord] = {}

    def _get_live_unlocked(
        self,
        owner_id: str,
        idempotency_key: str,
        now: datetime,
    ) -> IdempotencyRecord | None:
        key = (owner_id, idempotency_key)
        record = self._records.get(key)
        if record is None:
            return None
        if now >= record.expires_at:
            del self._records[key]
            return None
        return record

    def get(
        self,
        owner_id: str,
        idempotency_key: str,
        *,
        now: datetime,
    ) -> IdempotencyRecord | None:
        with self._lock:
            return self._get_live_unlocked(owner_id, idempotency_key, now)

    def reserve_pending(
        self,
        record: IdempotencyRecord,
        *,
        now: datetime,
    ) -> IdempotencyRecord | None:
        with self._lock:
            existing = self._get_live_unlocked(record.owner_id, record.idempotency_key, now)
            if existing is not None:
                return existing
            self._records[(record.owner_id, record.idempotency_key)] = record
            return None

    def update_reserved_alias(
        self,
        owner_id: str,
        idempotency_key: str,
        reserved_alias: str,
    ) -> None:
        with self._lock:
            key = (owner_id, idempotency_key)
            current = self._records.get(key)
            if current is not None and current.status is IdempotencyStatus.PENDING:
                self._records[key] = replace(current, reserved_alias=reserved_alias)

    def commit_success(
        self,
        owner_id: str,
        idempotency_key: str,
        response_record: LinkRecord,
    ) -> None:
        with self._lock:
            key = (owner_id, idempotency_key)
            current = self._records.get(key)
            if current is not None:
                self._records[key] = replace(
                    current,
                    status=IdempotencyStatus.COMMITTED,
                    reserved_alias=response_record.alias,
                    response_record=response_record,
                    error_code=None,
                )

    def commit_failure(
        self,
        owner_id: str,
        idempotency_key: str,
        error_code: str,
    ) -> None:
        with self._lock:
            key = (owner_id, idempotency_key)
            current = self._records.get(key)
            if current is not None:
                self._records[key] = replace(
                    current,
                    status=IdempotencyStatus.FAILED_COMMITTED,
                    response_record=None,
                    error_code=error_code,
                )
