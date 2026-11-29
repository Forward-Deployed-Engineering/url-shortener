# URL Shortening Service

A phased, practitioner-inspectable implementation and architecture showcase for the [Design a URL Shortening Service](problem-brief/url-shortening-service.md) system design brief.

The repository is structured the way a Forward Deployed Engineering (FDE) engagement is executed: preserve the raw customer/product brief, derive the quantitative capacity model and architectural decisions before selecting infrastructure, ship a deliberately small deterministic core first, and then evolve cleanly into a production-grade, online-reshardable distributed architecture.

---

## Documentation & Design Artifacts

* **[Problem Brief](problem-brief/url-shortening-service.md)** — Verbatim problem statement, functional goals, and scale targets.
* **[Statement of Work (SOW)](docs/SOW.md)** — Phased scope, explicit exclusions, deliverables, and objective acceptance criteria (Phases 0–3).
* **[Requirements & Capacity Model](docs/capacity-and-requirements.md)** — Journeys, traffic/storage/bandwidth/cache/keyspace derivations with every added assumption named, and SLOs.
* **[Architecture: Phase 1 vs. Phase 2](docs/architecture/phase-1-vs-phase-2.md)** — Baseline and production ASCII diagrams, evolution matrix, alias-to-shard routing, online `4 -> 6` expansion protocol, and enumeration risk analysis.
* **Architecture Decision Records (`docs/adr/`):**
  * [0001 — Language and Runtime Selection](docs/adr/0001-language-and-runtime.md)
  * [0002 — Phase 1 Normalization and Open Addressing](docs/adr/0002-phase1-normalization-and-open-addressing.md)
  * [0003 — Production Alias Space and Enumeration Resistance](docs/adr/0003-alias-space-and-enumeration-resistance.md)
  * [0004 — HTTP Redirect Semantics and Distinct Error Outcomes](docs/adr/0004-http-redirect-and-status-semantics.md)
  * [0005 — Write Idempotency and Optimistic Concurrency](docs/adr/0005-write-idempotency-and-optimistic-concurrency.md)
  * [0006 — 256 Fixed Logical Shards and Online `4 -> 6` Expansion](docs/adr/0006-logical-sharding-and-online-migration.md)

---

## Phase 1 Baseline Architecture

Phase 1 is intentionally constrained to a **single OS process** holding at most **`100,000` active mappings** in memory—with no Redis, no database, no durability, no authentication, no custom aliases, no expiration/deletion, and no analytics.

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
  |     |                                                 | (invalid -> error)       |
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
  |            (map code -> slot_idx; return norm_url or NotFound)                   |
  |                                                                                  |
  +----------------------------------------------------------------------------------+
```

---

## Repository Structure

```text
url-shortener/
├── README.md
├── LICENSE
├── .gitignore
├── pyproject.toml
├── problem-brief/
│   └── url-shortening-service.md              # Original problem specification
├── docs/
│   ├── SOW.md                                 # Phased Statement of Work
│   ├── capacity-and-requirements.md           # Capacity math, assumptions, and SLOs
│   ├── architecture/
│   │   └── phase-1-vs-phase-2.md              # ASCII diagrams & phase evolution
│   └── adr/                                   # Architecture Decision Records (0001–0006)
├── src/
│   └── url_shortener/
│       └── __init__.py
└── tests/
    └── test_smoke.py
```

---

## Quickstart (Phase 0 Scaffold)

Requires **Python 3.12+**.

Run the zero-dependency smoke check directly with the standard library:

```powershell
$env:PYTHONPATH = "src"
python -m unittest discover -s tests -v
```

Or install in editable mode with dev tooling (`pytest`, `hypothesis`, `mypy`, `ruff`):

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
pytest
```
