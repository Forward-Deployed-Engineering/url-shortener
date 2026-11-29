# Phase 1 State Machine & Buildout Blueprint

This document visualizes the exact runtime state machines, module boundaries, failure contracts, and high-level engineering decisions for **Phase 1 — Single-Process In-Memory Core** (`src/url_shortener/phase1/`).

It is designed to be readable at two levels:
* **Executive / Recruiter view:** Clear separation of concerns, explicit scope discipline (zero external dependencies in Phase 1), deterministic invariants, and testable acceptance boundaries before writing code.
* **Practitioner view:** Exact state transitions, edge-case handling (such as idempotent hits on a full table), \(O(1)\) resolution mechanics, and failure-mode isolation.

---

## 1. Write Path State Machine: `create(raw_url)` / `POST /shorten`

```text
  [HTTP: POST /shorten { "url": raw_url }]   (http_server.py)
                     |
                     v
  +----------------------------------------------------------------------+
  | STATE: VALIDATE_AND_NORMALIZE                        (normalizer.py) |
  |  - Require non-empty string, no whitespace/control chars             |
  |  - Allow ONLY http / https schemes + non-empty hostname              |
  |  - Lowercase scheme & host; strip default ports (:80 / :443)         |
  |  - Resolve "." / ".." dot-segments; map empty path -> "/"            |
  |  - Preserve case-sensitive path, query bytes, and fragment           |
  +------------------+-----------------------------------+---------------+
                     |                                   |
         [invalid input]                          [valid norm_url]
                     |                                   |
                     v                                   v
  +----------------------------------+   +-------------------------------+
  | TERMINAL: INVALID_URL            |   | STATE: COMPUTE_INITIAL_SLOT   |
  |  errors.py: InvalidUrlError      |   |                    (table.py) |
  |  HTTP 400 Bad Request            |   |  h = sha256(norm_url)[:8]     |
  |  Table state: UNCHANGED          |   |  start = int(h) % capacity    |
  +----------------------------------+   |  step = 0                     |
                                         +---------------+---------------+
                                                         |
                                                         v
                                         +-------------------------------+
                 +---------------------->| STATE: PROBE_SLOT             |
                 |  [slot occupied by    |                    (table.py) |
                 |   DIFFERENT norm_url  |  idx = (start + step) % cap   |
                 |   AND step+1 < cap]   |  slot = slots[idx]            |
                 |  collision_count += 1 |                               |
                 |  step += 1            +-------+-------+-------+-------+
                 +-------------------------------+       |       |
                                  |                      |       |
               [slot == EMPTY]    |      [slot.url ==    |       | [step+1 == cap
                                  |       norm_url]      |       |  AND no match]
                                  v                      v       v
  +-----------------------------------+  +-------------------+  +-------------------------+
  | STATE: ALLOCATE_SLOT              |  | TERMINAL:         |  | TERMINAL:               |
  |                (codec.py/table.py)|  | IDEMPOTENT_HIT    |  | CAPACITY_EXHAUSTED      |
  |  code = encode_slot(idx)          |  |                   |  |                         |
  |  slots[idx] = Slot(code, norm_url)|  | Return existing   |  | errors.py:              |
  |  size += 1                        |  |   slot.code       |  |  CapacityExhaustedError |
  |  update max_probe_length          |  | HTTP 200 OK       |  | HTTP 507 Insufficient   |
  +-----------------+-----------------+  | Table: UNCHANGED  |  |          Storage        |
                    |                    +-------------------+  | Table: UNCHANGED        |
                    v                                           | (ZERO OVERWRITES)       |
  +-----------------------------------+                         +-------------------------+
  | TERMINAL: CREATED                 |
  |  Return { code, normalized_url }  |
  |  HTTP 201 Created                 |
  +-----------------------------------+
```

---

## 2. Read Path State Machine: `resolve(code)` / `GET /{code}`

Because `codec.py` reversibly maps `slot_idx <-> Base62 code`, resolution requires **zero hash probing** and executes in strict **\(O(1)\)** time.

```text
  [HTTP: GET /{code}]                                    (http_server.py)
           |
           v
  +---------------------------------------------------------------------+
  | STATE: DECODE_CODE                                       (codec.py) |
  |  - Validate non-empty Base62 alphabet [0-9a-zA-Z]                   |
  |  - Decode reversible Base62 -> slot_idx (int)                       |
  |  - Check bounds: 0 <= slot_idx < capacity                           |
  +------------------+----------------------------------+---------------+
                     |                                  |
       [malformed Base62 OR                    [valid 0 <= idx < cap]
        idx out of bounds]                              |
                     |                                  v
                     |                   +------------------------------+
                     |                   | STATE: DIRECT_SLOT_READ      |
                     |                   |                   (table.py) |
                     |                   |  slot = slots[slot_idx]      |
                     |                   +------+---------------+-------+
                     |                          |               |
                     |                  [slot is None]   [slot occupied]
                     |                          |               |
                     v                          v               v
  +----------------------------------------------+   +------------------------------+
  | TERMINAL: NOT_FOUND                          |   | TERMINAL: RESOLVED           |
  |  errors.py: ShortCodeNotFoundError           |   |  Return slot.normalized_url  |
  |  HTTP 404 Not Found                          |   |  HTTP 302 Found              |
  |                                              |   |  Location: <normalized_url>  |
  +----------------------------------------------+   +------------------------------+
```

