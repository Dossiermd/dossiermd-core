"""Tip routes retain inbox proof and enter admission before reading invitation state."""

import inspect
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request
from starlette.responses import Response

from app.api import auth, units
from app.services import ratelimit as limits
from scripts.limiter_policy import limiter_registry


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "handler,purpose,body",
    [
        # The offer is an X-Capability-Handle; the bodies carry no raw token.
        ("register_and_accept", "register_accept", {}),
        ("register_and_graduate", "register_graduate", {}),
        ("verify_invitation", "invitation_verify", {}),
        ("start_accept_invitation", "email_verify", {}),
    ],
)
async def test_tip_invitation_admission_precedes_lookup(monkeypatch, handler, purpose, body):
    from fastapi import HTTPException

    admission = AsyncMock(return_value=limits.AuthDecision(None, 7))
    monkeypatch.setattr(auth, "auth_admit", admission)
    session = AsyncMock(spec=AsyncSession)
    current = SimpleNamespace(user=SimpleNamespace(email="owner@example.com"))
    module = units if handler == "start_accept_invitation" else auth
    values = dict(
        req=SimpleNamespace(**body),
        request=Request({"type": "http", "headers": [], "client": None}),
        session=session,
        redis=None,
    )
    if module is units:
        values["current"] = current
    if "response" in inspect.signature(getattr(module, handler)).parameters:
        values["response"] = Response()  # the handler may set cookies/headers
    with pytest.raises(HTTPException) as caught:
        await getattr(module, handler)(**values)
    assert caught.value.status_code == 429
    assert caught.value.headers["Retry-After"] == "7"
    assert admission.await_args.kwargs["purpose"] == purpose
    session.execute.assert_not_awaited()
    session.scalar.assert_not_awaited()
    session.get.assert_not_awaited()
    session.commit.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/invitations/accept/start", "/capabilities/invite/accept"])
async def test_tip_invitation_received_body_is_bounded_before_parsing(path):
    from tests.test_body_caps import _probe

    sent, _, _, handled = await _probe(path, [65536, 1])
    assert sent[0]["status"] == 413
    assert not handled


def test_tip_invitation_verify_policy_uses_confirmation_budget():
    policy = limits.AUTH_POLICIES["invitation_verify"]
    assert policy.network == (20, 3600)
    assert policy.anonymous


@pytest.fixture(scope="module")
def tip_route_inventory():
    from app.main import create_app
    from scripts.generate_route_policy import inventory_app

    return inventory_app(create_app())


@pytest.mark.parametrize(
    "handler,controls",
    [
        (
            "app.api.auth.register_and_accept",
            ("invitation.network", "auth.register_accept.network", "anonymous.global"),
        ),
        (
            "app.api.auth.register_and_graduate",
            ("invitation.network", "auth.register_graduate.network", "anonymous.global"),
        ),
        (
            "app.api.auth.verify_invitation",
            (
                "invitation.network",
                "auth.invitation_verify.network",
                "anonymous.global",
                "kdf.process",
                "kdf.family",
                "auth.work.process",
                "auth.work.family",
            ),
        ),
        (
            "app.api.units.start_accept_invitation",
            (
                "auth.email_verify.network",
                "auth.email_verify.user",
                "auth.email_verify.recipient",
                "anonymous.global",
            ),
        ),
        ("app.api.capabilities.invite_accept", ("auth.email_confirm.network", "anonymous.global")),
    ],
)
def test_tip_invitation_registry_has_actual_call_paths(handler, controls, tip_route_inventory):
    from app.config import Settings
    from scripts.route_policy import enforcement_matches

    observed = next(row for row in tip_route_inventory if row.endpoint == handler)
    registry = limiter_registry(Settings())
    for control in controls:
        refs = [
            ref
            for ref in registry[control].enforcement
            if ref.call_chain and ref.call_chain[0] == handler
        ]
        assert refs, (handler, control)
        assert all(enforcement_matches(ref, observed, budget=True) for ref in refs), (
            handler,
            control,
            refs,
        )


