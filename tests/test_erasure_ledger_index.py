"""The indexed, append-only erasure ledger and its bounded verification."""

from __future__ import annotations

import json
import uuid

import pytest
from sqlalchemy import delete, func, select, update

import app.db as _db
from tests.ledger_index_cases import (
    ConditionalS3Client,
    entry_of,
    history_request,
    make_ledger_index_case,
)


@pytest.fixture
def ledger_dir(tmp_path, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "erasure_ledger_dir", str(tmp_path))
    monkeypatch.setattr(get_settings(), "blob_backend", "db")
    return tmp_path


async def _add(*requests):
    async with _db.SessionLocal() as session:
        session.add_all(requests)
        await session.commit()


async def _append(entry):
    from app.services.erasure.ledger import write_mirror

    async with _db.SessionLocal() as session:
        await write_mirror(entry, session=session)
        await session.commit()


async def _cache_count():
    from app.models.erasure import ErasureLedgerEntry

    async with _db.SessionLocal() as session:
        return await session.scalar(select(func.count()).select_from(ErasureLedgerEntry))


def _head(ledger_dir):
    return json.loads((ledger_dir / "erasure-ledger-index" / "head.json").read_bytes())


# --- append / pages / cache ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_every_scope_and_stays_round_trips_through_pages_and_cache(client, ledger_dir):
    from app.models.erasure import ErasureLedgerEntry

    requests = [history_request(i) for i in range(12)]  # family/person/login × all four stays
    for req in requests:
        await _add(req)
        await _append(entry_of(req))
    assert _head(ledger_dir)["sequence"] == 12
    seen = []
    for sequence in range(1, 13):
        page = json.loads(
            (ledger_dir / "erasure-ledger-index" / "pages" / f"{sequence:020d}.json").read_bytes()
        )
        seen += page["entries"]
    assert {e["scope"] for e in seen} == {"family", "person", "login"}
    assert {e.get("stays") for e in seen if e["scope"] == "person"} == {
        "everything",
        "placeholder_hereditary",
        "placeholder",
        "nothing",
    }
    async with _db.SessionLocal() as session:
        rows = {r.request_id: r for r in await session.scalars(select(ErasureLedgerEntry))}
    for req in requests:
        assert rows[req.id].stays == (req.options or {}).get("stays")
        assert rows[req.id].scope == req.scope
    # The legacy one-object mirror is still written, unchanged.
    assert len(list((ledger_dir / "erasure-ledger").glob("*.json"))) == 12
    from tests.ledger_index_cases import LedgerIndexCase

    progress = await LedgerIndexCase(ledger_dir, requests).settle()
    assert progress.complete


@pytest.mark.asyncio
async def test_repeated_append_is_idempotent(client, ledger_dir):
    req = history_request(1)
    await _add(req)
    await _append(entry_of(req))
    await _append(entry_of(req))
    assert _head(ledger_dir)["sequence"] == 1
    assert await _cache_count() == 1


@pytest.mark.asyncio
async def test_different_metadata_for_an_indexed_request_fails_closed(client, ledger_dir):
    from app.services.erasure.ledger_index import LedgerHistoryIncomplete

    req = history_request(1, scope="person")
    await _add(req)
    await _append(entry_of(req))
    changed = {
        **entry_of(req),
        "stays": "everything" if req.options["stays"] != "everything" else "nothing",
    }
    with pytest.raises(LedgerHistoryIncomplete):
        await _append(changed)
    assert _head(ledger_dir)["sequence"] == 1


@pytest.mark.asyncio
async def test_crashed_writer_page_before_head_cas_is_adopted(client, ledger_dir):
    from app.services.erasure.ledger_index import _sha, page_bytes
    from tests.ledger_index_cases import LedgerIndexCase

    first, crashed, later = history_request(1), history_request(2), history_request(3)
    await _add(first)
    await _append(entry_of(first))
    await _add(crashed, later)
    head = _head(ledger_dir)
    cp = await LedgerIndexCase(ledger_dir, []).checkpoint()
    # A writer created page 2 and died before moving the head or its cache commit.
    from app.services.erasure.ledger_index import canonical_entry

    data = page_bytes(cp.ledger_id, 2, head["hash"], [canonical_entry(entry_of(crashed))])
    pages = ledger_dir / "erasure-ledger-index" / "pages"
    (pages / f"{2:020d}.json").write_bytes(data)
    await _append(entry_of(later))
    assert _head(ledger_dir)["sequence"] == 3
    assert await _cache_count() == 3
    assert json.loads((pages / f"{3:020d}.json").read_bytes())["prev_hash"] == _sha(data)


