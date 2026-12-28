"""Context fences and real PostgreSQL lock races, observed independently."""

import asyncio
from dataclasses import replace
from datetime import timedelta

import pytest
from sqlalchemy import delete, select

from app.models import AuthSession, BrowserAuthContext, RefreshCredential, User, UserDevice
from app.services import browser_sessions as contexts
from app.services import sessions as core
from tests.browser_session_cases import browser_case
from tests.session_cases import request_id, session_case

pytestmark = [pytest.mark.pg, pytest.mark.security_foundation]


@pytest.mark.parametrize("realm", ["user", "admin"])
async def test_stale_logout_cannot_clear_new_context_cookie(pg_race, realm):
    async with browser_case(pg_race, realm=realm) as c:
        old_epoch = c.epoch
        reserved = await c.reserve()
        await c.complete_reserved()
        before = await c.read_context()
        reply = await c.post(
            "/logout",
            {
                "context_id": str(c.context_id),
                "target_epoch": old_epoch,
                "operation_id": c.operation_id(17),
            },
            epoch=old_epoch,
        )
        assert reply.status_code == 204
        assert reply.headers.get_list("set-cookie") == []
        assert (await c.read_context()).epoch == before.epoch == reserved["epoch"]
        assert (await c.core.read_session()).revoked_at is None


async def test_reserved_completion_fails_after_context_logout(pg_race):
    async with browser_case(pg_race) as c:
        reserved = await c.reserve()
        binding = replace(c.core.browser, epoch=reserved["epoch"])
        reply = await c.post(
            "/logout",
            {
                "context_id": str(c.context_id),
                "target_epoch": reserved["epoch"],
                "operation_id": c.operation_id(18),
            },
        )
        assert reply.status_code == 204
        c.core.browser = binding
        outcome = await c.core.create()
        assert outcome.result is None
        assert (outcome.failure.status, outcome.failure.code) == (409, "auth_context_superseded")


@pytest.mark.parametrize("realm", ["user", "admin"])
async def test_begin_and_logout_retries_are_idempotent(pg_race, realm):
    async with browser_case(pg_race, realm=realm) as c:
        old = c.epoch
        body = {"action": "begin_signin", "expected_epoch": old, "operation_id": c.operation_id(2)}
        first = await c.post("/browser-context", body, epoch=old)
        retry = await c.post("/browser-context", body, epoch=old)
        assert first.status_code == retry.status_code == 200
        assert first.json() == retry.json()
        assert first.json()["epoch"] == old + 1
        c.epoch = old + 1
        await c.reserve(operation=3)
        stale = await c.post("/browser-context", body, epoch=old)
        assert stale.status_code == 409
        before = await c.read_context()
        future = await c.post(
            "/logout",
            {
                "context_id": str(c.context_id),
                "target_epoch": before.epoch + 1,
                "operation_id": c.operation_id(9),
            },
            epoch=before.epoch + 1,
        )
        assert future.status_code == 409
        assert (await c.read_context()).epoch == before.epoch
        c.client.cookies.delete(c.refresh_cookie_name)
        logout = {
            "context_id": str(c.context_id),
            "target_epoch": before.epoch,
            "operation_id": c.operation_id(10),
        }
        first = await c.post("/logout", logout, epoch=before.epoch)
        retry = await c.post("/logout", logout, epoch=before.epoch)
        assert first.status_code == retry.status_code == 204
        assert len(first.headers.get_list("set-cookie")) == 1
        assert retry.headers.get_list("set-cookie") == []
        assert (await c.read_context()).epoch == before.epoch + 1
        assert (
            (await c.core.device()).auth_epoch == c.core.initial_device_epoch
            if realm == "user"
            else True
        )


@pytest.mark.parametrize("realm", ["user", "admin"])
async def test_read_refresh_deadlines_and_rotation_recovery(pg_race, realm):
    async with browser_case(pg_race, realm=realm) as c:
        before = await c.read_context()
        first = await c.post("/browser-context", {"action": "read"}, epoch=None)
        assert first.status_code == 200 and not first.headers.get_list("set-cookie")
        old_cookie = c.client.cookies.get(c.refresh_cookie_name)
        first = await c.post("/refresh", {"request_id": c.operation_id(1)})
        assert first.status_code == 200 and "refresh_token" not in first.json()
        c.client.cookies.set(c.refresh_cookie_name, old_cookie, domain=c.cookie_host, path="/")
        with c.at(c.core.now + timedelta(seconds=31)):
            retry = await c.post("/refresh", {"request_id": c.operation_id(1)})
        assert retry.status_code == 200 and retry.json()["refresh_generation"] == 1
        advanced = await c.post("/refresh", {"request_id": c.operation_id(2)})
        assert advanced.status_code == 200
        c.client.cookies.set(c.refresh_cookie_name, old_cookie, domain=c.cookie_host, path="/")
        old = await c.post("/refresh", {"request_id": c.operation_id(1)})
        assert old.status_code == 409 and old.json()["detail"]["code"] == "refresh_superseded"
        after = await c.read_context()
        assert after.expires_at == before.expires_at
        assert (
            await c.core.read_session()
        ).absolute_expires_at == c.core.initial.absolute_expires_at
        assert (await c.core.read_session()).revoked_at is None


