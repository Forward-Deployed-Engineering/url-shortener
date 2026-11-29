# ADR 0006: 256 Fixed Logical Shards and Online `4 -> 6` Physical Expansion

* **Status:** Accepted
* **Phase:** Phase 2 & Phase 3

## Context

Production storage must model `256` fixed logical shards separately from physical storage machines, then expand from `4` to `6` physical machines within `24 hours` without changing logical shard identities. Redirects must stay available throughout the expansion. Only during final cutover may creates and management writes return an explicit retryable response for at most `5 seconds`, with zero lost acknowledged writes, zero dual-owner conflicts, and operator controls to `pause`, `resume`, or `rollback` before retiring old ownership.

## Decision

1. **Fixed Logical Shard Indirection (`0..255`):**
   * Route every alias deterministically via `logical_shard_id = hash64(canonical_alias) & 0xFF`.
   * Maintain a 256-row cluster routing table in a consensus-backed control plane (e.g., Raft/etcd):
     `{ shard_id, primary_node, replica_nodes, fencing_epoch, state }`.
   * Routers cache the 256-entry table in memory and receive push updates (plus reactive refresh on epoch-mismatch rejections from storage nodes).
2. **Balanced `4 -> 6` Rebalance Plan:**
   * Initial placement on 4 nodes: `64` logical shards per node.
   * Target placement on 6 nodes: `43` shards on 4 nodes and `42` shards on 2 nodes (`4*43 + 2*42 = 256`), requiring only `85` shard moves (`~200 GB` logical data at Year 1, transferable in `~1.1h` at a conservative `50 MB/s` throttle).
3. **Epoch-Fenced Migration Protocol:**
   * Migrate shards in small concurrent batches (e.g., 2–4 shards at a time) to bound I/O impact and blast radius.
   * **Phase A (`BACKFILLING`):** Take a consistent snapshot at `snapshot_lsn` on Source and stream it to Target while Source continues serving all reads and writes normally.
   * **Phase B (`TAILING`):** Stream Source WAL/CDC changes from `snapshot_lsn` forward to Target until replication lag is under `500 ms`.
   * **Phase C (`CUTOVER_FENCING`, `<= 5s`):**
     1. Control plane instructs Source to fence shard `S` as `FENCED_READ_ONLY` at current `epoch E`. Source rejects new writes for shard `S` with retryable `503` (`SHARD_CUTOVER_RETRYABLE`, `Retry-After: 1`) while continuing to serve reads.
     2. Source reports its exact `final_lsn` (no more writes can enter shard `S` at `epoch E`).
     3. Target applies the remaining WAL delta until `target_lsn == final_lsn`.
     4. Control plane atomically commits `{ shard_id: S, primary_node: Target, fencing_epoch: E + 1, state: CUTOVER_COMPLETE }`.
     5. Target opens writes for shard `S` at `epoch E + 1`; routers refresh and retryable client writes succeed cleanly.
   * **Phase D (`RETIRED`):** After post-cutover verification/soak confirms healthy traffic on Target, the coordinator retires and garbage-collects shard `S` on Source.
4. **Operator Controls (`pause`, `resume`, `rollback`):**
   * **`pause`:** Halts backfill throttling or holds before entering `CUTOVER_FENCING`. Source remains authoritative.
   * **`resume`:** Continues backfill/tailing from the last checkpointed LSN.
   * **`rollback`:** Permitted at any point prior to `RETIRED` (and trivially zero-impact before step `C4` commits). Before `C4`, un-fence Source (if fenced) and discard the Target shadow copy. If a cutover was aborted cleanly before `C4`, no writes ever landed on Target.
5. **Dual-Owner Prevention (Fencing Epochs):**
   * Every write request carries `fencing_epoch`. Any storage node rejects writes with `request.epoch != local_shard.epoch` (`STALE_EPOCH`), forcing the router to refresh from the control plane. A delayed or partitioned Source node can never accept writes after being fenced.

## Consequences

* **Positive:** Redirects remain `100%` online throughout the 24-hour migration; write interruption is isolated per shard to a bounded `<= 5s` window; zero acknowledged writes can be lost; operators retain full control over pacing and rollback.
* **Trade-off:** Introduces a lightweight control plane and epoch validation on every write path, which adds negligible latency (`< 1 ms` via cached routing tables) while eliminating an entire class of distributed split-brain failures.
