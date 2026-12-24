# ruff: noqa: F811
"""Exact proof-route admission, with real Redis evidence kept separate from fakes."""

import asyncio
import json
import uuid
from unittest.mock import AsyncMock

import pytest

from app.deps import get_redis
from app.main import app
from app.services import ratelimit
from tests.recent_auth_cases import (  # noqa: F401
    add_passkey,
    assertion,
    clock,
    egress_actor,
    mint_receipt,
    receipt_store,
)
from tests.session_cases import forget_used_codes, issue_access

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("proof", ["passkey", "password"])
async def test_proof_database_failure_is_not_a_credential_failure(
    client, egress_actor, receipt_store, memory_auth_policy, monkeypatch, proof
):
    from httpx import ASGITransport, AsyncClient
    from sqlalchemy.exc import OperationalError
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.api import auth, opaque_auth
    from app.models.passkey import WebauthnCredential

    payload = {"purpose": "bulk_egress", "family_id": egress_actor.family_id}
    failure = OperationalError("SELECT secret-sql", {"secret-param": "secret-value"}, OSError())
    if proof == "passkey":
        cred = await add_passkey(egress_actor)
        begin = await client.post(
            "/auth/step-up/passkey/begin", headers=egress_actor.headers, json=payload
        )
        assert begin.status_code == 200, begin.text
        payload.update(
            passkey_handle=begin.json()["handle"],
            credential=assertion(cred, begin.json()["options"]),
        )
        scalar = AsyncSession.scalar

        async def unavailable(session, statement, *args, **kwargs):
            if statement.column_descriptions[0].get("entity") is WebauthnCredential:
                raise failure
            return await scalar(session, statement, *args, **kwargs)

        monkeypatch.setattr(AsyncSession, "scalar", unavailable)
    else:
        payload |= {"opaque_ceremony_id": "a" * 43, "opaque_ke3": "a" * 43}
        monkeypatch.setattr(opaque_auth, "check_credential_proof", AsyncMock(side_effect=failure))

    finish = AsyncMock(wraps=auth.auth_finish)
    monkeypatch.setattr(auth, "auth_finish", finish)
    before = dict(memory_auth_policy.failures)
    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    ) as outage_client:
        r = await outage_client.post("/auth/step-up", headers=egress_actor.headers, json=payload)
    assert r.status_code == 503, r.text
    assert r.json()["detail"]["code"] == "security_store_unavailable"
    assert r.headers["Retry-After"] == "5"
    assert "no-store" in r.headers["Cache-Control"]
    assert "secret-" not in r.text
    assert memory_auth_policy.failures == before
    assert all(call.kwargs["outcome"] != "failed" for call in finish.await_args_list)
    assert not receipt_store.receipts


@pytest.mark.parametrize("credential_id", [{}, []])
async def test_passkey_proof_rejects_malformed_credential_id(
    client, egress_actor, receipt_store, credential_id
):
    cred = await add_passkey(egress_actor)
    begin = await client.post(
        "/auth/step-up/passkey/begin",
        headers=egress_actor.headers,
        json={"purpose": "bulk_egress", "family_id": egress_actor.family_id},
    )
    assert begin.status_code == 200, begin.text
    credential = assertion(cred, begin.json()["options"])
    credential["id"] = credential_id
    r = await client.post(
        "/auth/step-up",
        headers=egress_actor.headers,
        json={
            "purpose": "bulk_egress",
            "family_id": egress_actor.family_id,
            "passkey_handle": begin.json()["handle"],
            "credential": credential,
        },
    )
    assert r.status_code == 400, r.text
    assert r.json()["detail"]["code"] == "reauth_failed"
    assert not receipt_store.receipts


@pytest.mark.security_foundation
@pytest.mark.parametrize("case", ["members", "binary", "repeated_credential"])
async def test_passkey_step_up_checks_original_json_pairs(
    client, egress_actor, receipt_store, monkeypatch, case
):
    from unittest.mock import Mock

    from app.services import passkeys

    credential = await add_passkey(egress_actor)
    begin = await client.post(
        "/auth/step-up/passkey/begin",
        headers=egress_actor.headers,
        json={"purpose": "bulk_egress", "family_id": egress_actor.family_id},
    )
    assert begin.status_code == 200, begin.text
    proof = begin.json()
    assertion_json = json.dumps(assertion(credential, proof["options"]))
    payload = json.dumps(
        {
            "purpose": "bulk_egress",
            "family_id": egress_actor.family_id,
            "passkey_handle": proof["handle"],
        }
    )[:-1]
    if case == "repeated_credential":
        payload += ',"credential":{"response":{"signature":"eA="}},'
        expected_status, expected_code = 400, "reauth_failed"
    else:
        prefix = '"extra":0,' * 65 if case == "members" else '"rawId":"' + "a" * 21847 + '",'
        assertion_json = "{" + prefix + assertion_json[1:]
        payload += ","
        expected_status, expected_code = 413, "payload_too_large"
    payload += '"credential":' + assertion_json + "}"
    verifier = Mock(wraps=passkeys.verify_authentication_response)
    monkeypatch.setattr(passkeys, "verify_authentication_response", verifier)
    response = await client.post(
        "/auth/step-up",
        headers={**egress_actor.headers, "Content-Type": "application/json"},
        content=payload,
    )
    assert response.status_code == expected_status, response.text
    assert response.json()["detail"]["code"] == expected_code
    verifier.assert_not_called()
    assert not receipt_store.receipts
    assert any(key.startswith("recent-auth:v1:passkey:") for key in receipt_store.values)


