"""Immutable domain value objects and lifecycle enums for Phase 2."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Literal


class LinkStatus(StrEnum):
    """Stored lifecycle state of an allocated link."""

    ACTIVE = "ACTIVE"
    DISABLED = "DISABLED"


class IdempotencyStatus(StrEnum):
    """Lifecycle state of an idempotency reservation record."""

    PENDING = "PENDING"
    COMMITTED = "COMMITTED"
    FAILED_COMMITTED = "FAILED_COMMITTED"


class CacheEntryKind(StrEnum):
    """Distinct cache entry classifications for the bounded hot cache."""

    ACTIVE = "ACTIVE"
    GONE = "GONE"
    NEGATIVE_404 = "NEGATIVE_404"


@dataclass(frozen=True, slots=True)
class LinkRecord:
    """Authoritative persistent representation of a shortened link."""

    alias: str
    owner_id: str
    normalized_url: str
    status: LinkStatus
    link_version: int
    created_at: datetime
    updated_at: datetime
    expires_at: datetime | None = None

    def is_expired(self, now: datetime) -> bool:
        return self.expires_at is not None and now >= self.expires_at

    def is_gone(self, now: datetime) -> bool:
        return self.status is LinkStatus.DISABLED or self.is_expired(now)

    def gone_reason(self, now: datetime) -> Literal["disabled", "expired"] | None:
        if self.status is LinkStatus.DISABLED:
            return "disabled"
        if self.is_expired(now):
            return "expired"
        return None


@dataclass(frozen=True, slots=True)
class CreateLinkCommand:
    """Authenticated create request payload."""

    owner_id: str
    raw_url: str
    idempotency_key: str
    custom_alias: str | None = None
    expires_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class CreateLinkResult:
    """Outcome of create_link distinguishing fresh creation vs. idempotent replay."""

    record: LinkRecord
    replayed: bool


@dataclass(frozen=True, slots=True)
class IdempotencyRecord:
    """TTL-bounded record tracking safe create retries per (owner_id, idempotency_key)."""

    owner_id: str
    idempotency_key: str
    payload_hash: str
    status: IdempotencyStatus
    reserved_alias: str
    created_at: datetime
    expires_at: datetime
    response_record: LinkRecord | None = None
    error_code: str | None = None


@dataclass(frozen=True, slots=True)
class CacheEntry:
    """Version-tagged entry held in the bounded hot cache."""

    kind: CacheEntryKind
    alias: str
    link_version: int
    normalized_url: str | None = None
    expires_at: datetime | None = None
    cache_expires_at: datetime | None = None
    gone_reason: Literal["disabled", "expired"] | None = None


@dataclass(frozen=True, slots=True)
class ClickEvent:
    """Asynchronous click telemetry emitted off the critical redirect path."""

    alias: str
    occurred_at: datetime
    referrer: str | None = None
    user_agent_hash: str | None = None


@dataclass(frozen=True, slots=True)
class ResolveResult:
    """Successful redirect resolution returned by resolve_link."""

    alias: str
    destination_url: str
    link_version: int
    cache_hit: bool
