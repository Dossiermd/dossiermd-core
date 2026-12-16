from __future__ import annotations

import io
import uuid
import zipfile

import pytest
from sqlalchemy import delete, func, select

from app import db
from app.backup.archive import create_backup, restore_backup, restore_backup_zip
from app.config import get_settings
from app.models.erasure import ErasureRequest, ErasureSideEffect
from app.models.family import Family, FamilyMember
from app.models.family_key import FamilyKey
from app.models.record import MedicalRecord
from app.security.boundary import open_family_cipher
from app.security.principal import Principal
from app.services.erasure.guard import ErasedFamilyError
from app.services.erasure.ledger import read_mirror
from app.services.erasure.restore import recovery_scope
from app.services.erasure.sweep import sweep_family
from tests.erasure_helpers import _add_member, _add_record, _auth, _backup_then_erase, _register
from tests.recent_auth_cases import proof_headers
from tests.restore_helpers import replay_restored


@pytest.fixture(autouse=True)
def ledger_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "erasure_ledger_dir", str(tmp_path))
    return tmp_path


@pytest.mark.asyncio
async def test_restore_of_erased_family_is_refused_and_writes_nothing(client, ledger_dir):
    unit_id, zip_bytes, code = await _backup_then_erase(client, "restore-refused@example.com")
    # Prove the database alone refuses a restore, even if its mirror is missing.
    for path in ledger_dir.rglob("*.json"):
        path.unlink()
    assert await read_mirror() == []
    async with recovery_scope(), db.SessionLocal() as session:
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            with pytest.raises(
                ErasedFamilyError, match="erased families cannot be restored"
            ) as exc:
                await restore_backup_zip(session, zf, code, Principal.worker("restore"))
        assert exc.value.family_id == uuid.UUID(unit_id)
        assert not session.new
        for model in (Family, FamilyKey, FamilyMember, MedicalRecord):
            column = model.id if model is Family else model.family_id
            n = (
                await session.execute(
                    select(func.count()).select_from(model).where(column == uuid.UUID(unit_id))
                )
            ).scalar_one()
            assert n == 0
        await session.rollback()


@pytest.mark.asyncio
async def test_restore_refused_by_mirror_only_entry(client):
    """An older database has no erasure row, but the off-database mirror does."""
    unit_id, zip_bytes, code = await _backup_then_erase(client, "mirror-only@example.com")
    entries = await read_mirror()
    assert any(e["scope"] == "family" and e["target_family_id"] == unit_id for e in entries)
    async with db.SessionLocal() as session:
        await session.execute(delete(ErasureSideEffect))
        await session.execute(delete(ErasureRequest))
        await session.commit()
    async with recovery_scope(), db.SessionLocal() as session:
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            with pytest.raises(ErasedFamilyError, match="erased families cannot be restored"):
                await restore_backup_zip(session, zf, code, Principal.worker("restore"))
        assert not session.new
        assert await session.get(Family, uuid.UUID(unit_id)) is None


@pytest.mark.asyncio
async def test_restore_of_never_erased_family_still_works(client):
    """Disaster recovery still works when neither ledger records an erasure."""
    reg = await _register(client, "restore-allowed@example.com")
    token, code = reg["access_token"], reg["recovery_code"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    alice = await _add_member(client, token, unit_id, "Alice")
    record = await _add_record(client, token, unit_id, alice["id"], "Restorable")
    backup = await client.get(
        f"/families/{unit_id}/backup", headers=await proof_headers(client, _auth(token), unit_id)
    )
    assert backup.status_code == 200, backup.text
    family_id = uuid.UUID(unit_id)
    async with db.SessionLocal() as session:
        await sweep_family(session, family_id)
        await session.commit()
        assert await session.get(Family, family_id) is None
        assert await session.get(MedicalRecord, uuid.UUID(record["id"])) is None
        assert (await session.execute(select(ErasureRequest))).scalars().all() == []
    assert await read_mirror() == []

    async with recovery_scope():
        async with db.SessionLocal() as session:
            with zipfile.ZipFile(io.BytesIO(backup.content)) as zf:
                restored_id = await restore_backup_zip(
                    session, zf, code, Principal.worker("restore")
                )
            await session.commit()
            assert restored_id == family_id
        # The fence holds until the real replay verifies this generation.
        assert await replay_restored() == 1
    async with db.SessionLocal() as session:
        assert await session.get(Family, family_id) is not None
        assert (
            await session.execute(select(FamilyKey).where(FamilyKey.family_id == family_id))
        ).scalar_one_or_none() is not None
        assert await session.get(FamilyMember, uuid.UUID(alice["id"])) is not None
        row = await session.get(MedicalRecord, uuid.UUID(record["id"]))
        assert row is not None
        async with open_family_cipher(
            session, family_id, Principal.worker("verify"), reason="restore-verify"
        ) as cipher:
            assert (
                cipher.decrypt_str(
                    row.title_ciphertext, context=row.aad_context("title_ciphertext")
                )
                == "Restorable"
            )


@pytest.mark.asyncio
@pytest.mark.parametrize("mirror_only", [False, True])
async def test_legacy_restore_of_erased_family_is_refused(client, mirror_only):
    reg = await _register(client, "legacy-refused@example.com")
    token, code = reg["access_token"], reg["recovery_code"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    alice = await _add_member(client, token, unit_id, "Alice")
    await _add_record(client, token, unit_id, alice["id"], "Restorable")
    family_id = uuid.UUID(unit_id)
    async with db.SessionLocal() as session:
        archive = await create_backup(session, family_id, Principal.worker("backup"))
        await session.commit()
    erase = await client.post(
        f"/families/{unit_id}/erase",
        json={"password": "correct horse battery staple", "confirm": "DELETE"},
        headers=_auth(token),
    )
    assert erase.status_code == 202, erase.text
    assert any(e["target_family_id"] == unit_id for e in await read_mirror())
    async with recovery_scope(), db.SessionLocal() as session:
        if mirror_only:
            await session.execute(delete(ErasureSideEffect))
            await session.execute(delete(ErasureRequest))
            await session.commit()
        with pytest.raises(ErasedFamilyError, match="erased families cannot be restored"):
            await restore_backup(session, archive, code, Principal.worker("restore"))
        assert not session.new
        assert await session.get(Family, family_id) is None


@pytest.mark.asyncio
async def test_cli_restore_prints_refusal_without_traceback(
    client, tmp_path, monkeypatch, capsys, mail
):
    # The export notice is mailed on GET /backup; keep it out of captured stdout.
    from app import cli

    unit_id, zip_bytes, code = await _backup_then_erase(client, "cli-refused@example.com")
    path = tmp_path / "backup.zip"
    path.write_bytes(zip_bytes)
    monkeypatch.setattr(cli, "SessionLocal", db.SessionLocal)
    args = cli.build_parser().parse_args(["restore", "--in", str(path), "--recovery-code", code])
    with pytest.raises(SystemExit) as exc:
        await cli._restore(args)
    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith(f"error: family {unit_id} was erased on ")
    assert captured.err.endswith("; erased families cannot be restored\n")
    assert "Traceback" not in captured.err


pytestmark = pytest.mark.usefixtures("host_restore_runner")
