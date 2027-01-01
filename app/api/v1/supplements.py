"""Supplement/medication regimen + intake log. The read
path excludes Tier-2 ("Keep private" — birth control/HRT/PrEP) items at the SQL layer via
``list_supplements(exclude_private=True)`` — see records.py for the same posture
on medical records.
"""

from __future__ import annotations

import datetime
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.supplement import get_supplement
from app.api.v1.state import get_v1_redis
from app.db import get_session
from app.deps import ApiCaller, refresh_api_caller, require_scope
from app.models.supplement import Supplement, SupplementIntake
from app.realtime import publish_change
from app.schemas import (
    SupplementIntakeCreate,
    SupplementIntakeOut,
    SupplementOutBase,
)
from app.schemas import SupplementOut as SupplementWithSupplyOut
from app.security.locks import acquire_family_crypto_lock, acquire_family_crypto_read_lock
from app.services.feature_flags import PolicyAction, PolicyActor, require_target_policy
from app.services.idempotency import Replayed, queue_endpoint, reserve
from app.services.members import get_member
from app.services.private_egress import source_predicate
from app.services.supplement import account_day, intake_day, list_supplements, log_intake

router = APIRouter(tags=["v1-supplements"])


# The public response model: every internal SupplementOut field except `supply`. It keeps the
# component NAME `SupplementOut` so the reviewed PAT contract digests stay byte-identical
# (devdocs/api/pat-v1.reviewed.json); FastAPI drops the internal model's `supply` key when
# it validates the rows into this one, so the key is absent, not null.
class SupplementOut(SupplementOutBase):
    pass


def _now() -> datetime.datetime:
    return datetime.datetime.now(tz=datetime.UTC)


async def _require_regimen_policy(
    session: AsyncSession, caller: ApiCaller, kind: str | None, *, write: bool
) -> None:
    # An unfiltered response promises both kinds; never silently return a partial regimen.
    for requested_kind in ("supplement", "medication") if kind is None else (kind,):
        feature = {"supplement": "supplements", "medication": "medications"}.get(requested_kind)
        if feature is None:
            raise HTTPException(404, "feature not available")
        await require_target_policy(
            session,
            PolicyActor(caller.user.id),
            caller.family_id,
            feature,
            PolicyAction("write" if write else "read"),
        )


@router.get("/supplements", response_model=list[SupplementOut])
async def list_supplements_v1(
    request: Request,
    member_id: uuid.UUID | None = Query(default=None),
    include_inactive: bool = Query(default=False),
    kind: str | None = Query(default=None),
    caller: ApiCaller = Depends(require_scope("supplements:read")),
    session: AsyncSession = Depends(get_session),
) -> list[SupplementWithSupplyOut]:
    await acquire_family_crypto_read_lock(session, caller.family_id)
    caller = await refresh_api_caller(
        session, caller, request.headers.get("authorization", ""), scope="supplements:read"
    )
    await _require_regimen_policy(session, caller, kind, write=False)
    if member_id is not None:
        await get_member(session, caller.family_id, member_id, allow_missing=True)
    return await list_supplements(
        session,
        caller.family_id,
        member_id,
        include_inactive,
        caller.principal,
        account_day(caller.user.timezone, _now()),
        kind=kind,
        exclude_private=True,
        read_only=True,
        include_supply=False,  # the public API does not carry supply
    )


async def _replayed_intake(
    session: AsyncSession,
    family_id: uuid.UUID,
    supplement_id: uuid.UUID,
    intake_id: uuid.UUID,
) -> SupplementIntakeOut:
    """The dose a repeated ``Idempotency-Key`` already logged, with no decryption: a write-only
    token never reads stored text back, so ``dose`` is null whatever the first request said.
    The app's log shares the receipts, so the key may name a dose of another item, even a "Keep
    private" one: that is refused without saying which."""
    intake = await session.get(SupplementIntake, intake_id, populate_existing=True)
    if intake is None or intake.family_id != family_id or intake.supplement_id != supplement_id:
        raise HTTPException(409, "Idempotency-Key already used for another or a removed dose")
    return SupplementIntakeOut.model_validate(intake)


@router.post(
    "/supplements/{supplement_id}/log",
    response_model=SupplementIntakeOut,
    status_code=201,
)
async def log_supplement_v1(
    request: Request,
    supplement_id: uuid.UUID,
    req: SupplementIntakeCreate,
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        description=(
            "Optional key (a UUID) naming this dose; sending the same key again logs nothing "
            "more and answers with the first dose, with `dose` null."
        ),
    ),
    caller: ApiCaller = Depends(require_scope("supplements:write")),
    session: AsyncSession = Depends(get_session),
) -> SupplementIntakeOut:
    await acquire_family_crypto_lock(session, caller.family_id, blocking=True)
    caller = await refresh_api_caller(
        session, caller, request.headers.get("authorization", ""), scope="supplements:write"
    )
    # Read only the stored discriminator before admitting the encrypted regimen row. A
    # "Keep private" item is not found here, exactly as the list above never shows it.
    kind = await session.scalar(
        select(Supplement.kind).where(
            Supplement.id == supplement_id,
            Supplement.family_id == caller.family_id,
            source_predicate("supplements", family_id=caller.family_id),
        )
    )
    if kind is None:
        raise HTTPException(404, "supplement not found")
    await _require_regimen_policy(session, caller, kind, write=True)
    reservation = await reserve(
        session, request, caller.user.id, queue_endpoint("supplement_intake", caller.family_id)
    )
    may_read = caller.has_scope("supplements:read")
    if isinstance(reservation, Replayed):
        out = await _replayed_intake(
            session, caller.family_id, supplement_id, reservation.resource_id
        )
        if not may_read:  # the app may have changed the dose since: only what was sent
            out.status, out.taken_at, out.source = req.status, req.taken_at, req.source
        return out
    supp = await get_supplement(session, caller.family_id, supplement_id)
    # No `taken_on`: dated like the app's log.
    taken_on = req.taken_on or intake_day(
        supp, req.taken_at, now=_now(), account_tz=caller.user.timezone
    )
    intake = await log_intake(
        session,
        supp=supp,
        taken_on=taken_on,
        source=req.source,
        principal=caller.principal,
        taken_at=req.taken_at,
        dose=req.dose,
        status=req.status,
        reminder_time=req.reminder_time if req.reminder_on in (None, taken_on) else None,
        # A write-only token changes no stored entry and is shown none, only that there is one.
        add_only=not may_read,
    )
    if reservation is not None:
        reservation.resource_id = intake.id
    await session.commit()
    redis = get_v1_redis()
    await publish_change(redis, caller.family_id, "supplements")
    await publish_change(redis, caller.family_id, "notifications")
    out = SupplementIntakeOut.model_validate(intake)
    out.dose = (req.dose or "").strip() or None
    return out
