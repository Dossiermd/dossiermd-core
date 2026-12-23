"""Regional backups, restore half: set selection, the empty-target and drill
refusals, dump integrity, write-if-absent file copy and ledger routing. Synthetic data, filesystem
buckets and stores. The real PostgreSQL 16 round trip is tests/test_regional_restore_pg.py."""

from __future__ import annotations

import asyncio
import base64
import datetime
import io
import json
import uuid
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

import app.db as app_db
from app import cli
from app.backup import regional
from app.backup import regional_restore as rr
from app.backup.regional_crypto import open_key
from app.services.blobstore import FsBlobStore
from tests import test_regional_backup as capture
from tests.test_regional_backup import DUMP, FILE_SENTINEL, NOW, FakeSource, _private_pem

enabled = capture.enabled
world = capture.world
DAY = datetime.timedelta(days=1)


async def _capture(world, *, at=NOW):
    refs = [(ref, "fs") for ref in world["files"] if not ref.startswith("erasure-ledger")]
    summary = await regional.run_regional_backup(
        source=FakeSource(refs, created_at=at),
        bucket=world["bucket"],
        stores={"fs": world["store"], regional.LEDGER: world["store"]},
        now=at,
    )
    assert summary is not None
    return summary["set_id"]


def _header(bucket, set_id):
    with bucket.reader(regional.manifest_key(set_id)) as src:
        return regional.manifest_header(src)


# --------------------------------------------------------------------------- picking a set


async def test_the_newest_complete_set_is_picked_and_an_incomplete_one_ignored(world, enabled):
    older = await _capture(world, at=NOW - 3 * DAY)
    newer = await _capture(world, at=NOW - DAY)
    # A newer set that never got its manifest (a capture that died mid-way).
    with world["bucket"].writer(regional.dump_key(str(uuid.uuid4()))) as out:
        out.write(b"partial")
    assert rr.pick_set(world["bucket"], "latest", NOW)["set_id"] == newer
    assert rr.pick_set(world["bucket"], None, NOW)["set_id"] == newer
    assert rr.pick_set(world["bucket"], older, NOW)["set_id"] == older


async def test_any_set_with_a_manifest_restores_whatever_its_age(world, enabled):
    """Expiry keeps the newest set past its ``expires_at``; restore accepts it by ``latest``
    and by id (the erasure replay brings any set up to date)."""
    old = await _capture(world, at=NOW - 40 * DAY)
    regional.expire(world["bucket"], NOW)
    assert world["bucket"].size(regional.manifest_key(old)) is not None  # the newest: kept
    assert rr.pick_set(world["bucket"], None, NOW)["set_id"] == old
    assert rr.pick_set(world["bucket"], old, NOW)["set_id"] == old


async def test_a_set_dated_in_the_future_never_wins_latest(world, enabled):
    honest = await _capture(world, at=NOW - DAY)
    planted = await _capture(world, at=NOW + rr.FUTURE_SKEW + datetime.timedelta(minutes=1))
    assert rr.pick_set(world["bucket"], "latest", NOW)["set_id"] == honest
    with pytest.raises(rr.RegionalRestoreError) as refused:
        rr.pick_set(world["bucket"], planted, NOW)
    assert refused.value.code == "set_from_future"
    skewed = await _capture(world, at=NOW + datetime.timedelta(minutes=5))  # clock skew: fine
    assert rr.pick_set(world["bucket"], "latest", NOW)["set_id"] == skewed


async def test_latest_skips_a_manifest_whose_set_id_is_not_a_canonical_uuid(world, enabled):
    honest = await _capture(world, at=NOW - DAY)
    planted = await _capture(world)
    odd = planted.upper()
    (world["root"] / "sets" / planted).rename(world["root"] / "sets" / odd)
    path = world["root"] / regional.manifest_key(odd)
    path.write_text(path.read_text().replace(planted, odd))
    assert _header(world["bucket"], odd)["set_id"] == odd
    assert rr.pick_set(world["bucket"], "latest", NOW)["set_id"] == honest


def _rewrite_manifest(world, set_id, old: str, new: str) -> None:
    path = world["root"] / regional.manifest_key(set_id)
    raw = path.read_text()
    assert old in raw
    path.write_text(raw.replace(old, new, 1))


