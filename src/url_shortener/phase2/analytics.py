"""Non-blocking click-event queue and minute-bucketed async aggregator (Phase 2)."""

from collections import deque
from datetime import datetime
import threading

from url_shortener.phase2.models import ClickEvent


def _minute_bucket(ts: datetime) -> datetime:
    return ts.replace(second=0, microsecond=0)


class InMemoryClickQueue:
    """Bounded non-blocking ClickEventPublisher simulating an async event stream.

    When full or when simulate_outage is enabled, publish_non_blocking drops the
    event (or raises if configured to test exception isolation) rather than
    blocking the redirect path.
    """

    def __init__(self, max_queue_size: int = 10_000) -> None:
        if (
            isinstance(max_queue_size, bool)
            or not isinstance(max_queue_size, int)
            or max_queue_size < 1
        ):
            raise ValueError(f"max_queue_size must be a positive integer, got {max_queue_size!r}")
        self._max_queue_size = max_queue_size
        self._lock = threading.Lock()
        self._queue: deque[ClickEvent] = deque()
        self._enqueued_count = 0
        self._dropped_count = 0
        self.simulate_outage = False

    def publish_non_blocking(self, event: ClickEvent) -> bool:
        if self.simulate_outage:
            with self._lock:
                self._dropped_count += 1
            raise RuntimeError("Simulated click-stream broker outage")

        with self._lock:
            if len(self._queue) >= self._max_queue_size:
                self._dropped_count += 1
                return False
            self._queue.append(event)
            self._enqueued_count += 1
            return True

    def drain(self, max_items: int | None = None) -> list[ClickEvent]:
        with self._lock:
            if max_items is None:
                items = list(self._queue)
                self._queue.clear()
                return items

            items = []
            for _ in range(min(max_items, len(self._queue))):
                items.append(self._queue.popleft())
            return items

    @property
    def pending_count(self) -> int:
        with self._lock:
            return len(self._queue)

    @property
    def enqueued_count(self) -> int:
        with self._lock:
            return self._enqueued_count

    @property
    def dropped_count(self) -> int:
        with self._lock:
            return self._dropped_count


class ClickAggregatorWorker:
    """Async consumer rolling ClickEvents into minute-bucketed per-alias totals."""

    def __init__(self, queue: InMemoryClickQueue) -> None:
        self._queue = queue
        self._lock = threading.Lock()
        self._minute_buckets: dict[tuple[str, datetime], int] = {}
        self._totals: dict[str, int] = {}
        self._processed_count = 0
        self._last_event_at: datetime | None = None

    def process_batch(self, max_items: int | None = None) -> int:
        """Drain up to max_items events from the queue and aggregate counts."""
        events = self._queue.drain(max_items=max_items)
        if not events:
            return 0

        with self._lock:
            for event in events:
                bucket = _minute_bucket(event.occurred_at)
                key = (event.alias, bucket)
                self._minute_buckets[key] = self._minute_buckets.get(key, 0) + 1
                self._totals[event.alias] = self._totals.get(event.alias, 0) + 1
                self._processed_count += 1
                if self._last_event_at is None or event.occurred_at > self._last_event_at:
                    self._last_event_at = event.occurred_at

        return len(events)

    def total_clicks(self, alias: str) -> int:
        with self._lock:
            return self._totals.get(alias, 0)

    def minute_bucket_clicks(self, alias: str, bucket_time: datetime) -> int:
        with self._lock:
            return self._minute_buckets.get((alias, _minute_bucket(bucket_time)), 0)

    @property
    def processed_count(self) -> int:
        with self._lock:
            return self._processed_count

    @property
    def last_event_at(self) -> datetime | None:
        with self._lock:
            return self._last_event_at
