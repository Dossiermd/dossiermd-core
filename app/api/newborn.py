"""Newborn care log endpoints (feeds, pumping, nappies).

Tier-0 is kind + interval timing (mirrors the pregnancy kick/contraction logs);
the details ride the Tier-1 payload. Day summaries / gap-since-last-feed are
computed client-side over the decrypted list.
"""

from __future__ import annotations

import datetime
import json
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.db import get_session
from app.deps import (
    CurrentUser,
    get_redis,
    require_family_access,
    require_family_member,
    require_locked_family_member,
)
from app.models.audit import ActorType, AuditAction
from app.models.newborn import NewbornLog
from app.realtime import publish_change
from app.schemas import IdempotentReplayOut, NewbornLogCreate, NewbornLogOut, NewbornLogUpdate
from app.schemas.read_budgets import HISTORY_RESPONSES
from app.security.boundary import open_family_cipher
from app.security.envelope import FamilyCipher
from app.security.locks import acquire_family_crypto_lock
from app.services.history_pages import (
    CURSOR_MAX_CHARS,
    history_scope,
    read_history_page,
    set_next_cursor,
)
from app.services.idempotency import queue_endpoint, reserve_idempotent
from app.services.measurement import require_keys_to_replace
from app.services.members import get_member
from app.services.newborn import create_newborn_log, newborn_payload
from app.services.read_budgets import HISTORY_DEFAULT_LIMIT, HISTORY_MAX_LIMIT

router = APIRouter(prefix="/families/{family_id}", tags=["newborn"])

KINDS = {"nursing", "bottle", "pump", "diaper"}


def _aware(dt: datetime.datetime) -> datetime.datetime:
    """Normalise for comparisons — SQLite round-trips naive, Postgres aware."""
    return dt.replace(tzinfo=datetime.UTC) if dt.tzinfo is None else dt


def _out(log: NewbornLog, data: dict) -> NewbornLogOut:
    return NewbornLogOut(
        id=log.id,
        member_id=log.member_id,
        kind=log.kind,
        started_at=log.started_at,
        ended_at=log.ended_at,
        side=data.get("side"),
        volume_ml=data.get("volume_ml"),
        diaper=data.get("diaper"),
        notes=data.get("notes"),
    )


def _decrypt(cipher: FamilyCipher, log: NewbornLog) -> dict:
    if not log.payload_ciphertext:
        return {}
    return json.loads(
        cipher.decrypt_str(log.payload_ciphertext, context=log.aad_context("payload_ciphertext"))
    )


@router.get("/newborn-logs", response_model=list[NewbornLogOut], responses=HISTORY_RESPONSES)
async def list_newborn_logs(
    family_id: uuid.UUID,
    response: Response,
    member_id: uuid.UUID | None = Query(default=None),
    start: datetime.datetime | None = Query(default=None),
    end: datetime.datetime | None = Query(default=None),
    limit: int = Query(default=HISTORY_DEFAULT_LIMIT, ge=1, le=HISTORY_MAX_LIMIT),
    cursor: str | None = Query(default=None, max_length=CURSOR_MAX_CHARS),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[NewbornLogOut]:
    if member_id is not None:
        await get_member(session, family_id, member_id, allow_missing=True)
    where = [NewbornLog.family_id == family_id]
    if member_id is not None:
        where.append(NewbornLog.member_id == member_id)
    if start is not None:
        where.append(NewbornLog.started_at >= start)
    if end is not None:
        where.append(NewbornLog.started_at <= end)
    page = await read_history_page(
        session,
        model=NewbornLog,
        where=where,
        date_key=NewbornLog.started_at,
        date_kind="datetime",
        scope=history_scope("newborn-logs", family_id, member=member_id, start=start, end=end),
        limit=limit,
        cursor=cursor,
        ciphertext=[NewbornLog.payload_ciphertext],
    )
    set_next_cursor(response, page)
    rows = page.items
    if not rows:
        return []
    out: list[NewbornLogOut] = []
    async with open_family_cipher(
        session, family_id, current.principal, reason="read newborn logs", for_write=False
    ) as cipher:
        for log in rows:
            out.append(_out(log, _decrypt(cipher, log)))
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.newborn_log_read,
        family_id=family_id,
        resource=str(member_id) if member_id else "all",
    )
    await session.commit()
    return out


