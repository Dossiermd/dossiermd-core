"""Real PostgreSQL proof/mutation fences; SQLite is not lock evidence."""

import asyncio
import json
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker
from starlette.requests import Request
from starlette.responses import Response

from app.api import auth, opaque_auth
from app.deps import CurrentUser
from app.models.passkey import WebauthnCredential
from app.models.user import User
from app.security import totp
from app.security.opaque import b64u_encode
from app.security.principal import Principal
from app.services import passkeys, ratelimit
from app.services.api_key import lock_credential_user
from tests.test_tno_account_support import proof_finish, proof_start, seed_opaque_login

pytestmark = [pytest.mark.pg_race, pytest.mark.asyncio]
PASSWORD = "a dedicated race test password"


@pytest_asyncio.fixture
async def credential_user_id(pg_race):
    user_id = uuid.uuid4()
    sessions = async_sessionmaker(pg_race.engine, expire_on_commit=False)
    async with sessions() as session:
        user = User(
            id=user_id,
            email=f"admission-{user_id.hex}@example.com",
            display_name="Admission race",
            password_hash="",  # no password reaches the server,
            totp_enabled=True,
            totp_secret=totp.generate_secret(),
            totp_recovery=json.dumps([totp.hash_recovery_code("race-recovery-code")]),
        )
        await seed_opaque_login(user, PASSWORD)
        session.add(user)
        await session.commit()
    try:
        yield user_id
    finally:
        async with sessions() as session:
            await session.execute(
                delete(WebauthnCredential).where(WebauthnCredential.user_id == user_id)
            )
            await session.execute(delete(User).where(User.id == user_id))
            await session.commit()


def proof_for(user, *, recovery=False):
    return auth.VerifiedReauth(
        user.id,
        user.token_version,
        user.password_hash,
        user.totp_enabled,
        user.totp_secret,
        totp.hash_recovery_code("race-recovery-code") if recovery else None,
        opaque_record=user.opaque_record,
        opaque_cred_version=user.opaque_cred_version,
    )


async def test_stale_verified_epoch_loses_after_user_lock(pg_race, credential_user_id):
    checkpoint = pg_race.checkpoint("credential-change")
    checkpoint.start.set()
    pids = {}

    async def change():
        async with pg_race.participant("change") as p:
            pids["holder"] = p.pid
            user = await lock_credential_user(p.session, credential_user_id)
            user.token_version += 1
            await p.session.flush()
            await checkpoint.pause()
            await p.session.commit()

    async def stale():
        await checkpoint.arrived.wait()
        async with pg_race.participant("stale") as p:
            user = await p.session.get(User, credential_user_id)
            pids["waiter"] = p.pid
            # The observer releases only after PostgreSQL proves the blocking edge.
            with pytest.raises(HTTPException) as caught:
                await lock_credential_user(p.session, user.id, token_version=user.token_version)
            assert caught.value.status_code == 401

    async def observe():
        await checkpoint.arrived.wait()
        import asyncio

        while "waiter" not in pids:
            await asyncio.sleep(0)
        await pg_race.assert_blocked(pids["waiter"], pids["holder"])
        checkpoint.release.set()

    await pg_race.run(change, stale, observe)


async def test_two_verified_recovery_consumers_have_one_success(pg_race, credential_user_id):
    checkpoint = pg_race.checkpoint("code")
    checkpoint.start.set()

    async def consume(first):
        async with pg_race.participant(str(first)) as p:
            user = await p.session.get(User, credential_user_id)
            proof = proof_for(user, recovery=True)
            if first:
                user = await lock_credential_user(p.session, user.id)
                await auth.recheck_reauth(p.session, user, proof)
                await p.session.flush()
                await checkpoint.pause()
                await p.session.commit()
                return 200
            await checkpoint.arrived.wait()
            checkpoint.release.set()
            user = await lock_credential_user(p.session, user.id)
            with pytest.raises(HTTPException) as caught:
                await auth.recheck_reauth(p.session, user, proof)
            assert caught.value.status_code == 400
            return 400

    assert sorted(await pg_race.run(lambda: consume(True), lambda: consume(False))) == [200, 400]


