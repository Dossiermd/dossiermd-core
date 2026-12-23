"""Isolated historical patient exchange. Normal JWT validation has no legacy bypass."""

import hashlib
import json
import math
import secrets
from datetime import datetime, timedelta
from typing import Literal, cast
from uuid import UUID

import jwt
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.config import Settings, get_settings
from app.models import AuthSession, LegacyRefreshExchange, RefreshCredential, User
from app.models.audit import ActorType, AuditAction
from app.security.tokens import JWT_ALGORITHM, TokenRealm
from app.services import sessions as core


def _legacy_digest(presented: str) -> str:
    __tracebackhide__ = True
    return hashlib.sha256(b"dossiermd/legacy-refresh/v1\0" + presented.encode()).hexdigest()


def _retry_key(presented: str, salt: bytes) -> bytes:
    __tracebackhide__ = True
    return core._SecretBytes(
        HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=salt,
            info=b"dossiermd/legacy-exchange-retry/v1",
        ).derive(presented.encode())
    )


def _aad(row: LegacyRefreshExchange, policy: core.SessionPolicy) -> bytes:
    return json.dumps(
        [
            str(row.session_id),
            0,
            row.realm,
            policy.region,
            row.secret_hash,
            row.accepted_request_id_hashes[0],
        ],
        separators=(",", ":"),
    ).encode()


def _historical_claims(
    presented: str, settings: Settings, policy: core.SessionPolicy, now: datetime
) -> tuple[UUID, UUID | None, datetime, datetime, int, int | None]:
    """The isolated historical patient validator (never decode_token, no legacy flag).

    Older refresh JWTs may lack ``realm`` and the regional claims; prepare-minted ones
    carry ``realm``/``iss``/``av`` and a device epoch ``de``. Whatever is
    present must match exactly and be correctly typed, and ``sid`` (opaque-era authority)
    always refuses (``invalid``). A well-formed token issued at or after the immutable
    issuance cutoff answers ``refresh_expired``.
    """
    __tracebackhide__ = True
    try:
        payload = jwt.decode(
            presented,
            settings.jwt_secret.get_secret_value(),
            algorithms=[JWT_ALGORITHM],
            options={
                "verify_exp": False,
                "verify_iat": False,
                "verify_nbf": False,
                "verify_aud": False,
                "require": ["sub", "iat", "exp", "tv", "type"],
            },
        )
        if payload["type"] != "refresh" or payload.get("realm", "user") != "user":
            raise ValueError
        if any(type(payload[k]) is not int for k in ("iat", "exp", "tv")) or payload["tv"] < 0:
            raise ValueError
        issued = datetime.fromtimestamp(payload["iat"], tz=now.tzinfo)
        expiry = datetime.fromtimestamp(payload["exp"], tz=now.tzinfo)
        cutoff = settings.legacy_issuance_cutoff
        if cutoff is None or issued > now or expiry <= issued:
            raise ValueError
        if "sid" in payload:
            raise ValueError
        device_epoch = payload.get("de")
        if "de" in payload and (
            type(device_epoch) is not int or device_epoch < 0 or "did" not in payload
        ):
            raise ValueError
        for name, expected in (
            ("iss", policy.issuer),
            ("aud", policy.audience),
            ("av", str(policy.deployment_epoch)),
        ):
            if name in payload and (
                not isinstance(payload[name], str) or payload[name] != expected
            ):
                raise ValueError
        if "nbf" in payload and (
            type(payload["nbf"]) is not int or payload["nbf"] > now.timestamp()
        ):
            raise ValueError
        if not isinstance(payload["sub"], str) or (
            "did" in payload and not isinstance(payload["did"], str)
        ):
            raise ValueError
        principal_id = UUID(payload["sub"])
        device_id = UUID(payload["did"]) if "did" in payload else None
    except (jwt.PyJWTError, ValueError, TypeError, OverflowError, OSError, KeyError):
        raise core._Refused(401, "invalid") from None
    if issued >= cutoff:
        # A well-formed token prepare minted at or after the
        # cutoff means sign in again, never a wipe (the configuration-gap rule).
        raise core._Refused(401, "refresh_expired")
    return principal_id, device_id, issued, expiry, payload["tv"], device_epoch


def _migration_configured(settings: Settings) -> bool:
    """Complete, attested migration configuration: cutoff < deadline <= cutoff + 30 days."""
    cutoff, until = settings.legacy_issuance_cutoff, settings.legacy_refresh_until
    return bool(
        cutoff
        and until
        and settings.legacy_regional_keys_attested
        and cutoff < until <= cutoff + timedelta(days=30)
    )