@pytest.mark.asyncio
async def test_head_cas_conflict_retries_and_publishes_once(client, ledger_dir, monkeypatch):
    from app.services.erasure.ledger_index_store import FsLedgerIndexStore

    req = history_request(1)
    original = FsLedgerIndexStore.compare_exchange_head
    lost = {"n": 0}

    async def flaky(self, expected, value, *, timeout=1.0):
        if lost["n"] == 0 and expected is not None:
            lost["n"] += 1
            return False
        return await original(self, expected, value, timeout=timeout)

    await _add(history_request(0))
    await _append(entry_of(history_request(0)))
    await _add(req)
    monkeypatch.setattr(FsLedgerIndexStore, "compare_exchange_head", flaky)
    await _append(entry_of(req))
    assert lost["n"] == 1
    assert _head(ledger_dir)["sequence"] >= 2
    assert await _cache_count() == 2


@pytest.mark.asyncio
async def test_failed_append_leaves_no_cache_row_and_outbox_retries(
    client, ledger_dir, monkeypatch
):
    from app.services.erasure.ledger_index import LedgerIndexUnavailable
    from app.services.erasure.ledger_index_store import FsLedgerIndexStore

    req = history_request(1)
    original = FsLedgerIndexStore.compare_exchange_head

    async def never(self, expected, value, *, timeout=1.0):
        return False

    await _add(history_request(0))
    await _append(entry_of(history_request(0)))
    await _add(req)
    monkeypatch.setattr(FsLedgerIndexStore, "compare_exchange_head", never)
    with pytest.raises(LedgerIndexUnavailable):
        await _append(entry_of(req))
    assert await _cache_count() == 1
    # The outbox retries once the store answers again: the orphaned page is adopted, once.
    monkeypatch.setattr(FsLedgerIndexStore, "compare_exchange_head", original)
    await _append(entry_of(req))
    assert await _cache_count() == 2
    assert _head(ledger_dir)["sequence"] == 2


# --- corruption / loss is never "empty" ---------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "damage",
    ["identity", "head", "identity_foreign", "head_rollback", "head_corrupt", "page_tamper"],
)
async def test_missing_or_damaged_history_fails_closed(client, ledger_dir, damage):
    from app.services.erasure.ledger_index import (
        LedgerHistoryIncomplete,
        _identity_bytes,
    )

    case = await make_ledger_index_case(ledger_dir=ledger_dir, entries=3)
    await _add(history_request(10))
    await _append(entry_of(history_request(10)))  # page 2 (one entry per appended page)
    if damage == "identity":
        case.identity_path.unlink()
    elif damage == "head":
        case.head_path.unlink()
    elif damage == "identity_foreign":
        case.identity_path.write_bytes(_identity_bytes(uuid.uuid4()))
    elif damage == "head_rollback":
        head = _head(ledger_dir)
        head["sequence"] = 1
        case.head_path.write_bytes(json.dumps(head, sort_keys=True, separators=(",", ":")).encode())
    elif damage == "head_corrupt":
        case.head_path.write_bytes(b"{not json")
    elif damage == "page_tamper":
        # Tamper the newest page and drop the checkpoint, so the cache must be rebuilt.
        page = json.loads(case.page_path(2).read_bytes())
        page["entries"][0]["scope"] = "login"
        case.page_path(2).write_bytes(
            json.dumps(page, sort_keys=True, separators=(",", ":")).encode()
        )
        await case.execute("DELETE FROM erasure_ledger_checkpoints")
    with pytest.raises(LedgerHistoryIncomplete):
        await case.one_pass()


