"""WebAuthn / passkey ceremonies (registration + authentication).

Wraps ``py_webauthn``. Short-lived challenges live in Redis (5-min TTL): registration is keyed
by the authenticated user; authentication by a server-issued handle (so usernameless login
works — the user is resolved from the asserted credential id). The private key never leaves the
device; we persist only the public key + a signature counter (replay defence).
"""

from __future__ import annotations

import datetime
import hmac
import json
import logging
import re
import uuid
from collections.abc import Awaitable
from dataclasses import dataclass
from typing import Any, cast

from fastapi import HTTPException, Request
from pydantic import TypeAdapter
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url
from webauthn.helpers.exceptions import WebAuthnException
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from app.config import get_settings
from app.deps import CurrentUser
from app.models.passkey import WebauthnCredential
from app.models.user import User
from app.services import auth_links
from app.services import ratelimit as admission
from app.services.admission_observer import record
from app.services.api_key import lock_credential_user
from app.services.factors import FactorProof
from app.services.ratelimit import ClientIdentity

_REG = "pk:reg:"  # + user_id  -> JSON challenge + step-up recovery hash (if any)
_AUTH = "pk:auth:"  # + handle   -> challenge (base64url)
_TTL = 300
_REGISTRATION_CONSUME = """
if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
redis.call('DEL', KEYS[1])
return 1
"""

logger = logging.getLogger(__name__)


def log_failure(operation: str, exc: Exception) -> None:
    # Exception text/chains can include credential material or SQL parameters.
    safe_error = RuntimeError(type(exc).__name__)
    logger.warning(
        "Passkey %s failed",
        operation,
        exc_info=(RuntimeError, safe_error, exc.__traceback__),
    )


class RegistrationError(Exception):
    """A registration refusal whose detail is safe to show to the user."""

    def __init__(self, detail: str) -> None:
        self.detail = detail
        super().__init__(detail)


class AuthenticationError(Exception):
    """An expected sign-in refusal whose fixed detail is safe to show to the user."""

    def __init__(self, detail: str) -> None:
        self.detail = detail
        super().__init__(detail)


async def revoke_all_passkeys(session: AsyncSession, user_id: uuid.UUID) -> None:
    """Remove every registered credential after password reset or account recovery."""
    await session.execute(select(User.id).where(User.id == user_id).with_for_update(key_share=True))
    await session.execute(delete(WebauthnCredential).where(WebauthnCredential.user_id == user_id))


async def has_passkey(session: AsyncSession, user_id: uuid.UUID) -> bool:
    return (
        await session.scalar(
            select(WebauthnCredential.id).where(WebauthnCredential.user_id == user_id).limit(1)
        )
        is not None
    )


async def passkey_is_only_factor(session: AsyncSession, user: User) -> bool:
    """A passkey and no TOTP: a password alone may not sign in, and a reset may not apply at
    once, because each would be weaker than the account's enrolled proof."""
    if user.totp_enabled or user.is_demo:
        return False
    return await has_passkey(session, user.id)


async def _user_credentials(session: AsyncSession, user_id: uuid.UUID) -> list[WebauthnCredential]:
    return list(
        (
            await session.execute(
                select(WebauthnCredential).where(WebauthnCredential.user_id == user_id)
            )
        ).scalars()
    )


async def _registration_store[T](operation: Awaitable[T], *, deadline: float | None = None) -> T:
    try:
        async with admission.auth_store_transaction(deadline=deadline):
            return await operation
    except Exception:
        raise admission.security_store_unavailable() from None


def _credential_state(user: User) -> str:
    # The ceremony carries only a digest of the credential snapshot, never a reusable
    # proof receipt, password hash or factor secret.
    return admission.auth_key(
        "passkey-enrollment",
        json.dumps(
            [
                str(user.id),
                user.token_version,
                user.password_hash,
                user.totp_enabled,
                user.totp_secret,
            ]
        ),
    )


def _uv_required() -> bool:
    """User verification is required in enforce.

    Until the cutover, prepare keeps today's PREFERRED/not-required
    sign-in and enrolment, so a no-PIN security key keeps working until the cutover. Step-up
    (``verify_step_up``) already required UV and is unchanged."""
    return get_settings().session_mode == "enforce"


