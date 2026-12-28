"""The crypto boundary.

This is the ONLY sanctioned path to plaintext family data. Supports:

1. **Zero-Standing-Key Custody (``custody_mode == "tno_v3"``):**
   ``FamilyKey.wrapped_dek`` is empty (``b""``). ``open_family_cipher`` resolves the
   ephemeral :class:`VaultKeyBundle` from the request's ``X-Vault-Grant`` (or scoped
   worker/PAT/MCP/Demo context), pre-loads any ``Envelope v3`` ``VaultBatch`` rows via
   X-Wing decapsulation + HKDF key-commitment verification, writes the ``key_unwrap``
   audit row, and zeroizes every key buffer in ``finally``.
2. **One-Way PQ Background Ingest (:func:`open_public_family_cipher`):**
   Verifies the ``Server_Seal_Key`` MAC on ``FamilyKey.pub_vault`` (or
   ``pub_vault_private``), encapsulates a fresh X-Wing ``VaultBatch``, and yields a
   write-only :class:`PublicFamilyCipher` with **zero read keys**.
3. **Legacy KMS Test Harness (``custody_mode == "legacy_kms"``):**
   Active only when ``DM_TNO_MODE=compat`` (refused when ``DM_TNO_MODE=enforce``):
   fetches (or creates) the family's wrapped DEK, asks the KMS to unwrap it (bound to
   the family id via AAD), writes a ``key_unwrap`` audit row attributing the access to
   a principal, and hands back a short-lived :class:`FamilyCipher`.

Use it as an async context manager so the unwrapped key's lifetime is scoped to
the work being done::

    async with open_family_cipher(session, family_id, principal,
                                  reason="serve record") as cipher:
        plaintext = cipher.decrypt_str(record.body_ciphertext,
                                       context=record.aad_context("body_ciphertext"))

Keep that block as small as possible. Never return the cipher (or the DEK) out
of the boundary or stash it on long-lived state.
"""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import logging
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

from fastapi import HTTPException
from sqlalchemy import event, func, or_, select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession
from sqlalchemy.orm import Session, undefer

from app.audit.log import record_audit
from app.config import get_settings
from app.extensions import demo_enabled
from app.models.audit import ActorType, AuditAction
from app.models.family import FamilyMember, Invitation, InvitationStatus, Membership, Role
from app.models.family_key import FamilyKey, FamilyMemberKey, VaultBatch
from app.security import recovery
from app.security.envelope import (
    ENVELOPE_V3,
    SLOT_PRIVATE,
    SLOT_STANDARD,
    FamilyCipher,
    LockedPrivateEpochError,
    PrivateSlotUnavailableError,
    PublicFamilyCipher,
    _CipherLease,
    decapsulate_batch_dek,
    envelope_version,
    generate_dek,
    open_graduation_batch_dek,
)
from app.security.field_aad import field_aad
from app.security.grant_context import (
    ensure_vault_bundle_checked,
    is_grant_header_request,
    note_private_omitted,
    resolve_vault_bundle_for_family,
    vault_key_epoch_mismatch_exception,
    vault_keys_not_recorded_exception,
    vault_keys_unrecorded,
    vault_pending_batches_exception,
    vault_private_key_required_exception,
)
from app.security.key_commitment import COMMITMENT_LEN, commit_private, commit_standard
from app.security.kms import get_kms, is_integrity_failure
from app.security.locks import (
    _HELD,
    _LEASES,
    _READ_HELD,
    acquire_family_crypto_lock,
    acquire_family_crypto_read_lock,
    transaction_scopes,
)
from app.security.principal import Principal
from app.security.rls import grant_session_rls_family
from app.security.vault_grant import VaultKeyBundle
from app.security.xwing import XWING_PK_LEN, XWingKeyPair, xwing_keygen, xwing_keygen_derand

logger = logging.getLogger("app.security.boundary")

# The DEK "generation" stamped on a freshly provisioned FamilyKey. It is bumped
# only when a family's DEK is actually replaced (see app.security.rotation
# .rotate_family_dek) — a master-key rewrap re-wraps the SAME DEK and leaves this
# untouched. Low-stakes bookkeeping: it lets an operator see which families have
# been rotated. Keep in sync with any real crypto-scheme change to the DEK itself.
CURRENT_KEY_VERSION = 1
CUSTODY_TNO_V3 = "tno_v3"
CUSTODY_LEGACY_KMS = "legacy_kms"
_V3_PREFIX_BYTE = bytes([ENVELOPE_V3])
_PUBLIC_BATCH_CACHE_KEY = "_public_batch_ciphers"
BATCH_UNWRAP_ERROR_COUNT = 0
# Rows (or offloaded blobs) a fold could not re-encrypt. Their batches are kept.
FOLD_ROW_ERROR_COUNT = 0
#: A batch whose rows failed to fold this many times is no longer a reason to fold inline:
#: without the bound every keyed write re-scanned every encrypted table for a batch that
#: cannot fold (malformed capsule, corrupt row). Counted per process (``_FOLD_FAILURES``);
#: the batch and its rows stay readable, and an explicit fold still retries it.
FOLD_MAX_FAILURES = 3
_FOLD_FAILURES: dict[uuid.UUID, int] = {}
_FOLD_FAILURES_MAX_ENTRIES = 10_000
#: Rows of one transaction share its start time; the slack is for databases that stamp each row.
_SAME_ARRIVAL = datetime.timedelta(minutes=1)
#: A fold holds the family's lock: after this long on failed calls to one store it stops asking
#: that store, and leaves the emails that need it, and their batches, for a later fold.
_FOLD_STORE_WAIT_S = 10.0
#: Pending one-way batches a family may hold before a keyless writer is refused with 428
#: ``vault_pending_batches`` (unlock to fold them). Each open loads every capsule (~1.1 KB),
#: so the set must stay bounded. Generous: weeks of 15-minute background syncs. Any keyed
#: request folds (reads included, see ``_keyed_read_should_fold``), so the count only
#: grows while nobody with the family's keys uses it at all.
MAX_PENDING_VAULT_BATCHES = 2000
#: Outsider writers (forwarded mail, public intake submitters, another family's shares) have
#: their own, smaller allowance: they can never use up the family's own one, so a stranger
#: cannot stop a family's phones and connectors from syncing. Counted separately
#: (``VaultBatch.outsider``) and refused with the same 428 ``vault_pending_batches``.
MAX_OUTSIDER_PENDING_VAULT_BATCHES = 200


def _note_batch_fold_failure(batch_id: uuid.UUID) -> None:
    while len(_FOLD_FAILURES) >= _FOLD_FAILURES_MAX_ENTRIES and batch_id not in _FOLD_FAILURES:
        _FOLD_FAILURES.pop(next(iter(_FOLD_FAILURES)), None)
    _FOLD_FAILURES[batch_id] = _FOLD_FAILURES.get(batch_id, 0) + 1


def _batch_fold_exhausted(batch_id: uuid.UUID) -> bool:
    return _FOLD_FAILURES.get(batch_id, 0) >= FOLD_MAX_FAILURES


def _has_foldable_batch(cipher: _TnoFamilyCipher) -> bool:
    """A pending batch this cipher could actually fold and that has not exhausted its tries.

    A private-slot batch needs the private seed and key; without them it can never be folded
    here, so it must not trigger a fold on every write either."""
    for bid, b_slot, _capsule, _tag in cipher._pending_batches.values():
        if _batch_fold_exhausted(bid):
            continue
        if b_slot == SLOT_PRIVATE:
            if cipher._priv_vault_private_seed is not None and cipher.has_private_key:
                return True
        elif cipher._priv_vault_seed is not None:
            return True
    return False


@event.listens_for(Session, "after_transaction_end")
def _clear_public_batch_ciphers(session: Session, transaction: Any) -> None:
    cache: dict[Any, tuple[Any, PublicFamilyCipher, VaultBatch]] | None = session.info.get(
        _PUBLIC_BATCH_CACHE_KEY
    )
    if not cache:
        return
    if transaction.parent is None:
        for _, pub_cipher, _ in cache.values():
            pub_cipher.close()
        cache.clear()
        return
    stale_keys = [k for k, (tx, _, _) in cache.items() if tx is transaction]
    for k in stale_keys:
        _, pub_cipher, _ = cache.pop(k)
        pub_cipher.close()


async def compute_pub_vault_mac(
    family_id: uuid.UUID,
    *,
    key_epoch: int,
    slot: int,
    pub_vault: bytes,
) -> bytes:
    """The ``Server_Seal_Key`` MAC protecting ``pub_vault`` against a database swap.

    ONE derivation, owned by :mod:`app.security.khs_client`: the key service computes it when
    ``DM_KMS_BACKEND=service``; otherwise the same HKDF of the master key the key service
    uses. The API holds no second key for it.
    """
    from app.security.khs_client import get_khs_client

    return await get_khs_client().compute_pub_vault_mac(
        family_id=family_id,
        key_epoch=key_epoch,
        slot=slot,
        pub_vault=pub_vault,
    )


async def verify_pub_vault_mac(
    family_id: uuid.UUID,
    *,
    key_epoch: int,
    slot: int,
    pub_vault: bytes,
    stored_sig: bytes | None,
) -> None:
    if len(pub_vault) != XWING_PK_LEN:
        raise PermissionError("invalid pub_vault length")
    if not stored_sig or len(stored_sig) < 32:
        raise PermissionError("missing pub_vault authenticity tag")
    from app.security.khs_client import get_khs_client

    # Last 32 bytes carry the server MAC; optional leading 64 bytes carry Owner Ed25519 sig.
    valid = await get_khs_client().verify_pub_vault_mac(
        family_id,
        key_epoch,
        slot,
        pub_vault,
        stored_sig[-32:],
    )
    if not valid:
        raise PermissionError("pub_vault authenticity MAC verification failed")