@pytest.mark.asyncio
@pytest.mark.parametrize("which", ["oldest", "middle"])
async def test_missing_page_on_rebuild_is_fatal(client, ledger_dir, which):
    from app.services.erasure.ledger_index import LedgerHistoryIncomplete

    case = await make_ledger_index_case(ledger_dir=ledger_dir, entries=3)
    for i in (10, 11):
        await _add(history_request(i))
        await _append(entry_of(history_request(i)))  # pages 2 and 3
    (case.page_path(1) if which == "oldest" else case.page_path(2)).unlink()
    await case.execute("DELETE FROM erasure_ledger_checkpoints")  # DB rebuilt / restored
    with pytest.raises(LedgerHistoryIncomplete):
        await case.settle()


@pytest.mark.asyncio
async def test_stray_index_without_identity_is_not_an_empty_installation(client, ledger_dir):
    from app.services.erasure.ledger_index import LedgerHistoryIncomplete

    case = await make_ledger_index_case(ledger_dir=ledger_dir, entries=2)
    case.identity_path.unlink()
    await case.execute("DELETE FROM erasure_ledger_checkpoints")
    with pytest.raises(LedgerHistoryIncomplete):
        await case.one_pass()


@pytest.mark.asyncio
async def test_rebuild_after_lost_checkpoint_restores_the_cache(client, ledger_dir):
    case = await make_ledger_index_case(ledger_dir=ledger_dir, entries=7)
    await case.execute("DELETE FROM erasure_ledger_checkpoints")
    await case.execute("DELETE FROM erasure_ledger_entries")
    progress = await case.settle()
    assert progress.complete
    assert await _cache_count() == 7


# --- revision triggers / dropped rows / old databases ------------------------------------


@pytest.mark.asyncio
async def test_dropped_cache_row_is_rebuilt_from_pages(client, ledger_dir):
    from app.models.erasure import ErasureLedgerEntry

    case = await make_ledger_index_case(ledger_dir=ledger_dir, entries=9)
    before = (await case.checkpoint()).history_revision
    async with _db.SessionLocal() as session:
        await session.execute(
            delete(ErasureLedgerEntry.__table__).where(
                ErasureLedgerEntry.__table__.c.request_id == case.requests[4].id
            )
        )
        await session.commit()
    assert (await case.checkpoint()).history_revision == before + 1
    progress = await case.settle()
    assert progress.complete
    assert await _cache_count() == 9


@pytest.mark.asyncio
async def test_deleting_a_request_behind_the_cursor_is_detected_and_replayed(client, ledger_dir):
    from app.services.erasure.ledger import reapply_erasures

    case = await make_ledger_index_case(ledger_dir=ledger_dir, entries=6)
    cp = await case.checkpoint()
    assert cp.phase == "complete" and cp.verified_count == 6
    gone = await case.delete_request(0)  # the oldest, far behind the cursor
    progress = await case.settle()
    assert not progress.complete and progress.phase == "missing"
    assert gone in await case.missing_ids()
    await reapply_erasures()
    assert (await case.settle()).complete
    assert await case.missing_ids() == set()


@pytest.mark.asyncio
async def test_status_only_updates_do_not_bump_the_revision(client, ledger_dir):
    from app.models.erasure import ErasureRequest

    case = await make_ledger_index_case(ledger_dir=ledger_dir, entries=3)
    before = (await case.checkpoint()).history_revision
    async with _db.SessionLocal() as session:
        await session.execute(update(ErasureRequest.__table__).values(attempts=5, last_error="x"))
        await session.commit()
    assert (await case.checkpoint()).history_revision == before
    async with _db.SessionLocal() as session:
        await session.execute(
            update(ErasureRequest.__table__)
            .where(ErasureRequest.__table__.c.id == case.requests[1].id)
            .values(options={"stays": "everything"})
        )
        await session.commit()
    assert (await case.checkpoint()).history_revision == before + 1


@pytest.mark.asyncio
async def test_changed_canonical_metadata_behind_the_cursor_fails_closed(client, ledger_dir):
    from app.models.erasure import ErasureRequest
    from app.services.erasure.ledger_index import LedgerHistoryIncomplete

    case = await make_ledger_index_case(ledger_dir=ledger_dir, entries=4)
    person = next(r for r in case.requests if r.scope == "person")
    async with _db.SessionLocal() as session:
        await session.execute(
            update(ErasureRequest.__table__)
            .where(ErasureRequest.__table__.c.id == person.id)
            .values(
                options={
                    "stays": "everything" if person.options["stays"] != "everything" else "nothing"
                }
            )
        )
        await session.commit()
    with pytest.raises(LedgerHistoryIncomplete):
        await case.settle()


