"""The public preparation interface runs every supported KDF pair."""

import pytest

from tests.crypto_kdf_cases import KDF_PREPARATION_CASES, run_parked_kdf

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.pg,
    pytest.mark.pg_race,
    pytest.mark.usefixtures("host_restore_runner"),
]


@pytest.mark.parametrize("operation,change", KDF_PREPARATION_CASES)
async def test_kdf_preparation_keeps_crypto_and_target_locks_available(pg_race, operation, change):
    result = await run_parked_kdf(pg_race, operation=operation, change=change)
    assert result.crypto_lock_available
    assert result.target_row_available
    if operation != "move_out":
        # A move-out first stores, and commits, what arrived sealed since the family was last open.
        assert result.writes_before_release == 0
    assert result.current_key_readable
    assert not result.stale_authority_applied
    assert result.material_closed
