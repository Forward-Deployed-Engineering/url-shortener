import unittest

from url_shortener.phase1 import decode_slot, encode_slot


class CodecTest(unittest.TestCase):
    def test_boundary_values(self) -> None:
        self.assertEqual(encode_slot(0), "0")
        self.assertEqual(encode_slot(61), "Z")
        self.assertEqual(encode_slot(62), "10")
        self.assertEqual(decode_slot("0"), 0)
        self.assertEqual(decode_slot("Z"), 61)
        self.assertEqual(decode_slot("10"), 62)

    def test_bijection_across_full_phase1_range(self) -> None:
        seen_codes: set[str] = set()
        for idx in range(100_000):
            code = encode_slot(idx)
            self.assertNotIn(code, seen_codes)
            seen_codes.add(code)
            self.assertEqual(decode_slot(code), idx)

    def test_rejects_negative_or_non_int_slot_indices(self) -> None:
        for bad in (-1, -100, True, False, "5", 1.5):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    encode_slot(bad)  # type: ignore[arg-type]

    def test_rejects_empty_malformed_or_non_canonical_codes(self) -> None:
        for bad in ("", "00", "01", "0a", "abc!", "-1", " ", "ab/cd", None):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    decode_slot(bad)  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