def _uv_requirement() -> UserVerificationRequirement:
    return (
        UserVerificationRequirement.REQUIRED
        if _uv_required()
        else UserVerificationRequirement.PREFERRED
    )


def _factor_step(proof: Any) -> dict[str, Any] | None:
    factor = getattr(proof, "factor_proof", None)
    if factor is None or factor.timestep is None:
        return None
    return {"factor_id": factor.factor_id, "timestep": factor.timestep}


def _stored_factor_proof(
    user: User, token_version: Any, recovery_hash: Any, factor_step: Any
) -> FactorProof | None:
    """Rebuild the begin's exact proof. ``credential_state`` already pinned the factor, so
    the enabled ciphertext is the one the step was proven against."""
    if isinstance(factor_step, dict):
        factor_id, timestep = factor_step.get("factor_id"), factor_step.get("timestep")
        if not isinstance(factor_id, str) or type(timestep) is not int:
            raise RegistrationError("That passkey setup has expired. Start again.")
        return FactorProof(
            user.id, token_version, "enabled", user.totp_secret, factor_id, timestep, None
        )
    if isinstance(recovery_hash, str):
        return FactorProof(
            user.id, token_version, "enabled", user.totp_secret, None, None, recovery_hash
        )
    return None


async def begin_registration(
    session: AsyncSession,
    redis,
    user: User,
    *,
    recovery_hash: str | None = None,
    proof=None,
    owner_session_key: str | None = None,
) -> dict:
    try:
        if redis is None:
            raise admission.security_store_unavailable()
        owner = None
        if proof is not None and proof.owner_reservation is not None:
            reservation = proof.owner_reservation
            if not reservation.authority_id or not owner_session_key:
                raise auth_links.unavailable()
            owner = {
                "authority_id": reservation.authority_id,
                "credential_epoch": reservation.credential_epoch,
                "expires_at": reservation.authority_expires_at,
                "session_key": owner_session_key,
            }
        s = get_settings()
        existing = await _user_credentials(session, user.id)
        opts = generate_registration_options(
            rp_id=s.webauthn_rp_id,
            rp_name=s.webauthn_rp_name,
            user_id=str(user.id).encode(),
            user_name=user.email,
            user_display_name=user.display_name,
            exclude_credentials=[
                PublicKeyCredentialDescriptor(id=base64url_to_bytes(c.credential_id))
                for c in existing
            ],
            authenticator_selection=AuthenticatorSelectionCriteria(
                resident_key=ResidentKeyRequirement.PREFERRED,
                # In enforce a passkey is a full factor only with user verification.
                user_verification=_uv_requirement(),
            ),
        )
        await _registration_store(
            redis.set(
                _REG + str(user.id),
                json.dumps(
                    {
                        "challenge": bytes_to_base64url(opts.challenge),
                        "recovery_hash": recovery_hash,
                        # The exact proven step: completion spends this one, never the code.
                        "factor_step": _factor_step(proof),
                        "token_version": user.token_version,
                        "credential_state": _credential_state(user),
                        "owner": owner,
                    }
                ),
                ex=_TTL,
            ),
            deadline=proof.completion_deadline if proof is not None else None,
        )
        return json.loads(options_to_json(opts))
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 — never expose store/ceremony internals
        log_failure("registration begin", exc)
        raise RegistrationError("Could not add the passkey. Try again.") from exc


async def _recheck_registration_owner(
    redis, user: User, owner: dict, current: CurrentUser | None, request: Request | None
) -> None:
    if (
        current is None
        or request is None
        or not isinstance(owner, dict)
        or not isinstance(owner.get("authority_id"), str)
        or type(owner.get("expires_at")) is not int
        or owner.get("credential_epoch") != auth_links.auth_credential_epoch(user)
        or owner.get("session_key")
        != auth_links.owner_session_key(current, request.headers.get("authorization", ""))
    ):
        raise auth_links.unavailable()
    record = await auth_links._state(
        redis,
        admission.auth_account_key(user.email),
        "enrollment",
        id=owner["authority_id"],
        expires_at=owner["expires_at"],
    )
    if record is None or record["credential_epoch"] != owner["credential_epoch"]:
        raise auth_links.unavailable()
    auth_links.recheck_owner(user, auth_links._authority(record))


