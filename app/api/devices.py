"""Signed-in devices: the Settings → Security sessions list + per-device sign-out.

User-scoped (``/me/devices``, like ``/me/api-tokens``) — a session registry is
account metadata, not family data, so there's no ``{family_id}`` in the path (the
demo write-deny sweep therefore needs the manual ``_SELF_SCOPED_WRITES`` entries in
the demo-mode tests). Revocation is enforced immediately on access requests,
refresh and SSE authentication; open streams re-check on heartbeats and user-scoped
``devices`` events. See app/models/device.py.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.db import get_session
from app.deps import CurrentUser, get_current_user, get_redis
from app.models.audit import ActorType, AuditAction
from app.models.device import UserDevice
from app.realtime import publish_user_change
from app.schemas import DeviceOut
from app.services.device_hold import require_settled_device
from app.services.retry_errors import SECURITY_HOLD_RESPONSES
from app.services.sessions import revoke_all, revoke_device_chains

router = APIRouter(prefix="/me/devices", tags=["devices"])


@router.get("", response_model=list[DeviceOut])
async def list_devices(
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> list[DeviceOut]:
    scope = [UserDevice.user_id == current.user.id, UserDevice.revoked_at.is_(None)]
    if current.user.is_demo:
        # The shared demo account: each visitor sees only its own anonymous device.
        scope.append(UserDevice.id == current.device_id)
    rows = (
        (
            await session.execute(
                select(UserDevice).where(*scope).order_by(UserDevice.last_seen_at.desc())
            )
        )
        .scalars()
        .all()
    )
    return [
        DeviceOut(
            id=d.id,
            label=d.label,
            platform=d.platform,
            os_name=d.os_name,
            browser_name=d.browser_name,
            created_at=d.created_at,
            last_seen_at=d.last_seen_at,
            last_ip=d.last_ip
            if d.ip_source in ("direct", "caddy", "app_platform", "tailnet")
            else None,
            ip_source=d.ip_source
            if d.ip_source in ("direct", "caddy", "app_platform", "tailnet")
            else "unavailable",
            current=d.id == current.device_id,
        )
        for d in rows
    ]


@router.post(
    "/revoke-all", status_code=status.HTTP_204_NO_CONTENT, responses=SECURITY_HOLD_RESPONSES
)
async def revoke_all_devices(
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    """Sign out EVERYWHERE: revoke every device row and bump ``token_version`` so all
    outstanding JWTs — including device-less legacy ones, and including the caller's —
    die immediately. The caller must sign in again (the UI says so before calling).
    A device signed in under an hour ago can't: it could be a stolen password's, signing the
    owner out before they can answer the new-sign-in alert."""
    await require_settled_device(session, current)
    from app.services.auth_links import auth_credential_epoch, invalidate_auth_links

    link_epoch = auth_credential_epoch(current.user)
    now = datetime.now(tz=UTC)
    await revoke_all(session, user_id=current.user.id, now=now, reason="sign_out_all")
    # A pending email change's link needs no session; end it too.
    from app.services.email_verification import discard_user_challenges

    await discard_user_challenges(session, current.user.id)
    # PATs deliberately survive; users revoke them in Settings.
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.device_revoke,
        reason="sign out everywhere",
    )
    await session.commit()
    await invalidate_auth_links(redis, email=current.user.email, credential_epoch=link_epoch)
    await publish_user_change(redis, current.user.id, "devices")


@router.post(
    "/{device_id}/revoke", status_code=status.HTTP_204_NO_CONTENT, responses=SECURITY_HOLD_RESPONSES
)
async def revoke_device(
    device_id: uuid.UUID,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    """Sign out ONE device (fine for the current one too — that's just logout). Signing out
    ANOTHER device needs a settled one, as for sign out everywhere."""
    if device_id != current.device_id:
        await require_settled_device(session, current)
    changed = await revoke_device_chains(
        session,
        user_id=current.user.id,
        device_id=device_id,
        now=datetime.now(tz=UTC),
        reason="device_revoke",
    )
    if changed:
        await record_audit(
            session,
            actor_type=ActorType.user,
            actor_id=str(current.user.id),
            action=AuditAction.device_revoke,
            resource=f"device:{device_id}",
        )
        await session.commit()
        await publish_user_change(redis, current.user.id, "devices")
