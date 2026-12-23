"""Authenticated admission must complete before locks, KDF and mutation."""

import json
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from sqlalchemy import select

import app.db as db
from app.api import auth
from app.models.user import User
from app.security.tokens import decode_token
from app.services import ratelimit as limits
from scripts.limiter_policy import limiter_registry
from tests.archive_helpers import archive_manifest
from tests.test_devices import PASSWORD, _auth, _register
from tests.test_twofa import _code

pytestmark = pytest.mark.asyncio


def _session_key(access):
    claims = decode_token(access, expected_type="access")
    return limits.auth_key(
        "access-session", f"{claims['sub']}:{claims.get('tv', 0)}:{claims['did']}"
    )


async def test_reauth_store_wait_precedes_credential_lock(client, monkeypatch):
    reg = await _register(client, "reauth-lock@example.com")
    from tests.test_auth_admission_routes import _password_work_spies

    spies = _password_work_spies(monkeypatch)
    lock = AsyncMock(side_effect=AssertionError("lock entered before admission"))
    monkeypatch.setattr(auth, "lock_credential_user", lock)
    monkeypatch.setattr(
        auth, "auth_admit", AsyncMock(side_effect=limits.security_store_unavailable())
    )
    r = await client.post(
        "/auth/change-password",
        headers=_auth(reg["access_token"]),
        json={"current_password": PASSWORD, "new_password": PASSWORD + " new"},
    )
    assert r.status_code == 503, r.text
    assert r.headers["Retry-After"] == "5"
    lock.assert_not_awaited()
    for spy in spies:
        spy.assert_not_called()


@pytest.mark.parametrize(
    "target",
    [
        "password",
        "email",
        "pat",
        "passkey",
        "delete",
        "disable",
        "enable",
        "leave",
        "erase",
        "close",
        "reissue",
    ],
)
@pytest.mark.parametrize("proof_kind", ["password", "factor", "missing"])
async def test_mutation_proofs_are_read_only_and_paced(
    client, memory_auth_policy, target, proof_kind
):
    reg = await _register(client, "proof-consumer@example.com")
    h = _auth(reg["access_token"])
    me = (await client.get("/me", headers=h)).json()
    fid = me["units"][0]["id"]
    setup = await client.post("/auth/2fa/setup", headers=h, json={"current_password": PASSWORD})
    secret = setup.json()["secret"]
    enabled = await client.post(
        "/auth/2fa/enable", headers=h, json={"current_password": PASSWORD, "code": _code(secret)}
    )
    assert enabled.status_code == 200, enabled.text
    h = _auth(enabled.json()["session"]["access_token"])  # the enable ended the old pair
    password = "wrong" if proof_kind == "password" else PASSWORD
    code = None if proof_kind == "missing" else "not-a-recovery-code"
    if proof_kind == "password":
        code = _code(secret)
    # The legacy password change requires only the password. Preserve that contract.
    if target == "password" and proof_kind != "password":
        return
    if (target == "disable" and proof_kind != "factor") or (
        target == "enable" and proof_kind == "missing"
    ):
        return
    routes = {
        "password": (
            "POST",
            "/auth/change-password",
            {"current_password": password, "new_password": PASSWORD + " new"},
        ),
        "email": (
            "POST",
            "/auth/change-email",
            {"current_password": password, "new_email": "other@example.com", "totp_code": code},
        ),
        "pat": (
            "POST",
            "/me/api-tokens",
            {"name": "Test", "current_password": password, "totp_code": code},
        ),
        "passkey": (
            "POST",
            "/auth/passkeys/register/begin",
            {"current_password": password, "totp_code": code},
        ),
        "delete": (
            "DELETE",
            "/auth/passkeys/00000000-0000-0000-0000-000000000001",
            {"current_password": password, "totp_code": code},
        ),
        "enable": ("POST", "/auth/2fa/enable", {"current_password": password, "code": code or ""}),
        "disable": ("POST", "/auth/2fa/disable", {"current_password": password, "code": code}),
        "leave": (
            "POST",
            f"/families/{fid}/leave",
            {"password": password, "totp_code": code, "stays": "everything"},
        ),
        "erase": (
            "POST",
            f"/families/{fid}/erase",
            {"confirm": "DELETE", "password": password, "totp_code": code},
        ),
        "close": (
            "POST",
            "/auth/close-account",
            {"confirm": True, "password": password, "totp_code": code},
        ),
        "reissue": (
            "POST",
            f"/units/{fid}/recovery-phrase",
            {"password": password, "totp_code": code},
        ),
    }
    method, path, body = routes[target]
    before = None
    async with db.SessionLocal() as session:
        user = (await session.execute(select(User))).scalar_one()
        before = (user.password_hash, user.token_version, user.totp_recovery)
    r = await client.request(method, path, headers=h, json=body)
    assert r.status_code == 400, r.text
    account = limits.auth_account_key("proof-consumer@example.com")
    if proof_kind == "missing":
        assert account not in memory_auth_policy.failures
    else:
        assert memory_auth_policy.failures[account]["count"] == 1
    async with db.SessionLocal() as session:
        user = (await session.execute(select(User))).scalar_one()
        assert (user.password_hash, user.token_version, user.totp_recovery) == before


