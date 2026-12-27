"""Best-effort fixed-window rate limiting backed by Redis.

Used to throttle the unauthenticated auth surface (login / register / reset) against
brute force, credential stuffing, and reset-email bombing. Fail-OPEN: if Redis is
unavailable or errors, requests are allowed — a rate limiter must never lock out
legitimate users when the backing store is down. Second-factor controls below use an
explicit fail-closed policy for configured security storage instead.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import threading
import time
import unicodedata
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from ipaddress import ip_network
from types import MappingProxyType
from typing import Any, Literal, cast
from uuid import UUID, uuid4

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from fastapi import HTTPException, Request, status
from pydantic import TypeAdapter

from app.config import get_settings
from app.observability.metrics import METRICS
from app.schemas import NormalizedEmail
from app.services.admission_observer import record
from app.services.cost_admission import admit_anonymous
from app.services.proxy_peers import ProxyPeerSet, _canonical_ip


@dataclass(frozen=True)
class ClientIdentity:
    ip: str | None = field(repr=False)
    source: Literal["direct", "caddy", "app_platform", "unavailable"]
    verified: bool


def client_identity(request: Request) -> ClientIdentity:
    """One verified observation per request, based only on the selected profile."""
    # Lifespan state may be shared or shallow-copied; the scope owns this observation.
    cached: ClientIdentity | None = request.scope.get("_dossiermd_client_identity")
    if cached is not None:
        return cached
    identity = ClientIdentity(None, "unavailable", False)
    settings = get_settings()
    mode = settings.effective_client_ip_mode
    peer = _canonical_ip(request.client.host) if request.client else None
    if mode == "direct" and peer is not None:
        identity = ClientIdentity(str(peer), "direct", True)
    elif mode in ("caddy", "app_platform") and peer is not None:
        app = request.scope.get("app")
        peers = getattr(app.state, "client_proxy_peers", None) if app is not None else None
        if peers is None:
            # Static peers work without lifespan; named peers never resolve on a request.
            peers = ProxyPeerSet(settings.trusted_proxy_peers)
        xff = request.headers.getlist("x-forwarded-for")
        if peers.contains(peer) and len(xff) == 1:
            address = _canonical_ip(xff[0])
            edge_header = settings.client_ip_header if mode == "app_platform" else ""
            edge_values = request.headers.getlist(edge_header) if edge_header else []
            if edge_values:
                if len(edge_values) != 1 or _canonical_ip(edge_values[0]) != address:
                    address = None
            if address is not None:
                identity = ClientIdentity(str(address), mode, True)
    request.scope["_dossiermd_client_identity"] = identity
    return identity


def client_ip(request: Request) -> str | None:
    """Compatibility wrapper while consumers migrate to the shared identity."""
    return client_identity(request).ip


def network_bucket(identity: ClientIdentity) -> str | None:
    """Opaque IPv4 /32 or IPv6 /64 budget; unavailable identities have no bucket."""
    if not identity.verified or identity.ip is None:
        return None
    address = _canonical_ip(identity.ip)
    if address is None:
        return None
    key = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=b"dossiermd/client-identity/v1",
        info=b"dossiermd/network-bucket/v1",
    ).derive(get_settings().jwt_secret.get_secret_value().encode("utf-8"))
    network = ip_network(f"{address}/{32 if address.version == 4 else 64}", strict=False)
    message = f"ipv{address.version}:{network.with_prefixlen}".encode("ascii")
    return "v1:" + hmac.new(key, message, hashlib.sha256).hexdigest()


def identity_ip_line(identity: ClientIdentity) -> str:
    """Shared sign-in alert copy; an unverified observation never displays an address."""
    if not identity.verified or not identity.ip:
        return "IP unavailable"
    if identity.source in ("direct", "caddy", "app_platform"):
        return f"IP {identity.ip}"
    return "IP unavailable"


async def network_rate_limit(
    redis: Any,
    request: Request,
    purpose: str,
    *,
    limit: int,
    window_seconds: int,
    fail_closed: bool = False,
) -> None:
    """Charge verified networks only; invitation admission retains its closed counter."""
    bucket = network_bucket(client_identity(request))
    if bucket is not None:
        key = f"{purpose}:ip:{bucket}"
        if fail_closed:
            try:
                await _invitation_counter(redis, f"rl:{key}", limit, window_seconds)
            finally:
                record("rate_limit", key)
        else:
            await rate_limit(redis, key, limit=limit, window_seconds=window_seconds)


# One deadline for a whole check, shorter than the shared pool's per-reply timeout, because
# callers may hold a lock (AI rate limit: the family crypto lock).
_REDIS_TIMEOUT_S = 1

# SET EX creates the first count with its expiry; INCR retains that expiry.
_COUNT_IN_WINDOW = """
if not redis.call('GET', KEYS[1]) then
    redis.call('SET', KEYS[1], 1, 'EX', ARGV[1])
    return 1
