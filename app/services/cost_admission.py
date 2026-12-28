"""Fail-closed resource admission primitives.

Auth admission MUST apply the verified per-network limit (60/minute) BEFORE
admit_anonymous: one network must be refused before spending global admissions.
Then admit_anonymous precedes lookup/KDF and run_kdf bounds actual thread work.
Known-family calls must run outside held user/family/crypto SQL locks; later
adopters must test their domain lock order and refuse new work on store loss.
The dedicated family lease is not the domain family crypto lock.
"""

from __future__ import annotations

import asyncio
import contextvars
import functools
import threading
from collections.abc import AsyncIterator, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, suppress
from typing import Any, Protocol
from uuid import UUID

import anyio
import anyio.lowlevel
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession, AsyncTransaction

from app.services.admission_observer import record

ANONYMOUS_KEY = "rl:anonymous:global:v1"
ANONYMOUS_LIMIT = 120
ANONYMOUS_WINDOW_MS = 1000
STORE_DEADLINE_SECONDS = 1.0


def family_kdf_engine(session: AsyncSession) -> AsyncEngine | None:
    """Use a separate PG connection for the lease, including connection-bound sessions."""
    bind = session.bind
    engine = bind.engine if isinstance(bind, AsyncConnection) else bind
    return engine if engine is not None and engine.dialect.name == "postgresql" else None


# One key, server time, one transaction. Counters never exceed the cap and a lost
# reply cannot strand a newly admitted window without its first-window expiry.
_ANONYMOUS_ADMIT = """
local clock = redis.call('TIME')
local now = tonumber(clock[1])*1000 + math.floor(tonumber(clock[2])/1000)
local started = tonumber(redis.call('HGET', KEYS[1], 'started'))
if not started or now-started >= tonumber(ARGV[2]) then
    redis.call('HSET', KEYS[1], 'started', now, 'count', 1)
    redis.call('PEXPIRE', KEYS[1], ARGV[2])
    return 1
end
local count = tonumber(redis.call('HGET', KEYS[1], 'count'))
if count >= tonumber(ARGV[1]) then return 0 end
redis.call('HINCRBY', KEYS[1], 'count', 1)
return 1
"""


class RedisScriptClient(Protocol):
    async def eval(self, script: str, numkeys: int, *keys_and_args: str | int) -> object: ...


def _unavailable() -> HTTPException:
    return HTTPException(
        503,
        {
            "code": "security_store_unavailable",
            "message": "Sign-in checks are temporarily unavailable. Try again in 5 seconds.",
        },
        headers={"Retry-After": "5"},
    )


def _busy(*, kdf: bool = False) -> HTTPException:
    return HTTPException(
        503,
        {
            "code": "kdf_busy" if kdf else "resource_busy",
            "message": (
                "Security checks are busy. Try again in 1 second."
                if kdf
                else "Sign-in checks are busy. Try again in 1 second."
            ),
        },
        headers={"Retry-After": "1"},
    )


async def admit_anonymous(redis: RedisScriptClient | None) -> None:
    if redis is None:
        record("anonymous.global")
        raise _unavailable()
    try:
        async with asyncio.timeout(STORE_DEADLINE_SECONDS):
            admitted = await redis.eval(
                _ANONYMOUS_ADMIT, 1, ANONYMOUS_KEY, ANONYMOUS_LIMIT, ANONYMOUS_WINDOW_MS
            )
        if type(admitted) is not int or admitted not in (0, 1):
            raise ValueError("Invalid admission reply")
    except Exception:
        record("anonymous.global")
        raise _unavailable() from None
    record("anonymous.global")
    if admitted == 0:
        raise _busy()


RECORD_DOCUMENT_LINKS_STORE_DEADLINE_SECONDS = 1.0


async def _admit_closed(
    redis: RedisScriptClient | None,
    *,
    key: str,
    limiter_id: str,
    limit: int,
    unavailable: str,
    window_seconds: int = 60,
) -> None:
    """One closed budget (``limit`` per ``window_seconds``, a minute unless stated), run after
    authorization and before the route's own work. The key holds only a family, login or
    operator UUID. A missing, failing, stalled or malformed store refuses (503)."""
    try:
        async with asyncio.timeout(RECORD_DOCUMENT_LINKS_STORE_DEADLINE_SECONDS):
            if redis is None:
                raise ConnectionError
            admitted = await redis.eval(_ANONYMOUS_ADMIT, 1, key, limit, window_seconds * 1000)
        if type(admitted) is not int or admitted not in (0, 1):
            raise ValueError
    except Exception:
        record(limiter_id)
        raise HTTPException(
            503,
            {"code": "security_store_unavailable", "message": unavailable},
            headers={"Retry-After": "5"},
        ) from None
    record(limiter_id)
    if admitted == 0:
        raise HTTPException(
            429,
            "Too many attempts. Please wait a moment and try again.",
            headers={"Retry-After": str(window_seconds)},
        )


