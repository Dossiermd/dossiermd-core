"""Menstrual cycle tracking endpoints: log/update a day, list a person's days, delete.

The day's details (flow, symptoms, mood, notes) are encrypted (Tier-1) and decrypted through
the audited boundary so the client can chart cycles and predict the next period — all derived
client-side, so the server never reads flow.
"""

from __future__ import annotations

import datetime
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse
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
from app.models.cycle import CycleLog
from app.models.cycle_preference import CyclePreference
from app.models.schedule import EventType
from app.realtime import publish_change
from app.schemas import (
    CycleLogCreate,
    CycleLogOut,
    CycleLogPatch,
    CyclePreferenceOut,
    CyclePreferencePatch,
    CyclePreferenceUpdate,
    IdempotentReplayOut,
    IntimacyLogCreate,
)
from app.security.locks import acquire_family_crypto_lock
from app.services.cycle import (
    DEFAULT_LIST_LIMIT,
    UNCHECKED,
    CycleDayConflictError,
    CycleDayPrivateError,
    CycleDayUnreadableError,
    list_cycle_logs,
    log_cycle_day,
    merge_cycle_day,
    satisfied_cycle_days,
    set_sexual_activity,
)
from app.services.day_revision import same_revision
from app.services.feature_flags import PolicyAction
from app.services.first_read import get_or_create_row
from app.services.idempotency import queue_endpoint, reserve_idempotent
from app.services.measurement import require_keys_to_replace
from app.services.members import get_member
from app.services.schedule import has_self_log_reminder_notifications

router = APIRouter(prefix="/families/{family_id}", tags=["cycle"])


def _out(entry: CycleLog, payload: dict) -> CycleLogOut:
    return CycleLogOut(
        id=entry.id,
        member_id=entry.member_id,
        logged_on=entry.logged_on,
        flow=payload.get("flow"),
        symptoms=payload.get("symptoms") or [],
        mood=payload.get("mood"),
        notes=payload.get("notes"),
        bbt=payload.get("bbt"),
        lh_test=payload.get("lh_test"),
        cervical_mucus=payload.get("cervical_mucus"),
        sexual_activity=payload.get("sexual_activity"),
        exclude_from_processing=entry.exclude_from_processing,
        updated_at=entry.updated_at,
        unreadable=payload.get("unreadable"),
    )


def _conflict(before: str = "saving") -> HTTPException:
    # No medical data in the answer: the client re-reads the day it may open.
    return HTTPException(
        status.HTTP_409_CONFLICT,
        detail={
            "code": "cycle_day_conflict",
            "message": f"This day changed on another device. Review it before {before}.",
        },
    )


def _private() -> HTTPException:
    return HTTPException(
        status.HTTP_409_CONFLICT,
        detail={
            "code": "cycle_day_private",
            "message": "This day already has a private entry, and this device doesn't have the "
            "key for it.",
        },
    )


def _unreadable() -> HTTPException:
    return HTTPException(
        status.HTTP_409_CONFLICT,
        detail={
            "code": "cycle_day_unreadable",
            "message": "The saved entry for this day can't be opened. Nothing was replaced.",
        },
    )


@router.post(
    "/cycle-logs",
    response_description="Original create result or previously committed acknowledgement",
    response_model=CycleLogOut | IdempotentReplayOut,
    status_code=status.HTTP_201_CREATED,
)
async def log_cycle(
    family_id: uuid.UUID,
    req: CycleLogCreate,
    request: Request,
    _flag: CurrentUser = Depends(require_flag("cycle", action=PolicyAction("write"))),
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
) -> CycleLogOut | JSONResponse:
    # `log_cycle_day` is a whole-day UPSERT, so the same body replays as a no-op; the
    # receipt stops a LATE replay wiping an edit made meanwhile.
    reservation = await reserve_idempotent(
        session,
        request,
        current.user.id,
        queue_endpoint("cycle_log", family_id),
        subject={CycleLog.member_id: req.member_id},
    )
    if isinstance(reservation, JSONResponse):
        return reservation
    await get_member(session, family_id, req.member_id)
    payload = {
        "flow": req.flow,
        "symptoms": req.symptoms,
        "mood": req.mood,
        "notes": req.notes,
        "bbt": req.bbt,
        "lh_test": req.lh_test,
        "cervical_mucus": req.cervical_mucus,
        "sexual_activity": req.sexual_activity,
    }
    notifications_changed = await has_self_log_reminder_notifications(
        session, family_id, req.member_id, EventType.cycle, {req.logged_on}
    ) and not await satisfied_cycle_days(session, {(req.member_id, req.logged_on)})
    # The receipt above is read first, so the replay of a write that already committed is
    # acknowledged rather than refused against the revision it made itself.
    try:
        entry = await log_cycle_day(
            session,
            family_id=family_id,
            member_id=req.member_id,
            logged_on=req.logged_on,
            payload=payload,
            principal=current.principal,
            expected_updated_at=req.expected_updated_at,
            exclude_from_processing=(
                req.exclude_from_processing
                if "exclude_from_processing" in req.model_fields_set
                else None
            ),
            replace_unreadable=req.replace_unreadable,
        )
    except CycleDayConflictError:
        raise _conflict() from None
    except CycleDayPrivateError:
        raise _private() from None
    except CycleDayUnreadableError:
        raise _unreadable() from None
    if reservation is not None:
        reservation.resource_id = entry.id
    await session.commit()
    await publish_change(redis, family_id, "cycle")
    if notifications_changed:
        await publish_change(redis, family_id, "notifications")
    return _out(entry, payload)