end
return redis.call('INCR', KEYS[1])
"""


class FailureLimit:
    """Check before verification, then charge only a failed password/code check.

    The window starts at the first failure and expires without being extended. A
    challenge's failures therefore cannot reset at a fixed-window boundary.
    """

    def __init__(
        self,
        redis,
        key: str,
        *,
        limit: int,
        window_seconds: int,
        fail_closed: bool = False,
        degraded: bool = False,
        unavailable: Callable[[], HTTPException] | None = None,
    ) -> None:
        self.redis = redis
        self.bucket = f"rl:{key}"
        self.limit = limit
        self.window_seconds = window_seconds
        self.fail_closed = fail_closed
        self.degraded = degraded
        # The refusal a fail-closed limit raises while its store is unreachable.
        self._unavailable = unavailable or _twofa_unavailable

    async def check(self) -> None:
        if self.fail_closed and self.degraded:
            record("FailureLimit.check", self.bucket)
            raise self._unavailable()
        if self.redis is None:
            return
        try:
            async with asyncio.timeout(_REDIS_TIMEOUT_S):
                count = int(await self.redis.get(self.bucket) or 0)
                retry_after = await self.redis.ttl(self.bucket) if count >= self.limit else 0
        except Exception as exc:  # noqa: BLE001 — only factor counters fail closed
            if self.fail_closed:
                record("FailureLimit.check", self.bucket)
                raise self._unavailable() from exc
            return
        record("FailureLimit.check", self.bucket)
        if count >= self.limit:
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                "Too many attempts. Please wait a moment and try again.",
                headers={"Retry-After": str(max(1, retry_after))},
            )

    async def record_failure(self) -> None:
        if self.fail_closed and self.degraded:
            raise self._unavailable()
        if self.redis is None:
            return
        try:
            async with asyncio.timeout(_REDIS_TIMEOUT_S):
                await self.redis.eval(_COUNT_IN_WINDOW, 1, self.bucket, self.window_seconds)
        except Exception as exc:  # noqa: BLE001 — only factor counters fail closed
            if self.fail_closed:
                raise self._unavailable() from exc
            return


async def rate_limit(redis, key: str, *, limit: int, window_seconds: int) -> str | None:
    """Allow at most ``limit`` calls per ``window_seconds`` for ``key``. Raises 429
    when exceeded. Return the charged bucket for callers that may refund it.
    No-op when ``redis`` is None, unreachable or stalled (fail-open). One script counts the
    charge and, on the first, sets the expiry with it, so no bucket is left without one."""
    if redis is None:
        return None
    now = int(time.time())
    window = now // window_seconds
    bucket = f"rl:{key}:{window}"
    try:
        async with asyncio.timeout(_REDIS_TIMEOUT_S):
            count = int(await redis.eval(_COUNT_IN_WINDOW, 1, bucket, window_seconds))
    except Exception:  # noqa: BLE001 — never block auth on a Redis hiccup
        return None
    record("rate_limit", key)
    if count > limit:
        # Retry-After = seconds until this fixed window rolls over. Without it a client can only
        # guess, and an eager retry on a slow network lands straight back in the spent bucket.
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Too many attempts. Please wait a moment and try again.",
            headers={"Retry-After": str(window_seconds - now % window_seconds)},
        )
    return bucket


async def ai_rate_limit(redis, user_id) -> None:
    """Per-user cost governor for the cost-bearing AI endpoints (assistant chat/stream, voice
    transcribe/parse). Two windows (per-minute + per-day) from ``DM_AI_RATE_*``. Fail-open without
    Redis. Shared so one user can't loop the LLM/Whisper as fast as HTTP allows — the single
    highest-leverage cost cap once a real model is configured."""
    s = get_settings()
    await rate_limit(redis, f"ai:min:{user_id}", limit=s.ai_rate_per_minute, window_seconds=60)
    await rate_limit(redis, f"ai:day:{user_id}", limit=s.ai_rate_per_day, window_seconds=86_400)


# Only second-factor controls fail closed. Keep the general limiter above fail-open.
_TWOFA_INCREMENT = """
local count = redis.call('INCR', KEYS[1])
if count == 1 then redis.call('EXPIRE', KEYS[1], ARGV[1]) end
return count
"""

_TWOFA_ADMIT = """
local failures = tonumber(redis.call('HGET', KEYS[1], 'failures') or '0')
local pending = tonumber(redis.call('HGET', KEYS[1], 'pending') or '0')
if failures >= 5 then return -1 end
if failures + pending >= 5 then return -2 end
redis.call('HINCRBY', KEYS[1], 'pending', 1)
redis.call('EXPIRE', KEYS[1], ARGV[1])
return 1
"""

_TWOFA_FINISH = """
if redis.call('EXISTS', KEYS[1]) == 0 then return 0 end
redis.call('HINCRBY', KEYS[1], 'pending', -1)
if ARGV[1] == '1' then
    return redis.call('HINCRBY', KEYS[1], 'failures', 1)
