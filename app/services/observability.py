"""Observability data sources for the admin console.

Three layers:
  - in-process metrics (`app.observability.METRICS`) — request/latency/fallback/job counters;
  - live database health (pg_stat_* introspection) — connections, locks, cache, wraparound,
    biggest tables — queried on demand for the dashboard;
  - persisted snapshots (`metric_snapshots`) — each process writes its metrics + pool usage
    periodically, so the console can chart history across the separate API and worker.

All operational only — never any PHI. Postgres-specific SQL is wrapped defensively so a
non-PG backend (e.g. the SQLite test engine) degrades to empty rather than erroring.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import os
import socket
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.models.metric_snapshot import MetricSnapshot
from app.observability.metrics import METRICS


def pool_stats(engine: AsyncEngine) -> dict[str, Any]:
    """SQLAlchemy connection-pool gauges for this process (api or worker)."""
    pool = engine.pool
    out: dict[str, Any] = {}
    for name in ("size", "checkedin", "checkedout", "overflow"):
        fn = getattr(pool, name, None)
        if callable(fn):
            try:
                out[name] = int(fn())
            except Exception:  # noqa: BLE001, S110 — best-effort gauges
                pass
    size = out.get("size", 0)
    overflow_max = getattr(engine.pool, "_max_overflow", 0)
    out["capacity"] = size + (overflow_max if isinstance(overflow_max, int) else 0)
    out["in_use"] = out.get("checkedout", 0)
    return out


async def _scalar(session: AsyncSession, sql: str) -> Any:
    return (await session.execute(text(sql))).scalar()


async def db_gauges(session: AsyncSession) -> dict[str, Any]:
    """Light, cheap DB gauges captured into every snapshot (so history can chart them)."""
    g: dict[str, Any] = {}
    try:
        g["connections"] = int(
            await _scalar(
                session,
                "select count(*) from pg_stat_activity where datname = current_database()",
            )
            or 0
        )
        g["idle_in_transaction"] = int(
            await _scalar(
                session,
                "select count(*) from pg_stat_activity where datname = current_database() "
                "and state = 'idle in transaction'",
            )
            or 0
        )
        g["waiting_locks"] = int(
            await _scalar(
                session,
                "select count(*) from pg_stat_activity where wait_event_type = 'Lock'",
            )
            or 0
        )
        g["longest_xact_s"] = float(
            await _scalar(
                session,
                "select coalesce(extract(epoch from max(now() - xact_start)), 0) "
                "from pg_stat_activity "
                "where datname = current_database() and xact_start is not null",
            )
            or 0.0
        )
        g["db_size_bytes"] = int(
            await _scalar(session, "select pg_database_size(current_database())") or 0
        )
    except Exception:  # noqa: BLE001 — non-Postgres / restricted: just omit
        return {}
    return g


async def db_health(session: AsyncSession) -> dict[str, Any]:
    """Full live database health for the dashboard (a superset of db_gauges)."""
    health: dict[str, Any] = dict(await db_gauges(session))
    try:
        by_state = (
            await session.execute(
                text(
                    "select coalesce(state, 'unknown') as state, count(*) c "
                    "from pg_stat_activity where datname = current_database() group by state"
                )
            )
        ).all()
        health["connections_by_state"] = {row.state: int(row.c) for row in by_state}
        health["cache_hit_ratio"] = float(
            await _scalar(
                session,
                "select coalesce(sum(blks_hit)::float / "
                "nullif(sum(blks_hit) + sum(blks_read), 0), 1) "
                "from pg_stat_database where datname = current_database()",
            )
            or 1.0
        )
        wrap = (
            await session.execute(
                text(
                    "select age(datfrozenxid) as xid_age, mxid_age(datminmxid) as mxid_age "
                    "from pg_database where datname = current_database()"
                )
            )
        ).first()
        if wrap is not None:
            health["xid_age"] = int(wrap.xid_age or 0)
            health["mxid_age"] = int(wrap.mxid_age or 0)
        tables = (
            await session.execute(
                text(
                    "select c.relname as name, pg_total_relation_size(c.oid) as bytes, "
                    "coalesce(s.n_live_tup, 0) as rows from pg_class c "
                    "join pg_namespace n on n.oid = c.relnamespace "
                    "left join pg_stat_user_tables s on s.relid = c.oid "
                    "where n.nspname = 'public' and c.relkind = 'r' "
                    "order by pg_total_relation_size(c.oid) desc limit 10"
                )
            )
        ).all()
        health["top_tables"] = [
            {"name": r.name, "bytes": int(r.bytes), "rows": int(r.rows)} for r in tables
        ]
    except Exception:  # noqa: BLE001, S110 — degrade to whatever gauges we got
        pass
    return health


# One deadline for every Redis read together, so a silent Redis costs only its own gauges.
_REDIS_HEALTH_DEADLINE_S = 1.0


async def redis_health(redis: Any) -> dict[str, Any]:
    """Redis memory/clients + the **ARQ queue depth** — the pending background-job backlog, i.e.
    the "is the worker keeping up?" signal that nothing else surfaced. Best-effort: ``{}`` when
    Redis is unavailable (a metrics read must never break)."""
    if redis is None:
        return {}
    out: dict[str, Any] = {}
    # Each read is independent + best-effort: a restricted/unreachable Redis just omits that gauge.
    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout(_REDIS_HEALTH_DEADLINE_S):
            with contextlib.suppress(Exception):
                info = await redis.info()
                out["used_memory_bytes"] = int(info.get("used_memory", 0) or 0)
                out["used_memory_peak_bytes"] = int(info.get("used_memory_peak", 0) or 0)
                out["connected_clients"] = int(info.get("connected_clients", 0) or 0)
            with contextlib.suppress(Exception):
                from arq.constants import default_queue_name

                out["queue_depth"] = int(await redis.zcard(default_queue_name))
    return out


async def growth(session: AsyncSession, days: int = 30) -> dict[str, list[dict[str, Any]]]:
    """Per-day new-row counts over the window for product-analytics charts."""
    series: dict[str, list[dict[str, Any]]] = {}
    sources = {
        "users": "users",
        "families": "families",
        "records": "medical_records",
        "measurements": "measurements",
        "documents": "documents",
    }
    for key, table in sources.items():
        try:
            rows = (
                await session.execute(
                    # avoid-sqlalchemy-text: table from the sources allowlist; :days is bound.
                    text(  # nosemgrep
                        f"select date_trunc('day', created_at)::date as d, count(*) c "  # noqa: S608
                        f"from {table} where created_at >= now() - make_interval(days => :days) "
                        f"group by d order by d"
                    ),
                    {"days": days},
                )
            ).all()
            series[key] = [{"date": r.d.isoformat(), "count": int(r.c)} for r in rows]
        except Exception:  # noqa: BLE001
            series[key] = []
    return series


async def capture_snapshot(
    session: AsyncSession, engine: AsyncEngine, role: str, *, redis: Any = None
) -> None:
    """Persist this process's current metrics + pool usage (+ light DB gauges + Redis/queue
    gauges) as a point-in-time row, for the console's history charts. Best-effort — caller
    commits."""
    payload = {
        "role": role,
        # Each API process saves its own row; this tells them apart.
        "process": f"{socket.gethostname()}:{os.getpid()}",
        "metrics": METRICS.snapshot(),
        "pool": pool_stats(engine),
        "db": await db_gauges(session),
        "redis": await redis_health(redis),
    }
    session.add(MetricSnapshot(role=role, payload=payload))


def _point(snap: MetricSnapshot) -> dict[str, Any]:
    """Flatten a stored snapshot into the scalar fields the history charts plot."""
    p = snap.payload or {}
    metrics = p.get("metrics", {})
    counters = metrics.get("counters", {})
    hists = metrics.get("histograms", {})
    pool = p.get("pool", {})
    db = p.get("db", {})
    redis = p.get("redis", {})
    req_hist = hists.get("http_request_ms", {})
    return {
        "captured_at": snap.captured_at.isoformat(),
        "role": snap.role,
        "requests_total": counters.get("http_requests_total", 0),
        "errors_total": counters.get("http_5xx_total", 0),
        "req_p95_ms": req_hist.get("p95", 0),
        "req_avg_ms": req_hist.get("avg", 0),
        "ai_fallback_total": counters.get("assistant_fallback_total", 0),
        "ai_chat_total": counters.get("assistant_chat_total", 0),
        "pool_in_use": pool.get("in_use", 0),
        "pool_capacity": pool.get("capacity", 0),
        "connections": db.get("connections", 0),
        "db_size_bytes": db.get("db_size_bytes", 0),
        "queue_depth": redis.get("queue_depth", 0),
    }


async def history(
    session: AsyncSession, hours: int = 24, limit: int = 2000
) -> list[dict[str, Any]]:
    """Recent snapshots (both roles) as chartable points, oldest→newest."""
    since = datetime.datetime.now(tz=datetime.UTC) - datetime.timedelta(hours=hours)
    rows = (
        await session.execute(
            MetricSnapshot.__table__.select()
            .where(MetricSnapshot.captured_at >= since)
            .order_by(MetricSnapshot.captured_at.asc())
            .limit(limit)
        )
    ).all()
    # The Core row select returns Row objects; rebuild lightweight objects for _point.
    points: list[dict[str, Any]] = []
    for r in rows:
        snap = MetricSnapshot(id=r.id, role=r.role, captured_at=r.captured_at, payload=r.payload)
        points.append(_point(snap))
    return points


async def latest_snapshot(session: AsyncSession, role: str) -> dict[str, Any] | None:
    """The most recent snapshot payload for a role (e.g. the worker, which the API can't
    introspect live since it's a different process)."""
    row = (
        await session.execute(
            MetricSnapshot.__table__.select()
            .where(MetricSnapshot.role == role)
            .order_by(MetricSnapshot.captured_at.desc())
            .limit(1)
        )
    ).first()
    if row is None:
        return None
    return {"captured_at": row.captured_at.isoformat(), **(row.payload or {})}