async def test_a_manifest_naming_another_sets_dump_is_refused(world, enabled):
    other = await _capture(world, at=NOW - DAY)
    target = await _capture(world)
    _rewrite_manifest(world, target, regional.dump_key(target), regional.dump_key(other))
    for wanted in (None, target):
        with pytest.raises(rr.RegionalRestoreError) as refused:
            rr.pick_set(world["bucket"], wanted, NOW)
        assert refused.value.code == "manifest_invalid"


async def test_a_manifest_file_entry_naming_another_object_is_refused(world, enabled):
    set_id = await _capture(world)
    with world["bucket"].reader(regional.manifest_key(set_id)) as src:
        entries = list(regional.manifest_blobs(io.BytesIO(src.read())))
    first, second = entries[0], entries[1]
    _rewrite_manifest(
        world, set_id, f'"object": "{first["object"]}"', f'"object": "{second["object"]}"'
    )
    with pytest.raises(rr.RegionalRestoreError) as refused:
        rr.pick_set(world["bucket"], set_id, NOW)
    assert refused.value.code == "manifest_invalid"


@pytest.mark.parametrize("wanted", ["0b7e2c8e-4c43-4d7e-9a43-6f1b2b1d9c01", "../sets", "not-a-set"])
async def test_an_unknown_set_is_refused(world, enabled, wanted):
    await _capture(world)
    with pytest.raises(rr.RegionalRestoreError) as refused:
        rr.pick_set(world["bucket"], wanted, NOW)
    assert refused.value.code == "set_not_found"


# --------------------------------------------------------------------------- the dump


async def test_the_dump_streams_authenticated_and_matches_the_manifest(world, enabled):
    header = _header(world["bucket"], await _capture(world))
    dump = header["dump"]
    data_key = open_key(_private_pem(), base64.b64decode(dump["sealed_key"]))
    sink = io.BytesIO()
    rr.stream_dump(world["bucket"], dump, data_key, sink)
    assert sink.getvalue() == DUMP


@pytest.mark.parametrize("field", ["sha256", "size"])
async def test_a_dump_that_does_not_match_its_manifest_is_refused(world, enabled, field):
    header = _header(world["bucket"], await _capture(world))
    dump = dict(header["dump"])
    dump[field] = "0" * 64 if field == "sha256" else dump["size"] + 1
    data_key = open_key(_private_pem(), base64.b64decode(dump["sealed_key"]))
    sink = io.BytesIO()
    with pytest.raises(rr.RegionalRestoreError) as refused:
        rr.stream_dump(world["bucket"], dump, data_key, sink)
    assert refused.value.code == "dump_mismatch"
    if field == "size":
        assert sink.getvalue() == b""  # refused before a byte reached pg_restore


async def test_a_tampered_dump_fails_authentication(world, enabled):
    header = _header(world["bucket"], await _capture(world))
    dump = header["dump"]
    path = world["root"] / dump["object"]
    raw = bytearray(path.read_bytes())
    raw[100] ^= 1
    path.write_bytes(bytes(raw))
    data_key = open_key(_private_pem(), base64.b64decode(dump["sealed_key"]))
    with pytest.raises(rr.RegionalRestoreError) as refused:
        rr.stream_dump(world["bucket"], dump, data_key, io.BytesIO())
    assert refused.value.code == "dump_invalid"


# --------------------------------------------------------------------------- files


async def test_files_are_copied_write_if_absent_and_ledger_objects_go_to_the_ledger_store(
    world, enabled, tmp_path
):
    header = _header(world["bucket"], await _capture(world))
    target = FsBlobStore(str(tmp_path / "target"))
    ledger_store = FsBlobStore(str(tmp_path / "ledger"))
    stores = {"fs": target, regional.LEDGER: ledger_store}
    refs = sorted(r for r in world["files"] if not r.startswith("erasure-ledger"))
    ledger_ref = next(r for r in world["files"] if r.startswith("erasure-ledger"))
    kept, copied, gone = refs
    await target.put(kept, b"newer bytes already in the target")
    restored = {kept: "fs", copied: "fs"}  # `gone` is named by no restored row

    ledger = await rr.copy_blobs(
        world["bucket"], header, _private_pem(), restored, stores, ledger=True
    )
    assert (ledger.copied, ledger.present, ledger.unreferenced) == (1, 0, 0)
    assert await ledger_store.get(ledger_ref) == world["files"][ledger_ref]
    assert not Path(target._resolve(copied)).exists()  # the ledger pass copies no file

    files = await rr.copy_blobs(
        world["bucket"], header, _private_pem(), restored, stores, ledger=False
    )
    assert (files.copied, files.present, files.unreferenced) == (1, 1, 1)
    assert await target.get(copied) == world["files"][copied]
    assert await target.get(kept) == b"newer bytes already in the target"
    assert not Path(target._resolve(gone)).exists()
    assert not Path(target._resolve(ledger_ref)).exists()

    again = await rr.copy_blobs(
        world["bucket"], header, _private_pem(), restored, stores, ledger=False
    )
    assert (again.copied, again.present) == (0, 2)


