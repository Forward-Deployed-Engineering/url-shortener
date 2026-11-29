# ADR 0003: Production Alias Space, Generation, and Enumeration Resistance

* **Status:** Accepted
* **Phase:** Phase 2

## Context

In production, the service creates `100M` links/month (`1.2B/year`, `12B` over 10 years). Generated aliases must use a case-sensitive URL-safe alphabet and are **never reused** (even after expiration or disablement). Custom aliases must also be supported without colliding with generated aliases. Finally, we must mitigate alias predictability and enumeration risk.

## Decision

1. **Alphabet & Length:**
   * Use **8-character case-sensitive Base62** (`0-9a-zA-Z`) for generated aliases.
   * Keyspace: `62^8 = 218,340,105,584,896` (`~2.18 × 10^14`). After 10 years (`12B` aliases), utilization is only `0.0055%`.
2. **Unpredictable Generation:**
   * Generate candidate aliases using a cryptographically secure pseudorandom generator (CSPRNG) mapped uniformly to 8 Base62 characters (or a secret-keyed 64-bit Feistel permutation over a per-shard sequence counter).
   * Perform an atomic unique insert on the target logical shard (`ON CONFLICT DO NOTHING` / conditional write); retry with a fresh CSPRNG sample if an ultra-rare collision occurs (expected collision probability at 10 years is `~5.5 × 10^-5`).
3. **Custom Alias Validation & Isolation:**
   * Allow custom aliases matching `^[0-9a-zA-Z_-]{3,64}$` (rejecting reserved system paths such as `api`, `health`, `admin`, `metrics`).
   * Custom alias collisions (against any active, expired, or disabled alias) return HTTP `409 Conflict`.
4. **Never-Reuse Tombstone Policy:**
   * Expired or disabled aliases remain permanently recorded (or tombstoned) in their logical shard so neither a generated alias nor a custom alias can ever reclaim a previously issued code.
5. **Enumeration Mitigations:**
   * Pair sparse 8-char random aliases with edge per-IP/ASN rate limiting on `404` spikes and short-TTL negative caching (`10–30s`) so scanning traffic cannot exhaust storage shard IOPS.

## Consequences

* **Positive:** Virtually zero collision overhead, 180,000+ years of namespace headroom at the stated rate, strong defense against sequential scraping and business-volume leakage, and zero link-hijacking from alias reuse.
* **Trade-off:** One extra character compared to 7-char aliases (8 vs. 7 chars), which is negligible for users while increasing sparsity by `62x`. Keeping tombstones forever grows storage linearly with all historical links, which is already budgeted in the `600 GB/year` capacity plan.
