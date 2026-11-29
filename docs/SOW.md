# Statement of Work (SOW): URL Shortening Service

This Statement of Work translates the [original problem brief](../problem-brief/url-shortening-service.md) into clear engineering phases, deliverables, explicit boundaries, and objective acceptance criteria. Each phase is designed to be independently inspectable, testable, and demonstrable.

---

## Engagement Goal

Deliver a URL-shortening service in deliberate, auditable increments:

1. Start with a deterministic, fixed-capacity, single-process in-memory core (`<= 100,000` active mappings) with zero external infrastructure dependencies.
2. Derive the full quantitative capacity model and architectural invariants before selecting production components.
3. Evolve the system into a production-ready architecture supporting authenticated link management, safe retries, optimistic concurrency, single-zone fault tolerance, asynchronous click analytics, and online expansion of 256 fixed logical shards from 4 to 6 physical storage nodes with zero redirect downtime.

---

## Phase 0 — Discovery, Capacity Model & Architecture Baseline

**Objective:** Establish shared truth on requirements, exclusions, quantitative estimates, SLOs, and architectural decisions prior to writing application code.

### Deliverables
* Original problem specification preserved verbatim in [`problem-brief/url-shortening-service.md`](../problem-brief/url-shortening-service.md).
* Phased SOW (`docs/SOW.md`).
* Quantitative capacity model and SLO definitions (`docs/capacity-and-requirements.md`).
* Phase 1 baseline and Phase 2 production architecture documentation with ASCII diagrams (`docs/architecture/phase-1-vs-phase-2.md`).
* Architecture Decision Records (`docs/adr/0001` through `0006`).
* Minimal runnable toolchain scaffold with passing smoke check.

### Acceptance Criteria
* Every stated workload number (`100M` links/month, `100k` peak redirect RPS, `p99 < 100 ms`, `256` logical shards, `4 -> 6` machines in `24h`, `<= 5s` cutover window, `<= 1 min` analytics lag) is traced to explicit capacity math and design decisions.
* Every added assumption (record size, peak-to-average ratio, cache working set, replication factor) is explicitly named.

---

## Phase 1 — Single-Process In-Memory Core

**Objective:** Build the deliberately small, deterministic core with strict no-overwrite and capacity guarantees.

### Scope
* URL validation (valid HTTP/HTTPS URLs only; reject malformed or non-HTTP(S) schemes).
* Canonical URL normalization (lowercase scheme/host, strip default ports `:80`/`:443`, normalize path dot-segments, preserve meaningful path/query bytes).
* Fixed-capacity in-memory table (`N = 100,000` slots).
* Deterministic hashing to an initial slot plus linear probing on collision until either:
  * the identical normalized URL is found (returning the existing short code idempotently), or
  * an empty slot is found (inserting and returning the short code).
* Explicit capacity exhaustion failure when all `100,000` slots are occupied, guaranteeing **zero overwrites** of live mappings.
* `resolve(code)` returning either the stored destination URL or a distinct `NotFound` outcome.
* Thin HTTP adapter and CLI/benchmark harness for inspection and local testing.

### Explicit Exclusions (Phase 1)
Redis, databases, disk persistence/durability, replication, authentication, custom aliases, expiration, deletion/disabling, and click analytics.

### Acceptance Criteria
* Repeat `create(url)` calls for equivalent unnormalized inputs (e.g., `HTTP://Example.COM:80/a/b/../c` and `http://example.com/a/c`) return the exact same short code.
* Hash collisions resolve deterministically without overwriting existing mappings.
* Inserting `100,000` distinct normalized URLs succeeds; the `100,001`st distinct URL fails cleanly with a capacity error while all `100,000` existing mappings remain intact and resolvable.
* `resolve(code)` returns the exact destination for every active code and `NotFound` for unknown codes.

---

## Phase 2 — Production Link Engine, Contracts & Async Analytics

**Objective:** Evolve the domain model and HTTP API for production multi-tenant traffic, security, lifecycle semantics, and fault tolerance.

