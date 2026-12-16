"""Signed-in device registry: new-device alerts, the devices list, per-device sign-out.

Covers app/services/security_alerts.py + app/api/devices.py + the /auth wiring:
- registration seeds the registering install as known (no alert),
- a login from a KNOWN device is silent; a NEW device (or no device id at all)
  emails the account holder and drops a user-scoped ``security`` bell row,
- GET /me/devices lists active devices with the ``current`` flag,
- revoking a device immediately kills its access, refresh and SSE credentials,
- POST /auth/logout revokes the calling device,
- revoke-all bumps token_version (global sign-out).
"""

from __future__ import annotations

import asyncio
import datetime
import uuid

import jwt
import pytest
from sqlalchemy import event

import app.api.auth as auth_api
import app.db as db
from app.config import get_settings
from app.models.device import UserDevice
from app.models.user import User
from app.security.tokens import create_token, decode_token
from app.services.proxy_peers import ProxyPeerSet
from app.services.ratelimit import ClientIdentity
from app.services.secops.actors import CLI_ACTOR
from app.services.secops.response import lock_user_for_response, secure_account_locked
from app.services.security_alerts import (
    resolve_device,
    resolve_signin_device,
    touch_device_on_refresh,
)
from tests.account_acceptance import valid_acceptance

PASSWORD = "correct horse battery staple"
DEV_A = "device-AAAA-0001"
DEV_B = "device-BBBB-0002"


def _auth(t: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {t}"}


class _CapturingSender:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send(self, *, to: str, subject: str, text: str) -> None:
        self.sent.append({"to": to, "subject": subject, "text": text})


@pytest.fixture
def sender(monkeypatch):
    s = _CapturingSender()
    monkeypatch.setattr("app.services.email.get_email_sender", lambda: s)
    return s


async def _drain_email_tasks() -> None:
    """The sign-in alert is fire-and-forget (asyncio.create_task) — let it run."""
    for _ in range(3):
        await asyncio.sleep(0)
    if auth_api._BG_EMAIL_TASKS:
        await asyncio.gather(*auth_api._BG_EMAIL_TASKS, return_exceptions=True)


async def _register(client, email: str, device: str | None = DEV_A) -> dict:
    headers = {"X-Device-Id": device, "X-Device-Name": "Test laptop"} if device else {}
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
        headers=headers,
    )
    assert r.status_code == 201, r.text
    return r.json()


async def _login(client, email: str, device: str | None, name: str = "") -> dict:
    headers: dict[str, str] = {}
    if device:
        headers["X-Device-Id"] = device
        if name:
            headers["X-Device-Name"] = name
    r = await client.post(
        "/auth/login", json={"email": email, "password": PASSWORD}, headers=headers
    )
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.asyncio
async def test_known_device_is_silent_new_device_alerts(client, sender):
    reg = await _register(client, "dev@example.com", DEV_A)
    await _drain_email_tasks()
    assert sender.sent == []  # registration seeds the device without alerting

    # Same install logging in again: known device, no alert.
    await _login(client, "dev@example.com", DEV_A)
    await _drain_email_tasks()
    assert sender.sent == []

    # A different install: new device → alert email naming the device.
    login_b = await _login(client, "dev@example.com", DEV_B, name="Old phone")
    await _drain_email_tasks()
    assert len(sender.sent) == 1
    assert sender.sent[0]["subject"] == "New sign-in to DossierMD"
    assert "Old phone" in sender.sent[0]["text"]

    # ...and only once: the same install again is now known.
    await _login(client, "dev@example.com", DEV_B, name="Old phone")
    await _drain_email_tasks()
    assert len(sender.sent) == 1

    # The bell got a user-scoped security row for the new device.
    me = (await client.get("/me", headers=_auth(reg["access_token"]))).json()
    family_id = me["units"][0]["id"]
    notifications = (
        await client.get(
            f"/families/{family_id}/notifications", headers=_auth(login_b["access_token"])
        )
    ).json()
    assert any(n["kind"] == "security" for n in notifications)


@pytest.mark.asyncio
async def test_headerless_login_always_alerts(client, sender):
    """No device id (old client, script, or an attacker stripping the header) must not
    dodge the alert — every such login counts as an unrecognised device."""
    await _register(client, "nodev@example.com", None)
    for expected in (1, 2):
        await _login(client, "nodev@example.com", None)
        await _drain_email_tasks()
        assert len(sender.sent) == expected
        assert "Unknown device" in sender.sent[-1]["text"]


@pytest.mark.asyncio
async def test_devices_list_marks_current(client, sender):
    await _register(client, "list@example.com", DEV_A)
    login_b = await _login(client, "list@example.com", DEV_B, name="Work phone")

    devices = (await client.get("/me/devices", headers=_auth(login_b["access_token"]))).json()
    assert len(devices) == 2
    by_label = {d["label"]: d for d in devices}
    assert by_label["Work phone"]["current"] is True
    assert by_label["Test laptop"]["current"] is False


