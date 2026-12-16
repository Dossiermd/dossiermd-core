"""Entity panels. Account detail is earned: an open alert naming the entity, or a step-up lookup.

Panels read operational columns only. They hold no device label, token name or passkey name, carry
an email only on the audited reveal, and list no account behind a network. Nothing here opens a
family cipher.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from http import HTTPStatus
from typing import Any, cast
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.audit.log import record_audit
from app.config import get_settings
from app.models.api_key import PersonalAccessToken
from app.models.audit import ActorType, AuditAction, AuditLog
from app.models.device import UserDevice
from app.models.passkey import WebauthnCredential
from app.models.secops import SecopsAlert, SecopsBlock, SecopsEvent
from app.models.user import User
from app.schemas import normalize_email
from app.schemas.secops import (
    SecopsAccountPanelOut,
    SecopsBlockPreviewOut,
    SecopsCredentialChangeOut,
    SecopsDeviceOut,
    SecopsEntityOut,
    SecopsNetworkPanelOut,
    SecopsPasskeyOut,
    SecopsSigninOut,
    SecopsTokenOut,
)
from app.services.secops import pseudonym, views
from app.services.secops.constants import BLOCK_COVERAGE_DAYS
from app.services.secops.flusher import sketch_keys
from app.services.secops.mutes import as_utc
from app.services.secops.rediscovery import uuid_or_none
from app.services.secops.signals import SignalKind

COVERAGE_PHRASE = "block with no data"
PANEL_ENTITY_TYPES = ("account", "token", "network", "coarse")
_OPEN_STATES = ("open", "acknowledged")
_LOOKUP_REASONS = frozenset({"user_report", "incident", "support_ticket", "legal_request"})
_CREDENTIAL_ACTIONS = (
    AuditAction.password_change,
    AuditAction.email_change,
    AuditAction.passkey_create,
    AuditAction.passkey_delete,
    AuditAction.twofa_enable,
    AuditAction.twofa_disable,
    AuditAction.twofa_recovery_reissue,
    AuditAction.api_token_create,
    AuditAction.api_token_revoke,
    AuditAction.key_rewrap_recovery,
    AuditAction.secops_account_secured,
)
_CREDENTIAL_WINDOW = timedelta(days=30)
_FAILURE_KINDS = (
    SignalKind.LOGIN_FAILED.value,
    SignalKind.PASSKEY_FAILED.value,
    SignalKind.TWOFA_FAILED.value,
)
_SUCCESS = SignalKind.LOGIN_SUCCESS.value
_SKETCHED_KINDS = (_SUCCESS, SignalKind.SESSION_NETWORK_CHANGE.value)
_PANEL_ROWS = 50
_TOKEN_WALK = 500  # Past `api_token_max_per_user`, so a live token is always inside it.
# Only live tokens are capped, so an account's owner can grow its revoked rows at will.
_LIVE_TOKENS_FIRST = (
    PersonalAccessToken.revoked_at.is_not(None),
    PersonalAccessToken.created_at.desc(),
)
_BLOCK_ROWS = 50


def _utc(value: datetime | None) -> datetime | None:
    return None if value is None else as_utc(value)


def _hash_column(level: str) -> InstrumentedAttribute[bytes | None]:
    return SecopsEvent.network_hash if level == "network" else SecopsEvent.coarse_hash


async def _signins(session: AsyncSession, user_id: UUID) -> list[SecopsSigninOut]:
    current = pseudonym.key_id()
    rows = await session.scalars(
        select(SecopsEvent)
        .where(SecopsEvent.user_id == user_id, SecopsEvent.kind == _SUCCESS)
        .order_by(SecopsEvent.bucket.desc(), SecopsEvent.first_seen_at.desc())
        .limit(_PANEL_ROWS)
    )
    firsts = await session.execute(
        select(SecopsEvent.network_hash, func.min(SecopsEvent.first_seen_at))
        .where(
            SecopsEvent.user_id == user_id,
            SecopsEvent.kind == _SUCCESS,
            SecopsEvent.key_id == current,
            SecopsEvent.network_hash.is_not(None),
        )
        .group_by(SecopsEvent.network_hash)
    )
    earliest = {network: first for network, first in firsts}

    def signin(row: SecopsEvent) -> SecopsSigninOut:
        network = row.network_hash
        # A hash from before a secret rotation matches no request, so a block on it refuses nobody.
        usable = network is not None and row.key_id == current
        return SecopsSigninOut(
            at=as_utc(row.first_seen_at),
            network_label=None if network is None else pseudonym.network_label(network),
            network_key=network.hex() if usable and network is not None else None,
            first_seen=usable and earliest.get(network) == row.first_seen_at,
            new_device=bool(row.attrs.get("new_device")),
        )

    return [signin(row) for row in rows]


async def _credential_changes(
    session: AsyncSession, user_id: UUID, now: datetime
) -> list[SecopsCredentialChangeOut]:
    subject = str(user_id)
    rows = await session.execute(
        select(AuditLog.created_at, AuditLog.action)
        .where(
            AuditLog.action.in_(_CREDENTIAL_ACTIONS),
            AuditLog.created_at >= now - _CREDENTIAL_WINDOW,
            or_(AuditLog.actor_id == subject, AuditLog.resource == subject),
        )
        .order_by(AuditLog.created_at.desc())
        .limit(_PANEL_ROWS)
    )
    return [
        SecopsCredentialChangeOut(at=as_utc(created_at), action=action.value)
        for created_at, action in rows
    ]


async def account_panel(
    session: AsyncSession, user_id: UUID, *, reveal_email: bool, now: datetime
) -> SecopsAccountPanelOut:
    """Writes no audit row: `open_entity` and `lookup` own the record of who looked."""
    user = await session.get(User, user_id)
    if user is None:
        raise HTTPException(HTTPStatus.NOT_FOUND, "account_not_found")
    passkeys = await session.scalars(
        select(WebauthnCredential)
        .where(WebauthnCredential.user_id == user_id)
        .order_by(WebauthnCredential.created_at.desc())
        .limit(_PANEL_ROWS)
    )
    tokens = await session.scalars(
        select(PersonalAccessToken)
        .where(PersonalAccessToken.user_id == user_id)
        .order_by(*_LIVE_TOKENS_FIRST)
        .limit(_PANEL_ROWS)
    )
    devices = await session.scalars(
        select(UserDevice)
        .where(UserDevice.user_id == user_id)
        .order_by(UserDevice.last_seen_at.desc())
        .limit(_PANEL_ROWS)
    )
    return SecopsAccountPanelOut(
        user_id=user.id,
        email=user.email if reveal_email else None,
        is_active=user.is_active,
        totp_enabled=user.totp_enabled,
        passkeys=[
            SecopsPasskeyOut(
                id=row.id, created_at=as_utc(row.created_at), last_used_at=_utc(row.last_used_at)
            )
            for row in passkeys
        ],
        tokens=[
            SecopsTokenOut(
                id=row.id,
                last_four=row.last_four,
                scope_count=len(row.scopes),
                read_only=row.read_only,
                created_at=as_utc(row.created_at),
                last_used_at=_utc(row.last_used_at),
                expires_at=_utc(row.expires_at),
                revoked_at=_utc(row.revoked_at),
            )
            for row in tokens
        ],
        devices=[
            SecopsDeviceOut(
                id=row.id,
                platform=row.platform,
                first_seen_at=as_utc(row.created_at),
                last_seen_at=as_utc(row.last_seen_at),
                revoked_at=_utc(row.revoked_at),
            )
            for row in devices
        ],
        signins=await _signins(session, user_id),
        credential_changes=await _credential_changes(session, user_id, now),
    )


async def _accounts_seen(redis: Any, level: str, key: str, now: datetime) -> int | None:
    if redis is None:
        return None
    try:
        return int(await redis.pfcount(*sketch_keys(level, key, now)))
    except Exception:  # noqa: BLE001 - an unreadable sketch is an unknown count, not a failure
        return None


async def network_panel(
    session: AsyncSession, level: str, key: str, *, redis: Any, now: datetime
) -> SecopsNetworkPanelOut:
    value = bytes.fromhex(key)
    rows = await session.execute(
        select(
            SecopsEvent.kind,
            func.sum(SecopsEvent.count),
            func.min(SecopsEvent.first_seen_at),
        )
        .where(_hash_column(level) == value)
        .group_by(SecopsEvent.kind)
    )
    totals = rows.all()
    successes = sum(int(count) for kind, count, _ in totals if kind == _SUCCESS)
    failures = sum(int(count) for kind, count, _ in totals if kind in _FAILURE_KINDS)
    attempts = successes + failures
    blocks = await session.scalars(
        select(SecopsBlock)
        .where(SecopsBlock.level == level, SecopsBlock.network_hash == value)
        .order_by(SecopsBlock.created_at.desc(), SecopsBlock.id)
        .limit(_BLOCK_ROWS)
    )
    return SecopsNetworkPanelOut(
        level=cast(Any, level),
        network_key=key,
        label=views.entity_label(level, key),
        accounts_seen_lower_bound=await _accounts_seen(redis, level, key, now),
        successes=successes,
        failures=failures,
        failure_ratio=failures / attempts if attempts else None,
        first_seen_at=min((as_utc(first) for _, _, first in totals), default=None),
        blocks=[
            views.block_out(row, now, enforcing=get_settings().secops_enabled) for row in blocks
        ],
    )


async def reachable_by_alert(
    session: AsyncSession, alert_id: UUID, entity_type: str, entity_key: str
) -> SecopsAlert | None:
    """A tombstone or a cleared key names nobody, whatever the alert's state."""
    row = await session.get(SecopsAlert, alert_id)
    if (
        row is None
        or row.state not in _OPEN_STATES
        or (row.entity_type, row.entity_key) != (entity_type, entity_key)
        or entity_key == "cleared"
        or entity_key.startswith("erased:")
    ):
        return None
    return row


