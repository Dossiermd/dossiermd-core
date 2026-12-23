"""One stored reading that can't be decrypted costs only itself.

Every write recomputes its day's chart totals from all of the day's readings, so one damaged
reading used to refuse every later save to that day, and a cloud sync that met it saved nothing.
The damaged reading stays exactly as stored, reading it still answers 409, and the chart cache
stops claiming to be complete.
"""

from __future__ import annotations

import datetime
import uuid

import pytest
from sqlalchemy import select, update

import app.db as db
from app.models.clinical_data_repair import ClinicalDataRepairState
from app.models.measurement import (
    Measurement,
    MeasurementChunk,
    MeasurementDailyRollup,
    MetricType,
)
from app.security.principal import Principal
from app.services import measurement as svc
from app.services.connector_ingest import UNNAMED_SERIES
from tests.connector_policy_support import configured_connectors  # noqa: F401
from tests.quota_cases import legacy_create_unit
from tests.test_connector_ingest import ImportedSample, put, sample
from tests.test_measurement_compaction import _compact
from tests.test_oauth_sync import _auth, _creator_user_id, _make_integration, _register
from tests.test_rollup_coverage import rclient  # noqa: F401
from tests.test_tno_blind_ingest_and_backup import _bundle
from tests.test_tno_keyed_pull_ledger import T1, T2, _hr, _ledger, _oura, _pull
from tests.test_tno_keyed_pull_ledger import _rows as _tno_rows

BASE = datetime.datetime.now(datetime.UTC).replace(
    hour=6, minute=0, second=5, microsecond=0
) - datetime.timedelta(days=2)
OLD = BASE - datetime.timedelta(days=110)


def _flip(blob: bytes) -> bytes:
    return blob[:-1] + bytes([blob[-1] ^ 1])


def _named(name: str, value: float, at: datetime.datetime) -> ImportedSample:
    return ImportedSample(MetricType.other, value, None, "score", at, name, None)


async def _damage(reading_id) -> bytes:
    async with db.SessionLocal() as session:
        row = await session.get(Measurement, uuid.UUID(str(reading_id)))
        row.value_ciphertext = _flip(row.value_ciphertext)
        await session.commit()
        return row.value_ciphertext


async def _stored(reading_id) -> bytes | None:
    async with db.SessionLocal() as session:
        row = await session.get(Measurement, uuid.UUID(str(reading_id)))
        return row and row.value_ciphertext


async def _buckets(unit) -> dict:
    async with db.SessionLocal() as session:
        found = await session.scalars(
            select(MeasurementDailyRollup).where(
                MeasurementDailyRollup.family_id == uuid.UUID(unit)
            )
        )
        return {row.id: row.payload_ciphertext for row in found}


async def _complete(unit) -> bool:
    async with db.SessionLocal() as session:
        return (await svc.rollup_coverage(session, uuid.UUID(unit)))["complete"]


def _body(member, at, value, **extra):
    return {
        "member_id": member,
        "metric_type": "heart_rate",
        "unit": "bpm",
        "value": value,
        "measured_at": at.isoformat(),
        **extra,
    }


async def _save(client, token, unit, body, path="measurements"):
    r = await client.post(f"/families/{unit}/{path}", headers=_auth(token), json=body)
    assert r.status_code == 201, r.text
    return r.json()


async def _read(client, token, unit):
    return await client.get(
        f"/families/{unit}/measurements",
        headers=_auth(token),
        params={"start": "1900-01-01T00:00:00Z"},
    )


async def _connected(client, email):
    token, unit, member = await _register(client, email)
    integration_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT"},
        "withings",
        connected_by_user_id=await _creator_user_id(unit),
    )
    return token, unit, member, integration_id


