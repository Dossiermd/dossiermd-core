"""Transactional primitives for the rotating-session core."""

import base64
import hashlib
import json
import math
import re
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID, uuid4

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from fastapi import HTTPException
from sqlalchemy import Row, exists, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql._typing import ColumnExpressionArgument

from app.audit.log import record_audit
from app.config import Settings, get_settings
from app.models.admin_user import AdminUser
from app.models.audit import ActorType, AuditAction
from app.models.auth_session import (
    AuthSession,
    BrowserAuthContext,
    LegacyRefreshExchange,
    RefreshCredential,
    TotpUsedStep,
)
from app.models.base import Base
from app.models.device import UserDevice
from app.models.user import User
from app.security.tokens import TokenBindings, TokenRealm, create_token
from app.services.api_key import lock_credential_user
from app.services.security_alerts import SessionNoticeUnavailable


class _SecretString(str):
    def __repr__(self) -> str:
        return "<redacted>"


class _SecretBytes(bytes):
    def __repr__(self) -> str:
        return "<redacted>"


@dataclass(frozen=True)
class SessionPolicy:
    region: str
    issuer: str
    audience: str
    deployment_epoch: UUID
    access_seconds: int
    idle_seconds: int
    absolute_seconds: int


def session_policy(settings: Settings, realm: TokenRealm) -> SessionPolicy:
    if realm not in ("user", "admin"):
        raise ValueError("invalid session realm")
    prefix = "admin_" if realm == "admin" else ""
    return SessionPolicy(
        settings.auth_region,
        getattr(settings, f"auth_{realm}_issuer"),
        getattr(settings, f"auth_{realm}_audience"),
        settings.auth_deployment_epoch,
        getattr(settings, f"{prefix}access_token_ttl_seconds"),
        getattr(settings, f"{prefix}session_idle_ttl_seconds"),
        getattr(settings, f"{prefix}session_absolute_ttl_seconds"),
    )


async def validate_session_startup(session: AsyncSession, settings: Settings) -> None:
    """Enforce is a rollback floor. Prepare cannot serve a deployment that
    has an issuance cutoff configured or holds any opaque session, revoked or not.
    Read-only: it repairs nothing and runs before readiness."""
    if settings.session_mode != "prepare":
        return
    if settings.legacy_issuance_cutoff is not None or await session.scalar(
        select(exists().where(AuthSession.id.is_not(None)))
    ):
        raise ValueError("prepare cannot serve enforced authentication state")


async def startup_guard() -> None:
    from app.db import SessionLocal

    async with SessionLocal() as session:
        await validate_session_startup(session, get_settings())


def access_for_session(row: AuthSession, *, now: datetime) -> str:
    """Reconstruct access only after the core's fresh authority checks; no authority cache.

    Callers must use a successful create/rotate outcome and its freshly validated row.
    This helper cannot recheck the account/device/context authority without that caller.
    """
    __tracebackhide__ = True
    policy = session_policy(get_settings(), row.realm)  # type: ignore[arg-type]
    now = _utc(now)
    expires = min(
        now + timedelta(seconds=policy.access_seconds),
        _utc(row.idle_expires_at),
        _utc(row.absolute_expires_at),
    )
    if (
        row.revoked_at is not None
        or expires <= now
        or row.deployment_epoch != policy.deployment_epoch
        or row.issuer != policy.issuer
        or row.audience != policy.audience
    ):
        raise ValueError("session is not eligible for access issuance")
    principal = row.user_id if row.realm == "user" else row.admin_user_id
    return create_token(
        str(principal),
        "access",
        token_version=row.token_version,
        realm=row.realm,  # type: ignore[arg-type]
        bindings=TokenBindings(row.id, row.device_id, row.device_epoch),
        expires_before=expires,
        # The realm's own access lifetime: an operator token is not the patient TTL.
        ttl_seconds=policy.access_seconds,
    )


@dataclass(frozen=True)
class BrowserBinding:
    context_id: UUID
    epoch: int
    secret: str = field(repr=False)


@dataclass(frozen=True)
class SessionResult:
    session_id: UUID = field(repr=False)
    generation: int
    refresh_token: str = field(repr=False)
    created_at: datetime
    absolute_expires_at: datetime
    idle_expires_at: datetime


@dataclass(frozen=True)
class SessionFailure:
    status: int
    code: str
    retry_after: int | None = None


@dataclass(frozen=True)
class SessionOutcome:
    result: SessionResult | None
    failure: SessionFailure | None

    def __post_init__(self) -> None:
        if (self.result is None) == (self.failure is None):
            raise ValueError("exactly one session outcome branch is required")


ReuseNoticeWriter = Callable[[AsyncSession, AuthSession, datetime], Awaitable[None]]


class SessionRefusal(Exception):
    """A domain refusal from a locked composition step; render it only after rollback."""

    def __init__(self, status: int, code: str, retry_after: int | None = None):
        self.failure = SessionFailure(status, code, retry_after)


_Refused = SessionRefusal


def hash_refresh(raw: str) -> str:
    __tracebackhide__ = True
    return hashlib.sha256(b"dossiermd/refresh-secret/v1\0" + raw.encode()).hexdigest()


def hash_request_id(raw: str) -> str:
    __tracebackhide__ = True
    return hashlib.sha256(b"dossiermd/refresh-request/v1\0" + raw.encode()).hexdigest()


def _hash_change_id(raw: str) -> str:
    __tracebackhide__ = True
    return hashlib.sha256(b"dossiermd/change-id/v1\0" + raw.encode()).hexdigest()


def hash_browser_secret(raw: str, realm: TokenRealm) -> str:
    """Separate patient and console context namespaces, including install binding."""
    __tracebackhide__ = True
    return hashlib.sha256(
        b"dossiermd/browser-context/v1\0" + realm.encode() + b"\0" + raw.encode()
    ).hexdigest()


def _decode_random(raw: str) -> bytes | None:
    __tracebackhide__ = True
    if re.fullmatch(r"[A-Za-z0-9_-]{43}", raw) is None:
        return None
    decoded = base64.urlsafe_b64decode(raw + "=")
    if base64.urlsafe_b64encode(decoded).decode().rstrip("=") != raw:
        return None
    return _SecretBytes(decoded)


def _decode_refresh(raw: str) -> tuple[str, str, bytes] | None:
    __tracebackhide__ = True
    parts = raw.split(".")
    if len(parts) != 4 or parts[0] != "dmr1" or parts[2] not in ("user", "admin"):
        return None
    if re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", parts[1]) is None:
        return None
    secret = _decode_random(parts[3])
    return (parts[1], parts[2], secret) if secret is not None else None


def _mint_refresh(policy: SessionPolicy, realm: TokenRealm) -> str:
    __tracebackhide__ = True
    return _SecretString(f"dmr1.{policy.region}.{realm}.{secrets.token_urlsafe(32)}")


def _retry_key(secret: bytes, salt: bytes, info: bytes = b"dossiermd/refresh-retry/v1") -> bytes:
    __tracebackhide__ = True
    return _SecretBytes(
        HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=info).derive(secret)
    )


def _change_key(change_id: str, salt: bytes) -> bytes:
    __tracebackhide__ = True
    secret = _decode_random(change_id)
    if secret is None:
        raise _Refused(401, "invalid")
    return _retry_key(secret, salt, b"dossiermd/change-recovery/v1")


def _change_aad(replaced: UUID, replacement: UUID) -> bytes:
    return json.dumps([str(replaced), str(replacement)], separators=(",", ":")).encode()


def _retry_aad(chain: AuthSession, credential: RefreshCredential, region: str) -> bytes:
    return json.dumps(
        [str(chain.id), credential.generation, chain.realm, region, credential.request_id_hash],
        separators=(",", ":"),
    ).encode()


def _envelope_salt(envelope: bytes) -> bytes:
    if len(envelope) < 45 or envelope[0] != 1:
        raise ValueError("invalid retry envelope")
    return envelope[1:17]


def _seal_retry(key: bytes, salt: bytes, raw: str, aad: bytes) -> bytes:
    __tracebackhide__ = True
    nonce = secrets.token_bytes(12)
    return b"\x01" + salt + nonce + AESGCM(key).encrypt(nonce, _SecretBytes(raw.encode()), aad)


def _open_retry(key: bytes, envelope: bytes, aad: bytes) -> str:
    __tracebackhide__ = True
    _envelope_salt(envelope)
    return _SecretString(AESGCM(key).decrypt(envelope[17:29], envelope[29:], aad).decode())


def _utc(value: datetime) -> datetime:
    # SQLite loses tzinfo; production DateTime(timezone=True) values are UTC instants.
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _result(chain: AuthSession, raw: str) -> SessionOutcome:
    __tracebackhide__ = True
    return SessionOutcome(
        SessionResult(
            chain.id,
            chain.current_generation,
            raw,
            _utc(chain.created_at),
            _utc(chain.absolute_expires_at),
            _utc(chain.idle_expires_at),
        ),
        None,
    )


