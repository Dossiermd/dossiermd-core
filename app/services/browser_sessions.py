"""Commit-owning context reservations and scoped logout; context lock always comes first."""

import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import and_, or_, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AdminUser, AuthSession, BrowserAuthContext, User, UserDevice
from app.security.browser_transport import CONTEXT_MAX_AGE, session_error
from app.security.tokens import TokenRealm
from app.services import sessions as core


@dataclass(frozen=True)
class ContextResult:
    context_id: UUID
    epoch: int
    secret: str | None = field(repr=False)
    set_cookie: bool


@dataclass(frozen=True)
class ContextLogoutResult:
    clear_refresh: bool


def _now() -> datetime:
    from datetime import UTC

    return datetime.now(UTC)


async def _context(
    session: AsyncSession, secret: str | None, realm: TokenRealm, *, lock: bool = True
) -> BrowserAuthContext | None:
    __tracebackhide__ = True
    if not secret or core._decode_random(secret) is None:
        return None
    query = select(BrowserAuthContext).where(
        BrowserAuthContext.secret_hash == core.hash_browser_secret(secret, realm)
    )
    if lock:
        query = query.with_for_update()
    return (
        await session.execute(query.execution_options(populate_existing=True))
    ).scalar_one_or_none()


def _live(row: BrowserAuthContext | None, now: datetime) -> BrowserAuthContext:
    if row is None or core._utc(row.expires_at) <= now:
        raise session_error(409, "auth_context_superseded")
    return row


async def capture_binding(
    session: AsyncSession, *, secret: str | None, realm: TokenRealm, epoch: int, now: datetime
) -> core.BrowserBinding:
    """An unlocked locator only; create/rotate recheck authority under the context lock."""
    __tracebackhide__ = True
    core._require_clean(session)
    try:
        row = _live(await _context(session, secret, realm, lock=False), core._utc(now))
        binding = core.BrowserBinding(row.id, epoch, secret or "")
        await session.rollback()
        return binding
    except (DBAPIError, PoolTimeoutError, OSError, TimeoutError):
        await core._rollback_unavailable(session)
        raise session_error(503, "session_unavailable", 5) from None
    except HTTPException:
        await session.rollback()
        raise