end
return 0
"""


def _twofa_unavailable() -> HTTPException:
    return HTTPException(
        status.HTTP_503_SERVICE_UNAVAILABLE,
        "Two-factor verification is temporarily unavailable. Please try again shortly.",
        headers={"Retry-After": "5"},
    )


async def _twofa_eval(redis: Any, script: str, key: str, *args: int) -> int:
    try:
        async with asyncio.timeout(_REDIS_TIMEOUT_S):
            return int(await redis.eval(script, 1, key, *args))
    except Exception as exc:  # noqa: BLE001 — configured Redis must enforce this control
        raise _twofa_unavailable() from exc


async def twofa_rate_limit(redis: Any, user_id: UUID, *, degraded: bool = False) -> None:
    """Five checks per five-minute window; fail closed on a configured Redis outage."""
    if degraded:
        record("auth.factor_checks")
        raise _twofa_unavailable()
    if redis is None:
        return
    now = int(time.time())
    try:
        count = await _twofa_eval(
            redis, _TWOFA_INCREMENT, f"rl:2fa:user:{user_id}:{now // 300}", 300
        )
    except HTTPException:
        record("auth.factor_checks")
        raise
    record("auth.factor_checks")
    if count > 5:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Too many attempts. Please wait a moment and try again.",
            headers={"Retry-After": str(300 - now % 300)},
        )


async def check_twofa_challenge(redis: Any, jti: str) -> None:
    """Reserve a check atomically, so concurrent guesses cannot overrun five misses."""
    if redis is None:
        return
    try:
        admitted = await _twofa_eval(redis, _TWOFA_ADMIT, f"2fa:failures:{jti}", 300)
    except HTTPException:
        record("auth.factor_challenge")
        raise
    record("auth.factor_challenge")
    if admitted == -1:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "challenge expired, sign in again")
    if admitted == -2:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Two-factor verification is already in progress. Please try again shortly.",
            headers={"Retry-After": "1"},
        )


async def finish_twofa_challenge(redis: Any, jti: str, *, failed: bool) -> bool:
    """Release the reservation and count a miss; only the fifth miss wins the alert."""
    if redis is None:
        return False
    return await _twofa_eval(redis, _TWOFA_FINISH, f"2fa:failures:{jti}", int(failed)) == 5


# Authentication uses closed, exact leases; unrelated counters above retain their policy.
AuthPurpose = Literal[
    "login",
    "factor",
    "refresh",
    "passkey_begin",
    "passkey_complete",
    "reauth",
    "factor_setup",
    "factor_change",
    "passkey_enroll",
    "pat_mint",
    "bulk_step_up",
    "bulk_passkey_begin",
    "credential_change",
    "claim_grant",
    "account_close",
    "family_leave",
    "family_erase",
    "recovery_reissue",
    "register",
    "register_accept",
    "register_graduate",
    "signup_resend",
    "email_resend",
    "email_verify",
    "signup_confirm",
    "email_confirm",
    "reset_password",
    "recover",
    "request_reset",
    "signin_request",
    "invitation_lookup",
    "invitation_verify",
    "demo",
    "country_availability",
    "security_read",
    "recovery_acknowledge",
    "logout",
    "owner_exchange",
    "capability_open",
    "rescue",
    "vault_epoch",
    "opaque_login_finish",
]


@dataclass(frozen=True)
class AuthPolicy:
    network: tuple[int, int] | None = None
    user: tuple[int, int] | None = None
    session: tuple[int, int] | None = None
    recipient: tuple[int, int] | None = None
    stage: str = "primary"
    failures: bool = False
    anonymous: bool = True


AUTH_POLICIES: Mapping[AuthPurpose, AuthPolicy] = MappingProxyType(
    {
        "login": AuthPolicy((60, 60), failures=True),
        "factor": AuthPolicy((60, 60), stage="factor", failures=True),
        "claim_grant": AuthPolicy(stage="reauth", failures=True, anonymous=False),
        "refresh": AuthPolicy((120, 60), (60, 60), (10, 60)),
        "passkey_begin": AuthPolicy((30, 60)),
        "passkey_complete": AuthPolicy((30, 60), failures=True),
        **{
            p: AuthPolicy(
                user=(30, 60), session=(10, 60), stage="reauth", failures=True, anonymous=False
            )
            for p in (
                "reauth",
                "factor_setup",
                "factor_change",
                "passkey_enroll",
                "pat_mint",
                "bulk_step_up",
                "bulk_passkey_begin",
                "credential_change",
                "account_close",
                "family_leave",
                "family_erase",
                "recovery_reissue",
            )
        },
        **{
            p: AuthPolicy((10, 3600), recipient=(5, 3600))
            for p in ("register", "register_accept", "register_graduate")
        },
        **{
            p: AuthPolicy(
                (30, 3600),
                (10, 3600) if p != "signup_resend" else None,
                recipient=(3, 3600),
            )
            for p in ("signup_resend", "email_resend", "email_verify")
        },
        **{
            p: AuthPolicy((20, 3600))
            for p in ("signup_confirm", "email_confirm", "reset_password", "invitation_verify")
        },
        "recover": AuthPolicy((20, 3600), recipient=(8, 3600)),
        **{p: AuthPolicy((30, 3600)) for p in ("request_reset", "signin_request")},
        "invitation_lookup": AuthPolicy((30, 60)),
        "demo": AuthPolicy((30, 300)),
        "country_availability": AuthPolicy((120, 3600)),
        "security_read": AuthPolicy(user=(120, 60), anonymous=False),
        "recovery_acknowledge": AuthPolicy(user=(30, 60), anonymous=False),
        "logout": AuthPolicy(anonymous=False),
        "owner_exchange": AuthPolicy((30, 60), (5, 300)),
        # 30 capability opens/minute/verified network (unavailable identity: none).
        "capability_open": AuthPolicy((30, 60)),
        # A mailed rescue link is pressed once; 20/hour per network bounds token guessing.
        "rescue": AuthPolicy((20, 3600)),
        # The public grant-epoch read: its own budget, not the country check's.
        "vault_epoch": AuthPolicy((120, 3600)),
        # KE3 of a sign-in. /auth/opaque/login/start already charged the account's failure
        # budget for this ceremony, so this stage counts no failure of its own (a bad KE3 is
        # one failed attempt, not two) and is never held back by the delay that charge set.
        # A valid KE3 with no second factor pending still clears the account's ledger.
        "opaque_login_finish": AuthPolicy((60, 60)),
    }
)


@dataclass(frozen=True)
class AuthReservation:
    id: str
    account_key: str | None
    purpose: AuthPurpose
    ceremony_key: str | None = None
    ceremony_ttl: int = 300
    protected: bool = False
    credential_epoch: str | None = None
    authority_expires_at: int | None = None
    authority_id: str | None = None
    # Carries the KE3 of a proof whose start already charged the account and waited out its
    # delay, so the delay that same charge set does not hold this request back.
    charged_at_start: bool = False


AuthOutcome = Literal["failed", "passed", "complete", "refunded", "cancelled"]


@dataclass(frozen=True)
class AuthDecision:
    reservation: AuthReservation | None
    retry_after_seconds: int = 0
    next_action: str | None = None


def auth_delay_seconds(failures: int) -> int:
    if failures >= 20:
        return 30
    if failures >= 10:
        return 10
    return 2 if failures >= 5 else 0


def auth_key(purpose: str, value: str) -> str:
    secret = get_settings().jwt_secret.get_secret_value().encode()
    return hmac.new(
        secret, f"dossiermd/auth/v1/{purpose}\0{value}".encode(), hashlib.sha256
    ).hexdigest()


def auth_account_key(email: str) -> str:
    return auth_key("account", str(TypeAdapter(NormalizedEmail).validate_python(email.strip())))


def security_store_unavailable() -> HTTPException:
    return HTTPException(
        503,
        {
            "code": "security_store_unavailable",
            "message": "Sign-in checks are temporarily unavailable. Try again in 5 seconds.",
        },
        headers={"Retry-After": "5"},
    )


_AUTH_DEADLINE: ContextVar[float | None] = ContextVar("auth_store_deadline", default=None)


class StoreBudget:
    """The store time an operation has left, for stages separated by non-store work.

    A route that admits, reads its own database, then admits again must not let that read
    (or Argon2, password screening, a cold SQL compile on a starved host) burn the store
    deadline: only time spent INSIDE ``auth_store_transaction(budget=...)`` is charged. The
    total store time across all stages stays bounded by one ``_REDIS_TIMEOUT_S``; a stalled
    store still answers 503 once that second is spent, and an exhausted budget refuses."""

    def __init__(self) -> None:
        self.remaining = float(_REDIS_TIMEOUT_S)

    def deadline(self) -> float:
        """An absolute deadline for a stage that starts now."""
        return asyncio.get_running_loop().time() + self.remaining


@asynccontextmanager
async def auth_store_transaction(
    *, deadline: float | None = None, budget: StoreBudget | None = None
) -> AsyncIterator[float]:
    """Nested admission stages share one absolute deadline, never one per key.

    With ``budget`` the stage runs on the store time left and charges what it uses."""
    if budget is not None:
        loop = asyncio.get_running_loop()
        started = loop.time()
        try:
            async with auth_store_transaction(deadline=started + budget.remaining) as stage:
                yield stage
        finally:
            budget.remaining = max(0.0, budget.remaining - (loop.time() - started))
        return
    current_deadline = _AUTH_DEADLINE.get()
    if current_deadline is not None:
        deadline = min(deadline, current_deadline) if deadline is not None else current_deadline
    if deadline is None:
        deadline = asyncio.get_running_loop().time() + _REDIS_TIMEOUT_S
    token = _AUTH_DEADLINE.set(deadline)
    try:
        if deadline <= asyncio.get_running_loop().time():
            raise security_store_unavailable()
        async with asyncio.timeout_at(deadline):
            yield deadline
    except HTTPException:
        raise
    except (TimeoutError, ConnectionError):
        raise security_store_unavailable() from None
    finally:
        _AUTH_DEADLINE.reset(token)


async def _auth_eval(
    redis: Any, script: str, keys: Sequence[str], args: Sequence[str | int]
) -> object:
    if redis is None:
        raise security_store_unavailable()
    try:
        return await redis.eval(script, len(keys), *keys, *args)
    except Exception:
        raise security_store_unavailable() from None


async def _admit_global(redis: Any) -> None:
    await admit_anonymous(redis)


_AUTH_NETWORK = """
local n = tonumber(redis.call('GET', KEYS[1]) or '0')
if n >= tonumber(ARGV[1]) then return {0, math.max(1, redis.call('PTTL', KEYS[1]))} end
redis.call('INCR', KEYS[1])
if n == 0 then redis.call('PEXPIRE', KEYS[1], ARGV[2]) end
return {1, 0}
"""

# KEYS: exact lease, account pending, failure hash, user/session counters,
# signed factor ceremony + its pending leases. All identifiers are server HMACs.
_AUTH_RESERVE = """
local a = cjson.decode(ARGV[1])
local clock = redis.call('TIME')
local now = tonumber(clock[1])*1000 + math.floor(tonumber(clock[2])/1000)
local expiry = now + 30000
local function delay(n)
    if n >= 20 then return 30000 elseif n >= 10 then return 10000 elseif n >= 5 then return 2000 end
    return 0
