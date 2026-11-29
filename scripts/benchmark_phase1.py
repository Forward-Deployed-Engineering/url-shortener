"""Reproducible 100,000-slot Phase 1 stress & benchmark script.

Run from the repository root:
    $env:PYTHONPATH = "src"
    python scripts/benchmark_phase1.py
"""

import time

from url_shortener.phase1 import (
    DEFAULT_CAPACITY,
    CapacityExhaustedError,
    InMemoryUrlShortener,
)


def main() -> None:
    store = InMemoryUrlShortener(capacity=DEFAULT_CAPACITY)
    urls = [f"https://example.com/resource/{i}" for i in range(DEFAULT_CAPACITY)]

    t0 = time.perf_counter()
    codes = [store.create(url) for url in urls]
    t_insert = time.perf_counter() - t0

    # Verify overflow fails cleanly without overwriting
    t0 = time.perf_counter()
    overflow_rejected = False
    try:
        store.create("https://example.com/resource/overflow")
    except CapacityExhaustedError:
        overflow_rejected = True
    t_overflow = time.perf_counter() - t0
    assert overflow_rejected, "Expected CapacityExhaustedError on 100,001st insert"

    # Verify idempotent repeat hit on a full table
    hit = store.create_with_metadata(urls[0])
    assert not hit.created and hit.code == codes[0], "Expected idempotent hit on full table"

    # Verify all 100,000 O(1) resolutions
    t0 = time.perf_counter()
    for url, code in zip(urls, codes, strict=True):
        assert store.resolve(code) == url
    t_resolve = time.perf_counter() - t0

    diag = store.diagnostics()
    print("=== Phase 1 100,000-Slot Benchmark ===")
    print(f"Capacity / Size     : {diag.size:,} / {diag.capacity:,}")
    print(f"Total collisions    : {diag.collision_count:,}")
    print(f"Max probe length    : {diag.max_probe_length:,}")
    print(f"Insert 100k URLs    : {t_insert:.3f}s ({DEFAULT_CAPACITY / t_insert:,.0f} creates/s)")
    print(f"Overflow check (100%): {t_overflow * 1000:.2f} ms (rejected cleanly, 0 overwrites)")
    print(f"Resolve 100k codes  : {t_resolve:.3f}s ({DEFAULT_CAPACITY / t_resolve:,.0f} resolves/s)")


if __name__ == "__main__":
    main()