async def test_other_readings_of_the_day_can_be_saved_edited_and_deleted(rclient):  # noqa: F811
    token, unit, member = await _register(rclient, "damaged-day@example.com")
    minute = datetime.timedelta(minutes=1)
    bad = (await _save(rclient, token, unit, _body(member, BASE, 60)))["id"]
    other = (await _save(rclient, token, unit, _body(member, BASE + minute, 61)))["id"]
    assert await _complete(unit) is True
    damaged = await _damage(bad)
    assert await _buckets(unit) != {}

    # The damaged day and a healthy one, in one batch.
    batch = [
        _body(member, BASE + 2 * minute, 62),
        _body(member, BASE - datetime.timedelta(days=1), 63),
    ]
    saved = await _save(
        rclient,
        token,
        unit,
        {"source": "device", "measurements": batch},
        "measurements/batch",
    )
    assert [r["value"] for r in saved] == [62, 63]
    await _save(rclient, token, unit, _body(member, BASE + 3 * minute, 64))
    url = f"/families/{unit}/measurements"
    r = await rclient.patch(f"{url}/{other}", headers=_auth(token), json={"value": 71})
    assert r.status_code == 200, r.text
    r = await rclient.delete(f"{url}/{saved[0]['id']}", headers=_auth(token))
    assert r.status_code == 204, r.text

    # Kept as it was, and never left out quietly: not from the list, not from a day's total. The
    # old totals still count what was deleted, so they are gone.
    assert await _stored(bad) == damaged
    r = await _read(rclient, token, unit)
    assert (r.status_code, r.json()["detail"]["code"]) == (409, "measurement_data_unreadable")
    assert await _complete(unit) is False
    assert await _buckets(unit) == {}

    # The person can remove it, and the rebuild then has everything.
    r = await rclient.delete(f"{url}/{bad}", headers=_auth(token))
    assert r.status_code == 204, r.text
    assert sorted(m["value"] for m in (await _read(rclient, token, unit)).json()) == [63, 64, 71]
    async with db.SessionLocal() as session:
        await svc.backfill_rollups(session, uuid.UUID(unit), Principal.worker("rollups"))
    assert await _complete(unit) is True


async def test_the_rebuild_still_stops_at_an_unreadable_reading(rclient):  # noqa: F811
    token, unit, member = await _register(rclient, "damaged-rebuild@example.com")
    await _damage((await _save(rclient, token, unit, _body(member, BASE, 60)))["id"])
    await _save(rclient, token, unit, _body(member, BASE + datetime.timedelta(minutes=1), 61))
    async with db.SessionLocal() as session:
        await svc.backfill_rollups(session, uuid.UUID(unit), Principal.worker("rollups"))
        phases = await session.scalars(select(ClinicalDataRepairState.phase))
        assert phases.all() == ["paused"]
    assert await _complete(unit) is False


async def test_missing_keys_are_not_taken_for_damage(rclient, monkeypatch):  # noqa: F811
    from app.security.envelope import FamilyCipher

    token, unit, member = await _register(rclient, "not-damage@example.com")
    await _save(rclient, token, unit, _body(member, BASE, 60))

    def refuse(self, *args, **kwargs):
        raise PermissionError("keys not held")

    monkeypatch.setattr(FamilyCipher, "decrypt_str", refuse)
    async with db.SessionLocal() as session:
        with pytest.raises(PermissionError):
            await svc.create_measurement(
                session,
                family_id=uuid.UUID(unit),
                member_id=uuid.UUID(member),
                metric_type=MetricType.heart_rate,
                unit="bpm",
                measured_at=BASE + datetime.timedelta(minutes=1),
                reading=svc.MeasurementValue(61.0, None, None),
                principal=Principal.worker("test"),
            )


async def test_a_sync_saves_what_it_brings_beside_an_unreadable_reading(rclient):  # noqa: F811
    token, unit, _, integration_id = await _connected(rclient, "damaged-sync@example.com")
    at = [BASE + datetime.timedelta(minutes=i) for i in range(4)]
    await put(integration_id, [sample(at[0], 60), sample(at[1], 61), sample(at[2], 62)])
    bad = next(r["id"] for r in (await _read(rclient, token, unit)).json() if r["value"] == 61)
    damaged = await _damage(bad)

    # Another series at the same time is not the damaged reading.
    pull = [
        sample(at[0], 60),
        sample(at[1], 91),
        sample(at[2], 92),
        sample(at[3], 93),
        sample(at[1], 70, MetricType.weight, "kg"),
    ]
    counts = await put(integration_id, pull)
    assert (counts.created, counts.updated, counts.unchanged) == (2, 1, 1)
    assert (counts.conflicts, counts.refused) == (1, 0)
    again = await put(integration_id, pull)
    assert (again.created, again.updated, again.unchanged, again.conflicts) == (0, 0, 4, 1)
    assert await _stored(bad) == damaged
    assert (await _read(rclient, token, unit)).status_code == 409
    assert await _complete(unit) is False


