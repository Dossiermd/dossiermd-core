"""End-to-end tests for measurements (encrypted time-series) and their reminders."""

from __future__ import annotations

import datetime
from zoneinfo import ZoneInfo

import pytest

from tests.account_acceptance import valid_acceptance
from tests.measurement_window_cases import as_utc, seed_chunk_pagination_case
from tests.measurement_window_cases import window_case as window_case
from tests.quota_cases import legacy_create_unit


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


def _date(offset_days: int) -> str:
    return (datetime.date.today() + datetime.timedelta(days=offset_days)).isoformat()


@pytest.mark.asyncio
async def test_file_import_locks_other_linked_peoples_families_before_bulk_write(client):
    import uuid

    from app import db
    from app.models.family import FamilyMember, Membership, Role

    token, family, member = await _ctx(client, "import-family-set@example.com")
    other_token, other_family, _ = await _ctx(client, "import-other-person@example.com")
    other_user = (await client.get("/me", headers=_auth(other_token))).json()["id"]
    async with db.SessionLocal() as session:
        session.add_all(
            [
                Membership(
                    family_id=uuid.UUID(family), user_id=uuid.UUID(other_user), role=Role.member
                ),
                FamilyMember(
                    family_id=uuid.UUID(family),
                    user_id=uuid.UUID(other_user),
                    display_name="Other linked person",
                ),
            ]
        )
        await session.commit()
    response = await client.post(
        f"/families/{family}/measurements/import",
        headers=_auth(token),
        data={"member_id": member, "fmt": "csv"},
        files={"file": ("readings.csv", b"metric,value,unit,date\nheart rate,63,bpm,2024-03-01\n")},
    )
    assert response.status_code == 201, response.text
    assert response.json()["created"] == 1
    unrelated = await client.get(
        f"/families/{other_family}/measurements", headers=_auth(other_token)
    )
    assert unrelated.status_code == 200 and unrelated.json() == []


@pytest.mark.asyncio
async def test_hydration_log_now_succeeds_future_rejected(client):
    """Water logging regression: a hydration reading stamped at (or just before) 'now' logs
    fine (201), but a clearly-future one is rejected (422). This is the trap behind the
    "water could not be logged" bug — the client anchored the timestamp to local noon, which
    is in the future when logging before noon, so the server's no-future rule 422'd it. The
    fix clamps the timestamp to now; this pins the contract that fix relies on."""
    token, unit_id, self_id = await _ctx(client, "hydration@example.com")
    now = datetime.datetime.now(tz=datetime.UTC)

    async def post(when: datetime.datetime):
        return await client.post(
            f"/families/{unit_id}/measurements",
            json={
                "member_id": self_id,
                "metric_type": "other",
                "custom_metric": "hydration",
                "unit": "ml",
                "value": 250,
                "measured_at": when.isoformat(),
                "source": "manual",
            },
            headers=_auth(token),
        )

    # What the fixed client sends (now, or a touch in the past) logs fine.
    ok = await post(now - datetime.timedelta(minutes=1))
    assert ok.status_code == 201, ok.text
    assert ok.json()["custom_metric"] == "hydration"
    assert ok.json()["value"] == 250
    # A reading an hour ahead is rejected — the future the client must never send.
    future = await post(now + datetime.timedelta(hours=1))
    assert future.status_code == 422, future.text


@pytest.mark.asyncio
async def test_window_and_downsample(client):
    token, unit_id, self_id = await _ctx(client, "dense@example.com")
    # 40 daily weight readings.
    for i in range(40):
        r = await client.post(
            f"/families/{unit_id}/measurements",
            json={
                "member_id": self_id,
                "metric_type": "weight",
                "unit": "kg",
                "value": 80 + (i % 5) * 0.1,
                "measured_at": f"{_date(-40 + i)}T08:00:00Z",
            },
            headers=_auth(token),
        )
        assert r.status_code == 201, r.text

    # Downsample to ~10 points: count is capped and the endpoints (first/last) survive.
    ds = (
        await client.get(
            f"/families/{unit_id}/measurements",
            params={"member_id": self_id, "metric_type": "weight", "max_points": 10},
            headers=_auth(token),
        )
    ).json()
    assert 2 <= len(ds) <= 10
    assert ds[0]["measured_at"] < ds[-1]["measured_at"]  # still time-ordered

    # Window to the last 7 days only.
    win = (
        await client.get(
            f"/families/{unit_id}/measurements",
            params={
                "member_id": self_id,
                "metric_type": "weight",
                "start": f"{_date(-7)}T00:00:00Z",
            },
            headers=_auth(token),
        )
    ).json()
    assert len(win) <= 8 and len(win) < 40


