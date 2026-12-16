# app/api/inbound_senders.py
"""Email in — trusted senders (``/me/trusted-senders``) and the public confirmation link
(``/inbound/confirm-sender``, opened from an email on any device — web-only page, like /reset)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import JSONResponse

from app.api.legacy_capabilities import RETIRED_RESPONSES, legacy_link_retired
from app.db import get_session
from app.deps import CurrentUser, get_current_user, get_redis
from app.models.inbound_mail import TrustedSender
from app.schemas.inbound_mail import (
    TrustedSenderCreate,
    TrustedSenderOut,
)
from app.services.inbound_mail import senders
from app.services.inbound_mail.constants import MAX_TRUSTED_SENDERS

router = APIRouter(tags=["email-in"])


def _out(row: TrustedSender) -> TrustedSenderOut:
    return TrustedSenderOut(
        id=row.id,
        address=row.address,
        origin=row.origin.value,
        confirmed=row.confirmed_at is not None,
        created_at=row.created_at,
    )


@router.get("/me/trusted-senders", response_model=list[TrustedSenderOut])
async def list_trusted_senders(
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> list[TrustedSenderOut]:
    return [_out(r) for r in await senders.list_senders(session, current.user.id)]


@router.post("/me/trusted-senders", response_model=TrustedSenderOut, status_code=201)
async def add_trusted_sender(
    body: TrustedSenderCreate,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> TrustedSenderOut:
    try:
        row = await senders.add_own_sender(
            session, redis, user=current.user, address=body.address, principal=current.principal
        )
    except senders.SenderConflict as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "That address is already on your list."
        ) from exc
    except senders.SenderLimit as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"You can add up to {MAX_TRUSTED_SENDERS} trusted senders.",
        ) from exc
    await session.commit()
    senders.send_pending_confirmations(session)
    await session.refresh(row)
    return _out(row)


@router.delete("/me/trusted-senders/{sender_id}", status_code=204)
async def remove_trusted_sender(
    sender_id: uuid.UUID,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> Response:
    try:
        await senders.remove_sender(
            session, user_id=current.user.id, sender_id=sender_id, principal=current.principal
        )
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "sender not found") from exc
    await session.commit()
    return Response(status_code=204)


@router.post(
    "/inbound/confirm-sender",
    status_code=410,
    response_model=None,
    responses=RETIRED_RESPONSES,
    deprecated=True,
)
@router.post(
    "/inbound/confirm-sender/",
    status_code=410,
    response_model=None,
    responses=RETIRED_RESPONSES,
    deprecated=True,
)
async def confirm_trusted_sender() -> JSONResponse:
    """The retired raw-token confirmation; use POST
    /capabilities/sender_confirmation/confirm. The body is never read."""
    return legacy_link_retired()
