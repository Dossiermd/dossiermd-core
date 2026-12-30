"""A ``tno_v3`` backup carries the family's key commitments, and restore writes them.

The commitments are computed from the keys the recovery phrase opened. A backup whose stored
commitments name other keys is refused before anything is written: restoring it would leave a
family whose first unlock is refused."""

from __future__ import annotations

import base64
import io
import os
import uuid
from typing import Any

import pytest
from sqlalchemy import delete, select

import app.db as _appdb
from app.backup.archive import apply_validated_backup
from app.backup.validation import BackupValidationError
from app.models.family import Family, FamilyMember
from app.models.family_key import FamilyKey, FamilyMemberKey
from app.models.restore_replay import RestoreReplay
from app.security.grant_context import with_vault_bundle
from app.security.key_commitment import commit_private, commit_standard
from app.security.principal import Principal
from app.services.erasure.restore import recovery_scope
from tests.restore_helpers import admit, backup_bytes, child_check, unpack_backup
from tests.test_tno_blind_ingest_and_backup import _bundle
from tests.test_tno_opaque_auth import _opaque_register_helper

pytestmark = pytest.mark.asyncio


async def _backup(reg: dict[str, Any]) -> tuple[dict[str, Any], dict[str, bytes]]:
    async with _appdb.SessionLocal() as session:
        principal = Principal.user(str(reg["user_id"]))
        return unpack_backup(await backup_bytes(session, reg["family_id"], principal))


async def _wipe(fid: uuid.UUID) -> None:
    async with _appdb.SessionLocal() as session:
        await session.execute(delete(FamilyMemberKey).where(FamilyMemberKey.family_id == fid))
        await session.execute(delete(FamilyKey).where(FamilyKey.family_id == fid))
        await session.execute(delete(Family).where(Family.id == fid))
        await session.commit()


async def _restore(reg: dict[str, Any], manifest: dict[str, Any], blobs: dict[str, bytes]) -> None:
    # The restore runner's own field checks, then the server's validation, as a restore runs them.
    child_check(manifest)
    admitted = admit(manifest, member_names=frozenset(blobs))
    async with recovery_scope():
        async with _appdb.SessionLocal() as session:
            with with_vault_bundle(_bundle(reg)):
                await apply_validated_backup(
                    session,
                    admitted,
                    {n: io.BytesIO(b) for n, b in blobs.items()},
                    Principal.user(str(reg["user_id"])),
                )
            await session.execute(delete(RestoreReplay))
            await session.commit()


async def _key_row(fid: uuid.UUID) -> FamilyKey | None:
    async with _appdb.SessionLocal() as session:
        return await session.scalar(select(FamilyKey).where(FamilyKey.family_id == fid))


async def _register(client: Any, email: str) -> dict[str, Any]:
    return await _opaque_register_helper(client, email=email, password="Backup-Kc-Pass-12345!")


async def test_a_backup_round_trip_keeps_the_key_commitments(client):
    reg = await _register(client, "kc-roundtrip@example.com")
    fid = reg["family_id"]
    kc_std = commit_standard(reg["dk_std"], fid, 1)
    kc_priv = commit_private(reg["dk_priv"], fid, 1)
    async with _appdb.SessionLocal() as session:
        row = await session.scalar(select(FamilyKey).where(FamilyKey.family_id == fid))
        assert row is not None
        row.kc_std, row.kc_priv = kc_std, kc_priv
        await session.commit()

    manifest, blobs = await _backup(reg)
    assert base64.b64decode(manifest["key"]["kc_std"]) == kc_std
    assert base64.b64decode(manifest["key"]["kc_priv"]) == kc_priv

    await _wipe(fid)
    await _restore(reg, manifest, blobs)
    restored = await _key_row(fid)
    assert restored is not None
    assert (restored.kc_std, restored.kc_priv) == (kc_std, kc_priv)


async def test_a_backup_of_a_family_without_commitments_restores_with_them_computed(client):
    reg = await _register(client, "kc-legacy@example.com")
    fid = reg["family_id"]
    manifest, blobs = await _backup(reg)
    manifest["key"].update(kc_std=None, kc_priv=None)

    await _wipe(fid)
    await _restore(reg, manifest, blobs)
    restored = await _key_row(fid)
    assert restored is not None
    assert restored.kc_std == commit_standard(reg["dk_std"], fid, 1)
    assert restored.kc_priv == commit_private(reg["dk_priv"], fid, 1)


@pytest.mark.parametrize("slot", ["kc_std", "kc_priv"])
async def test_a_backup_whose_commitments_do_not_match_its_recovery_phrase_is_refused(client, slot):
    reg = await _register(client, f"kc-mismatch-{slot}@example.com")
    fid = reg["family_id"]
    manifest, blobs = await _backup(reg)
    manifest["key"][slot] = base64.b64encode(os.urandom(32)).decode()

    await _wipe(fid)
    with pytest.raises(BackupValidationError):
        await _restore(reg, manifest, blobs)
    assert await _key_row(fid) is None
    async with _appdb.SessionLocal() as session:
        assert await session.scalar(select(Family.id).where(Family.id == fid)) is None
        assert (
            await session.scalar(select(FamilyMember.id).where(FamilyMember.family_id == fid))
            is None
        )


@pytest.mark.parametrize(
    "value",
    [base64.b64encode(b"\x01" * 31).decode(), "not base64!", 7],
)
async def test_a_malformed_commitment_is_refused_by_validation(client, value):
    reg = await _register(client, f"kc-malformed-{uuid.uuid4().hex[:8]}@example.com")
    manifest, blobs = await _backup(reg)
    manifest["key"]["kc_std"] = value
    with pytest.raises(BackupValidationError):
        admit(manifest, member_names=frozenset(blobs))
    # binascii.Error, like the runner's other base64 fields, is a ValueError too.
    with pytest.raises(ValueError):
        child_check(manifest)


async def test_an_unknown_key_field_is_still_refused(client):
    reg = await _register(client, "kc-unknown@example.com")
    manifest, blobs = await _backup(reg)
    manifest["key"]["kc_other"] = None
    with pytest.raises(BackupValidationError):
        admit(manifest, member_names=frozenset(blobs))
    with pytest.raises(BackupValidationError):
        child_check(manifest)