@pytest.mark.asyncio
async def test_revoking_a_device_kills_its_refresh_token(client, sender):
    reg = await _register(client, "revoke@example.com", DEV_A)
    login_b = await _login(client, "revoke@example.com", DEV_B)

    devices = (await client.get("/me/devices", headers=_auth(reg["access_token"]))).json()
    other = next(d for d in devices if not d["current"])

    r = await client.post(f"/me/devices/{other['id']}/revoke", headers=_auth(reg["access_token"]))
    assert r.status_code == 204, r.text

    # The revoked device's refresh token is dead; the revoker's still works.
    dead = await client.post("/auth/refresh", json={"refresh_token": login_b["refresh_token"]})
    assert dead.status_code == 401
    alive = await client.post("/auth/refresh", json={"refresh_token": reg["refresh_token"]})
    assert alive.status_code == 200, alive.text

    # Signing in again on the revoked install re-activates it — and re-alerts.
    sender.sent.clear()
    relogin = await _login(client, "revoke@example.com", DEV_B)
    await _drain_email_tasks()
    assert len(sender.sent) == 1
    ok = await client.post("/auth/refresh", json={"refresh_token": relogin["refresh_token"]})
    assert ok.status_code == 200, ok.text


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/me", "/events/ticket"])
async def test_revoked_device_cannot_use_its_access_token(client, sender, path):
    owner = await _register(client, "access-revoke@example.com", DEV_A)
    other = await _login(client, "access-revoke@example.com", DEV_B)
    devices = (await client.get("/me/devices", headers=_auth(owner["access_token"]))).json()
    device_b = next(d for d in devices if not d["current"])
    revoke = await client.post(
        f"/me/devices/{device_b['id']}/revoke", headers=_auth(owner["access_token"])
    )
    assert revoke.status_code == 204, revoke.text

    method = client.get if path == "/me" else client.post
    refused = await method(path, headers=_auth(other["access_token"]))
    assert refused.status_code == 401, refused.text
    assert refused.json()["detail"]["code"] == "device_revoked"
    # Prepare access has no live session, so the ticket mint is the nonterminal 503.
    expected = 200 if path == "/me" else 503
    assert (await method(path, headers=_auth(owner["access_token"]))).status_code == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("device", ["missing", "foreign"])
@pytest.mark.parametrize("token_type,path", [("access", "/me"), ("sse", "/events")])
async def test_access_and_sse_refuse_missing_or_foreign_devices(
    client, sender, device, token_type, path
):
    owner = await _register(client, "device-owner@example.com", DEV_A)
    other = await _register(client, "device-other@example.com", DEV_B)
    claims = decode_token(owner["access_token"], expected_type="access")
    did = (
        str(uuid.uuid4())
        if device == "missing"
        else decode_token(other["access_token"], expected_type="access")["did"]
    )
    token = _raw_device_token(claims, token_type, did)
    refused = await client.get(
        path,
        headers=_auth(token) if token_type == "access" else {},
        params={"token": token} if token_type == "sse" else {},
    )
    assert refused.status_code == 401, refused.text
    # An SSE JWT is no stream credential at all any more: the fixed refusal.
    expected = "device_revoked" if token_type == "access" else "sse_ticket_invalid"
    assert refused.json()["detail"]["code"] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("token_type,path", [("access", "/me"), ("sse", "/events")])
async def test_malformed_device_claim_is_not_a_legacy_token(client, sender, token_type, path):
    owner = await _register(client, "malformed-claim@example.com", DEV_A)
    claims = decode_token(owner["access_token"], expected_type="access")
    token = _raw_device_token(claims, token_type, "not-a-device-uuid")
    refused = await client.get(
        path,
        headers=_auth(token) if token_type == "access" else {},
        params={"token": token} if token_type == "sse" else {},
    )
    assert refused.status_code == 401, refused.text
    if token_type == "access":
        assert refused.json()["detail"] == {"code": "invalid", "message": "invalid token"}
    else:
        assert refused.json()["detail"]["code"] == "sse_ticket_invalid"


# A ticket minted before its device was revoked: tests/test_events.py
# (test_ticket_minted_before_a_device_revocation_is_refused) — this file guards prepare.


@pytest.mark.asyncio
async def test_legacy_device_less_access_works_but_mints_no_stream_ticket(client, sender):
    owner = await _register(client, "legacy-device@example.com", DEV_A)
    claims = decode_token(owner["access_token"], expected_type="access")
    token = create_token(claims["sub"], "access", token_version=claims["tv"])
    assert (await client.get("/me", headers=_auth(token))).status_code == 200
    # No live enforced session: the nonterminal 503, never a JWT ticket.
    minted = await client.post("/events/ticket", headers=_auth(token))
    assert minted.status_code == 503, minted.text
    assert minted.json()["detail"]["code"] == "realtime_unavailable"
    legacy = create_token(claims["sub"], "sse", token_version=claims["tv"])
    refused = await client.get("/events", params={"token": legacy})
    assert refused.status_code == 401
    assert refused.json()["detail"]["code"] == "sse_ticket_invalid"