async def complete_registration(
    session: AsyncSession,
    redis,
    user: User,
    credential_json: str,
    name: str,
    *,
    reservation=None,
    admission_deadline: float | None = None,
    current: CurrentUser | None = None,
    request: Request | None = None,
) -> WebauthnCredential:
    cleanup_deadline = admission_deadline
    try:
        _check_authentication_payload(credential_json)
        if redis is None:
            raise admission.security_store_unavailable()
        s = get_settings()
        # Every store operation finishes before credential/recovery-code mutation locks.
        async with admission.auth_store_transaction(
            deadline=admission_deadline
        ) as admission_deadline:
            stored = await _registration_store(redis.get(_REG + str(user.id)))
            try:
                state = json.loads(stored)
                expected_challenge = base64url_to_bytes(state["challenge"])
                recovery_hash = state["recovery_hash"]
                factor_step = state.get("factor_step")
                # Pre-fix ceremonies cannot distinguish ordinary from owner admission.
                owner = state["owner"]
            except (ValueError, KeyError, TypeError):
                state = None
                owner = None
            if owner is not None:
                await _recheck_registration_owner(redis, user, owner, current, request)
                await admission._admit_global(redis)
                reservation = admission.require_auth_admission(
                    await admission._reserve_auth(
                        redis,
                        admission.AuthReservation(
                            uuid.uuid4().hex,
                            admission.auth_account_key(user.email),
                            "passkey_enroll",
                            protected=True,
                            credential_epoch=owner["credential_epoch"],
                            authority_expires_at=owner["expires_at"],
                        ),
                        continuation=False,
                    )
                )
            elif current is not None and request is not None:
                from app.api.auth import admit_authenticated

                reservation = await admit_authenticated(redis, current, request, "passkey_enroll")
            cleanup_deadline = admission_deadline
            if state is None:
                raise RegistrationError("That passkey setup has expired. Start again.")
        async with admission.auth_work_slot("passkey_enroll"):
            verification = verify_registration_response(
                credential=credential_json,
                expected_challenge=expected_challenge,
                expected_rp_id=s.webauthn_rp_id,
                expected_origin=s.webauthn_origin_list,
                require_user_verification=_uv_required(),
            )
        from app.api.auth import VerifiedReauth, recheck_reauth

        if state["credential_state"] != _credential_state(user):
            raise RegistrationError("Your sign-in settings changed. Start again.")
        proof = VerifiedReauth(
            user.id,
            state["token_version"],
            user.password_hash,
            user.totp_enabled,
            user.totp_secret,
            recovery_hash,
            credential_epoch=owner["credential_epoch"] if owner is not None else None,
            factor_proof=_stored_factor_proof(
                user, state["token_version"], recovery_hash, factor_step
            ),
        )
        async with admission.auth_store_transaction() as cleanup_deadline:
            if reservation is not None and not await admission.auth_finish(
                redis, reservation, outcome="passed"
            ):
                raise admission.security_store_unavailable()
            reservation = None
            if owner is not None:
                await _recheck_registration_owner(redis, user, owner, current, request)
            # Exact-state compare/delete: an old completion cannot remove a newer begin.
            consumed = await _registration_store(
                redis.eval(_REGISTRATION_CONSUME, 1, _REG + str(user.id), stored)
            )
            if consumed != 1:
                raise RegistrationError("That passkey setup has expired. Start again.")
        user = await lock_credential_user(session, user.id, token_version=proof.token_version)
        if owner is not None:
            await auth_links.recheck_owner_session(session, cast(CurrentUser, current))
        await recheck_reauth(session, user, proof)
        cred = WebauthnCredential(
            user_id=user.id,
            credential_id=bytes_to_base64url(verification.credential_id),
            public_key=verification.credential_public_key,
            sign_count=verification.sign_count,
            name=(name or "Passkey")[:100],
        )
        session.add(cred)
        await session.flush()  # credential validation and code consumption share the transaction
        return cred
    except HTTPException:
        raise
    except RegistrationError:
        raise
    except IntegrityError as exc:
        raise RegistrationError("This passkey is already registered.") from exc
    except Exception as exc:  # noqa: BLE001 — never expose store/ceremony internals
        log_failure("registration complete", exc)
        raise RegistrationError("Could not add the passkey. Try again.") from exc
    finally:
        if reservation is not None:
            async with admission.auth_store_transaction(deadline=cleanup_deadline):
                if not await admission.auth_finish(redis, reservation, outcome="cancelled"):
                    raise admission.security_store_unavailable()