@router.post(
    "/newborn-logs",
    response_description="Original create result or previously committed acknowledgement",
    response_model=NewbornLogOut | IdempotentReplayOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_log(
    family_id: uuid.UUID,
    req: NewbornLogCreate,
    request: Request,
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
) -> NewbornLogOut | JSONResponse:
    # Offline-replay dedup: the receipt commits with the row.
    reservation = await reserve_idempotent(
        session,
        request,
        current.user.id,
        queue_endpoint("newborn_log", family_id),
        subject={NewbornLog.member_id: req.member_id},
    )
    if isinstance(reservation, JSONResponse):
        return reservation
    await get_member(session, family_id, req.member_id)
    if req.kind not in KINDS:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "unknown log kind")
    if req.ended_at is not None and _aware(req.ended_at) < _aware(req.started_at):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "ended_at before started_at")
    log = await create_newborn_log(
        session,
        family_id=family_id,
        member_id=req.member_id,
        kind=req.kind,
        started_at=req.started_at,
        ended_at=req.ended_at,
        side=req.side,
        volume_ml=req.volume_ml,
        diaper=req.diaper,
        notes=req.notes,
        principal=current.principal,
    )
    if reservation is not None:
        reservation.resource_id = log.id
    await session.commit()
    await publish_change(redis, family_id, "newborn")
    return _out(log, newborn_payload(req.side, req.volume_ml, req.diaper, req.notes))


@router.patch("/newborn-logs/{log_id}", response_model=NewbornLogOut)
async def update_log(
    family_id: uuid.UUID,
    log_id: uuid.UUID,
    req: NewbornLogUpdate,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> NewbornLogOut:
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    log = await session.get(NewbornLog, log_id, populate_existing=True)
    if log is None or log.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "newborn log not found")
    changes = req.model_dump(exclude_unset=True)
    if "started_at" in changes and changes["started_at"] is not None:
        log.started_at = changes["started_at"]
    if "ended_at" in changes:
        log.ended_at = changes["ended_at"]
    if log.ended_at is not None and _aware(log.ended_at) < _aware(log.started_at):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "ended_at before started_at")
    async with open_family_cipher(
        session, family_id, current.principal, reason="update newborn log"
    ) as cipher:
        data = _decrypt(cipher, log)
        for key in ("side", "diaper", "notes"):
            if key in changes:
                if changes[key]:
                    data[key] = changes[key]
                else:
                    data.pop(key, None)
        if "volume_ml" in changes:
            if changes["volume_ml"] is None:
                data.pop("volume_ml", None)
            else:
                data["volume_ml"] = changes["volume_ml"]
        log.payload_ciphertext = (
            cipher.encrypt_str(json.dumps(data), context=log.aad_context("payload_ciphertext"))
            if data
            else None
        )
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.newborn_log_update,
        family_id=family_id,
        resource=str(log.id),
    )
    await session.commit()
    await publish_change(redis, family_id, "newborn")
    return _out(log, data)


@router.delete("/newborn-logs/{log_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_log(
    family_id: uuid.UUID,
    log_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    # Without this family's keys a stored row is never deleted (428 ``vault_locked``).
    await require_keys_to_replace(session, family_id)
    log = await session.get(NewbornLog, log_id)
    if log is None or log.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "newborn log not found")
    await session.delete(log)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.newborn_log_delete,
        family_id=family_id,
        resource=str(log_id),
    )
    await session.commit()
    await publish_change(redis, family_id, "newborn")