async def admit_record_document_links(redis: RedisScriptClient | None, family_id: UUID) -> None:
    """The combined record → documents read, before the source-record load."""
    await _admit_closed(
        redis,
        key=f"rl:record-document-links:family:{family_id}",
        limiter_id="record-links.family",
        limit=120,
        unavailable="Linked documents are temporarily unavailable. Try again.",
    )


async def admit_latest_measurements(redis: RedisScriptClient | None, family_id: UUID) -> None:
    """The newest reading per series, before any member lookup or decrypt."""
    await _admit_closed(
        redis,
        key=f"rl:measurements-latest:family:{family_id}",
        limiter_id="measurements.latest.family",
        limit=120,
        unavailable="Latest readings are temporarily unavailable. Try again.",
    )


async def admit_measurement_index(redis: RedisScriptClient | None, family_id: UUID) -> None:
    """A person's series and their newest readings, before any member lookup or decrypt."""
    await _admit_closed(
        redis,
        key=f"rl:measurements-index:family:{family_id}",
        limiter_id="measurements.index.family",
        limit=120,
        unavailable="Readings are temporarily unavailable. Try again.",
    )


async def admit_export_download(redis: RedisScriptClient | None, family_id: UUID) -> None:
    """A finished export's download opens the sealed artifact (one decrypt of the whole file):
    one closed per-family budget, after authority and the step-up receipt, before any bytes."""
    await _admit_closed(
        redis,
        key=f"rl:export-download:family:{family_id}",
        limiter_id="export.download.family",
        limit=120,
        unavailable="Downloads are temporarily unavailable. Try again.",
    )


async def admit_supply_stock(redis: RedisScriptClient | None, family_id: UUID) -> None:
    """A medication's stock history read, refill/count or entry removal: one per-family budget
    for the three, before the item lookup or any decrypt."""
    await _admit_closed(
        redis,
        key=f"rl:supply-stock:family:{family_id}",
        limiter_id="supply.stock.family",
        limit=120,
        unavailable="Supply changes are temporarily unavailable. Try again.",
    )


async def admit_journal_words(redis: RedisScriptClient | None, family_id: UUID) -> None:
    """One batch of an author's journal words saved in their other form, charged before the
    access check or any decrypt. The apps send a long journal as many batches in a row."""
    await _admit_closed(
        redis,
        key=f"rl:journal-words:family:{family_id}",
        limiter_id="journal.words.family",
        limit=120,
        unavailable="Journal changes are temporarily unavailable. Try again.",
    )


# One report review preview or reviewed reassembly decrypts a whole selected report.
REPORT_WORK_FAMILY_LIMIT = 30


async def admit_report_work(redis: RedisScriptClient | None, family_id: UUID) -> None:
    """The report-work adapter: one closed per-family budget charged before any
    lookup by every authenticated assembly that a review needs — the preview, a reviewed
    link mint's reassembly and a template review. Store loss refuses (503), never fails open."""
    await _admit_closed(
        redis,
        key=f"rl:report-work:family:{family_id}",
        limiter_id="report.work.family",
        limit=REPORT_WORK_FAMILY_LIMIT,
        unavailable="Report review is temporarily unavailable. Try again.",
    )


# Making a graduation link first unseals every entry the family stored without its keys.
GRADUATION_INVITE_FAMILY_LIMIT = 10


async def admit_graduation_invite(redis: RedisScriptClient | None, family_id: UUID) -> None:
    """One closed per-family budget, charged before the sharing proof is spent."""
    await _admit_closed(
        redis,
        key=f"rl:graduation-invite:family:{family_id}",
        limiter_id="graduation.invite.family",
        limit=GRADUATION_INVITE_FAMILY_LIMIT,
        unavailable="Invitations are temporarily unavailable. Try again.",
    )


# ADR-0061 device-sealed outward sharing: closed per-login budgets, charged after the
# caller's authority check and before any lookup, assembly, lock or body read. A store
# outage refuses (503); the pending/contact-key reads are cheap per-minute budgets.
OUTWARD_LINK_PREPARE_LIMIT = 30
OUTWARD_LINK_ACTIVATE_LIMIT = 30
OUTWARD_SCHEDULE_LIMIT = 60
OUTWARD_SNAPSHOT_LIMIT = 30
OUTWARD_UPLOAD_LIMIT = 60
OUTWARD_READ_LIMIT = 120
OUTWARD_HOUR_SECONDS = 3600
_OUTWARD_UNAVAILABLE = "Sharing is temporarily unavailable. Try again."


async def admit_outward_link_prepare(redis: RedisScriptClient | None, user_id: UUID) -> None:
    """A sealed doctor, document or collection link prepare (the legacy link mint's twin)."""
    await _admit_closed(
        redis,
        key=f"rl:outward-link-prepare:user:{user_id}",
        limiter_id="outward.link.prepare.user",
        limit=OUTWARD_LINK_PREPARE_LIMIT,
        unavailable=_OUTWARD_UNAVAILABLE,
        window_seconds=OUTWARD_HOUR_SECONDS,
    )


