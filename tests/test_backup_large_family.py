"""A backup has no size at which it starts to fail because rows or photos share one document."""

import datetime
import io
import os
import tracemalloc
import uuid
import zipfile
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import undefer

from app import db
from app.backup.archive import restore_backup_archive
from app.models.nutrition import MealPhoto
from app.models.record import MedicalRecord, RecordType
from app.security.principal import Principal
from tests.restore_helpers import backup_bytes, restore_in_scope, unpack_backup
from tests.test_scaling_backup import _ctx

pytestmark = pytest.mark.usefixtures("host_restore_runner")

MIB = 1 << 20


async def _round_trip(email, client, destination, rows):
    """Back up a family with ``rows(family, member)`` added, and restore it elsewhere. Returns
    the backup and the most memory that reading it for the restore took."""
    _, family, member, phrase = await _ctx(client, email)
    async with db.SessionLocal() as session:
        for row in rows(uuid.UUID(family), uuid.UUID(member)):
            session.add(row)
            await session.flush()
            session.expunge(row)
        await session.commit()
        raw = await backup_bytes(session, uuid.UUID(family), Principal.worker("backup"))
    tracemalloc.start()
    try:
        await restore_in_scope(
            restore_backup_archive, destination, raw, phrase, Principal.worker("restore")
        )
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    await destination.commit()
    return raw, peak


async def test_more_rows_than_64_mib_survive_a_backup(client, db_session):
    body = os.urandom(300_000)

    def rows(family, member):
        for number in range(200):
            yield MedicalRecord(
                id=uuid.UUID(int=number + 1),
                family_id=family,
                member_id=member,
                record_type=RecordType.note,
                title_ciphertext=b"title",
                body_ciphertext=number.to_bytes(2) + body,
            )

    raw, peak = await _round_trip("many-rows@example.com", client, db_session, rows)
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        assert archive.getinfo("tables/medical_records.jsonl").file_size > 64 * MIB
    assert peak < 45 * MIB  # The restore writes 16 MiB of rows at a time.
    assert (
        await db_session.execute(
            select(func.count(), func.sum(func.length(MedicalRecord.body_ciphertext)))
        )
    ).one() == (200, 200 * (len(body) + 2))
    last = await db_session.scalar(
        select(MedicalRecord.body_ciphertext).where(MedicalRecord.id == uuid.UUID(int=200))
    )
    assert last == (199).to_bytes(2) + body


async def test_300_meal_photos_survive_a_backup(client, db_session):
    image = os.urandom(200_000)

    def rows(family, member):
        for number in range(300):
            yield MealPhoto(
                id=uuid.UUID(int=number + 1),
                family_id=family,
                member_id=member,
                logged_on=datetime.date(2026, 1, 15),
                image_size_bytes=len(image),
                image_ciphertext=number.to_bytes(2) + image,
            )

    raw, peak = await _round_trip("many-photos@example.com", client, db_session, rows)
    assert peak < 45 * MIB
    manifest, files = unpack_backup(raw)
    assert manifest["counts"]["meal_photos"] == len(files) == 300
    assert all("image_ciphertext" not in row for row in manifest["tables"]["meal_photos"])
    for number in (0, 299):
        photo = await db_session.get(
            MealPhoto, uuid.UUID(int=number + 1), options=[undefer(MealPhoto.image_ciphertext)]
        )
        assert photo.image_ciphertext == number.to_bytes(2) + image


async def test_a_family_too_large_for_a_backup_is_told_so(client, monkeypatch, capsys):
    from app import cli
    from app.backup.limits import BackupLimits, BackupValidationError
    from app.models.export_job import ExportJob
    from tests.recent_auth_cases import proof_headers

    token, family, _, _ = await _ctx(client, "too-large@example.com")
    monkeypatch.setattr(
        "app.backup.archive.BackupLimits", lambda: BackupLimits(max_decoded_bytes=100)
    )
    headers = {"Authorization": f"Bearer {token}"}
    refused = await client.get(
        f"/families/{family}/backup", headers=await proof_headers(client, headers, family)
    )
    assert refused.status_code == 413
    assert refused.json()["detail"]["code"] == "backup_too_large"
    queued = await client.post(
        f"/families/{family}/exports",
        json={"kind": "backup"},
        headers=await proof_headers(client, headers, family),
    )
    assert queued.status_code == 202, queued.text
    async with db.SessionLocal() as session:
        assert await session.scalar(select(ExportJob.error)) == "backup_too_large"
    refusal = BackupValidationError("input_limit_exceeded")
    monkeypatch.setattr(cli, "create_backup_archive", AsyncMock(side_effect=refusal))
    with pytest.raises(SystemExit) as stopped:
        await cli._backup(cli.build_parser().parse_args(["backup", "--family", family]))
    assert stopped.value.code == 1
    assert capsys.readouterr().err == (
        "error: no backup was written; the family has more data than one backup can hold\n"
    )
