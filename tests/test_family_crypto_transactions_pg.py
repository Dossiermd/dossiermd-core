"""Witness actual advisory-lock edges; SQLite never proves serialization."""

import pytest

from tests.connector_policy_support import configured_connectors  # noqa: F401
from tests.crypto_write_cases import WRITE_CASES, run_write_rotation_race
from tests.test_family_crypto_transactions import assert_rotation_reopen_survives_commit

pytestmark = [pytest.mark.pg, pytest.mark.pg_race, pytest.mark.usefixtures("host_restore_runner")]


@pytest.mark.parametrize("for_write", [False, True])
async def test_rotation_reopen_before_commit_preserves_new_key_pg(pg_race, for_write):
    async with pg_race.observer() as session:
        await assert_rotation_reopen_survives_commit(session, for_write=for_write)


def _assert_observed_race(result, case, first):
    assert len({result.writer_pid, result.rotation_pid, result.observer_pid}) == 3
    # Compaction deliberately skips a busy family; its failed real try-lock is
    # observed by the shared runner instead of inventing a blocking edge.
    assert result.blocking_edge_seen is not (case.nonblocking and first == "rotation")
    assert result.readable
    assert result.retired_lease_rejected


@pytest.mark.parametrize("case", WRITE_CASES, ids=lambda case: case.name)
@pytest.mark.parametrize("first", ["writer", "rotation"])
@pytest.mark.parametrize("outcome", ["commit", "rollback"])
async def test_every_writer_serializes_with_rotation(pg_race, case, first, outcome):
    result = await run_write_rotation_race(
        pg_race, case, first=first, outcome=outcome, cleanup_seed=True
    )
    _assert_observed_race(result, case, first)


@pytest.mark.parametrize("case", WRITE_CASES, ids=lambda case: case.name)
@pytest.mark.parametrize("first", ["writer", "rotation"])
@pytest.mark.parametrize("outcome", ["commit", "rollback"])
async def test_every_writer_serializes_with_master_rewrap(pg_race, case, first, outcome):
    result = await run_write_rotation_race(
        pg_race, case, first=first, outcome=outcome, operation="rewrap", cleanup_seed=True
    )
    _assert_observed_race(result, case, first)
