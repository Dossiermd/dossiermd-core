"""Vitals / time-series readings — the flagship integration path (CGM, scale,
wearable push). Thin adapters over app.api.measurement's exact same functions,
so encryption, profile-sync mirroring, rollups, and realtime publish are the ONE
definition the session-authenticated app also uses.
"""

from __future__ import annotations

import contextlib
import json
import logging
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse
from redis.exceptions import RedisError
from sqlalchemy import inspect, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import measurement as measurement_api
from app.api.measurement import _out, _source_labels
from app.api.v1.state import get_v1_redis
from app.db import get_session
from app.deps import OFFSET_MAX, ApiCaller, refresh_api_caller, require_scope
from app.models.api_key import PersonalAccessToken
from app.models.document import Document
from app.models.measurement import MetricType
from app.schemas import (
    MeasurementBatch,
    MeasurementBatchOut,
    MeasurementCreate,
    MeasurementCreateReplayOut,
    MeasurementOut,
)
from app.schemas.measurement_reference import (
    PublicMeasurementRefusalResponse,
    PublicMeasurementValidationResponse,
)
from app.services.measurement import latest_per_series
from app.services.members import get_member
from app.services.private_egress import source_predicate

logger = logging.getLogger(__name__)

router = APIRouter(tags=["v1-measurements"])


async def _without_private_documents(
    session: AsyncSession, family_id: uuid.UUID, readings: list[MeasurementOut]
) -> list[MeasurementOut]:
    """A reading read from a private document stays; the link to the document goes."""
    linked = {r.document_id for r in readings if r.document_id is not None}
    if linked:
        shown = set(
            await session.scalars(
                select(Document.id).where(
                    Document.id.in_(linked),
                    source_predicate("documents", family_id=family_id, check_scan=False),
                )
            )
        )
        for r in readings:
            if r.document_id not in shown:
                r.document_id = None
    return readings


async def _prepare_writer(request: Request, caller: ApiCaller, session: AsyncSession) -> ApiCaller:
    from app.services.profile_sync import lock_profile_families

    if (
        session.new
        or session.deleted
        or any(
            not isinstance(row, PersonalAccessToken)
            or any(
                attribute.key != "last_used_at" and attribute.history.has_changes()
                for attribute in inspect(row).attrs
            )
            for row in session.dirty
        )
    ):
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Pending writes must finish before API ingest"
        )
    # Authentication's usage timestamp is Tier-0. Finish it before discovering the
    # complete mirror set, then authorize the original bearer again under those locks.
    await session.commit()
    await lock_profile_families(
        session, source_family_ids={caller.family_id}, acting_user_id=caller.user.id
    )
    refreshed = await refresh_api_caller(
        session, caller, request.headers.get("authorization", ""), scope="measurements:write"
    )
    from app.services.feature_flags import PolicyAction, PolicyActor, require_target_policy

    await require_target_policy(
        session,
        PolicyActor(refreshed.user.id),
        refreshed.family_id,
        "measurements",
        PolicyAction("write"),
    )
    return refreshed


