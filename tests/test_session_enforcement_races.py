# ruff: noqa: F811, F401 -- pytest discovers the explicitly imported `enforced_mode` fixture.
"""Sequential host feedback for the HTTP races in test_session_enforcement_pg.py.

SQLite has no row locks, so nothing here claims concurrency: ``race`` runs the first request
to completion and then the second (the "held" order) and the same end-state assertions run.
PostgreSQL stays the race authority.
"""

from contextlib import asynccontextmanager

import pytest

from app import db
from tests import test_session_enforcement_pg as cases
from tests.test_session_enforcement_http import enforced_mode


class _Observer:
    @asynccontextmanager
    async def observer(self):
        async with db.SessionLocal() as session:
            try:
                yield session
            finally:
                await session.rollback()


async def _sequential(pg_race, monkeypatch, held, first, second):
    a = await first()
    return a, await second()


@pytest.fixture(autouse=True)
def sequential(monkeypatch):
    monkeypatch.setattr(cases, "race", _sequential)


@pytest.mark.parametrize("same_id", [True, False])
async def test_same_predecessor(client, enforced_mode, monkeypatch, same_id):
    await cases.test_same_predecessor_yields_exactly_one_successor(
        client, _Observer(), enforced_mode, monkeypatch, True, same_id
    )


@pytest.mark.parametrize("first", ["reuse", "rotate"])
async def test_reuse_vs_rotation(client, enforced_mode, monkeypatch, first):
    await cases.test_http_reuse_and_successor_rotation_end_in_one_revoked_chain(
        client, _Observer(), enforced_mode, monkeypatch, True, first
    )


@pytest.mark.parametrize("first", ["refresh", "logout"])
async def test_refresh_vs_logout(client, enforced_mode, monkeypatch, first):
    await cases.test_http_refresh_vs_logout_ends_with_the_install_signed_out(
        client, _Observer(), enforced_mode, monkeypatch, True, first
    )


async def test_refresh_vs_revoke_all(client, enforced_mode, monkeypatch):
    await cases.test_http_refresh_vs_revoke_all_cuts_the_account_exactly_once(
        client, _Observer(), enforced_mode, monkeypatch, True
    )


async def test_refresh_vs_password_replacement(client, enforced_mode, monkeypatch):
    await cases.test_http_refresh_vs_password_replacement_leaves_one_replacement_session(
        client, _Observer(), enforced_mode, monkeypatch, True
    )


@pytest.mark.parametrize("same_digest", [True, False])
async def test_device_less_digests(client, enforced_mode, monkeypatch, same_digest):
    await cases.test_http_concurrent_device_less_digests_cut_the_account_once(
        client, _Observer(), enforced_mode, monkeypatch, True, same_digest
    )


@pytest.mark.parametrize("first", ["native", "browser"])
async def test_native_and_browser_legacy_exchange(
    db_session, monkeypatch, first, memory_auth_policy
):
    from tests.test_sessions_core import LocalHarness

    await cases.test_http_native_and_browser_legacy_exchanges_admit_one_transport(
        LocalHarness(db_session.bind), monkeypatch, first
    )
