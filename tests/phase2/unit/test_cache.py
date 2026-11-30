from datetime import UTC, datetime, timedelta
import unittest

from url_shortener.phase2 import (
    BoundedLruHotCache,
    CacheEntry,
    CacheEntryKind,
    ManualClock,
)


class BoundedLruHotCacheTest(unittest.TestCase):
    def test_bounded_lru_evicts_least_recently_used_entry(self) -> None:
        clock = ManualClock()
        cache = BoundedLruHotCache(max_entries=2)

        for alias in ("a1", "a2"):
            cache.put_versioned(
                CacheEntry(
                    kind=CacheEntryKind.ACTIVE,
                    alias=alias,
                    link_version=1,
                    normalized_url=f"https://example.com/{alias}",
                )
            )

        # Touch a1 so a2 becomes the least-recently-used key
        self.assertIsNotNone(cache.get("a1", now=clock.now()))

        cache.put_versioned(
            CacheEntry(
                kind=CacheEntryKind.ACTIVE,
                alias="a3",
                link_version=1,
                normalized_url="https://example.com/a3",
            )
        )

        diag = cache.diagnostics()
        self.assertEqual(diag.size, 2)
        self.assertEqual(diag.evictions, 1)
        self.assertIsNotNone(cache.get("a1", now=clock.now()))
        self.assertIsNone(cache.get("a2", now=clock.now()))
        self.assertIsNotNone(cache.get("a3", now=clock.now()))

    def test_version_monotonicity_rejects_stale_cache_writes(self) -> None:
        clock = ManualClock()
        cache = BoundedLruHotCache(max_entries=8)

        # Write v=2 GONE (disabled)
        self.assertTrue(
            cache.put_versioned(
                CacheEntry(
                    kind=CacheEntryKind.GONE,
                    alias="sale",
                    link_version=2,
                    gone_reason="disabled",
                )
            )
        )

        # Out-of-order v=1 ACTIVE write must be rejected
        self.assertFalse(
            cache.put_versioned(
                CacheEntry(
                    kind=CacheEntryKind.ACTIVE,
                    alias="sale",
                    link_version=1,
                    normalized_url="https://example.com/sale",
                )
            )
        )

        # Same-version ACTIVE write cannot revert same-version GONE
        self.assertFalse(
            cache.put_versioned(
                CacheEntry(
                    kind=CacheEntryKind.ACTIVE,
                    alias="sale",
                    link_version=2,
                    normalized_url="https://example.com/sale",
                )
            )
        )

        # Higher-version v=3 ACTIVE write (e.g., expiration extended via CAS) succeeds
        self.assertTrue(
            cache.put_versioned(
                CacheEntry(
                    kind=CacheEntryKind.ACTIVE,
                    alias="sale",
                    link_version=3,
                    normalized_url="https://example.com/sale",
                    expires_at=datetime(2026, 1, 2, tzinfo=UTC),
                )
            )
        )

        entry = cache.get("sale", now=clock.now())
        self.assertIsNotNone(entry)
        assert entry is not None
        self.assertEqual(entry.kind, CacheEntryKind.ACTIVE)
        self.assertEqual(entry.link_version, 3)
        self.assertEqual(cache.diagnostics().stale_writes_rejected, 2)

    def test_negative_404_expires_after_ttl_and_does_not_overwrite_live_entry(self) -> None:
        clock = ManualClock()
        cache = BoundedLruHotCache(max_entries=8)

        self.assertTrue(cache.put_negative_404("missing", ttl_seconds=10.0, now=clock.now()))
        hit = cache.get("missing", now=clock.now())
        self.assertIsNotNone(hit)
        assert hit is not None
        self.assertEqual(hit.kind, CacheEntryKind.NEGATIVE_404)

        # Advances past 10s TTL -> miss
        clock.advance(10.0)
        self.assertIsNone(cache.get("missing", now=clock.now()))

        # Creating a real entry replaces NEGATIVE_404; subsequent NEGATIVE_404 cannot clobber it
        self.assertTrue(cache.put_negative_404("later", ttl_seconds=10.0, now=clock.now()))
        self.assertTrue(
            cache.put_versioned(
                CacheEntry(
                    kind=CacheEntryKind.ACTIVE,
                    alias="later",
                    link_version=1,
                    normalized_url="https://example.com/later",
                    expires_at=clock.now() + timedelta(hours=1),
                )
            )
        )
        self.assertFalse(cache.put_negative_404("later", ttl_seconds=10.0, now=clock.now()))
        live = cache.get("later", now=clock.now())
        self.assertIsNotNone(live)
        assert live is not None
        self.assertEqual(live.kind, CacheEntryKind.ACTIVE)


if __name__ == "__main__":
    unittest.main()