async def test_a_sync_saves_the_rest_when_a_copy_in_another_unit_is_unreadable(rclient):  # noqa: F811
    token, unit, _, integration_id = await _connected(rclient, "damaged-copy@example.com")
    other = await legacy_create_unit(
        rclient,
        "/units",
        headers=_auth(token),
        json={"name": "Other unit", "password": "correct horse battery staple"},
    )
    assert other.status_code == 201, other.text
    at = [BASE + datetime.timedelta(minutes=i) for i in range(3)]
    await put(integration_id, [sample(at[0], 60), sample(at[1], 61)])
    first = next(r["id"] for r in (await _read(rclient, token, unit)).json() if r["value"] == 60)
    async with db.SessionLocal() as session:
        copy = await session.scalar(
            select(Measurement.id).where(Measurement.origin_id == uuid.UUID(first))
        )
    damaged = await _damage(copy)
    counts = await put(integration_id, [sample(at[0], 90), sample(at[1], 91), sample(at[2], 92)])
    assert (counts.created, counts.updated, counts.conflicts, counts.refused) == (1, 1, 1, 0)
    assert await _stored(copy) == damaged
    assert sorted(r["value"] for r in (await _read(rclient, token, unit)).json()) == [60, 91, 92]


async def test_an_unreadable_packed_day_is_kept_and_blocks_nothing(rclient):  # noqa: F811
    token, unit, member, integration_id = await _connected(rclient, "damaged-packed@example.com")
    at = [OLD + datetime.timedelta(minutes=i) for i in range(24)]
    await put(integration_id, [sample(when, 60) for when in at])
    assert (await _compact(unit)).rows_packed == 24
    async with db.SessionLocal() as session:
        chunk = await session.scalar(select(MeasurementChunk))
        damaged = _flip(await session.scalar(select(MeasurementChunk.payload_ciphertext)))
        chunk.payload_ciphertext = damaged
        chunk_id = chunk.id
        await session.commit()

    late = at[-1] + datetime.timedelta(minutes=5)
    pull = [
        sample(at[3], 61),
        sample(at[3] + datetime.timedelta(seconds=30), 62),  # may or may not be packed
        sample(at[3], 70, MetricType.weight, "kg"),
        sample(late, 63),
        sample(at[5], 64, unit="/min"),  # would not win over the packed reading
    ]
    counts = await put(integration_id, pull)
    assert (counts.created, counts.conflicts, counts.refused) == (4, 1, 0)
    again = await put(integration_id, pull)
    assert (again.created, again.unchanged, again.conflicts) == (0, 4, 1)
    await _save(rclient, token, unit, _body(member, late + datetime.timedelta(minutes=1), 64))
    async with db.SessionLocal() as session:
        kept = await session.execute(
            select(MeasurementChunk.id, MeasurementChunk.payload_ciphertext)
        )
        assert kept.all() == [(chunk_id, damaged)]
    # The new reading makes the damaged day a candidate again. That day and one with a cut-off row
    # stay as they are, and the day after them is still packed.
    for days in (1, 2):
        day = datetime.timedelta(days=days)
        await put(integration_id, [sample(when + day, 60) for when in at])
    async with db.SessionLocal() as session:
        row = await session.scalar(
            select(Measurement).where(Measurement.measured_at == at[0] + datetime.timedelta(days=1))
        )
        row.value_ciphertext = row.value_ciphertext[:4]
        await session.commit()
    assert (await _compact(unit)).rows_packed == 24
    async with db.SessionLocal() as session:
        payload = select(MeasurementChunk.payload_ciphertext).where(MeasurementChunk.id == chunk_id)
        assert await session.scalar(payload) == damaged
    assert (await _read(rclient, token, unit)).status_code == 409
    assert await _complete(unit) is False