end
if a.continuation then
    if redis.call('HGET', KEYS[1], 'purpose') ~= a.purpose then return {0, 5000} end
    expiry = tonumber(redis.call('HGET', KEYS[1], 'expires')) or 0
    if expiry <= now or redis.call('HGET', KEYS[1], 'account') ~= '' then return {0, 5000} end
end
if a.authority_expires_at > 0 then
    expiry = math.min(expiry, a.authority_expires_at*1000)
    if expiry <= now then return {0, 5000} end
end
if a.account ~= '' then
    redis.call('ZREMRANGEBYSCORE', KEYS[2], '-inf', now)
    local failures = tonumber(redis.call('HGET', KEYS[3], 'failures') or '0')
    local ready = tonumber(redis.call('HGET', KEYS[3], 'ready_at_ms') or '0')
    if a.waits and ready > now then return {0, ready-now} end
    local pending = redis.call('ZCARD', KEYS[2])
    local cap = 5
    if a.failures and failures >= 5 then cap = 1 end
    if pending >= cap then
        local first = redis.call('ZRANGE', KEYS[2], 0, 0, 'WITHSCORES')
        return {0, math.max(1, tonumber(first[2])-now)}
    end
end
if a.ceremony ~= '' then
    redis.call('ZREMRANGEBYSCORE', KEYS[7], '-inf', now)
    if redis.call('HGET', KEYS[6], 'used') == '1' then
        return {0, math.max(1, redis.call('PTTL', KEYS[6]))}
    end
    local misses = tonumber(redis.call('HGET', KEYS[6], 'misses') or '0')
    if misses + redis.call('ZCARD', KEYS[7]) >= 5 then
        return {0, math.max(1, redis.call('PTTL', KEYS[6]))}
    end
end
for i=4,5 do
    local cap = a.caps[i-3]
    if cap[1] > 0 and tonumber(redis.call('GET', KEYS[i]) or '0') >= cap[1] then
        return {0, math.max(1, redis.call('PTTL', KEYS[i]))}
    end
