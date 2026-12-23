"""The 72-hour hold on an inbox-only password reset.

A reset on an account with a passkey and no TOTP proves only the inbox, so it does not apply
at once: the new password's hash waits here, and nothing else changes. A second reset swaps
the hash and restarts the 72 hours: the password that will apply always gets the full notice,
so a late replacement cannot ride a hold that is about to release (amendment 2026-11-07).

A zero-knowledge account has no hash to wait: its whole next credential (OPAQUE record, public
keys, wrapped private keys and family-key wraps) waits in ``users.staged_credential``, bound
to the hold row by id. Every zero-knowledge reset is held, whatever factors the account has:
forgetting the password loses the password-derived key, so the reset replaces the wrapped
keys too, and the owner gets the full notice before that happens. Cancelling the hold clears
the stage; the current credential and wraps were never touched.

Every row writer holds the account lock (``lock_credential_user``), which serializes them
all; the row lock adds ``SKIP LOCKED`` for concurrent cron runs. Bell rows and mail follow
the commit, outside every lock.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import logging
import os
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal
from uuid import UUID, uuid4

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.config import get_settings
from app.models.api_key import PersonalAccessToken
from app.models.audit import SECURITY_ACTIVITY_PREDICATE, ActorType, AuditAction, AuditLog
from app.models.family import Membership
from app.models.family_key import FamilyKey, FamilyMemberKey
from app.models.passkey import WebauthnCredential
from app.models.password_reset_hold import PasswordResetHold
from app.models.user import User
from app.realtime import publish_change, publish_user_change
from app.security.boundary import CUSTODY_TNO_V3
from app.security.locks import acquire_family_crypto_locks
from app.security.principal import Principal
from app.security.xwing import XWING_CT_LEN, XWingKeyPair, xwing_decaps, xwing_encaps
from app.services import auth_links, security_alerts
from app.services import email_verification as ev
from app.services import sessions as core
from app.services.account_rescue import issue_rescue_link, rescue_url
from app.services.api_key import revoke_all_for_user
from app.services.email import MailIntent, send_email, spawn_email
from app.services.passkeys import passkey_is_only_factor, revoke_all_passkeys
from app.services.recovery_hold_cancels import queue_hold_end
from app.services.secops import SignalKind, emit

logger = logging.getLogger("dossiermd.password_reset_hold")

RESET_HOLD_HOURS = 72
_OPAQUE_HOLD_PRUNE_DAYS = 7
_RELEASE_BATCH = 100
# Every one of these is in the audit log's fixed templates.
CANCELLED_BY_OWNER = "owner_cancelled"
CANCELLED_BY_LINK = "rescue_link"
CANCELLED_BY_PASSWORD_CHANGE = "password_changed"  # noqa: S105 - audit reason, not a secret
CANCELLED_BY_EMAIL_CHANGE = "email_changed"
CANCELLED_BY_RECOVERY = "account_recovered"
CANCELLED_AT_RELEASE = "binding_changed"


@dataclass(frozen=True)
class HeldReset:
    """A reset that was held. The raw rescue token leaves only in the owner's mail."""

    release_at: datetime
    rescue_token: str = field(repr=False)


def password_fingerprint(
    password_hash: str | User,
    *,
    opaque_cred_version: int = 1,
    opaque_record: bytes | None = None,
) -> str:
    """Short binding to the credential a reset was issued for, so a changed password or OPAQUE
    record voids it."""
    if isinstance(password_hash, User):
        pw_hash = password_hash.password_hash
        cred_ver = password_hash.opaque_cred_version
        op_rec = password_hash.opaque_record
    else:
        pw_hash = password_hash
        cred_ver = opaque_cred_version
        op_rec = opaque_record
    rec_digest = hashlib.sha256(bytes(op_rec or b"")).hexdigest()
    material = f"{pw_hash}\0{cred_ver}\0{rec_digest}".encode()
    return hashlib.sha256(material).hexdigest()[:16]


def email_fingerprint(email: str) -> str:
    """The full SHA-256 of the normalized address, binding a reset to its inbox proof."""
    return hashlib.sha256(email.strip().lower().encode()).hexdigest()


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


async def needs_reset_hold(session: AsyncSession, user: User) -> bool:
    """A passkey and no TOTP; or no TOTP and an account rescue
    removed a factor with no password set since. That rescue may have been an inbox reader
    pressing the owner's own alert link: an immediate reset would hand them the account."""
    if await passkey_is_only_factor(session, user):
        return True
    if user.totp_enabled or user.is_demo:
        return False
    return await rescue_removed_a_factor(session, user.id)


