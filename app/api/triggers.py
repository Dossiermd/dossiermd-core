"""Trigger / pattern-finder endpoints + the daily check-in it consumes.

Three surfaces:
* ``GET .../condition-pack-catalog`` — the Tier-0 pack config the clients render from.
* ``GET/POST/DELETE .../daily-checkins`` — the ruthlessly-capped daily log (stress + toggles).
* ``GET .../members/{id}/trigger-analysis`` — runs the case-crossover engine server-side
  through the audited crypto boundary (like the hereditary-risk / physician-report paths) and
  returns FDR-corrected, tiered associations (or a "locked" progress state before N attacks).
"""

from __future__ import annotations

import datetime
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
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
    resolve_member_selector,
)
from app.models.audit import ActorType, AuditAction
from app.models.checkin import DailyCheckin
from app.models.family import FamilyMember
from app.models.stand_test import StandTest
from app.realtime import publish_change
from app.schemas import (
    DailyCheckinCreate,
    DailyCheckinOut,
    IdempotentReplayOut,
    OrthostaticSummaryOut,
    StandTestCreate,
    StandTestOut,
    TriggerAnalysisOut,
)
from app.security.boundary import open_family_cipher
from app.services.checkin import decrypt_checkin, log_checkin
from app.services.condition_pack_catalog import catalog_payload, get_pack
from app.services.idempotency import queue_endpoint, reserve_idempotent
from app.services.measurement import require_keys_to_replace
from app.services.members import get_member
from app.services.stand_test import (
    create_stand_test,
    decrypt_stand_test,
    orthostatic_deltas,
    orthostatic_summary,
)
from app.services.triggers import compute_triggers

router = APIRouter(prefix="/families/{family_id}", tags=["triggers"])

_DEFAULT_WINDOW_DAYS = 180
_MAX_WINDOW_DAYS = 730


@router.get("/condition-pack-catalog")
async def condition_pack_catalog(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_access),
) -> dict:
    """The condition-pack catalog (Tier-0 reference data) — clients render the check-in +
    surface each pack generically from this, never hardcoding a condition."""
    return catalog_payload()


async def _member_in_family(session: AsyncSession, family_id: uuid.UUID, member_id: uuid.UUID):
    member = await get_member(session, family_id, member_id)
    return member


@router.get("/members/{member_id}/trigger-analysis", response_model=TriggerAnalysisOut)
async def trigger_analysis(
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    pack: str = Query(..., description="Condition-pack key, e.g. 'migraine'"),
    days: int = Query(_DEFAULT_WINDOW_DAYS, ge=30, le=_MAX_WINDOW_DAYS),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
    resolved_member: FamilyMember | None = Depends(resolve_member_selector),
) -> TriggerAnalysisOut:
    """Case-crossover trigger analysis for one person over the last ``days`` days. Computed
    server-side through the audited boundary; returns tiered associations or a locked progress
    state. Read-only — nothing is written except the ``trigger_analysis`` audit row."""
    definition = get_pack(pack)
    if definition is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown condition pack")
    if resolved_member is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "family member not found")
    today = datetime.datetime.now(tz=datetime.UTC).date()
    start = today - datetime.timedelta(days=days - 1)
    async with open_family_cipher(
        session, family_id, current.principal, reason=f"trigger analysis ({pack})", for_write=False
    ) as cipher:
        result = await compute_triggers(
            session, family_id, member_id, cipher, definition, start=start, end=today
        )
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.trigger_analysis,
        family_id=family_id,
        resource=str(member_id),
        reason=pack,
    )
    await session.commit()
    return TriggerAnalysisOut(pack=pack, **result)


# --- Daily check-in CRUD ----------------------------------------------------


def _checkin_out(entry: DailyCheckin, data: dict) -> DailyCheckinOut:
    return DailyCheckinOut(
        id=entry.id,
        member_id=entry.member_id,
        logged_on=entry.logged_on,
        stress=data.get("stress"),
        toggles=data.get("toggles") or {},
        notes=data.get("notes"),
    )


@router.get("/daily-checkins", response_model=list[DailyCheckinOut])
async def list_checkins(
    family_id: uuid.UUID,
    member_id: uuid.UUID | None = Query(default=None),
    start: datetime.date | None = Query(default=None),
    end: datetime.date | None = Query(default=None),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[DailyCheckinOut]:
    if member_id is not None:
        await get_member(session, family_id, member_id, allow_missing=True)
    stmt = select(DailyCheckin).where(DailyCheckin.family_id == family_id)
    if member_id is not None:
        stmt = stmt.where(DailyCheckin.member_id == member_id)
    if start is not None:
        stmt = stmt.where(DailyCheckin.logged_on >= start)
    if end is not None:
        stmt = stmt.where(DailyCheckin.logged_on <= end)
    rows = list((await session.execute(stmt.order_by(DailyCheckin.logged_on.desc()))).scalars())
    if not rows:
        return []
    out: list[DailyCheckinOut] = []
    async with open_family_cipher(
        session, family_id, current.principal, reason="read check-ins", for_write=False
    ) as cipher:
        for entry in rows:
            out.append(_checkin_out(entry, decrypt_checkin(cipher, entry)))
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.checkin_read,
        family_id=family_id,
    )
    await session.commit()
    return out


