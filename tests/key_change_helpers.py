"""What an owner's device sends to change a ``tno_v3`` family's keys, and the device after it."""

from __future__ import annotations

import hashlib
import os
import uuid

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import select

from app import db
from app.models.feature_flag import FeatureFlag
from app.security.envelope import wrap_key_to_xwing
from app.security.grant_context import with_vault_bundle
from app.security.opaque import wrap_recovery_v4
from app.security.rotation import purge_rotation_blobs, rotate_tno_family_keys
from app.security.vault_grant import VaultKeyBundle
from app.security.xwing import xwing_keygen_derand
from app.services.key_change import FLAG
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


def new_keys(reg: dict, *others: dict, epoch: int = 2) -> tuple[dict, dict]:
    """``(the family's new secrets, the arguments the owner's device sends)``. ``others`` are the
    co-members, by their own registration, who get a copy beside the owner."""
    fid = reg["family_id"]
    fresh = reg | {k: os.urandom(32) for k in ("dk_std", "dk_priv", "pv_seed", "pvp_seed")}
    raw = fresh["dk_std"] + fresh["pv_seed"] + fresh["dk_priv"] + fresh["pvp_seed"]
    signer = Ed25519PrivateKey.from_private_bytes(reg["user_ed_seed"])

    def pub_sig(slot: int, seed: bytes) -> bytes:
        pub = xwing_keygen_derand(seed).public_key
        return signer.sign(f"dm-pv-sig-v3|{fid}|{epoch}|{slot}|".encode() + pub)

    wraps: dict[uuid.UUID, tuple[bytes, bytes, bytes]] = {}
    for holder in (reg, *others):
        aad = f"fmk:v3:{fid}:{holder['user_id']}:{epoch}".encode()
        pub = xwing_keygen_derand(holder["user_xwing_seed"]).public_key
        wrapped = wrap_key_to_xwing(pub, raw, aad=aad)
        wraps[holder["user_id"]] = (
            hashlib.sha256(pub).digest(),
            wrapped,
            signer.sign(b"dm-fmk-sig-v3|" + aad + b"|" + wrapped),
        )
    return fresh, {
        "new_keys": bundle_of(fresh, epoch),
        "new_pub_vault_sig": pub_sig(1, fresh["pv_seed"]),
        "new_pub_vault_private_sig": pub_sig(2, fresh["pvp_seed"]),
        "member_wraps": wraps,
        "recovery_wrapped": wrap_recovery_v4(fid, PHRASE, raw)[1],
        "actor_id": reg["user_id"],
    }


async def change_keys(reg: dict, args: dict) -> int:
    """Run the key change as the server would, under the owner's current keys."""
    async with db.SessionLocal() as session:
        with with_vault_bundle(bundle_of(reg, 1)):
            try:
                epoch = await rotate_tno_family_keys(session, reg["family_id"], **args)
                await session.commit()
            except BaseException:
                await session.rollback()
                raise
        await purge_rotation_blobs(session)
    return epoch


class ChangedDevice(Device):
    """The owner's device once the family is at epoch 2."""

    def bundle(self) -> VaultKeyBundle:
        full = bundle_of(self.reg, 2)
        if self.standard_only:
            full.dk_private = full.priv_vault_private_seed = None
        return full


async def turn_on_key_changes() -> None:
    async with db.SessionLocal() as session:
        flag = await session.scalar(select(FeatureFlag).where(FeatureFlag.key == FLAG))
        if flag is None:
            session.add(FeatureFlag(key=FLAG, default_enabled=True, rules={}))
        else:
            flag.default_enabled = True
        await session.commit()