def _require_clean(session: AsyncSession) -> None:
    # Flushed ORM/Core writes are invisible to new/dirty/deleted.
    if session.in_transaction() or session.new or session.dirty or session.deleted:
        raise ValueError("session operation requires a dedicated clean session")


def _adapter(
    realm: TokenRealm, transport: str, browser: BrowserBinding | None, policy: SessionPolicy
) -> None:
    if realm not in ("user", "admin") or transport not in ("native", "browser"):
        raise _Refused(401, "invalid")
    if (transport == "browser") != (browser is not None) or (
        realm == "admin" and transport != "browser"
    ):
        raise _Refused(401, "invalid")
    if re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", policy.region) is None:
        raise _Refused(401, "invalid")


async def _lock_browser(
    session: AsyncSession,
    browser: BrowserBinding | None,
    realm: TokenRealm,
    *,
    completion: bool = False,
) -> BrowserAuthContext | None:
    if browser is None:
        return None
    if _decode_random(browser.secret) is None:
        raise _Refused(401, "revoked")
    row = (
        await session.execute(
            select(BrowserAuthContext)
            .where(BrowserAuthContext.secret_hash == hash_browser_secret(browser.secret, realm))
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if row is None or row.id != browser.context_id:
        raise _Refused(401, "revoked")
    if row.epoch != browser.epoch:
        raise _Refused(
            409 if completion else 401, "auth_context_superseded" if completion else "revoked"
        )
    return row


async def _lock_principal(
    session: AsyncSession, principal_id: UUID, realm: TokenRealm
) -> User | AdminUser:
    if realm == "user":
        try:
            return await lock_credential_user(session, principal_id)
        except HTTPException:
            raise _Refused(401, "revoked") from None
    row = (
        await session.execute(
            select(AdminUser)
            .where(AdminUser.id == principal_id)
            .with_for_update(key_share=True)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if row is None or not row.is_active:
        raise _Refused(401, "revoked")
    return row


async def _lock_device(session: AsyncSession, device_id: UUID, user_id: UUID) -> UserDevice:
    row = (
        await session.execute(
            select(UserDevice)
            .where(UserDevice.id == device_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if row is None or row.user_id != user_id:
        raise _Refused(401, "device_revoked")
    return row


async def _revoke_chains_locked(
    session: AsyncSession, chains: list[AuthSession], now: datetime, reason: str
) -> None:
    """Account/devices/chains already locked; no context locks may follow."""
    __tracebackhide__ = True
    ids = [row.id for row in chains]
    if not ids:
        return
    credentials = (
        await session.scalars(
            select(RefreshCredential)
            .where(RefreshCredential.session_id.in_(ids))
            .order_by(RefreshCredential.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).all()
    legacy = (
        await session.scalars(
            select(LegacyRefreshExchange)
            .where(LegacyRefreshExchange.session_id.in_(ids))
            .order_by(LegacyRefreshExchange.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).all()
    for chain in chains:
        if chain.revoked_at is None:
            chain.revoked_at, chain.revocation_reason = now, reason
    for credential in credentials:
        credential.retry_envelope = None
    for exchange in legacy:
        exchange.retry_envelope = None


async def _device_chains_locked(session: AsyncSession, device_id: UUID) -> list[AuthSession]:
    __tracebackhide__ = True
    return list(
        (
            await session.scalars(
                select(AuthSession)
                .where(AuthSession.device_id == device_id)
                .order_by(AuthSession.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).all()
    )


async def _retire_device_chains_locked(
    session: AsyncSession, device_id: UUID, now: datetime
) -> None:
    __tracebackhide__ = True
    await _revoke_chains_locked(
        session, await _device_chains_locked(session, device_id), now, "new_signin"
    )


def _cut_at(device: UserDevice, now: datetime) -> datetime:
    """`revoked_at` after a cut by anything but the install's own logout. Re-stamping a row
    its own logout ended breaks the equal stamps that mark it familiar
    (security_alerts.SigninDevice)."""
    if device.revoked_at is None or device.revoked_at == device.last_seen_at:
        return now
    return device.revoked_at


async def _revoke_device_locked(
    session: AsyncSession, device: UserDevice, now: datetime, reason: str
) -> bool:
    __tracebackhide__ = True
    if device.revoked_at is not None:
        if reason != "logout" and device.revoked_at == device.last_seen_at:
            await session.execute(
                update(UserDevice)
                .where(UserDevice.id == device.id)
                .values(revoked_at=now)
                .execution_options(synchronize_session=False)
            )
        return False
    # The install's own logout was a request from it, so it was seen then. The equal stamps tell
    # a later sign-in there it was not signed out by anyone else (security_alerts.SigninDevice).
    seen = {"last_seen_at": now} if reason == "logout" else {}
    await session.execute(
        update(UserDevice)
        .where(UserDevice.id == device.id)
        .values(
            auth_epoch=UserDevice.auth_epoch + 1,
            legacy_refresh_allowed=False,
            revoked_at=now,
            **seen,
        )
        .execution_options(synchronize_session=False)
    )
    await _revoke_chains_locked(
        session, await _device_chains_locked(session, device.id), now, reason
    )
    return True


async def revoke_device_chains(
    session: AsyncSession, *, user_id: UUID, device_id: UUID, now: datetime, reason: str
) -> bool:
    """Caller commits its audit and hints; refresh stale account/device before autoflush."""
    __tracebackhide__ = True
    with session.no_autoflush:
        await lock_credential_user(session, user_id)
        device = (
            await session.execute(
                select(UserDevice)
                .where(UserDevice.id == device_id, UserDevice.user_id == user_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if device is None:
            raise HTTPException(404, "device not found")
        return await _revoke_device_locked(session, device, _utc(now), reason)


@dataclass(frozen=True)
class LockedUserSessions:
    """One account's session state, already locked in the shared order. No row reprs."""

    user_id: UUID
    devices: tuple[UserDevice, ...] = field(repr=False)
    sessions: tuple[AuthSession, ...] = field(repr=False)
    credentials: tuple[RefreshCredential, ...] = field(repr=False)
    legacy_exchanges: tuple[LegacyRefreshExchange, ...] = field(repr=False)


async def lock_user_session_state_locked(
    session: AsyncSession, *, user: User
) -> LockedUserSessions:
    """The account is already locked. Lock its devices, sessions, refresh credentials and
    legacy exchanges, each table in ascending UUID order, with fresh reads and no writes.

    The held account lock keeps a new caller-owned chain from appearing between this
    phase and the sweep that applies it, so a later step (reset's final credential check)
    can run before the first write without taking device locks after a credential lock.
    """
    __tracebackhide__ = True

    async def locked[Row: Base](model: type[Row], *conditions: ColumnExpressionArgument[bool]):
        return tuple(
            (
                await session.scalars(
                    select(model)
                    .where(*conditions)
                    .order_by(model.id)  # type: ignore[attr-defined]
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            ).all()
        )

    with session.no_autoflush:
        devices = await locked(UserDevice, UserDevice.user_id == user.id)
        chains = await locked(AuthSession, AuthSession.user_id == user.id)
        chain_ids = [row.id for row in chains]
        device_ids = [row.id for row in devices]
        credentials = (
            await locked(RefreshCredential, RefreshCredential.session_id.in_(chain_ids))
            if chain_ids
            else ()
        )
        legacy = (
            await locked(
                LegacyRefreshExchange,
                or_(
                    LegacyRefreshExchange.session_id.in_(chain_ids),
                    LegacyRefreshExchange.device_id.in_(device_ids),
                ),
            )
            if chain_ids or device_ids
            else ()
        )
    return LockedUserSessions(user.id, devices, chains, credentials, legacy)


async def revoke_user_sessions_locked(
    session: AsyncSession,
    *,
    user: User,
    now: datetime,
    reason: str,
    replacement_device_id: UUID | None = None,
    locked: LockedUserSessions | None = None,
) -> None:
    """Retire every chain of a freshly locked account and advance its version exactly once.

    Operates on ``user`` as locked by the caller and never rereads it. Other devices
    advance their epoch, lose legacy eligibility and are signed out immediately. The
    replacement device's chains are retired too, but its single epoch advance belongs to
    the following ``create_session_locked``. Flush only: the caller commits, and any
    failure rolls back the version, epochs and retirements with the rest of its work.
    """
    __tracebackhide__ = True
    now = _utc(now)
    if locked is None:
        locked = await lock_user_session_state_locked(session, user=user)
    elif locked.user_id != user.id:
        raise ValueError("locked session state belongs to another account")
    with session.no_autoflush:
        for device in locked.devices:
            if device.id == replacement_device_id:
                continue
            await session.execute(
                update(UserDevice)
                .where(UserDevice.id == device.id)
                .values(
                    auth_epoch=UserDevice.auth_epoch + 1,
                    legacy_refresh_allowed=False,
                    revoked_at=_cut_at(device, now),
                )
                .execution_options(synchronize_session=False)
            )
        for chain in locked.sessions:
            if chain.revoked_at is None:
                chain.revoked_at, chain.revocation_reason = now, reason
        for credential in locked.credentials:
            credential.retry_envelope = None
        for exchange in locked.legacy_exchanges:
            exchange.retry_envelope = None
        for chain in locked.sessions:
            chain.change_envelope = None
        user.token_version = user.token_version + 1
        await session.flush()


async def revoke_all(session: AsyncSession, *, user_id: UUID, now: datetime, reason: str) -> None:
    """Caller transaction, exactly one account-version increment, including historical devices."""
    __tracebackhide__ = True
    with session.no_autoflush:
        user = await lock_credential_user(session, user_id)
        await revoke_user_sessions_locked(session, user=user, now=now, reason=reason)


async def revoke_chain(
    session: AsyncSession,
    *,
    session_id: UUID,
    realm: TokenRealm,
    principal_id: UUID,
    reason: str,
    now: datetime,
) -> None:
    """Trusted targeted revocation; no account-version or device-epoch change."""
    __tracebackhide__ = True
    _require_clean(session)
    try:
        async with session.begin_nested():
            with session.no_autoflush:
                locator = (
                    await session.execute(
                        select(AuthSession.browser_context_id, AuthSession.device_id).where(
                            AuthSession.id == session_id,
                            AuthSession.realm == realm,
                            (AuthSession.user_id if realm == "user" else AuthSession.admin_user_id)
                            == principal_id,
                        )
                    )
                ).one_or_none()
                if locator is None:
                    raise _Refused(401, "invalid")
                if locator.browser_context_id:
                    await session.execute(
                        select(BrowserAuthContext)
                        .where(BrowserAuthContext.id == locator.browser_context_id)
                        .with_for_update()
                    )
                await _lock_principal(session, principal_id, realm)
                if locator.device_id:
                    await _lock_device(session, locator.device_id, principal_id)
                chain = (
                    await session.execute(
                        select(AuthSession)
                        .where(AuthSession.id == session_id)
                        .with_for_update()
                        .execution_options(populate_existing=True)
                    )
                ).scalar_one_or_none()
                if chain is not None:
                    await _revoke_chains_locked(session, [chain], _utc(now), reason)
                await session.commit()
    except _Refused:
        await session.rollback()


async def logout_from_refresh(
    session: AsyncSession,
    *,
    presented: str,
    realm: TokenRealm,
    transport: Literal["native", "browser"],
    browser: BrowserBinding | None,
    policy: SessionPolicy,
    now: datetime,
) -> bool:
    """A consumed ancestor grants revocation only, without access or rotation.

    Revokes the whole device (its epoch advances once, legacy eligibility burns, every
    retry envelope clears) and commits the logout audit with it. Returns whether anything
    was revoked; an unknown or already-dead credential changes nothing and says nothing.
    """
    __tracebackhide__ = True
    presented = _SecretString(presented)
    _require_clean(session)
    try:
        _adapter(realm, transport, browser, policy)
        parsed = _decode_refresh(presented)
        if parsed is None or parsed[:2] != (policy.region, realm):
            raise _Refused(401, "invalid")
        with session.no_autoflush:
            async with session.begin_nested():
                locator = await _locate(session, hash_refresh(presented))
                chain, device = await _rotation_authority(
                    session, locator, realm, transport, browser, policy, _utc(now)
                )
                if device:
                    changed = await _revoke_device_locked(session, device, _utc(now), "logout")
                else:
                    await _revoke_chains_locked(session, [chain], _utc(now), "logout")
                    changed = True
                if changed:
                    await record_audit(
                        session,
                        actor_type=ActorType.user if realm == "user" else ActorType.admin,
                        actor_id=str(chain.user_id or chain.admin_user_id),
                        action=AuditAction.logout,
                        resource=f"device:{device.id}" if device else f"session:{chain.id}",
                    )
                await session.commit()
                return changed
    except _Refused:
        await session.rollback()
    return False


async def _create_locked(
    session: AsyncSession,
    *,
    realm: TokenRealm,
    principal: User | AdminUser,
    device_id: UUID | None,
    context: BrowserAuthContext | None,
    policy: SessionPolicy,
    now: datetime,
    raw: str,
    authenticated_at: datetime | None = None,
    expires_before: datetime | None = None,
) -> SessionOutcome:
    """Account/context already locked; available for later credential-mutation composition."""
    __tracebackhide__ = True
    device = None
    if realm == "user":
        if device_id is None:
            device = UserDevice(
                id=uuid4(),
                user_id=principal.id,
                client_device_id=secrets.token_urlsafe(32),
                label="Unknown device",
                last_seen_at=now,
            )
            session.add(device)
            await session.flush()
            await record_audit(
                session,
                actor_type=ActorType.user,
                actor_id=str(principal.id),
                action=AuditAction.login_unknown_device,
                resource=str(device.id),
            )
        else:
            device = await _lock_device(session, device_id, principal.id)
        await _retire_device_chains_locked(session, device.id, now)
        epoch = (
            await session.execute(
                update(UserDevice)
                .where(UserDevice.id == device.id)
                .values(
                    auth_epoch=UserDevice.auth_epoch + 1,
                    legacy_refresh_allowed=False,
                    revoked_at=None,
                    last_seen_at=now,
                )
                .returning(UserDevice.auth_epoch)
                .execution_options(synchronize_session=False)
            )
        ).scalar_one()
    created_at = _utc(authenticated_at) if authenticated_at is not None else now
    absolute = created_at + timedelta(seconds=policy.absolute_seconds)
    if expires_before is not None:
        absolute = min(absolute, _utc(expires_before))
    if context is not None:
        absolute = min(absolute, _utc(context.expires_at))
        context.state = "active"
    chain = AuthSession(
        id=uuid4(),
        realm=realm,
        user_id=principal.id if realm == "user" else None,
        admin_user_id=principal.id if realm == "admin" else None,
        device_id=device.id if device else None,
        device_epoch=epoch if device else None,
        admin_install_hash=context.secret_hash if realm == "admin" and context else None,
        token_version=principal.token_version,
        issuer=policy.issuer,
        audience=policy.audience,
        deployment_epoch=policy.deployment_epoch,
        transport="browser" if context else "native",
        browser_context_id=context.id if context else None,
        browser_epoch=context.epoch if context else None,
        created_at=created_at,
        absolute_expires_at=absolute,
        last_refreshed_at=now,
        idle_expires_at=min(absolute, now + timedelta(seconds=policy.idle_seconds)),
        current_generation=0,
    )
    session.add(chain)
    await session.flush()
    session.add(
        RefreshCredential(
            session_id=chain.id, generation=0, secret_hash=hash_refresh(raw), issued_at=now
        )
    )
    await session.flush()
    return _result(chain, raw)


async def _rollback_unavailable(session: AsyncSession) -> SessionOutcome:
    try:
        await session.rollback()
    except (DBAPIError, PoolTimeoutError, OSError, TimeoutError):
        pass
    return SessionOutcome(None, SessionFailure(503, "session_unavailable", 5))


async def _rollback_refusal(session: AsyncSession, failure: SessionFailure) -> SessionOutcome:
    try:
        await session.rollback()
    except (DBAPIError, PoolTimeoutError, OSError, TimeoutError):
        return await _rollback_unavailable(session)
    return SessionOutcome(None, failure)


async def lock_session_context(
    session: AsyncSession,
    *,
    browser: BrowserBinding | None,
    realm: TokenRealm,
    purpose: Literal["signin", "replace"],
    now: datetime,
) -> BrowserAuthContext | None:
    """Lock the browser context before the principal; native has no context.

    ``signin`` completes a reserved context exactly once; ``replace`` (password or factor
    replacement from a signed-in tab) needs the active one. Refusals are SessionRefusal,
    always rendered after the caller's rollback.
    """
    __tracebackhide__ = True
    if browser is None:
        return None
    context = await _lock_browser(session, browser, realm, completion=True)
    if context is None:  # pragma: no cover - _lock_browser refuses rather than returning None
        raise _Refused(409, "auth_context_superseded")
    if _utc(context.expires_at) <= _utc(now):
        raise _Refused(409, "auth_context_superseded")
    if purpose == "signin":
        if context.state == "active":
            raise _Refused(409, "signin_already_completed")
        if context.state != "reserved":
            raise _Refused(409, "auth_context_superseded")
    elif purpose != "replace" or context.state != "active":
        raise _Refused(409, "auth_context_superseded")
    return context


async def create_session_locked(
    session: AsyncSession,
    *,
    principal: User | AdminUser,
    device_id: UUID | None,
    context: BrowserAuthContext | None,
    policy: SessionPolicy,
    now: datetime,
    authenticated_at: datetime | None = None,
    expires_before: datetime | None = None,
) -> SessionResult:
    """Issue one generation-zero session inside the caller's transaction; flush only.

    The principal (and context, if any) are already locked. The realm follows the
    principal. For a patient this resolves the device under the account lock, retires its
    chains and advances its epoch exactly once; an absent install gets a fresh revocable
    device and an unknown-device audit. The caller commits once, then serializes.
    """
    __tracebackhide__ = True
    realm: TokenRealm = "admin" if isinstance(principal, AdminUser) else "user"
    if not principal.is_active:
        raise _Refused(401, "revoked")
    if realm == "admin" and (device_id is not None or context is None):
        raise _Refused(401, "invalid")
    if re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", policy.region) is None:
        raise _Refused(401, "invalid")
    outcome = await _create_locked(
        session,
        realm=realm,
        principal=principal,
        device_id=device_id,
        context=context,
        policy=policy,
        now=_utc(now),
        raw=_mint_refresh(policy, realm),
        authenticated_at=authenticated_at,
        expires_before=expires_before,
    )
    if outcome.result is None:  # pragma: no cover - _create_locked always succeeds or raises
        raise _Refused(503, "session_unavailable", 5)
    return outcome.result


# How long the device that made a change may fetch the session a lost answer held.
CHANGE_RECOVERY = timedelta(hours=24)


def _change_closed(replaced: AuthSession, now: datetime) -> bool:
    return replaced.revoked_at is None or now >= _utc(replaced.revoked_at) + CHANGE_RECOVERY


async def refuse_abandoned_change(
    session: AsyncSession, *, session_id: UUID | None, change_id: str | None
) -> None:
    """Under the account lock: a change its client already gave up must not commit late."""
    __tracebackhide__ = True
    if change_id is None or session_id is None:
        return
    chain = await session.get(AuthSession, session_id, populate_existing=True)
    if chain is not None and chain.change_id_hash == _hash_change_id(change_id):
        raise _Refused(409, "change_superseded")


async def record_change_locked(
    session: AsyncSession, *, replaced_id: UUID, change_id: str, result: SessionResult
) -> None:
    """Keep the replacement's first refresh credential for the device that made the change,
    sealed under the change ID only that device holds. Commits with the change itself."""
    __tracebackhide__ = True
    chain = await session.get(AuthSession, replaced_id, populate_existing=True)
    if chain is None:
        return
    salt = secrets.token_bytes(16)
    chain.change_id_hash = _hash_change_id(change_id)
    chain.replacement_session_id = result.session_id
    chain.change_envelope = _seal_retry(
        _change_key(change_id, salt),
        salt,
        result.refresh_token,
        _change_aad(chain.id, result.session_id),
    )
    await session.flush()


async def create_session(
    session: AsyncSession,
    *,
    realm: TokenRealm,
    principal_id: UUID,
    device_id: UUID | None,
    transport: Literal["native", "browser"],
    browser: BrowserBinding | None,
    policy: SessionPolicy,
    now: datetime,
) -> SessionOutcome:
    """Clean-session commit-owning wrapper. Call only after interactive factors succeed."""
    __tracebackhide__ = True
    _require_clean(session)
    now = _utc(now)
    try:
        _adapter(realm, transport, browser, policy)
        if realm == "admin" and device_id is not None:
            raise _Refused(401, "invalid")
        async with session.begin_nested():
            with session.no_autoflush:
                context = await lock_session_context(
                    session, browser=browser, realm=realm, purpose="signin", now=now
                )
                principal = await _lock_principal(session, principal_id, realm)
                result = await create_session_locked(
                    session,
                    principal=principal,
                    device_id=device_id,
                    context=context,
                    policy=policy,
                    now=now,
                )
                await session.commit()
                return SessionOutcome(result, None)
    except _Refused as refusal:
        return await _rollback_refusal(session, refusal.failure)
    except (DBAPIError, PoolTimeoutError, OSError, TimeoutError):
        return await _rollback_unavailable(session)


def utc_now() -> datetime:
    """The common UTC clock for stream-authority decisions; tests patch it."""
    return datetime.now(UTC)


@dataclass(frozen=True)
class SessionAuthority:
    """One patient session's authority as immutable scalars.

    Captured from a validated row by ``session_authority``; it holds no ORM row, credential
    or secret, so a stream grant can outlive the transaction that produced it.
    """

    session_id: UUID
    user_id: UUID
    device_id: UUID
    device_epoch: int
    token_version: int
    realm: Literal["user"]
    region: str
    issuer: str
    audience: str
    deployment_epoch: UUID
    browser_context_id: UUID | None
    browser_epoch: int | None


def session_authority(row: AuthSession) -> SessionAuthority:
    """Capture a patient device session's scalar authority; never an operator session.

    AuthSession has no region column: the region is the configured policy's, and
    ``validate_session_authority`` requires the row's issuer/audience/deployment to match
    that same policy. A request host is never trusted.
    """
    if (
        row.realm != "user"
        or row.user_id is None
        or row.device_id is None
        or row.device_epoch is None
    ):
        raise ValueError("stream authority requires a patient device session")
    return SessionAuthority(
        session_id=row.id,
        user_id=row.user_id,
        device_id=row.device_id,
        device_epoch=row.device_epoch,
        token_version=row.token_version,
        realm="user",
        region=session_policy(get_settings(), "user").region,
        issuer=row.issuer,
        audience=row.audience,
        deployment_epoch=row.deployment_epoch,
        browser_context_id=row.browser_context_id,
        browser_epoch=row.browser_epoch,
    )


async def lock_session_authority(session: AsyncSession, authority: SessionAuthority) -> None:
    """Take the context → account → device → session locks for one patient session.

    Held to the caller's commit or rollback. Only existence is checked here (a missing or
    inactive account, or a foreign device, raises SessionRefusal); the caller samples its
    clock afterwards and evaluates every predicate with ``validate_session_authority``.
    """
    if authority.browser_context_id is not None:
        await session.execute(
            select(BrowserAuthContext.id)
            .where(BrowserAuthContext.id == authority.browser_context_id)
            .with_for_update()
        )
    await _lock_principal(session, authority.user_id, "user")
    await _lock_device(session, authority.device_id, authority.user_id)
    await session.execute(
        select(AuthSession.id).where(AuthSession.id == authority.session_id).with_for_update()
    )


async def _check_patient(
    session: AsyncSession, *, authority: SessionAuthority, now: datetime, bind_context: bool
) -> AuthSession:
    """Patient session-state validation shared by access JWTs and stream tickets.

    Fresh reads only (``populate_existing``), no positive cache and no deadline extension.
    The refusal order and codes are ``validate_access_session``'s. With
    ``bind_context`` the captured browser context must also be the session's own; an
    access JWT carries no context claim, so that path leaves it to the session row.
    """
    __tracebackhide__ = True
    policy = session_policy(get_settings(), "user")
    with session.no_autoflush:
        chain = (
            await session.execute(
                select(AuthSession)
                .where(AuthSession.id == authority.session_id)
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if chain is None or chain.realm != "user" or chain.user_id != authority.user_id:
            raise _Refused(401, "invalid")
        principal = (
            await session.execute(
                select(User)
                .where(User.id == authority.user_id)
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if principal is None or not principal.is_active:
            raise _Refused(401, "revoked")
        if (
            chain.revoked_at is not None
            or chain.token_version != principal.token_version
            or authority.token_version != principal.token_version
            or (chain.issuer, chain.audience, chain.deployment_epoch)
            != (policy.issuer, policy.audience, policy.deployment_epoch)
            or (
                authority.region,
                authority.issuer,
                authority.audience,
                authority.deployment_epoch,
            )
            != (policy.region, policy.issuer, policy.audience, policy.deployment_epoch)
            or now >= _utc(chain.idle_expires_at)
            or now >= _utc(chain.absolute_expires_at)
        ):
            raise _Refused(401, "revoked")
        if chain.device_id != authority.device_id or chain.device_epoch != authority.device_epoch:
            raise _Refused(401, "invalid")
        device = (
            await session.execute(
                select(UserDevice)
                .where(UserDevice.id == authority.device_id)
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if (
            device is None
            or device.user_id != authority.user_id
            or device.revoked_at is not None
            or device.auth_epoch != chain.device_epoch
        ):
            raise _Refused(401, "device_revoked")
        if bind_context and (chain.browser_context_id, chain.browser_epoch) != (
            authority.browser_context_id,
            authority.browser_epoch,
        ):
            raise _Refused(401, "revoked")
        if chain.browser_context_id is not None:
            context = (
                await session.execute(
                    select(BrowserAuthContext)
                    .where(BrowserAuthContext.id == chain.browser_context_id)
                    .execution_options(populate_existing=True)
                )
            ).scalar_one_or_none()
            if (
                context is None
                or context.state != "active"
                or context.epoch != chain.browser_epoch
                or now >= _utc(context.expires_at)
            ):
                raise _Refused(401, "revoked")
    return chain


async def validate_session_authority(
    session: AsyncSession,
    *,
    authority: SessionAuthority,
    now: datetime | None = None,
    lock: bool = False,
) -> AuthSession:
    """The patient session check every stream decision makes.

    With ``lock`` it first takes the context → account → device → session locks, held to
    the caller's commit or rollback. ``now=None`` samples ``utc_now`` AFTER the locks, so a
    waiter is judged at the instant it proceeds. Raises SessionRefusal(401, ...); the
    caller translates it and never forwards the code to a client.
    """
    __tracebackhide__ = True
    if authority.realm != "user":
        raise _Refused(401, "invalid")
    if lock:
        with session.no_autoflush:
            await lock_session_authority(session, authority)
    instant = _utc(utc_now() if now is None else now)
    return await _check_patient(session, authority=authority, now=instant, bind_context=True)


async def validate_access_session(
    session: AsyncSession, *, payload: dict[str, object], realm: TokenRealm, now: datetime
) -> AuthSession:
    """Fresh authority for one enforced access JWT, on every request; no positive cache.

    ``payload`` has passed decode_token (signature, type, realm, regional claims and the
    typed ``tv``/``sid``/``did``/``de`` bindings). This rereads the principal, session,
    device and browser context and requires each to still match. Targeted sign-out or
    reuse therefore ends this access immediately without an account-version bump.
    The patient branch is the shared ``_check_patient``, so stream tickets and
    access JWTs apply one policy. Raises SessionRefusal(401, ...); the HTTP adapter
    renders it.
    """
    __tracebackhide__ = True
    now = _utc(now)
    try:
        session_id = UUID(str(payload["sid"]))
        principal_id = UUID(str(payload["sub"]))
        device_id = UUID(str(payload["did"])) if realm == "user" else None
    except (KeyError, ValueError):
        raise _Refused(401, "invalid") from None
    version, device_epoch = payload.get("tv"), payload.get("de")
    if type(version) is not int or (realm == "user" and type(device_epoch) is not int):
        raise _Refused(401, "invalid")
    policy = session_policy(get_settings(), realm)
    if realm == "user":
        if device_id is None or not isinstance(device_epoch, int):  # pragma: no cover - above
            raise _Refused(401, "invalid")
        authority = SessionAuthority(
            session_id=session_id,
            user_id=principal_id,
            device_id=device_id,
            device_epoch=device_epoch,
            token_version=version,
            realm="user",
            region=policy.region,
            issuer=policy.issuer,
            audience=policy.audience,
            deployment_epoch=policy.deployment_epoch,
            browser_context_id=None,
            browser_epoch=None,
        )
        return await _check_patient(session, authority=authority, now=now, bind_context=False)
    with session.no_autoflush:
        chain = (
            await session.execute(
                select(AuthSession)
                .where(AuthSession.id == session_id)
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if chain is None or chain.realm != realm or chain.admin_user_id != principal_id:
            raise _Refused(401, "invalid")
        principal = (
            await session.execute(
                select(AdminUser)
                .where(AdminUser.id == principal_id)
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if principal is None or not principal.is_active:
            raise _Refused(401, "revoked")
        if (
            chain.revoked_at is not None
            or chain.token_version != principal.token_version
            or version != principal.token_version
            or (chain.issuer, chain.audience, chain.deployment_epoch)
            != (policy.issuer, policy.audience, policy.deployment_epoch)
            or now >= _utc(chain.idle_expires_at)
            or now >= _utc(chain.absolute_expires_at)
        ):
            raise _Refused(401, "revoked")
        context = None
        if chain.browser_context_id is not None:
            context = (
                await session.execute(
                    select(BrowserAuthContext)
                    .where(BrowserAuthContext.id == chain.browser_context_id)
                    .execution_options(populate_existing=True)
                )
            ).scalar_one_or_none()
            if (
                context is None
                or context.state != "active"
                or context.epoch != chain.browser_epoch
                or now >= _utc(context.expires_at)
            ):
                raise _Refused(401, "revoked")
        if context is None or chain.admin_install_hash != context.secret_hash:
            raise _Refused(401, "revoked")
        if realm == "admin":
            await _operator_assurance(session, chain, principal, now)  # type: ignore[arg-type]
    return chain


async def _operator_assurance(
    session: AsyncSession, chain: AuthSession, principal: AdminUser, now: datetime
) -> None:
    """An admin chain carries authority only with its matching UV assurance row,
    the operator's current credential and version. Refusal is the fixed 401 ``revoked``."""
    from app.services.admin_sessions import validate_operator_assurance_locked

    try:
        await validate_operator_assurance_locked(session, chain=chain, admin=principal, now=now)
    except HTTPException:
        raise _Refused(401, "revoked") from None


@dataclass(frozen=True)
class _Locator:
    credential_id: UUID
    session_id: UUID = field(repr=False)
    envelope: bytes | None = field(repr=False)
    consumed_at: datetime | None
    generation: int
    user_id: UUID | None
    admin_user_id: UUID | None
    device_id: UUID | None
    context_id: UUID | None


async def _locate(session: AsyncSession, digest: str) -> _Locator:
    row = (
        await session.execute(
            select(
                RefreshCredential.id,
                RefreshCredential.session_id,
                RefreshCredential.retry_envelope,
                RefreshCredential.consumed_at,
                RefreshCredential.generation,
                AuthSession.user_id,
                AuthSession.admin_user_id,
                AuthSession.device_id,
                AuthSession.browser_context_id,
            )
            .join(AuthSession, AuthSession.id == RefreshCredential.session_id)
            .where(RefreshCredential.secret_hash == digest)
        )
    ).one_or_none()
    if row is None:
        raise _Refused(401, "invalid")
    return _Locator(*row)


async def _rotation_authority(
    session: AsyncSession,
    locator: _Locator,
    realm: TokenRealm,
    transport: str,
    browser: BrowserBinding | None,
    policy: SessionPolicy,
    now: datetime,
) -> tuple[AuthSession, UserDevice | None]:
    context = await _lock_browser(session, browser, realm)
    principal_id = locator.user_id if realm == "user" else locator.admin_user_id
    if principal_id is None:
        raise _Refused(401, "revoked")
    principal = await _lock_principal(session, principal_id, realm)
    device = None
    if realm == "user":
        if locator.device_id is None:
            raise _Refused(401, "device_revoked")
        device = await _lock_device(session, locator.device_id, principal_id)
    chain = (
        await session.execute(
            select(AuthSession)
            .where(AuthSession.id == locator.session_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if chain is None or chain.realm != realm or chain.token_version != principal.token_version:
        raise _Refused(401, "revoked")
    if (
        chain.issuer != policy.issuer
        or chain.audience != policy.audience
        or chain.deployment_epoch != policy.deployment_epoch
    ):
        raise _Refused(401, "revoked")
    if device and (device.revoked_at is not None or device.auth_epoch != chain.device_epoch):
        raise _Refused(401, "device_revoked")
    if chain.transport != transport or chain.revoked_at is not None:
        raise _Refused(401, "revoked")
    if context is not None and (
        context.state != "active"
        or chain.browser_context_id != context.id
        or chain.browser_epoch != context.epoch
    ):
        raise _Refused(401, "revoked")
    if realm == "admin" and (context is None or chain.admin_install_hash != context.secret_hash):
        raise _Refused(401, "revoked")
    if realm == "admin":
        # Under the operator lock already held: rotation serializes against factor reset.
        await _operator_assurance(session, chain, principal, now)  # type: ignore[arg-type]
    return chain, device


class _RereadEnvelope(Exception):
    """Cleanly release locks before deriving the winner's immutable envelope salt."""


async def record_reuse_locked(session: AsyncSession, chain: AuthSession, now: datetime) -> None:
    """Audit a reuse revocation once and, for a patient (never the shared demo account),
    commit its account notice with it.

    Used by opaque and legacy reuse alike (event key ``refresh_reuse:<sid>``). The notice
    row has no family FK, so this never waits on family erasure under the authority
    locks; ``reuse_alerted_at`` is set with the durable intent, not with delivery. The
    operator realm keeps its separate sink and marks the chain only after it succeeds.
    """
    from app.services.auth_security_notices import enqueue_security_notice, reuse_event_key

    if chain.reuse_alerted_at is not None:
        return
    await record_audit(
        session,
        actor_type=ActorType.user if chain.realm == "user" else ActorType.admin,
        actor_id=str(chain.user_id or chain.admin_user_id),
        action=AuditAction.session_reuse,
        resource=str(chain.id),
    )
    if chain.realm == "user" and chain.user_id is not None:
        # The shared demo account gets no notice: every visitor reads its one bell, and
        # each reused visitor chain would add a row, a mail attempt and a ping.
        account = await session.get(User, chain.user_id)
        if account is None or account.is_demo:
            chain.reuse_alerted_at = now
            return
        await enqueue_security_notice(
            session,
            user_id=chain.user_id,
            session_id=chain.id,
            kind="session_reuse",
            event_key=reuse_event_key(chain.id),
            now=now,
        )
        chain.reuse_alerted_at = now


async def _recover_change_locked(
    session: AsyncSession,
    *,
    locator: _Locator,
    change_id: str,
    realm: TokenRealm,
    transport: str,
    browser: BrowserBinding | None,
    policy: SessionPolicy,
    now: datetime,
) -> SessionOutcome | None:
    """The session a committed change issued, when its own device never got the answer.

    Context and account are locked. None means this credential's chain made no such change,
    and the caller continues exactly as if no change ID had been sent. The replacement must
    pass every check a rotation of it would: signing out, revoking the device, a reset or a
    later change ends recovery too. Its first rotation removes the record.
    """
    __tracebackhide__ = True
    replaced = await session.get(AuthSession, locator.session_id, populate_existing=True)
    if (
        replaced is None
        or replaced.replacement_session_id is None
        or replaced.change_id_hash is None
        or not secrets.compare_digest(replaced.change_id_hash, _hash_change_id(change_id))
    ):
        return None
    # The current credential, or its predecessor when the last rotation answer was lost too.
    if locator.generation < replaced.current_generation - 1:
        raise _Refused(401, "revoked")
    digest = await session.scalar(
        select(RefreshCredential.secret_hash).where(
            RefreshCredential.session_id == replaced.replacement_session_id,
            RefreshCredential.generation == 0,
        )
    )
    if digest is None:
        raise _Refused(401, "revoked")
    chain, _device = await _rotation_authority(
        session, await _locate(session, digest), realm, transport, browser, policy, now
    )
    if (
        chain.user_id != replaced.user_id
        or chain.device_id != replaced.device_id
        or chain.current_generation != 0
    ):
        raise _Refused(401, "revoked")
    # From here the device is proven and still welcome: a refusal asks for a sign-in only.
    if (
        now >= _utc(chain.idle_expires_at)
        or now >= _utc(chain.absolute_expires_at)
        or replaced.change_envelope is None
        or _change_closed(replaced, now)
    ):
        raise _Refused(401, "refresh_expired")
    try:
        raw = _open_retry(
            _change_key(change_id, _envelope_salt(replaced.change_envelope)),
            replaced.change_envelope,
            _change_aad(replaced.id, chain.id),
        )
    except (InvalidTag, ValueError, UnicodeError):
        raise _Refused(401, "refresh_expired") from None
    if hash_refresh(raw) != digest:
        raise _Refused(401, "refresh_expired")
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(chain.user_id),
        action=AuditAction.session_change_recovered,
        resource=str(chain.id),
    )
    return _result(chain, raw)


async def _rotate_locked(
    session: AsyncSession,
    *,
    locator: _Locator,
    chain: AuthSession,
    device: UserDevice | None,
    digest: str,
    operation_hash: str,
    presented: str,
    policy: SessionPolicy,
    now: datetime,
    key: bytes | None,
    salt: bytes,
    candidate: str | None,
) -> SessionOutcome:
    __tracebackhide__ = True
    credentials = (
        await session.scalars(
            select(RefreshCredential)
            .where(
                RefreshCredential.session_id == chain.id,
                RefreshCredential.generation.in_(
                    [locator.generation - 1, locator.generation, locator.generation + 1]
                ),
            )
            .order_by(RefreshCredential.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).all()
    by_generation = {row.generation: row for row in credentials}
    current = by_generation.get(locator.generation)
    if current is None or current.id != locator.credential_id or current.secret_hash != digest:
        raise _Refused(401, "invalid")
    accepted = operation_hash in current.accepted_request_id_hashes
    successor = by_generation.get(current.generation + 1)
    successor_current = (
        successor is not None
        and current.successor_id == successor.id
        and successor.consumed_at is None
        and successor.generation == chain.current_generation
    )
    if current.consumed_at is not None:
        if accepted and not successor_current:
            raise _Refused(409, "refresh_superseded")
        coalescible = (
            successor_current
            and current.grace_until is not None
            and now < _utc(current.grace_until)
        )
        if not accepted and not coalescible:
            await _revoke_chains_locked(session, [chain], now, "refresh_reuse")
            await record_reuse_locked(session, chain, now)
            return SessionOutcome(None, SessionFailure(401, "revoked"))
    elif current.generation != chain.current_generation:
        raise _Refused(401, "invalid")
    if now >= _utc(chain.idle_expires_at) or now >= _utc(chain.absolute_expires_at):
        raise _Refused(401, "refresh_expired")
    if current.consumed_at is not None:
        if (
            not accepted
            and len(current.accepted_request_id_hashes) >= 32
            and current.grace_until is not None
        ):
            raise _Refused(
                429,
                "refresh_retry_limit",
                max(1, math.ceil((_utc(current.grace_until) - now).total_seconds())),
            )
        if current.retry_envelope is None:
            raise _Refused(503, "session_retry_unavailable", 5)
        if current.retry_envelope != locator.envelope:
            raise _RereadEnvelope
        try:
            if key is None:
                raise ValueError("invalid retry envelope")
            raw = _open_retry(
                key, current.retry_envelope, _retry_aad(chain, current, policy.region)
            )
            if successor is None or hash_refresh(raw) != successor.secret_hash:
                raise ValueError("invalid retry envelope")
        except (InvalidTag, ValueError, UnicodeError):
            raise _Refused(503, "session_retry_unavailable", 5) from None
        if not accepted:
            current.accepted_request_id_hashes = [
                *current.accepted_request_id_hashes,
                operation_hash,
            ]
        return _result(chain, raw)
    if current.generation == 0:
        exchanges = (
            await session.scalars(
                select(LegacyRefreshExchange)
                .where(LegacyRefreshExchange.session_id == chain.id)
                .order_by(LegacyRefreshExchange.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).all()
        if any(operation_hash in exchange.accepted_request_id_hashes for exchange in exchanges):
            return _result(chain, presented)
    predecessor = by_generation.get(current.generation - 1)
    if (
        predecessor
        and predecessor.successor_id == current.id
        and operation_hash in predecessor.accepted_request_id_hashes
    ):
        return _result(chain, presented)
    if candidate is None or key is None:
        raise _Refused(503, "session_retry_unavailable", 5)
    successor = RefreshCredential(
        id=uuid4(),
        session_id=chain.id,
        generation=current.generation + 1,
        secret_hash=hash_refresh(candidate),
        issued_at=now,
    )
    session.add(successor)
    # Insert before assigning its self-FK on the predecessor.
    await session.flush()
    current.consumed_at, current.request_id_hash = now, operation_hash
    current.accepted_request_id_hashes = [operation_hash]
    current.successor_id, current.grace_until = successor.id, now + timedelta(seconds=30)
    current.retry_envelope = _seal_retry(
        key, salt, candidate, _retry_aad(chain, current, policy.region)
    )
    if predecessor:
        predecessor.retry_envelope = None
    if current.generation == 0:
        await session.execute(
            update(LegacyRefreshExchange)
            .where(LegacyRefreshExchange.session_id == chain.id)
            .values(retry_envelope=None)
        )
        # The device holds this session: the change that issued it needs no recovery.
        await session.execute(
            update(AuthSession)
            .where(AuthSession.replacement_session_id == chain.id)
            .values(replacement_session_id=None, change_envelope=None)
            .execution_options(synchronize_session=False)
        )
    chain.current_generation = successor.generation
    chain.last_refreshed_at = now
    chain.idle_expires_at = min(
        _utc(chain.absolute_expires_at), now + timedelta(seconds=policy.idle_seconds)
    )
    if device:
        await session.execute(
            update(UserDevice)
            .where(UserDevice.id == device.id)
            .values(last_seen_at=now)
            .execution_options(synchronize_session=False)
        )
    return _result(chain, candidate)


async def _write_reuse_notice_after_commit(
    session: AsyncSession, chain_id: UUID, now: datetime, writer: ReuseNoticeWriter
) -> None:
    """Notice FKs may wait on family erasure; never retain revocation's row locks.

    Patient: deliver the durable intent the revocation already committed. The marker no
    longer suppresses delivery; pending intent does, and a failure leaves it for the
    minute cron. Operator: its own sink, marked only after it succeeds.
    """
    from app.services.auth_security_notices import (
        notice_delivered_mail,
        pending_notice_id,
        reuse_event_key,
    )

    try:
        chain = await session.get(AuthSession, chain_id, populate_existing=True)
        if chain is None:
            await session.rollback()
            return
        if chain.realm == "user":
            notice_id = await pending_notice_id(session, reuse_event_key(chain_id))
            if notice_id is None:
                await session.rollback()
                return
            await writer(session, chain, now)
            await session.flush()
            await session.commit()
            try:
                await notice_delivered_mail(session, notice_id)
            except Exception:  # noqa: BLE001 - advisory mail never affects the committed cut
                await _rollback_unavailable(session)
            return
        if chain.reuse_alerted_at is not None:
            await session.rollback()
            return
        await writer(session, chain, now)
        chain.reuse_alerted_at = now
        await session.flush()
        await session.commit()
    except (SessionNoticeUnavailable, DBAPIError, PoolTimeoutError, OSError, TimeoutError):
        # Delivery failure must never undo or replace the already committed access cut.
        await _rollback_unavailable(session)


async def rotate(
    session: AsyncSession,
    *,
    presented: str,
    request_id: str,
    realm: TokenRealm,
    transport: Literal["native", "browser"],
    browser: BrowserBinding | None,
    policy: SessionPolicy,
    now: datetime,
    write_reuse_notice: ReuseNoticeWriter,
    change_id: str | None = None,
) -> SessionOutcome:
    """Commit authority changes before responding; reuse notices follow without those locks.

    ``change_id`` (patient only) names a session-replacing change whose answer the client never
    got: a committed one answers with the session it issued, an uncommitted one is ruled out."""
    __tracebackhide__ = True
    if change_id is not None:
        change_id = _SecretString(change_id)
    presented, request_id = _SecretString(presented), _SecretString(request_id)
    _require_clean(session)
    now = _utc(now)
    try:
        _adapter(realm, transport, browser, policy)
        parsed = _decode_refresh(presented)
        if (
            parsed is None
            or parsed[:2] != (policy.region, realm)
            or _decode_random(request_id) is None
        ):
            raise _Refused(401, "invalid")
        digest, operation_hash = hash_refresh(presented), hash_request_id(request_id)
        notice_id = None
        with session.no_autoflush:
            for attempt in range(2):
                try:
                    async with session.begin_nested():
                        locator = await _locate(session, digest)
                        if change_id is not None and locator.user_id is not None:
                            # Before reading the change: one still committing holds these.
                            await _lock_browser(session, browser, realm)
                            await _lock_principal(session, locator.user_id, realm)
                            recovered = await _recover_change_locked(
                                session,
                                locator=locator,
                                change_id=change_id,
                                realm=realm,
                                transport=transport,
                                browser=browser,
                                policy=policy,
                                now=now,
                            )
                            if recovered is not None:
                                await session.commit()
                                return recovered
                        candidate, key = None, None
                        salt = b""
                        if locator.consumed_at is None:
                            candidate, salt = _mint_refresh(policy, realm), secrets.token_bytes(16)
                            key = _retry_key(parsed[2], salt)
                        elif locator.envelope is not None:
                            try:
                                salt = _envelope_salt(locator.envelope)
                            except ValueError:
                                pass  # Authority is rechecked before disclosing retry failure.
                            else:
                                key = _retry_key(parsed[2], salt)
                        chain, device = await _rotation_authority(
                            session, locator, realm, transport, browser, policy, now
                        )
                        if change_id is not None and realm == "user":
                            chain.change_id_hash = _hash_change_id(change_id)
                        outcome = await _rotate_locked(
                            session,
                            locator=locator,
                            chain=chain,
                            device=device,
                            digest=digest,
                            operation_hash=operation_hash,
                            presented=presented,
                            policy=policy,
                            now=now,
                            key=key,
                            salt=salt,
                            candidate=candidate,
                        )
                        if outcome.failure is not None:
                            notice_id = chain.id
                        await session.flush()
                        await session.commit()
                    break
                except _RereadEnvelope:
                    await session.rollback()
                    if attempt == 0:
                        continue
                    raise _Refused(503, "session_retry_unavailable", 5) from None
            else:
                raise AssertionError("unreachable rotation restart")
        if notice_id is not None:
            await _write_reuse_notice_after_commit(session, notice_id, now, write_reuse_notice)
        return outcome
    except _Refused as refusal:
        return await _rollback_refusal(session, refusal.failure)
    except (SessionNoticeUnavailable, DBAPIError, PoolTimeoutError, OSError, TimeoutError):
        return await _rollback_unavailable(session)


type _PruneLocator = Row[UUID, str, UUID | None, UUID | None, UUID | None, UUID | None]


class _PruneBusy(Exception):
    """Roll back this candidate's savepoint rather than retaining partial locks."""


async def _prune_lock[PrunedRow: Base](
    session: AsyncSession, model: type[PrunedRow], *conditions: ColumnExpressionArgument[bool]
) -> PrunedRow:
    __tracebackhide__ = True
    row = (
        await session.execute(
            select(model)
            .where(*conditions)
            .with_for_update(skip_locked=True, key_share=model in (User, AdminUser))
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if row is None:
        raise _PruneBusy
    return row


async def _prune_chain_locks(
    session: AsyncSession, locator: _PruneLocator
) -> tuple[AuthSession, User | AdminUser, UserDevice | None, BrowserAuthContext | None]:
    """Locator is only a hint. Every authority row is reread in the shared order."""
    __tracebackhide__ = True
    context = None
    if locator.browser_context_id:
        context = await _prune_lock(
            session, BrowserAuthContext, BrowserAuthContext.id == locator.browser_context_id
        )
    principal: User | AdminUser
    if locator.realm == "user":
        principal = await _prune_lock(session, User, User.id == locator.user_id)
    else:
        principal = await _prune_lock(session, AdminUser, AdminUser.id == locator.admin_user_id)
    device = None
    if locator.device_id:
        device = await _prune_lock(session, UserDevice, UserDevice.id == locator.device_id)
    chain = await _prune_lock(session, AuthSession, AuthSession.id == locator.id)
    return chain, principal, device, context


async def _prune_chain(
    session: AsyncSession, locator: _PruneLocator, policy: SessionPolicy, now: datetime, budget: int
) -> int:
    __tracebackhide__ = True
    chain, principal, device, context = await _prune_chain_locks(session, locator)
    expired = now >= _utc(chain.idle_expires_at) or now >= _utc(chain.absolute_expires_at)
    valid = (
        chain.revoked_at is None
        and principal.is_active
        and chain.token_version == principal.token_version
        and chain.deployment_epoch == policy.deployment_epoch
        and (
            device is None
            or (
                device.user_id == chain.user_id
                and device.revoked_at is None
                and device.auth_epoch == chain.device_epoch
            )
        )
        and (
            context is None
            or (
                context.state == "active"
                and context.epoch == chain.browser_epoch
                and now < _utc(context.expires_at)
            )
        )
    )
    proof = valid and chain.realm == "user" and chain.transport == "native"
    detail_due = now >= _utc(chain.absolute_expires_at) + timedelta(days=30)
    # A replaced chain outlives its unused replacement, so a phone that was offline for weeks
    # is still told to sign in again and never reads as an unknown device.
    remove_chain = detail_due and not proof and chain.replacement_session_id is None
    credential_filter = RefreshCredential.session_id == chain.id
    if not remove_chain:
        credential_filter &= or_(
            RefreshCredential.retry_envelope.is_not(None) & (expired or not valid),
            (RefreshCredential.generation < chain.current_generation - 1) & (detail_due and proof),
        )
    # Oldest generations first avoids SET NULL work on a surviving predecessor.
    # Lock the selected bounded subset in UUID order, as all credential writers do.
    selected = select(RefreshCredential.id).where(credential_filter)
    if not remove_chain:
        selected = selected.order_by(RefreshCredential.retry_envelope.is_(None))
    selected = selected.order_by(RefreshCredential.generation).limit(budget)
    credentials = list(
        (
            await session.scalars(
                select(RefreshCredential)
                .where(RefreshCredential.id.in_(selected))
                .order_by(RefreshCredential.id)
                .with_for_update(skip_locked=True)
                .execution_options(populate_existing=True)
            )
        ).all()
    )
    changed = 0
    for credential in credentials:
        if remove_chain or (
            detail_due and proof and credential.generation < chain.current_generation - 1
        ):
            await session.delete(credential)
        else:
            credential.retry_envelope = None
        changed += 1
    legacy_filter = LegacyRefreshExchange.session_id == chain.id
    if not remove_chain:
        legacy_filter &= LegacyRefreshExchange.retry_envelope.is_not(None)
    legacy = list(
        (
            await session.scalars(
                select(LegacyRefreshExchange)
                .where(legacy_filter)
                .order_by(LegacyRefreshExchange.id)
                .limit(budget - changed)
                .with_for_update(skip_locked=True)
                .execution_options(populate_existing=True)
            )
        ).all()
    )
    for exchange in legacy:
        exchange.retry_envelope = None
        if remove_chain:
            exchange.session_id = None
        changed += 1
    if chain.change_envelope is not None and changed < budget and _change_closed(chain, now):
        chain.change_envelope = None
        changed += 1
    await session.flush()
    if remove_chain and changed < budget:
        has_credentials = await session.scalar(
            select(exists().where(RefreshCredential.session_id == chain.id))
        )
        has_legacy = await session.scalar(
            select(exists().where(LegacyRefreshExchange.session_id == chain.id))
        )
        if not has_credentials and not has_legacy:
            await session.delete(chain)
            changed += 1
    return changed


async def prune(
    session: AsyncSession, *, policy: SessionPolicy, now: datetime, batch: int = 500
) -> int:
    """Change/delete at most `batch` rows; caller commits. No dormant scheduler hook.

    Drain children before deleting their parent, including SET NULL legacy refs, so
    cascades cannot exceed the budget. Every lock skips contention; a failed
    candidate releases its partial locks via SAVEPOINT before another is considered.
    """
    __tracebackhide__ = True
    if batch <= 0:
        raise ValueError("prune batch must be positive")
    if session.new or session.dirty or session.deleted:
        raise ValueError("prune requires no pending caller writes")
    now = _utc(now)
    cutoff = now - timedelta(days=30)
    count = 0
    # These are candidate filters only; all conditions are rechecked after locking.
    patient_valid = exists(
        select(User.id).where(
            User.id == AuthSession.user_id,
            User.is_active.is_(True),
            User.token_version == AuthSession.token_version,
        )
    )
    operator_valid = exists(
        select(AdminUser.id).where(
            AdminUser.id == AuthSession.admin_user_id,
            AdminUser.is_active.is_(True),
            AdminUser.token_version == AuthSession.token_version,
        )
    )
    device_valid = exists(
        select(UserDevice.id).where(
            UserDevice.id == AuthSession.device_id,
            UserDevice.user_id == AuthSession.user_id,
            UserDevice.revoked_at.is_(None),
            UserDevice.auth_epoch == AuthSession.device_epoch,
        )
    )
    context_valid = exists(
        select(BrowserAuthContext.id).where(
            BrowserAuthContext.id == AuthSession.browser_context_id,
            BrowserAuthContext.epoch == AuthSession.browser_epoch,
            BrowserAuthContext.state == "active",
            BrowserAuthContext.expires_at > now,
        )
    )
    valid = (
        AuthSession.revoked_at.is_(None)
        & (AuthSession.deployment_epoch == policy.deployment_epoch)
        & or_(
            (AuthSession.realm == "user") & patient_valid & device_valid,
            (AuthSession.realm == "admin") & operator_valid,
        )
        & or_(AuthSession.transport == "native", context_valid)
    )
    proof = valid & (AuthSession.realm == "user") & (AuthSession.transport == "native")
    expired = or_(AuthSession.idle_expires_at <= now, AuthSession.absolute_expires_at <= now)
    transient = or_(
        exists(
            select(RefreshCredential.id).where(
                RefreshCredential.session_id == AuthSession.id,
                RefreshCredential.retry_envelope.is_not(None),
            )
        ),
        exists(
            select(LegacyRefreshExchange.id).where(
                LegacyRefreshExchange.session_id == AuthSession.id,
                LegacyRefreshExchange.retry_envelope.is_not(None),
            )
        ),
    )
    obsolete = exists(
        select(RefreshCredential.id).where(
            RefreshCredential.session_id == AuthSession.id,
            RefreshCredential.generation < AuthSession.current_generation - 1,
        )
    )
    with session.no_autoflush:
        candidates = (
            await session.execute(
                select(
                    AuthSession.id,
                    AuthSession.realm,
                    AuthSession.user_id,
                    AuthSession.admin_user_id,
                    AuthSession.device_id,
                    AuthSession.browser_context_id,
                )
                .where(
                    or_(
                        ((expired | ~valid) & transient),
                        AuthSession.change_envelope.is_not(None)
                        & (AuthSession.revoked_at <= now - CHANGE_RECOVERY),
                        (AuthSession.absolute_expires_at <= cutoff)
                        & AuthSession.replacement_session_id.is_(None)
                        & (~proof | obsolete),
                    )
                )
                .order_by(AuthSession.id)
                .limit(batch)
            )
        ).all()
        for locator in candidates:
            if count == batch:
                break
            try:
                async with session.begin_nested():
                    changed = await _prune_chain(session, locator, policy, now, batch - count)
                    await session.flush()
                    count += changed
            except _PruneBusy:
                continue
        # Legacy sources have independent expiry, including SET NULL tombstones.
        sources = (
            await session.execute(
                select(LegacyRefreshExchange.id, LegacyRefreshExchange.session_id)
                .where(
                    or_(
                        LegacyRefreshExchange.source_expires_at <= now,
                        LegacyRefreshExchange.session_id.is_(None)
                        & LegacyRefreshExchange.retry_envelope.is_not(None),
                    )
                )
                .order_by(LegacyRefreshExchange.id)
                .limit(batch - count)
            )
        ).all()
        for source in sources:
            try:
                async with session.begin_nested():
                    if source.session_id:
                        source_locator = (
                            await session.execute(
                                select(
                                    AuthSession.id,
                                    AuthSession.realm,
                                    AuthSession.user_id,
                                    AuthSession.admin_user_id,
                                    AuthSession.device_id,
                                    AuthSession.browser_context_id,
                                ).where(AuthSession.id == source.session_id)
                            )
                        ).one_or_none()
                        if source_locator is None:
                            raise _PruneBusy
                        await _prune_chain_locks(session, source_locator)
                    row = await _prune_lock(
                        session, LegacyRefreshExchange, LegacyRefreshExchange.id == source.id
                    )
                    if _utc(row.source_expires_at) <= now:
                        await session.delete(row)
                    elif row.session_id is None and row.retry_envelope is not None:
                        row.retry_envelope = None
                    else:
                        raise _PruneBusy
                    await session.flush()
                    count += 1
            except _PruneBusy:
                continue
        contexts = list(
            (
                await session.scalars(
                    select(BrowserAuthContext.id)
                    .where(
                        BrowserAuthContext.expires_at <= now,
                        ~exists(
                            select(AuthSession.id).where(
                                AuthSession.browser_context_id == BrowserAuthContext.id
                            )
                        ),
                    )
                    .order_by(BrowserAuthContext.id)
                    .limit(batch - count)
                )
            ).all()
        )
        for context_id in contexts:
            if count == batch:
                break
            try:
                async with session.begin_nested():
                    context_row = await _prune_lock(
                        session, BrowserAuthContext, BrowserAuthContext.id == context_id
                    )
                    dependent = await session.scalar(
                        select(AuthSession.id)
                        .where(AuthSession.browser_context_id == context_id)
                        .limit(1)
                    )
                    if dependent is not None or _utc(context_row.expires_at) > now:
                        raise _PruneBusy
                    legacy_refs = list(
                        (
                            await session.scalars(
                                select(LegacyRefreshExchange)
                                .where(LegacyRefreshExchange.browser_context_id == context_id)
                                .order_by(LegacyRefreshExchange.id)
                                .limit(batch - count)
                                .with_for_update(skip_locked=True)
                                .execution_options(populate_existing=True)
                            )
                        ).all()
                    )
                    for exchange in legacy_refs:
                        exchange.browser_context_id = None
                        count += 1
                    await session.flush()
                    if count < batch and not await session.scalar(
                        select(
                            exists().where(LegacyRefreshExchange.browser_context_id == context_id)
                        )
                    ):
                        await session.delete(context_row)
                        await session.flush()
                        count += 1
            except _PruneBusy:
                continue
        steps = (
            await session.execute(
                select(TotpUsedStep.user_id, TotpUsedStep.factor_id, TotpUsedStep.timestep)
                .where(TotpUsedStep.consumed_at < now - timedelta(minutes=10))
                .order_by(TotpUsedStep.user_id, TotpUsedStep.factor_id, TotpUsedStep.timestep)
                .limit(batch - count)
            )
        ).all()
        for step in steps:
            try:
                async with session.begin_nested():
                    await _prune_lock(session, User, User.id == step.user_id)
                    step_row = await _prune_lock(
                        session,
                        TotpUsedStep,
                        TotpUsedStep.user_id == step.user_id,
                        TotpUsedStep.factor_id == step.factor_id,
                        TotpUsedStep.timestep == step.timestep,
                    )
                    if _utc(step_row.consumed_at) >= now - timedelta(minutes=10):
                        raise _PruneBusy
                    await session.delete(step_row)
                    await session.flush()
                    count += 1
            except _PruneBusy:
                continue
    return count


async def consume_totp_step(
    session: AsyncSession, *, user_id: UUID, factor_id: str, timestep: int, now: datetime
) -> bool:
    """Consume once across all operation purposes; caller commits with its mutation.

    A committed duplicate will later render: “That code was already used. Wait for a
    new code and try again.” No endpoint consumes steps during prepare.
    """
    with session.no_autoflush:
        await lock_credential_user(session, user_id)
        insert = sqlite_insert if session.get_bind().dialect.name == "sqlite" else pg_insert
        statement = (
            insert(TotpUsedStep)
            .values(user_id=user_id, factor_id=factor_id, timestep=timestep, consumed_at=now)
            .on_conflict_do_nothing(index_elements=["user_id", "factor_id", "timestep"])
            .returning(TotpUsedStep.user_id)
        )
        return (await session.execute(statement)).scalar_one_or_none() is not None