async def test_reauth_finish_loss_preserves_recovery_and_pat(client, monkeypatch):
    from tests.test_auth_step_up import _pat_factor

    reg = await _register(client, "reauth-finish@example.com")
    h = _auth(reg["access_token"])
    _, code = await _pat_factor(client, h)
    monkeypatch.setattr(auth, "auth_finish", AsyncMock(return_value=False))
    r = await client.post(
        "/me/api-tokens",
        headers=h,
        json={"name": "Test", "current_password": PASSWORD, "totp_code": code},
    )
    assert r.status_code == 503, r.text
    async with db.SessionLocal() as session:
        user = (await session.execute(select(User))).scalar_one()
        assert auth.totp_lib.hash_recovery_code(code) in json.loads(user.totp_recovery)
    assert (await client.get("/me/api-tokens", headers=h)).json() == []


async def test_enrollment_starts_are_five_per_hour(client, memory_auth_policy):
    reg = await _register(client, "enrollment-starts@example.com")
    h = _auth(reg["access_token"])
    for _ in range(5):
        r = await client.post("/auth/2fa/setup", headers=h, json={"current_password": PASSWORD})
        assert r.status_code == 200, r.text
    r = await client.post("/auth/2fa/setup", headers=h, json={"current_password": PASSWORD})
    assert r.status_code == 429, r.text
    assert r.headers["Retry-After"] == "3600"


@pytest.mark.parametrize("ceremony", ["missing", "malformed", "cancelled"])
async def test_five_malformed_enrollment_completions_do_not_block_status(
    client, monkeypatch, memory_auth_policy, ceremony
):
    import asyncio

    from app.deps import get_redis
    from app.main import app
    from app.services import passkeys
    from tests.test_auth_step_up import MemoryRedis

    store = MemoryRedis()
    app.dependency_overrides[get_redis] = lambda: store
    reg = await _register(client, "enrollment-malformed@example.com")
    headers = _auth(reg["access_token"])
    if ceremony == "malformed":
        response = await client.post(
            "/auth/passkeys/register/begin",
            headers=headers,
            json={"current_password": PASSWORD},
        )
        assert response.status_code == 200, response.text
    if ceremony == "cancelled":
        monkeypatch.setattr(store, "get", AsyncMock(side_effect=asyncio.CancelledError))
    for _ in range(5):
        if ceremony == "cancelled":
            # Exercise cancellation at the service boundary; HTTP middleware converts
            # an artificial inner CancelledError into a no-response server error.
            async with db.SessionLocal() as session:
                user = (await session.execute(select(User))).scalar_one()
                async with limits.auth_store_transaction() as deadline:
                    reservation = limits.require_auth_admission(
                        await limits.auth_admit(
                            store,
                            purpose="passkey_enroll",
                            identity=limits.ClientIdentity(None, "unavailable", False),
                            account_key=limits.auth_account_key(user.email),
                            session_key=_session_key(reg["access_token"]),
                        )
                    )
                with pytest.raises(asyncio.CancelledError):
                    await passkeys.complete_registration(
                        session,
                        store,
                        user,
                        "{}",
                        "Passkey",
                        reservation=reservation,
                        admission_deadline=deadline,
                    )
            continue
        response = await client.post(
            "/auth/passkeys/register/complete", headers=headers, json={"credential": {}}
        )
        assert response.status_code == 400, response.text
    response = await client.get("/auth/2fa/status", headers=headers)
    assert response.status_code == 200, response.text
    assert not memory_auth_policy.failures