@pytest.mark.security_foundation
async def test_passkey_step_up_work_slot_refuses_before_verifier(
    client, egress_actor, receipt_store, memory_auth_policy, monkeypatch
):
    from unittest.mock import Mock

    from app import db
    from app.api.auth import _enc_totp
    from app.models.passkey import WebauthnCredential
    from app.models.user import User
    from app.security import totp
    from app.services import passkeys

    credential = await add_passkey(egress_actor)
    recovery = "step-up-capacity-recovery"
    recovery_hash = totp.hash_recovery_code(recovery)
    async with db.SessionLocal() as session:
        user = await session.get(User, egress_actor.user_id)
        user.totp_secret = await _enc_totp(totp.generate_secret(), user.id)
        user.totp_enabled = True
        user.totp_recovery = json.dumps([recovery_hash])
        await session.commit()
    begin = await client.post(
        "/auth/step-up/passkey/begin",
        headers=egress_actor.headers,
        json={"purpose": "bulk_egress", "family_id": egress_actor.family_id},
    )
    assert begin.status_code == 200, begin.text
    proof = begin.json()
    verifier = Mock(wraps=passkeys.verify_authentication_response)
    monkeypatch.setattr(passkeys, "verify_authentication_response", verifier)
    before = dict(memory_auth_policy.failures)
    async with ratelimit.auth_work_slot("bulk_step_up"):
        async with ratelimit.auth_work_slot("bulk_step_up"):
            response = await client.post(
                "/auth/step-up",
                headers=egress_actor.headers,
                json={
                    "purpose": "bulk_egress",
                    "family_id": egress_actor.family_id,
                    "passkey_handle": proof["handle"],
                    "credential": assertion(credential, proof["options"]),
                    "totp_code": recovery,
                },
            )
    assert response.status_code == 503, response.text
    assert response.json()["detail"]["code"] == "resource_busy"
    assert response.headers["Retry-After"] == "1"
    verifier.assert_not_called()
    assert memory_auth_policy.failures == before
    assert not receipt_store.receipts
    async with db.SessionLocal() as session:
        assert json.loads((await session.get(User, egress_actor.user_id)).totp_recovery) == [
            recovery_hash
        ]
        assert (await session.get(WebauthnCredential, credential.id)).sign_count == 0


@pytest.mark.parametrize("endpoint", ["/auth/step-up", "/auth/step-up/passkey/begin"])
async def test_proof_admission_precedes_work(
    client, egress_actor, receipt_store, monkeypatch, endpoint
):
    from app.api import auth, opaque_auth

    denied = AsyncMock(side_effect=ratelimit.security_store_unavailable())
    monkeypatch.setattr(auth, "admit_authenticated", denied)
    password = AsyncMock(side_effect=AssertionError("password work before admission"))
    monkeypatch.setattr(opaque_auth, "check_credential_proof", password)
    r = await client.post(
        endpoint,
        headers=egress_actor.headers,
        json={
            "purpose": "bulk_egress",
            "family_id": egress_actor.family_id,
            **(
                {"opaque_ceremony_id": "a" * 43, "opaque_ke3": "a" * 43}
                if endpoint.endswith("step-up")
                else {}
            ),
        },
    )
    assert r.status_code == 503 and r.headers["Retry-After"] == "5"
    password.assert_not_awaited()
    assert not receipt_store.values


