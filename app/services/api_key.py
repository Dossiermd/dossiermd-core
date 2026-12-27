"""Personal access token lifecycle: mint / resolve / revoke, plus per-token rate
limiting and usage metering for the public developer API.

Mirrors the capability-token precedent in ``app/services/share_link.py``: a
high-entropy token is hashed at rest (SHA-256 is sufficient here — no low-entropy
human-typed secret to protect, unlike a share-link password), the raw value is
shown to the creator exactly once, and every mint/revoke is audited.
"""

from __future__ import annotations

import datetime
import hashlib
import secrets
import time
import uuid
from typing import TYPE_CHECKING

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import AuditDetails, record_audit
from app.config import get_settings
from app.models.api_key import ApiUsageDaily, PersonalAccessToken
from app.models.audit import AuditAction
from app.models.family import Membership, Role
from app.models.user import User
from app.security.principal import Principal
from app.services.admission_observer import record
from app.services.api_scopes import downscope_to_read
from app.services.feature_flags import PolicyAction, PolicyActor, require_target_policy
from app.services.secops import SignalKind, emit

if TYPE_CHECKING:
    from app.security.vault_grant import VaultKeyBundle

TOKEN_PREFIX = "dmk_"  # noqa: S105 - a public token prefix label, not a secret
TOKEN_WRITE_ONLY_PREFIX = "dmk_wo_"  # noqa: S105 - write-only blind-ingest prefix


def _now() -> datetime.datetime:
    return datetime.datetime.now(tz=datetime.UTC)


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def generate_token(*, write_only: bool = False) -> tuple[str, str, str]:
    """Return ``(raw, hash, last_four)``. The raw value is shown once and never stored."""
    prefix = TOKEN_WRITE_ONLY_PREFIX if write_only else TOKEN_PREFIX
    raw = prefix + secrets.token_urlsafe(32)
    return raw, hash_token(raw), raw[-4:]


async def count_active_tokens(session: AsyncSession, user_id: uuid.UUID) -> int:
    rows = (
        await session.execute(
            select(PersonalAccessToken.id).where(
                PersonalAccessToken.user_id == user_id,
                PersonalAccessToken.revoked_at.is_(None),
            )
        )
    ).all()
    return len(rows)


_EXPIRY_CHOICES_DAYS = {"30d": 30, "90d": 90, "365d": 365}


def resolve_expiry(expires_in: str | None) -> datetime.datetime | None:
    """Explicit None means never; the request schema supplies "90d" when omitted."""
    if expires_in is None:
        return None
    return _now() + datetime.timedelta(days=_EXPIRY_CHOICES_DAYS[expires_in])


async def lock_credential_user(
    session: AsyncSession,
    user_id: uuid.UUID,
    *,
    token_version: int | None = None,
    missing_detail: str = "account is no longer available",
) -> User:
    """Refresh and serialize credential state against the immutable authenticated version."""
    locked = (
        await session.execute(
            select(User)
            .where(User.id == user_id)
            .with_for_update(key_share=True)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if locked is None or not locked.is_active:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, missing_detail)
    if token_version is not None and locked.token_version != token_version:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "session expired, sign in again")
    return locked


async def keys_to_wrap(session: AsyncSession, family_id: uuid.UUID) -> VaultKeyBundle | None:
    """The keys a new API key or AI assistant connection keeps: the standard key, and the seed
    that opens readings stored while nobody was signed in. 428 when the request carries neither
    or not the current ones; None for a family whose keys the server holds. The caller zeroizes.

    Call it again under the family lock before wrapping: a key change that committed while the
    request waited revoked every token, and would miss one that still gets the old keys."""
    from app.models.family_key import FamilyKey
    from app.security.boundary import CUSTODY_TNO_V3
    from app.security.grant_context import (
        resolve_vault_bundle_for_family,
        vault_key_epoch_mismatch_exception,
        vault_pending_batches_exception,
    )

    key = (
        await session.execute(
            select(FamilyKey.custody_mode, FamilyKey.key_epoch).where(
                FamilyKey.family_id == family_id
            )
        )
    ).one_or_none()
    if key is None or key.custody_mode != CUSTODY_TNO_V3:
        return None
    bundle = resolve_vault_bundle_for_family(family_id)
    refusal = None
    if bundle.key_epoch != key.key_epoch:
        refusal = vault_key_epoch_mismatch_exception(
            family_id=family_id,
            expected_key_epoch=key.key_epoch,
            actual_key_epoch=bundle.key_epoch,
        )
    elif bundle.priv_vault_seed is None:
        refusal = vault_pending_batches_exception(family_id=family_id)
    if refusal is not None:
        bundle.zeroize()
        raise refusal
    return bundle


