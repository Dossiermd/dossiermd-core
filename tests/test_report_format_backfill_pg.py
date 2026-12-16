"""Bounded Tier-0 fill. The PostgreSQL cases skip without DM_TEST_DATABASE_URL, and no CI lane
supplies it to them yet (tracked as an issue); a set but invalid URL still fails."""

import asyncio
import datetime as dt
import os
import subprocess
import sys
from pathlib import Path
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, event, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import db
from app.models import Base
from app.models.family import Family, FamilyMember
from app.models.report import ProfileShareLink, ReportSchedule, ReportTemplate
from app.models.user import User
from app.security import boundary
from app.services import report_share
from scripts import backfill_report_formats as fill
from tests.pg_races import validate_database_url

CUTOFF = dt.datetime(2026, 10, 16, 9, 1, tzinfo=dt.UTC)
STAMP = CUTOFF - dt.timedelta(days=1)
DEFAULT = {
    "version": 1,
    "country": None,
    "date_style": "auto",
    "time_style": "auto",
    "date_order": "dmy",
    "hour_cycle": "h24",
    "timezone": "UTC",
}
CREATOR = {
    **DEFAULT,
    "country": "US",
    "date_style": "long",
    "time_style": "h24",
    "timezone": "Asia/Kathmandu",
}
PRESERVED = {**DEFAULT, "date_style": "ymd", "date_order": "ymd"}
TABLES = [
    model.__table__
    for model in (User, Family, FamilyMember, ReportTemplate, ProfileShareLink, ReportSchedule)
]


@pytest_asyncio.fixture(params=["sqlite", pytest.param("pg", marks=pytest.mark.pg)])
async def fill_store(request, monkeypatch):
    # A global maintenance sweep needs its OWN schema, not pg_client's shared rows.
    # Keep the same AsyncSession/SessionLocal seam as pg_client, with no app DB fallback.
    schema = None
    if request.param == "pg":
        value = os.environ.get("DM_TEST_DATABASE_URL")
        if value is None:
            pytest.skip("Disposable PostgreSQL not supplied (DM_TEST_DATABASE_URL)")
        try:
            url = validate_database_url(value)
        except ValueError as error:
            pytest.fail(str(error))
        admin = create_async_engine(url)
        schema = "report_fill_" + uuid4().hex
        async with admin.begin() as connection:
            await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        engine = create_async_engine(url, connect_args={"server_settings": {"search_path": schema}})
    else:
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")

        @event.listens_for(engine.sync_engine, "connect")
        def foreign_keys(connection, _record):
            connection.execute("PRAGMA foreign_keys=ON")

    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(db, "SessionLocal", sessions)
    monkeypatch.setattr(report_share, "_now", lambda: CUTOFF)

    def no_cipher(*args, **kwargs):
        raise AssertionError("format backfill must never open a cipher")

    monkeypatch.setattr(boundary, "open_family_cipher", no_cipher)
    monkeypatch.setattr(report_share, "open_family_cipher", no_cipher)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(lambda conn: Base.metadata.create_all(conn, tables=TABLES))
        async with sessions() as session:
            user = User(
                id=UUID(int=1),
                email="synthetic@example.com",
                password_hash="synthetic-password",
                display_name="Sam Rivera",
                country="US",
                date_style="long",
                time_style="h24",
                timezone="Asia/Kathmandu",
            )
            family = Family(id=UUID(int=1), name="Synthetic")
            session.add_all([user, family])
            await session.flush()
            session.add(
                FamilyMember(id=UUID(int=1), family_id=family.id, display_name="Sam Rivera")
            )
            await session.flush()
            for number in range(1, 12):
                session.add(
                    ProfileShareLink(
                        id=UUID(int=number),
                        family_id=family.id,
                        member_id=UUID(int=1),
                        token=f"{number:064x}",
                        password_hash="synthetic-share-hash",
                        created_by_user_id=None if number == 6 else user.id,
                        sections="profile",
                        hub_ref="synthetic-hub" if number == 2 else None,
                        format_preferences=PRESERVED if number == 7 else None,
                        created_at=CUTOFF + dt.timedelta(seconds=1) if number == 10 else STAMP,
                        updated_at=STAMP,
                        last_accessed_at=STAMP,
                        access_count=9,
                        expires_at=CUTOFF if number == 8 else CUTOFF + dt.timedelta(days=14),
                        revoked_at=STAMP if number == 9 else None,
                    )
                )
            # Created exactly at the cutoff is eligible.
            await session.flush()
            await session.execute(
                ProfileShareLink.__table__.update()
                .where(ProfileShareLink.id == UUID(int=11))
                .values(created_at=CUTOFF, updated_at=STAMP)
            )
            await session.commit()
        yield engine, sessions
    finally:
        await engine.dispose()
        if schema:
            try:
                async with admin.begin() as connection:
                    await connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
            finally:
                await admin.dispose()


