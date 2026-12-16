"""How a session ends on a degraded network.

- ``/auth/refresh`` says WHY it refuses. An expired refresh token (a phone offline for
  over 30 days) used to read exactly like a forged one, so a client had no way to treat
  "you've been away too long" differently from "this token is not ours". The detail is now
  ``{"message", "code"}``; ``message`` stays the human sentence clients already read.
- Change-password hands the caller a fresh pair. It bumps ``token_version``, which killed
  the caller's OWN tokens: the next 401 was a rejection, which on mobile signs out and wipes
  the offline vault and queue. Every other session must still die.
- Change-email doesn't hold its response on SMTP. smtplib waits up to 15 s per socket
  operation, past the tightest client deadline, so a change that had already committed (and
  revoked the session) was reported to the user as a failure.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session

import app.api.auth as auth_api
import app.db as app_db
from app.config import get_settings
from app.db import get_session
from app.main import app
from app.models.device import UserDevice
from app.models.user import User
from app.security.tokens import create_token, decode_token
from app.services import email as email_service
from tests.account_acceptance import valid_acceptance

PASSWORD = "correct horse battery staple"
NEW_PASSWORD = "a brand new passphrase 123"
DEV_A = "session-end-AAAA-0001"
DEV_B = "session-end-BBBB-0002"


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


class _CapturingSender:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send(self, *, to: str, subject: str, text: str) -> None:
        self.sent.append(to)


@pytest.fixture
def sender(monkeypatch):
    s = _CapturingSender()
    monkeypatch.setattr("app.services.email.get_email_sender", lambda: s)
    return s


async def _drain() -> None:
    """Let the fire-and-forget sign-in alerts and spawned sends finish on THIS loop."""
    await asyncio.sleep(0)
    mine = {t for t in auth_api._BG_EMAIL_TASKS if t.get_loop() is asyncio.get_running_loop()}
    if mine:
        await asyncio.wait(mine, timeout=5)
    await email_service.drain_spawned_emails(timeout=5)


async def _register(client, email: str, device: str) -> dict:
    r = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": PASSWORD,
            "display_name": "T",
            "family_name": "U",
            "country": "GB",
        },
        headers={"X-Device-Id": device},
    )
    assert r.status_code == 201, r.text
    return r.json()


async def _login(client, email: str, device: str) -> dict:
    r = await client.post(
        "/auth/login", json={"email": email, "password": PASSWORD}, headers={"X-Device-Id": device}
    )
    assert r.status_code == 200, r.text
    return r.json()


async def _refresh(client, refresh_token: str):
    return await client.post("/auth/refresh", json={"refresh_token": refresh_token})


def _expire(token: str, expected_type: str = "refresh") -> str:
    """Re-sign ``token`` with a past iat/exp, every other claim unchanged."""
    payload = decode_token(token, expected_type=expected_type)  # type: ignore[arg-type]
    payload["iat"] = datetime.now(tz=UTC) - timedelta(days=31)
    payload["exp"] = datetime.now(tz=UTC) - timedelta(days=1)
    settings = get_settings()
    return jwt.encode(
        payload, settings.jwt_secret.get_secret_value(), algorithm=settings.jwt_algorithm
    )


def _refusal_code(resp) -> str:
    assert resp.status_code == 401, resp.text
    detail = resp.json()["detail"]
    # The human sentence stays where clients already read it (web api.ts reads .message).
    assert isinstance(detail["message"], str) and detail["message"]
    return detail["code"]


# --- The refresh refusal carries its reason ---------------------------------------------


async def test_an_expired_refresh_token_is_refused_as_refresh_expired(client, sender):
    reg = await _register(client, "expired@example.com", DEV_A)
    # A genuine refresh token (our signature, a live user, the right tv and device) whose only
    # fault is its age: what a phone presents after more than 30 days offline.
    payload = decode_token(reg["refresh_token"], expected_type="refresh")
    payload["iat"] = datetime.now(tz=UTC) - timedelta(days=31)
    payload["exp"] = datetime.now(tz=UTC) - timedelta(days=1)
    settings = get_settings()
    expired = jwt.encode(
        payload, settings.jwt_secret.get_secret_value(), algorithm=settings.jwt_algorithm
    )

    assert _refusal_code(await _refresh(client, expired)) == "refresh_expired"


async def test_a_forged_refresh_token_is_refused_as_invalid(client, sender):
    reg = await _register(client, "forged@example.com", DEV_A)
    assert _refusal_code(await _refresh(client, "not-a-jwt")) == "invalid"
    # Right signature, wrong kind of token.
    assert _refusal_code(await _refresh(client, reg["access_token"])) == "invalid"
    # A token signed with someone else's key.
    payload = decode_token(reg["refresh_token"], expected_type="refresh")
    alien = jwt.encode(payload, "x" * 64, algorithm=get_settings().jwt_algorithm)
    assert _refusal_code(await _refresh(client, alien)) == "invalid"


async def test_a_refresh_after_a_password_change_elsewhere_is_refused_as_revoked(client, sender):
    reg = await _register(client, "revoked@example.com", DEV_A)
    other = await _login(client, "revoked@example.com", DEV_B)
    r = await client.post(
        "/auth/change-password",
        json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
        headers=_auth(reg["access_token"]),
    )
    assert r.is_success, r.text

    assert _refusal_code(await _refresh(client, other["refresh_token"])) == "revoked"
    await _drain()


async def test_a_refresh_from_a_signed_out_device_is_refused_as_device_revoked(client, sender):
    reg = await _register(client, "devrevoked@example.com", DEV_A)
    other = await _login(client, "devrevoked@example.com", DEV_B)
    devices = (await client.get("/me/devices", headers=_auth(reg["access_token"]))).json()
    b = next(d for d in devices if not d["current"])
    revoke = await client.post(f"/me/devices/{b['id']}/revoke", headers=_auth(reg["access_token"]))
    assert revoke.status_code == 204, revoke.text

    assert _refusal_code(await _refresh(client, other["refresh_token"])) == "device_revoked"
    await _drain()


# --- Expiry is checked LAST, so ``refresh_expired`` means "otherwise valid" -------------
# Clients keep their encrypted offline queue + vault only on ``refresh_expired`` (an owner
# decision). An expired token whose session was ALSO revoked must therefore read as the revocation.


async def test_an_expired_refresh_token_from_before_a_password_change_is_refused_as_revoked(
    client, sender
):
    reg = await _register(client, "exp-revoked@example.com", DEV_A)
    other = await _login(client, "exp-revoked@example.com", DEV_B)
    r = await client.post(
        "/auth/change-password",
        json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
        headers=_auth(reg["access_token"]),
    )
    assert r.is_success, r.text

    assert _refusal_code(await _refresh(client, _expire(other["refresh_token"]))) == "revoked"
    await _drain()


async def test_an_expired_refresh_token_from_a_signed_out_device_is_refused_as_device_revoked(
    client, sender
):
    reg = await _register(client, "exp-devrevoked@example.com", DEV_A)
    other = await _login(client, "exp-devrevoked@example.com", DEV_B)
    devices = (await client.get("/me/devices", headers=_auth(reg["access_token"]))).json()
    b = next(d for d in devices if not d["current"])
    revoke = await client.post(f"/me/devices/{b['id']}/revoke", headers=_auth(reg["access_token"]))
    assert revoke.status_code == 204, revoke.text

    code = _refusal_code(await _refresh(client, _expire(other["refresh_token"])))
    assert code == "device_revoked"
    await _drain()


async def test_an_expired_refresh_token_of_a_closed_account_is_refused_as_revoked(client, sender):
    reg = await _register(client, "exp-closed@example.com", DEV_A)
    sub = uuid.UUID(decode_token(reg["refresh_token"], expected_type="refresh")["sub"])
    async with app_db.SessionLocal() as session:
        user = await session.get(User, sub)
        assert user is not None
        user.is_active = False
        await session.commit()

    assert _refusal_code(await _refresh(client, _expire(reg["refresh_token"]))) == "revoked"
    await _drain()


async def test_an_expired_refresh_token_does_not_stamp_its_device(client, sender):
    reg = await _register(client, "exp-nostamp@example.com", DEV_A)
    did = uuid.UUID(decode_token(reg["refresh_token"], expected_type="refresh")["did"])
    # A fixed old sentinel, so "unchanged" can't pass by coarse clock resolution.
    sentinel = datetime(2020, 1, 1, tzinfo=UTC)
    async with app_db.SessionLocal() as session:
        device = await session.get(UserDevice, did)
        assert device is not None
        device.last_seen_at = sentinel
        device.last_ip = "198.51.100.99"
        await session.commit()

    assert _refusal_code(await _refresh(client, _expire(reg["refresh_token"]))) == (
        "refresh_expired"
    )

    async with app_db.SessionLocal() as session:
        device = await session.get(UserDevice, did)
        assert device is not None
        assert device.last_seen_at.replace(tzinfo=UTC) == sentinel
        assert device.last_ip == "198.51.100.99"
    await _drain()


async def test_an_expired_access_token_on_refresh_reads_invalid(client, sender):
    reg = await _register(client, "exp-access@example.com", DEV_A)
    expired_access = _expire(reg["access_token"], "access")
    assert _refusal_code(await _refresh(client, expired_access)) == "invalid"
    await _drain()


def test_decode_token_still_refuses_an_expired_token_by_default():
    token = _expire(create_token(str(uuid.uuid4()), "refresh", token_version=0))
    with pytest.raises(jwt.ExpiredSignatureError):
        decode_token(token, expected_type="refresh")


# --- Change-password keeps the caller signed in, and only the caller --------------------


async def test_change_password_returns_a_pair_that_keeps_the_caller_signed_in(client, sender):
    reg = await _register(client, "keepme@example.com", DEV_A)
    other = await _login(client, "keepme@example.com", DEV_B)

    r = await client.post(
        "/auth/change-password",
        json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
        headers=_auth(reg["access_token"]),
    )
    assert r.status_code == 200, r.text
    pair = r.json()

    # The new pair works at once (the token_version bump is committed before it is handed out)
    # and keeps rotating.
    assert (await client.get("/me", headers=_auth(pair["access_token"]))).status_code == 200
    rotated = await _refresh(client, pair["refresh_token"])
    assert rotated.status_code == 200, rotated.text

    # Every token from before the change is dead: the caller's old ones and the other device's.
    assert (await client.get("/me", headers=_auth(reg["access_token"]))).status_code == 401
    assert (await client.get("/me", headers=_auth(other["access_token"]))).status_code == 401
    assert _refusal_code(await _refresh(client, reg["refresh_token"])) == "revoked"
    assert _refusal_code(await _refresh(client, other["refresh_token"])) == "revoked"
    await _drain()


async def test_the_new_pair_stays_bound_to_the_calling_device(client, sender):
    """A device-less pair would dodge per-device sign-out (a token with no ``did`` refreshes
    until it expires), so the new pair must carry the caller's device."""
    reg = await _register(client, "bound@example.com", DEV_A)
    r = await client.post(
        "/auth/change-password",
        json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
        headers=_auth(reg["access_token"]),
    )
    assert r.status_code == 200, r.text
    pair = r.json()
    old_did = decode_token(reg["refresh_token"], expected_type="refresh")["did"]
    assert decode_token(pair["refresh_token"], expected_type="refresh")["did"] == old_did

    # Signing this device out still ends the new session.
    out = await client.post("/auth/logout", headers=_auth(pair["access_token"]))
    assert out.status_code == 204, out.text
    assert _refusal_code(await _refresh(client, pair["refresh_token"])) == "device_revoked"


