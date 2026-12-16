"""An existing family-key wrap cannot be substituted by another admin.

``POST /units/{family_id}/member-keys`` used to overwrite any member's wrap for the current epoch
on a valid signature from any admin. A wrap of an attacker-chosen bundle would make the target's
device encrypt new records under a key only the signer knows.
"""

from __future__ import annotations

import uuid

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import select

from app import db as _appdb
from app.models.family import Membership, Role
from app.models.family_key import FamilyMemberKey
from app.models.user import User
from app.security.envelope import wrap_key_to_xwing
from app.security.opaque import b64u_decode, b64u_encode
from app.services.password_reset_hold import wrap_digest
from tests.test_tno_opaque_auth import _opaque_register_helper

pytestmark = pytest.mark.asyncio


async def _wrap(client, *, signer: dict, fid: uuid.UUID, target: dict, bundle: bytes):
    """POST a correctly signed wrap of ``bundle`` for ``target``, signed by ``signer``."""
    token = signer["tokens"]["access_token"]
    pub = await client.get(
        f"/units/{fid}/member-keys/public", headers={"Authorization": f"Bearer {token}"}
    )
    assert pub.status_code == 200, pub.text
    row = next(r for r in pub.json() if r["user_id"] == str(target["user_id"]))
    aad = f"fmk:v3:{fid}:{target['user_id']}:1".encode("ascii")
    wrapped = wrap_key_to_xwing(b64u_decode(row["pub_user_kem"]), bundle, aad=aad)
    sig = Ed25519PrivateKey.from_private_bytes(signer["user_ed_seed"]).sign(
        b"dm-fmk-sig-v3|" + aad + b"|" + wrapped
    )
    resp = await client.post(
        f"/units/{fid}/member-keys",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "user_id": str(target["user_id"]),
            "key_epoch": 1,
            "wrapped_vk": b64u_encode(wrapped),
            "signature": b64u_encode(sig),
        },
    )
    return resp, wrapped


async def _stored_wrap(fid: uuid.UUID, user_id: uuid.UUID) -> FamilyMemberKey:
    async with _appdb.SessionLocal() as db:
        row = await db.scalar(
            select(FamilyMemberKey).where(
                FamilyMemberKey.family_id == fid,
                FamilyMemberKey.user_id == user_id,
                FamilyMemberKey.key_epoch == 1,
            )
        )
        assert row is not None
        return row


async def test_admin_cannot_substitute_an_existing_family_key_wrap(client):
    owner = await _opaque_register_helper(
        client, email="fmk-owner@example.com", password="Owner-Wrap-Pass-1!"
    )
    admin = await _opaque_register_helper(
        client, email="fmk-admin@example.com", password="Admin-Wrap-Pass-2!"
    )
    peer = await _opaque_register_helper(
        client, email="fmk-peer@example.com", password="Peer-Wrap-Pass-3!"
    )
    fid: uuid.UUID = owner["family_id"]
    async with _appdb.SessionLocal() as db:
        db.add(Membership(user_id=admin["user_id"], family_id=fid, role=Role.admin))
        db.add(Membership(user_id=peer["user_id"], family_id=fid, role=Role.admin))
        await db.commit()

    real = owner["dk_std"] + owner["pv_seed"] + owner["dk_priv"] + owner["pvp_seed"]
    chosen = bytes([0x41]) * len(real)  # the bundle a hostile admin would substitute

    # First wraps are allowed: the owner shares the real key with both admins.
    for target in (admin, peer):
        resp, _ = await _wrap(client, signer=owner, fid=fid, target=target, bundle=real)
        assert resp.status_code == 201, resp.text

    owner_before = (await _stored_wrap(fid, owner["user_id"])).wrapped_vk
    peer_before = (await _stored_wrap(fid, peer["user_id"])).wrapped_vk

    # An admin may not rewrite the owner's wrap ...
    resp, _ = await _wrap(client, signer=admin, fid=fid, target=owner, bundle=chosen)
    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"]["code"] == "member_key_exists"
    # ... nor a peer admin's.
    resp, _ = await _wrap(client, signer=admin, fid=fid, target=peer, bundle=chosen)
    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"]["code"] == "member_key_exists"

    owner_row = await _stored_wrap(fid, owner["user_id"])
    peer_row = await _stored_wrap(fid, peer["user_id"])
    assert owner_row.wrapped_vk == owner_before
    assert peer_row.wrapped_vk == peer_before
    assert peer_row.signer_user_id == owner["user_id"]

    # A member may replace their OWN wrap (re-wrap after a credential change) ...
    resp, own_wrapped = await _wrap(client, signer=admin, fid=fid, target=admin, bundle=real)
    assert resp.status_code == 201, resp.text
    assert (await _stored_wrap(fid, admin["user_id"])).wrapped_vk == own_wrapped
    # ... and an owner may re-wrap for a non-owner member (co-owner recovery).
    resp, rewrapped = await _wrap(client, signer=owner, fid=fid, target=peer, bundle=real)
    assert resp.status_code == 201, resp.text
    assert (await _stored_wrap(fid, peer["user_id"])).wrapped_vk == rewrapped


