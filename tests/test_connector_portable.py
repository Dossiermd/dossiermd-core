from __future__ import annotations

import datetime
import io
import json
import uuid
import zipfile

import pytest
from sqlalchemy import select
from sqlalchemy.orm import undefer

from app.export.portable import build_portable_archive
from app.models.measurement import MeasurementChunk, MetricType
from app.security.principal import Principal
from tests.connector_policy_support import configured_connectors  # noqa: F401
from tests.test_connector_ingest import put
from tests.test_connector_ingest import sample as _mapped
from tests.test_measurement_compaction import _compact as _compact_direct
from tests.test_oauth_sync import _auth, _creator_user_id, _make_integration, _register
from tests.test_portable import _ctx
from tests.test_viewer_emit import shard_payload


def _utc(value):
    return (
        value.replace(tzinfo=datetime.UTC)
        if value.tzinfo is None
        else value.astimezone(datetime.UTC)
    )


async def _compact(family_id):
    return await _compact_direct(str(family_id))


async def _storage_counts(family_id):
    from sqlalchemy import func

    import app.db as db
    from app.models.measurement import Measurement

    async with db.SessionLocal() as session:
        raw = await session.scalar(
            select(func.count()).select_from(Measurement).where(Measurement.family_id == family_id)
        )
        packed = await session.scalar(
            select(func.count())
            .select_from(MeasurementChunk)
            .where(MeasurementChunk.family_id == family_id)
        )
        return int(raw or 0), int(packed or 0)