async def admit_outward_link_activate(redis: RedisScriptClient | None, user_id: UUID) -> None:
    """Turning an uploaded sealed link copy into a link, before the link row is read."""
    await _admit_closed(
        redis,
        key=f"rl:outward-link-activate:user:{user_id}",
        limiter_id="outward.link.activate.user",
        limit=OUTWARD_LINK_ACTIVATE_LIMIT,
        unavailable=_OUTWARD_UNAVAILABLE,
        window_seconds=OUTWARD_HOUR_SECONDS,
    )


async def admit_outward_schedule(redis: RedisScriptClient | None, user_id: UUID) -> None:
    """A scheduled run's prepare or activate (one budget for the pair)."""
    await _admit_closed(
        redis,
        key=f"rl:outward-schedule:user:{user_id}",
        limiter_id="outward.schedule.user",
        limit=OUTWARD_SCHEDULE_LIMIT,
        unavailable=_OUTWARD_UNAVAILABLE,
        window_seconds=OUTWARD_HOUR_SECONDS,
    )


async def admit_outward_snapshot(redis: RedisScriptClient | None, user_id: UUID) -> None:
    """An emergency snapshot's prepare or activate (one budget for the pair)."""
    await _admit_closed(
        redis,
        key=f"rl:outward-snapshot:user:{user_id}",
        limiter_id="outward.snapshot.user",
        limit=OUTWARD_SNAPSHOT_LIMIT,
        unavailable=_OUTWARD_UNAVAILABLE,
        window_seconds=OUTWARD_HOUR_SECONDS,
    )


async def admit_outward_upload(redis: RedisScriptClient | None, user_id: UUID) -> None:
    """A sealed envelope upload, before the reservation lookup or any body byte is read."""
    await _admit_closed(
        redis,
        key=f"rl:outward-upload:user:{user_id}",
        limiter_id="outward.upload.user",
        limit=OUTWARD_UPLOAD_LIMIT,
        unavailable=_OUTWARD_UNAVAILABLE,
        window_seconds=OUTWARD_HOUR_SECONDS,
    )


async def admit_outward_pending(redis: RedisScriptClient | None, user_id: UUID) -> None:
    """The devices' pending-work poll, a cheap per-login read."""
    await _admit_closed(
        redis,
        key=f"rl:outward-pending:user:{user_id}",
        limiter_id="outward.pending.user",
        limit=OUTWARD_READ_LIMIT,
        unavailable=_OUTWARD_UNAVAILABLE,
    )


async def admit_contact_key(redis: RedisScriptClient | None, user_id: UUID) -> None:
    """An emergency contact's vault public key (one authenticity check), a cheap read."""
    await _admit_closed(
        redis,
        key=f"rl:breakglass-contact-key:user:{user_id}",
        limiter_id="breakglass.contact_key.user",
        limit=OUTWARD_READ_LIMIT,
        unavailable="Emergency access is temporarily unavailable. Try again.",
    )


async def admit_intake_detail(redis: RedisScriptClient | None, family_id: UUID) -> None:
    """One questionnaire's answers (one decrypt), after the member+ authority check
    and before the row or its ciphertext is read."""
    await _admit_closed(
        redis,
        key=f"rl:intake-detail:family:{family_id}",
        limiter_id="intake.detail.family",
        limit=120,
        unavailable="Questionnaire answers are temporarily unavailable. Try again.",
    )


# An Inbox attachment download re-splits the whole stored email in a parser child.
INBOX_PART_USER_LIMIT = 30
INBOX_PART_FAMILY_LIMIT = 60


async def admit_inbox_part(redis: RedisScriptClient | None, family_id: UUID, user_id: UUID) -> None:
    """Closed per-login (30/minute) and per-family (60/minute) budgets for opening an Inbox
    attachment or reading an email again, after authorization and before any decrypt or split.
    The shared demo login is one login, so every demo visitor shares its budget."""
    await _admit_closed(
        redis,
        key=f"rl:inbox-part:user:{user_id}",
        limiter_id="inbox.part.user",
        limit=INBOX_PART_USER_LIMIT,
        unavailable="Your Inbox is temporarily unavailable. Try again.",
    )
    await _admit_closed(
        redis,
        key=f"rl:inbox-part:family:{family_id}",
        limiter_id="inbox.part.family",
        limit=INBOX_PART_FAMILY_LIMIT,
        unavailable="Your Inbox is temporarily unavailable. Try again.",
    )


# The operator ceremony ceilings (per 300 s), used by every ceremony route and by
# the limiter registry's admin.ceremony.* definitions, so they can never drift apart.
OPERATOR_CEREMONY_NETWORK_LIMIT = 20
OPERATOR_CEREMONY_ACCOUNT_LIMIT = 10
OPERATOR_CEREMONY_WINDOW_SECONDS = 300