async def test_a_file_on_an_unconfigured_backend_fails_the_copy(world, enabled, tmp_path):
    header = _header(world["bucket"], await _capture(world))
    ref = next(r for r in world["files"] if not r.startswith("erasure-ledger"))
    with pytest.raises(rr.RegionalRestoreError) as refused:
        await rr.copy_blobs(world["bucket"], header, _private_pem(), {ref: "s3"}, {}, ledger=False)
    assert refused.value.code == "blob_backend_unconfigured"


async def test_a_blob_larger_than_any_stored_file_is_refused(world, enabled, tmp_path, monkeypatch):
    header = _header(world["bucket"], await _capture(world))
    monkeypatch.setattr(rr, "_blob_cap", lambda: 1)
    monkeypatch.setattr(world["bucket"], "size", lambda key: None)  # only the decrypted count
    refs = {r: "fs" for r in world["files"] if not r.startswith("erasure-ledger")}
    target = FsBlobStore(str(tmp_path / "target"))
    with pytest.raises(rr.RegionalRestoreError) as refused:
        await rr.copy_blobs(
            world["bucket"], header, _private_pem(), refs, {"fs": target}, ledger=False
        )
    assert refused.value.code == "blob_too_large"


async def test_the_custody_key_is_parsed_once_per_copy(world, enabled, tmp_path, monkeypatch):
    header = _header(world["bucket"], await _capture(world))
    calls = []
    real = rr.load_custody_key
    monkeypatch.setattr(rr, "load_custody_key", lambda pem: calls.append(1) or real(pem))
    target = FsBlobStore(str(tmp_path / "target"))
    refs = {r: "fs" for r in world["files"] if not r.startswith("erasure-ledger")}
    counts = await rr.copy_blobs(
        world["bucket"], header, _private_pem(), refs, {"fs": target}, ledger=False
    )
    assert counts.copied == 3 and len(calls) == 1


async def test_export_artifacts_and_import_sources_are_never_restored(db_session):
    """The invalidation expires every export job and the prune deletes what its ref names;
    restore must not put those bytes back into a fresh store."""
    from app.models.export_job import ExportJob
    from app.models.family import Family, FamilyMember

    family = Family(name="Synthetic", storage_quota_bytes=0)
    db_session.add(family)
    await db_session.flush()
    photo = f"{family.id}/photo.bin"
    db_session.add_all(
        [
            FamilyMember(
                family_id=family.id,
                display_name="Synthetic Person",
                photo_storage_backend="fs",
                photo_storage_ref=photo,
                has_photo=True,
            ),
            ExportJob(
                family_id=family.id,
                kind="archive",
                status="ready",
                storage_backend="fs",
                artifact_ref=f"{family.id}/archive.zip",
            ),
            ExportJob(
                family_id=family.id,
                kind="import",
                status="failed",
                storage_backend="fs",
                artifact_ref=f"{family.id}/source.zip",
            ),
        ]
    )
    await db_session.flush()
    assert await rr.restored_file_refs(await db_session.connection()) == {photo: "fs"}