@pytest.mark.parametrize("cancelled", [False, True])
async def test_enrollment_cleanup_uses_existing_deadline(client, monkeypatch, cancelled):
    import asyncio

    from app.deps import get_redis
    from app.main import app
    from tests.test_auth_step_up import MemoryRedis

    store = MemoryRedis()
    app.dependency_overrides[get_redis] = lambda: store
    reg = await _register(client, "enrollment-cleanup@example.com")
    headers = _auth(reg["access_token"])
    assert (
        await client.post(
            "/auth/passkeys/register/begin",
            headers=headers,
            json={"current_password": PASSWORD},
        )
    ).status_code == 200
    monkeypatch.setattr(limits, "_REDIS_TIMEOUT_S", 0.08)
    original = auth.auth_admit
    phase_started = None
    cleanup_started = asyncio.Event()

    async def near_deadline(*args, **kwargs):
        nonlocal phase_started
        phase_started = asyncio.get_running_loop().time()
        result = await original(*args, **kwargs)
        await asyncio.sleep(0.05)
        return result

    async def stalled_finish(*args, **kwargs):
        cleanup_started.set()
        await asyncio.Future()

    def interrupted_verifier(*args, **kwargs):
        raise asyncio.CancelledError

    monkeypatch.setattr(auth, "auth_admit", near_deadline)
    monkeypatch.setattr(limits, "auth_finish", stalled_finish)
    if cancelled:
        # Owner metadata is read before admission; cancel after a lease exists.
        monkeypatch.setattr(
            "app.services.passkeys.verify_registration_response", interrupted_verifier
        )
    response = await client.post(
        "/auth/passkeys/register/complete", headers=headers, json={"credential": {}}
    )
    assert cleanup_started.is_set()
    assert response.status_code == 503, response.text
    assert response.headers["Retry-After"] == "5"
    elapsed = asyncio.get_running_loop().time() - phase_started
    assert elapsed < 0.12, f"80 ms store phase overran: {elapsed:.3f}s"


@pytest.mark.parametrize("refusal", ["session", "user", "store", "degraded"])
async def test_missing_closure_password_is_admitted_before_membership_scan(
    client, monkeypatch, memory_auth_policy, refusal
):
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.deps import get_redis_degraded
    from app.main import app

    reg = await _register(client, "closure-admission@example.com", device=None)
    headers = _auth(reg["access_token"])
    original = AsyncSession.scalars

    async def no_membership_scan(session, statement, *args, **kwargs):
        assert "memberships" not in str(statement), "membership scan ran before admission"
        return await original(session, statement, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "scalars", no_membership_scan)
    if refusal in {"session", "user"}:
        identity = (
            _session_key(reg["access_token"])
            if refusal == "session"
            else limits.auth_account_key("closure-admission@example.com")
        )
        key = f"auth:v1:{refusal}:account_close:{identity}"
        memory_auth_policy.counters[key] = (10 if refusal == "session" else 30, 60000)
    elif refusal == "store":
        monkeypatch.setattr(
            limits, "_auth_eval", AsyncMock(side_effect=limits.security_store_unavailable())
        )
    else:
        app.dependency_overrides[get_redis_degraded] = lambda: True
    response = await client.post("/auth/close-account", headers=headers, json={"confirm": True})
    assert response.status_code == (429 if refusal in {"session", "user"} else 503), response.text
    assert int(response.headers["Retry-After"]) > 0


async def test_missing_closure_password_charges_once_without_leaking_reservations(
    client, memory_auth_policy
):
    reg = await _register(client, "closure-missing@example.com", device=None)
    headers = _auth(reg["access_token"])
    for _ in range(10):
        response = await client.post("/auth/close-account", headers=headers, json={"confirm": True})
        assert response.status_code == 400, response.text
        assert "password_required" in response.text
    response = await client.post("/auth/close-account", headers=headers, json={"confirm": True})
    assert response.status_code == 429, response.text
    assert not memory_auth_policy.failures
    response = await client.get("/auth/2fa/status", headers=headers)
    assert response.status_code == 200, response.text