async def admit_operator_ceremony(
    redis: RedisScriptClient | None,
    *,
    purpose: str,
    network: str | None,
    account: str,
) -> None:
    """The closed per-network and per-account budgets (300 s windows) of the
    operator sign-in/enrollment ceremonies, replacing the fail-open login counters. Keys
    hold only a network bucket and an HMAC of the account/challenge identifier. A missing,
    failing or malformed store refuses (503); an exhausted budget is 429."""
    from app.services.ratelimit import auth_key

    account_key = f"rl:admin-ceremony:{purpose}:account:" + auth_key(f"operator-{purpose}", account)
    budgets = [("admin.ceremony.account", account_key, OPERATOR_CEREMONY_ACCOUNT_LIMIT)]
    if network is not None:
        network_key = f"rl:admin-ceremony:{purpose}:network:{network}"
        budgets.insert(0, ("admin.ceremony.network", network_key, OPERATOR_CEREMONY_NETWORK_LIMIT))
    for limiter_id, key, limit in budgets:
        try:
            async with asyncio.timeout(RECORD_DOCUMENT_LINKS_STORE_DEADLINE_SECONDS):
                if redis is None:
                    raise ConnectionError
                admitted = await redis.eval(
                    _ANONYMOUS_ADMIT, 1, key, limit, OPERATOR_CEREMONY_WINDOW_SECONDS * 1000
                )
            if type(admitted) is not int or admitted not in (0, 1):
                raise ValueError
        except Exception:
            record(limiter_id)
            raise HTTPException(
                503,
                {
                    "code": "security_store_unavailable",
                    "message": "Operator sign-in is temporarily unavailable. Try again.",
                },
                headers={"Retry-After": "5"},
            ) from None
        record(limiter_id)
        if admitted == 0:
            raise HTTPException(
                429,
                "Too many attempts. Please wait a moment and try again.",
                headers={"Retry-After": "300"},
            )


async def admit_operator_notice_read(redis: RedisScriptClient | None, admin_id: UUID) -> None:
    """Closed per-operator budget (120/minute) for the own security-notice list; runs after
    the session-bound operator is authenticated and before any notice query."""
    await _admit_closed(
        redis,
        key=f"rl:admin-notices:admin:{admin_id}",
        limiter_id="admin.notices.user",
        limit=120,
        unavailable="Security notices are temporarily unavailable. Try again.",
    )


async def admit_operator_step_up(redis: RedisScriptClient | None, admin_id: UUID) -> None:
    """Closed per-operator budget (30/minute) for step-up options and completion and for
    the operator's own passkeys; runs after authentication and before any context, challenge
    or verifier work."""
    await _admit_closed(
        redis,
        key=f"rl:admin-step-up:admin:{admin_id}",
        limiter_id="admin.step_up.user",
        limit=30,
        unavailable="Passkey confirmation is temporarily unavailable. Try again.",
    )


# Each attempt at the operator's own current password, per 300 s: used by the limiter registry too.
OPERATOR_PASSWORD_CHANGE_LIMIT = 5
OPERATOR_PASSWORD_CHANGE_WINDOW_SECONDS = 300


async def admit_operator_password_change(redis: RedisScriptClient | None, admin_id: UUID) -> None:
    """Closed per-operator budget for changing the own password; runs after authentication and
    before the policy check, the receipt and any KDF work."""
    await _admit_closed(
        redis,
        key=f"rl:admin-password:admin:{admin_id}",
        limiter_id="admin.password.user",
        limit=OPERATOR_PASSWORD_CHANGE_LIMIT,
        window_seconds=OPERATOR_PASSWORD_CHANGE_WINDOW_SECONDS,
        unavailable="Password changes are temporarily unavailable. Try again.",
    )


# Each password sent with a phone's signature (ADR-0084), per 300 s.
OPERATOR_PHONE_PASSWORD_LIMIT = 10
OPERATOR_PHONE_PASSWORD_WINDOW_SECONDS = 300


async def admit_operator_phone_password(redis: RedisScriptClient | None, admin_id: UUID) -> None:
    """Closed per-operator budget for the password beside a phone's verified signature, so a
    stolen, unlocked phone can't be used to guess it; runs before the KDF work."""
    await _admit_closed(
        redis,
        key=f"rl:admin-phone-password:admin:{admin_id}",
        limiter_id="admin.phone_password.user",
        limit=OPERATOR_PHONE_PASSWORD_LIMIT,
        window_seconds=OPERATOR_PHONE_PASSWORD_WINDOW_SECONDS,
        unavailable="Password checks are temporarily unavailable. Try again.",
    )


