"""A fold that fails as a whole never fails the keyed read that ran it.

A keyed read folds pending one-way batches. A database or lock error raised
by the fold itself (not a single bad row, which the fold already isolates) failed the read.
The read now folds in a savepoint: on failure the fold's writes are rolled back, the batches
stay pending, a fixed warning is logged and the read is served from the unfolded rows.
"""

from __future__ import annotations

import logging
import time

import pytest
from sqlalchemy import delete
from sqlalchemy.exc import OperationalError

import app.security.boundary as _boundary
from app.models.family_key import VaultBatch
from app.security.grant_context import EPOCH_STORE
from app.security.tokens import create_token
from app.security.vault_grant import VaultKeyBundle, seal_vault_grant
from tests.test_tno_batch_cap_fold import _batches
from tests.test_tno_grants_and_lazy_batches import _seed_tno_family
from tests.test_tno_one_way_measurements import MARKER, _reading


@pytest.mark.asyncio
async def test_a_failed_fold_still_serves_the_read(client, monkeypatch, caplog):
    uid, fid, mid, tv, dk_std, _dkp, vault_kp, _ = await _seed_tno_family(
        email="tno-read-fold-fails@example.com"
    )
    token = create_token(str(uid), "access", token_version=tv)
    for at in ("2026-06-01T10:00:00Z", "2026-06-01T11:00:00Z"):
        r = await client.post(
            f"/families/{fid}/measurements",
            headers={"Authorization": f"Bearer {token}", **MARKER},
            json=_reading(mid, at),
        )
        assert r.status_code == 201, r.text
    assert await _batches(fid) == 2

    real_fold = _boundary._fold_vault_batches_with_cipher
    calls = []

    async def failing_fold(session, family_id, cipher):
        # Do the real work (rows rewritten, batches deleted), then fail as a whole.
        await real_fold(session, family_id, cipher)
        await session.execute(delete(VaultBatch).where(VaultBatch.family_id == family_id))
        calls.append(family_id)
        raise OperationalError("SELECT 1", {}, Exception("lock timeout"))

    monkeypatch.setattr(_boundary, "_fold_vault_batches_with_cipher", failing_fold)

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
    with caplog.at_level(logging.WARNING, logger="app.security.boundary"):
        r = await client.get(
            f"{path}?start=2026-06-01T00:00:00Z&end=2026-06-02T00:00:00Z",
            headers={"Authorization": f"Bearer {token}", "X-Vault-Grant": grant},
        )
    assert calls, "the read did not try to fold"
    # Before the fix the read failed with the fold's error.
    assert r.status_code == 200, r.text
    assert sorted(item["value"] for item in r.json()) == [68.0, 68.0]
    # The fold's writes were rolled back to the savepoint: both batches are still pending.
    assert await _batches(fid) == 2
    messages = [rec.getMessage() for rec in caplog.records if rec.name == "app.security.boundary"]
    assert any("could not fold pending batches" in m for m in messages), messages
    assert not any("lock timeout" in m for m in messages)
