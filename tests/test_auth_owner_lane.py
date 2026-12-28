"""Owner mail buys one proof attempt; it is never a login credential."""

import asyncio
import json
import re
import secrets
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from sqlalchemy import select

import app.db as db
from app.models.family import Membership
from app.models.user import User
from app.security.opaque import b64u_encode
from app.services import ratelimit as admission
from tests import test_tno_account_support as tno
from tests.recent_auth_cases import add_passkey, assertion
from tests.session_cases import issue_access
from tests.test_devices import PASSWORD, _register

pytestmark = pytest.mark.asyncio
EMAIL = "owner-lane@example.com"


async def issued(client, mail, *, email=EMAIL):
    response = await client.post("/auth/signin-link/request", json={"email": email})
    assert response.status_code == 202, response.text
    assert "no-store" in response.headers["cache-control"]
    await mail.flush()
    message = next(m for m in reversed(mail.sent) if m["to"] == email and "sign-in" in m["subject"])
    token = re.search(r"/login#token=([A-Za-z0-9_-]{43})", message["text"])[1]
    code = re.search(
        r"[0-9A-HJKMNP-TV-Z]{5}(?:-[0-9A-HJKMNP-TV-Z]{5}){3}-[0-9A-HJKMNP-TV-Z]{6}", message["text"]
    )[0]
    return token, code


def _link_clock():
    """The in-memory owner-link twin (``memory_auth_policy``) runs on its own fixed epoch; the
    capability handle clock must follow it or an opened link has no remaining lifetime (the
    same alignment as tests/test_capability_actions.py ``link_clock``). Real stores keep the
    wall clock."""
    import contextlib
    import datetime as dt
    from unittest.mock import patch

    from app.services import capabilities

    pending, seen = [admission._auth_eval], set()
    while pending:  # a test may wrap the patched evaluator; follow its closures
        fn = pending.pop()
        if id(fn) in seen:
            continue
        seen.add(id(fn))
        for cell in getattr(fn, "__closure__", None) or ():
            value = cell.cell_contents
            if type(value).__name__ == "MemoryAuthPolicy":
                return patch.object(
                    capabilities,
                    "_now",
                    lambda policy=value: dt.datetime.fromtimestamp(
                        1700000000 + policy.now // 1000, dt.UTC
                    ),
                )
            if callable(value):
                pending.append(value)
    return contextlib.nullcontext()


async def link_exchange(client, token, *, nonce=None, stage="primary", headers=None):
    """The mailed /login#token= link opens into a handle, then exchanges."""
    with _link_clock():
        opened = await client.post("/capabilities/open", json={"purpose": "signin", "token": token})
        if opened.status_code != 200:
            return opened
        return await client.post(
            "/capabilities/signin/exchange",
            json={"preauth_nonce": nonce or secrets.token_urlsafe(32), "stage": stage},
            headers={**(headers or {}), "X-Capability-Handle": opened.json()["handle"]},
        )


async def exchanged(client, token, *, nonce=None, stage="primary", headers=None):
    nonce = nonce or secrets.token_urlsafe(32)
    response = await link_exchange(client, token, nonce=nonce, stage=stage, headers=headers)
    assert response.status_code == 200, response.text
    assert set(response.json()) == {"attempt_grant", "expires_in"}
    assert response.json()["expires_in"] == 300
    assert "no-store" in response.headers["cache-control"]
    return {"attempt_grant": response.json()["attempt_grant"], "preauth_nonce": nonce}


async def account(*, email=EMAIL):
    async with db.SessionLocal() as session:
        return await session.scalar(select(User).where(User.email == email))


UNAVAILABLE = {"detail": {"code": "capability_unavailable"}}


@pytest.mark.parametrize(
    "patch",
    [
        {"code": None},
        {"email": None},
        {"code": "not a code"},
        {"preauth_nonce": "A" * 42},
        {"preauth_nonce": "A" * 42 + "B"},
        {"stage": "reset"},
    ],
)
async def test_exchange_rejects_invalid_shapes(client, patch):
    body = {
        "email": EMAIL,
        "code": "00000-00000-00000-00000-000001",
        "preauth_nonce": secrets.token_urlsafe(32),
        "stage": "primary",
        **patch,
    }
    body = {k: v for k, v in body.items() if v is not None}
    response = await client.post("/auth/signin-link/exchange", json=body)
    assert response.status_code == 422
    assert body["preauth_nonce"] not in response.text


async def test_owner_code_binds_receiving_client_and_is_not_authentication(client, mail):
    await _register(client, EMAIL)
    token, code = await issued(client, mail)
    nonce = secrets.token_urlsafe(32)
    response = await client.post(
        "/auth/signin-link/exchange",
        json={
            "email": EMAIL.upper(),
            "code": code.lower().replace("-", " "),
            "preauth_nonce": nonce,
            "stage": "primary",
        },
    )
    assert response.status_code == 200, response.text
    grant = response.json()["attempt_grant"]
    assert "access_token" not in response.text
    # The link and the pasted code are one authority: once spent, neither works again.
    used_link = await link_exchange(client, token, nonce=nonce)
    assert used_link.status_code == 404 and used_link.json() == UNAVAILABLE
    used = await client.post(
        "/auth/signin-link/exchange",
        json={"email": EMAIL, "code": code, "preauth_nonce": nonce, "stage": "primary"},
    )
    assert used.status_code == 400
    wrong = await client.post(
        "/auth/login",
        json={
            "email": EMAIL,
            "password": PASSWORD,
            "attempt_grant": grant,
            "preauth_nonce": secrets.token_urlsafe(32),
        },
    )
    assert wrong.status_code == 400
    good = await client.post(
        "/auth/login",
        json={"email": EMAIL, "password": PASSWORD, "attempt_grant": grant, "preauth_nonce": nonce},
    )
    assert good.status_code == 200, good.text
    replay = await client.post(
        "/auth/login",
        json={"email": EMAIL, "password": PASSWORD, "attempt_grant": grant, "preauth_nonce": nonce},
    )
    assert replay.status_code == 400


async def test_saturated_guesses_do_not_block_owner_password(
    client, mail, monkeypatch, memory_auth_policy
):
    await _register(client, EMAIL)
    token, _ = await issued(client, mail)
    account_key = admission.auth_account_key(EMAIL)
    memory_auth_policy.failures[account_key] = {"count": 20, "ready": 900000, "expires": 900000}
    memory_auth_policy.pending[account_key] = {str(n): 30000 for n in range(5)}
    with monkeypatch.context() as patch:
        patch.setattr(
            admission,
            "network_guess_admit",
            AsyncMock(side_effect=AssertionError("owner used guesses")),
        )
        proof = await exchanged(client, token)
        response = await client.post(
            "/auth/login", json={"email": EMAIL, "password": PASSWORD, **proof}
        )
    assert response.status_code == 200, response.text
    assert response.json()["access_token"]
    assert account_key not in memory_auth_policy.failures