@router.post(
    "/daily-checkins",
    response_description="Original create result or previously committed acknowledgement",
    response_model=DailyCheckinOut | IdempotentReplayOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_checkin(
    family_id: uuid.UUID,
    req: DailyCheckinCreate,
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
) -> DailyCheckinOut | JSONResponse:
    await _member_in_family(session, family_id, req.member_id)
    # `log_checkin` is a per-(person, day) UPSERT, so replaying the same body is already
    # a no-op — the receipt is still recorded so a LATE replay
    # never re-applies a stale queued body over an edit made on another device meanwhile.
    reservation = await reserve_idempotent(
        session, request, current.user.id, queue_endpoint("daily_checkin", family_id)
    )
    if isinstance(reservation, JSONResponse):
        return reservation
    entry = await log_checkin(
        session,
        family_id=family_id,
        member_id=req.member_id,
        logged_on=req.logged_on,
        stress=req.stress,
        toggles=req.toggles,
        notes=req.notes,
        principal=current.principal,
    )
    if reservation is not None:
        reservation.resource_id = entry.id
    await session.commit()
    await publish_change(redis, family_id, "checkins")
    return _checkin_out(
        entry,
        {
            "stress": req.stress,
            "toggles": {k: True for k, v in req.toggles.items() if v},
            "notes": req.notes,
        },
    )


@router.delete("/daily-checkins/{checkin_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_checkin(
    family_id: uuid.UUID,
    checkin_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    # Without this family's keys a stored row is never deleted (428 ``vault_locked``).
    await require_keys_to_replace(session, family_id)
    entry = await session.get(DailyCheckin, checkin_id)
    if entry is None or entry.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "check-in not found")
    await session.delete(entry)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.checkin_delete,
        family_id=family_id,
        resource=str(checkin_id),
    )
    await session.commit()
    await publish_change(redis, family_id, "checkins")


# --- Active-stand tests (POTS / dysautonomia) -------------------------------


def _stand_test_out(test: StandTest, data: dict) -> StandTestOut:
    deltas = orthostatic_deltas(data) if data else None
    return StandTestOut(
        id=test.id,
        member_id=test.member_id,
        taken_at=test.taken_at,
        supine_hr=data.get("supine_hr"),
        readings=data.get("readings") or [],
        symptoms=data.get("symptoms") or [],
        salt=bool(data.get("salt")),
        fluids=bool(data.get("fluids")),
        notes=data.get("notes"),
        peak_delta=int(deltas["peak"]) if deltas else None,
        sustained_delta=int(deltas["sustained"])
        if deltas and deltas["sustained"] is not None
        else None,
    )


@router.get("/stand-tests", response_model=list[StandTestOut])
async def list_stand_tests(
    family_id: uuid.UUID,
    member_id: uuid.UUID | None = Query(default=None),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[StandTestOut]:
    if member_id is not None:
        await get_member(session, family_id, member_id, allow_missing=True)
    stmt = select(StandTest).where(StandTest.family_id == family_id)
    if member_id is not None:
        stmt = stmt.where(StandTest.member_id == member_id)
    rows = list((await session.execute(stmt.order_by(StandTest.taken_at.desc()))).scalars())
    if not rows:
        return []
    out: list[StandTestOut] = []
    async with open_family_cipher(
        session, family_id, current.principal, reason="read stand tests", for_write=False
    ) as cipher:
        for t in rows:
            out.append(_stand_test_out(t, decrypt_stand_test(cipher, t)))
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.stand_test_read,
        family_id=family_id,
    )
    await session.commit()
    return out


@router.post(
    "/stand-tests",
    response_description="Original create result or previously committed acknowledgement",
    response_model=StandTestOut | IdempotentReplayOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_stand_test_endpoint(
    family_id: uuid.UUID,
    req: StandTestCreate,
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
) -> StandTestOut | JSONResponse:
    await _member_in_family(session, family_id, req.member_id)
    payload = {
        "supine_hr": req.supine_hr,
        "readings": [r.model_dump() for r in req.readings],
        "symptoms": req.symptoms,
        "salt": req.salt,
        "fluids": req.fluids,
        "notes": req.notes,
    }
    reservation = await reserve_idempotent(
        session, request, current.user.id, queue_endpoint("stand_test", family_id)
    )
    if isinstance(reservation, JSONResponse):
        return reservation
    test = await create_stand_test(
        session,
        family_id=family_id,
        member_id=req.member_id,
        taken_at=req.taken_at,
        payload=payload,
        principal=current.principal,
    )
    if reservation is not None:
        reservation.resource_id = test.id
    await session.commit()
    await publish_change(redis, family_id, "stand-tests")
    return _stand_test_out(test, payload)


@router.delete("/stand-tests/{test_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_stand_test(
    family_id: uuid.UUID,
    test_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    # Without this family's keys a stored row is never deleted (428 ``vault_locked``).
    await require_keys_to_replace(session, family_id)
    test = await session.get(StandTest, test_id)
    if test is None or test.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "stand test not found")
    await session.delete(test)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.stand_test_delete,
        family_id=family_id,
        resource=str(test_id),
    )
    await session.commit()
    await publish_change(redis, family_id, "stand-tests")


@router.get("/members/{member_id}/orthostatic-summary", response_model=OrthostaticSummaryOut)
async def orthostatic_summary_endpoint(
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> OrthostaticSummaryOut:
    """The POTS evidence pack: N stand tests, average/max/latest orthostatic HR rise, the
    fraction meeting the ≥30 bpm criterion, and a trend. Computed server-side through the
    audited boundary — it organises the person's measurements, it is NOT a diagnosis."""
    await _member_in_family(session, family_id, member_id)
    rows = list(
        (
            await session.execute(
                select(StandTest).where(
                    StandTest.family_id == family_id, StandTest.member_id == member_id
                )
            )
        ).scalars()
    )
    if not rows:
        return OrthostaticSummaryOut(count=0, threshold=30, trend=[])
    async with open_family_cipher(
        session, family_id, current.principal, reason="orthostatic summary", for_write=False
    ) as cipher:
        summary = orthostatic_summary(cipher, rows)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.stand_test_read,
        family_id=family_id,
        resource=str(member_id),
    )
    await session.commit()
    return OrthostaticSummaryOut(**summary)
