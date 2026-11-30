# Phase 2 State Machine & Testing Blueprint

This document visualizes the runtime state machines, module boundaries, code-reuse boundary from Phase 1, and three-layer verification/stress testing plan for **Phase 2 — Production Link Engine, Contracts & Async Analytics** (`src/url_shortener/phase2/`).

It is designed for two audiences:
* **Executive / Recruiter view:** Demonstrates disciplined evolution from a single-process core to a multi-tenant production engine with explicit security boundaries, safe retries, optimistic concurrency, fault isolation, and a concrete containerized testing strategy before writing code.
* **Practitioner view:** Exact state transitions, SQL compare-and-swap (CAS) semantics, version-monotonic cache synchronization, `Idempotency-Key` reservation/replay states, `404` vs. `410` immutability, and measurable `k6` stress pass/fail thresholds.

---

## 1. Write Path State Machine: `POST /v1/links` (Authenticated Create)

Unlike Phase 1, two authenticated owners shortening the **same destination URL** intentionally receive **distinct aliases** with independent lifecycles, expirations, and click analytics. Safe network retries are governed exclusively by `(owner_id, Idempotency-Key, payload_hash)`.

```text
  [HTTP: POST /v1/links]  Headers: Authorization, Idempotency-Key   (api.py)
  Body: { "url": raw_url, "custom_alias"?: str, "expires_at"?: iso8601 }
                                  |
                                  v
  +------------------------------------------------------------------------+
  | STATE: AUTHENTICATE                                           (api.py) |
  |  - Verify caller token / principal -> extract owner_id                 |
  +------------------+------------------------------------+----------------+
                     |                                    |
          [missing/invalid]                        [valid owner_id]
                     |                                    |
                     v                                    v
  +----------------------------+      +------------------------------------+
  | TERMINAL: UNAUTHORIZED     |      | STATE: VALIDATE_AND_NORMALIZE      |
  |  HTTP 401 Unauthorized     |      |             (common/normalizer.py) |
  |  State: UNCHANGED          |      |  - Reuse Phase 1 RFC 3986 norm     |
  +----------------------------+      |  - Validate optional expires_at    |
                                      |    (must be > now) & custom_alias  |
                                      |    regex ^[0-9a-zA-Z_-]{3,64}$     |
                                      |    + reserved-path blocklist       |
                                      +--------+------------------+--------+
                                               |                  |
                                        [invalid input]       [valid]
                                               |                  |
                                               v                  v
  +----------------------------+      +------------------------------------+
  | TERMINAL: INVALID_REQUEST  |      | STATE: IDEMPOTENCY_LOOKUP          |
  |  errors.py: InvalidUrlError|      |                       (service.py) |
  |   / InvalidAliasError      |      |  payload_hash = sha256(canonical)  |
  |  HTTP 400 Bad Request      |      |  lookup (owner_id, idempotency_key)|
  +----------------------------+      +-----+------------------+-----+-----+
                                            |                  |     |
                 [hit + DIFFERENT hash]     |  [hit + SAME     |     | [miss]
                                            |   hash + COMMIT] |     |
                                            v                  v     v
  +--------------------------------+  +------------------+  +---------------------------+
  | TERMINAL: PAYLOAD_MISMATCH     |  | TERMINAL: REPLAY |  | STATE: RESERVE_PENDING    |
  |  IdempotencyMismatchError      |  |  Return stored   |  |  Choose alias:            |
  |  HTTP 409 Conflict             |  |  { alias, url,   |  |  - custom_alias OR        |
  |  (IDEMPOTENCY_KEY_MISMATCH)    |  |    version }     |  |  - 8-char Base62 CSPRNG   |
  +--------------------------------+  |  HTTP 200/201    |  |  Persist PENDING record   |
                                      +------------------+  |  (owner_id, key, hash,    |
                                                            |   reserved_alias)         |
                                                            +-------------+-------------+
                                                                          |
                                                                          v
                                                            +---------------------------+
                       +----------------------------------->| STATE: ATOMIC_PERSIST     |
                       | [generated alias collision;        |  INSERT links             |
                       |  ultra-rare ~5.5e-5 @ 10yr;        |    (alias, owner_id,      |
                       |  resample 8-char CSPRNG, max 5x]   |     norm_url, ACTIVE,     |
                       +------------------------------------+     expires_at,           |
                                                            |     link_version = 1)     |
                                                            |  Unique across ALL rows   |
                                                            |  (ACTIVE/DISABLED/EXPIRED)|
                                                            +-------+-----------+-------+
                                                                    |           |
                                          [custom alias exists]     |           | [inserted]
                                                                    v           v
  +-----------------------------------------------+   +---------------------------------+
  | TERMINAL: ALIAS_CONFLICT                      |   | STATE: COMMIT_IDEMPOTENCY       |
  |  errors.py: AliasConflictError                |   |  Mark key COMMITTED + response  |
  |  HTTP 409 Conflict (ALIAS_CONFLICT)           |   |  Populate hot cache (v=1)       |
  |  (Never reuses active, disabled, or expired)  |   +----------------+----------------+
  +-----------------------------------------------+                    |
                                                                       v
                                                      +---------------------------------+
                                                      | TERMINAL: CREATED               |
                                                      |  HTTP 201 Created               |
                                                      |  { alias, normalized_url,       |
                                                      |    status: "ACTIVE",            |
                                                      |    expires_at, link_version: 1 }|
                                                      +---------------------------------+
```