async def test_owner_wrong_password_spends_exactly_one_attempt(client, mail, memory_auth_policy):
    await _register(client, EMAIL)
    proof = await exchanged(client, (await issued(client, mail))[0])
    wrong = await client.post("/auth/login", json={"email": EMAIL, "password": "wrong", **proof})
    assert wrong.status_code == 401
    assert memory_auth_policy.failures[admission.auth_account_key(EMAIL)]["count"] == 1
    retry = await client.post("/auth/login", json={"email": EMAIL, "password": PASSWORD, **proof})
    assert retry.status_code == 400


async def test_owner_factor_continuation_keeps_five_misses_and_one_use(
    client, mail, monkeypatch, memory_auth_policy
):
    from app.security import totp

    await _register(client, EMAIL)
    secret = totp.generate_secret()
    async with db.SessionLocal() as session:
        user = await session.scalar(select(User).where(User.email == EMAIL))
        user.totp_enabled, user.totp_secret = True, secret
        user.totp_recovery = json.dumps([totp.hash_recovery_code("owner-recovery-code")])
        await session.commit()
    proof = await exchanged(client, (await issued(client, mail))[0])
    with monkeypatch.context() as patch:
        patch.setattr(
            admission,
            "network_guess_admit",
            AsyncMock(side_effect=AssertionError("owner used guesses")),
        )
        primary = await client.post(
            "/auth/login", json={"email": EMAIL, "password": PASSWORD, **proof}
        )
        assert primary.status_code == 200, primary.text
        assert primary.json()["totp_required"] and "access_token" not in primary.json()
        body = {"challenge": primary.json()["challenge"], "code": "wrong-code"}
        for _ in range(4):
            bad = await client.post("/auth/2fa/verify", json=body)
            assert bad.status_code == 400, bad.text
        good = await client.post("/auth/2fa/verify", json={**body, "code": "owner-recovery-code"})
        assert good.status_code == 200, good.text
        replay = await client.post("/auth/2fa/verify", json={**body, "code": "owner-recovery-code"})
        assert replay.status_code in (400, 429)


@pytest.mark.parametrize(
    "field,value",
    [
        ("password_hash", "changed"),
        ("token_version", 42),
        ("email", "changed@example.com"),
        ("totp_secret", "changed"),
        ("totp_recovery", "[]"),
        ("is_active", False),
    ],
)
async def test_credential_changes_reject_existing_owner_mail(client, mail, field, value):
    await _register(client, EMAIL)
    token, _ = await issued(client, mail)
    async with db.SessionLocal() as session:
        user = await session.scalar(select(User).where(User.email == EMAIL))
        setattr(user, field, value)
        await session.commit()
    # The changed credential epoch retires the mailed link: it no longer opens.
    response = await link_exchange(client, token)
    assert response.status_code == 404, response.text
    assert response.json() == UNAVAILABLE


async def test_owner_alias_store_is_hash_only_and_atomic(memory_auth_policy):
    from app.services.auth_links import consume_signin_authority, store_signin_authority

    token, code = secrets.token_urlsafe(32), "00000-00000-00000-00000-000001"
    key = admission.auth_account_key(EMAIL)
    await store_signin_authority(
        None,
        account_key=key,
        user_id=uuid.uuid4(),
        credential_epoch="epoch",
        email_epoch="email",
        token=token,
        code=code,
    )
    results = await asyncio.gather(
        consume_signin_authority(None, token=token),
        consume_signin_authority(None, code=code, account_key=key),
    )
    assert sum(result is not None for result in results) == 1
    stored = repr(memory_auth_policy.links)
    assert token not in stored and code not in stored and EMAIL not in stored


@pytest.mark.foundation_redis
async def test_real_redis_owner_aliases_are_one_use(real_auth_redis):
    from app.services.auth_links import consume_signin_authority, store_signin_authority

    token, code = secrets.token_urlsafe(32), "00000-00000-00000-00000-000001"
    key = admission.auth_account_key(f"{uuid.uuid4().hex}@example.com")
    await store_signin_authority(
        real_auth_redis,
        account_key=key,
        user_id=uuid.uuid4(),
        credential_epoch="epoch",
        email_epoch="email",
        token=token,
        code=code,
    )
    results = await asyncio.gather(
        consume_signin_authority(real_auth_redis, token=token),
        consume_signin_authority(real_auth_redis, code=code, account_key=key),
    )
    assert sum(result is not None for result in results) == 1
    assert await consume_signin_authority(real_auth_redis, token=token) is None


async def test_reauth_owner_grant_is_session_bound_and_still_checks_password(client, mail):
    tokens = await _register(client, EMAIL)
    headers = {"Authorization": f"Bearer {tokens['access_token']}"}
    proof = await exchanged(
        client, (await issued(client, mail))[0], stage="reauth", headers=headers
    )
    # An independent token, even for the same account/device, is not the receiving session.

    user = await account()
    other = {"Authorization": "Bearer " + await issue_access(user.id)}
    body = {"current_password": PASSWORD, **proof}
    wrong_session = await client.post("/auth/2fa/setup", headers=other, json=body)
    assert wrong_session.status_code == 400, wrong_session.text
    begun = await client.post("/auth/2fa/setup", headers=headers, json=body)
    assert begun.status_code == 200, begun.text


async def test_owner_finish_store_loss_returns_no_session(client, mail, monkeypatch):
    await _register(client, EMAIL)
    proof = await exchanged(client, (await issued(client, mail))[0])
    from app.api import opaque_auth

    monkeypatch.setattr(
        opaque_auth, "auth_finish", AsyncMock(side_effect=admission.security_store_unavailable())
    )
    response = await client.post(
        "/auth/login", json={"email": EMAIL, "password": PASSWORD, **proof}
    )
    assert response.status_code == 503
    assert "access_token" not in response.text
    assert response.headers["retry-after"] == "5"


async def test_owner_link_cap_does_not_rotate_siblings_and_evidence_expiry_never_moves(
    memory_auth_policy,
):
    from app.services import auth_links as links

    key = admission.auth_account_key(EMAIL)
    aliases = []
    for index in range(4):
        token, code = secrets.token_urlsafe(32), links._new_code()
        id = await links.store_signin_authority(
            None,
            account_key=key,
            user_id=uuid.uuid4(),
            credential_epoch="epoch",
            email_epoch="email",
            token=token,
            code=code,
        )
        assert bool(id) is (index < 3)
        aliases.append(token)
        memory_auth_policy.advance(61)
    first = await links._lookup(None, token=aliases[0], live=True)
    assert first["auth_expires_at"] - first["issued_at"] == 1800
    assert first["resend_expires_at"] - first["issued_at"] == 604800
    assert await links.consume_signin_authority(None, token=aliases[0])
    assert await links.consume_signin_authority(None, token=aliases[1]) is None
    assert await links._lookup(None, token=aliases[1], live=False)
    memory_auth_policy.advance(604800)
    assert await links._lookup(None, token=aliases[0]) is None


