"""Opt-in ``GET /metrics`` for Prometheus, on a port of its own (off unless ``DM_METRICS_TOKEN``).

The worker serves it, never the API: a reverse proxy that forwards to the API, the bundled Caddy
included, has no route to it. The figures are the snapshots that each API process and the worker
already save every minute (``services/observability.py capture_snapshot``), one series per
process, so a scrape sees all of them whichever process it reaches.

Only the names below leave the server. Per-route counts stay in the operator console: on an
installation with one family they would tell the monitoring system which trackers a person uses.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import hmac
import logging
import re
import socket
from collections.abc import Iterator

import uvicorn
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse, Response
from starlette.routing import Route

from app.config import get_settings
from app.models.metric_snapshot import MetricSnapshot

logger = logging.getLogger("dossiermd.metrics")

PORT = 9464
#: A process that has not saved a snapshot for this long has stopped.
STALE = datetime.timedelta(minutes=3)
_STATUS_CLASSES = ("1xx", "2xx", "3xx", "4xx", "5xx")
#: Job names are function names and lock kinds are literals in the code; nothing else gets through.
_CODE_NAME = re.compile(r"[a-z][a-z0-9_]{0,63}\Z")

# name: (type, help)
_FAMILIES: dict[str, tuple[str, str]] = {
    "dossiermd_snapshot_timestamp_seconds": ("gauge", "When the process saved these figures."),
    "dossiermd_process_uptime_seconds": ("gauge", "Time since the process started."),
    "dossiermd_http_requests_total": ("counter", "Requests answered, by status class."),
    "dossiermd_http_request_duration_seconds": ("summary", "Time to answer a request."),
    "dossiermd_jobs_total": ("counter", "Background jobs started, by job."),
    "dossiermd_jobs_failed_total": ("counter", "Background jobs that failed, by job."),
    "dossiermd_job_duration_seconds": ("summary", "Time a background job took, by job."),
    "dossiermd_jobs_locked_total": (
        "counter",
        "Jobs that did nothing because the family's keys were unavailable, by kind.",
    ),
    "dossiermd_db_pool_in_use": ("gauge", "Database connections this process is using."),
    "dossiermd_db_pool_capacity": ("gauge", "Database connections this process may open."),
    "dossiermd_queue_depth": ("gauge", "Background jobs waiting in Redis."),
    "dossiermd_db_connections": ("gauge", "Open connections to the database."),
    "dossiermd_db_size_bytes": ("gauge", "Size of the database."),
}

Sample = tuple[str, dict[str, str], float]


def _process_samples(snap: MetricSnapshot) -> Iterator[Sample]:
    payload = snap.payload or {}
    own = {"process": str(payload.get("process", "")), "role": snap.role}
    metrics = payload.get("metrics", {})
    counters: dict[str, float] = metrics.get("counters", {})
    hists: dict[str, dict[str, float]] = metrics.get("histograms", {})

    def summary(name: str, key: str, labels: dict[str, str]) -> Iterator[Sample]:
        hist = hists.get(key, {})
        if "sum" in hist:  # absent from a snapshot of the build before this endpoint
            yield f"{name}_sum", labels, hist["sum"] / 1000
            yield f"{name}_count", labels, hist["count"]

    yield "dossiermd_snapshot_timestamp_seconds", own, _aware(snap.captured_at).timestamp()
    yield "dossiermd_process_uptime_seconds", own, metrics.get("uptime_s", 0)
    # Zeros are served too: a series that appears at 1 has no increase, so its alert stays quiet.
    if snap.role == "api":
        for cls in _STATUS_CLASSES:
            count = counters.get(f"http_requests|{cls}", 0)
            yield "dossiermd_http_requests_total", {**own, "status": cls}, count
    yield from summary("dossiermd_http_request_duration_seconds", "http_request_ms", own)
    for key, count in counters.items():
        prefix, _, name = key.partition("|")
        family, label = {
            "job": ("dossiermd_jobs_total", "job"),
            "job_failed": ("dossiermd_jobs_failed_total", "job"),
            "job_locked": ("dossiermd_jobs_locked_total", "kind"),
        }.get(prefix, ("", ""))
        if family and _CODE_NAME.match(name):
            yield family, {**own, label: name}, count
            if prefix == "job" and f"job_failed|{name}" not in counters:
                yield "dossiermd_jobs_failed_total", {**own, "job": name}, 0
    for key in hists:
        prefix, _, name = key.partition("|")
        if prefix == "job_ms" and _CODE_NAME.match(name):
            yield from summary("dossiermd_job_duration_seconds", key, {**own, "job": name})
    pool = payload.get("pool", {})
    for field in ("in_use", "capacity"):
        if field in pool:
            yield f"dossiermd_db_pool_{field}", own, pool[field]


def _shared_samples(newest: MetricSnapshot) -> Iterator[Sample]:
    """Figures of the installation, not of one process: every snapshot carries the same."""
    payload = newest.payload or {}
    redis, db = payload.get("redis", {}), payload.get("db", {})
    for name, source, key in (
        ("dossiermd_queue_depth", redis, "queue_depth"),
        ("dossiermd_db_connections", db, "connections"),
        ("dossiermd_db_size_bytes", db, "db_size_bytes"),
    ):
        if key in source:
            yield name, {}, source[key]


def _aware(at: datetime.datetime) -> datetime.datetime:
    return at if at.tzinfo else at.replace(tzinfo=datetime.UTC)  # SQLite drops the zone


def _label(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def render(snapshots: list[MetricSnapshot]) -> str:
    """Prometheus text format 0.0.4 of the newest snapshot of each process, newest first."""
    latest: dict[tuple[str, str], MetricSnapshot] = {}
    for snap in snapshots:
        latest.setdefault((snap.role, str((snap.payload or {}).get("process", ""))), snap)
    samples: list[Sample] = [s for snap in latest.values() for s in _process_samples(snap)]
    if snapshots:
        samples += _shared_samples(snapshots[0])
    lines: list[str] = []
    for family, (kind, text) in _FAMILIES.items():
        names = {family, f"{family}_sum", f"{family}_count"} if kind == "summary" else {family}
        rows = [s for s in samples if s[0] in names]
        if not rows:
            continue
        lines += [f"# HELP {family} {text}", f"# TYPE {family} {kind}"]
        for name, labels, value in rows:
            inner = ",".join(f'{key}="{_label(val)}"' for key, val in labels.items())
            lines.append(f"{name}{{{inner}}} {value}" if inner else f"{name} {value}")
    return "\n".join(lines) + "\n"


async def _recent_snapshots(session: AsyncSession) -> list[MetricSnapshot]:
    since = datetime.datetime.now(datetime.UTC) - STALE
    return list(
        await session.scalars(
            select(MetricSnapshot)
            .where(MetricSnapshot.captured_at >= since)
            .order_by(MetricSnapshot.captured_at.desc())
        )
    )


async def _metrics(request: Request) -> Response:
    from app.db import SessionLocal  # late-bind (the test harness rebinds this)

    token = get_settings().metrics_token.get_secret_value()
    scheme, _, given = request.headers.get("authorization", "").partition(" ")
    if (
        not token
        or scheme.lower() != "bearer"
        or not hmac.compare_digest(given.encode(), token.encode())
    ):
        return Response(
            status_code=401,
            headers={"WWW-Authenticate": "Bearer", "Cache-Control": "no-store"},
        )
    async with SessionLocal() as session:
        body = render(await _recent_snapshots(session))
    return PlainTextResponse(
        body,
        media_type="text/plain; version=0.0.4",
        headers={"Cache-Control": "no-store"},
    )


exporter = Starlette(routes=[Route("/metrics", _metrics, methods=["GET"])])


class _Server(uvicorn.Server):
    """uvicorn beside the worker: the worker keeps its own signal handlers."""

    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield


class Exporter:
    """The running listener."""

    def __init__(self, sock: socket.socket) -> None:
        self.address = sock.getsockname()
        self._server = _Server(
            uvicorn.Config(
                exporter,
                log_config=None,
                access_log=False,
                server_header=False,
                proxy_headers=False,
                lifespan="off",
                timeout_graceful_shutdown=1,
            )
        )
        self._task = asyncio.create_task(self._server.serve(sockets=[sock]))

    async def stop(self) -> None:
        self._server.should_exit = True
        await asyncio.wait({self._task}, timeout=3)


def start(port: int = PORT) -> Exporter | None:
    """Start serving when ``DM_METRICS_TOKEN`` is set. A port already in use costs the figures,
    never the worker's jobs."""
    if not get_settings().metrics_token.get_secret_value():
        return None
    try:
        # Other containers must reach it; no Compose file publishes the port.
        sock = socket.create_server(("0.0.0.0", port))  # noqa: S104 # nosec B104
    except OSError as exc:
        logger.error("metrics endpoint not started error=%s", type(exc).__name__)
        return None
    logger.info("metrics endpoint listening port=%d", sock.getsockname()[1])
    return Exporter(sock)
