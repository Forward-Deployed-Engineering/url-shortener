import re
import unittest

from url_shortener.phase2 import (
    GENERATED_ALIAS_LENGTH,
    RESERVED_ALIASES,
    InvalidAliasError,
    generate_random_alias,
    validate_custom_alias,
)


class AliasGeneratorTest(unittest.TestCase):
    def test_generated_aliases_are_8_char_case_sensitive_base62(self) -> None:
        pattern = re.compile(rf"^[0-9a-zA-Z]{{{GENERATED_ALIAS_LENGTH}}}$")
        samples = [generate_random_alias() for _ in range(250)]
        for alias in samples:
            self.assertRegex(alias, pattern)
        # Unpredictable CSPRNG samples should not collide in a 250-sample draw
        self.assertEqual(len(set(samples)), 250)

    def test_validate_custom_alias_accepts_valid_tokens(self) -> None:
        for valid in ("abc", "Spring-Sale_2026", "A" * 64, "my_link-1"):
            with self.subTest(valid=valid):
                self.assertEqual(validate_custom_alias(valid), valid)

    def test_validate_custom_alias_rejects_bad_syntax_and_reserved_paths(self) -> None:
        invalid_cases = [
            "",
            "ab",
            "a" * 65,
            "bad/slash",
            "has space",
            "bad!char",
            "API",
            "HealthZ",
            *RESERVED_ALIASES,
        ]
        for bad in invalid_cases:
            with self.subTest(bad=bad):
                with self.assertRaises(InvalidAliasError):
                    validate_custom_alias(bad)


if __name__ == "__main__":
    unittest.main()
