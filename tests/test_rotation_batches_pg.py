"""A DEK rotation reads each table through one cursor while it updates the same rows.

Only PostgreSQL has that cursor (and asyncpg's own 50-row fetch), so these rotate more rows
than one fetch on the real database: every row is re-encrypted once, and a failure part way
through leaves every row readable under the old key.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.models.family_key import FamilyKey
from app.models.import_run import ImportRun
from app.models.record import MedicalRecord, RecordType
from app.security import rotation
from app.security.boundary import open_family_cipher
from tests.crypto_write_cases import DAY, PRINCIPAL, seed_crypto_family
from tests.key_change_helpers import change_family_keys

pytestmark = [pytest.mark.pg, pytest.mark.pg_race]

ROWS = 130


async def _seed(session):
    seed = await seed_crypto_family(session)
    async with open_family_cipher(session, seed.family_id, PRINCIPAL, reason="fixture") as cipher:
        for n in range(ROWS):
            row = MedicalRecord(
                id=uuid.uuid4(),
                family_id=seed.family_id,
                member_id=seed.member_id,
                record_type=RecordType.note,
                occurred_on=DAY,
            )
            row.title_ciphertext = cipher.encrypt(
                f"note {n}".encode(), context=row.aad_context("title_ciphertext")
            )
            session.add(row)
        # A model whose large columns are read one row at a time.
        run = ImportRun(
            id=uuid.uuid4(),
            family_id=seed.family_id,
            member_id=seed.member_id,
            format="csv",
            filename="synthetic.csv",
            expires_at=datetime.now(UTC) + timedelta(days=1),
        )
        run.staged_ciphertext = cipher.encrypt(
            b"staged", context=run.aad_context("staged_ciphertext")
        )
        session.add(run)
    await session.commit()
    return seed.family_id


async def _read_all(pg_race, family_id) -> tuple[set[bytes], bytes, int]:
    async with pg_race.observer() as session:
        version = await session.scalar(
            select(FamilyKey.key_version).where(FamilyKey.family_id == family_id)
        )
        async with open_family_cipher(session, family_id, PRINCIPAL, reason="read") as cipher:
            titles = {
                cipher.decrypt(row.title_ciphertext, context=row.aad_context("title_ciphertext"))
                for row in await session.scalars(
                    select(MedicalRecord).where(MedicalRecord.family_id == family_id)
                )
            }
            run_id, staged = (
                await session.execute(
                    select(ImportRun.id, ImportRun.staged_ciphertext).where(
                        ImportRun.family_id == family_id
                    )
                )
            ).one()
            staged = cipher.decrypt(
                staged, context=ImportRun(id=run_id).aad_context("staged_ciphertext")
            )
        return titles, staged, version


EXPECTED = {f"note {n}".encode() for n in range(ROWS)}


async def test_more_rows_than_one_fetch_are_each_reencrypted_once(pg_race, monkeypatch):
    monkeypatch.setattr(rotation, "_REENCRYPT_BATCH", 60)
    async with pg_race.observer() as session:
        family_id = await _seed(session)
    reasons: list[str] = []
    audit = rotation.record_audit

    async def seen(session, **entry):
        reasons.append(entry["reason"])
        await audit(session, **entry)

    monkeypatch.setattr(rotation, "record_audit", seen)
    async with pg_race.observer() as session:
        await change_family_keys(session, family_id, PRINCIPAL)
        await session.commit()
    assert reasons[-1].startswith(f"tno family keys rotated: {ROWS + 1} fields re-encrypted")
    assert await _read_all(pg_race, family_id) == (EXPECTED, b"staged", 2)


async def test_a_failure_between_batches_leaves_every_row_under_the_old_key(pg_race, monkeypatch):
    monkeypatch.setattr(rotation, "_REENCRYPT_BATCH", 60)
    async with pg_race.observer() as session:
        family_id = await _seed(session)

    calls = 0
    real = rotation.field_aad

    def fail_in_the_second_fetch(prefix, row_id, column):
        nonlocal calls
        calls += prefix == "record" and column == "title_ciphertext"
        if calls == 100:
            raise RuntimeError("synthetic stop")
        return real(prefix, row_id, column)

    async with pg_race.observer() as session:
        monkeypatch.setattr(rotation, "field_aad", fail_in_the_second_fetch)
        with pytest.raises(RuntimeError, match="synthetic stop"):
            await change_family_keys(session, family_id, PRINCIPAL)
        monkeypatch.setattr(rotation, "field_aad", real)
        # The connection is usable at once: the half-read cursor holds nothing back.
        await session.rollback()
        assert await session.scalar(select(func.count()).select_from(MedicalRecord)) >= ROWS
    assert calls == 100
    assert await _read_all(pg_race, family_id) == (EXPECTED, b"staged", 1)

    async with pg_race.observer() as session:  # and the same command simply runs again
        await change_family_keys(session, family_id, PRINCIPAL)
        await session.commit()
    assert await _read_all(pg_race, family_id) == (EXPECTED, b"staged", 2)
