"""Canonical readers under concurrent compaction, repair, edit and rotation.

The schedules seed 60 real observations (the clinical fixture's five value/unit pairs
twelve times: 36 mmol/L + 24 mg/dL, so both source-unit groups meet
``MIN_READINGS_PER_CHUNK``), pause a real reader at a named point, commit a concurrent
writer on a separate connection, check the writer's effect from an independent observer,
then release the reader. Pause wrappers call the real operation; they only change
scheduling. The ``pg`` tests need a migrated PostgreSQL — ``DM_TEST_DATABASE_URL`` or the
``DM_DATABASE_URL`` that ``pg_client`` and CI's ``-m pg`` lane use (each test writes only its own
fresh family; nothing is dropped). A host skip is not race evidence.

The two tests without the ``pg`` mark run the same seed, compaction, header-0 repair and
correction helpers in order on SQLite. They prove the helpers and the expected tuples,
never the isolation behaviour.
"""

from __future__ import annotations

import asyncio
import csv
import datetime
import io
import json
import os
import uuid
import zipfile
from contextlib import asynccontextmanager

import pytest
from sqlalchemy import event, func, select, text, update

from app import db
from app.models.measurement import (
    Measurement,
    MeasurementChunk,
    MeasurementDailyRollup,
    MetricType,
    ObservationSource,
)
from app.security.boundary import open_family_cipher
from app.security.principal import Principal
from app.services import measurement_export
from app.services.measurement import (
    MeasurementDataUnreadable,
    MeasurementValue,
    _utc_us,
    measurement_computation,
    read_series,
    write_measurement_value,
)
from app.services.measurement_units import measurement_original_unit
from tests.recent_auth_cases import proof_headers
from tests.test_clinical_correctness import CLINICAL_BOUNDS, FIXTURE
from tests.test_measurement_export import _auth, _ctx

UTC = datetime.UTC
SEED_START = datetime.datetime(2026, 10, 16, 8, tzinfo=UTC)
SEED_CREATED_AT = datetime.datetime(2026, 10, 17, tzinfo=UTC)
COMPACT_NOW = datetime.datetime(2027, 2, 15, tzinfo=UTC)
BOUNDS = (
    datetime.datetime.fromisoformat(CLINICAL_BOUNDS["start"]),
    datetime.datetime.fromisoformat(CLINICAL_BOUNDS["end"]),
)
READER = Principal.worker("canonical-reader-schedule")
REACH, FINISH = 10, 30

needs_pg = pytest.mark.skipif(
    "postgresql"
    not in (os.environ.get("DM_TEST_DATABASE_URL") or os.environ.get("DM_DATABASE_URL", "")),
    reason="requires a migrated PostgreSQL (DM_TEST_DATABASE_URL or DM_DATABASE_URL)",
)


def _num(value) -> float | None:
    return None if value in (None, "") else round(float(value), 9)


def reading_tuple(row, reading: MeasurementValue) -> tuple:
    """(instant us, original value, value2, original spelling, canonical value, unit)."""
    computed = measurement_computation(row, reading)
    spelling = measurement_original_unit(row.metric_type, row.unit, row.original_unit)
    return (
        _utc_us(row.measured_at),
        _num(reading.value),
        _num(reading.value2),
        spelling if spelling is not None else row.unit,
        _num(computed.value) if computed else None,
        computed.unit if computed else None,
    )


def csv_tuples(body: str) -> list[tuple]:
    return sorted(
        (
            _utc_us(datetime.datetime.fromisoformat(r["measured_at"])),
            _num(r["entered_value"]),
            _num(r["entered_value2"]),
            r["entered_unit"],
            _num(r["value"]),
            r["unit"] or None,
        )
        for r in csv.DictReader(io.StringIO(body))
    )


def archive_tuples(blob: bytes) -> list[tuple]:
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        rows = json.loads(archive.read("data/measurements.json"))
    return sorted(
        (
            _utc_us(datetime.datetime.fromisoformat(r["measured_at"])),
            _num(r["value"]),
            _num(r.get("value2")),
            r.get("original_unit") or r["unit"],
            _num(r.get("canonical_value")),
            r.get("canonical_unit"),
        )
        for r in rows
        if r["metric_type"] == "blood_glucose"
    )


