"""Exercise each declared writer against real services; SQLite is no lock proof."""

import inspect
import sys
from dataclasses import replace

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

from app.models import Base
from app.security.principal import Principal
from tests.connector_policy_support import configured_connectors  # noqa: F401
from tests.crypto_write_cases import (
    WRITE_CASES,
    WRITE_COMMIT_OUTCOME,
    assert_cells_current,
    seed_crypto_family,
    writer_ordering_observer,
)
from tests.key_change_helpers import change_family_keys

pytestmark = [pytest.mark.security_foundation, pytest.mark.usefixtures("host_restore_runner")]


@pytest.mark.parametrize("name", ["rollup-backfill", "rollup-backfill-transactional"])
async def test_backfill_adapter_returns_no_cells_when_family_is_busy(db_session, monkeypatch, name):
    from app.services import measurement

    case = next(case for case in WRITE_CASES if case.name == name)
    seed = await seed_crypto_family(db_session)
    await case.prepare(db_session, seed)
    await db_session.commit()
    controls = list(seed.controls)
    attempts = []

    async def busy_family(session, family_id, *, blocking):
        attempts.append((family_id, blocking))
        return False

    monkeypatch.setattr(measurement, "acquire_family_crypto_lock", busy_family)
    assert await case.run(db_session, seed) == []
    assert attempts == [(seed.family_id, False)]
    await assert_cells_current(db_session, seed.family_id, controls)


async def test_inbound_store_adapter_uses_receiver_preflush_lock(db_session, monkeypatch):
    from app.services.inbound_mail import receive
    from tests.crypto_background_cases import prepare_mail_address, write_inbound_store

    seed = await seed_crypto_family(db_session)
    await prepare_mail_address(db_session, seed)
    await db_session.commit()
    real_lock = receive.acquire_family_crypto_lock
    acquisitions = []

    async def observe_lock(session, family_id, **kwargs):
        assert sys._getframe(1).f_code is inspect.unwrap(receive.receive_message).__code__
        acquisitions.append(family_id)
        return await real_lock(session, family_id, **kwargs)

    monkeypatch.setattr(receive, "acquire_family_crypto_lock", observe_lock)
    with writer_ordering_observer(db_session, seed):
        cells = await write_inbound_store(db_session, seed)
    assert acquisitions == [seed.family_id]
    assert cells
    await assert_cells_current(db_session, seed.family_id, cells)


@pytest.mark.parametrize("case", WRITE_CASES, ids=lambda case: case.name)
async def test_declared_writer_returns_current_key_readable_cells(db_session, case):
    seed = await seed_crypto_family(db_session)
    if case.prepare is not None:
        await case.prepare(db_session, seed)
    await db_session.commit()
    with writer_ordering_observer(db_session, seed):
        cells = await case.run(db_session, seed)
    assert cells
    await db_session.commit()
    await assert_cells_current(db_session, seed.family_id, cells)


@pytest.mark.parametrize(
    "case", [case for case in WRITE_CASES if case.owns_commit], ids=lambda case: case.name
)
async def test_owned_commit_failure_rolls_back_actual_target_dml(db_session, case):
    seed = await seed_crypto_family(db_session)
    await case.prepare(db_session, seed)
    await db_session.commit()
    token = WRITE_COMMIT_OUTCOME.set("rollback")
    try:
        with writer_ordering_observer(db_session, seed):
            assert await case.run(db_session, seed) == []
    finally:
        WRITE_COMMIT_OUTCOME.reset(token)
    await assert_cells_current(db_session, seed.family_id, seed.controls)


@pytest.mark.parametrize(
    "case", [case for case in WRITE_CASES if case.prepare is not None], ids=lambda case: case.name
)
async def test_cached_targets_are_refreshed_after_rotation(db_session, case):
    seed = await seed_crypto_family(db_session)
    await case.prepare(db_session, seed)
    await db_session.commit()
    cached = []
    for mapper in Base.registry.mappers:
        model = mapper.class_
        if hasattr(model, "family_id") and model.__name__ != "AuditLog":
            cached.extend(
                await db_session.scalars(
                    select(model).where(model.family_id == seed.family_id).options(undefer("*"))
                )
            )
    assert cached  # Keep strong references across the rotation; the ORM map is weak.
    await db_session.commit()
    async with AsyncSession(db_session.bind, expire_on_commit=False) as rotation:
        phrase = await change_family_keys(
            rotation, seed.family_id, Principal.worker("crypto-write-test")
        )
        await rotation.commit()
    seed = replace(seed, phrase=phrase)
    with writer_ordering_observer(db_session, seed):
        cells = await case.run(db_session, seed)
    await db_session.commit()
    expected = {}
    for cell in seed.controls:
        exists = (
            await db_session.scalar(select(cell.model.id).where(cell.model.id == cell.row_id))
            is not None
        )
        if not exists:
            assert cell.model.__name__ in case.replaced_models
            continue
        expected[(cell.model, cell.row_id, cell.column)] = cell
    for cell in cells:
        expected[(cell.model, cell.row_id, cell.column)] = cell
    await assert_cells_current(db_session, seed.family_id, list(expected.values()))