async def _exercise_mutation_operation(client, monkeypatch, target, redis=None, policy=None):
    import secrets
    import uuid

    if target == "claim":
        # The link is checked before the re-auth; this exercises the re-auth budget behind it.
        from app.services import family_claim

        async def _live(*_args, **_kwargs):
            return None

        monkeypatch.setattr(family_claim, "require_live_link", _live)

    from app.config import get_settings
    from app.deps import get_redis
    from app.main import app

    if redis is not None:
        app.dependency_overrides[get_redis] = lambda: redis
    else:
        from tests.test_auth_step_up import MemoryRedis

        store = MemoryRedis()
        app.dependency_overrides[get_redis] = lambda: store
    monkeypatch.setattr(get_settings(), "client_ip_mode", "direct")
    monkeypatch.setattr(get_settings(), "email_verification", False)
    # IPv6 source chosen as two valid hextets; never a fake unavailable bucket.
    monkeypatch.setattr(
        client._transport,
        "client",
        (f"2001:db8:{secrets.randbits(16):x}:{secrets.randbits(16):x}::1", 1234),
    )
    email = f"mutation-{uuid.uuid4().hex}@example.com"
    reg = await _register(client, email, device=None)
    h = _auth(reg["access_token"])
    fid = (await client.get("/me", headers=h)).json()["units"][0]["id"]
    cases = {
        "setup": ("POST", "/auth/2fa/setup", {"current_password": PASSWORD}, "factor_setup"),
        "enable": (
            "POST",
            "/auth/2fa/enable",
            {"current_password": "wrong", "code": "000000"},
            "factor_change",
        ),
        "disable": (
            "POST",
            "/auth/2fa/disable",
            {"current_password": PASSWORD, "code": "000000"},
            "factor_change",
        ),
        "begin": (
            "POST",
            "/auth/passkeys/register/begin",
            {"current_password": PASSWORD},
            "passkey_enroll",
        ),
        "complete": (
            "POST",
            "/auth/passkeys/register/complete",
            {"credential": {}},
            "passkey_enroll",
        ),
        "delete": (
            "DELETE",
            f"/auth/passkeys/{uuid.uuid4()}",
            {"current_password": "wrong"},
            "passkey_enroll",
        ),
        "pat": (
            "POST",
            "/me/api-tokens",
            {"name": "Test", "current_password": "wrong"},
            "pat_mint",
        ),
        "password": (
            "POST",
            "/auth/change-password",
            {"current_password": "wrong", "new_password": PASSWORD + " new"},
            "credential_change",
        ),
        "email": (
            "POST",
            "/auth/change-email",
            {"current_password": "wrong", "new_email": f"changed-{uuid.uuid4().hex}@example.com"},
            "credential_change",
        ),
        "close": (
            "POST",
            "/auth/close-account",
            {"confirm": True, "password": "wrong"},
            "account_close",
        ),
        "leave": (
            "POST",
            f"/families/{fid}/leave",
            {"password": "wrong", "stays": "everything"},
            "family_leave",
        ),
        "erase": (
            "POST",
            f"/families/{fid}/erase",
            {"password": "wrong", "confirm": "DELETE"},
            "family_erase",
        ),
        # Erasing one person spends the family-erase budget first.
        "member": (
            "DELETE",
            f"/families/{fid}/members/{uuid.uuid4()}",
            {"password": "wrong"},
            "family_erase",
        ),
        # Claiming a restored family erases the claimant's own: the same budget and re-auth.
        "claim": (
            "POST",
            "/family-claims/finish",
            {
                "family_id": str(uuid.uuid4()),
                "token": "x" * 43,
                "key_epoch": 1,
                "wrapped_vk": "AA",
                "signature": "AA",
                "possession_proof": "A" * 43,
                "replace_family_id": str(fid),
                "password": "wrong",
                "confirm": "DELETE",
            },
            "family_erase",
        ),
        "reissue": (
            "POST",
            f"/units/{fid}/recovery-phrase",
            {"password": "wrong"},
            "recovery_reissue",
        ),
        # New family keys come with a new recovery phrase: the same budget and re-auth.
        "keys": (
            "POST",
            f"/families/{fid}/key-change",
            {
                "attempt_id": str(uuid.uuid4()),
                "new_keys": "AA",
                "new_pub_vault_sig": "AA",
                "new_pub_vault_private_sig": "AA",
                "member_copies": [
                    {
                        "user_id": str(uuid.uuid4()),
                        "sealed_to": "AA",
                        "wrapped_vk": "AA",
                        "signature": "AA",
                    }
                ],
                "recovery_wrapped": "AA",
                "password": "wrong",
            },
            "recovery_reissue",
        ),
        "hold": ("DELETE", "/auth/reset-hold", {"current_password": PASSWORD}, "credential_change"),
        "list": ("GET", "/auth/passkeys", None, "security_read"),
        "activity": ("GET", "/me/security-activity", None, "security_read"),
        "logout": ("POST", "/auth/logout", None, "logout"),
    }
    method, path, body, purpose = cases[target]
    if target == "email":
        monkeypatch.setattr(get_settings(), "email_verification", True)
        body["current_password"] = PASSWORD
    if target == "password":
        body["current_password"] = PASSWORD
    if target == "reissue":
        body["password"] = PASSWORD
    if target == "enable":
        # Initial enable checks its code against the PENDING secret that setup stores; without
        # one the route answers "start setup first" before the password (and its KDF) is read.
        begun = await client.post("/auth/2fa/setup", headers=h, json={"current_password": PASSWORD})
        assert begun.status_code == 200, begun.text
    elif target == "disable":
        async with db.SessionLocal() as session:
            user = (await session.execute(select(User).where(User.email == email))).scalar_one()
            user.totp_secret = auth.totp_lib.generate_secret()
            user.totp_enabled = target == "disable"
            if target == "disable":
                cases[target][2]["code"] = next(
                    f"{i:06}"
                    for i in range(10)
                    if not auth.totp_lib.verify(user.totp_secret, f"{i:06}")
                )
            await session.commit()
    if target == "complete":
        from types import SimpleNamespace
        from unittest.mock import Mock

        from app.services import passkeys

        begun = await client.post(
            "/auth/passkeys/register/begin", headers=h, json={"current_password": PASSWORD}
        )
        assert begun.status_code == 200, begun.text
        monkeypatch.setattr(
            passkeys,
            "verify_registration_response",
            Mock(
                return_value=SimpleNamespace(
                    credential_id=uuid.uuid4().bytes, credential_public_key=b"key", sign_count=0
                )
            ),
        )
    first = await client.request(
        method, path, headers=h, **({"json": body} if body is not None else {})
    )
    assert first.status_code in (
        {200, 201, 202, 204}
        if target
        in {
            "setup",
            "list",
            "activity",
            "logout",
            "begin",
            "complete",
            "email",
            "password",
            "reissue",
            "hold",
        }
        else {400}
    ), first.text
    if target == "password":
        h = _auth(first.json()["access_token"])
    if target == "logout":
        # The session is over; a repeated sign-out says so without spending a work slot.
        assert limits._AUTH_WORK_SLOTS.acquire(blocking=False)
        assert limits._AUTH_WORK_SLOTS.acquire(blocking=False)
        try:
            acknowledged = await client.post(path, headers=h)
        finally:
            limits._AUTH_WORK_SLOTS.release()
            limits._AUTH_WORK_SLOTS.release()
        assert acknowledged.status_code == 401, acknowledged.text
        return
    account = limits.auth_account_key(email)
    dimension = "user" if target in {"list", "activity"} else "session"
    session_key = _session_key(h["Authorization"].partition(" ")[2])
    key = f"auth:v1:{dimension}:{purpose}:{account if dimension == 'user' else session_key}"
    cap = getattr(limits.AUTH_POLICIES[purpose], dimension)[0]
    if target == "close" and policy is not None:
        assert policy.counters[key][0] == 1
    if redis is not None:
        await redis.set(key, cap, ex=60)
    else:
        policy.counters[key] = (cap, policy.now + 60000)
    from tests.test_auth_admission_routes import _cost_work_spies

    with monkeypatch.context() as patch:
        spies = _cost_work_spies(patch)
        refused = await client.request(
            method, path, headers=h, **({"json": body} if body is not None else {})
        )
        assert refused.status_code == 429, refused.text
        assert int(refused.headers["Retry-After"]) > 0
        for spy in spies:
            spy.assert_not_called()