def canonical_sum(tuples: list[tuple]) -> float:
    return round(sum(t[4] for t in tuples if t[4] is not None), 6)


async def seed_pg_clinical_rows(client, token, fid, member) -> list[tuple]:
    """The five fixture pairs twelve times, five minutes apart from 08:00Z, as device
    readings through the real batch writer; only ``created_at`` is set afterwards so the
    rows have settled for compaction. Returns the captured observation tuples."""
    readings = []
    for i in range(60):
        source = FIXTURE["readings"][i % 5]
        readings.append(
            {
                "member_id": member,
                "metric_type": "blood_glucose",
                "unit": source["unit"],
                "value": source["value"],
                "measured_at": (SEED_START + datetime.timedelta(minutes=5 * i)).isoformat(),
            }
        )
    response = await client.post(
        f"/families/{fid}/measurements/batch",
        headers=_auth(token),
        json={"source": "device", "measurements": readings},
    )
    assert response.status_code == 201, response.text
    async with db.SessionLocal() as session:
        await session.execute(
            update(Measurement)
            .where(Measurement.family_id == uuid.UUID(fid))
            .values(created_at=SEED_CREATED_AT)
        )
        await session.commit()
    tuples = await read_tuples(fid, member)
    assert len(tuples) == 60 and len({t[0] for t in tuples}) == 60
    assert sum(t[3] == "mmol/L" for t in tuples) == 36
    assert sum(t[3] == "mg/dL" for t in tuples) == 24
    assert canonical_sum(tuples) == 454.8
    return tuples


async def read_tuples(fid, member, *, session=None, isolation=None) -> list[tuple]:
    """Read through the shared reader with a read-only cipher (the family lock's shared mode)."""

    async def run(s):
        if isolation is not None:
            await s.connection(execution_options={"isolation_level": isolation})
        async with open_family_cipher(
            s, uuid.UUID(fid), READER, reason="canonical reader schedule", for_write=False
        ) as cipher:
            result = await read_series(
                s,
                family_id=uuid.UUID(fid),
                cipher=cipher,
                member_id=uuid.UUID(member),
                metric_type=MetricType.blood_glucose,
                start=BOUNDS[0],
                end=BOUNDS[1],
            )
        return sorted(reading_tuple(row, reading) for row, reading in result.items)

    if session is not None:
        return await run(session)
    async with db.SessionLocal() as s:
        try:
            return await run(s)
        finally:
            await s.commit()


async def compact_fixture(fid) -> None:
    from app.services.measurement_compaction import compact_family

    async with db.SessionLocal() as session:
        await compact_family(session, uuid.UUID(fid), mode="on", now=COMPACT_NOW)


async def storage(fid) -> tuple[int, list[tuple[uuid.UUID, str | None, int | None]]]:
    """(row count, sorted chunk (id, unit, header)) from an independent connection."""
    async with db.SessionLocal() as s:
        rows = await s.scalar(
            select(func.count())
            .select_from(Measurement)
            .where(Measurement.family_id == uuid.UUID(fid))
        )
        chunks = (
            await s.execute(
                select(
                    MeasurementChunk.id, MeasurementChunk.unit, MeasurementChunk.canonical_version
                )
                .where(MeasurementChunk.family_id == uuid.UUID(fid))
                .order_by(MeasurementChunk.unit)
            )
        ).all()
    return int(rows or 0), [tuple(c) for c in chunks]