async def _idempotent(
    redis,
    key_id: uuid.UUID,
    endpoint: str,
    idem_key: str | None,
    compute,
    *,
    member_id: uuid.UUID | None = None,
):
    """Dedup a retried write for 24h under (token, endpoint, Idempotency-Key), so a
    flaky device re-sync doesn't double-insert.

    Only the resulting Tier-0 resource **id(s)** are cached — NEVER the decrypted
    ``MeasurementOut`` body (value/value2/notes). Plaintext PHI must not sit at rest in
    Redis (the encryption-first, host-is-blind model; the durable DB idempotency layer in
    ``app/services/idempotency.py`` caches ids-only for the same reason). A replay therefore
    answers with a minimal ``{id | ids, idempotent_replay: true}`` marker, matching the DB
    layer's shape. ``endpoint`` namespaces the key so the single and batch writes can't
    collide. No-op passthrough without a key or without Redis.

    ``member_id`` is the person a single write names. It is kept beside the id, and a key reused
    for another person is a 409, as the DB layer answers."""
    if not idem_key or redis is None:
        return await compute()
    cache_key = f"idem:{key_id}:{endpoint}:{idem_key}"
    cached = await redis.get(cache_key)
    if cached is not None:
        marker = json.loads(cached)
        if marker.pop("member_id", None) != (str(member_id) if member_id else None):
            raise HTTPException(
                status.HTTP_409_CONFLICT, "Idempotency-Key reused for another person"
            )
        # 201 to match both the endpoint's declared create status and the DB layer's replay.
        return JSONResponse({**marker, "idempotent_replay": True}, status_code=201)
    # Take a short-lived in-flight lock so a genuinely concurrent retry with the SAME key
    # (a fast network re-send, not the serial offline queue) can't ALSO compute and
    # double-insert — the loser is told to retry, by which point the winner has cached the
    # result. The lock auto-expires so a crashed request can't wedge the key.
    lock_key = f"idemlock:{key_id}:{endpoint}:{idem_key}"
    if not await redis.set(lock_key, "1", nx=True, ex=30):
        raise HTTPException(
            status.HTTP_409_CONFLICT, "a request with this Idempotency-Key is already in progress"
        )
    try:
        result = await compute()
        # A Response instance means the DB idempotency layer under the internal endpoint
        # already answered a replay with its minimal body — pass it through, don't re-cache.
        if isinstance(result, Response):
            return result
        marker = (
            {"ids": [str(r.id) for r in result.measurements]}
            if isinstance(result, MeasurementBatchOut)
            else (
                {"ids": [str(r.id) for r in result]}
                if isinstance(result, list)
                else {"id": str(result.id)}
            )
        )
        if member_id:
            marker["member_id"] = str(member_id)
        # The write is committed: a Redis that stops answering now must not turn it into an
        # error, which the client would retry and store twice.
        try:
            await redis.set(cache_key, json.dumps(marker), ex=86_400)
        except (RedisError, OSError) as exc:
            logger.warning("idempotency marker not stored (%s)", type(exc).__name__)
        return result
    finally:
        with contextlib.suppress(RedisError, OSError):  # the lock expires on its own
            await redis.delete(lock_key)


@router.get(
    "/measurements",
    response_model=list[MeasurementOut],
    responses=measurement_api._RAW_WINDOW_RESPONSES,
)
async def list_measurements(
    response: Response,
    member_id: uuid.UUID | None = Query(default=None),
    metric_type: MetricType | None = Query(default=None),
    start: str | None = Query(default=None),
    end: str | None = Query(default=None),
    tz: str | None = Query(default=None),
    limit: int | None = Query(default=None, ge=1, le=10000),
    # Bounded like the internal route (which this bypasses by calling the function directly):
    # offset + limit becomes the SQL LIMIT, so an absurd value overflowed into a 500.
    offset: int | None = Query(default=None, ge=0, le=OFFSET_MAX),
    caller: ApiCaller = Depends(require_scope("measurements:read")),
    session=Depends(get_session),
) -> list[MeasurementOut]:
    readings = await measurement_api.get_measurements(
        family_id=caller.family_id,
        response=response,
        tz=tz,
        member_id=member_id,
        metric_type=metric_type,
        # Every parameter must be passed: an omitted one arrives as its truthy Query() default.
        custom_metric=None,
        start=start,
        end=end,
        limit=limit,
        offset=offset,
        max_points=None,
        current=caller.as_current_user(),
        session=session,
    )
    return await _without_private_documents(session, caller.family_id, readings)


