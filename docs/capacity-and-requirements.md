# Requirements, Traffic Estimates, and Capacity Model

This document answers the foundational design sizing questions before selecting production infrastructure components. Every number derived from the [problem brief](../problem-brief/url-shortening-service.md) is separated from every added assumption.

---

## 1. Essential Journeys, Outcomes, and Exclusions

### Phase 1 — Small-Scale In-Memory Core (`<= 100,000` active mappings)

| Aspect | Specification |
| --- | --- |
| **Create journey** | `create(url)` validates an HTTP(S) URL, normalizes it, hashes to an initial slot in a fixed 100,000-slot table, and linearly probes until matching the same normalized URL (idempotent return) or finding an empty slot (insert). |
| **Resolve journey** | `resolve(code)` returns the stored destination URL or a distinct `NotFound` result. |
| **Failure invariants** | Invalid URLs fail cleanly (`400`). A full table fails cleanly without overwriting any existing mapping. |
| **Explicit exclusions** | Redis, databases, disk persistence, replication, authentication, custom aliases, expiration, deletion/disabling, analytics, and multi-node routing. |

### Phase 2 — Production Distributed Service

| Aspect | Specification |
| --- | --- |
| **Create journey** | Authenticated client creates a generated alias (case-sensitive URL-safe, never reused) or custom alias (`409 Conflict` on collision) with a caller-supplied `Idempotency-Key` for safe retries. |
| **Management journey** | Authenticated owner disables an alias or sets/updates expiration using optimistic concurrency control against a monotonic `link_version`. |
| **Redirect journey** | Public reader resolves an active alias to a redirect (`302`/`307`). Non-redirect outcomes stay distinct: `404 Not Found` (unknown) vs. `410 Gone` (expired or disabled). |
| **Analytics journey** | Redirects emit click events asynchronously; click counts may lag by up to `1 minute`. |
| **Expansion journey** | `256` fixed logical shards rebalance from `4` to `6` physical storage machines within `24 hours`. Redirects stay online throughout; writes may return an explicit retryable response for `<= 5 seconds` during final cutover; operators can `pause`, `resume`, or `rollback` before retiring old ownership. |
| **Explicit exclusions** | Malicious-link scanning/reputation pipelines and rich BI/analytics reporting UIs. |

---

## 2. Stated Workload Inputs

From the problem brief:
* **New links:** `100,000,000` new links/month (`100M/mo`)
* **Peak redirect traffic:** `100,000` redirect requests/second (`100k RPS`)
* **Redirect latency SLO:** `p99 < 100 ms` from the nearest serving region
* **Durability / HA:** Link metadata survives a single-zone (AZ) failure; aliases are never reused
* **Analytics freshness SLO:** Click analytics may lag by `<= 1 minute`
* **Sharding & expansion:** `256` fixed logical shards moving `4 -> 6` physical storage nodes within `24 hours`; `<= 5s` retryable write cutover window

---

## 3. Capacity Derivations & Explicit Assumptions

### 3.1 Average & Assumed Peak Create Rates
* **Assumptions:**
  * `1 month = 30 days = 2,592,000 seconds`.
  * Diurnal peak-to-average write factor = `5x`; burst/campaign provisioning factor = `10x`.
* **Derivations:**
  * **Average create rate:** `100,000,000 / 2,592,000 ≈ 38.6 writes/sec` (~`39 RPS`).
  * **Typical daily peak create rate (`5x`):** `~193 writes/sec` (~`200 RPS`).
  * **Provisioned burst create capacity (`10x`):** `~386 writes/sec` (~`400 RPS`).
* **Architectural implication:** Even at 10x write burst, peak reads (`100,000 RPS`) outnumber writes by `~250:1` (and `~2,600:1` vs. average writes). The system is overwhelmingly read-dominated.

### 3.2 Redirects per Day
* **Assumptions:**
  * Diurnal peak-to-average read ratio = `4x` (typical global web traffic; `3x` if flatter).
* **Derivations:**
  * **Average redirect rate:** `100,000 / 4 = 25,000 RPS`.
  * **Expected redirects/day:** `25,000 * 86,400 = 2.16 billion redirects/day`.
  * **Theoretical 24/7 peak ceiling:** `100,000 * 86,400 = 8.64 billion redirects/day`.

### 3.3 One-Year Mapping Storage
* **Annual new links:** `100M/mo * 12 = 1.2 billion links/year`.
* **Assumptions:**
  * **Logical record + index footprint = `500 bytes/link`**:
    * Payload fields (`~300 B` avg): `alias` (`~16 B` avg incl. custom aliases), `destination_url` (`~200 B` avg), `owner_id` (`16 B`), `status` (`4 B`), `created_at` / `updated_at` / `expires_at` (`24 B`), `link_version` (`8 B`), flags/metadata (`~32 B`).
    * Storage engine & index overhead (`~200 B`): tuple/page header + primary B-tree/LSM key on `alias` + secondary index on `(owner_id, created_at)`.
    * Idempotency keys live in a separate TTL-bounded store (24h–7d retention), contributing negligible 1-year growth (`~3.3M–23M` rows = `< 5 GB`).
  * **Replication & storage headroom:** `3x` multi-AZ replication (quorum survival across a single-zone failure) + `35%` operational headroom (WAL, compaction, free-space buffer).
* **Derivations:**
  * **Logical 1-year dataset:** `1.2e9 * 500 B = 600 GB/year` (`~2.34 GB` logical per shard across `256` shards).
  * **Replicated 1-year dataset (`3x`):** `1.8 TB`.
  * **Provisioned cluster disk (`+35%` headroom):** `~2.8–3.0 TB` total (`~700–750 GB/node` on 4 nodes; `~470–500 GB/node` after expanding to 6 nodes).
