"""Caregiver overview endpoint — a per-member health pulse for "the people I care for".

Read-only aggregation (see ``app/services/caregiver.py``): overdue/upcoming appointments,
recent abnormal/critical lab flags, and supplement adherence per family member. Opens the
crypto boundary once (for the Tier-1 lab flags), so it commits the resulting audit rows.
Gated by the ``caregiver`` feature flag; readable by any family member incl. viewers.
"""

from __future__ import annotations

import datetime
import uuid

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import CurrentUser, require_family_access, require_flag
from app.schemas import CaregiverOverviewOut
from app.services.caregiver import caregiver_overview

router = APIRouter(prefix="/families/{family_id}", tags=["caregiver"])


@router.get("/caregiver/overview", response_model=CaregiverOverviewOut)
async def get_caregiver_overview(
    family_id: uuid.UUID,
    _flag: CurrentUser = Depends(require_flag("caregiver")),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> CaregiverOverviewOut:
    overview = await caregiver_overview(
        session,
        family_id,
        current.principal,
        today=datetime.datetime.now(tz=datetime.UTC).date(),
        caller_user_id=current.user.id,
    )
    # The service opened the crypto boundary (lab flags) → persist its audit rows.
    await session.commit()
    return overview