async def _rows(sessions):
    async with sessions() as session:
        return {
            row["id"]: dict(row)
            for row in (await session.execute(select(ProfileShareLink.__table__))).mappings()
        }


async def test_bounded_fill_preserves_all_other_columns_and_never_opens_cipher(fill_store):
    _engine, sessions = fill_store
    before = await _rows(sessions)
    counts = []
    for _ in range(5):
        async with sessions() as session:
            count = await fill.backfill_batch(session, batch_size=2, cutoff=CUTOFF)
            assert 0 <= count <= 2
            counts.append(count)
            await session.commit()
    assert counts == [2, 2, 2, 1, 0]
    after = await _rows(sessions)
    for key, old in before.items():
        new = after[key]
        assert {k: v for k, v in new.items() if k != "format_preferences"} == {
            k: v for k, v in old.items() if k != "format_preferences"
        }
        if key.int in (8, 9, 10):
            assert new["format_preferences"] is None
        elif key.int == 7:
            assert new["format_preferences"] == PRESERVED
        else:
            assert new["format_preferences"] == (DEFAULT if key.int == 6 else CREATOR)


async def test_rollback_and_deleted_creator_between_batches(fill_store):
    _engine, sessions = fill_store
    before = await _rows(sessions)
    async with sessions() as session:
        assert await fill.backfill_batch(session, batch_size=2, cutoff=CUTOFF) == 2
        await session.rollback()
    assert await _rows(sessions) == before
    async with sessions() as session:
        assert await fill.backfill_batch(session, batch_size=2, cutoff=CUTOFF) == 2
        await session.commit()
    async with sessions() as session:
        await session.execute(delete(User).where(User.id == UUID(int=1)))
        await session.commit()
    assert await fill._run(batch_size=2, max_batches=10, dry_run=False, cutoff=CUTOFF) == 0
    after = await _rows(sessions)
    assert after[UUID(int=1)]["format_preferences"] == CREATOR
    assert after[UUID(int=2)]["format_preferences"] == CREATOR
    assert after[UUID(int=3)]["format_preferences"] == DEFAULT


async def test_candidate_queries_are_bounded_and_users_are_tier_zero_projections(fill_store):
    engine, sessions = fill_store
    statements = []

    def capture(_conn, _cursor, statement, _parameters, _context, _many):
        statements.append(" ".join(statement.lower().split()))

    event.listen(engine.sync_engine, "before_cursor_execute", capture)
    try:
        async with sessions() as session:
            assert await fill.backfill_batch(session, batch_size=2, cutoff=CUTOFF) == 2
            await session.commit()
        assert await fill._run(batch_size=2, max_batches=1, dry_run=False, cutoff=CUTOFF) == 2
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", capture)
    candidates = [
        s for s in statements if s.startswith("select") and "from profile_share_links" in s
    ]
    assert candidates
    for sql in candidates:
        assert "limit" in sql
        if engine.dialect.name == "postgresql":
            assert "offset" not in sql
    user_reads = [s for s in statements if s.startswith("select") and "from users" in s]
    assert user_reads
    for sql in user_reads:
        assert sql.split(" from ")[0] == (
            "select users.id, users.country, users.date_style, users.time_style, users.timezone"
        )
        assert "for update" not in sql and "for share" not in sql
    writes = [s for s in statements if s.startswith("update profile_share_links")]
    assert writes
    assert all("updated_at=profile_share_links.updated_at" in s for s in writes)
    assert all("format_preferences is null" in s for s in writes)


