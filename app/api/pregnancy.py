"""Pregnancy tracking endpoints: a per-person pregnancy + kick/contraction logs.

The scheduling dates are Tier-0 (gestational age, trimester and the week-by-week countdown are
derived client-side); the note + log payloads are Tier-1, encrypted through the audited boundary.
"""

from __future__ import annotations

import datetime
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.db import get_session
from app.deps import (
    CurrentUser,
    get_redis,
    require_family_access,
    require_family_member,
    require_flag,
    require_locked_family_member,
)
from app.models.audit import ActorType, AuditAction
from app.models.pregnancy import Pregnancy, PregnancyLog
from app.realtime import publish_change
from app.schemas import (
    IdempotentReplayOut,
    PregnancyCreate,
    PregnancyLogCreate,
    PregnancyLogOut,
    PregnancyOut,
    PregnancyUpdate,
)
from app.schemas.read_budgets import HISTORY_RESPONSES
from app.security.locks import acquire_family_crypto_lock
from app.services.feature_flags import PolicyAction
from app.services.history_pages import (
    CURSOR_MAX_CHARS,
    set_next_cursor,
)
from app.services.idempotency import (
    Replayed,
    form_endpoint,
    queue_endpoint,
    reserve,
    reserve_idempotent,
)
from app.services.measurement import require_keys_to_replace
from app.services.members import get_member
from app.services.pregnancy import (
    add_pregnancy_log,
    create_pregnancy,
    list_pregnancies,
    list_pregnancy_logs,
    read_pregnancy_note,
    update_pregnancy,
)
from app.services.read_budgets import HISTORY_DEFAULT_LIMIT, HISTORY_MAX_LIMIT

router = APIRouter(prefix="/families/{family_id}", tags=["pregnancy"])


def _preg_out(preg: Pregnancy, notes: str | None) -> PregnancyOut:
    return PregnancyOut(
        id=preg.id,
        member_id=preg.member_id,
        due_date=preg.due_date,
        last_period_date=preg.last_period_date,
        started_on=preg.started_on,
        active=preg.active,
        ended_on=preg.ended_on,
        notes=notes,
        exclude_from_processing=preg.exclude_from_processing,
    )


def _log_out(log: PregnancyLog, payload: dict) -> PregnancyLogOut:
    return PregnancyLogOut(
        id=log.id,
        member_id=log.member_id,
        pregnancy_id=log.pregnancy_id,
        kind=log.kind,  # type: ignore[arg-type]
        started_at=log.started_at,
        ended_at=log.ended_at,
        count=payload.get("count"),
        intensity=payload.get("intensity"),
        notes=payload.get("notes"),
    )


@router.post(
    "/pregnancies",
    response_description="Original create result or previously committed acknowledgement",
    response_model=PregnancyOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_preg(
    family_id: uuid.UUID,
    request: Request,
    req: PregnancyCreate,
    _flag: CurrentUser = Depends(require_flag("pregnancy", action=PolicyAction("write"))),
    current: CurrentUser = Depends(require_locked_family_member),
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        description=(
            "Optional opaque create key; the same key replays the original "
            "acknowledgement within the supported retry horizon."
        ),
    ),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> PregnancyOut:
    await get_member(session, family_id, req.member_id)
    principal = current.principal
    reservation = await reserve(
        session,
        request,
        current.user_id,
        form_endpoint("pregnancy", family_id),
        resource=Pregnancy,
        subject={Pregnancy.member_id: req.member_id},
    )
    if isinstance(reservation, Replayed):
        row = await session.get(Pregnancy, reservation.resource_id, populate_existing=True)
        if row is None or row.family_id != family_id:
            raise HTTPException(404, "pregnancy not found")
        if row.member_id is not None:
            await get_member(session, family_id, row.member_id)
        result = _preg_out(row, await read_pregnancy_note(session, row, principal=principal))
        await session.commit()
        return result
    # One active pregnancy per person. The clients pick the active one with `.some(p =>
    # p.active)`, so a second would silently shadow the first rather than being visible.
    existing = (
        (
            await session.execute(
                select(Pregnancy).where(
                    Pregnancy.family_id == family_id,
                    Pregnancy.member_id == req.member_id,
                    Pregnancy.active.is_(True),
                )
            )
        )
        .scalars()
        .first()
    )
    if existing is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "this person already has an active pregnancy — end it before starting another",
        )
    preg = await create_pregnancy(
        session,
        family_id=family_id,
        member_id=req.member_id,
        due_date=req.due_date,
        last_period_date=req.last_period_date,
        started_on=req.started_on,
        notes=req.notes,
        exclude_from_processing=req.exclude_from_processing,
        principal=current.principal,
    )
    if reservation is not None:
        reservation.resource_id = preg.id
    await session.commit()
    await publish_change(redis, family_id, "pregnancy")
    return _preg_out(preg, req.notes)