@pytest.mark.parametrize("endpoint", ["/auth/step-up", "/auth/step-up/passkey/begin"])
@pytest.mark.parametrize("dimension,cap", [("session", 10), ("user", 30)])
async def test_proof_budgets(
    client, egress_actor, receipt_store, memory_auth_policy, endpoint, dimension, cap
):
    headers = egress_actor.headers
    for i in range(cap + 1):
        if dimension == "user" and i % 8 == 0:  # a new session before its own cap of 10
            headers = {"Authorization": "Bearer " + await issue_access(egress_actor.user_id)}
        r = await client.post(
            endpoint,
            headers=headers,
            json={
                "purpose": "bulk_egress",
                "family_id": egress_actor.family_id,
                **(
                    {"current_password": egress_actor.password}
                    if endpoint.endswith("step-up")
                    else {}
                ),
            },
        )
        assert r.status_code == (200 if i < cap else 429), r.text
    assert len(receipt_store.values) == cap


@pytest.mark.parametrize("method", ["get", "set"])
@pytest.mark.parametrize("failure", ["error", "stall", "malformed"])
async def test_receipt_store_failure_is_retryable(
    client, egress_actor, receipt_store, monkeypatch, method, failure
):
    from fastapi import HTTPException

    from app import db
    from app.services.recent_auth import _RECEIPT, require_recent_auth
    from tests.recent_auth_cases import current_request

    h = await mint_receipt(client, egress_actor)
    monkeypatch.setattr(ratelimit, "_REDIS_TIMEOUT_S", 0.01)

    working = getattr(receipt_store, method)

    async def broken(key, *args, **kwargs):
        if not key.startswith(_RECEIPT):  # the password proof has its own keys and tests
            return await working(key, *args, **kwargs)
        if failure == "stall":
            await asyncio.Event().wait()
        if failure == "malformed":
            return "bad-json" if method == "get" else None
        raise RuntimeError("sentinel storage error")

    monkeypatch.setattr(receipt_store, method, broken)
    if method == "set":
        r = await client.post(
            "/auth/step-up",
            headers=egress_actor.headers,
            json={
                "purpose": "bulk_egress",
                "family_id": egress_actor.family_id,
                "current_password": egress_actor.password,
            },
        )
        assert r.status_code == 503, r.text
        assert r.headers["Retry-After"] == "5"
    else:
        async with db.SessionLocal() as session:
            current, request = await current_request(session, egress_actor)
            with pytest.raises(HTTPException) as e:
                await require_recent_auth(
                    receipt_store,
                    current,
                    request,
                    uuid.UUID(egress_actor.family_id),
                    token=h["X-Step-Up-Token"],
                )
            assert e.value.status_code == (428 if failure == "malformed" else 503)


@pytest.fixture
async def real_recent_auth_redis(real_auth_redis):
    app.dependency_overrides[get_redis] = lambda: real_auth_redis
    return real_auth_redis


@pytest.mark.foundation_redis
@pytest.mark.security_foundation
@pytest.mark.pg_race
@pytest.mark.parametrize(
    "endpoint,branch,dimension,cap",
    [
        pytest.param("/auth/step-up", "password", "session", 10, id="password-session"),
        pytest.param("/auth/step-up", "password", "user", 30, id="password-user"),
        pytest.param("/auth/step-up", "passkey", "session", 10, id="passkey-session"),
        pytest.param("/auth/step-up", "passkey", "user", 30, id="passkey-user"),
        pytest.param("/auth/step-up/passkey/begin", "begin", "session", 10, id="begin-session"),
        pytest.param("/auth/step-up/passkey/begin", "begin", "user", 30, id="begin-user"),
    ],
)
async def test_real_redis_bulk_proof_enforcement(
    pg_client, pg_race, real_recent_auth_redis, monkeypatch, endpoint, branch, dimension, cap
):
    from app import db
    from app.api.auth import _enc_totp
    from app.models.user import User
    from app.security import totp
    from tests.recent_auth_cases import actor_for
    from tests.test_twofa import _code

    actor = await actor_for(pg_client)
    if branch == "password" and dimension == "user":
        await assert_real_bulk_failure_tiers(pg_client, actor, real_recent_auth_redis)
        actor = await actor_for(pg_client)
    cred = await add_passkey(actor)
    secret = totp.generate_secret()
    async with db.SessionLocal() as session:
        user = await session.get(User, actor.user_id)
        user.totp_enabled = True
        user.totp_secret = await _enc_totp(secret, user.id)
        await session.commit()
    headers = actor.headers
    for i in range(cap + 1):
        if dimension == "user" and i % 8 == 0:
            headers = {"Authorization": "Bearer " + await issue_access(actor.user_id)}
        await forget_used_codes()
        payload = {"purpose": "bulk_egress", "family_id": actor.family_id}
        if branch == "password":
            payload.update(current_password=actor.password, totp_code=_code(secret))
        elif branch == "passkey":
            if i < cap:
                b = await pg_client.post(
                    "/auth/step-up/passkey/begin", headers=headers, json=payload
                )
                assert b.status_code == 200, b.text
                bdata = b.json()
            # At the cap admission must refuse before looking at even a used handle.
            payload.update(
                passkey_handle=bdata["handle"],
                credential=assertion(cred, bdata["options"], count=i + 1),
                totp_code=_code(secret),
            )
        r = await pg_client.post(endpoint, headers=headers, json=payload)
        assert r.status_code == (200 if i < cap else 429), r.text
        if i == cap:
            assert int(r.headers["Retry-After"]) > 0
            assert "step_up_token" not in r.json()
    assert (await pg_client.get("/me", headers=actor.headers)).status_code == 200


