# ruff: noqa: F811
"""Bulk proof is bounded, factor-sensitive and independent of sign-in."""

import json
import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app import db
from app.api.auth import _enc_totp
from app.models.audit import AuditAction, AuditLog
from app.models.user import User
from app.security import totp
from app.services import ratelimit
from tests.recent_auth_cases import (  # noqa: F401
    add_passkey,
    assertion,
    clock,
    current_request,
    egress_actor,
    mint_receipt,
    receipt_store,
)
from tests.test_twofa import _code

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def enabled_factor(egress_actor):
    secret = totp.generate_secret()
    codes = ["bulk-code-one", "bulk-code-two"]
    async with db.SessionLocal() as session:
        user = await session.get(User, egress_actor.user_id)
        user.totp_secret = await _enc_totp(secret, user.id)
        user.totp_enabled = True
        user.totp_recovery = json.dumps([totp.hash_recovery_code(c) for c in codes])
        await session.commit()
    return SimpleNamespace(
        secret=secret, code=_code(secret), recovery_code=codes[0], second=codes[1]
    )


async def test_step_up_is_not_a_login(client, egress_actor, receipt_store, clock, caplog):
    h = await mint_receipt(client, egress_actor)
    token = h["X-Step-Up-Token"]
    import base64

    assert len(base64.urlsafe_b64decode(token + "=")) == 32
    assert token not in json.dumps(receipt_store.values)
    assert egress_actor.token not in json.dumps(receipt_store.values)
    assert egress_actor.password not in caplog.text
    assert (await client.get("/me", headers=egress_actor.headers)).status_code == 200
    async with db.SessionLocal() as session:
        rows = list(
            await session.scalars(
                select(AuditLog).where(AuditLog.action == AuditAction.recent_auth)
            )
        )
        assert len(rows) == 1
        assert rows[0].reason == "Action recorded."
        assert rows[0].resource is None
        assert rows[0].format_version == 1
        grant = json.loads(next(iter(receipt_store.receipts.values())))
        assert grant["audit_id"] == str(rows[0].id)
        assert grant["binding"]["session_ref"] not in rows[0].reason
    r = await client.post(
        "/auth/step-up",
        headers=egress_actor.headers,
        json={
            "family_id": egress_actor.family_id,
            "purpose": "bulk_egress",
            "current_password": egress_actor.password,
        },
    )
    assert set(r.json()) == {"step_up_token", "expires_at"}
    assert "no-store" in r.headers["cache-control"]
    from datetime import datetime

    assert datetime.fromisoformat(
        r.json()["expires_at"].replace("Z", "+00:00")
    ) == clock.now + timedelta(seconds=300)


@pytest.mark.parametrize("field", ["current_password", "totp_code", "missing"])
async def test_failed_proof_keeps_session(
    client, egress_actor, receipt_store, enabled_factor, memory_auth_policy, field
):
    body = {
        "family_id": egress_actor.family_id,
        "purpose": "bulk_egress",
        "current_password": egress_actor.password,
        "totp_code": enabled_factor.code,
    }
    if field == "missing":
        body.pop("totp_code")
    else:
        body[field] = "wrong-proof"
    r = await client.post("/auth/step-up", headers=egress_actor.headers, json=body)
    assert r.status_code == 400
    assert r.json()["detail"]["code"] == "reauth_failed"
    assert not receipt_store.receipts
    failures = memory_auth_policy.failures.get(
        ratelimit.auth_account_key(
            (await client.get("/me", headers=egress_actor.headers)).json()["email"]
        )
    )
    assert (failures is None) if field == "missing" else failures["count"] == 1
    assert (await client.get("/me", headers=egress_actor.headers)).status_code == 200


@pytest.mark.parametrize("seconds,valid", [(0, True), (299, True), (300, False)])
async def test_receipt_absolute_expiry(client, egress_actor, receipt_store, clock, seconds, valid):
    from app.services.recent_auth import require_recent_auth

    h = await mint_receipt(client, egress_actor)
    before = dict(receipt_store.deadlines)
    clock.advance(seconds)
    async with db.SessionLocal() as session:
        current, request = await current_request(session, egress_actor)
        if valid:
            for _ in range(2):
                await require_recent_auth(
                    receipt_store,
                    current,
                    request,
                    uuid.UUID(egress_actor.family_id),
                    token=h["X-Step-Up-Token"],
                )
            assert receipt_store.deadlines == before
        else:
            with pytest.raises(HTTPException) as e:
                await require_recent_auth(
                    receipt_store,
                    current,
                    request,
                    uuid.UUID(egress_actor.family_id),
                    token=h["X-Step-Up-Token"],
                )
            assert e.value.status_code == 428