@pytest.mark.security_foundation
@pytest.mark.foundation_redis
@pytest.mark.pg_race
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "handler,purpose",
    [
        ("register_and_accept", "register_accept"),
        ("register_and_graduate", "register_graduate"),
        ("verify_invitation", "invitation_verify"),
        ("start_accept_invitation", "email_verify"),
        ("invite_accept", "email_confirm"),
    ],
)
async def test_real_redis_tip_invitation_admission(
    pg_client, pg_race, real_auth_redis, monkeypatch, handler, purpose
):
    from uuid import uuid4

    from app.config import get_settings
    from app.deps import get_redis
    from app.main import app
    from tests.account_acceptance import valid_acceptance

    monkeypatch.setattr(get_settings(), "client_ip_mode", "direct")
    identity = limits.ClientIdentity(pg_client._transport.client[0], "direct", True)
    bucket = limits.network_bucket(identity)
    cap, window = limits.AUTH_POLICIES[purpose].network
    app.dependency_overrides[get_redis] = lambda: real_auth_redis
    headers = {}
    if handler in {"start_accept_invitation", "invite_accept"}:
        from tests.test_devices import _register

        registered = await _register(pg_client, f"tip-{uuid4().hex}@example.com", device=None)
        headers = {"Authorization": "Bearer " + registered["access_token"]}
    paths = {
        "register_and_accept": "/auth/register-and-accept",
        "register_and_graduate": "/auth/register-and-graduate",
        "verify_invitation": "/auth/invitations/verify",
        "start_accept_invitation": "/invitations/accept/start",
        "invite_accept": "/capabilities/invite/accept",
    }
    bodies = {
        "register_and_accept": {
            "password": "independent password words",
            "display_name": "Recipient",
            "country": "GB",
            "acceptance": valid_acceptance(),
        },
        "register_and_graduate": {
            "password": "independent password words",
            "country": "GB",
            "acceptance": valid_acceptance(),
        },
        "verify_invitation": {
            "challenge_id": str(uuid4()),
            "password": "independent password words",
            "code": "123456",
        },
        "start_accept_invitation": {},
        "invite_accept": {"challenge_id": str(uuid4()), "code": "123456"},
    }
    # An unknown opened offer: the modern transport, never a raw body token.
    headers["X-Capability-Handle"] = "unknown-handle"
    first = await pg_client.post(paths[handler], json=bodies[handler], headers=headers)
    assert first.status_code in {202, 400, 404}, first.text
    await real_auth_redis.set(f"auth:v1:network:{purpose}:{bucket}", cap, ex=window)

    async def no_lookup(*args, **kwargs):
        pytest.fail("refused admission reached invitation lookup")

    monkeypatch.setattr(auth, "get_valid_invitation_by_hash", no_lookup)
    monkeypatch.setattr(units, "get_valid_invitation_by_hash", no_lookup)
    from app.api import capabilities

    monkeypatch.setattr(capabilities, "get_valid_invitation_by_hash", no_lookup)
    response = await pg_client.post(paths[handler], json=bodies[handler], headers=headers)
    assert response.status_code == 429, response.text
    assert int(response.headers["Retry-After"]) > 0
    assert response.json()["detail"]["retry_after_seconds"] == int(response.headers["Retry-After"])


