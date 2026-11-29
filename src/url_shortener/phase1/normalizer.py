"""Strict HTTP(S) URL validation and canonical normalization for Phase 1.

Normalization rules (see ADR 0002):
- Accept only non-empty HTTP or HTTPS URLs with no whitespace or control characters.
- Require a non-empty, syntactically valid host and optional port in 1..65535.
- Lowercase scheme and hostname (wrapping IPv6 literals in brackets).
- Strip default ports (:80 for http, :443 for https).
- Resolve '.' and '..' path segments per RFC 3986 section 5.2.4 and map empty path to '/'.
- Preserve case-sensitive path, query bytes, and fragment intentionally.
"""

from urllib.parse import urlsplit, urlunsplit

from url_shortener.phase1.errors import InvalidUrlError

_ALLOWED_SCHEMES = frozenset({"http", "https"})
_DEFAULT_PORTS = {"http": 80, "https": 443}


def _remove_dot_segments(path: str) -> str:
    """Resolve '.' and '..' segments following RFC 3986 section 5.2.4."""
    inp = path
    out: list[str] = []

    while inp:
        if inp.startswith("../"):
            inp = inp[3:]
        elif inp.startswith("./"):
            inp = inp[2:]
        elif inp.startswith("/./"):
            inp = "/" + inp[3:]
        elif inp == "/.":
            inp = "/"
        elif inp.startswith("/../"):
            inp = "/" + inp[4:]
            if out:
                out.pop()
        elif inp == "/..":
            inp = "/"
            if out:
                out.pop()
        elif inp in (".", ".."):
            inp = ""
        else:
            next_slash = inp.find("/", 1) if inp.startswith("/") else inp.find("/")
            if next_slash == -1:
                out.append(inp)
                inp = ""
            else:
                out.append(inp[:next_slash])
                inp = inp[next_slash:]

    return "".join(out)


def _validate_hostname(hostname: str) -> None:
    if not hostname:
        raise InvalidUrlError("URL must include a non-empty hostname.")
    if ":" in hostname:
        # IPv6 literal already parsed by urlsplit; basic sanity check
        return
    if hostname.startswith(".") or ".." in hostname:
        raise InvalidUrlError(f"Invalid hostname: {hostname!r}")


def normalize_url(raw_url: str) -> str:
    """Validate and return the canonical normalized form of an HTTP(S) URL.

    Raises:
        InvalidUrlError: If the input is not a valid HTTP(S) URL.
    """
    if not isinstance(raw_url, str) or not raw_url:
        raise InvalidUrlError("URL must be a non-empty string.")

    for ch in raw_url:
        code = ord(ch)
        if code <= 0x20 or code == 0x7F or ch.isspace():
            raise InvalidUrlError("URL must not contain whitespace or control characters.")

    try:
        parsed = urlsplit(raw_url)
    except ValueError as exc:
        raise InvalidUrlError(f"Malformed URL: {exc}") from exc

    scheme = parsed.scheme.lower()
    if scheme not in _ALLOWED_SCHEMES:
        raise InvalidUrlError(f"Unsupported URL scheme: {parsed.scheme!r}. Expected http or https.")

    if not parsed.netloc or parsed.hostname is None:
        raise InvalidUrlError("URL must include an authority with a valid hostname.")

    hostname = parsed.hostname.lower()
    _validate_hostname(hostname)

    try:
        port = parsed.port
    except ValueError as exc:
        raise InvalidUrlError(f"Invalid URL port: {exc}") from exc

    if port is not None and not (1 <= port <= 65535):
        raise InvalidUrlError(f"Port out of valid range (1..65535): {port}")

    host_repr = f"[{hostname}]" if ":" in hostname else hostname
    port_suffix = "" if (port is None or port == _DEFAULT_PORTS[scheme]) else f":{port}"

    userinfo = ""
    if parsed.username is not None:
        userinfo = parsed.username
        if parsed.password is not None:
            userinfo = f"{userinfo}:{parsed.password}"
        userinfo = f"{userinfo}@"

    netloc = f"{userinfo}{host_repr}{port_suffix}"

    normalized_path = _remove_dot_segments(parsed.path)
    if not normalized_path:
        normalized_path = "/"

    return urlunsplit((scheme, netloc, normalized_path, parsed.query, parsed.fragment))
