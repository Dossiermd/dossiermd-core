"""Indexed erasure ledger on a real PostgreSQL: the (7400, 4) writer lease between two
independent backends (observed with ``pg_blocking_pids``) and the migration's revision
triggers. Seams are wrapped and delegated, never replaced."""

from __future__ import annotations

import json
import uuid

import pytest
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from tests.ledger_index_cases import entry_of, history_request

pytestmark = [pytest.mark.pg_race, pytest.mark.asyncio]


@pytest.fixture
def ledger_dir(tmp_path, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "erasure_ledger_dir", str(tmp_path))
    monkeypatch.setattr(get_settings(), "blob_backend", "db")
    return tmp_path


async def _fresh_index(pg_race):
    """The shared PG database outlives one test's ledger directory: start this test's
    index from an empty cache, then initialise and verify it for real."""
    from app.models.erasure import ErasureLedgerCheckpoint, ErasureLedgerEntry
    from app.services.erasure.ledger_index import (
        VerificationBudget,
        run_ledger_verification_pass,
    )

    factory = async_sessionmaker(pg_race.engine, expire_on_commit=False)
    async with factory() as session:
        await session.execute(delete(ErasureLedgerCheckpoint))
        await session.execute(delete(ErasureLedgerEntry))
        await session.commit()
    for _ in range(200):
        progress = await run_ledger_verification_pass(
            factory, budget=VerificationBudget(seconds=10), initialize=True
        )
        if progress.complete:
            return factory
    raise AssertionError("fresh index never verified")


def _head(ledger_dir):
    return json.loads((ledger_dir / "erasure-ledger-index" / "head.json").read_bytes())


@pytest.mark.parametrize("first", ["a", "b"])
async def test_concurrent_appenders_serialize_on_the_writer_lease(pg_race, ledger_dir, first):
    from app.models.erasure import ErasureLedgerEntry
    from app.services.erasure.ledger_index import append_index_entry

    factory = await _fresh_index(pg_race)
    base = _head(ledger_dir)["sequence"]
    requests = {
        "a": history_request(900_000 + uuid.uuid4().int % 10**6, scope="person"),
        "b": history_request(2_000_000 + uuid.uuid4().int % 10**6, scope="family"),
    }
    async with factory() as session:
        session.add_all(requests.values())
        await session.commit()
    second = "b" if first == "a" else "a"
    held = pg_race.checkpoint("holder")
    pids: dict[str, int] = {}

    async def holder():
        async with pg_race.participant(first) as part:
            pids[first] = part.pid
            await append_index_entry(part.session, entry_of(requests[first]))
            held.start.set()
            await held.pause()  # lease held, page and head published, cache uncommitted
            await part.session.commit()

    async def waiter():
        await held.arrived.wait()
        async with pg_race.participant(second) as part:
            pids[second] = part.pid
            await append_index_entry(part.session, entry_of(requests[second]))
            await part.session.commit()

    async def observe():
        await held.arrived.wait()
        while second not in pids:
            await __import__("asyncio").sleep(0)
        await pg_race.assert_blocked(pids[second], pids[first])
        held.release.set()

    await pg_race.run(holder, waiter, observe)
    assert _head(ledger_dir)["sequence"] == base + 2
    async with factory() as session:
        for req in requests.values():
            count = await session.scalar(
                select(func.count())
                .select_from(ErasureLedgerEntry)
                .where(ErasureLedgerEntry.request_id == req.id)
            )
            assert count == 1
        stays = await session.scalar(
            select(ErasureLedgerEntry.stays).where(
                ErasureLedgerEntry.request_id == requests["a"].id
            )
        )
        assert stays == requests["a"].options["stays"]
    pages = ledger_dir / "erasure-ledger-index" / "pages"
    ids = [
        e["request_id"]
        for seq in (base + 1, base + 2)
        for e in json.loads((pages / f"{seq:020d}.json").read_bytes())["entries"]
    ]
    assert sorted(ids) == sorted(str(r.id) for r in requests.values())


