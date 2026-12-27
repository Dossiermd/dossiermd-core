"""Sleep tracking endpoints: log a night, list a person's nights, edit one, delete.

Details are encrypted (Tier-1) and decrypted through the audited boundary so the
client can chart duration/quality and read the journal.

One entry per person per night (``UNIQUE(member_id, night_of)``): a
second POST for a night already logged returns 409 naming the entry to edit instead of
creating a row every average would double-weight. Cross-field validation for both the
create and edit paths lives in one place — ``services.sleep.resolve_duration``.
"""

from __future__ import annotations

import datetime
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.db import get_session
from app.deps import CurrentUser, get_redis, require_family_access, require_family_member
from app.models.audit import ActorType, AuditAction
from app.models.measurement import ObservationSource
from app.models.sleep import SleepEntry
from app.realtime import publish_change
from app.schemas import (
    CloudPrecedenceResponse,
    IdempotencyConflictResponse,
    IdempotentReplayOut,
    SleepDataUnreadableResponse,
    SleepEntryCreate,
    SleepEntryOut,
    SleepEntryUpdate,
    SleepNightConflictResponse,
    ValidationErrorResponse,
)
from app.security.boundary import open_family_cipher
from app.security.locks import acquire_family_crypto_lock
from app.services.connector_activity import (
    connector_identity,
    deleted_night,
    remember_deleted,
    settle_live_night,
)
from app.services.device_precedence import (
    CLOUD_PRECEDENCE_DETAIL,
    SLEEP_KIND,
    upload_is_cloud_covered,
)
from app.services.idempotency import queue_endpoint, reserve_idempotent
from app.services.measurement import require_keys_to_replace
from app.services.members import get_member
from app.services.sleep import (
    create_sleep_entry,
    decrypt_sleep,
    find_night,
    list_sleep_entries,
    sleep_payload_for_read,
    update_sleep_entry,
)

router = APIRouter(prefix="/families/{family_id}", tags=["sleep"])


def _out(entry: SleepEntry, payload: dict) -> SleepEntryOut:
    payload = sleep_payload_for_read(payload)

    def _dt(key: str) -> datetime.datetime | None:
        v = payload.get(key)
        if not v:
            return None
        return datetime.datetime.fromisoformat(v) if isinstance(v, str) else v

    return SleepEntryOut(
        id=entry.id,
        member_id=entry.member_id,
        night_of=entry.night_of,
        source=entry.source,
        source_app=entry.source_app,
        synced_night_of=entry.synced_night_of,
        sleep_start=_dt("sleep_start"),
        sleep_end=_dt("sleep_end"),
        duration_min=payload.get("duration_min"),
        duration_basis=payload["duration_basis"],
        in_bed_min=payload["in_bed_min"],
        legacy_duration_min=payload.get("legacy_duration_min"),
        quality=payload.get("quality"),
        awakenings=payload.get("awakenings"),
        nocturia=payload.get("nocturia"),
        latency_min=payload.get("latency_min"),
        journal=payload.get("journal"),
        tz_offset_min=payload.get("tz_offset_min"),
        stages=payload.get("stages") or None,
    )


@router.post(
    "/sleep-entries",
    response_description="Original create result or previously committed acknowledgement",
    response_model=SleepEntryOut | IdempotentReplayOut,
    status_code=status.HTTP_201_CREATED,
    responses={
        409: {
            "model": SleepDataUnreadableResponse
            | SleepNightConflictResponse
            | CloudPrecedenceResponse
            | IdempotencyConflictResponse,
            "description": "Unreadable sleep data, duplicate night, cloud precedence or reused key",
        },
        422: {"model": ValidationErrorResponse, "description": "Invalid sleep entry"},
    },
)
async def log_sleep(
    family_id: uuid.UUID,
    req: SleepEntryCreate,
    request: Request,
    current: CurrentUser = Depends(require_family_member),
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
) -> SleepEntryOut:
    # Offline-replay dedup, reserved before the create so the
    # receipt commits with the night: a replay racing a still-running original waits on the
    # key and answers with it, rather than colliding with that original's night (a 409, or a
    # unique-violation 500 while the original has yet to commit).
    reservation = await reserve_idempotent(
        session,
        request,
        current.user.id,
        queue_endpoint("sleep_entry", family_id),
        subject={SleepEntry.member_id: req.member_id},
    )
    if isinstance(reservation, JSONResponse):
        return reservation  # type: ignore[return-value]
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    await get_member(session, family_id, req.member_id)
    # Cloud precedence AFTER the reservation, deliberately: a replay of a key
    # whose original night was filed before the cloud connection answered with its receipt above,
    # never with this 409. A refused POST raises here; get_session rolls the uncommitted
    # reservation back, so the same key still files once the connection is removed.
    if await upload_is_cloud_covered(
        session,
        family_id=family_id,
        member_id=req.member_id,
        source=req.source,
        source_app=req.source_app,
        kind=SLEEP_KIND,
        at=req.sleep_end or req.night_of,
    ) or (
        # The phone re-sends recent nights, and coverage is withheld after a skipped row.
        req.source == ObservationSource.health_app
        and await deleted_night(
            session,
            family_id=family_id,
            member_id=req.member_id,
            source_app=req.source_app,
            day=req.night_of,
        )
    ):
        raise HTTPException(status.HTTP_409_CONFLICT, detail=CLOUD_PRECEDENCE_DETAIL)

    # One night per person: a second POST for a night already logged is a double-tap or a
    # connector re-syncing a night the user typed in, not a second night. Point the caller
    # at the entry to edit instead of silently double-weighting that night in every average.
    existing = await find_night(session, family_id, req.member_id, req.night_of)
    if existing is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail={
                "message": "That night is already logged.",
                "entry_id": str(existing.id),
                "night_of": req.night_of.isoformat(),
            },
        )

    payload = req.model_dump(
        mode="json", exclude={"member_id", "night_of", "synced_night_of", "source", "source_app"}
    )
    try:
        async with open_family_cipher(
            session, family_id, current.principal, reason="record sleep"
        ) as cipher:
            entry = await create_sleep_entry(
                session,
                family_id=family_id,
                member_id=req.member_id,
                night_of=req.night_of,
                payload=payload,
                principal=current.principal,
                source=req.source,
                source_app=req.source_app,
                synced_night_of=req.synced_night_of,
                cipher=cipher,
                origin=(
                    "sensor"
                    if req.source in (ObservationSource.device, ObservationSource.health_app)
                    else "patient"
                ),
            )
            payload = decrypt_sleep(cipher, entry)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    await settle_live_night(session, entry)
    if reservation is not None:
        reservation.resource_id = entry.id
    await session.commit()
    await publish_change(redis, family_id, "sleep")
    # Logging a night can satisfy a "log your sleep" reminder for the day (decoupled
    # model — doneness is computed from sleep entries), so refresh the bell.
    await publish_change(redis, family_id, "notifications")
    return _out(entry, payload)


