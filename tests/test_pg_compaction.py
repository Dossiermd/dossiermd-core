"""Measurement compaction concurrency — Postgres-only lane (see the `pg_client` fixture).

The SQLite harness dialect-guards every locking primitive into a no-op (advisory
xact locks, FOR UPDATE SKIP LOCKED, FOR SHARE), so the compactor's concurrency
story — the exact properties that keep interleaved writers from losing or
resurrecting readings — is provable only against a real Postgres. This lane turns
the compaction design's claims into executing
assertions:

1. DEK rotation and compaction are mutually excluded by the per-family advisory
   lock, in BOTH directions — and a chunk written before a rotation still
   decrypts after it (the ENCRYPTED_MODELS registry re-encrypted it).
2. A concurrent uncommitted user DELETE's row is skipped by the claim
   (SKIP LOCKED) — the deleted reading is never packed, i.e. never resurrected.
3. A concurrent INSERT and pack obey the family lock in both orderings: a pack
   skips an uncommitted writer, and a writer waits for an uncommitted pack.
4. An old batch overwrite waits for an uncommitted pack before probing chunks,
   so changing source_app replaces the packed sample without duplicating it.

Data is additive + unique-per-run (no schema teardown), like the rest of the lane.
"""

from __future__ import annotations

import asyncio
import datetime
import uuid

import pytest
from sqlalchemy import delete, func, select, text, update

from app import db
from app.models.measurement import Measurement, MeasurementChunk, MetricType, ObservationSource
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.security.rotation import rotate_family_dek
from app.services.measurement import MeasurementValue, create_measurement
from app.services.measurement_compaction import compact_family
from tests.account_acceptance import valid_acceptance

pytestmark = pytest.mark.pg

UTC = datetime.UTC
ALL_TIME = "1900-01-01T00:00:00Z"


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _unique_email(stem: str) -> str:
    return f"{stem}-{uuid.uuid4().hex[:10]}@example.com"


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


def _old_day() -> datetime.date:
    # Pins readings, creation and execution independently.
    return datetime.date(2026, 1, 15)