@pytest.mark.parametrize(
    "case",
    ["missing", "malformed", "family", "user", "session", "device", "epoch", "purpose", "corrupt"],
)
async def test_receipt_scope(client, egress_actor, receipt_store, case):

    from app.services.recent_auth import recent_auth_required, require_recent_auth

    h = await mint_receipt(client, egress_actor)
    token, fid = h["X-Step-Up-Token"], uuid.UUID(egress_actor.family_id)
    async with db.SessionLocal() as session:
        current, request = await current_request(session, egress_actor)
        if case == "missing":
            token = None
        if case == "malformed":
            token = "bad"
        if case == "family":
            fid = uuid.uuid4()
        if case == "user":
            current.user_id = uuid.uuid4()
        if case == "epoch":
            current.token_version += 1
        if case == "device":
            current.device_id = uuid.uuid4()
        if case == "session":
            _, request = await current_request(
                session, egress_actor, {"Authorization": "Bearer another-token"}
            )
        if case in {"purpose", "corrupt"}:
            k = next(iter(receipt_store.receipts))
            value = json.loads(receipt_store.values[k])
            value["purpose"] = "mutation"
            receipt_store.values[k] = "bad-json" if case == "corrupt" else json.dumps(value)
        with pytest.raises(HTTPException) as e:
            await require_recent_auth(receipt_store, current, request, fid, token=token)
        assert e.value.detail == recent_auth_required().detail


async def _passkey_assertion(client, actor, credential, purpose, *, count):
    begun = await client.post(
        "/auth/step-up/passkey/begin",
        headers=actor.headers,
        json={"purpose": purpose, "family_id": actor.family_id},
    )
    assert begun.status_code == 200, begun.text
    return begun.json()["handle"], assertion(credential, begun.json()["options"], count=count)


async def _passkey_receipt(client, actor, credential, *, count):
    handle, proof = await _passkey_assertion(client, actor, credential, "bulk_egress", count=count)
    r = await client.post(
        "/auth/step-up",
        headers=actor.headers,
        json={
            "purpose": "bulk_egress",
            "family_id": actor.family_id,
            "passkey_handle": handle,
            "credential": proof,
        },
    )
    assert r.status_code == 200, r.text
    return {**actor.headers, "X-Step-Up-Token": r.json()["step_up_token"]}


def _with_session(actor, enabled):
    """The 2FA enable ended every session: the actor goes on with its fresh pair."""
    from dataclasses import replace

    token = enabled.json()["session"]["access_token"]
    return replace(actor, headers={**actor.headers, "Authorization": "Bearer " + token})


