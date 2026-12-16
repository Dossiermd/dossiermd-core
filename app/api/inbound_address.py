# app/api/inbound_address.py
"""Email in — the login's personal forwarding address (``/me/inbound-address``).

User-scoped like /me/devices (no {family_id}); the demo write sweep therefore needs the
manual entry in the demo-mode tests."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import get_session
from app.deps import CurrentUser, get_current_user, get_redis
from app.models.user import User
from app.schemas.inbound_mail import (
    InboundAddressAction,
    InboundAddressOut,
    InboundProcessorPolicyOut,
)
from app.security.locks import acquire_family_crypto_lock
from app.services.inbound_mail.addresses import (
    NoWritableFamily,
    address_string,
    disable_address,
    enable_address,
    get_active_address,
    rotate_address,
    writable_family_id,
)
from app.services.inbound_mail.gate import inbound_eligibility
from app.services.inbound_mail.policy import processor_policy, processor_policy_digest
from app.services.inbound_mail.senders import seed_login_email, send_pending_confirmations

router = APIRouter(tags=["email-in"])


async def _out(session: AsyncSession, user: User) -> InboundAddressOut:
    s = get_settings()
    policy = processor_policy(s)
    row = await get_active_address(session, user.id)
    family_id = row.family_id if row else await writable_family_id(session, user.id)
    if family_id is not None:
        await acquire_family_crypto_lock(session, family_id, blocking=True)
    decision = (
        await inbound_eligibility(
            session, user_id=user.id, family_id=family_id, address_id=row.id if row else None
        )
        if family_id
        else None
    )
    allowed = bool(row and decision and decision.allowed)
    return InboundAddressOut(
        enabled=allowed,
        address=await address_string(row, s) if allowed and row else None,
        address_id=row.id if row else None,
        processor_disclosure=policy.disclosure if policy else None,
        processor_policy=InboundProcessorPolicyOut(
            **{
                key: getattr(policy, key)
                for key in (
                    "version",
                    "processor",
                    "processing_region",
                    "retention_days",
                    "disclosure",
                    "privacy_url",
                )
            },
            fingerprint=processor_policy_digest(policy),
        )
        if policy
        else None,
        setup_available=bool(decision and decision.setup_available),
        consent_required=not allowed,
        consent_current=allowed,
        attachments_scanned=bool(s.clamav_host),
    )


@router.get("/me/inbound-address", response_model=InboundAddressOut)
async def get_inbound_address(
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> InboundAddressOut:
    return await _out(session, current.user)


@router.post(
    "/me/inbound-address",
    response_model=InboundAddressOut,
    responses={
        409: {"description": "Current processor consent or address binding required"},
        422: {
            "description": "Invalid address action or processor consent",
            "content": {
                "application/json": {"schema": {"$ref": "#/components/schemas/HTTPValidationError"}}
            },
        },
    },
)
async def set_inbound_address(
    body: InboundAddressAction,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> InboundAddressOut:
    try:
        if body.action == "enable":
            await enable_address(
                session,
                user=current.user,
                principal=current.principal,
                processor_consent=body.processor_consent,
            )
            if session.info.pop("inbound_address_minted", False):
                await seed_login_email(
                    session, redis, user=current.user, principal=current.principal
                )
        elif body.action == "rotate":
            await rotate_address(
                session,
                user=current.user,
                principal=current.principal,
                processor_consent=body.processor_consent,
                previous_address_id=body.previous_address_id,
            )
        else:
            await disable_address(session, user_id=current.user.id, principal=current.principal)
    except NoWritableFamily as exc:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "Viewers can't receive forwarded email."
        ) from exc
    except LookupError as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Email in is off — turn it on first."
        ) from exc
    await session.commit()
    send_pending_confirmations(session)
    return await _out(session, current.user)
