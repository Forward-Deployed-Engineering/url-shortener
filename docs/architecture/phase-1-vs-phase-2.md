# Architecture: Phase 1 Baseline vs. Phase 2 Production

This document illustrates the Phase 1 single-process baseline, shows how the system evolves into the Phase 2 distributed architecture with 256 fixed logical shards, and explains alias routing, online expansion, and enumeration mitigations.

---

## 1. Phase 1 Baseline Architecture (Single Process, In-Memory, `<= 100,000` Mappings)

No Redis, no database, no durability, no replication, no authentication, no custom aliases, no expiration/deletion, and no analytics.

```text
                       Single OS Process (No DB / No Redis / No Auth)
  +----------------------------------------------------------------------------------+
  |                                                                                  |
  |   Client                                                                         |
  |     |                                                                            |
  |     +--- create(raw_url) -----------------------------+                          |
  |     |                                                 v                          |
  |     |                                 +-------------------------------+          |
  |     |                                 |   URL Validator & Normalizer  |          |
  |     |                                 |  - HTTP/HTTPS scheme only     |          |
  |     |                                 |  - Lowercase scheme & host    |          |
  |     |                                 |  - Strip default :80 / :443   |          |
  |     |                                 +---------------+---------------+          |
  |     |                                                 | (invalid -> 400)         |
  |     |                                                 v                          |
  |     |                                 +-------------------------------+          |
  |     |                                 |   Deterministic Hasher        |          |
  |     |                                 |  start = hash(norm_url) % N   |          |
  |     |                                 +---------------+---------------+          |
  |     |                                                 |                          |
  |     |                                                 v                          |
  |     |                                 +-------------------------------+          |
  |     |                                 |  Open-Addressing Linear Probe |          |
  |     |                                 |  for step in 0..N-1:          |          |
  |     |                                 |    idx = (start + step) % N   |          |
  |     |                                 |    - match norm_url -> reuse  |          |
  |     |                                 |    - empty slot     -> insert |          |
  |     |                                 |  table full -> ERR (no overw) |          |
  |     |                                 +---------------+---------------+          |
  |     |                                                 |                          |
  |     |                                                 v                          |
  |     |     +---------------------------------------------------------------+      |
  |     |     |       Fixed-Capacity In-Memory Table (N = 100,000 slots)      |      |
  |     |     |  [0] { code, norm_url } | [1] EMPTY | ... | [99999] { ... }   |      |
  |     |     +---------------------------------------------------------------+      |
  |     |                                                 ^                          |
  |     |                                                 | O(1) slot lookup         |
  |     +--- resolve(code) -------------------------------+                          |
  |            (map code -> slot_idx; return norm_url or 404 NotFound)               |
  |                                                                                  |
  +----------------------------------------------------------------------------------+
```

---

## 2. Phase 2 Production Architecture (Multi-AZ, 256 Fixed Logical Shards)

```text
  Public Readers (100k peak RPS)              Authenticated Owners (~40-400 RPS)
               |                                             |
               v                                             v
   +-----------------------+                     +------------------------+
   | Edge / L7 Load Bal.   |                     | API Gateway + AuthN/Z  |
   | (TLS, Rate Limit)     |                     | (Idempotency-Key chk)  |
   +-----------+-----------+                     +-----------+------------+
               |                                             |
               v                                             v
   +-----------------------+                     +------------------------+
   | Regional Redirect Svc |                     | Link Management Service|
   | - Stateless, Multi-AZ |                     | - 8-char Base62 gen    |
   | - 302/307, 404, 410   |                     | - Custom alias (409)   |
   +-----+-----------+-----+                     | - link_version CAS     |
         |           |                           +-----------+------------+
         |           | async fire-and-forget                 |
         |           +------------------------+              |
         v                                    v              v
   +-----------------------+         +---------------+   +------------------------+
   | Bounded Hot Cache     |         | Click Event   |   | 256-Shard Router       |
   | (Redis/Valkey Cluster)|         | Log (Kafka)   |   | shard = hash(alias)&FF |
   | - Active + 410 +      |         +-------+-------+   | Reads epoch-versioned  |
   |   short-TTL 404       |                 |           | routing table          |
   +-----------+-----------+                 v           +-----+------------------+
               | cache miss          +---------------+         |
               +-------------------->| Async Click   |         |
                  (read-through)     | Aggregator    |         |
               +-------------------->| (<= 1m lag)   |         |
               |                     +---------------+         |
               v                                               v
   +--------------------------------------------------------------------------+
   |      Physical Storage Pool (Multi-AZ Replicated; expands 4 -> 6 nodes)   |
   |                                                                          |
   |  [Node 1: Shards 0..42]   [Node 2: Shards 43..85]   [Node 3: 86..127]    |
   |  [Node 4: Shards 128..170][Node 5: Shards 171..213] [Node 6: 214..255]   |
   |       ^                                                                  |
   |       | Snapshot + WAL/CDC stream + Epoch-fenced <=5s cutover            |
   +-------+------------------------------------------------------------------+
           |
   +-------+------------------------------------------------------------------+
   | Shard Control Plane (Raft/etcd consensus)                                |
   | - Stores 256-entry map: { shard_id -> primary_node, epoch, state }       |
   | - Operator API: plan, start, pause, resume, rollback, retire             |
   +--------------------------------------------------------------------------+
```

---

## 3. What Changes Between Phase 1 and Phase 2

