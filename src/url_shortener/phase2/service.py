"""Phase 2 ProductionLinkService implementing the core state machines.

See src/url_shortener/phase2/phase-2-state-machine.md for exact state diagrams:
- Write path: authenticated create with Idempotency-Key + 8-char Base62 / custom alias.
- Management path: owner-checked disable / set_expiration via monotonic link_version CAS.
- Read path: bounded hot-cache lookup + storage read-through + non-blocking click emit.
"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
import hashlib
import json

from url_shortener.common.normalizer import normalize_url
from url_shortener.phase2.alias_generator import (
    generate_random_alias,
    validate_custom_alias,
)
from url_shortener.phase2.errors import (
    AliasConflictError,
    AliasGenerationError,
    AliasGoneError,
    AliasNotFoundError,
    ForbiddenError,
    IdempotencyMismatchError,
    InvalidExpirationError,
    InvalidRequestError,
    InvalidTransitionError,
    UnauthorizedError,
    VersionMismatchError,
)
from url_shortener.phase2.models import (
    CacheEntry,
    CacheEntryKind,
    ClickEvent,
    CreateLinkCommand,
    CreateLinkResult,
    IdempotencyRecord,
    IdempotencyStatus,
    LinkRecord,
    LinkStatus,
    ResolveResult,
)
from url_shortener.phase2.ports import (
    ClickEventPublisher,
    Clock,
    HotCache,
    IdempotencyRepository,
    LinkRepository,
    SystemClock,
)

DEFAULT_IDEMPOTENCY_TTL_SECONDS = 24 * 60 * 60
DEFAULT_NEGATIVE_CACHE_TTL_SECONDS = 15.0
DEFAULT_MAX_ALIAS_GENERATION_ATTEMPTS = 5


def _require_owner(owner_id: str) -> str:
    if not isinstance(owner_id, str) or not owner_id.strip():
        raise UnauthorizedError("Authenticated owner_id is required.")
    return owner_id


def _normalize_utc_expiration(expires_at: datetime | None) -> datetime | None:
    if expires_at is None:
        return None
    if not isinstance(expires_at, datetime) or expires_at.tzinfo is None:
        raise InvalidExpirationError("expires_at must be a timezone-aware datetime.")
    return expires_at.astimezone(UTC)


def _require_future_expiration(expires_at: datetime | None, *, now: datetime) -> datetime | None:
    utc_exp = _normalize_utc_expiration(expires_at)
    if utc_exp is not None and utc_exp <= now:
        raise InvalidExpirationError("expires_at must be strictly in the future.")
    return utc_exp


def _compute_payload_hash(
    normalized_url: str,
    custom_alias: str | None,
    expires_at: datetime | None,
) -> str:
    canonical = json.dumps(
        {
            "custom_alias": custom_alias,
            "expires_at": expires_at.isoformat() if expires_at is not None else None,
            "normalized_url": normalized_url,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class ProductionLinkService:
    """Transport-agnostic Phase 2 link engine backed by hexagonal ports."""

    def __init__(
        self,
        *,
        links: LinkRepository,
        idempotency: IdempotencyRepository,
        cache: HotCache,
        clicks: ClickEventPublisher,
        clock: Clock | None = None,
        alias_generator: Callable[[], str] = generate_random_alias,
        idempotency_ttl_seconds: float = DEFAULT_IDEMPOTENCY_TTL_SECONDS,
        negative_cache_ttl_seconds: float = DEFAULT_NEGATIVE_CACHE_TTL_SECONDS,
        max_generation_attempts: int = DEFAULT_MAX_ALIAS_GENERATION_ATTEMPTS,
    ) -> None:
        self._links = links
        self._idempotency = idempotency
        self._cache = cache
        self._clicks = clicks
        self._clock: Clock = clock if clock is not None else SystemClock()
        self._alias_generator = alias_generator
        self._idempotency_ttl_seconds = idempotency_ttl_seconds
        self._negative_cache_ttl_seconds = negative_cache_ttl_seconds
        self._max_generation_attempts = max_generation_attempts
        self._analytics_emit_failures = 0

    @property
    def analytics_emit_failures(self) -> int:
        return self._analytics_emit_failures

    def _emit_click_non_blocking(self, event: ClickEvent) -> None:
        try:
            accepted = self._clicks.publish_non_blocking(event)
            if not accepted:
                self._analytics_emit_failures += 1
        except Exception:
            self._analytics_emit_failures += 1

    def _cache_active_record(self, record: LinkRecord) -> None:
        self._cache.put_versioned(
            CacheEntry(
                kind=CacheEntryKind.ACTIVE,
                alias=record.alias,
                link_version=record.link_version,
                normalized_url=record.normalized_url,
                expires_at=record.expires_at,
            )
        )

    def _cache_gone_record(
        self,
        alias: str,
        link_version: int,
        reason: str,
    ) -> None:
        gone_reason = "disabled" if reason == "disabled" else "expired"
        self._cache.put_versioned(
            CacheEntry(
                kind=CacheEntryKind.GONE,
                alias=alias,
                link_version=link_version,
                gone_reason=gone_reason,
            )
        )

    def create_link(self, cmd: CreateLinkCommand) -> CreateLinkResult:
        """Create a generated or custom alias safely under (owner_id, Idempotency-Key)."""
        owner_id = _require_owner(cmd.owner_id)
        if not isinstance(cmd.idempotency_key, str) or not cmd.idempotency_key.strip():
            raise InvalidRequestError("Idempotency-Key must be a non-empty string.")

        now = self._clock.now()
        normalized_url = normalize_url(cmd.raw_url)
        expires_at = _normalize_utc_expiration(cmd.expires_at)
        custom_alias = (
            validate_custom_alias(cmd.custom_alias) if cmd.custom_alias is not None else None
        )
        payload_hash = _compute_payload_hash(normalized_url, custom_alias, expires_at)

        existing = self._idempotency.get(owner_id, cmd.idempotency_key, now=now)
        if existing is not None:
            if existing.payload_hash != payload_hash:
                raise IdempotencyMismatchError(
                    f"Idempotency-Key {cmd.idempotency_key!r} was already used with a "
                    "different request payload."
                )
            if existing.status is IdempotencyStatus.COMMITTED:
                assert existing.response_record is not None
                return CreateLinkResult(record=existing.response_record, replayed=True)
            if existing.status is IdempotencyStatus.FAILED_COMMITTED:
                raise AliasConflictError(
                    f"Custom alias {existing.reserved_alias!r} is already allocated."
                )

        if existing is None:
            _require_future_expiration(expires_at, now=now)

        initial_alias = custom_alias if custom_alias is not None else self._alias_generator()
        pending = IdempotencyRecord(
            owner_id=owner_id,
            idempotency_key=cmd.idempotency_key,
            payload_hash=payload_hash,
            status=IdempotencyStatus.PENDING,
            reserved_alias=initial_alias,
            created_at=now,
            expires_at=now + timedelta(seconds=self._idempotency_ttl_seconds),
        )

        existing = self._idempotency.reserve_pending(pending, now=now)
        if existing is not None:
            if existing.payload_hash != payload_hash:
                raise IdempotencyMismatchError(
                    f"Idempotency-Key {cmd.idempotency_key!r} was already used with a "
                    "different request payload."
                )
            if existing.status is IdempotencyStatus.COMMITTED:
                assert existing.response_record is not None
                return CreateLinkResult(record=existing.response_record, replayed=True)
            if existing.status is IdempotencyStatus.FAILED_COMMITTED:
                raise AliasConflictError(
                    f"Custom alias {existing.reserved_alias!r} is already allocated."
                )

            # PENDING recovery after a partial failure between storage insert and commit
            persisted = self._links.get(existing.reserved_alias)
            if (
                persisted is not None
                and persisted.owner_id == owner_id
                and persisted.normalized_url == normalized_url
            ):
                self._idempotency.commit_success(owner_id, cmd.idempotency_key, persisted)
                self._cache_active_record(persisted)
                return CreateLinkResult(record=persisted, replayed=True)

            candidate_alias = existing.reserved_alias
        else:
            candidate_alias = initial_alias

        if custom_alias is not None:
            record = LinkRecord(
                alias=custom_alias,
                owner_id=owner_id,
                normalized_url=normalized_url,
                status=LinkStatus.ACTIVE,
                link_version=1,
                created_at=now,
                updated_at=now,
                expires_at=expires_at,
            )
            if not self._links.insert_unique(record):
                self._idempotency.commit_failure(owner_id, cmd.idempotency_key, "ALIAS_CONFLICT")
                raise AliasConflictError(f"Custom alias {custom_alias!r} is already allocated.")

            self._idempotency.commit_success(owner_id, cmd.idempotency_key, record)
            self._cache_active_record(record)
            return CreateLinkResult(record=record, replayed=False)

        # Generated alias path: attempt insert with bounded CSPRNG collision retry
        alias = candidate_alias
        for attempt in range(self._max_generation_attempts):
            if attempt > 0:
                alias = self._alias_generator()
                self._idempotency.update_reserved_alias(owner_id, cmd.idempotency_key, alias)

            record = LinkRecord(
                alias=alias,
                owner_id=owner_id,
                normalized_url=normalized_url,
                status=LinkStatus.ACTIVE,
                link_version=1,
                created_at=now,
                updated_at=now,
                expires_at=expires_at,
            )
            if self._links.insert_unique(record):
                self._idempotency.commit_success(owner_id, cmd.idempotency_key, record)
                self._cache_active_record(record)
                return CreateLinkResult(record=record, replayed=False)

        raise AliasGenerationError(
            f"Unable to allocate unique generated alias after "
            f"{self._max_generation_attempts} attempts."
        )

    def _load_owned_link(self, owner_id: str, alias: str) -> LinkRecord:
        _require_owner(owner_id)
        current = self._links.get(alias)
        if current is None:
            raise AliasNotFoundError(f"Alias {alias!r} not found.")
        if current.owner_id != owner_id:
            raise ForbiddenError(f"Owner {owner_id!r} does not own alias {alias!r}.")
        return current

    def disable_link(self, owner_id: str, alias: str, expected_version: int) -> LinkRecord:
        """Permanently disable an owned link using monotonic link_version CAS."""
        current = self._load_owned_link(owner_id, alias)
        if current.link_version != expected_version:
            raise VersionMismatchError(alias, expected_version, current.link_version)
        if current.status is LinkStatus.DISABLED:
            raise InvalidTransitionError(f"Alias {alias!r} is already permanently disabled.")

        now = self._clock.now()
        updated = self._links.compare_and_swap_update(
            alias=alias,
            owner_id=owner_id,
            expected_version=expected_version,
            status=LinkStatus.DISABLED,
            expires_at=current.expires_at,
            updated_at=now,
        )
        if updated is None:
            latest = self._links.get(alias)
            latest_version = latest.link_version if latest is not None else expected_version
            raise VersionMismatchError(alias, expected_version, latest_version)

        self._cache_gone_record(updated.alias, updated.link_version, "disabled")
        return updated

    def set_expiration(
        self,
        owner_id: str,
        alias: str,
        expires_at: datetime | None,
        expected_version: int,
    ) -> LinkRecord:
        """Set or update expiration on an owned non-disabled link via link_version CAS."""
        now = self._clock.now()
        validated_exp = _require_future_expiration(expires_at, now=now)
        current = self._load_owned_link(owner_id, alias)
        if current.status is LinkStatus.DISABLED:
            raise InvalidTransitionError(
                f"Alias {alias!r} is permanently disabled and cannot be modified."
            )
        if current.link_version != expected_version:
            raise VersionMismatchError(alias, expected_version, current.link_version)

        updated = self._links.compare_and_swap_update(
            alias=alias,
            owner_id=owner_id,
            expected_version=expected_version,
            status=LinkStatus.ACTIVE,
            expires_at=validated_exp,
            updated_at=now,
        )
        if updated is None:
            latest = self._links.get(alias)
            latest_version = latest.link_version if latest is not None else expected_version
            raise VersionMismatchError(alias, expected_version, latest_version)

        self._cache_active_record(updated)
        return updated

    def resolve_link(
        self,
        alias: str,
        *,
        referrer: str | None = None,
        user_agent_hash: str | None = None,
    ) -> ResolveResult:
        """Resolve a public alias via hot cache + storage, emitting clicks asynchronously."""
        now = self._clock.now()
        cached = self._cache.get(alias, now=now)

        if cached is not None:
            if cached.kind is CacheEntryKind.NEGATIVE_404:
                raise AliasNotFoundError(f"Alias {alias!r} not found.")
            if cached.kind is CacheEntryKind.GONE:
                raise AliasGoneError(alias, cached.gone_reason or "disabled")

            if cached.expires_at is not None and now >= cached.expires_at:
                self._cache_gone_record(alias, cached.link_version, "expired")
                raise AliasGoneError(alias, "expired")

            assert cached.normalized_url is not None
            self._emit_click_non_blocking(
                ClickEvent(
                    alias=alias,
                    occurred_at=now,
                    referrer=referrer,
                    user_agent_hash=user_agent_hash,
                )
            )
            return ResolveResult(
                alias=alias,
                destination_url=cached.normalized_url,
                link_version=cached.link_version,
                cache_hit=True,
            )

        record = self._links.get(alias)
        if record is None:
            self._cache.put_negative_404(
                alias,
                ttl_seconds=self._negative_cache_ttl_seconds,
                now=now,
            )
            raise AliasNotFoundError(f"Alias {alias!r} not found.")

        gone_reason = record.gone_reason(now)
        if gone_reason is not None:
            self._cache_gone_record(record.alias, record.link_version, gone_reason)
            raise AliasGoneError(alias, gone_reason)

        self._cache_active_record(record)
        self._emit_click_non_blocking(
            ClickEvent(
                alias=alias,
                occurred_at=now,
                referrer=referrer,
                user_agent_hash=user_agent_hash,
            )
        )
        return ResolveResult(
            alias=record.alias,
            destination_url=record.normalized_url,
            link_version=record.link_version,
            cache_hit=False,
        )