@pytest.mark.foundation_redis
@pytest.mark.security_foundation
@pytest.mark.pg_race
async def test_real_redis_passkey_compare_delete_is_single_use(
    pg_client, pg_race, real_recent_auth_redis
):
    from tests.recent_auth_cases import actor_for

    actor = await actor_for(pg_client)
    cred = await add_passkey(actor)
    payload = {"purpose": "bulk_egress", "family_id": actor.family_id}
    begin = await pg_client.post("/auth/step-up/passkey/begin", headers=actor.headers, json=payload)
    b = begin.json()
    proof = {**payload, "passkey_handle": b["handle"], "credential": assertion(cred, b["options"])}
    replies = await asyncio.gather(
        *(pg_client.post("/auth/step-up", headers=actor.headers, json=proof) for _ in range(2))
    )
    assert sorted(r.status_code for r in replies) == [200, 400]


async def test_step_up_contract_is_typed_and_secret_repr_is_hidden():
    from datetime import UTC, datetime

    from app.schemas.recent_auth import StepUpOut, StepUpRequest

    schema = app.openapi()
    for path in ("/auth/step-up", "/auth/step-up/passkey/begin"):
        op = schema["paths"][path]["post"]
        for code in ("200", "400", "428", "429", "503", "422"):
            assert op["responses"][code]["description"]
        assert op["responses"]["400"]["content"]["application/json"]["schema"]["$ref"].endswith(
            "ReauthFailedResponse"
        )
    sentinel = "secret-must-not-appear"
    assert sentinel not in repr(StepUpOut(step_up_token=sentinel, expires_at=datetime.now(UTC)))
    assert sentinel not in repr(
        StepUpRequest(
            purpose="bulk_egress",
            family_id=uuid.uuid4(),
            current_password=sentinel,
            totp_code=sentinel,
        )
    )


@pytest.mark.parametrize("reply", [False, None, "1", -1])
async def test_malformed_ceremony_claim_reply_fails_closed(
    client, egress_actor, receipt_store, monkeypatch, reply
):
    credential = await add_passkey(egress_actor)
    body = {"purpose": "bulk_egress", "family_id": egress_actor.family_id}
    begin = await client.post(
        "/auth/step-up/passkey/begin", headers=egress_actor.headers, json=body
    )
    b = begin.json()
    monkeypatch.setattr(receipt_store, "eval", AsyncMock(return_value=reply))
    r = await client.post(
        "/auth/step-up",
        headers=egress_actor.headers,
        json={
            **body,
            "passkey_handle": b["handle"],
            "credential": assertion(credential, b["options"]),
        },
    )
    assert r.status_code == 503, r.text
    assert r.headers["Retry-After"] == "5"
    assert not receipt_store.receipts


