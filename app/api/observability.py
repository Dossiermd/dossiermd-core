"""Operator observability — live metrics, database health, and history (admin realm).

Surfaces the in-process metrics of the API (this process) live, the worker's latest
persisted snapshot (a different process), live Postgres health, time-series history, and
product-growth analytics. Read-only and admin-gated; operational data only (no PHI).
"""

from __future__ import annotations

import datetime
from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import engine, get_session
from app.deps import CurrentAdmin, get_redis, require_admin
from app.observability.metrics import METRICS
from app.observability.recent_errors import RecentError, recent_errors, server_version
from app.schemas.inbound_mail import InboundHealthOut
from app.services.cost_admission import admit_operator_privileged
from app.services.inbound_mail.health import inbound_health
from app.services.observability import (
    db_health,
    growth,
    history,
    latest_snapshot,
    pool_stats,
    redis_health,
)

router = APIRouter(prefix="/admin/observability", tags=["admin"])


class PoolStat(BaseModel):
    size: int = 0
    in_use: int = 0
    checkedin: int = 0
    overflow: int = 0
    capacity: int = 0


class HttpMetrics(BaseModel):
    requests_total: float = 0
    err_5xx: float = 0
    by_class: dict[str, float] = {}
    by_method: dict[str, float] = {}
    p50_ms: float = 0
    p95_ms: float = 0
    p99_ms: float = 0
    avg_ms: float = 0
    max_ms: float = 0
    top_routes: list[dict[str, Any]] = []


class AssistantMetrics(BaseModel):
    chat_total: float = 0
    fallback_total: float = 0
    fallback_rate: float = 0
    p95_ms: float = 0
    avg_ms: float = 0


class JobMetrics(BaseModel):
    total: float = 0
    failed: float = 0
    by_name: dict[str, float] = {}
    durations_ms: dict[str, float] = {}  # p95 per job name
    failed_by_name: dict[str, float] = {}  # per-job failure counts
    # Jobs ended because the family's keys were not available, per job kind. The API also runs
    # queued jobs, so this adds its own count to the worker's.
    locked_by_kind: dict[str, float] = {}


class RedisHealth(BaseModel):
    used_memory_bytes: float = 0
    used_memory_peak_bytes: float = 0
    connected_clients: float = 0
    queue_depth: float = 0  # pending ARQ background jobs — the "worker keeping up?" signal
    reachable: bool = False


class LiveObservability(BaseModel):
    role: str
    version: str
    uptime_s: float
    http: HttpMetrics
    assistant: AssistantMetrics
    jobs: JobMetrics
    redis: RedisHealth
    api_pool: PoolStat
    worker_pool: PoolStat | None = None
    worker_age_s: float | None = None  # staleness of the worker snapshot
    db: dict[str, Any]
    recent_errors: list[RecentError] | None  # null: they could not be read


def _http_metrics(counters: dict[str, float], hists: dict[str, dict]) -> HttpMetrics:
    req = hists.get("http_request_ms", {})
    routes: list[dict[str, Any]] = []
    for key, h in hists.items():
        if key.startswith("route_ms|"):
            route = key.split("|", 1)[1]
            routes.append(
                {
                    "route": route,
                    "count": counters.get(f"route_total|{route}", 0),
                    "p95_ms": round(h.get("p95", 0), 1),
                    "avg_ms": round(h.get("avg", 0), 1),
                    "max_ms": round(h.get("max", 0), 1),
                }
            )
    routes.sort(key=lambda r: r["p95_ms"], reverse=True)
    return HttpMetrics(
        requests_total=counters.get("http_requests_total", 0),
        err_5xx=counters.get("http_5xx_total", 0),
        by_class={
            k.split("|", 1)[1]: v for k, v in counters.items() if k.startswith("http_requests|")
        },
        by_method={
            k.split("|", 1)[1]: v for k, v in counters.items() if k.startswith("http_method|")
        },
        p50_ms=round(req.get("p50", 0), 1),
        p95_ms=round(req.get("p95", 0), 1),
        p99_ms=round(req.get("p99", 0), 1),
        avg_ms=round(req.get("avg", 0), 1),
        max_ms=round(req.get("max", 0), 1),
        top_routes=routes[:15],
    )