async def test_a_head_moved_during_capture_never_runs_ahead_of_the_sets_pages(
    client, world, enabled, tmp_path, monkeypatch
):
    """The ledger index head is read BEFORE its pages are listed: an append between the
    listing and the copy leaves the set with an older head (fine) rather than a head naming
    a page the set lacks (``LedgerHistoryIncomplete`` on restore into an empty store)."""
    from app.config import get_settings
    from app.services.erasure.ledger import write_mirror
    from app.services.erasure.ledger_index import verify_until_settled
    from tests.ledger_index_cases import entry_of, history_request

    source_dir, target_dir = tmp_path / "source-ledger", tmp_path / "target-ledger"
    settings = get_settings()
    monkeypatch.setattr(settings, "blob_backend", "db")
    monkeypatch.setattr(settings, "erasure_ledger_dir", str(source_dir))

    async def append(request, *, in_database: bool) -> None:
        async with app_db.SessionLocal() as session:
            if in_database:
                session.add(request)
                await session.flush()
            await write_mirror(entry_of(request), session=session)
            await session.commit()

    for ordinal in (1, 2):
        await append(history_request(ordinal), in_database=True)
    listed = regional._ledger_refs

    async def listing_then_append(store):
        refs = await listed(store)
        # An erasure lands after the pages were listed and before the head is copied.
        await append(history_request(3), in_database=False)
        return refs

    monkeypatch.setattr(regional, "_ledger_refs", listing_then_append)
    ledger = FsBlobStore(str(source_dir))
    summary = await regional.run_regional_backup(
        source=FakeSource([], created_at=NOW),
        bucket=world["bucket"],
        stores={regional.LEDGER: ledger},
        now=NOW,
    )
    assert summary is not None

    # Restore the set's ledger into an EMPTY store and verify it from an empty cache.
    header = _header(world["bucket"], summary["set_id"])
    target = FsBlobStore(str(target_dir))
    await rr.copy_blobs(
        world["bucket"], header, _private_pem(), {}, {regional.LEDGER: target}, ledger=True
    )
    monkeypatch.setattr(settings, "erasure_ledger_dir", str(target_dir))
    async with app_db.SessionLocal() as session:
        await session.execute(text("DELETE FROM erasure_ledger_checkpoints"))
        await session.execute(text("DELETE FROM erasure_ledger_entries"))
        await session.commit()
    assert (await verify_until_settled()).complete


# --------------------------------------------------------------------------- the command


@pytest.fixture
def cli_world(world, enabled, tmp_path, monkeypatch):
    """The CLI pointed at the filesystem bucket and a custody key file."""
    monkeypatch.setattr(
        regional.S3Bucket, "from_settings", classmethod(lambda cls, _s: world["bucket"])
    )
    key = tmp_path / "custody.pem"
    key.write_bytes(_private_pem())
    return {**world, "key": str(key)}


def _sqlite_engine(tmp_path, *, tables: bool):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'target.db'}")

    async def setup() -> None:
        if tables:
            async with engine.begin() as conn:
                await conn.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY)"))

    asyncio.run(setup())
    return engine


def _run_cli(argv, capsys):
    with pytest.raises(SystemExit) as stopped:
        cli.main(argv)
    return stopped.value.code, capsys.readouterr()


def test_a_non_empty_target_is_refused_before_anything_is_written(
    cli_world, tmp_path, monkeypatch, capsys
):
    asyncio.run(_capture(cli_world))
    engine = _sqlite_engine(tmp_path, tables=True)
    monkeypatch.setattr(app_db, "engine", engine)
    restored: list[object] = []
    monkeypatch.setattr(rr, "pg_restore", lambda *a, **k: restored.append(a))
    code, out = _run_cli(["regional-restore", "--custody-key", cli_world["key"]], capsys)
    assert code == 1
    assert "regional restore failed (target_not_empty)" in out.err
    set_id = next(k for k, _ in cli_world["bucket"].listing("sets/")).split("/")[1]
    assert f"regional restore: set {set_id} created " in out.err  # shown before any write
    assert "Drop the target" not in out.err
    assert not restored


def test_regional_restore_needs_postgresql(cli_world, tmp_path, monkeypatch, capsys):
    asyncio.run(_capture(cli_world))
    monkeypatch.setattr(app_db, "engine", _sqlite_engine(tmp_path, tables=False))
    code, out = _run_cli(["regional-restore", "--custody-key", cli_world["key"]], capsys)
    assert code == 1 and "(postgresql_required)" in out.err


def test_the_drill_restores_files_only_into_a_scratch_directory(
    cli_world, enabled, monkeypatch, capsys
):
    monkeypatch.setattr(enabled, "blob_backend", "s3")
    code, out = _run_cli(
        ["regional-restore", "--custody-key", cli_world["key"], "--verify-only"], capsys
    )
    assert code == 1 and "(drill_needs_fs_scratch)" in out.err


def test_a_restore_a_busy_key_service_stops_half_way_says_to_drop_the_target(
    capsys, tmp_path, monkeypatch
):
    """The dump is already loaded, so a plain "try again" would end at target_not_empty."""
    from app.security.kms import KMSBusy

    key = tmp_path / "custody.pem"
    key.write_bytes(_private_pem())

    async def stopped(args, pem, started):
        raise KMSBusy(17)

    monkeypatch.setattr(cli, "_run_regional_restore", stopped)
    code, out = _run_cli(["regional-restore", "--custody-key", str(key)], capsys)
    assert code == 1 and "KMSBusy: regional restore failed" in out.err
    assert "Drop the target" in out.err