@pytest.mark.asyncio
async def test_revoking_someone_elses_device_404s(client, sender):
    await _register(client, "victim@example.com", DEV_A)
    attacker = await _register(client, "attacker@example.com", DEV_B)

    victim_devices = (
        await client.get(
            "/me/devices",
            headers=_auth((await _login(client, "victim@example.com", DEV_A))["access_token"]),
        )
    ).json()
    r = await client.post(
        f"/me/devices/{victim_devices[0]['id']}/revoke", headers=_auth(attacker["access_token"])
    )
    assert r.status_code == 404
    r2 = await client.post(
        f"/me/devices/{uuid.uuid4()}/revoke", headers=_auth(attacker["access_token"])
    )
    assert r2.status_code == 404


@pytest.mark.asyncio
async def test_logout_revokes_calling_device(client, sender):
    reg = await _register(client, "logout@example.com", DEV_A)
    r = await client.post("/auth/logout", headers=_auth(reg["access_token"]))
    assert r.status_code == 204, r.text
    dead = await client.post("/auth/refresh", json={"refresh_token": reg["refresh_token"]})
    assert dead.status_code == 401


@pytest.mark.parametrize("cut", ["logout", "device_revoke", "revoke_all"])
async def test_who_signed_an_install_out_decides_whether_it_is_unfamiliar(client, sender, cut):
    """The owner's notice still says "new sign-in" after any sign-out; only another hand
    ending the install makes the device unfamiliar to the detector."""
    reg = await _register(client, f"unfamiliar-{cut}@example.com", DEV_A)
    other = await _login(client, f"unfamiliar-{cut}@example.com", DEV_B)
    did = decode_token(reg["access_token"], expected_type="access")["did"]
    url, caller = {
        "logout": ("/auth/logout", reg),
        "device_revoke": (f"/me/devices/{did}/revoke", other),
        "revoke_all": ("/me/devices/revoke-all", other),
    }[cut]
    assert (await client.post(url, headers=_auth(caller["access_token"]))).status_code == 204
    user_id = uuid.UUID(decode_token(reg["access_token"], expected_type="access")["sub"])
    async with db.SessionLocal() as session:
        user = await session.get(User, user_id)
        found = await resolve_signin_device(
            session, user, device_id=DEV_A, identity=ClientIdentity(None, "unavailable", False)
        )
        fresh = await resolve_signin_device(
            session,
            user,
            device_id="device-CCCC-0003",
            identity=ClientIdentity(None, "unavailable", False),
        )
    assert (found.device is not None, found.is_new, found.unfamiliar) == (
        True,
        True,
        cut != "logout",
    )
    assert (fresh.is_new, fresh.unfamiliar) == (True, True)


@pytest.mark.parametrize("cut", ["device_revoke", "revoke_all", "secure"])
async def test_a_cut_after_the_installs_own_logout_makes_it_unfamiliar(client, cut):
    """Signing itself out first must not shield the install from a later cut by someone else.
    Enforce mode's cases, password reset among them, are in test_secops_hooks_auth."""
    email = f"cut-after-logout-{cut}@example.com"
    reg = await _register(client, email, DEV_A)
    other = await _login(client, email, DEV_B)
    claims = decode_token(reg["access_token"], expected_type="access")
    user_id = uuid.UUID(claims["sub"])
    assert (
        await client.post("/auth/logout", headers=_auth(reg["access_token"]))
    ).status_code == 204
    if cut == "secure":
        async with db.SessionLocal() as session:
            user = await lock_user_for_response(session, user_id)
            await secure_account_locked(
                session,
                user,
                actor=CLI_ACTOR,
                alert_id=None,
                now=datetime.datetime.now(datetime.UTC),
            )
            await session.commit()
    else:
        url = {
            "device_revoke": f"/me/devices/{claims['did']}/revoke",
            "revoke_all": "/me/devices/revoke-all",
        }[cut]
        assert (await client.post(url, headers=_auth(other["access_token"]))).status_code == 204
    async with db.SessionLocal() as session:
        user = await session.get(User, user_id)
        found = await resolve_signin_device(
            session, user, device_id=DEV_A, identity=ClientIdentity(None, "unavailable", False)
        )
    assert (found.is_new, found.unfamiliar) == (True, True)


@pytest.mark.asyncio
async def test_revoke_all_signs_out_everywhere(client, sender):
    reg = await _register(client, "all@example.com", DEV_A)
    login_b = await _login(client, "all@example.com", DEV_B)

    r = await client.post("/me/devices/revoke-all", headers=_auth(reg["access_token"]))
    assert r.status_code == 204, r.text

    # token_version bumped: every outstanding token (both devices) is dead.
    for tok in (reg, login_b):
        assert (await client.get("/me", headers=_auth(tok["access_token"]))).status_code == 401
        assert (
            await client.post("/auth/refresh", json={"refresh_token": tok["refresh_token"]})
        ).status_code == 401


