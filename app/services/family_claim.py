"""The one-time link that lets a person open a family restored from an encrypted backup.

A restore brings a family's records and key material back, but never its logins: memberships
and every member's key copy stay out of backups. ``python -m app.cli claim-link --family <id>``
issues a link for a restored family that no login belongs to. The person signs in, opens it
and types the family's recovery phrase. Their browser unwraps the family's keys with the phrase,
proves it holds them, and sends a copy sealed to their own public key. The server checks the
proof and the signature, then makes them the family's owner. The phrase never leaves the device.

``family_claim:<family id>`` in ``instance_settings`` holds the live link as
``{"digest", "expires_at"}``: only the SHA-256 of the raw token is stored, and a new link
replaces the old one. A start adds the possession challenge it issued (``challenge``), bound to
the login that asked; the finish spends the link in the same transaction that makes the owner,
so a link makes at most one owner.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from typing import Any
from uuid import UUID

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi import HTTPException
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.models.audit import ActorType, AuditAction
from app.models.family import Family, Membership, Role
from app.models.family_key import FamilyKey, FamilyMemberKey
from app.models.instance_setting import InstanceSetting
from app.models.user import User
from app.security.boundary import CUSTODY_TNO_V3
from app.security.locks import acquire_family_crypto_lock
from app.security.opaque import b64u_decode, b64u_encode
from app.security.xwing import XWING_PK_LEN, xwing_encaps

CLAIM_SECONDS = 24 * 3600
CHALLENGE_SECONDS = 15 * 60
WRAP_MAX_BYTES = 3072
_RECOVERY_WRAP_LEN = 173  # a v4 recovery wrap: version, salt, nonce, 128-byte bundle, tag

CLAIM_INVALID = {
    "code": "family_claim_invalid",
    "message": "This link has expired, was already used or is for another server. "
    "Ask the person who runs this server for a new one.",
}
CLAIM_PROOF_INVALID = {
    "code": "family_claim_proof_invalid",
    "message": "That recovery phrase doesn't open this family. Check it and try again.",
}
CLAIM_KEYS_REQUIRED = {
    "code": "family_claim_keys_required",
    "message": "Your account has no encryption keys yet. Finish setting up your sign-in, "
    "then open the link again.",
}


class ClaimRefused(Exception):
    """The family can't be claimed: the message says why, for the operator."""


def _key(family_id: UUID) -> str:
    return f"family_claim:{family_id}"


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _live(value: Any, digest: str, now: datetime) -> bool:
    if not isinstance(value, dict):
        return False
    stored, expires = value.get("digest"), value.get("expires_at")
    if not isinstance(stored, str) or not isinstance(expires, str):
        return False
    try:
        live = datetime.fromisoformat(expires) > now
    except ValueError:
        return False
    return live and hmac.compare_digest(stored, digest)


def possession_tag(
    shared_secret: bytes, *, family_id: UUID, user_id: UUID, key_epoch: int, binding: bytes
) -> bytes:
    """The proof a claim presents: an HMAC keyed by the secret only the family's vault private
    key can decapsulate, over the claimant's public key and the key copy it authorizes.
    Web twin: ``claimPossessionProof`` in ``web/src/lib/tnoCrypto.ts``."""
    message = b"dm-claim-pop-v1|" + f"{family_id}|{user_id}|{key_epoch}|".encode("ascii") + binding
    return hmac.new(shared_secret, message, hashlib.sha256).digest()


async def _has_logins(session: AsyncSession, family_id: UUID) -> bool:
    found = await session.scalar(
        select(Membership.id).where(Membership.family_id == family_id).limit(1)
    )
    return found is not None


def _claimable(fk: FamilyKey | None) -> bool:
    return (
        fk is not None
        and fk.custody_mode == CUSTODY_TNO_V3
        and fk.pub_vault is not None
        and len(fk.pub_vault) == XWING_PK_LEN
        and fk.recovery_wrapped_dek is not None
        and len(fk.recovery_wrapped_dek) == _RECOVERY_WRAP_LEN
        and fk.recovery_wrapped_dek[0] == 0x04
    )