async def admit_operator_privileged(redis: RedisScriptClient | None, admin_id: UUID) -> None:
    """Closed per-operator budget (30/minute) for a super_admin's privileged actions (the
    online factor reset, and finding and rescuing families without an owner) and for any
    operator's read of Email-in health, which may probe the malware scanner; runs after
    authentication, before any lock or effect."""
    await _admit_closed(
        redis,
        key=f"rl:admin-privileged:admin:{admin_id}",
        limiter_id="admin.privileged.user",
        limit=30,
        unavailable="This is temporarily unavailable. Try again.",
    )


# The security console's per-minute ceilings, shared with the limiter registry's admin.secops.*
# definitions, so what is enforced is what is reviewed.
SECOPS_READ_LIMIT = 120
SECOPS_RESPOND_LIMIT = 30


async def admit_secops_read(redis: RedisScriptClient | None, admin_id: UUID) -> None:
    """Closed per-operator budget (120/minute) for the security console's reads; runs after the
    role check and before any query."""
    await _admit_closed(
        redis,
        key=f"rl:admin-secops-read:admin:{admin_id}",
        limiter_id="admin.secops.read.user",
        limit=SECOPS_READ_LIMIT,
        unavailable="The security console is temporarily unavailable. Try again.",
    )


async def admit_secops_respond(redis: RedisScriptClient | None, admin_id: UUID) -> None:
    """Closed per-operator budget (30/minute) for security actions; runs after the role check
    and before any lock, receipt or effect."""
    await _admit_closed(
        redis,
        key=f"rl:admin-secops-respond:admin:{admin_id}",
        limiter_id="admin.secops.respond.user",
        limit=SECOPS_RESPOND_LIMIT,
        unavailable="Security actions are temporarily unavailable. Try again.",
    )


# The patient AI-assistant connector's anonymous OAuth surface.
# Three separate per-network buckets, each before any lookup, so one kind of traffic
# cannot starve another (discovery or sign-ins never use up refresh): token and revoke, sized
# for a hosted assistant's shared egress; authorize and registration; discovery. The global
# bucket counts only FAILED lookups (an unknown client, code, refresh token or verifier), so a
# flood of guesses from many networks never refuses a working credential.
MCP_OAUTH_TOKEN_NETWORK_LIMIT = 600
MCP_OAUTH_AUTHORIZE_NETWORK_LIMIT = 60
MCP_OAUTH_DISCOVERY_NETWORK_LIMIT = 120
MCP_OAUTH_GLOBAL_LIMIT = 600
_MCP_UNAVAILABLE = "AI assistant connections are temporarily unavailable. Try again."


async def admit_mcp_oauth_token_network(
    redis: RedisScriptClient | None, network: str | None
) -> None:
    """Closed per-network budget (600/minute) on the OAuth token and revoke endpoints, before
    any lookup. Requests with no verified address share one bucket."""
    await _admit_closed(
        redis,
        key=f"rl:mcp-oauth:token:{network or 'unverified'}",
        limiter_id="mcp.oauth.token.network",
        limit=MCP_OAUTH_TOKEN_NETWORK_LIMIT,
        unavailable=_MCP_UNAVAILABLE,
    )


async def admit_mcp_oauth_authorize_network(
    redis: RedisScriptClient | None, network: str | None
) -> None:
    """Closed per-network budget (60/minute) on OAuth authorize and dynamic registration,
    before any lookup. Requests with no verified address share one bucket."""
    await _admit_closed(
        redis,
        key=f"rl:mcp-oauth:authorize:{network or 'unverified'}",
        limiter_id="mcp.oauth.authorize.network",
        limit=MCP_OAUTH_AUTHORIZE_NETWORK_LIMIT,
        unavailable=_MCP_UNAVAILABLE,
    )


async def admit_mcp_oauth_discovery_network(
    redis: RedisScriptClient | None, network: str | None
) -> None:
    """Closed per-network budget (120/minute) on the OAuth discovery documents, before the
    flag read. Requests with no verified address share one bucket."""
    await _admit_closed(
        redis,
        key=f"rl:mcp-oauth:discovery:{network or 'unverified'}",
        limiter_id="mcp.oauth.discovery.network",
        limit=MCP_OAUTH_DISCOVERY_NETWORK_LIMIT,
        unavailable=_MCP_UNAVAILABLE,
    )


# The anonymous paths that create state or do server-side work (a registration's
# ``mcp_clients`` row; an authorize's CIMD fetch and parked consent) keep an instance-wide
# ceiling, charged BEFORE that work. Its own bucket, never the failure-only global one, so it
# can never starve refresh. 600/minute is ten full authorize networks' worth, far above any
# human-paced consent rate (one per connection), while it bounds the rows and fetches many
# networks together can cause: at most 36,000 clients or parked requests an hour.
MCP_OAUTH_STATE_GLOBAL_LIMIT = 600


