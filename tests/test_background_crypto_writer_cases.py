"""Real background encryption adapters must return readable literal cells."""

import pytest

from tests.crypto_write_cases import WriteCase, assert_cells_current, seed_crypto_family

pytestmark = pytest.mark.security_foundation


@pytest.mark.parametrize(
    "name",
    [
        "background-inbound-store",
        "background-inbound-summary",
        "background-explanation-request",
        "background-explanation-result",
        "background-explanation-import",
        "background-explanation-questions",
    ],
)
async def test_background_writer_adapter_round_trips(db_session, name):
    from tests.crypto_background_cases import background_write_cases

    case = next(case for case in background_write_cases(WriteCase) if case.name == name)
    seed = await seed_crypto_family(db_session)
    if case.prepare is not None:
        await case.prepare(db_session, seed)
    await db_session.commit()
    cells = await case.run(db_session, seed)
    await db_session.commit()
    assert cells
    await assert_cells_current(db_session, seed.family_id, cells)