MUTATION_OPERATIONS = [
    "setup",
    "enable",
    "disable",
    "begin",
    "complete",
    "delete",
    "pat",
    "password",
    "email",
    "close",
    "leave",
    "erase",
    "member",
    "claim",
    "reissue",
    "keys",
    "hold",
    "list",
    "activity",
    "logout",
]


@pytest.mark.parametrize("target", MUTATION_OPERATIONS)
async def test_mutation_operation_enforcement(client, monkeypatch, memory_auth_policy, target):
    await _exercise_mutation_operation(client, monkeypatch, target, policy=memory_auth_policy)


@pytest.mark.security_foundation
async def test_change_email_kdf_has_reviewed_executed_binding(
    client, monkeypatch, memory_auth_policy
):
    from pathlib import Path

    from app.main import create_app
    from scripts.generate_route_policy import inventory_app, load_review
    from scripts.route_policy import OperationKey, enforcement_matches
    from tests.route_policy_evidence import AdmissionEvidence, regression_node

    evidence = AdmissionEvidence()
    evidence.install(monkeypatch)
    node = "tests/test_auth_admission_mutations.py::test_real_redis_mutation_enforcement"
    token = regression_node.set(node)
    try:
        await _exercise_mutation_operation(client, monkeypatch, "email", policy=memory_auth_policy)
    finally:
        regression_node.reset(token)
    key = OperationKey("POST", "/auth/change-email")
    policies, _ = load_review(Path(__file__).parent / "snapshots/route-policy-review.json")
    assert "kdf.process" in policies[key].limiter_ids
    observed = next(row for row in inventory_app(create_app()) if row.key == key)
    refs = limiter_registry(auth.get_settings())["kdf.process"].enforcement
    assert any(
        enforcement_matches(ref, observed, budget=True)
        and ref.call_chain
        == (
            "app.api.auth.change_email",
            "app.api.auth.prepare_reauth",
            "app.api.auth.verify_reauth",
            "app.security.passwords.verify_password_async",
            "app.services.cost_admission.run_kdf",
        )
        and ref.regression_node == node
        for ref in refs
    )
    assert ("api", "kdf.process", key) in evidence.observations[node]
    assert not evidence.violations