async def rescue_removed_a_factor(session: AsyncSession, user_id: UUID) -> bool:
    """A factor-removing rescue (its audit row) with no password change after it. Both
    actions are in the security-activity list; the literal predicate lets that partial index
    (``ix_audit_logs_actor_security``) serve this read."""
    from app.services.account_rescue import RESCUE_FACTOR_REMOVED

    actor = str(user_id)
    rescued_at = await session.scalar(
        select(func.max(AuditLog.created_at)).where(
            AuditLog.actor_id == actor,
            SECURITY_ACTIVITY_PREDICATE,
            AuditLog.action == AuditAction.account_rescued,
            AuditLog.reason == RESCUE_FACTOR_REMOVED,
        )
    )
    if rescued_at is None:
        return False
    changed = await session.scalar(
        select(AuditLog.id)
        .where(
            AuditLog.actor_id == actor,
            SECURITY_ACTIVITY_PREDICATE,
            AuditLog.action == AuditAction.password_change,
            AuditLog.created_at > rescued_at,
        )
        .limit(1)
    )
    return changed is None


async def hold_release_at(session: AsyncSession, user_id: UUID) -> datetime | None:
    release_at = await session.scalar(
        select(PasswordResetHold.release_at).where(PasswordResetHold.user_id == user_id)
    )
    return _utc(release_at) if release_at is not None else None


HoldKind = Literal["reset", "recovery", "recovery_ready"]


async def hold_kind(
    session: AsyncSession, user: User, now: datetime | None = None
) -> HoldKind | None:
    """What is waiting on this login, for ``/me``: ``reset`` (a reset-link hold: a new password
    applies at ``release_at``), ``recovery`` (a 72-hour recovery escrow hold: the family keys
    are released at ``release_at`` to the device that asked), ``recovery_ready`` (that hold
    released and its one-hour grant still lets that device set a new password), else None.
    A live released grant outranks a waiting reset-link hold: it can change the password NOW,
    so the banner must say so. Each is stopped by ``DELETE /auth/reset-hold``."""
    row = (
        await session.execute(
            select(PasswordResetHold.hsm_hold_id).where(PasswordResetHold.user_id == user.id)
        )
    ).first()
    if row is not None and row[0] is not None:
        return "recovery"
    if _live_staged_grant(user, now or datetime.now(UTC)):
        return "recovery_ready"
    return "reset" if row is not None else None


def _live_staged_grant(user: User, now: datetime) -> bool:
    staged = staged_for_current_credential(user)
    if staged is None or staged.get("kind") != STAGED_GRANT:
        return False
    try:
        expires = datetime.fromisoformat(str(staged.get("expires_at")))
    except ValueError:
        return False
    return expires > now


async def _locked_hold(
    session: AsyncSession, user_id: UUID, *, skip_locked: bool = False
) -> PasswordResetHold | None:
    return await session.scalar(
        select(PasswordResetHold)
        .where(PasswordResetHold.user_id == user_id)
        .with_for_update(skip_locked=skip_locked)
        .execution_options(populate_existing=True)
    )


async def place_hold_locked(
    session: AsyncSession,
    user: User,
    *,
    password_hash: str,
    now: datetime,
    hsm_hold_id: UUID | None = None,
) -> HeldReset:
    """The account is locked. Place the hold, or swap the waiting hash and restart the clock,
    then audit and stage the owner's cancel link. Nothing about the account changes.
    ``hsm_hold_id`` binds a recovery-escrow hold to the recovery service's hold; any other
    ceremony replacing the row unbinds it, so the earlier escrow can no longer release."""
    hold = await _locked_hold(session, user.id)
    if hold is None:
        hold = PasswordResetHold(
            user_id=user.id,
            password_hash=password_hash,
            password_fingerprint=password_fingerprint(user),
            email_fingerprint=email_fingerprint(user.email),
            created_at=now,
            release_at=now + timedelta(hours=RESET_HOLD_HOURS),
            hsm_hold_id=hsm_hold_id,
        )
        session.add(hold)
    else:
        hold.password_hash = password_hash
        hold.password_fingerprint = password_fingerprint(user)
        hold.email_fingerprint = email_fingerprint(user.email)
        hold.release_at = now + timedelta(hours=RESET_HOLD_HOURS)
        if hold.hsm_hold_id is not None and hold.hsm_hold_id != hsm_hold_id:
            # The escrow this row named can no longer release: its recovery-service hold
            # is cancelled after the commit rather than left to mail and to block.
            queue_hold_end(user, hold.hsm_hold_id, reason="superseded")
        hold.hsm_hold_id = hsm_hold_id
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(user.id),
        action=AuditAction.password_reset_held,
    )
    return HeldReset(_utc(hold.release_at), await issue_rescue_link(session, user, "reset_hold"))


STAGED_RESET = "reset"
STAGED_GRANT = "grant"