async def require_keys_to_wrap(session: AsyncSession, family_id: uuid.UUID) -> None:
    """:func:`keys_to_wrap` before a password proof or an assistant's request is spent, so the
    app can send the same request again with the keys the refusal asks for."""
    bundle = await keys_to_wrap(session, family_id)
    if bundle is not None:
        bundle.zeroize()


async def mint_token(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    family_id: uuid.UUID,
    name: str,
    requested_scopes: set[str],
    read_only: bool,
    expires_in: str | None,
    owner_can_write: bool,
    principal: Principal,
    write_only: bool = False,
) -> tuple[PersonalAccessToken, str]:
    """Mint a new token. ``owner_can_write`` is the member's CURRENT role ceiling
    (checked again on every call, since a role can be downgraded after minting);
    a viewer-role owner or the read-only toggle downscopes
    to read regardless of what was requested. Returns ``(row, raw_token)`` — the raw
    token is shown to the caller exactly once."""
    from app.security.capability_wrap import wrap_dk_for_pat
    from app.services.inbound_mail.retention import lock_user_inbound_families

    await lock_user_inbound_families(session, user_id, additional_family_ids={family_id})
    await require_target_policy(
        session, PolicyActor(user_id), family_id, "public_api", PolicyAction("mint", "token")
    )
    role = await session.scalar(
        select(Membership.role).where(
            Membership.user_id == user_id, Membership.family_id == family_id
        )
    )
    owner_can_write = owner_can_write and role in (Role.owner, Role.admin, Role.member)
    if write_only:
        if read_only or not owner_can_write:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                "write-only API tokens require write access and cannot be read-only",
            )
    settings = get_settings()
    if await count_active_tokens(session, user_id) >= settings.api_token_max_per_user:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"you already have {settings.api_token_max_per_user} active API tokens "
            "— revoke one before minting another",
        )
    scopes = requested_scopes
    if write_only:
        scopes = {s for s in scopes if s.endswith(":write")} or {"measurements:write"}
    elif read_only or not owner_can_write:
        scopes = downscope_to_read(scopes)
    raw, digest, last_four = generate_token(write_only=write_only)
    wrapped_dk: bytes | None = None
    if not write_only:
        bundle = await keys_to_wrap(session, family_id)
        if bundle is not None:
            try:
                wrapped_dk = wrap_dk_for_pat(
                    raw,
                    family_id=family_id,
                    dk_standard=bundle.dk_standard,
                    priv_vault_seed=bundle.priv_vault_seed,
                )
            finally:
                bundle.zeroize()
    row = PersonalAccessToken(
        user_id=user_id,
        family_id=family_id,
        name=name.strip()[:120] or "API key",
        token_hash=digest,
        last_four=last_four,
        scopes=sorted(scopes),
        read_only=False if write_only else (read_only or not owner_can_write),
        write_only=bool(write_only),
        expires_at=resolve_expiry(expires_in),
        wrapped_dk_standard=wrapped_dk,
    )
    session.add(row)
    await session.flush()
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.api_token_create,
        family_id=family_id,
        resource=str(row.id),
    )
    return row, raw