def invalidate_family_ciphers(session: AsyncSession, family_id: uuid.UUID) -> None:
    for cipher in session.info.get(_LEASES, []):
        if cipher.family_id == str(family_id):
            cipher.close()
    # The transaction that moved the family's keys is the one authority on its epoch: the
    # commit-time fence does not hold the leases it just closed against it.
    session.info.get(_WRITE_EPOCHS, {}).pop(family_id, None)


# --- The commit-time fence ------------------------------------------------------------------------
#
# A write lease records the family's key epoch it was opened at. When the root transaction
# commits, every recorded family's epoch is read again (FOR SHARE on PostgreSQL, so a rotation
# committing now waits for this commit or this commit waits for it), and a lease opened at an
# older epoch refuses the commit: anything it wrote is under keys the family has retired. The
# client refreshes its keys and retries, as for any other 428 ``vault_key_epoch_mismatch``.
# SQLite has no row lock; there the read is the check, which is enough for one writer at a time.

_WRITE_EPOCHS = "tno_write_epochs"


class StaleKeyEpochError(HTTPException):
    """A write opened under a family key epoch the family has since left."""


def _record_write_epoch(session: AsyncSession, family_id: uuid.UUID, epoch: int) -> None:
    epochs: dict[uuid.UUID, int] = session.info.setdefault(_WRITE_EPOCHS, {})
    epochs[family_id] = min(epochs.get(family_id, epoch), epoch)


@event.listens_for(Session, "before_commit")
def _fence_stale_key_epochs(session: Session) -> None:
    epochs: dict[uuid.UUID, int] | None = session.info.get(_WRITE_EPOCHS)
    if not epochs or session.in_nested_transaction():
        return
    stmt = select(FamilyKey.family_id, FamilyKey.key_epoch).where(
        FamilyKey.family_id.in_(sorted(epochs, key=str))
    )
    bind = session.get_bind()
    if bind.dialect.name == "postgresql":
        stmt = stmt.with_for_update(read=True)
    with session.no_autoflush:
        current = {fid: epoch for fid, epoch in session.execute(stmt).all()}
    for family_id in sorted(epochs, key=str):
        now = current.get(family_id)
        if now is not None and epochs[family_id] < now:
            exc = vault_key_epoch_mismatch_exception(
                family_id=family_id,
                expected_key_epoch=now,
                actual_key_epoch=epochs[family_id],
            )
            raise StaleKeyEpochError(
                status_code=exc.status_code, detail=exc.detail, headers=exc.headers
            )


@event.listens_for(Session, "after_transaction_end")
def _clear_write_epochs(session: Session, transaction: Any) -> None:
    if transaction.parent is None:
        session.info.pop(_WRITE_EPOCHS, None)


def recovery_preparation_engine(session: AsyncSession) -> AsyncEngine | None:
    bind = session.bind
    engine = bind.engine if isinstance(bind, AsyncConnection) else bind
    return engine if engine is not None and engine.dialect.name == "postgresql" else None


def require_recovery_preparation_phase(session: AsyncSession) -> None:
    if (
        session.info.get(_HELD)
        or session.info.get(_READ_HELD)
        or session.info.get("crypto_target_locked")
        or session.new
        or session.dirty
        or session.deleted
    ):
        raise RuntimeError("prepare recovery material before locks or mutations")


@asynccontextmanager
async def prepared_recovery_wrap(
    session: AsyncSession,
    family_id: uuid.UUID,
    prepared: recovery.PreparedRecoveryWrap | None,
) -> AsyncIterator[recovery.PreparedRecoveryWrap]:
    if prepared is None:
        require_recovery_preparation_phase(session)
        prepared = await recovery.prepare_recovery_wrap(
            family_id, family_engine=recovery_preparation_engine(session)
        )
    try:
        if prepared.family_id != family_id or prepared._closed:
            raise PermissionError("recovery material belongs to another family or is closed")
        yield prepared
    finally:
        prepared.close()


def _aad(family_id: uuid.UUID) -> bytes:
    return f"family:{family_id}".encode()


RecoveryKdf = Callable[
    [Callable[[], recovery.PreparedRecoveryWrap]], Awaitable[recovery.PreparedRecoveryWrap]
]


async def provision_tno_family_key(
    session: AsyncSession,
    family_id: uuid.UUID,
    *,
    owner_user_id: uuid.UUID,
    wrapped_vk: bytes,
    owner_signature: bytes = b"",
    pub_vault: bytes,
    pub_vault_owner_sig: bytes = b"",
    pub_vault_private: bytes | None = None,
    pub_vault_private_owner_sig: bytes = b"",
    recovery_salt: bytes | None = None,
    recovery_wrapped_dek: bytes | None = None,
    recovery_hsm_wrapped: bytes | None = None,
    strict_tno: bool = False,
    kc_std: bytes | None = None,
    kc_priv: bytes | None = None,
) -> FamilyKey:
    """Provision a Zero-Standing-Key (``tno_v3``) family vault with ``wrapped_dek = b""``.

    ``kc_std`` / ``kc_priv`` are the epoch-1 key commitments, computed by the device that made the
    keys. A family stored without them can read but never write."""
    for name, value in (("kc_std", kc_std), ("kc_priv", kc_priv)):
        if value is not None and len(value) != COMMITMENT_LEN:
            raise ValueError(f"{name} must be a {COMMITMENT_LEN}-byte key commitment")
    if len(pub_vault) != XWING_PK_LEN:
        raise ValueError("pub_vault must be a 1,216-byte X-Wing public key")
    if pub_vault_private is not None and len(pub_vault_private) != XWING_PK_LEN:
        raise ValueError("pub_vault_private must be a 1,216-byte X-Wing public key")

    await acquire_family_crypto_lock(session, family_id, blocking=True)
    with session.no_autoflush:
        existing = await session.scalar(
            select(FamilyKey.id).where(FamilyKey.family_id == family_id)
        )
    if existing is not None:
        raise ValueError("family encryption key already exists")

    pv_mac = await compute_pub_vault_mac(
        family_id, key_epoch=1, slot=SLOT_STANDARD, pub_vault=pub_vault
    )
    pvp_sig: bytes | None = None
    if pub_vault_private is not None:
        pvp_mac = await compute_pub_vault_mac(
            family_id, key_epoch=1, slot=SLOT_PRIVATE, pub_vault=pub_vault_private
        )
        pvp_sig = pub_vault_private_owner_sig + pvp_mac

    key = FamilyKey(
        family_id=family_id,
        wrapped_dek=b"",
        key_version=CURRENT_KEY_VERSION,
        custody_mode=CUSTODY_TNO_V3,
        key_epoch=1,
        pub_vault=pub_vault,
        pub_vault_sig=pub_vault_owner_sig + pv_mac,
        pub_vault_private=pub_vault_private,
        pub_vault_private_sig=pvp_sig,
        recovery_hsm_wrapped=None if strict_tno else recovery_hsm_wrapped,
        recovery_escrow_owner_id=(
            owner_user_id if recovery_hsm_wrapped is not None and not strict_tno else None
        ),
        strict_tno=strict_tno,
        recovery_salt=recovery_salt,
        recovery_wrapped_dek=recovery_wrapped_dek,
        recovery_holder_user_id=owner_user_id if recovery_wrapped_dek else None,
        kc_std=kc_std,
        kc_priv=kc_priv,
    )
    session.add(key)
    session.add(
        FamilyMemberKey(
            family_id=family_id,
            user_id=owner_user_id,
            key_epoch=1,
            wrapped_vk=wrapped_vk,
            signer_user_id=owner_user_id,
            signature=owner_signature,
        )
    )
    await session.flush()
    return key


def deterministic_demo_vault_bundle(family_id: uuid.UUID, *, key_epoch: int = 1) -> VaultKeyBundle:
    """Return the deterministic public ``VaultKeyBundle`` for a read-only demo family."""
    fid_bytes = str(family_id).encode("ascii")
    return VaultKeyBundle(
        family_id=family_id,
        key_epoch=key_epoch,
        dk_standard=bytearray(hashlib.sha256(b"demo-tno-dk-std|" + fid_bytes).digest()),
        dk_private=bytearray(hashlib.sha256(b"demo-tno-dk-priv|" + fid_bytes).digest()),
        priv_vault_seed=bytearray(hashlib.sha256(b"demo-tno-pv-std|" + fid_bytes).digest()),
        priv_vault_private_seed=bytearray(
            hashlib.sha256(b"demo-tno-pv-priv|" + fid_bytes).digest()
        ),
    )


async def provision_demo_tno_family_key(
    session: AsyncSession,
    family_id: uuid.UUID,
    *,
    owner_user_id: uuid.UUID,
) -> tuple[FamilyKey, str]:
    """Provision a ``CUSTODY_TNO_V3`` ``FamilyKey`` for a synthetic ``is_demo`` family with
    zero KMS calls, so seeding a demo runs natively under ``DM_TNO_MODE=enforce``."""
    bundle = deterministic_demo_vault_bundle(family_id, key_epoch=1)
    pv_kp = None
    pvp_kp = None
    try:
        assert bundle.priv_vault_seed is not None and bundle.priv_vault_private_seed is not None  # noqa: S101
        assert bundle.dk_private is not None  # noqa: S101
        pv_kp = xwing_keygen_derand(bytes(bundle.priv_vault_seed))
        pvp_kp = xwing_keygen_derand(bytes(bundle.priv_vault_private_seed))
        key = await provision_tno_family_key(
            session,
            family_id=family_id,
            owner_user_id=owner_user_id,
            pub_vault=pv_kp.public_key,
            pub_vault_owner_sig=b"\x00" * 64,
            pub_vault_private=pvp_kp.public_key,
            pub_vault_private_owner_sig=b"\x00" * 64,
            wrapped_vk=b"\x00" * 1276,
            owner_signature=b"\x00" * 64,
            strict_tno=True,
            # The server derives a demo family's keys, so it computes their commitments.
            kc_std=commit_standard(bundle.dk_standard, family_id, 1),
            kc_priv=commit_private(bundle.dk_private, family_id, 1),
        )
        return key, "demo-recovery-unused"
    finally:
        if pv_kp is not None:
            pv_kp.zeroize()
        if pvp_kp is not None:
            pvp_kp.zeroize()
        bundle.zeroize()


