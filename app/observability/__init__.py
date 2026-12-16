"""Lightweight, dependency-free observability for the API + worker.

A process-local metrics registry (`metrics.METRICS`) collects counters and latency
histograms; request middleware feeds it HTTP traffic; the assistant/worker feed it
fallbacks and job outcomes. Periodic snapshots are persisted to the `metric_snapshots`
table (`app.services.observability`) so the operator console can chart history across the
separate API and worker processes. No PHI ever flows here — only operational counters.
"""

from app.observability.metrics import METRICS

__all__ = ["METRICS"]
