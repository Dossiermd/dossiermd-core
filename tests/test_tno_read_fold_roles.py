"""A keyed read folds pending one-way batches only for a login that can write to the family.

A fold re-encrypts the pending rows under the grant's family key and deletes their capsules,
and the server cannot check that key. A viewer's keyed read is served from the pending
batches in memory and leaves them pending; a member's read folds as before.
"""

from __future__ import annotations

import time
import uuid

import pytest

import app.db as _db
from app.models.family import Membership, Role
from app.models.user import User
from app.security.boundary import _may_fold_on_read
from app.security.grant_context import EPOCH_STORE
from app.security.principal import Principal
from app.security.tokens import create_token
from app.security.vault_grant import VaultKeyBundle, seal_vault_grant
from tests.test_tno_batch_cap_fold import _batches
from tests.test_tno_grants_and_lazy_batches import _seed_tno_family
from tests.test_tno_one_way_measurements import MARKER, _reading


async def _add_login(fid, email: str, role: Role) -> tuple[uuid.UUID, int]:
    async with _db.SessionLocal() as s:
        user = User(email=email, display_name=email.split("@")[0], is_active=True)
        s.add(user)
        await s.flush()
        s.add(Membership(user_id=user.id, family_id=fid, role=role))
        await s.commit()
        return user.id, user.token_version


async def _keyed_get(client, fid, token, dk_std, vault_kp):
    path = f"/families/{fid}/measurements"
    grant = seal_vault_grant(
        epoch=EPOCH_STORE.current_epoch(),
        bundle=VaultKeyBundle(
            family_id=fid,
            key_epoch=1,
            dk_standard=bytearray(dk_std),
            priv_vault_seed=bytearray(vault_kp.seed),
        ),
        bearer_token=token,
        method="GET",
        path=path,
        timestamp=int(time.time()),
    )
    return await client.get(
        f"{path}?start=2026-06-01T00:00:00Z&end=2026-06-02T00:00:00Z",
        headers={"Authorization": f"Bearer {token}", "X-Vault-Grant": grant},
    )


@pytest.mark.asyncio
async def test_a_viewers_keyed_read_is_served_and_leaves_batches_pending(client):
    uid, fid, mid, tv, dk_std, _dkp, vault_kp, _ = await _seed_tno_family(
        email="read-fold-roles-owner@example.com"
    )
    owner_token = create_token(str(uid), "access", token_version=tv)
    for at in ("2026-06-01T10:00:00Z", "2026-06-01T11:00:00Z"):
        r = await client.post(
            f"/families/{fid}/measurements",
            headers={"Authorization": f"Bearer {owner_token}", **MARKER},
            json=_reading(mid, at),
        )
        assert r.status_code == 201, r.text
    assert await _batches(fid) == 2

    vid, vtv = await _add_login(fid, "read-fold-roles-viewer@example.com", Role.viewer)
    viewer_token = create_token(str(vid), "access", token_version=vtv)
    r = await _keyed_get(client, fid, viewer_token, dk_std, vault_kp)
    assert r.status_code == 200, r.text
    assert sorted(item["value"] for item in r.json()) == [68.0, 68.0]
    # Before the fix the viewer's read folded both batches under its own grant's key.
    assert await _batches(fid) == 2

    mem_id, mem_tv = await _add_login(fid, "read-fold-roles-member@example.com", Role.member)
    member_token = create_token(str(mem_id), "access", token_version=mem_tv)
    r = await _keyed_get(client, fid, member_token, dk_std, vault_kp)
    assert r.status_code == 200, r.text
    assert sorted(item["value"] for item in r.json()) == [68.0, 68.0]
    assert await _batches(fid) == 0


@pytest.mark.asyncio
async def test_may_fold_on_read_needs_a_writing_membership_of_this_family(client):
    uid, fid, *_ = await _seed_tno_family(email="read-fold-roles-unit@example.com")
    admin_id, _ = await _add_login(fid, "read-fold-roles-admin@example.com", Role.admin)
    member_id, _ = await _add_login(fid, "read-fold-roles-mem@example.com", Role.member)
    viewer_id, _ = await _add_login(fid, "read-fold-roles-view@example.com", Role.viewer)
    _other_uid, other_fid, *_ = await _seed_tno_family(email="read-fold-roles-other@example.com")

    async with _db.SessionLocal() as s:
        assert await _may_fold_on_read(s, fid, Principal.user(str(uid))) is True
        assert await _may_fold_on_read(s, fid, Principal.user(str(admin_id))) is True
        assert await _may_fold_on_read(s, fid, Principal.user(str(member_id))) is True
        assert await _may_fold_on_read(s, fid, Principal.user(str(viewer_id))) is False
        # A login of another family, an unknown id and a worker never fold here.
        assert await _may_fold_on_read(s, other_fid, Principal.user(str(uid))) is False
        assert await _may_fold_on_read(s, fid, Principal.user(str(uuid.uuid4()))) is False
        assert await _may_fold_on_read(s, fid, Principal.worker("indexer")) is False