@pytest.mark.asyncio
async def test_malformed_device_id_treated_as_absent(client, sender):
    """An out-of-grammar device id must not crash login or be stored — it behaves
    exactly like a header-less (unrecognised) login."""
    await _register(client, "weird@example.com", None)
    r = await client.post(
        "/auth/login",
        json={"email": "weird@example.com", "password": PASSWORD},
        headers={
            "X-Device-Id": "!! bad id with spaces, way beyond the sixty-four character maximum length !!"
        },
    )
    assert r.status_code == 200, r.text
    await _drain_email_tasks()
    assert len(sender.sent) == 1  # alerted as an unrecognised device
    devices = (await client.get("/me/devices", headers=_auth(r.json()["access_token"]))).json()
    assert [device["label"] for device in devices] == ["Unknown device"]


@pytest.mark.parametrize("action", ["login", "refresh"])
async def test_unavailable_identity_clears_previous_device_address(
    client, sender, monkeypatch, action
):
    settings = get_settings()
    monkeypatch.setattr(settings, "client_ip_mode", "direct")
    reg = await _register(client, "identity@example.com", DEV_A)
    headers = _auth(reg["access_token"])
    before = (await client.get("/me/devices", headers=headers)).json()[0]
    assert (before["last_ip"], before["ip_source"]) == ("127.0.0.1", "direct")
    monkeypatch.setattr(settings, "client_ip_mode", "unverified_proxy")
    if action == "refresh":
        response = await client.post("/auth/refresh", json={"refresh_token": reg["refresh_token"]})
        assert response.status_code == 200, response.text
    else:
        await _login(client, "identity@example.com", DEV_A)
    after = (await client.get("/me/devices", headers=headers)).json()[0]
    assert (after["last_ip"], after["ip_source"]) == (None, "unavailable")
    assert after["created_at"] == before["created_at"]
    async with db.SessionLocal() as session:
        device = await session.get(UserDevice, uuid.UUID(after["id"]))
        assert (device.last_ip, device.ip_source) == (None, "unavailable")


@pytest.mark.parametrize("mode", ["direct", "caddy", "app_platform", "unverified_proxy"])
async def test_register_login_refresh_use_one_verified_device_identity(
    client, sender, monkeypatch, mode
):
    settings = get_settings()
    monkeypatch.setattr(settings, "client_ip_mode", mode)
    monkeypatch.setattr(settings, "trusted_proxy_peers", ["127.0.0.1/32"])
    if mode == "app_platform":
        monkeypatch.setattr(settings, "client_ip_header", "x-edge-client-ip")
    from app.main import app

    monkeypatch.setattr(
        app.state, "client_proxy_peers", ProxyPeerSet(["127.0.0.1/32"]), raising=False
    )
    # Forged alternatives never override the profile's verified evidence.
    client.headers.update(
        {
            "X-Forwarded-For": "2001:0DB8:1:2::0007",
            "X-Edge-Client-Ip": "2001:db8:1:2::7",
            "Forwarded": "for=172.18.0.9",
            "X-Real-IP": "172.18.0.9",
        }
    )
    expected = {
        "direct": ("127.0.0.1", "direct"),
        "caddy": ("2001:db8:1:2::7", "caddy"),
        "app_platform": ("2001:db8:1:2::7", "app_platform"),
        "unverified_proxy": (None, "unavailable"),
    }[mode]
    reg = await _register(client, "profiles@example.com", DEV_A)
    for tokens in (reg, await _login(client, "profiles@example.com", DEV_B)):
        rows = (await client.get("/me/devices", headers=_auth(tokens["access_token"]))).json()
        current = next(row for row in rows if row["current"])
        assert (current["last_ip"], current["ip_source"]) == expected
    await _drain_email_tasks()
    line = f"IP {expected[0]}" if expected[0] else "IP unavailable"
    assert line in sender.sent[-1]["text"]
    assert "172.18.0.9" not in sender.sent[-1]["text"]
    # Mapped IPv4 uses the same canonical form in the row and sign-in alert.
    client.headers.update(
        {"X-Forwarded-For": "::ffff:203.0.113.8", "X-Edge-Client-Ip": "203.0.113.8"}
    )
    refreshed = await client.post("/auth/refresh", json={"refresh_token": reg["refresh_token"]})
    assert refreshed.status_code == 200, refreshed.text
    row = next(
        row
        for row in (await client.get("/me/devices", headers=_auth(reg["access_token"]))).json()
        if row["current"]
    )
    refresh_expected = ("203.0.113.8", mode) if mode in ("caddy", "app_platform") else expected
    assert (row["last_ip"], row["ip_source"]) == refresh_expected