def _grant_hold_id(staged: Any) -> str | None:
    """The recovery-service hold a staged released-escrow grant came from, if any."""
    if isinstance(staged, dict) and staged.get("kind") == STAGED_GRANT:
        hold_id = staged.get("hsm_hold_id")
        return str(hold_id) if hold_id else None
    return None


def staged_for_current_credential(user: User) -> dict[str, Any] | None:
    """``user.staged_credential`` only while the credential it was staged against is still
    the current one. A stage (a waiting reset or a released-escrow grant) records the OPAQUE
    credential version it was made under; any credential change since voids it, so it can
    never be applied over a credential its owner set afterwards."""
    staged = user.staged_credential
    if not isinstance(staged, dict) or staged.get("staged_cred_version") != (
        user.opaque_cred_version
    ):
        return None
    return staged


def _grant_seal_key(shared: bytes, user_id: UUID, hold_id: UUID) -> tuple[bytes, bytes]:
    context = f"recovery-grant:v1:{user_id}:{hold_id}".encode("ascii")
    key = HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None, info=b"dm-recovery-grant-v1|" + context
    ).derive(shared)
    return key, context


def seal_recovery_grant(
    grant: str, pub_client_rec: bytes, *, user_id: UUID, hold_id: UUID
) -> bytes:
    """The released-escrow grant sealed to the device key the hold was started with
    (``X-Wing ct || nonce || AES-GCM``, bound to the user and the hold). Anyone may call the
    release with the email and hold id; only the device holding ``priv_client_rec`` can open
    the answer, exactly as for the family bundles."""
    ciphertext, shared = xwing_encaps(pub_client_rec)
    key, aad = _grant_seal_key(shared, user_id, hold_id)
    nonce = os.urandom(12)
    return ciphertext + nonce + AESGCM(key).encrypt(nonce, grant.encode("ascii"), aad)


def unseal_recovery_grant(
    sealed: bytes, keypair: XWingKeyPair | bytes, *, user_id: UUID, hold_id: UUID
) -> str:
    """The device side of ``seal_recovery_grant`` (used by the tests and the reference)."""
    ct, nonce, body = (
        sealed[:XWING_CT_LEN],
        sealed[XWING_CT_LEN : XWING_CT_LEN + 12],
        sealed[XWING_CT_LEN + 12 :],
    )
    key, aad = _grant_seal_key(xwing_decaps(ct, keypair), user_id, hold_id)
    return AESGCM(key).decrypt(nonce, body, aad).decode("ascii")


def staged_reset_for(user: User, hold: PasswordResetHold | None) -> dict[str, Any] | None:
    """The zero-knowledge reset waiting on exactly this hold row, else None. A stage that
    names another hold (a later ceremony replaced its row), or that was made against an
    earlier credential version, never applies."""
    staged = staged_for_current_credential(user)
    if (
        hold is None
        or staged is None
        or staged.get("kind") != STAGED_RESET
        or staged.get("hold_id") != str(hold.id)
    ):
        return None
    return staged


async def stage_opaque_reset_locked(
    session: AsyncSession, user: User, *, credential: dict[str, Any], now: datetime
) -> HeldReset:
    """The account is locked. Place (or restart) the hold and stage the next credential
    against it. The current record, public keys, wrapped keys and family wraps stay as they
    are until ``release_due_holds`` applies the stage."""
    held = await place_hold_locked(session, user, password_hash=user.password_hash, now=now)
    await session.flush()
    hold = await _locked_hold(session, user.id)
    if hold is None:  # pragma: no cover - placed above, under the account lock
        raise RuntimeError("reset hold vanished under the account lock")
    queue_hold_end(user, _grant_hold_id(user.staged_credential), reason="superseded")
    user.staged_credential = {
        **credential,
        "kind": STAGED_RESET,
        "hold_id": str(hold.id),
        "staged_cred_version": user.opaque_cred_version,
    }
    return held