async def _seed_day(client, token, unit_id, member_id, day: datetime.date, n: int = 30) -> None:
    readings = [
        {
            "member_id": member_id,
            "metric_type": "blood_glucose",
            "unit": "mmol/L",
            "value": 5.0 + (i % 7) * 0.3,
            "measured_at": f"{day.isoformat()}T{6 + i // 12:02d}:{(i * 5) % 60:02d}:00Z",
        }
        for i in range(n)
    ]
    r = await client.post(
        f"/families/{unit_id}/measurements/batch",
        json={"source": "device", "measurements": readings},
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    async with db.SessionLocal() as session:
        await acquire_family_crypto_lock(session, uuid.UUID(unit_id), blocking=True)
        await session.execute(
            update(Measurement)
            .where(Measurement.family_id == uuid.UUID(unit_id))
            .values(created_at=datetime.datetime(2026, 1, 16, 12, tzinfo=UTC))
        )
        await session.commit()


def _now() -> datetime.datetime:
    return datetime.datetime(2026, 5, 15, 12, tzinfo=UTC)


async def _counts(fid: uuid.UUID) -> tuple[int, int]:
    async with db.SessionLocal() as s:
        rows = (
            await s.execute(
                select(func.count()).select_from(Measurement).where(Measurement.family_id == fid)
            )
        ).scalar()
        chunks = (
            await s.execute(
                select(func.count())
                .select_from(MeasurementChunk)
                .where(MeasurementChunk.family_id == fid)
            )
        ).scalar()
    return int(rows or 0), int(chunks or 0)


@pytest.mark.asyncio
async def test_rotation_and_compaction_are_mutually_excluded(pg_client):
    """While one holder has the family crypto lock, compaction skips the
    family (never packs under a retiring DEK) and rotation refuses to start; after
    release both proceed — and a chunk written BEFORE a rotation still decrypts
    AFTER it, proving the rotation registry re-encrypts chunk payloads."""
    token, unit_id, self_id = await _ctx(pg_client, _unique_email("lock"))
    fid = uuid.UUID(unit_id)
    await _seed_day(pg_client, token, unit_id, self_id, _old_day())

    from app.security.recovery import prepare_recovery_wrap

    prepared = await prepare_recovery_wrap(fid)
    manual = await pg_client.post(
        f"/families/{unit_id}/measurements",
        headers=_auth(token),
        json={"member_id": self_id, "metric_type": "weight", "value": 70, "unit": "kg"},
    )
    assert manual.status_code == 201, manual.text

    # Session A holds the per-family advisory xact lock (as rotation would).
    async with db.SessionLocal() as holder:
        assert await acquire_family_crypto_lock(holder, fid) is True

        # Compaction in a second session: family busy → nothing packs.
        async with db.SessionLocal() as sb:
            stats = await compact_family(sb, fid, mode="on", now=_now())
        assert stats.chunks_written == 0 and stats.rows_packed == 0
        assert (await _counts(fid))[1] == 0

        # Rotation waits for the same lock, with a short test-only DB deadline.
        async with db.SessionLocal() as sc:
            await sc.execute(text("SET LOCAL lock_timeout = '100ms'"))
            with pytest.raises(RuntimeError, match="busy"):
                await rotate_family_dek(sc, fid, Principal.worker("test"), prepared=prepared)

        await holder.rollback()  # release the lock

    # Lock released → compaction packs normally.
    async with db.SessionLocal() as s:
        stats = await compact_family(s, fid, mode="on", now=_now())
    assert stats.chunks_written == 1 and stats.rows_packed == 30
    assert await _counts(fid) == (1, 1)

    # Rotate for real, then read the packed day back — the chunk must have been
    # re-encrypted under the new DEK by the ENCRYPTED_MODELS registry.
    async with db.SessionLocal() as s:
        phrase = await rotate_family_dek(s, fid, Principal.worker("test"))
        await s.commit()
    assert phrase  # a fresh recovery phrase was minted

    r = await pg_client.get(
        f"/families/{unit_id}/measurements",
        params={"member_id": self_id, "start": ALL_TIME},
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    assert len(r.json()) == 31  # decrypts both row domains and packed lanes under the rotated DEK
    await _assert_canonical_storage(fid)


@pytest.mark.asyncio
async def test_concurrent_delete_is_skipped_never_resurrected(pg_client):
    """A user DELETE in flight (uncommitted → exclusive row lock) is skipped
    by the claim's FOR UPDATE SKIP LOCKED — the compactor packs the rest and the
    deleted reading does not reappear inside the chunk."""
    token, unit_id, self_id = await _ctx(pg_client, _unique_email("skiplocked"))
    fid = uuid.UUID(unit_id)
    day = _old_day()
    await _seed_day(pg_client, token, unit_id, self_id, day)

    before = (
        await pg_client.get(
            f"/families/{unit_id}/measurements",
            params={"member_id": self_id, "start": ALL_TIME},
            headers=_auth(token),
        )
    ).json()
    assert len(before) == 30
    victim = before[7]

    # Session A: delete one reading, DO NOT commit — the row stays locked.
    async with db.SessionLocal() as sa:
        await sa.execute(delete(Measurement).where(Measurement.id == uuid.UUID(victim["id"])))

        # Session B: compact while the delete is in flight.
        async with db.SessionLocal() as sb:
            stats = await compact_family(sb, fid, mode="on", now=_now())
        assert stats.chunks_written == 1
        assert stats.rows_packed == 29  # the locked row was skipped, not packed

        await sa.commit()  # the user's delete lands

    r = await pg_client.get(
        f"/families/{unit_id}/measurements",
        params={"member_id": self_id, "start": ALL_TIME},
        headers=_auth(token),
    )
    got = r.json()
    assert len(got) == 29
    assert victim["measured_at"] not in {m["measured_at"] for m in got}  # never resurrected
    assert await _counts(fid) == (0, 1)
    await _assert_canonical_storage(fid)


@pytest.mark.asyncio
@pytest.mark.pg_race
@pytest.mark.parametrize("first", ["writer", "compactor"])
async def test_concurrent_insert_survives_the_pack(pg_client, pg_race, monkeypatch, first):
    """Crypto preparation supersedes the old unlocked
    INSERT overlap: writers lock through commit; busy compaction skips. The test
    still requires both orderings and an independent PG witness."""
    from app.services import measurement_compaction

    token, unit_id, self_id = await _ctx(pg_client, _unique_email("insert"))
    fid = uuid.UUID(unit_id)
    day = _old_day()
    await _seed_day(pg_client, token, unit_id, self_id, day)

    held = pg_race.checkpoint("insert-pack-holder")
    held.start.set()
    compacted = asyncio.Event()
    compact_group = measurement_compaction._compact_group

    async with (
        pg_race.participant("writer") as writer,
        pg_race.participant("compactor") as compactor,
    ):

        async def hold_group(session, **kwargs):
            built = await compact_group(session, **kwargs)
            if (
                built
                and kwargs["family_id"] == fid
                and first == "compactor"
                and not held.arrived.is_set()
            ):
                assert session is compactor.session
                await session.flush()
                await held.pause()
            return built

        monkeypatch.setattr(measurement_compaction, "_compact_group", hold_group)

        async def insert():
            if first == "compactor":
                await held.arrived.wait()
            row = await create_measurement(
                writer.session,
                family_id=fid,
                member_id=uuid.UUID(self_id),
                metric_type=MetricType.blood_glucose,
                unit="mmol/L",
                measured_at=datetime.datetime.combine(day, datetime.time(23, 45), tzinfo=UTC),
                reading=MeasurementValue(value=8.8, value2=None, notes=None),
                principal=Principal.worker("test"),
                source=ObservationSource.device,
            )
            row.created_at = datetime.datetime(2026, 1, 16, 12, tzinfo=UTC)
            await writer.session.flush()
            if first == "writer":
                await held.pause()
            await writer.session.commit()

        async def pack():
            if first == "writer":
                await held.arrived.wait()
            stats = await compact_family(compactor.session, fid, mode="on", now=_now())
            assert stats.rows_packed == (0 if first == "writer" else 30)
            assert stats.chunks_written == (0 if first == "writer" else 1)
            compacted.set()

        async def witness():
            await held.arrived.wait()
            if first == "writer":
                await compacted.wait()
                async with pg_race.observer() as observer:
                    assert not await acquire_family_crypto_lock(observer, fid)
            else:
                await pg_race.assert_blocked(writer.pid, compactor.pid)
            assert await _counts(fid) == (30, 0)
            held.release.set()

        try:
            await pg_race.run(insert, pack, witness)
        finally:
            held.release.set()

    assert await _counts(fid) == ((31, 0) if first == "writer" else (1, 1))
    r = await pg_client.get(
        f"/families/{unit_id}/measurements",
        params={"member_id": self_id, "start": ALL_TIME},
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    got = r.json()
    assert len(got) == 31
    assert any(m["value"] == 8.8 for m in got)

    # Once the writer commits, every reading is packed exactly once.
    async with db.SessionLocal() as s:
        stats = await compact_family(s, fid, mode="on", now=_now())
    assert stats.rows_packed == (31 if first == "writer" else 1)
    assert stats.coalesced == (0 if first == "writer" else 1)
    assert await _counts(fid) == (0, 1)
    response = await pg_client.get(
        f"/families/{unit_id}/measurements",
        params={"member_id": self_id, "start": ALL_TIME},
        headers=_auth(token),
    )
    assert response.status_code == 200, response.text
    assert len(response.json()) == 31
    assert sum(row["value"] == 8.8 for row in response.json()) == 1
    await _assert_canonical_storage(fid)


@pytest.mark.asyncio
async def test_batch_overwrite_waits_for_uncommitted_compaction(pg_client, monkeypatch):
    """A negative chunk probe must not miss a pack holding the raw row locks."""
    from app.config import get_settings
    from app.services import measurement_compaction

    monkeypatch.setattr(get_settings(), "measurement_compaction", "on")

    token, unit_id, self_id = await _ctx(pg_client, _unique_email("overwrite-pack"))
    fid = uuid.UUID(unit_id)
    day = _old_day()
    await _seed_day(pg_client, token, unit_id, self_id, day)
    packed = asyncio.Event()
    commit = asyncio.Event()
    holder_pid = None
    compact_group = measurement_compaction._compact_group

    async def hold_group(session, **kwargs):
        nonlocal holder_pid
        built = await compact_group(session, **kwargs)
        if built and kwargs["family_id"] == fid:
            await session.flush()
            holder_pid = await session.scalar(text("SELECT pg_backend_pid()"))
            packed.set()
            await commit.wait()
        return built

    monkeypatch.setattr(measurement_compaction, "_compact_group", hold_group)

    async def pack():
        async with db.SessionLocal() as session:
            return await compact_family(session, fid, mode="on", now=_now())

    compaction = asyncio.create_task(pack())
    overwrite = None
    measured_at = f"{day.isoformat()}T06:00:00Z"
    try:
        await asyncio.wait_for(packed.wait(), timeout=10)
        # The real group has deleted the rows and flushed its chunk, but neither is committed.
        assert await _counts(fid) == (30, 0)
        overwrite = asyncio.create_task(
            pg_client.post(
                f"/families/{unit_id}/measurements/batch",
                headers=_auth(token),
                json={
                    "source": "device",
                    "measurements": [
                        {
                            "member_id": self_id,
                            "metric_type": "blood_glucose",
                            "unit": "mmol/L",
                            "value": 7.0,
                            "measured_at": measured_at,
                            "overwrite": True,
                            "source_app": None,
                        }
                    ],
                },
            )
        )
        # Wait for Postgres itself to confirm blocking, rather than relying on task timing.
        async with db.SessionLocal() as observer, asyncio.timeout(10):
            while not await observer.scalar(
                text(
                    "SELECT EXISTS (SELECT 1 FROM pg_locks "
                    "WHERE NOT granted AND :holder = ANY(pg_blocking_pids(pid)))"
                ),
                {"holder": holder_pid},
            ):
                await asyncio.sleep(0.01)
        commit.set()
        stats = await asyncio.wait_for(compaction, timeout=10)
        response = await asyncio.wait_for(overwrite, timeout=10)
    finally:
        commit.set()
        tasks = [compaction] + ([overwrite] if overwrite is not None else [])
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    assert stats.rows_packed == 30 and stats.chunks_written == 1
    assert response.status_code == 201, response.text
    assert len(response.json()) == 1

    response = await pg_client.get(
        f"/families/{unit_id}/measurements",
        params={"member_id": self_id, "start": ALL_TIME},
        headers=_auth(token),
    )
    assert response.status_code == 200, response.text
    readings = response.json()
    matching = [
        r
        for r in readings
        if datetime.datetime.fromisoformat(r["measured_at"])
        == datetime.datetime.fromisoformat(measured_at)
    ]
    assert len(readings) == 30
    assert len(matching) == 1
    assert matching[0]["value"] == 7.0
    assert matching[0]["source_app"] is None
    assert await _counts(fid) == (1, 1)
    await _assert_canonical_storage(fid)


async def _assert_canonical_storage(fid):
    import json

    from sqlalchemy.orm import undefer

    from app.security.boundary import open_family_cipher
    from app.services.measurement import _chunk_samples

    async with db.SessionLocal() as session:
        async with open_family_cipher(
            session, fid, Principal.worker("canonical-pg"), reason="verify canonical storage"
        ) as cipher:
            for row in await session.scalars(
                select(Measurement).where(Measurement.family_id == fid)
            ):
                assert row.canonical_status == "ready" and row.canonical_version == 1
                raw = json.loads(
                    cipher.decrypt_str(
                        row.value_ciphertext, context=row.aad_context("value_ciphertext")
                    )
                )
                canonical = json.loads(
                    cipher.decrypt_str(
                        row.canonical_value_ciphertext,
                        context=row.canonical_aad_context("canonical_value_ciphertext"),
                    )
                )
                from app.services.measurement_units import (
                    measurement_ingest_unit,
                    prepare_measurement_value,
                )

                prepared = prepare_measurement_value(
                    row.metric_type,
                    raw["value"],
                    raw["value2"],
                    measurement_ingest_unit(row.metric_type, row.unit),
                )
                assert canonical == {
                    "value": prepared.canonical_value,
                    "value2": prepared.canonical_value2,
                }
            for chunk in await session.scalars(
                select(MeasurementChunk)
                .where(MeasurementChunk.family_id == fid)
                .options(undefer(MeasurementChunk.payload_ciphertext))
            ):
                assert chunk.canonical_version == 1
                for sample in _chunk_samples(cipher, chunk):
                    assert sample.canonical_status == "ready" and sample.canonical_version == 1
                    assert sample.canonical_value == sample.value


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "metric,unit,initial,changed,new_unit,status,canonical",
    [
        ("blood_glucose", "mg/dL", 50, 180.182, "mmol/L", 422, 10),
        ("weight", "kg", 10, 20, "lb", 200, 9.0718474),
    ],
)
async def test_canonical_patch_merges_after_waiting_for_row_lock(
    pg_client, monkeypatch, metric, unit, initial, changed, new_unit, status, canonical
):
    import json

    from app.security.boundary import open_family_cipher
    from app.services import measurement as service

    token, family, member = await _ctx(pg_client, _unique_email("patch-lock"))
    fid = uuid.UUID(family)
    created = await pg_client.post(
        f"/families/{family}/measurements",
        headers=_auth(token),
        json={"member_id": member, "metric_type": metric, "unit": unit, "value": initial},
    )
    assert created.status_code == 201, created.text
    mid = uuid.UUID(created.json()["id"])
    held, release, attempted = asyncio.Event(), asyncio.Event(), asyncio.Event()
    state = {}
    original = service.acquire_family_crypto_lock

    async def watch(session, target, **kwargs):
        if target == fid:
            state["waiter"] = await session.scalar(text("SELECT pg_backend_pid()"))
            attempted.set()
        return await original(session, target, **kwargs)

    monkeypatch.setattr(service, "acquire_family_crypto_lock", watch)

    async def holder():
        async with db.SessionLocal() as session:
            await acquire_family_crypto_lock(session, fid, blocking=True)
            state["holder"] = await session.scalar(text("SELECT pg_backend_pid()"))
            row = await session.scalar(
                select(Measurement).where(Measurement.id == mid).with_for_update()
            )
            async with open_family_cipher(
                session, fid, Principal.worker("pg-patch"), reason="concurrent edit"
            ) as cipher:
                service.write_measurement_value(
                    cipher, row, reading=MeasurementValue(changed, None, None)
                )
                await session.flush()
                state["raw"] = row.value_ciphertext
                state["canonical"] = row.canonical_value_ciphertext
                held.set()
                await asyncio.wait_for(release.wait(), 15)
            await session.commit()

    task_a = asyncio.create_task(holder())
    task_b = None
    try:
        await asyncio.wait_for(held.wait(), 15)
        task_b = asyncio.create_task(
            pg_client.patch(
                f"/families/{family}/measurements/{mid}",
                headers=_auth(token),
                json={"unit": new_unit},
            )
        )
        await asyncio.wait_for(attempted.wait(), 15)
        assert state["holder"] != state["waiter"]
        async with asyncio.timeout(15), db.SessionLocal() as observer:
            while True:
                waiting = await observer.scalar(
                    text(
                        "SELECT pid FROM pg_stat_activity WHERE pid=:waiter AND :holder=ANY(pg_blocking_pids(pid)) AND wait_event='advisory'"
                    ),
                    state,
                )
                if waiting:
                    assert not task_b.done()
                    break
                await observer.commit()
                if task_b.done():
                    pytest.fail(
                        f"PATCH completed before lock release: {task_b.result().status_code}"
                    )
        release.set()
        await asyncio.wait_for(task_a, 15)
        response = await asyncio.wait_for(task_b, 15)
        assert response.status_code == status, response.text
        async with db.SessionLocal() as session:
            row = await session.get(Measurement, mid)
            async with open_family_cipher(
                session, fid, Principal.worker("pg-patch"), reason="verify merged edit"
            ) as cipher:
                raw = json.loads(
                    cipher.decrypt_str(
                        row.value_ciphertext, context=row.aad_context("value_ciphertext")
                    )
                )
                cv = json.loads(
                    cipher.decrypt_str(
                        row.canonical_value_ciphertext,
                        context=row.canonical_aad_context("canonical_value_ciphertext"),
                    )
                )
                assert raw["value"] == changed
                assert cv["value"] == pytest.approx(canonical)
                if status == 422:
                    assert row.unit == unit
                    assert row.value_ciphertext == state["raw"]
                    assert row.canonical_value_ciphertext == state["canonical"]
                else:
                    assert row.unit == new_unit
    finally:
        release.set()
        tasks = [t for t in (task_a, task_b) if t is not None]
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