async def test_a_wrap_kept_through_a_reset_can_be_shared_again_by_any_admin(client):
    owner = await _opaque_register_helper(
        client, email="fmk-reset-owner@example.com", password="Owner-Wrap-Pass-1!"
    )
    admin = await _opaque_register_helper(
        client, email="fmk-reset-admin@example.com", password="Admin-Wrap-Pass-2!"
    )
    peer = await _opaque_register_helper(
        client, email="fmk-reset-peer@example.com", password="Peer-Wrap-Pass-3!"
    )
    fid: uuid.UUID = owner["family_id"]
    async with _appdb.SessionLocal() as db:
        db.add(Membership(user_id=admin["user_id"], family_id=fid, role=Role.admin))
        db.add(Membership(user_id=peer["user_id"], family_id=fid, role=Role.admin))
        await db.commit()
    real = owner["dk_std"] + owner["pv_seed"] + owner["dk_priv"] + owner["pvp_seed"]
    for target in (admin, peer):
        resp, _ = await _wrap(client, signer=owner, fid=fid, target=target, bundle=real)
        assert resp.status_code == 201, resp.text

    # The peer's login was reset: its kept wrap is sealed to the replaced public key.
    stale = await _stored_wrap(fid, peer["user_id"])
    async with _appdb.SessionLocal() as db:
        user = await db.get(User, peer["user_id"])
        user.rekeyed_family_wraps = [
            {"family_id": str(fid), "key_epoch": 1, "digest": wrap_digest(stale.wrapped_vk)}
        ]
        await db.commit()

    listed = await client.get(
        f"/units/{fid}/member-keys/public",
        headers={"Authorization": f"Bearer {admin['tokens']['access_token']}"},
    )
    by_user = {row["user_id"]: row["has_family_key"] for row in listed.json()}
    assert by_user[str(peer["user_id"])] is False  # reads as waiting, not as holding the key
    assert by_user[str(admin["user_id"])] is True

    # Sharing again replaces only the dead wrap, so a peer admin may do it.
    resp, shared = await _wrap(client, signer=admin, fid=fid, target=peer, bundle=real)
    assert resp.status_code == 201, resp.text
    assert (await _stored_wrap(fid, peer["user_id"])).wrapped_vk == shared
    # The rewritten wrap is live again: a second substitution by that admin is refused.
    resp, _ = await _wrap(client, signer=admin, fid=fid, target=peer, bundle=bytes(len(real)))
    assert resp.status_code == 409, resp.text


async def _reset_wrap(fid: uuid.UUID, user_id: uuid.UUID) -> None:
    """Mark ``user_id``'s wrap as kept through a credential reset (sealed to a replaced key)."""
    stale = await _stored_wrap(fid, user_id)
    async with _appdb.SessionLocal() as db:
        user = await db.get(User, user_id)
        user.rekeyed_family_wraps = [
            {"family_id": str(fid), "key_epoch": 1, "digest": wrap_digest(stale.wrapped_vk)}
        ]
        await db.commit()


async def test_an_owners_dead_wrap_is_shared_again_only_by_an_owner(client):
    owner = await _opaque_register_helper(
        client, email="fmk-dead-owner@example.com", password="Owner-Wrap-Pass-1!"
    )
    co_owner = await _opaque_register_helper(
        client, email="fmk-dead-coowner@example.com", password="Coown-Wrap-Pass-4!"
    )
    admin = await _opaque_register_helper(
        client, email="fmk-dead-admin@example.com", password="Admin-Wrap-Pass-2!"
    )
    fid: uuid.UUID = owner["family_id"]
    async with _appdb.SessionLocal() as db:
        db.add(Membership(user_id=co_owner["user_id"], family_id=fid, role=Role.owner))
        db.add(Membership(user_id=admin["user_id"], family_id=fid, role=Role.admin))
        await db.commit()
    real = owner["dk_std"] + owner["pv_seed"] + owner["dk_priv"] + owner["pvp_seed"]
    for target in (co_owner, admin):
        resp, _ = await _wrap(client, signer=owner, fid=fid, target=target, bundle=real)
        assert resp.status_code == 201, resp.text

    # The owner's login was reset: its kept wrap opens nothing any more.
    await _reset_wrap(fid, owner["user_id"])
    before = (await _stored_wrap(fid, owner["user_id"])).wrapped_vk

    # An admin may not choose the key the owner's device will trust, even over a dead wrap.
    chosen = bytes([0x41]) * len(real)
    resp, _ = await _wrap(client, signer=admin, fid=fid, target=owner, bundle=chosen)
    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"]["code"] == "member_key_exists"
    assert (await _stored_wrap(fid, owner["user_id"])).wrapped_vk == before

    # Another owner may share it again.
    resp, shared = await _wrap(client, signer=co_owner, fid=fid, target=owner, bundle=real)
    assert resp.status_code == 201, resp.text
    row = await _stored_wrap(fid, owner["user_id"])
    assert row.wrapped_vk == shared
    assert row.signer_user_id == co_owner["user_id"]


async def test_a_member_key_wrap_runs_under_the_family_crypto_lock(client, monkeypatch):
    from app.api import units as units_api

    owner = await _opaque_register_helper(
        client, email="fmk-lock-owner@example.com", password="Owner-Wrap-Pass-1!"
    )
    admin = await _opaque_register_helper(
        client, email="fmk-lock-admin@example.com", password="Admin-Wrap-Pass-2!"
    )
    fid: uuid.UUID = owner["family_id"]
    async with _appdb.SessionLocal() as db:
        db.add(Membership(user_id=admin["user_id"], family_id=fid, role=Role.admin))
        await db.commit()

    real_lock = units_api.acquire_family_crypto_lock
    locked: list[uuid.UUID] = []

    async def spy(session, family_id, *, blocking=False):
        got = await real_lock(session, family_id, blocking=blocking)
        locked.append(family_id)
        return got

    monkeypatch.setattr(units_api, "acquire_family_crypto_lock", spy)
    real = owner["dk_std"] + owner["pv_seed"] + owner["dk_priv"] + owner["pvp_seed"]
    resp, _ = await _wrap(client, signer=owner, fid=fid, target=admin, bundle=real)
    assert resp.status_code == 201, resp.text
    assert locked == [fid]