async def test_claim_crash_lease_expires_in_thirty_seconds_and_never_releases_another(
    memory_auth_policy,
):
    from app.services import auth_links as links

    user = User(
        id=uuid.uuid4(),
        email=EMAIL,
        password_hash="hash",
        token_version=0,
        totp_enabled=False,
        is_active=True,
        is_demo=False,
    )
    token, code = secrets.token_urlsafe(32), links._new_code()
    key = admission.auth_account_key(EMAIL)
    record_id = await links.store_signin_authority(
        None,
        account_key=key,
        user_id=user.id,
        credential_epoch=links.auth_credential_epoch(user),
        email_epoch=links.auth_email_epoch(EMAIL),
        token=token,
        code=code,
    )
    grant, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    await links._state(
        None,
        key,
        "consume",
        id=record_id,
        live=True,
        grant_hash=admission.auth_key("attempt-grant", grant),
        grant={
            "id": uuid.uuid4().hex,
            "account_key": key,
            "user_id": str(user.id),
            "nonce_hash": admission.auth_key("preauth-nonce", nonce),
            "stage": "primary",
            "session_key": "",
            "credential_epoch": links.auth_credential_epoch(user),
        },
    )
    owner = await links.claim_attempt_grant(
        None, grant=grant, nonce=nonce, user=user, stage="primary"
    )
    memory_auth_policy.advance(31)
    assert not await admission.auth_finish(None, owner.reservation, outcome="complete")
    with pytest.raises(HTTPException):
        await links.claim_attempt_grant(None, grant=grant, nonce=nonce, user=user, stage="primary")


async def test_random_grant_probe_pays_network_before_account_lookup(
    memory_auth_policy, monkeypatch
):
    from starlette.requests import Request

    from app.api import opaque_auth

    session = AsyncMock()
    session.scalar.side_effect = AssertionError("random grant reached account lookup")
    denied = AsyncMock(side_effect=HTTPException(429, "paced", headers={"Retry-After": "60"}))
    monkeypatch.setattr(admission, "network_guess_admit", denied)
    with pytest.raises(HTTPException) as caught:
        await opaque_auth.opaque_login_start(
            opaque_auth.OpaqueLoginStartIn(
                email=EMAIL,
                ke1=b64u_encode(tno.proof_start(PASSWORD, EMAIL).ke1),
                attempt_grant=secrets.token_urlsafe(32),
                preauth_nonce=secrets.token_urlsafe(32),
            ),
            Request({"type": "http", "headers": []}),
            session,
            None,
        )
    assert caught.value.status_code == 429
    session.scalar.assert_not_called()


@pytest.mark.foundation_redis
async def test_real_redis_a_mailed_code_admits_one_waiting_sign_in(
    client, real_auth_redis, monkeypatch, mail
):
    """Issue 1029: the grant goes with the first step, and the ceremony carries its admission to
    the second, however many guesses arrive before and in between."""
    from app.config import get_settings
    from app.deps import get_redis
    from app.main import app

    monkeypatch.setattr(get_settings(), "client_ip_mode", "direct")
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: real_auth_redis)
    email = f"owner-{uuid.uuid4().hex}@example.com"
    await tno.register(client, email=email, password=PASSWORD)
    ledger = f"auth:v1:fail:{admission.auth_account_key(email)}"

    async def guessed() -> None:
        ready = int((await real_auth_redis.time())[0]) * 1000 + 600_000
        await real_auth_redis.hset(ledger, mapping={"failures": 20, "ready_at_ms": ready})
        await real_auth_redis.expire(ledger, 900)

    async def start(password: str, **proof):
        state = tno.proof_start(password, email)
        response = await client.post(
            "/auth/opaque/login/start",
            json={"email": email, "ke1": b64u_encode(state.ke1), **proof},
        )
        return state, response

    async def finish(state, started):
        body = started.json()
        return await client.post(
            "/auth/opaque/login/finish",
            json={
                "ceremony_id": body["ceremony_id"],
                "ke3": tno.proof_finish(state, body["ke2"]),
            },
        )

    proof = await exchanged(client, (await issued(client, mail, email=email))[0])
    await guessed()
    assert (await start(PASSWORD))[1].status_code == 429
    state, started = await start(PASSWORD, **proof)
    assert started.status_code == 200, started.text
    # Charged like any other attempt, and the grant is spent.
    assert await real_auth_redis.hget(ledger, "failures") == b"21"
    assert (await start(PASSWORD, **proof))[1].status_code == 400
    await guessed()
    signed = await finish(state, started)
    assert signed.status_code == 200, signed.text
    assert signed.json()["access_token"]
    assert not await real_auth_redis.exists(ledger)
    again = await finish(state, started)  # one ceremony, one attempt
    assert again.status_code == 401, again.text


async def test_a_sign_in_start_needs_both_halves_of_a_grant_of_its_own_address(client, mail):
    other = "owner-lane-other@example.com"
    await tno.register(client, email=EMAIL, password=PASSWORD)
    await tno.register(client, email=other, password=PASSWORD)
    proof = await exchanged(client, (await issued(client, mail))[0])
    ke1 = b64u_encode(tno.proof_start(PASSWORD, EMAIL).ke1)

    async def start(email, body):
        return await client.post(
            "/auth/opaque/login/start", json={"email": email, "ke1": ke1, **body}
        )

    for half in proof:
        assert (await start(EMAIL, {half: proof[half]})).status_code == 422
    # Someone else's address and an unknown one get the same refusal, and spend nothing.
    refusals = [await start(address, proof) for address in (other, "nobody-here@example.com")]
    assert [r.status_code for r in refusals] == [400, 400]
    assert refusals[0].json() == refusals[1].json()
    signed, _ = await tno.login(client, email=EMAIL, password=PASSWORD, proof=proof)
    assert signed.status_code == 200, signed.text


@pytest.mark.parametrize("ends", ["credential change", "grant expiry"])
async def test_an_admitted_sign_in_ends_with_its_authority_between_its_steps(
    client, mail, memory_auth_policy, ends
):
    await tno.register(client, email=EMAIL, password=PASSWORD)
    proof = await exchanged(client, (await issued(client, mail))[0])
    state = tno.proof_start(PASSWORD, EMAIL)
    started = await client.post(
        "/auth/opaque/login/start",
        json={"email": EMAIL, "ke1": b64u_encode(state.ke1), **proof},
    )
    assert started.status_code == 200, started.text
    if ends == "grant expiry":
        memory_auth_policy.advance(301)
    else:
        async with db.SessionLocal() as session:
            user = await session.scalar(select(User).where(User.email == EMAIL))
            user.token_version += 1
            await session.commit()
    finished = await client.post(
        "/auth/opaque/login/finish",
        json={
            "ceremony_id": started.json()["ceremony_id"],
            "ke3": tno.proof_finish(state, started.json()["ke2"]),
        },
    )
    # Never a wait: the exchange is spent, so only a new code helps.
    assert finished.status_code == 400, finished.text
    assert finished.json()["detail"] == "This sign-in proof is invalid or has expired."


