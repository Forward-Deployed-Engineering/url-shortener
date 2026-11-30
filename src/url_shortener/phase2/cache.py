"""Bounded LRU hot cache with version-monotonic writes and short-TTL negative 404 caching."""

from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timedelta
import threading

from url_shortener.phase2.models import CacheEntry, CacheEntryKind


@dataclass(frozen=True, slots=True)
class CacheDiagnostics:
    """Point-in-time cache metrics for verification and observability."""

    size: int
    max_entries: int
    hits: int
    misses: int
    evictions: int
    stale_writes_rejected: int


class BoundedLruHotCache:
    """Thread-safe bounded LRU cache implementing Phase 2 hot-cache invariants.

    Invariants:
    - Entry count never exceeds max_entries (evicts least-recently-used entry).
    - Versioned writes (ACTIVE / GONE) never overwrite a higher link_version.
    - At the same link_version, GONE takes precedence over ACTIVE so an expired/disabled
      entry cannot regress back to ACTIVE without a higher-version CAS update.
    - Short-TTL NEGATIVE_404 entries expire automatically and never overwrite ACTIVE/GONE.
    """

    def __init__(self, max_entries: int = 10_000) -> None:
        if isinstance(max_entries, bool) or not isinstance(max_entries, int) or max_entries < 1:
            raise ValueError(f"max_entries must be a positive integer, got {max_entries!r}")
        self._max_entries = max_entries
        self._lock = threading.Lock()
        self._entries: OrderedDict[str, CacheEntry] = OrderedDict()
        self._hits = 0
        self._misses = 0
        self._evictions = 0
        self._stale_writes_rejected = 0

    def _evict_if_needed_unlocked(self) -> None:
        while len(self._entries) > self._max_entries:
            self._entries.popitem(last=False)
            self._evictions += 1

    def get(self, alias: str, *, now: datetime) -> CacheEntry | None:
        with self._lock:
            entry = self._entries.get(alias)
            if entry is None:
                self._misses += 1
                return None

            if entry.cache_expires_at is not None and now >= entry.cache_expires_at:
                del self._entries[alias]
                self._misses += 1
                return None

            self._entries.move_to_end(alias)
            self._hits += 1
            return entry

    def put_versioned(self, entry: CacheEntry) -> bool:
        if entry.kind is CacheEntryKind.NEGATIVE_404:
            raise ValueError("Use put_negative_404() for NEGATIVE_404 entries.")

        with self._lock:
            existing = self._entries.get(entry.alias)
            if existing is not None and existing.kind is not CacheEntryKind.NEGATIVE_404:
                if entry.link_version < existing.link_version:
                    self._stale_writes_rejected += 1
                    return False
                if (
                    entry.link_version == existing.link_version
                    and existing.kind is CacheEntryKind.GONE
                    and entry.kind is CacheEntryKind.ACTIVE
                ):
                    self._stale_writes_rejected += 1
                    return False

            self._entries[entry.alias] = entry
            self._entries.move_to_end(entry.alias)
            self._evict_if_needed_unlocked()
            return True

    def put_negative_404(
        self,
        alias: str,
        *,
        ttl_seconds: float,
        now: datetime,
    ) -> bool:
        if ttl_seconds <= 0:
            raise ValueError(f"ttl_seconds must be > 0, got {ttl_seconds!r}")

        with self._lock:
            existing = self._entries.get(alias)
            if existing is not None and existing.kind is not CacheEntryKind.NEGATIVE_404:
                self._stale_writes_rejected += 1
                return False

            self._entries[alias] = CacheEntry(
                kind=CacheEntryKind.NEGATIVE_404,
                alias=alias,
                link_version=0,
                cache_expires_at=now + timedelta(seconds=ttl_seconds),
            )
            self._entries.move_to_end(alias)
            self._evict_if_needed_unlocked()
            return True

    def diagnostics(self) -> CacheDiagnostics:
        with self._lock:
            return CacheDiagnostics(
                size=len(self._entries),
                max_entries=self._max_entries,
                hits=self._hits,
                misses=self._misses,
                evictions=self._evictions,
                stale_writes_rejected=self._stale_writes_rejected,
            )