async def resolve_token(session: AsyncSession, raw: str) -> PersonalAccessToken | None:
    """Look up a live (non-revoked, non-expired) token by its raw value. Returns
    None on any mismatch — deliberately uniform, no oracle for which check failed."""
    row = (
        await session.execute(
            select(PersonalAccessToken)
            .where(PersonalAccessToken.token_hash == hash_token(raw))
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if row is None or row.revoked_at is not None:
        return None
    if row.expires_at is not None:
        expires = row.expires_at
        if expires.tzinfo is None:  # SQLite (tests) drops tzinfo
            expires = expires.replace(tzinfo=datetime.UTC)
        if expires <= _now():
            return None
    return row


async def revoke_token(
    session: AsyncSession,
    row: PersonalAccessToken,
    *,
    principal: Principal,
    details: AuditDetails | None = None,
) -> None:
    row.revoked_at = _now()
    row.wrapped_dk_standard = None
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.api_token_revoke,
        family_id=row.family_id,
        resource=str(row.id),
        details=details,
    )


async def revoke_all_for_user(
    session: AsyncSession, user_id: uuid.UUID, *, principal: Principal, reason: str
) -> int:
    """Revoke every live token for a user — wired into password change/reset/recovery,
     both email-change paths, account closure and explicit bulk revoke
    . Sign out everywhere deliberately keeps PATs.
     PATs aren't invalidated by ``User.token_version`` (they're meant to outlive
     sessions), so account-security events must revoke them explicitly.
     AI-assistant connector grants and their tokens follow the same rule: they end here too,
     under the same lock, with their own count row.
     Returns the count of PATs revoked."""
    from app.services.mcp_connector.tokens import revoke_all_grants_locked

    # Credential creation takes the same user lock, so an in-flight mint cannot
    # escape an account-security revocation sweep.
    await session.execute(select(User.id).where(User.id == user_id).with_for_update(key_share=True))
    rows = list(
        (
            await session.execute(
                select(PersonalAccessToken).where(
                    PersonalAccessToken.user_id == user_id,
                    PersonalAccessToken.revoked_at.is_(None),
                )
            )
        ).scalars()
    )
    now = _now()
    for row in rows:
        row.revoked_at = now
        row.wrapped_dk_standard = None
    if rows:
        await record_audit(
            session,
            actor_type=principal.actor_type,
            actor_id=principal.actor_id,
            action=AuditAction.api_token_revoke,
            resource=None,
            details=AuditDetails(count=len(rows)),
        )
    await revoke_all_grants_locked(session, user_id, principal=principal, now=now)
    return len(rows)


# --- rate limiting + usage metering ----------------------------------------
#
# Both live in Redis (fail-open, like app/services/ratelimit.py) so a hot per-call
# path never touches Postgres. A nightly worker cron flushes the day's usage
# counters into the durable ApiUsageDaily table (app/worker/main.py
# api_usage_rollup_job) for the Developer-page charts and the admin panel.

_LAST_USED_THROTTLE_SECONDS = 60


def _usage_bucket(key_id: uuid.UUID, day: datetime.date, kind: str) -> str:
    return f"apiusage:{kind}:{key_id}:{day.isoformat()}"


async def record_usage(redis, key_id: uuid.UUID, *, is_error: bool) -> None:
    """Best-effort per-day request/error counters. No-op without Redis."""
    if redis is None:
        return
    day = _now().date()
    try:
        await redis.incr(_usage_bucket(key_id, day, "req"))
        if is_error:
            await redis.incr(_usage_bucket(key_id, day, "err"))
        # 2-day TTL: comfortably survives until the next rollup cron picks it up.
        await redis.expire(_usage_bucket(key_id, day, "req"), 2 * 86_400)
        await redis.expire(_usage_bucket(key_id, day, "err"), 2 * 86_400)
    except Exception:  # noqa: BLE001 — metering must never break a request
        return


async def today_live_usage(redis, key_id: uuid.UUID) -> tuple[int, int]:
    """(requests, errors) for today from the live Redis counters — merged with the
    durable rollup so the Developer page shows today's traffic before tonight's
    cron runs. (0, 0) without Redis."""
    if redis is None:
        return 0, 0
    day = _now().date()
    try:
        req = await redis.get(_usage_bucket(key_id, day, "req"))
        err = await redis.get(_usage_bucket(key_id, day, "err"))
        return int(req or 0), int(err or 0)
    except Exception:  # noqa: BLE001
        return 0, 0


async def maybe_bump_last_used(redis, session: AsyncSession, row: PersonalAccessToken) -> None:
    """Update ``last_used_at`` at most once/minute per token (a Redis marker
    throttles it) so a busy integration doesn't write the row on every call. Falls
    back to updating every call when Redis is unavailable — correctness over
    write-amplification when there's no cheap way to throttle."""
    if redis is None:
        row.last_used_at = _now()
        return
    marker = f"apikey:lastused:{row.id}"
    try:
        # SET NX: only the first caller in the window wins and performs the bump.
        won = await redis.set(marker, "1", nx=True, ex=_LAST_USED_THROTTLE_SECONDS)
    except Exception:  # noqa: BLE001
        row.last_used_at = _now()
        return
    if won:
        row.last_used_at = _now()


class RateLimitStatus:
    __slots__ = ("limit", "remaining", "reset")

    def __init__(self, limit: int, remaining: int, reset: int) -> None:
        self.limit = limit
        self.remaining = remaining
        self.reset = reset


async def enforce_rate_limit(
    redis, key_id: uuid.UUID, *, user_id: uuid.UUID | None = None
) -> RateLimitStatus | None:
    """Two fixed windows (per-minute, per-day) per token, from ``DM_API_RATE_*``.
    Raises 429 (with Retry-After) on breach; returns the minute-window status for
    response headers, or None without Redis (fail-open, no headers to report)."""
    if redis is None:
        return None
    settings = get_settings()
    now = int(time.time())

    async def _window(scope: str, limit: int, window_seconds: int) -> int:
        window = now // window_seconds
        bucket = f"rl:apikey:{scope}:{key_id}:{window}"
        try:
            count = await redis.incr(bucket)
            if count == 1:
                await redis.expire(bucket, window_seconds)
        except Exception:  # noqa: BLE001 — fail open on a Redis hiccup
            return 0
        record("pat.minute" if scope == "min" else "pat.day")
        return count

    minute_count = await _window("min", settings.api_rate_per_minute, 60)
    day_count = await _window("day", settings.api_rate_per_day, 86_400)
    reset = 60 - (now % 60)
    if minute_count > settings.api_rate_per_minute:
        emit(SignalKind.PAT_LIMITED, token_ref=str(key_id), user_id=user_id)
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "rate limit exceeded — too many requests this minute",
            headers={"Retry-After": str(reset)},
        )
    if day_count > settings.api_rate_per_day:
        day_reset = 86_400 - (now % 86_400)
        emit(SignalKind.PAT_LIMITED, token_ref=str(key_id), user_id=user_id)
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "rate limit exceeded — daily request cap reached",
            headers={"Retry-After": str(day_reset)},
        )
    return RateLimitStatus(
        limit=settings.api_rate_per_minute,
        remaining=max(0, settings.api_rate_per_minute - minute_count),
        reset=reset,
    )


async def rollup_usage_for_day(session: AsyncSession, redis, day: datetime.date) -> int:
    """Flush every token's Redis usage counters for ``day`` into the durable
    ``ApiUsageDaily`` table (idempotent upsert-by-add-once — the cron runs once for
    yesterday, so re-running it for the same day would double-count; callers should
    only call this once per day, which is what the cron does). Returns rows written.
    No-op (0) without Redis."""
    if redis is None:
        return 0
    written = 0
    key_ids = list((await session.execute(select(PersonalAccessToken.id))).scalars())
    for key_id in key_ids:
        req = await redis.get(_usage_bucket(key_id, day, "req"))
        if not req:
            continue
        err = await redis.get(_usage_bucket(key_id, day, "err"))
        existing = (
            await session.execute(
                select(ApiUsageDaily).where(
                    ApiUsageDaily.key_id == key_id, ApiUsageDaily.day == day
                )
            )
        ).scalar_one_or_none()
        if existing is None:
            session.add(
                ApiUsageDaily(key_id=key_id, day=day, requests=int(req), errors=int(err or 0))
            )
        else:
            existing.requests = int(req)
            existing.errors = int(err or 0)
        written += 1
    return written
