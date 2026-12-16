# ruff: noqa: F811, F401 -- pytest discovers the explicitly imported `enforced_mode` fixture.
"""PostgreSQL proof: one reset link, one committed winner, no session issued.

Real routes and the real ``confirm_reset_reference`` on distinct backends, the first actor
paused at its authority commit with the account lock held and the second proven blocked
behind it. Needs PostgreSQL and Redis:

    DM_TEST_DATABASE_URL=... DM_TEST_REDIS_URL=... DM_TEST_MIGRATION_DATABASE_URL=... \\
      python -m pytest -p no:cacheprovider -W ignore tests/test_reset_enforcement_pg.py
"""

from __future__ import annotations

import contextlib

import pytest
from fastapi import HTTPException
from sqlalchemy import update

from app import db as app_db
from app.models import User
from app.services import password_reset, password_reset_hold
from tests.enforcement_cases import RESET_INVALID, reset_case, run_reset_race
from tests.test_session_enforcement_http import NEW_PASSWORD, _auth, enforced_mode


@pytest.mark.pg_race
@pytest.mark.parametrize("first", ["reset-a", "reset-b"])
async def test_reset_link_has_exactly_one_committed_winner(
    pg_client, pg_race, mail, enforced_mode, monkeypatch, first
):
    async with reset_case(pg_client, pg_race, mail) as c:
        statuses, codes, blocking_edges = await run_reset_race(
            c, monkeypatch, first=first, competitor="reset"
        )
        # The held first actor wins; the HTTP loser (open + handle) gets the link's
        # uniform refusal.
        assert statuses == [204, 404]
        assert codes.count("capability_unavailable") == 1
        assert blocking_edges == 1
        assert (await c.snapshot()).token_version == c.original_version + 1
        assert await c.consumed_reset_count() == 1
        assert await c.session_count() == c.seeded_sessions  # nothing issued


@pytest.mark.pg_race
@pytest.mark.parametrize("first", ["direct", "handle"])
async def test_direct_and_handle_confirmation_share_consumption(
    pg_client, pg_race, mail, enforced_mode, monkeypatch, first
):
    async with reset_case(pg_client, pg_race, mail) as c:
        competitor = "handle" if first == "direct" else "direct"
        statuses, codes, edges = await run_reset_race(
            c, monkeypatch, first=first, competitor=competitor
        )
        # The loser is the service refusal (400 reset_invalid) or the HTTP flow's uniform 404.
        assert sorted(statuses) in ([204, 400], [204, 404])
        assert codes.count("reset_invalid") + codes.count("capability_unavailable") == 1
        assert edges == 1
        snap = await c.snapshot()
        assert snap.token_version == c.original_version + 1
        assert await c.consumed_reset_count() == 1
        assert await c.session_count() == c.seeded_sessions
        assert all(row[1] != "None" for row in snap.sessions)  # every chain revoked
        assert all(row[1] != "None" for row in snap.pats) and snap.passkeys == []


@pytest.mark.pg_race
async def test_two_handles_to_one_link_consume_it_once(
    pg_client, pg_race, mail, enforced_mode, monkeypatch
):
    async with reset_case(pg_client, pg_race, mail) as c:
        statuses, codes, edges = await run_reset_race(
            c, monkeypatch, first="handle", competitor="handle"
        )
        assert statuses == [204, 400] and codes.count("reset_invalid") == 1
        assert await c.consumed_reset_count() == 1
        assert (await c.snapshot()).token_version == c.original_version + 1