### Scope
* **Authentication & Ownership:** Authenticated principals own the links they create and manage.
* **Alias Generation & Custom Aliases:**
  * Generated aliases use an 8-character case-sensitive URL-safe alphabet (Base62) via CSPRNG or keyed permutation (non-sequential, unpredictable).
  * Custom alias support with uniqueness enforcement returning `409 Conflict` on collision.
  * Strict never-reuse invariant across active, expired, and disabled aliases.
* **Safe Retries & Optimistic Concurrency:**
  * `POST` create requires a caller-supplied `Idempotency-Key` (scoped by owner + payload hash) so network retries are safe.
  * Management mutations (`disable`, `set expiration`) require `expected_version` matching the monotonic `link_version`, returning `409`/`412` on stale updates.
* **Distinct Redirect & Lifecycle Outcomes:**
  * Active link: `302 Found` / `307 Temporary Redirect` with `Location` header.
  * Unknown alias: `404 Not Found`.
  * Expired or disabled alias: `410 Gone`.
* **Bounded Hot-Cache Layer:** Size-bounded cache for hot redirect lookups, `410` tombstones, and short-TTL negative caching for `404`s.
* **Asynchronous Click Analytics:** Non-blocking click-event emission to an append-only queue/stream consumed asynchronously within the `<= 1 minute` lag SLO.
* **Single-Zone Failure Tolerance:** Multi-AZ storage replication model and failover semantics verified in tests/runbooks.

### Explicit Exclusions (Phase 2)
Malicious-link scanning/reputation systems and rich BI/analytics reporting dashboards.

### Acceptance Criteria
* Retrying a create request with the same `Idempotency-Key` returns the original alias without creating a duplicate or raising `409`.
* Concurrent management writes with the same `link_version` allow exactly one writer to succeed and reject stale writers.
* Disabled or expired links immediately return `410 Gone`, remain permanently un-reusable, and never collapse into `404 Not Found`.
* Click recording failure or backpressure never fails or stalls the redirect response path.

---

## Phase 3 — 256 Fixed Logical Shards & Online `4 -> 6` Node Expansion

**Objective:** Decouple logical shard identity from physical storage topology and demonstrate zero-redirect-downtime expansion with operator safety controls.

### Scope
* **Stateless Shard Routing:** Map every final alias (generated or custom) to one of `256` fixed logical shards (`shard_id = hash(alias) & 0xFF`).
* **Cluster Topology & Epoch Fencing:** Separate 256-entry shard map `(logical_shard_id -> owner_node, fencing_epoch, migration_state)` from physical node membership.
* **Online Expansion (`4 -> 6` Nodes):**
  * Deterministic rebalancing plan moving ~85 shards (from 64/node to ~42–43/node) without altering logical shard IDs.
  * Phased per-shard migration state machine: `STEADY` -> `BACKFILLING` -> `TAILING` -> `CUTOVER_FENCING` -> `CUTOVER_COMPLETE` -> `RETIRED`.
  * Operator controls: `pause`, `resume`, and `rollback` supported cleanly at any point prior to retiring old ownership.
  * Bounded final cutover window (`<= 5 seconds` per shard) during which creates and management writes receive an explicit retryable response (`503 Service Unavailable`, `Retry-After`, machine-readable cutover code) while redirects continue uninterrupted.
* **Verification Harness:** Automated simulation/chaos test running continuous redirects and writes across a `4 -> 6` expansion (including pause/resume and rollback paths) proving:
  * `0` failed redirects during expansion,
  * `0` lost acknowledged writes,
  * `0` dual-owner split-brain writes,
  * cutover write-freeze duration strictly `<= 5 seconds`.

### Acceptance Criteria
* All 256 logical shard IDs remain invariant before, during, and after moving from 4 to 6 physical nodes.
* Every write acknowledged prior to cutover is present on the new owner immediately after cutover.
* Operator `rollback` before retirement restores clean single-owner operation on the source node with zero data loss.