async def _is_demo_only_family(session: AsyncSession, family_id: uuid.UUID) -> bool:
    """True ONLY when demo mode is enabled, ``family_id`` has at least one ``Role.owner``,
    and EVERY member login on the family is marked ``User.is_demo == True``."""
    if not demo_enabled():
        return False
    from app.models.user import User

    rows = (
        await session.execute(
            select(User.is_demo, Membership.role)
            .join(Membership, Membership.user_id == User.id)
            .where(Membership.family_id == family_id)
        )
    ).all()
    return (
        bool(rows)
        and any(role == Role.owner for _, role in rows)
        and all(bool(is_demo) for is_demo, _ in rows)
    )


async def provision_family_key(
    session: AsyncSession,
    family_id: uuid.UUID,
    *,
    recovery_holder_user_id: uuid.UUID | None = None,
    prepared: recovery.PreparedRecoveryWrap | None = None,
) -> tuple[FamilyKey, str]:
    """Create a freshly wrapped DEK for a new family (legacy KMS test mode).

    Returns the stored key row and the one-time **recovery code** — surface the
    code to the user exactly once and never persist it server-side.
    """
    if get_settings().tno_mode == "enforce":
        raise RuntimeError("legacy KMS provisioning is disabled when DM_TNO_MODE=enforce")
    async with prepared_recovery_wrap(session, family_id, prepared) as prepared:
        await acquire_family_crypto_lock(session, family_id, blocking=True)
        with session.no_autoflush:
            existing = await session.scalar(
                select(FamilyKey.id).where(FamilyKey.family_id == family_id)
            )
        if existing is not None:
            raise ValueError("family encryption key already exists")
        dek = generate_dek()
        recovery_code = prepared.phrase
        salt, recovery_wrapped = recovery.wrap_dek_prepared(dek, prepared)
        key = FamilyKey(
            family_id=family_id,
            wrapped_dek=await get_kms().wrap_async(dek, aad=_aad(family_id)),
            key_version=CURRENT_KEY_VERSION,
            custody_mode=CUSTODY_LEGACY_KMS,
            recovery_salt=salt,
            recovery_wrapped_dek=recovery_wrapped,
            recovery_holder_user_id=recovery_holder_user_id,
        )
        session.add(key)
        return key, recovery_code


async def rewrap_from_recovery(
    session: AsyncSession,
    family_id: uuid.UUID,
    recovery_code: str,
    *,
    wrapped_recovery_dek: bytes,
    recovery_salt: bytes,
    prepared: recovery.PreparedRecoveryUnwrap | None = None,
) -> FamilyKey:
    """Restore-path: recover the DEK from a recovery code and re-wrap it under
    THIS instance's KMS master key. Used by backup restore and account recovery,
    where the original KMS master key is unavailable. Raises on a wrong code.
    """
    if prepared is None:
        require_recovery_preparation_phase(session)
        prepared = await recovery.prepare_recovery_unwrap(
            family_id,
            recovery_code,
            recovery_salt,
            wrapped_recovery_dek,
            family_engine=recovery_preparation_engine(session),
        )
    try:
        if (
            prepared.family_id != family_id
            or prepared.salt != recovery_salt
            or prepared.wrapped != wrapped_recovery_dek
        ):
            raise PermissionError("recovery envelope changed")
        await acquire_family_crypto_lock(session, family_id, blocking=True)
        with session.no_autoflush:
            existing = await session.scalar(
                select(FamilyKey.id).where(FamilyKey.family_id == family_id)
            )
        if existing is not None:
            raise ValueError("family encryption key already exists")
        dek = recovery.unwrap_dek_prepared(prepared)
    finally:
        prepared.close()
    key = FamilyKey(
        family_id=family_id,
        wrapped_dek=await get_kms().wrap_async(dek, aad=_aad(family_id)),
        key_version=CURRENT_KEY_VERSION,
        custody_mode=CUSTODY_LEGACY_KMS,
        recovery_salt=recovery_salt,
        recovery_wrapped_dek=wrapped_recovery_dek,
    )
    session.add(key)
    # A recovery-phrase-driven key reconstruction is a sensitive key event — record it
    # independently of the caller's higher-level audit (e.g. backup_restore).
    await record_audit(
        session,
        actor_type=ActorType.system,
        actor_id="recovery",
        action=AuditAction.key_rewrap_recovery,
        family_id=family_id,
        reason="DEK reconstructed from recovery phrase",
    )
    return key


async def _unwrap_dek(row: FamilyKey, family_id: uuid.UUID) -> bytes:
    try:
        return await get_kms().unwrap_async(row.wrapped_dek, aad=_aad(family_id))
    except Exception as exc:
        _report_unwrap_failure(exc, family_id)
        raise


def _report_unwrap_failure(exc: Exception, family_id: uuid.UUID) -> None:
    # Guarded because callers branch on the exception this runs beside: a broken sensor must not
    # replace it.
    try:
        if is_integrity_failure(exc):
            from app.services.secops import SignalKind, emit

            emit(SignalKind.KMS_INTEGRITY, target_ref=str(family_id))
    except Exception:  # noqa: BLE001, S110
        pass


def _wrap_v3_recovery_sync(
    family_id: uuid.UUID,
    phrase: str,
    raw_128: bytes,
) -> tuple[bytes, bytes]:
    from app.security.opaque import wrap_recovery_v4

    return wrap_recovery_v4(family_id, phrase, raw_128)


