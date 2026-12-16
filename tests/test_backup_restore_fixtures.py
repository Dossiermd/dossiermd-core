"""Execute PG fixture/adaptor data paths on the host; these prove no PG locking."""

from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.backup.archive import apply_validated_backup, restore_backup_archive
from app.backup.validation import BackupValidationError
from app.security import recovery
from tests.crypto_write_cases import PRINCIPAL
from tests.restore_helpers import restore_in_scope
from tests.test_backup_restore_pg import assert_recovered, prepare_case

pytestmark = [pytest.mark.security_foundation, pytest.mark.usefixtures("host_restore_runner")]


class LocalRestoreHarness:
    def __init__(self, engine):
        self.engine = engine
        self.factory = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def observer(self):
        async with self.factory() as session:
            try:
                yield session
            finally:
                await session.rollback()

    @asynccontextmanager
    async def participant(self, _name):
        async with self.observer() as session:
            yield SimpleNamespace(session=session)


@pytest.mark.parametrize("version", ["v1", "v2"])
@pytest.mark.parametrize("existing", [False, True])
async def test_pg_restore_fixture_preserves_link_and_ciphertext_controls(
    db_session, version, existing
):
    import io

    harness = LocalRestoreHarness(db_session.bind)
    seed, cells, backup, blobs, encoded = await prepare_case(
        harness, version, remove_source=not existing
    )
    async with harness.observer() as session:
        if existing:
            with pytest.raises(BackupValidationError, match="^restore_unavailable$"):
                await restore_in_scope(
                    restore_backup_archive, session, encoded, seed.phrase, PRINCIPAL
                )
        else:
            with await recovery.prepare_recovery_unwrap(
                backup.family_id, seed.phrase, backup.recovery_salt, backup.recovery_wrapped_dek
            ) as prepared:
                await restore_in_scope(
                    apply_validated_backup,
                    session,
                    backup,
                    {n: io.BytesIO(b) for n, b in blobs.items()},
                    prepared,
                    PRINCIPAL,
                )
        await session.commit()
    await assert_recovered(
        harness, seed, cells, backup, preserve_link_ids=version == "v2", restored=not existing
    )


@pytest.mark.parametrize("operation", ["restore_v1", "restore_v2"])
@pytest.mark.parametrize("change", ["unchanged", "destination_created", "erasure_accepted"])
async def test_restore_kdf_adapter_has_real_refusal_and_material_cleanup(
    db_session, operation, change
):
    from tests.crypto_kdf_cases import run_parked_kdf

    result = await run_parked_kdf(
        LocalRestoreHarness(db_session.bind), operation=operation, change=change
    )
    assert result.writes_before_release == 0
    assert result.current_key_readable
    assert not result.stale_authority_applied
    assert result.material_closed
