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

from app.config import Settings, get_settings
from app.extensions import extension_capability_adapters, extension_limiters
from app.observability.metrics import METRICS
from app.schemas import NormalizedEmail
from app.services.admission_observer import record
from app.services.cost_admission import admit_anonymous
from app.services.proxy_peers import ProxyPeerSet, _canonical_ip


@dataclass(frozen=True)
class ClientIdentity:
    ip: str | None = field(repr=False)
    source: Literal["direct", "caddy", "app_platform", "tailnet", "unavailable"]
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
    if identity.source == "tailnet":
        return f"Tailnet IP {identity.ip}"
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
_RECORD_FAILURE = """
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
                await self.redis.eval(_RECORD_FAILURE, 1, self.bucket, self.window_seconds)
        except Exception as exc:  # noqa: BLE001 — only factor counters fail closed
            if self.fail_closed:
                raise self._unavailable() from exc
            return


async def rate_limit(redis, key: str, *, limit: int, window_seconds: int) -> str | None:
    """Allow at most ``limit`` calls per ``window_seconds`` for ``key``. Raises 429
    when exceeded. Return the charged bucket for callers that may refund it.
    No-op when ``redis`` is None, unreachable or stalled (fail-open). An acknowledged
    INCR stays refundable and still enforces the limit if EXPIRE fails. The first charge
    sets the TTL with a plain EXPIRE (any server version); later charges repair a missing
    TTL with ``EXPIRE NX`` (Redis/Valkey >= 7) without extending a healthy one, and a
    server without NX just keeps the first charge's TTL (refund callers also repair it)."""
    if redis is None:
        return None
    now = int(time.time())
    window = now // window_seconds
    bucket = f"rl:{key}:{window}"
    count: int | None = None
    try:
        async with asyncio.timeout(_REDIS_TIMEOUT_S):
            count = await redis.incr(bucket)
            if count == 1:
                await redis.expire(bucket, window_seconds)
            else:
                await redis.expire(bucket, window_seconds, nx=True)
    except Exception:  # noqa: BLE001 — never block auth on a Redis hiccup
        if count is None:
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
    if a.failures and ready > now then return {0, ready-now} end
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
    if a.failures and failures >= 5 then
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
) -> AuthDecision:
    record(f"auth.{purpose}.admit")
    try:
        async with auth_store_transaction():
            await network_guess_admit(redis, purpose=purpose, identity=identity)
            if AUTH_POLICIES[purpose].anonymous:
                await _admit_global(redis)
            return await _reserve_auth(
                redis,
                AuthReservation(uuid4().hex, account_key, purpose, ceremony_key, ceremony_ttl),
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
    outcome: Literal["failed", "passed", "complete", "cancelled"],
) -> bool:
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


# Internal review metadata, never consulted by request authorization.
@dataclass(frozen=True)
class EnforcementRef:
    callable: str
    arguments: tuple[tuple[str, str | int | bool | tuple[str, ...]], ...] = ()
    kind: Literal["dependency", "service-call", "middleware"] = "dependency"
    phase: Literal["pre-lookup", "post-proof", "handler", "middleware"] = "handler"
    call_chain: tuple[str, ...] = ()
    regression_node: str = ""


KeySource = Literal[
    "global", "network", "user", "family", "capability", "ceremony", "process", "recipient"
]
OutageMode = Literal["open", "closed"]


@dataclass(frozen=True)
class LimiterDefinition:
    id: str
    key_source: KeySource
    ceiling: int | None
    window_seconds: float | None
    maximum_concurrency: int | None
    wait_deadline_seconds: float
    outage_mode: OutageMode
    body_limit_bytes: int | None
    decoded_limit_bytes: int | None
    # Exact alternative bindings for this same budget on different operations.
    enforcement: tuple[EnforcementRef, ...]