def _unb64(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


class SoleKeyHolderError(Exception):
    """Applying this reset would leave a family whose current key only this login can open
    without a wrap the new credential can open. Nothing was changed."""


def wrap_digest(wrapped_vk: bytes) -> str:
    return hashlib.sha256(bytes(wrapped_vk)).hexdigest()


def wrap_is_usable(holder: User, row: FamilyMemberKey) -> bool:
    """False for a wrap ``holder`` kept through a reset: it is sealed to the public key that
    reset replaced. A rewritten row no longer matches its recorded digest and is usable."""
    marker = (str(row.family_id), row.key_epoch, wrap_digest(row.wrapped_vk))
    return all(
        (str(item.get("family_id")), item.get("key_epoch"), item.get("digest")) != marker
        for item in holder.rekeyed_family_wraps or []
    )


async def sole_holder_families(session: AsyncSession, user_id: UUID) -> dict[UUID, int]:
    """``{family_id: current key epoch}`` for each zero-knowledge family this login belongs to
    and is the ONLY login able to open at that epoch. Losing that wrap loses the data."""
    out: dict[UUID, int] = {}
    families = (
        await session.execute(
            select(FamilyKey.family_id, FamilyKey.key_epoch)
            .join(Membership, Membership.family_id == FamilyKey.family_id)
            .where(Membership.user_id == user_id, FamilyKey.custody_mode == CUSTODY_TNO_V3)
            .order_by(FamilyKey.family_id)
        )
    ).all()
    for family_id, epoch in families:
        holders = (
            await session.execute(
                # Only a current, active member is a holder: a wrap left behind by a login
                # that left or was deactivated opens nothing for this family.
                select(FamilyMemberKey, User)
                .join(User, User.id == FamilyMemberKey.user_id)
                .join(
                    Membership,
                    (Membership.family_id == FamilyMemberKey.family_id)
                    & (Membership.user_id == FamilyMemberKey.user_id),
                )
                .where(
                    FamilyMemberKey.family_id == family_id,
                    FamilyMemberKey.key_epoch == epoch,
                    User.is_active.is_(True),
                )
            )
        ).all()
        if {row.user_id for row, holder in holders if wrap_is_usable(holder, row)} == {user_id}:
            out[family_id] = epoch
    return out


async def unprotected_sole_families(
    session: AsyncSession, user_id: UUID, credential: dict[str, Any]
) -> list[UUID]:
    """The families ``sole_holder_families`` names that ``credential`` does not re-wrap at
    their CURRENT epoch. Empty means the reset is safe to stage or apply. Checked when a reset
    is staged AND again, under the family locks, when it is applied: up to 72 hours pass in
    between, and a key rotation in that time makes a staged wrap worthless."""
    staged = {
        (UUID(item["family_id"]), int(item["key_epoch"]))
        for item in credential.get("family_keys") or []
    }
    sole = await sole_holder_families(session, user_id)
    return sorted(
        (family_id for family_id, epoch in sole.items() if (family_id, epoch) not in staged),
        key=str,
    )


def reset_on(holder: User, family_id: UUID) -> date | None:
    """The day of the reset that left ``holder`` waiting for this family's key."""
    days = [
        item["at"]
        for item in holder.rekeyed_family_wraps or []
        if str(item.get("family_id")) == str(family_id) and item.get("at")
    ]
    return date.fromisoformat(max(days)) if days else None


async def apply_opaque_reset_locked(
    session: AsyncSession,
    user: User,
    credential: dict[str, Any],
    *,
    now: datetime,
    locked: core.LockedUserSessions | None = None,
    email_proved: bool = True,
) -> None:
    """Exactly what a zero-knowledge reset applies. The caller holds the family crypto locks
    of every family named here and of every membership, then the account and its session
    state; flush only. Raises ``SoleKeyHolderError`` before changing anything when a family
    only this login can open would be left without a current wrap.

    The record, both public keys and the wrapped private keys are replaced together. A
    family-key wrap is replaced only where the stage holds one for that family's CURRENT epoch
    (each was proven against the family's vault key when it was staged). No other wrap is
    deleted: those stay as they are, sealed to the replaced public key, and are listed in
    ``rekeyed_family_wraps`` so the family reads as waiting for a member to share the key
    (``POST /units/{id}/member-keys``).

    ``email_proved``: the reset's authority reached this address (a link, or an escrow started
    from one), so the address counts as verified; a recovery phrase proves no inbox."""
    if await unprotected_sole_families(session, user.id, credential):
        raise SoleKeyHolderError
    epochs = {
        family_id: epoch
        for family_id, epoch in (
            await session.execute(
                select(FamilyKey.family_id, FamilyKey.key_epoch)
                .join(Membership, Membership.family_id == FamilyKey.family_id)
                .where(Membership.user_id == user.id)
            )
        ).all()
    }
    staged = {
        UUID(item["family_id"]): item
        for item in credential.get("family_keys") or []
        if epochs.get(UUID(item["family_id"])) == int(item["key_epoch"])
    }
    kept: list[dict[str, Any]] = []
    rows = await session.scalars(
        select(FamilyMemberKey)
        .where(FamilyMemberKey.user_id == user.id)
        .order_by(FamilyMemberKey.family_id, FamilyMemberKey.key_epoch)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    for row in rows:
        item = (
            staged.pop(row.family_id, None) if epochs.get(row.family_id) == row.key_epoch else None
        )
        if item is None:
            kept.append(
                {
                    "family_id": str(row.family_id),
                    "key_epoch": row.key_epoch,
                    "digest": wrap_digest(row.wrapped_vk),
                    "at": now.date().isoformat(),  # shown to whoever shares the key again
                }
            )
            continue
        row.wrapped_vk = _unb64(item["wrapped_vk"])
        row.signer_user_id = user.id
        row.signature = _unb64(item["signature"])
    for family_id, item in staged.items():  # no wrap at the current epoch yet
        session.add(
            FamilyMemberKey(
                family_id=family_id,
                user_id=user.id,
                key_epoch=epochs[family_id],
                wrapped_vk=_unb64(item["wrapped_vk"]),
                signer_user_id=user.id,
                signature=_unb64(item["signature"]),
            )
        )
    user.opaque_record = _unb64(credential["opaque_record"])
    user.opaque_cred_version = int(credential["cred_version"])
    user.has_secret_key = bool(credential["has_secret_key"])
    user.pub_user_kem = _unb64(credential["pub_user_kem"])
    user.pub_user_sign = _unb64(credential["pub_user_sign"])
    user.wrapped_user_keys = _unb64(credential["wrapped_user_keys"])
    journal = credential.get("wrapped_vk_journal")
    user.wrapped_vk_journal = _unb64(journal) if journal else None
    user.staged_credential = None
    user.rekeyed_family_wraps = kept or None
    if email_proved and user.email_verified_at is None:
        user.email_verified_at = now  # the reset link went to this very address
    if get_settings().session_mode == "enforce":
        await core.revoke_user_sessions_locked(
            session, user=user, now=now, reason="password_reset", locked=locked
        )
    else:
        user.token_version += 1
    await revoke_all_for_user(
        session, user.id, principal=Principal.user(str(user.id)), reason="password reset"
    )
    await revoke_all_passkeys(session, user.id)
    await ev.discard_user_challenges(session, user.id)  # a pending email change ends
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(user.id),
        action=AuditAction.password_change,
        reason="reset",
    )


async def reset_family_ids(
    session: AsyncSession, user_id: UUID, credential: dict[str, Any] | None
) -> set[UUID]:
    """Every family whose key wraps a zero-knowledge reset touches: the login's memberships
    and wraps, plus the staged ones. Read without locks; the caller locks them, sorted,
    before the account, and compares again under those locks."""
    ids = set(
        await session.scalars(select(Membership.family_id).where(Membership.user_id == user_id))
    )
    ids |= set(
        await session.scalars(
            select(FamilyMemberKey.family_id).where(FamilyMemberKey.user_id == user_id)
        )
    )
    for item in (credential or {}).get("family_keys") or []:
        ids.add(UUID(item["family_id"]))
    return ids


async def cancel_hold(session: AsyncSession, user_id: UUID, *, reason: str) -> bool:
    """The account is locked. Delete the hold, discard ANY staged credential (a reset waiting
    on the hold, or the grant a released recovery escrow left), and audit why; False when
    there was neither. With no hold and only a grant staged it discards the grant and
    returns True. Every credential change calls this, so nothing staged against the old
    credential outlives it. The current credential and wraps were never changed by a stage,
    so nothing else needs restoring."""
    hold = await _locked_hold(session, user_id)
    user = await session.get(User, user_id)
    staged = user is not None and user.staged_credential is not None
    if hold is None and not staged:
        return False
    if user is not None:
        # The recovery-service holds this ends hear about it after the commit (durably).
        queue_hold_end(user, hold.hsm_hold_id if hold is not None else None, reason=reason)
        queue_hold_end(user, _grant_hold_id(user.staged_credential), reason=reason)
        user.staged_credential = None
    if hold is not None:
        await session.delete(hold)
    await record_audit(
        session,
        actor_type=ActorType.worker if reason == CANCELLED_AT_RELEASE else ActorType.user,
        actor_id=str(user_id),
        action=AuditAction.password_reset_hold_cancelled,
        reason=reason,
    )
    return True


async def cancel_escrow_hold(
    session: AsyncSession, user: User, *, reason: str = CANCELLED_BY_OWNER
) -> bool:
    """The account is locked and its owner lost the right to a recovery-escrow release
    (strict mode on, or found at release time: no owned non-strict family with an escrow wrap
    is left). Cancel ONLY escrow state: a waiting escrow hold (one bound to a recovery-service
    hold) and any grant a released one left. A reset-link hold (password-era, or a staged
    zero-knowledge reset) is not escrow and stays: strict mode removes the escrow, not the
    owner's own waiting reset, which keeps its cancel link and its own rules."""
    hold = await _locked_hold(session, user.id)
    if staged_reset_for(user, hold) is not None:
        return False
    staged = user.staged_credential
    grant = isinstance(staged, dict) and staged.get("kind") == STAGED_GRANT
    if hold is None or hold.hsm_hold_id is not None:
        return await cancel_hold(session, user.id, reason=reason)
    if not grant:
        return False
    queue_hold_end(user, _grant_hold_id(staged), reason=reason)
    user.staged_credential = None  # the reset-link hold beside it stays
    await record_audit(
        session,
        actor_type=ActorType.worker if reason == CANCELLED_AT_RELEASE else ActorType.user,
        actor_id=str(user.id),
        action=AuditAction.password_reset_hold_cancelled,
        reason=reason,
    )
    return True


async def notify_hold_placed(
    session: AsyncSession,
    redis: Any,
    *,
    user_id: UUID,
    held: HeldReset,
    escrow: bool = False,
    replaced: bool = False,
) -> None:
    """Post-commit, outside every lock: the bell row, then the owner's mail with the cancel
    link. The bell is best effort; the committed hold never depends on it. ``escrow``: the
    hold is a 72-hour recovery-escrow request, which sets no password of its own; it
    releases the account's family keys to the device that asked."""
    user = await session.get(User, user_id, populate_existing=True)
    if user is None:
        return
    email = user.email
    family_id = None
    try:
        family_id = await security_alerts.notify_reset_hold(session, user)
        await session.commit()
    except Exception:  # noqa: BLE001 - the bell never undoes a committed hold
        with contextlib.suppress(Exception):
            await session.rollback()
        family_id = None
    if family_id is not None:
        with contextlib.suppress(Exception):  # realtime is best-effort
            await publish_change(redis, family_id, "notifications")
    with contextlib.suppress(Exception):  # realtime is best-effort
        await publish_user_change(redis, user_id, "profile")
    mail = hold_placed_mail(held, escrow=escrow, replaced=replaced)
    spawn_email(
        send_email(
            MailIntent("security", email, str(uuid4()), user_id, None),
            subject=mail["subject"],
            text=mail["text"],
        ),
        label="password-reset-hold",
    )


def hold_placed_mail(
    held: HeldReset, *, escrow: bool = False, replaced: bool = False
) -> dict[str, str]:
    """Subject and text of the mail that tells the owner a hold was placed. Each says what
    happens, when, and how to stop it: the link opens ``/secure-account``, whose
    ``POST /auth/rescue`` cancels the hold (and any recovery-service hold beside it).
    ``replaced`` (escrow): this request replaced an earlier waiting one, and says so plainly,
    so a second mail is never mistaken for a repeat of the first."""
    when = held.release_at.strftime("%Y-%m-%d %H:%M UTC")
    cancel = f"If this wasn't you, cancel it before then: {rescue_url(held.rescue_token)}"
    if escrow and replaced:
        return {
            "subject": (
                "A new 72-hour account recovery replaced an earlier request on your "
                "DossierMD account"
            ),
            "text": (
                "A NEW 72-hour account recovery was just requested, from another device or "
                "with another reset link sent to this address. It REPLACES the earlier reset "
                "or recovery request that was waiting on your account; that earlier request "
                f"no longer applies. Unless this new one is cancelled, on {when} your family "
                "encryption keys will be released to the device that made it, and that "
                "device can then set a new password for your account. Until then nothing "
                "changes: your current password and any passkeys keep working.\n\n"
                "If you did not make this new request, cancel it now: "
                f"{rescue_url(held.rescue_token)}"
            ),
        }
    if escrow:
        return {
            "subject": "A 72-hour account recovery was requested on your DossierMD account",
            "text": (
                "Someone used the reset link sent to this address to start a 72-hour account "
                f"recovery. Unless it is cancelled, on {when} your family encryption keys "
                "will be released to the device that asked, and that device can then set a "
                "new password for your account. Until then nothing changes: your current "
                "password and any passkeys keep working.\n\n"
                f"{cancel}\n\n"
                "If this was you, finish the recovery on the same device after that time."
            ),
        }
    return {
        "subject": "A password reset is waiting on your DossierMD account",
        "text": (
            "Someone used the reset link sent to this address. Unless it is cancelled, the "
            f"new password takes effect on {when}, every device is signed out and your "
            "passkeys are removed. Until then nothing changes: your current password and any "
            "passkeys keep working.\n\n"
            f"{cancel}\n\n"
            "If this was you, there is nothing else to do."
        ),
    }


async def apply_reset_locked(
    session: AsyncSession,
    user: User,
    *,
    password_hash: str,
    now: datetime,
    locked: core.LockedUserSessions | None = None,
) -> None:
    """Exactly what a reset applies: password, inbox proof, one-bump session cut, PAT revocation,
    passkey removal and audit. The account and its session state are locked; flush only."""
    user.password_hash = password_hash
    if user.email_verified_at is None:
        user.email_verified_at = now  # the link went to this very address (em matched)
    if get_settings().session_mode == "enforce":
        await core.revoke_user_sessions_locked(
            session, user=user, now=now, reason="password_reset", locked=locked
        )
    else:
        user.token_version += 1
    await revoke_all_for_user(
        session, user.id, principal=Principal.user(str(user.id)), reason="password reset"
    )
    await revoke_all_passkeys(session, user.id)
    await ev.discard_user_challenges(session, user.id)  # a pending email change ends
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(user.id),
        action=AuditAction.password_change,
        reason="reset",
    )