@pytest.mark.pg_race
@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("reset", "password_change"),
        ("password_change", "reset"),
        ("reset", "email_change"),
        ("email_change", "reset"),
    ],
)
async def test_reset_and_credential_change_in_either_order(
    pg_client, pg_race, mail, enforced_mode, monkeypatch, first, second
):
    """If the credential change wins, the reset fails unchanged; if the reset wins, the
    stale authenticated change cannot commit. Either way the version moves once."""
    async with reset_case(pg_client, pg_race, mail) as c:
        statuses, codes, edges = await run_reset_race(
            c, monkeypatch, first=first, competitor=second
        )
        assert edges == 1
        if first == "reset":
            # The change's account lock (``lock_credential_user`` with the caller's version)
            # finds the version the reset advanced: 401 "session expired", nothing written.
            assert statuses == [204, 401], statuses
            assert await c.consumed_reset_count() == 1
        else:
            # The change commits (password: 200 + replacement session; email: 204); the
            # reset's locked recheck then refuses.
            won = 200 if first == "password_change" else 204
            assert statuses == [won, 404] and codes[1] == "capability_unavailable", (
                statuses,
                codes,
            )
            assert await c.consumed_reset_count() == 0
        assert (await c.snapshot()).token_version == c.original_version + 1


@pytest.mark.pg_race
async def test_old_mailbox_link_changes_nothing(pg_client, pg_race, mail, enforced_mode):
    async with reset_case(pg_client, pg_race, mail) as c:
        token = await c.request_reset()
        assert (await c.change_email("new-mailbox-race@example.com")).status_code == 204
        before = await c.snapshot()
        reply = await c.post(token)
        assert (reply.status_code, reply.json()) == (
            404,
            {"detail": {"code": "capability_unavailable"}},
        )
        assert await c.snapshot() == before


@pytest.mark.pg_race
async def test_stale_preloaded_identity_loses_to_a_committed_change(
    pg_client, pg_race, mail, enforced_mode, monkeypatch
):
    """The preflight (unlocked resolve, screening, KDF) sees a live link. The competitor
    commits only after it returns, just before the account lock, so the refusal comes
    from the locked ``populate_existing`` recheck, not from the earlier resolve."""
    async with reset_case(pg_client, pg_race, mail) as c:
        reference = await c.reference(await c.request_reset())
        before = await c.snapshot()
        real_lock, reached = password_reset.lock_credential_user, []

        async def competitor_then_lock(session, user_id, **kwargs):
            reached.append(1)
            async with pg_race.participant("competitor") as p:
                await p.session.execute(
                    update(User)
                    .where(User.id == user_id)
                    .values(token_version=User.token_version + 1)
                )
                await p.session.commit()
            return await real_lock(session, user_id, **kwargs)

        monkeypatch.setattr(password_reset, "lock_credential_user", competitor_then_lock)
        reply = await c.handle(reference)
        assert reached == [1]  # the preflight passed and the locked phase ran
        assert reply.status_code == 400 and reply.detail == RESET_INVALID
        after = await c.snapshot()
        assert after.token_version == before.token_version + 1  # the competitor's bump only
        after.token_version = before.token_version
        assert after == before  # password, sessions, PATs, passkeys, row unconsumed


@pytest.mark.pg_race
async def test_a_failure_after_the_cut_leaves_the_link_usable(
    pg_client, pg_race, mail, enforced_mode, monkeypatch
):
    async with reset_case(pg_client, pg_race, mail) as c:
        token = await c.request_reset()
        before = await c.snapshot()

        async def broken(*args, **kwargs):
            raise RuntimeError("injected")

        real = password_reset_hold.revoke_all_passkeys
        monkeypatch.setattr(password_reset_hold, "revoke_all_passkeys", broken)
        with pytest.raises(RuntimeError):
            await c.handle(await c.reference(token))
        monkeypatch.setattr(password_reset_hold, "revoke_all_passkeys", real)
        assert await c.snapshot() == before
        assert (await c.post(token)).status_code == 204
        assert await c.consumed_reset_count() == 1


@pytest.mark.pg_race
async def test_reset_then_fresh_sign_in_then_change_revokes_it(
    pg_client, pg_race, mail, enforced_mode
):
    async with reset_case(pg_client, pg_race, mail) as c:
        assert (await c.post(await c.request_reset())).status_code == 204
        async with app_db.SessionLocal() as s:  # the fixture's TOTP is not this test's subject
            await s.execute(update(User).where(User.id == c.user_id).values(totp_enabled=False))
            await s.commit()
        fresh = await c.sign_in(NEW_PASSWORD)
        changed = await c.client.post(
            "/auth/change-password",
            json={"current_password": NEW_PASSWORD, "new_password": "next passphrase 555"},
            headers=_auth(fresh["access_token"]),
        )
        assert changed.status_code == 200, changed.text
        assert (await c.client.get("/me", headers=_auth(fresh["access_token"]))).status_code == 401
        assert (await c.snapshot()).token_version == c.original_version + 2


