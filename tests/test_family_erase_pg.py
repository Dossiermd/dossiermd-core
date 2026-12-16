"""Family erasure and sign-in must serialize recovery-code consumption on PostgreSQL."""

from __future__ import annotations

import asyncio
import json
import uuid

import pytest
from sqlalchemy import text

from app import db, deps
from app.api import auth, family_erase
from app.config import get_settings
from app.main import app
from app.models.user import User
from app.security import totp
from app.services.api_key import lock_credential_user
from tests.test_creator_access_pg import WAIT_S, _blocked, _tasks
from tests.test_devices import PASSWORD
from tests.test_viewer_permissions import _auth, _ctx

pytestmark = [pytest.mark.pg, pytest.mark.asyncio]


@pytest.mark.parametrize("same_code", [False, True], ids=["different-codes", "same-code"])
async def test_family_erase_serializes_recovery_codes_with_signin(
    pg_client, monkeypatch, tmp_path, same_code
):
    email = f"erase-credential-pg-{uuid.uuid4().hex}@example.com"
    token, family_id, _ = await _ctx(pg_client, email)
    user_id = uuid.UUID((await pg_client.get("/me", headers=_auth(token))).json()["id"])
    recovery = totp.generate_recovery_codes(2)
    hashes = [totp.hash_recovery_code(code) for code in recovery]
    async with db.SessionLocal() as session:
        user = await session.get(User, user_id)
        user.totp_enabled = True
        user.totp_secret = await auth._enc_totp(totp.generate_secret(), user_id)
        user.totp_recovery = json.dumps(hashes)
        await session.commit()
    monkeypatch.setattr(get_settings(), "erasure_ledger_dir", str(tmp_path / "ledger"))
    # pg_client injects the explicit memory admission policy; no Redis I/O or bypass.
    app.dependency_overrides[deps.get_redis] = lambda: None
    app.dependency_overrides[deps.get_redis_degraded] = lambda: False
    signin = await pg_client.post("/auth/login", json={"email": email, "password": PASSWORD})
    assert signin.status_code == 200, signin.text
    challenge = signin.json()["challenge"]

    held, release, attempted = asyncio.Event(), asyncio.Event(), asyncio.Event()
    holder, waiter = {}, {}

    async def pause_after_refresh(session):
        holder["pid"] = await session.scalar(text("SELECT pg_backend_pid()"))
        held.set()
        await asyncio.wait_for(release.wait(), WAIT_S)

    async def hold_unlocked_refresh(session, current):
        result = await deps.refresh_current_user(session, current)
        await pause_after_refresh(session)
        return result

    async def hold_locked_refresh(session, target, **kwargs):
        result = await lock_credential_user(session, target, **kwargs)
        await pause_after_refresh(session)
        return result

    async def watch_signin_lock(session, target, **kwargs):
        waiter["pid"] = await session.scalar(text("SELECT pg_backend_pid()"))
        attempted.set()
        return await lock_credential_user(session, target, **kwargs)

    # Keep this ordering regression executable against both the old unlocked
    # refresh and the corrected canonical credential lock. Both wrappers call
    # the real production operation before pausing; neither manufactures a lock.
    monkeypatch.setattr(family_erase, "refresh_current_user", hold_unlocked_refresh, raising=False)
    monkeypatch.setattr(family_erase, "lock_credential_user", hold_locked_refresh, raising=False)
    monkeypatch.setattr(auth, "lock_credential_user", watch_signin_lock)
    async with _tasks(
        pg_client.post(
            f"/families/{family_id}/erase",
            headers=_auth(token),
            json={"password": PASSWORD, "confirm": "DELETE", "totp_code": recovery[0]},
        )
    ) as erasure:
        try:
            await asyncio.wait_for(held.wait(), WAIT_S)
            async with _tasks(
                pg_client.post(
                    "/auth/2fa/verify",
                    json={"challenge": challenge, "code": recovery[0 if same_code else 1]},
                )
            ) as verification:
                try:
                    await asyncio.wait_for(attempted.wait(), WAIT_S)
                    await _blocked(
                        erasure + verification,
                        waiter["pid"],
                        holder["pid"],
                        require_advisory=False,
                    )
                finally:
                    release.set()
                erased, verified = await asyncio.wait_for(
                    asyncio.gather(erasure[0], verification[0]), WAIT_S
                )
        finally:
            release.set()
    assert erased.status_code == 202, erased.text
    # Invalid factor proofs are local 400s, never a session-ending 401.
    assert verified.status_code == (400 if same_code else 200), verified.text
    if same_code:
        assert verified.json()["detail"] == "invalid code"
    async with db.SessionLocal() as session:
        user = await session.get(User, user_id)
        assert user.is_active and user.token_version == 0
        remaining = json.loads(user.totp_recovery)
        assert remaining == ([hashes[1]] if same_code else [])
    profile = await pg_client.get("/me", headers=_auth(token))
    assert profile.status_code == 200, profile.text
    assert profile.json()["units"][0]["id"] != family_id