async def test_non_edge_cannot_stamp_forwarded_device_identity(client, sender, monkeypatch):
    from app.main import app

    monkeypatch.setattr(get_settings(), "client_ip_mode", "caddy")
    monkeypatch.setattr(
        app.state, "client_proxy_peers", ProxyPeerSet(["192.0.2.1/32"]), raising=False
    )
    client.headers["X-Forwarded-For"] = "203.0.113.7"
    reg = await _register(client, "untrusted@example.com", DEV_A)
    for tokens in (reg, await _login(client, "untrusted@example.com", DEV_B)):
        response = await client.post(
            "/auth/refresh", json={"refresh_token": tokens["refresh_token"]}
        )
        assert response.status_code == 200, response.text
        rows = (await client.get("/me/devices", headers=_auth(tokens["access_token"]))).json()
        assert all((row["last_ip"], row["ip_source"]) == (None, "unavailable") for row in rows)


@pytest.mark.parametrize("failure", ["invalid", "expired", "revoked", "device_revoked"])
async def test_refused_refresh_never_changes_device_provenance(
    client, sender, monkeypatch, failure
):
    monkeypatch.setattr(get_settings(), "client_ip_mode", "direct")
    reg = await _register(client, "refused@example.com", DEV_A)
    payload = decode_token(reg["refresh_token"], expected_type="refresh")
    device_id = uuid.UUID(payload["did"])
    async with db.SessionLocal() as session:
        device = await session.get(UserDevice, device_id)
        if failure == "device_revoked":
            device.revoked_at = datetime.datetime.now(tz=datetime.UTC)
        if failure == "revoked":
            user = await session.get(User, device.user_id)
            user.token_version += 1
        await session.commit()
        before = (device.last_ip, device.ip_source, device.last_seen_at)
    token = reg["refresh_token"]
    if failure == "invalid":
        token += "corrupted"
    elif failure == "expired":
        token = _raw_device_token(payload | {"exp": 1}, "refresh", payload["did"])
    monkeypatch.setattr(get_settings(), "client_ip_mode", "unverified_proxy")
    response = await client.post("/auth/refresh", json={"refresh_token": token})
    assert response.status_code == 401, response.text
    if failure == "expired":
        assert response.json()["detail"]["code"] == "refresh_expired"
    async with db.SessionLocal() as session:
        device = await session.get(UserDevice, device_id)
        assert (device.last_ip, device.ip_source, device.last_seen_at) == before


@pytest.mark.parametrize("source", [None, "future-source", "unavailable"])
async def test_device_list_hides_unproven_historic_ip_and_is_owner_only(client, sender, source):
    reg = await _register(client, "historic@example.com", DEV_A)
    payload = decode_token(reg["access_token"], expected_type="access")
    async with db.SessionLocal() as session:
        device = await session.get(UserDevice, uuid.UUID(payload["did"]))
        device.last_ip = "172.18.0.9"
        device.ip_source = source
        await session.commit()
    response = await client.get("/me/devices", headers=_auth(reg["access_token"]))
    (row,) = response.json()
    assert (row["last_ip"], row["ip_source"]) == (None, "unavailable")
    # The previous response shape stays usable; provenance and software are additive.
    assert set(row) == {
        "id",
        "label",
        "platform",
        "created_at",
        "last_seen_at",
        "last_ip",
        "current",
        "ip_source",
        "os_name",
        "browser_name",
    }
    for key in ("id", "label", "created_at", "last_seen_at"):
        assert isinstance(row[key], str)
    assert row["platform"] is None
    assert row["current"] is True
    other = await _register(client, "separate@example.com", DEV_B)
    others = (await client.get("/me/devices", headers=_auth(other["access_token"]))).json()
    assert len(others) == 1 and others[0]["id"] != row["id"]
    assert "172.18.0.9" not in response.text


@pytest.mark.parametrize(
    "identity,expected",
    [
        (ClientIdentity("2001:0DB8::0007", "caddy", True), ("2001:db8::7", "caddy")),
        (
            ClientIdentity("::ffff:203.0.113.7", "app_platform", True),
            ("203.0.113.7", "app_platform"),
        ),
        (ClientIdentity("100.101.102.103", "tailnet", True), ("100.101.102.103", "tailnet")),
        (ClientIdentity("203.0.113.7", "direct", False), (None, "unavailable")),
        (ClientIdentity("not-an-ip", "direct", True), (None, "unavailable")),
        (ClientIdentity(None, "direct", True), (None, "unavailable")),
        (ClientIdentity("203.0.113.7", "unavailable", True), (None, "unavailable")),
    ],
)
async def test_resolve_and_refresh_stamp_both_fields_on_new_and_existing_rows(
    client, sender, identity, expected
):
    """Tailnet is a synthetic service vector, not a live private-ingress claim."""
    reg = await _register(client, "stamp@example.com", DEV_A)
    user_id = uuid.UUID(decode_token(reg["access_token"], expected_type="access")["sub"])
    async with db.SessionLocal() as session:
        user = await session.get(User, user_id)
        for install in (DEV_A, DEV_B):
            device, _ = await resolve_device(session, user, device_id=install, identity=identity)
            assert (device.last_ip, device.ip_source) == expected
            # Refresh must clear a stale pair as well as stamp new observations.
            device.last_ip, device.ip_source = "172.18.0.9", "direct"
            touched = await touch_device_on_refresh(session, device.id, identity=identity)
            assert (touched.last_ip, touched.ip_source) == expected