async def _family_key(session: AsyncSession, family_id: UUID) -> FamilyKey | None:
    return await session.scalar(
        select(FamilyKey)
        .where(FamilyKey.family_id == family_id)
        .execution_options(populate_existing=True)
    )


async def issue(session: AsyncSession, family_id: UUID, *, now: datetime | None = None) -> str:
    """A new raw claim token for a family no login belongs to, replacing any earlier link.
    The caller commits."""
    if await session.get(Family, family_id) is None:
        raise ClaimRefused("no family with that id")
    if await _has_logins(session, family_id):
        raise ClaimRefused("this family already has logins; its owner can invite people")
    if not _claimable(await _family_key(session, family_id)):
        raise ClaimRefused(
            "this family's keys can't be opened with a recovery phrase in the apps; "
            "export it and import it into a new family instead"
        )
    now = now or datetime.now(UTC)
    raw = secrets.token_urlsafe(32)
    value = {
        "digest": _digest(raw),
        "expires_at": (now + timedelta(seconds=CLAIM_SECONDS)).isoformat(),
    }
    row = await session.get(InstanceSetting, _key(family_id), with_for_update=True)
    if row is None:
        session.add(InstanceSetting(key=_key(family_id), value=value, updated_by="family-claim"))
    else:
        row.value = value
    await record_audit(
        session,
        actor_type=ActorType.system,
        actor_id="operator-cli",
        action=AuditAction.family_claim_issue,
        family_id=family_id,
    )
    await session.flush()
    return raw