@pytest.mark.parametrize("stored", ["keyed", "keyless", "older id"])
async def test_an_unreadable_named_series_on_a_sealed_family(client, monkeypatch, stored):
    """The series is known from its blind index, or from the id a keyless pull derives for it.
    With neither, any custom series at that time is held back but not recorded."""
    keyless_first = stored != "keyed"
    reg, integration_id = await _oura(client, monkeypatch, f"named-{stored[:5]}@example.com")
    await _pull(
        integration_id, [_named("recovery", 80.0, T1)], None if keyless_first else _bundle(reg)
    )
    [row] = await _tno_rows(reg["family_id"])
    assert (row.custom_metric == UNNAMED_SERIES) is keyless_first
    damaged = await _damage(row.id)
    row_id = row.id
    if stored == "older id":
        row_id = uuid.uuid4()
        async with db.SessionLocal() as session:
            await session.execute(
                update(Measurement).where(Measurement.id == row.id).values(id=row_id)
            )
            await session.commit()

    second = _named("strain", 40.0, T1)
    counts = await _pull(
        integration_id,
        [_named("recovery", 85.0, T1), second, _hr(62.0, T1), _named("recovery", 81.0, T2)],
        _bundle(reg),
    )
    held = 2 if stored == "older id" else 1
    assert (counts.created, counts.updated, counts.conflicts) == (4 - held, 0, held)
    assert await _stored(row_id) == damaged
    # The held-back series is still new to a keyless pull; the damaged reading is not.
    assert await _ledger(integration_id) == 5 - held
    keyless = await _pull(integration_id, [_named("recovery", 85.0, T1), second])
    assert (keyless.created, keyless.unchanged) == ((1, 1) if held == 2 else (0, 2))


async def test_a_readable_series_beside_an_unnamed_damaged_one_is_not_held_back(
    client, monkeypatch
):
    """Two series stored without keys at one time: only the damaged one is in doubt."""
    reg, integration_id = await _oura(client, monkeypatch, "named-pair@example.com")
    pair = [_named("recovery", 80.0, T1), _named("strain", 40.0, T1)]
    await _pull(integration_id, pair, None)
    await _damage((await _tno_rows(reg["family_id"]))[0].id)
    counts = await _pull(integration_id, pair, _bundle(reg))
    assert (counts.created, counts.unchanged, counts.conflicts) == (0, 1, 1)
    corrected = [_named("recovery", 81.0, T1), _named("strain", 41.0, T1)]
    counts = await _pull(integration_id, corrected, _bundle(reg))
    assert (counts.created, counts.updated, counts.conflicts) == (0, 1, 1)


async def _damage_chunk(unit) -> bytes:
    async with db.SessionLocal() as session:
        chunk = await session.scalar(
            select(MeasurementChunk).where(MeasurementChunk.family_id == uuid.UUID(unit))
        )
        blob = await session.scalar(
            select(MeasurementChunk.payload_ciphertext).where(MeasurementChunk.id == chunk.id)
        )
        damaged = chunk.payload_ciphertext = _flip(blob)
        await session.commit()
        return damaged


async def _all_stored(unit) -> tuple[list[bytes], list[datetime.datetime]]:
    async with db.SessionLocal() as session:
        fid = uuid.UUID(unit)
        chunks = await session.scalars(
            select(MeasurementChunk.payload_ciphertext).where(MeasurementChunk.family_id == fid)
        )
        times = await session.scalars(
            select(Measurement.measured_at)
            .where(Measurement.family_id == fid)
            .order_by(Measurement.measured_at)
        )
        return chunks.all(), [t.replace(tzinfo=None) for t in times]


async def test_a_phone_upload_goes_past_an_unreadable_packed_day(rclient):  # noqa: F811
    token, unit, member = await _register(rclient, "damaged-upload@example.com")
    url = f"/families/{unit}/measurements/batch"
    at = [OLD + datetime.timedelta(minutes=i) for i in range(24)]

    async def upload(items):
        body = {
            "source": "device",
            "measurements": [
                _body(member, t, v, source="device", overwrite=True) for t, v in items
            ],
        }
        r = await rclient.post(url, headers=_auth(token), json=body)
        assert r.status_code == 201, r.text
        return [m["value"] for m in r.json()]

    await upload([(t, 60) for t in at])
    assert (await _compact(unit)).rows_packed == 24
    damaged = await _damage_chunk(unit)
    items = [(at[3], 61), (at[-1] + datetime.timedelta(minutes=5), 62), (BASE, 63)]
    for _ in range(2):  # sending it again adds nothing
        assert await upload(items) == [61, 62, 63]
        assert await _all_stored(unit) == ([damaged], [t.replace(tzinfo=None) for t, _ in items])


