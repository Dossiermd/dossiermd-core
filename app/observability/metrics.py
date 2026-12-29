"""Process-local metrics registry — counters + latency histograms.

Deliberately tiny (no Prometheus client): each process keeps its own counters/histograms
in memory; periodic snapshots are persisted to the DB so the admin console can see both
the API and the worker over time. Thread-safe (a plain lock) and bounded in memory
(histograms keep only a recent reservoir), so it's safe to call from anywhere on the hot
path. Best-effort: a metrics failure must never break a request, so callers wrap nothing.
"""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field
from threading import Lock


@dataclass
class _Hist:
    """A latency/value distribution: running count/sum/max plus a bounded recent reservoir
    for approximate percentiles (exact percentiles would need unbounded memory)."""

    count: int = 0
    total: float = 0.0
    max: float = 0.0
    samples: deque[float] = field(default_factory=lambda: deque(maxlen=512))

    def observe(self, value: float) -> None:
        self.count += 1
        self.total += value
        if value > self.max:
            self.max = value
        self.samples.append(value)

    def stats(self) -> dict[str, float]:
        ordered = sorted(self.samples)

        def pct(p: float) -> float:
            if not ordered:
                return 0.0
            idx = min(len(ordered) - 1, int(round(p / 100 * (len(ordered) - 1))))
            return ordered[idx]

        return {
            "count": float(self.count),
            "sum": self.total,
            "avg": (self.total / self.count) if self.count else 0.0,
            "p50": pct(50),
            "p95": pct(95),
            "p99": pct(99),
            "max": self.max,
        }


class Metrics:
    """A registry of named counters and histograms for one process."""

    def __init__(self) -> None:
        self._lock = Lock()
        self.counters: dict[str, float] = {}
        self.hists: dict[str, _Hist] = {}
        self.started_at = time.time()

    def incr(self, name: str, n: float = 1.0) -> None:
        with self._lock:
            self.counters[name] = self.counters.get(name, 0.0) + n

    def observe(self, name: str, value: float) -> None:
        with self._lock:
            h = self.hists.get(name)
            if h is None:
                h = _Hist()
                self.hists[name] = h
            h.observe(value)

    def snapshot(self) -> dict:
        """A JSON-serialisable point-in-time view of every counter + histogram."""
        with self._lock:
            return {
                "uptime_s": round(time.time() - self.started_at, 1),
                "counters": dict(self.counters),
                "histograms": {k: h.stats() for k, h in self.hists.items()},
            }


# One registry per process (the API and the worker each get their own).
METRICS = Metrics()