def test_a_family_failing_verification_after_a_completed_restore_is_no_drop_and_rerun(
    capsys, tmp_path, monkeypatch
):
    key = tmp_path / "custody.pem"
    key.write_bytes(_private_pem())
    family = "4f0c6b8e-9a1d-4b5e-8c2f-3d7e6a5b4c3d"

    async def finished(args, pem, started):
        return 'regional restore ok: {"families_failed": 1}', [f"{family} (InvalidTag)"]

    monkeypatch.setattr(cli, "_run_regional_restore", finished)
    code, out = _run_cli(["regional-restore", "--custody-key", str(key)], capsys)
    assert code == 1
    assert out.out.strip() == 'regional restore ok: {"families_failed": 1}'
    assert "the restore completed, but these families failed verification" in out.err
    assert f"{family} (InvalidTag)" in out.err
    assert "Drop the target" not in out.err


async def test_verification_lists_a_family_without_a_key_by_id_and_class(client, monkeypatch):
    """Ids and error classes only, every failing family listed, no exception raised."""
    from sqlalchemy import delete

    from app.models.family_key import FamilyKey
    from tests.erasure_helpers import _ctx

    _token, unit = await _ctx(client, "verify-missing-key@example.com")
    _token2, healthy = await _ctx(client, "verify-healthy@example.com")
    monkeypatch.setattr(cli, "SessionLocal", app_db.SessionLocal)
    async with app_db.SessionLocal() as session:
        await session.execute(delete(FamilyKey).where(FamilyKey.family_id == uuid.UUID(unit)))
        await session.commit()
    verified, erasing, failures = await cli._verify_restored_families()
    assert failures == [f"{unit} (family_key_missing)"]
    assert verified >= 1 and erasing == 0 and healthy not in "".join(failures)


async def test_verification_waits_out_a_busy_key_service(client, monkeypatch):
    """The restore is already complete here, so a refusal is waited out, never the end of it."""
    from app.security import boundary, kms_preparation
    from app.security.kms import KMSBusy
    from tests.test_tno_opaque_auth import _opaque_register_helper

    await _opaque_register_helper(
        client, email="verify-busy@example.com", password="Correct-Horse-Battery-77!"
    )
    monkeypatch.setattr(cli, "SessionLocal", app_db.SessionLocal)
    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    class Pacer(kms_preparation.OperatorPacer):
        deadline = 3600.0

        def __init__(self) -> None:
            super().__init__(deadline_seconds=self.deadline, sleep=sleep)

    verify, refusals = boundary.verify_pub_vault_mac, [KMSBusy(17)]

    async def busy_once(*args, **kwargs):
        if refusals:
            raise refusals.pop()
        return await verify(*args, **kwargs)

    monkeypatch.setattr(kms_preparation, "OperatorPacer", Pacer)
    monkeypatch.setattr(boundary, "verify_pub_vault_mac", busy_once)
    verified, _erasing, failures = await cli._verify_restored_families()
    assert (verified, failures, waits) == (1, [], [17])

    # Past the pacer's deadline the family is listed, so the summary still comes out.
    refusals.append(KMSBusy(17))
    monkeypatch.setattr(Pacer, "deadline", 0.0)
    verified, _erasing, failures = await cli._verify_restored_families()
    assert verified == 0 and failures[0].endswith(" (KMSBusy)")


def test_an_unreadable_custody_key_is_refused(capsys, tmp_path):
    code, out = _run_cli(
        ["regional-restore", "--custody-key", str(tmp_path / "missing.pem")], capsys
    )
    assert code == 2 and "custody key file cannot be read" in out.err


def test_the_summary_line_is_ids_and_counts_only():
    line = rr.summary_line(
        verify_only=True,
        header={"set_id": "s-1", "created_at": NOW.isoformat()},
        values={"families_verified": 2, "seconds": 3},
    )
    label, payload = line.split(": ", 1)
    assert label == "regional restore drill ok"
    assert json.loads(payload) == {"families_verified": 2, "seconds": 3, "set_id": "s-1"}
    assert FILE_SENTINEL.decode() not in line