@pytest.mark.asyncio
async def test_old_database_with_a_seemingly_current_checkpoint_is_caught(client, ledger_dir):
    """Snapshot (requests + cache + checkpoint) at T, later erasures appended, then the
    database goes back to T — without triggers, as a raw restore loads data."""
    from app.models.erasure import ErasureLedgerCheckpoint, ErasureLedgerEntry, ErasureRequest
    from app.services.erasure.ledger import reapply_erasures

    case = await make_ledger_index_case(ledger_dir=ledger_dir, entries=4)
    snapshot = {
        c.name: getattr(await case.checkpoint(), c.key)
        for c in ErasureLedgerCheckpoint.__table__.columns
    }
    later = [history_request(i) for i in (20, 21)]
    await _add(*later)
    for req in later:
        await _append(entry_of(req))
    async with _db.SessionLocal() as session:
        ids = [r.id for r in later]
        await session.execute(
            delete(ErasureRequest.__table__).where(ErasureRequest.__table__.c.id.in_(ids))
        )
        await session.execute(
            delete(ErasureLedgerEntry.__table__).where(
                ErasureLedgerEntry.__table__.c.request_id.in_(ids)
            )
        )
        await session.execute(update(ErasureLedgerCheckpoint.__table__).values(**snapshot))
        await session.commit()
    cp = await case.checkpoint()
    assert cp.phase == "complete"  # it LOOKS current
    progress = await case.settle()
    assert progress.phase == "missing"
    assert set(r.id for r in later) <= await case.missing_ids()
    await reapply_erasures()
    assert (await case.settle()).complete


# --- the budget -----------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.security_foundation
async def test_oldest_missing_history_is_detected_after_budgeted_resume(
    client, ledger_dir, monkeypatch
):
    """Scaled-down owner gate (the full 100,001-entry run is an owner gate): 1,501
    entries, a budget far smaller than the ledger, the OLDEST request missing behind a
    complete checkpoint, and the NEWEST missing so the walk must resume across passes."""
    from app.api import health
    from app.services.erasure.ledger import startup_guard
    from app.services.erasure.restore import recovery_scope, resume_restore_replays

    monkeypatch.setattr(health, "engine", _db.SessionLocal.kw["bind"])

    async def kms_ok():
        return True

    monkeypatch.setattr(health, "kms_ready", kms_ok)
    case = await make_ledger_index_case(ledger_dir=ledger_dir, entries=1501)
    oldest = await case.delete_request(0)
    newest = await case.delete_request(1500)
    budget = dict(rows=600, batch=250, clock=lambda: 0.0)
    first = await case.one_pass(**budget)
    assert not first.complete and first.phase == "missing"
    assert first.sql_rows_read <= 600
    assert first.canonical_bytes_read <= 8 * 1024 * 1024
    assert {oldest, newest} <= await case.missing_ids()
    # The oldest history is replayed (re-created identically); the walk then resumes from
    # its durable cursor over several bounded passes and still stops at the newest gap.
    await _add(history_request(0))
    cursors, progress = [], first
    for _ in range(50):
        progress = await case.one_pass(**budget)
        assert progress.sql_rows_read <= 600
        cp = await case.checkpoint()
        cursors.append((cp.verify_sequence, cp.verify_offset))
        if progress.phase == "missing" and cursors[-1] >= (3, 0):
            break
    assert len(cursors) > 2 and cursors == sorted(cursors)
    assert not progress.complete
    assert newest in await case.missing_ids()
    # Startup: one pass, zero legacy listing, fence committed, readiness 503.
    from app.services.erasure import ledger_index

    stores = []
    real = ledger_index.ledger_index_store

    def counted():
        stores.append(real())
        return stores[-1]

    monkeypatch.setattr(ledger_index, "ledger_index_store", counted)
    with pytest.raises(RuntimeError):
        await startup_guard(production=True)
    assert stores and all(s.calls["list"] == 0 for s in stores)
    assert (await client.get("/readyz")).status_code == 503
    async with recovery_scope():
        assert await resume_restore_replays() == 1  # replays the newest, completes last
    assert (await client.get("/readyz")).status_code == 200
    assert await case.missing_ids() == set()
    await startup_guard(production=True)