async def _locked_link(
    session: AsyncSession, family_id: UUID, token: str, now: datetime
) -> InstanceSetting:
    row = (
        await session.execute(
            select(InstanceSetting)
            .where(InstanceSetting.key == _key(family_id))
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if row is None or not _live(row.value, _digest(token), now):
        raise HTTPException(HTTPStatus.BAD_REQUEST, CLAIM_INVALID)
    return row


async def require_live_link(
    session: AsyncSession, family_id: UUID, token: str, *, now: datetime | None = None
) -> None:
    """A lock-free first check of the link, so a made-up token is refused before any crypto
    lock, erasure preparation or key derivation runs for the family it names. The locked
    check in :func:`start` and :func:`finish` still decides."""
    value = await session.scalar(
        select(InstanceSetting.value).where(InstanceSetting.key == _key(family_id))
    )
    if value is None or not _live(value, _digest(token), now or datetime.now(UTC)):
        raise HTTPException(HTTPStatus.BAD_REQUEST, CLAIM_INVALID)


def _require_keys(user: User) -> None:
    if not user.pub_user_kem or not user.pub_user_sign:
        raise HTTPException(HTTPStatus.UNPROCESSABLE_ENTITY, CLAIM_KEYS_REQUIRED)


async def start(
    session: AsyncSession, user: User, family_id: UUID, token: str, *, now: datetime | None = None
) -> dict[str, Any]:
    """Check the link (without spending it) and issue a possession challenge to this login.
    Returns what the browser needs: the phrase-wrapped keys and the challenge. The caller
    commits."""
    now = now or datetime.now(UTC)
    _require_keys(user)
    await require_live_link(session, family_id, token, now=now)
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    row = await _locked_link(session, family_id, token, now)
    fk = await _family_key(session, family_id)
    if fk is None or not _claimable(fk) or await _has_logins(session, family_id):
        raise HTTPException(HTTPStatus.BAD_REQUEST, CLAIM_INVALID)
    ciphertext, shared = xwing_encaps(bytes(fk.pub_vault or b""))
    row.value = {
        **row.value,
        "challenge": {
            "user_id": str(user.id),
            "key_epoch": fk.key_epoch,
            "ss": b64u_encode(shared),
            "expires_at": (now + timedelta(seconds=CHALLENGE_SECONDS)).isoformat(),
        },
    }
    return {
        "family_id": family_id,
        "key_epoch": fk.key_epoch,
        "pub_vault": b64u_encode(bytes(fk.pub_vault or b"")),
        "recovery_wrapped": b64u_encode(bytes(fk.recovery_wrapped_dek or b"")),
        "possession_challenge": b64u_encode(ciphertext),
    }


CLAIM_REPLACE_REFUSED = {
    "code": "family_claim_replace_refused",
    "message": "Only a family that is yours alone can be replaced by a restored one.",
}


async def require_sole_family(session: AsyncSession, user_id: UUID, family_id: UUID) -> None:
    """The family a claim replaces: this login's only family, which it owns and holds alone.
    Read under the crypto locks the caller took."""
    own = list(
        (
            await session.execute(
                select(Membership)
                .where(Membership.user_id == user_id)
                .execution_options(populate_existing=True)
            )
        ).scalars()
    )
    others = await session.scalar(
        select(func.count())
        .select_from(Membership)
        .where(Membership.family_id == family_id, Membership.user_id != user_id)
    )
    if len(own) != 1 or own[0].family_id != family_id or own[0].role != Role.owner or others:
        raise HTTPException(HTTPStatus.CONFLICT, CLAIM_REPLACE_REFUSED)


def _decode(value: str) -> bytes:
    try:
        return b64u_decode(value)
    except Exception as exc:  # noqa: BLE001 - any malformed input is the same refusal
        raise HTTPException(HTTPStatus.UNPROCESSABLE_ENTITY, "invalid base64url encoding") from exc


async def finish(
    session: AsyncSession,
    user: User,
    family_id: UUID,
    token: str,
    *,
    key_epoch: int,
    wrapped_vk: str,
    signature: str,
    possession_proof: str,
    now: datetime | None = None,
) -> None:
    """Spend the link: check the possession proof and the key copy's signature, then make this
    login the family's owner with that copy. The caller commits."""
    now = now or datetime.now(UTC)
    _require_keys(user)
    wrap, sig, proof = _decode(wrapped_vk), _decode(signature), _decode(possession_proof)
    if not wrap or len(wrap) > WRAP_MAX_BYTES or len(sig) != 64:
        raise HTTPException(HTTPStatus.UNPROCESSABLE_ENTITY, "invalid key copy")
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    row = await _locked_link(session, family_id, token, now)
    fk = await _family_key(session, family_id)
    if fk is None or not _claimable(fk) or await _has_logins(session, family_id):
        raise HTTPException(HTTPStatus.BAD_REQUEST, CLAIM_INVALID)
    issued = row.value.get("challenge") if isinstance(row.value, dict) else None
    if (
        not isinstance(issued, dict)
        or issued.get("user_id") != str(user.id)
        or not _live({"digest": "", "expires_at": issued.get("expires_at")}, "", now)
        or issued.get("key_epoch") != fk.key_epoch
        or key_epoch != fk.key_epoch
    ):
        raise HTTPException(HTTPStatus.BAD_REQUEST, CLAIM_INVALID)
    expected = possession_tag(
        b64u_decode(str(issued["ss"])),
        family_id=family_id,
        user_id=user.id,
        key_epoch=fk.key_epoch,
        binding=hashlib.sha256(bytes(user.pub_user_kem or b"") + wrap).digest(),
    )
    if not hmac.compare_digest(expected, proof):
        raise HTTPException(HTTPStatus.BAD_REQUEST, CLAIM_PROOF_INVALID)
    message = (
        b"dm-fmk-sig-v3|"
        + f"fmk:v3:{family_id}:{user.id}:{fk.key_epoch}".encode("ascii")
        + b"|"
        + wrap
    )
    try:
        Ed25519PublicKey.from_public_bytes(bytes(user.pub_user_sign or b"")).verify(sig, message)
    except (InvalidSignature, ValueError) as exc:
        raise HTTPException(HTTPStatus.UNPROCESSABLE_ENTITY, "invalid signature") from exc
    session.add(Membership(user_id=user.id, family_id=family_id, role=Role.owner))
    await session.execute(
        delete(FamilyMemberKey).where(
            FamilyMemberKey.family_id == family_id, FamilyMemberKey.user_id == user.id
        )
    )
    session.add(
        FamilyMemberKey(
            family_id=family_id,
            user_id=user.id,
            key_epoch=fk.key_epoch,
            wrapped_vk=wrap,
            signer_user_id=user.id,
            signature=sig,
        )
    )
    await session.execute(delete(InstanceSetting).where(InstanceSetting.key == _key(family_id)))
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(user.id),
        action=AuditAction.family_claim_use,
        family_id=family_id,
    )
