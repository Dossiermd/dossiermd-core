"""A keyed read folds pending one-way batches, and a fold rewrites rows. The
portable archive fences its source with a revision; its own first cipher open folded INSIDE
that fence, so the first download by a family with a pending batch (every new account: the
sign-up person is written one-way) was refused with 409 "The record changed while preparing
the archive". The fold now runs before the revision is taken.
"""

from __future__ import annotations

import time
import zipfile

import pytest

import app.db as _db
from app.export.portable import build_portable_archive
from app.security.grant_context import EPOCH_STORE, GrantRequestContext, _grant_ctx
from app.security.principal import Principal
from app.security.tokens import create_token
from app.security.vault_grant import VaultKeyBundle, seal_vault_grant
from tests.test_tno_batch_cap_fold import _batches
from tests.test_tno_grants_and_lazy_batches import _seed_tno_family
from tests.test_tno_one_way_measurements import MARKER, _reading


@pytest.mark.asyncio
async def test_an_archive_built_by_a_keyed_read_folds_before_its_revision_fence(client):
    uid, fid, mid, tv, dk_std, _dkp, vault_kp, _ = await _seed_tno_family(
        email="archive-read-fold@example.com"
    )
    token = create_token(str(uid), "access", token_version=tv)
    r = await client.post(
        f"/families/{fid}/measurements",
        headers={"Authorization": f"Bearer {token}", **MARKER},
        json=_reading(mid, "2026-06-01T10:00:00Z"),
    )
    assert r.status_code == 201, r.text
    assert await _batches(fid) == 1

    path = f"/families/{fid}/archive"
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
    # The request context an archive download carrying X-Vault-Grant (with the seed) runs in.
    ctx = GrantRequestContext(
        bearer_token=token,
        grant_header=grant,
        method="GET",
        path=path,
        received_at=int(time.time()),
    )
    tok = _grant_ctx.set(ctx)
    try:
        async with _db.SessionLocal() as s:
            # Before the fix: HTTPException 409 "The record changed while preparing the archive."
            spool, _name = await build_portable_archive(s, fid, Principal.user(str(uid)))
    finally:
        ctx.clear()
        _grant_ctx.reset(tok)
    with spool, zipfile.ZipFile(spool) as z:
        assert "data/measurements.json" in z.namelist()
        assert '"value": 68.0' in z.read("data/measurements.json").decode()
    assert await _batches(fid) == 0