---

## 3. Table Capacity & Slot Immutability State Machine

A subtle invariant that distinguishes production-grade thinking from naive prototypes: **slots are append-only/immutable in Phase 1**, and a **full table still honors idempotent `create(url)` hits** for already-stored URLs while rejecting any new distinct URL without mutating state.

```text
  SLOT LIFECYCLE (for each index 0 .. capacity - 1)
  =================================================
  +---------+     first insert into idx     +----------------------+
  |  EMPTY  | ----------------------------> | OCCUPIED (IMMUTABLE) |
  |  (None) |                               |  { code, norm_url }  |
  +---------+                               +----------------------+
                                              * Never deleted (Phase 1)
                                              * Never overwritten


  TABLE CAPACITY LIFECYCLE (N = 100,000 default)
  ==============================================
  +------------------+   1st new URL   +------------------------+  Nth new URL  +-----------------------+
  | EMPTY            | --------------> | UNDER_CAPACITY         | ------------> | FULL (size == N)      |
  | size == 0        |                 | 0 < size < N           |               |                       |
  +------------------+                 +------------------------+               +-----------------------+
     |                                    |  ^                                     |  ^
     | resolve(*) -> 404                  |  |                                     |  |
     +------------------------------------+  |                                     |  |
                                             | create(existing) -> 200 (unchanged) |  | create(existing) -> 200
                                             | create(new)      -> 201 (size + 1)  |  | create(new)      -> 507
                                             | resolve(hit)     -> 302             |  |   (CapacityExhaustedError,
                                             | resolve(miss)    -> 404             |  |    ZERO overwrites)
                                             +-------------------------------------+  | resolve(hit)     -> 302
                                                                                      | resolve(miss)    -> 404
                                                                                      +------------------------+
```

---

## 4. High-Level Engineering Decisions & Module Map

| Module (`src/url_shortener/phase1/`) | Core Responsibility | Key Architectural Decision | Invariant Proven in `tests/phase1/` |
| --- | --- | --- | --- |
| `errors.py` | `InvalidUrlError`, `CapacityExhaustedError`, `ShortCodeNotFoundError` | Domain core raises typed Python exceptions; HTTP status codes live strictly in the HTTP adapter so core logic stays transport-agnostic. | Every failure mode maps to a distinct exception type and never leaks raw internal errors. |
| `normalizer.py` | `normalize_url(raw_url)` | Strict HTTP(S) validation + canonical host/scheme/port/path normalization while preserving case-sensitive paths, queries, and fragments (avoiding silent origin-server breakage). | Equivalent unnormalized URLs produce identical canonical strings; unsafe/invalid inputs (`javascript:`, `ftp:`, missing host, control chars) raise `InvalidUrlError`. |
| `codec.py` | `encode_slot(idx)` / `decode_slot(code)` | Reversible Base62 slot encoding eliminates secondary probe loops during `resolve(code)`, giving strict \(O(1)\) lookups with zero extra memory. | Round-trip bijection across `0..99,999`; malformed or out-of-range codes cleanly fail decoding -> `ShortCodeNotFoundError`. |
| `table.py` | `InMemoryUrlShortener(capacity=100_000)` | Pre-allocated fixed-size array (`list[Slot \| None]`), deterministic SHA-256 initial slot (cross-platform reproducible, unlike Python's salted `hash()`), linear probing, and diagnostic counters (`size`, `capacity`, `collision_count`, `max_probe_length`). | Forced collisions (tiny capacity + injectable hash) probe & wrap around cleanly; `100,000` inserts succeed; the `100,001`st fails with zero overwrites while repeat hits still succeed. |
| `http_server.py` | Thin stdlib `http.server` adapter | Zero third-party dependencies in Phase 1; maps domain results directly to `201` (new), `200` (idempotent hit), `302` (redirect), `400`, `404`, and `507`. | End-to-end HTTP integration tests verify headers (`Location`), JSON payloads, and status codes without external infrastructure. |

---

## 5. Explicit Phase 1 Boundaries (Intentional Non-Goals)

To prove disciplined scoping before scaling, the following are **intentionally absent** from Phase 1 and deferred to Phases 2 and 3 (see [SOW](../../../docs/SOW.md) and [Phase 1 vs. Phase 2](../../../docs/architecture/phase-1-vs-phase-2.md)):

* No Redis, SQL/NoSQL database, or disk persistence (process memory only).
* No replication or multi-AZ failover.
* No authentication, custom aliases, expiration, deletion/disabling (`410 Gone`), or click analytics.
* No cryptographic anti-enumeration alias randomization (Phase 1 explicitly mandates deterministic URL-to-slot mapping; Phase 2 switches to unpredictable 8-char Base62 aliases + 256 fixed logical shards).