@router.get(
    "/sleep-entries",
    response_model=list[SleepEntryOut],
    response_description="Sleep entries",
    responses={
        409: {"model": SleepDataUnreadableResponse, "description": "Unreadable sleep data"},
        422: {"model": ValidationErrorResponse, "description": "Invalid sleep query"},
    },
)
async def get_sleep(
    family_id: uuid.UUID,
    member_id: uuid.UUID | None = Query(default=None),
    start: datetime.date | None = Query(
        default=None,
        description="Only nights on/after this date. With no start AND no end, the "
        "window defaults to the last 366 nights.",
    ),
    end: datetime.date | None = Query(default=None, description="Only nights on/before this date."),
    limit: int | None = Query(
        default=None, ge=1, le=100000, description="Cap DB rows (most-recent N)."
    ),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[SleepEntryOut]:
    if member_id is not None:
        await get_member(session, family_id, member_id, allow_missing=True)
    rows = await list_sleep_entries(
        session, family_id, member_id, current.principal, start=start, end=end, limit=limit
    )
    return [_out(e, p) for e, p in rows]


@router.patch(
    "/sleep-entries/{entry_id}",
    response_model=SleepEntryOut,
    response_description="Updated sleep entry",
    responses={
        409: {
            "model": SleepDataUnreadableResponse | SleepNightConflictResponse,
            "description": "Unreadable sleep data or duplicate night",
        },
        422: {"model": ValidationErrorResponse, "description": "Invalid sleep edit"},
    },
)
async def update_sleep(
    family_id: uuid.UUID,
    entry_id: uuid.UUID,
    req: SleepEntryUpdate,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> SleepEntryOut:
    """Edit a logged night in place.

    Without this, fixing a mistyped wake time meant delete-and-recreate — which destroys
    the night's encrypted journal text and mints a new id. Unset keys are left alone; an
    explicit null clears that field.
    """
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    entry = await session.get(SleepEntry, entry_id, populate_existing=True)
    if entry is None or entry.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "sleep entry not found")

    patch = req.model_dump(exclude_unset=True)
    night_of = patch.get("night_of")
    if night_of is None:
        patch.pop("night_of", None)
    if patch.get("source") is None:
        patch.pop("source", None)
    if "stages" in patch:
        patch["stages"] = [s.model_dump(mode="json") for s in req.stages] if req.stages else None

    if night_of is not None and night_of != entry.night_of:
        clash = await find_night(session, family_id, entry.member_id, night_of, exclude_id=entry.id)
        if clash is not None:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                detail={
                    "message": "That night is already logged.",
                    "entry_id": str(clash.id),
                    "night_of": night_of.isoformat(),
                },
            )

    synced_as = connector_identity(entry)
    vendor_night = entry.synced_night_of or entry.night_of
    try:
        merged = await update_sleep_entry(
            session, entry=entry, patch=patch, principal=current.principal
        )
    except ValueError as exc:
        # Nothing was re-encrypted, but night_of/source may already be dirty in the
        # session — drop the whole unit of work so a rejected edit changes nothing.
        await session.rollback()
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    # A synced night moved to another date (or relabelled) leaves the vendor's date behind: the
    # next sync must not write the same night there again.
    if synced_as is not None:
        entry.synced_night_of = vendor_night if vendor_night != entry.night_of else None
    if connector_identity(entry) is None:
        await remember_deleted(session, synced_as)
    else:
        await settle_live_night(session, entry)

    await session.commit()
    await publish_change(redis, family_id, "sleep")
    return _out(entry, merged)


@router.delete(
    "/sleep-entries/{entry_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_description="Sleep entry deleted",
    responses={422: {"model": ValidationErrorResponse, "description": "Invalid sleep entry id"}},
)
async def delete_sleep(
    family_id: uuid.UUID,
    entry_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    # Without this family's keys a stored row is never deleted (428 ``vault_locked``).
    await require_keys_to_replace(session, family_id)
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    entry = await session.get(SleepEntry, entry_id, populate_existing=True)
    if entry is None or entry.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "sleep entry not found")
    synced_as = connector_identity(entry)
    await session.delete(entry)
    await session.flush()
    await remember_deleted(session, synced_as)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.sleep_delete,
        family_id=family_id,
        resource=str(entry_id),
    )
    await session.commit()
    await publish_change(redis, family_id, "sleep")