* **Rebalance feasibility check (`4 -> 6` nodes in `24h`):**
  * Moving from 4 nodes (`64` shards/node) to 6 nodes (`42–43` shards/node) transfers `~85` logical shards (`~200 GB` logical, `~600 GB` across replicas).
  * Even throttled to a conservative `50 MB/s` background backfill rate to protect serving IOPS, `200 GB` transfers in `~1.1 hours`—leaving enormous safety margin inside the `24-hour` window for verification, pauses, or rollbacks.

### 3.4 Redirect Bandwidth
* **Assumptions:**
  * Average inbound HTTP `GET /{alias}` request = `500 B`.
  * Average outbound HTTP `302`/`307` response (`Location` header ~`200 B` + standard headers) = `500 B` (upper bound `1 KB` for long URLs/verbose headers).
* **Derivations:**
  * **Peak egress bandwidth:** `100,000 * 500 B = 50 MB/s` (`400 Mbps`), up to `100 MB/s` (`800 Mbps`) at `1 KB/response`.
  * **Peak ingress bandwidth:** `~50 MB/s` (`400 Mbps`).
  * **Average daily egress:** `2.16e9 * 500 B = 1.08 TB/day`.
* **Architectural implication:** Raw network bandwidth is modest. The actual redirect bottlenecks are TLS/connection concurrency, cache hit ratio, and tail-latency amplification during hot-key bursts.

### 3.5 Bounded Hot-Cache Footprint
* **Assumptions:**
  * Redirect traffic follows a heavy Zipf/Pareto distribution where recent and popular links account for the vast majority of clicks.
  * Target bounded cache capacity = **50M–100M hot entries** (~0.5–1 full month of link creation, or the active hot working set across the entire corpus).
  * Per-entry cache footprint = **`400 B`** (`alias`, `destination_url`, `status`, `expires_at`, `link_version`, plus hash-table/allocator metadata).
  * Operational overhead = `30%` memory fragmentation headroom + `2x–3x` multi-AZ replication per serving region.
* **Derivations:**
  * **Usable cache payload RAM:**
    * `50M entries * 400 B = 20 GB`
    * `100M entries * 400 B = 40 GB`
  * **Provisioned cache cluster RAM (per region, with headroom + HA):** `~60–150 GB`.
  * **Cache policy:** LRU/LFU eviction keeps memory strictly bounded; cache `410 Gone` tombstones aggressively (immutable state) and apply short-TTL negative caching (`10–30s`) for `404 Not Found` to absorb enumeration scans without hitting storage.

### 3.6 Alias-Space Headroom
* **Alphabet:** Case-sensitive URL-safe **Base62** (`0-9a-zA-Z`, 62 symbols). Never reused.
* **10-year cumulative demand:** `1.2B/year * 10 = 12 billion aliases`.

| Length | Total Keyspace (`62^L`) | Years at `1.2B/yr` | 10-Year Occupancy | Assessment |
| --- | --- | --- | --- | --- |
| 6 chars | `56.8B` (`5.68e10`) | `~47 yrs` | `21.1%` | Too dense; high collision and enumeration risk. |
| 7 chars | `3.52T` (`3.52e12`) | `~2,934 yrs` | `0.34%` | Viable, moderate sparsity. |
| **8 chars** | **`218.3T` (`2.18e14`)** | **`~181,950 yrs`** | **`0.0055%`** | **Selected.** Near-zero collision probability and strong sparsity against random guessing. |

*(Using 8-char Base64url `[0-9a-zA-Z_-]` yields `64^8 = 2^48 ≈ 281.5T` with identical UX characteristics.)*

---

## 4. Core Service Qualities & Availability vs. Cutover Trade-off

We anchor the production architecture on **three primary service qualities**:

1. **Always-Available, Low-Latency Redirects (`99.99%` availability, `p99 < 100 ms`):** Redirects are the revenue- and user-critical hot path; they must continue uninterrupted across single-AZ outages and during 24-hour physical node expansions.
2. **Durable, Single-Owner Write Integrity:** Zero lost acknowledged writes, zero conflicting shard owners (no split-brain), safe retries via `Idempotency-Key`, and strict optimistic concurrency via `link_version`.
3. **Safe, Reversible Operational Elasticity:** Expanding `256` fixed logical shards from `4 -> 6` physical machines supports operator `pause`, `resume`, and `rollback` before retiring old ownership.

### Always-Available Redirects vs. Bounded `<= 5s` Retryable Write Window

| Dimension | Redirects (`GET /{alias}`) | Creates & Management Writes (`POST`/`PATCH`) |
| --- | --- | --- |
| **Mutability** | Read-only; does not require exclusive write lock. | Mutates shard state; requires a single authoritative shard owner to enforce uniqueness and `link_version` ordering. |
| **During backfill (`~24h`)** | Served normally from hot cache and current authoritative shard owner/replicas. | Served normally by the source shard owner; changes stream continuously to the target node. |
| **During final cutover (`<= 5s`)** | **Zero downtime.** Cache hits serve directly; misses read from the fenced source (still readable) or newly active target. | Source enters `FENCED_READ_ONLY` and returns explicit retryable `503 Service Unavailable` (`Retry-After: 1`, code `SHARD_CUTOVER_RETRYABLE`) while the final WAL delta drains to the target and the epoch flips atomically. |
| **Client contract** | Transparent HTTP redirect. | Clients retry safely with the same `Idempotency-Key` (creates) or `expected_version` (management writes); no acknowledged write is ever lost. |