async def test_a_signed_out_device_cannot_mint_a_session_by_changing_the_password(client, sender):
    """Device sign-out invalidates access immediately at get_current_user. A revoked device
    must not change the password or mint a fresh pair and lock the owner out."""
    owner = await _register(client, "owner@example.com", DEV_A)
    intruder = await _login(client, "owner@example.com", DEV_B)
    devices = (await client.get("/me/devices", headers=_auth(owner["access_token"]))).json()
    b = next(d for d in devices if not d["current"])
    revoke = await client.post(
        f"/me/devices/{b['id']}/revoke", headers=_auth(owner["access_token"])
    )
    assert revoke.status_code == 204, revoke.text

    r = await client.post(
        "/auth/change-password",
        json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
        headers=_auth(intruder["access_token"]),
    )
    assert _refusal_code(r) == "device_revoked"

    # Nothing changed: the old password still signs in, and the owner is still signed in.
    await _login(client, "owner@example.com", DEV_A)
    assert (await client.get("/me", headers=_auth(owner["access_token"]))).status_code == 200
    await _drain()


async def test_a_session_whose_device_is_missing_or_foreign_cannot_change_the_password(
    client, sender
):
    """The same guard as /auth/refresh: the ``did`` must name a live row of THIS user. Minting
    a device-less pair instead would hand out a session per-device sign-out can't reach."""
    reg = await _register(client, "strict@example.com", DEV_A)
    other = await _register(client, "someone-else@example.com", DEV_B)
    claims = decode_token(reg["access_token"], expected_type="access")
    foreign_did = decode_token(other["access_token"], expected_type="access")["did"]

    for did in (str(uuid.uuid4()), foreign_did):
        token = _raw_device_token(claims, "access", did)
        r = await client.post(
            "/auth/change-password",
            json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
            headers=_auth(token),
        )
        assert _refusal_code(r) == "device_revoked"
    await _login(client, "strict@example.com", DEV_A)  # password unchanged
    await _drain()