@pytest.mark.foundation_redis
async def test_real_redis_owner_route_enforcement(client, real_auth_redis, monkeypatch, mail):
    """Actual HTTP/Lua evidence for both new routes and the protected resend adapter."""
    from app.config import get_settings
    from app.deps import get_redis
    from app.main import app
    from app.services import auth_links, email_budgets

    monkeypatch.setattr(get_settings(), "client_ip_mode", "direct")
    previous = app.dependency_overrides.get(get_redis)
    app.dependency_overrides[get_redis] = lambda: real_auth_redis

    # The facade uses this same supplied disposable Redis, never a configured development DB.
    async def budget_eval(keys, args):
        state, wait = await real_auth_redis.eval(email_budgets._EVENT, len(keys), *keys, *args)
        return state.decode(), int(wait)

    monkeypatch.setattr(email_budgets, "_use_console_store", lambda: False)
    monkeypatch.setattr(email_budgets, "_eval", budget_eval)
    email = f"owner-{uuid.uuid4().hex}@example.com"
    try:
        await _register(client, email)
        token, code = await issued(client, mail, email=email)
        # Anonymous guesses cannot spend the distinct valid-proof buckets.
        identity = admission.ClientIdentity("127.0.0.1", "direct", True)
        for purpose in ("login", "owner_exchange", "request_reset", "capability_open"):
            await real_auth_redis.set(
                f"auth:v1:network:{purpose}:{admission.network_bucket(identity)}", 1000, ex=60
            )
        # The pasted code is this route's own proof (only the mailed link moved to
        # /capabilities): a valid code spends the protected buckets, never the guess budget.
        nonce = secrets.token_urlsafe(32)
        pasted = await client.post(
            "/auth/signin-link/exchange",
            json={"email": email, "code": code, "preauth_nonce": nonce, "stage": "primary"},
        )
        assert pasted.status_code == 200, pasted.text
        proof = {"attempt_grant": pasted.json()["attempt_grant"], "preauth_nonce": nonce}
        signed = await client.post(
            "/auth/login", json={"email": email, "password": PASSWORD, **proof}
        )
        assert signed.status_code == 200, signed.text
        # The just-consumed alias remains resend evidence, but mail is still coalesced.
        resend = await client.post(
            "/auth/request-reset", json={"email": email, "prior_mail_token": token}
        )
        assert resend.status_code == 204, resend.text
        # An unknown mailed link spends the open's guessing budget (links open
        # through /capabilities/open; the pasted code keeps owner_exchange).
        unknown = await link_exchange(client, secrets.token_urlsafe(32))
        assert unknown.status_code == 429
        # An unknown pasted code spends this route's owner_exchange guessing budget.
        guessed = await client.post(
            "/auth/signin-link/exchange",
            json={
                "email": email,
                "code": "00000-00000-00000-00000-000001",
                "preauth_nonce": secrets.token_urlsafe(32),
                "stage": "primary",
            },
        )
        assert guessed.status_code == 429, guessed.text
        # A request refusal exercises the named ordinary request limiter as well.
        await real_auth_redis.set(
            f"auth:v1:network:signin_request:{admission.network_bucket(identity)}", 30, ex=60
        )
        refused = await client.post("/auth/signin-link/request", json={"email": email})
        assert refused.status_code == 429
        assert await real_auth_redis.ttl(auth_links._token_key(token)) <= 604800
    finally:
        if previous is None:
            app.dependency_overrides.pop(get_redis, None)
        else:
            app.dependency_overrides[get_redis] = previous


@pytest.mark.security_foundation
async def test_owner_endpoints_bound_received_bodies(client):
    for path in ("/auth/signin-link/request", "/auth/signin-link/exchange"):

        async def chunks():
            yield b" " * 65536
            yield b"x"

        response = await client.post(
            path,
            content=chunks(),
            headers={"content-type": "application/json", "content-length": "1"},
        )
        assert response.status_code == 413
        assert "no-store" in response.headers["cache-control"]
        # A small request reaches the matched route, attaching the middleware's evidence
        # that the oversized refusal (before routing) could not.
        await client.post(path, json={})


async def test_exchange_lost_write_reply_publishes_no_grant_and_never_resurrects_link(
    client, mail, monkeypatch
):
    from app.services import auth_links

    await _register(client, EMAIL)
    token, _ = await issued(client, mail)
    original = admission._auth_eval

    async def lost_reply(redis, script, keys, args):
        result = await original(redis, script, keys, args)
        if script == auth_links._LINK_STATE and json.loads(args[0])["action"] == "consume":
            raise TimeoutError
        return result

    with monkeypatch.context() as patch:
        patch.setattr(admission, "_auth_eval", lost_reply)
        response = await link_exchange(client, token)
    assert response.status_code == 503
    assert "attempt_grant" not in response.text
    replay = await link_exchange(client, token)
    assert replay.status_code == 404 and replay.json() == UNAVAILABLE


async def test_owner_reauth_requires_the_enrolled_factor(client, mail):
    from app.security import totp

    tokens = await _register(client, EMAIL)
    async with db.SessionLocal() as session:
        user = await session.scalar(select(User).where(User.email == EMAIL))
        user.totp_enabled, user.totp_secret = True, totp.generate_secret()
        await session.commit()
    headers = {"Authorization": f"Bearer {tokens['access_token']}"}
    proof = await exchanged(
        client, (await issued(client, mail))[0], stage="reauth", headers=headers
    )
    response = await client.post(
        "/auth/2fa/setup", headers=headers, json={"current_password": PASSWORD, **proof}
    )
    assert response.status_code == 400, response.text
    assert "two-factor" in response.text


@pytest.mark.parametrize("factor", [False, True])
async def test_owner_verifier_cannot_finish_after_absolute_authority_expiry(
    client, mail, memory_auth_policy, factor
):
    from app.services import auth_links as links

    await _register(client, EMAIL)
    proof = await exchanged(client, (await issued(client, mail))[0])
    memory_auth_policy.advance(290)
    user = await account()
    owner = await links.claim_attempt_grant(
        None, grant=proof["attempt_grant"], nonce=proof["preauth_nonce"], user=user, stage="primary"
    )
    if factor:
        jti = uuid.uuid4().hex
        await links.advance_owner_factor(None, owner, jti, owner.expires_at + 290)
        memory_auth_policy.advance(9)
        owner = await links.claim_owner_factor(None, user=user, jti=jti, remaining=291)
        memory_auth_policy.advance(2)
    else:
        memory_auth_policy.advance(11)
    assert not await admission.auth_finish(None, owner.reservation, outcome="complete")


