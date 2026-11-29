"""Thin zero-dependency stdlib HTTP adapter for Phase 1.

Endpoints:
- POST /shorten  {"url": "<raw_url>"} -> 201 Created | 200 OK | 400 | 507
- GET  /{code}                        -> 302 Found (Location) | 404 Not Found
"""

import argparse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
from typing import Any
from urllib.parse import urlsplit

from url_shortener.phase1.errors import (
    CapacityExhaustedError,
    InvalidUrlError,
    ShortCodeNotFoundError,
)
from url_shortener.phase1.table import DEFAULT_CAPACITY, InMemoryUrlShortener

_MAX_BODY_BYTES = 64 * 1024


class Phase1HttpServer(ThreadingHTTPServer):
    """ThreadingHTTPServer holding the shared Phase 1 shortener and lock."""

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_class: type[BaseHTTPRequestHandler],
        shortener: InMemoryUrlShortener,
        *,
        quiet: bool = False,
    ) -> None:
        self.shortener = shortener
        self.lock = threading.Lock()
        self.quiet = quiet
        super().__init__(server_address, handler_class)


class Phase1RequestHandler(BaseHTTPRequestHandler):
    """HTTP request handler translating Phase 1 domain outcomes to HTTP responses."""

    server: Phase1HttpServer

    def log_message(self, format: str, *args: Any) -> None:
        if not self.server.quiet:
            super().log_message(format, *args)

    def _send_json(self, status: HTTPStatus, payload: dict[str, Any]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        path = urlsplit(self.path).path
        if path != "/shorten":
            self._send_json(
                HTTPStatus.NOT_FOUND,
                {"error": "NOT_FOUND", "message": f"Unknown endpoint: {path}"},
            )
            return

        content_length_header = self.headers.get("Content-Length")
        if content_length_header is None:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "INVALID_REQUEST", "message": "Missing Content-Length header."},
            )
            return

        try:
            content_length = int(content_length_header)
        except ValueError:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "INVALID_REQUEST", "message": "Invalid Content-Length header."},
            )
            return

        if content_length < 0 or content_length > _MAX_BODY_BYTES:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "INVALID_REQUEST", "message": "Request body size is out of bounds."},
            )
            return

        raw_body = self.rfile.read(content_length)
        try:
            data = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "INVALID_JSON", "message": "Request body must be valid UTF-8 JSON."},
            )
            return

        if not isinstance(data, dict) or "url" not in data or not isinstance(data["url"], str):
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "INVALID_REQUEST", "message": "JSON body must contain string field 'url'."},
            )
            return

        try:
            with self.server.lock:
                result = self.server.shortener.create_with_metadata(data["url"])
        except InvalidUrlError as exc:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "INVALID_URL", "message": str(exc)},
            )
            return
        except CapacityExhaustedError as exc:
            self._send_json(
                HTTPStatus.INSUFFICIENT_STORAGE,
                {"error": "CAPACITY_EXHAUSTED", "message": str(exc)},
            )
            return

        status = HTTPStatus.CREATED if result.created else HTTPStatus.OK
        self._send_json(
            status,
            {"code": result.code, "normalized_url": result.normalized_url},
        )

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        code = path.lstrip("/")
        if not code or "/" in code:
            self._send_json(
                HTTPStatus.NOT_FOUND,
                {"error": "NOT_FOUND", "message": "Short code not found."},
            )
            return

        try:
            with self.server.lock:
                destination = self.server.shortener.resolve(code)
        except ShortCodeNotFoundError as exc:
            self._send_json(
                HTTPStatus.NOT_FOUND,
                {"error": "NOT_FOUND", "message": str(exc)},
            )
            return

        self.send_response(HTTPStatus.FOUND)
        self.send_header("Location", destination)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", "0")
        self.end_headers()


def create_server(
    host: str = "127.0.0.1",
    port: int = 8000,
    shortener: InMemoryUrlShortener | None = None,
    *,
    quiet: bool = False,
) -> Phase1HttpServer:
    """Instantiate a configured Phase 1 HTTP server."""
    store = shortener if shortener is not None else InMemoryUrlShortener()
    return Phase1HttpServer((host, port), Phase1RequestHandler, store, quiet=quiet)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the Phase 1 in-memory URL shortener.")
    parser.add_argument("--host", default="127.0.0.1", help="Host interface to bind.")
    parser.add_argument("--port", type=int, default=8000, help="TCP port to listen on.")
    parser.add_argument(
        "--capacity",
        type=int,
        default=DEFAULT_CAPACITY,
        help="Fixed slot capacity (default: 100000).",
    )
    args = parser.parse_args()

    server = create_server(
        host=args.host,
        port=args.port,
        shortener=InMemoryUrlShortener(capacity=args.capacity),
    )
    bound_host, bound_port = server.server_address[:2]
    print(f"Phase 1 URL shortener listening on http://{bound_host}:{bound_port} (capacity={args.capacity})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