async def admit_mcp_oauth_state_global(redis: RedisScriptClient | None) -> None:
    """Closed global budget (600/minute) on dynamic registration and authorize, charged before
    a client row is created, a client metadata document is fetched or a consent is parked. Never
    charged by token, revoke or discovery."""
    await _admit_closed(
        redis,
        key="rl:mcp-oauth:state",
        limiter_id="mcp.oauth.state.global",
        limit=MCP_OAUTH_STATE_GLOBAL_LIMIT,
        unavailable=_MCP_UNAVAILABLE,
    )


async def admit_mcp_oauth_global(redis: RedisScriptClient | None) -> None:
    """Closed global budget (600/minute) charged only after a FAILED client, code, refresh
    token or verifier lookup, never on success: it bounds probing from many
    networks together without letting that probing refuse a working assistant."""
    await _admit_closed(
        redis,
        key="rl:mcp-oauth:global",
        limiter_id="mcp.oauth.global",
        limit=MCP_OAUTH_GLOBAL_LIMIT,
        unavailable=_MCP_UNAVAILABLE,
    )


# Settings → AI assistants and the consent page, per signed-in login.
MCP_MANAGE_LIMIT = 60


async def admit_mcp_manage(redis: RedisScriptClient | None, user_id: UUID) -> None:
    """Closed per-login budget (60/minute) on the connector's management and consent routes,
    after the session resolves and before any lookup or write."""
    await _admit_closed(
        redis,
        key=f"rl:mcp-manage:user:{user_id}",
        limiter_id="mcp.manage.user",
        limit=MCP_MANAGE_LIMIT,
        unavailable=_MCP_UNAVAILABLE,
    )


# The patient MCP endpoint (POST /api/v1/mcp). Per network before the
# bearer is looked up; one global bucket charged only when the lookup FAILS, so unknown
# tokens are bounded without a flood of them refusing real ones; then per grant once the token
# resolves (one budget for every token of a connection), then per family across every
# assistant, before any tool. Hosted assistants call from a few shared networks for all
# of their users, so the network ceiling is wider than the operator agent's.
MCP_PATIENT_NETWORK_LIMIT = 600
MCP_PATIENT_GLOBAL_LIMIT = 6000
MCP_PATIENT_TOKEN_LIMIT = 120
# search reads and decrypts several areas at once, so it has its own tighter budget.
MCP_PATIENT_SEARCH_LIMIT = 20
# Every assistant call into one family, and the heavy calls among them: a prompt render
# opens the family key up to ~16 times and a search 3+, so calls alone don't bound unwraps.
# Worst case ≈ 250 + 15 × 16 = 490 unwraps a minute, under the family's 600/minute KMS pool
# (kms/budgets.py), so the family's own apps keep room.
MCP_PATIENT_FAMILY_LIMIT = 250
MCP_PATIENT_FAMILY_HEAVY_LIMIT = 15


async def admit_mcp_patient_network(redis: RedisScriptClient | None, network: str | None) -> None:
    """Closed per-network budget (600/minute) on the patient MCP endpoint, before the bearer
    is looked up. Requests with no verified address share one bucket."""
    await _admit_closed(
        redis,
        key=f"rl:mcp-patient:network:{network or 'unverified'}",
        limiter_id="mcp.patient.network",
        limit=MCP_PATIENT_NETWORK_LIMIT,
        unavailable=_MCP_UNAVAILABLE,
    )


async def admit_mcp_patient_global(redis: RedisScriptClient | None) -> None:
    """Closed global budget (6000/minute) charged only after a bearer lookup FAILED, never for a
    token that resolves, so many networks together cannot drive failed
    lookups without bound and still cannot refuse a working token."""
    await _admit_closed(
        redis,
        key="rl:mcp-patient:global",
        limiter_id="mcp.patient.global",
        limit=MCP_PATIENT_GLOBAL_LIMIT,
        unavailable=_MCP_UNAVAILABLE,
    )


async def admit_mcp_patient(redis: RedisScriptClient | None, grant_id: UUID) -> None:
    """Closed per-grant budget (120/minute) once a connector or access token resolves, before
    any tool runs. Keyed on the grant, so every token a connection holds or
    refreshes into shares one bucket. The key holds only the grant's UUID."""
    await _admit_closed(
        redis,
        key=f"rl:mcp-patient:grant:{grant_id}",
        limiter_id="mcp.patient.token",
        limit=MCP_PATIENT_TOKEN_LIMIT,
        unavailable=_MCP_UNAVAILABLE,
    )


async def admit_mcp_patient_family(redis: RedisScriptClient | None, family_id: UUID) -> None:
    """Closed per-family budget (250/minute) across every assistant connection into one
    family, after the token resolves and before any tool runs. The key holds only
    the family's UUID."""
    await _admit_closed(
        redis,
        key=f"rl:mcp-patient:family:{family_id}",
        limiter_id="mcp.patient.family",
        limit=MCP_PATIENT_FAMILY_LIMIT,
        unavailable=_MCP_UNAVAILABLE,
    )


