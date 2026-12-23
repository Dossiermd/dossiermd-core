"""A running day's step total is not final, and a pull without keys never replaces a reading.

Stored while the day ran, the morning's partial total stayed for good, and as the day's cloud
figure it also displaced the phone's fuller one.
"""

from __future__ import annotations

import datetime

import pytest

from app.models.measurement import MetricType
from app.services import connector_ingest
from app.services.health_import import ImportedSample, day_stamp
from tests.test_tno_blind_ingest_and_backup import _bundle
from tests.test_tno_keyed_pull_ledger import _hr, _oura, _pull, _rows

DAY = datetime.date(2026, 5, 1)
AT = day_stamp(DAY)


def _at(monkeypatch, iso: str) -> None:
    monkeypatch.setattr(
        connector_ingest, "_now", lambda: datetime.datetime.fromisoformat(iso + "+00:00")
    )


def _total(value: float, metric: MetricType = MetricType.steps, unit: str = "steps"):
    return ImportedSample(metric, value, None, unit, AT, None, None)


async def _shown(reg, metric: str) -> list[float]:
    import app.db as _appdb
    from app.security.boundary import open_family_cipher
    from app.security.grant_context import with_vault_bundle
    from app.security.principal import Principal
    from app.services.measurement import decrypt_measurement

    rows = [m for m in await _rows(reg["family_id"]) if m.metric_type == metric]
    async with _appdb.SessionLocal() as session:
        with with_vault_bundle(_bundle(reg)):
            async with open_family_cipher(
                session, rows[0].family_id, Principal.worker("test"), reason="test"
            ) as cipher:
                return [decrypt_measurement(cipher, m).value for m in rows]


@pytest.mark.parametrize("first_has_keys", [False, True])
async def test_the_full_total_is_stored_without_keys(client, monkeypatch, first_has_keys):
    reg, integ_id = await _oura(
        client, monkeypatch, f"running-{first_has_keys}@example.com".lower()
    )

    _at(monkeypatch, "2026-05-01T12:30:00")
    await _pull(integ_id, [_total(900)], _bundle(reg) if first_has_keys else None)
    _at(monkeypatch, "2026-05-02T16:30:00")
    await _pull(integ_id, [_total(9000)])
    assert await _shown(reg, "steps") == [9000]


async def test_only_totals_wait_for_the_day_to_end(client, monkeypatch):
    reg, integ_id = await _oura(client, monkeypatch, "running-others@example.com")
    calories = _total(1200, MetricType.calories_burned, "kcal")
    resting = _total(52, MetricType.resting_heart_rate, "bpm")

    _at(monkeypatch, "2026-05-02T15:59:59")
    counts = await _pull(integ_id, [_total(9000), calories, resting, _hr(61, AT)])
    assert (counts.created, counts.skipped) == (2, 2)
    _at(monkeypatch, "2026-05-02T16:00:00")
    counts = await _pull(integ_id, [_total(9000), calories, resting, _hr(61, AT)])
    assert (counts.created, counts.unchanged, counts.skipped) == (2, 2, 0)
