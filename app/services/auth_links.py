"""Hash-only, expiring owner admission and same-inbox reset-mail references.

Redis authority is ephemeral and excluded from backup/export. No link proves a
password or factor. The credential snapshot is rechecked under the final SQL lock.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from typing import Any, Literal
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.deps import CurrentUser, get_active_device, refresh_current_user
from app.models.user import User
from app.schemas import AttemptGrantOut, SigninLinkExchangeRequest, normalize_signin_code
from app.services import ratelimit as admission
from app.services.email import (
    MailIntent,
    MailReservation,
    reserve_email,
    send_email,
    signin_link,
)
from app.services.ratelimit import (
    AuthReservation,
    ClientIdentity,
    auth_account_key,
    auth_key,
    auth_store_transaction,
    security_store_unavailable,
)

AUTH_SECONDS = 1800
EVIDENCE_SECONDS = 604800
GRANT_SECONDS = 300


@dataclass(frozen=True)
class SigninAuthority:
    id: str
    account_key: str
    user_id: UUID
    credential_epoch: str
    email_epoch: str
    issued_at: int
    auth_expires_at: int
    resend_expires_at: int


@dataclass(frozen=True)
class OwnerAttempt:
    id: str
    reservation: AuthReservation
    user_id: UUID
    nonce_hash: str
    stage: Literal["primary", "reauth"]
    session_key: str | None
    credential_epoch: str
    expires_at: int
    factor_jti_hash: str | None = None


@dataclass(frozen=True)
class ResetMailReference:
    id: str
    account_key: str
    auth_expires_at: int
    resend_expires_at: int


@dataclass(frozen=True)
class InboxEvidence:
    id: str
    user_id: UUID
    account_key: str
    email_epoch: str
    credential_epoch: str
    resend_expires_at: int
    email: str = field(repr=False)


def auth_credential_epoch(user: User) -> str:
    opaque_rec = getattr(user, "opaque_record", None)
    return auth_key(
        "owner-epoch",
        json.dumps(
            [
                str(user.id),
                user.token_version,
                user.password_hash,
                getattr(user, "opaque_cred_version", 1),
                hashlib.sha256(bytes(opaque_rec or b"")).hexdigest(),
                user.email.strip().lower(),
                user.totp_enabled,
                user.totp_secret,
                user.totp_recovery,
                user.email_verified_at.isoformat() if user.email_verified_at else None,
            ],
            separators=(",", ":"),
        ),
    )


def auth_email_epoch(email: str) -> str:
    return auth_key("owner-email", email.strip().lower())


def unavailable() -> HTTPException:
    return HTTPException(400, "This sign-in proof is invalid or has expired.")


def recheck_owner(user: User, owner: OwnerAttempt | SigninAuthority | InboxEvidence) -> None:
    if (
        user.id != owner.user_id
        or not user.is_active
        or user.is_demo
        or auth_credential_epoch(user) != owner.credential_epoch
    ):
        raise unavailable()


def owner_session_key(current: CurrentUser, authorization: str) -> str:
    # Bind reauth to the validated complete token as well as its device epoch.
    return auth_key(
        "owner-session",
        json.dumps(
            [
                str(current.user_id),
                current.token_version,
                str(current.device_id),
                current.device_epoch,
                authorization.partition(" ")[2],
            ]
        ),
    )


def _state_key(account: str) -> str:
    return f"auth:links:v1:{account}"


def mail_token_hash(token: str) -> str:
    """The keyed hash a mailed sign-in/reset token is indexed by; never the token itself."""
    return auth_key("mail-token", token)


def _token_key(token: str) -> str:
    return _hash_key(mail_token_hash(token))


def _hash_key(token_hash: str) -> str:
    return "auth:mail-token:v1:" + token_hash


def _code_key(account: str, code: str) -> str:
    return "auth:mail-code:v1:" + auth_key(
        "signin-code", account + ":" + normalize_signin_code(code)
    )


# One bounded account document owns links, grants and factor continuations. At
# most 16 mails/day survive for seven days; requests cannot append random keys.
# Alias indexes contain only an account HMAC and an opaque record id. They keep
# their original expiry even when a sibling is consumed or a new mail is issued.
_LINK_LOOKUP = "return redis.call('GET', KEYS[1]) or ''"
_LINK_STATE = """
local a = cjson.decode(ARGV[1])
local now = tonumber(redis.call('TIME')[1])
local empty = '{"records":{},"grants":{},"factors":{},"last":{}}'
local s = cjson.decode(redis.call('GET', KEYS[1]) or empty)
for id,r in pairs(s.records) do if r.resend_expires_at <= now then s.records[id] = nil end end
for id,g in pairs(s.grants) do if g.expires_at <= now then s.grants[id] = nil end end
for id,g in pairs(s.factors) do if g.expires_at <= now then s.factors[id] = nil end end
local function save()
    local expiry = now + 60
    for _,r in pairs(s.records) do expiry = math.max(expiry, r.resend_expires_at) end
    for _,g in pairs(s.grants) do expiry = math.max(expiry, g.expires_at) end
    for _,g in pairs(s.factors) do expiry = math.max(expiry, g.expires_at) end
    redis.call('SET', KEYS[1], cjson.encode(s), 'EXAT', expiry)