async def admit_mcp_patient_family_heavy(redis: RedisScriptClient | None, family_id: UUID) -> None:
    """Closed per-family budget (15/minute) on ``search`` and prompt renders across
    every assistant connection into one family, charged beside the per-grant heavy budget and
    before any read or decrypt. The key holds only the family's UUID."""
    await _admit_closed(
        redis,
        key=f"rl:mcp-patient:family-heavy:{family_id}",
        limiter_id="mcp.patient.family.heavy",
        limit=MCP_PATIENT_FAMILY_HEAVY_LIMIT,
        unavailable=_MCP_UNAVAILABLE,
    )


async def admit_mcp_patient_search(redis: RedisScriptClient | None, grant_id: UUID) -> None:
    """Closed per-grant budget (20/minute) on the patient connector's ``search`` tool and
    prompt renders, charged before they read or decrypt anything, in addition to the per-grant
    request budget. Keyed on the grant, like it."""
    await _admit_closed(
        redis,
        key=f"rl:mcp-patient:search:{grant_id}",
        limiter_id="mcp.patient.search",
        limit=MCP_PATIENT_SEARCH_LIMIT,
        unavailable=_MCP_UNAVAILABLE,
    )


_PROCESS_SLOTS = threading.BoundedSemaphore(2)
_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="security-kdf")
_OWNED_TASKS: set[asyncio.Task[Any]] = set()


def _finished(task: asyncio.Task[Any]) -> None:
    _OWNED_TASKS.discard(task)
    if not task.cancelled():
        task.exception()  # Observe failures even after the HTTP awaiter has left.


async def _thread_work[T](operation: Callable[[], T]) -> T:
    future = asyncio.get_running_loop().run_in_executor(_EXECUTOR, operation)
    # Caller cancellation never reaches this task. Even explicit shutdown
    # cancellation cannot release a lease while its Python thread is still live.
    # asyncio.wait never cancels what it waits on and, unlike asyncio.shield on
    # Python 3.14, never reports the future's exception after a cancelled await.
    while True:
        try:
            await asyncio.wait({future})
        except asyncio.CancelledError:
            if not future.done():
                continue
        return future.result()


async def thread_work_to_completion[T](
    operation: Callable[[], T], *, on_late_result: Callable[[T], object] | None = None
) -> T:
    """Blocking work (decrypt, decompress, blob reads) in the default executor, for callers
    that hold a work bound such as ``capability_work``. Unlike ``asyncio.to_thread``, a
    cancelled caller does not leave while its thread still runs: it waits for the thread to
    end and THEN re-raises the cancellation, so a bound is released only after the actual
    work stops and the caller never goes on to apply or commit anything. A result that
    arrives after cancellation won is handed to ``on_late_result`` (close a file or a
    pooled body) instead of being dropped unreleased."""
    context = contextvars.copy_context()
    future = asyncio.get_running_loop().run_in_executor(
        None, functools.partial(context.run, operation)
    )
    cancelled: asyncio.CancelledError | None = None
    while True:
        try:
            # Shielded: an anyio cancel scope (the request's middleware task group)
            # re-delivers its cancellation every loop tick, which would spin this wait.
            with anyio.CancelScope(shield=True):
                await asyncio.wait({future})
        except asyncio.CancelledError as exc:
            # A native task.cancel() still reaches a shielded scope; keep waiting.
            cancelled = exc
            if not future.done():
                continue
        break
    try:
        if cancelled is not None:
            raise cancelled
        # An anyio scope cancelled while shielded is observed here, after the work ended.
        await anyio.lowlevel.checkpoint_if_cancelled()
    except BaseException:
        if not future.cancelled() and future.exception() is None and on_late_result:
            with suppress(Exception):
                on_late_result(future.result())
        raise
    return future.result()


async def _release_lease(
    connection: AsyncConnection,
    transaction: AsyncTransaction | None,
) -> None:
    try:
        async with asyncio.timeout(STORE_DEADLINE_SECONDS):
            if transaction is not None:
                await transaction.rollback()
            await connection.close()
    except Exception:
        # Discard the connection rather than returning an unconfirmed lease to
        # the pool. SQLAlchemy terminates a failed asyncpg connection on invalidate.
        try:
            async with asyncio.timeout(STORE_DEADLINE_SECONDS):
                await connection.invalidate()
                await connection.close()
        except Exception:
            raise _unavailable() from None
        raise _unavailable() from None


