"""Episode / flare diary endpoints.

Tier-0 is timing only; kind/severity/notes ride the encrypted payload (see
app/models/episode.py). Per-kind filtering and frequency charts are client-side
over the decrypted list — the server can't (and shouldn't) filter by kind.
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
from app.models.episode import Episode
from app.realtime import publish_change
from app.schemas import EpisodeCreate, EpisodeOut, EpisodeUpdate, IdempotentReplayOut
from app.schemas.read_budgets import HISTORY_RESPONSES
from app.security.boundary import open_family_cipher
from app.security.envelope import FamilyCipher
from app.security.locks import acquire_family_crypto_lock
from app.services.episode import create_episode as create_episode_row
from app.services.episode import episode_payload
from app.services.history_pages import (
    CURSOR_MAX_CHARS,
    history_scope,
    read_history_page,
    set_next_cursor,
)
from app.services.idempotency import queue_endpoint, reserve_idempotent
from app.services.measurement import require_keys_to_replace
from app.services.members import get_member
from app.services.read_budgets import HISTORY_DEFAULT_LIMIT, HISTORY_MAX_LIMIT

router = APIRouter(prefix="/families/{family_id}", tags=["episodes"])


def _aware(dt: datetime.datetime) -> datetime.datetime:
    """Normalise for comparisons — SQLite round-trips naive, Postgres aware."""
    return dt.replace(tzinfo=datetime.UTC) if dt.tzinfo is None else dt


def _out(e: Episode, data: dict) -> EpisodeOut:
    return EpisodeOut(
        id=e.id,
        member_id=e.member_id,
        started_at=e.started_at,
        ended_at=e.ended_at,
        kind=data.get("kind", "other"),
        severity=data.get("severity"),
        notes=data.get("notes"),
        fields=data.get("fields"),
    )


def _decrypt(cipher: FamilyCipher, e: Episode) -> dict:
    return json.loads(
        cipher.decrypt_str(e.payload_ciphertext, context=e.aad_context("payload_ciphertext"))
    )


@router.get("/episodes", response_model=list[EpisodeOut], responses=HISTORY_RESPONSES)
async def list_episodes(
    family_id: uuid.UUID,
    response: Response,
    member_id: uuid.UUID | None = Query(default=None),
    start: datetime.datetime | None = Query(default=None),
    end: datetime.datetime | None = Query(default=None),
    limit: int = Query(default=HISTORY_DEFAULT_LIMIT, ge=1, le=HISTORY_MAX_LIMIT),
    cursor: str | None = Query(default=None, max_length=CURSOR_MAX_CHARS),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[EpisodeOut]:
    if member_id is not None:
        await get_member(session, family_id, member_id, allow_missing=True)
    where = [Episode.family_id == family_id]
    if member_id is not None:
        where.append(Episode.member_id == member_id)
    # Normalise before comparing: the column is timezone-aware on Postgres, so a naive query
    # param (which the OpenAPI type permits) would raise there. The SQLite test lane stores
    # naive and cannot reproduce it, hence _aware's own docstring.
    if start is not None:
        where.append(Episode.started_at >= _aware(start))
    if end is not None:
        where.append(Episode.started_at <= _aware(end))
    page = await read_history_page(
        session,
        model=Episode,
        where=where,
        date_key=Episode.started_at,
        date_kind="datetime",
        scope=history_scope("episodes", family_id, member=member_id, start=start, end=end),
        limit=limit,
        cursor=cursor,
        ciphertext=[Episode.payload_ciphertext],
    )
    set_next_cursor(response, page)
    rows = page.items
    if not rows:
        return []
    out: list[EpisodeOut] = []
    async with open_family_cipher(
        session, family_id, current.principal, reason="read episodes", for_write=False
    ) as cipher:
        for e in rows:
            out.append(_out(e, _decrypt(cipher, e)))
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.episode_read,
        family_id=family_id,
        resource=str(member_id) if member_id else "all",
    )
    await session.commit()
    return out


@router.post(
    "/episodes",
    response_description="Original create result or previously committed acknowledgement",
    response_model=EpisodeOut | IdempotentReplayOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_episode(
    family_id: uuid.UUID,
    req: EpisodeCreate,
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
) -> EpisodeOut | JSONResponse:
    # Offline-replay dedup: the receipt commits with the row.
    reservation = await reserve_idempotent(
        session,
        request,
        current.user.id,
        queue_endpoint("episode", family_id),
        subject={Episode.member_id: req.member_id},
    )
    if isinstance(reservation, JSONResponse):
        return reservation
    await get_member(session, family_id, req.member_id)
    if req.ended_at is not None and _aware(req.ended_at) < _aware(req.started_at):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "ended_at before started_at")
    episode = await create_episode_row(
        session,
        family_id=family_id,
        member_id=req.member_id,
        started_at=req.started_at,
        ended_at=req.ended_at,
        kind=req.kind,
        severity=req.severity,
        notes=req.notes,
        fields=req.fields,
        principal=current.principal,
    )
    if reservation is not None:
        reservation.resource_id = episode.id
    await session.commit()
    await publish_change(redis, family_id, "episodes")
    return _out(episode, episode_payload(req.kind, req.severity, req.notes, req.fields))


@router.patch("/episodes/{episode_id}", response_model=EpisodeOut)
async def update_episode(
    family_id: uuid.UUID,
    episode_id: uuid.UUID,
    req: EpisodeUpdate,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> EpisodeOut:
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    episode = await session.get(Episode, episode_id, populate_existing=True)
    if episode is None or episode.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "episode not found")
    changes = req.model_dump(exclude_unset=True)
    if "started_at" in changes and changes["started_at"] is not None:
        episode.started_at = changes["started_at"]
    if "ended_at" in changes:
        episode.ended_at = changes["ended_at"]
    if episode.ended_at is not None and _aware(episode.ended_at) < _aware(episode.started_at):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "ended_at before started_at")
    async with open_family_cipher(
        session, family_id, current.principal, reason="update episode"
    ) as cipher:
        data = _decrypt(cipher, episode)
        if "kind" in changes and changes["kind"]:
            data["kind"] = changes["kind"]
        if "severity" in changes:
            if changes["severity"] is None:
                data.pop("severity", None)
            else:
                data["severity"] = changes["severity"]
        if "notes" in changes:
            if changes["notes"]:
                data["notes"] = changes["notes"]
            else:
                data.pop("notes", None)
        if "fields" in changes:
            if changes["fields"]:
                data["fields"] = {k: v for k, v in changes["fields"].items() if v}
            else:
                data.pop("fields", None)
        episode.payload_ciphertext = cipher.encrypt_str(
            json.dumps(data), context=episode.aad_context("payload_ciphertext")
        )
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.episode_update,
        family_id=family_id,
        resource=str(episode.id),
    )
    await session.commit()
    await publish_change(redis, family_id, "episodes")
    return _out(episode, data)


@router.delete("/episodes/{episode_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_episode(
    family_id: uuid.UUID,
    episode_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    # Without this family's keys a stored row is never deleted (428 ``vault_locked``).
    await require_keys_to_replace(session, family_id)
    episode = await session.get(Episode, episode_id)
    if episode is None or episode.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "episode not found")
    await session.delete(episode)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.episode_delete,
        family_id=family_id,
        resource=str(episode_id),
    )
    await session.commit()
    await publish_change(redis, family_id, "episodes")