# --- real Redis admission ------------------------------------------------------------------


@contextlib.asynccontextmanager
async def _redis_for_routes(redis):
    """Route requests to ``redis``; restore (or pop) the previous override on exit."""
    from app.deps import get_redis
    from app.main import app

    previous = app.dependency_overrides.get(get_redis)
    app.dependency_overrides[get_redis] = lambda: redis
    try:
        yield
    finally:
        if previous is None:
            app.dependency_overrides.pop(get_redis, None)
        else:
            app.dependency_overrides[get_redis] = previous


@pytest.mark.foundation_redis
@pytest.mark.security_foundation
@pytest.mark.parametrize("action", ["direct", "reference"])
async def test_live_proof_completes_with_saturated_guessing(
    pg_client, pg_race, mail, enforced_mode, monkeypatch, real_auth_redis, action
):
    """Ordinary reset guesses saturated; a live proof still completes, an unproven one is
    refused without KDF, row or key allocation."""
    kdf = []
    real_hash = password_reset.hash_password_async

    async def counted(*args, **kwargs):
        kdf.append(1)
        return await real_hash(*args, **kwargs)

    monkeypatch.setattr(password_reset, "hash_password_async", counted)
    async with _redis_for_routes(real_auth_redis), reset_case(pg_client, pg_race, mail) as c:
        token = await c.request_reset()
        for _ in range(64):  # well past the 20/hour network ceiling
            reply = await c.post("not-a-link")
            if reply.status_code == 429:
                break
            assert reply.status_code == 404  # the open's uniform refusal
        else:
            raise AssertionError("ordinary reset guessing never saturated")
        before = await c.snapshot()
        assert (await c.post("still-not-a-link")).status_code == 429 and kdf == []
        assert await c.snapshot() == before
        if action == "direct":
            reply = await c.post(token)
        else:
            reply = await c.handle(await c.reference(token), redis=real_auth_redis)
        assert reply.status_code == 204 and kdf == [1]
        assert await c.consumed_reset_count() == 1


@pytest.mark.foundation_redis
@pytest.mark.security_foundation
@pytest.mark.parametrize("action", ["direct", "reference"])
async def test_global_admission_failure_precedes_sql_and_kdf(
    pg_client, pg_race, mail, enforced_mode, monkeypatch, real_auth_redis, action
):
    from redis.asyncio import Redis

    async with _redis_for_routes(real_auth_redis), reset_case(pg_client, pg_race, mail) as c:
        token = await c.request_reset()
        reference = await c.reference(token)
        before = await c.snapshot()
        dead = Redis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=0.2)
        calls = []

        async def tracked(*args, **kwargs):
            calls.append(1)

        monkeypatch.setattr(password_reset, "hash_password_async", tracked)
        monkeypatch.setattr(password_reset, "resolve_reset_reference", tracked)
        try:
            if action == "direct":
                async with _redis_for_routes(dead):
                    reply = await c.post(token)
                status, retry = reply.status_code, reply.headers.get("retry-after")
            else:
                from fastapi import Request

                with pytest.raises(HTTPException) as refused:
                    await password_reset.prepare_reset_confirmation(
                        None,
                        dead,
                        Request({"type": "http", "headers": [], "client": ("203.0.113.8", 1)}),
                        reference=reference,
                        new_password=NEW_PASSWORD,
                    )
                status = refused.value.status_code
                retry = (refused.value.headers or {}).get("Retry-After")
        finally:
            await dead.aclose()
        assert (status, retry) == (503, "5")
        assert calls == []
        assert await c.snapshot() == before
