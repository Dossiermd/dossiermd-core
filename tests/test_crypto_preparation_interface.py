"""Execute the named preparation interface using actual services and SQLite data."""

import pytest

from tests.connector_policy_support import configured_connectors  # noqa: F401
from tests.crypto_preparation import (
    PREPARATION_VARIANTS,
    PreparationHarness,
    run_parked_preparation,
)
from tests.test_file_crypto_phase_fixtures import LocalPreparationHarness

pytestmark = [
    pytest.mark.security_foundation,
    pytest.mark.usefixtures("configured_parser_client"),
]


@pytest.mark.parametrize("kind,change", PREPARATION_VARIANTS)
async def test_named_preparation_interface_observes_actual_phases(
    db_session, monkeypatch, kind, change
):
    result = await run_parked_preparation(
        PreparationHarness(LocalPreparationHarness(db_session.bind), monkeypatch, change), kind
    )
    assert result.lock_available_during_prepare
    assert result.target_row_available_during_prepare
    assert result.fresh_key_used
    assert not result.old_grant_overwritten
    assert not result.stale_result_applied
    assert result.partial_rows == 0