@pytest.mark.parametrize("action", ["resolve", "refresh", "new"])
@pytest.mark.parametrize(
    "identity,expected",
    [
        (ClientIdentity(None, "unavailable", False), (None, "unavailable")),
        (ClientIdentity("203.0.113.7", "direct", True), ("203.0.113.7", "direct")),
    ],
)
@pytest.mark.parametrize("user_agent", ["Mozilla Linux Firefox/130", ""])
async def test_device_stamp_always_updates_the_whole_observation(
    db_session, action, identity, expected, user_agent
):
    """Equal loaded values must still enter the UPDATE, even in a stale session."""
    user = User(email="stamp-shape@example.com", password_hash="unused", display_name="Test")
    db_session.add(user)
    await db_session.flush()
    old_seen = datetime.datetime(2025, 1, 2, tzinfo=datetime.UTC)
    if action != "new":
        device = UserDevice(
            user_id=user.id,
            client_device_id=DEV_A,
            last_ip=expected[0],
            ip_source=expected[1],
            last_seen_at=old_seen,
            label="Firefox on Linux" if user_agent else "Unknown device",
            os_name="Linux",
            browser_name="Firefox",
        )
        db_session.add(device)
        await db_session.flush()

    updates = []

    def capture_update(connection, cursor, statement, parameters, context, executemany):
        if context.isupdate and context.compiled.statement.table.name == "user_devices":
            updates.append((statement, context.compiled_parameters[0]))

    connection = await db_session.connection()
    event.listen(connection.sync_connection, "before_cursor_execute", capture_update)
    try:
        if action == "refresh":
            stamped = await touch_device_on_refresh(
                db_session, device.id, identity=identity, user_agent=user_agent
            )
        else:
            stamped, _ = await resolve_device(
                db_session, user, device_id=DEV_A, identity=identity, user_agent=user_agent
            )
        assert (stamped.last_ip, stamped.ip_source) == expected
        assert stamped.last_seen_at.replace(tzinfo=datetime.UTC) > old_seen
        await db_session.flush()
    finally:
        event.remove(connection.sync_connection, "before_cursor_execute", capture_update)

    assert len(updates) == 1
    statement, parameters = updates[0]
    assert {"last_ip", "ip_source", "last_seen_at", "os_name", "browser_name"} <= parameters.keys()
    assert (parameters["os_name"], parameters["browser_name"]) == (
        ("Linux", "Firefox") if user_agent else (None, None)
    )
    assert (parameters["last_ip"], parameters["ip_source"]) == expected
    assert "WHERE user_devices.id = " in statement


async def test_headerless_unverified_login_alert_says_unavailable(client, sender, monkeypatch):
    monkeypatch.setattr(get_settings(), "client_ip_mode", "unverified_proxy")
    await _register(client, "private-headerless@example.com", None)
    await _login(client, "private-headerless@example.com", None)
    await _drain_email_tasks()
    assert "IP unavailable" in sender.sent[-1]["text"]
    assert "127.0.0.1" not in sender.sent[-1]["text"]


def test_device_provenance_schema_is_nullable_optional_and_additive():
    from app.schemas import DeviceOut

    schema = DeviceOut.model_json_schema()
    assert "ip_source" not in schema["required"]
    source = schema["properties"]["ip_source"]
    assert source["default"] is None
    assert source["anyOf"] == [
        {"enum": ["direct", "caddy", "app_platform", "tailnet", "unavailable"], "type": "string"},
        {"type": "null"},
    ]
    old = {
        "id": str(uuid.uuid4()),
        "label": "Legacy",
        "platform": None,
        "created_at": "2026-10-01T10:00:00Z",
        "last_seen_at": "2026-10-17T10:00:00Z",
        "last_ip": "172.18.0.9",
        "current": True,
    }
    assert DeviceOut.model_validate(old).ip_source is None
    new = DeviceOut.model_validate({**old, "ip_source": "direct"})
    assert new.os_name is None and new.browser_name is None
    assert new.model_dump(mode="json", exclude={"ip_source", "os_name", "browser_name"}) == old


@pytest.fixture
async def registry_session(client):
    from app.db import get_session
    from app.main import app

    async for session in app.dependency_overrides[get_session]():
        yield session