async def set_chunk_headers_zero(fid) -> None:
    """Mark every packed chunk as a pre-canonical (header 0) chunk awaiting repair."""
    from app.models.clinical_data_repair import ClinicalDataRepairState
    from app.services.measurement_canonical_repair import REPAIR_KEY
    from tests.test_measurement_canonical_repair import state_for

    family = uuid.UUID(fid)
    async with db.SessionLocal() as s:
        await s.execute(
            update(MeasurementChunk)
            .where(MeasurementChunk.family_id == family)
            .values(canonical_version=0)
        )
        state = await state_for(s, family)
        if state is None:
            s.add(
                ClinicalDataRepairState(
                    family_id=family, repair_key=REPAIR_KEY, phase="chunks", registry_version=1
                )
            )
        else:
            state.phase, state.cursor = "chunks", None
        await s.commit()


async def repair_attempt(fid) -> dict:
    from app.services.measurement_canonical_repair import (
        REPAIR_PRINCIPAL,
        backfill_measurement_canonical,
    )

    async with db.SessionLocal() as s:
        result = await backfill_measurement_canonical(s, uuid.UUID(fid), REPAIR_PRINCIPAL)
        await s.commit()
    return result


async def repair_fixture(fid) -> None:
    result = await repair_attempt(fid)
    assert result["phase"] == "complete", result


async def repair_excluded_by_paused_reader(fid, old) -> None:
    """A paused reader holds the family crypto lock's SHARED mode, so the repair's
    exclusive chunk rewrite cannot run: it does not complete and no chunk is replaced."""
    result = await repair_attempt(fid)
    assert result["phase"] != "complete", result
    assert (await storage(fid))[1] == old


async def correct_packed_sample(fid, member, at: datetime.datetime) -> None:
    """An archive-mode row at a packed sample's full dedup identity (device, no source id
    or app, mg/dL) whose 99999 mg/dL is a historical hard-bound refusal (unconvertible)."""
    async with db.SessionLocal() as session:
        row = Measurement(
            id=uuid.uuid4(),
            family_id=uuid.UUID(fid),
            member_id=uuid.UUID(member),
            metric_type=MetricType.blood_glucose,
            unit="mg/dL",
            measured_at=at,
            source=ObservationSource.device,
            value_ciphertext=b"",
        )
        async with open_family_cipher(
            session, row.family_id, Principal.worker("test"), reason="correction fixture"
        ) as cipher:
            write_measurement_value(
                cipher, row, reading=MeasurementValue(99999, None, None), mode="archive"
            )
        session.add(row)
        await session.commit()


def corrected(tuples: list[tuple], at: datetime.datetime) -> list[tuple]:
    us = _utc_us(at)
    return sorted((us, 99999.0, None, "mg/dL", None, None) if t[0] == us else t for t in tuples)


async def export_csv(client, token, fid, member) -> str:
    response = await client.get(
        f"/families/{fid}/measurements/export.csv",
        headers=await proof_headers(client, _auth(token), fid),
        params={"member_id": member, **CLINICAL_BOUNDS},
    )
    assert response.status_code == 200, response.text
    return response.text


async def summary(client, token, fid, member) -> dict:
    response = await client.get(
        f"/families/{fid}/measurements/summary",
        headers=_auth(token),
        params={"member_id": member, "metric_type": "blood_glucose", **CLINICAL_BOUNDS},
    )
    assert response.status_code == 200, response.text
    return response.json()[0]


# -- scheduling helpers ------------------------------------------------------------------


async def reach(task: asyncio.Task, reached: asyncio.Event) -> None:
    """Wait until the paused operation reports its pause point, surfacing an early failure."""
    waiter = asyncio.ensure_future(reached.wait())
    try:
        done, _ = await asyncio.wait(
            {task, waiter}, timeout=REACH, return_when=asyncio.FIRST_COMPLETED
        )
    finally:
        waiter.cancel()
    if task in done:
        task.result()
        raise AssertionError("the operation finished before its pause point")
    assert reached.is_set(), "the operation never reached its pause point"