async def retire_context_chains_locked(
    session: AsyncSession,
    *,
    context: BrowserAuthContext,
    realm: TokenRealm,
    target_epoch: int,
    now: datetime,
    reason: str,
) -> list[AuthSession]:
    """Caller holds context; lock every principal/device before any session/credential."""
    locators = (
        await session.execute(
            select(AuthSession.user_id, AuthSession.admin_user_id, AuthSession.device_id).where(
                AuthSession.browser_context_id == context.id,
                AuthSession.realm == realm,
                AuthSession.browser_epoch <= target_epoch,
            )
        )
    ).all()
    model = User if realm == "user" else AdminUser
    ids = sorted(
        {row.user_id if realm == "user" else row.admin_user_id for row in locators}, key=str
    )
    if ids:
        await session.execute(
            select(model)
            .where(model.id.in_(ids))
            .order_by(model.id)
            .with_for_update(key_share=True)
            .execution_options(populate_existing=True)
        )
    devices = sorted({row.device_id for row in locators if row.device_id is not None}, key=str)
    if devices:
        await session.execute(
            select(UserDevice)
            .where(UserDevice.id.in_(devices))
            .order_by(UserDevice.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    chains = list(
        (
            await session.scalars(
                select(AuthSession)
                .where(
                    AuthSession.browser_context_id == context.id,
                    AuthSession.realm == realm,
                    AuthSession.browser_epoch <= target_epoch,
                )
                .order_by(AuthSession.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).all()
    )
    await core._revoke_chains_locked(session, chains, now, reason)
    return chains


async def read_context(
    session: AsyncSession, *, secret: str | None, realm: TokenRealm, now: datetime
) -> ContextResult:
    __tracebackhide__ = True
    core._require_clean(session)
    now = core._utc(now)
    try:
        async with session.begin_nested():
            row = await _context(session, secret, realm)
            if row is None or core._utc(row.expires_at) <= now:
                # A cookie whose context is gone (a reset or restored database, or expiry) can
                # authorise nothing, and it is HttpOnly: refusing the read would lock this browser
                # out of every sign-in until its owner cleared the site's cookies. Start afresh,
                # never adopting the presented secret.
                secret = core._SecretString(secrets.token_urlsafe(32))
                row = BrowserAuthContext(
                    id=uuid4(),
                    secret_hash=core.hash_browser_secret(secret, realm),
                    epoch=0,
                    state="reserved",
                    created_at=now,
                    expires_at=now + timedelta(seconds=CONTEXT_MAX_AGE),
                )
                session.add(row)
                result = ContextResult(row.id, row.epoch, secret, True)
            else:
                result = ContextResult(row.id, row.epoch, None, False)
            await session.commit()
            return result
    except HTTPException:
        await session.rollback()
        raise
    except (DBAPIError, PoolTimeoutError, OSError, TimeoutError):
        await core._rollback_unavailable(session)
        raise session_error(503, "session_unavailable", 5) from None


async def begin_signin(
    session: AsyncSession,
    *,
    secret: str,
    realm: TokenRealm,
    expected_epoch: int,
    operation_id: str,
    now: datetime,
) -> ContextResult:
    __tracebackhide__ = True
    core._require_clean(session)
    now = core._utc(now)
    try:
        async with session.begin_nested():
            row = _live(await _context(session, secret, realm), now)
            if (
                core._decode_random(operation_id) is None
                or type(expected_epoch) is not int
                or expected_epoch < 0
            ):
                raise session_error(400, "invalid_context_epoch")
            operation_hash = core.hash_request_id(operation_id)
            if (
                row.last_operation_id_hash == operation_hash
                and row.last_operation_kind == "begin_signin"
                and row.last_operation_result_epoch == row.epoch
                and expected_epoch + 1 == row.epoch
            ):
                result = ContextResult(row.id, row.epoch, secret, True)
            else:
                if (
                    row.epoch != expected_epoch
                    or row.epoch >= 2**63 - 1
                    or row.last_operation_id_hash == operation_hash
                ):
                    raise session_error(409, "auth_context_superseded")
                await retire_context_chains_locked(
                    session,
                    context=row,
                    realm=realm,
                    target_epoch=row.epoch,
                    now=now,
                    reason="new_signin",
                )
                row.epoch += 1
                row.state = "reserved"
                row.last_operation_id_hash = operation_hash
                row.last_operation_kind = "begin_signin"
                row.last_operation_result_epoch = row.epoch
                row.expires_at = now + timedelta(seconds=CONTEXT_MAX_AGE)
                result = ContextResult(row.id, row.epoch, secret, True)
            await session.commit()
            return result
    except HTTPException:
        await session.rollback()
        raise
    except (DBAPIError, PoolTimeoutError, OSError, TimeoutError):
        await core._rollback_unavailable(session)
        raise session_error(503, "session_unavailable", 5) from None


async def logout_context(
    session: AsyncSession,
    *,
    secret: str | None,
    realm: TokenRealm,
    context_id: UUID,
    target_epoch: int,
    operation_id: str,
    now: datetime,
) -> ContextLogoutResult:
    __tracebackhide__ = True
    core._require_clean(session)
    now = core._utc(now)
    try:
        async with session.begin_nested():
            row = await _context(session, secret, realm)
            if row is None or row.id != context_id:
                await session.commit()
                return ContextLogoutResult(False)
            _live(row, now)
            if (
                type(target_epoch) is not int
                or target_epoch < 0
                or core._decode_random(operation_id) is None
            ):
                raise session_error(400, "invalid_context_epoch")
            if target_epoch > row.epoch or row.epoch >= 2**63 - 1:
                raise session_error(409, "auth_context_superseded")
            clear = target_epoch == row.epoch
            if clear:
                row.epoch += 1
                row.state = "signed_out"
                row.last_operation_id_hash = core.hash_request_id(operation_id)
                row.last_operation_kind = "logout"
                row.last_operation_result_epoch = row.epoch
            retired = await retire_context_chains_locked(
                session,
                context=row,
                realm=realm,
                target_epoch=target_epoch,
                now=now,
                reason="logout",
            )
            newer = await session.scalar(
                select(AuthSession.id)
                .where(
                    AuthSession.revoked_at.is_(None),
                    or_(
                        and_(
                            AuthSession.browser_context_id == row.id,
                            AuthSession.browser_epoch > target_epoch,
                        ),
                        *(
                            and_(
                                AuthSession.device_id == chain.device_id,
                                AuthSession.device_epoch > chain.device_epoch,
                            )
                            for chain in retired
                            if chain.device_id is not None and chain.device_epoch is not None
                        ),
                    ),
                )
                .limit(1)
            )
            await session.commit()
            return ContextLogoutResult(clear and newer is None)
    except HTTPException:
        await session.rollback()
        raise
    except (DBAPIError, PoolTimeoutError, OSError, TimeoutError):
        await core._rollback_unavailable(session)
        raise session_error(503, "session_unavailable", 5) from None