@pytest.mark.parametrize("realm", ["user", "admin"])
async def test_unknown_and_opposite_realm_context_do_not_disclose_or_delete(pg_race, realm):
    async with browser_case(pg_race, realm=realm) as c:
        foreign = request_id(991)
        c.client.cookies.set(c.context_cookie_name, foreign, domain=c.cookie_host, path="/")
        reply = await c.post(
            "/logout",
            {
                "context_id": str(c.context_id),
                "target_epoch": c.epoch,
                "operation_id": c.operation_id(8),
            },
        )
        assert reply.status_code == 204 and not reply.headers.get_list("set-cookie")
        # Reading replaces it with a fresh context, never one keyed by the presented value.
        reply = await c.post("/browser-context", {"action": "read"}, epoch=None)
        assert reply.status_code == 200 and reply.json()["epoch"] == 0
        assert reply.json()["context_id"] != str(c.context_id)
        assert len(reply.headers.get_list("set-cookie")) == 1
        assert c.client.cookies.get(c.context_cookie_name) != foreign
        # The refresh cookie belongs to the other context, so the new one opens nothing.
        reply = await c.post("/refresh", {"request_id": c.operation_id(9)}, epoch=0)
        assert reply.status_code == 401 and not reply.headers.get_list("set-cookie")
        assert (await c.core.read_session()).revoked_at is None
        # The same random value hashed in the other realm cannot resolve this row.
        async with pg_race.observer() as session:
            assert (
                await session.scalar(
                    select(BrowserAuthContext.id).where(
                        BrowserAuthContext.secret_hash
                        == core.hash_browser_secret(
                            c.core.browser.secret, "admin" if realm == "user" else "user"
                        )
                    )
                )
                is None
            )
            if realm == "admin":
                assert (
                    await session.scalar(
                        select(UserDevice.id).where(UserDevice.user_id == c.core.user_id)
                    )
                    is None
                )