*(Note on `PENDING` recovery: if a client retries while an idempotency record is stuck in `PENDING` after a partial server crash, the service completes the insert using the already-reserved alias and commits the response—guaranteeing at-most-once alias creation per key.)*

---

## 2. Management Path State Machine: `PATCH /v1/links/{alias}` (Optimistic Concurrency)

All lifecycle mutations (`disable`, `set_expiration`) require ownership verification and an atomic compare-and-swap (CAS) against the monotonic `link_version`.

```text
  [HTTP: PATCH /v1/links/{alias}]  Headers: Authorization           (api.py)
  Body: { "expected_version": int, "action": "disable" | "set_expiration",
          "expires_at"?: iso8601 | null }
                                  |
                                  v
  +------------------------------------------------------------------------+
  | STATE: AUTHENTICATE_AND_LOAD                              (service.py) |
  |  - Verify caller -> owner_id (missing/invalid -> HTTP 401)             |
  |  - Load current link record by alias from authoritative storage        |
  +--------+--------------------------+-------------------------+----------+
           |                          |                         |
    [alias not found]        [record.owner_id !=         [owner matches]
           |                  caller owner_id]                  |
           v                          v                         v
  +---------------------+  +---------------------+  +------------------------------+
  | TERMINAL: NOT_FOUND |  | TERMINAL: FORBIDDEN |  | STATE: VALIDATE_TRANSITION   |
  |  HTTP 404 Not Found |  |  HTTP 403 Forbidden |  |  - Cannot re-enable DISABLED |
  +---------------------+  +---------------------+  |    (tombstone is permanent)  |
                                                    |  - Validate expires_at > now |
                                                    +-------+--------------+-------+
                                                            |              |
                                                    [illegal state]     [valid]
                                                            |              |
                                                            v              v
  +-----------------------------------------+   +----------------------------------+
  | TERMINAL: INVALID_TRANSITION            |   | STATE: ATOMIC_VERSION_CAS        |
  |  HTTP 409 Conflict (LINK_DISABLED)      |   |  UPDATE links                    |
  |  or HTTP 400 Bad Request                |   |     SET status = :new_status,    |
  +-----------------------------------------+   |         expires_at = :new_exp,   |
                                                |         link_version = v + 1,    |
                                                |         updated_at = :now        |
                                                |   WHERE alias = :alias           |
                                                |     AND owner_id = :owner_id     |
                                                |     AND link_version = :expected |
                                                +-------+------------------+-------+
                                                        |                  |
                                            [0 rows updated]       [1 row updated]
                                                        |                  |
                                                        v                  v
  +-----------------------------------------+   +----------------------------------+
  | TERMINAL: VERSION_MISMATCH              |   | STATE: CACHE_SYNC_MONOTONIC      |
  |  errors.py: VersionMismatchError        |   |                       (cache.py) |
  |  HTTP 409 Conflict (VERSION_MISMATCH)   |   |  Write cache entry ONLY IF       |
  |  Body includes current_version          |   |    new.link_version >=           |
  +-----------------------------------------+   |    cached.link_version           |
                                                |  (prevents stale overwrite race) |
                                                +----------------+-----------------+
                                                                 |
                                                                 v
                                                +----------------------------------+
                                                | TERMINAL: UPDATED                |
                                                |  HTTP 200 OK                     |
                                                |  { alias, status, expires_at,    |
                                                |    link_version: expected + 1 }  |
                                                +----------------------------------+
```

