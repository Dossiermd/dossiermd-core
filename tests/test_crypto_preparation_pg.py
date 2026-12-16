"""Real PG availability and revision observations through the named preparation interface."""

import pytest

from tests.connector_policy_support import configured_connectors  # noqa: F401
from tests.crypto_preparation import (
    PREPARATION_VARIANTS,
    PreparationHarness,
    run_parked_preparation,
)

pytestmark = [
    pytest.mark.pg,
    pytest.mark.pg_race,
    pytest.mark.usefixtures("configured_parser_client"),
]


@pytest.mark.parametrize("kind,change", PREPARATION_VARIANTS)
async def test_named_preparation_phases_release_locks_and_fence_results(
    pg_race, monkeypatch, kind, change
):
    result = await run_parked_preparation(PreparationHarness(pg_race, monkeypatch, change), kind)
    assert result.lock_available_during_prepare
    assert result.target_row_available_during_prepare
    assert result.fresh_key_used
    assert not result.old_grant_overwritten
    assert not result.stale_result_applied
    assert result.partial_rows == 0