@pytest.mark.asyncio
async def test_a_large_ledger_needs_several_bounded_passes(client, ledger_dir):
    case = await make_ledger_index_case(ledger_dir=ledger_dir, entries=1501)
    await case.execute("UPDATE erasure_ledger_checkpoints SET verified_revision = -1")
    budget = dict(rows=600, batch=250, clock=lambda: 0.0)
    passes, progress = 0, None
    while passes < 50:
        passes += 1
        progress = await case.one_pass(**budget)
        assert progress.sql_rows_read <= 600
        cp = await case.checkpoint()
        if progress.complete:
            break
        assert cp.verified_count > 0
    assert progress is not None and progress.complete
    assert passes >= 5


@pytest.mark.asyncio
async def test_deadline_is_incomplete_progress_not_an_error(client, ledger_dir):
    case = await make_ledger_index_case(ledger_dir=ledger_dir, entries=3)
    ticks = iter([0.0, 5.0])
    progress = await case.one_pass(clock=lambda: next(ticks, 5.0))
    assert not progress.complete and progress.continuation_pending


# --- startup / restore lookups --------------------------------------------------------------


@pytest.mark.asyncio
async def test_startup_never_lists_legacy_objects(client, ledger_dir, monkeypatch):
    from app.services.erasure import ledger_index
    from app.services.erasure.ledger import startup_guard

    await make_ledger_index_case(ledger_dir=ledger_dir, entries=30)
    stores = []
    real = ledger_index.ledger_index_store

    def counted():
        stores.append(real())
        return stores[-1]

    monkeypatch.setattr(ledger_index, "ledger_index_store", counted)
    await startup_guard(production=True)
    assert stores and all(s.calls["list"] == 0 for s in stores)
    assert sum(s.calls["get"] for s in stores) <= 4  # identity, head, one probe


@pytest.mark.asyncio
async def test_find_family_erasure_refuses_an_unverified_absence(client, ledger_dir):
    from app.services.erasure.ledger_index import LedgerIndexUnavailable, find_family_erasure

    case = await make_ledger_index_case(ledger_dir=ledger_dir, entries=3)
    family = next(r for r in case.requests if r.scope == "family")
    async with _db.SessionLocal() as session:
        assert (await find_family_erasure(session, family.target_family_id))["request_id"] == str(
            family.id
        )
        assert await find_family_erasure(session, uuid.uuid4()) is None
    await case.execute("UPDATE erasure_ledger_checkpoints SET verified_revision = -1")
    async with _db.SessionLocal() as session:
        # A recorded erasure still refuses; an absence is no longer trustworthy.
        assert await find_family_erasure(session, family.target_family_id) is not None
        with pytest.raises(LedgerIndexUnavailable):
            await find_family_erasure(session, uuid.uuid4())


@pytest.mark.asyncio
async def test_raw_database_replay_invalidates_the_checkpoint_and_fences(client, ledger_dir):
    from app.models.restore_replay import RestoreReplay
    from app.services.erasure.ledger_index import LEDGER_VERIFICATION_SENTINEL
    from app.services.erasure.restore import (
        prepare_database_replay,
        recovery_scope,
        resume_restore_replays,
    )

    case = await make_ledger_index_case(ledger_dir=ledger_dir, entries=3)
    async with recovery_scope():
        async with _db.SessionLocal() as session:
            await prepare_database_replay(session)
            await session.commit()
        cp = await case.checkpoint()
        assert cp.verified_revision != cp.history_revision
        async with _db.SessionLocal() as session:
            marker = await session.get(RestoreReplay, LEDGER_VERIFICATION_SENTINEL)
            assert marker.state == "pending"
        await resume_restore_replays()
        async with _db.SessionLocal() as session:
            marker = await session.get(RestoreReplay, LEDGER_VERIFICATION_SENTINEL)
            assert marker.state == "complete"


