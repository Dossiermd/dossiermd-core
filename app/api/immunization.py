"""Immunisation tracking endpoints: record/list/delete administered vaccine doses.

vaccine_code/dose/given_on are Tier-0 (due/overdue computed client-side from the static schedule
catalog + the member's DOB); brand/lot/provider/site/notes are Tier-1, encrypted through the
boundary.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.db import get_session
from app.deps import (
    CurrentUser,
    get_redis,
    require_family_access,
    require_family_member,
    require_flag,
)
from app.models.audit import ActorType, AuditAction
from app.models.immunization import Immunization
from app.realtime import publish_change
from app.schemas import ImmunizationCreate, ImmunizationOut
from app.security.boundary import open_family_cipher
from app.services.feature_flags import PolicyAction
from app.services.idempotency import Replayed, form_endpoint, reserve
from app.services.immunization import (
    create_immunization,
    decrypt_immunization,
    list_immunizations,
)
from app.services.measurement import require_keys_to_replace
from app.services.members import get_member

router = APIRouter(prefix="/families/{family_id}", tags=["immunizations"])


def _out(imm: Immunization, payload: dict) -> ImmunizationOut:
    return ImmunizationOut(
        id=imm.id,
        member_id=imm.member_id,
        vaccine_code=imm.vaccine_code,
        dose_number=imm.dose_number,
        given_on=imm.given_on,
        brand=payload.get("brand"),
        lot=payload.get("lot"),
        provider=payload.get("provider"),
        site=payload.get("site"),
        notes=payload.get("notes"),
    )


@router.post(
    "/immunizations",
    response_description="Original create result or previously committed acknowledgement",
    response_model=ImmunizationOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_imm(
    family_id: uuid.UUID,
    req: ImmunizationCreate,
    request: Request,
    _flag: CurrentUser = Depends(require_flag("immunizations", action=PolicyAction("write"))),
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
) -> ImmunizationOut:
    await get_member(session, family_id, req.member_id)
    # A form's retry after a lost response answers with the dose the first attempt
    # recorded, instead of a second one that reads as an extra dose in the schedule.
    reservation = await reserve(
        session,
        request,
        current.user.id,
        form_endpoint("immunization", family_id),
        resource=Immunization,
        subject={Immunization.member_id: req.member_id},
    )
    if isinstance(reservation, Replayed):
        replayed = await session.get(Immunization, reservation.resource_id)
        if replayed is None or replayed.family_id != family_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "immunization not found")
        async with open_family_cipher(
            session, family_id, current.principal, reason="read immunizations"
        ) as cipher:
            return _out(replayed, decrypt_immunization(cipher, replayed))
    payload = {
        "brand": req.brand,
        "lot": req.lot,
        "provider": req.provider,
        "site": req.site,
        "notes": req.notes,
    }
    imm = await create_immunization(
        session,
        family_id=family_id,
        member_id=req.member_id,
        vaccine_code=req.vaccine_code,
        dose_number=req.dose_number,
        given_on=req.given_on,
        payload=payload,
        principal=current.principal,
    )
    if reservation is not None:
        reservation.resource_id = imm.id
    await session.commit()
    await publish_change(redis, family_id, "immunizations")
    return _out(imm, payload)


@router.get("/immunizations", response_model=list[ImmunizationOut])
async def get_imms(
    family_id: uuid.UUID,
    member_id: uuid.UUID | None = Query(default=None),
    _flag: CurrentUser = Depends(require_flag("immunizations")),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[ImmunizationOut]:
    if member_id is not None:
        await get_member(session, family_id, member_id, allow_missing=True)
    rows = await list_immunizations(session, family_id, member_id, current.principal)
    return [_out(imm, payload) for imm, payload in rows]


@router.delete("/immunizations/{imm_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_imm(
    family_id: uuid.UUID,
    imm_id: uuid.UUID,
    _flag: CurrentUser = Depends(require_flag("immunizations", action=PolicyAction("erase"))),
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    # Without this family's keys a stored row is never deleted (428 ``vault_locked``).
    await require_keys_to_replace(session, family_id)
    imm = await session.get(Immunization, imm_id)
    if imm is None or imm.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "immunization not found")
    await session.delete(imm)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.immunization_delete,
        family_id=family_id,
        resource=str(imm_id),
    )
    await session.commit()
    await publish_change(redis, family_id, "immunizations")