end
for i=4,5 do
    local cap = a.caps[i-3]
    if cap[1] > 0 then
        if redis.call('INCR', KEYS[i]) == 1 then redis.call('PEXPIRE', KEYS[i], cap[2]) end
    end
end
redis.call('HSET', KEYS[1], 'purpose', a.purpose, 'account', a.account,
           'ceremony', a.ceremony, 'expires', expiry)
redis.call('PEXPIREAT', KEYS[1], expiry)
if a.account ~= '' then
    redis.call('ZADD', KEYS[2], expiry, a.id)
    redis.call('PEXPIRE', KEYS[2], 30000)
    local failures = tonumber(redis.call('HGET', KEYS[3], 'failures') or '0')
    if a.waits and failures >= 5 then
        redis.call('HSET', KEYS[3], 'ready_at_ms', now+delay(failures))
    end
end
if a.ceremony ~= '' then
    if redis.call('EXISTS', KEYS[6]) == 0 then
        redis.call('HSET', KEYS[6], 'misses', 0)
        local ceremony_expiry = now + a.ceremony_ttl*1000
        if a.authority_expires_at > 0 then
            ceremony_expiry = math.min(ceremony_expiry, a.authority_expires_at*1000)
        end
        redis.call('PEXPIREAT', KEYS[6], ceremony_expiry)
    end
    redis.call('ZADD', KEYS[7], expiry, a.id)
    redis.call('PEXPIRE', KEYS[7], 30000)
end
return {1, 0}
"""

_AUTH_FINISH = """
local a = cjson.decode(ARGV[1])
local clock = redis.call('TIME')
local now = tonumber(clock[1])*1000 + math.floor(tonumber(clock[2])/1000)
if redis.call('HGET', KEYS[1], 'purpose') ~= a.purpose or
   redis.call('HGET', KEYS[1], 'account') ~= a.account or
   redis.call('HGET', KEYS[1], 'ceremony') ~= a.ceremony or
   tonumber(redis.call('HGET', KEYS[1], 'expires') or '0') <= now then return {0, 0} end
if a.account ~= '' and not redis.call('ZSCORE', KEYS[2], a.id) then return {0, 0} end
if a.ceremony ~= '' then
    if not redis.call('ZSCORE', KEYS[5], a.id) or redis.call('EXISTS', KEYS[4]) == 0 or
       redis.call('HGET', KEYS[4], 'used') == '1' then return {0, 0} end
    if a.outcome == 'complete' then redis.call('HSET', KEYS[4], 'used', 1) end
    if a.outcome == 'failed' then
        local misses = redis.call('HINCRBY', KEYS[4], 'misses', 1)
        if misses == 5 then redis.call('HSET', KEYS[4], 'alert_id', a.id) end
    end
    redis.call('ZREM', KEYS[5], a.id)
end
redis.call('DEL', KEYS[1])
if a.account ~= '' then redis.call('ZREM', KEYS[2], a.id) end
local count = 0
if a.account ~= '' and a.outcome == 'failed' and a.failures then
    local first = redis.call('EXISTS', KEYS[3]) == 0
    count = redis.call('HINCRBY', KEYS[3], 'failures', 1)
    if first then redis.call('PEXPIRE', KEYS[3], 900000) end
    local delay = 0
    if count >= 20 then delay = 30000
    elseif count >= 10 then delay = 10000
    elseif count >= 5 then delay = 2000 end
    local ready = tonumber(redis.call('HGET', KEYS[3], 'ready_at_ms') or '0')
    redis.call('HSET', KEYS[3], 'ready_at_ms', math.max(ready, now+delay))
end
if a.account ~= '' and a.outcome == 'refunded' and
   tonumber(redis.call('HGET', KEYS[3], 'failures') or '0') > 0 then
    redis.call('HINCRBY', KEYS[3], 'failures', -1)
end
if a.account ~= '' and a.outcome == 'complete' then
    -- Retire older leases: their late failures cannot recreate the cleared window.
    redis.call('DEL', KEYS[2], KEYS[3], KEYS[6], KEYS[7])