async def test_an_upload_replaces_the_unreadable_reading_it_names(rclient):  # noqa: F811
    """A sync leaves such a reading as stored; an overwrite names it and brings its value."""
    token, unit, member = await _register(rclient, "damaged-overwrite@example.com")
    bad = (await _save(rclient, token, unit, _body(member, BASE, 60)))["id"]
    await _damage(bad)
    r = await rclient.post(
        f"/families/{unit}/measurements/batch",
        headers=_auth(token),
        json={"source": "manual", "measurements": [_body(member, BASE, 61, overwrite=True)]},
    )
    assert r.status_code == 201, r.text
    assert await _stored(bad) is None
    assert [m["value"] for m in (await _read(rclient, token, unit)).json()] == [61]


async def test_a_sealed_reading_whose_name_still_reads_is_replaced(client):
    from tests.test_tno_one_way_measurements import _rows, _sealed_batch

    send, fid = await _sealed_batch("damaged-sealed-note@example.com")
    await send(client, ("Ketones", 10, 0.1, True))
    [row] = await _rows(fid)
    async with db.SessionLocal() as session:
        (await session.get(Measurement, row.id)).notes_ciphertext = b"damaged"
        await session.commit()
    await send(client, ("Ketones", 10, 0.2, True))
    [new] = await _rows(fid)
    assert new.id != row.id


async def test_a_sealed_series_that_cannot_be_read_is_not_overwritten(client):
    """Its exact name is only in the ciphertext, so the upload is stored beside it."""
    from tests.test_tno_one_way_measurements import _rows, _sealed_batch

    send, fid = await _sealed_batch("damaged-sealed-upload@example.com")
    await send(client, ("Ketones", 10, 0.1, True))
    [row] = await _rows(fid)
    damaged = await _damage(row.id)
    assert await send(client, ("Ketones", 10, 0.2, True)) == [("Ketones", 0.2)]
    await send(client, ("Ketones", 10, 0.3, True))
    assert len(await _rows(fid)) == 2
    assert await _stored(row.id) == damaged


@pytest.mark.parametrize("packed", [True, False])
async def test_a_file_import_leaves_out_what_unreadable_data_may_hold(
    rclient,  # noqa: F811
    monkeypatch,
    packed,
):
    from tests.test_import_issue_flow import _commit, _scripted, _upload

    token, unit, member, integration_id = await _connected(rclient, "damaged-import@example.com")
    at = [OLD + datetime.timedelta(minutes=i) for i in range(24)]
    await put(integration_id, [sample(t, 60) for t in at])
    if packed:
        assert (await _compact(unit)).rows_packed == 24
        await _damage_chunk(unit)
    else:
        async with db.SessionLocal() as session:
            ids = (await session.scalars(select(Measurement.id))).all()
        for reading_id in ids:
            await _damage(reading_id)
    before = await _all_stored(unit)

    later = [at[-1] + datetime.timedelta(minutes=i) for i in (5, 6)]
    lines = ["date,metric,value,unit"]
    lines += [f"{t.isoformat()},heart_rate,61,bpm" for t in (at[3], at[4], *later)]
    lines.append(f"{at[3].isoformat()},weight,70,kg")
    data = "\n".join(lines).encode()
    warning = "left out 2 reading(s) from a time when stored readings can't be read"

    _scripted(monkeypatch, unit, data)
    preview = await _upload(rclient, token, unit, member, data)
    assert preview.status_code in (200, 201), preview.text
    preview = preview.json()
    assert (preview["staged"], preview["duplicates"], preview["warnings"]) == (3, 0, [warning])
    assert (preview["rows"], preview["rejected"]) == (5, [])
    done = await _commit(rclient, token, unit, preview["run_id"])
    assert done.status_code in (200, 201), done.text
    chunks, times = await _all_stored(unit)
    assert chunks == before[0] and len(times) == len(before[1]) + 3

    _scripted(monkeypatch, unit, data)
    again = await _upload(
        rclient, token, unit, member, data, path="/measurements/import", form="fmt"
    )
    assert again.status_code in (200, 201), again.text
    assert again.json()["created"] == 0
    assert again.json()["errors"][-2:] == ["skipped 3 reading(s) already imported", warning]