# Sorted-set indexes contain only HMAC handle keys. Denials allocate no handle state.
_PASSKEY_STATE = """
local a = cjson.decode(ARGV[1])
local clock = redis.call('TIME')
local now = tonumber(clock[1])*1000 + math.floor(tonumber(clock[2])/1000)
if a.mode == 'begin' then
    redis.call('ZREMRANGEBYSCORE', KEYS[2], '-inf', now)
    redis.call('ZREMRANGEBYSCORE', KEYS[3], '-inf', now)
    local network_full = redis.call('ZCARD', KEYS[2]) >= a.cap
    local global_full = redis.call('ZCARD', KEYS[3]) >= 120
    if network_full or global_full then
        local ready = now+1
        if network_full then
            local first = redis.call('ZRANGE', KEYS[2], 0, 0, 'WITHSCORES')
            ready = math.max(ready, tonumber(first[2]))
        end
        if global_full then
            local first = redis.call('ZRANGE', KEYS[3], 0, 0, 'WITHSCORES')
            ready = math.max(ready, tonumber(first[2]))
        end
        return {0, ready-now, ''}
    end
    redis.call('HSET', KEYS[1], 'challenge', a.challenge, 'network', KEYS[2], 'expires', now+300000)
    redis.call('PEXPIRE', KEYS[1], 300000)
    redis.call('ZADD', KEYS[2], now+300000, KEYS[1])
    redis.call('ZADD', KEYS[3], now+300000, KEYS[1])
    redis.call('PEXPIRE', KEYS[2], 300000)
    redis.call('PEXPIRE', KEYS[3], 300000)
    return {1, 0, ''}
end
local challenge = redis.call('HGET', KEYS[1], 'challenge')
if not challenge then return {0, 0, ''} end
local owner = redis.call('HGET', KEYS[1], 'owner')
if a.mode == 'claim' then
    local until_ms = tonumber(redis.call('HGET', KEYS[1], 'owner_until') or '0')
    if owner and until_ms > now then return {0, until_ms-now, ''} end
    redis.call('HSET', KEYS[1], 'owner', a.id, 'owner_until', now+30000)
    return {1, 0, challenge}
end
if owner ~= a.id or tonumber(redis.call('HGET', KEYS[1], 'owner_until') or '0') <= now then
    return {0, 0, ''}
end
if a.mode == 'consume' then
    redis.call('ZREM', redis.call('HGET', KEYS[1], 'network'), KEYS[1])
    redis.call('ZREM', KEYS[3], KEYS[1])
    redis.call('DEL', KEYS[1])
else
    redis.call('HDEL', KEYS[1], 'owner', 'owner_until')
end
return {1, 0, ''}
"""


async def _authentication_state(
    redis: Any,
    handle: str,
    *,
    mode: str,
    reservation_id: str = "",
    challenge: str = "",
    identity: ClientIdentity | None = None,
) -> tuple[bool, int, str]:
    bucket = admission.network_bucket(identity) if identity else None
    key = "auth:v1:passkey:" + admission.auth_key("passkey-handle", handle)
    global_index = "auth:v1:passkey_live:global"
    network_index = "auth:v1:passkey_live:" + bucket if bucket else global_index
    async with admission.auth_store_transaction():
        reply = await admission._auth_eval(
            redis,
            _PASSKEY_STATE,
            [key, network_index, global_index],
            [
                json.dumps(
                    {
                        "mode": mode,
                        "id": reservation_id,
                        "challenge": challenge,
                        "cap": 10 if bucket else 120,
                    }
                )
            ],
        )
        if (
            not isinstance(reply, (list, tuple))
            or len(reply) != 3
            or type(reply[0]) is not int
            or reply[0] not in (0, 1)
            or type(reply[1]) is not int
            or reply[1] < 0
            or not isinstance(reply[2], (str, bytes))
        ):
            raise admission.security_store_unavailable()
        if mode == "begin":
            record("auth.passkey.live.global")
            if bucket:
                record("auth.passkey.live.network")
        elif mode == "claim":
            record("auth.passkey.verifier")
        return (
            bool(reply[0]),
            (reply[1] + 999) // 1000,
            reply[2].decode() if isinstance(reply[2], bytes) else reply[2],
        )