@router.get("/pregnancies", response_model=list[PregnancyOut], responses=HISTORY_RESPONSES)
async def get_pregs(
    family_id: uuid.UUID,
    response: Response,
    member_id: uuid.UUID | None = Query(default=None),
    limit: int = Query(default=HISTORY_DEFAULT_LIMIT, ge=1, le=HISTORY_MAX_LIMIT),
    cursor: str | None = Query(default=None, max_length=CURSOR_MAX_CHARS),
    _flag: CurrentUser = Depends(require_flag("pregnancy")),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[PregnancyOut]:
    if member_id is not None:
        await get_member(session, family_id, member_id, allow_missing=True)
    page = await list_pregnancies(
        session, family_id, member_id, current.principal, limit=limit, cursor=cursor
    )
    set_next_cursor(response, page)
    return [_preg_out(p, note) for p, note in page.items]


@router.patch("/pregnancies/{pregnancy_id}", response_model=PregnancyOut)
async def patch_preg(
    family_id: uuid.UUID,
    pregnancy_id: uuid.UUID,
    req: PregnancyUpdate,
    _flag: CurrentUser = Depends(require_flag("pregnancy", action=PolicyAction("write"))),
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> PregnancyOut:
    # Changing "Keep private" re-encrypts the logs too: none may be added meanwhile.
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    preg = await session.get(Pregnancy, pregnancy_id)
    if preg is None or preg.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "pregnancy not found")
    await update_pregnancy(
        session,
        pregnancy=preg,
        fields=req.model_dump(exclude_unset=True),
        principal=current.principal,
    )
    await session.commit()
    # Report the note that's actually stored. Echoing None whenever the request omitted `notes`
    # told a caching client the note had been deleted.
    if "notes" in req.model_fields_set:
        notes = req.notes
    else:
        notes = await read_pregnancy_note(session, preg, principal=current.principal)
    await publish_change(redis, family_id, "pregnancy")
    return _preg_out(preg, notes)


@router.delete("/pregnancies/{pregnancy_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_preg(
    family_id: uuid.UUID,
    pregnancy_id: uuid.UUID,
    _flag: CurrentUser = Depends(require_flag("pregnancy", action=PolicyAction("erase"))),
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    # Without this family's keys a stored row is never deleted (428 ``vault_locked``).
    await require_keys_to_replace(session, family_id)
    preg = await session.get(Pregnancy, pregnancy_id)
    if preg is None or preg.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "pregnancy not found")
    await session.delete(preg)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.pregnancy_delete,
        family_id=family_id,
        resource=str(pregnancy_id),
    )
    await session.commit()
    await publish_change(redis, family_id, "pregnancy")


@router.post(
    "/pregnancy-logs",
    response_description="Original create result or previously committed acknowledgement",
    response_model=PregnancyLogOut | IdempotentReplayOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_log(
    family_id: uuid.UUID,
    req: PregnancyLogCreate,
    request: Request,
    _flag: CurrentUser = Depends(require_flag("pregnancy", action=PolicyAction("write"))),
    current: CurrentUser = Depends(require_locked_family_member),
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        description=(
            "Optional opaque create key; the same key replays the original "
            "acknowledgement within the supported retry horizon."
        ),
    ),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> PregnancyLogOut | JSONResponse:
    # Offline-replay dedup: the receipt commits with the row.
    reservation = await reserve_idempotent(
        session,
        request,
        current.user.id,
        queue_endpoint("pregnancy_log", family_id),
        subject={PregnancyLog.pregnancy_id: req.pregnancy_id},
    )
    if isinstance(reservation, JSONResponse):
        return reservation
    preg = await session.get(Pregnancy, req.pregnancy_id)
    if preg is None or preg.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "pregnancy not found")
    payload = {"count": req.count, "intensity": req.intensity, "notes": req.notes}
    log = await add_pregnancy_log(
        session,
        family_id=family_id,
        member_id=preg.member_id,
        pregnancy_id=preg.id,
        kind=req.kind,
        started_at=req.started_at,
        ended_at=req.ended_at,
        payload=payload,
        principal=current.principal,
    )
    if reservation is not None:
        reservation.resource_id = log.id
    await session.commit()
    await publish_change(redis, family_id, "pregnancy")
    return _log_out(log, payload)


@router.get("/pregnancy-logs", response_model=list[PregnancyLogOut], responses=HISTORY_RESPONSES)
async def get_logs(
    family_id: uuid.UUID,
    response: Response,
    pregnancy_id: uuid.UUID = Query(),
    start: datetime.datetime | None = Query(default=None),
    end: datetime.datetime | None = Query(default=None),
    limit: int = Query(default=HISTORY_DEFAULT_LIMIT, ge=1, le=HISTORY_MAX_LIMIT),
    cursor: str | None = Query(default=None, max_length=CURSOR_MAX_CHARS),
    _flag: CurrentUser = Depends(require_flag("pregnancy")),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[PregnancyLogOut]:
    page = await list_pregnancy_logs(
        session,
        family_id,
        pregnancy_id,
        current.principal,
        start=start,
        end=end,
        limit=limit,
        cursor=cursor,
    )
    set_next_cursor(response, page)
    return [_log_out(log, payload) for log, payload in page.items]


@router.delete("/pregnancy-logs/{log_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_log(
    family_id: uuid.UUID,
    log_id: uuid.UUID,
    _flag: CurrentUser = Depends(require_flag("pregnancy", action=PolicyAction("erase"))),
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    # Without this family's keys a stored row is never deleted (428 ``vault_locked``).
    await require_keys_to_replace(session, family_id)
    log = await session.get(PregnancyLog, log_id)
    if log is None or log.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "pregnancy log not found")
    await session.delete(log)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.pregnancy_log_delete,
        family_id=family_id,
        resource=str(log_id),
    )
    await session.commit()
    await publish_change(redis, family_id, "pregnancy")