end
if a.action == 'invalidate' then
    for id,r in pairs(s.records) do
        if r.credential_epoch == a.credential_epoch then
            for _,key in ipairs(r.aliases or {}) do redis.call('DEL', key) end
            s.records[id] = nil
        end
    end
    for _,group in ipairs({s.grants,s.factors}) do
        for id,g in pairs(group) do
            if g.credential_epoch == a.credential_epoch then group[id] = nil end
        end
    end
    save()
    return '{}'
end
if a.action == 'store' then
    local live = 0
    for _,r in pairs(s.records) do
        if r.purpose == a.record.purpose and not r.used and r.auth_expires_at > now then
            live = live + 1
        end
    end
    if live >= 3 or (s.last[a.record.purpose] or 0) > now-60 then return '' end
    local r = a.record
    r.aliases = {}
    for i=2,#KEYS do table.insert(r.aliases, KEYS[i]) end
    r.issued_at = now
    r.auth_expires_at = math.min(now + 1800, r.auth_expires_at)
    r.resend_expires_at = now + 604800
    s.records[r.id] = r
    s.last[r.purpose] = now
    save()
    for i=2,#KEYS do
        redis.call('SET', KEYS[i], cjson.encode({account_key=r.account_key,id=r.id}),
            'EXAT', r.resend_expires_at)
    end
    return cjson.encode(r)
end
if a.action == 'peek' or a.action == 'consume' then
    local r = s.records[a.id]
    if not r or (a.live and (r.used or r.auth_expires_at <= now or
       r.purpose ~= (a.purpose or 'signin'))) then return '' end
    if a.action == 'consume' then
        for _,sibling in pairs(s.records) do
            if sibling.purpose == r.purpose then sibling.used = true end
        end
        if a.grant then
            local g = a.grant
            g.authority_id = r.id
            g.expires_at = now + 300
            s.grants[a.grant_hash] = g
        end
        save()
    end
    return cjson.encode(r)
end
-- Enrollment retains the consumed mail reference, never reusable mail/grant material.
-- Counterpart: tests/auth_links_support.py evaluate_links.
if a.action == 'enrollment' then
    local r = s.records[a.id]
    if not r or r.purpose ~= 'signin' or a.expires_at <= now then return '' end
    return cjson.encode(r)
end
if a.action == 'claim' or a.action == 'peek_grant' then
    local g = s.grants[a.grant_hash]
    if not g or g.nonce_hash ~= a.nonce_hash or (a.user_id and g.user_id ~= a.user_id) or
       g.stage ~= a.stage or (a.credential_epoch and g.credential_epoch ~= a.credential_epoch) or
       g.session_key ~= a.session_key then return '' end
    if a.action == 'peek_grant' then return cjson.encode(g) end
    s.grants[a.grant_hash] = nil
    save()
    return cjson.encode(g)
end
if a.action == 'advance' then
    if redis.call('HGET', KEYS[2], 'account') ~= a.account_key or
       tonumber(redis.call('HGET', KEYS[2], 'expires') or '0') <= now*1000 or
       not redis.call('ZSCORE', KEYS[3], a.owner.id) then return '' end
    local g = a.owner
    g.expires_at = math.min(g.expires_at, a.expires_at)
    if g.expires_at <= now then return '' end
    g.factor_jti_hash = a.jti_hash
    s.factors[a.jti_hash] = g
    redis.call('DEL', KEYS[2])
    redis.call('ZREM', KEYS[3], a.owner.id)
    save()
    return cjson.encode(g)
end
if a.action == 'factor' then
    local g = s.factors[a.jti_hash]
    if not g or g.user_id ~= a.user_id or g.credential_epoch ~= a.credential_epoch then
        return ''
    end
    return cjson.encode(g)
