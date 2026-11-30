from collections.abc import Callable
from datetime import timedelta
import threading
import unittest

from url_shortener.phase2 import (
    AliasConflictError,
    AliasGenerationError,
    AliasGoneError,
    AliasNotFoundError,
    BoundedLruHotCache,
    ClickAggregatorWorker,
    CreateLinkCommand,
    ForbiddenError,
    IdempotencyMismatchError,
    IdempotencyRecord,
    IdempotencyStatus,
    InMemoryClickQueue,
    InMemoryIdempotencyRepository,
    InMemoryLinkRepository,
    InvalidExpirationError,
    InvalidRequestError,
    InvalidTransitionError,
    InvalidUrlError,
    LinkRecord,
    LinkStatus,
    ManualClock,
    ProductionLinkService,
    UnauthorizedError,
    VersionMismatchError,
)


def _make_service(
    *,
    alias_generator: Callable[[], str] | None = None,
    cache_size: int = 100,
    click_queue_size: int = 100,
    idempotency_ttl_seconds: float = 3600.0,
    negative_cache_ttl_seconds: float = 15.0,
) -> tuple[
    ProductionLinkService,
    ManualClock,
    InMemoryLinkRepository,
    InMemoryIdempotencyRepository,
    BoundedLruHotCache,
    InMemoryClickQueue,
    ClickAggregatorWorker,
]:
    clock = ManualClock()
    links = InMemoryLinkRepository()
    idempotency = InMemoryIdempotencyRepository()
    cache = BoundedLruHotCache(max_entries=cache_size)
    clicks = InMemoryClickQueue(max_queue_size=click_queue_size)
    worker = ClickAggregatorWorker(clicks)

    kwargs = {
        "links": links,
        "idempotency": idempotency,
        "cache": cache,
        "clicks": clicks,
        "clock": clock,
        "idempotency_ttl_seconds": idempotency_ttl_seconds,
        "negative_cache_ttl_seconds": negative_cache_ttl_seconds,
    }
    if alias_generator is not None:
        kwargs["alias_generator"] = alias_generator

    service = ProductionLinkService(**kwargs)  # type: ignore[arg-type]
    return service, clock, links, idempotency, cache, clicks, worker