@pytest.mark.parametrize(
    "mutation",
    [
        "password_hash",
        "token_version",
        "totp_setup",
        "totp_enable",
        "totp_disable",
        "totp_secret_replaced",
        "recovery_set_replaced",
        "recovery_code_consumed",
        "passkey_added",
        "passkey_deleted",
        "all_passkeys_revoked",
    ],
)
async def test_receipt_refused_after_credential_or_factor_change(
    client, egress_actor, receipt_store, mutation
):
    from app.security.locks import acquire_family_crypto_lock
    from app.services.api_key import lock_credential_user
    from app.services.passkeys import revoke_all_passkeys
    from app.services.recent_auth import recheck_receipt_binding, require_recent_auth

    secret = totp.generate_secret()
    cred = await add_passkey(egress_actor)
    if mutation in {"totp_enable", "totp_disable"}:
        r = await client.post("/auth/2fa/setup", headers=egress_actor.headers)
        secret = r.json()["secret"]
        if mutation == "totp_disable":
            enabled = await client.post(
                "/auth/2fa/enable",
                headers=egress_actor.headers,
                json={"current_password": egress_actor.password, "code": _code(secret)},
            )
            assert enabled.status_code == 200, enabled.text
            egress_actor = _with_session(egress_actor, enabled)
    if mutation == "recovery_code_consumed":
        async with db.SessionLocal() as session:
            user = await session.get(User, egress_actor.user_id)
            user.totp_recovery = json.dumps([totp.hash_recovery_code("to-be-consumed")])
            await session.commit()
    if mutation == "totp_disable":
        h = await mint_receipt(client, egress_actor, totp_code=_code(secret))
    else:
        # A passkey-only account steps up with its passkey.
        h = await _passkey_receipt(client, egress_actor, cred, count=1)
    async with db.SessionLocal() as session:
        current, request = await current_request(session, egress_actor)
        grant = await require_recent_auth(
            receipt_store,
            current,
            request,
            uuid.UUID(egress_actor.family_id),
            token=h["X-Step-Up-Token"],
        )
    if mutation == "totp_setup":
        assert (
            await client.post("/auth/2fa/setup", headers=egress_actor.headers)
        ).status_code == 200
        # Setup writes only a pending secret; the enabled factor, and so the
        # receipt's credential binding, is unchanged until enable promotes it.
        async with db.SessionLocal() as session:
            current, request = await current_request(session, egress_actor)
            await acquire_family_crypto_lock(
                session, uuid.UUID(egress_actor.family_id), blocking=True
            )
            await lock_credential_user(session, egress_actor.user_id)
            await recheck_receipt_binding(session, current, request, grant)
        return
    elif mutation == "totp_enable":
        enabled = await client.post(
            "/auth/2fa/enable",
            headers=egress_actor.headers,
            json={"current_password": egress_actor.password, "code": _code(secret)},
        )
        assert enabled.status_code == 200, enabled.text
        egress_actor = _with_session(egress_actor, enabled)
    elif mutation == "totp_disable":
        assert (
            await client.post(
                "/auth/2fa/disable", headers=egress_actor.headers, json={"code": _code(secret)}
            )
        ).status_code == 204
    elif mutation == "passkey_added":
        await add_passkey(egress_actor)
    elif mutation == "passkey_deleted":
        handle, proof = await _passkey_assertion(client, egress_actor, cred, "reauth", count=2)
        assert (
            await client.request(
                "DELETE",
                f"/auth/passkeys/{cred.id}",
                headers=egress_actor.headers,
                json={
                    "current_password": egress_actor.password,
                    "passkey_handle": handle,
                    "passkey_assertion": proof,
                },
            )
        ).status_code == 204
    else:
        async with db.SessionLocal() as session:
            user = await lock_credential_user(session, egress_actor.user_id)
            if mutation == "password_hash":
                from app.security.passwords import hash_password_async

                user.password_hash = await hash_password_async(
                    "replacement correct horse battery staple"
                )
                user.token_version += 1
            if mutation == "token_version":
                user.token_version += 1
            if mutation == "totp_secret_replaced":
                user.totp_secret = await _enc_totp(secret, user.id)
            if mutation == "recovery_set_replaced":
                user.totp_recovery = json.dumps([totp.hash_recovery_code("replacement")])
            if mutation == "recovery_code_consumed":
                user.totp_recovery = "[]"
            if mutation == "all_passkeys_revoked":
                await revoke_all_passkeys(session, user.id)
            await session.commit()
    if mutation in {"password_hash", "token_version"}:
        from dataclasses import replace

        from app.models.device import UserDevice
        from app.security.tokens import TokenBindings, create_token

        assert (await client.get("/me", headers=egress_actor.headers)).status_code == 401
        async with db.SessionLocal() as session:
            user = await session.get(User, egress_actor.user_id)
            device = await session.get(UserDevice, egress_actor.device_id)
            replacement = create_token(
                str(user.id),
                "access",
                token_version=user.token_version,
                bindings=TokenBindings(
                    device_id=egress_actor.device_id, device_epoch=device.auth_epoch
                ),
            )
        egress_actor = replace(egress_actor, headers={"Authorization": "Bearer " + replacement})
        assert (await client.get("/me", headers=egress_actor.headers)).status_code == 200
    before = dict(receipt_store.deadlines)
    async with db.SessionLocal() as session:
        current, request = await current_request(session, egress_actor)
        await acquire_family_crypto_lock(session, uuid.UUID(egress_actor.family_id), blocking=True)
        await lock_credential_user(session, egress_actor.user_id)
        with pytest.raises(HTTPException) as e:
            await recheck_receipt_binding(session, current, request, grant)
        assert e.value.status_code == 428
    # The HTTP adapter must perform the same recheck before opening any boundary.
    response = await client.get(
        f"/families/{egress_actor.family_id}/archive",
        headers={**h, **egress_actor.headers},
    )
    assert response.status_code == 428
    assert "content-disposition" not in response.headers
    assert receipt_store.deadlines == before