@pytest.mark.parametrize(
    "action,missing",
    [
        ("peek", "email_epoch"),
        ("store", "purpose"),
        ("claim", "nonce_hash"),
        ("peek_grant", "stage"),
        ("advance", "session_key"),
        ("factor", "factor_jti_hash"),
    ],
)
async def test_malformed_owner_store_objects_fail_closed(monkeypatch, action, missing):
    from app.services import auth_links as links

    record = dict(
        id="id",
        account_key="account",
        user_id=str(uuid.uuid4()),
        credential_epoch="epoch",
        email_epoch="email",
        purpose="signin",
        issued_at=1,
        auth_expires_at=1801,
        resend_expires_at=604801,
        nonce_hash="nonce",
        stage="primary",
        session_key="",
        expires_at=301,
        factor_jti_hash="factor",
    )
    del record[missing]
    monkeypatch.setattr(admission, "_auth_eval", AsyncMock(return_value=json.dumps(record)))
    with pytest.raises(HTTPException) as caught:
        await links._state(None, "account", action)
    assert caught.value.status_code == 503


@pytest.mark.parametrize("operation", ["exchange", "close"])
async def test_owner_session_cannot_survive_device_revocation_and_relogin(
    client, mail, monkeypatch, operation
):
    from app.api import auth
    from app.models.device import UserDevice
    from app.security.tokens import decode_token
    from app.services import auth_links as links

    tokens = await _register(client, EMAIL)
    headers = {"Authorization": f"Bearer {tokens['access_token']}"}
    device_id = uuid.UUID(decode_token(tokens["access_token"], expected_type="access")["did"])
    token, _ = await issued(client, mail)

    async def revoke_and_relogin():
        # Final state of revocation followed by sign-in on the same installation:
        # the device is active again, but the old session's epoch is permanently burnt.
        async with db.SessionLocal() as session:
            device = await session.get(UserDevice, device_id)
            device.auth_epoch += 1
            assert device.revoked_at is None
            await session.commit()

    if operation == "exchange":
        original = links._state

        async def after_consume(*args, **kwargs):
            result = await original(*args, **kwargs)
            if args[2] == "consume":
                await revoke_and_relogin()
            return result

        monkeypatch.setattr(links, "_state", after_consume)
        response = await link_exchange(client, token, stage="reauth", headers=headers)
    else:
        proof = await exchanged(client, token, stage="reauth", headers=headers)
        original = auth.prepare_mutation_reauthentication

        async def after_preflight(*args, **kwargs):
            result = await original(*args, **kwargs)
            await revoke_and_relogin()
            return result

        monkeypatch.setattr(auth, "prepare_mutation_reauthentication", after_preflight)
        response = await client.post(
            "/auth/close-account",
            headers=headers,
            json={"confirm": True, "password": PASSWORD, **proof},
        )
    # The proof belongs to the epoch the device has since left.
    assert response.status_code == (404 if operation == "exchange" else 400), response.text
    assert (await account()).is_active


async def test_recovery_consumption_removes_mail_alias_indexes(client, mail):
    from app.security import totp
    from app.services import auth_links as links

    await _register(client, EMAIL)
    async with db.SessionLocal() as session:
        user = await session.scalar(select(User).where(User.email == EMAIL))
        user.totp_enabled, user.totp_secret = True, totp.generate_secret()
        user.totp_recovery = json.dumps([totp.hash_recovery_code("cleanup-recovery-code")])
        await session.commit()
    token, _ = await issued(client, mail)
    primary = await client.post("/auth/login", json={"email": EMAIL, "password": PASSWORD})
    assert primary.status_code == 200
    done = await client.post(
        "/auth/2fa/verify",
        json={"challenge": primary.json()["challenge"], "code": "cleanup-recovery-code"},
    )
    assert done.status_code == 200, done.text
    assert await links._lookup(None, token=token) is None


async def test_owner_claim_grant_rechecks_device_epoch(client, mail, monkeypatch):
    from app.api import auth
    from app.models.claim_grant import ClaimGrant
    from app.models.device import UserDevice
    from app.security.tokens import decode_token
    from tests.claim_helpers import advance_mail_budget_window, claim_case, person_url

    case = await claim_case(client, mail)
    me = (await client.get("/me", headers={"Authorization": f"Bearer {case['owner']}"})).json()
    signed = await client.post(
        "/auth/login",
        headers={"X-Device-Id": "owner-claim-device"},
        json={"email": me["email"], "password": PASSWORD},
    )
    assert signed.status_code == 200, signed.text
    headers = {"Authorization": f"Bearer {signed.json()['access_token']}"}
    did = uuid.UUID(decode_token(signed.json()["access_token"], expected_type="access")["did"])
    advance_mail_budget_window(monkeypatch)
    proof = await exchanged(
        client, (await issued(client, mail, email=me["email"]))[0], stage="reauth", headers=headers
    )
    original = auth.prepare_mutation_reauthentication

    async def after_preflight(*args, **kwargs):
        result = await original(*args, **kwargs)
        async with db.SessionLocal() as session:
            device = await session.get(UserDevice, did)
            device.auth_epoch += 1
            await session.commit()
        return result

    monkeypatch.setattr(auth, "prepare_mutation_reauthentication", after_preflight)
    response = await client.post(
        person_url(case) + "/claim-grants",
        headers=headers,
        json={"claimant_user_id": case["uid"], "current_password": PASSWORD, **proof},
    )
    assert response.status_code == 400, response.text
    assert response.json()["detail"] == "This sign-in proof is invalid or has expired."
    async with db.SessionLocal() as session:
        assert await session.scalar(select(ClaimGrant.id)) is None


@pytest.mark.foundation_redis
async def test_real_redis_owner_verifier_lease_ends_at_authority_expiry(real_auth_redis):
    now = int((await real_auth_redis.time())[0])
    ceremony = admission.auth_key("factor-jti", uuid.uuid4().hex)
    reservation = admission.AuthReservation(
        uuid.uuid4().hex,
        admission.auth_account_key(f"{uuid.uuid4().hex}@example.com"),
        "factor",
        ceremony,
        300,
        protected=True,
        authority_expires_at=now + 2,
    )
    decision = await admission._reserve_auth(real_auth_redis, reservation, continuation=False)
    assert decision.reservation is not None
    for key in (f"auth:v1:reservation:{reservation.id}", f"auth:v1:ceremony:{ceremony}"):
        assert 0 < await real_auth_redis.pttl(key) <= 2000
    await asyncio.sleep(2.1)
    assert not await admission.auth_finish(real_auth_redis, reservation, outcome="complete")