@pytest.mark.pg_race
@pytest.mark.parametrize("realm", ["user", "admin"])
@pytest.mark.parametrize(
    "operation", ["begin_completion", "refresh_logout", "duplicate_logout", "stale_logout_login"]
)
@pytest.mark.parametrize("reverse", [False, True])
async def test_context_mutations_serialize_at_context_lock(pg_race, realm, operation, reverse):
    async with browser_case(pg_race, realm=realm) as c:
        # Each winner holds the real context lock until before its commit. The loser is
        # independently checked out and a third connection proves the blocking edge.
        if operation in ("begin_completion", "stale_logout_login"):
            await c.reserve()
        epoch = c.epoch
        logout_target = epoch - 1 if operation == "stale_logout_login" else epoch
        checkpoint = pg_race.checkpoint("context-holder")
        checkpoint.start.set()
        participants = {}

        async def perform(session, kind):
            await session.rollback()  # participant PID probe is not part of the operation

            if kind == "begin":
                return await contexts.begin_signin(
                    session,
                    secret=c.core.browser.secret,
                    realm=realm,
                    expected_epoch=epoch,
                    operation_id=request_id(80),
                    now=c.core.now,
                )
            if kind == "complete":
                return await core.create_session(session, **c.core.create_args())
            if kind == "refresh":
                return await core.rotate(
                    session, **c.core.rotate_args(c.core.initial.refresh_token, request_id(81))
                )
            return await contexts.logout_context(
                session,
                secret=c.core.browser.secret,
                realm=realm,
                context_id=c.context_id,
                target_epoch=logout_target,
                operation_id=request_id(82),
                now=c.core.now,
            )

        kinds = {
            "begin_completion": ("begin", "complete"),
            "refresh_logout": ("refresh", "logout"),
            "duplicate_logout": ("logout", "logout"),
            "stale_logout_login": ("logout", "complete"),
        }[operation]
        if reverse:
            kinds = kinds[::-1]

        async def holder():
            async with pg_race.participant("holder") as p:
                participants["holder"] = p.pid
                # Hook the transaction's flush-before-commit with the core's real lock held.
                original_commit = p.session.commit

                async def commit():
                    await p.session.flush()
                    await checkpoint.pause()
                    await original_commit()

                p.session.commit = commit
                return await perform(p.session, kinds[0])

        async def waiter():
            await checkpoint.arrived.wait()
            async with pg_race.participant("waiter") as p:
                participants["waiter"] = p.pid
                return await perform(p.session, kinds[1])

        async def observer():
            await checkpoint.arrived.wait()
            while "waiter" not in participants:
                import asyncio

                await asyncio.sleep(0)
            assert participants["holder"] != participants["waiter"]
            await pg_race.assert_blocked(participants["waiter"], participants["holder"])
            checkpoint.release.set()

        results = await pg_race.run(holder, waiter, observer)
        by_kind = dict(zip(kinds, results[:2], strict=True))
        after = await c.read_context()
        initial = await c.core.read_session()
        assert initial.revoked_at is not None
        from app.models import AuthSession

        async with pg_race.observer() as session:
            principal = AuthSession.user_id if realm == "user" else AuthSession.admin_user_id
            chains = list(
                (
                    await session.scalars(select(AuthSession).where(principal == c.core.user_id))
                ).all()
            )
            live = [chain for chain in chains if chain.revoked_at is None]
            if operation == "begin_completion":
                assert after.epoch == epoch + 1 and after.state == "reserved"
                assert by_kind["begin"].epoch == epoch + 1
                completion = by_kind["complete"]
                if reverse:
                    assert completion.result is not None
                    assert len(chains) == 2
                    assert all(chain.revoked_at is not None for chain in chains)
                else:
                    assert completion.result is None
                    assert completion.failure == core.SessionFailure(409, "auth_context_superseded")
                    assert len(chains) == 1
                assert live == []
            elif operation == "refresh_logout":
                assert after.epoch == epoch + 1 and after.state == "signed_out"
                assert by_kind["logout"].clear_refresh is True
                refresh = by_kind["refresh"]
                if reverse:
                    assert refresh.result is None
                    assert refresh.failure == core.SessionFailure(401, "revoked")
                    assert initial.current_generation == 0
                else:
                    assert refresh.result is not None and refresh.result.generation == 1
                    assert initial.current_generation == 1
                assert len(chains) == 1 and live == []
            elif operation == "duplicate_logout":
                assert after.epoch == epoch + 1 and after.state == "signed_out"
                assert results[0].clear_refresh is True
                assert results[1].clear_refresh is False
                assert len(chains) == 1 and live == []
                assert initial.current_generation == 0
            else:
                assert after.epoch == epoch and after.state == "active"
                assert by_kind["logout"].clear_refresh is False
                assert by_kind["complete"].result is not None
                assert len(chains) == 2 and len(live) == 1
                assert live[0].id == by_kind["complete"].result.session_id
                assert live[0].browser_epoch == epoch and live[0].current_generation == 0


@pytest.mark.parametrize("realm", ["user", "admin"])
async def test_missing_or_expired_context_is_created_once(pg_race, realm):
    from uuid import UUID

    async with browser_case(pg_race, realm=realm) as c:
        c.client.cookies.delete(c.context_cookie_name)
        reply = await c.post("/browser-context", {"action": "read"}, epoch=None)
        assert reply.status_code == 200 and reply.json()["epoch"] == 0
        new_id = UUID(reply.json()["context_id"])
        assert new_id != c.context_id and len(reply.headers.get_list("set-cookie")) == 1
        again = await c.post("/browser-context", {"action": "read"}, epoch=None)
        assert again.json() == reply.json() and not again.headers.get_list("set-cookie")
        with c.at(c.core.now + timedelta(days=91)):
            expired = await c.post("/browser-context", {"action": "read"}, epoch=None)
        assert expired.status_code == 200 and expired.json()["epoch"] == 0
        assert UUID(expired.json()["context_id"]) != new_id
        assert len(expired.headers.get_list("set-cookie")) == 1
        async with pg_race.observer() as session:
            assert (await session.get(BrowserAuthContext, new_id)).epoch == 0