async def blocked_by(holder_pid: int, task: asyncio.Task) -> None:
    """Wait until another backend waits on an advisory lock ``holder_pid`` holds, while
    ``task`` (the operation on that backend) is still pending."""
    async with asyncio.timeout(REACH), db.SessionLocal() as observer:
        while True:
            waiting = await observer.scalar(
                text(
                    "SELECT count(*) FROM pg_stat_activity WHERE wait_event = 'advisory' "
                    "AND :holder = ANY(pg_blocking_pids(pid))"
                ),
                {"holder": holder_pid},
            )
            if waiting:
                assert not task.done(), "the writer finished while the reader held its lock"
                return
            if task.done():
                task.result()
                raise AssertionError("the writer finished without waiting for the reader")
            # pg_stat_activity is a per-transaction snapshot: end it to see the next poll.
            await observer.rollback()
            await asyncio.sleep(0.05)


async def join(*tasks: asyncio.Task | None):
    live = [t for t in tasks if t is not None]
    try:
        return await asyncio.wait_for(asyncio.gather(*live), FINISH)
    finally:
        for t in live:
            if not t.done():
                t.cancel()
        await asyncio.gather(*live, return_exceptions=True)


def pause_export_after_rows(monkeypatch, reached, release, seen) -> None:
    """Pause the real CSV builder after its row pass, before its chunk pass."""
    write_rows = measurement_export._write_rows

    async def paused(session, cipher, writer, row_filters, custom_metric=None):
        await write_rows(session, cipher, writer, row_filters, custom_metric)
        seen["isolation"] = await (await session.connection()).get_isolation_level()
        reached.set()
        await asyncio.wait_for(release.wait(), FINISH)

    monkeypatch.setattr(measurement_export, "_write_rows", paused)


def is_row_select(statement) -> bool:
    """The row SELECT that buffers ciphertext — not the read-budget id/time probe that
    ``read_series`` runs first (pausing there lets the edit land before any value is read)."""
    sql = str(statement)
    return sql.lstrip().upper().startswith("SELECT") and (
        "FROM measurements" in sql
        and "measurement_chunks" not in sql
        and "measurements.value_ciphertext" in sql
    )


def pause_after_row_select(monkeypatch, session, reached, release, holder=None) -> None:
    """Pause ONE session after its real measurement-row SELECT has buffered its result.
    ``holder`` (a dict) receives the paused backend's ``pid``: it holds the family lock."""
    execute = session.execute
    state = {"paused": False}

    async def paused(statement, *args, **kwargs):
        result = await execute(statement, *args, **kwargs)
        if not state["paused"] and is_row_select(statement):
            state["paused"] = True
            if holder is not None:
                holder["pid"] = (await execute(text("SELECT pg_backend_pid()"))).scalar_one()
            reached.set()
            await asyncio.wait_for(release.wait(), FINISH)
        return result

    monkeypatch.setattr(session, "execute", paused)


def record_exploded_chunks(monkeypatch, seen: list) -> None:
    """Record every chunk id the CSV builder decrypts, through the real ``explode_chunk``."""
    explode = measurement_export.explode_chunk

    def recording(cipher, chunk):
        seen.append(chunk.id)
        return explode(cipher, chunk)

    monkeypatch.setattr(measurement_export, "explode_chunk", recording)


@asynccontextmanager
async def gate():
    reached, release = asyncio.Event(), asyncio.Event()
    try:
        yield reached, release
    finally:
        release.set()


# -- SQLite proofs of the helpers (sequential; no isolation claim) -----------------------


@pytest.mark.asyncio
async def test_sixty_row_seed_packs_into_two_unit_chunks_with_identical_exports(
    client, monkeypatch
):
    token, fid, member = await _ctx(client, f"pg-reader-seed-{uuid.uuid4().hex}@example.com")
    seeded = await seed_pg_clinical_rows(client, token, fid, member)
    assert csv_tuples(await export_csv(client, token, fid, member)) == seeded
    await compact_fixture(fid)
    rows, chunks = await storage(fid)
    assert rows == 0 and [c[1] for c in chunks] == ["mg/dL", "mmol/L"]
    assert await read_tuples(fid, member) == seeded
    assert csv_tuples(await export_csv(client, token, fid, member)) == seeded
    # The pause helper finds the reader's row SELECT on an ordinary session.
    async with gate() as (reached, release):
        release.set()
        async with db.SessionLocal() as s:
            pause_after_row_select(monkeypatch, s, reached, release)
            assert await read_tuples(fid, member, session=s) == seeded
            await s.commit()
        assert reached.is_set()


