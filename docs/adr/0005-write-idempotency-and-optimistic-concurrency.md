# ADR 0005: Write Idempotency and Optimistic Concurrency Control

* **Status:** Accepted
* **Phase:** Phase 2

## Context

In production, clients will retry timed-out or `503`-rejected create requests—especially during network blips or the `<= 5s` shard cutover window. Without a safe-retry contract, retries of generated-alias creates would mint duplicate links, and retries of custom-alias creates would spuriously fail with `409 Conflict`. Furthermore, concurrent management writes (e.g., disabling a link while another call extends its expiration) risk lost updates.

## Decision

1. **Caller-Supplied Retry Identity (`Idempotency-Key`) for Creates:**
   * Every production `POST /v1/links` request requires an `Idempotency-Key` header (e.g., client-generated UUIDv4/ULID).
   * The key is scoped to `(owner_id, idempotency_key)` and persisted alongside a canonical hash of the request payload and the resulting `{ alias, status_code, response_body }`.
   * **Exact replay:** Same `(owner_id, idempotency_key)` and same payload hash -> return the originally stored response (`201`/`200`) without creating a second alias or failing with `409`.
   * **Misuse detection:** Same `(owner_id, idempotency_key)` with a *different* payload hash -> reject with `409 Conflict` (`IDEMPOTENCY_KEY_PAYLOAD_MISMATCH`).
   * **Retention:** Expire idempotency records via TTL (e.g., `24 hours` to `7 days`) to keep storage bounded.
   * **Atomicity note:** For custom aliases, the idempotency record can live in the same shard as the alias; for generated aliases (where the alias is chosen server-side), the idempotency record is keyed by `(owner_id, idempotency_key)` and persisted in a two-step reservation (`PENDING -> COMMITTED` with the pre-generated alias) so retries after a partial failure resolve deterministically to the same alias.
2. **Monotonic `link_version` CAS for Management Writes:**
   * Every link starts at `link_version = 1`.
   * Any management mutation (`disable`, `set/update expiration`) must include `expected_version` (in the request body or `If-Match` header).
   * The storage shard executes an atomic conditional update:
     ```sql
     UPDATE links
        SET status = :new_status,
            expires_at = :new_expires_at,
            link_version = link_version + 1,
            updated_at = :now
      WHERE alias = :alias
        AND owner_id = :owner_id
        AND link_version = :expected_version;
     ```
   * If `0` rows match because `link_version` advanced concurrently, return `409 Conflict` (`VERSION_MISMATCH`) with the current version so the caller can re-read and decide whether to retry.
   * Cache updates include `link_version` so out-of-order cache writes never overwrite a newer version with a stale one.

## Consequences

* **Positive:** Safe automatic retries across transient failures and `<= 5s` shard cutovers; strict prevention of lost updates and stale cache regressions.
* **Trade-off:** Clients must generate and persist an `Idempotency-Key` per logical create attempt and read-modify-write `link_version` on management updates.