async def resolve_token(session: AsyncSession, entity_key: str) -> PersonalAccessToken | None:
    """Events hold only the hash, so this walks one account's tokens, revoked ones included. A
    `pat.invalid` row has no account, an erased owner has no tokens, and a rotated secret matches
    nothing: each is a label with no panel."""
    user_id = await session.scalar(
        select(SecopsEvent.user_id)
        .where(
            SecopsEvent.token_hash == bytes.fromhex(entity_key),
            SecopsEvent.user_id.is_not(None),
        )
        .limit(1)
    )
    if user_id is None:
        return None
    tokens = await session.scalars(
        select(PersonalAccessToken)
        .where(PersonalAccessToken.user_id == user_id)
        .order_by(*_LIVE_TOKENS_FIRST)
        .limit(_TOKEN_WALK)
    )
    return next(
        (row for row in tokens if pseudonym.token_hash(str(row.id)).hex() == entity_key), None
    )


async def _open_alerts(
    session: AsyncSession, entity_type: str, entity_key: str
) -> list[SecopsAlert]:
    rows = await session.scalars(
        select(SecopsAlert)
        .where(
            SecopsAlert.entity_type == entity_type,
            SecopsAlert.entity_key == entity_key,
            SecopsAlert.state.in_(_OPEN_STATES),
        )
        .order_by(SecopsAlert.last_seen_at.desc(), SecopsAlert.id)
        .limit(_PANEL_ROWS)
    )
    return list(rows)


