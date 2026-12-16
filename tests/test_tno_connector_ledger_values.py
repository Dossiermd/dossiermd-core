"""The connector dedup ledger stores nothing value-derived.

The ledger kept ``value_hmac = HMAC(dedup_key, key_hmac|value|value2|unit)`` and a reading's
id was derived from the same pair. The dedup key lives in the connector credentials, which
the server can always unwrap, and readings have tiny value ranges: whoever controls the API
recovered every stored connector value by dictionary search, with no member grant. For a
``tno_v3`` family nothing persisted may now change when only a sample's VALUE changes.
"""

from __future__ import annotations

import uuid

from sqlalchemy import delete, select

import app.db as _appdb
from app.models.integration import IntegrationDedupLedger
from app.models.measurement import Measurement
from tests.test_tno_blind_ingest_and_backup import _bundle
from tests.test_tno_keyed_pull_ledger import T1, _custom, _hr, _oura, _pull, _rows


async def _persisted(integ_id: uuid.UUID, fid: uuid.UUID) -> tuple[list, list]:
    async with _appdb.SessionLocal() as session:
        ledger = sorted(
            (r.sample_key_hmac, r.value_hmac)
            for r in (
                await session.execute(
                    select(IntegrationDedupLedger).where(
                        IntegrationDedupLedger.integration_id == integ_id
                    )
                )
            ).scalars()
        )
    return ledger, sorted(str(m.id) for m in await _rows(fid))


async def _forget(integ_id: uuid.UUID, fid: uuid.UUID) -> None:
    async with _appdb.SessionLocal() as session:
        await session.execute(
            delete(IntegrationDedupLedger).where(IntegrationDedupLedger.integration_id == integ_id)
        )
        await session.execute(delete(Measurement).where(Measurement.family_id == fid))
        await session.commit()


async def _assert_value_free(client, monkeypatch, email: str, bundle_for) -> None:
    reg, integ_id = await _oura(client, monkeypatch, email)
    fid = reg["family_id"]
    bundle = bundle_for(reg)

    first = await _pull(integ_id, [_hr(62.0, T1), _custom(80.0, T1)], bundle)
    assert first.created == 2
    before = await _persisted(integ_id, fid)
    await _forget(integ_id, fid)

    # The same samples with different values. Before the fix both the ledger's value tags and
    # the derived row ids changed with the value (and so encoded it).
    second = await _pull(integ_id, [_hr(71.0, T1), _custom(12.0, T1)], bundle_for(reg))
    assert second.created == 2
    assert await _persisted(integ_id, fid) == before
    assert {tag for _, tag in before[0]} == {""}


async def test_a_keyless_pull_persists_nothing_that_depends_on_the_value(client, monkeypatch):
    await _assert_value_free(client, monkeypatch, "tno-ledger-keyless@example.com", lambda r: None)


async def test_a_keyed_pull_persists_nothing_that_depends_on_the_value(client, monkeypatch):
    await _assert_value_free(client, monkeypatch, "tno-ledger-keyed@example.com", _bundle)


async def test_a_keyless_pull_never_guesses_a_correction(client, monkeypatch):
    reg, integ_id = await _oura(client, monkeypatch, "tno-ledger-correction@example.com")
    fid = reg["family_id"]
    await _pull(integ_id, [_hr(62.0, T1)])
    (row,) = await _rows(fid)

    keyless = await _pull(integ_id, [_hr(70.0, T1)])
    assert (keyless.created, keyless.updated, keyless.unchanged) == (0, 0, 1)
    (still,) = await _rows(fid)
    assert still.id == row.id and still.value_ciphertext == row.value_ciphertext

    keyed = await _pull(integ_id, [_hr(70.0, T1)], _bundle(reg))
    assert (keyed.created, keyed.updated, keyed.unchanged) == (0, 1, 0)
    assert len(await _rows(fid)) == 1
