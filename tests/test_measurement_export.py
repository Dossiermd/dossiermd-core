"""Streaming CSV export of measurements — the scale-safe replacement for the client-side table
export. Verifies it returns a full, decrypted CSV built server-side (constant memory), covering
all a member's readings across metrics."""

from __future__ import annotations

import csv
import datetime
import io
import json

import pytest

from tests.account_acceptance import valid_acceptance
from tests.measurement_window_cases import as_utc
from tests.measurement_window_cases import window_case as window_case
from tests.recent_auth_cases import proof_headers


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _ctx(client, email: str):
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
    token = resp.json()["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


@pytest.mark.asyncio
async def test_measurements_csv_export_full_series(client):
    token, unit_id, self_id = await _ctx(client, "csv@example.com")
    now = datetime.datetime.now(tz=datetime.UTC)
    # Two metrics across several days — the export must include ALL of them.
    for i in range(5):
        for metric, unit, value in (("weight", "kg", 80 + i), ("heart_rate", "bpm", 60 + i)):
            r = await client.post(
                f"/families/{unit_id}/measurements",
                json={
                    "member_id": self_id,
                    "metric_type": metric,
                    "unit": unit,
                    "value": value,
                    "measured_at": (now - datetime.timedelta(days=i, hours=1)).isoformat(),
                    "source": "manual",
                },
                headers=_auth(token),
            )
            assert r.status_code == 201, r.text

    r = await client.get(
        f"/families/{unit_id}/measurements/export.csv",
        params={"member_id": self_id},
        headers=await proof_headers(client, _auth(token), unit_id),
    )
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/csv")
    from tests.test_output_encoding import assert_safe_disposition

    assert_safe_disposition(r.headers["content-disposition"], "measurements.csv")
    assert r.headers["cache-control"] == "no-store"
    lines = [ln for ln in r.text.splitlines() if ln.strip()]
    # Header + 10 readings (2 metrics × 5 days), all present regardless of any client paging.
    assert lines[0] == (
        "measured_at,metric,value,value2,unit,source,source_app,notes,"
        "entered_value,entered_value2,entered_unit,canonical_status,canonical_version"
    )
    assert len(lines) == 1 + 10
    body = "\n".join(lines[1:])
    assert "weight" in body and "heart_rate" in body

    # Metric filter narrows it server-side.
    r2 = await client.get(
        f"/families/{unit_id}/measurements/export.csv",
        params={"member_id": self_id, "metric_type": "weight"},
        headers=await proof_headers(client, _auth(token), unit_id),
    )
    assert r2.status_code == 200
    wlines = [ln for ln in r2.text.splitlines() if ln.strip()]
    assert len(wlines) == 1 + 5
    assert "heart_rate" not in "\n".join(wlines[1:])


@pytest.mark.asyncio
async def test_measurements_csv_uses_a_read_only_transaction_lease(client, monkeypatch):
    from app.services import measurement_export

    token, family, _ = await _ctx(client, "csv-read-lease@example.com")
    # The first keyed read rewrites what sign-up stored with no key, so it takes the write lock.
    first = await client.get(
        f"/families/{family}/measurements/export.csv",
        headers=await proof_headers(client, _auth(token), family),
    )
    assert first.status_code == 200, first.text
    original = measurement_export._write_rows
    observed = []

    async def inspect_lease(session, cipher, writer, row_filters, custom_metric=None):
        assert not session.info.get("family_crypto_locks")
        with pytest.raises(PermissionError, match="read-only cipher"):
            cipher.encrypt_str("unexpected write")
        observed.append(cipher)
        await original(session, cipher, writer, row_filters, custom_metric)

    monkeypatch.setattr(measurement_export, "_write_rows", inspect_lease)
    response = await client.get(
        f"/families/{family}/measurements/export.csv",
        headers=await proof_headers(client, _auth(token), family),
    )
    assert response.status_code == 200, response.text
    assert len(observed) == 1
    with pytest.raises(RuntimeError, match="cipher is no longer active"):
        observed[0].decrypt(b"unexpected reuse")


@pytest.mark.asyncio
async def test_export_honours_metric_and_source_filters(client):
    """The Data table's "Export CSV" ignored the table's own
    filters: with the view narrowed to blood glucose it still returned every metric, so the
    file never matched what the user was looking at."""
    token, unit_id, self_id = await _ctx(client, "csv-filters@example.com")
    now = datetime.datetime.now(tz=datetime.UTC)

    # Two batches: the batch-level `source` is what lands, because a per-row source only wins
    # when it is NOT the `manual` default (see batch_log_measurements).
    async def _post(metric, unit, base, n, source):
        rows = [
            {
                "member_id": self_id,
                "metric_type": metric,
                "unit": unit,
                "value": base + i * 0.1,
                "measured_at": (now - datetime.timedelta(days=i + 1)).isoformat(),
            }
            for i in range(n)
        ]
        r = await client.post(
            f"/families/{unit_id}/measurements/batch",
            json={"measurements": rows, "source": source},
            headers=_auth(token),
        )
        assert r.status_code == 201, r.text

    await _post("weight", "kg", 76.0, 4, "manual")
    await _post("heart_rate", "bpm", 60.0, 3, "device")

    async def _csv(**params):
        resp = await client.get(
            f"/families/{unit_id}/measurements/export.csv",
            params={"member_id": self_id, **params},
            headers=await proof_headers(client, _auth(token), unit_id),
        )
        assert resp.status_code == 200, resp.text
        lines = [ln for ln in resp.text.splitlines() if ln.strip()]
        return [ln.split(",")[1] for ln in lines[1:]]  # the `metric` column

    assert sorted(set(await _csv())) == ["heart_rate", "weight"]
    assert set(await _csv(metric_type="weight")) == {"weight"}
    assert len(await _csv(metric_type="weight")) == 4
    assert set(await _csv(source="device")) == {"heart_rate"}
    assert await _csv(metric_type="weight", source="device") == []


@pytest.mark.asyncio
async def test_export_narrows_to_one_custom_series(client):
    """Review FW-TABLE-EXPORT-CUSTOM. The Data table opened on a custom series ("Mood") sent the
    series NAME as `metric_type` — a 422, since MetricType is a closed enum. It now sends
    `metric_type=other` plus `custom_metric=<name>`, mirroring GET /measurements, so "Export
    these" returns that series alone rather than every custom series the person logs."""
    token, unit_id, self_id = await _ctx(client, "csv-custom@example.com")
    now = datetime.datetime.now(tz=datetime.UTC)
    rows = [
        {
            "member_id": self_id,
            "metric_type": metric,
            "custom_metric": custom,
            "unit": unit,
            "value": value,
            "measured_at": (now - datetime.timedelta(days=i + 1)).isoformat(),
        }
        for i, (metric, custom, unit, value) in enumerate(
            [
                ("other", "Mood", None, 4),
                ("other", "Mood", None, 3),
                ("other", "Stress", None, 2),
                ("weight", None, "kg", 80),
            ]
        )
    ]
    r = await client.post(
        f"/families/{unit_id}/measurements/batch",
        json={"measurements": rows, "source": "manual"},
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text

    async def _metrics(**params):
        resp = await client.get(
            f"/families/{unit_id}/measurements/export.csv",
            params={"member_id": self_id, **params},
            headers=await proof_headers(client, _auth(token), unit_id),
        )
        assert resp.status_code == 200, resp.text
        lines = [ln for ln in resp.text.splitlines() if ln.strip()]
        return [ln.split(",")[1] for ln in lines[1:]]  # the `metric` column

    assert await _metrics(metric_type="other", custom_metric="Mood") == ["Mood", "Mood"]
    # Control: `other` alone is every custom series.
    assert sorted(await _metrics(metric_type="other")) == ["Mood", "Mood", "Stress"]


@pytest.mark.asyncio
async def test_export_custom_series_filter_reaches_compacted_history(client):
    """The custom-series filter also narrows the compacted day-chunks, which the export reads
    beside the raw rows — or old device history of every OTHER custom series would ride along."""
    import uuid

    import app.db as _db
    from tests.compaction_helpers import compact_family

    token, unit_id, self_id = await _ctx(client, "csv-custom-chunks@example.com")
    day = datetime.datetime.now(tz=datetime.UTC).date() - datetime.timedelta(days=109)
    rows = [
        {
            "member_id": self_id,
            "metric_type": "other",
            "custom_metric": name,
            "value": 3 + i % 3,
            "measured_at": f"{day.isoformat()}T{6 + i // 12:02d}:{(i * 5) % 60:02d}:00Z",
        }
        for name in ("Mood", "Stress")
        for i in range(30)
    ]
    r = await client.post(
        f"/families/{unit_id}/measurements/batch",
        json={"measurements": rows, "source": "device"},
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    # Pack them the way the cron does, `now` past the 24h settle window.
    async with _db.SessionLocal() as session:
        stats = await compact_family(
            session,
            uuid.UUID(unit_id),
            now=datetime.datetime.now(tz=datetime.UTC) + datetime.timedelta(hours=25),
        )
    assert stats.rows_packed == 60, stats

    resp = await client.get(
        f"/families/{unit_id}/measurements/export.csv",
        params={"member_id": self_id, "metric_type": "other", "custom_metric": "Mood"},
        headers=await proof_headers(client, _auth(token), unit_id),
    )
    assert resp.status_code == 200, resp.text
    metrics = [ln.split(",")[1] for ln in resp.text.splitlines()[1:] if ln.strip()]
    assert metrics == ["Mood"] * 30


@pytest.mark.asyncio
@pytest.mark.parametrize("source_app", [None, "Polar"])
async def test_export_row_wins_over_chunk_sample(client, monkeypatch, source_app):
    """Re-pulls can reinsert packed readings; only the exact row/chunk collision drops."""
    import uuid

    import app.db as _db
    from app.services import measurement_export
    from tests.compaction_helpers import compact_family

    monkeypatch.setattr(measurement_export, "_ROW_BATCH", 2)
    monkeypatch.setattr(measurement_export, "_CHUNK_BATCH", 1)
    token, unit_id, self_id = await _ctx(client, "csv-row-chunk@example.com")
    day = datetime.datetime.now(tz=datetime.UTC).date() - datetime.timedelta(days=109)
    base = datetime.datetime.combine(day, datetime.time(6, microsecond=123456), tzinfo=datetime.UTC)
    times = [base + datetime.timedelta(days=d, minutes=5 * i) for d in range(2) for i in range(24)]
    rows = [
        {
            "member_id": self_id,
            "metric_type": "heart_rate",
            "unit": "bpm",
            "source_app": source_app,
            "value": 60 + i,
            "measured_at": at.isoformat(),
        }
        for i, at in enumerate(times)
    ]
    r = await client.post(
        f"/families/{unit_id}/measurements/batch",
        json={"measurements": rows, "source": "device"},
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    async with _db.SessionLocal() as session:
        stats = await compact_family(
            session,
            uuid.UUID(unit_id),
            now=datetime.datetime.now(tz=datetime.UTC) + datetime.timedelta(hours=25),
        )
    assert stats.rows_packed == 48 and stats.chunks_written == 2, stats

    # Both inclusive span edges collide. A neighbouring microsecond and another app don't.
    r = await client.post(
        f"/families/{unit_id}/measurements/batch",
        json={
            "source": "device",
            "measurements": [
                {**rows[0], "value": 120},
                {**rows[-1], "value": 130},
                {
                    **rows[0],
                    "value": 121,
                    "measured_at": (times[0] + datetime.timedelta(microseconds=1)).isoformat(),
                },
                {**rows[0], "value": 122, "source_app": "Other app"},
            ],
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    assert len(r.json()) == 4

    resp = await client.get(
        f"/families/{unit_id}/measurements/export.csv",
        params={"member_id": self_id},
        headers=await proof_headers(client, _auth(token), unit_id),
    )
    assert resp.status_code == 200, resp.text
    exported = list(csv.DictReader(io.StringIO(resp.text)))
    assert len(exported) == 50
    assert sorted(float(row["value"]) for row in exported) == [*range(61, 107), 120, 121, 122, 130]


@pytest.mark.asyncio
async def test_export_keeps_only_the_batch_keys_in_memory(client, monkeypatch):
    """Many stored readings inside a packed day's span must not all be held at once."""
    import uuid

    import app.db as _db
    from app.services import measurement_export
    from tests.compaction_helpers import compact_family

    live = most = 0

    class Key(tuple):
        def __new__(cls, parts):
            nonlocal live, most
            live += 1
            most = max(most, live)
            return super().__new__(cls, parts)

        def __del__(self):
            nonlocal live
            live -= 1

    make_key = measurement_export._dedup_key
    monkeypatch.setattr(measurement_export, "_dedup_key", lambda *a: Key(make_key(*a)))
    monkeypatch.setattr(measurement_export, "_ROW_BATCH", 10)
    token, unit_id, self_id = await _ctx(client, "csv-many-rows@example.com")
    day = datetime.datetime.now(tz=datetime.UTC).date() - datetime.timedelta(days=109)
    base = datetime.datetime.combine(day, datetime.time(6), tzinfo=datetime.UTC)

    async def post(step, count):
        r = await client.post(
            f"/families/{unit_id}/measurements/batch",
            json={
                "source": "device",
                "measurements": [
                    {
                        "member_id": self_id,
                        "metric_type": "heart_rate",
                        "unit": "bpm",
                        "value": 60,
                        "measured_at": (base + i * step).isoformat(),
                    }
                    for i in range(count)
                ],
            },
            headers=_auth(token),
        )
        assert r.status_code == 201, r.text

    await post(datetime.timedelta(minutes=30), 24)
    async with _db.SessionLocal() as session:
        stats = await compact_family(
            session,
            uuid.UUID(unit_id),
            now=datetime.datetime.now(tz=datetime.UTC) + datetime.timedelta(hours=25),
        )
    assert stats.rows_packed == 24, stats
    # 300 rows inside the day; the one at its first instant is the only collision.
    await post(datetime.timedelta(minutes=2, seconds=1), 300)

    resp = await client.get(
        f"/families/{unit_id}/measurements/export.csv",
        params={"member_id": self_id},
        headers=await proof_headers(client, _auth(token), unit_id),
    )
    assert resp.status_code == 200, resp.text
    assert len(list(csv.DictReader(io.StringIO(resp.text)))) == 24 + 300 - 1
    assert 24 <= most <= 30


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["manual", "device", "health_app"])
async def test_export_source_filter_reaches_compacted_history(client, source):
    """A source filter must apply equally to raw rows and compacted device history."""
    import uuid

    import app.db as _db
    from tests.compaction_helpers import compact_family

    token, unit_id, self_id = await _ctx(client, "csv-source-chunks@example.com")
    day = datetime.datetime.now(tz=datetime.UTC).date() - datetime.timedelta(days=109)
    for batch_source in ("manual", "device", "health_app"):
        rows = [
            {
                "member_id": self_id,
                "metric_type": "heart_rate",
                "unit": "bpm",
                "value": 60 + i,
                "measured_at": f"{day.isoformat()}T{6 + i // 12:02d}:{(i * 5) % 60:02d}:00Z",
            }
            for i in range(24)
        ]
        r = await client.post(
            f"/families/{unit_id}/measurements/batch",
            json={"measurements": rows, "source": batch_source},
            headers=_auth(token),
        )
        assert r.status_code == 201, r.text
    async with _db.SessionLocal() as session:
        stats = await compact_family(
            session,
            uuid.UUID(unit_id),
            now=datetime.datetime.now(tz=datetime.UTC) + datetime.timedelta(hours=25),
        )
    assert stats.rows_packed == 48 and stats.chunks_written == 2, stats

    resp = await client.get(
        f"/families/{unit_id}/measurements/export.csv",
        params={"member_id": self_id, "source": source},
        headers=await proof_headers(client, _auth(token), unit_id),
    )
    assert resp.status_code == 200, resp.text
    exported = list(csv.DictReader(io.StringIO(resp.text)))
    assert len(exported) == 24
    assert {row["source"] for row in exported} == {source}


@pytest.mark.pg
@pytest.mark.parametrize("repeat", range(3))
@pytest.mark.asyncio
async def test_export_snapshot_survives_compaction_between_rows_and_chunks(
    pg_client, monkeypatch, repeat
):
    """The endpoint's REPEATABLE READ snapshot serves each of the 60
    mixed-unit observations exactly once while compaction runs between the row and chunk
    passes. The export holds the family crypto lock's SHARED mode for its whole
    read and compaction takes the EXCLUSIVE mode without waiting, so a mid-export compaction
    is excluded (the family is skipped as busy and nothing moves); the rows pack once the
    export has finished, and the next export reads them from the chunks."""
    import asyncio
    import uuid

    from sqlalchemy import select

    import app.db as _db
    from app.api import measurement as measurement_api
    from app.models.audit import AuditAction, AuditLog
    from app.services import measurement_export
    from tests.test_pg_measurement_canonical_readers import (
        canonical_sum,
        compact_fixture,
        csv_tuples,
        export_csv,
        gate,
        join,
        pause_export_after_rows,
        reach,
        seed_pg_clinical_rows,
        storage,
    )

    token, unit_id, self_id = await _ctx(pg_client, f"csv-snapshot-{uuid.uuid4().hex}@example.com")
    seeded = await seed_pg_clinical_rows(pg_client, token, unit_id, self_id)
    assert await storage(unit_id) == (60, [])
    async with _db.SessionLocal() as session:
        audit_before = set((await session.scalars(select(AuditLog.id))).all())
    build_csv = measurement_export.build_measurements_csv
    seen: dict = {}

    async def build_in_snapshot(session, **kwargs):
        # The endpoint owns the snapshot before entering the service builder.
        seen["endpoint"] = await (await session.connection()).get_isolation_level()
        return await build_csv(session, **kwargs)

    monkeypatch.setattr(measurement_api, "build_measurements_csv", build_in_snapshot)
    async with gate() as (reached, release):
        pause_export_after_rows(monkeypatch, reached, release, seen)
        task = asyncio.create_task(export_csv(pg_client, token, unit_id, self_id))
        try:
            await reach(task, reached)
            # A separate transaction tries to move the rows after CSV has written them: the
            # export's shared lock excludes it, so neither pass can see a half-moved family.
            await compact_fixture(unit_id)
            assert await storage(unit_id) == (60, [])
        finally:
            release.set()
        (body,) = await join(task)
    assert seen["endpoint"] == seen["isolation"] == "REPEATABLE READ"
    exported = csv_tuples(body)
    assert exported == seeded and len({t[0] for t in exported}) == 60
    assert canonical_sum(exported) == 454.8
    assert canonical_sum(exported) / 60 == pytest.approx(7.58)
    async with _db.SessionLocal() as session:
        unwraps = (
            await session.scalars(
                select(AuditLog).where(
                    AuditLog.family_id == uuid.UUID(unit_id),
                    AuditLog.id.not_in(audit_before),
                    AuditLog.action == AuditAction.key_unwrap,
                    AuditLog.actor_type == "user",
                )
            )
        ).all()
    # The endpoint must still commit the export boundary's audit after building the spool.
    assert len(unwraps) == 1
    assert unwraps[0].reason == "1 key unwrap"
    monkeypatch.undo()
    # With the export finished, compaction packs the rows into one chunk per unit.
    await compact_fixture(unit_id)
    rows, chunks = await storage(unit_id)
    assert rows == 0 and [c[1] for c in chunks] == ["mg/dL", "mmol/L"]
    # The next export reads the chunks alone and yields the same tuple multiset.
    assert csv_tuples(await export_csv(pg_client, token, unit_id, self_id)) == seeded


@pytest.mark.pg
@pytest.mark.asyncio
async def test_csv_builder_preserves_callers_transaction(pg_client):
    """Building an export must leave pending writes under the caller's control."""
    import uuid

    import app.db as _db
    from app.models.audit import ActorType, AuditAction, AuditLog
    from app.security.principal import Principal
    from app.services.measurement_export import build_measurements_csv
    from tests.test_pg_measurement_canonical_readers import (
        BOUNDS,
        csv_tuples,
        read_tuples,
        seed_pg_clinical_rows,
    )

    token, unit_id, self_id = await _ctx(pg_client, f"csv-caller-{uuid.uuid4().hex}@example.com")
    seeded = await seed_pg_clinical_rows(pg_client, token, unit_id, self_id)
    audit_id = uuid.uuid4()
    async with _db.SessionLocal() as session:
        await session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        session.add(
            AuditLog(
                id=audit_id,
                actor_type=ActorType.worker,
                actor_id="csv-caller-test",
                action=AuditAction.data_export,
                family_id=uuid.UUID(unit_id),
            )
        )
        await session.flush()
        spool = await build_measurements_csv(
            session,
            family_id=uuid.UUID(unit_id),
            member_id=uuid.UUID(self_id),
            principal=Principal.worker("csv-caller-test"),
            start=BOUNDS[0],
            end=BOUNDS[1],
        )
        try:
            assert csv_tuples(spool.read().decode()) == seeded
        finally:
            spool.close()
        await session.rollback()
    async with _db.SessionLocal() as session:
        assert await session.get(AuditLog, audit_id) is None
    assert await read_tuples(unit_id, self_id) == seeded


@pytest.mark.asyncio
@pytest.mark.parametrize("surface", ["csv", "archive"])
@pytest.mark.parametrize("corruption", ["chunk", "row"])
async def test_csv_refuses_corruption_before_streaming_and_closes_spool(
    client, monkeypatch, corruption, surface
):
    import uuid

    from app import db
    from app.models.measurement import Measurement, MeasurementChunk, MetricType, ObservationSource
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal
    from app.services import measurement_export
    from app.services.measurement import MeasurementValue, write_measurement_value
    from app.services.measurement_codec import ChunkSample

    token, family, member = await _ctx(client, "csv-corruption@example.com")
    at = datetime.datetime(2026, 10, 16, 8, tzinfo=datetime.UTC)
    async with db.SessionLocal() as session:
        async with open_family_cipher(
            session, uuid.UUID(family), Principal.worker("test"), reason="corruption fixture"
        ) as cipher:
            if corruption == "row":
                row = Measurement(
                    id=uuid.uuid4(),
                    family_id=uuid.UUID(family),
                    member_id=uuid.UUID(member),
                    metric_type=MetricType.blood_glucose,
                    unit="mg/dL",
                    measured_at=at,
                    value_ciphertext=b"",
                )
                write_measurement_value(
                    cipher, row, reading=MeasurementValue(90.091, None, None), mode="archive"
                )
                row.value_ciphertext = b"corrupt"
                session.add(row)
            for i in range(2):
                moment = at + datetime.timedelta(minutes=i + 1)
                ch = MeasurementChunk(
                    id=uuid.uuid4(),
                    family_id=uuid.UUID(family),
                    member_id=uuid.UUID(member),
                    metric_type=MetricType.blood_glucose,
                    unit="mg/dL",
                    source=ObservationSource.device,
                    day=moment.date(),
                    start_at=moment,
                    end_at=moment,
                    count=1,
                    payload_ciphertext=b"",
                )
                write_measurement_value(
                    cipher, ch, samples=[ChunkSample(moment, 90.091, None)], mode="archive"
                )
                if corruption == "chunk" and i == 1:
                    ch.payload_ciphertext = b"corrupt"
                session.add(ch)
        await session.commit()
    spools = []
    create_spool = measurement_export.tempfile.SpooledTemporaryFile

    def capture_spool(*args, **kwargs):
        spool = create_spool(*args, **kwargs)
        spools.append(spool)
        return spool

    monkeypatch.setattr(measurement_export.tempfile, "SpooledTemporaryFile", capture_spool)
    monkeypatch.setattr(measurement_export, "_CHUNK_BATCH", 1)
    suffix = "measurements/export.csv" if surface == "csv" else "archive"
    response = await client.get(
        f"/families/{family}/{suffix}",
        headers=await proof_headers(client, _auth(token), family),
        params={
            "member_id": member,
            "start": "2026-10-16T00:00:00Z",
            "end": "2026-10-17T00:00:00Z",
        },
    )
    assert response.status_code == 409, response.text
    assert "measurement_data_unreadable" in response.text and "90.091" not in response.text
    assert all(s.closed for s in spools)
    if surface == "csv":
        assert spools


@pytest.mark.asyncio
async def test_excluded_row_owns_csv_and_archive_before_chunk_exclusion(client):
    import json
    import uuid
    import zipfile

    from sqlalchemy import select

    from app import db
    from app.models.measurement import Measurement, MeasurementChunk
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal
    from app.services.measurement import MeasurementValue, write_measurement_value
    from app.services.measurement_codec import ChunkSample
    from tests.test_portable import (
        fixed_measurement_archive,
        measurement_archive_entries,
        zip_entries,
    )

    token, family, _ = await _ctx(client, "csv-excluded-owner@example.com")
    entries = measurement_archive_entries()
    response = await client.post(
        f"/families/{family}/archive/import",
        headers=_auth(token),
        files={"file": ("archive.zip", zip_entries(entries), "application/zip")},
    )
    assert response.status_code == 200, response.text
    async with db.SessionLocal() as session:
        row = await session.scalar(
            select(Measurement).where(
                Measurement.family_id == uuid.UUID(family), Measurement.unit == "mg/dL"
            )
        )
        at = row.measured_at.replace(tzinfo=datetime.UTC)
        chunk = MeasurementChunk(
            id=uuid.uuid4(),
            family_id=row.family_id,
            member_id=row.member_id,
            metric_type=row.metric_type,
            unit=row.unit,
            source=row.source,
            day=at.date(),
            start_at=at,
            end_at=at,
            count=1,
            payload_ciphertext=b"",
        )
        async with open_family_cipher(
            session, row.family_id, Principal.worker("test"), reason="ownership fixture"
        ) as cipher:
            write_measurement_value(
                cipher, chunk, samples=[ChunkSample(at, 90.091, None)], mode="archive"
            )
            write_measurement_value(
                cipher,
                row,
                reading=MeasurementValue(99999, None, "corrected historical row"),
                mode="archive",
            )
        session.add(chunk)
        await session.commit()
    response = await client.get(
        f"/families/{family}/measurements/export.csv",
        headers=await proof_headers(client, _auth(token), family),
        params={"start": "2026-10-16T00:00:00Z", "end": "2026-10-17T00:00:00Z"},
    )
    assert response.status_code == 200, response.text
    rows = list(csv.DictReader(io.StringIO(response.text)))
    assert len(rows) == 6
    assert not any(float(r["entered_value"]) == 90.091 for r in rows)
    corrected = next(r for r in rows if float(r["entered_value"]) == 99999)
    assert (corrected["value"], corrected["unit"], corrected["canonical_status"]) == (
        "",
        "",
        "unconvertible",
    )
    blob = await fixed_measurement_archive(family)
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        archived = json.loads(archive.read("data/measurements.json"))
        assert len(archived) == 6
        assert not any(r["value"] == 90.091 for r in archived)
        assert next(r for r in archived if r["value"] == 99999)["canonical_value"] is None


@pytest.mark.asyncio
async def test_csv_has_the_last_microsecond_but_not_next_midnight(client, window_case):
    c = window_case
    r = await client.get(
        f"/families/{c['family']}/measurements/export.csv",
        params={"member_id": c["member"], "start": c["date"], "end": c["date"], "tz": c["tz"]},
        headers=await proof_headers(client, _auth(c["token"]), c["family"]),
    )
    assert r.status_code == 200, r.text
    stamps = sorted(as_utc(x["measured_at"]) for x in csv.DictReader(io.StringIO(r.text)))
    assert stamps == c["expected"]
    assert c["end"] - datetime.timedelta(microseconds=1) in stamps
    assert c["end"] not in stamps
    assert r.headers["x-measurement-time-zone"] == c["tz"]


L25_NOTES = " " + chr(9) + "=1+1"


@pytest.mark.security_foundation
@pytest.mark.asyncio
@pytest.mark.parametrize("packed", [False, True], ids=["raw", "packed"])
async def test_csv_formulas_raw_and_compacted(client, monkeypatch, packed):
    """Formula-like string cells get one apostrophe on BOTH CSV paths
    (raw rows and compacted day-chunks); the numeric negative reading stays a number, and the
    stored values (JSON export) keep the original strings."""
    import uuid

    from sqlalchemy import func, select, update

    import app.db as _db
    from app.models.measurement import Measurement, MeasurementChunk
    from app.services import measurement_export
    from tests.compaction_helpers import compact_family

    monkeypatch.setattr(measurement_export, "_ROW_BATCH", 2)
    monkeypatch.setattr(measurement_export, "_CHUNK_BATCH", 1)
    token, unit_id, self_id = await _ctx(client, f"enc-csv-{packed}@example.com")
    base = datetime.datetime(2026, 7, 1, 6, tzinfo=datetime.UTC)
    rows = [
        {
            "member_id": self_id,
            "metric_type": "other",
            "custom_metric": "@Mood",
            "unit": "unit",
            "source_app": "+device",
            "value": -5.25,
            "notes": None if packed else L25_NOTES,
            "measured_at": (base + datetime.timedelta(minutes=5 * i)).isoformat(),
        }
        for i in range(30)
    ]
    created = await client.post(
        f"/families/{unit_id}/measurements/batch",
        json={"measurements": rows, "source": "device"},
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    body = created.json()
    ids = [uuid.UUID(m["id"]) for m in (body["measurements"] if isinstance(body, dict) else body)]
    assert len(ids) == 30
    async with _db.SessionLocal() as session:
        # Old enough for the separate 24-hour settling rule, not only an old measured_at.
        await session.execute(
            update(Measurement).where(Measurement.id.in_(ids)).values(created_at=base)
        )
        await session.commit()
    if packed:
        async with _db.SessionLocal() as session:
            stats = await compact_family(
                session,
                uuid.UUID(unit_id),
                now=datetime.datetime(2026, 10, 16, 12, tzinfo=datetime.UTC),
            )
        assert stats.rows_packed == 30 and stats.chunks_written == 1, stats
    async with _db.SessionLocal() as session:
        raw_rows = await session.scalar(
            select(func.count()).select_from(Measurement).where(Measurement.id.in_(ids))
        )
        chunks = await session.scalar(
            select(func.count())
            .select_from(MeasurementChunk)
            .where(MeasurementChunk.family_id == uuid.UUID(unit_id))
        )
    assert (raw_rows, chunks) == ((0, 1) if packed else (30, 0))

    response = await client.get(
        f"/families/{unit_id}/measurements/export.csv",
        params={"member_id": self_id},
        headers=await proof_headers(client, _auth(token), unit_id),
    )
    assert response.status_code == 200, response.text
    parsed = list(csv.DictReader(io.StringIO(response.text, newline="")))
    assert len(parsed) == 30
    for row in parsed:
        assert row["metric"] == "'@Mood"
        assert row["source_app"] == "'+device"
        assert row["unit"] == "unit"
        assert row["notes"] == ("" if packed else "'" + L25_NOTES)
        assert float(row["value"]) == -5.25 and not row["value"].startswith("'")
        assert row["value2"] == ""

    # The stored values are untouched: the portable archive's JSON keeps the originals.
    import zipfile

    archive = await client.get(
        f"/families/{unit_id}/archive", headers=await proof_headers(client, _auth(token), unit_id)
    )
    assert archive.status_code == 200, archive.text
    with zipfile.ZipFile(io.BytesIO(archive.content)) as z:
        measurements = json.loads(z.read("data/measurements.json"))
    stored = [m for m in measurements if m.get("custom_metric") == "@Mood"]
    assert len(stored) == 30
    for m in stored:
        assert m["source_app"] == "+device"
        assert m["notes"] == (None if packed else L25_NOTES)
        assert m["value"] == -5.25 and isinstance(m["value"], float)