async def _entity(
    session: AsyncSession,
    entity_type: str,
    entity_key: str,
    *,
    account: SecopsAccountPanelOut | None = None,
    network: SecopsNetworkPanelOut | None = None,
    token_id: UUID | None = None,
) -> SecopsEntityOut:
    alerts = await _open_alerts(session, entity_type, entity_key)
    return SecopsEntityOut(
        entity_type=cast(Any, entity_type),
        entity_key=entity_key,
        label=views.entity_label(entity_type, entity_key),
        account=account,
        network=network,
        token_id=token_id,
        open_alerts=[views.alert_out(row) for row in alerts],
    )


async def _audit_view(
    session: AsyncSession, action: AuditAction, admin_id: UUID, resource: UUID | None, reason: str
) -> None:
    await record_audit(
        session,
        actor_type=ActorType.admin,
        actor_id=str(admin_id),
        action=action,
        resource=None if resource is None else str(resource),
        reason=reason,
    )


async def lookup(
    session: AsyncSession,
    *,
    kind: str,
    value: str,
    reason: str,
    admin_id: UUID,
    redis: Any,
    now: datetime,
) -> SecopsEntityOut:
    """The way an "I think I was hacked" report gets in. The value is hashed here and never kept."""
    if reason not in _LOOKUP_REASONS or kind not in ("email", "ip"):
        raise HTTPException(HTTPStatus.UNPROCESSABLE_ENTITY, "invalid_lookup")
    user_id = None
    if kind == "ip":
        network, _coarse = pseudonym.network_keys(value)
        if network is None:
            raise HTTPException(HTTPStatus.UNPROCESSABLE_ENTITY, "invalid_lookup")
        key = network.hex()
        entity = await _entity(
            session,
            "network",
            key,
            network=await network_panel(session, "network", key, redis=redis, now=now),
        )
    else:
        email = normalize_email(value)
        local, _at, domain = email.partition("@")
        if not local or not domain:
            raise HTTPException(HTTPStatus.UNPROCESSABLE_ENTITY, "invalid_lookup")
        user_id = await session.scalar(select(User.id).where(User.email == email))
        if user_id is None:
            entity = await _entity(session, "subject", pseudonym.subject_hash(email).hex())
        else:
            entity = await _entity(
                session,
                "account",
                str(user_id),
                account=await account_panel(session, user_id, reveal_email=False, now=now),
            )
    await _audit_view(
        session, AuditAction.secops_entity_view, admin_id, user_id, f"lookup_{reason}"
    )
    return entity