def _opaque_still_bound(user: User, hold: PasswordResetHold) -> bool:
    """As ``_still_bound``, but an authenticator app does not void the hold: it stays
    enrolled through a zero-knowledge reset and is still asked for at sign-in."""
    return (
        user.is_active
        and not user.is_demo
        and hold.password_fingerprint == password_fingerprint(user)
        and hold.email_fingerprint == email_fingerprint(user.email)
    )


def _still_bound(user: User, hold: PasswordResetHold) -> bool:
    return (
        user.is_active
        and not user.is_demo
        and not user.totp_enabled
        and hold.password_fingerprint == password_fingerprint(user)
        and hold.email_fingerprint == email_fingerprint(user.email)
    )


def _adopt_unstamped_stage(user: User, hold: PasswordResetHold) -> None:
    """A reset staged before stages carried ``staged_cred_version`` has none. It was staged
    against the credential current at the time, under the account lock, together with this
    hold, whose ``password_fingerprint`` covers the OPAQUE credential version and record. If
    that fingerprint still matches, the credential provably has not changed since, so the
    stage is stamped with the current version; otherwise it is left unstamped (and
    cancelled, with a mail, by the caller)."""
    staged = user.staged_credential
    if (
        isinstance(staged, dict)
        and "staged_cred_version" not in staged
        and staged.get("kind") == STAGED_RESET
        and staged.get("hold_id") == str(hold.id)
        and hold.password_fingerprint == password_fingerprint(user)
    ):
        user.staged_credential = {**staged, "staged_cred_version": user.opaque_cred_version}