end
return {1, count}
"""

_AUTH_FACTOR_ALERT = """
if redis.call('HGET', KEYS[1], 'alert_id') ~= ARGV[1] then return {0, 0} end
redis.call('HDEL', KEYS[1], 'alert_id')
return {1, 0}
"""


def _auth_reply(reply: object) -> tuple[int, int]:
    if (
        not isinstance(reply, (list, tuple))
        or len(reply) != 2
        or any(type(v) is not int for v in reply)
        or reply[0] not in (0, 1)
        or reply[1] < 0
    ):
        raise security_store_unavailable()
    return reply[0], reply[1]


def require_auth_admission(decision: AuthDecision) -> AuthReservation:
    if decision.reservation is None:
        seconds = max(1, decision.retry_after_seconds)
        raise HTTPException(
            429,
            {
                "code": "rate_limited",
                "message": f"Please wait {seconds} seconds and try again.",
                "retry_after_seconds": seconds,
                "next_action": decision.next_action or "retry",
            },
            headers={"Retry-After": str(seconds)},
        )
    return decision.reservation


async def network_guess_admit(
    redis: Any, *, purpose: AuthPurpose, identity: ClientIdentity
) -> None:
    policy = AUTH_POLICIES[purpose]
    bucket = network_bucket(identity)
    if bucket is None or policy.network is None:
        return
    async with auth_store_transaction():
        allowed, retry_ms = _auth_reply(
            await _auth_eval(
                redis,
                _AUTH_NETWORK,
                [f"auth:v1:network:{purpose}:{bucket}"],
                [policy.network[0], policy.network[1] * 1000],
            )
        )
        record(f"auth.{purpose}.network")
        if not allowed:
            METRICS.incr(f"auth.refusal.{purpose}")
            require_auth_admission(AuthDecision(None, (retry_ms + 999) // 1000))


async def _reserve_auth(
    redis: Any, reservation: AuthReservation, *, continuation: bool, session_key: str | None = None
) -> AuthDecision:
    p = AUTH_POLICIES[reservation.purpose]
    account, ceremony = reservation.account_key or "", reservation.ceremony_key or ""
    args = {
        "id": reservation.id,
        "purpose": reservation.purpose,
        "account": account,
        "ceremony": ceremony,
        "ceremony_ttl": reservation.ceremony_ttl,
        "authority_expires_at": reservation.authority_expires_at or 0,
        "failures": p.failures and not reservation.protected,
        "waits": p.failures and not reservation.protected and not reservation.charged_at_start,
        "continuation": continuation,
        "caps": [
            [p.user[0], p.user[1] * 1000]
            if p.user and account and not reservation.protected
            else [0, 0],
            [p.session[0], p.session[1] * 1000]
            if p.session and session_key and not reservation.protected
            else [0, 0],
        ],
    }
    keys = [
        f"auth:v1:reservation:{reservation.id}",
        f"auth:v1:{'owner_pending' if reservation.protected else 'pending'}:{account}",
        f"auth:v1:fail:{account}",
        f"auth:v1:user:{reservation.purpose}:{account}",
        f"auth:v1:session:{reservation.purpose}:{session_key or ''}",
        f"auth:v1:ceremony:{ceremony}",
        f"auth:v1:ceremony_pending:{ceremony}",
    ]
    allowed, retry_ms = _auth_reply(
        await _auth_eval(redis, _AUTH_RESERVE, keys, [json.dumps(args)])
    )
    if account and not reservation.protected:
        record(f"auth.{reservation.purpose}.account")
        if p.user:
            record(f"auth.{reservation.purpose}.user")
    if session_key and p.session and not reservation.protected:
        record(f"auth.{reservation.purpose}.session")
    if ceremony:
        record("auth.factor.ceremony")
    if not allowed:
        METRICS.incr(f"auth.refusal.{reservation.purpose}")
    return AuthDecision(
        reservation if allowed else None,
        (retry_ms + 999) // 1000,
        None if allowed else "security_check" if p.failures else "retry",
    )


async def auth_admit(
    redis: Any,
    *,
    purpose: AuthPurpose,
    identity: ClientIdentity,
    account_key: str | None = None,
    session_key: str | None = None,
    ceremony_key: str | None = None,
    ceremony_ttl: int = 300,
    charged_at_start: bool = False,
) -> AuthDecision:
    record(f"auth.{purpose}.admit")
    try:
        async with auth_store_transaction():
            await network_guess_admit(redis, purpose=purpose, identity=identity)
            if AUTH_POLICIES[purpose].anonymous:
                await _admit_global(redis)
            return await _reserve_auth(
                redis,
                AuthReservation(
                    uuid4().hex,
                    account_key,
                    purpose,
                    ceremony_key,
                    ceremony_ttl,
                    charged_at_start=charged_at_start,
                ),
                continuation=False,
                session_key=session_key,
            )
    except HTTPException as exc:
        if exc.status_code == 503:
            refused = isinstance(exc.detail, dict) and exc.detail.get("code") == "resource_busy"
            METRICS.incr(f"auth.{'refusal' if refused else 'outage'}.{purpose}")
        raise


async def auth_account_admit(
    redis: Any,
    reservation: AuthReservation,
    *,
    account_key: str,
    session_key: str | None = None,
    ceremony_key: str | None = None,
    ceremony_ttl: int = 300,
) -> AuthDecision:
    record(f"auth.{reservation.purpose}.account_admit")
    try:
        async with auth_store_transaction():
            return await _reserve_auth(
                redis,
                replace(
                    reservation,
                    account_key=account_key,
                    ceremony_key=ceremony_key,
                    ceremony_ttl=ceremony_ttl,
                ),
                continuation=True,
                session_key=session_key,
            )
    except HTTPException as exc:
        if exc.status_code == 503:
            METRICS.incr(f"auth.outage.{reservation.purpose}")
        raise


async def auth_finish(
    redis: Any,
    reservation: AuthReservation,
    *,
    outcome: AuthOutcome,
) -> bool:
    """``complete`` clears the account's ledger, so it needs the whole proof. ``refunded`` takes
    back only the one attempt an OPAQUE start charged: its password was right, but the account's
    authenticator code was not asked for."""
    record(f"auth.{reservation.purpose}.finish")
    # Outside admission, completion gets its own budget; nested work shares it.
    try:
        async with auth_store_transaction():
            account, ceremony = reservation.account_key or "", reservation.ceremony_key or ""
            keys = [
                f"auth:v1:reservation:{reservation.id}",
                f"auth:v1:{'owner_pending' if reservation.protected else 'pending'}:{account}",
                f"auth:v1:fail:{account}",
                f"auth:v1:ceremony:{ceremony}",
                f"auth:v1:ceremony_pending:{ceremony}",
                f"auth:v1:pending:{account}",
                f"auth:v1:owner_pending:{account}",
            ]
            allowed, count = _auth_reply(
                await _auth_eval(
                    redis,
                    _AUTH_FINISH,
                    keys,
                    [
                        json.dumps(
                            {
                                "id": reservation.id,
                                "purpose": reservation.purpose,
                                "account": account,
                                "ceremony": ceremony,
                                "outcome": outcome,
                                "failures": AUTH_POLICIES[reservation.purpose].failures,
                            }
                        )
                    ],
                )
            )
            if allowed and count:
                METRICS.incr(f"auth.failure.{reservation.purpose}")
                METRICS.observe(f"auth.failure_window_count.{reservation.purpose}", count)
            return bool(allowed)
    except HTTPException:
        METRICS.incr(f"auth.outage.{reservation.purpose}")
        raise


async def auth_factor_alert(redis: Any, reservation: AuthReservation) -> bool:
    """Only the exact fifth-miss finisher may schedule the existing security notice."""
    async with auth_store_transaction():
        claimed, _ = _auth_reply(
            await _auth_eval(
                redis,
                _AUTH_FACTOR_ALERT,
                [f"auth:v1:ceremony:{reservation.ceremony_key}"],
                [reservation.id],
            )
        )
        return bool(claimed)


_AUTH_WORK_SLOTS = threading.BoundedSemaphore(2)


async def auth_recipient_admit(redis: Any, *, purpose: AuthPurpose, email: str) -> None:
    cap = AUTH_POLICIES[purpose].recipient
    if cap is None:
        return
    async with auth_store_transaction():
        allowed, retry = _auth_reply(
            await _auth_eval(
                redis,
                _AUTH_NETWORK,
                [f"auth:v1:recipient:{purpose}:{auth_account_key(email)}"],
                [cap[0], cap[1] * 1000],
            )
        )
        record(f"auth.{purpose}.recipient")
        if not allowed:
            require_auth_admission(AuthDecision(None, (retry + 999) // 1000, "retry"))


async def auth_mail_cooldown(redis: Any, *, email: str) -> None:
    async with auth_store_transaction():
        allowed, retry = _auth_reply(
            await _auth_eval(
                redis,
                _AUTH_NETWORK,
                [f"auth:v1:verification_cooldown:{auth_account_key(email)}"],
                [1, 60000],
            )
        )
        record("auth.verification.cooldown")
        if not allowed:
            seconds = (retry + 999) // 1000
            raise HTTPException(
                429,
                {
                    "code": "mail_rate_limited",
                    "message": "Please wait before requesting another email.",
                    "retry_after_seconds": seconds,
                },
                headers={"Retry-After": str(seconds)},
            )


async def auth_enrollment_start(redis: Any, *, account_key: str) -> None:
    async with auth_store_transaction():
        allowed, retry = _auth_reply(
            await _auth_eval(
                redis, _AUTH_NETWORK, [f"auth:v1:enrollment:{account_key}"], [5, 3600000]
            )
        )
        record("auth.enrollment.user")
        if not allowed:
            require_auth_admission(AuthDecision(None, (retry + 999) // 1000, "retry"))


@asynccontextmanager
async def auth_work_slot(
    purpose: AuthPurpose, *, family_id: UUID | None = None, family_engine: Any = None
) -> AsyncIterator[None]:
    """Two immediate process slots; transports also lease their known source family."""
    acquired = _AUTH_WORK_SLOTS.acquire(blocking=False)
    record("auth.work.process")
    if not acquired:
        raise HTTPException(
            503,
            {"code": "resource_busy", "message": "Try again in 1 second."},
            headers={"Retry-After": "1"},
        )
    try:
        if (family_id is None) != (family_engine is None):
            raise ValueError("family_id and family_engine must be supplied together")
        if family_engine is not None and (
            not isinstance(family_id, UUID) or family_engine.dialect.name != "postgresql"
        ):
            raise ValueError("Known-family admission requires a UUID and PostgreSQL engine")
        connection = None
        transaction = None
        try:
            if family_engine is not None:
                from sqlalchemy import text

                try:
                    async with asyncio.timeout(_REDIS_TIMEOUT_S):
                        connection = await family_engine.connect()
                        transaction = await connection.begin()
                        admitted = await connection.scalar(
                            text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))"),
                            {"key": f"dm_auth_work:{family_id}"},
                        )
                except Exception:
                    record("auth.work.family")
                    raise security_store_unavailable() from None
                record("auth.work.family")
                if not admitted:
                    raise HTTPException(
                        503,
                        {"code": "resource_busy", "message": "Try again in 1 second."},
                        headers={"Retry-After": "1"},
                    )
            yield
        finally:
            if connection is not None:
                from app.services.cost_admission import _release_lease

                await _release_lease(connection, transaction)
    finally:
        _AUTH_WORK_SLOTS.release()


KeySource = Literal[
    "global", "network", "user", "family", "capability", "ceremony", "process", "recipient"
]


async def _invitation_counter(redis: Any, key: str, limit: int, seconds: int) -> None:
    from app.services.cost_admission import (
        _ANONYMOUS_ADMIT,
        STORE_DEADLINE_SECONDS,
        _unavailable,
    )

    try:
        async with asyncio.timeout(STORE_DEADLINE_SECONDS):
            admitted = await redis.eval(_ANONYMOUS_ADMIT, 1, key, limit, seconds * 1000)
        if type(admitted) is not int or admitted not in (0, 1):
            raise ValueError("Invalid admission reply")
    except Exception:
        raise _unavailable() from None
    if not admitted:
        raise HTTPException(
            429,
            {
                "code": "invitation_limit",
                "message": ("Too many invitation attempts. Try again later."),
            },
            headers={"Retry-After": str(seconds)},
        )


async def invitation_attempt_limit(
    redis: Any, invite_id: UUID, *, stage: Literal["start", "verify"], email: str
) -> None:
    if stage not in ("start", "verify"):
        raise ValueError("unsupported invitation stage")
    try:
        await _invitation_counter(
            redis,
            f"rl:invitation:{stage}:{invite_id}",
            3 if stage == "start" else 10,
            3600 if stage == "start" else 1800,
        )
    finally:
        record("invitation." + stage)
    await invitation_email_limit(redis, email, stage=stage)


async def invitation_email_limit(
    redis: Any, email: str, *, stage: Literal["start", "verify"]
) -> None:
    # Opaque budget keys intentionally coalesce twins; mailbox identity must not.
    digest = hashlib.sha256(
        unicodedata.normalize("NFC", email.strip()).casefold().encode("utf-8")
    ).hexdigest()
    windows = (("hour", 3, 3600), ("day", 10, 86400)) if stage == "start" else (("hour", 10, 3600),)
    for window, limit, seconds in windows:
        budget = f"invitation.email.{stage}.{window}"
        try:
            await _invitation_counter(redis, f"rl:{budget}:{digest}", limit, seconds)
        finally:
            record(budget)


def browser_network_key(request: Request, realm: str) -> str | None:
    network = network_bucket(client_identity(request))
    return f"rl:browser:{realm}:network:{network}" if network is not None else None


async def browser_auth_admission(
    request: Request, redis: Any, *, realm: Literal["user", "admin"]
) -> None:
    """Finite, closed admission before every browser context/session lookup."""
    from app.security.browser_transport import session_error
    from app.services.cost_admission import _ANONYMOUS_ADMIT, _unavailable, admit_anonymous

    key = browser_network_key(request, realm)
    if key is not None:
        try:
            if redis is None:
                raise ConnectionError
            async with asyncio.timeout(1):
                admitted = await redis.eval(_ANONYMOUS_ADMIT, 1, key, 60, 60000)
                remaining = await redis.pttl(key) if admitted == 0 else 0
                if type(remaining) is not int:
                    raise ValueError
            if type(admitted) is not int or admitted not in (0, 1):
                raise ValueError
        except Exception:
            record(f"browser.{realm}.network")
            raise _unavailable() from None
        record(f"browser.{realm}.network")
        if admitted == 0:
            raise session_error(429, "browser_auth_limited", max(1, (remaining + 999) // 1000))
    await admit_anonymous(redis)


# Discovery uses the auth store deadline/HMAC infrastructure, never password progression.
ConnectionPurpose = Literal[
    "read", "mint", "revoke", "resolve", "notify", "links_read", "link_offer", "link_answer"
]
CONNECTION_POLICIES: Mapping[ConnectionPurpose, tuple[tuple[str, KeySource, int, int], ...]] = (
    MappingProxyType(
        {
            "read": (("connections.code.read.user", "user", 120, 60),),
            "mint": (
                ("connections.code.mint.user", "user", 5, 3600),
                ("connections.code.mint.family", "family", 5, 3600),
            ),
            "revoke": (("connections.code.revoke.user", "user", 120, 60),),
            "resolve": (
                ("connections.resolve.user", "user", 10, 60),
                ("connections.resolve.source", "family", 30, 3600),
            ),
            "notify": (("connections.notify.target", "family", 30, 3600),),
            "links_read": (("connections.links.read.user", "user", 120, 60),),
            # Each offer to a family that holds its own keys uses up one of the unread one-way
            # writes others may leave it, which forwarded mail and shared records need too.
            "link_offer": (("connections.links.offer.family", "family", 50, 86_400),),
            "link_answer": (("connections.links.answer.user", "user", 60, 60),),
        }
    )
)

_CONNECTION_ADMIT = """
local policies = cjson.decode(ARGV[1])
local wait = 0
for i, key in ipairs(KEYS) do
    local n = tonumber(redis.call('GET', key) or '0')
    if n >= policies[i][1] then
        wait = math.max(wait, math.max(1, redis.call('PTTL', key)))
    end