@pytest.mark.parametrize("operation", ["revoke", "logout", "all"])
async def test_prepare_device_epoch_burn_survives_relogin(
    client, sender, registry_session, operation
):
    from sqlalchemy import select

    from app.models import User, UserDevice

    reg = await _register(client, "epoch@example.com", DEV_A)
    other = await _login(client, "epoch@example.com", DEV_B)
    claims = decode_token(other["access_token"], expected_type="access")
    did = uuid.UUID(claims["did"])

    async def read():
        registry_session.expire_all()
        return (
            await registry_session.execute(select(UserDevice).where(UserDevice.id == did))
        ).scalar_one()

    device = await read()
    assert device.auth_epoch == 0 and device.legacy_refresh_allowed is True
    url = {
        "revoke": f"/me/devices/{did}/revoke",
        "logout": "/auth/logout",
        "all": "/me/devices/revoke-all",
    }[operation]
    caller = other if operation == "logout" else reg
    assert (await client.post(url, headers=_auth(caller["access_token"]))).status_code == 204
    device = await read()
    assert device.auth_epoch == 1 and device.legacy_refresh_allowed is False
    revoked_at = device.revoked_at
    if operation == "revoke":
        assert (await client.post(url, headers=_auth(reg["access_token"]))).status_code == 204
        assert (await read()).auth_epoch == 1
    if operation == "all":
        user = await registry_session.get(User, uuid.UUID(claims["sub"]))
        assert user.token_version == 1
    relogin = await _login(client, "epoch@example.com", DEV_B)
    device = await read()
    assert device.revoked_at is None and revoked_at is not None
    assert device.auth_epoch == 1 and device.legacy_refresh_allowed is False
    for kind in ("access", "refresh"):
        assert decode_token(relogin[f"{kind}_token"], expected_type=kind)["de"] == 1
    # The re-sign-in cleared revoked_at, but the pair kept from before the sign-out is
    # signed at epoch 0 and stays dead. "all" also bumped token_version, which answers first.
    code = "revoked" if operation == "all" else "device_revoked"
    stale = await client.post("/auth/refresh", json={"refresh_token": other["refresh_token"]})
    assert stale.status_code == 401, stale.text
    assert stale.json()["detail"]["code"] == code
    stale_access = await client.get("/me", headers=_auth(other["access_token"]))
    assert stale_access.status_code == 401, stale_access.text
    if operation != "all":
        assert stale_access.json()["detail"]["code"] == "device_revoked"
        # The device refusal comes before expiry, as for a revoked row.
        expired = _raw_device_token(
            decode_token(other["refresh_token"], expected_type="refresh") | {"exp": 1},
            "refresh",
            str(did),
        )
        late = await client.post("/auth/refresh", json={"refresh_token": expired})
        assert late.json()["detail"]["code"] == "device_revoked"
    assert (await client.get("/me", headers=_auth(relogin["access_token"]))).status_code == 200
    fresh = await client.post("/auth/refresh", json={"refresh_token": relogin["refresh_token"]})
    assert fresh.status_code == 200, fresh.text


@pytest.mark.parametrize("kind", ["access", "refresh"])
async def test_prepare_device_token_without_epoch_claim_is_refused(client, sender, kind):
    """A device-bound prepare token without ``de`` is refused
    even on a never-revoked device; every prepare pair carries the claim."""
    reg = await _register(client, f"no-epoch-{kind}@example.com", DEV_A)
    claims = decode_token(reg[f"{kind}_token"], expected_type=kind)
    assert claims["de"] == 0
    claims.pop("de")
    token = _raw_device_token(claims, kind, claims["did"])
    if kind == "refresh":
        response = await client.post("/auth/refresh", json={"refresh_token": token})
    else:
        response = await client.get("/me", headers=_auth(token))
    assert response.status_code == 401, response.text
    assert response.json()["detail"]["code"] == "device_revoked"
    # The untouched pair still works: the claim, not the device, is what was refused.
    assert (await client.get("/me", headers=_auth(reg["access_token"]))).status_code == 200
    ok = await client.post("/auth/refresh", json={"refresh_token": reg["refresh_token"]})
    assert ok.status_code == 200, ok.text


async def test_bulk_burns_historical_devices_once_per_operation(client, sender, registry_session):
    from app.models import UserDevice

    reg = await _register(client, "historical@example.com", DEV_A)
    other = await _login(client, "historical@example.com", DEV_B)
    did = uuid.UUID(decode_token(other["access_token"], expected_type="access")["did"])
    assert (
        await client.post(f"/me/devices/{did}/revoke", headers=_auth(reg["access_token"]))
    ).status_code == 204
    registry_session.expire_all()
    stamp = (await registry_session.get(UserDevice, did)).revoked_at
    assert (
        await client.post("/me/devices/revoke-all", headers=_auth(reg["access_token"]))
    ).status_code == 204
    registry_session.expire_all()
    after = await registry_session.get(UserDevice, did)
    assert after.auth_epoch == 2 and after.legacy_refresh_allowed is False
    assert after.revoked_at == stamp


async def test_logout_missing_device_after_auth_preserves_204(client, sender, monkeypatch):
    from fastapi import HTTPException

    reg = await _register(client, "vanished@example.com", DEV_A)

    async def vanished(*args, **kwargs):
        raise HTTPException(404, "device not found")

    monkeypatch.setattr("app.services.sessions.revoke_device_chains", vanished)
    response = await client.post("/auth/logout", headers=_auth(reg["access_token"]))
    assert response.status_code == 204