def limiter_registry(settings: Settings) -> Mapping[str, LimiterDefinition]:
    """Distinct existing controls. A definition alone is not a route enforcement claim.

    Generic counters are open on outage. Factor controls are closed only when storage
    is configured; their development no-store behavior does not satisfy new admission.
    Admission binds exact call paths and regression evidence to reviewed operations.
    """
    definitions: dict[str, LimiterDefinition] = {}

    def counter(
        id: str,
        source: KeySource,
        ceiling: int,
        window: int,
        function: str = "rate_limit",
        outage: OutageMode = "open",
    ) -> None:
        definitions[id] = LimiterDefinition(
            id,
            source,
            ceiling,
            window,
            None,
            _REDIS_TIMEOUT_S,
            outage,
            None,
            None,
            (EnforcementRef(f"app.services.ratelimit.{function}", kind="service-call"),),
        )

    counter("ai.minute", "user", settings.ai_rate_per_minute, 60, "ai_rate_limit")
    counter("ai.day", "user", settings.ai_rate_per_day, 86400, "ai_rate_limit")
    for pat_id, pat_ceiling, pat_window in (
        ("pat.minute", settings.api_rate_per_minute, 60),
        ("pat.day", settings.api_rate_per_day, 86400),
    ):
        definitions[pat_id] = LimiterDefinition(
            pat_id,
            "capability",
            pat_ceiling,
            pat_window,
            None,
            float("inf"),
            "open",
            None,
            None,
            (
                EnforcementRef(
                    "app.services.api_key.enforce_rate_limit",
                    kind="service-call",
                    phase="post-proof",
                    call_chain=(
                        "app.deps.resolve_api_caller",
                        "app.services.api_key.enforce_rate_limit",
                    ),
                    regression_node="tests/test_api_v1.py::test_rate_limit_headers_and_breach",
                ),
            ),
        )
    controls: tuple[tuple[str, KeySource, int, int], ...] = (
        ("auth.login.network", "network", 20, 300),
        ("auth.login.account", "user", 10, 300),
        ("auth.register.network", "network", 10, 3600),
        ("auth.register.account", "user", 5, 3600),
        ("auth.demo.network", "network", 30, 300),
        ("auth.factor.network", "network", 15, 300),
        ("auth.factor_setup.user", "user", 10, 3600),
        ("auth.signin_method.user", "user", 5, 3600),
        ("auth.change_email.user", "user", 5, 3600),
        ("auth.reset.network", "network", 10, 3600),
        ("auth.reset.account", "user", 5, 3600),
        ("auth.reset_password.network", "network", 20, 3600),
        ("auth.recover.network", "network", 10, 3600),
        ("auth.recover.account", "user", 8, 3600),
        ("auth.verify.network", "network", 30, 3600),
        ("auth.verify.account", "user", 10, 3600),
        ("auth.resend.account", "user", 3, 3600),
        ("auth.email_resend.user", "user", 3, 3600),
        ("auth.email_confirm.user", "user", 10, 3600),
        ("auth.email_link.network", "network", 30, 3600),
        ("public.report_metadata", "capability", 60, 60),
        ("public.report_view", "capability", 60, 60),
        ("public.gift_metadata", "capability", 60, 60),
        ("public.intake_metadata", "capability", 60, 60),
        ("public.intake_open", "capability", 30, 60),
        ("public.intake_submit.capability", "capability", 10, 60),
        ("public.intake_submit.network", "network", 20, 60),
        ("public.document_metadata", "capability", 60, 60),
        ("public.document_view", "capability", 60, 60),
        ("public.shared_content.network", "network", 120, 60),
        ("public.document_content_gate", "capability", 60, 60),
        ("public.report_content_gate", "capability", 60, 60),
        ("hubs.data", "user", 120, 60),
        ("measurements.csv", "user", 6, 3600),
        ("recovery.reissue", "user", 5, 3600),
        ("recovery.verify", "user", 10, 300),
        ("developer.mint", "user", 5, 3600),
        ("family.erase", "user", 5, 3600),
        ("auth.country_availability.network", "network", 120, 3600),
        ("breakglass.reissue", "user", 10, 3600),
        ("treatment.write", "user", 60, 3600),
        ("inbound.confirm.network", "network", 20, 3600),
        ("inbound.confirm.user", "user", 5, 86400),
        ("inbound.address", "capability", 50, 86400),
        ("data.export.user", "user", 6, 3600),
        ("data.export.demo_network", "network", 3, 600),
        ("data.export.demo_global", "global", 30, 3600),
    )
    for id, source, ceiling, window in controls:
        counter(id, source, ceiling, window)
    counter("auth.reauth_failure", "user", 5, 3600, "FailureLimit.check")
    counter("public.share_password", "capability", 12, 60, "FailureLimit.check", "closed")
    counter("auth.factor_failure", "user", 10, 900, "FailureLimit.check", "closed")
    counter("auth.factor_checks", "user", 5, 300, "twofa_rate_limit", "closed")
    counter("auth.factor_challenge", "ceremony", 5, 300, "check_twofa_challenge", "closed")
    # Exact reviewed alternatives. Open counters describe current enforcement;
    # none supplies closed admission, including conditional export/AI branches.
    bindings: dict[str, list[EnforcementRef]] = {}

    def bind(
        ids: tuple[str, ...],
        chain: tuple[str, ...],
        node: str,
        phase: Literal["pre-lookup", "post-proof", "handler", "middleware"] = "handler",
    ) -> None:
        ref = EnforcementRef(
            chain[-1], kind="service-call", phase=phase, call_chain=chain, regression_node=node
        )
        for id in ids:
            bindings.setdefault(id, []).append(ref)

    bind(
        ("ai.minute", "ai.day"),
        ("app.api.assistant.chat", "app.services.ratelimit.ai_rate_limit"),
        "tests/test_route_policy.py::test_bound_counter_refuses_before_handler_work",
        "handler",
    )
    bind(
        ("ai.minute", "ai.day"),
        ("app.api.assistant.chat_stream", "app.services.ratelimit.ai_rate_limit"),
        "tests/test_route_policy.py::test_bound_counter_refuses_before_handler_work",
        "handler",
    )
    bind(
        ("ai.minute", "ai.day"),
        ("app.api.voice.transcribe", "app.services.ratelimit.ai_rate_limit"),
        "tests/test_route_policy.py::test_bound_counter_refuses_before_handler_work",
        "handler",
    )
    bind(
        ("ai.minute", "ai.day"),
        ("app.api.voice.parse_voice_intent", "app.services.ratelimit.ai_rate_limit"),
        "tests/test_route_policy.py::test_bound_counter_refuses_before_handler_work",
        "handler",
    )
    bind(
        ("ai.minute", "ai.day"),
        ("app.api.nutrition_estimate.estimate_food", "app.services.ratelimit.ai_rate_limit"),
        "tests/test_route_policy.py::test_bound_counter_refuses_before_handler_work",
        "handler",
    )
    bind(
        ("ai.minute", "ai.day"),
        ("app.api.nutrition_estimate.upload_meal_photo", "app.services.ratelimit.ai_rate_limit"),
        "tests/test_route_policy.py::test_bound_counter_refuses_before_handler_work",
        "handler",
    )
    bind(
        ("ai.minute", "ai.day"),
        (
            "app.api.record_explanations.create",
            "app.services.record_explanations.lifecycle.request_explanation",
            "app.services.ratelimit.ai_rate_limit",
        ),
        "tests/test_record_explanations_api.py::test_modes_refresh_dedupe_and_family_cap",
        "handler",
    )
    bind(
        ("measurements.csv",),
        ("app.api.measurement.export_measurements_csv", "app.services.ratelimit.rate_limit"),
        "tests/test_route_policy.py::test_bound_counter_refuses_before_handler_work",
        "handler",
    )
    bind(
        ("treatment.write",),
        (
            "app.api.treatment.create_cycle",
            "app.api.treatment._throttle",
            "app.services.ratelimit.rate_limit",
        ),
        "tests/test_route_policy.py::test_bound_counter_refuses_before_handler_work",
        "handler",
    )
    bind(
        ("treatment.write",),
        (
            "app.api.treatment.update_cycle",
            "app.api.treatment._throttle",
            "app.services.ratelimit.rate_limit",
        ),
        "tests/test_route_policy.py::test_bound_counter_refuses_before_handler_work",
        "handler",
    )
    bind(
        ("breakglass.reissue",),
        ("app.api.breakglass.reissue_break_glass_link", "app.services.ratelimit.rate_limit"),
        "tests/test_breakglass_release.py::test_reissue_is_rate_limited",
        "handler",
    )
    bind(
        ("hubs.data",),
        ("app.api.hubs.resolve_hub_data", "app.services.ratelimit.rate_limit"),
        "tests/test_hubs_api.py::test_create_replay_answers_at_the_hub_limit",
        "handler",
    )
    bind(
        ("recovery.reissue",),
        ("app.api.units.reissue_unit_recovery_phrase", "app.services.ratelimit.rate_limit"),
        "tests/test_scaling_infra.py::test_recovery_reissue_requires_the_current_password",
        "handler",
    )
    bind(
        ("recovery.verify",),
        ("app.api.units.verify_unit_recovery_phrase", "app.services.ratelimit.rate_limit"),
        "tests/test_scaling_infra.py::test_recovery_phrase_verify",
        "handler",
    )
    bind(
        ("data.export.user", "data.export.demo_network", "data.export.demo_global"),
        (
            "app.api.data.export_data",
            "app.api.data._export_budget",
            "app.api.data._throttle_export",
            "app.services.ratelimit.rate_limit",
        ),
        "tests/test_export_budget.py::test_the_cap_still_stops_the_seventh_build_before_it_runs",
        "handler",
    )
    bind(
        ("data.export.user", "data.export.demo_network", "data.export.demo_global"),
        (
            "app.api.data.download_backup",
            "app.api.data._export_budget",
            "app.api.data._throttle_export",
            "app.services.ratelimit.rate_limit",
        ),
        "tests/test_export_budget.py::test_the_cap_still_stops_the_seventh_build_before_it_runs",
        "handler",
    )
    bind(
        ("data.export.user", "data.export.demo_network", "data.export.demo_global"),
        (
            "app.api.data.download_archive",
            "app.api.data._export_budget",
            "app.api.data._throttle_export",
            "app.services.ratelimit.rate_limit",
        ),
        "tests/test_export_budget.py::test_the_cap_still_stops_the_seventh_build_before_it_runs",
        "handler",
    )
    bind(
        ("data.export.user", "data.export.demo_network", "data.export.demo_global"),
        (
            "app.api.data.import_archive",
            "app.api.data._throttle_export",
            "app.services.ratelimit.rate_limit",
        ),
        "tests/test_export_budget.py::test_the_cap_still_stops_the_seventh_build_before_it_runs",
        "handler",
    )
    bind(
        ("data.export.user", "data.export.demo_network", "data.export.demo_global"),
        (
            "app.api.data.request_export",
            "app.api.data._throttle_export",
            "app.services.ratelimit.rate_limit",
        ),
        "tests/test_export_budget.py::test_the_cap_still_stops_the_seventh_build_before_it_runs",
        "handler",
    )
    bind(
        ("data.export.user", "data.export.demo_network", "data.export.demo_global"),
        (
            "app.api.data.request_import",
            "app.api.data._throttle_export",
            "app.services.ratelimit.rate_limit",
        ),
        "tests/test_export_budget.py::test_the_cap_still_stops_the_seventh_build_before_it_runs",
        "handler",
    )
    bind(
        ("data.export.user", "data.export.demo_network", "data.export.demo_global"),
        (
            "app.api.data.import_data",
            "app.api.data._throttle_export",
            "app.services.ratelimit.rate_limit",
        ),
        "tests/test_export_budget.py::test_the_cap_still_stops_the_seventh_build_before_it_runs",
        "handler",
    )
    bind(
        ("auth.signin_method.user",),
        ("app.api.passkeys.delete_passkey", "app.services.ratelimit.rate_limit"),
        "tests/test_auth_step_up.py::test_passkey_begin_requires_password_and_enabled_factor",
        "handler",
    )
    bind(
        ("auth.country_availability.network",),
        (
            "app.api.auth.country_availability_check",
            "app.services.ratelimit.network_rate_limit",
            "app.services.ratelimit.rate_limit",
        ),
        "tests/test_country_availability.py::test_public_check_reports_an_available_country",
        "handler",
    )
    bind(
        ("public.report_content_gate",),
        ("app.api.capabilities.report_content", "app.services.ratelimit.rate_limit"),
        "tests/test_capability_actions.py::test_content_gate_refuses_before_any_lookup",
        "pre-lookup",
    )
    bind(
        ("public.document_content_gate",),
        ("app.api.capabilities.document_content", "app.services.ratelimit.rate_limit"),
        "tests/test_capability_actions.py::test_content_gate_refuses_before_any_lookup",
        "pre-lookup",
    )
    # ADR-0061: the sealed views spend the same per-capability gate before any lookup.
    bind(
        ("public.report_content_gate",),
        ("app.api.capabilities.report_sealed", "app.services.ratelimit.rate_limit"),
        "tests/test_outward_links.py::test_sealed_views_spend_the_content_gate_before_any_lookup",
        "pre-lookup",
    )
    bind(
        ("public.document_content_gate",),
        ("app.api.capabilities.document_sealed", "app.services.ratelimit.rate_limit"),
        "tests/test_outward_links.py::test_sealed_views_spend_the_content_gate_before_any_lookup",
        "pre-lookup",
    )
    bind(
        ("auth.signin_method.user",),
        ("app.api.auth.twofa_enable", "app.services.ratelimit.rate_limit"),
        "tests/test_auth_step_up.py::test_enrollment_password_guesses_are_rate_limited",
        "handler",
    )
    bind(
        ("auth.factor_setup.user",),
        ("app.api.auth.twofa_setup", "app.services.ratelimit.rate_limit"),
        "tests/test_auth_step_up.py::test_setup_has_a_per_account_call_limit",
        "handler",
    )
    bind(
        ("auth.factor.network",),
        (
            "app.api.auth.twofa_verify",
            "app.services.ratelimit.network_rate_limit",
            "app.services.ratelimit.rate_limit",
        ),
        "tests/test_auth_step_up.py::test_existing_twofa_ip_limit_stays_in_place",
        "handler",
    )
    bind(
        ("auth.change_email.user",),
        ("app.api.auth.change_email", "app.services.ratelimit.rate_limit"),
        "tests/test_email_verification.py::test_change_rate_limit_precedes_password_check_in_both_modes",
        "handler",
    )
    bind(
        ("family.erase",),
        ("app.api.auth.close_account", "app.services.ratelimit.rate_limit"),
        "tests/test_family_erase.py::test_close_account_rate_limits_password_reverify",
        "handler",
    )
    bind(
        ("auth.demo.network",),
        (
            "app.api.auth.demo_session",
            "app.services.ratelimit.network_rate_limit",
            "app.services.ratelimit.rate_limit",
        ),
        "tests/test_auth_admission_routes.py::test_demo_session_network_budget_refuses_the_31st_request",
        "handler",
    )
    bind(
        ("auth.email_confirm.user",),
        ("app.api.auth_email.confirm_email", "app.services.ratelimit.rate_limit"),
        "tests/test_email_verification.py::test_verify_creates_a_verified_account_with_a_recovery_phrase",
        "handler",
    )
    bind(
        ("auth.email_resend.user",),
        ("app.api.auth_email.resend_email_code", "app.services.ratelimit.rate_limit"),
        "tests/test_email_verification.py::test_verify_creates_a_verified_account_with_a_recovery_phrase",
        "handler",
    )
    bind(
        ("auth.email_resend.user",),
        ("app.api.auth_email.start_email_verify", "app.services.ratelimit.rate_limit"),
        "tests/test_email_verification.py::test_verify_creates_a_verified_account_with_a_recovery_phrase",
        "handler",
    )
    bind(
        ("auth.login.network",),
        (
            "app.api.auth.login",
            "app.services.ratelimit.network_rate_limit",
            "app.services.ratelimit.rate_limit",
        ),
        "tests/test_devices.py::test_known_device_is_silent_new_device_alerts",
        "handler",
    )
    bind(
        ("auth.login.account",),
        ("app.api.auth.login", "app.services.ratelimit.rate_limit"),
        "tests/test_devices.py::test_known_device_is_silent_new_device_alerts",
        "handler",
    )
    bind(
        ("auth.signin_method.user",),
        ("app.api.passkeys.register_begin", "app.services.ratelimit.rate_limit"),
        "tests/test_auth_step_up.py::test_passkey_begin_requires_password_and_enabled_factor",
        "handler",
    )
    bind(
        ("auth.recover.network",),
        (
            "app.api.auth.recover_account",
            "app.services.ratelimit.network_rate_limit",
            "app.services.ratelimit.rate_limit",
        ),
        "tests/test_auth_session_end.py::test_recover_account_does_not_wait_on_smtp",
        "handler",
    )
    bind(
        ("auth.recover.account",),
        ("app.api.auth.recover_account", "app.services.ratelimit.rate_limit"),
        "tests/test_auth_session_end.py::test_recover_account_does_not_wait_on_smtp",
        "handler",
    )
    bind(
        ("auth.register.network",),
        (
            "app.api.auth.register",
            "app.services.ratelimit.network_rate_limit",
            "app.services.ratelimit.rate_limit",
        ),
        "tests/test_auth_flow.py::test_register_creates_personal_unit_with_recovery_code",
        "handler",
    )
    bind(
        ("auth.register.account",),
        ("app.api.auth.register", "app.services.ratelimit.rate_limit"),
        "tests/test_auth_flow.py::test_register_creates_personal_unit_with_recovery_code",
        "handler",
    )
    bind(
        ("auth.resend.account",),
        ("app.api.auth_email.resend_signup", "app.services.ratelimit.rate_limit"),
        "tests/test_email_verification.py::test_verify_creates_a_verified_account_with_a_recovery_phrase",
        "handler",
    )
    bind(
        ("auth.verify.network",),
        (
            "app.api.auth_email.verify_signup",
            "app.services.ratelimit.network_rate_limit",
            "app.services.ratelimit.rate_limit",
        ),
        "tests/test_email_verification.py::test_verify_creates_a_verified_account_with_a_recovery_phrase",
        "handler",
    )
    bind(
        ("auth.verify.account",),
        ("app.api.auth_email.verify_signup", "app.services.ratelimit.rate_limit"),
        "tests/test_email_verification.py::test_verify_creates_a_verified_account_with_a_recovery_phrase",
        "handler",
    )
    bind(
        ("auth.reset.network",),
        (
            "app.api.auth.request_password_reset",
            "app.services.ratelimit.network_rate_limit",
            "app.services.ratelimit.rate_limit",
        ),
        "tests/test_auth_flow.py::test_register_creates_personal_unit_with_recovery_code",
        "handler",
    )
    bind(
        ("auth.reset.account",),
        ("app.api.auth.request_password_reset", "app.services.ratelimit.rate_limit"),
        "tests/test_auth_flow.py::test_register_creates_personal_unit_with_recovery_code",
        "handler",
    )
    bind(
        ("auth.reset_password.network",),
        (
            "app.api.auth.reset_password",
            "app.services.ratelimit.network_rate_limit",
            "app.services.ratelimit.rate_limit",
        ),
        "tests/test_email_verification.py::test_reset_marks_the_address_verified",
        "handler",
    )
    bind(
        ("family.erase",),
        ("app.api.family_erase.erase", "app.services.ratelimit.rate_limit"),
        "tests/test_family_erase.py::test_erase_deletes_family_leaves_other_families_intact",
        "handler",
    )
    bind(
        ("family.erase",),
        ("app.api.erasure.leave_family", "app.services.ratelimit.rate_limit"),
        "tests/test_family_erase.py::test_close_account_erases_solely_owned_family",
        "handler",
    )
    bind(
        ("developer.mint",),
        ("app.api.developer.create_api_token", "app.services.ratelimit.rate_limit"),
        "tests/test_auth_step_up.py::test_api_token_requires_current_password",
        "handler",
    )
    bind(
        ("inbound.confirm.user",),
        (
            "app.api.inbound_address.set_inbound_address",
            "app.services.inbound_mail.senders.seed_login_email",
            "app.services.inbound_mail.senders.add_own_sender",
            "app.services.ratelimit.rate_limit",
        ),
        "tests/test_inbound_addresses.py::test_enable_get_rotate_disable",
        "handler",
    )
    bind(
        ("inbound.confirm.user",),
        (
            "app.api.inbound_senders.add_trusted_sender",
            "app.services.inbound_mail.senders.add_own_sender",
            "app.services.ratelimit.rate_limit",
        ),
        "tests/test_inbound_senders.py::test_confirmation_emails_are_rate_limited",
        "handler",
    )
    bind(
        ("inbound.address",),
        (
            "app.api.inbound_webhook.postmark_inbound",
            "app.services.inbound_mail.receive.receive_message",
            "app.services.ratelimit.rate_limit",
        ),
        "tests/test_inbound_webhook.py::test_a_forward_is_stored_for_its_address",
        "post-proof",
    )
    for id, refs in bindings.items():
        definitions[id] = replace(definitions[id], enforcement=tuple(refs))

    new_controls: tuple[tuple[str, KeySource, int | None, int | None, int | None, str], ...] = (
        ("anonymous.global", "global", 120, 1, None, "admit_anonymous"),
        ("kdf.process", "process", None, None, 2, "run_kdf"),
        ("kdf.family", "family", None, None, 1, "run_kdf"),
    )
    for new_id, new_source, new_ceiling, new_window, concurrency, function in new_controls:
        definitions[new_id] = LimiterDefinition(
            new_id,
            new_source,
            new_ceiling,
            new_window,
            concurrency,
            1,
            "closed",
            None,
            None,
            (
                EnforcementRef(
                    f"app.services.cost_admission.{function}",
                    kind="service-call",
                    phase="pre-lookup",
                ),
            ),
        )
    # ZIP build admission — the family lease first, then a process slot.
    for zip_id, zip_source, zip_concurrency in (
        ("zip.family", "family", 1),
        ("zip.process", "process", 2),
    ):
        definitions[zip_id] = LimiterDefinition(
            zip_id,
            cast(KeySource, zip_source),
            None,
            None,
            zip_concurrency,
            1,
            "closed",
            None,
            None,
            (
                EnforcementRef(
                    "app.services.zip_build.zip_build_slot",
                    kind="service-call",
                    phase="post-proof",
                ),
            ),
        )
    definitions["parser.admission"] = LimiterDefinition(
        "parser.admission",
        "family",
        None,
        None,
        1,
        120.0,
        "closed",
        None,
        None,
        (
            EnforcementRef(
                "app.services.parser_client.ParserClient.reserve",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.measurement.preview_measurement_import",
                    "app.api.measurement._read_health_import",
                    "app.services.parser_algorithms.health_reservation",
                    "app.services.parser_client.ParserClient.reserve",
                ),
                regression_node="tests/test_parser_callsites.py::test_api_health_algorithm_admission_evidence[success-preview]",
            ),
            EnforcementRef(
                "app.services.parser_client.ParserClient.reserve",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.measurement.import_measurements",
                    "app.api.measurement._read_health_import",
                    "app.services.parser_algorithms.health_reservation",
                    "app.services.parser_client.ParserClient.reserve",
                ),
                regression_node="tests/test_parser_callsites.py::test_api_health_algorithm_admission_evidence[success-legacy]",
            ),
            EnforcementRef(
                "app.services.parser_client.ParserClient.reserve",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.exercise.import_workout_route",
                    "app.services.parser_algorithms.route_reservation",
                    "app.services.parser_client.ParserClient.reserve",
                ),
                regression_node="tests/test_parser_callsites.py::test_api_route_algorithm_admission_evidence[success]",
            ),
            EnforcementRef(
                "app.services.parser_client.ParserClient.reserve",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.v1.documents.upload_document",
                    "app.api.documents.upload_document",
                    "app.services.parser_client.preparation_reservation",
                    "app.services.parser_client.ParserClient.reserve",
                ),
                regression_node="tests/test_parser_callsites.py::test_api_extraction_admission_evidence[PAT]",
            ),
            EnforcementRef(
                "app.services.parser_client.ParserClient.reserve",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.documents.upload_collection",
                    "app.services.parser_client.preparation_reservation",
                    "app.services.parser_client.ParserClient.reserve",
                ),
                regression_node="tests/test_parser_callsites.py::test_api_extraction_admission_evidence[collection]",
            ),
            EnforcementRef(
                "app.services.parser_client.ParserClient.reserve",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.documents.upload_document",
                    "app.services.parser_client.preparation_reservation",
                    "app.services.parser_client.ParserClient.reserve",
                ),
                regression_node="tests/test_parser_callsites.py::test_api_extraction_admission_evidence[upload]",
            ),
            EnforcementRef(
                "app.services.parser_client.ParserClient.reserve",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.inbox_filing.file_inbox_item",
                    "app.services.inbound_mail.filing.file_item",
                    "app.services.inbound_mail.filing._prepare",
                    "app.services.documents.prepare_upload_isolated",
                    "app.services.parser_client.preparation_reservation",
                    "app.services.parser_client.ParserClient.reserve",
                ),
                regression_node="tests/test_parser_callsites.py::test_api_extraction_admission_evidence[inbox]",
            ),
        ),
    )

    definitions["parser.admission"] = replace(
        definitions["parser.admission"],
        enforcement=tuple(
            ref
            for ref in definitions["parser.admission"].enforcement
            if not ref.call_chain
            or ref.call_chain[0]
            not in ("app.api.documents.extract_document", "app.api.documents.lab_extract_document")
        )
        + (
            EnforcementRef(
                "app.services.parser_client.ParserClient.reserve",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.voice.parse_voice_intent",
                    "app.services.parser_algorithms.resolve_voice_member_isolated",
                    "app.services.parser_algorithms._voice",
                    "app.services.parser_client.ParserClient.reserve",
                ),
                regression_node="tests/test_parser_callsites.py::test_candidate_voice_api_admission_evidence[voice]",
            ),
            EnforcementRef(
                "app.services.parser_client.ParserClient.reserve",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.voice.parse_voice_intent",
                    "app.services.parser_algorithms.parse_voice_isolated",
                    "app.services.parser_algorithms._voice",
                    "app.services.parser_client.ParserClient.reserve",
                ),
                regression_node="tests/test_parser_callsites.py::test_candidate_voice_api_admission_evidence[voice]",
            ),
            EnforcementRef(
                "app.services.parser_client.ParserClient.reserve",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.documents.extract_document",
                    "app.services.parser_algorithms.review_candidates_isolated",
                    "app.services.parser_algorithms._candidates",
                    "app.services.parser_client.ParserClient.reserve",
                ),
                regression_node="tests/test_parser_callsites.py::test_candidate_voice_api_admission_evidence[extract]",
            ),
            EnforcementRef(
                "app.services.parser_client.ParserClient.reserve",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.documents.lab_extract_document",
                    "app.services.parser_algorithms.review_candidates_isolated",
                    "app.services.parser_algorithms._candidates",
                    "app.services.parser_client.ParserClient.reserve",
                ),
                regression_node="tests/test_parser_callsites.py::test_candidate_voice_api_admission_evidence[lab-extract]",
            ),
        ),
    )
    definitions["parser.candidates"] = LimiterDefinition(
        "parser.candidates",
        "family",
        None,
        None,
        1,
        120.0,
        "closed",
        16 * 1024**2,
        16 * 1024**2,
        (
            EnforcementRef(
                "app.services.parser_client.ClientReservation.execute",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.documents.extract_document",
                    "app.services.parser_algorithms.review_candidates_isolated",
                    "app.services.parser_algorithms._candidates",
                    "app.services.parser_client.ClientReservation.execute",
                ),
                regression_node="tests/test_parser_callsites.py::test_candidate_voice_api_admission_evidence[extract]",
            ),
            EnforcementRef(
                "app.services.parser_client.ClientReservation.execute",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.documents.lab_extract_document",
                    "app.services.parser_algorithms.review_candidates_isolated",
                    "app.services.parser_algorithms._candidates",
                    "app.services.parser_client.ClientReservation.execute",
                ),
                regression_node="tests/test_parser_callsites.py::test_candidate_voice_api_admission_evidence[lab-extract]",
            ),
        ),
    )

    definitions["parser.voice_member"] = LimiterDefinition(
        "parser.voice_member",
        "family",
        None,
        None,
        1,
        120.0,
        "closed",
        16 * 1024**2,
        16 * 1024**2,
        (
            EnforcementRef(
                "app.services.parser_client.ClientReservation.execute",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.voice.parse_voice_intent",
                    "app.services.parser_algorithms.resolve_voice_member_isolated",
                    "app.services.parser_algorithms._voice",
                    "app.services.parser_client.ClientReservation.execute",
                ),
                regression_node="tests/test_parser_callsites.py::test_candidate_voice_api_admission_evidence[voice]",
            ),
        ),
    )

    definitions["parser.voice"] = LimiterDefinition(
        "parser.voice",
        "family",
        None,
        None,
        1,
        120.0,
        "closed",
        16 * 1024**2,
        16 * 1024**2,
        (
            EnforcementRef(
                "app.services.parser_client.ClientReservation.execute",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.voice.parse_voice_intent",
                    "app.services.parser_algorithms.parse_voice_isolated",
                    "app.services.parser_algorithms._voice",
                    "app.services.parser_client.ClientReservation.execute",
                ),
                regression_node="tests/test_parser_callsites.py::test_candidate_voice_api_admission_evidence[voice]",
            ),
        ),
    )

    definitions["parser.health"] = LimiterDefinition(
        "parser.health",
        "family",
        None,
        None,
        1,
        120.0,
        "closed",
        25 * 1024**2,
        16 * 1024**2,
        (
            EnforcementRef(
                "app.services.parser_client.ClientReservation.execute",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.measurement.import_measurements",
                    "app.api.measurement._read_health_import",
                    "app.services.parser_algorithms.parse_health_isolated",
                    "app.services.parser_client.ClientReservation.execute",
                ),
                regression_node="tests/test_parser_callsites.py::test_api_health_algorithm_admission_evidence[success-legacy]",
            ),
            EnforcementRef(
                "app.services.parser_client.ClientReservation.execute",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.measurement.preview_measurement_import",
                    "app.api.measurement._read_health_import",
                    "app.services.parser_algorithms.parse_health_isolated",
                    "app.services.parser_client.ClientReservation.execute",
                ),
                regression_node="tests/test_parser_callsites.py::test_api_health_algorithm_admission_evidence[success-preview]",
            ),
        ),
    )

    definitions["parser.route"] = LimiterDefinition(
        "parser.route",
        "family",
        None,
        None,
        1,
        120.0,
        "closed",
        25 * 1024**2,
        16 * 1024**2,
        (
            EnforcementRef(
                "app.services.parser_client.ClientReservation.execute",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.exercise.import_workout_route",
                    "app.services.parser_algorithms.parse_route_isolated",
                    "app.services.parser_client.ClientReservation.execute",
                ),
                regression_node="tests/test_parser_callsites.py::test_api_route_algorithm_admission_evidence[success]",
            ),
        ),
    )

    definitions["parser.preparation"] = LimiterDefinition(
        "parser.preparation",
        "family",
        None,
        None,
        1,
        120.0,
        "closed",
        100 * 1024**2,
        100 * 1024**2,
        (
            EnforcementRef(
                "app.services.parser_client.ClientReservation.execute",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.v1.documents.upload_document",
                    "app.api.documents.upload_document",
                    "app.services.documents.prepare_upload_isolated",
                    "app.services.parser_client.ClientReservation.execute",
                ),
                regression_node="tests/test_parser_callsites.py::test_api_extraction_admission_evidence[PAT]",
            ),
            EnforcementRef(
                "app.services.parser_client.ClientReservation.execute",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.documents.upload_collection",
                    "app.services.documents.prepare_upload_isolated",
                    "app.services.parser_client.ClientReservation.execute",
                ),
                regression_node="tests/test_parser_callsites.py::test_api_extraction_admission_evidence[collection]",
            ),
            EnforcementRef(
                "app.services.parser_client.ClientReservation.execute",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.documents.upload_document",
                    "app.services.documents.prepare_upload_isolated",
                    "app.services.parser_client.ClientReservation.execute",
                ),
                regression_node="tests/test_parser_callsites.py::test_api_extraction_admission_evidence[upload]",
            ),
            EnforcementRef(
                "app.services.parser_client.ClientReservation.execute",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.inbox_filing.file_inbox_item",
                    "app.services.inbound_mail.filing.file_item",
                    "app.services.inbound_mail.filing._prepare",
                    "app.services.documents.prepare_upload_isolated",
                    "app.services.parser_client.ClientReservation.execute",
                ),
                regression_node="tests/test_parser_callsites.py::test_api_extraction_admission_evidence[inbox]",
            ),
        ),
    )

    # The remaining image decoders share the parser's family admission and framing.
    for control, chain, node, source_bytes, wall in (
        (
            "parser.image",
            (
                "app.api.nutrition_estimate.upload_meal_photo",
                "app.services.meal_photo.prepare_meal_photo",
                "app.services.image_sanitize.sanitize_image_sandboxed_async",
            ),
            "tests/test_parser_callsites.py::test_api_image_admission_evidence",
            5 * 1024**2,
            30,
        ),
        (
            "parser.dicom",
            (
                "app.api.data.download_archive",
                "app.export.portable.build_portable_archive",
                "app.export.portable._PreparedArchiveFiles.emit",
                "app.export.portable._emit_previews",
                "app.export.dicom_preview.rasterize_dicom_batch_sandboxed",
                "app.export.dicom_preview._render_batch",
            ),
            "tests/test_parser_callsites.py::test_api_dicom_admission_evidence",
            64 * 1024**2,
            120,
        ),
    ):
        reserve = "app.services.parser_client.ParserClient.reserve"
        execute = "app.services.parser_client.ClientReservation.execute"
        definition = definitions["parser.admission"]
        definitions["parser.admission"] = replace(
            definition,
            enforcement=(
                *definition.enforcement,
                EnforcementRef(
                    reserve,
                    kind="service-call",
                    phase="post-proof",
                    call_chain=(*chain, reserve),
                    regression_node=node,
                ),
            ),
        )
        definitions[control] = LimiterDefinition(
            control,
            "family",
            None,
            None,
            1,
            wall,
            "closed",
            source_bytes,
            16 * 1024**2,
            (
                EnforcementRef(
                    execute,
                    kind="service-call",
                    phase="post-proof",
                    call_chain=(*chain, execute),
                    regression_node=node,
                ),
            ),
        )

    # Images leaving to a third party are stripped of metadata in the same
    # family-bound broker, after the reading transaction commits (one image per job).
    strip_target = "app.services.image_sanitize.clean_image_for_egress"
    share_action = (
        "app.api.capabilities.document_content",
        "app.api.public.document_content_action",
    )
    strip_bindings = (
        (*share_action, strip_target),
        (*share_action, "app.services.share_link.clean_collection_images", strip_target),
        ("app.api.v1.documents.download_document", strip_target),
    )
    strip_nodes = (
        "tests/test_share_exif.py::test_share_link_photo_is_served_without_gps_exif",
        "tests/test_share_exif.py::test_share_link_collection_zip_photos_have_no_gps_exif",
        "tests/test_share_exif.py::test_api_v1_photo_download_has_no_gps_exif",
    )
    reserve = "app.services.parser_client.ParserClient.reserve"
    execute = "app.services.parser_client.ClientReservation.execute"
    definition = definitions["parser.admission"]
    definitions["parser.admission"] = replace(
        definition,
        enforcement=(
            *definition.enforcement,
            *(
                EnforcementRef(
                    reserve,
                    kind="service-call",
                    phase="post-proof",
                    call_chain=(*chain, reserve),
                    regression_node=node,
                )
                for chain, node in zip(strip_bindings, strip_nodes, strict=True)
            ),
        ),
    )
    definitions["parser.image_strip"] = LimiterDefinition(
        "parser.image_strip",
        "family",
        None,
        None,
        1,
        60,
        "closed",
        20 * 1024**2,
        15 * 1024**2,
        tuple(
            EnforcementRef(
                execute,
                kind="service-call",
                phase="post-proof",
                call_chain=(*chain, execute),
                regression_node=node,
            )
            for chain, node in zip(strip_bindings, strip_nodes, strict=True)
        ),
    )

    # The shared committed drain can execute parsing from these producers too.
    # Keep its admission separate from their unchanged sealed historical debt.
    for handler, helper, case in (
        ("app.api.members.create_member", None, "member-create"),
        ("app.api.members.update_member", None, "member-update"),
        ("app.api.members.create_member_report_link", None, "report-link"),
        (
            "app.api.members.upload_member_photo",
            "app.services.file_scan.commit_and_purge",
            "photo-put",
        ),
        ("app.api.members.get_member_photo", None, "photo-get"),
        (
            "app.api.members.delete_member_photo",
            "app.services.file_scan.commit_and_purge",
            "photo-delete",
        ),
        ("app.api.documents.download_document", None, "document-get"),
        ("app.api.records.create_record", None, "record-create"),
        ("app.api.records.update_record", None, "record-update"),
        ("app.api.documents.download_collection", None, "collection"),
        ("app.api.data.download_archive", None, "archive"),
        ("app.api.data.request_export", None, "export"),
    ):
        definition = definitions["parser.admission"]
        definitions["parser.admission"] = replace(
            definition,
            enforcement=(
                *definition.enforcement,
                EnforcementRef(
                    "app.services.parser_client.ParserClient.reserve",
                    kind="service-call",
                    phase="post-proof",
                    call_chain=(
                        handler,
                        *((helper,) if helper else ()),
                        "app.tasks.commit_and_run_followups",
                        "app.tasks.run_committed_followups",
                        "app.services.ai_queue.process_next_ai_job",
                        "app.services.ai_queue.run_ai_job",
                        "app.services.documents.parse_document",
                        "app.services.parser_client.extraction_reservation",
                        "app.services.parser_client.ParserClient.reserve",
                    ),
                    regression_node=(
                        f"tests/test_parser_callsites.py::test_postcommit_parser_admission[{case}]"
                    ),
                ),
            ),
        )

    invitation_nodes = {
        "register_and_accept": (
            "tests/test_invitation_proof.py::test_pg_invitation_admission[join]"
        ),
        "register_and_graduate": (
            "tests/test_invitation_proof.py::test_pg_invitation_admission[graduation]"
        ),
        "verify_invitation": (
            "tests/test_invitation_proof.py::test_pg_invitation_admission[graduation]"
        ),
        "start_accept_invitation": (
            "tests/test_invitation_proof.py::test_pg_invitation_admission[existing]"
        ),
    }
    # The retired GET /invitations/lookup and POST /invitations/accept bind nothing;
    # their handle successors are bound in _capability_bindings.
    anonymous = (
        "register_and_accept",
        "register_and_graduate",
        "verify_invitation",
    )

    def invite_ref(
        name: str,
        target: str,
        phase: Literal["pre-lookup", "post-proof", "handler", "middleware"],
        *helpers: str,
    ) -> EnforcementRef:
        module = (
            "auth"
            if name in ("register_and_accept", "register_and_graduate", "verify_invitation")
            else "units"
        )
        return EnforcementRef(
            target,
            kind="service-call",
            phase=phase,
            call_chain=(f"app.api.{module}.{name}", *helpers, target),
            regression_node=invitation_nodes[name],
        )

    invite_controls: tuple[tuple[str, KeySource, int | None, int | None, int | None, str], ...] = (
        (
            "invitation.network",
            "network",
            60,
            60,
            None,
            "app.services.ratelimit.network_rate_limit",
        ),
        (
            "invitation.start",
            "capability",
            3,
            3600,
            None,
            "app.services.ratelimit.invitation_attempt_limit",
        ),
        (
            "invitation.verify",
            "capability",
            10,
            1800,
            None,
            "app.services.ratelimit.invitation_attempt_limit",
        ),
        (
            "invitation.email.start.hour",
            "recipient",
            3,
            3600,
            None,
            "app.services.ratelimit.invitation_email_limit",
        ),
        (
            "invitation.email.start.day",
            "recipient",
            10,
            86400,
            None,
            "app.services.ratelimit.invitation_email_limit",
        ),
        (
            "invitation.email.verify.hour",
            "recipient",
            10,
            3600,
            None,
            "app.services.ratelimit.invitation_email_limit",
        ),
        (
            "invitation.graduation.family",
            "family",
            None,
            None,
            1,
            "app.services.invitation_proof.invitation_graduation_slot",
        ),
        (
            "invitation.graduation.process",
            "process",
            None,
            None,
            2,
            "app.services.invitation_proof.invitation_graduation_slot",
        ),
    )
    for (
        invite_id,
        invite_source,
        invite_ceiling,
        invite_window,
        invite_concurrency,
        target,
    ) in invite_controls:
        names = (
            anonymous
            if invite_id == "invitation.network"
            else (
                ("register_and_accept", "register_and_graduate", "start_accept_invitation")
                if ".start" in invite_id
                else ("verify_invitation",)
                if ".verify" in invite_id
                else ("verify_invitation",)
            )
        )
        invite_refs = tuple(
            invite_ref(
                name,
                target,
                "pre-lookup" if invite_id == "invitation.network" else "post-proof",
                *(
                    ("app.api.auth._start_invite_registration",)
                    if name.startswith("register_and_")
                    else ()
                ),
                *(
                    ("app.services.ratelimit.invitation_attempt_limit",)
                    if ".email." in invite_id
                    else ()
                ),
            )
            for name in names
        )
        definitions[invite_id] = LimiterDefinition(
            invite_id,
            invite_source,
            invite_ceiling,
            invite_window,
            invite_concurrency,
            1,
            "closed",
            None,
            None,
            invite_refs,
        )
    invite_refs = tuple(
        invite_ref(
            name,
            "app.services.cost_admission.admit_anonymous",
            "pre-lookup",
            *(
                ("app.api.auth._start_invite_registration",)
                if name.startswith("register_and_")
                else ()
            ),
        )
        for name in anonymous
    )
    definitions["anonymous.global"] = replace(
        definitions["anonymous.global"],
        enforcement=(*definitions["anonymous.global"].enforcement, *invite_refs),
    )
    for invite_id in ("kdf.process", "kdf.family"):
        definitions[invite_id] = replace(
            definitions[invite_id],
            enforcement=(
                *definitions[invite_id].enforcement,
                invite_ref(
                    "verify_invitation",
                    "app.services.cost_admission.run_kdf",
                    "post-proof",
                    "app.api.auth._invitation_kdf",
                ),
            ),
        )
    pg_node = "tests/test_invitation_proof.py::test_pg_invitation_admission[graduation]"
    for invite_id in ("kdf.family", "invitation.graduation.family"):
        definition = definitions[invite_id]
        definitions[invite_id] = replace(
            definition,
            enforcement=tuple(
                replace(ref, regression_node=pg_node)
                if "app.api.auth.verify_invitation" in ref.call_chain
                else ref
                for ref in definition.enforcement
            ),
        )
    # Exact auth call paths; the real-store HTTP regression executes every binding.
    node = "tests/test_auth_admission_routes.py::test_real_redis_route_enforcement"
    routes: tuple[tuple[AuthPurpose, tuple[str, ...]], ...] = (
        ("login", ("app.api.auth.login",)),
        ("factor", ("app.api.auth.twofa_verify",)),
        ("refresh", ("app.api.auth.refresh",)),
        (
            "passkey_begin",
            ("app.api.passkeys.login_begin", "app.services.passkeys.begin_authentication"),
        ),
        (
            "passkey_complete",
            ("app.api.passkeys.login_complete", "app.services.passkeys.complete_authentication"),
        ),
    )

    def auth_binding(
        chain: tuple[str, ...],
        phase: Literal["pre-lookup", "post-proof", "handler", "middleware"] = "pre-lookup",
        regression: str = node,
    ) -> EnforcementRef:
        return EnforcementRef(
            chain[-1],
            kind="service-call",
            phase=phase,
            call_chain=chain,
            regression_node=regression,
        )

    globals_bound = []
    for purpose, entry in routes:
        policy = AUTH_POLICIES[purpose]
        admit_chain = (*entry, "app.services.ratelimit.auth_admit")
        globals_bound.append(
            auth_binding(
                (
                    *admit_chain,
                    "app.services.ratelimit._admit_global",
                    "app.services.cost_admission.admit_anonymous",
                )
            )
        )
        if policy.network:
            definitions[f"auth.{purpose}.network"] = LimiterDefinition(
                f"auth.{purpose}.network",
                "network",
                *policy.network,
                None,
                1,
                "closed",
                None,
                None,
                (auth_binding((*admit_chain, "app.services.ratelimit.network_guess_admit")),),
            )
        continuation = "auth_admit" if purpose == "login" else "auth_account_admit"
        account_chain = (
            *entry,
            f"app.services.ratelimit.{continuation}",
            "app.services.ratelimit._reserve_auth",
        )
        if purpose in ("login", "factor", "refresh", "passkey_complete"):
            definitions[f"auth.{purpose}.account"] = LimiterDefinition(
                f"auth.{purpose}.account",
                "user",
                None,
                None,
                5,
                1,
                "closed",
                None,
                None,
                (
                    auth_binding(
                        account_chain, "pre-lookup" if purpose == "login" else "post-proof"
                    ),
                ),
            )
        for dimension in ("user", "session"):
            budget: tuple[int, int] | None = getattr(policy, dimension)
            if budget:
                definitions[f"auth.{purpose}.{dimension}"] = LimiterDefinition(
                    f"auth.{purpose}.{dimension}",
                    "user" if dimension == "user" else "capability",
                    *budget,
                    None,
                    1,
                    "closed",
                    None,
                    None,
                    (auth_binding(account_chain, "post-proof"),),
                )
    definitions["anonymous.global"] = replace(
        definitions["anonymous.global"],
        enforcement=tuple(globals_bound),
    )
    definitions["kdf.process"] = replace(
        definitions["kdf.process"],
        enforcement=(
            *(
                ref
                for ref in definitions["kdf.process"].enforcement
                if ref.call_chain and ref.call_chain[0] == "app.api.auth.verify_invitation"
            ),
            auth_binding(("app.api.auth.login", "app.services.cost_admission.run_kdf"), "handler"),
        ),
    )
    definitions["auth.factor.ceremony"] = LimiterDefinition(
        "auth.factor.ceremony",
        "ceremony",
        5,
        300,
        5,
        1,
        "closed",
        None,
        None,
        (
            auth_binding(
                (
                    "app.api.auth.twofa_verify",
                    "app.services.ratelimit.auth_account_admit",
                    "app.services.ratelimit._reserve_auth",
                ),
                "post-proof",
            ),
        ),
    )
    for id, source, maximum, entry in (
        (
            "auth.passkey.live.global",
            "global",
            120,
            ("app.api.passkeys.login_begin", "app.services.passkeys.begin_authentication"),
        ),
        (
            "auth.passkey.live.network",
            "network",
            10,
            ("app.api.passkeys.login_begin", "app.services.passkeys.begin_authentication"),
        ),
        (
            "auth.passkey.verifier",
            "ceremony",
            1,
            ("app.api.passkeys.login_complete", "app.services.passkeys.complete_authentication"),
        ),
    ):
        definitions[id] = LimiterDefinition(
            id,
            source,
            None,
            None,
            maximum,
            1,
            "closed",
            None,
            None,
            (auth_binding((*entry, "app.services.passkeys._authentication_state")),),
        )
    definitions["auth.work.process"] = LimiterDefinition(
        "auth.work.process",
        "process",
        None,
        None,
        2,
        1,
        "closed",
        None,
        None,
        (
            EnforcementRef(
                "app.services.ratelimit.auth_work_slot",
                kind="service-call",
                regression_node="tests/test_auth_admission.py::test_work_slot_refuses_without_queueing",
            ),
        ),
    )
    # Exact handler → shared admission paths, executed by the
    # strict real-store regression for each operation (never inferred from registration).
    mutation_node = "tests/test_auth_admission_mutations.py::test_real_redis_mutation_enforcement"
    public_node = "tests/test_auth_admission_routes.py::test_real_redis_signup_reset_enforcement"
    authenticated: tuple[tuple[AuthPurpose, str, bool], ...] = (
        ("factor_setup", "app.api.auth.twofa_setup", False),
        ("factor_change", "app.api.auth.twofa_enable", True),
        ("factor_change", "app.api.auth.twofa_disable", True),
        ("passkey_enroll", "app.api.passkeys.register_begin", True),
        ("passkey_enroll", "app.api.passkeys.register_complete", False),
        ("passkey_enroll", "app.api.passkeys.delete_passkey", True),
        ("pat_mint", "app.api.developer.create_api_token", True),
        ("credential_change", "app.api.auth.change_password", True),
        ("credential_change", "app.api.auth.change_email", True),
        # Cancelling a reset hold re-proves the password or a passkey.
        ("credential_change", "app.api.auth.cancel_reset_hold", True),
        ("account_close", "app.api.auth.close_account", True),
        ("family_leave", "app.api.erasure.leave_family", True),
        ("family_erase", "app.api.family_erase.erase", True),
        # Erasing one person re-authenticates like a family erase.
        ("family_erase", "app.api.members.delete_member", True),
        # Claiming a restored family erases the claimant's own, re-authenticated the same way.
        ("family_erase", "app.api.units.finish_family_claim", True),
        ("recovery_reissue", "app.api.units.reissue_unit_recovery_phrase", True),
        ("security_read", "app.api.passkeys.list_passkeys", False),
        ("security_read", "app.api.users.security_activity", False),
    )
    public: tuple[tuple[AuthPurpose, str], ...] = (
        ("register", "app.api.auth.register"),
        ("register_accept", "app.api.auth.register_and_accept"),
        ("register_graduate", "app.api.auth.register_and_graduate"),
        ("invitation_verify", "app.api.auth.verify_invitation"),
        ("email_verify", "app.api.units.start_accept_invitation"),
        ("signup_confirm", "app.api.auth_email.verify_signup"),
        ("signup_resend", "app.api.auth_email.resend_signup"),
        ("email_verify", "app.api.auth_email.start_email_verify"),
        ("email_resend", "app.api.auth_email.resend_email_code"),
        ("email_confirm", "app.api.auth_email.confirm_email"),
        ("request_reset", "app.api.auth.request_password_reset"),
        ("recover", "app.api.auth.recover_account"),
        ("demo", "app.api.auth.demo_session"),
        ("country_availability", "app.api.auth.country_availability_check"),
        ("security_read", "app.api.auth.twofa_status"),
    )
    added: dict[str, list[EnforcementRef]] = {}

    def bind_control(id: str, chain: tuple[str, ...], regression: str) -> None:
        added.setdefault(id, []).append(
            EnforcementRef(
                chain[-1],
                kind="service-call",
                phase="handler"
                if id in {"kdf.process", "kdf.family", "auth.work.process", "bulk.passkey.state"}
                else "post-proof"
                if "app.api.auth.admit_authenticated" in chain
                or id.endswith((".user", ".session"))
                or (
                    id.endswith(".recipient")
                    and chain[0]
                    in {"app.api.auth.register_and_accept", "app.api.auth.register_and_graduate"}
                )
                else "pre-lookup",
                call_chain=chain,
                regression_node=regression,
            )
        )

    def purpose_bindings(purpose: AuthPurpose, prefix: tuple[str, ...], regression: str) -> None:
        policy = AUTH_POLICIES[purpose]
        chain = (*prefix, "app.services.ratelimit.auth_admit")
        if policy.anonymous:
            bind_control(
                "anonymous.global",
                (
                    *chain,
                    "app.services.ratelimit._admit_global",
                    "app.services.cost_admission.admit_anonymous",
                ),
                regression,
            )
        if policy.network:
            id = f"auth.{purpose}.network"
            definitions[id] = LimiterDefinition(
                id, "network", *policy.network, None, 1, "closed", None, None, ()
            )
            bind_control(id, (*chain, "app.services.ratelimit.network_guess_admit"), regression)
        for dim in ("account", "user", "session"):
            budget = getattr(policy, dim, None)
            if dim == "account" and not policy.failures:
                continue
            if dim != "account" and budget is None:
                continue
            id = f"auth.{purpose}.{dim}"
            definitions[id] = LimiterDefinition(
                id,
                "capability" if dim == "session" else "user",
                budget[0] if budget else None,
                budget[1] if budget else None,
                None if budget else 5,
                1,
                "closed",
                None,
                None,
                (),
            )
            bind_control(id, (*chain, "app.services.ratelimit._reserve_auth"), regression)

    owner_node = "tests/test_auth_owner_lane.py::test_real_redis_owner_route_enforcement"
    added.setdefault("anonymous.global", []).append(
        EnforcementRef(
            "app.services.cost_admission.admit_anonymous",
            kind="service-call",
            phase="post-proof",
            call_chain=(
                "app.api.passkeys.register_complete",
                "app.services.passkeys.complete_registration",
                "app.services.ratelimit._admit_global",
                "app.services.cost_admission.admit_anonymous",
            ),
            regression_node=(
                "tests/test_auth_owner_enrollment.py::"
                "test_real_redis_owner_enrollment_continuation[False]"
            ),
        )
    )
    purpose_bindings(
        "signin_request",
        ("app.api.auth.signin_link_request", "app.api.auth.admit_request"),
        owner_node,
    )
    exchange_chain = (
        "app.api.auth.signin_link_exchange",
        "app.services.auth_links.exchange_signin_link",
    )
    bind_control(
        "anonymous.global",
        (
            *exchange_chain,
            "app.services.ratelimit._admit_global",
            "app.services.cost_admission.admit_anonymous",
        ),
        owner_node,
    )
    owner_policy = AUTH_POLICIES["owner_exchange"]
    definitions["auth.owner_exchange.network"] = LimiterDefinition(
        "auth.owner_exchange.network",
        "network",
        *owner_policy.network,
        None,
        1,
        "closed",
        None,
        None,
        (),
    )
    bind_control(
        "auth.owner_exchange.network",
        (*exchange_chain, "app.services.ratelimit.network_guess_admit"),
        owner_node,
    )
    for dimension, budget in (("network", owner_policy.network), ("user", owner_policy.user)):
        id = f"auth.owner_exchange.protected_{dimension}"
        definitions[id] = LimiterDefinition(
            id, dimension, *budget, None, 1, "closed", None, None, ()
        )
        for chain in (exchange_chain, ("app.api.auth.request_password_reset",)):
            added.setdefault(id, []).append(
                EnforcementRef(
                    "app.services.auth_links.protected_admit",
                    kind="service-call",
                    phase="post-proof",
                    call_chain=(*chain, "app.services.auth_links.protected_admit"),
                    regression_node=owner_node,
                )
            )

    bulk_node = "tests/test_recent_auth_admission.py::test_real_redis_bulk_proof_enforcement"
    definitions["bulk.passkey.state"] = LimiterDefinition(
        "bulk.passkey.state", "ceremony", 1, 300, None, _REDIS_TIMEOUT_S, "closed", None, None, ()
    )
    for dimension in ("session", "user"):
        password_node = f"{bulk_node}[password-{dimension}]"
        passkey_node = f"{bulk_node}[passkey-{dimension}]"
        begin_node = f"{bulk_node}[begin-{dimension}]"
        purpose_bindings(
            "bulk_step_up",
            (
                "app.api.auth.step_up",
                "app.api.auth.prepare_reauth",
                "app.api.auth.admit_authenticated",
            ),
            password_node,
        )
        purpose_bindings(
            "bulk_step_up",
            ("app.api.auth.step_up", "app.api.auth.admit_authenticated"),
            passkey_node,
        )
        purpose_bindings(
            "bulk_passkey_begin",
            ("app.api.auth.step_up_passkey_begin", "app.api.auth.admit_authenticated"),
            begin_node,
        )
        for id in ("kdf.process", "kdf.family"):
            bind_control(
                id,
                (
                    "app.api.auth.step_up",
                    "app.api.auth.prepare_reauth",
                    "app.api.auth.verify_reauth",
                    "app.security.passwords.verify_password_async",
                    "app.services.cost_admission.run_kdf",
                ),
                password_node,
            )
        bind_control(
            "bulk.passkey.state",
            ("app.api.auth.step_up_passkey_begin", "app.services.passkeys.begin_step_up"),
            begin_node,
        )
        bind_control(
            "bulk.passkey.state",
            ("app.api.auth.step_up", "app.services.passkeys.verify_step_up"),
            passkey_node,
        )
        bind_control(
            "auth.work.process",
            (
                "app.api.auth.step_up",
                "app.services.passkeys.verify_step_up",
                "app.services.ratelimit.auth_work_slot",
            ),
            passkey_node,
        )

    for purpose, handler, proof in authenticated:
        prefix = (
            (handler, "app.api.auth.prepare_mutation_reauthentication")
            if handler == "app.api.auth.close_account"
            else (handler, "app.api.auth.prepare_reauth")
            if proof
            else (handler, "app.services.passkeys.complete_registration")
            if handler == "app.api.passkeys.register_complete"
            else (handler,)
        )
        purpose_bindings(purpose, (*prefix, "app.api.auth.admit_authenticated"), mutation_node)
        if proof:
            chain = (
                *prefix,
                "app.api.auth.verify_reauth",
                "app.security.passwords.verify_password_async",
                "app.services.cost_admission.run_kdf",
            )
            if handler != "app.api.auth.twofa_disable":
                bind_control("kdf.process", chain, mutation_node)
            else:
                bind_control(
                    "kdf.process",
                    chain,
                    "tests/test_auth_owner_lane.py::test_real_redis_owner_factor_disable",
                )
            if purpose in (
                "pat_mint",
                "account_close",
                "family_leave",
                "family_erase",
                "recovery_reissue",
            ):
                bind_control("kdf.family", chain, mutation_node)
        elif handler == "app.api.auth.twofa_setup":
            # Enforce setup verifies the current password before minting.
            bind_control(
                "kdf.process",
                (
                    handler,
                    "app.api.auth.prepare_reauth",
                    "app.api.auth.verify_reauth",
                    "app.security.passwords.verify_password_async",
                    "app.services.cost_admission.run_kdf",
                ),
                "tests/test_factor_lifecycle.py::"
                "test_enforced_setup_requires_the_password_and_writes_only_pending",
            )
    # A route whose password is proved by its own OPAQUE ceremony proves the enrolled second
    # factor first, under its own credential-change admission.
    tno_node = "tests/test_tno_opaque_auth.py::test_tno_route_admission_enforcement"
    for handler in (
        "app.api.opaque_auth.configure_strict_tno",
        "app.api.opaque_auth.opaque_change_password_finish",
    ):
        purpose_bindings(
            "credential_change",
            (handler, "app.api.auth.prepare_second_factor", "app.api.auth.admit_authenticated"),
            tno_node,
        )
    for purpose, handler in public:
        prefix = (
            (handler, "app.api.auth._start_invite_registration")
            if purpose in ("register_accept", "register_graduate")
            else (handler,)
        )
        regression = (
            "tests/test_auth_admission_tip_merge.py::test_real_redis_tip_invitation_admission"
            if purpose in ("register_accept", "register_graduate", "invitation_verify")
            or handler.startswith("app.api.units.")
            and "accept_invitation" in handler
            else public_node
        )
        purpose_bindings(purpose, (*prefix, "app.api.auth.admit_request"), regression)
        policy = AUTH_POLICIES[purpose]
        if policy.recipient:
            id = f"auth.{purpose}.recipient"
            definitions[id] = LimiterDefinition(
                id, "recipient", *policy.recipient, None, 1, "closed", None, None, ()
            )
            middle = (
                ()
                if purpose in ("register_accept", "register_graduate", "email_resend")
                else ("app.api.auth.admit_request",)
            )
            bind_control(
                id,
                (*prefix, *middle, "app.services.ratelimit.auth_recipient_admit"),
                public_node if purpose in ("register_accept", "register_graduate") else regression,
            )
    # The invitation preview's only route is /capabilities/invite/preview (bound in
    # _capability_bindings); the retired GET /invitations/lookup no longer binds it.
    lookup_network = cast(tuple[int, int], AUTH_POLICIES["invitation_lookup"].network)
    definitions["auth.invitation_lookup.network"] = LimiterDefinition(
        "auth.invitation_lookup.network",
        "network",
        *lookup_network,
        None,
        1,
        "closed",
        None,
        None,
        (),
    )
    purpose_bindings(
        "recovery_acknowledge",
        ("app.api.auth.twofa_recovery_acknowledge", "app.api.auth.admit_request"),
        "tests/test_recovery_acknowledgement_policy.py::test_real_redis_acknowledgement_enforcement",
    )
    rescue_entry = ("app.api.auth.rescue_account", "app.services.account_rescue.redeem_rescue_link")
    purpose_bindings("rescue", (*rescue_entry, "app.services.account_rescue._admit"), public_node)
    bind_control(
        "kdf.process",
        (
            *rescue_entry,
            "app.security.passwords.hash_password_async",
            "app.services.cost_admission.run_kdf",
        ),
        public_node,
    )
    # Reset proof is checked under global pre-work admission; only unproven probes
    # spend the ordinary network ceiling. No per-random-token state is allocated.
    handler = "app.api.auth.reset_password"
    bind_control(
        "anonymous.global",
        (
            handler,
            "app.services.ratelimit._admit_global",
            "app.services.cost_admission.admit_anonymous",
        ),
        public_node,
    )
    reset_network = cast(tuple[int, int], AUTH_POLICIES["reset_password"].network)
    definitions["auth.reset_password.network"] = LimiterDefinition(
        "auth.reset_password.network",
        "network",
        *reset_network,
        None,
        1,
        "closed",
        None,
        None,
        (),
    )
    bind_control(
        "auth.reset_password.network",
        (handler, "app.services.ratelimit.network_guess_admit"),
        public_node,
    )
    for handler, wrapper in (
        ("app.api.auth.register", "hash_password_async"),
        ("app.api.auth.reset_password", "hash_password_async"),
        ("app.api.auth.recover_account", "hash_password_async"),
    ):
        chain = (
            handler,
            f"app.security.passwords.{wrapper}",
            "app.services.cost_admission.run_kdf",
        )
        bind_control("kdf.process", chain, public_node)
        if handler.endswith(("register_and_accept", "register_and_graduate", "recover_account")):
            bind_control("kdf.family", chain, public_node)
    definitions["auth.enrollment.user"] = LimiterDefinition(
        "auth.enrollment.user", "user", 5, 3600, None, 1, "closed", None, None, ()
    )
    for chain in (
        (
            "app.api.auth.twofa_setup",
            "app.api.auth.admit_authenticated",
            "app.services.ratelimit.auth_enrollment_start",
        ),
        (
            "app.api.passkeys.register_begin",
            "app.api.auth.prepare_reauth",
            "app.api.auth.verify_reauth",
            "app.services.ratelimit.auth_enrollment_start",
        ),
    ):
        bind_control("auth.enrollment.user", chain, mutation_node)
    purpose_bindings(
        "claim_grant",
        (
            "app.api.units.create_claim_grant",
            "app.api.auth.prepare_mutation_reauthentication",
            "app.api.auth.admit_authenticated",
        ),
        "tests/test_claim_grants.py::test_grant_budget_is_closed_and_precedes_effects[mint]",
    )
    for id, refs in added.items():
        prior = (
            definitions[id].enforcement
            if id in ("anonymous.global", "kdf.process", "kdf.family")
            else ()
        )
        definitions[id] = replace(definitions[id], enforcement=(*prior, *refs))
    for handler in (
        ("app.api.auth_email.verify_signup",),
        (
            "app.api.capabilities.verify_email_confirm",
            "app.api.auth_email.verify_email_link_action",
        ),
    ):
        for work in (
            ("app.security.passwords.verify_password_async",),
            ("app.security.recovery.prepare_recovery_wrap", "app.security.recovery._prepare_async"),
        ):
            bind_control(
                "kdf.process",
                (
                    *handler,
                    "app.api.auth_email._prepare_signup",
                    *work,
                    "app.services.cost_admission.run_kdf",
                ),
                public_node,
            )
    bind_control(
        "auth.work.process",
        (
            "app.api.passkeys.register_complete",
            "app.services.passkeys.complete_registration",
            "app.services.ratelimit.auth_work_slot",
        ),
        mutation_node,
    )
    for handler, node in (
        (
            "app.api.auth.verify_invitation",
            "tests/test_invitation_proof.py::test_pg_invitation_admission[graduation]",
        ),
        ("app.api.erasure.leave_family", mutation_node),
    ):
        bind_control(
            "auth.work.process",
            (
                handler,
                "app.services.moveout.prepare_move_out",
                "app.services.ratelimit.auth_work_slot",
            ),
            node,
        )
    for id in ("kdf.process", "auth.work.process"):
        # Merge the additional parser/signup bindings without duplicating the prior ones.
        extra_refs = tuple(
            ref for ref in added.get(id, ()) if ref not in definitions[id].enforcement
        )
        definitions[id] = replace(
            definitions[id], enforcement=(*definitions[id].enforcement, *extra_refs)
        )
    # The password step's passkey check spends the bounds of the two
    # routes it twins, and the same ledger and jti as a TOTP code.
    factor_node = "tests/test_passkey_factor.py::test_real_redis_passkey_factor_enforcement"
    factor_begin = ("app.api.auth.passkey_factor_begin", "app.api.auth.admit_request")
    factor_complete = "app.api.auth.passkey_factor_complete"
    for id, chain, phase in (
        (
            "anonymous.global",
            (
                *factor_begin,
                "app.services.ratelimit.auth_admit",
                "app.services.ratelimit._admit_global",
                "app.services.cost_admission.admit_anonymous",
            ),
            "pre-lookup",
        ),
        (
            "auth.passkey_begin.network",
            (
                *factor_begin,
                "app.services.ratelimit.auth_admit",
                "app.services.ratelimit.network_guess_admit",
            ),
            "pre-lookup",
        ),
        (
            "anonymous.global",
            (
                factor_complete,
                "app.services.ratelimit.auth_admit",
                "app.services.ratelimit._admit_global",
                "app.services.cost_admission.admit_anonymous",
            ),
            "pre-lookup",
        ),
        (
            "auth.factor.network",
            (
                factor_complete,
                "app.services.ratelimit.auth_admit",
                "app.services.ratelimit.network_guess_admit",
            ),
            "pre-lookup",
        ),
        (
            "auth.factor.account",
            (
                factor_complete,
                "app.services.ratelimit.auth_account_admit",
                "app.services.ratelimit._reserve_auth",
            ),
            "post-proof",
        ),
        (
            "auth.factor.ceremony",
            (
                factor_complete,
                "app.services.ratelimit.auth_account_admit",
                "app.services.ratelimit._reserve_auth",
            ),
            "post-proof",
        ),
        (
            "auth.work.process",
            (
                factor_complete,
                "app.services.passkeys.verify_factor",
                "app.services.ratelimit.auth_work_slot",
            ),
            "handler",
        ),
    ):
        definitions[id] = replace(
            definitions[id],
            enforcement=(*definitions[id].enforcement, auth_binding(chain, phase, factor_node)),
        )
    cooldown_refs = []
    for handler, cooldown_prefix, node in (
        ("app.api.auth.register", (), public_node),
        ("app.api.auth_email.resend_signup", (), public_node),
        ("app.api.auth_email.start_email_verify", (), public_node),
        ("app.api.auth_email.resend_email_code", (), public_node),
        (
            "app.api.auth.change_email",
            ("app.api.auth.prepare_reauth", "app.api.auth.verify_reauth"),
            mutation_node,
        ),
    ):
        chain = (
            handler,
            *cooldown_prefix,
            "app.api.auth.reserve_auth_email",
            "app.services.ratelimit.auth_mail_cooldown",
        )
        cooldown_refs.append(
            EnforcementRef(
                chain[-1],
                kind="service-call",
                phase="pre-lookup",
                call_chain=chain,
                regression_node=node,
            )
        )
    definitions["auth.verification.cooldown"] = LimiterDefinition(
        "auth.verification.cooldown",
        "recipient",
        1,
        60,
        None,
        1,
        "closed",
        None,
        None,
        tuple(cooldown_refs),
    )
    # E1 prepares recovery material before crypto/credential locks. Registry paths
    # follow the actual preparation core rather than the retired unwrap-then-KDF path.
    nested = [
        (
            ("app.api.auth.change_password", "app.security.passwords.hash_password_async"),
            mutation_node,
        ),
        (
            (
                "app.api.auth.recover_account",
                "app.security.recovery.unwrap_dek_async",
                "app.security.recovery.prepare_recovery_unwrap",
                "app.security.recovery._prepare_async",
            ),
            public_node,
        ),
        (
            (
                "app.api.auth.recover_account",
                "app.api.auth._burn_recovery_kdf",
                "app.security.recovery.unwrap_dek_async",
                "app.security.recovery.prepare_recovery_unwrap",
                "app.security.recovery._prepare_async",
            ),
            public_node,
        ),
    ]
    prepare_wrap = (
        "app.security.recovery.prepare_recovery_wrap",
        "app.security.recovery._prepare_async",
    )
    for prefix, regression in (
        (
            (
                "app.api.auth.register",
                "app.api.auth._create_account",
                "app.security.boundary.prepared_recovery_wrap",
            ),
            public_node,
        ),
        (
            (
                "app.api.auth_email.verify_signup",
                "app.api.auth_email._complete_signup",
                "app.api.auth._create_account",
                "app.security.boundary.prepared_recovery_wrap",
            ),
            public_node,
        ),
        (
            (
                "app.api.capabilities.verify_email_confirm",
                "app.api.auth_email.verify_email_link_action",
                "app.api.auth_email._complete_signup",
                "app.api.auth._create_account",
                "app.security.boundary.prepared_recovery_wrap",
            ),
            CAPABILITY_NODE,
        ),
        (("app.api.units.reissue_unit_recovery_phrase",), mutation_node),
        (("app.api.erasure.leave_family", "app.services.moveout.prepare_move_out"), mutation_node),
        (
            ("app.api.family_erase.erase", "app.services.erasure.preparation.prepare_erasure"),
            mutation_node,
        ),
        (
            (
                "app.api.units.finish_family_claim",
                "app.services.erasure.preparation.prepare_erasure",
            ),
            mutation_node,
        ),
        (
            ("app.api.erasure.leave_family", "app.services.erasure.preparation.prepare_erasure"),
            mutation_node,
        ),
    ):
        nested.append(((*prefix, *prepare_wrap), regression))
    for prefix, regression in nested:
        chain = (*prefix, "app.services.cost_admission.run_kdf")
        bind_control("kdf.process", chain, regression)
        if prefix[0] in (
            "app.api.auth.recover_account",
            "app.api.units.reissue_unit_recovery_phrase",
        ):
            bind_control("kdf.family", chain, regression)
    # Every adopted mint hasher, public verifier and archive passphrase
    # derive runs in the shared lane — two per process, one per known family.
    mint_node = "tests/test_mint_kdf.py::test_every_mint_hasher_is_admitted_off_loop[{}]"
    share = "app.services.share_link."
    share_hash = (
        f"{share}hash_share_password_async",
        "app.security.passwords.hash_password_async",
        "app.services.cost_admission.run_kdf",
    )
    prepared = (f"{share}preflight_then_prepare", f"{share}prepare_share_password", *share_hash)
    archive_key = (
        "app.export.archive_crypto.prepare_archive_key",
        "app.services.cost_admission.run_kdf",
    )
    for chain, entry in (
        (("app.api.documents.create_share_link", *prepared), "document"),
        (("app.api.documents.create_collection_share_link", *prepared), "collection"),
        (("app.api.members.create_member_report_link", *prepared), "report"),
        (("app.api.intake.create_intake_link", *prepared), "intake"),
        (("app.api.reports.create_report_schedule", *share_hash), "schedule_create"),
        (("app.api.reports.replace_report_schedule_password", *share_hash), "schedule_password"),
        (
            ("app.api.data.download_archive", "app.api.data._archive_key", *archive_key),
            "archive_wrap",
        ),
        (
            ("app.api.data.import_archive", "app.api.data._unwrap_admitted", *archive_key),
            "archive_unwrap",
        ),
    ):
        bind_control("kdf.process", chain, mint_node.format(entry))
        bind_control("kdf.family", chain, mint_node.format(entry))
    # ZIP build admission at every builder entrance (the family lease, then
    # a process slot). Streaming a finished artifact holds neither.
    entrance = ("app.services.zip_build.build_entrance", "app.services.zip_build.zip_build_slot")
    zip_refs = tuple(
        EnforcementRef(
            chain[-1],
            kind="service-call",
            phase="handler",
            call_chain=chain,
            regression_node=node,
        )
        for chain, node in (
            (
                (
                    "app.api.data.download_backup",
                    "app.backup.archive.create_backup_archive",
                    *entrance,
                ),
                "tests/test_zip_build.py::"
                "test_every_builder_writes_its_zip_members_on_the_zip_workers[backup]",
            ),
            (
                ("app.api.data.download_archive", "app.services.zip_build.zip_build_slot"),
                "tests/test_zip_build.py::"
                "test_every_builder_writes_its_zip_members_on_the_zip_workers[archive]",
            ),
            (
                ("app.api.documents.download_collection", f"{share}zip_documents", *entrance),
                "tests/test_collections.py::test_download_collection_as_zip",
            ),
            (
                (
                    "app.api.capabilities.document_content",
                    "app.api.public.document_content_action",
                    f"{share}read_collection_through_link",
                    f"{share}zip_documents",
                    *entrance,
                ),
                # PostgreSQL-backed (lease_client): the family lease is PG-only, and the
                # The hostile-label corpus holds a NUL that PostgreSQL text cannot store.
                "tests/test_collections.py::"
                "test_shared_collection_zip_admits_through_the_family_lease",
            ),
        )
    )
    for zip_id in ("zip.family", "zip.process"):
        definitions[zip_id] = replace(definitions[zip_id], enforcement=zip_refs)
    definitions["kdf.family"] = replace(
        definitions["kdf.family"],
        enforcement=tuple(
            dict.fromkeys((*definitions["kdf.family"].enforcement, *added["kdf.family"]))
        ),
    )
    definitions["kdf.process"] = replace(
        definitions["kdf.process"],
        enforcement=tuple(
            dict.fromkeys((*definitions["kdf.process"].enforcement, *added["kdf.process"]))
        ),
    )
    definitions["auth.work.process"] = replace(
        definitions["auth.work.process"],
        enforcement=tuple(
            ref for ref in definitions["auth.work.process"].enforcement if ref.call_chain
        )
        + (
            auth_binding(
                (
                    "app.api.passkeys.login_complete",
                    "app.services.passkeys.complete_authentication",
                    "app.services.ratelimit.auth_work_slot",
                ),
                "post-proof",
            ),
        ),
    )
    definitions["auth.work.family"] = LimiterDefinition(
        "auth.work.family",
        "family",
        None,
        None,
        1,
        1,
        "closed",
        None,
        None,
        tuple(
            EnforcementRef(
                "app.services.ratelimit.auth_work_slot",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    handler,
                    "app.services.moveout.prepare_move_out",
                    "app.services.ratelimit.auth_work_slot",
                ),
                regression_node=regression,
            )
            for handler, regression in (
                (
                    "app.api.auth.verify_invitation",
                    "tests/test_invitation_proof.py::test_pg_invitation_admission[graduation]",
                ),
                ("app.api.erasure.leave_family", mutation_node),
            )
        ),
    )
    # Retired auth counters remain only in the sealed historical debt, never as live policy.
    for id in (
        "auth.register.account",
        "auth.signin_method.user",
        "auth.change_email.user",
        "auth.reset.network",
        "auth.reset.account",
        "auth.recover.account",
        "auth.verify.network",
        "auth.verify.account",
        "auth.resend.account",
        "auth.email_link.network",
        "auth.email_confirm.user",
        "developer.mint",
        "family.erase",
        "recovery.reissue",
        "invitations.lookup",
        "auth.reauth_failure",
        "auth.factor_failure",
    ):
        definitions.pop(id, None)
    browser_operations = (
        ("user", "context", "app.api.browser_sessions.patient_browser_context", "_context"),
        ("admin", "context", "app.api.browser_sessions.admin_browser_context", "_context"),
        ("user", "begin", "app.api.browser_sessions.patient_browser_context", "_context"),
        ("admin", "begin", "app.api.browser_sessions.admin_browser_context", "_context"),
        ("user", "refresh", "app.api.auth.refresh", "browser_refresh"),
        ("admin", "refresh", "app.api.admin_auth.admin_refresh", "browser_refresh"),
        ("user", "logout", "app.api.auth.logout", "browser_logout"),
        ("admin", "logout", "app.api.browser_sessions.admin_browser_logout", "browser_logout"),
        ("user", "legacy", "app.api.browser_sessions.patient_legacy_exchange", None),
    )
    for realm in ("user", "admin"):
        refs = []
        globals = []
        for selected, operation, endpoint, helper in browser_operations:
            if selected != realm:
                continue
            chain = (
                endpoint,
                *((f"app.api.browser_sessions.{helper}",) if helper else ()),
                "app.services.ratelimit.browser_auth_admission",
            )
            node = (
                f"tests/test_browser_route_policy.py::test_browser_admission[{realm}-{operation}]"
            )
            refs.append(
                EnforcementRef(
                    "app.services.ratelimit.browser_auth_admission",
                    kind="service-call",
                    phase="pre-lookup",
                    call_chain=chain,
                    regression_node=node,
                )
            )
            globals.append(
                EnforcementRef(
                    "app.services.cost_admission.admit_anonymous",
                    kind="service-call",
                    phase="pre-lookup",
                    call_chain=(*chain, "app.services.cost_admission.admit_anonymous"),
                    regression_node=node,
                )
            )
        definitions[f"browser.{realm}.network"] = LimiterDefinition(
            f"browser.{realm}.network",
            "network",
            60,
            60,
            None,
            1,
            "closed",
            None,
            None,
            tuple(refs),
        )
        definitions["anonymous.global"] = replace(
            definitions["anonymous.global"],
            enforcement=(*definitions["anonymous.global"].enforcement, *globals),
        )
    for connection_purpose, policies in CONNECTION_POLICIES.items():
        handler = {
            "read": "get_connection_code",
            "mint": "create_connection_code",
            "revoke": "delete_connection_code",
            "resolve": "request_connection",
            "notify": "request_connection",
        }[connection_purpose]
        for id, source, cap, window in policies:
            definitions[id] = LimiterDefinition(
                id,
                source,
                cap,
                window,
                None,
                1,
                "closed",
                None,
                None,
                (
                    EnforcementRef(
                        "app.services.ratelimit.connection_admit",
                        arguments=(("purpose", connection_purpose),),
                        kind="service-call",
                        phase="handler",
                        call_chain=(
                            f"app.api.connections.{handler}",
                            "app.services.ratelimit.connection_admit",
                        ),
                        regression_node="tests/test_connection_codes.py::test_real_redis_connection_route_enforcement",
                    ),
                ),
            )
    grant_refs = tuple(
        EnforcementRef(
            "app.services.ratelimit.claim_mutation_limit",
            kind="service-call",
            phase="handler",
            call_chain=(f"app.api.units.{name}", "app.services.ratelimit.claim_mutation_limit"),
            regression_node=f"tests/test_claim_grants.py::test_grant_budget_is_closed_and_precedes_effects[{operation}]",
        )
        for name, operation in (("create_claim_grant", "mint"), ("revoke_claim_grants", "revoke"))
    )
    definitions["claim.mutation"] = LimiterDefinition(
        "claim.mutation", "user", 30, 60, None, 1, "closed", None, None, grant_refs
    )
    definitions["catalog.repair"] = LimiterDefinition(
        "catalog.repair",
        "user",
        60,
        60,
        None,
        1,
        "closed",
        None,
        None,
        tuple(
            EnforcementRef(
                "app.services.ratelimit.catalog_repair_limit",
                kind="service-call",
                phase="handler",
                call_chain=(
                    f"app.api.records.{name}",
                    "app.services.ratelimit.catalog_repair_limit",
                ),
                regression_node=f"tests/test_condition_catalog_repair.py::test_catalog_repair_budget_denies_before_effects[False-{method}]",
            )
            for name, method in (
                ("catalog_repair_status", "get"),
                ("repair_catalog_record", "post"),
            )
        ),
    )
    # The combined record → linked documents/collections read, per path family.
    definitions["record-links.family"] = LimiterDefinition(
        "record-links.family",
        "family",
        120,
        60,
        None,
        1.0,
        "closed",
        None,
        None,
        (
            EnforcementRef(
                "app.services.cost_admission.admit_record_document_links",
                kind="service-call",
                phase="handler",
                call_chain=(
                    "app.api.documents.record_document_links",
                    "app.services.cost_admission.admit_record_document_links",
                ),
                regression_node="tests/test_record_document_links_pg.py::test_record_document_links_admission",
            ),
        ),
    )
    # The newest reading per series, one decrypt each: the home tiles' headline read.
    definitions["measurements.latest.family"] = LimiterDefinition(
        "measurements.latest.family",
        "family",
        120,
        60,
        None,
        1.0,
        "closed",
        None,
        None,
        (
            EnforcementRef(
                "app.services.cost_admission.admit_latest_measurements",
                kind="service-call",
                phase="handler",
                call_chain=(
                    "app.api.measurement.get_latest_measurements",
                    "app.services.cost_admission.admit_latest_measurements",
                ),
                regression_node=(
                    "tests/test_measurements_latest_family_route.py"
                    "::test_latest_measurements_admission"
                ),
            ),
        ),
    )
    # A person's series with a few readings each: the Measurements and person pages.
    definitions["measurements.index.family"] = LimiterDefinition(
        "measurements.index.family",
        "family",
        120,
        60,
        None,
        1.0,
        "closed",
        None,
        None,
        (
            EnforcementRef(
                "app.services.cost_admission.admit_measurement_index",
                kind="service-call",
                phase="handler",
                call_chain=(
                    "app.api.measurement.get_measurement_index",
                    "app.services.cost_admission.admit_measurement_index",
                ),
                regression_node=(
                    "tests/test_measurement_index.py::test_measurement_index_admission"
                ),
            ),
        ),
    )
    # A finished export's download decrypts the sealed artifact.
    definitions["export.download.family"] = LimiterDefinition(
        "export.download.family",
        "family",
        120,
        60,
        None,
        1.0,
        "closed",
        None,
        None,
        (
            EnforcementRef(
                "app.services.cost_admission.admit_export_download",
                kind="service-call",
                phase="handler",
                call_chain=(
                    "app.api.data.download_export",
                    "app.services.cost_admission.admit_export_download",
                ),
                regression_node=(
                    "tests/test_export_jobs_encrypted.py::test_export_download_admission"
                ),
            ),
        ),
    )
    # Medication supply: the stock history read, a refill/count and an entry removal share one
    # closed per-family budget, charged before the item lookup or any decrypt.
    definitions["supply.stock.family"] = LimiterDefinition(
        "supply.stock.family",
        "family",
        120,
        60,
        None,
        1.0,
        "closed",
        None,
        None,
        tuple(
            EnforcementRef(
                "app.services.cost_admission.admit_supply_stock",
                kind="service-call",
                phase="handler",
                call_chain=(
                    f"app.api.supplement.{handler}",
                    "app.services.cost_admission.admit_supply_stock",
                ),
                regression_node="tests/test_supply_api.py::test_supply_stock_admission",
            )
            for handler in ("list_supply_stock", "record_supply_stock", "delete_supply_stock")
        ),
    )
    # One closed per-family budget for every reviewed report assembly.
    from app.services.cost_admission import REPORT_WORK_FAMILY_LIMIT

    definitions["report.work.family"] = LimiterDefinition(
        "report.work.family",
        "family",
        REPORT_WORK_FAMILY_LIMIT,
        60,
        None,
        1.0,
        "closed",
        None,
        None,
        tuple(
            EnforcementRef(
                "app.services.cost_admission.admit_report_work",
                kind="service-call",
                phase="handler",
                call_chain=(*chain, "app.services.cost_admission.admit_report_work"),
                regression_node=f"tests/test_report_review_pg.py::{node}",
            )
            for chain, node in (
                (("app.api.reports.create_report_preview",), "test_report_work_admission"),
                (
                    ("app.api.members.create_member_report_link",),
                    "test_report_work_admission_follows_authority",
                ),
                (
                    ("app.api.reports.create_report_template", "app.api.reports._admit_review"),
                    "test_report_work_admission_follows_authority",
                ),
                (
                    ("app.api.reports.update_report_template", "app.api.reports._admit_review"),
                    "test_report_work_admission_follows_authority",
                ),
            )
        ),
    )
    # One questionnaire's answers (one decrypt) per authorised detail read.
    definitions["intake.detail.family"] = LimiterDefinition(
        "intake.detail.family",
        "family",
        120,
        60,
        None,
        1.0,
        "closed",
        None,
        None,
        (
            EnforcementRef(
                "app.services.cost_admission.admit_intake_detail",
                kind="service-call",
                phase="handler",
                call_chain=(
                    "app.api.intake.get_submission",
                    "app.services.cost_admission.admit_intake_detail",
                ),
                regression_node=("tests/test_intake_admission_pg.py::test_intake_detail_admission"),
            ),
        ),
    )
    # An Inbox attachment download decrypts and re-splits the whole
    # stored email, so it takes a per-login and a per-family budget, then one of two slots.
    from app.services.cost_admission import INBOX_PART_FAMILY_LIMIT, INBOX_PART_USER_LIMIT

    inbox_part = "app.api.inbox.inbox_part"
    for id, source, ceiling in (
        ("inbox.part.user", "user", INBOX_PART_USER_LIMIT),
        ("inbox.part.family", "family", INBOX_PART_FAMILY_LIMIT),
    ):
        definitions[id] = LimiterDefinition(
            id,
            source,
            ceiling,
            60,
            None,
            1.0,
            "closed",
            None,
            None,
            (
                EnforcementRef(
                    "app.services.cost_admission.admit_inbox_part",
                    kind="service-call",
                    phase="handler",
                    call_chain=(inbox_part, "app.services.cost_admission.admit_inbox_part"),
                    regression_node="tests/test_inbox_api.py::test_inbox_part_admission",
                ),
            ),
        )
    definitions["inbox.part.work"] = LimiterDefinition(
        "inbox.part.work",
        "process",
        None,
        None,
        2,
        1,
        "closed",
        None,
        None,
        (
            EnforcementRef(
                "app.api.inbox._part_split_slot",
                kind="service-call",
                phase="handler",
                call_chain=(inbox_part, "app.api.inbox._part_split_slot"),
                regression_node=(
                    "tests/test_inbox_api.py::test_a_third_concurrent_attachment_split_is_refused"
                ),
            ),
        ),
    )
    _capability_bindings(definitions)
    for kdf_id in ("kdf.process", "kdf.family"):
        definitions[kdf_id] = replace(
            definitions[kdf_id],
            enforcement=(
                *definitions[kdf_id].enforcement,
                EnforcementRef(
                    "app.services.cost_admission.run_kdf",
                    kind="service-call",
                    phase="handler",
                    call_chain=(
                        "app.api.units.create_claim_grant",
                        "app.api.auth.prepare_mutation_reauthentication",
                        "app.api.auth.verify_reauth",
                        "app.security.passwords.verify_password_async",
                        "app.services.cost_admission.run_kdf",
                    ),
                    regression_node="tests/test_claim_grants.py::test_grant_budget_is_closed_and_precedes_effects[mint]",
                ),
            ),
        )
    _operator_ceremony_bindings(definitions)
    _tno_auth_bindings(definitions)
    _outward_bindings(definitions)
    # Limiters for the routes of the extensions named in DM_EXTENSIONS (app/extensions.py).
    definitions.update(extension_limiters(definitions, settings))
    return MappingProxyType(definitions)


