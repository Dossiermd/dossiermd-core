"""Weather ingestion + its wiring into the trigger engine.

Pure helpers (cell math, Open-Meteo parsing, pressure delta) are unit-tested; the engine
integration proves a member's coarse location cell + seeded observations actually feed the
barometric-pressure feature (the case-crossover math itself is proven in test_triggers_*).
"""

from __future__ import annotations

import datetime
import uuid

import pytest
from sqlalchemy import select

from app import db
from app.models.family import FamilyMember
from app.models.weather import WeatherObservation
from app.security.principal import Principal
from app.services import weather as W
from app.services.episode import create_episode
from tests.account_acceptance import valid_acceptance

PW = "correct horse battery staple"
_P = Principal.worker("test")


def _auth(t: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {t}"}


def test_make_and_parse_cell_roundtrip():
    assert W.make_cell(51.51, -0.13) == "51.5,0.0"
    assert W.make_cell(40.71, -74.01) == "40.5,-74.0"
    assert W.parse_cell("51.5,0.0") == (51.5, 0.0)
    assert W.parse_cell("garbage") is None


def test_observations_from_open_meteo_aggregates_to_daily_mean():
    payload = {
        "hourly": {
            "time": ["2025-01-01T00:00", "2025-01-01T12:00", "2025-01-02T00:00"],
            "surface_pressure": [1000.0, 1010.0, 990.0],
            "relative_humidity_2m": [80.0, 60.0, 50.0],
            "temperature_2m": [5.0, 7.0, 3.0],
        }
    }
    rows = W.observations_from_open_meteo("51.5,0.0", payload)
    by_day = {r["observed_on"]: r for r in rows}
    assert by_day[datetime.date(2025, 1, 1)]["pressure_hpa"] == 1005.0  # mean(1000,1010)
    assert by_day[datetime.date(2025, 1, 2)]["pressure_hpa"] == 990.0
    assert all(r["location_cell"] == "51.5,0.0" for r in rows)


def test_pressure_delta_series_measures_2day_change():
    obs = [
        WeatherObservation(
            location_cell="c", observed_on=datetime.date(2025, 1, 1), pressure_hpa=1015.0
        ),
        WeatherObservation(
            location_cell="c", observed_on=datetime.date(2025, 1, 2), pressure_hpa=1012.0
        ),
        WeatherObservation(
            location_cell="c", observed_on=datetime.date(2025, 1, 3), pressure_hpa=1000.0
        ),
    ]
    delta = W.pressure_delta_series(obs, lag_days=2)
    assert delta[datetime.date(2025, 1, 3)] == 1000.0 - 1015.0  # a 15 hPa drop over 48h
    assert datetime.date(2025, 1, 1) not in delta  # no 2-days-prior reading


@pytest.mark.asyncio
async def test_weather_feeds_the_trigger_engine(client):
    """With a member's location_cell set + weather observations present, the pressure feature
    is assembled and appears in the analysis (rather than being silently skipped)."""
    r = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": "weather@example.com",
            "password": PW,
            "display_name": "x",
            "family_name": "U",
            "country": "GB",
        },
    )
    token = r.json()["access_token"]
    me = (await client.get("/me", headers=_auth(token))).json()
    fid = uuid.UUID(me["units"][0]["id"])
    # Set the coarse location cell via the profile.
    patched = await client.patch("/me", json={"location_cell": "51.5,0.0"}, headers=_auth(token))
    assert patched.status_code == 200, patched.text
    assert patched.json()["location_cell"] == "51.5,0.0"

    today = datetime.datetime.now(tz=datetime.UTC).date()
    async with db.SessionLocal() as s:
        member_id = (
            (await s.execute(select(FamilyMember.id).where(FamilyMember.family_id == fid)))
            .scalars()
            .first()
        )
        # Seed daily weather for the cell over the analysis window (varying pressure so the
        # 48h delta series is non-degenerate).
        day = today - datetime.timedelta(days=179)
        i = 0
        while day <= today:
            s.add(
                WeatherObservation(
                    location_cell="51.5,0.0",
                    observed_on=day,
                    pressure_hpa=1013.0 + (10 if i % 3 == 0 else -8),
                )
            )
            day += datetime.timedelta(days=1)
            i += 1
        # Enough attacks to pass the gate.
        for k in range(12):
            at = datetime.datetime.combine(
                today - datetime.timedelta(days=8 + 12 * k), datetime.time(9), tzinfo=datetime.UTC
            )
            await create_episode(
                s,
                family_id=fid,
                member_id=member_id,
                started_at=at,
                ended_at=None,
                kind="migraine",
                principal=_P,
            )
        await s.commit()

    body = (
        await client.get(
            f"/families/{fid}/members/{member_id}/trigger-analysis?pack=migraine&days=180",
            headers=_auth(token),
        )
    ).json()
    assert body["status"] == "ready"
    # The weather-derived feature was assembled (present in the findings, any tier) — not skipped.
    assert any(f["feature"] == "pressure_drop" for f in body["findings"])
