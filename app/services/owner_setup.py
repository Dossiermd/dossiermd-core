"""The one-time setup link that creates a new installation's first owner.

``python -m app.cli bootstrap-owner`` issues it while no account owns a family. The link opens
the web app's sign-up form, which works with it even while ``DM_SIGNUP_MODE=invite`` closes
sign-up. It is the operator's deliberate act, never "the first visitor becomes owner".

``owner_setup`` in ``instance_settings`` holds the one live link as ``{"digest", "expires_at"}``:
only the SHA-256 of the raw token is stored, and a new link replaces the old one. The account's
sign-up finish deletes the row in its own transaction, under a row lock, so a link creates at
most one account; it is refused once it has expired or once any owner exists.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from typing import Any

from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.models.audit import ActorType, AuditAction
from app.models.family import Membership, Role
from app.models.instance_setting import InstanceSetting

SETUP_KEY = "owner_setup"
SETUP_SECONDS = 3600
SETUP_INVALID = {
    "code": "owner_setup_invalid",
    "message": "This setup link has expired or was already used. Ask for a new one.",
}


class OwnerExistsError(Exception):
    """An account already owns a family: the first owner exists."""


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _live(value: Any, digest: str, now: datetime) -> bool:
    if not isinstance(value, dict):
        return False
    stored, expires = value.get("digest"), value.get("expires_at")
    if not isinstance(stored, str) or not isinstance(expires, str):
        return False
    try:
        live = datetime.fromisoformat(expires) > now
    except ValueError:
        return False
    return live and hmac.compare_digest(stored, digest)


async def owner_exists(session: AsyncSession) -> bool:
    return (
        await session.scalar(
            select(Membership.user_id).where(Membership.role == Role.owner).limit(1)
        )
    ) is not None


async def issue(session: AsyncSession, *, now: datetime | None = None) -> str:
    """A new raw setup token, replacing any earlier link. The caller commits."""
    if await owner_exists(session):
        raise OwnerExistsError
    now = now or datetime.now(UTC)
    raw = secrets.token_urlsafe(32)
    value = {
        "digest": _digest(raw),
        "expires_at": (now + timedelta(seconds=SETUP_SECONDS)).isoformat(),
    }
    row = await session.get(InstanceSetting, SETUP_KEY, with_for_update=True)
    if row is None:
        session.add(InstanceSetting(key=SETUP_KEY, value=value, updated_by="owner-setup"))
    else:
        row.value = value
    await record_audit(
        session,
        actor_type=ActorType.system,
        actor_id="operator-cli",
        action=AuditAction.owner_setup_issue,
    )
    await session.flush()
    return raw


async def check(session: AsyncSession, token: str) -> str:
    """The digest a sign-up start carries to its finish. Refuses an expired or unknown link,
    and any link once an owner exists."""
    digest = _digest(token)
    row = await session.get(InstanceSetting, SETUP_KEY)
    if (
        row is None
        or not _live(row.value, digest, datetime.now(UTC))
        or await owner_exists(session)
    ):
        raise HTTPException(HTTPStatus.BAD_REQUEST, SETUP_INVALID)
    return digest


async def consume(session: AsyncSession, digest: str, *, user_id: str) -> None:
    """Spend the link in the caller's transaction, which creates the owner. The caller commits."""
    row = (
        await session.execute(
            select(InstanceSetting)
            .where(InstanceSetting.key == SETUP_KEY)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if (
        row is None
        or not _live(row.value, digest, datetime.now(UTC))
        or await owner_exists(session)
    ):
        raise HTTPException(HTTPStatus.BAD_REQUEST, SETUP_INVALID)
    await session.execute(delete(InstanceSetting).where(InstanceSetting.key == SETUP_KEY))
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=user_id,
        action=AuditAction.owner_setup_use,
    )