@pytest.mark.asyncio
async def test_portable_archive_prefers_exact_corrected_row_over_chunk_atom(client):
    """The move-out/export transport must match the live row-over-chunk view."""
    import app.db as db

    token, unit, member = await _register(client, "polar-portable-correction@example.com")
    family_id, member_id = uuid.UUID(unit), uuid.UUID(member)
    integration_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT"},
        "polar",
        connected_by_user_id=await _creator_user_id(unit),
    )
    headers = _auth(token)
    user_id = (await client.get("/me", headers=headers)).json()["id"]
    day = (datetime.datetime.now(tz=datetime.UTC) - datetime.timedelta(days=112)).date()
    first = datetime.datetime.combine(day, datetime.time(6, 0, 5, 123456, tzinfo=datetime.UTC))
    instants = [first + datetime.timedelta(minutes=5 * i) for i in range(24)]
    samples = [_mapped(at, 60 + i) for i, at in enumerate(instants)]
    initial = await put(integration_id, samples)
    assert initial.created == 24
    compacted = await _compact(family_id)
    assert compacted.rows_packed == 24 and compacted.chunks_written == 1
    assert await _storage_counts(family_id) == (0, 1)

    corrected = await put(integration_id, [_mapped(first, 199)])
    assert (corrected.created, corrected.updated, corrected.unchanged) == (0, 1, 0)
    assert await _storage_counts(family_id) == (1, 1)

    live = await client.get(
        f"/families/{family_id}/measurements",
        params={"member_id": member_id, "start": "1900-01-01T00:00:00Z"},
        headers=headers,
    )
    assert live.status_code == 200, live.text
    corrected_row = next(
        row
        for row in live.json()
        if _utc(datetime.datetime.fromisoformat(row["measured_at"])) == first
    )
    assert corrected_row["value"] == 199
    patched = await client.patch(
        f"/families/{family_id}/measurements/{corrected_row['id']}",
        json={"notes": "corrected after device review"},
        headers=headers,
    )
    assert patched.status_code == 200, patched.text

    second_source = await client.post(
        f"/families/{family_id}/health-sources",
        json={
            "member_id": str(member_id),
            "kind": "device",
            "label": "Second Polar",
            "external_id": "portable-second-source",
        },
        headers=headers,
    )
    assert second_source.status_code == 201, second_source.text
    second_source_id = second_source.json()["id"]
    second_exact_time = first + datetime.timedelta(seconds=20, microseconds=7)
    added = await client.post(
        f"/families/{family_id}/measurements/batch",
        json={
            "source": "device",
            "source_id": second_source_id,
            "measurements": [
                {
                    "member_id": str(member_id),
                    "metric_type": "heart_rate",
                    "unit": "bpm",
                    "value": 101,
                    "measured_at": first.isoformat(),
                    "source": "device",
                    "source_app": "Polar",
                },
                {
                    "member_id": str(member_id),
                    "metric_type": "heart_rate",
                    "unit": "bpm",
                    "value": 102,
                    "measured_at": second_exact_time.isoformat(),
                    "source": "device",
                    "source_app": "Polar",
                },
            ],
        },
        headers=headers,
    )
    assert added.status_code == 201, added.text

    live = await client.get(
        f"/families/{family_id}/measurements",
        params={"member_id": member_id, "start": "1900-01-01T00:00:00Z"},
        headers=headers,
    )
    assert live.status_code == 200, live.text
    live_at_first = [
        row
        for row in live.json()
        if _utc(datetime.datetime.fromisoformat(row["measured_at"])) == first
    ]
    assert corrected_row["source_id"] != second_source_id
    assert sorted((row["source_id"], row["value"]) for row in live_at_first) == sorted(
        [(corrected_row["source_id"], 199), (second_source_id, 101)]
    )

    relative = await client.post(
        f"/families/{family_id}/members",
        json={"display_name": "Other member"},
        headers=headers,
    )
    assert relative.status_code == 201, relative.text
    other_member_id = relative.json()["id"]
    other = await client.post(
        f"/families/{family_id}/measurements",
        json={
            "member_id": other_member_id,
            "metric_type": "heart_rate",
            "unit": "bpm",
            "value": 99,
            "measured_at": first.isoformat(),
        },
        headers=headers,
    )
    assert other.status_code == 201, other.text

    async with db.SessionLocal() as session:
        chunk_before = (
            await session.execute(
                select(MeasurementChunk)
                .where(MeasurementChunk.family_id == family_id)
                .options(undefer(MeasurementChunk.payload_ciphertext))
            )
        ).scalar_one()
        chunk_snapshot = (
            chunk_before.id,
            chunk_before.count,
            chunk_before.payload_ciphertext,
        )
        archive_file, _ = await build_portable_archive(
            session,
            family_id,
            Principal.user(user_id),
            member_ids={member_id},
        )
        archive = archive_file.read()
        archive_file.close()

    with zipfile.ZipFile(io.BytesIO(archive)) as zipped:
        canonical = json.loads(zipped.read("data/measurements.json"))
        viewer_rows: list[dict] = []
        for name in sorted(
            name
            for name in zipped.namelist()
            if name.startswith("viewer/data/measurements-") and name.endswith(".js")
        ):
            part = int(name.rsplit("-", 1)[1].split(".", 1)[0])
            viewer_rows.extend(
                shard_payload(zipped.read(name).decode(), "measurements", part)["rows"]
            )

    assert len(canonical) == 26
    assert {row["member_id"] for row in canonical} == {str(member_id)}
    at_first = [
        row
        for row in canonical
        if _utc(datetime.datetime.fromisoformat(row["measured_at"])) == first
    ]
    assert sorted(row["value"] for row in at_first) == [101, 199]
    assert next(row for row in at_first if row["value"] == 199)["notes"] == (
        "corrected after device review"
    )
    assert any(
        row["value"] == 102
        and _utc(datetime.datetime.fromisoformat(row["measured_at"])) == second_exact_time
        for row in canonical
    )
    assert len(viewer_rows) == len(canonical)
    assert sorted(
        (row["id"], row["value"], row["measured_at"], row["notes"], row["source_app"])
        for row in viewer_rows
    ) == sorted(
        (row["id"], row["value"], row["measured_at"], row["notes"], row["source_app"])
        for row in canonical
    )
    assert all(row["source_app"] == "Polar" for row in canonical)
    assert all(row["source_app"] == "Polar" for row in viewer_rows)
    assert next(row for row in viewer_rows if row["value"] == 199)["notes"] == (
        "corrected after device review"
    )

    async with db.SessionLocal() as session:
        chunk_after = (
            await session.execute(
                select(MeasurementChunk)
                .where(MeasurementChunk.family_id == family_id)
                .options(undefer(MeasurementChunk.payload_ciphertext))
            )
        ).scalar_one()
        assert (chunk_after.id, chunk_after.count, chunk_after.payload_ciphertext) == chunk_snapshot

    destination_token, destination_family, _ = await _ctx(
        client, "polar-portable-correction-destination@example.com"
    )
    imported = await client.post(
        f"/families/{destination_family}/archive/import",
        files={"file": ("archive.zip", archive, "application/zip")},
        headers=_auth(destination_token),
    )
    assert imported.status_code == 200, imported.text
    assert imported.json()["counts"]["measurements"] == 26
    destination_rows = (
        await client.get(
            f"/families/{destination_family}/measurements",
            params={"metric_type": MetricType.heart_rate.value, "start": "1900-01-01T00:00:00Z"},
            headers=_auth(destination_token),
        )
    ).json()
    assert len(destination_rows) == 26
    imported_at_first = [
        row
        for row in destination_rows
        if _utc(datetime.datetime.fromisoformat(row["measured_at"])) == first
    ]
    assert sorted(row["value"] for row in imported_at_first) == [101, 199]
    assert next(row for row in imported_at_first if row["value"] == 199)["notes"] == (
        "corrected after device review"
    )
    assert all(row["source_id"] is None for row in destination_rows)
    assert all(row["source_app"] == "Polar" for row in destination_rows)