@router.patch("/cycle-logs", response_model=CycleLogOut)
async def patch_cycle(
    family_id: uuid.UUID,
    req: CycleLogPatch,
    _flag: CurrentUser = Depends(require_flag("cycle", action=PolicyAction("write"))),
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> CycleLogOut:
    """Partial update of one day. Only the fields present in the request body are written, so a
    caller that touches BBT alone can't wipe the day's flow and symptoms the way the POST
    whole-day upsert would. An explicitly-sent null clears that one field."""
    await get_member(session, family_id, req.member_id)
    patch = req.model_dump(
        exclude_unset=True, exclude={"member_id", "logged_on", "exclude_from_processing"}
    )
    notifications_changed = await has_self_log_reminder_notifications(
        session, family_id, req.member_id, EventType.cycle, {req.logged_on}
    ) and not await satisfied_cycle_days(session, {(req.member_id, req.logged_on)})
    try:
        entry, payload = await merge_cycle_day(
            session,
            family_id=family_id,
            member_id=req.member_id,
            logged_on=req.logged_on,
            patch=patch,
            principal=current.principal,
            exclude_from_processing=(
                req.exclude_from_processing
                if "exclude_from_processing" in req.model_fields_set
                else None
            ),
            expected_updated_at=(
                req.expected_updated_at
                if "expected_updated_at" in req.model_fields_set
                else UNCHECKED
            ),
        )
    except CycleDayConflictError:
        raise _conflict() from None
    except CycleDayPrivateError:
        raise _private() from None
    except CycleDayUnreadableError:
        raise _unreadable() from None
    await session.commit()
    await publish_change(redis, family_id, "cycle")
    if notifications_changed:
        await publish_change(redis, family_id, "notifications")
    return _out(entry, payload)


@router.post(
    "/intimacy-log",
    response_description="Original create result or previously committed acknowledgement",
    response_model=CycleLogOut | IdempotentReplayOut,
    status_code=status.HTTP_201_CREATED,
)
async def log_intimacy(
    family_id: uuid.UUID,
    req: IntimacyLogCreate,
    request: Request,
    _flag: CurrentUser = Depends(require_flag("intimacy_log", action=PolicyAction("write"))),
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
) -> CycleLogOut | JSONResponse:
    """Standalone intimacy log — NOT gated by the menstrual-cycle flag and with no period/
    fertility fields, so anyone can record sexual activity (protected/unprotected) without any
    cycle context. Merges into the day's cycle entry, preserving any existing period data."""
    # Per-(person, day) MERGE — replaying the same body is a no-op, but the receipt
    # stops a LATE replay overwriting a later correction.
    reservation = await reserve_idempotent(
        session,
        request,
        current.user.id,
        queue_endpoint("intimacy_log", family_id),
        subject={CycleLog.member_id: req.member_id},
    )
    if isinstance(reservation, JSONResponse):
        return reservation
    await get_member(session, family_id, req.member_id)
    notifications_changed = await has_self_log_reminder_notifications(
        session, family_id, req.member_id, EventType.cycle, {req.logged_on}
    ) and not await satisfied_cycle_days(session, {(req.member_id, req.logged_on)})
    try:
        entry, payload = await set_sexual_activity(
            session,
            family_id=family_id,
            member_id=req.member_id,
            logged_on=req.logged_on,
            activity=req.sexual_activity,
            principal=current.principal,
        )
    except CycleDayPrivateError:
        raise _private() from None
    except CycleDayUnreadableError:
        raise _unreadable() from None
    if reservation is not None:
        reservation.resource_id = entry.id
    await session.commit()
    await publish_change(redis, family_id, "cycle")
    if notifications_changed:
        await publish_change(redis, family_id, "notifications")
    return _out(entry, payload)


async def _require_history_flag(
    family_id: uuid.UUID,
    intimacy_only: bool = Query(default=False),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> CurrentUser:
    from app.services.feature_flags import PolicyAction, PolicyActor, require_target_policy

    await require_target_policy(
        session,
        PolicyActor(current.user.id),
        family_id,
        "intimacy_log" if intimacy_only else "cycle",
        PolicyAction("read"),
    )
    return current


@router.get("/cycle-logs", response_model=list[CycleLogOut])
async def get_cycle(
    family_id: uuid.UUID,
    member_id: uuid.UUID | None = Query(default=None),
    since: datetime.date | None = Query(default=None),
    until: datetime.date | None = Query(default=None),
    limit: int = Query(default=DEFAULT_LIST_LIMIT, ge=1, le=10000),
    intimacy_only: bool = Query(default=False),
    _flag: CurrentUser = Depends(_require_history_flag),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[CycleLogOut]:
    """Newest-first and bounded — every row is decrypted server-side, so the read is windowed
    (default two years) rather than reaching back over a whole history on every page load.
    `since` and `until` (both inclusive) set to one day read that day, however old it is."""
    if member_id is not None:
        await get_member(session, family_id, member_id, allow_missing=True)
    rows = await list_cycle_logs(
        session, family_id, member_id, current.principal, since=since, until=until, limit=limit
    )
    if intimacy_only:
        return [
            _out(e, {k: p.get(k) for k in ("sexual_activity", "unreadable")})
            for e, p in rows
            # A day that can't be opened may be one of them, so it is listed.
            if p.get("sexual_activity") in {"protected", "unprotected"} or p.get("unreadable")
        ]
    return [_out(e, p) for e, p in rows]


@router.delete("/cycle-logs/{entry_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_cycle(
    family_id: uuid.UUID,
    entry_id: uuid.UUID,
    expected_updated_at: datetime.datetime = Query(
        description="The `updated_at` of the day the person saw when they chose to delete it."
    ),
    _flag: CurrentUser = Depends(require_flag("cycle", action=PolicyAction("erase"))),
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    """Delete the day, and only the version named by ``expected_updated_at`` (else 409
    ``cycle_day_conflict``)."""
    # Without this family's keys a stored row is never deleted (428 ``vault_locked``).
    await require_keys_to_replace(session, family_id)
    # Under the lock every save takes, so a save can't slip in between the check and the delete.
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    entry = await session.get(CycleLog, entry_id, populate_existing=True)
    if entry is None or entry.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "cycle log not found")
    if not same_revision(entry.updated_at, expected_updated_at):
        raise _conflict("deleting")
    notifications_changed = await has_self_log_reminder_notifications(
        session, family_id, entry.member_id, EventType.cycle, {entry.logged_on}
    )
    await session.delete(entry)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.cycle_delete,
        family_id=family_id,
        resource=str(entry_id),
    )
    await session.commit()
    await publish_change(redis, family_id, "cycle")
    if notifications_changed:
        await publish_change(redis, family_id, "notifications")


async def _require_member(
    session: AsyncSession, family_id: uuid.UUID, member_id: uuid.UUID
) -> None:
    await get_member(session, family_id, member_id, detail="member not found")


async def _get_or_create_pref(
    session: AsyncSession, family_id: uuid.UUID, member_id: uuid.UUID
) -> CyclePreference:
    return await get_or_create_row(
        session, CyclePreference, "member_id", member_id=member_id, family_id=family_id
    )


@router.get("/cycle-preference", response_model=CyclePreferenceOut)
async def get_cycle_preference(
    family_id: uuid.UUID,
    member_id: uuid.UUID = Query(...),
    _flag: CurrentUser = Depends(require_flag("cycle")),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> CyclePreferenceOut:
    await _require_member(session, family_id, member_id)
    pref = await _get_or_create_pref(session, family_id, member_id)
    await session.commit()
    return CyclePreferenceOut.model_validate(pref)


@router.put("/cycle-preference", response_model=CyclePreferenceOut)
async def set_cycle_preference(
    family_id: uuid.UUID,
    req: CyclePreferenceUpdate,
    member_id: uuid.UUID = Query(...),
    _flag: CurrentUser = Depends(require_flag("cycle", action=PolicyAction("write"))),
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> CyclePreferenceOut:
    await _require_member(session, family_id, member_id)
    pref = await _get_or_create_pref(session, family_id, member_id)
    pref.expected_cycle_length = req.expected_cycle_length
    pref.expected_period_length = req.expected_period_length
    pref.suppresses_ovulation = req.suppresses_ovulation
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.cycle_preference_set,
        family_id=family_id,
        resource=str(member_id),
    )
    await session.commit()
    await publish_change(redis, family_id, "cycle")
    return CyclePreferenceOut.model_validate(pref)


@router.patch("/cycle-preference", response_model=CyclePreferenceOut)
async def patch_cycle_preference(
    family_id: uuid.UUID,
    req: CyclePreferencePatch,
    member_id: uuid.UUID = Query(...),
    _flag: CurrentUser = Depends(require_flag("cycle", action=PolicyAction("write"))),
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> CyclePreferenceOut:
    """Partial update — an unsent field keeps its stored value. PUT stays a whole-object replace
    where an omitted field clears the override."""
    await _require_member(session, family_id, member_id)
    pref = await _get_or_create_pref(session, family_id, member_id)
    for field, value in req.model_dump(exclude_unset=True).items():
        setattr(pref, field, value)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.cycle_preference_set,
        family_id=family_id,
        resource=str(member_id),
    )
    await session.commit()
    await publish_change(redis, family_id, "cycle")
    return CyclePreferenceOut.model_validate(pref)
