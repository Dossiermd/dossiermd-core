"""The test fixtures must release each test's database — the suite once kept all of them.

Every test gets a fresh in-memory SQLite engine, and two caches outlived them: FastAPI's
dependency-callable caches held a per-test `get_session` override closure (and through it the
engine), and every ORM mapper's compiled-statement cache held the engine's dialect. The suite
grew by about 1 MB a test — gigabytes, and as much again per pytest-xdist worker. These run the
fixtures' context managers a few times and require every engine and dialect they made to be
collectable afterwards.
"""

from __future__ import annotations

import gc
import weakref

import app.db as appdb
from app.models.user import User
from tests.account_acceptance import valid_acceptance
from tests.conftest import _sqlite_client, _sqlite_session


def _alive(refs: list[weakref.ref]) -> list[object]:
    gc.collect()
    return [obj for ref in refs if (obj := ref()) is not None]


async def test_the_client_fixture_releases_each_tests_engine(memory_auth_policy) -> None:
    refs: list[weakref.ref] = []
    for i in range(3):
        async with _sqlite_client() as client:
            # A real request: it resolves the overridden dependencies and flushes ORM inserts,
            # which is what filled both caches.
            resp = await client.post(
                "/auth/register",
                json={
                    "acceptance": valid_acceptance(),
                    "email": f"fixture-memory-{i}@example.com",
                    "password": "correct horse battery staple",
                    "display_name": "Fixture memory",
                    "family_name": "Fixture memory",
                    "country": "GB",
                },
            )
            assert resp.status_code == 201, resp.text
            engine = appdb.SessionLocal.kw["bind"]
            refs += [weakref.ref(engine), weakref.ref(engine.sync_engine.dialect)]
            del engine
    assert not _alive(refs), "a finished test's engine or dialect is still reachable"


async def test_the_db_session_fixture_releases_each_tests_engine() -> None:
    refs: list[weakref.ref] = []
    for i in range(3):
        async with _sqlite_session() as session:
            session.add(
                User(
                    email=f"fixture-memory-{i}@example.com",
                    password_hash="unused",
                    display_name="Fixture memory",
                )
            )
            await session.flush()
            refs += [weakref.ref(session.bind), weakref.ref(session.bind.sync_engine.dialect)]
    del session  # the loop variable would otherwise keep the last engine alive
    assert not _alive(refs), "a finished test's engine or dialect is still reachable"


async def test_the_client_fixture_deletes_its_database_file(memory_auth_policy, tmp_path) -> None:
    """pytest keeps every test's tmp_path for the whole run; a ~3 MB database file per test
    filled the CI runner's disk (both the self-hosted and the hosted one)."""
    db_file = tmp_path / "client.db"
    async with _sqlite_client(db_file=db_file) as client:
        resp = await client.get("/health")
        assert resp.status_code < 500
        assert db_file.exists(), "the test needs a real file database to prove anything"
    assert not list(tmp_path.iterdir()), "the fixture left its database behind"
