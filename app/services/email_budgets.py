"""Atomic, shared mail admission. Only explicit self-host console uses local storage."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import time
from dataclasses import dataclass, field
from typing import Literal, cast
from uuid import uuid4

from fastapi import HTTPException
from redis.asyncio import Redis

from app.config import get_settings

MailPurpose = Literal[
    "access",
    "inbox_reset",
    "verification",
    "invitation",
    "sharing",
    "security",
    "export_notice",
    "secops",
    "takeover_alert",
    "ordinary",
]
MailOutcome = Literal["sent", "failed", "suppressed", "uncertain"]
POLICY = {
    "access": (3, 6, None, None, None),
    "inbox_reset": (3, 10, None, None, None),
    "verification": (3, 10, 10, None, None),
    "invitation": (3, 10, 10, 30, 100),
    "sharing": (10, 30, 20, 50, 200),
    "security": (10, 30, 10, None, None),
    # The owner notice of a full export: its own pool and partition, so exports a
    # co-member orders can never use up the "security" mail the sign-in and reset alerts need.
    "export_notice": (5, 10, None, None, None),
    "secops": (60, 1440, None, None, None),
    # The account-takeover rules' mail to operators. Failed sign-ins on ever new accounts keep it
    # coming, so it has its own allowance and cannot use up the "secops" digests'.
    "takeover_alert": (30, 240, None, None, None),
    "ordinary": (10, 30, 20, 50, 200),
}
PARTITIONS = {
    "ordinary": 44,
    "verification": 10,
    "access": 6,
    "inbox_reset": 10,
    "security": 30,
    "export_notice": 10,
    "secops": 1440,
    "takeover_alert": 240,
    # Invite-proof codes across every inviting family: only recipient-requested mail spends it.
    "invite_proof": 20,
}
ADMISSION_TIMEOUT_S = 1.0
EVENT_TTL_SECONDS = 86400
SEND_LEASE_SECONDS = 300  # Total send deadline, including connect/TLS/AUTH/DATA (15 s sockets).


@dataclass(frozen=True)
class MailIntent:
    purpose: MailPurpose
    to: str
    dedupe_id: str
    user_id: object | None = None
    family_id: object | None = None
    # Mail the recipient asked for themselves (an invite-proof code). Its pool is keyed per
    # sending family and it has its own per-recipient partition, outside the shared one, so mail
    # other accounts send to the same address cannot use it up and many families still
    # cannot send one address more than that partition allows.
    recipient_requested: bool = False


@dataclass
class MailReservation:
    intent: MailIntent
    used: bool = False
    state: str = "admitted"
    owner: str = field(default_factory=lambda: uuid4().hex)
    outcome: MailOutcome = "failed"
    body_started: bool = False
    retry_after: int = 0
    #: The relay permanently (5xx) refused this recipient or message; an outage is not a refusal.
    refused: bool = False


def _event_key(intent: MailIntent) -> str:
    recipient = opaque_id(intent.to.strip().casefold())
    event = opaque_id(f"{intent.purpose}:{recipient}:{intent.dedupe_id}")
    return "mail:{outbound}:event:" + event


def opaque_id(value: str) -> str:
    return hmac.new(
        get_settings().jwt_secret.get_secret_value().encode(),
        b"dossiermd/mail/v1:" + value.encode(),
        hashlib.sha256,
    ).hexdigest()


# One event hash owns admission, charging and every transport transition. TIME is
# Redis server time; owner checks fence expired or competing send attempts.
_EVENT = """
local now = tonumber(redis.call('TIME')[1])
local action = ARGV[1]
local state = redis.call('HGET', KEYS[1], 'state')
local lease = tonumber(redis.call('HGET', KEYS[1], 'lease_until') or '0')
if state == 'body' and lease <= now and action ~= 'finish' then
    state = 'uncertain'
    redis.call('HSET', KEYS[1], 'state', state)