async def test_only_the_unreadable_sealed_series_is_left_out_of_an_import(client, monkeypatch):
    """A blind index still names its series; the placeholder of a keyless pull may be any."""
    from app.security.boundary import open_family_cipher
    from app.security.grant_context import with_vault_bundle
    from app.services.measurement_import import existing_reading_keys, plan_import

    reg, integration_id = await _oura(client, monkeypatch, "damaged-sealed-import@example.com")
    await _pull(integration_id, [_named("recovery", 80.0, T1)], _bundle(reg))
    await _pull(integration_id, [_named("sleep", 80.0, T2)], None)
    rows = await _tno_rows(reg["family_id"])
    for row in rows:
        await _damage(row.id)
    samples = [_named(name, 50.0, t) for t in (T1, T2) for name in ("recovery", "strain")]
    family_id = reg["family_id"]
    async with db.SessionLocal() as session:
        with with_vault_bundle(_bundle(reg)):
            async with open_family_cipher(
                session, family_id, Principal.worker("test"), reason="test"
            ) as cipher:
                existing, unreadable = await existing_reading_keys(
                    session,
                    family_id=family_id,
                    member_id=rows[0].member_id,
                    cipher=cipher,
                    start=T1,
                    end=T2,
                )
                plan = plan_import(samples, existing=existing, max_rows=9, unreadable=unreadable)
    assert [(r.custom_metric, r.measured_at) for r in plan.staged] == [("strain", T1)]
    assert (plan.unreadable, plan.duplicates) == (3, 0)


async def test_a_paused_rebuild_is_tried_again_after_a_week(rclient, monkeypatch):  # noqa: F811
    from app.worker import main as worker

    monkeypatch.setattr(worker, "SessionLocal", db.SessionLocal)
    token, unit, member = await _register(rclient, "damaged-retry@example.com")
    fid = uuid.UUID(unit)
    bad = (await _save(rclient, token, unit, _body(member, BASE, 60)))["id"]
    await _damage(bad)
    await _save(rclient, token, unit, _body(member, BASE + datetime.timedelta(minutes=1), 61))

    async def waiting():
        async with db.SessionLocal() as session:
            return await svc.families_needing_rollups(session)

    async def a_week_passes():
        async with db.SessionLocal() as session:
            await session.execute(
                update(ClinicalDataRepairState).values(
                    updated_at=datetime.datetime.now(tz=datetime.UTC) - svc.ROLLUP_PAUSE
                )
            )
            await session.commit()

    await worker.rollup_backfill({})
    assert await waiting() == []
    # Still damaged a week later: one more try, and it rests again.
    await a_week_passes()
    assert await waiting() == [fid]
    await worker.rollup_backfill({})
    assert await waiting() == []
    assert await _complete(unit) is False
    r = await rclient.delete(f"/families/{unit}/measurements/{bad}", headers=_auth(token))
    assert r.status_code == 204, r.text
    await a_week_passes()
    await worker.rollup_backfill({})
    assert await _complete(unit) is True


async def test_compaction_still_stops_when_the_family_key_does_not_open(rclient, monkeypatch):  # noqa: F811
    from cryptography.exceptions import InvalidTag

    from app.services import measurement_compaction

    _, unit, _, integration_id = await _connected(rclient, "wrong-master-key@example.com")
    await put(integration_id, [sample(OLD + datetime.timedelta(minutes=i), 60) for i in range(24)])

    def refuse(*args, **kwargs):
        raise InvalidTag

    monkeypatch.setattr(measurement_compaction, "open_family_cipher", refuse)
    with pytest.raises(InvalidTag):
        await _compact(unit)