@pytest.mark.asyncio
async def test_log_and_fetch_series_decrypts(client):
    token, unit_id, self_id = await _ctx(client, "weigh@example.com")
    for kg, day in [(80.5, -3), (80.0, -2), (79.6, -1)]:
        r = await client.post(
            f"/families/{unit_id}/measurements",
            json={
                "member_id": self_id,
                "metric_type": "weight",
                "unit": "kg",
                "value": kg,
                "measured_at": f"{_date(day)}T08:00:00Z",
            },
            headers=_auth(token),
        )
        assert r.status_code == 201, r.text

    series = (
        await client.get(
            f"/families/{unit_id}/measurements",
            params={"member_id": self_id, "metric_type": "weight"},
            headers=_auth(token),
        )
    ).json()
    assert [m["value"] for m in series] == [80.5, 80.0, 79.6]  # decrypted, ordered by time
    assert series[0]["unit"] == "kg"


@pytest.mark.asyncio
async def test_update_measurement_edits_value(client):
    token, unit_id, self_id = await _ctx(client, "edit@example.com")
    created = await client.post(
        f"/families/{unit_id}/measurements",
        json={"member_id": self_id, "metric_type": "weight", "unit": "kg", "value": 80.0},
        headers=_auth(token),
    )
    mid = created.json()["id"]
    patched = await client.patch(
        f"/families/{unit_id}/measurements/{mid}",
        json={"value": 81.5, "unit": "lb", "notes": "after lunch"},
        headers=_auth(token),
    )
    assert patched.status_code == 200, patched.text
    body = patched.json()
    assert body["value"] == 81.5 and body["unit"] == "lb" and body["notes"] == "after lunch"
    # Persisted + decrypts on re-fetch.
    series = (
        await client.get(
            f"/families/{unit_id}/measurements",
            params={"member_id": self_id, "metric_type": "weight"},
            headers=_auth(token),
        )
    ).json()
    assert series[-1]["value"] == 81.5 and series[-1]["notes"] == "after lunch"


@pytest.mark.asyncio
async def test_patch_null_value_is_rejected_not_500(client):
    """PATCH {"value": null} used to reach the aggregation code and raise, returning a
    500 (which carries no CORS headers, so the SPA misreads it as "offline"). An explicit null for
    the reading's value is a 4xx, and the row is unchanged."""
    token, unit_id, self_id = await _ctx(client, "patchnull@example.com")
    created = await client.post(
        f"/families/{unit_id}/measurements",
        json={"member_id": self_id, "metric_type": "weight", "unit": "kg", "value": 80.0},
        headers=_auth(token),
    )
    mid = created.json()["id"]
    r = await client.patch(
        f"/families/{unit_id}/measurements/{mid}",
        json={"value": None},
        headers=_auth(token),
    )
    assert 400 <= r.status_code < 500, r.text
    # The row is untouched.
    got = await client.get(
        f"/families/{unit_id}/measurements",
        params={"member_id": self_id, "metric_type": "weight"},
        headers=_auth(token),
    )
    assert got.json()[-1]["value"] == 80.0


@pytest.mark.asyncio
async def test_patch_overlong_unit_is_rejected_not_500(client):
    """`Measurement.unit` is VARCHAR(20). An edit with a longer unit passed validation
    and Postgres refused the write — a 500 (no CORS headers, so the SPA read it as "offline").
    SQLite ignores VARCHAR length, so this pins the SCHEMA-level 422 the create path already
    gives, and the row is unchanged."""
    token, unit_id, self_id = await _ctx(client, "patchunit@example.com")
    created = await client.post(
        f"/families/{unit_id}/measurements",
        json={"member_id": self_id, "metric_type": "weight", "unit": "kg", "value": 80.0},
        headers=_auth(token),
    )
    mid = created.json()["id"]
    r = await client.patch(
        f"/families/{unit_id}/measurements/{mid}",
        json={"unit": "x" * 21},
        headers=_auth(token),
    )
    assert r.status_code == 422, r.text
    got = await client.get(
        f"/families/{unit_id}/measurements",
        params={"member_id": self_id, "metric_type": "weight"},
        headers=_auth(token),
    )
    assert got.json()[-1]["unit"] == "kg"