@pytest.mark.foundation_redis
@pytest.mark.pg_race
async def test_real_redis_mutation_enforcement(
    pg_client, pg_race, real_auth_redis, monkeypatch, mail
):
    for target in MUTATION_OPERATIONS:
        await _exercise_mutation_operation(pg_client, monkeypatch, target, redis=real_auth_redis)
    await _exercise_leave_copy(pg_client, monkeypatch, real_auth_redis, mail=mail)
    await _exercise_leave_copy(pg_client, monkeypatch, real_auth_redis, take_copy=False, mail=mail)
    await _exercise_closure_survivors(pg_client, monkeypatch, real_auth_redis, mail=mail)
    await _exercise_family_erase_survivors(pg_client, monkeypatch, real_auth_redis, mail=mail)


async def test_passkey_enrollment_payload_is_bounded_before_verification(client, monkeypatch):
    from unittest.mock import Mock

    from app.deps import get_redis
    from app.main import app
    from app.services import passkeys
    from tests.test_auth_step_up import MemoryRedis

    store = MemoryRedis()
    app.dependency_overrides[get_redis] = lambda: store
    reg = await _register(client, "enrollment-bound@example.com")
    h = _auth(reg["access_token"])
    assert (
        await client.post(
            "/auth/passkeys/register/begin", headers=h, json={"current_password": PASSWORD}
        )
    ).status_code == 200
    verify = Mock(side_effect=AssertionError("oversized credential reached verifier"))
    monkeypatch.setattr(passkeys, "verify_registration_response", verify)
    r = await client.post(
        "/auth/passkeys/register/complete", headers=h, json={"credential": {"id": "x" * 65537}}
    )
    assert r.status_code == 413, r.text
    verify.assert_not_called()