end
if action == 'admit' then
    if state then return {state, 0} end
    local wait = 0
    local coalesce = string.gsub(KEYS[2], ':access:', ':access_mail:')
    coalesce = string.gsub(coalesce, ':inbox_reset:', ':access_mail:') .. ':coalesce'
    for i = 2, #KEYS do
        local limit = tonumber(ARGV[(i-2)*2+3])
        local seconds = tonumber(ARGV[(i-2)*2+4])
        local key = KEYS[i] .. ':' .. math.floor(now / seconds)
        if tonumber(redis.call('GET', key) or '0') >= limit then
            wait = math.max(wait, seconds - now % seconds)
        end
    end
    if ARGV[#ARGV] == '1' and redis.call('EXISTS', coalesce) == 1 then
        wait = math.max(wait, redis.call('TTL', coalesce))
    end
    if wait > 0 then return {'denied', wait} end
    for i = 2, #KEYS do
        local seconds = tonumber(ARGV[(i-2)*2+4])
        local key = KEYS[i] .. ':' .. math.floor(now / seconds)
        redis.call('INCR', key)
        redis.call('EXPIREAT', key, now + seconds - now % seconds)
    end
    redis.call('HSET', KEYS[1], 'charged', '1', 'state', 'admitted')
    redis.call('EXPIRE', KEYS[1], tonumber(ARGV[2]))
    if ARGV[#ARGV] == '1' then
        redis.call('SET', coalesce, '1', 'EX', 60)
    end
    return {'admitted', 0}
end
if not state then return {'missing', -1} end
if action == 'begin' then
    if state == 'admitted' or state == 'failed' or (state == 'sending' and lease <= now) then
        redis.call('HSET', KEYS[1], 'state', 'sending', 'owner', ARGV[2],
                   'lease_until', now + tonumber(ARGV[3]))
        if redis.call('TTL', KEYS[1]) < tonumber(ARGV[4]) then
            redis.call('EXPIRE', KEYS[1], tonumber(ARGV[4]))
        end
        return {'sending', 0}
    end
    return {state, math.max(1, lease - now)}
end
if redis.call('HGET', KEYS[1], 'owner') ~= ARGV[2] then return {state, -1} end
if action == 'body' and state == 'sending' and lease > now then
    redis.call('HSET', KEYS[1], 'state', 'body')
    return {'body', 0}
end
if action == 'finish' then
    local outcome = ARGV[3]
    if (outcome == 'failed' and (state == 'sending' or state == 'body')) or
       ((outcome == 'accepted' or outcome == 'uncertain') and state == 'body') then
        redis.call('HSET', KEYS[1], 'state', outcome)
        return {outcome, 0}
    end
end
return {state, -1}
"""


class MemoryBudgetStore:
    """Bounded process-local console equivalent; never used for network delivery."""

    def __init__(self) -> None:
        self.values: dict[str, tuple[int | dict[str, str], int]] = {}

    def evaluate(self, keys: list[str], args: list[int | str]) -> tuple[str, int]:
        now = int(time.time())
        self.values = {k: v for k, v in self.values.items() if v[1] > now}
        action = args[0]
        event, expiry = self.values.get(keys[0], ({}, 0))
        value = cast(dict[str, str], event)
        state = value.get("state", "missing")
        lease = int(value.get("lease_until", "0"))
        if state == "body" and lease <= now and action != "finish":
            state = value["state"] = "uncertain"
        if action == "admit":
            if state != "missing":
                return state, 0
            counters = [
                (
                    f"{key}:{now // int(seconds)}",
                    int(limit),
                    now + int(seconds) - now % int(seconds),
                )
                for key, limit, seconds in zip(keys[1:], args[2:-1:2], args[3:-1:2], strict=True)
            ]
            waits = [
                end - now
                for key, limit, end in counters
                if cast(int, self.values.get(key, (0, end))[0]) >= limit
            ]
            coalesce_key = (
                keys[1]
                .replace(":access:", ":access_mail:")
                .replace(":inbox_reset:", ":access_mail:")
                + ":coalesce"
            )
            if int(args[-1]) and (coalesce := self.values.get(coalesce_key)):
                waits.append(coalesce[1] - now)
            if waits:
                return "denied", max(waits)
            if len(self.values) + len(keys) + 1 > 20000:
                raise RuntimeError("console budget capacity")
            for key, _, end in counters:
                self.values[key] = (cast(int, self.values.get(key, (0, end))[0]) + 1, end)
            self.values[keys[0]] = ({"charged": "1", "state": "admitted"}, now + int(args[1]))
            if int(args[-1]):
                self.values[coalesce_key] = (1, now + 60)
            return "admitted", 0
        if state == "missing":
            return state, -1
        if action == "begin":
            if state in {"admitted", "failed"} or (state == "sending" and lease <= now):
                value.update(
                    state="sending", owner=str(args[1]), lease_until=str(now + int(args[2]))
                )
                self.values[keys[0]] = (value, max(expiry, now + int(args[3])))
                return "sending", 0
            return state, max(1, lease - now)
        if value.get("owner") != args[1]:
            return state, -1
        if action == "body" and state == "sending" and lease > now:
            value["state"] = "body"
            return "body", 0
        if action == "finish":
            outcome = str(args[2])
            if (outcome == "failed" and state in {"sending", "body"}) or (
                outcome in {"accepted", "uncertain"} and state == "body"
            ):
                value["state"] = outcome
                return outcome, 0
        return state, -1


_console_store = MemoryBudgetStore()


def _use_console_store() -> bool:
    s = get_settings()
    return s.deployment_kind == "self_hosted" and s.email_backend == "console"


async def _eval(keys: list[str], args: list[int | str]) -> tuple[str, int]:
    async with Redis.from_url(
        get_settings().redis_url, socket_connect_timeout=0.5, socket_timeout=0.5
    ) as redis:
        state, wait = await redis.eval(_EVENT, len(keys), *keys, *args)
        return state.decode(), int(wait)


async def _transition(keys: list[str], args: list[int | str]) -> tuple[str, int]:
    async with asyncio.timeout(ADMISSION_TIMEOUT_S):
        return (
            _console_store.evaluate(keys, args) if _use_console_store() else await _eval(keys, args)
        )


async def begin_email(reservation: MailReservation) -> str:
    state, wait = await _transition(
        [_event_key(reservation.intent)],
        ["begin", reservation.owner, SEND_LEASE_SECONDS, EVENT_TTL_SECONDS],
    )
    reservation.state = state
    reservation.retry_after = max(0, wait)
    return state


class MailBodyUnconfirmed(Exception):
    """The body marker may have committed; no body can be written without its reply."""


async def mark_email_body(reservation: MailReservation) -> None:
    try:
        state, result = await _transition(
            [_event_key(reservation.intent)], ["body", reservation.owner]
        )
    except Exception:
        raise MailBodyUnconfirmed() from None
    if state != "body" or result != 0:
        raise RuntimeError("mail attempt no longer owns send lease")
    reservation.body_started = True
    reservation.state = state


async def finish_email(reservation: MailReservation, outcome: str) -> None:
    state, _ = await _transition(
        [_event_key(reservation.intent)], ["finish", reservation.owner, outcome]
    )
    reservation.state = state


async def reserve_email(intent: MailIntent) -> MailReservation:
    hourly, daily, user_hourly, family_hourly, family_daily = POLICY[intent.purpose]
    recipient = opaque_id(intent.to.strip().casefold())
    # One shared recipient tag also keeps all keys in a single Redis Cluster slot.
    base = "mail:{outbound}:"
    keys = [_event_key(intent)]
    args: list[int | str] = ["admit", EVENT_TTL_SECONDS]

    def bucket(key: str, limit: int | None, seconds: int) -> None:
        if limit is not None:
            keys.append(base + key + f":{seconds}")
            args.extend((limit, seconds))

    pool = f"recipient:{recipient}:{intent.purpose}"
    if intent.recipient_requested:
        pool += f":requested:{intent.family_id}"
    bucket(pool, hourly, 3600)
    bucket(pool, daily, 86400)
    if intent.recipient_requested:
        bucket(f"partition:{recipient}:invite_proof", PARTITIONS["invite_proof"], 86400)
    else:
        # Verification codes keep their own partition: invitations, share links and other
        # ordinary mail that anyone can send to an address must not block them.
        partition = (
            intent.purpose
            if intent.purpose
            in (
                "access",
                "inbox_reset",
                "verification",
                "security",
                "export_notice",
                "secops",
                "takeover_alert",
            )
            else "ordinary"
        )
        bucket(f"partition:{recipient}:{partition}", PARTITIONS[partition], 86400)
    # User and family limits span all mail in the purpose pool, across recipients.
    if intent.user_id is not None:
        bucket(f"user:{intent.user_id}:{intent.purpose}", user_hourly, 3600)
    if intent.family_id is not None:
        bucket(f"family:{intent.family_id}:{intent.purpose}", family_hourly, 3600)
        bucket(f"family:{intent.family_id}:{intent.purpose}", family_daily, 86400)
    args.append(int(intent.purpose in ("access", "inbox_reset")))
    try:
        state, wait = await _transition(keys, args)
    except Exception:
        raise HTTPException(
            503,
            {
                "code": "mail_unavailable",
                "message": "Email is temporarily unavailable. Please try again shortly.",
            },
            headers={"Retry-After": "5"},
        ) from None
    if state == "denied":
        raise HTTPException(
            429,
            {
                "code": "mail_rate_limited",
                "message": "Email could not be sent yet. Please try again later.",
            },
            headers={"Retry-After": str(max(1, wait))},
        )
    return MailReservation(intent, state=state)