---

## 3. Read Path & Async Analytics State Machine: `GET /{alias}`

Reads are the `100,000` peak RPS hot path (`p99 < 100 ms`). Redirect correctness and latency are strictly isolated from click-analytics backpressure or broker outages.

```text
  [HTTP: GET /{alias}]  (Public Reader — No Auth Required)          (api.py)
                                  |
                                  v
  +------------------------------------------------------------------------+
  | STATE: HOT_CACHE_LOOKUP                    (cache.py -> Valkey/Redis)  |
  |  Bounded LRU cache (allkeys-lru, strict maxmemory cap)                 |
  |  Entry kinds: ACTIVE(url, exp, v) | GONE(v) | NEGATIVE_404(short TTL)  |
  +---------+------------------+--------------------+----------------------+
            |                  |                    |                    |
     [hit ACTIVE]          [hit GONE]        [hit NEG_404]          [cache miss]
            |                  |                    |                    |
            v                  |                    |                    v
  +--------------------+       |                    |     +-------------------------------+
  | CHECK_EXPIRY       |       |                    |     | STATE: STORAGE_READ_THROUGH   |
  | now >= expires_at? |       |                    |     |  Query authoritative storage  |
  +----+----------+----+       |                    |     +---+-----------+-----------+---+
       |          |            |                    |         |           |           |
     [yes]       [no]          |                    |     [missing]   [disabled /  [active &
       |          |            |                    |         |        expired]     unexpired]
       |          |            |                    |         v           v           |
       |          |            |                    |     +--------+  +--------+      |
       |          |            |                    |     | Cache  |  | Cache  |      |
       |          |            |                    |     | 404    |  | 410    |      |
       |          |            |                    |     | 10-30s |  | (long  |      |
       |          |            |                    |     | TTL    |  |  TTL)  |      |
       |          |            |                    |     +---+----+  +---+----+      |
       |          |            |                    |         |           |           |
       v          |            v                    v         v           v           v
  +------------+  |   +------------------+  +------------------+   +---------------------+
  | Upgrade to |  |   | TERMINAL: GONE   |  | TERMINAL:        |   | Cache ACTIVE(url,   |
  | GONE cache +--+-->| HTTP 410 Gone    |  | NOT_FOUND        |   | exp, v) iff v >=    |
  +------------+  |   | (Disabled OR     |  | HTTP 404         |   | cached.v            |
                  |   |  Expired; never  |  | Not Found        |   +----------+----------+
                  |   |  collapsed into  |  +------------------+              |
                  |   |  404)            |                                    |
                  |   +------------------+                                    |
                  +---------------------------+-------------------------------+
                                              |
                                              v
  +------------------------------------------------------------------------+
  | STATE: NON_BLOCKING_CLICK_EMIT                          (analytics.py) |
  |  Enqueue ClickEvent{ alias, ts, referrer, ua_hash } with bounded       |
  |  in-process buffer / non-blocking publish to Redpanda/Kafka topic      |
  |  * On queue full, timeout, or broker down: increment drop metric and   |
  |    CONTINUE — analytics failure NEVER blocks or fails a redirect       |
  +-----------------------------------+------------------------------------+
                                      |                          :
                                      | (sync HTTP response)     : (async stream,
                                      v                          :  <= 1 min lag SLO)
  +---------------------------------------------------+          v
  | TERMINAL: REDIRECT                                |   +---------------------------+
  |  HTTP 302 Found (or 307 Temporary Redirect)       |   | ASYNC ANALYTICS WORKER    |
  |  Location: <normalized_url>                       |   |  Batch-consume ClickEvent |
  |  Cache-Control: no-store                          |   |  Upsert minute-bucketed   |
  |  (Avoids 301 permanent browser caching so         |   |  click counts in storage  |
  |   disable/expire and click tracking always work)  |   +---------------------------+
  +---------------------------------------------------+
```

