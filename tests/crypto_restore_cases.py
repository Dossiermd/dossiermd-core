"""Real restore adapters for writer races; existing-family refusal preserves all data."""

import pytest

from app.backup.archive import restore_backup_archive
from app.backup.validation import BackupValidationError
from tests.crypto_write_cases import PRINCIPAL, write_record
from tests.restore_helpers import backup_bytes, restore_in_scope


async def restore_existing(session, seed):
    backup = await backup_bytes(session, seed.family_id, PRINCIPAL)
    # The ciphertext-only read adds an audit row. Complete that discovery phase
    # before the wrapper prepares recovery material and starts its locked apply.
    await session.commit()
    with pytest.raises(BackupValidationError, match="^restore_unavailable$"):
        await restore_in_scope(restore_backup_archive, session, backup, seed.phrase, PRINCIPAL)
    return list(seed.controls)


async def prepare_restore_control(session, seed):
    seed.controls.extend(await write_record(session, seed))


def restore_write_cases(case_type):
    return (
        case_type(
            "restore",
            (
                "app.backup.archive.apply_validated_backup",
                "app.backup.archive._restore_validated",
                "app.backup.archive.restore_backup_archive",
            ),
            restore_existing,
            prepare=prepare_restore_control,
        ),
    )