# --- S3 conditional writes --------------------------------------------------------------------


def _s3(monkeypatch, client):
    from app.config import get_settings
    from app.services import blobstore

    monkeypatch.setattr(get_settings(), "blob_backend", "s3")
    monkeypatch.setattr(get_settings(), "blob_s3_bucket", "ledger")
    monkeypatch.setattr(blobstore, "S3BlobStore", _bound_store(blobstore.S3BlobStore, client))
    monkeypatch.setattr(blobstore, "_s3_store", blobstore._s3_store.__wrapped__)


def _bound_store(cls, fake):
    class Bound(cls):
        def __init__(self, **kwargs):
            super().__init__(bucket=kwargs["bucket"], client=fake)

    return Bound


@pytest.mark.asyncio
async def test_s3_index_uses_conditional_writes(client, monkeypatch):
    fake = ConditionalS3Client()
    _s3(monkeypatch, fake)
    req = history_request(1)
    await _add(req)
    await _append(entry_of(req))
    await _append(entry_of(req))
    keys = sorted(fake.objects)
    assert "erasure-ledger-index/identity.json" in keys
    assert "erasure-ledger-index/pages/00000000000000000001.json" in keys
    assert "erasure-ledger-index/pages/00000000000000000002.json" not in keys
    assert f"erasure-ledger/{req.id}.json" in keys


@pytest.mark.asyncio
async def test_s3_without_conditional_writes_fails_closed(client, monkeypatch):
    from app.services.erasure.ledger_index import LedgerIndexUnavailable

    fake = ConditionalS3Client(conditional=False)
    _s3(monkeypatch, fake)
    req = history_request(1)
    await _add(req)
    with pytest.raises(LedgerIndexUnavailable):
        await _append(entry_of(req))
    assert not any(k.startswith("erasure-ledger-index/pages/") for k in fake.objects)


# --- test pairing helper ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_pairing_retry_outlasts_an_orphaned_identity_write(client, ledger_dir, monkeypatch):
    """CI flake 2026-11-13: a store call that outlives its deadline keeps running in its
    worker thread. The pairing helper's retry read "no identity", then the abandoned
    attempt's identity landed before its own create, which then lost ("a concurrent
    initializer won", ``LedgerIndexUnavailable``). Scripted here: attempt 1 times out on its
    identity read, attempt 2's identity create times out and lands late, exactly between
    attempt 3's read and create. The helper must wait for it and retry from a clean index."""
    import threading

    from app.services.erasure import ledger_index_store as store_mod
    from app.services.erasure.ledger_index_store import IDENTITY_REF, FsLedgerIndexStore
    from tests.ledger_index_cases import reindex_shared_history

    await _add(history_request(0))
    monkeypatch.setattr(store_mod, "STORE_CALL_SECONDS", 0.2)
    real_read, real_create = FsLedgerIndexStore._read, FsLedgerIndexStore._create
    identity_reads, identity_creates = [], []
    release, landed = threading.Event(), threading.Event()

    def slow_first_identity_read(path):
        if path.name == "identity.json":
            identity_reads.append(path)
            if len(identity_reads) == 1:
                release.wait(timeout=0.5)  # attempt 1 misses its deadline (a harmless read)
        return real_read(path)

    def late_landing_create(self, ref, data):
        if ref == IDENTITY_REF:
            identity_creates.append(ref)
            if len(identity_creates) == 1:  # attempt 2: abandoned, lands after its deadline
                release.wait(timeout=1.0)
                try:
                    return real_create(self, ref, data)
                finally:
                    landed.set()
            release.set()  # a later create: the orphan (if still pending) lands first
            assert landed.wait(timeout=5)
        return real_create(self, ref, data)

    monkeypatch.setattr(FsLedgerIndexStore, "_read", staticmethod(slow_first_identity_read))
    monkeypatch.setattr(FsLedgerIndexStore, "_create", late_landing_create)

    await reindex_shared_history(_db.SessionLocal)

    assert len(identity_creates) == 2  # the retry created the identity it then converted
    assert await _cache_count() == 1
    assert _head(ledger_dir)["sequence"] == 1