---

## 4. Entity Lifecycle State Machines (Link & Idempotency Key)

### 4.1 Link Lifecycle (Strict Never-Reuse Invariant)

```text
  +-------------------+    POST /v1/links     +-----------------------------+
  | UNALLOCATED       | --------------------> | ACTIVE                      |
  | resolve -> 404    |   (v = 1)             | resolve -> 302 Location     |
  +-------------------+                       +------+---------------+------+
                                                     |               |  ^
                             PATCH action="disable"  |               |  | PATCH set_expiration
                             (CAS v -> v+1)          |               |  | (new_exp > now, CAS)
                                                     |               |  +---------------------+
                                                     |               |
                                                     |               | clock passes expires_at
                                                     |               v
                                                     |     +-----------------------------+
                                                     |     | EXPIRED                     |
                                                     |     | resolve -> 410 Gone         |
                                                     |     | create(same alias) -> 409   |
                                                     |     +--------------+--------------+
                                                     |                    |
                                                     |  PATCH disable     |
                                                     |  (CAS v -> v+1)    |
                                                     v                    v
                                              +-----------------------------+
                                              | DISABLED (PERMANENT)        |
                                              | resolve -> 410 Gone         |
                                              | create(same alias) -> 409   |
                                              | PATCH re-enable -> 409      |
                                              +-----------------------------+

  * Policy note: An expired link cannot be reclaimed by any new create (409).
    An owner may explicitly disable an expired link (410 -> permanent DISABLED)
    or extend expiration only via authenticated CAS if explicitly enabled by policy;
    DISABLED is strictly terminal.
```

### 4.2 Idempotency-Key Lifecycle (TTL-Bounded Safe Retries)

```text
  +---------+  1st POST (owner, key)  +-----------------------------+
  | ABSENT  | ----------------------> | PENDING                     |
  +---------+                         | { payload_hash,             |
                                      |   reserved_alias }          |
                                      +------+---------------+------+
                                             |               |
                        insert failed        |               | link persisted
                        (e.g., 409 custom)   |               | atomically
                                             v               v
  +-----------------------------+     +-----------------------------+
  | FAILED_COMMITTED            |     | COMMITTED                   |
  | Replays 409 on exact retry  |     | Replays 201/200 response    |
  | (or releases key on 5xx)    |     | Rejects diff payload -> 409 |
  +--------------+--------------+     +--------------+--------------+
                 |                                   |
                 +----------> TTL (24h-7d) <---------+
                                   |
                                   v
                            +-------------+
                            | TTL_EXPIRED |  (cleaned up; storage stays bounded)
                            +-------------+
```

---

## 5. Module Map & Phase 1 Code Reuse Boundary

### Promoted to Shared Module (`src/url_shortener/common/`)
* **`src/url_shortener/common/normalizer.py`** — Promoted directly from Phase 1 (`phase1/normalizer.py` re-exports from `common` for backward compatibility). Zero duplication of RFC 3986 validation/normalization rules.

### New Phase 2 Modules (`src/url_shortener/phase2/`)

