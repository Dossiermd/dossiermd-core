"""Erasure ledger: rollback laundering on rebuild, emptied caches,
transient outages never fence, explicit initialization, conditional-write self-test and
budget-capped lease/checkout waits. SQLite lane; the PG halves are in
``tests/test_erasure_ledger_index_pg.py``."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import time
import uuid

import pytest
from sqlalchemy import func, select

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


async def _snapshot():
    """Checkpoint columns + every cache row, as plain values."""
    from app.models.erasure import ErasureLedgerCheckpoint, ErasureLedgerEntry

    async with _db.SessionLocal() as session:
        cp = await session.get(ErasureLedgerCheckpoint, 1)
        cols = {c.key: getattr(cp, c.key) for c in ErasureLedgerCheckpoint.__table__.columns}
        cols.pop("updated_at")
        rows = sorted(
            (r.request_id, r.sequence, r.entry_offset, r.entry_digest)
            for r in await session.scalars(select(ErasureLedgerEntry))
        )
    return cols, rows


async def _fence_row():
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.models.restore_replay import RestoreReplay
    from app.services.erasure.ledger_index import LEDGER_VERIFICATION_SENTINEL
    from app.services.erasure.restore import _working_bind

    # A plain read: ordinary sessions refuse while a generation is pending.
    async with AsyncSession(bind=_working_bind()) as session:
        return await session.get(RestoreReplay, LEDGER_VERIFICATION_SENTINEL)


async def _rolled_back_case(ledger_dir):
    """Three converted entries (page 1) plus two appends (pages 2 and 3), then the store
    rolled back: page 3 deleted and the head rewound to page 2."""
    case = await make_ledger_index_case(ledger_dir=ledger_dir, entries=3)
    extra = [history_request(100), history_request(101)]
    await _add(*extra)
    for req in extra:
        await _append(entry_of(req))
    head = json.loads(case.head_path.read_bytes())
    assert head["sequence"] == 3
    page2 = case.page_path(2).read_bytes()
    case.page_path(3).unlink()
    case.head_path.write_bytes(
        json.dumps(
            {
                "hash": hashlib.sha256(page2).hexdigest(),
                "ledger_id": head["ledger_id"],
                "sequence": 2,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    )
    return case


# --- Rebuild never launders a rolled-back store ---------------------------------------


@pytest.mark.asyncio
async def test_rebuild_refuses_a_rolled_back_store_and_leaves_state_untouched(client, ledger_dir):
    from app.services.erasure.ledger_index import LedgerHistoryIncomplete, reset_for_rebuild

    await _rolled_back_case(ledger_dir)
    before = await _snapshot()
    async with _db.SessionLocal() as session:
        with pytest.raises(LedgerHistoryIncomplete):
            await reset_for_rebuild(session)
        await session.rollback()
    assert await _snapshot() == before


@pytest.mark.asyncio
async def test_rebuild_cli_refuses_a_rolled_back_store(client, ledger_dir, capsys, monkeypatch):
    from app import cli
    from app.cli import _erasure_ledger_index

    monkeypatch.setattr(cli, "SessionLocal", _db.SessionLocal)
    await _rolled_back_case(ledger_dir)
    before = await _snapshot()
    with pytest.raises(SystemExit) as exc:
        await _erasure_ledger_index(
            argparse.Namespace(status=False, rebuild=True, initialize=False)
        )
    assert exc.value.code == 1
    assert await _snapshot() == before


@pytest.mark.asyncio
async def test_rebuild_refuses_a_rewritten_page_at_the_synced_anchor(client, ledger_dir):
    """Same length, different history: the page at the anchor no longer hashes the same."""
    from app.services.erasure.ledger_index import LedgerHistoryIncomplete, reset_for_rebuild

    case = await make_ledger_index_case(ledger_dir=ledger_dir, entries=3)
    data = case.page_path(1).read_bytes()
    case.page_path(1).write_bytes(data.replace(b'"format"', b'"format" '))
    before = await _snapshot()
    async with _db.SessionLocal() as session:
        with pytest.raises(LedgerHistoryIncomplete):
            await reset_for_rebuild(session)
        await session.rollback()
    assert await _snapshot() == before


@pytest.mark.asyncio
async def test_a_cache_gap_resync_keeps_the_anchor(client, ledger_dir):
    """A dropped cache row forces a re-sync from page 1; the rolled-back store must still be
    refused because the checkpoint's anchor survives the reset."""
    from app.models.erasure import ErasureLedgerEntry
    from app.services.erasure.ledger_index import LedgerHistoryIncomplete

    case = await make_ledger_index_case(ledger_dir=ledger_dir, entries=3)
    extra = [history_request(110), history_request(111)]
    await _add(*extra)
    for req in extra:
        await _append(entry_of(req))
    async with _db.SessionLocal() as session:
        await session.execute(
            ErasureLedgerEntry.__table__.delete().where(
                ErasureLedgerEntry.__table__.c.sequence == 1
            )
        )
        await session.commit()
    # One page of budget: the head probe, then the walk finds the gap and resets the sync.
    await case.one_pass(pages=1)
    cp = await case.checkpoint()
    assert cp.phase == "sync" and cp.synced_sequence == 0
    # Only now is the store rolled back (page 3 gone, head rewound to page 2).
    head = json.loads(case.head_path.read_bytes())
    page2 = case.page_path(2).read_bytes()
    case.page_path(3).unlink()
    case.head_path.write_bytes(
        json.dumps(
            {
                "hash": hashlib.sha256(page2).hexdigest(),
                "ledger_id": head["ledger_id"],
                "sequence": 2,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    )
    with pytest.raises(LedgerHistoryIncomplete):
        await case.settle()


@pytest.mark.asyncio
async def test_cache_rows_above_the_head_are_incomplete_not_deleted(client, ledger_dir):
    from app.models.erasure import ErasureLedgerEntry
    from app.services.erasure.ledger_index import LedgerHistoryIncomplete

    case = await make_ledger_index_case(ledger_dir=ledger_dir, entries=3)
    stray = history_request(200)
    async with _db.SessionLocal() as session:
        session.add(
            ErasureLedgerEntry(
                request_id=stray.id,
                sequence=9,
                entry_offset=0,
                page_entries=1,
                page_hash="0" * 64,
                scope="family",
                target_family_id=stray.target_family_id,
                target_member_id=None,
                target_user_id=None,
                accepted_at="2026-01-01T00:00:00+00:00",
                stays=None,
                entry_digest="0" * 64,
            )
        )
        await session.commit()
    await case.execute("UPDATE erasure_ledger_checkpoints SET verified_revision = -1")
    with pytest.raises(LedgerHistoryIncomplete):
        await case.settle()
    async with _db.SessionLocal() as session:
        assert await session.get(ErasureLedgerEntry, stray.id) is not None


# --- An emptied cache is never trusted -------------------------------------------------


@pytest.mark.asyncio
async def test_an_emptied_cache_is_never_trusted(client, ledger_dir):
    """A cache emptied without any trigger firing (SQLite has no TRUNCATE; the trigger is
    dropped to stand in for one): the checkpoint still looks complete and current, so only
    the max-position cross-check can refuse."""
    from app.models.erasure import ErasureLedgerEntry
    from app.services.erasure.ledger_index import LedgerIndexUnavailable, find_family_erasure

    case = await make_ledger_index_case(ledger_dir=ledger_dir, entries=4)
    await case.execute("DROP TRIGGER trg_erasure_ledger_entries_delete")
    await case.execute("DELETE FROM erasure_ledger_entries")
    async with _db.SessionLocal() as session:
        with pytest.raises(LedgerIndexUnavailable):
            await find_family_erasure(session, uuid.uuid4())
    progress = await case.settle()
    assert progress.complete
    async with _db.SessionLocal() as session:
        count = await session.scalar(select(func.count()).select_from(ErasureLedgerEntry))
    assert count == 4
    async with _db.SessionLocal() as session:
        assert await find_family_erasure(session, uuid.uuid4()) is None


@pytest.mark.asyncio
async def test_a_mid_table_delete_with_triggers_disabled_is_never_trusted(client, ledger_dir):
    """A MIDDLE cache row deleted with the triggers disabled keeps the
    tail and the revision intact; only the row-count cross-check against synced_count can
    refuse an absence."""
    from app.services.erasure.ledger_index import LedgerIndexUnavailable, find_family_erasure

    case = await make_ledger_index_case(ledger_dir=ledger_dir, entries=4)
    await case.execute("DROP TRIGGER trg_erasure_ledger_entries_delete")
    await case.execute(
        "DELETE FROM erasure_ledger_entries WHERE request_id = (SELECT request_id FROM "
        "erasure_ledger_entries ORDER BY sequence, entry_offset LIMIT 1)"
    )
    async with _db.SessionLocal() as session:
        with pytest.raises(LedgerIndexUnavailable):
            await find_family_erasure(session, uuid.uuid4())


# --- Transient outages never fence; a cron clears a fence ---------------------------


@pytest.mark.asyncio
async def test_api_startup_store_outage_refuses_without_a_fence(client, ledger_dir, monkeypatch):
    from app.services.erasure import ledger_index_store
    from app.services.erasure.ledger import LEDGER_INCOMPLETE_STARTUP, startup_guard

    await make_ledger_index_case(ledger_dir=ledger_dir, entries=2)
    real = ledger_index_store.FsLedgerIndexStore.read_head
    down = [True]

    async def outage(self, **kw):
        if down[0]:
            raise ledger_index_store.LedgerIndexUnavailable()
        return await real(self, **kw)

    monkeypatch.setattr(ledger_index_store.FsLedgerIndexStore, "read_head", outage)
    with pytest.raises(RuntimeError) as exc:
        await startup_guard(production=True)
    assert str(exc.value) == LEDGER_INCOMPLETE_STARTUP
    assert await _fence_row() is None
    down[0] = False  # the store answers again: nothing durable was left behind
    await startup_guard(production=True)


@pytest.mark.asyncio
async def test_api_startup_budget_exhaustion_refuses_without_a_fence(
    client, ledger_dir, monkeypatch
):
    from app.services.erasure import ledger_index
    from app.services.erasure.ledger import LEDGER_INCOMPLETE_STARTUP, startup_guard

    await make_ledger_index_case(ledger_dir=ledger_dir, entries=2)
    await ledger_index_cases_invalidate()
    real = ledger_index.run_ledger_verification_pass

    async def starved(*args, **kwargs):
        kwargs["budget"] = ledger_index.VerificationBudget(seconds=0)
        return await real(*args, **kwargs)

    monkeypatch.setattr(ledger_index, "run_ledger_verification_pass", starved)
    with pytest.raises(RuntimeError) as exc:
        await startup_guard(production=True)
    assert str(exc.value) == LEDGER_INCOMPLETE_STARTUP
    assert await _fence_row() is None


async def ledger_index_cases_invalidate():
    async with _db.SessionLocal() as session:
        from sqlalchemy import text

        await session.execute(text("UPDATE erasure_ledger_checkpoints SET verified_revision = -1"))
        await session.commit()


@pytest.mark.asyncio
async def test_api_startup_missing_history_still_fences(client, ledger_dir):
    from app.services.erasure.ledger import startup_guard

    req = history_request(300)
    await _append(entry_of(req))  # recorded, but the database never held it
    with pytest.raises(RuntimeError):
        await startup_guard(production=True)
    fence = await _fence_row()
    assert fence is not None and fence.state == "pending"


@pytest.mark.asyncio
async def test_worker_startup_store_outage_refuses_without_a_fence(client, ledger_dir, monkeypatch):
    from app.services.erasure import ledger_index_store
    from app.worker.main import on_startup

    await make_ledger_index_case(ledger_dir=ledger_dir, entries=2)

    async def outage(self, **_kw):
        raise ledger_index_store.LedgerIndexUnavailable()

    monkeypatch.setattr(ledger_index_store.FsLedgerIndexStore, "read_head", outage)
    with pytest.raises(RuntimeError):
        await on_startup({})
    assert await _fence_row() is None


@pytest.mark.asyncio
async def test_fence_resume_cron_clears_a_fence_without_a_worker_restart(client, ledger_dir):
    from app.services.erasure.ledger import startup_guard
    from app.worker.main import ledger_fence_resume

    assert await ledger_fence_resume({}) == 0  # nothing pending: a cheap no-op
    req = history_request(301)
    await _append(entry_of(req))
    with pytest.raises(RuntimeError):
        await startup_guard(production=True)
    assert (await _fence_row()).state == "pending"
    assert await ledger_fence_resume({}) == 1
    assert (await _fence_row()).state == "complete"
    await startup_guard(production=True)


def test_fence_resume_cron_is_registered():
    from app.worker.main import WorkerSettings

    names = {job.name for job in WorkerSettings.cron_jobs}
    assert any("ledger_fence_resume" in name for name in names)


# --- Lazy init never adopts an empty store over existing history ---------------------


@pytest.mark.asyncio
async def test_lazy_init_refuses_an_empty_store_with_existing_requests(client, ledger_dir):
    from app.services.erasure.ledger_index import (
        LedgerHistoryIncomplete,
        run_ledger_verification_pass,
        verify_until_settled,
    )

    await _add(history_request(400), history_request(401))
    with pytest.raises(LedgerHistoryIncomplete):
        await run_ledger_verification_pass(_db.SessionLocal)
    assert not (ledger_dir / "erasure-ledger-index").exists() or not any(
        (ledger_dir / "erasure-ledger-index").rglob("*.json")
    )
    progress = await verify_until_settled(initialize=True)
    assert progress.complete


@pytest.mark.asyncio
async def test_initialize_cli_converts_existing_requests(client, ledger_dir, capsys, monkeypatch):
    from app import cli
    from app.cli import _erasure_ledger_index

    monkeypatch.setattr(cli, "SessionLocal", _db.SessionLocal)
    await _add(history_request(402))
    await _erasure_ledger_index(argparse.Namespace(status=False, rebuild=False, initialize=True))
    assert json.loads(capsys.readouterr().out)["complete"] is True


@pytest.mark.asyncio
async def test_lazy_init_of_an_empty_installation_still_works(client, ledger_dir):
    from app.services.erasure.ledger_index import run_ledger_verification_pass

    progress = await run_ledger_verification_pass(_db.SessionLocal)
    assert progress.complete


# --- Conditional writes are proven at startup ----------------------------------------


@pytest.mark.asyncio
async def test_fs_store_conditional_write_probe_passes_and_cleans_up(client, ledger_dir):
    from app.services.erasure.ledger_index_store import ledger_index_store

    await ledger_index_store().probe_conditional_writes()
    assert not list((ledger_dir / "erasure-ledger-index" / "probe").iterdir())


def _s3(monkeypatch, fake):
    from app.config import get_settings
    from app.services import blobstore

    monkeypatch.setattr(get_settings(), "blob_backend", "s3")
    monkeypatch.setattr(get_settings(), "blob_s3_bucket", "ledger")

    class Bound(blobstore.S3BlobStore):
        def __init__(self, **kwargs):
            super().__init__(bucket=kwargs["bucket"], client=fake)

    monkeypatch.setattr(blobstore, "S3BlobStore", Bound)
    monkeypatch.setattr(blobstore, "_s3_store", blobstore._s3_store.__wrapped__)


@pytest.mark.asyncio
async def test_s3_probe_accepts_an_honouring_provider(client, monkeypatch):
    from app.services.erasure.ledger_index_store import ledger_index_store

    fake = ConditionalS3Client()
    _s3(monkeypatch, fake)
    await ledger_index_store().probe_conditional_writes()
    assert not fake.objects


@pytest.mark.asyncio
@pytest.mark.parametrize("ignore_if_match", [False, True])
async def test_s3_probe_requires_if_match_to_be_honoured(client, monkeypatch, ignore_if_match):
    """Put-if-absent alone is not enough — the head CAS needs If-Match.
    A wrong ETag must be refused and the real one accepted, or the store fails closed."""
    from app.services.erasure.ledger_index_store import (
        LedgerIndexUnavailable,
        ledger_index_store,
    )

    fake = ConditionalS3Client(ignore_if_match=ignore_if_match)
    _s3(monkeypatch, fake)
    if ignore_if_match:
        with pytest.raises(LedgerIndexUnavailable):
            await ledger_index_store().probe_conditional_writes()
    else:
        await ledger_index_store().probe_conditional_writes()
    assert not fake.objects  # every probe key is cleaned up either way


@pytest.mark.asyncio
async def test_s3_probe_refuses_a_provider_that_ignores_conditions(client, monkeypatch):
    from app.services.erasure.ledger import LEDGER_INCOMPLETE_STARTUP, startup_guard
    from app.services.erasure.ledger_index_store import (
        LedgerIndexUnavailable,
        ledger_index_store,
    )

    fake = ConditionalS3Client(ignore_conditions=True)
    _s3(monkeypatch, fake)
    with pytest.raises(LedgerIndexUnavailable):
        await ledger_index_store().probe_conditional_writes()
    assert not fake.objects
    with pytest.raises(RuntimeError) as exc:
        await startup_guard(production=True)
    assert str(exc.value) == LEDGER_INCOMPLETE_STARTUP
    assert await _fence_row() is None
    assert not any(k.startswith("erasure-ledger-index/pages/") for k in fake.objects)


# --- Lease and checkout waits never outlive the budget ------------------------------


def test_lease_wait_is_capped_by_the_remaining_budget():
    from app.services.erasure.ledger_index import (
        LEASE_WAIT_MS,
        VerificationBudget,
        _BudgetSpent,
        _lease_wait_ms,
    )

    now = [0.0]
    budget = VerificationBudget(seconds=2.0, clock=lambda: now[0])
    assert _lease_wait_ms(budget) == LEASE_WAIT_MS
    now[0] = 1.5
    assert _lease_wait_ms(budget) == 500
    now[0] = 1.9999  # under a millisecond left: no wait at all, the pass is out of budget
    with pytest.raises(_BudgetSpent):
        _lease_wait_ms(budget)


@pytest.mark.asyncio
async def test_session_checkout_is_capped_by_the_remaining_budget(client, ledger_dir):
    from app.services.erasure.ledger_index import VerificationBudget, run_ledger_verification_pass

    await make_ledger_index_case(ledger_dir=ledger_dir, entries=2)

    class SlowSession:
        def __init__(self):
            self._real = _db.SessionLocal()

        async def __aenter__(self):
            session = await self._real.__aenter__()

            async def slow_connection(*_a, **_kw):
                await asyncio.sleep(5)

            session.connection = slow_connection
            return session

        async def __aexit__(self, *exc):
            return await self._real.__aexit__(*exc)

    started = time.monotonic()
    progress = await run_ledger_verification_pass(
        SlowSession, budget=VerificationBudget(seconds=0.2)
    )
    assert time.monotonic() - started < 1.0
    assert not progress.complete