async def test_a_device_less_session_still_changes_the_password(client, sender):
    """A token minted without a device (no X-Device-Id at sign-in) has nothing to check, and
    per-device sign-out never reached it; it keeps working."""
    r = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": "nodevice@example.com",
            "password": PASSWORD,
            "display_name": "T",
            "family_name": "U",
            "country": "GB",
        },
    )
    assert r.status_code == 201, r.text
    assert "did" not in decode_token(r.json()["access_token"], expected_type="access")
    changed = await client.post(
        "/auth/change-password",
        json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
        headers=_auth(r.json()["access_token"]),
    )
    assert changed.status_code == 200, changed.text
    pair = changed.json()
    assert (await client.get("/me", headers=_auth(pair["access_token"]))).status_code == 200
    await _drain()


async def test_the_new_pair_does_not_depend_on_the_teardown_commit(client, sender):
    """get_session commits in dependency teardown, which may run after the response has gone.
    The pair carries the NEW token_version, so the handler must make the bump durable itself:
    otherwise the client's first call with it is refused, which on mobile ends the session.
    Modelled here with a teardown that never commits."""
    reg = await _register(client, "durable@example.com", DEV_A)
    committing = app.dependency_overrides[get_session]

    async def _teardown_never_commits():
        async with app_db.SessionLocal() as session:
            try:
                yield session
            finally:
                await session.rollback()

    app.dependency_overrides[get_session] = _teardown_never_commits
    try:
        r = await client.post(
            "/auth/change-password",
            json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
            headers=_auth(reg["access_token"]),
        )
    finally:
        app.dependency_overrides[get_session] = committing
    assert r.status_code == 200, r.text
    assert (await client.get("/me", headers=_auth(r.json()["access_token"]))).status_code == 200
    await _drain()