@pytest.mark.parametrize("size", ["compressed", "decoded"])
async def test_moveout_transport_over_one_gib_retains_meal_photo_scanning(monkeypatch, size):
    import tempfile
    import zipfile
    from types import SimpleNamespace

    from app.export import portable

    scanner = SimpleNamespace(scan_if_warm=AsyncMock())
    image = object()
    sanitize = AsyncMock(return_value=image)
    monkeypatch.setattr(portable, "sanitize_image_sandboxed_async", sanitize)
    with tempfile.TemporaryFile() as spool:
        if size == "compressed":
            # A sparse prefix exercises the real ZIP length without allocating 1 GiB.
            spool.seek(1024**3 + 1)
        with zipfile.ZipFile(spool, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(
                "manifest.json",
                json.dumps(archive_manifest()),
            )
            archive.writestr(
                "data/food_entries.json", '[{"meal_photo_path":"meal-photos/meal.jpg"}]'
            )
            archive.writestr("meal-photos/meal.jpg", b"photo")
            if size == "decoded":
                chunk = b"\0" * 1024**2
                for index in range(1025):
                    with archive.open(f"documents/{index}.bin", "w") as document:
                        document.write(chunk)
        with await portable.prepare_portable_import(
            spool, scanner, family_id=UUID(int=26)
        ) as prepared:
            assert prepared.meal_verdicts == {"meal-photos/meal.jpg": None}
            assert prepared.meal_images == {"meal-photos/meal.jpg": image}
            if size == "compressed":
                assert spool.seek(0, 2) > 1024**3
            else:
                assert prepared.incoming_bytes > 1024**3
    scanner.scan_if_warm.assert_awaited_once_with(b"photo", "meal-photo.jpg")
    sanitize.assert_awaited_once_with(b"photo", family_id=UUID(int=26))


@pytest.mark.parametrize("size", ["entry", "total"])
async def test_moveout_scan_reuses_importer_limits_before_read(monkeypatch, size):
    import io
    import zipfile
    from unittest.mock import Mock

    from app.config import get_settings
    from app.export.portable import ARCHIVE_TOTAL_CAP_MULTIPLIER, prepare_portable_import
    from app.services.malware import get_scanner

    monkeypatch.setattr(get_settings(), "max_archive_mb", 1)
    spool = io.BytesIO()
    with zipfile.ZipFile(spool, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("data/food_entries.json", "[]")
        chunk = b"\0" * (1024**2 + (1 if size == "entry" else 0))
        for index in range(1 if size == "entry" else ARCHIVE_TOTAL_CAP_MULTIPLIER + 1):
            archive.writestr(f"documents/{index}.bin", chunk)
    read = Mock(side_effect=AssertionError("archive was read before importer limits"))
    monkeypatch.setattr(zipfile.ZipFile, "read", read)
    with pytest.raises(ValueError, match="too large when decompressed"):
        await prepare_portable_import(spool, get_scanner(), family_id=UUID(int=26))
    read.assert_not_called()


async def _exercise_leave_copy(client, monkeypatch, redis=None, *, take_copy=True, mail):
    from app.deps import get_redis
    from app.main import app
    from tests.erasure_helpers import _add_co_member

    if redis is not None:
        app.dependency_overrides[get_redis] = lambda: redis
    import uuid

    email = f"copy-{uuid.uuid4().hex}@example.com"
    reg = await _register(client, email, device=None)
    headers = _auth(reg["access_token"])
    fid = (await client.get("/me", headers=headers)).json()["units"][0]["id"]
    heir = await _add_co_member(
        client, reg["access_token"], fid, f"heir-{uuid.uuid4().hex}@example.com", mail=mail
    )
    heir_id = (await client.get("/me", headers=_auth(heir))).json()["id"]
    r = await client.post(
        f"/families/{fid}/leave",
        headers=headers,
        json={
            "password": PASSWORD,
            "stays": "everything",
            "take_copy": take_copy,
            "new_owner_user_id": heir_id,
        },
    )
    assert r.status_code == 202, r.text


@pytest.mark.security_foundation
@pytest.mark.parametrize("take_copy", [False, True])
async def test_leave_copy_transport_admission(client, monkeypatch, take_copy, mail):
    await _exercise_leave_copy(client, monkeypatch, take_copy=take_copy, mail=mail)


@pytest.mark.security_foundation
async def test_passkey_enrollment_body_limit(client):
    reg = await _register(client, "enroll-body@example.com")

    async def chunks():
        yield b" " * 65536
        yield b"x"

    r = await client.post(
        "/auth/passkeys/register/complete",
        content=chunks(),
        headers={**_auth(reg["access_token"]), "Content-Type": "application/json"},
    )
    assert r.status_code == 413, r.text


async def test_legacy_session_bucket_uses_validated_token_not_bearer_spelling(client):
    from tests.test_auth_step_up import _pat_factor

    reg = await _register(client, "bearer-spelling@example.com", device=None)
    headers = _auth(reg["access_token"])
    await _pat_factor(client, headers)
    for _ in range(10):
        r = await client.post(
            "/me/api-tokens", headers=headers, json={"name": "Test", "current_password": PASSWORD}
        )
        assert r.status_code == 400, r.text
    r = await client.post(
        "/me/api-tokens",
        headers={"Authorization": "bearer " + headers["Authorization"].removeprefix("Bearer ")},
        json={"name": "Test", "current_password": PASSWORD},
    )
    assert r.status_code == 429, r.text


@pytest.mark.parametrize("operation", ["begin", "complete"])
async def test_enrollment_store_stages_share_one_absolute_deadline(client, monkeypatch, operation):
    import asyncio

    from app.deps import get_redis
    from app.main import app
    from tests.test_auth_step_up import MemoryRedis

    store = MemoryRedis()
    app.dependency_overrides[get_redis] = lambda: store
    reg = await _register(client, "enrollment-deadline@example.com")
    h = _auth(reg["access_token"])
    monkeypatch.setattr(limits, "_REDIS_TIMEOUT_S", 0.08)
    monkeypatch.setattr(auth, "verify_password_async", AsyncMock(return_value=True))
    phase_started = None
    if operation == "begin":
        original = auth.auth_finish

        async def near_deadline(*args, **kwargs):
            nonlocal phase_started
            phase_started = asyncio.get_running_loop().time()
            result = await original(*args, **kwargs)
            await asyncio.sleep(0.05)
            return result

        monkeypatch.setattr(auth, "auth_finish", near_deadline)
        method = "set"
        body = {"current_password": PASSWORD}
    else:
        original = store.get

        async def near_deadline(*args, **kwargs):
            nonlocal phase_started
            phase_started = asyncio.get_running_loop().time()
            result = await original(*args, **kwargs)
            await asyncio.sleep(0.05)
            return result

        # Proof lookup and ordinary admission must still share ONE deadline,
        # including when no ceremony exists and the ordinary lane must refuse it.
        monkeypatch.setattr(store, "get", near_deadline)
        method = None
        body = {"credential": {}}

    async def stalled(*args, **kwargs):
        await asyncio.Future()

    if method is None:
        monkeypatch.setattr(auth, "auth_admit", stalled)
    else:
        monkeypatch.setattr(store, method, stalled)
    r = await client.post(f"/auth/passkeys/register/{operation}", headers=h, json=body)
    assert phase_started is not None
    elapsed = asyncio.get_running_loop().time() - phase_started
    assert r.status_code == 503, r.text
    assert r.headers["Retry-After"] == "5"
    assert elapsed < 0.12, f"80 ms store phase overran: {elapsed:.3f}s"


@pytest.mark.security_foundation
@pytest.mark.parametrize("operation", ["hash", "verify", "wrap", "unwrap"])
async def test_password_and_recovery_wrappers_refuse_before_actual_kdf(monkeypatch, operation):
    import threading
    import uuid
    from unittest.mock import Mock

    from fastapi import HTTPException

    from app.security import passwords, recovery
    from app.services import cost_admission

    slots = threading.BoundedSemaphore(2)
    slots.acquire()
    slots.acquire()
    monkeypatch.setattr(cost_admission, "_PROCESS_SLOTS", slots)
    calls = []
    for module, name in [
        (passwords, "hash_password"),
        (passwords, "verify_password"),
        (recovery, "wrap_dek"),
        (recovery, "unwrap_dek"),
    ]:
        spy = Mock(side_effect=AssertionError("KDF ran after capacity refusal"))
        monkeypatch.setattr(module, name, spy)
        calls.append(spy)
    family_id = uuid.uuid4()
    operations = {
        "hash": lambda: passwords.hash_password_async("test password"),
        "verify": lambda: passwords.verify_password_async("test password", "stored hash"),
        "wrap": lambda: recovery.wrap_dek_async(b"key", "test phrase", family_id),
        "unwrap": lambda: recovery.unwrap_dek_async(b"wrapped", "test phrase", b"salt", family_id),
    }
    with pytest.raises(HTTPException) as caught:
        await operations[operation]()
    assert caught.value.status_code == 503
    assert caught.value.detail["code"] == "kdf_busy"
    assert caught.value.headers["Retry-After"] == "1"
    for spy in calls:
        spy.assert_not_called()


def test_known_family_kdf_options_normalize_connection_bind():
    import uuid
    from types import SimpleNamespace

    from sqlalchemy.ext.asyncio import create_async_engine

    from app.api.auth import kdf_family_options

    engine = create_async_engine("postgresql+asyncpg://")
    family_id = uuid.uuid4()
    for bind in (engine, engine.connect()):
        # No connection is opened: this checks bind normalization, not PG locking.
        session = SimpleNamespace(bind=bind)
        assert kdf_family_options(session, family_id) == {
            "family_id": family_id,
            "family_engine": engine,
        }


async def _exercise_closure_survivors(client, monkeypatch, redis=None, *, mail):
    import uuid

    from app.deps import get_redis
    from app.main import app
    from tests.erasure_helpers import _add_co_member

    if redis is not None:
        app.dependency_overrides[get_redis] = lambda: redis
    owner = await _register(client, f"closer-{uuid.uuid4().hex}@example.com", device=None)
    headers = _auth(owner["access_token"])
    fid = (await client.get("/me", headers=headers)).json()["units"][0]["id"]
    survivor = await _add_co_member(
        client, owner["access_token"], fid, f"survivor-{uuid.uuid4().hex}@example.com", mail=mail
    )
    successor = (await client.get("/me", headers=_auth(survivor))).json()["id"]
    response = await client.post(
        "/auth/close-account",
        headers=headers,
        json={
            "confirm": True,
            "password": PASSWORD,
            "shared_families": [
                {"family_id": fid, "stays": "nothing", "new_owner_user_id": successor}
            ],
        },
    )
    assert response.status_code == 202, response.text
    remaining = await client.get("/me", headers=_auth(survivor))
    assert remaining.status_code == 200, remaining.text
    assert any(unit["id"] == fid and unit["role"] == "owner" for unit in remaining.json()["units"])
    assert remaining.json()["units"]


async def test_closure_survivors_keep_shared_family(client, monkeypatch, mail):
    await _exercise_closure_survivors(client, monkeypatch, mail=mail)


async def _exercise_family_erase_survivors(client, monkeypatch, redis=None, *, mail):
    import uuid

    from app.deps import get_redis
    from app.main import app
    from tests.erasure_helpers import _add_co_member

    if redis is not None:
        app.dependency_overrides[get_redis] = lambda: redis
    owner = await _register(client, f"erase-owner-{uuid.uuid4().hex}@example.com", device=None)
    headers = _auth(owner["access_token"])
    fid = (await client.get("/me", headers=headers)).json()["units"][0]["id"]
    survivor = await _add_co_member(
        client,
        owner["access_token"],
        fid,
        f"erase-survivor-{uuid.uuid4().hex}@example.com",
        mail=mail,
    )
    response = await client.post(
        f"/families/{fid}/erase", headers=headers, json={"confirm": "DELETE", "password": PASSWORD}
    )
    assert response.status_code == 202, response.text
    remaining = await client.get("/me", headers=_auth(survivor))
    assert remaining.status_code == 200, remaining.text
    assert remaining.json()["units"]
    assert all(unit["id"] != fid for unit in remaining.json()["units"])


async def test_family_erase_provisions_survivors_with_nested_kdf(client, monkeypatch, mail):
    await _exercise_family_erase_survivors(client, monkeypatch, mail=mail)
