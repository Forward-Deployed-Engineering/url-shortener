import http.client
import json
import threading
import unittest

from url_shortener.phase1 import InMemoryUrlShortener
from url_shortener.phase1.http_server import create_server


class HttpServerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.shortener = InMemoryUrlShortener(capacity=2)
        self.server = create_server(
            host="127.0.0.1",
            port=0,
            shortener=self.shortener,
            quiet=True,
        )
        self.host, self.port = self.server.server_address[:2]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2.0)

    def _request(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        conn = http.client.HTTPConnection(self.host, self.port, timeout=5)
        try:
            req_headers = dict(headers or {})
            if body is not None:
                req_headers.setdefault("Content-Type", "application/json")
            conn.request(method, path, body=body, headers=req_headers)
            resp = conn.getresponse()
            resp_body = resp.read()
            resp_headers = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, resp_headers, resp_body
        finally:
            conn.close()

    def test_create_idempotent_hit_and_redirect(self) -> None:
        payload = json.dumps({"url": "HTTPS://Example.COM:443/a/../b"}).encode("utf-8")
        status1, _, body1 = self._request("POST", "/shorten", payload)
        self.assertEqual(status1, 201)
        data1 = json.loads(body1.decode("utf-8"))
        self.assertEqual(data1["normalized_url"], "https://example.com/b")

        # Repeat with equivalent URL -> 200 OK with same code
        payload2 = json.dumps({"url": "https://example.com/b"}).encode("utf-8")
        status2, _, body2 = self._request("POST", "/shorten", payload2)
        self.assertEqual(status2, 200)
        data2 = json.loads(body2.decode("utf-8"))
        self.assertEqual(data2["code"], data1["code"])

        # Resolve -> 302 Found with exact Location header
        get_status, get_headers, _ = self._request("GET", f"/{data1['code']}")
        self.assertEqual(get_status, 302)
        self.assertEqual(get_headers["location"], "https://example.com/b")
        self.assertEqual(get_headers["cache-control"], "no-store")

    def test_invalid_inputs_return_400(self) -> None:
        for raw in (b"not-json", b"{}", b'{"url": 123}', b'{"url": "ftp://example.com/x"}'):
            with self.subTest(raw=raw):
                status, _, body = self._request("POST", "/shorten", raw)
                self.assertEqual(status, 400)
                self.assertIn("error", json.loads(body.decode("utf-8")))

    def test_unknown_and_malformed_codes_return_404(self) -> None:
        for path in ("/", "/nonexistent", "/00", "/bad!code", "/a/b"):
            with self.subTest(path=path):
                status, _, body = self._request("GET", path)
                self.assertEqual(status, 404)
                self.assertEqual(json.loads(body.decode("utf-8"))["error"], "NOT_FOUND")

    def test_capacity_exhaustion_returns_507_without_overwriting(self) -> None:
        u1 = json.dumps({"url": "https://example.com/one"}).encode("utf-8")
        u2 = json.dumps({"url": "https://example.com/two"}).encode("utf-8")
        u3 = json.dumps({"url": "https://example.com/three"}).encode("utf-8")

        s1, _, b1 = self._request("POST", "/shorten", u1)
        s2, _, b2 = self._request("POST", "/shorten", u2)
        s3, _, b3 = self._request("POST", "/shorten", u3)

        self.assertEqual(s1, 201)
        self.assertEqual(s2, 201)
        self.assertEqual(s3, 507)
        self.assertEqual(json.loads(b3.decode("utf-8"))["error"], "CAPACITY_EXHAUSTED")

        # Existing URL still hits idempotently (200 OK) and resolves (302)
        s1_again, _, b1_again = self._request("POST", "/shorten", u1)
        self.assertEqual(s1_again, 200)
        code1 = json.loads(b1.decode("utf-8"))["code"]
        code2 = json.loads(b2.decode("utf-8"))["code"]
        self.assertEqual(json.loads(b1_again.decode("utf-8"))["code"], code1)

        r1, h1, _ = self._request("GET", f"/{code1}")
        r2, h2, _ = self._request("GET", f"/{code2}")
        self.assertEqual((r1, h1["location"]), (302, "https://example.com/one"))
        self.assertEqual((r2, h2["location"]), (302, "https://example.com/two"))


if __name__ == "__main__":
    unittest.main()