async def _lookup(
    session: AsyncSession, digest: str, *, lock: bool = False
) -> LegacyRefreshExchange | None:
    query = select(LegacyRefreshExchange).where(LegacyRefreshExchange.secret_hash == digest)
    if lock:
        query = query.with_for_update()
    return (
        await session.execute(query.execution_options(populate_existing=True))
    ).scalar_one_or_none()


async def _retry_locked(
    session: AsyncSession,
    row: LegacyRefreshExchange,
    chain: AuthSession,
    *,
    envelope: bytes | None,
    key: bytes,
    operation_hash: str,
    policy: core.SessionPolicy,
    now: datetime,
) -> core.SessionOutcome:
    __tracebackhide__ = True
    accepted = operation_hash in row.accepted_request_id_hashes
    current = await session.scalar(
        select(RefreshCredential)
        .where(RefreshCredential.session_id == chain.id, RefreshCredential.generation == 0)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    successor_current = (
        current is not None and current.consumed_at is None and chain.current_generation == 0
    )
    if accepted and not successor_current:
        raise core._Refused(409, "refresh_superseded")
    coalescible = (
        successor_current and row.grace_until is not None and now < core._utc(row.grace_until)
    )
    if not accepted and not coalescible:
        await core._revoke_chains_locked(session, [chain], now, "legacy_refresh_reuse")
        # Same durable account notice as opaque reuse (event key refresh_reuse:<sid>).
        await core.record_reuse_locked(session, chain, now)
        return core.SessionOutcome(None, core.SessionFailure(401, "revoked"))
    if now >= core._utc(chain.idle_expires_at) or now >= core._utc(chain.absolute_expires_at):
        raise core._Refused(401, "refresh_expired")
    if not accepted and len(row.accepted_request_id_hashes) >= 32:
        raise core._Refused(
            429,
            "refresh_retry_limit",
            max(1, math.ceil((core._utc(cast(datetime, row.grace_until)) - now).total_seconds())),
        )
    if row.retry_envelope is None:
        raise core._Refused(503, "session_retry_unavailable", 5)
    if row.retry_envelope != envelope:
        raise core._RereadEnvelope
    try:
        raw = core._open_retry(key, row.retry_envelope, _aad(row, policy))
        if current is None or core.hash_refresh(raw) != current.secret_hash:
            raise ValueError
    except (InvalidTag, ValueError, UnicodeError, TypeError):
        raise core._Refused(503, "session_retry_unavailable", 5) from None
    if not accepted:
        row.accepted_request_id_hashes = [*row.accepted_request_id_hashes, operation_hash]
    return core._result(chain, raw)


async def logout_legacy(
    session: AsyncSession, *, presented: str, policy: core.SessionPolicy, now: datetime
) -> bool:
    """Native sign-out presenting a historical refresh JWT: revocation only, never a session.

    A recorded digest signs out its migrated chain's device while that chain is live. An
    unrecorded token acts only while it could still exchange (``exchange_legacy``'s rules:
    configured window still open, token within its absolute lifetime, current version):
    bound to a device it signs that device out only if the device is live and its ``de``
    equals the device's current epoch (or, with no ``de``, the device keeps its legacy
    flag), so a stale token never signs out a newer session on the same install; a
    device-less one cuts the account version, which burns every unidentified historical
    credential. Any other token, or the shared demo account's, changes nothing.
    Commit-owning; returns whether anything was revoked, and never discloses why not.
    """
    __tracebackhide__ = True
    core._require_clean(session)
    now = core._utc(now)
    presented = core._SecretString(presented)
    settings = get_settings()
    try:
        principal_id, device_id, issued, expiry, version, signed_epoch = _historical_claims(
            presented, settings, policy, now
        )
        # An unrecorded token signs anything out only while exchange would still take it.
        exchangeable = (
            _migration_configured(settings)
            and now < cast(datetime, settings.legacy_refresh_until)
            and min(expiry, issued + timedelta(seconds=policy.absolute_seconds)) > now
        )
        with session.no_autoflush:
            async with session.begin_nested():
                principal = cast(User, await core._lock_principal(session, principal_id, "user"))
                if principal.is_demo:
                    # The shared demo account: a visitor's old device-less token must
                    # never cut every other visitor (they just start a new demo).
                    raise core._Refused(401, "refresh_expired")
                row = await _lookup(session, _legacy_digest(presented))
                changed = False
                if row is not None:
                    if row.device_id is not None and row.session_id is not None:
                        device = await core._lock_device(session, row.device_id, principal_id)
                        chain = await session.scalar(
                            select(AuthSession)
                            .where(AuthSession.id == row.session_id)
                            .with_for_update()
                            .execution_options(populate_existing=True)
                        )
                        if (
                            chain is not None
                            and chain.revoked_at is None
                            and chain.device_epoch == device.auth_epoch
                        ):
                            changed = await core._revoke_device_locked(
                                session, device, now, "logout"
                            )
                elif not exchangeable or principal.token_version != version:
                    pass
                elif device_id is not None:
                    device = await core._lock_device(session, device_id, principal_id)
                    if device.revoked_at is None and (
                        device.legacy_refresh_allowed
                        if signed_epoch is None
                        else device.auth_epoch == signed_epoch
                    ):
                        changed = await core._revoke_device_locked(session, device, now, "logout")
                else:
                    await core.revoke_user_sessions_locked(
                        session, user=principal, now=now, reason="legacy_logout"
                    )
                    changed = True
                if changed:
                    await record_audit(
                        session,
                        actor_type=ActorType.user,
                        actor_id=str(principal_id),
                        action=AuditAction.logout,
                        reason="historical credential",
                    )
                await session.commit()
                return changed
    except core._Refused:
        await session.rollback()
    return False


async def exchange_legacy(
    session: AsyncSession,
    *,
    presented: str,
    request_id: str,
    realm: TokenRealm,
    transport: Literal["native", "browser"],
    browser: core.BrowserBinding | None,
    policy: core.SessionPolicy,
    now: datetime,
) -> core.SessionOutcome:
    """One commit-owning exchange shared by browser migration and native dispatch."""
    __tracebackhide__ = True
    core._require_clean(session)
    now = core._utc(now)
    presented, request_id = core._SecretString(presented), core._SecretString(request_id)
    try:
        settings = get_settings()
        if settings.session_mode != "enforce":
            raise core._Refused(503, "legacy_exchange_unavailable", 5)
        # Missing, unattested, restore-disabled or malformed migration configuration means explicit
        # sign-in, never a retry loop or relaxed region check. It answers refresh_expired, the one
        # refusal for which native clients keep the vault and queue for the same person's next
        # sign-in.
        if not _migration_configured(settings):
            raise core._Refused(401, "refresh_expired")
        if now >= cast(datetime, settings.legacy_refresh_until):
            raise core._Refused(401, "invalid")
        core._adapter(realm, transport, browser, policy)
        if realm != "user" or core._decode_random(request_id) is None:
            raise core._Refused(401, "invalid")
        principal_id, historical_device, issued, expiry, version, signed_epoch = _historical_claims(
            presented, settings, policy, now
        )
        digest, operation_hash = _legacy_digest(presented), core.hash_request_id(request_id)
        notice_id = None
        for attempt in range(2):
            try:
                async with session.begin_nested():
                    hint = await _lookup(session, digest)
                    envelope = hint.retry_envelope if hint is not None else None
                    salt = core._envelope_salt(envelope) if envelope else secrets.token_bytes(16)
                    key = _retry_key(
                        presented, salt
                    )  # Before context/account/device/session locks.
                    context = await core._lock_browser(session, browser, realm, completion=True)
                    if context is not None and core._utc(context.expires_at) <= now:
                        raise core._Refused(409, "auth_context_superseded")
                    principal = await core._lock_principal(session, principal_id, realm)
                    if cast(User, principal).is_demo:
                        # Prepare demo tokens carry no device: exchanging one would cut
                        # the shared account and sign every visitor out. A visitor starts
                        # a new demo session instead; refresh_expired wipes nothing.
                        raise core._Refused(401, "refresh_expired")
                    # Account lock serialises digest insertions, including device-less tokens.
                    row = await _lookup(session, digest)
                    # A recorded digest is judged by the version it captured (post-cut for a
                    # device-less exchange), never by its old signed tv; a new one by its tv.
                    if row is None and principal.token_version != version:
                        raise core._Refused(401, "revoked")
                    device_id = row.device_id if row is not None else historical_device
                    device = (
                        await core._lock_device(session, device_id, principal_id)
                        if device_id
                        else None
                    )
                    if row is not None:
                        if (
                            row.realm != realm
                            or row.issuer != policy.issuer
                            or row.transport != transport
                            or row.token_version != principal.token_version
                        ):
                            raise core._Refused(401, "revoked")
                        if context is not None and (
                            row.browser_context_id != context.id
                            or row.browser_epoch != context.epoch
                            or context.state != "active"
                        ):
                            raise core._Refused(401, "revoked")
                        if (
                            device is None
                            or device.revoked_at is not None
                            or device.auth_epoch != row.device_epoch
                        ):
                            raise core._Refused(401, "device_revoked")
                        chain = (
                            await session.scalar(
                                select(AuthSession)
                                .where(AuthSession.id == row.session_id)
                                .with_for_update()
                                .execution_options(populate_existing=True)
                            )
                            if row.session_id
                            else None
                        )
                        if (
                            chain is None
                            or chain.revoked_at is not None
                            or chain.token_version != row.token_version
                            or chain.deployment_epoch != policy.deployment_epoch
                            or chain.issuer != policy.issuer
                            or chain.audience != policy.audience
                            or chain.device_epoch != device.auth_epoch
                        ):
                            raise core._Refused(401, "revoked")
                        row = cast(LegacyRefreshExchange, await _lookup(session, digest, lock=True))
                        outcome = await _retry_locked(
                            session,
                            row,
                            chain,
                            envelope=envelope,
                            key=key,
                            operation_hash=operation_hash,
                            policy=policy,
                            now=now,
                        )
                        if outcome.failure:
                            notice_id = chain.id
                    else:
                        # A token bound to the device's CURRENT epoch
                        # migrates whatever the legacy flag says (a device re-signed-in after
                        # "sign out everywhere" keeps a false flag); the flag only gates
                        # historical tokens that carry no device epoch.
                        if device is not None and (
                            device.revoked_at is not None
                            or (signed_epoch is None and not device.legacy_refresh_allowed)
                            or (signed_epoch is not None and device.auth_epoch != signed_epoch)
                        ):
                            raise core._Refused(401, "device_revoked")
                        if context is not None and context.state != "reserved":
                            raise core._Refused(409, "signin_already_completed")
                        absolute = min(expiry, issued + timedelta(seconds=policy.absolute_seconds))
                        if absolute <= now:
                            raise core._Refused(401, "refresh_expired")
                        if device is None:
                            # Device-less history cannot be told apart: the first exchange
                            # cuts the account version, so every other unexchanged
                            # device-less token from that version refuses, and binds a
                            # fresh device. Its recorded retry compares the post-cut version.
                            await core.revoke_user_sessions_locked(
                                session,
                                user=cast(User, principal),
                                now=now,
                                reason="legacy_account_cut",
                            )
                        result = await core.create_session_locked(
                            session,
                            principal=principal,
                            device_id=device_id,
                            context=context,
                            policy=policy,
                            now=now,
                            authenticated_at=issued,
                            expires_before=absolute,
                        )
                        outcome = core.SessionOutcome(result, None)
                        raw = result.refresh_token
                        chain = cast(AuthSession, await session.get(AuthSession, result.session_id))
                        row = LegacyRefreshExchange(
                            secret_hash=digest,
                            realm=realm,
                            issuer=policy.issuer,
                            source_expires_at=expiry,
                            session_id=chain.id,
                            exchanged_at=now,
                            device_id=chain.device_id,
                            device_epoch=chain.device_epoch,
                            token_version=chain.token_version,
                            transport=transport,
                            browser_context_id=context.id if context else None,
                            browser_epoch=context.epoch if context else None,
                            accepted_request_id_hashes=[operation_hash],
                            grace_until=now + timedelta(seconds=30),
                        )
                        row.retry_envelope = core._seal_retry(key, salt, raw, _aad(row, policy))
                        session.add(row)
                    await session.flush()
                    await session.commit()
                if notice_id:
                    from app.services.security_alerts import notify_refresh_reuse

                    await core._write_reuse_notice_after_commit(
                        session, notice_id, now, notify_refresh_reuse
                    )
                return outcome
            except core._RereadEnvelope:
                await session.rollback()
                if attempt:
                    raise core._Refused(503, "session_retry_unavailable", 5) from None
        raise AssertionError("unreachable exchange restart")
    except core._Refused as refusal:
        return await core._rollback_refusal(session, refusal.failure)
    except (DBAPIError, PoolTimeoutError, OSError, TimeoutError):
        return await core._rollback_unavailable(session)