@pytest.mark.foundation_redis
async def test_real_redis_owner_factor_disable(client, mail, real_auth_redis, monkeypatch):
    from app.deps import get_redis
    from app.main import app
    from app.security import totp
    from app.services import email_budgets

    async def budget_eval(keys, args):
        state, wait = await real_auth_redis.eval(email_budgets._EVENT, len(keys), *keys, *args)
        return state.decode(), int(wait)

    previous = app.dependency_overrides.get(get_redis)
    app.dependency_overrides[get_redis] = lambda: real_auth_redis
    monkeypatch.setattr(email_budgets, "_use_console_store", lambda: False)
    monkeypatch.setattr(email_budgets, "_eval", budget_eval)
    email = f"owner-disable-{uuid.uuid4().hex}@example.com"
    try:
        tokens = await _register(client, email)
        async with db.SessionLocal() as session:
            user = await session.scalar(select(User).where(User.email == email))
            user.totp_enabled, user.totp_secret = True, totp.generate_secret()
            user.totp_recovery = json.dumps([totp.hash_recovery_code("disable-recovery-code")])
            await session.commit()
        headers = {"Authorization": f"Bearer {tokens['access_token']}"}
        proof = await exchanged(
            client, (await issued(client, mail, email=email))[0], stage="reauth", headers=headers
        )
        response = await client.post(
            "/auth/2fa/disable",
            headers=headers,
            json={"code": "disable-recovery-code", "current_password": PASSWORD, **proof},
        )
        assert response.status_code == 200, response.text
        async with db.SessionLocal() as session:
            user = await session.scalar(select(User).where(User.email == email))
            assert not user.totp_enabled
    finally:
        if previous is None:
            app.dependency_overrides.pop(get_redis, None)
        else:
            app.dependency_overrides[get_redis] = previous


async def test_protected_reservation_does_not_claim_bypassed_policy_evidence(
    memory_auth_policy, monkeypatch
):
    observed = []
    monkeypatch.setattr(admission, "record", lambda limiter: observed.append(limiter))
    result = await admission._reserve_auth(
        None,
        admission.AuthReservation("owner", "account", "factor_change", protected=True),
        continuation=False,
        session_key="session",
    )
    assert result.reservation is not None
    assert not set(observed) & {
        "auth.factor_change.account",
        "auth.factor_change.user",
        "auth.factor_change.session",
    }


async def test_signin_code_parser_matches_client_fixture():
    from pathlib import Path

    from app.schemas import normalize_signin_code

    rows = json.loads((Path(__file__).parent / "fixtures/auth_messages_v1.json").read_text())[
        "signinCodeCases"
    ]
    for row in rows:
        if row["code"] is None:
            with pytest.raises(ValueError):
                normalize_signin_code(row["input"])
        else:
            assert normalize_signin_code(row["input"]) == row["code"]


@pytest.mark.parametrize("protected", [False, True])
async def test_protection_keeps_the_password_proof_beside_a_passkey(monkeypatch, protected):
    """A verified passkey stands in for the password proof on an account whose password is
    never sent, but not under protection: there the password proof is required on every
    account, as it is for a password-era account."""
    from types import SimpleNamespace

    from app.api import auth as auth_api

    reservation = admission.AuthReservation(
        "owner", "account", "factor_change", protected=protected
    )
    seen: dict[str, bool] = {}

    async def verify(*_args, require_password, **_kwargs):
        seen["require_password"] = require_password
        return auth_api.VerifiedReauth(uuid.uuid4(), 1, None, False, None)

    monkeypatch.setattr(auth_api, "admit_authenticated", AsyncMock(return_value=reservation))
    monkeypatch.setattr(auth_api, "_verify_reauth_passkey", AsyncMock(return_value=object()))
    monkeypatch.setattr(auth_api, "verify_reauth", verify)
    current = SimpleNamespace(user=SimpleNamespace(opaque_record=b"record"))

    await auth_api.prepare_reauth(
        object(),
        current,
        object(),
        object(),
        "factor_change",
        None,
        passkey=object(),
    )
    assert seen["require_password"] is protected


@pytest.mark.parametrize(
    ("protected", "with_ke3", "require_password"),
    [(False, False, False), (False, True, True), (True, False, True)],
)
async def test_closing_or_claiming_keeps_the_password_proof_under_protection(
    monkeypatch, protected, with_ke3, require_password
):
    """Account close and claim permission: the same rule. A sent KE3 is always checked."""
    from types import SimpleNamespace

    from app.api import auth as auth_api

    reservation = admission.AuthReservation(
        "owner", "account", "account_close", protected=protected
    )
    seen: dict[str, object] = {}

    async def verify(*_args, require_password, opaque, **_kwargs):
        seen.update(require_password=require_password, opaque=opaque)
        return auth_api.VerifiedReauth(uuid.uuid4(), 1, None, False, None)

    monkeypatch.setattr(auth_api, "admit_authenticated", AsyncMock(return_value=reservation))
    monkeypatch.setattr(auth_api, "passkey_is_only_factor", AsyncMock(return_value=True))
    monkeypatch.setattr(auth_api, "_verify_reauth_passkey", AsyncMock(return_value=object()))
    monkeypatch.setattr(auth_api, "verify_reauth", verify)
    user = SimpleNamespace(id=uuid.uuid4(), token_version=1, opaque_record=b"record")
    current = SimpleNamespace(user=user, user_id=user.id, token_version=1)
    proof = SimpleNamespace(opaque_ceremony_id="c" * 32, opaque_ke3="k") if with_ke3 else None

    monkeypatch.setattr(auth_api, "auth_finish", AsyncMock(return_value=True))

    async def prepare():
        await auth_api.prepare_mutation_reauthentication(
            object(),
            current,
            request=object(),
            totp_code=None,
            purpose="close_account",
            redis=object(),
            redis_degraded=False,
            owner_proof=proof,
            passkey=object(),
        )

    if require_password and not with_ke3:
        # Nothing stands in for the password proof: refused before the passkey is checked.
        with pytest.raises(HTTPException) as refused:
            await prepare()
        assert refused.value.status_code == 400
        assert refused.value.detail == "password_required"
        assert seen == {}
        return
    await prepare()
    assert seen["require_password"] is require_password
    assert (seen["opaque"] is not None) is with_ke3


async def test_a_passkey_alone_gets_no_bulk_receipt_under_protection(monkeypatch):
    """``POST /auth/step-up``'s passkey branch is refused under protection, before the
    passkey is checked, and the reservation is cancelled."""
    from types import SimpleNamespace

    from app.api import auth as auth_api
    from app.schemas.recent_auth import StepUpRequest
    from app.services import passkeys
    from app.services import recent_auth as recent

    reservation = admission.AuthReservation("owner", "account", "bulk_step_up", protected=True)
    finish = AsyncMock(return_value=True)
    verify_step_up = AsyncMock()
    monkeypatch.setattr("app.deps.require_family_access", AsyncMock())
    monkeypatch.setattr(recent, "credential_fingerprint", AsyncMock(return_value=b"f"))
    monkeypatch.setattr(passkeys, "_check_authentication_payload", lambda *_a, **_k: None)
    monkeypatch.setattr(passkeys, "verify_step_up", verify_step_up)
    monkeypatch.setattr(auth_api, "admit_authenticated", AsyncMock(return_value=reservation))
    monkeypatch.setattr(auth_api, "auth_finish", finish)
    req = StepUpRequest(
        family_id=uuid.uuid4(),
        purpose="bulk_egress",
        passkey_handle="h",
        credential={"id": "dGVzdA"},
    )
    request = SimpleNamespace(body=AsyncMock(return_value=b"{}"))
    current = SimpleNamespace(user=SimpleNamespace(totp_enabled=False))

    with pytest.raises(HTTPException) as refused:
        await auth_api.step_up(req, request, current, object(), object(), False)
    assert refused.value.status_code == 400
    assert refused.value.detail["code"] == "reauth_failed"
    verify_step_up.assert_not_awaited()
    assert finish.await_args.kwargs["outcome"] == "cancelled"