@pytest.mark.asyncio
async def test_header_zero_repair_and_correction_keep_sixty_originals(client):
    token, fid, member = await _ctx(client, f"pg-reader-repair-{uuid.uuid4().hex}@example.com")
    seeded = await seed_pg_clinical_rows(client, token, fid, member)
    await compact_fixture(fid)
    at = SEED_START + datetime.timedelta(minutes=5)  # the first packed 90.091 mg/dL
    assert next(t for t in seeded if t[0] == _utc_us(at))[1:4] == (90.091, None, "mg/dL")
    await correct_packed_sample(fid, member, at)
    await set_chunk_headers_zero(fid)
    expected = corrected(seeded, at)
    assert csv_tuples(await export_csv(client, token, fid, member)) == expected
    _, old = await storage(fid)
    await repair_fixture(fid)
    _, new = await storage(fid)
    assert {c[0] for c in old}.isdisjoint({c[0] for c in new})
    assert {c[2] for c in new} == {1}
    exported = csv_tuples(await export_csv(client, token, fid, member))
    assert exported == expected and len(exported) == 60
    assert canonical_sum(exported) == 449.8
    s = await summary(client, token, fid, member)
    assert (s["n"], s["n_total"], s["excluded_unconvertible"]) == (59, 60, 1)
    assert s["mean"] == pytest.approx(449.8 / 59)


# -- real PostgreSQL schedules ------------------------------------------------------------


@pytest.mark.pg
@needs_pg
@pytest.mark.parametrize("repeat", range(3))
@pytest.mark.asyncio
async def test_pg_csv_snapshot_survives_header_zero_repair(pg_client, monkeypatch, repeat):
    token, fid, member = await _ctx(pg_client, f"pg-csv-h0-{uuid.uuid4().hex}@example.com")
    seeded = await seed_pg_clinical_rows(pg_client, token, fid, member)
    await compact_fixture(fid)
    await set_chunk_headers_zero(fid)
    _, old = await storage(fid)
    assert len(old) == 2 and {c[2] for c in old} == {0}
    seen: dict = {}
    decrypted: list = []
    record_exploded_chunks(monkeypatch, decrypted)
    async with gate() as (reached, release):
        pause_export_after_rows(monkeypatch, reached, release, seen)
        task = asyncio.create_task(export_csv(pg_client, token, fid, member))
        try:
            await reach(task, reached)
            await repair_excluded_by_paused_reader(fid, old)
        finally:
            release.set()
        (paused,) = await join(task)
    # With the export finished, the repair replaces both chunks.
    await repair_fixture(fid)
    _, current = await storage(fid)
    assert {c[0] for c in old}.isdisjoint({c[0] for c in current})
    assert {c[2] for c in current} == {1}
    assert seen["isolation"] == "REPEATABLE READ"
    # The paused export decrypted the OLD header-0 chunks from its snapshot...
    assert set(decrypted) == {c[0] for c in old}
    assert csv_tuples(paused) == seeded
    assert canonical_sum(csv_tuples(paused)) == 454.8
    # ...and the next export decrypts the NEW replacement chunks, not a cached spool.
    decrypted.clear()
    assert csv_tuples(await export_csv(pg_client, token, fid, member)) == seeded
    assert set(decrypted) == {c[0] for c in current}


