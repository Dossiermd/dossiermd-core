"""`GET /families/{id}/measurements/latest` — the session-authenticated twin of the public
`/api/v1/measurements/latest`, read by the home vitals tiles.

The tiles draw their line from rollups, but a bucket can never supply a headline: it has no
reading id, no timestamp and no systolic paired with its OWN diastolic.
This route answers that one question, one reading per series,
without decrypting a dense series' whole window.
"""

from __future__ import annotations

import datetime
import os

import pytest

from tests.account_acceptance import valid_acceptance


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _signup(client, email: str) -> tuple[str, str, str]:
    created = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert created.status_code == 201, created.text
    token = created.json()["access_token"]
    units = await client.get("/units", headers=_auth(token))
    family_id = units.json()[0]["id"]
    members = await client.get(f"/families/{family_id}/members", headers=_auth(token))
    return token, family_id, members.json()[0]["id"]


def _reading(member_id: str, metric: str, value: float, unit: str, at: datetime.datetime, **more):
    return {
        "member_id": member_id,
        "metric_type": metric,
        "value": value,
        "unit": unit,
        "measured_at": at.isoformat(),
        **more,
    }


async def _log(client, token: str, family_id: str, readings: list[dict]) -> None:
    for reading in readings:
        logged = await client.post(
            f"/families/{family_id}/measurements", json=reading, headers=_auth(token)
        )
        assert logged.status_code == 201, logged.text


@pytest.mark.asyncio
async def test_returns_each_series_newest_reading_with_its_own_pair(client):
    token, family_id, member_id = await _signup(client, "tiles@example.com")
    now = datetime.datetime.now(tz=datetime.UTC)
    await _log(
        client,
        token,
        family_id,
        [
            _reading(member_id, "weight", 70.0, "kg", now - datetime.timedelta(days=10)),
            _reading(
                member_id,
                "blood_pressure",
                150,
                "mmHg",
                now - datetime.timedelta(hours=3),
                value2=95,
            ),
            _reading(
                member_id,
                "blood_pressure",
                118,
                "mmHg",
                now - datetime.timedelta(hours=1),
                value2=76,
            ),
        ],
    )

    latest = await client.get(
        f"/families/{family_id}/measurements/latest",
        params={"member_id": member_id, "active_days": 90},
        headers=_auth(token),
    )

    assert latest.status_code == 200, latest.text
    by_metric = {m["metric_type"]: m for m in latest.json()}
    assert len(latest.json()) == len(by_metric) == 2
    assert by_metric["weight"]["value"] == 70.0
    # The newest reading's own pair, and a real reading the tile can link and judge.
    assert (by_metric["blood_pressure"]["value"], by_metric["blood_pressure"]["value2"]) == (
        118,
        76,
    )
    assert by_metric["blood_pressure"]["id"]
    assert by_metric["blood_pressure"]["canonical_status"] == "ready"


@pytest.mark.asyncio
async def test_member_filter_keeps_other_people_out(client):
    token, family_id, member_id = await _signup(client, "twoperson@example.com")
    other = await client.post(
        f"/families/{family_id}/members",
        json={"display_name": "Second Person"},
        headers=_auth(token),
    )
    assert other.status_code == 201, other.text
    other_id = other.json()["id"]
    now = datetime.datetime.now(tz=datetime.UTC)
    await _log(
        client,
        token,
        family_id,
        [
            _reading(member_id, "weight", 70.0, "kg", now - datetime.timedelta(hours=2)),
            _reading(other_id, "weight", 55.0, "kg", now - datetime.timedelta(hours=1)),
        ],
    )

    latest = await client.get(
        f"/families/{family_id}/measurements/latest",
        params={"member_id": member_id},
        headers=_auth(token),
    )

    assert latest.status_code == 200, latest.text
    assert [m["value"] for m in latest.json()] == [70.0]


@pytest.mark.asyncio
async def test_another_familys_member_id_and_family_path_are_refused(client):
    """Invariant 2: a member-scoped read checks the path family (IDOR)."""
    token, family_id, _ = await _signup(client, "mine@example.com")
    other_token, other_family_id, other_member = await _signup(client, "theirs@example.com")
    now = datetime.datetime.now(tz=datetime.UTC)
    await _log(
        client,
        other_token,
        other_family_id,
        [_reading(other_member, "weight", 99.0, "kg", now)],
    )

    foreign_member = await client.get(
        f"/families/{family_id}/measurements/latest",
        params={"member_id": other_member},
        headers=_auth(token),
    )
    foreign_family = await client.get(
        f"/families/{other_family_id}/measurements/latest",
        headers=_auth(token),
    )

    # A list read answers an unknown or foreign person with nothing, like GET /measurements.
    assert foreign_member.status_code == 200, foreign_member.text
    assert foreign_member.json() == []
    assert foreign_family.status_code == 403, foreign_family.text