async def test_recovery_proof_binds_post_consumption_state(
    client, egress_actor, receipt_store, enabled_factor
):
    from app.services.recent_auth import recheck_receipt_binding, require_recent_auth

    h = await mint_receipt(client, egress_actor, totp_code=enabled_factor.recovery_code)
    async with db.SessionLocal() as session:
        current, request = await current_request(session, egress_actor)
        grant = await require_recent_auth(
            receipt_store,
            current,
            request,
            uuid.UUID(egress_actor.family_id),
            token=h["X-Step-Up-Token"],
        )
        await recheck_receipt_binding(session, current, request, grant)
    r = await client.post(
        "/me/api-tokens",
        headers=egress_actor.headers,
        json={
            "name": "test",
            "current_password": egress_actor.password,
            "totp_code": enabled_factor.second,
        },
    )
    assert r.status_code == 201, r.text
    async with db.SessionLocal() as session:
        current, request = await current_request(session, egress_actor)
        with pytest.raises(HTTPException) as e:
            await recheck_receipt_binding(session, current, request, grant)
        assert e.value.status_code == 428


@pytest.mark.parametrize(
    "case",
    [
        "success",
        "uv",
        "origin",
        "rp",
        "challenge",
        "replay",
        "deleted",
        "added",
        "expired",
        "malformed",
        "login",
    ],
)
async def test_dedicated_passkey_proof(client, egress_actor, receipt_store, clock, case):
    cred = await add_passkey(egress_actor)
    r = await client.post(
        "/auth/step-up/passkey/begin",
        headers=egress_actor.headers,
        json={"purpose": "bulk_egress", "family_id": egress_actor.family_id},
    )
    assert r.status_code == 200, r.text
    begin = r.json()
    assert begin["options"]["userVerification"] == "required"
    assert not receipt_store.receipts
    kwargs = (
        {"uv": False}
        if case == "uv"
        else ({case: "wrong"} if case in {"origin", "rp", "challenge"} else {})
    )
    payload = {
        "purpose": "bulk_egress",
        "family_id": egress_actor.family_id,
        "passkey_handle": begin["handle"],
        "credential": assertion(cred, begin["options"], **kwargs),
    }
    if case == "expired":
        clock.advance(300)
    if case == "malformed":
        payload["passkey_handle"] = "bad"
    if case == "login":
        login = await client.post("/auth/passkeys/login/begin", json={})
        payload["passkey_handle"] = login.json()["handle"]
    if case == "added":
        await add_passkey(egress_actor)
    if case == "deleted":
        from app.models.passkey import WebauthnCredential

        async with db.SessionLocal() as session:
            await session.delete(await session.get(WebauthnCredential, cred.id))
            await session.commit()
    r = await client.post("/auth/step-up", headers=egress_actor.headers, json=payload)
    assert r.status_code == (200 if case in {"success", "replay"} else 400), r.text
    if case in {"success", "replay"}:
        again = await client.post("/auth/step-up", headers=egress_actor.headers, json=payload)
        assert again.status_code == 400
    assert (await client.get("/me", headers=egress_actor.headers)).status_code == 200


async def test_fingerprint_ignores_passkey_usage_and_display_metadata(client, egress_actor):
    from app.models.passkey import WebauthnCredential
    from app.services.recent_auth import credential_fingerprint, credential_fingerprint_for

    cred = await add_passkey(egress_actor)
    async with db.SessionLocal() as session:
        user = await session.get(User, egress_actor.user_id)
        user.totp_recovery = '["two","one"]'
        credential = await session.get(WebauthnCredential, cred.id)
        before = await credential_fingerprint(session, user)
        credential.sign_count = 9
        credential.name = "Other name"
        from datetime import UTC, datetime

        credential.last_used_at = datetime.now(UTC)
        user.totp_recovery = '["one","two"]'
        assert await credential_fingerprint(session, user) == before
        credential.public_key += b"changed"
        assert await credential_fingerprint(session, user) != before
        user.totp_recovery = "{}"
        with pytest.raises(HTTPException):
            credential_fingerprint_for(user, [credential])