OUTWARD_NODE = "tests/test_outward_admission_pg.py::test_outward_route_admission"


def _outward_bindings(definitions: dict[str, LimiterDefinition]) -> None:
    """ADR-0061: the sealed outward operations' closed per-login budgets, plus the report-work
    and post-commit parser admissions their report assemblies already pass through."""
    from app.services import cost_admission as costs

    api = "app.api.outward"
    admit = "app.services.cost_admission."
    hour = costs.OUTWARD_HOUR_SECONDS
    for id, function, ceiling, window, chains in (
        (
            "outward.link.prepare.user",
            "admit_outward_link_prepare",
            costs.OUTWARD_LINK_PREPARE_LIMIT,
            hour,
            (
                ((f"{api}.prepare_report_link",), "report-prepare"),
                ((f"{api}.prepare_document_link", f"{api}._prepare_document_link"), "doc-prepare"),
                (
                    (f"{api}.prepare_collection_link", f"{api}._prepare_document_link"),
                    "collection-prepare",
                ),
            ),
        ),
        (
            "outward.link.activate.user",
            "admit_outward_link_activate",
            costs.OUTWARD_LINK_ACTIVATE_LIMIT,
            hour,
            (
                ((f"{api}.activate_report_link",), "report-activate"),
                ((f"{api}.activate_share_link",), "doc-activate"),
            ),
        ),
        (
            "outward.schedule.user",
            "admit_outward_schedule",
            costs.OUTWARD_SCHEDULE_LIMIT,
            hour,
            (
                ((f"{api}.prepare_schedule_run",), "run-prepare"),
                ((f"{api}.activate_schedule_run",), "run-activate"),
            ),
        ),
        (
            "outward.snapshot.user",
            "admit_outward_snapshot",
            costs.OUTWARD_SNAPSHOT_LIMIT,
            hour,
            (
                ((f"{api}.prepare_emergency_snapshot",), "snapshot-prepare"),
                ((f"{api}.activate_emergency_snapshot",), "snapshot-activate"),
            ),
        ),
        (
            "outward.upload.user",
            "admit_outward_upload",
            costs.OUTWARD_UPLOAD_LIMIT,
            hour,
            (((f"{api}.upload_outward_blob",), "upload"),),
        ),
        (
            "outward.pending.user",
            "admit_outward_pending",
            costs.OUTWARD_READ_LIMIT,
            60,
            (((f"{api}.outward_pending",), "pending"),),
        ),
        (
            "breakglass.contact_key.user",
            "admit_contact_key",
            costs.OUTWARD_READ_LIMIT,
            60,
            ((("app.api.breakglass.get_emergency_contact_key",), "contact-key"),),
        ),
    ):
        definitions[id] = LimiterDefinition(
            id,
            "user",
            ceiling,
            window,
            None,
            1.0,
            "closed",
            None,
            None,
            tuple(
                EnforcementRef(
                    admit + function,
                    kind="service-call",
                    phase="handler",
                    call_chain=(*chain, admit + function),
                    regression_node=f"{OUTWARD_NODE}[{case}]",
                )
                for chain, case in chains
            ),
        )
    assemblies = (
        ("prepare_report_link", "report-prepare", "sealed-report"),
        ("prepare_schedule_run", "run-prepare", "sealed-run"),
        ("prepare_emergency_snapshot", "snapshot-prepare", "sealed-snapshot"),
    )
    work = definitions["report.work.family"]
    definitions["report.work.family"] = replace(
        work,
        enforcement=(
            *work.enforcement,
            *(
                EnforcementRef(
                    admit + "admit_report_work",
                    kind="service-call",
                    phase="handler",
                    call_chain=(f"{api}.{handler}", admit + "admit_report_work"),
                    regression_node=f"{OUTWARD_NODE}[{case}]",
                )
                for handler, case, _ in assemblies
            ),
        ),
    )
    reserve = "app.services.parser_client.ParserClient.reserve"
    parser = definitions["parser.admission"]
    definitions["parser.admission"] = replace(
        parser,
        enforcement=(
            *parser.enforcement,
            *(
                EnforcementRef(
                    reserve,
                    kind="service-call",
                    phase="post-proof",
                    call_chain=(
                        f"{api}.{handler}",
                        "app.tasks.commit_and_run_followups",
                        "app.tasks.run_committed_followups",
                        "app.services.ai_queue.process_next_ai_job",
                        "app.services.ai_queue.run_ai_job",
                        "app.services.documents.parse_document",
                        "app.services.parser_client.extraction_reservation",
                        reserve,
                    ),
                    regression_node=(
                        f"tests/test_outward_admission_pg.py::test_sealed_postcommit_parser_admission[{case}]"
                    ),
                )
                for handler, _, case in assemblies
            ),
        ),
    )


