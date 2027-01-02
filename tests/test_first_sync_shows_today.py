"""Today's whole-day cloud figure is stored at the first sync that brings it.

Such a figure belongs at 10:00 UTC (``day_stamp``), and a sync before that skipped it as a reading
from the future: a New Zealand morning showed no HRV for today until about 22:00.
"""

from __future__ import annotations

import datetime
import uuid
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

import app.db as _appdb
from app.models.measurement import Measurement, MetricType
from app.services import connector_ingest
from app.services.health_import import DayFigure, ImportedSample, day_stamp
from app.services.measurement import get_rollup_state
from app.worker.main import settle_day_figures_job
from tests.connector_policy_support import configured_connectors  # noqa: F401
from tests.device_transport import holding_keys
from tests.quota_cases import legacy_create_unit
from tests.recent_auth_cases import proof_headers
from tests.test_archive_birth_date import _import_archive
from tests.test_connector_ingest import put
from tests.test_connector_ingest import rows as listed
from tests.test_oauth_sync import _auth, _creator_user_id, _make_integration, _register
from tests.test_tno_blind_ingest_and_backup import _bundle
from tests.test_tno_keyed_pull_ledger import _ledger, _oura, _pull, _rows

DAY = datetime.date(2026, 11, 18)
AT = day_stamp(DAY)
AUCKLAND = datetime.datetime(2026, 11, 18, 8, tzinfo=ZoneInfo("Pacific/Auckland"))
BERLIN = datetime.datetime(2026, 11, 18, 8, tzinfo=ZoneInfo("Europe/Berlin"))

PHONE_AT = datetime.datetime(2026, 11, 17, 12, tzinfo=datetime.UTC)


def _clock(monkeypatch, at: datetime.datetime) -> None:
    monkeypatch.setattr(connector_ingest, "_now", lambda: at.astimezone(datetime.UTC))


def _hrv(value: float) -> DayFigure:
    return DayFigure(MetricType.hrv, value, None, "ms", AT, None, None)


def _skin(value: float) -> DayFigure:
    return DayFigure(MetricType.other, value, None, "°C", AT, "temperature_deviation", None)


async def _settle() -> int:
    return await settle_day_figures_job({})


def _at(row: Measurement) -> datetime.datetime:
    return row.measured_at.replace(tzinfo=datetime.UTC)


@pytest.mark.parametrize("keyed", [False, True])
@pytest.mark.parametrize("morning", [AUCKLAND, BERLIN], ids=["auckland", "berlin"])
async def test_a_morning_sync_stores_today_then_moves_it_to_its_stamp(
    client, monkeypatch, morning, keyed
):
    reg, integ_id = await _oura(client, monkeypatch, f"today-{uuid.uuid4().hex}@example.com")

    def keys():
        return _bundle(reg) if keyed else None

    figures = [_hrv(41), _skin(-0.2)]

    _clock(monkeypatch, morning)
    counts = await _pull(integ_id, figures, keys())
    assert (counts.created, counts.skipped) == (2, 0)
    stored = await _rows(reg["family_id"])
    assert [_at(m) for m in stored] == [morning, morning]  # never later than now
    assert _at(stored[0]).astimezone(morning.tzinfo).date() == DAY

    _clock(monkeypatch, morning + datetime.timedelta(minutes=30))
    counts = await _pull(integ_id, figures, keys())
    assert (counts.created, counts.updated, counts.unchanged) == (0, 0, 2)

    _clock(monkeypatch, AT - datetime.timedelta(seconds=1))
    assert await _settle() == 0
    _clock(monkeypatch, AT)
    counts = await _pull(integ_id, figures)
    assert (counts.created, counts.unchanged) == (0, 2)
    assert await _settle() == 2
    assert await _settle() == 0
    moved = await _rows(reg["family_id"])
    assert {m.id for m in moved} == {m.id for m in stored}
    assert [(_at(m), m.total_day) for m in moved] == [(AT, None)] * 2
    async with _appdb.SessionLocal() as session:
        state = await get_rollup_state(session, moved[0].family_id)
        # The charts' summaries are rebuilt from the day the figures left.
        assert state.built_through < morning.astimezone(datetime.UTC).date()

    counts = await _pull(integ_id, figures, _bundle(reg))
    assert (counts.created, counts.updated, counts.unchanged) == (0, 0, 2)
    assert await _ledger(integ_id) == 2


