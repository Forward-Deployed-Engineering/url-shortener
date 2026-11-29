import unittest

from url_shortener.phase1 import (
    DEFAULT_CAPACITY,
    CapacityExhaustedError,
    InMemoryUrlShortener,
)


class Scale100kTest(unittest.TestCase):
    def test_full_100k_capacity_no_overwrite_and_all_resolvable(self) -> None:
        store = InMemoryUrlShortener(capacity=DEFAULT_CAPACITY)
        codes: list[str] = []

        for i in range(DEFAULT_CAPACITY):
            url = f"https://example.com/item/{i}"
            code = store.create(url)
            codes.append(code)

        self.assertTrue(store.is_full)
        self.assertEqual(store.size, DEFAULT_CAPACITY)
        self.assertEqual(len(set(codes)), DEFAULT_CAPACITY)

        # 100,001st distinct URL must fail without overwriting any live slot
        with self.assertRaises(CapacityExhaustedError):
            store.create("https://example.com/item/overflow-100001")

        # Existing URLs remain idempotent even at 100% load
        first_hit = store.create_with_metadata("HTTPS://EXAMPLE.COM:443/item/0")
        self.assertFalse(first_hit.created)
        self.assertEqual(first_hit.code, codes[0])

        last_hit = store.create_with_metadata(f"https://example.com/item/{DEFAULT_CAPACITY - 1}")
        self.assertFalse(last_hit.created)
        self.assertEqual(last_hit.code, codes[-1])

        # Every single one of the 100,000 codes resolves back to its exact destination
        for i, code in enumerate(codes):
            self.assertEqual(store.resolve(code), f"https://example.com/item/{i}")


if __name__ == "__main__":
    unittest.main()