async def open_entity(
    session: AsyncSession,
    *,
    entity_type: str,
    entity_key: str,
    alert_id: UUID,
    reveal_email: bool,
    admin_id: UUID,
    redis: Any,
    now: datetime,
) -> SecopsEntityOut:
    alert = await reachable_by_alert(session, alert_id, entity_type, entity_key)
    if alert is None:
        raise HTTPException(HTTPStatus.NOT_FOUND, "entity_not_reachable")

    account, network, token_id = None, None, None
    if entity_type == "account" and (user_id := uuid_or_none(entity_key)) is not None:
        account = await account_panel(session, user_id, reveal_email=reveal_email, now=now)
    elif entity_type in ("network", "coarse"):
        network = await network_panel(session, entity_type, entity_key, redis=redis, now=now)
    elif entity_type == "token" and (token := await resolve_token(session, entity_key)) is not None:
        token_id = token.id
        account = await account_panel(session, token.user_id, reveal_email=reveal_email, now=now)

    entity = await _entity(
        session, entity_type, entity_key, account=account, network=network, token_id=token_id
    )
    await _audit_view(session, AuditAction.secops_entity_view, admin_id, alert.id, "alert")
    if reveal_email and account is not None:
        await _audit_view(session, AuditAction.secops_email_reveal, admin_id, alert.id, "alert")
    return entity


async def block_preview(
    session: AsyncSession, level: str, key: str, *, redis: Any, now: datetime
) -> SecopsBlockPreviewOut:
    """Coverage is how long this install has been collecting under the current secret, not how
    long this network has been seen: a network first seen an hour ago is the usual target of a
    block. A key no event carried at this level under that secret counts as no data, because a
    block on it would refuse nobody. An empty sketch beside rows that fed it is a lost sketch, not
    a network nobody uses: a Redis flush or an 8-day gap leaves those rows behind."""
    current = pseudonym.key_id()
    panel_rows = (
        select(func.count())
        .select_from(SecopsEvent)
        .where(_hash_column(level) == bytes.fromhex(key), SecopsEvent.key_id == current)
    )
    seen = await session.scalar(panel_rows)
    sketched = await session.scalar(panel_rows.where(SecopsEvent.kind.in_(_SKETCHED_KINDS)))
    oldest = await session.scalar(
        select(func.min(SecopsEvent.bucket)).where(SecopsEvent.key_id == current)
    )
    seen_days = (now - as_utc(oldest)).days if oldest is not None else 0
    coverage_days = seen_days if seen else 0
    accounts = await _accounts_seen(redis, level, key, now)
    if accounts == 0 and sketched:
        accounts = None
    complete = accounts is not None and coverage_days >= BLOCK_COVERAGE_DAYS
    return SecopsBlockPreviewOut(
        level=cast(Any, level),
        network_key=key,
        label=views.entity_label(level, key),
        accounts_seen_lower_bound=accounts,
        coverage_days=coverage_days,
        coverage_complete=complete,
        confirmation_phrase=None if complete else COVERAGE_PHRASE,
    )
