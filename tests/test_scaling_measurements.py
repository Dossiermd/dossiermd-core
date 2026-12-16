"""Scaling behaviour of the measurement/dose read + bulk-ingest paths.

Covers the server-side defaults and batching added so a multi-year history can't
be decrypted wholesale on every chart load:

* GET /measurements defaults to a 90-day window when start/end/limit are all
  absent (an explicit ``start`` far in the past is the all-time escape hatch);
* ``limit`` selects the MOST RECENT rows (never the oldest) and ``offset`` pages
  newest-first;
* batch ingest stores the whole payload through ONE boundary open (one
  ``key_unwrap`` audit row) + ONE aggregated ``measurement_create`` audit row;
* GET /doses defaults to a 366-day window;
* ``satisfied_measurement_days`` still detects a satisfied day after gaining its
  sargable range bound + family filter.
"""

from __future__ import annotations

import datetime
import uuid

import pytest
from sqlalchemy import select

from tests.account_acceptance import valid_acceptance


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, email: str) -> str:
    resp = await client.post(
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
    assert resp.status_code == 201, resp.text
    return resp.json()["access_token"]


async def _ctx(client, email: str):
    token = await _register(client, email)
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


def _at(days_ago: int) -> str:
    return (datetime.datetime.now(tz=datetime.UTC) - datetime.timedelta(days=days_ago)).isoformat()


async def _log_weight(client, token: str, unit_id: str, self_id: str, value: float, days_ago: int):
    r = await client.post(
        f"/families/{unit_id}/measurements",
        json={
            "member_id": self_id,
            "metric_type": "weight",
            "unit": "kg",
            "value": value,
            "measured_at": _at(days_ago),
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    return r.json()


@pytest.mark.asyncio
async def test_default_window_is_last_90_days(client):
    """No start/end/limit → only the last 90 days come back (the old reading is
    still there, just outside the default window)."""
    token, unit_id, self_id = await _ctx(client, "window90@example.com")
    await _log_weight(client, token, unit_id, self_id, 82.0, days_ago=100)
    await _log_weight(client, token, unit_id, self_id, 80.0, days_ago=1)

    rows = (
        await client.get(
            f"/families/{unit_id}/measurements",
            params={"member_id": self_id, "metric_type": "weight"},
            headers=_auth(token),
        )
    ).json()
    assert [m["value"] for m in rows] == [80.0]


@pytest.mark.asyncio
async def test_explicit_start_is_the_all_time_escape_hatch(client):
    """An explicit start older than 90 days wins over the default window."""
    token, unit_id, self_id = await _ctx(client, "alltime@example.com")
    await _log_weight(client, token, unit_id, self_id, 82.0, days_ago=100)
    await _log_weight(client, token, unit_id, self_id, 80.0, days_ago=1)

    rows = (
        await client.get(
            f"/families/{unit_id}/measurements",
            params={
                "member_id": self_id,
                "metric_type": "weight",
                "start": _at(365 * 10),
            },
            headers=_auth(token),
        )
    ).json()
    assert [m["value"] for m in rows] == [82.0, 80.0]  # both, still ascending by time


@pytest.mark.asyncio
async def test_limit_returns_most_recent_rows(client):
    """limit=N must select the NEWEST N readings (ORDER BY desc in SQL), returned
    ascending — never the oldest N."""
    token, unit_id, self_id = await _ctx(client, "recentn@example.com")
    for value, days_ago in [(83.0, 3), (82.0, 2), (81.0, 1)]:
        await _log_weight(client, token, unit_id, self_id, value, days_ago=days_ago)

    rows = (
        await client.get(
            f"/families/{unit_id}/measurements",
            params={"member_id": self_id, "metric_type": "weight", "limit": 1},
            headers=_auth(token),
        )
    ).json()
    assert [m["value"] for m in rows] == [81.0]  # the most recent, not the oldest

    two = (
        await client.get(
            f"/families/{unit_id}/measurements",
            params={"member_id": self_id, "metric_type": "weight", "limit": 2},
            headers=_auth(token),
        )
    ).json()
    assert [m["value"] for m in two] == [82.0, 81.0]  # newest two, ascending


@pytest.mark.asyncio
async def test_offset_pages_newest_first(client):
    token, unit_id, self_id = await _ctx(client, "offset@example.com")
    for value, days_ago in [(83.0, 3), (82.0, 2), (81.0, 1)]:
        await _log_weight(client, token, unit_id, self_id, value, days_ago=days_ago)

    page2 = (
        await client.get(
            f"/families/{unit_id}/measurements",
            params={"member_id": self_id, "metric_type": "weight", "limit": 1, "offset": 1},
            headers=_auth(token),
        )
    ).json()
    assert [m["value"] for m in page2] == [82.0]  # skipped the newest, got the next

    page3 = (
        await client.get(
            f"/families/{unit_id}/measurements",
            params={"member_id": self_id, "metric_type": "weight", "limit": 2, "offset": 1},
            headers=_auth(token),
        )
    ).json()
    assert [m["value"] for m in page3] == [83.0, 82.0]  # older page, still ascending


@pytest.mark.asyncio
async def test_batch_ingest_audits_once_not_per_row(client):
    """A device batch of N readings must open the crypto boundary ONCE (one
    key_unwrap audit row) and write ONE aggregated measurement_create row whose
    reason carries the count — not N of each."""
    import app.db as _db
    from app.models.audit import AuditAction, AuditLog

    token, unit_id, self_id = await _ctx(client, "batchaudit@example.com")
    fid = uuid.UUID(unit_id)

    async def _counts() -> tuple[int, list[str | None]]:
        async with _db.SessionLocal() as s:
            unwraps = (
                await s.execute(
                    select(AuditLog).where(
                        AuditLog.family_id == fid, AuditLog.action == AuditAction.key_unwrap
                    )
                )
            ).scalars()
            creates = (
                await s.execute(
                    select(AuditLog).where(
                        AuditLog.family_id == fid,
                        AuditLog.action == AuditAction.measurement_create,
                    )
                )
            ).scalars()
            return len(list(unwraps)), [c.reason for c in creates]

    unwraps_before, creates_before = await _counts()
    r = await client.post(
        f"/families/{unit_id}/measurements/batch",
        json={
            "source": "device",
            "measurements": [
                {"member_id": self_id, "metric_type": "steps", "value": 1000.0 + i}
                for i in range(5)
            ],
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    assert len(r.json()) == 5

    unwraps_after, creates_after = await _counts()
    assert unwraps_after - unwraps_before == 1, "batch must open the boundary exactly once"
    new_creates = creates_after[len(creates_before) :]
    assert len(new_creates) == 1, "batch must write ONE aggregated measurement_create row"
    assert new_creates == ["bulk create 5 measurements"]


@pytest.mark.asyncio
async def test_batch_readings_round_trip_after_bulk_path(client):
    """The bulk path still encrypts per-row AAD-bound values that decrypt on read."""
    token, unit_id, self_id = await _ctx(client, "batchread@example.com")
    r = await client.post(
        f"/families/{unit_id}/measurements/batch",
        json={
            "source": "health_app",
            "measurements": [
                {"member_id": self_id, "metric_type": "weight", "unit": "kg", "value": 80.5},
                {
                    "member_id": self_id,
                    "metric_type": "blood_pressure",
                    "unit": "mmHg",
                    "value": 120,
                    "value2": 80,
                    "notes": "morning",
                },
            ],
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    bp = (
        await client.get(
            f"/families/{unit_id}/measurements",
            params={"member_id": self_id, "metric_type": "blood_pressure"},
            headers=_auth(token),
        )
    ).json()
    assert (bp[0]["value"], bp[0]["value2"], bp[0]["notes"]) == (120.0, 80.0, "morning")
    assert bp[0]["source"] == "health_app"


@pytest.mark.asyncio
async def test_doses_default_window_is_366_days(client):
    """No start/end/limit → doses older than 366 days are excluded; an explicit
    start far in the past brings them back."""
    token, unit_id, self_id = await _ctx(client, "dosewindow@example.com")
    for name, days_ago in [("Old insulin", 730), ("Fresh insulin", 1)]:
        r = await client.post(
            f"/families/{unit_id}/doses",
            json={
                "member_id": self_id,
                "name": name,
                "amount": 8,
                "unit": "units",
                "kind": "insulin",
                "taken_at": _at(days_ago),
            },
            headers=_auth(token),
        )
        assert r.status_code == 201, r.text

    default = (
        await client.get(
            f"/families/{unit_id}/doses",
            params={"member_id": self_id},
            headers=_auth(token),
        )
    ).json()
    assert [d["name"] for d in default] == ["Fresh insulin"]

    all_time = (
        await client.get(
            f"/families/{unit_id}/doses",
            params={"member_id": self_id, "start": _at(365 * 10)},
            headers=_auth(token),
        )
    ).json()
    assert [d["name"] for d in all_time] == ["Fresh insulin", "Old insulin"]  # newest first

    newest = (
        await client.get(
            f"/families/{unit_id}/doses",
            params={"member_id": self_id, "start": _at(365 * 10), "limit": 1},
            headers=_auth(token),
        )
    ).json()
    assert [d["name"] for d in newest] == ["Fresh insulin"]  # limit = most-recent N


@pytest.mark.asyncio
async def test_satisfied_measurement_days_still_detects_a_reading(client):
    """Regression for the sargable range bound + family filter: a reading logged
    today still marks today's quad satisfied; a day with no reading doesn't."""
    import app.db as _db
    from app.models.measurement import MetricType
    from app.services.measurement import satisfied_measurement_days

    token, unit_id, self_id = await _ctx(client, "satisfied@example.com")
    await _log_weight(client, token, unit_id, self_id, 80.0, days_ago=0)

    today = datetime.date.today()
    quads = {
        (uuid.UUID(self_id), MetricType.weight, None, today),
        (uuid.UUID(self_id), MetricType.weight, None, today - datetime.timedelta(days=1)),
        (uuid.UUID(self_id), MetricType.heart_rate, None, today),
    }
    async with _db.SessionLocal() as s:
        satisfied = await satisfied_measurement_days(s, quads, family_id=uuid.UUID(unit_id))
        # And without the family filter (legacy call shape) it behaves the same.
        satisfied_nofam = await satisfied_measurement_days(s, quads)
    assert satisfied == {(uuid.UUID(self_id), MetricType.weight, None, today)}
    assert satisfied_nofam == satisfied