# --- Change-email answers without waiting on SMTP --------------------------------------


async def test_change_email_does_not_wait_on_smtp(client, monkeypatch):
    release = asyncio.Event()
    delivered: list[str] = []
    order: list[str] = []

    class _StalledRelay:
        async def send(self, *, to: str, subject: str, text: str) -> None:
            order.append(f"send:{to}")
            await release.wait()  # a relay that accepted the connection and went quiet
            delivered.append(to)

    monkeypatch.setattr("app.services.email.get_email_sender", lambda: _StalledRelay())

    def _committed(_session) -> None:
        order.append("commit")

    event.listen(Session, "after_commit", _committed)
    try:
        reg = await _register(client, "moving@example.com", DEV_A)
        order.clear()
        # Well under any client deadline: an awaited send would never return here.
        resp = await asyncio.wait_for(
            client.post(
                "/auth/change-email",
                headers=_auth(reg["access_token"]),
                json={"new_email": "moved@example.com", "current_password": PASSWORD},
            ),
            timeout=5,
        )
    finally:
        event.remove(Session, "after_commit", _committed)
    try:
        assert resp.status_code == 204, resp.text

        # The change was committed before either send started: a send spawned ahead of the
        # commit can announce a change that then fails to commit.
        sends = [i for i, e in enumerate(order) if e.startswith("send:")]
        assert len(sends) == 2, order
        assert "commit" in order[: sends[0]], order

        # The change is durable while the relay is still stalled.
        good = await client.post(
            "/auth/login",
            json={"email": "moved@example.com", "password": PASSWORD},
            headers={"X-Device-Id": DEV_A},
        )
        assert good.status_code == 200, good.text
        assert delivered == []
    finally:
        # Never leave a stalled send pending past this test's event loop.
        release.set()
        await email_service.drain_spawned_emails(timeout=5)
    assert sorted(delivered) == ["moved@example.com", "moving@example.com"]


class _StalledRelay:
    """A relay that accepted the connection and went quiet (smtplib: 15 s per socket op)."""

    def __init__(self) -> None:
        self.release = asyncio.Event()
        self.delivered: list[str] = []

    async def send(self, *, to: str, subject: str, text: str) -> None:
        await self.release.wait()
        self.delivered.append(to)


async def test_request_reset_does_not_wait_on_smtp(client, monkeypatch):
    """An awaited send held the 204 for an EXISTING account only — a hang past the client
    deadline, and a timing oracle telling a registered address from an unknown one."""
    relay = _StalledRelay()
    await _register(client, "forgetful@example.com", DEV_A)
    monkeypatch.setattr("app.services.email.get_email_sender", lambda: relay)
    try:
        resp = await asyncio.wait_for(
            client.post("/auth/request-reset", json={"email": "forgetful@example.com"}),
            timeout=5,
        )
        assert resp.status_code == 204, resp.text
        assert relay.delivered == []
    finally:
        relay.release.set()
        await _drain()
    assert relay.delivered == ["forgetful@example.com"]