class _KdfReservation:
    """One process slot, released exactly once: by the owned body's ``finally`` or, when the
    owned task was cancelled before its body ever ran, by its done callback."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._held = False
        self._finished = False

    def acquire(self) -> bool:
        with self._guard:
            if self._finished or self._held:
                return False
            self._held = _PROCESS_SLOTS.acquire(blocking=False)
            return self._held

    def release(self) -> None:
        with self._guard:
            self._finished = True
            if self._held:
                self._held = False
                _PROCESS_SLOTS.release()


async def _owned_kdf[T](
    operation: Callable[[], T],
    family_id: UUID | None,
    engine: AsyncEngine | None,
    reservation: _KdfReservation,
) -> T:
    connection = None
    transaction = None
    try:
        # The distributed family lease BEFORE the local slot, so a flood of one
        # family's duplicates is refused at its lease without ever holding a slot another
        # family could use. Unknown-family work takes only the process slot.
        if engine is not None:
            try:
                async with asyncio.timeout(STORE_DEADLINE_SECONDS):
                    connection = await engine.connect()
                    transaction = await connection.begin()
                    admitted = await connection.scalar(
                        text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))"),
                        {"key": f"dm_kdf:{family_id}"},
                    )
            except Exception:
                record("kdf.family")
                raise _unavailable() from None
            record("kdf.family")
            if not admitted:
                raise _busy(kdf=True)
        acquired = reservation.acquire()
        record("kdf.process")
        if not acquired:
            # Immediate local saturation: the just-acquired lease is released below and no
            # work is submitted.
            raise _busy(kdf=True)
        result = await _thread_work(operation)
        if connection is not None:
            try:
                async with asyncio.timeout(STORE_DEADLINE_SECONDS):
                    if connection.invalidated or transaction is None or not transaction.is_active:
                        raise ConnectionError("Family lease lost")
                    await connection.execute(text("SELECT 1"))
            except Exception:
                # A KDF result whose family lease cannot be confirmed is withheld.
                raise _unavailable() from None
        return result
    finally:
        try:
            if connection is not None:
                await _release_lease(connection, transaction)
        finally:
            reservation.release()


_CAPABILITY_WORK_SLOTS = threading.BoundedSemaphore(2)


def work_busy() -> HTTPException:
    return HTTPException(
        503,
        {"code": "resource_busy", "message": "This is busy right now. Try again in 1 second."},
        headers={"Retry-After": "1"},
    )


@asynccontextmanager
async def capability_work(session: AsyncSession, *, family_id: UUID) -> AsyncIterator[None]:
    """Public capability decrypt/report/ZIP builds: two/process and one/known family.

    Refused immediately (503, Retry-After 1), never queued. The family lease is a
    PostgreSQL advisory transaction lock on a separate connection, never a domain lock;
    it is held until the wrapped work ends, including on cancellation. The lease is taken
    BEFORE the process slot (as ``_owned_kdf``), so a flood on one family is refused at its
    lease without holding a slot another family could use: one family holds at most one slot.
    """
    connection = None
    transaction = None
    slot = False
    try:
        engine = family_kdf_engine(session)
        if engine is not None:
            try:
                async with asyncio.timeout(STORE_DEADLINE_SECONDS):
                    connection = await engine.connect()
                    transaction = await connection.begin()
                    admitted = await connection.scalar(
                        text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))"),
                        {"key": f"dm_capability_work:{family_id}"},
                    )
            except Exception:
                record("capability.work.family")
                raise _unavailable() from None
            record("capability.work.family")
            if not admitted:
                raise work_busy()
        slot = _CAPABILITY_WORK_SLOTS.acquire(blocking=False)
        record("capability.work.process")
        if not slot:
            raise work_busy()
        yield
    finally:
        try:
            if connection is not None:
                # Shielded so an anyio-cancelled caller still releases the lease
                # (bounded by the release's one-second store deadlines).
                with anyio.CancelScope(shield=True):
                    try:
                        await _release_lease(connection, transaction)
                    except HTTPException:
                        # The work already finished or failed; release loss never replaces it.
                        pass
        finally:
            if slot:
                _CAPABILITY_WORK_SLOTS.release()


async def run_kdf[T](
    operation: Callable[[], T],
    *,
    family_id: UUID | None = None,
    family_engine: AsyncEngine | None = None,
) -> T:
    """Two/process and one/known family, with immediate refusal and no work queue.

    Only a pure zero-argument operation enters the worker. The module-owned task takes the
    known family's lease first, then a process slot, and retains both until the actual work
    ends; a task cancelled before its first step releases nothing it never took.
    """
    if (family_id is None) != (family_engine is None):
        raise ValueError("family_id and family_engine must be supplied together")
    if family_engine is not None and (
        not isinstance(family_id, UUID) or family_engine.dialect.name != "postgresql"
    ):
        raise ValueError("Known-family admission requires a UUID and PostgreSQL engine")
    reservation = _KdfReservation()
    owned = asyncio.create_task(_owned_kdf(operation, family_id, family_engine, reservation))
    _OWNED_TASKS.add(owned)
    # Idempotent: a task cancelled before its body ran never acquired anything to release,
    # and a body that ran has already released in its finally (no pre-entry leak).
    owned.add_done_callback(lambda done: reservation.release())
    owned.add_done_callback(_finished)
    # Cancelling the caller leaves the owned task running; _finished observes its
    # outcome. asyncio.shield would report that outcome again on Python 3.14.
    await asyncio.wait({owned})
    return owned.result()