@pytest.mark.asyncio
async def test_absurd_offset_is_rejected_not_500(client):
    """With `limit`, `offset + limit` becomes the SQL LIMIT, so an out-of-range
    `offset` overflowed the DB layer and 500'd. It is a 4xx. The family needs a reading: an
    empty one short-circuits before any SQL, and offset alone is only a Python slice."""
    token, unit_id, self_id = await _ctx(client, "offset@example.com")
    created = await client.post(
        f"/families/{unit_id}/measurements",
        json={"member_id": self_id, "metric_type": "weight", "unit": "kg", "value": 80.0},
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    r = await client.get(
        f"/families/{unit_id}/measurements",
        params={"member_id": self_id, "limit": 10, "offset": 99999999999999999999},
        headers=_auth(token),
    )
    assert 400 <= r.status_code < 500, r.text


@pytest.mark.asyncio
async def test_blood_pressure_stores_two_values(client):
    token, unit_id, self_id = await _ctx(client, "bp@example.com")
    r = await client.post(
        f"/families/{unit_id}/measurements",
        json={
            "member_id": self_id,
            "metric_type": "blood_pressure",
            "unit": "mmHg",
            "value": 120,
            "value2": 80,
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["value"] == 120
    assert body["value2"] == 80


@pytest.mark.asyncio
async def test_logging_satisfies_measurement_reminder_without_completing_it(client, tick_reminders):
    """Measurement reminders are decoupled from logging: a reading never completes or
    spawns the event — it *satisfies* that day's reminder (suppressed from notifications),
    while the single recurring row rolls itself forward."""
    token, unit_id, self_id = await _ctx(client, "daily@example.com")
    # A daily weight reminder due today.
    ev = (
        await client.post(
            f"/families/{unit_id}/events",
            json={
                "member_id": self_id,
                "event_type": "measurement",
                "metric_type": "weight",
                "title": "Daily weigh-in",
                "scheduled_for": _date(0),
                "recurrence_interval": 1,
                "recurrence_unit": "day",
            },
            headers=_auth(token),
        )
    ).json()
    assert ev["metric_type"] == "weight"

    # Before any reading, the reminder surfaces as a due notification.
    await tick_reminders()
    notifs_before = (
        await client.get(f"/families/{unit_id}/notifications", headers=_auth(token))
    ).json()
    assert any(n.get("event_id") == ev["id"] for n in notifs_before)

    # Log a weight reading.
    await client.post(
        f"/families/{unit_id}/measurements",
        json={"member_id": self_id, "metric_type": "weight", "unit": "kg", "value": 79.0},
        headers=_auth(token),
    )

    # The event is NOT completed and NOT duplicated — it stays a single scheduled reminder.
    events = (
        await client.get(
            f"/families/{unit_id}/events",
            params={"member_id": self_id},
            headers=_auth(token),
        )
    ).json()
    assert [e["status"] for e in events] == ["scheduled"]

    # …but today's reminder is now satisfied by the reading, so it's suppressed.
    notifs_after = (
        await client.get(f"/families/{unit_id}/notifications", headers=_auth(token))
    ).json()
    assert not any(n.get("event_id") == ev["id"] for n in notifs_after)


@pytest.mark.asyncio
async def test_device_synced_reading_satisfies_measurement_reminder(client, tick_reminders):
    """Smart-scale flow: a measurement reminder ("step on the scale") is satisfied by a
    reading from ANY source — including a device/Health-Connect batch sync — so the user
    never has to manually input the measurement to clear the nudge."""
    token, unit_id, self_id = await _ctx(client, "scale@example.com")
    ev = (
        await client.post(
            f"/families/{unit_id}/events",
            json={
                "member_id": self_id,
                "event_type": "measurement",
                "metric_type": "weight",
                "title": "Step on the scale",
                "scheduled_for": _date(0),
                "recurrence_interval": 1,
                "recurrence_unit": "day",
            },
            headers=_auth(token),
        )
    ).json()

    # Due before any reading.
    await tick_reminders()
    before = (await client.get(f"/families/{unit_id}/notifications", headers=_auth(token))).json()
    assert any(n.get("event_id") == ev["id"] for n in before)

    # The smart scale auto-syncs a weight reading via the device batch endpoint — no manual log.
    r = await client.post(
        f"/families/{unit_id}/measurements/batch",
        json={
            "source": "device",
            "measurements": [{"member_id": self_id, "metric_type": "weight", "value": 78.4}],
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text

    # The reminder is now satisfied by the synced reading and drops out of notifications.
    after = (await client.get(f"/families/{unit_id}/notifications", headers=_auth(token))).json()
    assert not any(n.get("event_id") == ev["id"] for n in after)


@pytest.mark.asyncio
async def test_screen_time_batch_ingest_and_overwrite(client):
    """The Android UsageStats sync posts one screen_time reading per day (source=device,
    stamped at the day's midnight, overwrite=true) so re-syncing a day replaces its total
    rather than duplicating it. Guards the new MetricType end-to-end through the batch seam."""
    token, unit_id, self_id = await _ctx(client, "screentime@example.com")
    day = "2026-07-20T00:00:00+00:00"

    async def _post(minutes: float):
        return await client.post(
            f"/families/{unit_id}/measurements/batch",
            json={
                "source": "device",
                "measurements": [
                    {
                        "member_id": self_id,
                        "metric_type": "screen_time",
                        "value": minutes,
                        "unit": "min",
                        "measured_at": day,
                        "overwrite": True,
                    }
                ],
            },
            headers=_auth(token),
        )

    assert (await _post(300)).status_code == 201
    # Re-sync the same day with a higher total — overwrite replaces, no duplicate row.
    assert (await _post(420)).status_code == 201

    series = [
        m
        for m in (
            await client.get(
                f"/families/{unit_id}/measurements",
                # This historical fixture must not age out of the moving 90-day default.
                params={
                    "member_id": self_id,
                    "start": day,
                    "end": "2026-07-21T00:00:00Z",
                    "tz": "UTC",
                },
                headers=_auth(token),
            )
        ).json()
        if m["metric_type"] == "screen_time"
    ]
    assert len(series) == 1
    assert series[0]["value"] == 420
    assert series[0]["source"] == "device"


@pytest.mark.asyncio
async def test_delete_measurement(client):
    token, unit_id, self_id = await _ctx(client, "del@example.com")
    created = (
        await client.post(
            f"/families/{unit_id}/measurements",
            json={"member_id": self_id, "metric_type": "height", "unit": "cm", "value": 175},
            headers=_auth(token),
        )
    ).json()
    d = await client.delete(
        f"/families/{unit_id}/measurements/{created['id']}", headers=_auth(token)
    )
    assert d.status_code == 204
    series = (
        await client.get(
            f"/families/{unit_id}/measurements",
            params={"member_id": self_id},
            headers=_auth(token),
        )
    ).json()
    assert series == []


@pytest.mark.asyncio
async def test_future_measured_at_rejected(client):
    token, unit_id, self_id = await _ctx(client, "future@example.com")
    future = (datetime.datetime.now(tz=datetime.UTC) + datetime.timedelta(days=2)).isoformat()
    r = await client.post(
        f"/families/{unit_id}/measurements",
        json={
            "member_id": self_id,
            "metric_type": "weight",
            "unit": "kg",
            "value": 80,
            "measured_at": future,
        },
        headers=_auth(token),
    )
    assert r.status_code == 422, r.text
    assert "future" in r.text.lower()

    # A reading "now" (no measured_at) still works.
    ok = await client.post(
        f"/families/{unit_id}/measurements",
        json={"member_id": self_id, "metric_type": "weight", "unit": "kg", "value": 80},
        headers=_auth(token),
    )
    assert ok.status_code == 201, ok.text


@pytest.mark.asyncio
async def test_future_measured_at_skipped_in_batch(client):
    """A future reading (device clock skew) is SKIPPED, not a 422 for the whole sync — one
    odd row must never block a device batch. The valid readings still import."""
    token, unit_id, self_id = await _ctx(client, "futurebatch@example.com")
    future = (datetime.datetime.now(tz=datetime.UTC) + datetime.timedelta(hours=6)).isoformat()
    r = await client.post(
        f"/families/{unit_id}/measurements/batch",
        json={
            "source": "device",
            "measurements": [
                {"member_id": self_id, "metric_type": "steps", "value": 5000},
                {
                    "member_id": self_id,
                    "metric_type": "steps",
                    "value": 6000,
                    "measured_at": future,
                },
            ],
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    created = r.json()
    # Only the valid reading imported; the future one was skipped.
    assert [m["value"] for m in created] == [5000]


@pytest.mark.asyncio
async def test_waist_and_hip_metrics_round_trip(client):
    """Waist + hip circumference (the inputs to the BMI-alternative shape indices —
    waist-to-height, waist-to-hip, Body Roundness Index) are first-class metrics that
    log and read back like any other. `hip` is a new varchar enum value (no migration)."""
    token, unit_id, self_id = await _ctx(client, "shape@example.com")
    for metric, value in (("waist", 82.0), ("hip", 98.0), ("height", 175.0), ("weight", 70.0)):
        r = await client.post(
            f"/families/{unit_id}/measurements",
            json={
                "member_id": self_id,
                "metric_type": metric,
                "unit": "kg" if metric == "weight" else "cm",
                "value": value,
            },
            headers=_auth(token),
        )
        assert r.status_code == 201, r.text

    hips = (
        await client.get(
            f"/families/{unit_id}/measurements",
            params={"member_id": self_id, "metric_type": "hip"},
            headers=_auth(token),
        )
    ).json()
    assert [m["value"] for m in hips] == [98.0]


@pytest.mark.asyncio
async def test_source_app_provenance_round_trips(client):
    """Per-reading origin app (source_app) — the sub-provider under an integration (e.g. which
    Health Connect writer recorded a step count). It rides the single-log AND batch ingest and
    is returned on GET, so clients can show "integration · sub-provider". Manual readings leave
    it null."""
    token, unit_id, self_id = await _ctx(client, "provenance@example.com")

    # Single log carries source_app.
    r = await client.post(
        f"/families/{unit_id}/measurements",
        json={
            "member_id": self_id,
            "metric_type": "heart_rate",
            "unit": "bpm",
            "value": 61,
            "source": "health_app",
            "source_app": "Fitbit",
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    assert r.json()["source_app"] == "Fitbit"

    # Batch ingest honours a per-item source_app; a manual item stays null.
    rb = await client.post(
        f"/families/{unit_id}/measurements/batch",
        json={
            "source": "health_app",
            "measurements": [
                {
                    "member_id": self_id,
                    "metric_type": "heart_rate",
                    "unit": "bpm",
                    "value": 62,
                    "source_app": "Samsung Health",
                },
                {"member_id": self_id, "metric_type": "heart_rate", "unit": "bpm", "value": 63},
            ],
        },
        headers=_auth(token),
    )
    assert rb.status_code == 201, rb.text

    hr = (
        await client.get(
            f"/families/{unit_id}/measurements",
            params={"member_id": self_id, "metric_type": "heart_rate"},
            headers=_auth(token),
        )
    ).json()
    apps = {m["value"]: m["source_app"] for m in hr}
    assert apps == {61.0: "Fitbit", 62.0: "Samsung Health", 63.0: None}


@pytest.mark.asyncio
async def test_mirrored_create_publishes_once_per_family(client, monkeypatch):
    """A reading that mirrors into the person's other unit tells EACH unit once. The writing
    unit already got its own publish, so the mirror fan-out must skip it — a second echo to
    the same family is a second refetch on every open view there."""
    published: list[tuple[str, str]] = []

    async def record(_redis, family_id, resource):
        published.append((str(family_id), resource))

    monkeypatch.setattr("app.api.measurement.publish_change", record)

    token, unit_id, self_id = await _ctx(client, "mirror-publish@example.com")
    # Logged BEFORE the second unit exists, so profile-sync has one reading to backfill.
    r = await client.post(
        f"/families/{unit_id}/measurements",
        json={"member_id": self_id, "metric_type": "heart_rate", "unit": "bpm", "value": 60},
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    second = await legacy_create_unit(
        client,
        "/units",
        json={"name": "Second", "password": "correct horse battery staple"},
        headers=_auth(token),
    )
    assert second.status_code == 201, second.text
    second_id = second.json()["id"]

    published.clear()
    r = await client.post(
        f"/families/{unit_id}/measurements",
        json={"member_id": self_id, "metric_type": "heart_rate", "unit": "bpm", "value": 61},
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    assert published.count((unit_id, "measurements")) == 1
    assert published.count((second_id, "measurements")) == 1

    published.clear()
    r = await client.post(
        f"/families/{unit_id}/measurements/batch",
        json={
            "measurements": [
                {"member_id": self_id, "metric_type": "heart_rate", "unit": "bpm", "value": 62}
            ],
            "source": "device",
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    assert published.count((unit_id, "measurements")) == 1
    assert published.count((second_id, "measurements")) == 1

    # Both file-import paths fan out the same way.
    published.clear()
    r = await client.post(
        f"/families/{unit_id}/measurements/import",
        headers=_auth(token),
        data={"member_id": self_id, "fmt": "csv"},
        files={"file": ("a.csv", b"metric,value,unit,date\nheart rate,63,bpm,2024-03-01\n")},
    )
    assert r.status_code == 201, r.text
    assert published.count((unit_id, "measurements")) == 1
    assert published.count((second_id, "measurements")) == 1

    r = await client.post(
        f"/families/{unit_id}/measurements/import/preview",
        headers=_auth(token),
        data={"member_id": self_id, "format": "csv"},
        files={"file": ("b.csv", b"metric,value,unit,date\nheart rate,64,bpm,2024-03-02\n")},
    )
    assert r.status_code == 201, r.text
    published.clear()
    r = await client.post(
        f"/families/{unit_id}/measurements/import/{r.json()['run_id']}/commit",
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    assert published.count((unit_id, "measurements")) == 1
    assert published.count((second_id, "measurements")) == 1

    # profile-sync publishes ONLY through the fan-out, and its backfill can write into the
    # calling unit too — so there it must still reach both.
    published.clear()
    r = await client.post(f"/families/{unit_id}/profile-sync", headers=_auth(token))
    assert r.status_code == 200, r.text
    assert r.json()["mirrored"] >= 1
    assert published.count((unit_id, "measurements")) == 1
    assert published.count((second_id, "measurements")) == 1


@pytest.mark.asyncio
async def test_list_uses_exact_account_window(client, window_case):
    c = window_case
    params = {"member_id": c["member"], "start": c["date"], "end": c["date"], "tz": c["tz"]}
    r = await client.get(
        f"/families/{c['family']}/measurements", params=params, headers=_auth(c["token"])
    )
    assert r.status_code == 200, r.text
    assert [as_utc(x["measured_at"]) for x in r.json()] == c["expected"]
    assert r.headers["x-measurement-time-zone"] == c["tz"]
    assert r.headers["x-measurement-time-zone-source"] == "explicit"
    params.update(
        start=c["start"].astimezone(ZoneInfo(c["tz"])).isoformat(),
        end=c["end"].astimezone(ZoneInfo(c["tz"])).isoformat(),
    )
    r2 = await client.get(
        f"/families/{c['family']}/measurements", params=params, headers=_auth(c["token"])
    )
    assert r2.status_code == 200, r2.text
    assert [x["id"] for x in r2.json()] == [x["id"] for x in r.json()]
    params.update(limit=2, offset=1)
    page = await client.get(
        f"/families/{c['family']}/measurements", params=params, headers=_auth(c["token"])
    )
    assert page.status_code == 200, page.text
    assert [as_utc(x["measured_at"]) for x in page.json()] == c["expected"][-3:-1]


@pytest.mark.asyncio
async def test_outliers_use_the_same_window(client, window_case):
    c = window_case
    r = await client.get(
        f"/families/{c['family']}/measurements/outliers",
        params={"member_id": c["member"], "start": c["date"], "end": c["date"], "tz": c["tz"]},
        headers=_auth(c["token"]),
    )
    assert r.status_code == 200, r.text
    assert sorted(as_utc(x["measured_at"]) for x in r.json()) == [
        c["start"],
        c["end"] - datetime.timedelta(microseconds=1),
    ]
    assert r.headers["x-measurement-time-zone"] == c["tz"]


@pytest.mark.asyncio
@pytest.mark.parametrize("newest_in_window,offset", [(1, 0), (2, 1)])
async def test_chunk_window_pagination_matches_full_slice(client, newest_in_window, offset):
    c = await seed_chunk_pagination_case(client, newest_in_window)
    params = dict(member_id=c["member"], start=c["date"], end=c["date"], tz=c["tz"])
    path = f"/families/{c['family']}/measurements"
    full = await client.get(path, params=params, headers=_auth(c["token"]))
    assert full.status_code == 200, full.text
    assert [as_utc(x["measured_at"]) for x in full.json()] == c["expected"]
    assert len(full.json()) == 25 + newest_in_window

    page = await client.get(
        path, params={**params, "limit": 2, "offset": offset}, headers=_auth(c["token"])
    )
    assert page.status_code == 200, page.text
    assert len(page.json()) == 2
    expected = full.json()[len(full.json()) - offset - 2 : len(full.json()) - offset]
    # Both pages cross the UTC-day chunk boundary, including the positive offset.
    assert as_utc(expected[0]["measured_at"]).date() < as_utc(expected[1]["measured_at"]).date()
    assert page.json() == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["", "/summary", "/outliers", "/export.csv"])
@pytest.mark.parametrize(
    "params",
    [
        {"start": "2026-10-16T03:21:45.987654"},
        {"tz": "Private/Unsubmitted-Zone-987654"},
        {"start": "2026-10-19T03:21:45.987654Z", "end": "2026-10-13T09:12:34.123456Z"},
    ],
    ids=["naive-start", "invalid-zone", "reversed-bounds"],
)
async def test_window_refusal_never_echoes_input(client, caplog, endpoint, params):
    import logging

    token, family, _ = await _ctx(client, "window-safe-refusal@example.com")
    caplog.clear()
    # Capture application logs down to DEBUG; httpx's test-client request trace
    # is outside the server and includes the URL by design.
    with caplog.at_level(logging.DEBUG, logger="app"):
        response = await client.get(
            f"/families/{family}/measurements{endpoint}", params=params, headers=_auth(token)
        )
    assert response.status_code == 422, response.text
    assert response.json() == {
        "detail": {
            "code": "measurement_window_invalid",
            "message": "Choose valid measurement dates and a time zone.",
        }
    }
    for raw in params.values():
        assert raw not in response.text
        assert raw not in caplog.text
        assert all(raw not in str(record.__dict__) for record in caplog.records)


@pytest.mark.asyncio
@pytest.mark.parametrize("native", ["android", "ios"])
@pytest.mark.parametrize("endpoint", ["", "/summary", "/outliers", "/export.csv"])
async def test_installed_native_naive_query_is_typed_422(client, native, endpoint):
    # MeasurementsScreen.kt:185–191 and MeasurementsScreen.swift:241–247 construct
    # start = civil date + "T00:00:00", end = civil date + "T23:59:59".
    # Their picker request (MeasurementsRead.kt:115 / MeasurementsScreen.swift:624):
    # member_id, start=fetchStartIso, end=endIso, max_points=1000; no tz/offset.
    query = "start=2026-10-16T00:00:00&end=2026-10-16T23:59:59&max_points=1000"
    token, family, member = await _ctx(
        client, f"window-{native}-{endpoint.replace('/', '')}@example.com"
    )
    r = await client.get(
        f"/families/{family}/measurements{endpoint}?member_id={member}&{query}",
        headers=_auth(token),
    )
    assert r.status_code == 422, r.text
    assert r.json() == {
        "detail": {
            "code": "measurement_window_invalid",
            "message": "Choose valid measurement dates and a time zone.",
        }
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "endpoint,extra,days",
    [
        ("", {}, 90),
        ("", {"tz": "Asia/Kathmandu"}, 90),
        ("", {"max_points": 1000, "offset": 0}, 90),
        ("", {"limit": 1}, None),
        ("/outliers", {}, "configured"),
        ("/outliers", {"tz": "Asia/Kathmandu"}, "configured"),
        ("/summary", {}, 90),
        ("/summary", {"tz": "Asia/Kathmandu"}, 90),
        ("/export.csv", {}, None),
        ("/export.csv", {"tz": "Asia/Kathmandu"}, None),
    ],
)
async def test_default_windows_are_preserved(client, monkeypatch, endpoint, extra, days):
    import io
    from types import SimpleNamespace

    import app.api.measurement as api
    from app.config import get_settings

    token, family, _ = await _ctx(client, "window-default@example.com")
    now = datetime.datetime(2026, 10, 17, 12, 0, tzinfo=datetime.UTC)

    class Clock(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr(
        api,
        "datetime",
        SimpleNamespace(datetime=Clock, UTC=datetime.UTC, timedelta=datetime.timedelta),
    )
    seen = []

    async def read(*args, **kwargs):
        # The summary service takes its interval as one MeasurementWindow.
        window = kwargs.get("window")
        if window is not None:
            seen.append((window.start, window.end_exclusive))
        else:
            seen.append((kwargs["start"], kwargs["end"]))
        return io.BytesIO(b"measured_at\n") if endpoint == "/export.csv" else []

    target = (
        "build_measurements_csv"
        if endpoint == "/export.csv"
        else "summarise_series"
        if endpoint == "/summary"
        else "list_measurements"
    )
    monkeypatch.setattr(api, target, read)
    headers = _auth(token)
    if endpoint == "/export.csv":  # a bulk download needs recent auth
        from tests.recent_auth_cases import proof_headers

        headers = await proof_headers(client, headers, family)
    r = await client.get(
        f"/families/{family}/measurements{endpoint}", params=extra, headers=headers
    )
    assert r.status_code == 200, r.text
    count = get_settings().rollup_default_window_days if days == "configured" else days
    assert seen == [(now - datetime.timedelta(days=count) if count is not None else None, None)]
    assert r.headers["x-measurement-time-zone"] == extra.get("tz", "UTC")


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["", "/summary", "/outliers", "/export.csv"])
@pytest.mark.parametrize(
    "params",
    [
        {"tz": "Not/AZone"},
        {"start": "2026-02-30"},
        {"start": ""},
        {"start": "2026-10-17", "end": "2026-10-15"},
        {"end": "9999-12-31"},
    ],
)
async def test_invalid_window_precedes_reads_on_empty_family(client, monkeypatch, endpoint, params):
    import app.api.measurement as api

    token, family, _ = await _ctx(client, "window-invalid@example.com")

    async def unexpected_read(*args, **kwargs):
        raise AssertionError("Invalid windows must be refused before reading or decrypting")

    for name in ("list_measurements", "summarise_series", "build_measurements_csv"):
        monkeypatch.setattr(api, name, unexpected_read)
    r = await client.get(
        f"/families/{family}/measurements{endpoint}", params=params, headers=_auth(token)
    )
    assert r.status_code == 422, r.text
    assert r.json() == {
        "detail": {
            "code": "measurement_window_invalid",
            "message": "Choose valid measurement dates and a time zone.",
        }
    }


@pytest.mark.asyncio
async def test_equal_and_future_windows_are_empty_not_invalid(client):
    token, family, _ = await _ctx(client, "window-empty@example.com")
    for params in (
        {"start": "2026-10-16T00:00:00Z", "end": "2026-10-16T00:00:00Z"},
        {"start": "2030-01-01", "end": "2030-01-01", "tz": "Asia/Kathmandu"},
    ):
        r = await client.get(
            f"/families/{family}/measurements", params=params, headers=_auth(token)
        )
        assert r.status_code == 200 and r.json() == []
        assert r.headers["x-measurement-time-zone"] == params.get("tz", "UTC")