end
return ''
"""


async def _eval_json(redis: Any, script: str, keys: list[str], args: list[str]) -> dict | None:
    async with auth_store_transaction():
        raw = await admission._auth_eval(redis, script, keys, args)
        if raw in ("", b""):
            return None
        try:
            value = json.loads(raw)
            if not isinstance(value, dict):
                raise ValueError
            return value
        except (ValueError, TypeError):
            raise security_store_unavailable() from None


async def _state(
    redis: Any, account: str, action: str, *, keys: list[str] | None = None, **args: Any
) -> dict | None:
    result = await _eval_json(
        redis,
        _LINK_STATE,
        [_state_key(account), *(keys or [])],
        [json.dumps({"action": action, **args})],
    )
    if result is not None and action != "invalidate":
        fields = ("id", "account_key", "user_id", "credential_epoch")
        mail = action in {"store", "peek", "consume", "enrollment"}
        fields += ("email_epoch", "purpose") if mail else ("nonce_hash", "stage", "session_key")
        if action in {"advance", "factor"}:
            fields += ("factor_jti_hash",)
        times = ("issued_at", "auth_expires_at", "resend_expires_at") if mail else ("expires_at",)
        if any(not isinstance(result.get(k), str) for k in fields) or any(
            type(result.get(k)) is not int for k in times
        ):
            raise security_store_unavailable()
        if (mail and result["purpose"] not in {"signin", "reset"}) or (
            not mail and result["stage"] not in {"primary", "reauth"}
        ):
            raise security_store_unavailable()
        try:
            UUID(result["user_id"])
        except ValueError:
            raise security_store_unavailable() from None
    return result


async def _lookup(
    redis: Any,
    *,
    token: str | None = None,
    code: str | None = None,
    account_key: str | None = None,
    live: bool = False,
    purpose: Literal["signin", "reset"] = "signin",
) -> dict | None:
    if (token is None) == (code is None):
        return None
    try:
        key = _token_key(token) if token is not None else _code_key(account_key or "", code or "")
    except ValueError:
        return None
    return await _peek_alias(redis, key, account_key=account_key, live=live, purpose=purpose)


async def _peek_alias(
    redis: Any,
    key: str,
    *,
    account_key: str | None,
    live: bool,
    purpose: Literal["signin", "reset"],
) -> dict | None:
    reference = await _eval_json(redis, _LINK_LOOKUP, [key], [])
    if reference is None:
        return None
    try:
        account, record_id = reference["account_key"], reference["id"]
        if not isinstance(account, str) or not isinstance(record_id, str):
            raise ValueError
    except (KeyError, ValueError):
        raise security_store_unavailable() from None
    if account_key is not None and account != account_key:
        return None
    return await _state(redis, account, "peek", id=record_id, live=live, purpose=purpose)


@dataclass(frozen=True)
class SigninReferenceExchange:
    """A capability handle's sign-in reference: the record id and account HMAC it opened,
    plus its credential epoch. Exchanged by the SAME consuming function as a pasted code."""

    account_key: str
    reference_id: str
    credential_epoch: str
    preauth_nonce: str = field(repr=False)
    stage: Literal["primary", "reauth"]


async def lookup_signin_authority(redis: Any, *, token_hash: str) -> SigninAuthority | None:
    """Nonconsuming: the live, unused sign-in record a mailed token hash indexes."""
    async with auth_store_transaction():
        record = await _peek_alias(
            redis, _hash_key(token_hash), account_key=None, live=True, purpose="signin"
        )
    return _authority(record) if record else None


def _authority(record: dict) -> SigninAuthority:
    return SigninAuthority(
        **{
            k: UUID(record[k]) if k == "user_id" else record[k]
            for k in SigninAuthority.__dataclass_fields__
        }
    )


async def store_signin_authority(
    redis: Any,
    *,
    account_key: str,
    user_id: UUID,
    credential_epoch: str,
    email_epoch: str,
    token: str,
    code: str,
) -> str:
    record = await _state(
        redis,
        account_key,
        "store",
        keys=[_token_key(token), _code_key(account_key, code)],
        record={
            "id": uuid4().hex,
            "purpose": "signin",
            "account_key": account_key,
            "user_id": str(user_id),
            "credential_epoch": credential_epoch,
            "email_epoch": email_epoch,
            "auth_expires_at": 2**53,
        },
    )
    return record["id"] if record else ""


async def consume_signin_authority(
    redis: Any, *, token: str | None = None, code: str | None = None, account_key: str | None = None
) -> SigninAuthority | None:
    async with auth_store_transaction():
        found = await _lookup(redis, token=token, code=code, account_key=account_key, live=True)
        if not found:
            return None
        consumed = await _state(redis, found["account_key"], "consume", id=found["id"], live=True)
        return _authority(consumed) if consumed else None


def _new_code() -> str:
    alphabet = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
    number = secrets.randbits(128)
    symbols = "".join(alphabet[(number >> shift) & 31] for shift in range(125, -1, -5))
    return "-".join([symbols[:5], symbols[5:10], symbols[10:15], symbols[15:20], symbols[20:]])


async def request_signin_link(
    session: AsyncSession, redis: Any, email: str
) -> Callable[[], Coroutine[Any, Any, None]] | None:
    """Reserve mail uniformly; return account-specific work for after request admission."""
    async with auth_store_transaction():
        try:
            reservation = await reserve_email(MailIntent("access", email, uuid4().hex))
        except HTTPException as exc:
            if exc.status_code == 429:
                return
            raise security_store_unavailable() from None
        user = await session.scalar(select(User).where(User.email == email))
        if user is None or not user.is_active or user.is_demo:
            return
        user_id = user.id
        credential_epoch = auth_credential_epoch(user)
        email_epoch = auth_email_epoch(email)

    async def prepare_and_send() -> None:
        token, code = secrets.token_urlsafe(32), _new_code()
        async with auth_store_transaction():
            if not await store_signin_authority(
                redis,
                account_key=auth_account_key(email),
                user_id=user_id,
                credential_epoch=credential_epoch,
                email_epoch=email_epoch,
                token=token,
                code=code,
            ):
                return
        await send_email(
            reservation.intent,
            reservation=reservation,
            subject="Your DossierMD sign-in link",
            text=(
                "Use this link or sign-in code within 30 minutes to try signing in. "
                "You will still need your password and any enrolled second factor.\n\n"
                f"{signin_link(token)}\n\nSign-in code: {code}\n\n"
                "If you didn't request this, you can ignore this email."
            ),
        )

    return prepare_and_send


async def protected_admit(redis: Any, *, account_key: str, identity: ClientIdentity) -> None:
    """Only callers holding a validated live link/evidence may spend these buckets."""
    policy = admission.AUTH_POLICIES["owner_exchange"]
    keys = [f"auth:v1:protected:account:{account_key}"]
    caps = [[policy.user[0], policy.user[1] * 1000]]
    if bucket := admission.network_bucket(identity):
        keys.append(f"auth:v1:protected:network:{bucket}")
        caps.append([policy.network[0], policy.network[1] * 1000])
    allowed, wait = admission._auth_reply(
        await admission._auth_eval(redis, admission._CONNECTION_ADMIT, keys, [json.dumps(caps)])
    )
    admission.record("auth.owner_exchange.protected_user")
    if admission.network_bucket(identity):
        admission.record("auth.owner_exchange.protected_network")
    admission.require_auth_admission(
        admission.AuthDecision(
            AuthReservation("proof", account_key, "owner_exchange") if allowed else None,
            (wait + 999) // 1000,
        )
    )


async def exchange_signin_link(
    session: AsyncSession,
    redis: Any,
    request: SigninLinkExchangeRequest | SigninReferenceExchange,
    *,
    identity: ClientIdentity,
    current: CurrentUser | None = None,
    session_key: str | None = None,
) -> AttemptGrantOut:
    async with auth_store_transaction():
        await admission._admit_global(redis)
        if isinstance(request, SigninReferenceExchange):
            record = await _state(
                redis,
                request.account_key,
                "peek",
                id=request.reference_id,
                live=True,
                purpose="signin",
            )
            if record is not None and record["credential_epoch"] != request.credential_epoch:
                record = None
        else:
            record = await _lookup(
                redis,
                code=request.code,
                account_key=auth_account_key(request.email) if request.email else None,
                live=True,
            )
        user = await session.get(User, UUID(record["user_id"])) if record else None
        valid = (
            user is not None
            and user.is_active
            and not user.is_demo
            and auth_credential_epoch(user) == record["credential_epoch"]
        )
        if request.stage == "reauth":
            valid = (
                valid
                and current is not None
                and current.user_id == user.id
                and session_key is not None
            )
        if not valid:
            await admission.network_guess_admit(redis, purpose="owner_exchange", identity=identity)
            raise unavailable()
        await protected_admit(redis, account_key=record["account_key"], identity=identity)
        token = secrets.token_urlsafe(32)
        grant = {
            "id": uuid4().hex,
            "user_id": str(user.id),
            "nonce_hash": auth_key("preauth-nonce", request.preauth_nonce),
            "stage": request.stage,
            "session_key": session_key if request.stage == "reauth" else "",
            "credential_epoch": record["credential_epoch"],
            "account_key": record["account_key"],
        }
        consumed = await _state(
            redis,
            record["account_key"],
            "consume",
            id=record["id"],
            live=True,
            grant_hash=auth_key("attempt-grant", token),
            grant=grant,
        )
        if consumed is None:
            raise unavailable()
    # No SQL lock waits on Redis. A race after this fence still fails at claim/use.
    from app.services.api_key import lock_credential_user

    try:
        user = await lock_credential_user(session, user.id)
    except HTTPException as exc:
        if exc.status_code == 401:
            raise unavailable() from None
        raise
    recheck_owner(user, _authority(record))
    if current is not None and request.stage == "reauth":
        await recheck_owner_session(session, current)
    return AttemptGrantOut(attempt_grant=token)


async def recheck_owner_session(session: AsyncSession, current: CurrentUser) -> None:
    """Caller holds the credential fence shared by device revocation/sign-in."""
    await refresh_current_user(session, current)
    if current.device_id is not None:
        device = await get_active_device(session, current.user_id, current.device_id)
        if device.auth_epoch != current.device_epoch:
            raise unavailable()


def _owner(record: dict, reservation: AuthReservation) -> OwnerAttempt:
    return OwnerAttempt(
        record["id"],
        reservation,
        UUID(record["user_id"]),
        record["nonce_hash"],
        record["stage"],
        record["session_key"] or None,
        record["credential_epoch"],
        record["expires_at"],
        record.get("factor_jti_hash"),
    )


async def lookup_primary_grant(redis: Any, *, email: str, grant: str, nonce: str) -> bool:
    record = await _state(
        redis,
        auth_account_key(email),
        "peek_grant",
        grant_hash=auth_key("attempt-grant", grant),
        nonce_hash=auth_key("preauth-nonce", nonce),
        stage="primary",
        session_key="",
    )
    return record is not None


async def claim_attempt_grant(
    redis: Any,
    *,
    grant: str,
    nonce: str,
    user: User,
    stage: Literal["primary", "reauth"],
    session_key: str | None = None,
    purpose: admission.AuthPurpose = "login",
) -> OwnerAttempt:
    async with auth_store_transaction():
        account = auth_account_key(user.email)
        record = await _state(
            redis,
            account,
            "claim",
            grant_hash=auth_key("attempt-grant", grant),
            nonce_hash=auth_key("preauth-nonce", nonce),
            user_id=str(user.id),
            stage=stage,
            session_key=session_key or "",
            credential_epoch=auth_credential_epoch(user),
        )
        if record is None or not user.is_active or user.is_demo:
            raise unavailable()
        reservation = AuthReservation(
            record["id"],
            account,
            purpose,
            protected=True,
            credential_epoch=record["credential_epoch"],
            authority_expires_at=record["expires_at"],
            authority_id=record.get("authority_id"),
        )
        admission.require_auth_admission(
            await admission._reserve_auth(redis, reservation, continuation=False)
        )
        return _owner(record, reservation)


def owner_ceremony(owner: OwnerAttempt) -> dict[str, Any]:
    """What a stored two-step sign-in keeps of the claimed attempt, for ``resume_owner``."""
    return {
        "id": owner.id,
        "user_id": str(owner.user_id),
        "nonce_hash": owner.nonce_hash,
        "stage": owner.stage,
        "session_key": owner.session_key or "",
        "credential_epoch": owner.credential_epoch,
        "expires_at": owner.expires_at,
    }


async def resume_owner(redis: Any, record: dict[str, Any], *, account_key: str) -> OwnerAttempt:
    """The second step of a sign-in whose first step claimed the grant. The one-use ceremony
    that holds ``record`` is already spent, so an attempt is resumed at most once, and never
    past the grant's own expiry. Waiting cannot help a refused one: it reads as expired."""
    reservation = AuthReservation(
        record["id"],
        account_key,
        "login",
        protected=True,
        credential_epoch=record["credential_epoch"],
        authority_expires_at=record["expires_at"],
    )
    decision = await admission._reserve_auth(redis, reservation, continuation=False)
    if decision.reservation is None:
        raise unavailable()
    return _owner(record, reservation)


