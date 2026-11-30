"""Stateful invariant verification for Phase 2 Layer 1.

Runs a deterministic randomized state-machine model (zero third-party dependencies)
asserting all core Phase 2 invariants after every interleaved step:
- Monotonic link_version per alias
- Strict never-reuse of allocated aliases (active, expired, or disabled)
- 410 Gone never collapses into 404 Not Found
- Disabled links remain permanently disabled
- Idempotency-Key replays return the exact original alias without duplicates
- Redirects never fail due to click-analytics outages or bounded cache eviction
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
import random
import unittest

from url_shortener.phase2 import (
    AliasConflictError,
    AliasGoneError,
    AliasNotFoundError,
    BoundedLruHotCache,
    ClickAggregatorWorker,
    CreateLinkCommand,
    InMemoryClickQueue,
    InMemoryIdempotencyRepository,
    InMemoryLinkRepository,
    InvalidTransitionError,
    LinkStatus,
    ManualClock,
    ProductionLinkService,
    VersionMismatchError,
)


@dataclass
class _ModelLink:
    alias: str
    owner_id: str
    normalized_url: str
    version: int
    disabled: bool
    expires_at: datetime | None


class Phase2StatefulPropertyTest(unittest.TestCase):
    def _run_randomized_trace(self, seed: int, steps: int = 250) -> None:
        rng = random.Random(seed)
        clock = ManualClock()
        links = InMemoryLinkRepository()
        idempotency = InMemoryIdempotencyRepository()
        # Deliberately tiny cache & click queue to exercise eviction + drop paths heavily
        cache = BoundedLruHotCache(max_entries=12)
        clicks = InMemoryClickQueue(max_queue_size=10)
        worker = ClickAggregatorWorker(clicks)
        service = ProductionLinkService(
            links=links,
            idempotency=idempotency,
            cache=cache,
            clicks=clicks,
            clock=clock,
            idempotency_ttl_seconds=120.0,
            negative_cache_ttl_seconds=10.0,
        )

        owners = ["alice", "bob", "carol"]
        model: dict[str, _ModelLink] = {}
        committed_keys: list[tuple[CreateLinkCommand, str, datetime]] = []
        all_allocated_aliases: set[str] = set()
        key_counter = 0

        for _ in range(steps):
            action = rng.choices(
                [
                    "create_generated",
                    "create_custom",
                    "replay_create",
                    "disable",
                    "set_expiration",
                    "resolve",
                    "advance_clock",
                    "toggle_outage",
                    "drain_clicks",
                ],
                weights=[20, 12, 12, 10, 10, 22, 6, 4, 4],
                k=1,
            )[0]

            now = clock.now()

            if action == "create_generated":
                key_counter += 1
                owner = rng.choice(owners)
                url = f"https://example.com/p/{rng.randint(1, 20)}"
                exp = now + timedelta(seconds=rng.randint(15, 90)) if rng.random() < 0.5 else None
                cmd = CreateLinkCommand(owner, url, f"k-{key_counter}", expires_at=exp)
                res = service.create_link(cmd)

                self.assertFalse(res.replayed)
                self.assertNotIn(res.record.alias, all_allocated_aliases)
                all_allocated_aliases.add(res.record.alias)
                model[res.record.alias] = _ModelLink(
                    alias=res.record.alias,
                    owner_id=owner,
                    normalized_url=res.record.normalized_url,
                    version=1,
                    disabled=False,
                    expires_at=exp,
                )
                committed_keys.append((cmd, res.record.alias, now + timedelta(seconds=120.0)))

            elif action == "create_custom":
                key_counter += 1
                owner = rng.choice(owners)
                alias = f"vanity-{rng.randint(1, 15)}"
                url = f"https://example.com/v/{rng.randint(1, 10)}"
                cmd = CreateLinkCommand(owner, url, f"kc-{key_counter}", custom_alias=alias)
                if alias in all_allocated_aliases:
                    with self.assertRaises(AliasConflictError):
                        service.create_link(cmd)
                else:
                    res = service.create_link(cmd)
                    self.assertFalse(res.replayed)
                    self.assertEqual(res.record.alias, alias)
                    all_allocated_aliases.add(alias)
                    model[alias] = _ModelLink(
                        alias=alias,
                        owner_id=owner,
                        normalized_url=res.record.normalized_url,
                        version=1,
                        disabled=False,
                        expires_at=None,
                    )
                    committed_keys.append((cmd, alias, now + timedelta(seconds=120.0)))

            elif action == "replay_create" and committed_keys:
                cmd, expected_alias, key_exp = rng.choice(committed_keys)
                if now < key_exp:
                    res = service.create_link(cmd)
                    self.assertTrue(res.replayed)
                    self.assertEqual(res.record.alias, expected_alias)

            elif action == "disable" and model:
                target = model[rng.choice(list(model))]
                if target.disabled:
                    with self.assertRaises(InvalidTransitionError):
                        service.disable_link(target.owner_id, target.alias, target.version)
                else:
                    # First verify stale version is rejected if version > 1
                    if target.version > 1:
                        with self.assertRaises(VersionMismatchError):
                            service.disable_link(target.owner_id, target.alias, target.version - 1)
                    updated = service.disable_link(target.owner_id, target.alias, target.version)
                    self.assertEqual(updated.link_version, target.version + 1)
                    self.assertEqual(updated.status, LinkStatus.DISABLED)
                    target.version = updated.link_version
                    target.disabled = True

            elif action == "set_expiration" and model:
                target = model[rng.choice(list(model))]
                new_exp = now + timedelta(seconds=rng.randint(20, 120))
                if target.disabled:
                    with self.assertRaises(InvalidTransitionError):
                        service.set_expiration(
                            target.owner_id, target.alias, new_exp, target.version
                        )
                else:
                    updated = service.set_expiration(
                        target.owner_id, target.alias, new_exp, target.version
                    )
                    self.assertEqual(updated.link_version, target.version + 1)
                    target.version = updated.link_version
                    target.expires_at = new_exp

            elif action == "resolve":
                if model and rng.random() < 0.8:
                    target = model[rng.choice(list(model))]
                    is_gone = target.disabled or (
                        target.expires_at is not None and now >= target.expires_at
                    )
                    if is_gone:
                        with self.assertRaises(AliasGoneError) as ctx:
                            service.resolve_link(target.alias)
                        expected_reason = "disabled" if target.disabled else "expired"
                        self.assertEqual(ctx.exception.reason, expected_reason)
                    else:
                        res = service.resolve_link(target.alias)
                        self.assertEqual(res.destination_url, target.normalized_url)
                        self.assertEqual(res.link_version, target.version)
                else:
                    unknown = f"unknown-{rng.randint(1, 50)}"
                    if unknown not in all_allocated_aliases:
                        with self.assertRaises(AliasNotFoundError):
                            service.resolve_link(unknown)

            elif action == "advance_clock":
                clock.advance(rng.randint(5, 35))

            elif action == "toggle_outage":
                clicks.simulate_outage = not clicks.simulate_outage

            elif action == "drain_clicks":
                worker.process_batch()

            # Global invariants checked after every single step
            self.assertLessEqual(cache.diagnostics().size, 12)
            self.assertEqual(links.count(), len(all_allocated_aliases))

    def test_state_machine_invariants_across_multiple_seeds(self) -> None:
        for seed in (1, 7, 42, 1337, 2026):
            with self.subTest(seed=seed):
                self._run_randomized_trace(seed=seed, steps=250)


if __name__ == "__main__":
    unittest.main()