async def test_receipt_never_substitutes_for_pat_proof(client, egress_actor, receipt_store):
    headers = await mint_receipt(client, egress_actor)
    r = await client.post("/me/api-tokens", headers=headers, json={"name": "No local proof"})
    assert r.status_code in {400, 422}
    assert (await client.get("/me/api-tokens", headers=egress_actor.headers)).json() == []


@pytest.mark.parametrize(
    "fields,expected_status",
    [
        ({"purpose": "mutation"}, 422),
        ({"current_password": "x", "passkey_handle": "x", "credential": {}}, 422),
        ({"current_password": None, "passkey_handle": "x"}, 422),
        ({"unknown": "secret-sentinel"}, 422),
        ({"current_password": "secret-sentinel" * 100}, 422),
        (
            {
                "current_password": None,
                "passkey_handle": "x",
                "credential": {"id": "secret-sentinel" * 6000},
            },
            413,
        ),
    ],
)
async def test_invalid_proof_request_is_safe_422(
    client, egress_actor, receipt_store, fields, expected_status
):
    r = await client.post(
        "/auth/step-up",
        headers=egress_actor.headers,
        json={
            "purpose": "bulk_egress",
            "family_id": egress_actor.family_id,
            "current_password": egress_actor.password,
            **fields,
        },
    )
    assert r.status_code == expected_status, r.text
    if expected_status == 413:
        assert r.json()["detail"]["code"] == "payload_too_large"
    assert "secret-sentinel" not in r.text
    assert not receipt_store.values


async def test_recovery_lost_store_reply_is_consumed_without_receipt(
    client, egress_actor, receipt_store, enabled_factor, monkeypatch
):
    from unittest.mock import AsyncMock

    monkeypatch.setattr(receipt_store, "set", AsyncMock(side_effect=ConnectionError))
    payload = {
        "purpose": "bulk_egress",
        "family_id": egress_actor.family_id,
        "current_password": egress_actor.password,
        "totp_code": enabled_factor.recovery_code,
    }
    r = await client.post("/auth/step-up", headers=egress_actor.headers, json=payload)
    assert r.status_code == 503 and r.headers["Retry-After"] == "5"
    assert "new recovery code" in r.json()["detail"]["message"]
    assert not receipt_store.receipts
    again = await client.post("/auth/step-up", headers=egress_actor.headers, json=payload)
    assert again.status_code == 400
    assert (await client.get("/me", headers=egress_actor.headers)).status_code == 200


@pytest.mark.parametrize("instant", ["2026-10-25T00:59:59+00:00", "2026-03-29T00:59:59+00:00"])
async def test_receipt_elapsed_time_across_dst_and_kathmandu(
    client, egress_actor, receipt_store, clock, instant
):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from app.services.recent_auth import require_recent_auth

    clock.now = datetime.fromisoformat(instant)
    headers = await mint_receipt(client, egress_actor)
    deadline = next(iter(receipt_store.deadlines.values()))
    assert deadline - clock.now == timedelta(seconds=300)
    assert (
        deadline.astimezone(ZoneInfo("Asia/Kathmandu")).timestamp() - clock.now.timestamp() == 300
    )
    clock.advance(300)
    async with db.SessionLocal() as session:
        current, request = await current_request(session, egress_actor)
        with pytest.raises(HTTPException) as e:
            await require_recent_auth(
                receipt_store,
                current,
                request,
                uuid.UUID(egress_actor.family_id),
                token=headers["X-Step-Up-Token"],
            )
        assert e.value.status_code == 428