async def test_crash_after_head_publication_before_commit_is_recovered(pg_race, ledger_dir):
    from app.models.erasure import ErasureLedgerEntry
    from app.services.erasure.ledger_index import append_index_entry

    factory = await _fresh_index(pg_race)
    base = _head(ledger_dir)["sequence"]
    req = history_request(3_000_000 + uuid.uuid4().int % 10**6, scope="login")
    async with factory() as session:
        session.add(req)
        await session.commit()
    async with pg_race.participant("dead") as part:
        await append_index_entry(part.session, entry_of(req))
        # The writer dies: its cache row never commits (participant rolls back).
    assert _head(ledger_dir)["sequence"] == base + 1
    async with factory() as session:
        await append_index_entry(session, entry_of(req))  # the outbox retry
        await session.commit()
    assert _head(ledger_dir)["sequence"] == base + 1  # adopted, never re-published
    async with factory() as session:
        assert (
            await session.scalar(
                select(func.count())
                .select_from(ErasureLedgerEntry)
                .where(ErasureLedgerEntry.request_id == req.id)
            )
            == 1
        )


async def test_migration_triggers_bump_revision_only_for_history_changes(pg_race, ledger_dir):
    from app.models.erasure import ErasureLedgerCheckpoint, ErasureRequest

    factory = await _fresh_index(pg_race)
    req = history_request(4_000_000 + uuid.uuid4().int % 10**6, scope="person")
    async with factory() as session:
        session.add(req)
        await session.commit()

    async def revision():
        async with factory() as session:
            return await session.scalar(select(ErasureLedgerCheckpoint.history_revision))

    before = await revision()
    table = ErasureRequest.__table__
    async with factory() as session:
        await session.execute(update(table).where(table.c.id == req.id).values(attempts=3))
        await session.commit()
    assert await revision() == before  # status/attempt updates are not history
    async with factory() as session:
        await session.execute(
            update(table)
            .where(table.c.id == req.id)
            .values(
                options={
                    "stays": "everything" if req.options["stays"] != "everything" else "nothing"
                }
            )
        )
        await session.commit()
    assert await revision() == before + 1
    async with factory() as session:
        await session.execute(text("DELETE FROM erasure_requests WHERE id = :id"), {"id": req.id})
        await session.commit()
    assert await revision() == before + 2


async def test_truncate_bumps_the_revision_and_an_emptied_cache_is_never_trusted(
    pg_race, ledger_dir
):
    """TRUNCATE fires no row trigger; the statement triggers bump the revision
    for both tables, an absence is then refused, and the next pass rebuilds the cache."""
    from app.models.erasure import ErasureLedgerCheckpoint, ErasureLedgerEntry
    from app.services.erasure.ledger_index import (
        LedgerIndexUnavailable,
        VerificationBudget,
        find_family_erasure,
        run_ledger_verification_pass,
    )

    factory = await _fresh_index(pg_race)

    async def revision(session):
        return await session.scalar(select(ErasureLedgerCheckpoint.history_revision))

    async with factory() as session:
        cached = await session.scalar(select(func.count()).select_from(ErasureLedgerEntry))
        before = await revision(session)
    assert cached > 0
    async with factory() as session:
        # The shared database's requests must survive: truncate inside a rolled-back
        # transaction and read the bump from within it.
        await session.execute(text("TRUNCATE erasure_requests CASCADE"))
        assert await revision(session) == before + 1
        await session.rollback()
    async with factory() as session:
        await session.execute(text("TRUNCATE erasure_ledger_entries"))
        await session.commit()
    async with factory() as session:
        assert await revision(session) == before + 1
        with pytest.raises(LedgerIndexUnavailable):
            await find_family_erasure(session, uuid.uuid4())
    for _ in range(200):
        progress = await run_ledger_verification_pass(
            factory, budget=VerificationBudget(seconds=10)
        )
        if progress.complete:
            break
    assert progress.complete
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(ErasureLedgerEntry)) == cached
        assert await find_family_erasure(session, uuid.uuid4()) is None


async def test_lease_wait_never_outlives_the_pass_budget(pg_race, ledger_dir):
    """With the (7400, 4) lease held elsewhere, a 0.3 s pass gives up within its
    own budget instead of waiting the full one-second lease timeout."""
    import time

    from app.security.locks import ERASURE_INDEX_LOCK_KEY
    from app.services.erasure.ledger_index import VerificationBudget, run_ledger_verification_pass

    factory = await _fresh_index(pg_race)
    async with factory() as holder:
        await holder.execute(
            text("SELECT pg_advisory_xact_lock(:a, :b)"),
            {"a": ERASURE_INDEX_LOCK_KEY[0], "b": ERASURE_INDEX_LOCK_KEY[1]},
        )
        started = time.monotonic()
        progress = await run_ledger_verification_pass(
            factory, budget=VerificationBudget(seconds=0.3)
        )
        elapsed = time.monotonic() - started
        await holder.rollback()
    assert not progress.complete
    assert elapsed < 0.8
