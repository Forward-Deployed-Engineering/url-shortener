import unittest

from url_shortener.phase1 import (
    CapacityExhaustedError,
    InMemoryUrlShortener,
    InvalidUrlError,
    ShortCodeNotFoundError,
    encode_slot,
)


class TableTest(unittest.TestCase):
    def test_rejects_invalid_capacity(self) -> None:
        for bad in (0, -5, True, "10"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    InMemoryUrlShortener(capacity=bad)  # type: ignore[arg-type]

    def test_idempotent_create_across_equivalent_unnormalized_urls(self) -> None:
        store = InMemoryUrlShortener(capacity=16)

        first = store.create_with_metadata("HTTPS://Example.COM:443/docs/../guide?ref=A")
        second = store.create_with_metadata("https://example.com/guide?ref=A")

        self.assertTrue(first.created)
        self.assertFalse(second.created)
        self.assertEqual(first.code, second.code)
        self.assertEqual(first.normalized_url, "https://example.com/guide?ref=A")
        self.assertEqual(second.normalized_url, first.normalized_url)
        self.assertEqual(store.size, 1)
        self.assertEqual(store.resolve(first.code), "https://example.com/guide?ref=A")

    def test_forced_collisions_probe_linearly_with_wrap_around_and_no_overwrite(self) -> None:
        # Force every URL to hash initially to slot 6 in a capacity-8 table:
        # probe order must be 6 -> 7 -> 0 -> 1 -> ...
        store = InMemoryUrlShortener(capacity=8, hash_fn=lambda _: 6)

        urls = [f"https://example.com/item/{i}" for i in range(4)]
        codes = [store.create(url) for url in urls]

        expected_slots = [6, 7, 0, 1]
        self.assertEqual(codes, [encode_slot(idx) for idx in expected_slots])

        for code, url in zip(codes, urls, strict=True):
            self.assertEqual(store.resolve(code), url)

        diag = store.diagnostics()
        self.assertEqual(diag.size, 4)
        self.assertEqual(diag.capacity, 8)
        # Collisions: 0 + 1 + 2 + 3 = 6
        self.assertEqual(diag.collision_count, 6)
        self.assertEqual(diag.max_probe_length, 4)

        # Repeating a collided URL returns its original code without changing diagnostics
        repeat = store.create_with_metadata(urls[3])
        self.assertFalse(repeat.created)
        self.assertEqual(repeat.code, codes[3])
        self.assertEqual(store.diagnostics(), diag)

    def test_full_table_rejects_new_urls_without_overwriting_and_allows_idempotent_hits(self) -> None:
        store = InMemoryUrlShortener(capacity=8, hash_fn=lambda _: 5)

        urls = [f"https://example.com/u/{i}" for i in range(8)]
        mapping = {url: store.create(url) for url in urls}

        self.assertTrue(store.is_full)
        self.assertEqual(store.size, 8)
        diag_before = store.diagnostics()

        # New distinct URL must fail cleanly without mutating any slot or diagnostics
        with self.assertRaises(CapacityExhaustedError):
            store.create("https://example.com/u/overflow")

        self.assertEqual(store.diagnostics(), diag_before)

        # Every existing URL still hits idempotently on a full table and resolves cleanly
        for url, expected_code in mapping.items():
            hit = store.create_with_metadata(url)
            self.assertFalse(hit.created)
            self.assertEqual(hit.code, expected_code)
            self.assertEqual(store.resolve(expected_code), url)

    def test_resolve_returns_not_found_for_empty_out_of_bounds_or_malformed_codes(self) -> None:
        store = InMemoryUrlShortener(capacity=10)
        active_code = store.create("https://example.com/active")
        self.assertEqual(store.resolve(active_code), "https://example.com/active")

        # Find an unoccupied slot code within bounds
        empty_code = next(
            encode_slot(i) for i in range(10) if encode_slot(i) != active_code
        )
        out_of_bounds_code = encode_slot(10)

        for unknown in (empty_code, out_of_bounds_code, "", "00", "01", "bad!code"):
            with self.subTest(unknown=unknown):
                with self.assertRaises(ShortCodeNotFoundError):
                    store.resolve(unknown)

    def test_invalid_url_does_not_mutate_table(self) -> None:
        store = InMemoryUrlShortener(capacity=8)
        with self.assertRaises(InvalidUrlError):
            store.create("javascript:alert(1)")
        self.assertEqual(store.size, 0)
        self.assertEqual(store.diagnostics().collision_count, 0)


if __name__ == "__main__":
    unittest.main()