async def test_different_valid_access_and_refresh_do_not_transfer_proof(
    client, egress_actor, receipt_store
):
    from dataclasses import replace

    # Distinct valid bearer nonces on the same signed device, without overriding issuer claims.
    from app.security.tokens import TokenBindings, create_token
    from app.services.recent_auth import require_recent_auth

    initial = create_token(
        str(egress_actor.user_id),
        "access",
        token_version=0,
        bindings=TokenBindings(device_id=egress_actor.device_id, device_epoch=0),
        nonce="initial-valid-bearer",
    )
    egress_actor = replace(egress_actor, headers={"Authorization": "Bearer " + initial})
    headers = await mint_receipt(client, egress_actor)
    claims = {"token_version": 0, "nonce": "different-valid-bearer"}
    bindings = TokenBindings(device_id=egress_actor.device_id, device_epoch=0)
    other = create_token(str(egress_actor.user_id), "access", bindings=bindings, **claims)
    refresh = create_token(str(egress_actor.user_id), "refresh", bindings=bindings, **claims)
    r = await client.post("/auth/refresh", json={"refresh_token": refresh})
    assert r.status_code == 200, r.text
    assert "step_up_token" not in r.text
    for bearer in (other, r.json()["access_token"]):
        assert (
            await client.get("/me", headers={"Authorization": "Bearer " + bearer})
        ).status_code == 200
        async with db.SessionLocal() as session:
            actor = replace(egress_actor, headers={"Authorization": "Bearer " + bearer})
            current, request = await current_request(session, actor)
            with pytest.raises(HTTPException) as e:
                await require_recent_auth(
                    receipt_store,
                    current,
                    request,
                    uuid.UUID(actor.family_id),
                    token=headers["X-Step-Up-Token"],
                )
            assert e.value.status_code == 428


async def test_legacy_no_device_receipt_and_retired_device(client, egress_actor, receipt_store):
    from dataclasses import replace

    from app.models.device import UserDevice
    from app.security.tokens import create_token
    from app.services.recent_auth import recheck_receipt_binding, require_recent_auth

    legacy = replace(
        egress_actor,
        device_id=None,
        headers={
            "Authorization": "Bearer "
            + create_token(str(egress_actor.user_id), "access", token_version=0)
        },
    )
    h = await mint_receipt(client, legacy)
    async with db.SessionLocal() as session:
        current, request = await current_request(session, legacy)
        grant = await require_recent_auth(
            receipt_store, current, request, uuid.UUID(legacy.family_id), token=h["X-Step-Up-Token"]
        )
        await recheck_receipt_binding(session, current, request, grant)
    h = await mint_receipt(client, egress_actor)
    async with db.SessionLocal() as session:
        current, request = await current_request(session, egress_actor)
        grant = await require_recent_auth(
            receipt_store,
            current,
            request,
            uuid.UUID(egress_actor.family_id),
            token=h["X-Step-Up-Token"],
        )
        device = await session.get(UserDevice, egress_actor.device_id)
        await session.delete(device)
        await session.commit()
        with pytest.raises(HTTPException) as e:
            await recheck_receipt_binding(session, current, request, grant)
        assert e.value.status_code == 428


async def test_passkey_missing_factor_preserves_ceremony_then_bad_factor_consumes_once(
    client, egress_actor, receipt_store, enabled_factor, memory_auth_policy
):
    cred = await add_passkey(egress_actor)
    body = {"purpose": "bulk_egress", "family_id": egress_actor.family_id}
    begin = await client.post(
        "/auth/step-up/passkey/begin", headers=egress_actor.headers, json=body
    )
    assert begin.status_code == 200
    b = begin.json()
    payload = {**body, "passkey_handle": b["handle"], "credential": assertion(cred, b["options"])}
    before = dict(receipt_store.values)
    missing = await client.post("/auth/step-up", headers=egress_actor.headers, json=payload)
    assert missing.status_code == 400
    assert receipt_store.values == before
    assert not memory_auth_policy.failures
    wrong = await client.post(
        "/auth/step-up",
        headers=egress_actor.headers,
        json={**payload, "totp_code": "invalid-factor"},
    )
    assert wrong.status_code == 400
    assert not receipt_store.values
    assert [f["count"] for f in memory_auth_policy.failures.values()] == [1]