_SIGN_IN_CHANGED = (
    "your sign-in settings changed after it was requested, or it could not be checked against them"
)
_FAMILY_KEY_CHANGED = "a family's encryption key changed after it was requested"


async def _refuse_release(session: AsyncSession, user: User, why: str) -> None:
    """Cancel a due reset that cannot apply, and tell the owner. Never silent: they were
    promised a new password at ``release_at``. Commits."""
    email, user_id, told = user.email, user.id, user.is_active and not user.is_demo
    await cancel_hold(session, user_id, reason=CANCELLED_AT_RELEASE)
    await session.commit()
    if told:
        _send_stage_dropped_mail(email, user_id, why)


def _send_stage_dropped_mail(email: str, user_id: UUID, why: str) -> None:
    """After the commit: a waiting reset that could not apply was cancelled. No health data.
    Spawned, never awaited: an SMTP stall must not hold up the minute cron's batch."""
    spawn_email(
        send_email(
            MailIntent("security", email, str(uuid4()), user_id, None),
            subject="A waiting password reset on your DossierMD account was cancelled",
            text=(
                "A password reset that was waiting on your DossierMD account has been "
                f"cancelled instead of applied: {why}. The reset changed nothing about your "
                "account, and your current password keeps working.\n\n"
                "If you still need to reset your password, request a new reset link. If you "
                "did not ask for a reset, review Settings → Security."
            ),
        ),
        label="password-reset-stage-dropped",
    )