TNO_AUTH_NODE = "tests/test_tno_opaque_auth.py::test_tno_route_admission_enforcement"


def _tno_auth_bindings(definitions: dict[str, LimiterDefinition]) -> None:
    """Closed admission bindings for the TNO v3 OPAQUE, vault-key, and recovery-escrow routes."""

    def add_ref(id: str, chain: tuple[str, ...], phase: Any) -> None:
        ref = EnforcementRef(
            chain[-1],
            kind="service-call",
            phase=phase,
            call_chain=chain,
            regression_node=TNO_AUTH_NODE,
        )
        definitions[id] = replace(definitions[id], enforcement=(*definitions[id].enforcement, ref))

    for own in ("vault_epoch", "opaque_login_finish"):
        definitions[f"auth.{own}.network"] = LimiterDefinition(
            f"auth.{own}.network",
            "network",
            *cast(tuple[int, int], AUTH_POLICIES[own].network),
            None,
            1,
            "closed",
            None,
            None,
            (),
        )
    reauth = AUTH_POLICIES["reauth"]
    for dim, budget in (("account", None), ("user", reauth.user), ("session", reauth.session)):
        definitions[f"auth.reauth.{dim}"] = LimiterDefinition(
            f"auth.reauth.{dim}",
            "capability" if dim == "session" else "user",
            budget[0] if budget else None,
            budget[1] if budget else None,
            None if budget else 5,
            1,
            "closed",
            None,
            None,
            (),
        )
    for purpose, endpoint in (
        ("vault_epoch", "app.api.opaque_auth.vault_epoch"),
        ("register", "app.api.opaque_auth.opaque_register_start"),
        ("register", "app.api.opaque_auth.opaque_register_finish"),
        # Verification on: the code step of a zero-knowledge sign-up.
        ("signup_confirm", "app.api.opaque_auth.opaque_register_finish"),
        ("recover", "app.api.opaque_auth.start_recovery_escrow"),
        ("recover", "app.api.opaque_auth.release_recovery_escrow"),
        # A new-account ceremony start, whichever invitation kind: the sign-up budget.
        ("register", "app.api.opaque_auth.opaque_invitation_start"),
        ("invitation_verify", "app.api.opaque_auth.opaque_invitation_finish"),
        ("reset_password", "app.api.opaque_auth.opaque_reset_start"),
        # The recovery-phrase authority: the account-recovery budget as well.
        ("recover", "app.api.opaque_auth.opaque_reset_start"),
        ("reset_password", "app.api.opaque_auth.opaque_reset_finish"),
    ):
        admit = (endpoint, "app.api.auth.admit_request", "app.services.ratelimit.auth_admit")
        add_ref(
            "anonymous.global",
            (
                *admit,
                "app.services.ratelimit._admit_global",
                "app.services.cost_admission.admit_anonymous",
            ),
            "pre-lookup",
        )
        add_ref(
            f"auth.{purpose}.network",
            (*admit, "app.services.ratelimit.network_guess_admit"),
            "pre-lookup",
        )
    add_ref(
        "auth.register.recipient",
        (
            "app.api.opaque_auth.opaque_register_start",
            "app.api.auth.admit_request",
            "app.services.ratelimit.auth_recipient_admit",
        ),
        "pre-lookup",
    )
    finish_admit = (
        "app.api.opaque_auth.opaque_login_finish",
        "app.services.ratelimit.auth_admit",
    )
    add_ref(
        "anonymous.global",
        (
            *finish_admit,
            "app.services.ratelimit._admit_global",
            "app.services.cost_admission.admit_anonymous",
        ),
        "pre-lookup",
    )
    add_ref(
        "auth.opaque_login_finish.network",
        (*finish_admit, "app.services.ratelimit.network_guess_admit"),
        "pre-lookup",
    )
    for login_ep in ("app.api.opaque_auth.opaque_login_start",):
        login_admit = (login_ep, "app.services.ratelimit.auth_admit")
        add_ref(
            "anonymous.global",
            (
                *login_admit,
                "app.services.ratelimit._admit_global",
                "app.services.cost_admission.admit_anonymous",
            ),
            "pre-lookup",
        )
        add_ref(
            "auth.login.network",
            (*login_admit, "app.services.ratelimit.network_guess_admit"),
            "pre-lookup",
        )
        add_ref(
            "auth.login.account",
            (*login_admit, "app.services.ratelimit._reserve_auth"),
            "pre-lookup",
        )
    for read_ep in (
        "app.api.opaque_auth.get_vault_keys",
        "app.api.units.list_member_public_keys",
        "app.api.units.get_unit_recovery_wrap",
    ):
        vk_admit = (
            read_ep,
            "app.api.auth.admit_authenticated",
            "app.services.ratelimit.auth_admit",
        )
        add_ref(
            "auth.security_read.user",
            (*vk_admit, "app.services.ratelimit._reserve_auth"),
            "post-proof",
        )
    for cred_ep in (
        "app.api.opaque_auth.configure_strict_tno",
        "app.api.units.wrap_family_key_for_member",
        "app.api.units.start_family_claim",
        "app.api.opaque_auth.opaque_change_password_finish",
    ):
        strict_admit = (
            cred_ep,
            "app.api.auth.admit_authenticated",
            "app.services.ratelimit.auth_admit",
        )
        for dim in ("account", "user", "session"):
            add_ref(
                f"auth.credential_change.{dim}",
                (*strict_admit, "app.services.ratelimit._reserve_auth"),
                "post-proof",
            )
    # A proof used only on the device is settled by its own route, admitted under the same
    # re-auth budget its start spent (a valid KE3 clears the attempt that start charged).
    for dim in ("account", "user", "session"):
        add_ref(
            f"auth.reauth.{dim}",
            (
                "app.api.opaque_auth.opaque_reauth_finish",
                "app.api.auth.admit_authenticated",
                "app.services.ratelimit.auth_admit",
                "app.services.ratelimit._reserve_auth",
            ),
            "post-proof",
        )
    # A current-credential proof is charged where it opens (KE2 is an offline guess oracle).
    for proof_purpose, proof_ep in (
        ("credential_change", "app.api.opaque_auth.opaque_change_password_start"),
        ("reauth", "app.api.opaque_auth.opaque_reauth_start"),
    ):
        for dim in ("account", "user", "session"):
            add_ref(
                f"auth.{proof_purpose}.{dim}",
                (
                    proof_ep,
                    "app.api.opaque_auth._charged_proof_start",
                    "app.api.auth.admit_authenticated",
                    "app.services.ratelimit.auth_admit",
                    "app.services.ratelimit._reserve_auth",
                ),
                "post-proof",
            )
    add_ref(
        "auth.register.recipient",
        (
            "app.api.opaque_auth.opaque_invitation_start",
            "app.services.ratelimit.auth_recipient_admit",
        ),
        "post-proof",
    )
    for invite_ep, invite_id in (
        ("app.api.opaque_auth.opaque_invitation_start", "invitation.start"),
        ("app.api.opaque_auth.opaque_invitation_finish", "invitation.verify"),
    ):
        add_ref(
            "invitation.network",
            (invite_ep, "app.services.ratelimit.network_rate_limit"),
            "pre-lookup",
        )
        add_ref(
            invite_id,
            (invite_ep, "app.services.ratelimit.invitation_attempt_limit"),
            "post-proof",
        )
        # The same call spends the invitation's inbox-mail budget for that stage.
        for mail_id in (
            ("invitation.email.start.hour", "invitation.email.start.day")
            if invite_id == "invitation.start"
            else ("invitation.email.verify.hour",)
        ):
            add_ref(
                mail_id,
                (
                    invite_ep,
                    "app.services.ratelimit.invitation_attempt_limit",
                    "app.services.ratelimit.invitation_email_limit",
                ),
                "post-proof",
            )
    # A graduation completed with an OPAQUE record does the same handover work as the
    # password ceremony: the graduation slots, the move-out work slots and the recovery-wrap
    # KDF (handed to prepare_move_out as ``recovery_kdf``; run_kdf admits it either way).
    graduation = "app.api.opaque_auth.opaque_invitation_finish"
    move_out = (graduation, "app.services.moveout.prepare_move_out")
    for slot_id in ("invitation.graduation.family", "invitation.graduation.process"):
        add_ref(
            slot_id,
            (graduation, "app.services.invitation_proof.invitation_graduation_slot"),
            "post-proof",
        )
    for work_id in ("auth.work.process", "auth.work.family"):
        add_ref(work_id, (*move_out, "app.services.ratelimit.auth_work_slot"), "post-proof")
    for kdf_id in ("kdf.process", "kdf.family"):
        add_ref(
            kdf_id,
            (
                *move_out,
                "app.security.recovery.prepare_recovery_wrap",
                "app.security.recovery._prepare_async",
                "app.services.cost_admission.run_kdf",
            ),
            "post-proof",
        )


