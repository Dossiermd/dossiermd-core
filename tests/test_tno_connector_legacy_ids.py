"""A reading stored under the older derivation carries a value-derived id.

``_pre_fix_row_ids`` lets a keyed pull recognise such a reading after the person moved it to
another time. The moved-readings legacy test now plants identity-derived ids, so this plants a
row under the pre-fix derivation itself (both the bound tag and the older unbound one), moves
it, and checks that a keyed pull neither re-inserts it as a duplicate nor deletes it.
"""

from __future__ import annotations

import datetime

import pytest

import app.db as _appdb
from app.models.integration import Integration
from app.models.measurement import MetricType, ObservationSource
from app.security.grant_context import with_vault_bundle
from app.security.principal import Principal
from app.services.connector_ingest import (
    _ledger_key,
    _ledger_row_id,
    _ledger_sample_key,
    _pre_fix_row_ids,
    ensure_pull_source,
)
from app.services.measurement import MeasurementDraft, MeasurementValue, create_measurements_bulk
from tests.test_tno_blind_ingest_and_backup import _bundle
from tests.test_tno_keyed_pull_ledger import T1, T2, _hr, _oura, _pull, _rows

T5 = datetime.datetime(2026, 5, 1, 12, 0, tzinfo=datetime.UTC)

pytestmark = pytest.mark.asyncio


async def _plant_moved_pre_fix_reading(reg, integ_id, *, legacy: bool):
    """Store 62 bpm under the id a pre-fix keyed pull gave the T1 sample, at the time the
    person moved it to. Returns that id."""
    fid = reg["family_id"]
    async with _appdb.SessionLocal() as session:
        integ = await session.get(Integration, integ_id)
        assert integ is not None
        key = await _ledger_key(session, integ, Principal.worker("oauth-sync"))
        source = await ensure_pull_source(
            session, family_id=fid, member_id=integ.member_id, provider="oura"
        )
        sample_key = _ledger_sample_key(key, source.id, _hr(62.0, T1))
        bound, unbound = _pre_fix_row_ids(key, sample_key, _hr(62.0, T1))
        row_id = unbound if legacy else bound
        # Not the identity-derived id this wave writes: the old formula really is exercised.
        assert row_id != _ledger_row_id(key, sample_key)
        with with_vault_bundle(_bundle(reg)):
            await create_measurements_bulk(
                session,
                family_id=fid,
                drafts=[
                    MeasurementDraft(
                        member_id=integ.member_id,
                        metric_type=MetricType.heart_rate,
                        unit="bpm",
                        measured_at=T5,
                        reading=MeasurementValue(62.0, None, None),
                        source=ObservationSource.device,
                        source_id=source.id,
                        source_app="Oura",
                        row_id=row_id,
                    )
                ],
                write_mode="ingest",
                principal=Principal.worker("oauth-sync"),
            )
            await session.commit()
    return row_id


@pytest.mark.parametrize("legacy", [False, True])
async def test_a_keyed_pull_recognises_a_moved_pre_fix_reading(client, monkeypatch, legacy):
    reg, integ_id = await _oura(client, monkeypatch, f"oura-prefix-{legacy}@example.com")
    fid = reg["family_id"]
    planted = await _plant_moved_pre_fix_reading(reg, integ_id, legacy=legacy)

    # The provider still reports the sample at T1 with the value it had.
    pulled = await _pull(integ_id, [_hr(62.0, T1), _hr(70.0, T2)], _bundle(reg))
    assert (pulled.created, pulled.updated, pulled.unchanged, pulled.refused) == (1, 0, 1, 0)
    rows = await _rows(fid)
    assert sorted(m.measured_at.replace(tzinfo=datetime.UTC) for m in rows) == [T2, T5]
    assert planted in {m.id for m in rows}  # the person's move is kept, not deleted

    # Pulled again: still no duplicate of the moved reading.
    again = await _pull(integ_id, [_hr(62.0, T1), _hr(70.0, T2)], _bundle(reg))
    assert again.created == 0
    assert len(await _rows(fid)) == 2


async def test_a_different_value_at_the_old_time_is_not_taken_for_the_moved_reading(
    client, monkeypatch
):
    reg, integ_id = await _oura(client, monkeypatch, "oura-prefix-other@example.com")
    fid = reg["family_id"]
    planted = await _plant_moved_pre_fix_reading(reg, integ_id, legacy=False)

    # A value-derived id only matches the value it was derived from: 63 at T1 is new.
    pulled = await _pull(integ_id, [_hr(63.0, T1)], _bundle(reg))
    assert (pulled.created, pulled.refused) == (1, 0)
    rows = await _rows(fid)
    assert sorted(m.measured_at.replace(tzinfo=datetime.UTC) for m in rows) == [T1, T5]
    assert planted in {m.id for m in rows}