async def advance_owner_factor(redis: Any, owner: OwnerAttempt, jti: str, expires_at: int) -> None:
    async with auth_store_transaction():
        account = owner.reservation.account_key
        record = {**owner_ceremony(owner), "account_key": account}
        result = await _state(
            redis,
            account,
            "advance",
            keys=[
                f"auth:v1:reservation:{owner.reservation.id}",
                f"auth:v1:owner_pending:{account}",
            ],
            owner=record,
            account_key=account,
            jti_hash=auth_key("factor-jti", jti),
            expires_at=expires_at,
        )
        if result is None:
            raise security_store_unavailable()


async def claim_owner_factor(redis: Any, *, user: User, jti: str, remaining: int) -> OwnerAttempt:
    account, ceremony = auth_account_key(user.email), auth_key("factor-jti", jti)
    record = await _state(
        redis,
        account,
        "factor",
        jti_hash=ceremony,
        user_id=str(user.id),
        credential_epoch=auth_credential_epoch(user),
    )
    if record is None:
        raise unavailable()
    # Each verifier has at most 30s, capped by the original authority expiry.
    # The signed continuation retains the
    # owner id; a late verifier must never finish a later retry's reservation.
    reservation = AuthReservation(
        uuid4().hex,
        account,
        "factor",
        ceremony,
        remaining,
        protected=True,
        credential_epoch=record["credential_epoch"],
        authority_expires_at=record["expires_at"],
    )
    admission.require_auth_admission(
        await admission._reserve_auth(redis, reservation, continuation=False)
    )
    return _owner(record, reservation)