async def _start_invite(monkeypatch, *, lookup_s, recipient_s, attempt_s):
    """Run ``_start_invite_registration`` with a 0.12 s store budget and stub stage durations.

    ``lookup_s`` is the invitation database read between the two admission stages (NOT store
    work); ``recipient_s`` and ``attempt_s`` are the two store stages of the second window."""
    import asyncio
    from uuid import uuid4

    from app.schemas import AccountAcceptanceRequest
    from tests.account_acceptance import valid_acceptance

    monkeypatch.setattr(limits, "_REDIS_TIMEOUT_S", 0.12)
    invitation = SimpleNamespace(
        id=uuid4(),
        kind="join",
        member_id=None,
        email="recipient@example.com",
        invited_by_user_id=uuid4(),
        family_id=uuid4(),
    )

    async def lookup(*args, **kwargs):
        await asyncio.sleep(lookup_s)
        return invitation

    async def recipient(*args, **kwargs):
        await asyncio.sleep(recipient_s)

    async def attempt(*args, **kwargs):
        await asyncio.sleep(attempt_s)

    async def opened_offer(*args, **kwargs):
        # The opened offer handle (the raw body token is retired).
        return SimpleNamespace(token_hash="0" * 64, invitation_id=str(invitation.id))

    monkeypatch.setattr(auth, "invitation_offer_input", opened_offer)
    monkeypatch.setattr(auth, "get_valid_invitation_by_hash", lookup)
    monkeypatch.setattr(auth, "auth_recipient_admit", recipient)
    monkeypatch.setattr(auth, "invitation_attempt_limit", attempt)
    monkeypatch.setattr(auth, "screen_new_password", AsyncMock())
    issued = AsyncMock(return_value=SimpleNamespace(challenge=SimpleNamespace(id=uuid4())))
    monkeypatch.setattr(auth.ip, "issue_invite_challenge", issued)
    monkeypatch.setattr(auth.ip, "spawn_invite_proof_mail", lambda *args, **kwargs: None)
    req = SimpleNamespace(
        password="independent password words",
        display_name="Recipient",
        country="GB",
        acceptance=AccountAcceptanceRequest.model_validate(valid_acceptance()),
    )
    session = AsyncMock(spec=AsyncSession)
    result = await auth._start_invite_registration(
        req,
        Request({"type": "http", "headers": [], "client": None}),
        session,
        None,
        kind="join",
        handle="opened-offer",
    )
    return result, issued, session


@pytest.mark.asyncio
async def test_tip_invitation_start_keeps_one_store_deadline(memory_auth_policy, monkeypatch):
    """Two store stages of 0.08 s each fit a 0.12 s window alone but not together: the
    total STORE time across the stages is one deadline, never a fresh second per stage."""
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as caught:
        await _start_invite(monkeypatch, lookup_s=0.0, recipient_s=0.08, attempt_s=0.08)
    assert caught.value.status_code == 503


@pytest.mark.asyncio
async def test_tip_invitation_start_does_not_charge_non_store_work(memory_auth_policy, monkeypatch):
    """The invitation read between the admission stages (a cold SQL compile, a loaded
    database, password screening) is not store time. A 0.3 s read must not expire a 0.12 s
    store deadline before the second stage has even called the store."""
    result, issued, session = await _start_invite(
        monkeypatch, lookup_s=0.3, recipient_s=0.01, attempt_s=0.01
    )
    issued.assert_awaited_once()
    session.commit.assert_awaited_once()
    assert result.challenge_id == issued.return_value.challenge.id


@pytest.mark.asyncio
async def test_tip_invitation_mail_respects_remaining_deadline(monkeypatch):
    import asyncio
    from uuid import uuid4

    from fastapi import HTTPException

    from tests.test_invitation_proof import _invitation, _registration

    async def reserve(*args, **kwargs):
        await asyncio.sleep(0.08)
        return SimpleNamespace()

    monkeypatch.setattr(auth.ip, "reserve_email", reserve)
    staged = AsyncMock(return_value=SimpleNamespace(challenge=SimpleNamespace(id=uuid4())))
    monkeypatch.setattr(auth.ev, "issue_challenge", staged)
    token = limits._AUTH_DEADLINE.set(asyncio.get_running_loop().time() + 0.12)
    try:
        await asyncio.sleep(0.08)
        with pytest.raises(HTTPException) as caught:
            await auth.ip.issue_invite_challenge(
                AsyncMock(spec=AsyncSession),
                _invitation(),
                password="independent words",
                registration=_registration(),
            )
        assert caught.value.status_code == 503
        staged.assert_not_awaited()
    finally:
        limits._AUTH_DEADLINE.reset(token)