# Executed admission for the operator UV ceremony and its notice read.
OPERATOR_CEREMONY_NODE = "tests/test_admin_issuer.py::test_ceremony_admission_precedes_lookup[{}]"
_OPERATOR_CEREMONY = (
    ("login", "app.api.admin_auth.admin_login"),
    ("factor", "app.api.admin_auth.admin_factor_complete"),
    ("enroll-options", "app.api.admin_auth.admin_enrollment_options"),
    ("enroll-complete", "app.api.admin_auth.admin_enrollment_complete"),
)


def _operator_ceremony_bindings(definitions: dict[str, LimiterDefinition]) -> None:
    """The ceremony admits through the closed admin browser budget and the anonymous
    global gate (via ``admin_auth._admit``) before any lookup; its password step runs
    the KDF under the process slot. The notice list has its own closed operator budget."""

    def ref(callable: str, chain: tuple[str, ...], phase: Any, node: str) -> EnforcementRef:
        return EnforcementRef(
            callable, kind="service-call", phase=phase, call_chain=chain, regression_node=node
        )

    network, global_refs = [], []
    for case, endpoint in _OPERATOR_CEREMONY:
        node = OPERATOR_CEREMONY_NODE.format(case)
        chain = (
            endpoint,
            "app.api.admin_auth._admit",
            "app.services.ratelimit.browser_auth_admission",
        )
        network.append(ref(chain[-1], chain, "pre-lookup", node))
        admit = "app.services.cost_admission.admit_anonymous"
        global_refs.append(ref(admit, (*chain, admit), "pre-lookup", node))
    # The closed per-network / per-account ceremony budgets (they replace
    # the fail-open admin.login.* counters).
    ceremony_refs = []
    for case, endpoint in _OPERATOR_CEREMONY:
        chain = (
            endpoint,
            "app.api.admin_auth._admit",
            "app.services.cost_admission.admit_operator_ceremony",
        )
        ceremony_refs.append(
            ref(chain[-1], chain, "pre-lookup", OPERATOR_CEREMONY_NODE.format(case))
        )
    from app.services.cost_admission import (
        OPERATOR_CEREMONY_ACCOUNT_LIMIT,
        OPERATOR_CEREMONY_NETWORK_LIMIT,
        OPERATOR_CEREMONY_WINDOW_SECONDS,
    )

    for id, source, ceiling in (
        ("admin.ceremony.network", "network", OPERATOR_CEREMONY_NETWORK_LIMIT),
        ("admin.ceremony.account", "ceremony", OPERATOR_CEREMONY_ACCOUNT_LIMIT),
    ):
        definitions[id] = LimiterDefinition(
            id,
            source,
            ceiling,
            OPERATOR_CEREMONY_WINDOW_SECONDS,
            None,
            1.0,
            "closed",
            None,
            None,
            tuple(ceremony_refs),
        )
    for id, refs in (("browser.admin.network", network), ("anonymous.global", global_refs)):
        definitions[id] = replace(
            definitions[id], enforcement=(*definitions[id].enforcement, *refs)
        )
    login_kdf = (
        "app.api.admin_auth.admin_login",
        "app.api.admin_auth._password",
        "app.services.admin_factors.prove_operator_password",
        "app.security.passwords.verify_password_async",
        "app.services.cost_admission.run_kdf",
    )
    definitions["kdf.process"] = replace(
        definitions["kdf.process"],
        enforcement=(
            *definitions["kdf.process"].enforcement,
            ref(login_kdf[-1], login_kdf, "handler", OPERATOR_CEREMONY_NODE.format("login")),
        ),
    )
    kdf_chain = (
        "app.api.admin_auth.admin_enrollment_options",
        "app.api.admin_auth._password",
        "app.services.admin_factors.prove_operator_password",
        "app.security.passwords.verify_password_async",
        "app.services.cost_admission.run_kdf",
    )
    definitions["kdf.process"] = replace(
        definitions["kdf.process"],
        enforcement=(
            *definitions["kdf.process"].enforcement,
            ref(
                kdf_chain[-1], kdf_chain, "handler", OPERATOR_CEREMONY_NODE.format("enroll-options")
            ),
        ),
    )
    # Closed per-operator budgets for step-up and the online factor reset.
    step_up_refs = tuple(
        ref(
            "app.services.cost_admission.admit_operator_step_up",
            (
                f"app.api.admin_auth.{endpoint}",
                "app.api.admin_auth._step_up_start",
                "app.services.cost_admission.admit_operator_step_up",
            ),
            "handler",
            "tests/test_admin_step_up.py::test_step_up_budget_denies_before_ceremony",
        )
        for endpoint in ("admin_step_up_options", "admin_step_up_complete")
    )
    # The operator's own passkeys share that budget; the own password has a tighter one.
    account_node = "tests/test_admin_account.py::test_passkey_budget_denies_before_effects"
    admit_step_up = "app.services.cost_admission.admit_operator_step_up"
    step_up_refs += tuple(
        ref(
            admit_step_up,
            (f"app.api.admin_auth.{endpoint}", *via, admit_step_up),
            "handler",
            account_node,
        )
        for endpoint, via in (
            ("admin_passkeys", ()),
            ("admin_passkey_options", ("app.api.admin_auth._step_up_start",)),
            ("admin_passkey_complete", ("app.api.admin_auth._step_up_start",)),
            ("admin_passkey_remove", ()),
        )
    )
    definitions["admin.step_up.user"] = LimiterDefinition(
        "admin.step_up.user", "user", 30, 60, None, 1.0, "closed", None, None, step_up_refs
    )
    from app.services.cost_admission import (
        OPERATOR_PASSWORD_CHANGE_LIMIT,
        OPERATOR_PASSWORD_CHANGE_WINDOW_SECONDS,
    )

    password_node = "tests/test_admin_account.py::test_password_change_budget_denies_before_effects"  # noqa: S105 - a test
    password_chain = (
        "app.api.admin_auth.admin_change_password",
        "app.services.cost_admission.admit_operator_password_change",
    )
    definitions["admin.password.user"] = LimiterDefinition(
        "admin.password.user",
        "user",
        OPERATOR_PASSWORD_CHANGE_LIMIT,
        OPERATOR_PASSWORD_CHANGE_WINDOW_SECONDS,
        None,
        1.0,
        "closed",
        None,
        None,
        (ref(password_chain[-1], password_chain, "handler", password_node),),
    )
    change = (password_chain[0], "app.services.admin_account.change_password")
    run_kdf = "app.services.cost_admission.run_kdf"
    definitions["kdf.process"] = replace(
        definitions["kdf.process"],
        enforcement=(
            *definitions["kdf.process"].enforcement,
            *(
                ref(run_kdf, (*change, *steps, run_kdf), "handler", password_node)
                for steps in (
                    (
                        "app.services.admin_factors.prove_operator_password",
                        "app.security.passwords.verify_password_async",
                    ),
                    ("app.security.passwords.hash_password_async",),
                )
            ),
        ),
    )
    admit_privileged = "app.services.cost_admission.admit_operator_privileged"
    definitions["admin.privileged.user"] = LimiterDefinition(
        "admin.privileged.user",
        "user",
        30,
        60,
        None,
        1.0,
        "closed",
        None,
        None,
        tuple(
            ref(admit_privileged, (f"app.api.{endpoint}", admit_privileged), "handler", node)
            for endpoint, node in (
                (
                    "admin.reset_admin_factor",
                    "tests/test_admin_step_up.py::test_factor_reset_budget_denies_before_effects",
                ),
                (
                    "admin.admin_ownerless_families",
                    "tests/test_family_owner.py::test_budget_denies_before_effects",
                ),
                (
                    "admin.admin_assign_family_owner",
                    "tests/test_family_owner.py::test_budget_denies_before_effects",
                ),
                (
                    "observability.email_in",
                    "tests/test_inbound_health.py::test_budget_denies_before_any_read",
                ),
            )
        ),
    )
    notice_chain = (
        "app.api.admin_auth.admin_security_notices",
        "app.services.cost_admission.admit_operator_notice_read",
    )
    definitions["admin.notices.user"] = LimiterDefinition(
        "admin.notices.user",
        "user",
        120,
        60,
        None,
        1.0,
        "closed",
        None,
        None,
        (
            ref(
                notice_chain[-1],
                notice_chain,
                "handler",
                "tests/test_admin_issuer.py::test_security_notice_budget_denies_before_query",
            ),
        ),
    )
    # One shared gate per role tier: each route of the security console takes its budget from the
    # gate it depends on, so the two nodes below drive every route through one binding per gate.
    from app.services.cost_admission import SECOPS_READ_LIMIT, SECOPS_RESPOND_LIMIT

    for id, ceiling, admit, node, gates in (
        (
            "admin.secops.read.user",
            SECOPS_READ_LIMIT,
            "admit_secops_read",
            "test_read_budget_denies_before_work",
            ("secops_read_gate", "secops_health_gate"),
        ),
        (
            "admin.secops.respond.user",
            SECOPS_RESPOND_LIMIT,
            "admit_secops_respond",
            "test_respond_budget_denies_before_work",
            ("secops_respond_gate", "secops_mute_gate", "secops_transition_gate"),
        ),
    ):
        admission = f"app.services.cost_admission.{admit}"
        definitions[id] = LimiterDefinition(
            id,
            "user",
            ceiling,
            60,
            None,
            1.0,
            "closed",
            None,
            None,
            tuple(
                ref(
                    admission,
                    (f"app.api.admin_secops.{gate}", admission),
                    "handler",
                    f"tests/test_secops_api.py::{node}",
                )
                for gate in gates
            ),
        )
    # The patient AI-assistant connector. Anonymous OAuth
    # routes and discovery: three separate per-network buckets before any lookup (token and
    # revoke; authorize and registration; discovery), then the global bucket only after a
    # FAILED client, code, refresh token or verifier lookup. Settings → AI assistants and the
    # consent page: one closed bucket per login.
    from app.services.cost_admission import (
        MCP_MANAGE_LIMIT,
        MCP_OAUTH_AUTHORIZE_NETWORK_LIMIT,
        MCP_OAUTH_DISCOVERY_NETWORK_LIMIT,
        MCP_OAUTH_GLOBAL_LIMIT,
        MCP_OAUTH_STATE_GLOBAL_LIMIT,
        MCP_OAUTH_TOKEN_NETWORK_LIMIT,
    )

    mcp_node = "tests/test_mcp_oauth.py::test_mcp_budgets_deny_before_work"
    failed_node = "tests/test_mcp_budgets.py::test_only_failed_lookups_spend_the_global_budget"
    state_node = "tests/test_mcp_budgets.py::test_state_budget_refuses_registration_and_authorize"
    oauth_v1 = "app.api.v1.oauth"
    discovery = "app.api.wellknown_oauth"
    # Per-network bucket id -> (ceiling, entry points, the route module's admit hop, admission).
    network_buckets = (
        (
            "mcp.oauth.token.network",
            MCP_OAUTH_TOKEN_NETWORK_LIMIT,
            tuple(f"{oauth_v1}.{name}" for name in ("token", "revoke")),
            f"{oauth_v1}.admit_token_network",
            "app.services.cost_admission.admit_mcp_oauth_token_network",
        ),
        (
            "mcp.oauth.authorize.network",
            MCP_OAUTH_AUTHORIZE_NETWORK_LIMIT,
            tuple(f"{oauth_v1}.{name}" for name in ("register_client", "authorize")),
            f"{oauth_v1}.admit_authorize_network",
            "app.services.cost_admission.admit_mcp_oauth_authorize_network",
        ),
        (
            "mcp.oauth.discovery.network",
            MCP_OAUTH_DISCOVERY_NETWORK_LIMIT,
            tuple(
                f"{discovery}.{name}"
                for name in ("protected_resource_metadata", "authorization_server_metadata")
            ),
            f"{discovery}._admitted",
            "app.services.cost_admission.admit_mcp_oauth_discovery_network",
        ),
    )
    manage = tuple(
        f"app.api.me_mcp.{name}"
        for name in (
            "mcp_overview",
            "create_mcp_token",
            "revoke_mcp_grant",
            "view_mcp_authorization",
            "decide_mcp_authorization",
        )
    )
    oauth_limiters: tuple[tuple[str, str, int, tuple[EnforcementRef, ...]], ...] = (
        *(
            (
                id,
                "network",
                ceiling,
                tuple(
                    ref(admission, (entry, hop, admission), "pre-lookup", mcp_node)
                    for entry in entries
                ),
            )
            for id, ceiling, entries, hop, admission in network_buckets
        ),
        # Charged in the handler, after a lookup failed, never on success.
        (
            "mcp.oauth.global",
            "global",
            MCP_OAUTH_GLOBAL_LIMIT,
            tuple(
                ref(
                    "app.services.cost_admission.admit_mcp_oauth_global",
                    (
                        f"{oauth_v1}.{name}",
                        f"{oauth_v1}.failed_lookup",
                        "app.services.cost_admission.admit_mcp_oauth_global",
                    ),
                    "handler",
                    failed_node,
                )
                for name in ("authorize", "token", "revoke")
            ),
        ),
        # Before the state-creating work of registration and authorize; never
        # charged by token, revoke or discovery.
        (
            "mcp.oauth.state.global",
            "global",
            MCP_OAUTH_STATE_GLOBAL_LIMIT,
            tuple(
                ref(
                    "app.services.cost_admission.admit_mcp_oauth_state_global",
                    (
                        f"{oauth_v1}.{name}",
                        f"{oauth_v1}.admit_state_global",
                        "app.services.cost_admission.admit_mcp_oauth_state_global",
                    ),
                    "handler",
                    state_node,
                )
                for name in ("register_client", "authorize")
            ),
        ),
    )
    for id, source, ceiling, bound in (
        *oauth_limiters,
        (
            "mcp.manage.user",
            "user",
            MCP_MANAGE_LIMIT,
            tuple(
                ref(
                    "app.services.cost_admission.admit_mcp_manage",
                    (endpoint, "app.services.cost_admission.admit_mcp_manage"),
                    "handler",
                    mcp_node,
                )
                for endpoint in manage
            ),
        ),
    ):
        definitions[id] = LimiterDefinition(
            id,
            cast(KeySource, source),
            ceiling,
            60,
            None,
            1.0,
            "closed",
            None,
            None,
            bound,
        )
    # The patient MCP endpoint: per network before the bearer is looked
    # up; global only after a FAILED lookup; once the token resolves, per grant (every
    # token of the connection) and then per family (every assistant), before any tool.
    from app.services.cost_admission import (
        MCP_PATIENT_FAMILY_HEAVY_LIMIT,
        MCP_PATIENT_FAMILY_LIMIT,
        MCP_PATIENT_GLOBAL_LIMIT,
        MCP_PATIENT_NETWORK_LIMIT,
        MCP_PATIENT_SEARCH_LIMIT,
        MCP_PATIENT_TOKEN_LIMIT,
    )

    patient_mcp = "app.mcp_patient.server.patient_mcp"
    patient_node = "tests/test_mcp_patient_reads.py::test_patient_budgets_deny_before_work"
    patient_search_node = "tests/test_mcp_patient_reads.py::test_search_budget_denies_before_work"
    patient_family_heavy_node = (
        "tests/test_mcp_budgets.py::test_grants_of_one_family_share_the_heavy_budget"
    )
    patient_limiters: tuple[tuple[str, str, int, tuple[str, ...], str], ...] = (
        (
            "mcp.patient.network",
            "network",
            MCP_PATIENT_NETWORK_LIMIT,
            (patient_mcp, "app.services.cost_admission.admit_mcp_patient_network"),
            "pre-lookup",
        ),
        (
            "mcp.patient.global",
            "global",
            MCP_PATIENT_GLOBAL_LIMIT,
            (patient_mcp, "app.services.cost_admission.admit_mcp_patient_global"),
            "handler",
        ),
        (
            "mcp.patient.token",
            "capability",
            MCP_PATIENT_TOKEN_LIMIT,
            (
                patient_mcp,
                "app.mcp_patient.server.resolve_patient",
                "app.services.cost_admission.admit_mcp_patient",
            ),
            "post-proof",
        ),
        (
            "mcp.patient.family",
            "family",
            MCP_PATIENT_FAMILY_LIMIT,
            (
                patient_mcp,
                "app.mcp_patient.server.resolve_patient",
                "app.services.cost_admission.admit_mcp_patient_family",
            ),
            "post-proof",
        ),
        # The search tool's own budget, charged in the tool before any read. The tool runs
        # through the MCP registry, so the route's static chain cannot reach it: the binding
        # starts at the tool and is proven by its own regression.
        (
            "mcp.patient.search",
            "capability",
            MCP_PATIENT_SEARCH_LIMIT,
            (
                "app.mcp_patient.search._search",
                "app.services.cost_admission.admit_mcp_patient_search",
            ),
            "post-proof",
        ),
        # The family-wide heavy budget beside it: search and prompt renders across every
        # grant of one family, bound at the tool like mcp.patient.search.
        (
            "mcp.patient.family.heavy",
            "family",
            MCP_PATIENT_FAMILY_HEAVY_LIMIT,
            (
                "app.mcp_patient.search._search",
                "app.services.cost_admission.admit_mcp_patient_family_heavy",
            ),
            "post-proof",
        ),
    )
    for id, source, ceiling, hops, phase in patient_limiters:
        definitions[id] = LimiterDefinition(
            id,
            cast(KeySource, source),
            ceiling,
            60,
            None,
            1.0,
            "closed",
            None,
            None,
            (
                ref(
                    hops[-1],
                    hops,
                    phase,
                    {
                        "mcp.patient.search": patient_search_node,
                        "mcp.patient.family.heavy": patient_family_heavy_node,
                    }.get(id, patient_node),
                ),
            ),
        )