async def test_a_correction_before_the_stamp_keeps_the_figures_time(client, monkeypatch):
    """So that it stays on the UTC day whose summary counts it, here the day before."""
    reg, integ_id = await _oura(client, monkeypatch, "today-corrected@example.com")
    _clock(monkeypatch, AUCKLAND)
    await _pull(integ_id, [_hrv(41), _skin(-0.2)])
    _clock(monkeypatch, AUCKLAND + datetime.timedelta(hours=6))  # past midnight UTC
    counts = await _pull(integ_id, [_hrv(44), _skin(-0.1)], _bundle(reg))
    assert (counts.created, counts.updated) == (0, 2)
    assert [(_at(m), m.total_day) for m in await _rows(reg["family_id"])] == [(AUCKLAND, DAY)] * 2


async def test_only_a_figure_whose_day_has_begun_is_let_in(client, monkeypatch):
    reg, integ_id = await _oura(client, monkeypatch, "today-begun@example.com")
    instant = ImportedSample(MetricType.heart_rate, 60, None, "bpm", AT, None, None)
    steps = DayFigure(MetricType.steps, 900, None, "steps", AT, None, None)

    _clock(monkeypatch, AT - datetime.timedelta(hours=24, seconds=1))
    assert (await _pull(integ_id, [_hrv(41)])).skipped == 1
    _clock(monkeypatch, AT - datetime.timedelta(hours=24))
    counts = await _pull(integ_id, [_hrv(41), instant, steps])
    assert (counts.created, counts.skipped) == (1, 2)
    assert [m.metric_type for m in await _rows(reg["family_id"])] == [MetricType.hrv]


async def _connected(client, email: str) -> tuple[str, str, str, uuid.UUID]:
    token, unit, member = await _register(client, email)
    integration_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT"},
        "polar",
        connected_by_user_id=await _creator_user_id(unit),
    )
    return token, unit, member, integration_id


async def test_a_figure_the_person_moved_stays_where_they_put_it(client, monkeypatch):
    token, unit, _, integration_id = await _connected(client, "today-moved@example.com")
    _clock(monkeypatch, AUCKLAND)
    await put(integration_id, [_hrv(41)])
    (reading,) = await listed(client, token, unit)
    put_at = AUCKLAND.astimezone(datetime.UTC) - datetime.timedelta(hours=3)
    edited = await client.patch(
        f"/families/{unit}/measurements/{reading['id']}",
        headers=_auth(token),
        json={"measured_at": put_at.isoformat()},
    )
    assert edited.status_code == 200, edited.text

    for now in (AUCKLAND + datetime.timedelta(hours=1), AT):
        _clock(monkeypatch, now)
        assert (await put(integration_id, [_hrv(41)])).created == 0
        assert await _settle() == 0
        async with _appdb.SessionLocal() as session:
            (row,) = (await session.scalars(select(Measurement))).all()
        assert (str(row.id), _at(row)) == (reading["id"], put_at)


async def test_a_note_written_before_the_move_survives_it(client, monkeypatch):
    token, unit, _, integration_id = await _connected(client, "today-note@example.com")
    _clock(monkeypatch, AUCKLAND)
    await put(integration_id, [_hrv(41)])
    (reading,) = await listed(client, token, unit)
    noted = await client.patch(
        f"/families/{unit}/measurements/{reading['id']}",
        headers=_auth(token),
        json={"notes": "bad night"},
    )
    assert noted.status_code == 200, noted.text

    _clock(monkeypatch, AT)
    assert (await put(integration_id, [_hrv(44)])).updated == 1
    assert await _settle() == 1
    (after,) = await listed(client, token, unit)
    assert (after["value"], after["notes"]) == (44, "bad night")
    assert after["measured_at"].startswith("2026-11-18T10:00:00")


