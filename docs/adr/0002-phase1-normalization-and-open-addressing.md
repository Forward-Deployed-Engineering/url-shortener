# ADR 0002: Phase 1 URL Normalization and Fixed-Capacity Open Addressing

* **Status:** Accepted
* **Phase:** Phase 1

## Context

Phase 1 specifies a single-process, in-memory core holding at most `100,000` active mappings with zero external dependencies (no database, no Redis). Repeat calls to `create(url)` for the same normalized URL must return the exact same short code. A deterministic hash chooses an initial slot in a fixed-capacity table, collisions probe subsequent slots until finding either the same normalized URL or an empty slot, and a full table must fail without overwriting an existing mapping.

## Decision

1. **Validation & Canonical Normalization:**
   * Accept only syntactically valid `http` or `https` URLs with a non-empty host.
   * Normalize by:
     * lowercasing the scheme and host,
     * stripping default ports (`:80` for `http`, `:443` for `https`),
     * resolving dot-segments (`.` and `..`) in the path and ensuring an empty path becomes `/`,
     * preserving case-sensitivity in path and query strings (per RFC 3986, path/query segments may be case-sensitive on origin servers),
     * stripping whitespace around input only if explicitly trimmed, or rejecting raw whitespace/control characters.
2. **Fixed-Capacity Open-Addressing Table (`N = 100,000`):**
   * Pre-allocate an array of `100,000` slots (`Slot | null`).
   * Compute `initial_slot = deterministic_hash(normalized_url) % 100_000` using a stable, non-randomized hash function (e.g., SHA-256 first 64 bits or FNV-1a/xxHash64 with fixed seed) so slot placement is reproducible across runs and languages.
   * Linearly probe `idx = (initial_slot + step) % 100_000` for `step = 0 .. 99_999`:
     * If `slots[idx]` holds the exact same `normalized_url`, return `slots[idx].code`.
     * If `slots[idx]` is empty, assign the deterministic short code for `idx`, store `{ code, normalized_url }`, increment `size`, and return `code`.
   * If all `100,000` slots are occupied (or the probe completes a full loop without a match), fail explicitly with `CapacityExhaustedError` **without modifying any slot**.
3. **O(1) `resolve(code)`:**
   * Encode `slot_idx` reversibly into a clean short code (e.g., Base62 of a fixed reversible mapping of `slot_idx`, or backed by a parallel `code -> slot_idx` lookup map bounded by `N = 100,000`).
   * `resolve(code)` validates the code, checks the target slot directly in \(O(1)\), and returns either `normalized_url` or `NotFound`.

## Consequences

* **Positive:** Exact compliance with the Phase 1 specification, \(O(1)\) lookups, zero overwrites under full capacity, and 100% deterministic behavior for unit and property tests.
* **Trade-off:** Open addressing degrades toward \(O(N)\) probe lengths as load factor approaches `100%` (e.g., slots `99,000..100,000`). Because Phase 1 caps capacity at `100,000` in-memory slots and explicitly specifies linear probing in a fixed-capacity table, even worst-case linear scans complete in low single-digit milliseconds while strictly obeying the brief.
* **Phase 2 Transition:** In Phase 2, deterministic URL-hash probing is retired in favor of unpredictable alias generation and `256` fixed logical shards backed by durable multi-AZ storage.
