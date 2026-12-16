"""Measurement chunk compaction — the regression suite.

Runs the compactor service directly against the SQLite test harness (the cron is a
thin gated loop over ``compact_family``). Concurrency/locking semantics are
Postgres-only (advisory locks and FOR UPDATE are dialect-guarded no-ops here);
what this suite pins is the data contract: packing is lossless, reads are
store-agnostic, mutations keep working, rollups stay truthful, and the scope
rules (mirrors, notes, manual, demo, small groups) hold.
"""

from __future__ import annotations

import datetime
import os
import uuid

import pytest
from sqlalchemy import func, select

from tests.account_acceptance import valid_acceptance
from tests.quota_cases import legacy_create_unit
from tests.recent_auth_cases import proof_headers

UTC = datetime.UTC
ALL_TIME = "1900-01-01T00:00:00Z"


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


def _day(offset_days: int) -> datetime.date:
    return datetime.datetime.now(tz=UTC).date() - datetime.timedelta(days=offset_days)


def _at(day: datetime.date, hour: int, minute: int = 0) -> str:
    return f"{day.isoformat()}T{hour:02d}:{minute:02d}:00Z"


async def _seed_device_days(
    client, token, unit_id, member_id, *, days: list[datetime.date], per_day: int = 30
) -> int:
    """Batch-ingest dense device glucose readings (the compaction target shape)."""
    readings = []
    for day in days:
        for i in range(per_day):
            readings.append(
                {
                    "member_id": member_id,
                    "metric_type": "blood_glucose",
                    "unit": "mmol/L",
                    "value": 5.0 + (i % 7) * 0.3,
                    "measured_at": _at(day, 6 + i // 12, (i * 5) % 60),
                }
            )
    r = await client.post(
        f"/families/{unit_id}/measurements/batch",
        json={"source": "device", "measurements": readings},
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    return len(readings)


async def _compact(unit_id: str, *, mode: str = "on"):
    """Run the compactor the way the cron does, with `now` pushed past the 24h
    settle window so just-seeded rows qualify."""
    import app.db as _db
    from app.services.measurement_compaction import compact_family

    now = datetime.datetime.now(tz=UTC) + datetime.timedelta(hours=25)
    async with _db.SessionLocal() as session:
        return await compact_family(session, uuid.UUID(unit_id), mode=mode, now=now)


@pytest.mark.asyncio
async def test_compaction_and_chunk_mutations_keep_per_sample_unit_provenance(client):
    from app import db
    from app.models.measurement import Measurement, MeasurementChunk
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal
    from app.services.measurement import _chunk_samples, extract_chunk_reading, rewrite_chunk

    token, family, member = await _ctx(client, "compact-unit-provenance@example.com")
    day = _day(120)
    for hour, unit in ((6, "lbs"), (7, "lb")):
        response = await client.post(
            f"/families/{family}/measurements/batch",
            headers=_auth(token),
            json={
                "source": "device",
                "measurements": [
                    {
                        "member_id": member,
                        "metric_type": "weight",
                        "value": 100,
                        "unit": unit,
                        "measured_at": _at(day, hour, i),
                    }
                    for i in range(30)
                ],
            },
        )
        assert response.status_code == 201 and len(response.json()) == 30
    async with db.SessionLocal() as session:
        rows = list(
            await session.scalars(
                select(Measurement)
                .where(Measurement.family_id == uuid.UUID(family))
                .order_by(Measurement.measured_at)
            )
        )
        for row, provenance in zip(rows, (None, "clinical prose", "x" * 257), strict=False):
            row.original_unit = provenance
        await session.commit()
    assert (await _compact(family)).rows_packed == 60
    fid = uuid.UUID(family)
    async with db.SessionLocal() as session:
        chunks = list(
            await session.scalars(select(MeasurementChunk).where(MeasurementChunk.family_id == fid))
        )
        assert [(c.unit, c.original_unit, c.count) for c in chunks] == [("lb", None, 60)]
        chunk = chunks[0]
        await session.refresh(chunk, ["payload_ciphertext"])
        async with open_family_cipher(
            session, fid, Principal.worker("test"), reason="provenance"
        ) as cipher:
            samples = _chunk_samples(cipher, chunk)
            assert [s.original_unit for s in samples] == [None] * 3 + ["lbs"] * 27 + ["lb"] * 30
            rewritten = await rewrite_chunk(
                session, cipher=cipher, chunk=chunk, samples=samples[1:]
            )
            assert rewritten.unit == "lb" and rewritten.original_unit is None
            assert _chunk_samples(cipher, rewritten) == samples[1:]
        await session.flush()
        row, _ = await extract_chunk_reading(
            session,
            family_id=fid,
            chunk=rewritten,
            index=0,
            updates={"notes": "retained"},
            principal=Principal.worker("test"),
        )
        assert row.unit == "lb" and row.original_unit is None
        await session.commit()
        assert (
            len(
                list(await session.scalars(select(Measurement).where(Measurement.family_id == fid)))
            )
            == 1
        )


async def _fetch_all(client, token, unit_id, member_id, **params):
    r = await client.get(
        f"/families/{unit_id}/measurements",
        params={"member_id": member_id, "start": ALL_TIME, **params},
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    return r.json()


def _norm_ts(iso: str) -> datetime.datetime:
    dt = datetime.datetime.fromisoformat(iso)
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _shape(readings: list[dict]) -> list[tuple]:
    """The store-agnostic reading identity (ids deliberately excluded — they change).
    Sorted with a total order: equal-timestamp readings of DIFFERENT series have no
    defined relative order (pre-compaction it was SQL insertion order, post it's
    synthetic-id order), so comparisons must not depend on tie order."""
    rows = [
        (_norm_ts(m["measured_at"]), m["value"], m["value2"], m["unit"], m["source"])
        for m in readings
    ]
    return sorted(rows, key=lambda t: (t[0], str(t[1:])))


def _assert_time_ordered(readings: list[dict]) -> None:
    ts = [_norm_ts(m["measured_at"]) for m in readings]
    assert ts == sorted(ts)


async def _counts(unit_id: str) -> tuple[int, int]:
    """(raw measurement rows, chunk rows) for a family."""
    import app.db as _db
    from app.models.measurement import Measurement, MeasurementChunk

    async with _db.SessionLocal() as s:
        rows = (
            await s.execute(
                select(func.count())
                .select_from(Measurement)
                .where(Measurement.family_id == uuid.UUID(unit_id))
            )
        ).scalar()
        chunks = (
            await s.execute(
                select(func.count())
                .select_from(MeasurementChunk)
                .where(MeasurementChunk.family_id == uuid.UUID(unit_id))
            )
        ).scalar()
    return int(rows or 0), int(chunks or 0)


@pytest.mark.asyncio
async def test_compaction_is_lossless_and_read_equivalent(client):
    """The merged read over {compacted} equals the read over {rows-only}."""
    token, unit_id, self_id = await _ctx(client, "pack@example.com")
    days = [_day(120), _day(119), _day(118)]
    seeded = await _seed_device_days(client, token, unit_id, self_id, days=days)

    before = await _fetch_all(client, token, unit_id, self_id)
    assert len(before) == seeded

    stats = await _compact(unit_id)
    assert stats.rows_packed == seeded
    assert stats.chunks_written == 3  # one per UTC day
    assert stats.verify_failures == 0

    rows, chunks = await _counts(unit_id)
    assert rows == 0 and chunks == 3

    after = await _fetch_all(client, token, unit_id, self_id)
    assert _shape(after) == _shape(before)
    # Synthetic ids are UUID-shaped and unique.
    ids = [m["id"] for m in after]
    assert len(set(ids)) == len(ids)
    for i in ids:
        uuid.UUID(i)


@pytest.mark.asyncio
async def test_compaction_is_idempotent_and_coalesces_late_rows(client):
    """Re-running changes nothing; a late back-dated row lands as a row,
    reads merged, then coalesces into the existing chunk on the next run."""
    token, unit_id, self_id = await _ctx(client, "coalesce@example.com")
    day = _day(110)
    await _seed_device_days(client, token, unit_id, self_id, days=[day])
    await _compact(unit_id)
    _, chunks_first = await _counts(unit_id)
    assert chunks_first == 1

    again = await _compact(unit_id)
    assert again.chunks_written == 0 and again.rows_packed == 0
    assert (await _counts(unit_id))[1] == 1

    # Late arrival into the already-chunked day (a designed-for flow).
    r = await client.post(
        f"/families/{unit_id}/measurements/batch",
        json={
            "source": "device",
            "measurements": [
                {
                    "member_id": self_id,
                    "metric_type": "blood_glucose",
                    "unit": "mmol/L",
                    "value": 9.9,
                    "measured_at": _at(day, 23, 30),
                }
            ],
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    merged = await _fetch_all(client, token, unit_id, self_id)
    assert len(merged) == 31
    assert any(m["value"] == 9.9 for m in merged)

    final = await _compact(unit_id)
    assert final.coalesced == 1  # old chunk merged with the late row
    rows, chunks = await _counts(unit_id)
    assert rows == 0 and chunks == 1
    merged_after = await _fetch_all(client, token, unit_id, self_id)
    assert _shape(merged_after) == _shape(merged)


@pytest.mark.asyncio
async def test_same_instant_rows_from_two_sources_are_both_visible(client):
    token, unit_id, self_id = await _ctx(client, "raw-source-overlay@example.com")

    async def source(label: str, external_id: str) -> str:
        response = await client.post(
            f"/families/{unit_id}/health-sources",
            headers=_auth(token),
            json={
                "member_id": self_id,
                "kind": "device",
                "label": label,
                "external_id": external_id,
            },
        )
        assert response.status_code == 201, response.text
        return response.json()["id"]

    at = _at(_day(10), 8)
    for source_id, value in [
        (await source("Polar", "raw-polar"), 60),
        (await source("Other", "raw-other"), 61),
    ]:
        response = await client.post(
            f"/families/{unit_id}/measurements/batch",
            headers=_auth(token),
            json={
                "source_id": source_id,
                "measurements": [
                    {
                        "member_id": self_id,
                        "metric_type": "heart_rate",
                        "unit": "bpm",
                        "value": value,
                        "measured_at": at,
                        "source_app": "Polar",
                    }
                ],
            },
        )
        assert response.status_code == 201, response.text

    visible = await _fetch_all(client, token, unit_id, self_id)
    assert len(visible) == 2
    assert sorted(row["value"] for row in visible) == [60, 61]
    daily = (
        await client.get(
            f"/families/{unit_id}/measurements/daily",
            params={"member_id": self_id, "metric_type": "heart_rate"},
            headers=_auth(token),
        )
    ).json()["days"]
    assert daily[0]["count"] == 2


@pytest.mark.asyncio
async def test_row_chunk_overlay_preserves_distinct_source_unit_and_app_identities(client):
    token, unit_id, self_id = await _ctx(client, "overlay-provenance@example.com")
    day = _day(111)

    async def source(label: str, external_id: str) -> str:
        response = await client.post(
            f"/families/{unit_id}/health-sources",
            headers=_auth(token),
            json={
                "member_id": self_id,
                "kind": "device",
                "label": label,
                "external_id": external_id,
            },
        )
        assert response.status_code == 201, response.text
        return response.json()["id"]

    polar = await source("Polar", "polar")
    other = await source("Other", "other")
    timestamps = [_at(day, 6 + i // 12, (i * 5) % 60) for i in range(24)]
    packed = await client.post(
        f"/families/{unit_id}/measurements/batch",
        headers=_auth(token),
        json={
            "source_id": polar,
            "measurements": [
                {
                    "member_id": self_id,
                    "metric_type": "weight",
                    "unit": "kg",
                    "value": 60 + i,
                    "measured_at": at,
                    "source_app": "Polar",
                }
                for i, at in enumerate(timestamps)
            ],
        },
    )
    assert packed.status_code == 201, packed.text
    stats = await _compact(unit_id)
    assert stats.rows_packed == 24 and stats.chunks_written == 1

    variants = [
        (other, "kg", "Polar", 101),
        (polar, "kg", "Other app", 102),
        (polar, "lb", "Polar", 103),
    ]
    for source_id, unit, source_app, base_value in variants:
        response = await client.post(
            f"/families/{unit_id}/measurements/batch",
            headers=_auth(token),
            json={
                "source_id": source_id,
                "measurements": [
                    {
                        "member_id": self_id,
                        "metric_type": "weight",
                        "unit": unit,
                        "value": base_value + i,
                        "measured_at": at,
                        "source_app": source_app,
                    }
                    for i, at in enumerate(timestamps)
                ],
            },
        )
        assert response.status_code == 201, response.text

    visible = await _fetch_all(client, token, unit_id, self_id)
    assert len(visible) == 96
    at_first = [
        row["value"] for row in visible if _norm_ts(row["measured_at"]) == _norm_ts(timestamps[0])
    ]
    assert sorted(at_first) == [60, 101, 102, 103]
    daily = (
        await client.get(
            f"/families/{unit_id}/measurements/daily",
            params={"member_id": self_id, "metric_type": "weight"},
            headers=_auth(token),
        )
    ).json()["days"]
    assert daily[0]["count"] == 96

    before_second_compaction = _shape(visible)
    second = await _compact(unit_id)
    assert second.rows_packed == 72 and second.chunks_written == 3
    assert await _counts(unit_id) == (0, 4)
    after_second_compaction = await _fetch_all(client, token, unit_id, self_id)
    assert _shape(after_second_compaction) == before_second_compaction
    daily_after = (
        await client.get(
            f"/families/{unit_id}/measurements/daily",
            params={"member_id": self_id, "metric_type": "weight"},
            headers=_auth(token),
        )
    ).json()["days"]
    assert daily_after[0]["count"] == 96


@pytest.mark.asyncio
async def test_rollup_v3_discovers_and_fully_rebuilds_chunk_only_history(client):
    from sqlalchemy import delete

    import app.db as _db
    from app.models.measurement import MeasurementDailyRollup, MeasurementRollupState
    from app.security.principal import Principal
    from app.services.measurement import (
        ROLLUP_PAYLOAD_VERSION,
        backfill_rollups,
        families_needing_rollups,
    )

    token, unit_id, self_id = await _ctx(client, "chunk-rollup-v3@example.com")
    day = _day(112)
    await _seed_device_days(client, token, unit_id, self_id, days=[day])
    await _compact(unit_id)
    assert await _counts(unit_id) == (0, 1)

    family_id = uuid.UUID(unit_id)
    async with _db.SessionLocal() as session:
        state = (
            await session.execute(
                select(MeasurementRollupState).where(MeasurementRollupState.family_id == family_id)
            )
        ).scalar_one()
        state.version = ROLLUP_PAYLOAD_VERSION - 1
        state.built_through = None
        await session.execute(
            delete(MeasurementDailyRollup).where(MeasurementDailyRollup.family_id == family_id)
        )
        await session.commit()

    async with _db.SessionLocal() as session:
        pending = await families_needing_rollups(session)
    assert pending.count(family_id) == 1
    stale = await client.get(
        f"/families/{unit_id}/measurements/daily",
        params={"member_id": self_id, "metric_type": "blood_glucose"},
        headers=_auth(token),
    )
    assert stale.status_code == 200
    assert stale.json()["coverage"]["complete"] is False

    # A family in both storage forms remains one queue entry.
    late = await client.post(
        f"/families/{unit_id}/measurements",
        json={
            "member_id": self_id,
            "metric_type": "blood_glucose",
            "unit": "mmol/L",
            "value": 6.1,
            "measured_at": _at(day, 23, 59),
        },
        headers=_auth(token),
    )
    assert late.status_code == 201, late.text
    async with _db.SessionLocal() as session:
        assert (await families_needing_rollups(session)).count(family_id) == 1

    missing_token, missing_unit_id, missing_self_id = await _ctx(
        client, "chunk-rollup-missing-state@example.com"
    )
    await _seed_device_days(
        client,
        missing_token,
        missing_unit_id,
        missing_self_id,
        days=[_day(113)],
    )
    await _compact(missing_unit_id)
    missing_family_id = uuid.UUID(missing_unit_id)
    assert await _counts(missing_unit_id) == (0, 1)
    async with _db.SessionLocal() as session:
        await session.execute(
            delete(MeasurementRollupState).where(
                MeasurementRollupState.family_id == missing_family_id
            )
        )
        await session.commit()
    async with _db.SessionLocal() as session:
        assert missing_family_id in await families_needing_rollups(session)

    async with _db.SessionLocal() as session:
        rebuilt = await backfill_rollups(session, family_id, Principal.worker("test"))
    assert rebuilt == 1

    response = await client.get(
        f"/families/{unit_id}/measurements/daily",
        params={"member_id": self_id, "metric_type": "blood_glucose"},
        headers=_auth(token),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["coverage"]["complete"] is True
    assert body["coverage"]["version"] == ROLLUP_PAYLOAD_VERSION
    assert body["coverage"]["built_through"] == day.isoformat()
    assert body["days"][0]["count"] == 31
    expected_total = sum(5.0 + (i % 7) * 0.3 for i in range(30)) + 6.1
    assert body["days"][0]["total"] == pytest.approx(expected_total)

    async with _db.SessionLocal() as session:
        assert family_id not in await families_needing_rollups(session)


@pytest.mark.asyncio
async def test_rollup_discovery_keeps_raw_fallback_when_chunks_table_is_unavailable(
    client, monkeypatch
):
    import app.db as _db
    from app.models.measurement import MeasurementRollupState
    from app.services import measurement as measurement_service

    token, unit_id, self_id = await _ctx(client, "raw-rollup-fallback@example.com")
    day = _day(10)
    response = await client.post(
        f"/families/{unit_id}/measurements/batch",
        json={
            "source": "device",
            "measurements": [
                {
                    "member_id": self_id,
                    "metric_type": "heart_rate",
                    "unit": "bpm",
                    "value": 70,
                    "measured_at": _at(day, 8),
                }
            ],
        },
        headers=_auth(token),
    )
    assert response.status_code == 201, response.text

    family_id = uuid.UUID(unit_id)
    async with _db.SessionLocal() as session:
        state = (
            await session.execute(
                select(MeasurementRollupState).where(MeasurementRollupState.family_id == family_id)
            )
        ).scalar_one()
        state.version = measurement_service.ROLLUP_PAYLOAD_VERSION - 1
        await session.commit()

    async def no_chunks(_session):
        return False

    monkeypatch.setattr(measurement_service, "_chunks_available", no_chunks)
    async with _db.SessionLocal() as session:
        pending = await measurement_service.families_needing_rollups(session)
    assert pending.count(family_id) == 1


@pytest.mark.asyncio
async def test_shadow_mode_packs_nothing_but_commits_audit(client):
    """Shadow runs the full pipeline, writes no data, and the key_unwrap +
    measurement_compact audit rows survive the group rollbacks."""
    import app.db as _db
    from app.models.audit import AuditAction, AuditLog

    token, unit_id, self_id = await _ctx(client, "shadow@example.com")
    seeded = await _seed_device_days(client, token, unit_id, self_id, days=[_day(105)])

    stats = await _compact(unit_id, mode="shadow")
    assert stats.rows_packed == seeded and stats.chunks_written == 1

    rows, chunks = await _counts(unit_id)
    assert rows == seeded and chunks == 0  # nothing written

    async with _db.SessionLocal() as s:
        compact_rows = list(
            (
                await s.execute(
                    select(AuditLog).where(
                        AuditLog.family_id == uuid.UUID(unit_id),
                        AuditLog.action == AuditAction.measurement_compact,
                    )
                )
            ).scalars()
        )
        unwraps = list(
            (
                await s.execute(
                    select(AuditLog).where(
                        AuditLog.family_id == uuid.UUID(unit_id),
                        AuditLog.action == AuditAction.key_unwrap,
                        AuditLog.actor_id == "measurement-compaction",
                    )
                )
            ).scalars()
        )
    assert len(compact_rows) == 1 and compact_rows[0].reason == "Action recorded."
    assert len(unwraps) == 1  # committed BEFORE the rolled-back groups


@pytest.mark.asyncio
async def test_small_groups_and_manual_and_noted_rows_never_pack(client):
    token, unit_id, self_id = await _ctx(client, "scope@example.com")
    day = _day(100)
    # 5 device readings — under MIN_READINGS_PER_CHUNK.
    for i in range(5):
        r = await client.post(
            f"/families/{unit_id}/measurements",
            json={
                "member_id": self_id,
                "metric_type": "heart_rate",
                "unit": "bpm",
                "value": 60 + i,
                "measured_at": _at(day, 8 + i),
                "source": "device",
            },
            headers=_auth(token),
        )
        assert r.status_code == 201, r.text
    # A manual reading and a NOTED device reading inside a big packable group.
    await _seed_device_days(client, token, unit_id, self_id, days=[day])
    manual = await client.post(
        f"/families/{unit_id}/measurements",
        json={
            "member_id": self_id,
            "metric_type": "blood_glucose",
            "unit": "mmol/L",
            "value": 4.2,
            "measured_at": _at(day, 22),
        },
        headers=_auth(token),
    )
    assert manual.status_code == 201
    noted = await client.post(
        f"/families/{unit_id}/measurements",
        json={
            "member_id": self_id,
            "metric_type": "blood_glucose",
            "unit": "mmol/L",
            "value": 3.1,
            "measured_at": _at(day, 23),
            "notes": "felt dizzy",
            "source": "device",
        },
        headers=_auth(token),
    )
    assert noted.status_code == 201

    before = await _fetch_all(client, token, unit_id, self_id)
    stats = await _compact(unit_id)
    assert stats.skipped_small >= 1  # the 5-reading heart-rate group stayed rows

    rows, chunks = await _counts(unit_id)
    assert chunks == 1  # only the dense glucose group packed
    # Survivors as rows: 5 HR + 1 manual + 1 noted.
    assert rows == 7
    after = await _fetch_all(client, token, unit_id, self_id)
    assert _shape(after) == _shape(before)
    assert any(m["notes"] == "felt dizzy" for m in after)  # the note survived


@pytest.mark.asyncio
async def test_mirrored_readings_never_pack(client):
    """A primary with live mirrors and the mirrors themselves are excluded
    (deleting a packed primary would CASCADE-delete the sibling family's copies).
    Also the first-ever functional profile-sync coverage: backfill after a
    compaction sweep must not duplicate."""
    import app.db as _db
    from app.models.measurement import Measurement

    token, unit_id, self_id = await _ctx(client, "mirror@example.com")
    second = await legacy_create_unit(
        client,
        "/units",
        json={"name": "Second", "password": "correct horse battery staple"},
        headers=_auth(token),
    )
    assert second.status_code == 201, second.text
    second_id = second.json()["id"]

    day = _day(103)
    for i in range(30):
        r = await client.post(
            f"/families/{unit_id}/measurements",
            json={
                "member_id": self_id,
                "metric_type": "blood_glucose",
                "unit": "mmol/L",
                "value": 5.5,
                "measured_at": _at(day, 6 + i // 12, (i * 7) % 60),
                "source": "device",
            },
            headers=_auth(token),
        )
        assert r.status_code == 201, r.text

    async with _db.SessionLocal() as s:
        mirrors = (
            await s.execute(
                select(func.count())
                .select_from(Measurement)
                .where(
                    Measurement.family_id == uuid.UUID(second_id),
                    Measurement.origin_id.is_not(None),
                )
            )
        ).scalar()
    assert mirrors == 30  # live mirroring into the second unit happened

    a = await _compact(unit_id)
    b = await _compact(second_id)
    assert a.chunks_written == 0 and b.chunks_written == 0
    rows_a, chunks_a = await _counts(unit_id)
    rows_b, chunks_b = await _counts(second_id)
    assert (chunks_a, chunks_b) == (0, 0)
    assert rows_a == 30 and rows_b == 30

    # Backfill stays idempotent (nothing was orphaned or deleted).
    sync = await client.post(f"/families/{unit_id}/profile-sync", headers=_auth(token))
    assert sync.status_code == 200, sync.text
    async with _db.SessionLocal() as s:
        after = (
            await s.execute(
                select(func.count())
                .select_from(Measurement)
                .where(Measurement.family_id == uuid.UUID(second_id))
            )
        ).scalar()
    assert after == 30


@pytest.mark.asyncio
async def test_delete_and_edit_of_packed_readings(client):
    """PATCH/DELETE keep working on chunk-resident readings via the
    synthetic-id fallback; stale ids after a rewrite fail safe as 404."""
    token, unit_id, self_id = await _ctx(client, "mutate@example.com")
    day = _day(112)
    await _seed_device_days(client, token, unit_id, self_id, days=[day])
    await _compact(unit_id)

    readings = await _fetch_all(client, token, unit_id, self_id)
    assert len(readings) == 30
    victim, editee = readings[3], readings[10]

    # DELETE one packed reading — the chunk is rewritten without it.
    d = await client.delete(
        f"/families/{unit_id}/measurements/{victim['id']}", headers=_auth(token)
    )
    assert d.status_code == 204, d.text
    after_delete = await _fetch_all(client, token, unit_id, self_id)
    assert len(after_delete) == 29
    assert _norm_ts(victim["measured_at"]) not in [_norm_ts(m["measured_at"]) for m in after_delete]

    # The editee's captured id predates the rewrite → stale → clean 404 (never
    # mis-targets); a refetched id works.
    stale = await client.patch(
        f"/families/{unit_id}/measurements/{editee['id']}",
        json={"value": 42.0},
        headers=_auth(token),
    )
    assert stale.status_code == 404
    fresh = next(
        m for m in after_delete if _norm_ts(m["measured_at"]) == _norm_ts(editee["measured_at"])
    )
    edited = await client.patch(
        f"/families/{unit_id}/measurements/{fresh['id']}",
        json={"value": 42.0, "notes": "corrected"},
        headers=_auth(token),
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["value"] == 42.0

    final = await _fetch_all(client, token, unit_id, self_id)
    assert len(final) == 29
    hit = next(m for m in final if _norm_ts(m["measured_at"]) == _norm_ts(editee["measured_at"]))
    assert hit["value"] == 42.0 and hit["notes"] == "corrected"

    # Rows again: the extracted reading is an ordinary editable row now.
    rows, chunks = await _counts(unit_id)
    assert rows == 1 and chunks == 1

    # A random UUID still 404s (no accidental chunk resolution).
    r = await client.delete(
        f"/families/{unit_id}/measurements/{uuid.uuid4()}", headers=_auth(token)
    )
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_bulk_delete_by_source_removes_chunks_too(client):
    """The Android wipe-and-resync path erases packed history as well."""
    token, unit_id, self_id = await _ctx(client, "wipe@example.com")
    await _seed_device_days(client, token, unit_id, self_id, days=[_day(114)])
    await _compact(unit_id)
    assert (await _counts(unit_id))[1] == 1

    r = await client.delete(
        f"/families/{unit_id}/measurements",
        params={"member_id": self_id, "source": "device"},
        headers=_auth(token),
    )
    assert r.status_code == 204, r.text
    assert (await _counts(unit_id)) == (0, 0)
    assert await _fetch_all(client, token, unit_id, self_id) == []


@pytest.mark.asyncio
async def test_pagination_pages_are_seamless_across_the_store_boundary(client):
    """Limit/offset pages over the merged stream concatenate to exactly the
    full ascending list — no duplicates or skips at the row/chunk seam."""
    token, unit_id, self_id = await _ctx(client, "pages@example.com")
    await _seed_device_days(client, token, unit_id, self_id, days=[_day(117), _day(116)])
    await _compact(unit_id)
    # Recent rows on the near side of the seam.
    for i in range(10):
        r = await client.post(
            f"/families/{unit_id}/measurements",
            json={
                "member_id": self_id,
                "metric_type": "blood_glucose",
                "unit": "mmol/L",
                "value": 6.0 + i * 0.1,
                "measured_at": _at(_day(3), 8 + i),
                "source": "device",
            },
            headers=_auth(token),
        )
        assert r.status_code == 201

    full = await _fetch_all(client, token, unit_id, self_id)
    assert len(full) == 70

    pages: list[dict] = []
    for offset in range(0, 80, 15):
        page = await _fetch_all(client, token, unit_id, self_id, limit=15, offset=offset)
        pages.extend(page)
    # Pages are newest-first slices returned ascending: reassemble by timestamp.
    assert sorted(_shape(pages)) == sorted(_shape(full))
    assert len(pages) == len(full)


@pytest.mark.asyncio
async def test_sub_day_window_full_resolution(client):
    """The water-card contract: a sub-day window with no max_points returns exact
    readings at full resolution — chunk samples filter at reading granularity."""
    token, unit_id, self_id = await _ctx(client, "window@example.com")
    day = _day(108)
    await _seed_device_days(client, token, unit_id, self_id, days=[day])
    await _compact(unit_id)

    r = await client.get(
        f"/families/{unit_id}/measurements",
        params={
            "member_id": self_id,
            "metric_type": "blood_glucose",
            "start": _at(day, 7),
            "end": _at(day, 8),
        },
        headers=_auth(token),
    )
    assert r.status_code == 200
    got = r.json()
    assert got, "sub-day window over a chunked day must return readings"
    for m in got:
        ts = _norm_ts(m["measured_at"])
        assert _norm_ts(_at(day, 7)) <= ts <= _norm_ts(_at(day, 8))


@pytest.mark.asyncio
async def test_rollups_stay_truthful_after_compaction(client):
    """A manual write into a compacted day re-aggregates the day from the
    MERGED view (chunk + row), and deleting that row doesn't erase the rollup."""
    import app.db as _db
    from app.models.measurement import MeasurementDailyRollup

    async with _db.SessionLocal() as s:
        conn = await s.connection()
        await conn.run_sync(lambda c: MeasurementDailyRollup.__table__.create(c, checkfirst=True))
        await s.commit()

    token, unit_id, self_id = await _ctx(client, "rollup@example.com")
    day = _day(107)
    await _seed_device_days(client, token, unit_id, self_id, days=[day])

    async def _daily_count() -> int:
        r = await client.get(
            f"/families/{unit_id}/measurements/daily",
            params={"member_id": self_id, "metric_type": "blood_glucose"},
            headers=_auth(token),
        )
        assert r.status_code == 200, r.text
        rows = [d for d in r.json()["days"] if d["day"] == day.isoformat()]
        return rows[0]["count"] if rows else 0

    assert await _daily_count() == 30
    await _compact(unit_id)
    assert await _daily_count() == 30  # compaction preserved the aggregate

    manual = await client.post(
        f"/families/{unit_id}/measurements",
        json={
            "member_id": self_id,
            "metric_type": "blood_glucose",
            "unit": "mmol/L",
            "value": 7.7,
            "measured_at": _at(day, 21),
        },
        headers=_auth(token),
    )
    assert manual.status_code == 201, manual.text
    assert await _daily_count() == 31  # merged view: 30 packed + 1 row

    d = await client.delete(
        f"/families/{unit_id}/measurements/{manual.json()['id']}", headers=_auth(token)
    )
    assert d.status_code == 204
    assert await _daily_count() == 30  # NOT deleted — the chunk still holds the day


@pytest.mark.asyncio
async def test_verify_failure_rolls_the_group_back(client, monkeypatch):
    """Fault injection: if the packed payload does not decrypt back to
    EXACTLY the claimed source readings, the group rolls back — rows intact, no
    chunk, failure counted — never a silent corruption commit."""
    from app.services.measurement_codec import ChunkSample
    from app.services.measurement_codec import pack_samples as real_pack

    token, unit_id, self_id = await _ctx(client, "verifyfail@example.com")
    seeded = await _seed_device_days(client, token, unit_id, self_id, days=[_day(111)])
    before = await _fetch_all(client, token, unit_id, self_id)

    def corrupted_pack(samples):
        # A perturbed-but-valid payload: unpacks cleanly, compares unequal.
        bad = [ChunkSample(samples[0].measured_at, samples[0].value + 1.0, samples[0].value2)]
        return real_pack(bad + list(samples[1:]))

    from app.services import measurement as measurement_mod

    monkeypatch.setattr(measurement_mod, "pack_samples", corrupted_pack)
    stats = await _compact(unit_id)
    assert stats.verify_failures >= 1
    assert stats.chunks_written == 0 and stats.rows_packed == 0

    rows, chunks = await _counts(unit_id)
    assert rows == seeded and chunks == 0  # the group rolled back cleanly
    assert _shape(await _fetch_all(client, token, unit_id, self_id)) == _shape(before)

    # With the codec restored, the same data packs fine.
    monkeypatch.setattr(measurement_mod, "pack_samples", real_pack)
    stats = await _compact(unit_id)
    assert stats.chunks_written == 1 and stats.verify_failures == 0
    assert _shape(await _fetch_all(client, token, unit_id, self_id)) == _shape(before)


@pytest.mark.asyncio
async def test_demo_families_are_excluded(client):
    import app.db as _db
    from app.services.instance_settings import DEMO_KEY, set_setting
    from app.services.measurement_compaction import families_with_compaction_work

    token, unit_id, self_id = await _ctx(client, "demo@example.com")
    await _seed_device_days(client, token, unit_id, self_id, days=[_day(102)])

    now = datetime.datetime.now(tz=UTC) + datetime.timedelta(hours=25)
    async with _db.SessionLocal() as s:
        assert uuid.UUID(unit_id) in set(await families_with_compaction_work(s, now))
        await set_setting(s, DEMO_KEY, {"family_ids": [unit_id]}, updated_by="test")
        await s.commit()
    async with _db.SessionLocal() as s:
        assert uuid.UUID(unit_id) not in set(await families_with_compaction_work(s, now))
        await set_setting(s, DEMO_KEY, {}, updated_by="test")
        await s.commit()


@pytest.mark.asyncio
async def test_portable_archive_explodes_chunks(client):
    """Compacted history rides the GDPR export as plain readings."""
    import io
    import json as _json
    import zipfile

    token, unit_id, self_id = await _ctx(client, "export@example.com")
    seeded = await _seed_device_days(client, token, unit_id, self_id, days=[_day(109)])
    await _compact(unit_id)

    r = await client.get(
        f"/families/{unit_id}/archive", headers=await proof_headers(client, _auth(token), unit_id)
    )
    assert r.status_code == 200, r.text
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        readings = _json.loads(z.read("data/measurements.json"))
    glucose = [m for m in readings if m["metric_type"] == "blood_glucose"]
    assert len(glucose) == seeded
    assert all(m["value"] is not None and m["source"] == "device" for m in glucose)


def test_watermark_floor_is_enforced():
    """A config override below reminder recency refuses to start, and the
    shipped default (30 days) sits well behind the connectors' incremental re-read
    overlap, so a routine sync never re-inserts a reading that lives in a chunk. Only
    a full-lookback pull (first connect, Re-import, a long gap) reaches chunked days,
    and the read merge + next compaction run fold those duplicates back in."""
    import pydantic
    import pytest as _pytest

    from app.config import Settings
    from app.services.oauth_health import _SYNC_OVERLAP_DAYS

    with _pytest.raises(pydantic.ValidationError):
        Settings(measurement_compact_after_days=3)
    assert Settings().measurement_compact_after_days == 30
    assert Settings().measurement_compact_after_days > _SYNC_OVERLAP_DAYS


@pytest.mark.asyncio
async def test_batch_log_never_logs_reading_values(client, caplog):
    """PHI-in-logs regression (CLAUDE.md §0): an invalid batch reading is logged by
    shape only — never its value."""
    token, unit_id, self_id = await _ctx(client, "philog@example.com")
    secret_value = 123.456789
    r = await client.post(
        f"/families/{unit_id}/measurements/batch",
        json={
            "source": "device",
            "measurements": [
                {
                    "member_id": self_id,
                    "metric_type": "blood_glucose",
                    "value": secret_value,
                    # Far-future timestamp → per-reading validation failure → skip+log.
                    "measured_at": "2099-01-01T00:00:00Z",
                }
            ],
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    assert r.json() == []
    joined = " ".join(rec.getMessage() for rec in caplog.records)
    assert "123.456789" not in joined


@pytest.mark.asyncio
async def test_packed_patch_validates_complete_pair_before_extract(client, monkeypatch):
    token, fid, mid = await _ctx(client, "packed-refusal@example.com")
    await _seed_device_days(client, token, fid, mid, days=[_day(112)])
    await _compact(fid)
    before = await _fetch_all(client, token, fid, mid)
    counts = await _counts(fid)
    import app.api.measurement as api

    calls = []

    async def publish(*args, **kwargs):
        calls.append(args)

    monkeypatch.setattr(api, "publish_change", publish)
    r = await client.patch(
        f"/families/{fid}/measurements/{before[0]['id']}",
        headers=_auth(token),
        json={"unit": "mg/dL"},
    )
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "measurement_value_out_of_bounds"
    assert await _counts(fid) == counts
    assert await _fetch_all(client, token, fid, mid) == before
    assert calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "metric,value,value2,unit,patch,field",
    [
        ("weight", 100, None, "kg", {"unit": "g"}, "value"),
        ("blood_pressure", 120, 80, "mmHg", {"unit": "kPa"}, "value"),
        ("blood_pressure", 120, 80, "mmHg", {"unit": "kPa", "value": 16}, "value2"),
        ("blood_pressure", 120, 80, "mmHg", {"unit": "zzz"}, "unit"),
    ],
)
async def test_packed_merged_unit_and_secondary_refusals(
    client, metric, value, value2, unit, patch, field
):
    token, fid, mid = await _ctx(client, "packed-complete@example.com")
    rows = [
        {
            "member_id": mid,
            "metric_type": metric,
            "value": value,
            "value2": value2,
            "unit": unit,
            "measured_at": _at(_day(112), 6, i),
        }
        for i in range(30)
    ]
    r = await client.post(
        f"/families/{fid}/measurements/batch",
        headers=_auth(token),
        json={"source": "device", "measurements": rows},
    )
    assert r.status_code == 201
    assert (await _compact(fid)).rows_packed == 30
    before = await _fetch_all(client, token, fid, mid)
    r = await client.patch(
        f"/families/{fid}/measurements/{before[0]['id']}", headers=_auth(token), json=patch
    )
    assert r.status_code == 422
    assert r.json()["detail"]["field"] == field
    assert await _fetch_all(client, token, fid, mid) == before
    assert await _counts(fid) == (0, 1)


async def _corrupted_history(client, kind):
    import json

    import zstandard
    from sqlalchemy.orm import undefer

    import app.db as db
    from app.models.measurement import MeasurementChunk
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal

    token, unit_id, member = await _ctx(client, f"corrupt-{kind}@example.com")
    day = _day(40)
    await _seed_device_days(
        client, token, unit_id, member, days=[day], per_day=100 if kind == "nested" else 30
    )
    await _compact(unit_id)
    # A late reading forces coalescing; it must survive a refused compaction.
    r = await client.post(
        f"/families/{unit_id}/measurements/batch",
        headers=_auth(token),
        json={
            "source": "device",
            "measurements": [
                {
                    "member_id": member,
                    "metric_type": "blood_glucose",
                    "unit": "mmol/L",
                    "value": 6,
                    "measured_at": _at(day, 23),
                }
            ],
        },
    )
    assert r.status_code == 201, r.text
    r = await client.post(
        f"/families/{unit_id}/measurements",
        headers=_auth(token),
        json={"member_id": member, "metric_type": "weight", "unit": "kg", "value": 70},
    )
    assert r.status_code == 201, r.text
    async with db.SessionLocal() as session:
        chunk = (
            await session.execute(
                select(MeasurementChunk).options(undefer(MeasurementChunk.payload_ciphertext))
            )
        ).scalar_one()
        async with open_family_cipher(
            session, uuid.UUID(unit_id), Principal.worker("test"), reason="corrupt fixture"
        ) as cipher:
            raw = zstandard.ZstdDecompressor().decompress(
                cipher.decrypt(
                    chunk.payload_ciphertext, context=chunk.aad_context("payload_ciphertext")
                )
            )
            doc = json.loads(raw)
            if kind == "v1":
                doc["fmt"] = 1
                doc["dt"] = []
            elif kind == "v2":
                del doc["cv"]
            elif kind == "nested":
                depth = 10_000  # parser overflow, within this 100-reading chunk's byte bound
                raw = b'{"extra":' + b"[" * depth + b"0" + b"]" * depth + b"}"
            if kind != "nested":
                doc["private_fixture"] = "PRIVATE-CHUNK-CONTENT"
                raw = json.dumps(doc).encode()
            chunk.payload_ciphertext = cipher.encrypt(
                zstandard.ZstdCompressor().compress(raw),
                context=chunk.aad_context("payload_ciphertext"),
            )
            chunk_id = chunk.id
        await session.commit()
    return token, unit_id, member, day, chunk_id


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["v1", "v2", "nested"])
async def test_corrupt_chunk_refuses_reads_without_hiding_healthy_metric(client, kind, caplog):
    from app.services.measurement import chunk_reading_id

    token, unit_id, member, day, chunk_id = await _corrupted_history(client, kind)
    base = f"/families/{unit_id}"
    params = {"member_id": member, "metric_type": "blood_glucose", "start": ALL_TIME}
    for path in ("/measurements", "/measurements/summary", "/archive"):
        headers = (
            await proof_headers(client, _auth(token), unit_id)
            if path == "/archive"
            else _auth(token)
        )
        r = await client.get(base + path, headers=headers, params=params)
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["code"] == "measurement_data_unreadable"
        assert r.headers["cache-control"] == "no-store"
        assert "PRIVATE-CHUNK-CONTENT" not in r.text
        assert str(chunk_id) not in r.text
    r = await client.patch(
        base + f"/measurements/{chunk_reading_id(chunk_id, 0)}",
        headers=_auth(token),
        json={"value": 6},
    )
    assert r.status_code == 409, r.text
    healthy = await _fetch_all(client, token, unit_id, member, metric_type="weight")
    assert [m["value"] for m in healthy] == [70]
    assert str(chunk_id) in caplog.text
    assert "PRIVATE-CHUNK-CONTENT" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["v1", "v2", "nested"])
async def test_corrupt_chunk_compaction_preserves_every_source(client, kind):
    import app.db as db
    from app.models.measurement import Measurement, MeasurementChunk
    from app.services.measurement import MeasurementDataUnreadable

    token, unit_id, member, day, chunk_id = await _corrupted_history(client, kind)

    async def snapshot():
        async with db.SessionLocal() as session:
            return (
                (await session.execute(select(Measurement.id, Measurement.value_ciphertext))).all(),
                (
                    await session.execute(
                        select(MeasurementChunk.id, MeasurementChunk.payload_ciphertext)
                    )
                ).all(),
            )

    before = await snapshot()
    with pytest.raises(MeasurementDataUnreadable, match="^measurement_data_unreadable$"):
        await _compact(unit_id)
    assert await snapshot() == before


@pytest.mark.asyncio
async def test_corrupt_chunk_uses_public_api_error_contract(client):
    from tests.test_api_v1 import _mint

    token, unit_id, member, day, chunk_id = await _corrupted_history(client, "v2")
    api_key = await _mint(client, token, ["measurements:read"])
    r = await client.get(
        "/api/v1/measurements",
        headers=_auth(api_key),
        params={
            "member_id": member,
            "metric_type": "blood_glucose",
            "start": ALL_TIME,
        },
    )
    assert r.status_code == 409, r.text
    assert r.json() == {
        "error": {
            "code": "measurement_data_unreadable",
            "message": "Measurement data could not be read",
        }
    }
    assert r.headers["cache-control"] == "no-store"
    r = await client.get(
        "/api/v1/measurements",
        headers=_auth(api_key),
        params={
            "member_id": member,
            "metric_type": "weight",
            "start": ALL_TIME,
        },
    )
    assert r.status_code == 200, r.text
    assert [m["value"] for m in r.json()] == [70]


@pytest.mark.asyncio
@pytest.mark.parametrize("consumer", ["rollups", "report", "triggers"])
async def test_corrupt_chunk_refuses_derived_consumers(client, consumer):
    import app.db as db
    from app.models.measurement import MetricType
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal
    from app.services.condition_pack_catalog import SRC_MEASUREMENT, ConditionPack, Feature
    from app.services.measurement import MeasurementDataUnreadable, recompute_rollups
    from app.services.report_share import assemble_report
    from app.services.triggers import compute_triggers

    token, unit_id, member, day, chunk_id = await _corrupted_history(client, "v2")
    family_id, member_id = uuid.UUID(unit_id), uuid.UUID(member)
    principal = Principal.worker("test")
    async with db.SessionLocal() as session:
        with pytest.raises(MeasurementDataUnreadable, match="^measurement_data_unreadable$"):
            if consumer == "rollups":
                await recompute_rollups(
                    session,
                    family_id=family_id,
                    principal=principal,
                    keys={(member_id, MetricType.blood_glucose, None, day)},
                )
            elif consumer == "report":
                await assemble_report(
                    session,
                    family_id=family_id,
                    member_id=member_id,
                    sections=["measurements"],
                    principal=principal,
                    reason="corrupt report test",
                )
            else:
                pack = ConditionPack(
                    "test",
                    "Test",
                    (),
                    (),
                    (
                        Feature(
                            "glucose",
                            "Glucose",
                            SRC_MEASUREMENT,
                            "continuous",
                            "high",
                            "blood_glucose",
                            75,
                        ),
                    ),
                )
                async with open_family_cipher(
                    session, family_id, principal, reason="corrupt trigger test"
                ) as cipher:
                    await compute_triggers(
                        session, family_id, member_id, cipher, pack, start=day, end=day
                    )


@pytest.mark.asyncio
async def test_compaction_and_delete_preserve_canonical_lanes(client):
    import uuid

    from sqlalchemy import select
    from sqlalchemy.orm import undefer

    from app import db
    from app.models.measurement import Measurement, MeasurementChunk
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal
    from app.services.measurement import decode_chunk

    token, family, member = await _ctx(client, "packed-canonical@example.com")
    await _seed_device_days(client, token, family, member, days=[_day(120)])
    async with db.SessionLocal() as session:
        legacy = await session.scalar(
            select(Measurement).where(Measurement.family_id == uuid.UUID(family)).limit(1)
        )
        legacy.canonical_status = "pending"
        legacy.canonical_version = legacy.canonical_unit = legacy.canonical_value_ciphertext = None
        await session.commit()
    await _compact(family)
    before = await _fetch_all(client, token, family, member)
    for phase in range(2):
        async with db.SessionLocal() as session:
            chunks = list(
                await session.scalars(
                    select(MeasurementChunk)
                    .where(MeasurementChunk.family_id == uuid.UUID(family))
                    .options(undefer(MeasurementChunk.payload_ciphertext))
                )
            )
            async with open_family_cipher(
                session, uuid.UUID(family), Principal.worker("test"), reason="canonical packed test"
            ) as cipher:
                samples = [s for c in chunks for s in decode_chunk(cipher, c)]
                ready = [s for s in samples if s.canonical_status == "ready"]
                assert len(ready) >= len(before) - 2
                assert all(s.canonical_value == s.value and s.canonical_version == 1 for s in ready)
                assert any(s.canonical_status == "pending" for s in samples)
                assert all(c.canonical_version is None for c in chunks)
        if phase == 0:
            response = await client.delete(
                f"/families/{family}/measurements/{before[-1]['id']}", headers=_auth(token)
            )
            assert response.status_code == 204, response.text


@pytest.mark.asyncio
async def test_packed_unit_only_refusal_keeps_chunk_and_synthetic_id(client):
    token, family, member = await _ctx(client, "packed-unit-only@example.com")
    await _seed_device_days(client, token, family, member, days=[_day(120)])
    await _compact(family)
    before = await _fetch_all(client, token, family, member)
    response = await client.patch(
        f"/families/{family}/measurements/{before[0]['id']}",
        json={"unit": "mg/dL"},
        headers=_auth(token),
    )
    assert response.status_code == 422, response.text
    assert await _fetch_all(client, token, family, member) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["overwrite", "delete", "extract", "coalesce"])
async def test_every_rewrite_keeps_v1_pending_and_complete_current_lanes(client, operation):
    import json
    from dataclasses import replace

    import zstandard
    from sqlalchemy.orm import undefer

    from app import db
    from app.models.measurement import Measurement, MeasurementChunk, MetricType, ObservationSource
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal
    from app.services.measurement import _chunk_samples, _measurement_chunk_sample

    token, family, member = await _ctx(client, f"canonical-rewrite-{operation}@example.com")
    day = _day(120)
    await _seed_device_days(client, token, family, member, days=[day])
    await _compact(family)
    before = await _fetch_all(client, token, family, member)
    old_id = before[0]["id"]
    # A genuine v1 sibling, not a v2 packer with pending fields.
    at = datetime.datetime.combine(day, datetime.time(23, 59), tzinfo=UTC)
    async with db.SessionLocal() as session:
        chunk = MeasurementChunk(
            id=uuid.uuid4(),
            family_id=uuid.UUID(family),
            member_id=uuid.UUID(member),
            metric_type=MetricType.blood_glucose,
            unit="mmol/L",
            source=ObservationSource.device,
            day=day,
            start_at=at,
            end_at=at,
            count=1,
            payload_ciphertext=b"",
        )
        payload = {"fmt": 1, "t0": int(at.timestamp() * 1_000_000), "dt": [], "v": [10], "v2": None}
        async with open_family_cipher(
            session, uuid.UUID(family), Principal.worker("test"), reason="legacy rewrite fixture"
        ) as cipher:
            chunk.payload_ciphertext = cipher.encrypt(
                zstandard.ZstdCompressor().compress(json.dumps(payload).encode()),
                context=chunk.aad_context("payload_ciphertext"),
            )
        session.add(chunk)
        await session.commit()
    # Group discovery starts from late rows; a same-instant row wins its chunk atom.
    late = await client.post(
        f"/families/{family}/measurements/batch",
        headers=_auth(token),
        json={
            "source": "device",
            "measurements": [
                {
                    "member_id": member,
                    "metric_type": "blood_glucose",
                    "unit": "mmol/L",
                    "value": 9.9,
                    "measured_at": before[0]["measured_at"],
                }
            ],
        },
    )
    assert late.status_code == 201, late.text
    await _compact(family)
    assert (
        await client.patch(
            f"/families/{family}/measurements/{old_id}", headers=_auth(token), json={"value": 6}
        )
    ).status_code == 404
    before = await _fetch_all(client, token, family, member)
    victim = before[1]
    if operation == "overwrite":
        response = await client.post(
            f"/families/{family}/measurements/batch",
            headers=_auth(token),
            json={
                "source": "device",
                "measurements": [
                    {
                        "member_id": member,
                        "metric_type": "blood_glucose",
                        "unit": "mmol/L",
                        "value": 9.5,
                        "measured_at": victim["measured_at"],
                        "overwrite": True,
                    }
                ],
            },
        )
        assert response.status_code == 201, response.text
    elif operation == "delete":
        response = await client.delete(
            f"/families/{family}/measurements/{victim['id']}", headers=_auth(token)
        )
        assert response.status_code == 204, response.text
    elif operation == "extract":
        victim = before[-1]  # v1 original 10 is valid when reinterpreted as mg/dL
        response = await client.patch(
            f"/families/{family}/measurements/{victim['id']}",
            headers=_auth(token),
            json={"unit": "mg/dL"},
        )
        assert response.status_code == 200, response.text
        assert response.json()["value"] == 10 and response.json()["unit"] == "mg/dL"
    else:
        await _compact(family)
    async with db.SessionLocal() as session:
        async with open_family_cipher(
            session, uuid.UUID(family), Principal.worker("test"), reason="canonical rewrite verify"
        ) as cipher:
            samples = []
            for chunk in await session.scalars(
                select(MeasurementChunk)
                .where(MeasurementChunk.family_id == uuid.UUID(family))
                .options(undefer(MeasurementChunk.payload_ciphertext))
            ):
                samples.extend(_chunk_samples(cipher, chunk))
            for row in await session.scalars(
                select(Measurement).where(Measurement.family_id == uuid.UUID(family))
            ):
                sample = _measurement_chunk_sample(cipher, row)
                if row.unit == "mg/dL":
                    assert sample.canonical_value == pytest.approx(10 / 18.0182)
                    sample = replace(sample, canonical_value=sample.value)
                samples.append(sample)
            assert len(samples) == (30 if operation == "delete" else 31)
            assert sum(s.canonical_status == "pending" for s in samples) == (
                0 if operation == "extract" else 1
            )
            assert all(
                (s.canonical_value, s.canonical_version, s.canonical_unit) == (s.value, 1, "mmol/L")
                for s in samples
                if s.canonical_status == "ready"
            )


@pytest.mark.asyncio
async def test_packed_bp_unit_only_refusal_keeps_existing_secondary_and_payload(client):
    token, family, member = await _ctx(client, "packed-bp-unit@example.com")
    day = _day(120)
    response = await client.post(
        f"/families/{family}/measurements/batch",
        headers=_auth(token),
        json={
            "source": "device",
            "measurements": [
                {
                    "member_id": member,
                    "metric_type": "blood_pressure",
                    "unit": "mmHg",
                    "value": 40,
                    "value2": 80,
                    "measured_at": _at(day, 6, i),
                }
                for i in range(30)
            ],
        },
    )
    assert response.status_code == 201, response.text
    await _compact(family)
    before = await _fetch_all(client, token, family, member)
    response = await client.patch(
        f"/families/{family}/measurements/{before[0]['id']}",
        headers=_auth(token),
        json={"unit": "kPa"},
    )
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["field"] == "value2"
    assert await _fetch_all(client, token, family, member) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy", [False, True])
async def test_compaction_alias_corrections_keep_row_wins_identity(client, legacy):
    from app import db
    from app.models.measurement import Measurement, MeasurementChunk

    token, family, member = await _ctx(client, f"alias-corrections-{legacy}@example.com")
    day = _day(120)
    for unit, value in (("lbs", 100), ("lb", 101)):
        response = await client.post(
            f"/families/{family}/measurements/batch",
            headers=_auth(token),
            json={
                "source": "device",
                "measurements": [
                    {
                        "member_id": member,
                        "metric_type": "weight",
                        "unit": unit,
                        "value": value,
                        "measured_at": _at(day, 6, i),
                    }
                    for i in range(30)
                ],
            },
        )
        assert response.status_code == 201, response.text
        if unit == "lbs":
            if legacy:
                async with db.SessionLocal() as session:
                    for row in await session.scalars(
                        select(Measurement).where(Measurement.family_id == uuid.UUID(family))
                    ):
                        row.original_unit = None
                    await session.commit()
            assert (await _compact(family)).rows_packed == 30
    before = await _fetch_all(client, token, family, member)
    assert len(before) == 30 and {r["value"] for r in before} == {101}
    stats = await _compact(family)
    assert stats.rows_packed == 30 and stats.coalesced == 1
    after = await _fetch_all(client, token, family, member)
    assert len(after) == 30 and _shape(after) == _shape(before)
    async with db.SessionLocal() as session:
        chunks = list(
            await session.scalars(
                select(MeasurementChunk).where(MeasurementChunk.family_id == uuid.UUID(family))
            )
        )
        assert len(chunks) == 1


@pytest.mark.asyncio
async def test_mixed_provenance_explode_archive_import_and_repack(client):
    import io
    import json
    import zipfile

    from app import db
    from app.models.measurement import Measurement
    from tests.test_portable import _import_into_new_unit

    token, family, member = await _ctx(client, "mixed-archive-repack@example.com")
    day = _day(120)
    response = await client.post(
        f"/families/{family}/measurements/batch",
        headers=_auth(token),
        json={
            "source": "device",
            "measurements": [
                {
                    "member_id": member,
                    "metric_type": "weight",
                    "unit": "lbs" if i % 2 else "pounds",
                    "value": 100 + i,
                    "measured_at": _at(day, 6, i),
                }
                for i in range(30)
            ],
        },
    )
    assert response.status_code == 201, response.text
    async with db.SessionLocal() as session:
        rows = list(
            await session.scalars(
                select(Measurement)
                .where(Measurement.family_id == uuid.UUID(family))
                .order_by(Measurement.measured_at)
            )
        )
        rows[0].original_unit = None  # Older provenance cannot be reconstructed.
        await session.commit()
    assert (await _compact(family)).rows_packed == 30

    async def exported_shapes(token, unit):
        archive = await client.get(
            f"/families/{unit}/archive", headers=await proof_headers(client, _auth(token), unit)
        )
        assert archive.status_code == 200, archive.text
        with zipfile.ZipFile(io.BytesIO(archive.content)) as z:
            rows = json.loads(z.read("data/measurements.json"))
        return archive.content, sorted((r["value"], r["unit"], r["original_unit"]) for r in rows)

    archive, before = await exported_shapes(token, family)
    assert [p[2] for p in before] == [None] + ["lbs" if i % 2 else "pounds" for i in range(1, 30)]
    auth, target = await _import_into_new_unit(
        client, archive, "mixed-archive-repack-dst@example.com"
    )
    target_token = auth["Authorization"].removeprefix("Bearer ")
    _, unpacked = await exported_shapes(target_token, target)
    assert unpacked == before
    assert (await _compact(target)).rows_packed == 30
    _, repacked = await exported_shapes(target_token, target)
    assert repacked == before


@pytest.mark.pg
@pytest.mark.skipif(
    not os.environ.get("DM_TEST_DATABASE_URL"), reason="DM_TEST_DATABASE_URL is not set"
)
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case_index",
    range(10),
    ids=[
        "london-spring-rows",
        "london-spring-chunks",
        "london-autumn-rows",
        "london-autumn-chunks",
        "kathmandu-rows",
        "kathmandu-chunks",
        "kiritimati-rows",
        "kiritimati-chunks",
        "auckland-rows",
        "auckland-chunks",
    ],
)
async def test_pg_exact_microseconds_across_all_reads(pg_client, case_index):
    import csv
    import io

    from tests.measurement_window_cases import CASES, as_utc, seed_window_case

    c = await seed_window_case(pg_client, *CASES[case_index])
    params = dict(member_id=c["member"], start=c["date"], end=c["date"], tz=c["tz"])
    base = f"/families/{c['family']}/measurements"
    rows = await pg_client.get(base, params=params, headers=_auth(c["token"]))
    summary = await pg_client.get(base + "/summary", params=params, headers=_auth(c["token"]))
    from tests.recent_auth_cases import proof_headers

    # A bulk export needs recent authentication: a step-up receipt for this one download.
    csv_response = await pg_client.get(
        base + "/export.csv",
        params=params,
        headers=await proof_headers(pg_client, _auth(c["token"]), c["family"]),
    )
    assert rows.status_code == summary.status_code == csv_response.status_code == 200
    assert [as_utc(x["measured_at"]) for x in rows.json()] == c["expected"]
    assert (
        sorted(as_utc(x["measured_at"]) for x in csv.DictReader(io.StringIO(csv_response.text)))
        == c["expected"]
    )
    assert summary.json()[0]["n"] == 50
    assert summary.json()[0]["mean"] == pytest.approx(5.8)


@pytest.mark.pg
@pytest.mark.skipif(
    not os.environ.get("DM_TEST_DATABASE_URL"), reason="DM_TEST_DATABASE_URL is not set"
)
@pytest.mark.asyncio
@pytest.mark.parametrize("newest_in_window,offset", [(1, 0), (2, 1)])
async def test_pg_chunk_window_pagination_matches_full_slice(pg_client, newest_in_window, offset):
    from tests.test_measurements import test_chunk_window_pagination_matches_full_slice

    await test_chunk_window_pagination_matches_full_slice(pg_client, newest_in_window, offset)