async def test_recover_account_does_not_wait_on_smtp(client, monkeypatch):
    """The password was reset and committed before the notice; an awaited notice held the
    response past the client deadline, so a successful recovery read as a failure."""
    relay = _StalledRelay()
    reg = await _register(client, "recovering@example.com", DEV_A)
    monkeypatch.setattr("app.services.email.get_email_sender", lambda: relay)
    try:
        resp = await asyncio.wait_for(
            client.post(
                "/auth/recover-account",
                json={
                    "email": "recovering@example.com",
                    "recovery_code": reg["recovery_code"],
                    "new_password": NEW_PASSWORD,
                },
                headers={"X-Device-Id": DEV_A},
            ),
            timeout=5,
        )
        assert resp.status_code == 204, resp.text
        assert resp.content == b""
        assert relay.delivered == []
    finally:
        relay.release.set()
        await _drain()
    assert relay.delivered == ["recovering@example.com"]


@pytest.mark.parametrize("kind", ["change", "reset", "recover"])
async def test_password_policy_refusal_preserves_pat_passkey_and_epoch(client, kind):
    from sqlalchemy import select

    from app.models.api_key import PersonalAccessToken
    from app.models.passkey import WebauthnCredential
    from tests.test_password_screening import credential_state, prepare_write

    path, body, headers, field = await prepare_write(client, kind)
    async with app_db.SessionLocal() as session:
        user = await session.scalar(select(User).where(User.email == "holder@fiction.example"))
        from app.models.family import Membership

        membership = await session.scalar(select(Membership).where(Membership.user_id == user.id))
        pat = PersonalAccessToken(
            user_id=user.id,
            family_id=membership.family_id,
            name="Policy preservation test",
            token_hash="a" * 64,
            last_four="aaaa",
            scopes=["read"],
        )
        passkey = WebauthnCredential(
            user_id=user.id,
            credential_id="policy-test-credential",
            public_key=b"synthetic-public-key",
        )
        session.add_all([pat, passkey])
        await session.commit()
    before = await credential_state()
    response = await client.post(path, json={**body, field: "DossierMD2026!!!"}, headers=headers)
    assert response.status_code == 422, response.text
    assert await credential_state() == before


def _raw_device_token(claims, kind, did):
    from app.config import get_settings

    settings = get_settings()
    return jwt.encode(
        claims | {"type": kind, "did": did},
        settings.jwt_secret.get_secret_value(),
        algorithm=settings.jwt_algorithm,
    )


@pytest.mark.parametrize(
    "refusal", ["invalid", "expired", "version", "foreign", "missing", "revoked"]
)
async def test_rejected_refresh_preserves_entire_device_observation(client, sender, refusal):
    reg = await _register(client, "history-refused@example.com", DEV_A)
    payload = decode_token(reg["refresh_token"], expected_type="refresh")
    device_id = uuid.UUID(payload["did"])
    fields = ("created_at", "last_seen_at", "last_ip", "ip_source", "os_name", "browser_name")
    async with app_db.SessionLocal() as session:
        device = await session.get(UserDevice, device_id)
        device.created_at = datetime(2026, 10, 16, 12, tzinfo=UTC)
        device.last_seen_at = datetime(2026, 10, 17, 12, tzinfo=UTC)
        device.last_ip, device.ip_source = "203.0.113.7", "direct"
        device.os_name, device.browser_name = "Linux", "Firefox"
        if refusal == "revoked":
            device.revoked_at = datetime(2026, 10, 17, 13, tzinfo=UTC)
        await session.commit()
    async with app_db.SessionLocal() as session:
        device = await session.get(UserDevice, device_id)
        before = tuple(getattr(device, field) for field in fields)
    token = reg["refresh_token"]
    if refusal == "invalid":
        token = "invalid-token"
    elif refusal == "expired":
        token = _expire(token)
    elif refusal == "version":
        token = _raw_device_token(payload | {"tv": 99}, "refresh", str(device_id))
    elif refusal == "missing":
        token = _raw_device_token(payload, "refresh", str(uuid.uuid4()))
    elif refusal == "foreign":
        other = await _register(client, "history-foreign@example.com", DEV_B)
        other_device = decode_token(other["refresh_token"], expected_type="refresh")["did"]
        token = _raw_device_token(payload, "refresh", other_device)
    client.headers["User-Agent"] = "Mozilla Windows Chrome/129"
    response = await _refresh(client, token)
    assert response.status_code == 401
    async with app_db.SessionLocal() as session:
        device = await session.get(UserDevice, device_id)
        assert tuple(getattr(device, field) for field in fields) == before
    await _drain()