@pytest.mark.parametrize("realm", ["user", "admin"])
async def test_a_browser_from_before_a_database_reset_can_sign_in_again(pg_race, realm):
    """Its cookies outlive every row they name. It used to be refused until they were cleared."""
    async with browser_case(pg_race, realm=realm) as c:
        async with pg_race.observer() as session:
            await session.execute(delete(RefreshCredential))
            await session.execute(delete(AuthSession))
            await session.execute(delete(BrowserAuthContext))
            await session.commit()
        read = await c.post("/browser-context", {"action": "read"}, epoch=None)
        assert read.status_code == 200 and read.json()["epoch"] == 0
        refused = await c.post("/refresh", {"request_id": c.operation_id(1)}, epoch=0)
        assert refused.status_code == 401
        begun = await c.post(
            "/browser-context",
            {"action": "begin_signin", "expected_epoch": 0, "operation_id": c.operation_id(2)},
            epoch=0,
        )
        assert begun.status_code == 200
        assert begun.json() == {"context_id": read.json()["context_id"], "epoch": 1}


@pytest.mark.parametrize("realm", ["user", "admin"])
async def test_old_context_logout_preserves_newer_install_chain(pg_race, realm):
    from app.models import AuthSession

    async with browser_case(pg_race, realm=realm) as c:
        async with pg_race.observer() as session:
            new_context = await contexts.read_context(
                session, secret=None, realm=realm, now=c.core.now
            )
        new_browser = core.BrowserBinding(
            new_context.context_id, new_context.epoch, new_context.secret
        )
        outcome = await c.core.create(browser=new_browser)
        assert outcome.result is not None
        original_device = await c.core.device() if realm == "user" else None
        reply = await c.post(
            "/logout",
            {
                "context_id": str(c.context_id),
                "target_epoch": c.epoch,
                "operation_id": c.operation_id(66),
            },
        )
        assert reply.status_code == 204
        async with pg_race.observer() as session:
            chain = await session.get(AuthSession, outcome.result.session_id)
            assert chain.revoked_at is None
        if original_device:
            assert (await c.core.device()).auth_epoch == original_device.auth_epoch
            assert reply.headers.get_list("set-cookie") == []


@pytest.mark.pg_race
@pytest.mark.parametrize("reverse", [False, True])
async def test_different_contexts_serialize_logout_and_signin_at_account_lock(pg_race, reverse):
    from app.models import AuthSession

    async with browser_case(pg_race) as c:
        async with pg_race.observer() as session:
            new_context = await contexts.read_context(
                session, secret=None, realm="user", now=c.core.now
            )
        c.context_ids.add(new_context.context_id)
        binding = core.BrowserBinding(new_context.context_id, new_context.epoch, new_context.secret)
        checkpoint = pg_race.checkpoint("account-holder")
        checkpoint.start.set()
        pids = {}

        async def perform(session, signin):
            await session.rollback()
            if signin:
                return await core.create_session(session, **c.core.create_args(browser=binding))
            return await contexts.logout_context(
                session,
                secret=c.core.browser.secret,
                realm="user",
                context_id=c.context_id,
                target_epoch=c.epoch,
                operation_id=c.operation_id(61),
                now=c.core.now,
            )

        async def holder():
            async with pg_race.participant("holder") as p:
                pids["holder"] = p.pid
                original = p.session.commit

                async def commit():
                    await p.session.flush()
                    await checkpoint.pause()
                    await original()

                p.session.commit = commit
                return await perform(p.session, reverse)

        async def waiter():
            await checkpoint.arrived.wait()
            async with pg_race.participant("waiter") as p:
                pids["waiter"] = p.pid
                return await perform(p.session, not reverse)

        async def observer():
            import asyncio

            await checkpoint.arrived.wait()
            while "waiter" not in pids:
                await asyncio.sleep(0)
            assert pids["holder"] != pids["waiter"]
            await pg_race.assert_blocked(pids["waiter"], pids["holder"])
            checkpoint.release.set()

        results = await pg_race.run(holder, waiter, observer)
        created = results[0 if reverse else 1]
        assert created.result is not None
        async with pg_race.observer() as session:
            assert (await session.get(AuthSession, created.result.session_id)).revoked_at is None
        assert (await c.core.device()).auth_epoch == 2


async def test_fixture_cleanup_waits_for_a_request_that_is_still_finishing(pg_race):
    # A page's last request locks its context and then its user. The cleanup must take the
    # context first too, or the two deadlock.
    fixture = session_case(pg_race, transport="browser")
    case = await fixture.__aenter__()
    async with pg_race.observer() as request:
        await request.execute(
            select(BrowserAuthContext.id)
            .where(BrowserAuthContext.id == case.browser.context_id)
            .with_for_update()
        )
        cleanup = asyncio.create_task(fixture.__aexit__(None, None, None))
        await asyncio.sleep(0.5)
        assert not cleanup.done()
        await request.execute(select(User.id).where(User.id == case.user_id).with_for_update())
        await request.commit()
    await cleanup
