"""The rows behind mailed "this wasn't me" links. ``account_rescue`` redeems them.

Apart from that module because ``email_outbox`` needs these, and most account services import
``email_outbox``.
"""

from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.account_rescue import AccountRescueLink
from app.models.user import User
from app.services.email import web_base_url
from app.services.share_link import hash_token

RESCUE_TTL_HOURS = 72

RescuePurpose = Literal["email_change", "new_device", "reset_hold"]


async def issue_rescue_link(
    session: AsyncSession, user: User, purpose: RescuePurpose, restore_email: str | None = None
) -> AccountRescueLink:
    """Stage one link that nobody can open yet: its token is made when the mail that carries
    it leaves (``renew_rescue_token``). Caller commits."""
    now = datetime.now(UTC)
    link = AccountRescueLink(
        user_id=user.id,
        purpose=purpose,
        token_hash=hash_token(secrets.token_urlsafe(32)),
        restore_email=restore_email,
        expires_at=now + timedelta(hours=RESCUE_TTL_HOURS),
        created_at=now,
    )
    session.add(link)
    await session.flush()
    return link


async def renew_rescue_token(session: AsyncSession, link_id: UUID) -> str | None:
    """A new raw token for a live link, for the one mail about to leave; the token before it
    stops working. The link's hours start again, because the mail names them. None when the link
    was spent or has expired. Caller commits."""
    token, now = secrets.token_urlsafe(32), datetime.now(UTC)
    result = await session.execute(
        update(AccountRescueLink)
        .where(
            AccountRescueLink.id == link_id,
            AccountRescueLink.consumed_at.is_(None),
            AccountRescueLink.expires_at > now,
        )
        .values(token_hash=hash_token(token), expires_at=now + timedelta(hours=RESCUE_TTL_HOURS))
    )
    return token if result.rowcount else None  # type: ignore[attr-defined]


def rescue_url(token: str) -> str:
    """A fragment, never a query string: it stays out of server logs and Referer headers."""
    return f"{web_base_url()}/secure-account#token={token}"