@pytest.mark.foundation_redis
@pytest.mark.security_foundation
async def test_real_redis_ceremony_claim_checks_absolute_expiry(real_recent_auth_redis):
    import json

    from app.services.passkeys import _STEP_UP_CONSUME

    redis = real_recent_auth_redis
    seconds, micros = await redis.time()
    key = "recent-auth:v1:passkey:" + uuid.uuid4().hex
    raw = json.dumps({"expires_at_ms": seconds * 1000 + micros // 1000 - 1})
    assert await redis.set(key, raw, nx=True, ex=300)
    # Physical TTL remains; the compare/delete primitive must enforce absolute expiry.
    assert await redis.eval(_STEP_UP_CONSUME, 1, key, raw) == 0
    assert await redis.get(key) is None


async def assert_real_bulk_failure_tiers(client, actor, redis):
    from app import db
    from app.models.user import User

    async with db.SessionLocal() as session:
        user = await session.get(User, actor.user_id)
        account = ratelimit.auth_account_key(user.email)
    failure_key = f"auth:v1:fail:{account}"
    payload = {"purpose": "bulk_egress", "family_id": actor.family_id}
    for previous, delay in ((4, 2), (9, 10), (19, 30)):
        await redis.hset(failure_key, mapping={"failures": previous, "ready_at_ms": 0})
        await redis.pexpire(failure_key, 60000)
        wrong = await client.post(
            "/auth/step-up",
            headers=actor.headers,
            json={**payload, "current_password": "wrong-primary"},
        )
        assert wrong.status_code == 400
        ready = await redis.hget(failure_key, "ready_at_ms")
        ttl = await redis.pttl(failure_key)
        denied = await client.post(
            "/auth/step-up",
            headers=actor.headers,
            json={**payload, "current_password": actor.password},
        )
        assert denied.status_code == 429
        assert int(denied.headers["Retry-After"]) == delay
        assert await redis.hget(failure_key, "ready_at_ms") == ready
        assert 0 < await redis.pttl(failure_key) <= ttl
    assert (await client.get("/me", headers=actor.headers)).status_code == 200


@pytest.mark.foundation_redis
@pytest.mark.pg_race
@pytest.mark.security_foundation
@pytest.mark.parametrize(
    "case",
    [
        "json",
        "fhir",
        "archive",
        "wrapped",
        "backup",
        "measurement_csv",
        "prepare_archive",
        "prepare_backup",
        "download_archive",
        "download_backup",
    ],
)
async def test_recent_auth_review_rows_have_executed_regressions(
    pg_client, pg_race, real_recent_auth_redis, monkeypatch, request, case
):
    from pathlib import Path

    from scripts.route_policy import OperationKey
    from tests.recent_auth_cases import actor_for
    from tests.route_policy_evidence import AdmissionEvidence, regression_node
    from tests.test_recent_auth_compatibility import target

    evidence = AdmissionEvidence()
    evidence.install(monkeypatch)
    node = regression_node.set(request.node.nodeid)
    try:
        actor = await actor_for(pg_client)
        # Password KDF and passkey verification have distinct work controls, so the proof
        # route is driven through both. The password proof comes first: once the passkey is
        # the account's only factor, a password step-up is refused.
        await mint_receipt(pg_client, actor)
        credential = await add_passkey(actor)
        payload = {"purpose": "bulk_egress", "family_id": actor.family_id}
        begin = await pg_client.post(
            "/auth/step-up/passkey/begin", headers=actor.headers, json=payload
        )
        assert begin.status_code == 200, begin.text
        passkey = await pg_client.post(
            "/auth/step-up",
            headers=actor.headers,
            json={
                **payload,
                "passkey_handle": begin.json()["handle"],
                "credential": assertion(credential, begin.json()["options"]),
            },
        )
        assert passkey.status_code == 200, passkey.text
        # The passkey receipt is minted for the account's current factors.
        headers = {**actor.headers, "X-Step-Up-Token": passkey.json()["step_up_token"]}
        method, path, extra, body = await target(pg_client, actor, headers, case)
        no_proof = {k: v for k, v in headers.items() if k != "X-Step-Up-Token"}
        response = await pg_client.request(
            method,
            path,
            headers={**no_proof, **extra},
            **({"json": body} if body is not None else {}),
        )
        assert response.status_code == 428, response.text
        proof_operation = OperationKey("POST", "/auth/step-up")
        observed = {
            (control, operation)
            for service, control, operation in evidence.observations[request.node.nodeid]
            if service == "api"
        }
        review = json.loads(Path("tests/snapshots/route-policy-review.json").read_text())
        proof_row = next(
            row
            for row in review["operations"]
            if row["key"] == {"method": "POST", "path": "/auth/step-up"}
        )
        assert proof_row["limiter_ids"]
        # Only this exact request's real Redis/KDF observations count; no manual record().
        assert {
            "auth.bulk_step_up.account",
            "auth.bulk_step_up.session",
            "auth.bulk_step_up.user",
            "auth.work.process",
            "bulk.passkey.state",
            "kdf.family",
            "kdf.process",
        } <= set(proof_row["limiter_ids"])
        for limiter in proof_row["limiter_ids"]:
            assert (limiter, proof_operation) in observed
        if case == "measurement_csv":
            assert (
                "measurements.csv",
                OperationKey("GET", "/families/{family_id}/measurements/export.csv"),
            ) in observed
        elif not case.startswith("download_"):
            suffix = (
                "exports"
                if case.startswith("prepare_")
                else "export"
                if case in {"json", "fhir"}
                else "archive"
                if case == "wrapped"
                else case
            )
            assert (
                "data.export.user",
                OperationKey(method.upper(), "/families/{family_id}/" + suffix),
            ) in observed
        assert not evidence.violations
    finally:
        regression_node.reset(node)