async def record_reset_mail(
    redis: Any, *, user: User, token: str, auth_expires_at: int
) -> ResetMailReference | None:
    account = auth_account_key(user.email)
    record = await _state(
        redis,
        account,
        "store",
        keys=[_token_key(token)],
        record={
            "id": uuid4().hex,
            "purpose": "reset",
            "account_key": account,
            "user_id": str(user.id),
            "credential_epoch": auth_credential_epoch(user),
            "email_epoch": auth_email_epoch(user.email),
            "auth_expires_at": auth_expires_at,
        },
    )
    return (
        ResetMailReference(
            record["id"], account, record["auth_expires_at"], record["resend_expires_at"]
        )
        if record
        else None
    )


async def consume_reset_mail(redis: Any, record: dict | None) -> bool:
    """Spend a mailed reset link's record, and its siblings, for a reset that leaves the
    password unchanged. False when already spent, or for a link that has no record."""
    if record is None:
        return False
    async with auth_store_transaction():
        consumed = await _state(
            redis, record["account_key"], "consume", id=record["id"], live=True, purpose="reset"
        )
    return consumed is not None


async def verify_resend_evidence(
    redis: Any,
    *,
    email: str,
    credential_epoch: str,
    email_epoch: str,
    prior_mail_token: str | None = None,
    prior_signin_code: str | None = None,
) -> InboxEvidence | None:
    async with auth_store_transaction():
        record = await _lookup(
            redis,
            token=prior_mail_token,
            code=prior_signin_code,
            account_key=auth_account_key(email),
        )
        if (
            not record
            or record["purpose"] not in {"reset", "signin"}
            or record["credential_epoch"] != credential_epoch
            or record["email_epoch"] != email_epoch
        ):
            return None
        return InboxEvidence(
            record["id"],
            UUID(record["user_id"]),
            record["account_key"],
            record["email_epoch"],
            record["credential_epoch"],
            record["resend_expires_at"],
            email,
        )


async def reserve_inbox_reset(evidence: InboxEvidence, *, dedupe_id: str) -> MailReservation:
    return await reserve_email(MailIntent("inbox_reset", evidence.email, dedupe_id))


async def invalidate_auth_links(redis: Any, *, email: str, credential_epoch: str) -> None:
    """Post-commit cleanup; epoch comparison remains authoritative on store loss."""
    try:
        await _state(
            redis, auth_account_key(email), "invalidate", credential_epoch=credential_epoch
        )
    except HTTPException:
        # Fixed-purpose metric only; no account identifiers or exception text.
        admission.METRICS.incr("auth.outage.owner_exchange")


async def invalidate_changed_auth_links(redis: Any, user: User, previous_epoch: str) -> None:
    """After a committed reauth, retire aliases if it consumed a recovery code."""
    if auth_credential_epoch(user) != previous_epoch:
        await invalidate_auth_links(redis, email=user.email, credential_epoch=previous_epoch)