| Module | Responsibility | Key Architectural Decision |
| --- | --- | --- |
| `errors.py` | `UnauthorizedError`, `ForbiddenError`, `InvalidAliasError`, `AliasConflictError`, `AliasGoneError`, `AliasNotFoundError`, `VersionMismatchError`, `IdempotencyMismatchError` | Preserves Phase 1's strict separation of domain exceptions from HTTP status codes (`401`/`403`/`404`/`409`/`410`). |
| `models.py` | Frozen dataclasses / enums: `LinkStatus`, `LinkRecord`, `IdempotencyRecord`, `ClickEvent`, `ResolveResult`, `CreateLinkCommand`, `UpdateLinkCommand` | Immutable value objects carrying monotonic `link_version` across storage, cache, and API boundaries. |
| `alias_generator.py` | 8-char Base62 CSPRNG generator (`secrets`) + custom alias validator (`^[0-9a-zA-Z_-]{3,64}$`, reserved-path blocklist) | Retires Phase 1's sequential `codec.py` to eliminate predictability and enumeration risk (see [ADR 0003](../../../docs/adr/0003-alias-space-and-enumeration-resistance.md)). |
| `ports.py` | Abstract protocols (`LinkRepository`, `IdempotencyRepository`, `HotCache`, `ClickEventPublisher`, `Clock`) | Hexagonal boundaries let Layer 1 unit/property tests swap in deterministic in-memory adapters while Layer 2 runs real Postgres, Valkey/Redis, and Redpanda. |
| `cache.py` | In-memory bounded LRU adapter (`OrderedDict`) + Redis/Valkey adapter implementing version-monotonic writes, immutable `410` caching, and short-TTL `404` negative caching | Prevents stale cache regressions under concurrent `PATCH` + `GET` traffic and shields storage from `404` enumeration scans. |
| `analytics.py` | Non-blocking `ClickEventPublisher` (in-memory bounded queue + Redpanda/Kafka producer) + `ClickAggregatorWorker` | Guarantees click-pipeline slowdowns or outages never fail or stall redirects while meeting the `<= 1 minute` aggregation lag SLO. |
| `service.py` | `ProductionLinkService` orchestrating `create_link`, `disable_link`, `set_expiration`, and `resolve_link` | Single testable application core encoding all four state machines above with an injectable `Clock` for deterministic expiration tests. |
| `storage_pg.py` | PostgreSQL adapter with `links`, `idempotency_keys`, and `click_counts_minute` tables, unique alias constraint, and SQL `WHERE link_version = :expected` CAS | Proves real relational uniqueness, transactional idempotency, and single-zone multi-AZ replication semantics. |
| `api.py` | FastAPI + Pydantic v2 HTTP adapter (`POST /v1/links`, `PATCH /v1/links/{alias}`, `GET /{alias}`, `GET /v1/links/{alias}/stats`, `GET /healthz`) | Async I/O for high concurrent redirect throughput, auto-generated OpenAPI schema, bearer/API-key auth middleware, and structured JSON errors. |

### Explicit Phase 2 Exclusions
* **Malicious-link scanning / reputation engines** and **rich BI analytics dashboards** remain permanently outside scope per the [problem brief](../../../problem-brief/url-shortening-service.md).
* **256 fixed logical shards & online `4 -> 6` physical node expansion** (`pause`/`resume`/`rollback` and `<= 5s` fenced cutover) are intentionally isolated into **Phase 3** (`src/url_shortener/phase3/`), building cleanly on Phase 2's `LinkRepository` port.

---

## 6. Three-Layer Verification & Stress Testing Plan

Because a single laptop cannot faithfully simulate `100,000 RPS` without load-generator CPU starvation, Phase 2 proves correctness and scale dynamics across three complementary layers:

```text
                        /\
                       /  \       Layer 3: Proportional Stress & Chaos (k6 in Docker)
                      / k6 \      - Zipf read skew (1k-3k RPS) + writes + 404 scans
                     /------\     - Mid-run Redpanda pause -> assert 0% redirect failure
                    / Docker \    Layer 2: Containerized Integration (docker-compose.yml)
                   / Compose  \   - Real FastAPI + Postgres + Valkey(64MB LRU) + Redpanda
                  /------------\  - Real SQL CAS, real LRU eviction, real <= 1m click lag
                 / Unit + Prop  \ Layer 1: Deterministic In-Memory & Hypothesis Tests
                /________________\- Milliseconds, zero infra, exhaustive state-machine proof
```

