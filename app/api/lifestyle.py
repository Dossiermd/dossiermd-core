"""Lifestyle: per-person social history (smoking / alcohol / substance use) and
body-weight goals.

Social history is one lazily-created row per person; the whole substance payload is
Tier-1 (encrypted through the audited boundary — reads are audited like record reads).
The drug-use fields never leave via any report/share egress (see
``report_share.assemble_report``). Weight goals are Tier-0 (the ``MetricRange``
"thresholds aren't PHI" precedent) and adults-only — children get growth percentiles,
never weight-loss targets.
"""

from __future__ import annotations

import datetime
import json
import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.db import get_session
from app.deps import CurrentUser, get_redis, require_family_access, require_family_member
from app.models.audit import ActorType, AuditAction
from app.models.family import FamilyMember
from app.models.lifestyle import SocialHistory, WeightGoal
from app.realtime import publish_change
from app.schemas import SocialHistoryOut, SocialHistoryUpdate, WeightGoalOut, WeightGoalUpdate
from app.security.boundary import open_family_cipher
from app.security.locks import acquire_family_crypto_lock
from app.services.members import get_member

router = APIRouter(prefix="/families/{family_id}", tags=["lifestyle"])

# Weight goals are for adults: children get growth percentiles, never weight targets.
ADULT_AGE = 18


async def _get_member(
    session: AsyncSession, family_id: uuid.UUID, member_id: uuid.UUID
) -> FamilyMember:
    member = await get_member(session, family_id, member_id)
    return member


def _member_age(member: FamilyMember) -> int | None:
    today = datetime.date.today()
    if member.birth_date:
        years = today.year - member.birth_date.year
        if (today.month, today.day) < (member.birth_date.month, member.birth_date.day):
            years -= 1
        return years
    if member.birth_year:
        return today.year - member.birth_year
    return None


# --- social history -------------------------------------------------------------------


def _social_out(
    member_id: uuid.UUID, payload: dict[str, object], updated_at: datetime.datetime | None
) -> SocialHistoryOut:
    quit = payload.get("smoking_quit_date")
    return SocialHistoryOut(
        member_id=member_id,
        smoking_status=payload.get("smoking_status"),
        smoking_quit_date=datetime.date.fromisoformat(quit) if quit else None,
        cigarettes_per_day=payload.get("cigarettes_per_day"),
        smoking_years=payload.get("smoking_years"),
        alcohol_units_per_week=payload.get("alcohol_units_per_week"),
        alcohol_notes=payload.get("alcohol_notes"),
        drug_use_notes=payload.get("drug_use_notes"),
        updated_at=updated_at,
    )


@router.get("/members/{member_id}/social-history", response_model=SocialHistoryOut)
async def get_social_history(
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> SocialHistoryOut:
    await _get_member(session, family_id, member_id)
    row = (
        await session.execute(
            select(SocialHistory).where(
                SocialHistory.family_id == family_id, SocialHistory.member_id == member_id
            )
        )
    ).scalar_one_or_none()
    if row is None:
        return SocialHistoryOut(member_id=member_id)
    async with open_family_cipher(
        session, family_id, current.principal, reason="read social history", for_write=False
    ) as cipher:
        payload = json.loads(
            cipher.decrypt_str(
                row.payload_ciphertext, context=row.aad_context("payload_ciphertext")
            )
        )
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.social_history_read,
        family_id=family_id,
        resource=str(member_id),
    )
    await session.commit()
    return _social_out(member_id, payload, row.updated_at)


