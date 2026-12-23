"""Account-state sentinels shared by real backup/export round trips."""

import json
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import select

import app.db as db
from app.api.auth import _enc_totp
from app.models.device import UserDevice
from app.models.user import User
from app.security import totp

SECURITY_KEYS = (
    "user_devices",
    "os_name",
    "browser_name",
    "totp_recovery_generation",
    "totp_recovery_acknowledged_at",
    "totp_recovery",
    "totp_secret",
    "last_ip",
    "ip_source",
)
SAVED_AT = datetime(2026, 10, 18, 12, tzinfo=UTC)


async def seed_account_security(client, token):
    headers = {"Authorization": f"Bearer {token}"}
    user_id = UUID((await client.get("/me", headers=headers)).json()["id"])
    generation = uuid4()
    os_name, browser = "OS-" + uuid4().hex[:24], "Browser-" + uuid4().hex[:24]
    address = "2001:db8:" + uuid4().hex[:4] + "::7"
    secret = totp.generate_secret()
    code = totp.generate_recovery_codes(1)[0]
    hashed = totp.hash_recovery_code(code)
    async with db.SessionLocal() as session:
        user = await session.get(User, user_id)
        user.totp_enabled = True
        user.totp_secret = await _enc_totp(secret, user.id)
        user.totp_recovery = json.dumps([hashed])
        user.totp_recovery_generation = generation
        user.totp_recovery_acknowledged_at = SAVED_AT
        session.add(
            UserDevice(
                user_id=user.id,
                client_device_id="artifact-excluded-install",
                label="Test",
                last_seen_at=SAVED_AT,
                last_ip=address,
                ip_source="caddy",
                os_name=os_name,
                browser_name=browser,
            )
        )
        await session.commit()
        wrapped_secret = user.totp_secret
    devices = await client.get("/me/devices", headers=headers)
    assert devices.status_code == 200
    assert any(
        row["os_name"] == os_name and row["browser_name"] == browser and row["last_ip"] == address
        for row in devices.json()
    )
    status = await client.get("/auth/2fa/status", headers=headers)
    assert status.json() == {
        "enabled": True,
        "recovery_acknowledged": True,
        "recovery_codes_remaining": 1,
        "has_passkey": False,
    }
    return (
        user_id,
        generation,
        (
            os_name,
            browser,
            address,
            str(generation),
            SAVED_AT.isoformat(),
            secret,
            wrapped_secret,
            code,
            hashed,
        ),
    )


def assert_no_account_state(payloads, sentinels):
    assert payloads
    for payload in payloads:
        for marker in sentinels:
            assert marker not in payload
        for key in SECURITY_KEYS:
            assert f'"{key}"' not in payload


async def assert_account_preserved(user_id, generation):
    async with db.SessionLocal() as session:
        user = (await session.execute(select(User).where(User.id == user_id))).scalar_one()
        assert user.totp_recovery_generation == generation
        assert user.totp_recovery_acknowledged_at.replace(tzinfo=UTC) == SAVED_AT
