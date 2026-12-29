"""What an owner's device sends to change a ``tno_v3`` family's keys, and the device after it."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import os
import uuid
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import event, select

from app import db
from app.models.family_key import FamilyKey
from app.models.user import User
from app.security.envelope import FamilyCipher, wrap_key_to_xwing
from app.security.grant_context import with_vault_bundle
from app.security.opaque import wrap_recovery_v4
from app.security.recovery import generate_recovery_code
from app.security.rotation import _key_holders, purge_rotation_blobs, rotate_tno_family_keys
from app.security.vault_grant import VaultKeyBundle
from app.security.xwing import xwing_keygen_derand
from tests.device_transport import _family_devices
from tests.outward_helpers import Device

PHRASE = "a new recovery phrase"


def bundle_of(reg: dict, epoch: int) -> VaultKeyBundle:
    return VaultKeyBundle(
        family_id=reg["family_id"],
        key_epoch=epoch,
        dk_standard=bytearray(reg["dk_std"]),
        dk_private=bytearray(reg["dk_priv"]),
        priv_vault_seed=bytearray(reg["pv_seed"]),
        priv_vault_private_seed=bytearray(reg["pvp_seed"]),
    )


def _raw(keys: dict) -> bytes:
    return keys["dk_std"] + keys["pv_seed"] + keys["dk_priv"] + keys["pvp_seed"]


def new_keys(
    reg: dict,
    *others: dict,
    epoch: int = 2,
    holders: dict[uuid.UUID, bytes] | None = None,
    phrase: str = PHRASE,
) -> tuple[dict, dict]:
    """``(the family's new secrets, the arguments the owner's device sends)``. ``others`` are the
    co-members, by their own registration, who get a copy beside the owner. ``holders`` names
    everyone who gets one by their public key instead."""
    fid = reg["family_id"]
    fresh = reg | {k: os.urandom(32) for k in ("dk_std", "dk_priv", "pv_seed", "pvp_seed")}
    raw = _raw(fresh)
    signer = Ed25519PrivateKey.from_private_bytes(reg["user_ed_seed"])

    def pub_sig(slot: int, seed: bytes) -> bytes:
        pub = xwing_keygen_derand(seed).public_key
        return signer.sign(f"dm-pv-sig-v3|{fid}|{epoch}|{slot}|".encode() + pub)

    wraps: dict[uuid.UUID, tuple[bytes, bytes, bytes]] = {}
    if holders is None:
        holders = {
            holder["user_id"]: xwing_keygen_derand(holder["user_xwing_seed"]).public_key
            for holder in (reg, *others)
        }
    for user_id, pub in holders.items():
        aad = f"fmk:v3:{fid}:{user_id}:{epoch}".encode()
        wrapped = wrap_key_to_xwing(pub, raw, aad=aad)
        wraps[user_id] = (
            hashlib.sha256(pub).digest(),
            wrapped,
            signer.sign(b"dm-fmk-sig-v3|" + aad + b"|" + wrapped),
        )
    return fresh, {
        "new_keys": bundle_of(fresh, epoch),
        "new_pub_vault_sig": pub_sig(1, fresh["pv_seed"]),
        "new_pub_vault_private_sig": pub_sig(2, fresh["pvp_seed"]),
        "member_wraps": wraps,
        "recovery_wrapped": wrap_recovery_v4(fid, phrase, raw)[1],
        "actor_id": reg["user_id"],
    }


async def change_family_keys(
    session: Any, family_id: uuid.UUID, _principal: Any = None, *, prepared: Any = None
) -> str:
    """Change the keys of a family whose keys this test's device holds, in the caller's
    transaction. The device opens the family with the new keys from the commit on, and the
    family's other members get their copy. Returns the new recovery phrase."""
    device = _family_devices.get(family_id)
    row = await session.execute(select(FamilyKey.key_epoch).where(FamilyKey.family_id == family_id))
    epoch = row.scalar_one_or_none()
    if device is None or epoch is None:
        raise LookupError(f"no encryption key provisioned for family {family_id}")
    signer = Ed25519PrivateKey.from_private_bytes(device.ed_seed)
    if (owner := await session.get(User, device.user_id)) is None:
        owner = User(id=device.user_id, email=device.email, display_name="Owner", password_hash="!")
        session.add(owner)
    if owner.pub_user_sign is None:
        owner.pub_user_sign = signer.public_key().public_bytes_raw()
    await session.flush()
    holders = await _key_holders(session, family_id, epoch)
    pubs = await session.execute(select(User.id, User.pub_user_kem).where(User.id.in_(holders)))
    old = {
        "family_id": family_id,
        "user_id": device.user_id,
        "user_ed_seed": device.ed_seed,
    }
    phrase = prepared.phrase if prepared is not None else generate_recovery_code()
    fresh, args = await asyncio.to_thread(
        new_keys, old, epoch=epoch + 1, holders=dict(pubs.tuples().all()), phrase=phrase
    )
    with with_vault_bundle(device.bundle(family_id)):  # the device's own request
        await rotate_tno_family_keys(session, family_id, **args)

    @event.listens_for(session.sync_session, "before_commit", once=True)
    def use_the_new_keys(_session: Any) -> None:
        if session.in_transaction():
            device.families[family_id] = (epoch + 1, _raw(fresh))

    return phrase


def backup_cipher(manifest: dict, family_id: uuid.UUID, phrase: str) -> FamilyCipher:
    """What the family's recovery phrase opens in an encrypted backup."""
    from app.backup.archive import _unwrap_v3_recovery_sync

    key = manifest["key"]
    raw = {k: base64.b64decode(key[k]) for k in ("pub_vault", "pub_vault_private")}
    bundle = _unwrap_v3_recovery_sync(
        family_id,
        phrase,
        b"",
        base64.b64decode(key["recovery_wrapped_dek"]),
        raw | {"key_epoch": key["key_epoch"]},
    )
    return FamilyCipher(
        str(family_id),
        bundle.dk_standard,
        key_epoch=bundle.key_epoch,
        _dk_private=bundle.dk_private,
        strict_versioned=True,
    )


async def change_keys(reg: dict, args: dict, *, epoch: int = 1) -> int:
    """Run the key change as the server would, under the owner's current keys."""
    async with db.SessionLocal() as session:
        with with_vault_bundle(bundle_of(reg, epoch)):
            try:
                changed = await rotate_tno_family_keys(session, reg["family_id"], **args)
                await session.commit()
            except BaseException:
                await session.rollback()
                raise
        await purge_rotation_blobs(session)
    return changed.key_epoch


class ChangedDevice(Device):
    """The owner's device once the family is at epoch 2."""

    def bundle(self) -> VaultKeyBundle:
        full = bundle_of(self.reg, 2)
        if self.standard_only:
            full.dk_private = full.priv_vault_private_seed = None
        return full