# --- issue 1341: a password-confirmed form's own proof starts with the step that waits -----------


class WaitingAccount:
    """A signed-in account that somebody else is guessing at, on real Redis."""

    def __init__(self, client, redis, member):
        self.client, self.redis, self.member = client, redis, member
        self.email = member["email"]
        self.headers = tno.bearer(member["tokens"])
        self.ledger = f"auth:v1:fail:{admission.auth_account_key(self.email)}"

    async def guessed(self) -> None:
        ready = int((await self.redis.time())[0]) * 1000 + 600_000
        await self.redis.hset(self.ledger, mapping={"failures": 20, "ready_at_ms": ready})
        await self.redis.expire(self.ledger, 900)

    async def failures(self) -> int:
        return int(await self.redis.hget(self.ledger, "failures") or 0)

    async def grant(self, *, stage="reauth") -> dict[str, str]:
        """Exchange a new code, dropping what the account held before: codes come a minute apart."""
        from app.services import auth_links

        user = await account(email=self.email)
        await self.redis.delete(auth_links._state_key(admission.auth_account_key(self.email)))
        token = secrets.token_urlsafe(32)
        assert await auth_links.store_signin_authority(
            self.redis,
            account_key=admission.auth_account_key(self.email),
            user_id=user.id,
            credential_epoch=auth_links.auth_credential_epoch(user),
            email_epoch=auth_links.auth_email_epoch(self.email),
            token=token,
            code=auth_links._new_code(),
        )
        return await exchanged(self.client, token, stage=stage, headers=self.headers)

    async def start(self, path="reauth", *, password=PASSWORD, headers=None, **extra):
        state = tno.proof_start(password, self.email)
        response = await self.client.post(
            f"/auth/opaque/{path}/start",
            headers=headers or self.headers,
            json={"ke1": b64u_encode(state.ke1), **extra},
        )
        return state, response

    @staticmethod
    def proof(state, started) -> dict[str, str]:
        body = started.json()
        return {
            "opaque_ceremony_id": body["ceremony_id"],
            "opaque_ke3": tno.proof_finish(state, body["ke2"]),
        }

    async def mint(self, proof):
        """A form that needs the password: a new API key."""
        return await self.client.post(
            "/me/api-tokens",
            headers={**self.headers, **tno.vault_grant(self.member, "POST", "/me/api-tokens")},
            json={"name": "Automation", "current_password": "", **proof},
        )


@pytest.fixture
async def waiting(client, real_auth_redis, monkeypatch):
    from app.config import get_settings
    from app.deps import get_redis
    from app.main import app

    monkeypatch.setattr(get_settings(), "client_ip_mode", "direct")
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: real_auth_redis)
    email = f"owner-{uuid.uuid4().hex}@example.com"
    member = await tno.register(client, email=email, password=PASSWORD)
    return WaitingAccount(client, real_auth_redis, member)


@pytest.mark.foundation_redis
@pytest.mark.parametrize("form", ["password form", "email change", "password change", "unlock"])
async def test_real_redis_a_mailed_code_admits_one_password_proof(waiting, form):
    """The grant goes with the start, the step that waits. The form's own request needs no
    admission, however many guesses arrive in between."""
    from app.security.opaque import oprf_blind

    path, extra, scalar = "reauth", {}, None
    if form in {"email change", "password change"}:
        path = "change-password" if form == "password change" else "reauth"
        new_password = "Entirely-New-Words-41!" if form == "password change" else PASSWORD
        scalar, blinded = oprf_blind(new_password)
        extra = {"blinded_element": b64u_encode(blinded)}
    grant = await waiting.grant()
    await waiting.guessed()
    assert (await waiting.start(path, **extra))[1].status_code == 429
    state, started = await waiting.start(path, **extra, **grant)
    assert started.status_code == 200, started.text
    # Charged like any other attempt, and the grant is spent.
    assert await waiting.failures() == 21
    assert (await waiting.start(path, **extra, **grant))[1].status_code == 400
    await waiting.guessed()

    proof = waiting.proof(state, started)
    if form == "password form":
        done = await waiting.mint(proof)
    elif form == "unlock":
        done = await waiting.client.post(
            "/auth/opaque/reauth/finish",
            headers=waiting.headers,
            json={"ceremony_id": proof["opaque_ceremony_id"], "ke3": proof["opaque_ke3"]},
        )
    else:
        new_email = f"next-{waiting.email}" if form == "email change" else waiting.email
        answer = started.json()
        credential = tno.new_credential(
            new_password,
            email=new_email,
            user_id=waiting.member["user_id"],
            blind_scalar=scalar,
            evaluated_element=answer["evaluated_element"],
            server_public_key=answer["server_public_key"],
            user_seeds=(waiting.member["xwing_seed"], waiting.member["ed_seed"]),
        )["body"]
        record = {
            "cred_version": answer["cred_version"],
            "opaque_record": credential["opaque_record"],
            "wrapped_user_keys": credential["wrapped_user_keys"],
        }
        if form == "email change":
            done = await waiting.client.post(
                "/auth/change-email",
                headers=waiting.headers,
                json={
                    "new_email": new_email,
                    "current_password": "",
                    "opaque_rebind": record,
                    **proof,
                },
            )
        else:
            done = await waiting.client.post(
                "/auth/opaque/change-password/finish",
                headers=waiting.headers,
                json={
                    "ceremony_id": proof["opaque_ceremony_id"],
                    "ke3": proof["opaque_ke3"],
                    **record,
                },
            )
    assert done.status_code in {200, 201, 202, 204}, done.text
    assert not await waiting.redis.exists(waiting.ledger)


@pytest.mark.foundation_redis
@pytest.mark.parametrize("path", ["reauth", "change-password"])
async def test_real_redis_a_password_proof_takes_only_its_own_sessions_grant(waiting, path):
    from app.security.opaque import oprf_blind

    extra = (
        {"blinded_element": b64u_encode(oprf_blind(PASSWORD)[1])}
        if path == "change-password"
        else {}
    )
    primary = await waiting.grant(stage="primary")
    await waiting.guessed()
    assert (await waiting.start(path, **extra, **primary))[1].status_code == 400
    grant = await waiting.grant()
    other = {"Authorization": f"Bearer {await issue_access(waiting.member['user_id'])}"}
    await waiting.guessed()
    # None of these spends the grant.
    assert (await waiting.start(path, headers=other, **extra, **grant))[1].status_code == 400
    for half in grant:
        refused = (await waiting.start(path, **extra, **{half: grant[half]}))[1]
        assert refused.status_code == 422
    malformed = await waiting.client.post(
        f"/auth/opaque/{path}/start", headers=waiting.headers, json={"ke1": "A", **extra, **grant}
    )
    assert malformed.status_code == 422, malformed.text
    assert await waiting.failures() == 20
    assert (await waiting.start(path, **extra, **grant))[1].status_code == 200