@router.get("", response_model=LiveObservability)
async def live(
    _: CurrentAdmin = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
    redis_conn=Depends(get_redis),
) -> LiveObservability:
    snap = METRICS.snapshot()
    counters: dict[str, float] = snap["counters"]
    hists: dict[str, dict] = snap["histograms"]

    chat_total = counters.get("assistant_chat_total", 0)
    fb = counters.get("assistant_fallback_total", 0)
    lat = hists.get("assistant_latency_ms", {})
    assistant = AssistantMetrics(
        chat_total=chat_total,
        fallback_total=fb,
        fallback_rate=(fb / chat_total) if chat_total else 0.0,
        p95_ms=round(lat.get("p95", 0), 1),
        avg_ms=round(lat.get("avg", 0), 1),
    )

    worker = await latest_snapshot(session, "worker")
    worker_pool = None
    jobs = JobMetrics()
    locked = {k.split("|", 1)[1]: v for k, v in counters.items() if k.startswith("job_locked|")}
    worker_age_s = None
    if worker is not None:
        wp = worker.get("pool", {})
        worker_pool = PoolStat(**{k: wp.get(k, 0) for k in PoolStat.model_fields})
        wc = worker.get("metrics", {}).get("counters", {})
        wh = worker.get("metrics", {}).get("histograms", {})
        jobs = JobMetrics(
            total=wc.get("jobs_total", 0),
            failed=wc.get("jobs_failed", 0),
            by_name={k.split("|", 1)[1]: v for k, v in wc.items() if k.startswith("job|")},
            durations_ms={
                k.split("|", 1)[1]: round(v.get("p95", 0), 1)
                for k, v in wh.items()
                if k.startswith("job_ms|")
            },
            failed_by_name={
                k.split("|", 1)[1]: v for k, v in wc.items() if k.startswith("job_failed|")
            },
        )
        for k, v in wc.items():
            if k.startswith("job_locked|"):
                locked[k.split("|", 1)[1]] = locked.get(k.split("|", 1)[1], 0) + v
        try:
            captured = datetime.datetime.fromisoformat(worker["captured_at"])
            worker_age_s = round(
                (datetime.datetime.now(tz=datetime.UTC) - captured).total_seconds(), 1
            )
        except Exception:  # noqa: BLE001
            worker_age_s = None

    jobs.locked_by_kind = locked
    rh = await redis_health(redis_conn)
    ap = pool_stats(engine)
    return LiveObservability(
        role=snap.get("role", "api"),
        version=server_version(),
        uptime_s=snap.get("uptime_s", 0),
        http=_http_metrics(counters, hists),
        assistant=assistant,
        jobs=jobs,
        redis=RedisHealth(
            reachable=bool(rh),
            **{k: rh.get(k, 0) for k in RedisHealth.model_fields if k != "reachable"},
        ),
        api_pool=PoolStat(**{k: ap.get(k, 0) for k in PoolStat.model_fields}),
        worker_pool=worker_pool,
        worker_age_s=worker_age_s,
        db=await db_health(session),
        recent_errors=await recent_errors(redis_conn),
    )


class HistoryPoint(BaseModel):
    captured_at: str
    role: str
    requests_total: float = 0
    errors_total: float = 0
    req_p95_ms: float = 0
    req_avg_ms: float = 0
    ai_fallback_total: float = 0
    ai_chat_total: float = 0
    pool_in_use: float = 0
    pool_capacity: float = 0
    connections: float = 0
    db_size_bytes: float = 0
    queue_depth: float = 0


@router.get("/history", response_model=list[HistoryPoint])
async def history_(
    hours: int = Query(default=24, ge=1, le=24 * 30),
    _: CurrentAdmin = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> list[HistoryPoint]:
    points = await history(session, hours=hours)
    return [HistoryPoint(**p) for p in points]


class GrowthOut(BaseModel):
    days: int
    series: dict[str, list[dict[str, Any]]]


@router.get("/growth", response_model=GrowthOut)
async def growth_(
    days: int = Query(default=30, ge=1, le=365),
    _: CurrentAdmin = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> GrowthOut:
    return GrowthOut(days=days, series=await growth(session, days=days))


@router.get("/email-in", response_model=InboundHealthOut)
async def email_in(
    current: CurrentAdmin = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> InboundHealthOut:
    """Whether forwarded mail arrives, what is dropped and why, and the scanner's limits check.
    Counts, times and fixed codes across the whole installation: never a family, an address
    or anything from an email."""
    await admit_operator_privileged(redis, current.admin.id)
    return await inbound_health(session, redis)