@pytest.mark.pg
@needs_pg
@pytest.mark.parametrize("repeat", range(3))
@pytest.mark.asyncio
async def test_pg_corrected_excluded_row_keeps_ownership_during_repair(
    pg_client, monkeypatch, repeat
):
    token, fid, member = await _ctx(pg_client, f"pg-csv-own-{uuid.uuid4().hex}@example.com")
    seeded = await seed_pg_clinical_rows(pg_client, token, fid, member)
    await compact_fixture(fid)
    at = SEED_START + datetime.timedelta(minutes=5)
    await correct_packed_sample(fid, member, at)
    await set_chunk_headers_zero(fid)
    expected = corrected(seeded, at)
    _, old = await storage(fid)
    seen: dict = {}
    decrypted: list = []
    record_exploded_chunks(monkeypatch, decrypted)
    async with gate() as (reached, release):
        pause_export_after_rows(monkeypatch, reached, release, seen)
        task = asyncio.create_task(export_csv(pg_client, token, fid, member))
        try:
            await reach(task, reached)
            await repair_excluded_by_paused_reader(fid, old)
        finally:
            release.set()
        (paused,) = await join(task)
    await repair_fixture(fid)
    _, current = await storage(fid)
    assert {c[2] for c in current} == {1}
    assert {c[0] for c in old}.isdisjoint({c[0] for c in current})
    assert set(decrypted) == {c[0] for c in old}
    decrypted.clear()
    following = await export_csv(pg_client, token, fid, member)
    assert set(decrypted) == {c[0] for c in current}
    for body in (paused, following):
        exported = csv_tuples(body)
        assert exported == expected and len(exported) == 60
        assert sum(t[4] is None for t in exported) == 1
        assert canonical_sum(exported) == 449.8
    s = await summary(pg_client, token, fid, member)
    assert (s["n"], s["n_total"], s["excluded_unconvertible"]) == (59, 60, 1)
    assert s["mean"] == pytest.approx(449.8 / 59)
    assert await read_tuples(fid, member) == expected


@pytest.mark.pg
@needs_pg
@pytest.mark.parametrize("repeat", range(3))
@pytest.mark.asyncio
async def test_pg_edit_between_row_fetch_and_hydration_keeps_both_lanes_paired(
    pg_client, monkeypatch, repeat
):
    token, fid, member = await _ctx(pg_client, f"pg-edit-pair-{uuid.uuid4().hex}@example.com")
    at = SEED_START.isoformat()
    response = await pg_client.post(
        f"/families/{fid}/measurements",
        headers=_auth(token),
        json={
            "member_id": member,
            "metric_type": "blood_glucose",
            "unit": "mg/dL",
            "value": 90.091,
            "measured_at": at,
        },
    )
    assert response.status_code == 201, response.text
    mid = response.json()["id"]
    us = _utc_us(SEED_START)
    async with db.SessionLocal() as s:
        old_cipher = await s.scalar(
            select(Measurement.value_ciphertext).where(Measurement.id == uuid.UUID(mid))
        )
    async with gate() as (reached, release):
        async with db.SessionLocal() as reader:
            holder: dict = {}
            pause_after_row_select(monkeypatch, reader, reached, release, holder)
            task = asyncio.create_task(read_tuples(fid, member, session=reader))
            edit = None
            try:
                await reach(task, reached)
                # The read holds the family crypto lock's SHARED mode until its
                # transaction ends, so the writer's exclusive lock waits for it: the edit
                # cannot land between the row fetch and hydration. (Awaiting the PATCH here,
                # as this test once did, deadlocked the PG lane for six hours.)
                edit = asyncio.create_task(
                    pg_client.patch(
                        f"/families/{fid}/measurements/{mid}",
                        headers=_auth(token),
                        json={"value": 180.182, "unit": "mg/dL"},
                    )
                )
                await blocked_by(holder["pid"], edit)
            finally:
                release.set()
            (accepted,) = await join(task)
            await reader.commit()
        (edited,) = await join(edit)
    assert edited.status_code == 200, edited.text
    async with db.SessionLocal() as observer:
        assert (
            await observer.scalar(
                select(Measurement.value_ciphertext).where(Measurement.id == uuid.UUID(mid))
            )
            != old_cipher
        )
    # The paused read is the coherent old pair; the next read is the coherent new one.
    assert accepted == [(us, 90.091, None, "mg/dL", 5.0, "mmol/L")]
    assert await read_tuples(fid, member) == [(us, 180.182, None, "mg/dL", 10.0, "mmol/L")]


