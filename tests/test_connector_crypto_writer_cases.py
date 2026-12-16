"""Execute every connector writer adapter before including it in PG races."""

import pytest

from tests.connector_policy_support import configured_connectors  # noqa: F401
from tests.crypto_write_cases import WriteCase, assert_cells_current, seed_crypto_family

pytestmark = pytest.mark.security_foundation


@pytest.mark.parametrize(
    "name",
    [
        "connector-oauth-store",
        "connector-oauth-seal",
        "connector-libreview-credentials",
        "connector-samples",
        "connector-samples-correction",
        "connector-night",
        "connector-night-correction",
        "connector-workout",
        "connector-workout-correction",
        "connector-retirement",
    ],
)
async def test_connector_writer_adapter_round_trips(db_session, name):
    from tests.crypto_connector_cases import connector_write_cases

    case = next(case for case in connector_write_cases(WriteCase) if case.name == name)
    seed = await seed_crypto_family(db_session)
    if case.prepare is not None:
        await case.prepare(db_session, seed)
    await db_session.commit()
    cells = await case.run(db_session, seed)
    await db_session.commit()
    assert cells
    await assert_cells_current(db_session, seed.family_id, cells)