### Layer 1 — Deterministic Unit & Property Tests (`tests/phase2/unit/`)
Runs in milliseconds with zero external services (injectable `Clock` + in-memory `ports.py` adapters):
* **Idempotency contract:** Same `(owner, key, payload)` replays original alias (`200`/`201`) without creating duplicates or raising `409`; same `(owner, key)` with different URL/custom_alias raises `409 IDEMPOTENCY_KEY_MISMATCH`; two different owners with the same key are isolated.
* **Custom & generated aliases:** Custom collision against active, disabled, or expired alias returns `409`; reserved paths (`v1`, `healthz`, `metrics`, `admin`) rejected with `400`; generated aliases match `^[0-9a-zA-Z]{8}$` and retry cleanly on forced collision.
* **Optimistic concurrency (CAS):** Concurrent `PATCH` calls presenting the same `expected_version` allow exactly one writer to advance `v -> v+1` and reject stale writers with `409 VERSION_MISMATCH`.
* **Lifecycle & `404` vs. `410`:** Unknown alias -> `404`; disabled alias -> `410`; clock advanced past `expires_at` -> `410`; disabled link rejects re-enable; never-reuse invariant verified across both generated and custom creates.
* **Cache monotonicity & bounds:** Out-of-order cache writes with `v=1` cannot overwrite cached `v=2`; bounded LRU evicts least-recently-used entries without exceeding max capacity; `404` negative cache expires after short TTL.
* **Analytics fault isolation:** Full click buffer or raising publisher still returns `302` with exact `Location` header and increments dropped-event counter.
* **Property-based suite (`Hypothesis`):** Generates randomized interleaved sequences of `create` (with retries), `disable`, `set_expiration`, `advance_clock`, and `resolve` and asserts invariants after every step (monotonic versions, zero alias reuse, `410` never collapses to `404`, redirects never fail on analytics fault).

### Layer 2 — Containerized Integration Stack (`docker-compose.yml` + `tests/phase2/integration/`)
One-command local stack (`docker compose up --build`) running real networked components:
* `api` (FastAPI + Uvicorn, horizontally scalable via `--scale api=2`)
* `edge` (Nginx reverse proxy + per-IP `404` burst rate limiting)
* `postgres` (authoritative relational store with schema migrations)
* `valkey` (Redis-compatible cache strictly bounded via `--maxmemory 64mb --maxmemory-policy allkeys-lru`)
* `redpanda` (lightweight Kafka-compatible event broker)
* `analytics-worker` (async consumer flushing minute-bucketed click totals to Postgres)

Integration test assertions:
1. Real Postgres unique constraints reject duplicate custom aliases (`409`) and real `UPDATE ... WHERE link_version = $expected` prevents lost updates under parallel threads.
2. Real Valkey memory stays strictly `<= 64 MB` under bulk population while serving hot redirects from cache.
3. Short-TTL negative caching shields Postgres when requesting the same unknown alias repeatedly.
4. Stopping/restarting `redpanda` mid-test proves `GET /{alias}` still returns `302 Found` with `0` errors, and once `redpanda` resumes, `analytics-worker` catches up within the `<= 1 minute` lag SLO.

### Layer 3 — Proportional Stress & Chaos Suite (`loadtests/k6/`)
Invoked via `docker compose --profile loadtest run --rm k6` against the containerized stack:
* **Workload profile:**
  * Pre-seeded corpus of `50,000` active links + `5,000` disabled/expired links.
  * **Zipf-skewed reads** (`1,000–3,000 RPS` locally) targeting hot links (`80%+` hits on top `10%` of keys) mixed with `5%` `410` hits and `5%` random `404` enumeration probes.
  * **Authenticated writes** (`20–50 RPS`) mixing new creates, intentional `Idempotency-Key` retries, and `PATCH` CAS updates.
  * **Fault injection scenario:** Pause `redpanda` for 30 seconds mid-run, then resume.
* **Objective Pass/Fail Gates:**
  * Redirect error rate (`5xx`): **`0.00%`** (including during `redpanda` pause).
  * Redirect latency: **`p99 < 100 ms`** under local Zipf load.
  * Cache health: Valkey memory stays strictly bounded (`<= 64 MB`) with hot-read hit ratio **`> 90%`**.
  * Write integrity: **`0`** duplicate aliases minted for replayed `Idempotency-Key`s; **`0`** lost updates on concurrent `PATCH` CAS races.
  * Analytics catch-up: Post-test click totals converge within **`<= 60 seconds`** after `redpanda` resumes.
