"""``vault_batches`` stay bounded.

Before the fix a family's pending one-way batches grew without limit, and a batch that could
never fold (a malformed capsule, a corrupt row) made every keyed write re-run the full-table
inline fold forever.
"""

from __future__ import annotations

import datetime

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select, update

import app.db as _db
import app.security.boundary as _boundary
from app.models.family_key import VaultBatch
from app.models.measurement import Measurement, MetricType
from app.security.boundary import open_family_cipher, open_public_family_cipher
from app.security.grant_context import with_vault_bundle
from app.security.principal import Principal
from app.security.vault_grant import VaultKeyBundle
from app.services.measurement import MeasurementValue, write_measurement_value
from tests.test_tno_grants_and_lazy_batches import _seed_tno_family


async def _batch_count(fid) -> int:
    async with _db.SessionLocal() as s:
        return int(
            await s.scalar(
                select(func.count()).select_from(VaultBatch).where(VaultBatch.family_id == fid)
            )
            or 0
        )


async def test_a_family_holds_at_most_the_pending_batch_cap(client, monkeypatch):
    _uid, fid, mid, *_ = await _seed_tno_family(email="tno-cap@example.com")
    monkeypatch.setattr(_boundary, "MAX_PENDING_VAULT_BATCHES", 2)
    for _ in range(2):
        async with _db.SessionLocal() as s:
            async with open_public_family_cipher(s, fid, member_id=mid):
                pass
            await s.commit()
    assert await _batch_count(fid) == 2

    # Before the fix a third (and a thousandth) batch was opened.
    async with _db.SessionLocal() as s:
        with pytest.raises(HTTPException) as caught:
            async with open_public_family_cipher(s, fid, member_id=mid):
                pass
    assert caught.value.status_code == 428
    assert caught.value.detail["code"] == "vault_pending_batches"
    assert await _batch_count(fid) == 2


async def test_an_unfoldable_batch_stops_triggering_the_inline_fold(client, monkeypatch):
    uid, fid, mid, _tv, dk_std, _dk_priv, vault_kp, _ = await _seed_tno_family(
        email="tno-fold@example.com"
    )
    async with _db.SessionLocal() as s:
        async with open_public_family_cipher(s, fid, member_id=mid) as pub:
            m = Measurement(
                family_id=fid,
                member_id=mid,
                metric_type=MetricType.weight,
                unit="kg",
                measured_at=datetime.datetime(2026, 5, 1, tzinfo=datetime.UTC),
                value_ciphertext=b"",
            )
            write_measurement_value(pub, m, reading=MeasurementValue(70.0, None, None))
            s.add(m)
            await s.flush()
        await s.commit()
    # A malformed capsule: the row it seals can never be folded.
    async with _db.SessionLocal() as s:
        await s.execute(
            update(VaultBatch).where(VaultBatch.family_id == fid).values(kem_capsule=b"\x00" * 1120)
        )
        await s.commit()

    folds = 0
    real_fold = _boundary._fold_vault_batches_with_cipher

    async def counting_fold(*args, **kwargs):
        nonlocal folds
        folds += 1
        return await real_fold(*args, **kwargs)

    monkeypatch.setattr(_boundary, "_fold_vault_batches_with_cipher", counting_fold)
    # The inline fold runs only on a grant-header request.
    monkeypatch.setattr(_boundary, "is_grant_header_request", lambda: True)
    _boundary._FOLD_FAILURES.clear()

    for _ in range(_boundary.FOLD_MAX_FAILURES + 3):
        async with _db.SessionLocal() as s:
            bundle = VaultKeyBundle(
                family_id=fid,
                key_epoch=1,
                dk_standard=bytearray(dk_std),
                priv_vault_seed=bytearray(vault_kp.seed),
            )
            with with_vault_bundle(bundle):
                async with open_family_cipher(s, fid, Principal.user(str(uid)), reason="write"):
                    pass
            await s.commit()

    # Before the fix: one full-table fold per write (6). Now it stops after the bound.
    assert folds == _boundary.FOLD_MAX_FAILURES
    assert await _batch_count(fid) == 1