async def reissue_recovery_phrase(
    session: AsyncSession,
    family_id: uuid.UUID,
    *,
    actor_id: str,
    prepared: recovery.PreparedRecoveryWrap | None = None,
) -> str:
    """Invalidate a family's recovery phrase and mint a fresh one.

    Unwraps the DEK (or resolves the current ``tno_v3`` vault bundle), wraps it under a
    NEW phrase-derived key, and replaces the stored recovery wrap in place. The previous
    phrase can no longer unwrap anything — that is the point (e.g. the phrase was lost or
    exposed). Returns the new phrase; surface it to the user exactly once and never
    persist it server-side.
    """
    async with prepared_recovery_wrap(session, family_id, prepared) as prepared:
        await acquire_family_crypto_lock(session, family_id, blocking=True)
        row = (
            await session.execute(
                select(FamilyKey)
                .where(FamilyKey.family_id == family_id)
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if row is None:
            raise LookupError(f"no encryption key provisioned for family {family_id}")
        phrase = prepared.phrase
        if row.custody_mode == CUSTODY_TNO_V3:
            bundle = resolve_vault_bundle_for_family(family_id)
            try:
                if bundle.key_epoch != row.key_epoch:
                    raise vault_key_epoch_mismatch_exception(
                        family_id=family_id,
                        expected_key_epoch=row.key_epoch,
                        actual_key_epoch=bundle.key_epoch,
                    )
                if bundle.priv_vault_seed is None:
                    raise PermissionError(
                        "vault seed material is required to reissue recovery phrase"
                    )
                if bundle.dk_private is None or bundle.priv_vault_private_seed is None:
                    raise PrivateSlotUnavailableError(
                        "private vault key material is required to reissue recovery phrase"
                    )
                raw_128 = (
                    bytes(bundle.dk_standard)
                    + bytes(bundle.priv_vault_seed)
                    + bytes(bundle.dk_private)
                    + bytes(bundle.priv_vault_private_seed)
                )
            finally:
                bundle.zeroize()
            salt, wrapped = await asyncio.to_thread(
                _wrap_v3_recovery_sync, family_id, phrase, raw_128
            )
            del raw_128
        else:
            dek = await _unwrap_dek(row, family_id)
            salt, wrapped = recovery.wrap_dek_prepared(dek, prepared)
        row.recovery_salt = salt
        row.recovery_wrapped_dek = wrapped
        # The new phrase is shown only to whoever re-authenticated for it. Account recovery trusts
        # it again only when that is an OWNER of the family: an admin may reissue (a backup restore
        # needs a current phrase), but a phrase shown to them must not reset the owner's password
        # (see FamilyKey.recovery_phrase_disclosed).
        reissued_by_owner = (
            await session.execute(
                select(Membership.id).where(
                    Membership.family_id == family_id,
                    Membership.user_id == uuid.UUID(actor_id),
                    Membership.role == Role.owner,
                )
            )
        ).first() is not None
        row.recovery_phrase_disclosed = not reissued_by_owner
        if not reissued_by_owner and row.recovery_holder_user_id is not None:
            from app.services.units import clear_recovery_holder

            await clear_recovery_holder(
                session, family_id, row.recovery_holder_user_id, notify_holder=True
            )
        row.recovery_holder_user_id = uuid.UUID(actor_id) if reissued_by_owner else None
        # A recovery-wrap rotation is a sensitive key event — audited like the restore path.
        await record_audit(
            session,
            actor_type=ActorType.user,
            actor_id=actor_id,
            action=AuditAction.key_rewrap_recovery,
            family_id=family_id,
            reason="recovery phrase reissued (previous phrase invalidated)",
        )
        return phrase


# Never a key slot (1 standard, 2 private, 4 journal), so this MAC can't pass as a family key's.
_GRADUATION_MAC_SLOT = 3


async def mint_graduation_key(family_id: uuid.UUID, *, key_epoch: int) -> tuple[bytes, bytearray]:
    """A new link's own key: ``Invitation.graduation_key`` (the public key and the server MAC
    over it) and the seed, which goes only into the link's sealed bundle."""
    keypair = xwing_keygen()
    try:
        pub, seed = keypair.public_key, bytearray(keypair.seed)
    finally:
        keypair.zeroize()
    mac = await compute_pub_vault_mac(
        family_id, key_epoch=key_epoch, slot=_GRADUATION_MAC_SLOT, pub_vault=pub
    )
    return pub + mac, seed


async def _graduation_pub(
    session: AsyncSession, family_id: uuid.UUID, member_id: uuid.UUID, *, key_epoch: int
) -> bytes | None:
    """The key of the person's pending graduation link. Without this copy, entries stored after
    the link was made would block the handover until someone with the family's keys reads them.

    A key that fails its MAC (not made by this server for this family) is not used, and
    the entry is still stored: the handover then waits, as for any entry the link can't open."""
    with session.no_autoflush:
        stored = await session.scalar(
            select(Invitation.graduation_key).where(
                Invitation.family_id == family_id,
                Invitation.member_id == member_id,
                Invitation.kind == "graduation",
                Invitation.status == InvitationStatus.pending,
                Invitation.expires_at > datetime.datetime.now(datetime.UTC),
                Invitation.wrapped_graduation_bundle.is_not(None),
                Invitation.graduation_key.is_not(None),
            )
        )
    if stored is None:
        return None
    pub, mac = stored[:XWING_PK_LEN], stored[XWING_PK_LEN:]
    try:
        await verify_pub_vault_mac(
            family_id,
            key_epoch=key_epoch,
            slot=_GRADUATION_MAC_SLOT,
            pub_vault=pub,
            stored_sig=mac,
        )
    except PermissionError:
        logger.warning("graduation key refused: bad authenticity tag family=%s", family_id)
        return None
    return pub


@asynccontextmanager
async def open_public_family_cipher(
    session: AsyncSession,
    family_id: uuid.UUID,
    *,
    member_id: uuid.UUID | None = None,
    private: bool = False,
    outsider: bool = False,
) -> AsyncIterator[PublicFamilyCipher]:
    """Open a write-only ``Envelope v3`` batch cipher sealed to ``pub_vault`` (zero read keys).

    ``outsider``: the writer is not one of the family's own devices or connectors (forwarded
    mail, a public intake submitter, another family's share). Its batches count against the
    separate ``MAX_OUTSIDER_PENDING_VAULT_BATCHES`` allowance only.

    Reuses one open ``VaultBatch`` per ``(family_id, slot, member_id)`` for the duration of
    the current SQLAlchemy transaction; the transaction-end listener closes and zeroizes
    cached batch keys on commit, rollback, or session close.
    """
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    slot = SLOT_PRIVATE if private else SLOT_STANDARD
    tx = session.sync_session.get_nested_transaction() or session.sync_session.get_transaction()
    cache_key = (family_id, slot, member_id, outsider)
    cache: dict[Any, tuple[Any, PublicFamilyCipher, VaultBatch]] = session.info.setdefault(
        _PUBLIC_BATCH_CACHE_KEY, {}
    )
    cached = cache.get(cache_key)
    if cached is not None and cached[0] is tx and not cached[1]._closed:
        await grant_session_rls_family(session, family_id)
        yield cached[1]
        return

    with session.no_autoflush:
        row = await session.scalar(
            select(FamilyKey)
            .where(FamilyKey.family_id == family_id)
            .execution_options(populate_existing=True)
        )
    if row is None:
        raise LookupError(f"no encryption key provisioned for family {family_id}")
    pending_count = await session.scalar(
        select(func.count())
        .select_from(VaultBatch)
        .where(VaultBatch.family_id == family_id, VaultBatch.outsider == outsider)
    )
    cap = MAX_OUTSIDER_PENDING_VAULT_BATCHES if outsider else MAX_PENDING_VAULT_BATCHES
    if int(pending_count or 0) >= cap:
        # Unbounded growth makes every later open slower; the writer must wait until someone
        # with the family's keys folds the backlog. The same 428 a keyed read of an unfolded
        # backlog answers, so clients already know it means "unlock the vault".
        logger.warning(
            "one-way write refused: %d pending vault batches family=%s outsider=%s",
            pending_count,
            family_id,
            outsider,
        )
        raise vault_pending_batches_exception(
            family_id=family_id,
            slot=SLOT_PRIVATE if private else SLOT_STANDARD,
            message="Too many pending one-way vault batches; unlock the vault to fold them.",
        )
    target_pub = row.pub_vault_private if private else row.pub_vault
    target_sig = row.pub_vault_private_sig if private else row.pub_vault_sig
    if target_pub is None:
        raise PermissionError(f"family {family_id} has no public vault key for slot {slot}")
    await verify_pub_vault_mac(
        family_id,
        key_epoch=row.key_epoch,
        slot=slot,
        pub_vault=target_pub,
        stored_sig=target_sig,
    )
    await grant_session_rls_family(session, family_id)
    graduation_pub = None
    if member_id is not None and slot == SLOT_STANDARD and not outsider:
        graduation_pub = await _graduation_pub(
            session, family_id, member_id, key_epoch=row.key_epoch
        )
    pub_cipher = PublicFamilyCipher.open_batch(
        family_id=str(family_id),
        pub_vault=target_pub,
        slot=slot,
        graduation_pub=graduation_pub,
    )
    batch = VaultBatch(
        id=pub_cipher.batch_id,
        family_id=family_id,
        member_id=member_id,
        slot=slot,
        kem_capsule=pub_cipher.kem_ciphertext,
        commit_tag=pub_cipher.commit_tag,
        graduation_wrap=pub_cipher.graduation_wrap,
        outsider=outsider,
    )
    session.add(batch)
    await session.flush()
    pub_cipher._vault_batch = batch  # type: ignore[attr-defined]
    if tx is not None:
        cache[cache_key] = (tx, pub_cipher, batch)
    try:
        yield pub_cipher
    except BaseException:
        if cache.get(cache_key) == (tx, pub_cipher, batch):
            cache.pop(cache_key, None)
        pub_cipher.close()
        raise
    finally:
        if tx is None:
            pub_cipher.close()


class _TnoFamilyCipher(FamilyCipher):
    """``tno_v3`` cipher with lazy per-batch X-Wing decapsulation and HTTP 428 retry hints."""

    def __init__(
        self,
        *,
        family_id: str,
        _dek: bytearray,
        key_version: int | None = None,
        _lease: _CipherLease | None = None,
        _dk_private: bytearray | None = None,
        key_epoch: int = 1,
        strict_versioned: bool = True,
        priv_vault_seed: bytearray | None = None,
        priv_vault_private_seed: bytearray | None = None,
        pending_batches: dict[bytes, tuple[uuid.UUID, int, bytes, bytes]] | None = None,
        graduation_seed: bytearray | None = None,
        graduation_wraps: dict[bytes, tuple[bytes, bytes]] | None = None,
        can_retry_private: bool = False,
        no_private_key: bool = False,
    ) -> None:
        super().__init__(
            family_id=family_id,
            _dek=_dek,
            key_version=key_version,
            _lease=_lease,
            _dk_private=_dk_private,
            key_epoch=key_epoch,
            strict_versioned=strict_versioned,
        )
        self._priv_vault_seed = priv_vault_seed
        self._priv_vault_private_seed = priv_vault_private_seed
        self._pending_batches: dict[bytes, tuple[uuid.UUID, int, bytes, bytes]] = (
            pending_batches if pending_batches is not None else {}
        )
        self._graduation_seed = graduation_seed
        self._graduation_wraps = graduation_wraps if graduation_wraps is not None else {}
        self._std_kp: XWingKeyPair | None = None
        self._priv_kp: XWingKeyPair | None = None
        # Whether a private row this cipher cannot open is worth asking the device about. A
        # device that says it holds no private key gets the plain error instead, which every
        # list answers by leaving the row out.
        self._can_retry_private = can_retry_private
        self._no_private_key = no_private_key
        self.batch_unwrap_errors = 0

    def close(self) -> None:
        if self._priv_vault_seed is not None:
            self._priv_vault_seed[:] = b"\x00" * len(self._priv_vault_seed)
            self._priv_vault_seed = None
        if self._priv_vault_private_seed is not None:
            self._priv_vault_private_seed[:] = b"\x00" * len(self._priv_vault_private_seed)
            self._priv_vault_private_seed = None
        if self._graduation_seed is not None:
            self._graduation_seed[:] = b"\x00" * len(self._graduation_seed)
            self._graduation_seed = None
        self._graduation_wraps.clear()
        if self._std_kp is not None:
            self._std_kp.zeroize()
            self._std_kp = None
        if self._priv_kp is not None:
            self._priv_kp.zeroize()
            self._priv_kp = None
        self._pending_batches.clear()
        super().close()

    def _resolve_slot_key(self, slot: int, epoch: int) -> bytes:
        try:
            return super()._resolve_slot_key(slot, epoch)
        except PrivateSlotUnavailableError:
            if self._can_retry_private:
                raise vault_private_key_required_exception(
                    family_id=uuid.UUID(self.family_id)
                ) from None
            if self._no_private_key:
                note_private_omitted()
            raise
        except LockedPrivateEpochError:
            note_private_omitted()
            raise

    def _load_graduation_batch(self, batch_id_bytes: bytes) -> bool:
        """Open a batch through its copy sealed to this graduation link, if it has one."""
        wrap = self._graduation_wraps.pop(batch_id_bytes, None)
        if wrap is None or self._graduation_seed is None:
            return False
        batch_id = uuid.UUID(bytes=batch_id_bytes)
        graduation_wrap, commit_tag = wrap
        keypair = xwing_keygen_derand(bytes(self._graduation_seed))
        try:
            bdek = open_graduation_batch_dek(
                graduation_wrap=graduation_wrap,
                commit_tag=commit_tag,
                keypair=keypair,
                family_id=self.family_id,
                batch_id=batch_id,
            )
        except Exception as exc:  # noqa: BLE001 — sealed to an older link, or tampered with
            logger.warning(
                "graduation batch unwrap failed family=%s batch=%s error=%s",
                self.family_id,
                batch_id,
                type(exc).__name__,
            )
            return False
        finally:
            keypair.zeroize()
        self.register_batch_dek(batch_id, bdek, slot=SLOT_STANDARD)
        return True

    def _ensure_batch_loaded(self, batch_id_bytes: bytes, slot: int) -> None:
        global BATCH_UNWRAP_ERROR_COUNT
        if batch_id_bytes in self._batch_deks:
            return
        if slot == SLOT_PRIVATE and self._dk_private is None:
            if self._can_retry_private:
                raise vault_private_key_required_exception(family_id=uuid.UUID(self.family_id))
            if self._no_private_key:
                note_private_omitted()
            raise PrivateSlotUnavailableError("DK_Private is not granted in this context")
        if slot == SLOT_STANDARD and self._priv_vault_seed is None:
            if self._load_graduation_batch(batch_id_bytes):
                return
            raise vault_pending_batches_exception(
                family_id=uuid.UUID(self.family_id), slot=SLOT_STANDARD
            )
        if slot == SLOT_PRIVATE and self._priv_vault_private_seed is None:
            raise vault_pending_batches_exception(
                family_id=uuid.UUID(self.family_id), slot=SLOT_PRIVATE
            )
        entry = self._pending_batches.pop(batch_id_bytes, None)
        if entry is None:
            return
        bid, b_slot, kem_capsule, commit_tag = entry
        slot_val = b_slot if b_slot in (SLOT_STANDARD, SLOT_PRIVATE) else SLOT_STANDARD
        if slot_val == SLOT_PRIVATE:
            if self._priv_vault_private_seed is None:
                raise vault_pending_batches_exception(
                    family_id=uuid.UUID(self.family_id), slot=SLOT_PRIVATE
                )
            if self._priv_kp is None:
                self._priv_kp = xwing_keygen_derand(bytes(self._priv_vault_private_seed))
            kp = self._priv_kp
        else:
            if self._priv_vault_seed is None:
                raise vault_pending_batches_exception(
                    family_id=uuid.UUID(self.family_id), slot=SLOT_STANDARD
                )
            if self._std_kp is None:
                self._std_kp = xwing_keygen_derand(bytes(self._priv_vault_seed))
            kp = self._std_kp
        try:
            bdek = decapsulate_batch_dek(
                kem_ciphertext=kem_capsule,
                commit_tag=commit_tag,
                keypair=kp,
                family_id=self.family_id,
                batch_id=bid,
                slot=slot_val,
            )
            self.register_batch_dek(bid, bdek, slot=slot_val)
        except Exception as exc:  # noqa: BLE001 — log + count per-batch unwrap errors
            self.batch_unwrap_errors += 1
            BATCH_UNWRAP_ERROR_COUNT += 1
            logger.warning(
                "vault_batch unwrap failed family=%s batch=%s slot=%d error=%s",
                self.family_id,
                bid,
                slot_val,
                type(exc).__name__,
            )

    def decrypt(self, blob: bytes, *, context: bytes = b"", expected: bool = False) -> bytes:
        self.assert_usable()
        if (
            len(blob) >= 18 + 12 + 16
            and blob[0] == ENVELOPE_V3
            and blob[1] in (SLOT_STANDARD, SLOT_PRIVATE)
        ):
            self._ensure_batch_loaded(blob[2:18], blob[1])
        return super().decrypt(blob, context=context, expected=expected)


async def build_tno_family_cipher(
    session: AsyncSession,
    family_id: uuid.UUID,
    bundle: VaultKeyBundle,
    *,
    expected_key_epoch: int,
    key_version: int = CURRENT_KEY_VERSION,
    lease: _CipherLease | None = None,
    require_private: bool = False,
) -> _TnoFamilyCipher:
    """Validate a resolved ``VaultKeyBundle`` and build a lazy-batch ``_TnoFamilyCipher``.

    Enforces ``bundle.key_epoch == expected_key_epoch``, enforces ``require_private``, and
    indexes ``VaultBatch`` capsules without eagerly running X-Wing decapsulation.
    """
    if bundle.key_epoch != expected_key_epoch:
        raise vault_key_epoch_mismatch_exception(
            family_id=family_id,
            expected_key_epoch=expected_key_epoch,
            actual_key_epoch=bundle.key_epoch,
        )
    if require_private and bundle.dk_private is None:
        raise vault_private_key_required_exception(family_id=family_id)

    pending: dict[bytes, tuple[uuid.UUID, int, bytes, bytes]] = {}
    if bundle.priv_vault_seed is not None or bundle.priv_vault_private_seed is not None:
        with session.no_autoflush:
            rows = (
                await session.execute(
                    select(
                        VaultBatch.id,
                        VaultBatch.slot,
                        VaultBatch.kem_capsule,
                        VaultBatch.commit_tag,
                    ).where(VaultBatch.family_id == family_id)
                )
            ).all()
        for bid, b_slot, kem_capsule, commit_tag in rows:
            pending[bid.bytes] = (bid, b_slot, kem_capsule, commit_tag)
    graduation_wraps: dict[bytes, tuple[bytes, bytes]] = {}
    if bundle.graduation_seed is not None:
        with session.no_autoflush:
            wraps = await session.execute(
                select(VaultBatch.id, VaultBatch.graduation_wrap, VaultBatch.commit_tag).where(
                    VaultBatch.family_id == family_id,
                    VaultBatch.slot == SLOT_STANDARD,
                    VaultBatch.graduation_wrap.is_not(None),
                )
            )
        graduation_wraps = {bid.bytes: (wrap, tag) for bid, wrap, tag in wraps if wrap}

    return _TnoFamilyCipher(
        family_id=str(family_id),
        _dek=bytearray(bundle.dk_standard),
        key_version=key_version,
        _lease=lease,
        _dk_private=bytearray(bundle.dk_private) if bundle.dk_private is not None else None,
        key_epoch=expected_key_epoch,
        strict_versioned=True,
        priv_vault_seed=(
            bytearray(bundle.priv_vault_seed) if bundle.priv_vault_seed is not None else None
        ),
        priv_vault_private_seed=(
            bytearray(bundle.priv_vault_private_seed)
            if bundle.priv_vault_private_seed is not None
            else None
        ),
        pending_batches=pending,
        graduation_seed=(
            bytearray(bundle.graduation_seed) if bundle.graduation_seed is not None else None
        ),
        graduation_wraps=graduation_wraps,
        can_retry_private=is_grant_header_request() and not bundle.no_private_key,
        no_private_key=bundle.no_private_key,
    )


async def _preload_vault_batches(
    session: AsyncSession,
    family_id: uuid.UUID,
    cipher: FamilyCipher,
    *,
    priv_vault_seed: bytes | bytearray | None,
    priv_vault_private_seed: bytes | bytearray | None,
) -> None:
    """Restore-only helper (``app/backup/archive.py``) to load ``VaultBatch`` keys onto a plain
    ``FamilyCipher``. Request paths NEVER call this — they use lazy loading on ``_TnoFamilyCipher``.
    """
    global BATCH_UNWRAP_ERROR_COUNT
    with session.no_autoflush:
        batches = list(
            (
                await session.execute(select(VaultBatch).where(VaultBatch.family_id == family_id))
            ).scalars()
        )
    if not batches:
        return
    std_kp = xwing_keygen_derand(bytes(priv_vault_seed)) if priv_vault_seed else None
    priv_kp = (
        xwing_keygen_derand(bytes(priv_vault_private_seed)) if priv_vault_private_seed else None
    )
    try:
        for b in batches:
            slot_val = b.slot if b.slot in (SLOT_STANDARD, SLOT_PRIVATE) else SLOT_STANDARD
            kp = priv_kp if slot_val == SLOT_PRIVATE else std_kp
            if kp is None:
                continue
            try:
                bdek = decapsulate_batch_dek(
                    kem_ciphertext=b.kem_capsule,
                    commit_tag=b.commit_tag,
                    keypair=kp,
                    family_id=str(family_id),
                    batch_id=b.id,
                    slot=slot_val,
                )
                cipher.register_batch_dek(b.id, bdek, slot=slot_val)
            except Exception as exc:  # noqa: BLE001 — log + count per-batch unwrap errors
                BATCH_UNWRAP_ERROR_COUNT += 1
                logger.warning(
                    "vault_batch unwrap failed family=%s batch=%s slot=%d error=%s",
                    family_id,
                    b.id,
                    slot_val,
                    type(exc).__name__,
                )
    finally:
        if std_kp is not None:
            std_kp.zeroize()
        if priv_kp is not None:
            priv_kp.zeroize()


async def _acquire_family_cipher(
    session: AsyncSession,
    family_id: uuid.UUID,
    principal: Principal,
    *,
    reason: str,
    for_write: bool,
    audit_session: AsyncSession | None,
    require_private: bool,
    take_lock: bool = True,
) -> tuple[FamilyCipher, bool]:
    """Lock, resolve the key, bind the lease and write the ``key_unwrap`` audit row.

    The one implementation behind :func:`open_family_cipher` and
    :func:`open_family_cipher_unscoped`. Returns ``(cipher, from_device)``, the second telling
    whether a device sent the keys (so an error may ask it for one more); the caller
    owns ``cipher.close()``. ``take_lock=False`` is the unscoped opener's only (see there).
    """
    if audit_session is not None and (
        principal.actor_type is not ActorType.worker
        or principal.actor_id != "measurement-compaction"
        or audit_session is session
    ):
        raise PermissionError("separate unwrap audit is restricted to compaction")
    # Writers take the family's crypto lock EXCLUSIVELY; a read lease takes its SHARED mode, so
    # readers of one family run together while a writer, DEK rotation, compaction or a family
    # cut still excludes them (and waits for them). A transaction that reads and then writes
    # must open its write lease first: a shared lock is never upgraded (locks.py).
    read_fold = (
        not for_write
        and take_lock
        and audit_session is None
        and await _keyed_read_should_fold(session, family_id, principal)
    )
    if read_fold:
        # A keyed read folds pending one-way batches too, exactly as a keyed
        # write does, so a family that only reads on the web never runs into the batch cap
        # while its phones and connectors sync keyless. Folding rewrites rows, so this read
        # takes the write lease (the exclusive lock) for its transaction; only when batches
        # are actually pending, and only when no shared lock would have to be upgraded.
        for_write = True
    if not take_lock:
        pass
    elif for_write:
        await acquire_family_crypto_lock(session, family_id, blocking=True)
    else:
        await acquire_family_crypto_read_lock(session, family_id)
    with session.no_autoflush:
        row = await session.scalar(
            select(FamilyKey)
            .where(FamilyKey.family_id == family_id)
            .execution_options(populate_existing=True)
        )
    if row is None:
        raise LookupError(f"no encryption key provisioned for family {family_id}")

    lease = _CipherLease(
        session.sync_session,
        session.sync_session.get_transaction(),
        transaction_scopes(session.sync_session),
        row.id,
        for_write,
    )

    from_device = False
    should_inline_fold = False
    if row.custody_mode == CUSTODY_TNO_V3:
        from fastapi import HTTPException

        await ensure_vault_bundle_checked(session, family_id)
        if for_write and vault_keys_unrecorded(family_id):
            raise vault_keys_not_recorded_exception(family_id=family_id)
        try:
            bundle = resolve_vault_bundle_for_family(family_id)
        except HTTPException as exc:
            if exc.status_code == 428 and await _is_demo_only_family(session, family_id):
                bundle = deterministic_demo_vault_bundle(family_id, key_epoch=row.key_epoch)
            else:
                raise
        cipher_ready = False
        cipher: FamilyCipher | None = None
        try:
            await grant_session_rls_family(session, family_id)
            tno_cipher = await build_tno_family_cipher(
                session,
                family_id,
                bundle,
                expected_key_epoch=row.key_epoch,
                key_version=row.key_version,
                lease=lease,
                require_private=require_private,
            )
            cipher = tno_cipher
            if for_write:
                _record_write_epoch(session, family_id, row.key_epoch)
            from_device = is_grant_header_request()
            # Folding rewrites rows, so it needs the exclusive lock, not just a write lease.
            should_inline_fold = (
                for_write
                and family_id in session.info.get(_HELD, {})
                and from_device
                and tno_cipher._priv_vault_seed is not None
                and _has_foldable_batch(tno_cipher)
            )
            cipher_ready = True
        finally:
            bundle.zeroize()
            if not cipher_ready and cipher is not None:
                cipher.close()
    else:
        if get_settings().tno_mode == "enforce":
            from app.services.erasure.restore import require_recovery_lease

            try:
                await require_recovery_lease(session)
            except Exception as exc:
                raise RuntimeError("legacy KMS unwrap refused while DM_TNO_MODE=enforce") from exc
        # Async so a REMOTE KMS doesn't stall the event loop on every boundary open;
        # LocalKMS's default implementation just calls the sync path, so it costs nothing.
        dek = await _unwrap_dek(row, family_id)
        await grant_session_rls_family(session, family_id)
        cipher = FamilyCipher(
            family_id=str(family_id),
            _dek=bytearray(dek),
            key_version=row.key_version,
            _lease=lease,
        )
        # The KMS handed back an immutable ``bytes``; we've copied it into the cipher's mutable
        # buffer, so drop our own reference to the original immediately — it's the copy we can
        # actually zero below.
        del dek

    try:
        await record_audit(
            audit_session if audit_session is not None else session,
            actor_type=principal.actor_type,
            actor_id=principal.actor_id,
            action=AuditAction.key_unwrap,
            family_id=family_id,
            reason=reason,
        )
        if audit_session is not None:
            await audit_session.commit()

        session.info.setdefault(_LEASES, []).append(cipher)
        if should_inline_fold and isinstance(cipher, _TnoFamilyCipher):
            if read_fold:
                await _fold_for_read(session, family_id, cipher)
            else:
                await _fold_vault_batches_with_cipher(session, family_id, cipher, skip_busy=True)
    except PrivateSlotUnavailableError:
        _release_family_cipher(session, cipher)
        if from_device:
            raise vault_private_key_required_exception(family_id=family_id) from None
        raise
    except BaseException:
        _release_family_cipher(session, cipher)
        raise
    return cipher, from_device


async def _fold_for_read(session: AsyncSession, family_id: uuid.UUID, cipher: FamilyCipher) -> None:
    """Fold on behalf of a read, in a savepoint: a fold that fails as a whole (a database or
    lock error) is rolled back to the savepoint and the read is served from the unfolded rows,
    which the same keys still open. The batches stay pending for the next keyed request.

    No distinct audit row: the write-path fold writes none either; both are covered by the
    open's ``key_unwrap`` row."""
    states = session.sync_session.identity_map.all_states()
    expired_before = {state: set(state.expired_attributes) for state in states}
    failures_before = dict(_FOLD_FAILURES)
    try:
        async with session.begin_nested():
            await _fold_vault_batches_with_cipher(session, family_id, cipher, skip_busy=True)
    except Exception as exc:  # noqa: BLE001 — the read itself must not fail on a fold
        logger.warning(
            "tno: a keyed read could not fold pending batches; serving the read (%s)",
            type(exc).__name__,
        )
        # Counted like a row failure (once per batch per attempt), so an exhausted batch no
        # longer makes every keyed read take the exclusive lock and retry it.
        if isinstance(cipher, _TnoFamilyCipher):
            for bid, _slot, _capsule, _tag in cipher._pending_batches.values():
                if _FOLD_FAILURES.get(bid, 0) == failures_before.get(bid, 0):
                    _note_batch_fold_failure(bid)
        # The savepoint rollback expired every row the fold flushed, including ones the
        # handler loaded before; reload them now (awaited) so no later attribute read lazy-loads
        # outside a greenlet. Expunging instead would leave them detached AND expired.
        for state, before in expired_before.items():
            obj = state.obj()
            if obj is not None and state.persistent and state.expired_attributes - before:
                await session.refresh(obj)


async def _may_fold_on_read(
    session: AsyncSession, family_id: uuid.UUID, principal: Principal
) -> bool:
    """A fold re-encrypts the pending rows under the grant's family key and deletes their
    capsules, and the server cannot check that key. Only a login that may already write to
    the family folds on a read; a viewer's read is served unfolded, as before reads folded."""
    if principal.actor_type is not ActorType.user:
        return False
    try:
        user_id = uuid.UUID(principal.actor_id)
    except ValueError:
        return False
    with session.no_autoflush:
        role = await session.scalar(
            select(Membership.role).where(
                Membership.family_id == family_id, Membership.user_id == user_id
            )
        )
    return role is not None and role is not Role.viewer


async def may_write_on_read(
    session: AsyncSession, family_id: uuid.UUID, principal: Principal
) -> bool:
    """Whether a read may also store what it derives under the family's keys: the request itself
    carries the keys, and its login may write to the family (see ``_may_fold_on_read``)."""
    return is_grant_header_request() and await _may_fold_on_read(session, family_id, principal)


async def require_ingest_seed(session: AsyncSession, family_id: uuid.UUID) -> None:
    """Raise the typed 428 ``vault_pending_batches`` when readings stored without keys wait for
    this request's keys and its grant left out the seed that opens them. The client then sends the
    request again with the seed. A caller that isn't an HTTP request with a grant can't be asked."""
    if not is_grant_header_request():
        return
    await ensure_vault_bundle_checked(session, family_id)
    bundle = resolve_vault_bundle_for_family(family_id)
    try:
        has_seed = bundle.priv_vault_seed is not None
    finally:
        bundle.zeroize()
    if has_seed:
        return
    with session.no_autoflush:
        pending = await session.scalar(
            select(VaultBatch.id)
            .where(VaultBatch.family_id == family_id, VaultBatch.slot != SLOT_PRIVATE)
            .limit(1)
        )
    if pending is not None:
        raise vault_pending_batches_exception(family_id=family_id, slot=SLOT_STANDARD)


async def _keyed_read_should_fold(
    session: AsyncSession, family_id: uuid.UUID, principal: Principal
) -> bool:
    """Whether this keyed HTTP read can fold the family's pending one-way batches.

    True only when the request's own ``X-Vault-Grant`` carries the blind-ingest seed the fold
    needs (the same condition a keyed write folds under), a batch it could fold is pending, and
    taking the exclusive lock now upgrades nothing and keeps the sorted lock order.
    """
    if not await may_write_on_read(session, family_id, principal):
        return False
    held = session.info.get(_HELD, {})
    if family_id not in held and (
        session.info.get(_READ_HELD) or any(str(other) > str(family_id) for other in held)
    ):
        return False
    try:
        await ensure_vault_bundle_checked(session, family_id)
        bundle = resolve_vault_bundle_for_family(family_id)
    except Exception:  # noqa: BLE001 — the real open below raises the typed error
        return False
    if vault_keys_unrecorded(family_id):
        # Folding writes under the family's keys, which may not write yet.
        bundle.zeroize()
        return False
    try:
        has_std_seed = bundle.priv_vault_seed is not None
        has_priv = bundle.priv_vault_private_seed is not None and bundle.dk_private is not None
    finally:
        bundle.zeroize()
    if not has_std_seed:
        return False
    with session.no_autoflush:
        rows = (
            await session.execute(
                select(VaultBatch.id, VaultBatch.slot).where(VaultBatch.family_id == family_id)
            )
        ).all()
    return any(
        not _batch_fold_exhausted(bid) and (slot != SLOT_PRIVATE or has_priv) for bid, slot in rows
    )


async def fold_pending_batches_for_read(
    session: AsyncSession, family_id: uuid.UUID, principal: Principal, *, reason: str
) -> None:
    """Fold now what this request's next keyed read of the family would fold.

    A fold rewrites rows. A reader that fences its source with a revision (the portable
    archive, a move-out copy) calls this BEFORE taking the revision, or its own first cipher
    open folds inside the fence and the build refuses with "the record changed". Nothing is
    opened, and no audit row is written, unless a foldable batch is pending."""
    if await _keyed_read_should_fold(session, family_id, principal):
        async with open_family_cipher(
            session, family_id, principal, reason=reason, for_write=False
        ):
            pass


def _release_family_cipher(session: AsyncSession, cipher: FamilyCipher) -> None:
    # Overwrite the DEK buffer in place, so the key does not outlive the unit of work in
    # the heap. See FamilyCipher.close for what this can and can't guarantee.
    cipher.close()
    leases = session.info.get(_LEASES, [])
    leases[:] = [active for active in leases if active is not cipher]


@asynccontextmanager
async def open_family_cipher(
    session: AsyncSession,
    family_id: uuid.UUID,
    principal: Principal,
    *,
    reason: str,
    for_write: bool = True,
    audit_session: AsyncSession | None = None,
    require_private: bool = False,
) -> AsyncIterator[FamilyCipher]:
    """Unwrap or resolve a family cipher for the duration of the block, with an audit trail."""
    cipher, from_device = await _acquire_family_cipher(
        session,
        family_id,
        principal,
        reason=reason,
        for_write=for_write,
        audit_session=audit_session,
        require_private=require_private,
    )
    try:
        yield cipher
    except PrivateSlotUnavailableError:
        if from_device:
            raise vault_private_key_required_exception(family_id=family_id) from None
        raise
    finally:
        _release_family_cipher(session, cipher)


async def open_family_cipher_unscoped(
    session: AsyncSession,
    family_id: uuid.UUID,
    principal: Principal,
    *,
    reason: str,
) -> FamilyCipher:
    """:func:`open_family_cipher` for a caller that cannot hold an ``async with`` block.

    The same key resolution, transaction-bound lease and ``key_unwrap`` audit row; the caller
    MUST ``close()`` the cipher. The lease still ends with the transaction (commit, rollback
    or close), which also closes a cipher its caller forgot. Only
    :func:`app.security.tno_metadata.open_tno_grant_cipher` uses this; new code takes
    ``open_family_cipher``.

    **Lock.** The lease is a write lease under the family's exclusive lock when this
    transaction already holds it, and a read lease under its shared lock when it holds that.
    When it holds neither, NO lock is taken and the lease follows the request (read-only for
    GET/HEAD): the metadata helpers run from ``services.members.get_member`` and friends,
    ahead of the route's own lock plan, and a lock taken there would break it — a shared lock
    is never upgraded, and exclusive locks must be acquired in sorted family order (a mirrored
    write locks its sibling families after it has resolved the person). Tracked as an
    issue.
    """
    if family_id in session.info.get(_HELD, {}):
        for_write = True
    elif family_id in session.info.get(_READ_HELD, {}):
        for_write = False
    else:
        from app.security.grant_context import current_request_method

        for_write = current_request_method() not in ("GET", "HEAD")
    cipher, _ = await _acquire_family_cipher(
        session,
        family_id,
        principal,
        reason=reason,
        for_write=for_write,
        audit_session=None,
        require_private=False,
        take_lock=False,
    )
    return cipher


def validate_family_cipher(
    session: AsyncSession, family_id: uuid.UUID, cipher: FamilyCipher, *, for_write: bool = True
) -> None:
    """Reject a foreign lease before the caller waits for locks or mutates rows."""
    if cipher.family_id != str(family_id):
        raise PermissionError("cipher belongs to another family")
    cipher.assert_usable(for_write=for_write)
    lease = cipher._lease
    if lease is None or lease.session is not session.sync_session:
        raise PermissionError("cipher belongs to another session")
    if lease.transaction is not session.sync_session.get_transaction():
        raise RuntimeError("cipher is no longer active")


@asynccontextmanager
async def family_cipher_scope(
    session: AsyncSession,
    family_id: uuid.UUID,
    principal: Principal,
    *,
    reason: str,
    cipher: FamilyCipher | None = None,
    for_write: bool = True,
) -> AsyncIterator[FamilyCipher]:
    """``open_family_cipher``, unless the caller already holds this family's open cipher for
    the same unit of work. A connector sync that compares and writes many nights and
    workouts opens ONE boundary — one KMS unwrap, one ``key_unwrap`` audit row — and passes
    it down; the cipher never leaves that ``async with`` block. Another family's cipher is
    refused: it would seal this family's rows under the wrong DEK."""
    if cipher is None:
        async with open_family_cipher(
            session, family_id, principal, reason=reason, for_write=for_write
        ) as opened:
            yield opened
        return
    validate_family_cipher(session, family_id, cipher, for_write=for_write)
    yield cipher


def _v3_batch_uuid(blob: bytes | None) -> uuid.UUID | None:
    if blob and len(blob) >= 18 and envelope_version(blob) == ENVELOPE_V3:
        return uuid.UUID(bytes=blob[2:18])
    return None


def _note_fold_failure(
    where: str,
    row_id: Any,
    family_id: uuid.UUID,
    batch_ids: tuple[uuid.UUID | None, ...],
    exc: Exception,
) -> None:
    """One row could not be re-encrypted: count it and log ids only (never key material or
    content). The caller keeps every batch the row references."""
    global FOLD_ROW_ERROR_COUNT
    FOLD_ROW_ERROR_COUNT += 1
    logger.warning(
        "vault batch fold skipped %s id=%s family=%s batches=%s error=%s (batch kept)",
        where,
        row_id,
        family_id,
        ",".join(str(b) for b in batch_ids if b is not None) or "-",
        type(exc).__name__,
    )


async def _fold_vault_batches_with_cipher(
    session: AsyncSession,
    family_id: uuid.UUID,
    cipher: FamilyCipher,
    *,
    skip_busy: bool = False,
) -> int:
    """Fold ``Envelope v3`` rows across all ``PublicFamilyCipher`` tables using ``cipher``.

    ``skip_busy``: leave a row that belongs to two families for a later fold while the other
    one holds it. Its key change does so for minutes, and only this family's lock is held here."""
    from app.models.assessment import Assessment
    from app.models.document import Document
    from app.models.inbound_mail import InboundMessage
    from app.models.intake import IntakeSubmission
    from app.models.integration import Integration
    from app.models.lab import LabPanel, LabResult
    from app.models.measurement import Measurement
    from app.models.member_link import MemberLink
    from app.models.record import MedicalRecord
    from app.models.share import SharedRecord
    from app.security.tno_metadata import blind_if_strict, is_blinded
    from app.services.inbound_mail.storage import load_raw_ciphertext, put_raw
    from app.services.measurement import (
        decrypt_measurement,
        mark_rollups_stale,
        rollup_key,
        write_measurement_value,
    )

    batches = list(
        (
            await session.execute(select(VaultBatch).where(VaultBatch.family_id == family_id))
        ).scalars()
    )
    if not batches:
        return 0

    if isinstance(cipher, _TnoFamilyCipher):
        has_std_seed = cipher._priv_vault_seed is not None
        has_priv_seed = cipher._priv_vault_private_seed is not None
    else:
        has_std_seed = True
        has_priv_seed = cipher.has_private_key

    folded = 0
    affected_keys = set()
    still_referenced_batch_ids: set[uuid.UUID] = set()
    busy_batch_ids: set[uuid.UUID] = set()

    # 1. Measurements (value_ciphertext, notes_ciphertext, and h1:v3blind custom_metric)
    meas_rows = list(
        (
            await session.execute(
                select(Measurement)
                .where(
                    Measurement.family_id == family_id,
                    or_(
                        func.substr(Measurement.value_ciphertext, 1, 1) == _V3_PREFIX_BYTE,
                        func.substr(Measurement.notes_ciphertext, 1, 1) == _V3_PREFIX_BYTE,
                        Measurement.custom_metric == "h1:v3blind",
                    ),
                )
                .with_for_update()
            )
        ).scalars()
    )
    for m in meas_rows:
        v3_val = _v3_batch_uuid(m.value_ciphertext)
        v3_notes = _v3_batch_uuid(m.notes_ciphertext)
        is_blind_cm = m.custom_metric == "h1:v3blind"
        if v3_val is None and v3_notes is None and not is_blind_cm:
            continue
        try:
            reading = decrypt_measurement(cipher, m)
            raw_cm = (
                m.custom_metric if m.custom_metric and not is_blinded(m.custom_metric) else None
            )
            write_measurement_value(cipher, m, reading=reading, mode="preserve")
            if raw_cm is not None:
                m.custom_metric = blind_if_strict(cipher, "custom_metric", raw_cm)
        except Exception as exc:  # noqa: BLE001 — isolate corrupt/locked batch rows
            for bid in (v3_val, v3_notes):
                if bid is not None:
                    still_referenced_batch_ids.add(bid)
            _note_fold_failure("Measurement", m.id, family_id, (v3_val, v3_notes), exc)
            continue
        affected_keys.add(rollup_key(m))
        folded += 1

    # 2. All other tables written by PublicFamilyCipher (SQL-filtered for 0x03 prefix only)
    table_specs: list[tuple[Any, Any, list[tuple[str, Callable[[Any, str], bytes]]], bool]] = [
        (
            FamilyMember,
            FamilyMember.family_id,
            [("display_name_ciphertext", lambda r, c: r.aad_context(c))],
            True,
        ),
        (
            IntakeSubmission,
            IntakeSubmission.family_id,
            [("answers_ciphertext", lambda r, c: r.aad_context(c))],
            False,
        ),
        (
            InboundMessage,
            InboundMessage.family_id,
            [
                ("summary_ciphertext", lambda r, c: r.aad_context(c)),
                ("raw_ciphertext", lambda r, c: r.aad_context(c)),
            ],
            False,
        ),
        (
            Integration,
            Integration.family_id,
            [("credentials_ciphertext", lambda r, c: r.aad_context(c))],
            False,
        ),
        (
            SharedRecord,
            SharedRecord.recipient_family_id,
            [("cek_wrapped_recipient", lambda r, c: r.cek_context(c))],
            False,
        ),
        # One entry per side: each family opens only the name sealed for it.
        (
            MemberLink,
            MemberLink.b_family_id,
            [("a_name_ciphertext", lambda r, c: r.aad_context(c))],
            False,
        ),
        (
            MemberLink,
            MemberLink.a_family_id,
            [("b_name_ciphertext", lambda r, c: r.aad_context(c))],
            False,
        ),
        (
            MedicalRecord,
            MedicalRecord.family_id,
            [
                ("title_ciphertext", lambda r, c: r.aad_context(c)),
                ("body_ciphertext", lambda r, c: r.aad_context(c)),
                ("concept_ciphertext", lambda r, c: r.aad_context(c)),
                ("details_ciphertext", lambda r, c: r.aad_context(c)),
            ],
            False,
        ),
        (
            Document,
            Document.family_id,
            [
                ("filename_ciphertext", lambda r, c: r.aad_context(c)),
                ("content_ciphertext", lambda r, c: r.aad_context(c)),
                ("text_ciphertext", lambda r, c: r.aad_context(c)),
                ("extraction_metadata_ciphertext", lambda r, c: r.aad_context(c)),
                ("llm_candidates_ciphertext", lambda r, c: r.aad_context(c)),
                ("wrapped_file_dek", lambda r, c: field_aad("file_dek", r.id, c)),
            ],
            False,
        ),
        (
            LabPanel,
            LabPanel.family_id,
            [
                ("panel_name_ciphertext", lambda r, c: r.aad_context(c)),
                ("lab_name_ciphertext", lambda r, c: r.aad_context(c)),
                ("notes_ciphertext", lambda r, c: r.aad_context(c)),
            ],
            False,
        ),
        (
            LabResult,
            LabResult.family_id,
            [("data_ciphertext", lambda r, c: r.aad_context(c))],
            False,
        ),
        (
            Assessment,
            Assessment.family_id,
            [("payload_ciphertext", lambda r, c: r.aad_context(c))],
            False,
        ),
    ]

    for model, fam_col, col_specs, mask_member_name in table_specs:
        col_attrs = [getattr(model, col_name) for col_name, _ in col_specs]
        sealed_one_way = (
            fam_col == family_id,
            or_(*(func.substr(attr, 1, 1) == _V3_PREFIX_BYTE for attr in col_attrs)),
        )
        may_skip = skip_busy and model in (MemberLink, SharedRecord)
        stmt = (
            select(model)
            .options(*(undefer(attr) for attr in col_attrs))
            .where(*sealed_one_way)
            .with_for_update(skip_locked=may_skip)
        )
        rows = list((await session.execute(stmt)).scalars())
        if may_skip:
            held = {row.id for row in rows}
            for row_id, *blobs in await session.execute(
                select(model.id, *col_attrs).where(*sealed_one_way)
            ):
                if row_id not in held:
                    busy_batch_ids.update(bid for b in blobs if (bid := _v3_batch_uuid(b)))
        for row in rows:
            row_folded = False
            for col_name, ctx_fn in col_specs:
                blob = getattr(row, col_name)
                bid = _v3_batch_uuid(blob)
                if bid is None:
                    continue
                priv = len(blob) >= 2 and blob[1] == SLOT_PRIVATE
                try:
                    ctx = ctx_fn(row, col_name)
                    plain = cipher.decrypt(blob, context=ctx)
                    setattr(row, col_name, cipher.encrypt(plain, context=ctx, private=priv))
                    if mask_member_name:
                        row.display_name = ""
                    row_folded = True
                except Exception as exc:  # noqa: BLE001 — isolate corrupt/locked batch rows
                    still_referenced_batch_ids.add(bid)
                    _note_fold_failure(
                        f"{model.__name__}.{col_name}", row.id, family_id, (bid,), exc
                    )
            if row_folded:
                folded += 1

    # 3. Offloaded InboundMessage raw blobs stored outside the DB column
    offloaded_msgs = list(
        (
            await session.execute(
                select(InboundMessage)
                .where(
                    InboundMessage.family_id == family_id,
                    InboundMessage.raw_storage_ref.is_not(None),
                )
                .with_for_update()
            )
        ).scalars()
    )
    # Seconds lost on failed calls, per store: a dead one costs its timeouts on every try.
    waited: dict[str, float] = {}
    active_backend = get_settings().blob_backend
    for msg in offloaded_msgs:
        raw_blob = None
        error: Exception = LookupError("the stored email is missing or its store is down")
        if waited.get(msg.raw_storage_backend, 0.0) <= _FOLD_STORE_WAIT_S:
            started = time.monotonic()
            try:
                raw_blob = await load_raw_ciphertext(session, msg)
            except Exception as exc:  # noqa: BLE001 — an unreadable file must not lose its batch
                lost = time.monotonic() - started
                waited[msg.raw_storage_backend] = waited.get(msg.raw_storage_backend, 0.0) + lost
                error = exc
        if raw_blob is None:
            # Only the file names its batch. An email and its batch are stored in one
            # transaction, so keep the outsider batches opened when it arrived.
            possible = tuple(
                b.id
                for b in batches
                if b.outsider and abs(b.created_at - msg.created_at) <= _SAME_ARRIVAL
            )
            still_referenced_batch_ids.update(possible)
            _note_fold_failure("InboundMessage.raw_storage_ref", msg.id, family_id, possible, error)
            continue
        bid = _v3_batch_uuid(raw_blob)
        if bid is None:
            continue
        priv = len(raw_blob) >= 2 and raw_blob[1] == SLOT_PRIVATE
        try:
            ctx = msg.aad_context("raw_ciphertext")
            plain = cipher.decrypt(raw_blob, context=ctx)
            sealed = cipher.encrypt(plain, context=ctx, private=priv)
            if waited.get(active_backend, 0.0) > _FOLD_STORE_WAIT_S:
                raise OSError("the active file store is down")
            started = time.monotonic()
            try:
                await put_raw(session, msg, sealed)
            except Exception:
                lost = time.monotonic() - started
                waited[active_backend] = waited.get(active_backend, 0.0) + lost
                raise
            folded += 1
        except Exception as exc:  # noqa: BLE001 — preserve batch if offloaded blob cannot fold
            still_referenced_batch_ids.add(bid)
            _note_fold_failure("InboundMessage.raw_storage_ref", msg.id, family_id, (bid,), exc)

    if affected_keys:
        await mark_rollups_stale(session, family_id, since=min(day for *_, day in affected_keys))

    for b in batches:
        if b.id in still_referenced_batch_ids:
            _note_batch_fold_failure(b.id)
            continue
        if b.id in busy_batch_ids:
            continue
        slot_val = b.slot if b.slot in (SLOT_STANDARD, SLOT_PRIVATE) else SLOT_STANDARD
        if slot_val == SLOT_STANDARD and not has_std_seed:
            continue
        if slot_val == SLOT_PRIVATE and not (has_priv_seed and cipher.has_private_key):
            continue
        # A one-way cipher still open on this batch in this transaction would seal further
        # rows to a capsule that no longer exists: retire it so the next write opens a new one.
        open_batches = session.info.get(_PUBLIC_BATCH_CACHE_KEY, {})
        for cache_key, (_, pub_cipher, cached_batch) in list(open_batches.items()):
            if cached_batch is b:
                del open_batches[cache_key]
                pub_cipher.close()
        _FOLD_FAILURES.pop(b.id, None)
        await session.delete(b)
    await session.flush()
    return folded