async def test_passkey_other_session_cannot_consume_owner_ceremony(
    client, egress_actor, receipt_store
):
    from app.security.tokens import create_token

    cred = await add_passkey(egress_actor)
    body = {"purpose": "bulk_egress", "family_id": egress_actor.family_id}
    begin = await client.post(
        "/auth/step-up/passkey/begin", headers=egress_actor.headers, json=body
    )
    b = begin.json()
    payload = {**body, "passkey_handle": b["handle"], "credential": assertion(cred, b["options"])}
    other = {
        "Authorization": "Bearer "
        + create_token(str(egress_actor.user_id), "access", token_version=0, nonce="other-tab")
    }
    before = dict(receipt_store.values)
    r = await client.post("/auth/step-up", headers=other, json=payload)
    assert r.status_code == 400
    assert receipt_store.values == before
    own = await client.post("/auth/step-up", headers=egress_actor.headers, json=payload)
    assert own.status_code == 200, own.text


async def test_foreign_passkey_does_not_prove_this_user(client, egress_actor, receipt_store):
    from tests.recent_auth_cases import actor_for

    foreign = await actor_for(client)
    credential = await add_passkey(foreign)
    body = {"purpose": "bulk_egress", "family_id": egress_actor.family_id}
    begin = await client.post(
        "/auth/step-up/passkey/begin", headers=egress_actor.headers, json=body
    )
    b = begin.json()
    r = await client.post(
        "/auth/step-up",
        headers=egress_actor.headers,
        json={
            **body,
            "passkey_handle": b["handle"],
            "credential": assertion(credential, b["options"]),
        },
    )
    assert r.status_code == 400
    assert not receipt_store.receipts


async def test_success_does_not_reset_failures_and_recovery_is_single_use(
    client, egress_actor, receipt_store, enabled_factor, memory_auth_policy
):
    payload = {
        "purpose": "bulk_egress",
        "family_id": egress_actor.family_id,
        "current_password": egress_actor.password,
        "totp_code": enabled_factor.recovery_code,
    }
    wrong = await client.post(
        "/auth/step-up",
        headers=egress_actor.headers,
        json={**payload, "current_password": "wrong-primary"},
    )
    assert wrong.status_code == 400
    good = await client.post("/auth/step-up", headers=egress_actor.headers, json=payload)
    assert good.status_code == 200
    assert [f["count"] for f in memory_auth_policy.failures.values()] == [1]
    reused = await client.post("/auth/step-up", headers=egress_actor.headers, json=payload)
    assert reused.status_code == 400
    assert [f["count"] for f in memory_auth_policy.failures.values()] == [2]


@pytest.mark.parametrize("operation", ["close", "claim-grant"])
async def test_bulk_receipt_never_substitutes_for_request_local_mutation_proof(
    client, egress_actor, receipt_store, operation, monkeypatch
):
    from app.deps import get_redis
    from app.main import app
    from app.services import recent_auth
    from tests.erasure_helpers import committed_rows
    from tests.test_auth_step_up import MemoryRedis

    headers = await mint_receipt(client, egress_actor)
    if operation == "claim-grant":
        person = await client.post(
            f"/families/{egress_actor.family_id}/members",
            headers=egress_actor.headers,
            json={"display_name": "Managed adult", "birth_year": 1990},
        )
        assert person.status_code == 201, person.text
        path = f"/families/{egress_actor.family_id}/members/{person.json()['id']}/claim-grants"
        body = {"claimant_user_id": str(uuid.uuid4()), "current_password": None}
        # The claim limiter has its own real decision site and isolated test store;
        # the previously issued egress receipt remains in the receipt store below.
        store = MemoryRedis()
        monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: store)
    else:
        path, body = "/auth/close-account", {"confirm": True}
    before = await committed_rows()
    if operation == "claim-grant":
        # A claim grant is also a share: a download receipt is the wrong purpose for its sharing
        # proof, and with that proof satisfied the request's own password is still required.
        crossed = await client.post(path, headers=headers, json=body)
        assert crossed.status_code == 428, crossed.text
        assert crossed.json()["detail"]["purpose"] == "sharing"
    refused = await client.post(
        path, headers=egress_actor.headers if operation == "claim-grant" else headers, json=body
    )
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"].startswith("password_required")
    assert await committed_rows() == before
    assert (await client.get("/me", headers=egress_actor.headers)).status_code == 200
    # Rejecting the mutation leaves the independent download authority usable.
    async with db.SessionLocal() as session:
        current, request = await current_request(session, egress_actor)
        await recent_auth.require_recent_auth(
            receipt_store,
            current,
            request,
            uuid.UUID(egress_actor.family_id),
            token=headers["X-Step-Up-Token"],
        )