@pytest.mark.parametrize("field", ["opaque_record", "totp_secret"])
async def test_verified_snapshot_change_rejects_without_effects(pg_race, credential_user_id, field):
    checkpoint = pg_race.checkpoint("snapshot")
    checkpoint.start.set()

    async def preflight():
        async with pg_race.participant("proof") as p:
            user = await p.session.get(User, credential_user_id)
            proof = proof_for(user, recovery=True)
            await checkpoint.pause()
            user = await lock_credential_user(p.session, user.id)
            with pytest.raises(HTTPException) as caught:
                await auth.recheck_reauth(p.session, user, proof)
            assert caught.value.status_code == 409
            assert totp.hash_recovery_code("race-recovery-code") in json.loads(user.totp_recovery)

    async def mutate():
        await checkpoint.arrived.wait()
        async with pg_race.participant("mutate") as p:
            user = await lock_credential_user(p.session, credential_user_id)
            changed = "concurrently changed"
            setattr(user, field, changed.encode() if field == "opaque_record" else changed)
            await p.session.commit()
        checkpoint.release.set()

    await pg_race.run(preflight, mutate)


async def test_redis_preflight_wait_leaves_credential_lock_available(
    pg_race, credential_user_id, memory_auth_policy, monkeypatch
):
    checkpoint = pg_race.checkpoint("redis")
    checkpoint.start.set()
    original = ratelimit._auth_eval

    async def waiting(redis, script, keys, args):
        if script == ratelimit._AUTH_RESERVE:
            await checkpoint.pause()
        return await original(redis, script, keys, args)

    monkeypatch.setattr(ratelimit, "_auth_eval", waiting)

    async def preflight():
        async with pg_race.participant("proof") as p:
            user = await p.session.get(User, credential_user_id)
            current = CurrentUser(user, Principal.user(str(user.id)))
            request = Request(
                {
                    "type": "http",
                    "headers": [(b"authorization", b"Bearer validated-test-session")],
                    "client": ("127.0.0.1", 1),
                }
            )
            reservation = await auth.admit_authenticated(None, current, request, "pat_mint")
            assert await ratelimit.auth_finish(None, reservation, outcome="cancelled")

    async def acquire():
        await checkpoint.arrived.wait()
        async with pg_race.participant("lock") as p:
            await lock_credential_user(p.session, credential_user_id)
            await p.session.commit()
        checkpoint.release.set()

    await pg_race.run(preflight, acquire)


async def test_stale_passkey_counter_cannot_overwrite_newer_value(
    pg_race, credential_user_id, memory_auth_policy, monkeypatch
):
    checkpoint = pg_race.checkpoint("passkey-finish")
    checkpoint.start.set()
    async with pg_race.participant("seed-passkey") as p:
        p.session.add(
            WebauthnCredential(
                user_id=credential_user_id, credential_id="dGVzdA", public_key=b"key", sign_count=0
            )
        )
        await p.session.commit()
    original = ratelimit.auth_finish

    async def finish(redis, reservation, *, outcome):
        result = await original(redis, reservation, outcome=outcome)
        if reservation.purpose == "passkey_complete":
            await checkpoint.pause()
        return result

    monkeypatch.setattr(ratelimit, "auth_finish", finish)
    monkeypatch.setattr(
        passkeys,
        "verify_authentication_response",
        Mock(return_value=SimpleNamespace(new_sign_count=1)),
    )
    identity = ratelimit.ClientIdentity(None, "unavailable", False)

    async def verify():
        async with pg_race.participant("passkey") as p:
            handle, _ = await passkeys.begin_authentication(
                p.session, None, None, identity=identity
            )
            with pytest.raises(passkeys.AuthenticationError):
                await passkeys.complete_authentication(
                    p.session, None, handle, '{"id":"dGVzdA"}', identity=identity
                )

    async def update():
        await checkpoint.arrived.wait()
        async with pg_race.participant("counter") as p:
            row = await p.session.scalar(
                select(WebauthnCredential)
                .where(WebauthnCredential.user_id == credential_user_id)
                .with_for_update()
            )
            row.sign_count = 2
            await p.session.commit()
        checkpoint.release.set()

    await pg_race.run(verify, update)
    async with pg_race.observer() as session:
        assert (
            await session.scalar(
                select(WebauthnCredential.sign_count).where(
                    WebauthnCredential.user_id == credential_user_id
                )
            )
            == 2
        )


