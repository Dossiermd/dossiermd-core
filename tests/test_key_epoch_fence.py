"""A write opened under a family key epoch refuses to commit once the
family has moved to a later epoch.

SQLite has no row lock: these tests move the epoch inside the writing transaction, which is
what the fence reads at commit. The concurrent case (another transaction commits the new
epoch while this one writes) is ``tests/test_key_epoch_fence_pg.py``.
"""

from __future__ import annotations

import pytest
from sqlalchemy import insert, select, update

import app.db as _db
from app.models.family_key import FamilyKey
from app.models.record import MedicalRecord, RecordType
from app.security.boundary import StaleKeyEpochError, open_family_cipher
from app.security.grant_context import with_vault_bundle
from app.security.principal import Principal
from app.security.vault_grant import VaultKeyBundle
from tests.test_tno_grants_and_lazy_batches import _seed_tno_family


def _bundle(fid, dk_std) -> VaultKeyBundle:
    return VaultKeyBundle(family_id=fid, key_epoch=1, dk_standard=bytearray(dk_std))


async def _move_epoch(session, fid, epoch: int) -> None:
    """Another writer's rotation, as this transaction will read it at commit."""
    await session.execute(
        update(FamilyKey)
        .where(FamilyKey.family_id == fid)
        .values(key_epoch=epoch)
        .execution_options(synchronize_session=False)
    )


async def _records(fid) -> int:
    async with _db.SessionLocal() as s:
        return len(
            (await s.execute(select(MedicalRecord.id).where(MedicalRecord.family_id == fid))).all()
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["orm", "core"])
async def test_a_write_opened_at_an_older_epoch_refuses_to_commit(client, how):
    uid, fid, mid, _tv, dk_std, _dkp, _vkp, _vpkp = await _seed_tno_family(
        email=f"fence-{how}@example.com"
    )
    async with _db.SessionLocal() as s:
        with with_vault_bundle(_bundle(fid, dk_std)):
            async with open_family_cipher(s, fid, Principal.user(str(uid)), reason="t") as c:
                blob = c.encrypt(b"Written at epoch 1", context=b"record:fence")
                if how == "orm":
                    s.add(
                        MedicalRecord(
                            family_id=fid,
                            member_id=mid,
                            record_type=RecordType.note,
                            title_ciphertext=blob,
                        )
                    )
                else:
                    await s.execute(
                        insert(MedicalRecord).values(
                            family_id=fid,
                            member_id=mid,
                            record_type=RecordType.note,
                            title_ciphertext=blob,
                        )
                    )
            await _move_epoch(s, fid, 2)
            with pytest.raises(StaleKeyEpochError) as err:
                await s.commit()
        await s.rollback()

    assert err.value.status_code == 428
    assert err.value.detail["code"] == "vault_key_epoch_mismatch"
    assert err.value.detail["expected_key_epoch"] == 2
    assert err.value.detail["actual_key_epoch"] == 1
    assert await _records(fid) == 0


@pytest.mark.asyncio
async def test_a_write_at_the_current_epoch_commits(client):
    uid, fid, mid, _tv, dk_std, _dkp, _vkp, _vpkp = await _seed_tno_family(
        email="fence-current@example.com"
    )
    async with _db.SessionLocal() as s:
        with with_vault_bundle(_bundle(fid, dk_std)):
            async with open_family_cipher(s, fid, Principal.user(str(uid)), reason="t") as c:
                s.add(
                    MedicalRecord(
                        family_id=fid,
                        member_id=mid,
                        record_type=RecordType.note,
                        title_ciphertext=c.encrypt(b"x", context=b"record:fence"),
                    )
                )
            await s.commit()
    assert await _records(fid) == 1


@pytest.mark.asyncio
async def test_a_read_transaction_records_no_epoch_and_runs_no_fence_query(client):
    uid, fid, _mid, _tv, dk_std, _dkp, _vkp, _vpkp = await _seed_tno_family(
        email="fence-read@example.com"
    )
    statements: list[str] = []
    async with _db.SessionLocal() as s:
        with with_vault_bundle(_bundle(fid, dk_std)):
            async with open_family_cipher(
                s, fid, Principal.user(str(uid)), reason="t", for_write=False
            ):
                pass
            assert "tno_write_epochs" not in s.info

            from sqlalchemy import event

            def _seen(_conn, _cursor, statement, *_args):
                statements.append(statement)

            engine = s.bind.sync_engine if hasattr(s.bind, "sync_engine") else s.bind
            event.listen(engine, "before_cursor_execute", _seen)
            try:
                await _move_epoch(s, fid, 2)
                statements.clear()
                await s.commit()
            finally:
                event.remove(engine, "before_cursor_execute", _seen)
    assert not any("family_keys" in stmt for stmt in statements)


@pytest.mark.asyncio
async def test_the_transaction_that_moves_the_epoch_is_not_refused(client):
    """A rotation closes its own old-epoch leases (``invalidate_family_ciphers``)."""
    from app.security.boundary import invalidate_family_ciphers

    uid, fid, mid, _tv, dk_std, _dkp, _vkp, _vpkp = await _seed_tno_family(
        email="fence-rotation@example.com"
    )
    async with _db.SessionLocal() as s:
        with with_vault_bundle(_bundle(fid, dk_std)):
            async with open_family_cipher(s, fid, Principal.user(str(uid)), reason="t") as c:
                s.add(
                    MedicalRecord(
                        family_id=fid,
                        member_id=mid,
                        record_type=RecordType.note,
                        title_ciphertext=c.encrypt(b"x", context=b"record:fence"),
                    )
                )
            await _move_epoch(s, fid, 2)
            invalidate_family_ciphers(s, fid)
            await s.commit()
    assert await _records(fid) == 1


@pytest.mark.asyncio
async def test_a_refused_commit_answers_428_over_http(client, monkeypatch):
    """The refusal reaches the client as today's 428, so it refreshes keys and retries."""
    import time

    from app.api import measurement as measurement_service
    from app.security.grant_context import EPOCH_STORE
    from app.security.tokens import create_token
    from app.security.vault_grant import seal_vault_grant

    uid, fid, mid, tv, dk_std, _dkp, _vkp, _vpkp = await _seed_tno_family(
        email="fence-http@example.com"
    )
    token = create_token(str(uid), "access", token_version=tv)
    path = f"/families/{fid}/measurements"
    real = measurement_service.create_measurement

    async def create_then_rotate(session, *args, **kwargs):
        out = await real(session, *args, **kwargs)
        await _move_epoch(session, fid, 2)
        return out

    monkeypatch.setattr(measurement_service, "create_measurement", create_then_rotate)
    grant = seal_vault_grant(
        epoch=EPOCH_STORE.current_epoch(),
        bundle=_bundle(fid, dk_std),
        bearer_token=token,
        method="POST",
        path=path,
        timestamp=int(time.time()),
    )
    r = await client.post(
        path,
        headers={"Authorization": f"Bearer {token}", "X-Vault-Grant": grant},
        json={
            "member_id": str(mid),
            "metric_type": "heart_rate",
            "value": 60.0,
            "unit": "bpm",
            "measured_at": "2026-06-01T10:00:00Z",
        },
    )
    assert r.status_code == 428, r.text
    assert r.json()["detail"]["code"] == "vault_key_epoch_mismatch"