async def test_cli_budget_resume_dry_run_and_output_privacy(fill_store, capsys):
    engine, sessions = fill_store
    before = await _rows(sessions)
    statements = []

    def capture(_conn, _cursor, statement, *_args):
        statements.append(statement.lower())

    event.listen(engine.sync_engine, "before_cursor_execute", capture)
    try:
        assert await fill._run(batch_size=2, max_batches=1, dry_run=True, cutoff=CUTOFF) == 2
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", capture)
    assert await _rows(sessions) == before
    assert all("for update" not in sql and not sql.startswith("update") for sql in statements)
    output = capsys.readouterr().out
    assert "lower bound" in output and "2" in output
    assert await fill._run(batch_size=2, max_batches=1, dry_run=False, cutoff=CUTOFF) == 2
    assert await fill._run(batch_size=2, max_batches=3, dry_run=False, cutoff=CUTOFF) == 0
    assert await fill._run(batch_size=2, max_batches=1, dry_run=False, cutoff=CUTOFF) == 0
    output += capsys.readouterr().out
    for secret in ("Sam Rivera", "synthetic", "Asia/Kathmandu", "en-US", str(UUID(int=1))):
        assert secret not in output
    assert CUTOFF.isoformat() in output
    assert (await _rows(sessions))[UUID(int=10)]["format_preferences"] is None


@pytest.mark.parametrize("batch_size", [0, -1, 1001])
async def test_batch_size_is_bounded_before_query(batch_size):
    with pytest.raises(ValueError, match="batch_size"):
        await fill.backfill_batch(None, batch_size=batch_size, cutoff=CUTOFF)


@pytest.mark.parametrize("flag", ["--batch-size", "--max-batches"])
@pytest.mark.parametrize("value", ["0", "-1", "1001", "not-an-integer"])
def test_cli_rejects_unbounded_arguments_without_opening_db(flag, value):
    result = subprocess.run(  # noqa: S603 -- local script and fixed parameterized test inputs
        [sys.executable, str(Path(fill.__file__)), flag, value],
        env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1])},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2
    assert "1" in result.stderr and "1000" in result.stderr


def test_cli_errors_do_not_print_sql_or_values(monkeypatch, capsys):
    def fail(coroutine):
        coroutine.close()
        raise RuntimeError("synthetic-secret SQL")

    monkeypatch.setattr(fill.asyncio, "run", fail)
    assert fill.main([]) == 1
    assert capsys.readouterr().err == "Report format backfill failed; no values were logged.\n"


@pytest.mark.pg
@pytest.mark.parametrize("fill_store", ["pg"], indirect=True)
async def test_concurrent_batches_are_disjoint_and_preserve_existing_snapshot(fill_store):
    engine, sessions = fill_store
    assert engine.dialect.name == "postgresql"
    ready = [asyncio.Event(), asyncio.Event()]
    release = asyncio.Event()
    chosen = [set(), set()]

    async def worker(index):
        async with sessions() as session:
            assert await fill.backfill_batch(session, batch_size=2, cutoff=CUTOFF) == 2
            chosen[index] = set(
                (
                    await session.scalars(
                        select(ProfileShareLink.id).where(
                            ProfileShareLink.format_preferences.is_not(None),
                            ProfileShareLink.id != UUID(int=7),
                        )
                    )
                ).all()
            )
            ready[index].set()
            await asyncio.wait_for(release.wait(), 5)
            await session.commit()

    tasks = [asyncio.create_task(worker(i)) for i in range(2)]
    try:
        await asyncio.wait_for(asyncio.gather(*(event.wait() for event in ready)), 5)
        assert len(chosen[0]) == len(chosen[1]) == 2
        assert chosen[0].isdisjoint(chosen[1])
    finally:
        release.set()
        await asyncio.gather(*tasks)
    assert (await _rows(sessions))[UUID(int=7)]["format_preferences"] == PRESERVED


@pytest.mark.pg
@pytest.mark.parametrize("fill_store", ["pg"], indirect=True)
async def test_locked_only_batch_cannot_claim_completion_and_rollback_resumes(fill_store):
    engine, sessions = fill_store
    assert engine.dialect.name == "postgresql"
    async with sessions() as locker:
        await locker.execute(select(ProfileShareLink.id).with_for_update())
        async with sessions() as other:
            assert (
                await asyncio.wait_for(fill.backfill_batch(other, batch_size=2, cutoff=CUTOFF), 5)
                == 0
            )
            await other.commit()
        assert (
            await asyncio.wait_for(
                fill._run(batch_size=2, max_batches=3, dry_run=False, cutoff=CUTOFF), 5
            )
            == 2
        )
        await locker.rollback()
    assert await fill._run(batch_size=2, max_batches=4, dry_run=False, cutoff=CUTOFF) == 0