end
if wait > 0 then return {0, wait} end
for i, key in ipairs(KEYS) do
    local n = redis.call('INCR', key)
    if n == 1 then redis.call('PEXPIRE', key, policies[i][2]) end
end
return {1, 0}
"""


async def connection_admit(
    redis: Any,
    *,
    purpose: ConnectionPurpose,
    user_id: UUID | None = None,
    family_id: UUID | None = None,
) -> None:
    policies = CONNECTION_POLICIES[purpose]
    keys = []
    for id, source, _, _ in policies:
        value = user_id if source == "user" else family_id
        if value is None:
            raise ValueError(f"missing {source} dimension for connection admission")
        keys.append("auth:v1:connection:" + auth_key(id, str(value)))
    try:
        async with auth_store_transaction():
            result = cast(
                Sequence[int],
                await _auth_eval(
                    redis,
                    _CONNECTION_ADMIT,
                    keys,
                    [json.dumps([(cap, seconds * 1000) for _, _, cap, seconds in policies])],
                ),
            )
    except HTTPException as exc:
        for id, _, _, _ in policies:
            record(id)
        if exc.status_code != 503:
            raise
        raise HTTPException(
            503,
            {
                "code": "security_store_unavailable",
                "message": "Connection checks are temporarily unavailable. Try again in 5 seconds.",
            },
            headers={"Retry-After": "5"},
        ) from None
    for id, _, _, _ in policies:
        record(id)
    if not result[0]:
        wait = max(1, (int(result[1]) + 999) // 1000)
        raise HTTPException(
            429,
            {
                "code": "rate_limited",
                "message": "Wait before trying the connection again.",
                "retry_after_seconds": wait,
            },
            headers={"Retry-After": str(wait)},
        )


async def claim_mutation_limit(redis: Any, user_id: UUID) -> None:
    """Closed user admission before grant KDFs and family locks; no submitted-key buckets."""
    from app.services.cost_admission import _ANONYMOUS_ADMIT, _unavailable

    try:
        async with asyncio.timeout(_REDIS_TIMEOUT_S):
            admitted = await redis.eval(
                _ANONYMOUS_ADMIT, 1, f"rl:claim.mutation:{user_id}", 30, 60000
            )
        if type(admitted) is not int or admitted not in (0, 1):
            raise ValueError("Invalid admission reply")
    except Exception:
        raise _unavailable() from None
    finally:
        record("claim.mutation")
    if not admitted:
        raise HTTPException(
            429,
            {
                "code": "claim_limit",
                "message": "Too many claim permission attempts. Try again later.",
            },
            headers={"Retry-After": "60"},
        )
