# ADR 0004: HTTP Redirect Semantics and Distinct Error Outcomes

* **Status:** Accepted
* **Phase:** Phase 1 & Phase 2

## Context

The specification requires distinct outcomes for active redirects, unknown aliases, expired/disabled aliases, custom-alias conflicts, and bounded cutover write retries. Additionally, production redirects must support expiration, disablement, and asynchronous click analytics.

## Decision

1. **Redirect Status Code (`302 Found` / `307 Temporary Redirect` over `301 Moved Permanently`):**
   * Active aliases return `302 Found` (or `307 Temporary Redirect` when preserving HTTP method) with `Location: <destination_url>` and short/controlled `Cache-Control` (e.g., `private, max-age=0, no-store` or tightly bounded edge TTL aligned with revocation tolerances).
   * We explicitly avoid `301 Moved Permanently` because browsers and intermediate proxies cache `301` indefinitely, which would bypass click analytics, ignore future disablement/expiration, and make bad links impossible to revoke.
2. **Distinct Non-Redirect Outcomes:**
   * `404 Not Found` — Alias has never existed.
   * `410 Gone` — Alias existed but is **disabled** or **expired** (`now >= expires_at`). Never collapsed into `404`.
   * `409 Conflict` — Custom alias already exists (active, expired, or disabled), or `Idempotency-Key` reused with a different request payload, or stale `link_version` on a management update (may alternatively use `412 Precondition Failed` for `If-Match` version checks; we standardize on explicit machine-readable error codes in JSON bodies).
   * `503 Service Unavailable` — Explicit retryable write response during the `<= 5s` shard cutover window, accompanied by `Retry-After: 1` and `{ "error": "SHARD_CUTOVER_RETRYABLE", "retryable": true }`.
   * `507 Insufficient Storage` (Phase 1 HTTP adapter) — Fixed `100,000`-slot in-memory table is full; no existing mapping was overwritten.

## Consequences

* **Positive:** Clear, unambiguous client and operator semantics; accurate click tracking; immediate or bounded-TTL enforcement of disablement and expiration.
* **Trade-off:** Choosing `302`/`307` over `301` means repeat clicks from the same browser still hit our edge/redirect tier instead of bypassing it, which is already accounted for in our `100,000` peak RPS capacity plan.
