"""Release upload authentication reads before admission; reload authority before writes."""

from __future__ import annotations

import datetime
import uuid
from dataclasses import dataclass

from fastapi import HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import rollback_keeping_key_unwraps
from app.deps import (
    CurrentUser,
    get_active_device,
    recheck_current_session,
    require_family_member,
    session_refused,
    user_can_write,
    user_is_member,
)
from app.models.api_key import PersonalAccessToken
from app.models.device import UserDevice
from app.models.user import User
from app.security.principal import Principal
from app.services.api_key import resolve_token
from app.services.api_scopes import downscope_to_read
from app.services.members import get_member


@dataclass(frozen=True)
class UploadAuthority:
    user_id: uuid.UUID
    token_version: int
    device_id: uuid.UUID | None
    device_epoch: int | None
    session_id: uuid.UUID | None
    token_id: uuid.UUID | None
    family_id: uuid.UUID
    member_id: uuid.UUID
    pat_last_used_at: datetime.datetime | None = None


async def release_upload_authority(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
) -> UploadAuthority:
    """Snapshot only scalars, discarding dependency-staged work before a parser wait. The log
    entry of the family key opened to check the person is kept, however the upload ends."""
    token_id = getattr(request.state, "api_key_id", None)
    last_used = None
    if token_id is not None:
        # PAT resolution may have won the Redis last-used marker and dirtied this row.
        # Capture that value without flushing it before the dependency rollback.
        with session.no_autoflush:
            token = await session.get(PersonalAccessToken, token_id)
            if token is not None:
                last_used = token.last_used_at
    authority = UploadAuthority(
        user_id=current.user_id,
        token_version=current.token_version,
        device_id=current.device_id,
        device_epoch=current.device_epoch,
        session_id=current.session_id,
        token_id=token_id,
        family_id=family_id,
        member_id=member_id,
        pat_last_used_at=last_used,
    )
    await rollback_keeping_key_unwraps(session)
    if session.in_transaction():
        raise RuntimeError("upload dependency transaction was not released")
    return authority


def _utc(value: datetime.datetime) -> datetime.datetime:
    return value.replace(tzinfo=datetime.UTC) if value.tzinfo is None else value


async def recheck_upload_authority(
    session: AsyncSession, request: Request, authority: UploadAuthority
) -> CurrentUser:
    """Recheck under the existing family lock, without repeating rate/usage admission."""
    if authority.token_id is None:
        current = await recheck_session_upload_authority(session, authority)
    else:
        await session.get(PersonalAccessToken, authority.token_id, populate_existing=True)
        scheme, _, raw_token = request.headers.get("authorization", "").partition(" ")
        token = await resolve_token(session, raw_token) if scheme.lower() == "bearer" else None
        invalid = "invalid, expired, or revoked API token"
        if (
            token is None
            or token.id != authority.token_id
            or token.user_id != authority.user_id
            or token.family_id != authority.family_id
        ):
            raise HTTPException(401, invalid)
        user = await session.get(User, authority.user_id, populate_existing=True)
        if user is None or not user.is_active or user.is_demo:
            raise HTTPException(401, invalid)
        if not await user_is_member(session, user.id, authority.family_id):
            raise HTTPException(403, "token owner is no longer in this family")
        scopes = set(token.scopes or [])
        if token.read_only or not await user_can_write(session, user.id, authority.family_id):
            scopes = downscope_to_read(scopes)
        if "documents:write" not in scopes:
            raise HTTPException(403, "this token lacks the 'documents:write' scope")
        current = CurrentUser(user, Principal.user(str(user.id)))
        captured = authority.pat_last_used_at
        if captured is not None and (
            token.last_used_at is None or _utc(captured) > _utc(token.last_used_at)
        ):
            token.last_used_at = captured
    # Finish target validation before flushing the restored PAT last-used value.
    with session.no_autoflush:
        await get_member(session, authority.family_id, authority.member_id)
    return current


async def recheck_session_upload_authority(
    session: AsyncSession, authority: UploadAuthority
) -> CurrentUser:
    """Session-only imports share the session fence without document PAT scopes."""
    if authority.token_id is not None:
        raise HTTPException(401, "session authentication required")
    user = await session.get(User, authority.user_id, populate_existing=True)
    if user is None or not user.is_active or user.token_version != authority.token_version:
        raise session_refused("revoked", "session expired, please sign in again")
    if user.is_demo:
        raise HTTPException(403, "the demo account is read-only")
    if authority.device_id is not None:
        await session.get(UserDevice, authority.device_id, populate_existing=True)
        await get_active_device(session, authority.user_id, authority.device_id)
    current = CurrentUser(
        user,
        Principal.user(str(user.id)),
        device_id=authority.device_id,
        device_epoch=authority.device_epoch,
        session_id=authority.session_id,
    )
    # The device alone is not enough: signing in again on it makes it active for a new session.
    await recheck_current_session(session, current)
    await require_family_member(authority.family_id, current, session)
    await get_member(session, authority.family_id, authority.member_id)
    return current