async def begin_authentication(
    session: AsyncSession, redis: Any, email: str | None, *, identity: ClientIdentity
) -> tuple[str, dict[str, Any]]:
    """Always discoverable, including for legacy callers sending an email."""
    async with admission.auth_store_transaction():
        reservation = admission.require_auth_admission(
            await admission.auth_admit(
                redis,
                purpose="passkey_begin",
                identity=identity,
            )
        )
        opts = generate_authentication_options(
            rp_id=get_settings().webauthn_rp_id,
            user_verification=_uv_requirement(),
        )
        handle = uuid.uuid4().hex
        allowed, retry, _ = await _authentication_state(
            redis,
            handle,
            mode="begin",
            challenge=bytes_to_base64url(opts.challenge),
            identity=identity,
        )
        if not allowed:
            admission.require_auth_admission(admission.AuthDecision(None, retry, "retry"))
    if not await admission.auth_finish(redis, reservation, outcome="passed"):
        raise admission.security_store_unavailable()
    return handle, json.loads(options_to_json(opts))


async def complete_authentication(
    session: AsyncSession,
    redis: Any,
    handle: str,
    credential_json: str,
    *,
    identity: ClientIdentity,
) -> User:
    reservation = None
    claimed = False
    cleanup_deadline = None
    try:
        async with admission.auth_store_transaction() as cleanup_deadline:
            reservation = admission.require_auth_admission(
                await admission.auth_admit(
                    redis,
                    purpose="passkey_complete",
                    identity=identity,
                )
            )
            _check_authentication_payload(credential_json)
            if len(handle) != 32 or any(c not in "0123456789abcdef" for c in handle):
                raise AuthenticationError("Could not sign in with that passkey. Try again.")
            allowed, retry, challenge = await _authentication_state(
                redis, handle, mode="claim", reservation_id=reservation.id
            )
            if not allowed:
                if retry:
                    admission.require_auth_admission(admission.AuthDecision(None, retry, "retry"))
                raise AuthenticationError("Could not sign in with that passkey. Try again.")
            claimed = True
            cred_id = json.loads(credential_json).get("id")
            cred = (
                await session.execute(
                    select(WebauthnCredential).where(WebauthnCredential.credential_id == cred_id)
                )
            ).scalar_one_or_none()
            if cred is None:
                raise AuthenticationError("Could not sign in with that passkey. Try again.")
            user = await session.get(User, cred.user_id)
            if user is None or not user.is_active or user.is_demo:
                raise AuthenticationError("Could not sign in with that passkey. Try again.")
            reservation = admission.require_auth_admission(
                await admission.auth_account_admit(
                    redis,
                    reservation,
                    account_key=admission.auth_account_key(user.email),
                )
            )
        snapshot = (cred.sign_count, cred.public_key)
        user_snapshot = (user.token_version, user.totp_enabled, user.totp_secret)
        try:
            async with admission.auth_work_slot("passkey_complete"):
                verification = verify_authentication_response(
                    credential=credential_json,
                    expected_challenge=base64url_to_bytes(challenge),
                    expected_rp_id=get_settings().webauthn_rp_id,
                    expected_origin=get_settings().webauthn_origin_list,
                    credential_public_key=cred.public_key,
                    credential_current_sign_count=cred.sign_count,
                    require_user_verification=_uv_required(),
                )
        except HTTPException:
            # Capacity refusals are not failed credential proofs.
            raise
        except Exception:
            async with admission.auth_store_transaction() as cleanup_deadline:
                if not await admission.auth_finish(redis, reservation, outcome="failed"):
                    raise admission.security_store_unavailable() from None
            raise
        async with admission.auth_store_transaction() as cleanup_deadline:
            if not await admission.auth_finish(
                redis, reservation, outcome="passed" if user.totp_enabled else "complete"
            ):
                raise admission.security_store_unavailable()
            allowed, _, _ = await _authentication_state(
                redis, handle, mode="consume", reservation_id=reservation.id
            )
            if not allowed:
                raise admission.security_store_unavailable()
        claimed = False
        reservation = None
        # No Redis waits under these mutation locks. Re-read the verified snapshots.
        user = await lock_credential_user(session, user.id, token_version=user_snapshot[0])
        cred = (
            await session.execute(
                select(WebauthnCredential)
                .where(WebauthnCredential.id == cred.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if (
            cred is None
            or (cred.sign_count, cred.public_key) != snapshot
            or not user.is_active
            or (user.token_version, user.totp_enabled, user.totp_secret) != user_snapshot
        ):
            raise AuthenticationError("Could not sign in with that passkey. Try again.")
        cred.sign_count = verification.new_sign_count
        cred.last_used_at = datetime.datetime.now(tz=datetime.UTC)
        return user
    finally:
        # Release only our exact claim; death/outage leaves a bounded 30-second lease.
        if reservation is not None:
            async with admission.auth_store_transaction(deadline=cleanup_deadline):
                if claimed:
                    await _authentication_state(
                        redis, handle, mode="release", reservation_id=reservation.id
                    )
                await admission.auth_finish(redis, reservation, outcome="cancelled")


def _check_authentication_payload(
    credential_json: str | bytes, *, request_body: bool = False
) -> None:
    """Validate original object pairs, including overwritten keys, before verification."""
    record("decoded-limit")
    too_large = HTTPException(
        413, {"code": "payload_too_large", "message": "Passkey response exceeds its size limit."}
    )
    invalid = HTTPException(
        400, {"code": "invalid_credential", "message": "Could not verify that passkey. Try again."}
    )
    raw = credential_json.encode("utf-8") if isinstance(credential_json, str) else credential_json
    if len(raw) > 65536:
        raise too_large
    members = 0
    binary_fields = {
        "id",
        "rawId",
        "clientDataJSON",
        "authenticatorData",
        "signature",
        "userHandle",
        "attestationObject",
    }

    class ObjectPairs(list):
        """Keep JSON objects distinct from arrays without collapsing duplicate keys."""

    def check(node):
        nonlocal members
        if not isinstance(node, ObjectPairs):
            if isinstance(node, list):
                for item in node:
                    check(item)
            return
        members += len(node)
        if members > 64:
            raise too_large
        for key, value in node:
            check(value)
            if key not in binary_fields or (key == "userHandle" and value is None):
                continue
            if not isinstance(value, str):
                raise invalid
            # Check encoded size before allocating decoded bytes, then validate the WHOLE
            # unpadded base64url input including its unused trailing bits.
            if len(value) > 21846:
                raise too_large
            if re.fullmatch(r"[A-Za-z0-9_-]*", value) is None or len(value) % 4 == 1:
                raise invalid
            decoded = base64url_to_bytes(value)
            if len(decoded) > 16384:
                raise too_large
            if bytes_to_base64url(decoded) != value:
                raise invalid

    try:
        payload = json.loads(raw, object_pairs_hook=ObjectPairs)
        if not isinstance(payload, ObjectPairs):
            raise invalid
        # Only credential members count toward its limit; handle/name are the envelope.
        # Check every occurrence if a client also repeats the envelope's credential key.
        credentials = (
            [value for key, value in payload if key == "credential"] if request_body else [payload]
        )
        if not credentials or any(not isinstance(value, ObjectPairs) for value in credentials):
            raise invalid
        for credential in credentials:
            check(credential)
    except (ValueError, TypeError, RecursionError):
        raise invalid from None


# Step-up ceremonies deliberately cannot be consumed by the login finalizer.
_STEP_UP = "recent-auth:v1:passkey:"
_STEP_UP_CONSUME = """
if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
local state = cjson.decode(ARGV[1])
local clock = redis.call('TIME')
local now = tonumber(clock[1]) * 1000 + math.floor(tonumber(clock[2]) / 1000)
redis.call('DEL', KEYS[1])
if type(state.expires_at_ms) ~= 'number' or state.expires_at_ms <= now then return 0 end
return 1
"""


@dataclass(frozen=True)
class VerifiedStepUpPasskey:
    credential_id: uuid.UUID
    public_key: bytes
    previous_sign_count: int
    new_sign_count: int


# One ceremony per signed factor challenge, so a retried begin replaces it and a factor
# ceremony can never be consumed by the discoverable login finalizer (or the reverse).
_FACTOR = "auth:v1:passkey_factor:"


def _factor_key(jti: str) -> str:
    return _FACTOR + admission.auth_key("factor-jti", jti)


async def begin_factor(
    session: AsyncSession, redis: Any, user: User, *, jti: str, ttl: int
) -> tuple[str, dict[str, Any]]:
    """The password-step ceremony, limited to this user's credentials."""
    credentials = await _user_credentials(session, user.id)
    options = generate_authentication_options(
        rp_id=get_settings().webauthn_rp_id,
        allow_credentials=[
            PublicKeyCredentialDescriptor(id=base64url_to_bytes(c.credential_id))
            for c in credentials
        ],
        user_verification=_uv_requirement(),
    )
    handle = uuid.uuid4().hex
    state = json.dumps(
        {
            "handle": admission.auth_key("passkey-handle", handle),
            "challenge": bytes_to_base64url(options.challenge),
        }
    )
    await _registration_store(redis.set(_factor_key(jti), state, ex=ttl))
    return handle, json.loads(options_to_json(options))


async def verify_factor(
    session: AsyncSession, redis: Any, user: User, *, jti: str, handle: str, credential_json: str
) -> VerifiedStepUpPasskey | None:
    """One attempt per ceremony: the state goes first, whatever the assertion turns out to be.
    None is a failed proof, counted by the caller like a wrong TOTP code."""
    key = _factor_key(jti)
    raw = await _registration_store(redis.get(key))
    try:
        state = json.loads(raw)
        challenge = base64url_to_bytes(state["challenge"])
        matches = hmac.compare_digest(state["handle"], admission.auth_key("passkey-handle", handle))
    except (ValueError, TypeError, KeyError):
        return None
    consumed = await _registration_store(redis.eval(_REGISTRATION_CONSUME, 1, key, raw))
    if not matches or consumed != 1:
        return None
    credential_id = json.loads(credential_json).get("id")
    cred = await session.scalar(
        select(WebauthnCredential).where(
            WebauthnCredential.credential_id == credential_id,
            WebauthnCredential.user_id == user.id,
        )
    )
    if cred is None:
        return None
    try:
        async with admission.auth_work_slot("passkey_complete"):
            result = verify_authentication_response(
                credential=credential_json,
                expected_challenge=challenge,
                expected_rp_id=get_settings().webauthn_rp_id,
                expected_origin=get_settings().webauthn_origin_list,
                credential_public_key=cred.public_key,
                credential_current_sign_count=cred.sign_count,
                require_user_verification=_uv_required(),
            )
    except (WebAuthnException, ValueError, TypeError):
        return None
    return VerifiedStepUpPasskey(cred.id, cred.public_key, cred.sign_count, result.new_sign_count)


async def consume_factor_assertion(
    session: AsyncSession, user: User, verified: VerifiedStepUpPasskey
) -> bool:
    """The account is locked. Move the signature counter, once, against the proven row."""
    credential = await session.scalar(
        select(WebauthnCredential)
        .where(WebauthnCredential.id == verified.credential_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if credential is None or (
        credential.user_id,
        credential.public_key,
        credential.sign_count,
    ) != (user.id, verified.public_key, verified.previous_sign_count):
        return False
    credential.sign_count = verified.new_sign_count
    credential.last_used_at = datetime.datetime.now(tz=datetime.UTC)
    return True


async def begin_step_up(
    session: AsyncSession,
    redis: Any,
    current: CurrentUser,
    request: Request,
    family_id: uuid.UUID,
    purpose: str,
) -> tuple[str, dict[str, Any]]:
    from datetime import timedelta

    from app.services import recent_auth as recent

    if redis is None:
        raise admission.security_store_unavailable()
    fingerprint = await recent.credential_fingerprint(session, current.user)
    binding = recent.binding_for(current, request, credential_fingerprint=fingerprint)
    credentials = await _user_credentials(session, current.user_id)
    options = generate_authentication_options(
        rp_id=get_settings().webauthn_rp_id,
        allow_credentials=[
            PublicKeyCredentialDescriptor(id=base64url_to_bytes(c.credential_id))
            for c in credentials
        ],
        user_verification=UserVerificationRequirement.REQUIRED,
    )
    # An empty allowCredentials list means discoverable credentials, never another user's proof.
    import secrets

    handle = secrets.token_urlsafe(32)
    state = json.dumps(
        {
            "binding": TypeAdapter(recent.AuthBinding).dump_python(binding, mode="json"),
            "family_id": str(family_id),
            "purpose": purpose,
            "expires_at_ms": int((recent._now() + timedelta(seconds=300)).timestamp() * 1000),
            "challenge": bytes_to_base64url(options.challenge),
        },
        sort_keys=True,
    )
    stored = await recent.receipt_io(
        redis.set(recent.token_key(_STEP_UP, handle), state, nx=True, ex=300)
    )
    if stored is not True:
        raise admission.security_store_unavailable()
    record("bulk.passkey.state")
    return handle, json.loads(options_to_json(options))


async def verify_step_up(
    session: AsyncSession,
    redis: Any,
    current: CurrentUser,
    request: Request,
    family_id: uuid.UUID | None,
    purpose: str,
    handle: str,
    credential_json: str,
) -> VerifiedStepUpPasskey:
    """``family_id`` None (the account-level ``reauth`` purpose only) accepts the family the
    ceremony was begun under: the proof is about the login, not a family."""
    from app.services import recent_auth as recent

    if not recent.canonical_token(handle):
        raise recent.reauth_failed()
    if redis is None:
        raise admission.security_store_unavailable()
    key = recent.token_key(_STEP_UP, handle)
    raw = await recent.receipt_io(redis.get(key))
    try:
        state = json.loads(raw)
        binding = TypeAdapter(recent.AuthBinding).validate_json(json.dumps(state["binding"]))
        fingerprint = await recent.credential_fingerprint(session, current.user)
        if (
            (family_id is not None and state["family_id"] != str(family_id))
            or (family_id is None and purpose != "reauth")
            or state["purpose"] != purpose
            or state["expires_at_ms"] <= int(recent._now().timestamp() * 1000)
            or not hmac.compare_digest(binding.credential_fingerprint, fingerprint)
            or binding != recent.binding_for(current, request, credential_fingerprint=fingerprint)
        ):
            raise ValueError
    except (ValueError, TypeError, KeyError):
        raise recent.reauth_failed() from None
    claimed = await recent.receipt_io(redis.eval(_STEP_UP_CONSUME, 1, key, raw))
    if type(claimed) is not int or claimed not in (0, 1):
        raise admission.security_store_unavailable()
    if claimed == 0:
        raise recent.reauth_failed()
    record("bulk.passkey.state")
    _check_authentication_payload(credential_json)
    credential_id = json.loads(credential_json).get("id")
    if not isinstance(credential_id, str):
        raise recent.reauth_failed()
    cred = await session.scalar(
        select(WebauthnCredential).where(
            WebauthnCredential.credential_id == credential_id,
            WebauthnCredential.user_id == current.user_id,
        )
    )
    if cred is None:
        raise recent.reauth_failed()
    try:
        async with admission.auth_work_slot("bulk_step_up"):
            result = verify_authentication_response(
                credential=credential_json,
                expected_challenge=base64url_to_bytes(state["challenge"]),
                expected_rp_id=get_settings().webauthn_rp_id,
                expected_origin=get_settings().webauthn_origin_list,
                credential_public_key=cred.public_key,
                credential_current_sign_count=cred.sign_count,
                require_user_verification=True,
            )
        return VerifiedStepUpPasskey(
            cred.id, cred.public_key, cred.sign_count, result.new_sign_count
        )
    except (WebAuthnException, ValueError, TypeError):
        raise recent.reauth_failed() from None