@pytest.mark.pg
@needs_pg
@pytest.mark.parametrize("repeat", range(3))
@pytest.mark.parametrize("isolation", ["READ COMMITTED", "REPEATABLE READ"])
@pytest.mark.asyncio
async def test_pg_rotation_between_row_and_chunk_reads_is_coherent_or_typed_unreadable(
    pg_client, monkeypatch, isolation, repeat
):
    from app.security.rotation import rotate_family_dek

    token, fid, member = await _ctx(pg_client, f"pg-rotate-read-{uuid.uuid4().hex}@example.com")
    seeded = await seed_pg_clinical_rows(pg_client, token, fid, member)
    await compact_fixture(fid)
    extra_at = SEED_START - datetime.timedelta(hours=1)
    response = await pg_client.post(
        f"/families/{fid}/measurements",
        headers=_auth(token),
        json={
            "member_id": member,
            "metric_type": "blood_glucose",
            "unit": "mmol/L",
            "value": 6.5,
            "measured_at": extra_at.isoformat(),
        },
    )
    assert response.status_code == 201, response.text
    expected = sorted([*seeded, (_utc_us(extra_at), 6.5, None, "mmol/L", 6.5, "mmol/L")])
    outcome: dict = {}

    async def rotate() -> None:
        async with db.SessionLocal() as rotating:
            await rotate_family_dek(rotating, uuid.UUID(fid), Principal.worker("rotate"))
            await rotating.commit()

    async with gate() as (reached, release):
        async with db.SessionLocal() as reader:
            holder: dict = {}
            pause_after_row_select(monkeypatch, reader, reached, release, holder)
            task = asyncio.create_task(
                read_tuples(fid, member, session=reader, isolation=isolation)
            )
            rotation = None
            try:
                await reach(task, reached)
                # The read holds the family crypto lock's SHARED mode and rotation
                # takes it EXCLUSIVELY, so the rotation waits for the reader: rows and chunks
                # are read under one DEK at either isolation level. (Awaiting the rotation
                # here deadlocked the PG lane.)
                rotation = asyncio.create_task(rotate())
                await blocked_by(holder["pid"], rotation)
            finally:
                release.set()
            try:
                (outcome["tuples"],) = await join(task)
            except MeasurementDataUnreadable:
                outcome["unreadable"] = True
            await reader.rollback()
        await join(rotation)
    # Never a partial list, an original-number aggregate or a mixed-epoch refusal.
    assert outcome == {"tuples": expected}
    assert await read_tuples(fid, member) == expected


@pytest.mark.pg
@needs_pg
@pytest.mark.parametrize("repeat", range(3))
@pytest.mark.asyncio
async def test_pg_archive_snapshot_has_one_canonical_observation_during_compaction(
    pg_client, monkeypatch, repeat
):
    """Amended 2026-10-26: ``build_portable_archive`` commits the caller's session and collects
    through its OWN internal session holding the family crypto lock, so compaction
    cannot commit inside the collection. The pause therefore wraps the real ``_collect`` and
    stops that internal session after its measurement-row SELECT. The proof is that a compaction
    attempted there packs nothing, the archive keeps exactly the 60 paired observations, and the
    post-release compaction yields the same archive. There is no caller-owned snapshot claim."""
    from app.export import portable as portable_module
    from app.export.portable import build_portable_archive
    from app.services.feature_flags import PolicyActor

    token, fid, member = await _ctx(pg_client, f"pg-archive-snap-{uuid.uuid4().hex}@example.com")
    seeded = await seed_pg_clinical_rows(pg_client, token, fid, member)
    as_of = datetime.datetime(2026, 10, 17, 9, tzinfo=UTC)

    async def build(session) -> bytes:
        spool, _ = await build_portable_archive(
            session,
            uuid.UUID(fid),
            Principal.worker("archive-snapshot"),
            now=as_of,
            export_actor=PolicyActor(None, export_mode="operator"),
        )
        try:
            return spool.read()
        finally:
            spool.close()

    collect = portable_module._collect
    inner: dict = {}

    async def pausing_collect(reading, *args, **kwargs):
        # The internal, family-locked session: pause it after its real measurement-row SELECT.
        inner["session"] = reading
        pause_after_row_select(monkeypatch, reading, reached, release)
        return await collect(reading, *args, **kwargs)

    async with gate() as (reached, release):
        monkeypatch.setattr(portable_module, "_collect", pausing_collect)
        async with db.SessionLocal() as archiving:
            task = asyncio.create_task(build(archiving))
            try:
                await reach(task, reached)
                await compact_fixture(fid)
                rows, chunks = await storage(fid)
                assert (rows, chunks) == (60, [])
            finally:
                release.set()
            (blob,) = await join(task)
            await archiving.commit()
    assert inner["session"] is not None
    monkeypatch.setattr(portable_module, "_collect", collect)
    assert archive_tuples(blob) == seeded and canonical_sum(archive_tuples(blob)) == 454.8
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["measurement_units"]["registry_version"] == 1
        assert any(n.startswith("viewer/data/measurements-") for n in archive.namelist())
    await compact_fixture(fid)
    rows, chunks = await storage(fid)
    assert rows == 0 and len(chunks) == 2
    async with db.SessionLocal() as again:
        assert archive_tuples(await build(again)) == seeded
        await again.commit()