@pytest.mark.foundation_redis
async def test_real_redis_a_reauth_grant_never_starts_a_sign_in(waiting):
    grant = await waiting.grant()
    state = tno.proof_start(PASSWORD, waiting.email)
    refused = await waiting.client.post(
        "/auth/opaque/login/start",
        json={"email": waiting.email, "ke1": b64u_encode(state.ke1), **grant},
    )
    assert refused.status_code == 400, refused.text


@pytest.mark.foundation_redis
async def test_real_redis_an_admitted_proof_buys_one_guess(waiting):
    """A wrong password found on the device, or a wrong code, leaves the charge and the wait."""
    from app.security import totp

    grant = await waiting.grant()
    await waiting.guessed()
    started = (await waiting.start(password="Not-The-Password-7!", **grant))[1]
    assert started.status_code == 200, started.text
    assert await waiting.failures() == 21
    assert (await waiting.start())[1].status_code == 429

    async with db.SessionLocal() as session:
        user = await session.scalar(select(User).where(User.email == waiting.email))
        user.totp_enabled, user.totp_secret = True, totp.generate_secret()
        await session.commit()
    grant = await waiting.grant()
    state, started = await waiting.start(**grant)
    assert started.status_code == 200, started.text
    proof = waiting.proof(state, started)
    refused = await waiting.mint({**proof, "totp_code": "not-a-code"})
    assert refused.status_code == 400, refused.text
    assert await waiting.failures() > 21
    assert (await waiting.start())[1].status_code == 429


@pytest.mark.foundation_redis
async def test_real_redis_a_started_passkey_registration_ends_without_a_second_wait(waiting):
    """The device has made its passkey by then: a wait would leave one the server never stored."""
    path = "/auth/passkeys/register"
    body = {"credential": {}, "name": "Phone"}
    grant = await waiting.grant()
    await waiting.guessed()
    # Nothing was started: this waits like any other request.
    unstarted = await waiting.client.post(f"{path}/complete", headers=waiting.headers, json=body)
    assert unstarted.status_code == 429, unstarted.text
    state, started = await waiting.start(**grant)
    begun = await waiting.client.post(
        f"{path}/begin",
        headers=waiting.headers,
        json={"current_password": "", **waiting.proof(state, started)},
    )
    assert begun.status_code == 200, begun.text
    await waiting.guessed()
    ended = await waiting.client.post(f"{path}/complete", headers=waiting.headers, json=body)
    assert ended.status_code == 400, ended.text  # an empty credential, refused on its own account
    assert await waiting.failures() == 20


# --- issue 1586: the places that still ignored the code ---------------------------------------


async def _family_id(waiting) -> str:
    async with db.SessionLocal() as session:
        user_id = waiting.member["user_id"]
        return str(
            await session.scalar(select(Membership.family_id).where(Membership.user_id == user_id))
        )


async def _begin_passkey(waiting, family_id, purpose="reauth"):
    return await waiting.client.post(
        "/auth/step-up/passkey/begin",
        headers=waiting.headers,
        json={"purpose": purpose, "family_id": family_id},
    )


@pytest.mark.foundation_redis
async def test_real_redis_one_code_is_enough_with_a_passkey(waiting):
    """The form needs the password and the passkey. The one code goes to the password; asking
    for the passkey checks nothing, so it neither waits nor makes the next step wait longer."""
    family_id = await _family_id(waiting)
    credential = await add_passkey(SimpleNamespace(user_id=waiting.member["user_id"]))
    grant = await waiting.grant()
    await waiting.guessed()
    ledger = await waiting.redis.hgetall(waiting.ledger)
    begun = await _begin_passkey(waiting, family_id)
    assert begun.status_code == 200, begun.text
    assert await waiting.redis.hgetall(waiting.ledger) == ledger
    state, started = await waiting.start(**grant)
    assert started.status_code == 200, started.text
    passkey = {
        "passkey_handle": begun.json()["handle"],
        "passkey_assertion": assertion(credential, begun.json()["options"]),
    }
    minted = await waiting.mint({**waiting.proof(state, started), **passkey})
    assert minted.status_code == 201, minted.text


@pytest.mark.foundation_redis
async def test_real_redis_a_passkey_confirmation_still_waits_at_its_end(waiting):
    """The step that checks the passkey keeps the wait, and a code does not stand in for the
    password there."""
    family_id = await _family_id(waiting)
    credential = await add_passkey(SimpleNamespace(user_id=waiting.member["user_id"]))
    grant = await waiting.grant()
    await waiting.guessed()
    begun = (await _begin_passkey(waiting, family_id, "bulk_egress")).json()
    body = {
        "purpose": "bulk_egress",
        "family_id": family_id,
        "passkey_handle": begun["handle"],
        "credential": assertion(credential, begun["options"]),
    }
    waits = await waiting.client.post("/auth/step-up", headers=waiting.headers, json=body)
    assert waits.status_code == 429, waits.text
    refused = await waiting.client.post(
        "/auth/step-up", headers=waiting.headers, json={**body, **grant}
    )
    assert refused.status_code == 400, refused.text


@pytest.mark.foundation_redis
async def test_real_redis_a_mailed_code_admits_one_recovery_setting_proof(waiting):
    family_id = await _family_id(waiting)

    async def send(**body):
        return await waiting.client.post(
            "/auth/strict-tno", headers=waiting.headers, json={"family_id": family_id, **body}
        )

    state = tno.proof_start(PASSWORD, waiting.email)
    ke1 = b64u_encode(state.ke1)
    grant = await waiting.grant()
    await waiting.guessed()
    assert (await send(rebind_ke1=ke1)).status_code == 429
    # None of these spends the grant.
    assert (await send(rebind_ke1="A", **grant)).status_code == 422
    assert (await send(rebind_ke1=ke1, rebind_blinded_element="A", **grant)).status_code == 422
    assert (await send(strict_tno=True, **grant)).status_code == 422
    foreign = await send(rebind_ke1=ke1, **grant, family_id=str(uuid.uuid4()))
    assert foreign.status_code == 403, foreign.text
    assert await waiting.failures() == 20

    started = await send(rebind_ke1=ke1, **grant)
    assert started.status_code == 200, started.text
    assert await waiting.failures() == 21
    assert (await send(rebind_ke1=ke1, **grant)).status_code == 400
    await waiting.guessed()
    challenge = started.json()
    changed = await send(
        strict_tno=True,
        rebind_ceremony_id=challenge["rebind_ceremony_id"],
        rebind_ke3=tno.proof_finish(state, challenge["rebind_ke2"]),
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["strict_tno"] is True
    assert not await waiting.redis.exists(waiting.ledger)
