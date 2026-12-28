"""Liveness/readiness probes."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from app.config import get_settings
from app.db import engine
from app.deps import get_redis
from app.models.document import Document, ScanStatus
from app.models.family import FamilyMember
from app.observability.build import build_revision
from app.security.kms import get_readiness_kms

logger = logging.getLogger(__name__)

router = APIRouter(tags=["health"])

# Readiness asks a remote KMS one cheap authenticated question, and Redis one PING, at most
# once per TTL each, so frequent platform health checks neither hammer them nor add latency.
_PROBE_TTL_S = 10.0
_KMS_PROBE_TIMEOUT_S = 3.0
_KMS_PROBE_AAD = b"readyz"
_KMS_PROBE_VALUE = bytes(32)
_kms_probe: dict[str, tuple[float, bool]] = {}
_kms_probe_task: dict[str, asyncio.Task[bool]] = {}
_REDIS_PROBE_TIMEOUT_S = 1.0
_redis_probe: dict[str, tuple[float, bool]] = {}
_redis_probe_task: dict[str, asyncio.Task[bool]] = {}


def _now() -> float:
    """The cache clock — a seam, so tests never have to patch the event loop's own clock."""
    return time.monotonic()


async def _shared_probe(
    cache: dict[str, tuple[float, bool]],
    running: dict[str, asyncio.Task[bool]],
    probe: Callable[[], Coroutine[Any, Any, bool]],
) -> bool:
    """The cached answer, or the one probe every concurrent caller waits for."""
    cached = cache.get("last")
    if cached is not None and _now() - cached[0] < _PROBE_TTL_S:
        return cached[1]
    loop = asyncio.get_running_loop()
    task = running.get("task")
    if task is None or task.done() or task.get_loop() is not loop:
        task = running["task"] = loop.create_task(probe())
    return await asyncio.shield(task)


async def _probe_kms() -> bool:
    ok = False
    try:
        async with asyncio.timeout(_KMS_PROBE_TIMEOUT_S):
            # The probe credential's one permitted call — 32 zero bytes, ``readyz`` —
            # from its own reserved pool, so a family flood cannot starve readiness. Never
            # the ordinary service token, and never an unwrap.
            await get_readiness_kms().wrap_async(_KMS_PROBE_VALUE, aad=_KMS_PROBE_AAD)
        ok = True
    except Exception as exc:  # noqa: BLE001 - any failure means "not ready"
        logger.warning("readiness: KMS probe failed (%s)", type(exc).__name__)
    # Stamped AFTER the probe, so a slow failure still earns its full TTL.
    _kms_probe["last"] = (_now(), ok)
    return ok


async def kms_ready() -> bool:
    """Can this process reach its key service and be authorised by it?

    ``local`` holds the key in-process and has nothing to ask. The ``service``
    backend is probed with ONE real wrap of a throwaway value: it proves the network path,
    the credential and a loaded key, which a bare ``/health`` on the key service cannot. The
    value is 32 zero bytes and discarded, so nothing sensitive crosses the wire. The answer is
    cached for ``_PROBE_TTL_S`` (failures too), and failure details stay in the log —
    never in the response.

    Single-flight: ``/readyz`` is reachable unauthenticated through the edge's ``/api`` proxy,
    so a burst must share ONE probe. Callers await a single shared task through ``shield``, so
    a caller that disconnects mid-probe cancels only itself — the probe still finishes and
    stamps the cache for everyone else, instead of handing the next waiter a fresh KMS call.
    """
    if get_settings().kms_backend == "local":
        return True
    return await _shared_probe(_kms_probe, _kms_probe_task, _probe_kms)


async def _probe_redis(redis: Any) -> bool:
    ok = False
    try:
        async with asyncio.timeout(_REDIS_PROBE_TIMEOUT_S):
            await redis.ping()
        ok = True
    except Exception as exc:  # noqa: BLE001 - any failure means "degraded"
        logger.warning("readiness: Redis probe failed (%s)", type(exc).__name__)
    _redis_probe["last"] = (_now(), ok)
    return ok


async def redis_status(redis: Any) -> str:
    """``ok`` when Redis answers a PING, else ``degraded``. Cached and single-flight like the
    KMS probe, so a burst of probes cannot use up the pool that the rate limits share."""
    if redis is None:
        return "degraded"
    ok = await _shared_probe(_redis_probe, _redis_probe_task, lambda: _probe_redis(redis))
    return "ok" if ok else "degraded"


@router.get("/health")
@router.get("/healthz")
async def healthz() -> dict[str, str]:
    """Liveness — the process is up and serving. Cheap (no DB)."""
    return {"status": "ok"}


@router.get("/health/ready")
@router.get("/readyz")
async def readyz(redis: Any = Depends(get_redis)) -> dict[str, str]:
    """Readiness — the app can serve real traffic (DB reachable, and the key service when
    one is configured). Container healthchecks / load balancers should gate on this; it
    stays unready while the process is still booting or running startup migrations.

    A KMS outage answers 503 here but leaves ``/healthz`` green: the platform should stop
    routing to an instance that cannot open the crypto boundary, never restart it.

    A Redis outage stays 200 with ``"redis": "degraded"``: the app is built to run through one
    (no live updates, background work inline, most rate limits open), so it only shows here.

    ``build`` is the commit the image was built from, or ``unknown``: an operator compares it
    with the code they pulled."""
    from app.security.locks import RESTORE_REPLAY_LOCK_KEY
    from app.services.erasure import restore

    async with contextlib.AsyncExitStack() as stack:
        # The checkout is bounded like every fence check: a saturated pool
        # answers "not ready" quickly instead of the pool's own 30 s, never an unmapped error.
        try:
            async with asyncio.timeout(restore.RESTORE_GATE_ADMISSION_SECONDS):
                conn = await stack.enter_async_context(engine.connect())
        except (TimeoutError, PoolTimeoutError):
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "database busy") from None
        await conn.execute(text("SELECT 1"))
        # Restore/replay fence: current state on this probe's own connection,
        # before any KMS question. A running coordinator's exclusive lock, an unfinished
        # generation or an unreadable marker table all mean "not ready".
        try:
            if conn.dialect.name == "postgresql" and not await conn.scalar(
                text("SELECT pg_try_advisory_xact_lock_shared(:namespace, :resource)"),
                {"namespace": RESTORE_REPLAY_LOCK_KEY[0], "resource": RESTORE_REPLAY_LOCK_KEY[1]},
            ):
                replay_pending = True
            else:
                replay_pending = bool(
                    await conn.scalar(select(restore.replay_incomplete_predicate()))
                )
        except SQLAlchemyError:
            replay_pending = True
        if replay_pending:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "restore replay incomplete")
        if get_settings().deployment_kind == "hosted":
            for model, scan_status in (
                (Document, Document.scan_status),
                (FamilyMember, FamilyMember.photo_scan_status),
            ):
                if await conn.scalar(
                    select(select(model.id).where(scan_status == ScanStatus.not_scanned).exists())
                ):
                    raise HTTPException(
                        status.HTTP_503_SERVICE_UNAVAILABLE, "file safety preparation pending"
                    )
    if not await kms_ready():
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "kms unavailable")
    return {"status": "ready", "redis": await redis_status(redis), "build": build_revision()}