async def _copied(client, monkeypatch, email: str) -> tuple[str, str, uuid.UUID]:
    """A morning figure and its copy in the person's other family."""
    token, unit, _, integration_id = await _connected(client, email)
    other = await legacy_create_unit(
        client,
        "/units",
        headers=_auth(token),
        json={"name": "Other unit", "password": "correct horse battery staple"},
    )
    other_id = other.json()["id"]
    assert await listed(client, token, other_id) == []  # its device now holds the family's keys

    _clock(monkeypatch, AUCKLAND)
    with holding_keys(unit):
        await put(integration_id, [_hrv(41)])
    async with _appdb.SessionLocal() as session:
        before = (await session.scalars(select(Measurement))).all()
        assert [_at(m) for m in before] == [AUCKLAND] * 2

    return unit, other_id, integration_id


async def test_the_copy_in_another_family_moves_too(client, monkeypatch):
    await _copied(client, monkeypatch, "today-copied@example.com")
    async with _appdb.SessionLocal() as session:
        before = (await session.scalars(select(Measurement))).all()
    _clock(monkeypatch, AT)
    assert await _settle() == 2
    async with _appdb.SessionLocal() as session:
        after = (await session.scalars(select(Measurement))).all()
        assert {m.id for m in after} == {m.id for m in before}
        assert [(_at(m), m.total_day) for m in after] == [(AT, None)] * 2


@pytest.mark.parametrize("settled", ["original", "copy"])
async def test_a_correction_applies_when_only_one_of_the_two_has_moved(
    client, monkeypatch, settled
):
    unit, other, integration_id = await _copied(client, monkeypatch, f"today-{settled}@example.com")
    _clock(monkeypatch, AT)
    async with _appdb.SessionLocal() as session:
        moved = uuid.UUID(unit if settled == "original" else other)
        assert await connector_ingest.settle_day_figures(session, moved) == 1
        await session.commit()
    with holding_keys(unit):
        assert (await put(integration_id, [_hrv(44)])).updated == 1
    await _settle()
    async with _appdb.SessionLocal() as session:
        after = (await session.scalars(select(Measurement))).all()
        assert [(_at(m), m.total_day) for m in after] == [(AT, None)] * 2


async def test_a_disconnected_wearables_figure_still_moves(client, monkeypatch):
    token, unit, _, integration_id = await _connected(client, "today-disconnected@example.com")
    _clock(monkeypatch, AUCKLAND)
    await put(integration_id, [_hrv(41)])
    gone = await client.delete(
        f"/families/{unit}/integrations/{integration_id}", headers=_auth(token)
    )
    assert gone.status_code in (200, 204), gone.text

    _clock(monkeypatch, AT)
    assert await _settle() == 1
    (after,) = await _rows(uuid.UUID(unit))
    assert (_at(after), after.total_day) == (AT, None)


async def test_an_imported_figure_moves_and_a_phones_day_total_stays(client, monkeypatch):
    token, unit, member, integration_id = await _connected(client, "today-archived@example.com")
    _clock(monkeypatch, AUCKLAND)
    await put(integration_id, [_hrv(41)])
    phone = [
        {"metric_type": "steps", "unit": "steps", "source": "health_app"},
        {"metric_type": "screen_time", "unit": "min", "source": "device"},
        # A script's total under a cloud wearable's name.
        {
            "metric_type": "active_calories",
            "unit": "kcal",
            "source": "device",
            "source_app": "Fitbit",
        },
    ]
    sent = await client.post(
        f"/families/{unit}/measurements/batch",
        headers=_auth(token),
        json={
            "source": "device",
            "measurements": [
                {
                    **total,
                    "member_id": member,
                    "value": 90,
                    "measured_at": PHONE_AT.isoformat(),
                    "total_day": PHONE_AT.date().isoformat(),
                    "overwrite": True,
                }
                for total in phone
            ],
        },
    )
    assert sent.status_code in (200, 201), sent.text
    archive = await client.get(
        f"/families/{unit}/archive", headers=await proof_headers(client, _auth(token), unit)
    )
    assert archive.status_code == 200, archive.text
    _, target = await _import_archive(client, "today-imported@example.com", archive.content)

    _clock(monkeypatch, AT)
    assert await _settle() == 2  # the figure and its imported copy
    after = {m.metric_type: m for m in await _rows(uuid.UUID(target))}
    assert (_at(after[MetricType.hrv]), after[MetricType.hrv].total_day) == (AT, None)
    for metric in (MetricType.steps, MetricType.screen_time, MetricType.active_calories):
        assert (_at(after[metric]), after[metric].total_day) == (PHONE_AT, PHONE_AT.date())