async def test_moveout_source_family_lease_refuses_before_transport_and_releases(
    pg_race, monkeypatch
):
    from unittest.mock import AsyncMock

    from sqlalchemy.ext.asyncio import AsyncSession

    from app.security.principal import Principal
    from app.services import moveout
    from app.services.ratelimit import auth_work_slot

    family_id = uuid.uuid4()
    build = AsyncMock(side_effect=AssertionError("busy family reached archive builder"))
    monkeypatch.setattr(moveout, "build_portable_archive", build)
    async with AsyncSession(pg_race.engine) as session:
        async with auth_work_slot(
            "family_leave", family_id=family_id, family_engine=pg_race.engine
        ):
            with pytest.raises(HTTPException) as caught:
                async with moveout.prepare_move_out(
                    session,
                    family_id=family_id,
                    member_id=uuid.uuid4(),
                    principal=Principal.worker("moveout"),
                    lock_families=AsyncMock(),
                ):
                    pytest.fail("busy source family admitted")
            assert caught.value.status_code == 503
            assert caught.value.detail["code"] == "resource_busy"
            build.assert_not_awaited()
        # Exceptions and cancellation release both the PG lease and process slot.
        for cancel in (False, True):
            try:
                async with auth_work_slot(
                    "family_leave", family_id=family_id, family_engine=pg_race.engine
                ):
                    if cancel:
                        raise asyncio.CancelledError
                    raise RuntimeError("transport failed")
            except (RuntimeError, asyncio.CancelledError):
                pass
        async with auth_work_slot(
            "family_leave", family_id=family_id, family_engine=pg_race.engine
        ):
            pass


