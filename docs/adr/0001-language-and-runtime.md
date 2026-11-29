# ADR 0001: Language and Runtime Selection (Python vs. TypeScript)

* **Status:** Accepted
* **Phase:** All Phases

## Context

This repository showcases Forward Deployed Engineering (FDE) thinking: translating an ambiguous multi-phase product brief into a clean, inspectable, testable implementation that other practitioners can read, run locally, and critique.

The two primary candidate languages for this showcase are **Python 3.12+** and **TypeScript (Node.js 22+)**.

## Options Considered

### Option A: Python 3.12+ (Selected)
* **Strengths:**
  * **High algorithmic clarity:** The Phase 1 fixed-capacity open-addressing table, RFC-compliant URL normalizer, and Phase 3 256-shard migration state machine read almost like executable pseudocode, reducing review friction for engineers across disciplines.
  * **Property-based verification (`Hypothesis`):** Well-suited to proving the brief's hardest invariants—such as "100,000 inserts never overwrite a live slot" and "arbitrary sequences of `pause`, `resume`, `rollback`, and `cutover` never admit dual shard owners or drop an acknowledged write."
  * **Zero-dependency Phase 1 core:** Python's standard library (`urllib.parse`, `hashlib`, `dataclasses`, `unittest`) allows the Phase 1 core to run with zero third-party packages, matching the brief's deliberately minimal Phase 1 constraints.
  * **FDE ecosystem alignment:** Python is the most common shared language across data, ML, platform, and customer-engineering teams.
* **Trade-offs:**
  * Static types (`mypy --strict` / `pyright`) are enforced via CI/tooling rather than by the runtime itself.
  * In a real `100,000 RPS` production edge tier, Python's per-worker memory and GIL require more horizontal compute than compiled or single-threaded event-loop runtimes.

### Option B: TypeScript (Node.js 22+ / Fastify / Vitest)
* **Strengths:**
  * **Compile-time state-machine safety:** Discriminated unions and branded types (`LogicalShardId`, `LinkVersion`, `FencingEpoch`) prevent illegal state transitions at compile time.
  * **Strong async I/O throughput:** Event-loop HTTP servers handle high redirect concurrency with lower memory per connection.
  * **Full-stack synergy:** Shares types cleanly if a web-based shard-migration visualizer is added later.
* **Trade-offs:**
  * Requires a build/transpile toolchain (`tsconfig`, bundler/runner) even for the deliberately minimal Phase 1 core.
  * 64-bit hash arithmetic requires `bigint` ergonomics.

## Decision

We adopt **Python 3.12+** with strict type annotations (`mypy --strict`), a `src/` package layout (`pyproject.toml`), zero runtime dependencies for the Phase 1 in-memory core, and `pytest` + `Hypothesis` for unit and property-based verification.

### Production Runtime Pragmatism Note

Choosing Python for this reference implementation does **not** lock a real `100k RPS` deployment into running the public redirect hot path in Python. Because our architecture cleanly separates:
1. **Stateless regional redirect edge** (`GET /{alias}`, `p99 < 100 ms`),
2. **Low-QPS link management API** (`~40–400 RPS`), and
3. **Shard migration control plane** (`256` logical shards),

a production organization can keep the management API and control plane in Python (or TypeScript) while running the ultra-hot redirect edge in Go, Rust, or an Envoy/CDN edge worker—without changing any storage schema, shard mapping, or HTTP contract.

## Consequences

* **Positive:** Immediate local runnability with Python 3.12 stdlib, readable reference code for practitioners, and strong property-based testing of sharding and table invariants.
* **Trade-off:** We must enforce strict typing (`mypy`) and linting (`ruff`) in CI so type safety stays on par with a compiled language.
