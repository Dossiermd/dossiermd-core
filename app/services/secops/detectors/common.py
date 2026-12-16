"""Reads several detectors share. Every event read here honours the current `key_id`."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.secops import SecopsEvent, SecopsUnwrapHourly
from app.services.secops import pseudonym
from app.services.secops.detectors import Window
from app.services.secops.signals import SIGNALS, SignalKind

_LOGIN_SUCCESS = SignalKind.LOGIN_SUCCESS.value
_AUDIT_BUCKET_S = 60
# Each proves the account. A failed attempt must not, or an attacker seeds a network to use later.
ACCOUNT_NETWORK_KINDS = (_LOGIN_SUCCESS, SignalKind.SESSION_NETWORK_CHANGE.value)


@dataclass(frozen=True)
class LoginRow:
    user_id: UUID
    network_hash: bytes | None
    coarse_hash: bytes | None
    first_seen_at: datetime
    last_seen_at: datetime


@dataclass(frozen=True)
class UnwrapRow:
    hour: datetime
    actor_type: str
    actor_id: str
    scope_ref: str
    requests: int


def _bucket_seconds(kind: str) -> int:
    known = SignalKind._value2member_map_.get(kind)
    return _AUDIT_BUCKET_S if known is None else SIGNALS[SignalKind(kind)].bucket_seconds


def in_window(window: Window, kinds: Sequence[str]) -> tuple[ColumnElement[bool], ...]:
    """Rows of `kinds` that overlap the window. A row's bucket can start a whole bucket early."""
    reach = timedelta(seconds=max(_bucket_seconds(kind) for kind in kinds))
    return (
        SecopsEvent.kind.in_(kinds),
        SecopsEvent.bucket >= window.start - reach,
        SecopsEvent.last_seen_at >= window.start,
        SecopsEvent.first_seen_at < window.end,
        SecopsEvent.key_id == pseudonym.key_id(),
    )


async def first_seen_networks(
    session: AsyncSession,
    *,
    window: Window,
    kinds: Sequence[str],
    user_id: UUID | None = None,
    token_hash: bytes | None = None,
) -> dict[bytes, datetime]:
    """Networks this principal first appeared on inside the window.

    Only `kinds` make a network known: a failed attempt from it earlier must not.
    """
    if (user_id is None) == (token_hash is None):
        raise ValueError("first_seen_networks needs exactly one of user_id and token_hash")
    principal = (
        SecopsEvent.user_id == user_id
        if user_id is not None
        else SecopsEvent.token_hash == token_hash
    )
    rows = await session.execute(
        select(SecopsEvent.network_hash, func.min(SecopsEvent.first_seen_at))
        .where(*in_window(window, kinds), principal, SecopsEvent.network_hash.is_not(None))
        .group_by(SecopsEvent.network_hash)
    )
    seen = {network: first for network, first in rows if network is not None}
    if not seen:
        return {}
    known = set(
        await session.scalars(
            select(SecopsEvent.network_hash)
            .where(
                SecopsEvent.kind.in_(kinds),
                principal,
                SecopsEvent.network_hash.in_(list(seen)),
                SecopsEvent.first_seen_at < window.start,
                SecopsEvent.key_id == pseudonym.key_id(),
            )
            .distinct()
        )
    )
    return {network: first for network, first in seen.items() if network not in known}


async def new_device_logins(session: AsyncSession, window: Window) -> list[LoginRow]:
    rows = await session.execute(
        select(
            SecopsEvent.user_id,
            SecopsEvent.network_hash,
            SecopsEvent.coarse_hash,
            SecopsEvent.first_seen_at,
            SecopsEvent.last_seen_at,
        )
        .where(
            *in_window(window, (_LOGIN_SUCCESS,)),
            SecopsEvent.attrs["new_device"].as_integer() == 1,
        )
        .order_by(SecopsEvent.first_seen_at)
    )
    return [
        LoginRow(user_id, network, coarse, first, last)
        for user_id, network, coarse, first, last in rows
        if user_id is not None
    ]


async def unwrap_requests(session: AsyncSession, window: Window) -> list[UnwrapRow]:
    rows = await session.execute(
        select(
            SecopsUnwrapHourly.hour,
            SecopsUnwrapHourly.actor_type,
            SecopsUnwrapHourly.actor_id,
            SecopsUnwrapHourly.scope_ref,
            SecopsUnwrapHourly.requests,
        )
        .where(
            SecopsUnwrapHourly.hour >= window.start.replace(minute=0, second=0, microsecond=0),
            SecopsUnwrapHourly.hour < window.end,
        )
        .order_by(SecopsUnwrapHourly.hour)
    )
    return [UnwrapRow(*row) for row in rows]
