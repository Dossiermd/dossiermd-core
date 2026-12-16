"""The connector dedup ledger.

A keyed pull derives a reading's id from its ledger entry. After the person moved that
reading to another time, a later keyed pull of the same provider sample re-inserted it under
the same id and the whole pull failed on the primary key.

The ledger's value tag was unbound — one value stored for two samples of one integration
gave the same Tier-0 tag (an equality oracle over the ledger). It is now bound to the sample's
identity; a legacy unbound tag still reads as "unchanged".

A later change went further: the ledger records no value at all and a reading's id is derived
from its sample identity only (``tests/test_tno_connector_ledger_values.py``). The assertions
below that pinned value tags and keyless corrections now pin that rule.
"""

from __future__ import annotations

import datetime
import uuid

from sqlalchemy import select, update

import app.db as _appdb
from app.models.integration import Integration, IntegrationDedupLedger
from app.models.measurement import Measurement
from app.security.principal import Principal
from app.services.connector_ingest import (
    LEDGER_NO_VALUE,
    _ledger_key,
    _ledger_sample_key,
    ensure_pull_source,
)
from tests.test_tno_blind_ingest_and_backup import _bundle
from tests.test_tno_keyed_pull_ledger import T1, T2, T3, _hr, _ledger, _oura, _pull, _rows

T5 = datetime.datetime(2026, 5, 1, 12, 0, tzinfo=datetime.UTC)


async def _move_all(fid: uuid.UUID, at: datetime.datetime, to: datetime.datetime) -> None:
    async with _appdb.SessionLocal() as session:
        await session.execute(
            update(Measurement)
            .where(Measurement.family_id == fid, Measurement.measured_at == at)
            .values(measured_at=to)
        )
        await session.commit()


async def test_keyed_pull_after_the_reading_was_moved_does_not_collide(client, monkeypatch):
    reg, integ_id = await _oura(client, monkeypatch, "oura-moved@example.com")
    fid = reg["family_id"]

    c1 = await _pull(integ_id, [_hr(62.0, T1)], _bundle(reg))
    assert c1.created == 1
    # The person moves the reading to another time (PATCH keeps the row's id).
    await _move_all(fid, T1, T5)

    # The provider still reports the sample at its original time. Before the fix this raised
    # an IntegrityError on the derived primary key and failed the whole pull.
    c2 = await _pull(integ_id, [_hr(62.0, T1), _hr(70.0, T2)], _bundle(reg))
    assert (c2.created, c2.updated, c2.unchanged, c2.refused) == (1, 0, 1, 0)
    rows = await _rows(fid)
    assert sorted(m.measured_at.replace(tzinfo=datetime.UTC) for m in rows) == [T2, T5]


async def test_keyed_correction_onto_a_moved_value_gets_a_fresh_id(client, monkeypatch):
    from app.models.measurement import MetricType, ObservationSource
    from app.security.grant_context import with_vault_bundle
    from app.services.measurement import (
        MeasurementDraft,
        MeasurementValue,
        create_measurements_bulk,
    )

    reg, integ_id = await _oura(client, monkeypatch, "oura-moved-2@example.com")
    fid = reg["family_id"]

    await _pull(integ_id, [_hr(62.0, T1)], _bundle(reg))
    await _move_all(fid, T1, T5)
    # A reading of the same source at T1 with an id of its own (as one stored before the
    # identity-derived ids). A correction there replaces it, but the derived id of T1 is the
    # moved row's, so the corrected row gets a fresh one.
    async with _appdb.SessionLocal() as session:
        integ = await session.get(Integration, integ_id)
        assert integ is not None
        source = await ensure_pull_source(
            session, family_id=fid, member_id=integ.member_id, provider="oura"
        )
        with with_vault_bundle(_bundle(reg)):
            await create_measurements_bulk(
                session,
                family_id=fid,
                drafts=[
                    MeasurementDraft(
                        member_id=integ.member_id,
                        metric_type=MetricType.heart_rate,
                        unit="bpm",
                        measured_at=T1,
                        reading=MeasurementValue(62.0, None, None),
                        source=ObservationSource.device,
                        source_id=source.id,
                        source_app="Oura",
                    )
                ],
                write_mode="ingest",
                principal=Principal.worker("oauth-sync"),
            )
            await session.commit()
    c3 = await _pull(integ_id, [_hr(65.0, T1)], _bundle(reg))
    assert (c3.updated, c3.refused) == (1, 0)
    rows = await _rows(fid)
    assert sorted(m.measured_at.replace(tzinfo=datetime.UTC) for m in rows) == [T1, T5]


