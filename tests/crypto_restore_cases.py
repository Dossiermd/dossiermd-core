"""Real restore adapters for writer races; existing-family refusal preserves all data."""

import zipfile

import pytest

from app.backup.archive import (
    create_backup,
    create_backup_archive,
    restore_backup,
    restore_backup_zip,
)
from app.backup.validation import BackupValidationError
from tests.crypto_write_cases import PRINCIPAL, write_record
from tests.restore_helpers import restore_in_scope


async def restore_existing_v1(session, seed):
    manifest = await create_backup(session, seed.family_id, PRINCIPAL)
    # The ciphertext-only read adds an audit row. Complete that discovery phase
    # before the wrapper prepares recovery material and starts its locked apply.
    await session.commit()
    with pytest.raises(BackupValidationError, match="^restore_unavailable$"):
        await restore_in_scope(restore_backup, session, manifest, seed.phrase, PRINCIPAL)
    return list(seed.controls)


async def restore_existing_v2(session, seed):
    spool, _ = await create_backup_archive(session, seed.family_id, PRINCIPAL)
    await session.commit()
    try:
        with zipfile.ZipFile(spool) as archive:
            with pytest.raises(BackupValidationError, match="^restore_unavailable$"):
                await restore_in_scope(restore_backup_zip, session, archive, seed.phrase, PRINCIPAL)
    finally:
        spool.close()
    return list(seed.controls)


async def prepare_restore_control(session, seed):
    seed.controls.extend(await write_record(session, seed))


def restore_write_cases(case_type):
    shared = ("app.backup.archive.apply_validated_backup", "app.backup.archive._restore_validated")
    return (
        case_type(
            "restore-v1",
            (*shared, "app.backup.archive.restore_backup"),
            restore_existing_v1,
            prepare=prepare_restore_control,
        ),
        case_type(
            "restore-v2",
            ("app.backup.archive.restore_backup_zip",),
            restore_existing_v2,
            prepare=prepare_restore_control,
        ),
    )