@router.get(
    "/measurements/latest",
    response_model=list[MeasurementOut],
    responses=measurement_api._WINDOW_RESPONSES,
)
async def latest_measurements(
    response: Response,
    tz: str | None = Query(default=None),
    member_id: uuid.UUID | None = Query(default=None),
    active_days: int = Query(
        default=365,
        ge=1,
        le=3650,
        description="Only surface series with data in this many days. Bounds the work and "
        "keeps long-dead series out of a dashboard.",
    ),
    caller: ApiCaller = Depends(require_scope("measurements:read")),
    session=Depends(get_session),
) -> list[MeasurementOut]:
    """The newest reading of every active series — the dashboard / home-automation
    primitive.

    Poll this on a timer instead of `GET /measurements`: it answers "what is every metric
    at right now" in ONE request and one decrypt per series, where a windowed read would
    decrypt a dense series' whole history each poll and a `limit=N` read would be swamped
    by the densest series. Ascending by `measured_at`; one entry per
    `(member_id, metric_type, custom_metric)`.
    """
    window = measurement_api._measurement_window(None, None, tz)
    response.headers.update(measurement_api._window_headers(window))
    if member_id is not None:
        await get_member(session, caller.family_id, member_id, allow_missing=True)
    rows = await latest_per_series(
        session,
        caller.family_id,
        caller.principal,
        member_id=member_id,
        active_days=active_days,
    )
    labels = await _source_labels(session, caller.family_id, {m.source_id for m, _ in rows})
    readings = [_out(m, reading, labels.get(m.source_id)) for m, reading in rows]
    return await _without_private_documents(session, caller.family_id, readings)


@router.post(
    "/measurements",
    dependencies=[Depends(measurement_api._reject_measurement_canonical_fields)],
    response_model=MeasurementOut,
    status_code=201,
    responses={
        422: {
            "model": PublicMeasurementRefusalResponse | PublicMeasurementValidationResponse,
            "description": "Measurement entry refused or invalid fields",
        }
    },
)
async def create_measurement(
    req: MeasurementCreate,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    caller: ApiCaller = Depends(require_scope("measurements:write")),
    session=Depends(get_session),
) -> MeasurementOut:
    redis = get_v1_redis()

    async def write() -> MeasurementOut | JSONResponse:
        fresh = await _prepare_writer(request, caller, session)
        result = await measurement_api.log_measurement(
            family_id=fresh.family_id,
            req=req,
            request=request,
            current=fresh.as_current_user(),
            session=session,
            redis=redis,
        )
        if isinstance(result, JSONResponse):
            return result  # the DB layer's replay of a key Redis no longer holds
        if isinstance(result, MeasurementCreateReplayOut):
            # Already stored: the same minimal body as an Idempotency-Key replay.
            return JSONResponse(result.model_dump(mode="json"), status_code=201)
        await _without_private_documents(session, fresh.family_id, [result])
        return result

    return await _idempotent(
        redis,
        caller.token_id,
        "measurements",
        idempotency_key,
        # `request` rides through so the internal endpoint's DB idempotency layer
        # (durable, 7 days) backs this Redis cache (fast, 24h, flushable).
        write,
        member_id=req.member_id,
    )


@router.post(
    "/measurements/batch",
    dependencies=[Depends(measurement_api._reject_measurement_canonical_fields)],
    response_model=MeasurementBatchOut | list[MeasurementOut],
    status_code=201,
    responses={
        422: {
            "model": PublicMeasurementRefusalResponse | PublicMeasurementValidationResponse,
            "description": "Measurement entry refused or invalid fields",
        }
    },
)
async def batch_create_measurements(
    req: MeasurementBatch,
    request: Request,
    report_rejections: bool = Query(default=False),
    report_skipped_cloud: bool = Query(default=False),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    caller: ApiCaller = Depends(require_scope("measurements:write")),
    session=Depends(get_session),
) -> MeasurementBatchOut | list[MeasurementOut]:
    """Bulk ingest — the device/wearable sync seam. Each reading is validated
    individually server-side; a bad row is skipped, not a 422 for the whole batch."""
    redis = get_v1_redis()

    async def write() -> MeasurementBatchOut | list[MeasurementOut]:
        fresh = await _prepare_writer(request, caller, session)
        result = await measurement_api.batch_log_measurements(
            family_id=fresh.family_id,
            req=req,
            report_skipped_cloud=report_skipped_cloud,
            report_rejections=report_rejections,
            current=fresh.as_current_user(),
            session=session,
            redis=redis,
        )
        # A reading that was already stored comes back with the link it has.
        await _without_private_documents(
            session,
            fresh.family_id,
            result.measurements if isinstance(result, MeasurementBatchOut) else result,
        )
        return result

    return await _idempotent(
        redis,
        caller.token_id,
        "measurements-batch",
        idempotency_key,
        write,
    )