async def _ledger_tags(integ_id: uuid.UUID) -> dict[str, str]:
    async with _appdb.SessionLocal() as session:
        rows = (
            await session.execute(
                select(IntegrationDedupLedger).where(
                    IntegrationDedupLedger.integration_id == integ_id
                )
            )
        ).scalars()
        return {r.sample_key_hmac: r.value_hmac for r in rows}


async def test_ledger_value_tag_is_bound_to_the_sample(client, monkeypatch):
    reg, integ_id = await _oura(client, monkeypatch, "oura-bound@example.com")
    # No value tag is recorded at all, bound or not.
    await _pull(integ_id, [_hr(62.0, T1), _hr(62.0, T2), _hr(62.0, T3)])
    tags = await _ledger_tags(integ_id)
    assert len(tags) == 3
    assert set(tags.values()) == {LEDGER_NO_VALUE}


async def test_legacy_unbound_ledger_tags_still_read_as_unchanged(client, monkeypatch):
    reg, integ_id = await _oura(client, monkeypatch, "oura-legacy@example.com")
    fid = reg["family_id"]
    await _pull(integ_id, [_hr(62.0, T1), _hr(65.0, T2)])

    # Rewrite the ledger as a pre-fix server wrote it (a value tag on every row).
    async with _appdb.SessionLocal() as session:
        integ = await session.get(Integration, integ_id)
        assert integ is not None
        key = await _ledger_key(session, integ, Principal.worker("oauth-sync"))
        source = await ensure_pull_source(
            session, family_id=fid, member_id=integ.member_id, provider="oura"
        )
        for sample in (_hr(62.0, T1), _hr(65.0, T2)):
            sk = _ledger_sample_key(key, source.id, sample)
            await session.execute(
                update(IntegrationDedupLedger)
                .where(IntegrationDedupLedger.sample_key_hmac == sk)
                .values(value_hmac="ab" * 32)
            )
        await session.commit()

    keyless = await _pull(integ_id, [_hr(62.0, T1), _hr(65.0, T2)])
    assert (keyless.created, keyless.updated, keyless.unchanged) == (0, 0, 2)
    keyed = await _pull(integ_id, [_hr(62.0, T1), _hr(65.0, T2)], _bundle(reg))
    assert (keyed.created, keyed.updated, keyed.unchanged) == (0, 0, 2)
    # The keyed pull scrubs any value tag it meets.
    assert set((await _ledger_tags(integ_id)).values()) == {LEDGER_NO_VALUE}
    assert len(await _rows(fid)) == 2
    assert await _ledger(integ_id) == 2

    # A real correction is applied by a keyed pull only.
    assert (await _pull(integ_id, [_hr(63.0, T1)])).updated == 0
    corrected = await _pull(integ_id, [_hr(63.0, T1)], _bundle(reg))
    assert corrected.updated == 1
    assert len(await _rows(fid)) == 2


async def test_keyless_correction_keeps_an_annotated_reading(client, monkeypatch):
    reg, integ_id = await _oura(client, monkeypatch, "oura-note@example.com")
    fid = reg["family_id"]
    await _pull(integ_id, [_hr(62.0, T1)])
    (row,) = await _rows(fid)
    # The person annotated the reading (any stored note; its bytes are not read here).
    async with _appdb.SessionLocal() as session:
        await session.execute(
            update(Measurement).where(Measurement.id == row.id).values(notes_ciphertext=b"note")
        )
        await session.commit()
    tags = await _ledger_tags(integ_id)

    # The row was once deleted and rewritten without its note. Now a
    # keyless pull never replaces a stored reading at all.
    c = await _pull(integ_id, [_hr(63.0, T1)])
    assert (c.updated, c.unchanged) == (0, 1)
    (after,) = await _rows(fid)
    assert after.id == row.id and after.notes_ciphertext == b"note"
    assert await _ledger_tags(integ_id) == tags
