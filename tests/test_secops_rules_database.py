"""Catalog evidence survives an aborted tick or a failed rule: insider.audit_tamper's reading.

The advanced tier's database rules read the same catalog deltas; their cases are private
and call the two helpers here.
"""

import itertools
from datetime import UTC, datetime, timedelta

import pytest

from app import db
from app.models.secops import SecopsAlert
from app.services.secops import alerts as secops_alerts
from app.services.secops import db_sensors, sensors
from app.services.secops.db_sensors import DbReadings
from app.services.secops.engine import run_tick
from tests.secops_helpers import alerts

AUDIT_TAMPER = "insider.audit_tamper"
NOW = datetime(2026, 11, 6, 12, 0, tzinfo=UTC)
# rule id, the readings up to and including the tick that owes its fire
ONE_SHOT_EVIDENCE = (
    # `pg_stat` lags, so an unexplained delete counts on the reading after the one that held it.
    (AUDIT_TAMPER, ({}, {"audit_deletes": 7}, {"audit_deletes": 7})),
)


async def _stored_alerts(rule_id: str) -> list[SecopsAlert]:
    async with db.SessionLocal() as session:
        return await alerts(session, rule_id)


def _as_reading(fields: dict) -> DbReadings:
    base = {
        "unsupported": False,
        "activity_visible": True,
        "copy_visible": True,
        "stats_visible": True,
        "unknown_apps": (),
        "copy_out": 0,
        "role_hash": "roles",
        "decoy_scans": 0,
        "decoy_live": 5,
        "audit_deletes": 0,
        "audit_live": 0,
    }
    return DbReadings(**{**base, **fields})


async def _tick_up_to_the_evidence(evidence: tuple[dict, ...]) -> datetime:
    """Every tick before the one that owes the fire. Returns that tick's time."""
    for minute in range(len(evidence) - 1):
        await run_tick(now=NOW + timedelta(minutes=minute))
    return NOW + timedelta(minutes=len(evidence) - 1)


def _scripted(monkeypatch, evidence: tuple[dict, ...]) -> None:
    """Those readings in order, then the last one for as long as the test ticks."""
    script = itertools.chain(
        map(_as_reading, evidence), itertools.repeat(_as_reading(evidence[-1]))
    )

    async def read(_session, _now):
        return next(script)

    monkeypatch.setattr(db_sensors, "read_catalogs", read)


async def survives_an_aborted_tick(monkeypatch, rule_id: str, evidence: tuple[dict, ...]) -> None:
    _scripted(monkeypatch, evidence)
    aborted_at = await _tick_up_to_the_evidence(evidence)

    async def outage(*_args, **_kwargs):
        raise OSError

    with monkeypatch.context() as during, pytest.raises(OSError):
        during.setattr(sensors, "evaluate", outage)
        await run_tick(now=aborted_at)

    assert (await run_tick(now=aborted_at + timedelta(minutes=1))).failed_rules == ()
    assert len(await _stored_alerts(rule_id)) == 1


async def survives_a_failed_rule(monkeypatch, rule_id: str, evidence: tuple[dict, ...]) -> None:
    _scripted(monkeypatch, evidence)
    failed_at = await _tick_up_to_the_evidence(evidence)
    real = secops_alerts.record_fires

    async def refused(session, rule, fires, now):
        if rule.id == rule_id:
            raise OSError
        return await real(session, rule, fires, now)

    with monkeypatch.context() as during:
        during.setattr(secops_alerts, "record_fires", refused)
        assert (await run_tick(now=failed_at)).failed_rules == (rule_id,)

    assert (await run_tick(now=failed_at + timedelta(minutes=1))).failed_rules == ()
    assert len(await _stored_alerts(rule_id)) == 1


@pytest.mark.parametrize(("rule_id", "evidence"), ONE_SHOT_EVIDENCE)
async def test_catalog_evidence_survives_an_aborted_tick(client, monkeypatch, rule_id, evidence):
    await survives_an_aborted_tick(monkeypatch, rule_id, evidence)


@pytest.mark.parametrize(("rule_id", "evidence"), ONE_SHOT_EVIDENCE)
async def test_catalog_evidence_survives_a_failed_rule(client, monkeypatch, rule_id, evidence):
    await survives_a_failed_rule(monkeypatch, rule_id, evidence)