@router.put("/members/{member_id}/social-history", response_model=SocialHistoryOut)
async def put_social_history(
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    req: SocialHistoryUpdate,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> SocialHistoryOut:
    """Full-replace save (a null clears that field) — one row per person, lazily
    created. The payload is a single encrypted JSON blob, AAD-bound to the row."""
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    await _get_member(session, family_id, member_id)
    payload = {
        "smoking_status": req.smoking_status,
        "smoking_quit_date": req.smoking_quit_date.isoformat() if req.smoking_quit_date else None,
        "cigarettes_per_day": req.cigarettes_per_day,
        "smoking_years": req.smoking_years,
        "alcohol_units_per_week": req.alcohol_units_per_week,
        "alcohol_notes": (req.alcohol_notes or "").strip() or None,
        "drug_use_notes": (req.drug_use_notes or "").strip() or None,
    }
    row = (
        await session.execute(
            select(SocialHistory).where(
                SocialHistory.family_id == family_id, SocialHistory.member_id == member_id
            )
        )
    ).scalar_one_or_none()
    if row is None:
        row = SocialHistory(family_id=family_id, member_id=member_id, payload_ciphertext=b"")
        session.add(row)
        await session.flush()  # assign the id the AAD binds to
    async with open_family_cipher(
        session, family_id, current.principal, reason="update social history"
    ) as cipher:
        row.payload_ciphertext = cipher.encrypt_str(
            json.dumps(payload), context=row.aad_context("payload_ciphertext")
        )
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.social_history_update,
        family_id=family_id,
        resource=str(member_id),
    )
    await session.commit()
    # updated_at is a server default — a fresh row hasn't loaded it, and touching an
    # unloaded attribute after commit lazy-loads outside the greenlet (MissingGreenlet).
    await session.refresh(row)
    await publish_change(redis, family_id, "social-history")
    return _social_out(member_id, payload, row.updated_at)


# --- weight goals -----------------------------------------------------------------------


def _goal_out(g: WeightGoal) -> WeightGoalOut:
    return WeightGoalOut(
        member_id=g.member_id,
        target_value=g.target_value,
        unit=g.unit,  # type: ignore[arg-type]
        start_value=g.start_value,
        start_date=g.start_date,
        target_date=g.target_date,
        active=g.active,
        updated_at=g.updated_at,
    )


@router.get("/members/{member_id}/weight-goal", response_model=WeightGoalOut | None)
async def get_weight_goal(
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> WeightGoalOut | None:
    await _get_member(session, family_id, member_id)
    g = (
        await session.execute(
            select(WeightGoal).where(
                WeightGoal.family_id == family_id, WeightGoal.member_id == member_id
            )
        )
    ).scalar_one_or_none()
    return _goal_out(g) if g else None


@router.put("/members/{member_id}/weight-goal", response_model=WeightGoalOut)
async def put_weight_goal(
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    req: WeightGoalUpdate,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> WeightGoalOut:
    member = await _get_member(session, family_id, member_id)
    age = _member_age(member)
    if age is not None and age < ADULT_AGE:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "Weight goals aren't offered for children — growth percentiles track a "
            "child's weight in context instead.",
        )
    g = (
        await session.execute(
            select(WeightGoal).where(
                WeightGoal.family_id == family_id, WeightGoal.member_id == member_id
            )
        )
    ).scalar_one_or_none()
    if g is None:
        g = WeightGoal(family_id=family_id, member_id=member_id, target_value=req.target_value)
        session.add(g)
    g.target_value = req.target_value
    g.unit = req.unit
    g.start_value = req.start_value
    g.start_date = req.start_date
    g.target_date = req.target_date
    g.active = req.active
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.weight_goal_update,
        family_id=family_id,
        resource=str(member_id),
    )
    await session.commit()
    await session.refresh(g)  # server-default updated_at (see social-history PUT)
    await publish_change(redis, family_id, "weight-goals")
    return _goal_out(g)


@router.delete("/members/{member_id}/weight-goal", status_code=status.HTTP_204_NO_CONTENT)
async def delete_weight_goal(
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    await _get_member(session, family_id, member_id)
    g = (
        await session.execute(
            select(WeightGoal).where(
                WeightGoal.family_id == family_id, WeightGoal.member_id == member_id
            )
        )
    ).scalar_one_or_none()
    if g is not None:
        await session.delete(g)
        await record_audit(
            session,
            actor_type=ActorType.user,
            actor_id=str(current.user.id),
            action=AuditAction.weight_goal_delete,
            family_id=family_id,
            resource=str(member_id),
        )
        await session.commit()
        await publish_change(redis, family_id, "weight-goals")