@pytest.mark.parametrize("field", ["opaque_record", "totp_secret", "totp_recovery"])
@pytest.mark.parametrize("stage", ["password", "challenge", "factor", "enrollment"])
async def test_owner_completion_rechecks_credential_epoch_under_lock(
    pg_race, credential_user_id, memory_auth_policy, monkeypatch, field, stage
):
    """Owner sign-in and enrollment recheck their full epoch under the credential fence."""
    import secrets

    from app.schemas import (
        PasskeyRegisterBeginRequest,
        SigninLinkExchangeRequest,
        TwoFAVerifyRequest,
    )
    from app.services import auth_links
    from tests.test_auth_step_up import MemoryRedis

    checkpoint = pg_race.checkpoint("owner-completion")
    checkpoint.start.set()
    sessions = async_sessionmaker(pg_race.engine, expire_on_commit=False)
    nonce, token = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    challenge = None
    redis = MemoryRedis()
    request = Request({"type": "http", "headers": [], "client": ("127.0.0.1", 1)})
    async with sessions() as session:
        user = await session.get(User, credential_user_id)
        if stage == "password":
            user.totp_enabled = False
            await session.commit()
        email = user.email
        current = CurrentUser(user, Principal.user(str(user.id)))
        code = auth_links._new_code()
        await auth_links.store_signin_authority(
            None,
            account_key=ratelimit.auth_account_key(email),
            user_id=user.id,
            credential_epoch=auth_links.auth_credential_epoch(user),
            email_epoch=auth_links.auth_email_epoch(email),
            token=token,
            code=code,
        )
        grant = await auth_links.exchange_signin_link(
            session,
            None,
            # The raw mailed token is retired here; the pasted code is the live
            # owner-exchange transport and admits the same signin authority.
            SigninLinkExchangeRequest(
                email=email,
                code=code,
                preauth_nonce=nonce,
                stage="reauth" if stage == "enrollment" else "primary",
            ),
            identity=ratelimit.ClientIdentity(None, "unavailable", False),
            current=current if stage == "enrollment" else None,
            session_key=auth_links.owner_session_key(current, "")
            if stage == "enrollment"
            else None,
        )
        await session.commit()
        state = proof_start(PASSWORD, email)
        ke1 = b64u_encode(state.ke1)
        if stage == "enrollment":
            begun = await opaque_auth.opaque_reauth_start(
                opaque_auth.OpaqueProofStartIn(ke1=ke1), request, current, redis
            )
        else:
            begun = await opaque_auth.opaque_login_start(
                opaque_auth.OpaqueLoginStartIn(
                    email=email, ke1=ke1, attempt_grant=grant.attempt_grant, preauth_nonce=nonce
                ),
                request,
                session,
                redis,
            )
        ke3 = proof_finish(state, begun.ke2)
        login = opaque_auth.OpaqueLoginFinishIn(ceremony_id=begun.ceremony_id, ke3=ke3)
        if stage == "factor":
            started = await opaque_auth.opaque_login_finish(
                login, request, Response(), session, redis
            )
            assert started.totp_required
            challenge = started.challenge
        elif stage == "enrollment":
            body = PasskeyRegisterBeginRequest(
                current_password="",
                opaque_ceremony_id=begun.ceremony_id,
                opaque_ke3=ke3,
                totp_code="race-recovery-code",
                attempt_grant=grant.attempt_grant,
                preauth_nonce=nonce,
            )
            proof = await auth.prepare_reauth(
                redis,
                current,
                request,
                session,
                "passkey_enroll",
                body.totp_code,
                enrollment=True,
                owner_proof=body,
            )
            await passkeys.begin_registration(
                session,
                redis,
                user,
                proof=proof,
                recovery_hash=proof.recovery_hash,
                owner_session_key=auth_links.owner_session_key(current, ""),
            )
            monkeypatch.setattr(
                passkeys,
                "verify_registration_response",
                Mock(
                    return_value=SimpleNamespace(
                        credential_id=b"owner-race",
                        credential_public_key=b"key",
                        sign_count=0,
                    )
                ),
            )
    operation = auth_links.advance_owner_factor if stage == "challenge" else auth.auth_finish

    async def paused(*args, **kwargs):
        result = await operation(*args, **kwargs)
        await checkpoint.pause()
        return result

    if stage == "challenge":
        monkeypatch.setattr(auth_links, "advance_owner_factor", paused)
    elif stage == "enrollment":
        monkeypatch.setattr(ratelimit, "auth_finish", paused)
    elif stage == "password":
        monkeypatch.setattr(opaque_auth, "auth_finish", paused)
    else:
        monkeypatch.setattr(auth, "auth_finish", paused)
    finalized = AsyncMock()
    monkeypatch.setattr(auth, "_finalize_signin", finalized)

    async def signin():
        async with pg_race.participant("owner") as p:
            with pytest.raises(HTTPException) as caught:
                if stage == "enrollment":
                    user = await p.session.get(User, credential_user_id)
                    await passkeys.complete_registration(
                        p.session,
                        redis,
                        user,
                        "{}",
                        "Passkey",
                        current=CurrentUser(user, Principal.user(str(user.id))),
                        request=request,
                    )
                elif stage == "factor":
                    await auth.twofa_verify(
                        TwoFAVerifyRequest(challenge=challenge, code="race-recovery-code"),
                        request,
                        Response(),
                        p.session,
                        None,
                        False,
                    )
                else:
                    await opaque_auth.opaque_login_finish(
                        login, request, Response(), p.session, redis
                    )
            assert caught.value.status_code == 400
            finalized.assert_not_awaited()
            assert (
                await p.session.scalar(
                    select(WebauthnCredential).where(
                        WebauthnCredential.user_id == credential_user_id
                    )
                )
                is None
            )

    async def change():
        await checkpoint.arrived.wait()
        async with pg_race.participant("change-owner-epoch") as p:
            user = await lock_credential_user(p.session, credential_user_id)
            changed = "changed while password proof was in flight"
            setattr(user, field, changed.encode() if field == "opaque_record" else changed)
            await p.session.commit()
        checkpoint.release.set()

    await pg_race.run(signin, change)