@pytest.mark.pg
@needs_pg
@pytest.mark.parametrize("repeat", range(3))
@pytest.mark.asyncio
async def test_pg_pending_read_has_no_primary_update_or_checkpoint_change(pg_client, repeat):
    from app.models.clinical_data_repair import ClinicalDataRepairState

    token, fid, member = await _ctx(pg_client, f"pg-pending-read-{uuid.uuid4().hex}@example.com")
    seeded = await seed_pg_clinical_rows(pg_client, token, fid, member)
    await compact_fixture(fid)
    current = await read_tuples(fid, member)
    await set_chunk_headers_zero(fid)
    family = uuid.UUID(fid)

    async def snapshot():
        async with db.SessionLocal() as s:
            rows = (
                await s.execute(
                    select(
                        Measurement.id,
                        Measurement.canonical_status,
                        Measurement.canonical_version,
                        func.md5(Measurement.value_ciphertext),
                    ).where(Measurement.family_id == family)
                )
            ).all()
            chunks = (
                await s.execute(
                    select(
                        MeasurementChunk.id,
                        MeasurementChunk.canonical_version,
                        func.md5(MeasurementChunk.payload_ciphertext),
                    ).where(MeasurementChunk.family_id == family)
                )
            ).all()
            rollups = await s.scalar(
                select(func.count())
                .select_from(MeasurementDailyRollup)
                .where(MeasurementDailyRollup.family_id == family)
            )
            states = (
                await s.execute(
                    select(
                        ClinicalDataRepairState.phase,
                        ClinicalDataRepairState.cursor,
                        ClinicalDataRepairState.processed_count,
                    ).where(ClinicalDataRepairState.family_id == family)
                )
            ).all()
        return sorted(map(tuple, rows)), sorted(map(tuple, chunks)), rollups, states

    before = await snapshot()
    writes: list[str] = []
    guarded = ("measurements", "measurement_chunks", "measurement_daily_rollups")
    guarded += ("clinical_data_repair_state",)

    def watch(conn, cursor, statement, parameters, context, executemany):
        verb = statement.lstrip().split(" ", 1)[0].upper()
        if verb in ("INSERT", "UPDATE", "DELETE") and any(t in statement for t in guarded):
            writes.append(statement)

    async with db.SessionLocal() as reader:
        connection = await reader.connection()
        event.listen(connection.sync_connection, "before_cursor_execute", watch)
        try:
            assert await read_tuples(fid, member, session=reader) == current == seeded
            await reader.commit()  # the boundary audit is allowed and is not a repair write
        finally:
            event.remove(connection.sync_connection, "before_cursor_execute", watch)
    s = await summary(pg_client, token, fid, member)
    assert (s["n"], s["n_total"]) == (60, 60) and s["mean"] == pytest.approx(7.58)
    assert writes == []
    assert await snapshot() == before
