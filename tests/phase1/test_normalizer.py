import unittest

from url_shortener.phase1 import InvalidUrlError, normalize_url


class NormalizerTest(unittest.TestCase):
    def test_lowercases_scheme_and_host_and_adds_root_path(self) -> None:
        self.assertEqual(
            normalize_url("HTTP://Example.COM"),
            "http://example.com/",
        )
        self.assertEqual(
            normalize_url("HTTPS://Sub.Domain.ORG"),
            "https://sub.domain.org/",
        )

    def test_strips_default_ports_and_preserves_custom_ports(self) -> None:
        self.assertEqual(normalize_url("http://example.com:80/a"), "http://example.com/a")
        self.assertEqual(normalize_url("https://example.com:443/a"), "https://example.com/a")
        self.assertEqual(normalize_url("http://example.com:443/a"), "http://example.com:443/a")
        self.assertEqual(normalize_url("https://example.com:80/a"), "https://example.com:80/a")
        self.assertEqual(normalize_url("https://example.com:8443/a"), "https://example.com:8443/a")

    def test_resolves_rfc3986_dot_segments(self) -> None:
        self.assertEqual(
            normalize_url("https://example.com/a/b/c/./../../g"),
            "https://example.com/a/g",
        )
        self.assertEqual(
            normalize_url("https://example.com/a/b/../c/"),
            "https://example.com/a/c/",
        )
        self.assertEqual(
            normalize_url("https://example.com/a/b/.."),
            "https://example.com/a/",
        )
        self.assertEqual(
            normalize_url("https://example.com/../../outside"),
            "https://example.com/outside",
        )

    def test_preserves_case_sensitive_path_query_and_fragment(self) -> None:
        url = "HTTPS://Example.COM:443/CasePath/Item?Key=Val&b=2#SectionOne"
        self.assertEqual(
            normalize_url(url),
            "https://example.com/CasePath/Item?Key=Val&b=2#SectionOne",
        )
        self.assertNotEqual(
            normalize_url("https://example.com/Guide"),
            normalize_url("https://example.com/guide"),
        )

    def test_empty_path_with_query_normalizes_to_root_slash(self) -> None:
        self.assertEqual(
            normalize_url("https://example.com?x=1"),
            normalize_url("https://example.com/?x=1"),
        )

    def test_ipv6_host_normalization(self) -> None:
        self.assertEqual(
            normalize_url("HTTP://[2001:DB8::1]:80/status"),
            "http://[2001:db8::1]/status",
        )
        self.assertEqual(
            normalize_url("https://[::1]:8443/health"),
            "https://[::1]:8443/health",
        )

    def test_rejects_invalid_urls(self) -> None:
        invalid_cases = [
            "",
            "   ",
            "https://example.com/has space",
            "https://example.com/has\ttab",
            "https://example.com/has\nnewline",
            "ftp://example.com/file.txt",
            "javascript:alert(1)",
            "file:///etc/passwd",
            "example.com/no-scheme",
            "http:///missing-host",
            "https://",
            "http:example.com/missing-slashes",
            "http://..example.com/",
            "http://.example.com/",
            "http://example.com:0/bad-port",
            "http://example.com:70000/bad-port",
            "http://example.com:abc/bad-port",
        ]
        for bad in invalid_cases:
            with self.subTest(bad=bad):
                with self.assertRaises(InvalidUrlError):
                    normalize_url(bad)

    def test_rejects_non_string_input(self) -> None:
        with self.assertRaises(InvalidUrlError):
            normalize_url(None)  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
