"""One second-factor proof, checked before locks and consumed once under them.

``check_factor`` is read-only: it matches a TOTP code (or, for an enabled factor, a
recovery code) and returns an immutable, fully redacted ``FactorProof``. ``consume_factor``
runs under the caller's fresh account lock, rechecks the factor it was proven against and
spends the proof exactly once, in the caller's transaction:

* a TOTP proof inserts its (factor, timestep) row into ``totp_used_steps``, the one shared
  authority store for every purpose (sign-in, PAT, passkey, factor changes, closure). A
  second use answers 400 ``totp_used``. Enforce only: prepare consumes no step;
* a recovery proof removes its hash from the account's set; a second use answers the
  existing fixed recovery-used refusal.

A rollback spends nothing. No raw code, secret or hash leaves this module in a repr.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.user import User
from app.security import totp as totp_lib

# TWIN copy: web/src/lib/authMessages.ts TOTP_USED ↔ Android ui/AuthMessages.kt ↔
# iOS UI/AuthMessages.swift, pinned by tests/fixtures/auth_messages_v1.json.
TOTP_USED = "That code was already used. Wait for a new code and try again."
RECOVERY_USED = "That recovery code has already been used. Try another code."
FACTOR_CHANGED = "Your sign-in settings changed. Please try again."

FactorSource = Literal["enabled", "pending"]
# A pending setup (``User.totp_pending_secret``) proves nothing after ten minutes.
PENDING_SETUP_TTL = timedelta(minutes=10)


@dataclass(frozen=True)
class FactorProof:
    """One matched factor. Exactly one of ``timestep`` and ``recovery_hash`` is set."""

    user_id: UUID = field(repr=False)
    token_version: int = field(repr=False)
    source: FactorSource = field(repr=False)
    secret_ciphertext: str | None = field(repr=False)
    factor_id: str | None = field(repr=False)
    timestep: int | None = field(repr=False)
    recovery_hash: str | None = field(repr=False)

    def __post_init__(self) -> None:
        if (self.timestep is None) == (self.recovery_hash is None):
            raise ValueError("a factor proof is either one timestep or one recovery code")
        if self.timestep is not None and self.factor_id is None:
            raise ValueError("a timestep proof names its enrolled factor")
        if self.recovery_hash is not None and self.source != "enabled":
            raise ValueError("recovery codes prove only an enabled factor")


PENDING_EXPIRED = "start setup first"


def pending_live(user: User, now: datetime) -> bool:
    """A pending setup proves nothing after ten minutes; the enabled factor is untouched."""
    created = user.totp_pending_created_at
    if user.totp_pending_secret is None or created is None:
        return False
    created = created if created.tzinfo is not None else created.replace(tzinfo=UTC)
    return now - created < PENDING_SETUP_TTL


def clear_factor(user: User) -> None:
    """Turn TOTP off and drop everything that hangs off it."""
    user.totp_enabled = False
    user.totp_enabled_at = None
    user.totp_secret = None
    user.totp_recovery = None
    user.totp_recovery_generation = None
    user.totp_recovery_acknowledged_at = None
    user.totp_pending_secret = None
    user.totp_pending_created_at = None


def totp_used() -> HTTPException:
    return HTTPException(status.HTTP_400_BAD_REQUEST, {"code": "totp_used", "message": TOTP_USED})


def _ciphertext(user: User, source: FactorSource) -> str | None:
    return user.totp_secret if source == "enabled" else user.totp_pending_secret


def check_factor(
    user: User, code: str, *, decrypted_secret: str | None, source: FactorSource, now: datetime
) -> FactorProof | None:
    """Match ``code`` without writing anything. ``decrypted_secret`` is the plaintext of the
    ``source`` factor (None when there is none). Recovery codes apply to an enabled factor."""
    ciphertext = _ciphertext(user, source)
    if decrypted_secret is not None and ciphertext is not None:
        # The authenticator clock is the TOTP module's own (one patchable source); ``now``
        # stamps the consumption, so the matched step never depends on a caller's clock.
        step = totp_lib.matching_step(decrypted_secret, code)
        if step is not None:
            return FactorProof(
                user.id,
                user.token_version,
                source,
                ciphertext,
                totp_lib.factor_id(decrypted_secret),
                step,
                None,
            )
    if source == "enabled" and user.totp_enabled and user.totp_recovery:
        recovery_hash = totp_lib.hash_recovery_code(code)
        if recovery_hash in json.loads(user.totp_recovery):
            return FactorProof(
                user.id, user.token_version, source, ciphertext, None, None, recovery_hash
            )
    return None


async def consume_factor(
    session: AsyncSession, *, user: User, proof: FactorProof, now: datetime
) -> None:
    """Spend ``proof`` once against the freshly locked ``user``; caller commits.

    A changed account, version or factor is a 409 form conflict; a spent step is 400
    ``totp_used``; a spent recovery code keeps its existing fixed 400 copy."""
    if (
        user.id != proof.user_id
        or user.token_version != proof.token_version
        or _ciphertext(user, proof.source) != proof.secret_ciphertext
        or (proof.source == "enabled") != bool(user.totp_enabled)
    ):
        raise HTTPException(status.HTTP_409_CONFLICT, FACTOR_CHANGED)
    if proof.source == "pending" and not pending_live(user, now):
        # The ten minutes can run out between the preflight and this lock: same form copy.
        raise HTTPException(status.HTTP_400_BAD_REQUEST, PENDING_EXPIRED)
    if proof.recovery_hash is not None:
        hashes = json.loads(user.totp_recovery or "[]")
        if proof.recovery_hash not in hashes:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, RECOVERY_USED)
        hashes.remove(proof.recovery_hash)
        user.totp_recovery = json.dumps(hashes)
        return
    if get_settings().session_mode != "enforce":
        return  # prepare consumes no step; enforce makes every step single-use
    from app.services.sessions import consume_totp_step

    # consume_totp_step re-locks the account with populate_existing: flush staged writes
    # first so the reload cannot discard them.
    await session.flush()
    if not await consume_totp_step(
        session,
        user_id=user.id,
        factor_id=proof.factor_id or "",
        timestep=proof.timestep or 0,
        now=now,
    ):
        raise totp_used()