| Dimension | Phase 1 (In-Memory Core) | Phase 2 (Production Service) |
| --- | --- | --- |
| **Capacity & Storage** | Single process, fixed `100,000`-slot array in RAM; hard failure when full. | `256` fixed logical shards across multi-AZ replicated storage nodes (`~600 GB/yr` logical) + bounded regional hot cache. |
| **Fault Tolerance** | None; process crash loses all state. | Survives full single-zone failure via multi-AZ stateless replicas, cache HA, and synchronous/quorum storage replication. |
| **Create Semantics** | Unauthenticated; deduplicates globally by normalized URL. | Authenticated owners; distinct links may target the same URL; caller `Idempotency-Key` guarantees safe retries. |
| **Alias Generation** | Deterministic hash + linear probe over fixed table. | Unpredictable 8-char Base62 CSPRNG / keyed permutation + custom aliases (`409` conflict); aliases are **never reused**. |
| **Lifecycle & Outcomes** | Active (`200`/redirect) vs. `404 Not Found`. | Active (`302`/`307`), Unknown (`404`), Expired or Disabled (`410 Gone` tombstone), Cutover (`503` retryable). |
| **Concurrency Control** | Single-process lock/single-thread isolation. | Monotonic `link_version` CAS on management mutations; fencing epochs on shard ownership. |
| **Analytics** | Out of scope. | Asynchronous click stream + aggregator (`<= 1 min` lag), decoupled from redirect latency. |
| **Scaling Mechanism** | Fixed capacity; none. | Online `4 -> 6` node expansion over `24h` without changing logical shard IDs; pause/resume/rollback controls. |

---

## 4. Mapping Final Aliases to Logical Shards

Every final alias—whether generated or custom—is mapped deterministically to one of `256` fixed logical shards:

```text
logical_shard_id = hash64(canonical_alias) & 0xFF   // 0..255
```

Why hash the **final alias** rather than `owner_id` or `destination_url`:
1. `resolve(code)` only receives the alias; hashing the alias enables \(O(1)\) stateless routing with zero directory lookups.
2. Both generated and custom aliases land uniformly across all 256 shards.
3. Logical shard identities (`0..255`) never change when physical nodes are added (`4 -> 6`, or later `6 -> 12`). Only the tiny 256-row `logical_shard -> (physical_node, epoch)` routing table updates.

---

## 5. Online `4 -> 6` Node Migration Without Losing Redirects or Admitting Dual Owners

Moving from 4 physical nodes (`64` shards/node) to 6 physical nodes (`42–43` shards/node) relocates `~85` logical shards one (or a small batch) at a time via a strict fencing state machine:

```text
  [STEADY (Source, epoch E)]
              |
              | 1. Start migration (operator can PAUSE / RESUME / ROLLBACK here)
              v
  [BACKFILLING]  -- throttled snapshot copy of shard S from Source -> Target
              |
              | 2. Snapshot complete (operator can PAUSE / RESUME / ROLLBACK here)
              v
  [TAILING]      -- continuous WAL/CDC replay until lag < ~500 ms
              |
              | 3. Operator/coordinator triggers final cutover
              v
  [CUTOVER_FENCING (<= 5s)]
              |  a. Source fences shard S -> READ_ONLY (rejects writes with 503 Retry-After)
              |  b. Target replays final WAL tail until target_lsn == source_final_lsn
              |  c. Control plane atomically commits (owner=Target, epoch=E+1)
              |  d. Target opens for writes at epoch E+1; clients retry safely
              v
  [CUTOVER_COMPLETE (Target, epoch E+1)]
              |  (old source remains fenced & non-authoritative; retired after soak)
              v
  [RETIRED]      -- old shard copy garbage-collected on Source
```

### Key Safety Guarantees
* **No conflicting owners (split-brain prevention):** Every storage write carries the router's `fencing_epoch`. Both Source and Target reject any write whose epoch does not match their local authoritative epoch. Source stops accepting writes *before* the control plane issues `epoch E+1` to Target.
* **No lost acknowledged writes:** Source only acknowledges writes flushed to its durable WAL. Cutover waits until Target's applied LSN matches Source's exact final fenced LSN before switching ownership.
* **Zero redirect downtime:** During `BACKFILLING` and `TAILING`, redirects read from cache + Source. Even during the `<= 5s` `CUTOVER_FENCING` window, Source remains readable (and hot caches keep serving), and once `epoch E+1` commits, cache misses seamlessly route to Target.
* **Pause, Resume, Rollback:** Anytime before step `3c` commits, operators can pause backfill/tailing, resume it, or roll back by dropping the Target shadow copy and lifting the cutover fence—leaving Source as the sole uninterrupted owner.

---

## 6. Alias Predictability & Enumeration Risk

Malicious-link scanning and rich analytics are outside scope, but alias predictability is a first-order security concern:
* **Risks of sequential/deterministic aliases:** Sequential counters (`Base62(1), Base62(2), ...`) enable trivial scraping of all links, expose creation-rate business metrics, and allow attackers to guess unlisted/private documents. Deterministic URL hashing (used intentionally in Phase 1) also leaks whether a specific URL has already been shortened.
* **Production mitigations:**
  1. **Unpredictable generation:** Generate 8-character Base62 aliases via CSPRNG (or a secret-keyed 64-bit Feistel permutation over a per-shard counter, guaranteeing uniqueness without predictability).
  2. **Sparse keyspace:** `62^8 ≈ 2.18 × 10^14` means 10 years of links (`12B`) occupy only `0.0055%` of the space—random guessing succeeds at `~1 in 18,000` attempts.
  3. **Edge defenses:** Per-IP/ASN rate limiting on `404` bursts plus short-TTL negative caching protects storage shards from enumeration floods.
  4. **Never reuse:** Disabled or expired aliases permanently return `410 Gone`, preventing link-hijacking against previously shared URLs.