def _raw_device_token(claims, kind, did):
    from app.config import get_settings

    settings = get_settings()
    return jwt.encode(
        claims | {"type": kind, "did": did},
        settings.jwt_secret.get_secret_value(),
        algorithm=settings.jwt_algorithm,
    )


@pytest.mark.parametrize(
    ("ua", "expected"),
    [
        ("Mozilla Windows Chrome/129 Safari/537 Edg/129", ("Windows", "Edge")),
        ("Mozilla Android Chrome/129 Safari/537", ("Android", "Chrome")),
        ("Mozilla iPhone Safari/605", ("iPhone", "Safari")),
        ("Mozilla iPad Safari/605", ("iPad", "Safari")),
        ("Mozilla Mac OS X Firefox/130", ("macOS", "Firefox")),
        ("Mozilla Linux Firefox/130", ("Linux", "Firefox")),
        ("", (None, None)),
        ("x" * 2048 + " Chrome Windows", (None, None)),
    ],
)
def test_device_software_uses_only_bounded_coarse_ua(ua, expected):
    from app.services.security_alerts import device_software

    assert device_software(ua) == expected


async def test_relogin_preserves_first_seen_and_refresh_updates_software(
    client, sender, caplog, monkeypatch
):
    marker = "raw-ua-" + uuid.uuid4().hex
    client.headers["User-Agent"] = "Mozilla Windows Chrome/129 " + marker
    reg = await _register(client, "history@example.com", DEV_A)
    headers = _auth(reg["access_token"])
    before = (await client.get("/me/devices", headers=headers)).json()[0]
    assert (before["os_name"], before["browser_name"]) == ("Windows", "Chrome")
    first_seen = datetime.datetime(2026, 10, 16, 12, tzinfo=datetime.UTC)
    activity = datetime.datetime(2026, 10, 18, 12, tzinfo=datetime.UTC)
    async with db.SessionLocal() as session:
        device = await session.get(UserDevice, uuid.UUID(before["id"]))
        device.created_at = device.last_seen_at = first_seen
        await session.commit()
    before = (await client.get("/me/devices", headers=headers)).json()[0]
    from types import SimpleNamespace

    from app.services import security_alerts

    class ObservationClock(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return activity if tz else activity.replace(tzinfo=None)

    monkeypatch.setattr(
        security_alerts, "datetime", SimpleNamespace(datetime=ObservationClock, UTC=datetime.UTC)
    )
    client.headers["User-Agent"] = "Mozilla Linux Firefox/130 " + marker
    await _login(client, "history@example.com", DEV_A, "Chrome on Windows")
    row = (await client.get("/me/devices", headers=headers)).json()[0]
    assert (row["id"], row["created_at"]) == (before["id"], before["created_at"])
    assert (row["os_name"], row["browser_name"]) == ("Linux", "Firefox")
    client.headers["User-Agent"] = "Mozilla Android Chrome/129 " + marker
    response = await client.post("/auth/refresh", json={"refresh_token": reg["refresh_token"]})
    assert response.status_code == 200
    row = (await client.get("/me/devices", headers=headers)).json()[0]
    assert row["created_at"] == before["created_at"]
    assert (
        datetime.datetime.fromisoformat(row["created_at"]).replace(tzinfo=datetime.UTC)
        == first_seen
    )
    assert (
        datetime.datetime.fromisoformat(row["last_seen_at"]).replace(tzinfo=datetime.UTC)
        == activity
    )
    assert (row["os_name"], row["browser_name"]) == ("Android", "Chrome")
    assert "user_agent" not in row
    assert "client_device_id" not in row
    await _drain_email_tasks()
    assert marker not in str(row) + str(sender.sent) + caplog.text
    async with db.SessionLocal() as session:
        from sqlalchemy import select

        from app.models.audit import AuditLog
        from app.models.schedule import Notification

        for model in (UserDevice, AuditLog, Notification):
            rows = (await session.execute(select(model))).scalars().all()
            assert marker not in str([vars(item) for item in rows])


async def test_freeform_label_is_never_software_and_reactivation_keeps_first_seen(client, sender):
    client.headers["User-Agent"] = ""
    reg = await _register(client, "history-rename@example.com", DEV_A)
    headers = _auth(reg["access_token"])
    before = (await client.get("/me/devices", headers=headers)).json()[0]
    assert (before["os_name"], before["browser_name"]) == (None, None)
    assert (
        await client.post(f"/me/devices/{before['id']}/revoke", headers=headers)
    ).status_code == 204
    login = await _login(client, "history-rename@example.com", DEV_A, "Chrome on Windows")
    row = (await client.get("/me/devices", headers=_auth(login["access_token"]))).json()[0]
    assert (row["id"], row["created_at"]) == (before["id"], before["created_at"])
    assert (row["os_name"], row["browser_name"]) == (None, None)