@pytest.mark.asyncio
@pytest.mark.parametrize("active_days", [0, 3651])
async def test_active_days_is_bounded(client, active_days):
    token, family_id, _ = await _signup(client, "bounds@example.com")

    refused = await client.get(
        f"/families/{family_id}/measurements/latest",
        params={"active_days": active_days},
        headers=_auth(token),
    )

    assert refused.status_code == 422, refused.text


class _Store:
    def __init__(self, answer):
        self.answer = answer

    async def eval(self, *_args):
        return self.answer


@pytest.mark.asyncio
async def test_admission_refuses_over_budget_and_on_a_store_outage():
    from uuid import uuid4

    from fastapi import HTTPException

    from app.services.cost_admission import admit_latest_measurements

    await admit_latest_measurements(_Store(1), uuid4())
    with pytest.raises(HTTPException) as over:
        await admit_latest_measurements(_Store(0), uuid4())
    assert over.value.status_code == 429
    for store in (None, _Store("broken")):
        with pytest.raises(HTTPException) as down:
            await admit_latest_measurements(store, uuid4())
        assert down.value.status_code == 503


@pytest.mark.asyncio
async def test_a_refused_read_starts_no_member_lookup_or_decrypt(client, monkeypatch):
    from fastapi import HTTPException

    import app.api.measurement as measurement_api

    token, family_id, member_id = await _signup(client, "refused@example.com")

    async def refuse(*_args):
        raise HTTPException(429, "Too many attempts.")

    async def forbidden(*_args, **_kwargs):
        pytest.fail("work started after admission refused")

    monkeypatch.setattr(measurement_api, "admit_latest_measurements", refuse)
    monkeypatch.setattr(measurement_api, "get_member", forbidden)
    monkeypatch.setattr(measurement_api, "latest_per_series", forbidden)

    refused = await client.get(
        f"/families/{family_id}/measurements/latest",
        params={"member_id": member_id},
        headers=_auth(token),
    )

    assert refused.status_code == 429, refused.text


@pytest.mark.pg_race
@pytest.mark.foundation_redis
@pytest.mark.asyncio
async def test_latest_measurements_admission(pg_client, monkeypatch):
    """The reviewed row's evidence: the real script on real Redis, through the real route. The
    strict lane credits a limiter only when this kind of request records it."""
    from uuid import uuid4

    from redis.asyncio import Redis

    import app.api.measurement as measurement_api
    from app.deps import get_redis
    from app.main import app

    token, family_id, member_id = await _signup(pg_client, f"latest-{uuid4().hex}@example.com")
    path = f"/families/{family_id}/measurements/latest"
    params = {"member_id": member_id}
    headers = _auth(token)
    key = f"rl:measurements-latest:family:{family_id}"
    previous = app.dependency_overrides.get(get_redis)
    async with Redis.from_url(os.environ["DM_TEST_REDIS_URL"]) as redis:
        app.dependency_overrides[get_redis] = lambda: redis
        try:
            first = await pg_client.get(path, params=params, headers=headers)
            assert first.status_code == 200, first.text
            assert await redis.hget(key, "count") == b"1"
            assert 0 < await redis.pttl(key) <= 60_000
            await redis.hset(key, "count", 119)
            assert (await pg_client.get(path, params=params, headers=headers)).status_code == 200
            assert await redis.hget(key, "count") == b"120"

            async def forbidden(*_args, **_kwargs):
                pytest.fail("work started after admission refused")

            monkeypatch.setattr(measurement_api, "get_member", forbidden)
            monkeypatch.setattr(measurement_api, "latest_per_series", forbidden)
            refused = await pg_client.get(path, params=params, headers=headers)
            assert refused.status_code == 429, refused.text
            assert refused.headers["Retry-After"] == "60"
            assert await redis.hget(key, "count") == b"120"
        finally:
            await redis.delete(key)
            if previous is None:
                app.dependency_overrides.pop(get_redis, None)
            else:
                app.dependency_overrides[get_redis] = previous


def test_the_route_is_reviewed_with_its_own_closed_family_budget():
    import json
    from pathlib import Path

    from app.config import Settings
    from app.services.ratelimit import limiter_registry

    key = {"method": "GET", "path": "/families/{family_id}/measurements/latest"}
    review = json.loads(Path("tests/snapshots/route-policy-review.json").read_text())
    row = next(row for row in review["operations"] if row["key"] == key)
    assert (row["cost"], row["limiter_ids"], row["legacy_cost_debt"]) == (
        ["bounded-db", "decrypt"],
        ["measurements.latest.family"],
        None,
    )
    budget = limiter_registry(Settings())["measurements.latest.family"]
    assert (budget.key_source, budget.ceiling, budget.window_seconds, budget.outage_mode) == (
        "family",
        120,
        60,
        "closed",
    )
    # The strict lane credits a real recorded admission, so this may not name a mocked test.
    [ref] = budget.enforcement
    assert ref.regression_node == (
        "tests/test_measurements_latest_family_route.py::test_latest_measurements_admission"
    )
