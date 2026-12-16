"""Actual opposite-direction inputs round trip locally; PostgreSQL owns lock proof."""

import pytest

from tests.test_multifamily_crypto_order_pg import (
    apply_opposite_writer,
    assert_opposite_results,
    seed_opposite_pair,
)

pytestmark = pytest.mark.security_foundation


@pytest.mark.parametrize("operation", ["mirror", "mirror_bulk", "share"])
async def test_opposite_direction_writer_inputs_round_trip(db_session, operation):
    seeds, controls = await seed_opposite_pair(db_session)
    results = {}
    for side in ("left", "right"):
        results[side] = await apply_opposite_writer(db_session, seeds[side], operation)
        await db_session.commit()
    await assert_opposite_results(db_session, seeds, controls, results, operation)