class ProductionLinkServiceTest(unittest.TestCase):
    def test_two_owners_shortening_same_url_receive_distinct_aliases(self) -> None:
        service, *_ = _make_service()

        r1 = service.create_link(
            CreateLinkCommand(
                owner_id="alice",
                raw_url="HTTPS://Example.COM:443/promo",
                idempotency_key="k1",
            )
        )
        r2 = service.create_link(
            CreateLinkCommand(
                owner_id="bob",
                raw_url="https://example.com/promo",
                idempotency_key="k1",
            )
        )

        self.assertFalse(r1.replayed)
        self.assertFalse(r2.replayed)
        self.assertNotEqual(r1.record.alias, r2.record.alias)
        self.assertEqual(r1.record.normalized_url, "https://example.com/promo")
        self.assertEqual(r2.record.normalized_url, "https://example.com/promo")
        self.assertEqual(r1.record.link_version, 1)

    def test_idempotency_replay_mismatch_ttl_and_pending_crash_recovery(self) -> None:
        service, clock, links, idempotency, *_ = _make_service(idempotency_ttl_seconds=60.0)

        cmd = CreateLinkCommand(
            owner_id="alice",
            raw_url="https://example.com/launch",
            idempotency_key="req-001",
            custom_alias="launch-2026",
        )
        first = service.create_link(cmd)
        replay = service.create_link(cmd)

        self.assertFalse(first.replayed)
        self.assertTrue(replay.replayed)
        self.assertEqual(first.record, replay.record)
        self.assertEqual(links.count(), 1)

        # Reusing same Idempotency-Key with a different URL raises 409 mismatch
        with self.assertRaises(IdempotencyMismatchError):
            service.create_link(
                CreateLinkCommand(
                    owner_id="alice",
                    raw_url="https://example.com/different",
                    idempotency_key="req-001",
                    custom_alias="launch-2026",
                )
            )

        # Simulate crash after DB insert but before idempotency commit (PENDING record)
        now = clock.now()
        crashed_alias = "Crashed1"
        crashed_cmd = CreateLinkCommand(
            owner_id="alice",
            raw_url="https://example.com/crash-safe",
            idempotency_key="req-crash",
        )
        crashed_record = LinkRecord(
            alias=crashed_alias,
            owner_id="alice",
            normalized_url="https://example.com/crash-safe",
            status=LinkStatus.ACTIVE,
            link_version=1,
            created_at=now,
            updated_at=now,
        )
        self.assertTrue(links.insert_unique(crashed_record))
        from url_shortener.phase2.service import _compute_payload_hash

        payload_hash = _compute_payload_hash("https://example.com/crash-safe", None, None)
        idempotency.reserve_pending(
            IdempotencyRecord(
                owner_id="alice",
                idempotency_key="req-crash",
                payload_hash=payload_hash,
                status=IdempotencyStatus.PENDING,
                reserved_alias=crashed_alias,
                created_at=now,
                expires_at=now + timedelta(seconds=60),
            ),
            now=now,
        )

        recovered = service.create_link(crashed_cmd)
        self.assertTrue(recovered.replayed)
        self.assertEqual(recovered.record.alias, crashed_alias)
        self.assertEqual(links.count(), 2)

        # After idempotency TTL expires, key is released and can be used for a new request
        clock.advance(61.0)
        fresh = service.create_link(
            CreateLinkCommand(
                owner_id="alice",
                raw_url="https://example.com/after-ttl",
                idempotency_key="req-001",
            )
        )
        self.assertFalse(fresh.replayed)
        self.assertNotEqual(fresh.record.alias, "launch-2026")

    def test_custom_alias_conflicts_and_never_reuse_across_disabled_and_expired(self) -> None:
        service, clock, *_ = _make_service()

        exp = clock.now() + timedelta(seconds=30)
        created_exp = service.create_link(
            CreateLinkCommand(
                owner_id="alice",
                raw_url="https://example.com/temp",
                idempotency_key="k-exp",
                custom_alias="summer-deal",
                expires_at=exp,
            )
        )
        created_dis = service.create_link(
            CreateLinkCommand(
                owner_id="alice",
                raw_url="https://example.com/dis",
                idempotency_key="k-dis",
                custom_alias="old-promo",
            )
        )

        # Active collision -> 409 (and exact retry replays 409)
        dup_cmd = CreateLinkCommand(
            owner_id="bob",
            raw_url="https://example.com/other",
            idempotency_key="k-bob-1",
            custom_alias="summer-deal",
        )
        with self.assertRaises(AliasConflictError):
            service.create_link(dup_cmd)
        with self.assertRaises(AliasConflictError):
            service.create_link(dup_cmd)

        # Disable old-promo and expire summer-deal
        service.disable_link("alice", created_dis.record.alias, expected_version=1)
        clock.advance(31.0)

        # Neither disabled nor expired alias may ever be reused
        with self.assertRaises(AliasConflictError):
            service.create_link(
                CreateLinkCommand(
                    owner_id="bob",
                    raw_url="https://example.com/hijack1",
                    idempotency_key="k-bob-2",
                    custom_alias=created_dis.record.alias,
                )
            )
        with self.assertRaises(AliasConflictError):
            service.create_link(
                CreateLinkCommand(
                    owner_id="bob",
                    raw_url="https://example.com/hijack2",
                    idempotency_key="k-bob-3",
                    custom_alias=created_exp.record.alias,
                )
            )

    def test_generated_alias_collision_resamples_and_exhaustion_raises(self) -> None:
        seq = iter(["DupAlias", "DupAlias", "Fresh123"])
        service, *_ = _make_service(alias_generator=lambda: next(seq))

        first = service.create_link(
            CreateLinkCommand("alice", "https://example.com/1", "k1")
        )
        second = service.create_link(
            CreateLinkCommand("alice", "https://example.com/2", "k2")
        )
        self.assertEqual(first.record.alias, "DupAlias")
        self.assertEqual(second.record.alias, "Fresh123")

        # Exhaust retry budget when generator always collides
        stuck_service, *_ = _make_service(alias_generator=lambda: "Always00")
        stuck_service.create_link(CreateLinkCommand("alice", "https://example.com/1", "k1"))
        with self.assertRaises(AliasGenerationError):
            stuck_service.create_link(CreateLinkCommand("alice", "https://example.com/2", "k2"))

    def test_management_ownership_and_concurrent_cas_allows_exactly_one_winner(self) -> None:
        service, clock, *_ = _make_service()
        res = service.create_link(
            CreateLinkCommand("alice", "https://example.com/race", "k-race")
        )
        alias = res.record.alias

        # Unknown alias -> 404; wrong owner -> 403
        with self.assertRaises(AliasNotFoundError):
            service.disable_link("alice", "no-such-alias", expected_version=1)
        with self.assertRaises(ForbiddenError):
            service.disable_link("bob", alias, expected_version=1)

        # Race 2 threads at expected_version=1: one sets expiration, one disables
        barrier = threading.Barrier(2)
        outcomes: list[str] = []
        outcomes_lock = threading.Lock()

        def do_disable() -> None:
            barrier.wait()
            try:
                updated = service.disable_link("alice", alias, expected_version=1)
                with outcomes_lock:
                    outcomes.append(f"disable_ok:v{updated.link_version}")
            except VersionMismatchError as exc:
                with outcomes_lock:
                    outcomes.append(f"version_mismatch:cur={exc.current_version}")

        def do_expire() -> None:
            barrier.wait()
            try:
                updated = service.set_expiration(
                    "alice",
                    alias,
                    clock.now() + timedelta(hours=1),
                    expected_version=1,
                )
                with outcomes_lock:
                    outcomes.append(f"expire_ok:v{updated.link_version}")
            except (VersionMismatchError, InvalidTransitionError) as exc:
                with outcomes_lock:
                    outcomes.append(f"rejected:{type(exc).__name__}")

        t1 = threading.Thread(target=do_disable)
        t2 = threading.Thread(target=do_expire)
        t1.start()
        t2.start()
        t1.join(timeout=5.0)
        t2.join(timeout=5.0)

        winners = [o for o in outcomes if o.endswith(":v2")]
        losers = [o for o in outcomes if not o.endswith(":v2")]
        self.assertEqual(len(winners), 1, f"Expected exactly 1 CAS winner, got {outcomes}")
        self.assertEqual(len(losers), 1, f"Expected exactly 1 CAS loser, got {outcomes}")

    def test_disabled_tombstone_is_permanent_and_404_vs_410_remain_distinct(self) -> None:
        service, clock, _, _, cache, _, _ = _make_service()

        # Unknown -> 404 (and negative cached)
        with self.assertRaises(AliasNotFoundError):
            service.resolve_link("never-existed")
        self.assertEqual(cache.diagnostics().misses, 1)
        with self.assertRaises(AliasNotFoundError):
            service.resolve_link("never-existed")
        self.assertEqual(cache.diagnostics().hits, 1)

        # Create active link with 20s expiration
        created = service.create_link(
            CreateLinkCommand(
                owner_id="alice",
                raw_url="https://example.com/ephemeral",
                idempotency_key="k-eph",
                expires_at=clock.now() + timedelta(seconds=20),
            )
        )
        alias = created.record.alias

        # Active -> 302 (warm cache hit)
        resolved = service.resolve_link(alias)
        self.assertEqual(resolved.destination_url, "https://example.com/ephemeral")
        self.assertTrue(resolved.cache_hit)

        # Advance clock past expiry -> 410 Gone (reason="expired"), NOT 404
        clock.advance(20.0)
        with self.assertRaises(AliasGoneError) as ctx_exp:
            service.resolve_link(alias)
        self.assertEqual(ctx_exp.exception.reason, "expired")

        # Owner disables permanently via CAS (v1 -> v2) -> 410 Gone (reason="disabled")
        disabled = service.disable_link("alice", alias, expected_version=1)
        self.assertEqual(disabled.link_version, 2)
        with self.assertRaises(AliasGoneError) as ctx_dis:
            service.resolve_link(alias)
        self.assertEqual(ctx_dis.exception.reason, "disabled")

        # Cannot re-enable or set expiration on a permanently disabled link
        with self.assertRaises(InvalidTransitionError):
            service.set_expiration(
                "alice",
                alias,
                clock.now() + timedelta(hours=1),
                expected_version=2,
            )
        with self.assertRaises(InvalidTransitionError):
            service.disable_link("alice", alias, expected_version=2)

    def test_analytics_fault_isolation_and_minute_bucket_aggregation(self) -> None:
        service, clock, _, _, _, clicks, worker = _make_service(click_queue_size=2)
        created = service.create_link(
            CreateLinkCommand("alice", "https://example.com/stats", "k-stats")
        )
        alias = created.record.alias

        # First 2 clicks enqueue normally; 3rd overflows bounded queue but redirect still succeeds
        for _ in range(3):
            res = service.resolve_link(alias, referrer="https://news.ycombinator.com")
            self.assertEqual(res.destination_url, "https://example.com/stats")

        self.assertEqual(clicks.enqueued_count, 2)
        self.assertEqual(clicks.dropped_count, 1)
        self.assertEqual(service.analytics_emit_failures, 1)

        # Drain and verify minute-bucket aggregation
        processed = worker.process_batch()
        self.assertEqual(processed, 2)
        self.assertEqual(worker.total_clicks(alias), 2)
        self.assertEqual(worker.minute_bucket_clicks(alias, clock.now()), 2)

        # Simulate complete broker outage: redirect MUST still succeed with 0 redirect errors
        clicks.simulate_outage = True
        res_outage = service.resolve_link(alias)
        self.assertEqual(res_outage.destination_url, "https://example.com/stats")
        self.assertEqual(service.analytics_emit_failures, 2)

        # Recover broker and verify subsequent clicks aggregate in the new minute bucket
        clicks.simulate_outage = False
        clock.advance(65.0)
        service.resolve_link(alias)
        worker.process_batch()
        self.assertEqual(worker.total_clicks(alias), 3)
        self.assertEqual(worker.minute_bucket_clicks(alias, clock.now()), 1)

    def test_auth_and_input_validation_errors(self) -> None:
        service, clock, *_ = _make_service()
        with self.assertRaises(UnauthorizedError):
            service.create_link(CreateLinkCommand("", "https://example.com/a", "k1"))
        with self.assertRaises(InvalidRequestError):
            service.create_link(CreateLinkCommand("alice", "https://example.com/a", "   "))
        with self.assertRaises(InvalidUrlError):
            service.create_link(CreateLinkCommand("alice", "ftp://example.com/a", "k1"))
        with self.assertRaises(InvalidExpirationError):
            service.create_link(
                CreateLinkCommand(
                    "alice",
                    "https://example.com/a",
                    "k1",
                    expires_at=clock.now() - timedelta(seconds=1),
                )
            )


if __name__ == "__main__":
    unittest.main()