async def _release_one(session: AsyncSession, redis: Any, user_id: UUID, now: datetime) -> bool:
    """Account, then the due hold. One commit per hold, so a bad row never blocks the rest.
    A zero-knowledge reset also writes family-key wraps, so its families are locked first
    (family locks precede the account row everywhere)."""
    peek = await session.get(User, user_id, populate_existing=True)
    family_ids: set[UUID] = set()
    if peek is not None and peek.opaque_record is not None:
        family_ids = await reset_family_ids(session, user_id, peek.staged_credential)
        await session.rollback()
        await acquire_family_crypto_locks(session, family_ids)
    user = await session.scalar(
        select(User)
        .where(User.id == user_id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    hold = await _locked_hold(session, user_id, skip_locked=True) if user is not None else None
    if user is None or hold is None or _utc(hold.release_at) > now:
        await session.rollback()
        return False
    staged = None
    if user.opaque_record is not None:
        _adopt_unstamped_stage(user, hold)
        if user.staged_credential is not None and staged_for_current_credential(user) is None:
            # Staged against a credential that has changed since (or one that cannot be shown
            # unchanged): it can never apply. Cancelled, and the owner is told; never silent.
            await _refuse_release(session, user, _SIGN_IN_CHANGED)
            return False
        staged = staged_reset_for(user, hold)
        # A recovery-escrow hold stages nothing: its release is the client's own call.
        if staged is None or await reset_family_ids(session, user_id, staged) != family_ids:
            await session.rollback()
            return False
    if not (_opaque_still_bound(user, hold) if staged is not None else _still_bound(user, hold)):
        await _refuse_release(session, user, _SIGN_IN_CHANGED)
        return False
    if staged is not None and await unprotected_sole_families(session, user_id, staged):
        # A family only this login can open would lose its last usable wrap (its key rotated
        # since the stage, or this login became the sole holder). Refuse and CANCEL: nothing
        # is deleted or replaced, and a stage for an old key can never become valid by
        # waiting. A new reset must prove the current key.
        await _refuse_release(session, user, _FAMILY_KEY_CHANGED)
        return False
    prior_epoch, email = auth_links.auth_credential_epoch(user), user.email
    was_unverified = user.email_verified_at is None
    locked = None
    if get_settings().session_mode == "enforce":
        locked = await core.lock_user_session_state_locked(session, user=user)
    for model in (PersonalAccessToken, WebauthnCredential):
        await session.execute(
            select(model.id).where(model.user_id == user_id).order_by(model.id).with_for_update()
        )
    if staged is not None:
        await apply_opaque_reset_locked(session, user, staged, now=now, locked=locked)
    else:
        await apply_reset_locked(
            session, user, password_hash=hold.password_hash, now=now, locked=locked
        )
    await session.delete(hold)
    await record_audit(
        session,
        actor_type=ActorType.worker,
        actor_id=str(user_id),
        action=AuditAction.password_reset_hold_released,
    )
    await session.commit()
    emit(SignalKind.RESET_COMPLETED, user_id=user_id)
    if redis is not None:
        await auth_links.invalidate_auth_links(redis, email=email, credential_epoch=prior_epoch)
        with contextlib.suppress(Exception):  # realtime is best-effort
            if was_unverified:
                for family_id in await session.scalars(
                    select(Membership.family_id).where(Membership.user_id == user_id)
                ):
                    await publish_change(redis, family_id, "memberships")
            await publish_user_change(redis, user_id, "profile")
    await send_email(
        MailIntent("security", email, str(uuid4()), user_id, None),
        subject="Your DossierMD password was reset",
        text=(
            "The password reset you asked for has now taken effect. Every device was signed "
            "out and your passkeys were removed. Sign in with your new password.\n\nIf this "
            "wasn't you, reset your password now and review Settings → Security."
        ),
    )
    return True


async def prune_stale_opaque_holds(session: AsyncSession, *, now: datetime | None = None) -> int:
    """Drop abandoned OPAQUE recovery-escrow holds >7 days past ``release_at``. Caller commits."""
    cutoff = (now or datetime.now(UTC)) - timedelta(days=_OPAQUE_HOLD_PRUNE_DAYS)
    stale = select(PasswordResetHold.user_id).where(PasswordResetHold.release_at < cutoff)
    for user in await session.scalars(
        select(User).where(User.id.in_(stale), User.staged_credential.is_not(None))
    ):
        user.staged_credential = None  # a stage never outlives its hold
    result = await session.execute(
        delete(PasswordResetHold).where(
            PasswordResetHold.release_at < cutoff,
            PasswordResetHold.user_id.in_(select(User.id).where(User.opaque_record.is_not(None))),
        )
    )
    return int(result.rowcount or 0)  # type: ignore[attr-defined]


async def release_due_holds(session: AsyncSession, *, redis: Any = None) -> int:
    """Minute cron. Discover due holds without a lock, then take each in the shared order:
    account, then the hold with ``SKIP LOCKED``. Returns how many were applied."""
    now = datetime.now(UTC)
    due = list(
        await session.scalars(
            select(PasswordResetHold.user_id)
            .join(User, User.id == PasswordResetHold.user_id)
            .where(
                PasswordResetHold.release_at <= now,
                # A recovery-escrow hold is finished by the device that started it (its
                # release deletes the row), never applied here: on a login without an OPAQUE
                # record this path would "reset" to the hash the hold copied and strip passkeys.
                PasswordResetHold.hsm_hold_id.is_(None),
                or_(User.opaque_record.is_(None), User.staged_credential.is_not(None)),
            )
            .order_by(PasswordResetHold.release_at)
            .limit(_RELEASE_BATCH)
        )
    )
    await session.rollback()
    released = 0
    for user_id in due:
        try:
            released += await _release_one(session, redis, user_id, now)
        except Exception:  # noqa: BLE001 - one bad row retries next minute, never blocks the rest
            await session.rollback()
            logger.warning("password reset hold release failed", exc_info=False)
    try:
        if await prune_stale_opaque_holds(session, now=now):
            await session.commit()
        else:
            await session.rollback()
    except Exception:  # noqa: BLE001 - best-effort stale hold cleanup
        await session.rollback()
    return released