# One strict real-store regression executes every capability binding below.
CAPABILITY_NODE = "tests/test_capability_policy.py::test_real_redis_capability_route_enforcement"
_CAPS = "app.api.capabilities"
_GLOBAL = ("app.services.ratelimit._admit_global", "app.services.cost_admission.admit_anonymous")
# Adapters that read the handle store only after app.services.capabilities' global gate.
_HANDLE_ADAPTERS = (
    "signin_exchange",
    "intake_meta",
    "intake_catalog",
    "intake_submit",
    "report_meta",
    "report_content",
    "report_sealed",
    "document_meta",
    "document_content",
    "document_sealed",
    "sender_confirmation",
)
_PASSWORD_ACTIONS = (
    ("intake_catalog", "intake_catalog_action", True),
    ("intake_submit", "intake_submit_action", False),
    ("report_content", "report_content_action", True),
    ("document_meta", "document_meta_action", True),
    ("document_content", "document_content_action", True),
)
_WORK_ACTIONS = (
    ("report_content", "report_content_action"),
    ("document_content", "document_content_action"),
)


def _capability_bindings(definitions: dict[str, LimiterDefinition]) -> None:
    """Exact call paths for the /capabilities adapters; no inherited debt."""

    def ref(chain: tuple[str, ...], phase: Literal["pre-lookup", "post-proof", "handler"]):
        return EnforcementRef(
            chain[-1],
            kind="service-call",
            phase=phase,
            call_chain=chain,
            regression_node=CAPABILITY_NODE,
        )

    added: dict[str, list[EnforcementRef]] = {}

    def bind(
        id: str, chain: tuple[str, ...], phase: Literal["pre-lookup", "post-proof", "handler"]
    ):
        added.setdefault(id, []).append(ref(chain, phase))

    open_chain = (f"{_CAPS}.open_capability", "app.services.capabilities.open_capability")
    bind(
        "anonymous.global",
        (*open_chain, "app.services.capabilities.admit_capability_request", *_GLOBAL),
        "pre-lookup",
    )
    bind(
        "auth.capability_open.network",
        (*open_chain, "app.services.ratelimit.network_guess_admit"),
        "pre-lookup",
    )
    for adapter in (
        *(f"{_CAPS}.{name}" for name in _HANDLE_ADAPTERS),
        *extension_capability_adapters(),
    ):
        bind(
            "anonymous.global",
            (
                adapter,
                f"{_CAPS}._reference",
                "app.services.capabilities.admit_capability_request",
                *_GLOBAL,
            ),
            "pre-lookup",
        )
    for name, purpose in (
        ("invite_preview", "invitation_lookup"),
        ("invite_accept", "email_confirm"),
        ("verify_email_confirm", "email_confirm"),
    ):
        prefix = (
            (f"{_CAPS}.{name}", f"{_CAPS}._invitation_admission")
            if name == "invite_preview"
            else (f"{_CAPS}.{name}",)
        )
        admit = (*prefix, "app.api.auth.admit_request", "app.services.ratelimit.auth_admit")
        bind("anonymous.global", (*admit, *_GLOBAL), "pre-lookup")
        bind(
            f"auth.{purpose}.network",
            (*admit, "app.services.ratelimit.network_guess_admit"),
            "pre-lookup",
        )
    bind(
        "invitation.network",
        (
            f"{_CAPS}.invite_preview",
            f"{_CAPS}._invitation_admission",
            "app.services.ratelimit.network_rate_limit",
        ),
        "pre-lookup",
    )
    attempt = (
        f"{_CAPS}.invite_accept",
        "app.api.units.accept_invitation_action",
        "app.services.ratelimit.invitation_attempt_limit",
    )
    bind("invitation.verify", attempt, "post-proof")
    bind(
        "invitation.email.verify.hour",
        (*attempt, "app.services.ratelimit.invitation_email_limit"),
        "post-proof",
    )
    reset = (f"{_CAPS}.reset_confirm", "app.services.capabilities.confirm_reset_capability")
    bind(
        "anonymous.global",
        (*reset, "app.services.password_reset.admit_reset_request", *_GLOBAL),
        "pre-lookup",
    )
    preflight = (
        *reset,
        "app.services.password_reset.confirm_reset_reference",
        "app.services.password_reset.prepare_reset_confirmation",
    )
    # A reference gone stale between the handle and the preflight spends ordinary guessing.
    bind(
        "auth.reset_password.network",
        (
            *preflight,
            "app.services.password_reset.reject_reset_proof",
            "app.services.ratelimit.network_guess_admit",
        ),
        "handler",
    )
    bind(
        "kdf.process",
        (
            *preflight,
            "app.security.passwords.hash_password_async",
            "app.services.cost_admission.run_kdf",
        ),
        "handler",
    )
    exchange = (f"{_CAPS}.signin_exchange", "app.services.auth_links.exchange_signin_link")
    bind("anonymous.global", (*exchange, *_GLOBAL), "pre-lookup")
    bind(
        "auth.owner_exchange.network",
        (*exchange, "app.services.ratelimit.network_guess_admit"),
        "pre-lookup",
    )
    for dimension in ("network", "user"):
        bind(
            f"auth.owner_exchange.protected_{dimension}",
            (*exchange, "app.services.auth_links.protected_admit"),
            "post-proof",
        )
    for name, action, released in _PASSWORD_ACTIONS:
        chain = (
            f"{_CAPS}.{name}",
            f"app.api.public.{action}",
            *(("app.api.public._gate_released",) if released else ()),
            "app.api.public._share_password_gate",
            "app.services.cost_admission.run_kdf",
        )
        for kdf_id in ("kdf.process", "kdf.family"):
            bind(kdf_id, chain, "handler")
    for name, action in _WORK_ACTIONS:
        chain = (
            f"{_CAPS}.{name}",
            f"app.api.public.{action}",
            "app.services.cost_admission.capability_work",
        )
        for work_id in ("capability.work.process", "capability.work.family"):
            bind(work_id, chain, "handler")
    definitions["auth.capability_open.network"] = LimiterDefinition(
        "auth.capability_open.network",
        "network",
        *cast(tuple[int, int], AUTH_POLICIES["capability_open"].network),
        None,
        1,
        "closed",
        None,
        None,
        (),
    )
    for work_id, source, concurrency in (
        ("capability.work.process", "process", 2),
        ("capability.work.family", "family", 1),
    ):
        definitions[work_id] = LimiterDefinition(
            work_id, source, None, None, concurrency, 1, "closed", None, None, ()
        )
    for id, refs in added.items():
        definitions[id] = replace(
            definitions[id], enforcement=(*definitions[id].enforcement, *refs)
        )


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
ConnectionPurpose = Literal["read", "mint", "revoke", "resolve", "notify"]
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


async def catalog_repair_limit(redis: Any, user_id: UUID) -> None:
    """One finite user budget for the repair action and operational status reads."""
    try:
        async with auth_store_transaction():
            result = await _auth_eval(
                redis, _AUTH_NETWORK, [f"rl:catalog.repair:{user_id}"], [60, 60000]
            )
        if (
            not isinstance(result, (list, tuple))
            or len(result) != 2
            or any(type(value) is not int for value in result)
            or result[0] not in (0, 1)
        ):
            raise ValueError("invalid admission reply")
    except Exception:
        raise security_store_unavailable() from None
    finally:
        record("catalog.repair")
    if not result[0]:
        wait = max(1, (result[1] + 999) // 1000)
        raise HTTPException(429, {"code": "rate_limited"}, headers={"Retry-After": str(wait)})
