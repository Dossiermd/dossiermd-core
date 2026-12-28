"""KMS fairness and the readiness credential.

Real key-service app (kms/main.py) over TestClient / ASGITransport — never a patched
admission state — plus the app's ServiceKMS decoder, readiness and the root/v1 503.
"""

from __future__ import annotations

import base64
import secrets
import uuid
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from app.security import kms as kms_mod
from app.security.kms import KMSBusy, LocalKMS, ServiceKMS
from kms.budgets import Budgets
from tests.kms_cases import (
    PROBE_TOKEN,
    SERVICE_TOKEN,
    WORKER_TOKEN,
    b64,
    exhaust_patient_and_identity,
    family_aad,
    inbound_aad,
    load_service,
    request_mac,
    request_unwrap,
    request_wrap,
    totp_aad,
)
from tests.session_cases import forget_used_codes


@pytest.fixture
def service(monkeypatch):
    module = load_service(monkeypatch)
    module._BUDGETS = Budgets(clock=lambda: 1000.0)  # one fixed window for exact counts
    return module


@pytest.fixture
def service_client(service):
    with TestClient(service.app) as client:
        yield client


# --- credential purposes -------------------------------------------------------------------


def test_probe_credential_can_only_wrap_the_fixed_synthetic_value(service_client):
    good = request_wrap(service_client, PROBE_TOKEN, b"readyz")
    assert good.status_code == 200
    for aad, value in ((family_aad(1), bytes(32)), (b"readyz", b"x" * 32)):
        assert request_wrap(service_client, PROBE_TOKEN, aad, value).status_code == 403
    assert request_wrap(service_client, SERVICE_TOKEN, b"readyz").status_code == 403
    refused = request_unwrap(service_client, PROBE_TOKEN, b"readyz", good.json()["wrapped"])
    assert refused.status_code == 403


@pytest.mark.parametrize(
    "aad",
    [family_aad(1), totp_aad(1), inbound_aad(1), b"secops:sensor-probe", b"unknown:thing"],
)
def test_probe_credential_cannot_touch_any_other_aad(service, service_client, aad):
    owner = {"owner_id": str(uuid.UUID(int=9))} if aad.startswith(b"inbound") else {}
    assert request_wrap(service_client, PROBE_TOKEN, aad, **owner).status_code == 403
    assert request_unwrap(service_client, PROBE_TOKEN, aad, b64(bytes(60))).status_code == 403
    assert (
        request_wrap(
            service_client, PROBE_TOKEN, b"readyz", owner_id=str(uuid.UUID(int=9))
        ).status_code
        == 403
    )
    assert service._BUDGETS.state_size() == 0


def test_a_service_token_cannot_claim_probe_class_or_switch_its_key(service, service_client):
    """A body "class", an X-KMS-Class or X-Family-Id header cannot change privilege or key."""
    for _ in range(600):
        assert request_mac(service_client, SERVICE_TOKEN, 1).status_code == 200
    assert (
        request_wrap(service_client, SERVICE_TOKEN, b"readyz", **{"class": "probe"}).status_code
        == 422
    )
    forged = request_mac(
        service_client,
        SERVICE_TOKEN,
        1,
        **{"X-KMS-Class": "probe", "X-Family-Id": str(uuid.UUID(int=2))},
    )
    assert forged.status_code == 503
    assert forged.json()["detail"]["code"] == "kms_busy"
    # The probe reserve is untouched.
    for _ in range(60):
        assert request_wrap(service_client, PROBE_TOKEN, b"readyz").status_code == 200
    assert request_wrap(service_client, PROBE_TOKEN, b"readyz").status_code == 503


def test_a_patient_jwt_or_unknown_credential_is_refused_before_the_body(service, service_client):
    for headers in ({}, {"Authorization": "Bearer eyJhbGciOiJIUzI1NiJ9.e30.x"}):
        response = service_client.post("/wrap", content=b"{not json", headers=headers)
        assert response.status_code == 401
        assert response.json() == {"detail": "bad token"}
    assert service._BUDGETS.state_size() == 0


def test_probe_token_used_as_the_ordinary_backend_fails_before_aes(service, service_client):
    backend = ServiceKMS(url="http://kms", token=PROBE_TOKEN)
    backend._client = service_client  # the real app, over the real wire format
    with pytest.raises(httpx.HTTPStatusError) as error:
        backend.wrap(secrets.token_bytes(32), aad=family_aad(1))
    assert error.value.response.status_code == 403


@pytest.mark.parametrize(
    ("token", "message"),
    [
        (PROBE_TOKEN, "differ"),  # equal to the service token
        ("short", "at least 32"),
        ("", "at least 32"),
    ],
)
def test_the_key_service_refuses_a_bad_probe_token_at_boot(monkeypatch, token, message):
    env = {"DM_KMS_SERVICE_TOKEN": PROBE_TOKEN} if message == "differ" else {}
    with pytest.raises(RuntimeError, match=message) as error:
        load_service(monkeypatch, DM_KMS_PROBE_TOKEN=token, **env)
    assert PROBE_TOKEN not in str(error.value)


@pytest.mark.parametrize("environment", ["production", "staging"])
def test_the_key_service_refuses_the_compose_dev_probe_token_when_hosted(monkeypatch, environment):
    token = "dev-only-kms-probe-not-for-production-use!!"
    with pytest.raises(RuntimeError, match="development default") as error:
        load_service(monkeypatch, DM_KMS_PROBE_TOKEN=token, DM_ENVIRONMENT=environment)
    assert token not in str(error.value)


# --- canonical input -----------------------------------------------------------------------

_U = "abcdef01-2345-6789-abcd-ef0123456789"


@pytest.mark.parametrize(
    ("aad", "fields"),
    [
        (f"totp:{_U.upper()}".encode(), {}),
        (f"totp:{_U} ".encode(), {}),
        (f"totp:urn:uuid:{_U}".encode(), {}),
        (f"totp:{uuid.UUID(_U).hex}".encode(), {}),
        (f"totp:{_U}:x".encode(), {}),
        (b"totp:\xff", {}),
        (b"totp:" + b"a" * 200, {}),
        (b"nonsense:" + _U.encode(), {}),
        (inbound_aad(1), {}),  # missing owner
        (inbound_aad(1), {"owner_id": ""}),
        (inbound_aad(1), {"owner_id": _U.upper()}),
        (totp_aad(1), {"owner_id": _U}),  # owner metadata on a login's call
        (totp_aad(1), {"padding": "x"}),  # unknown extra field
    ],
)
def test_non_canonical_requests_are_refused_without_state(service, service_client, aad, fields):
    response = request_wrap(service_client, SERVICE_TOKEN, aad, **fields)
    assert response.status_code == 422  # structural: 400 is reserved for a bad tag
    assert "input" not in response.text
    assert service._BUDGETS.state_size() == 0


def test_validation_errors_never_echo_the_submitted_input(service_client):
    secret = "Zm9vYmFy" * 20
    response = service_client.post(
        "/unwrap",
        json={"wrapped": secret, "aad": b64(family_aad(1))},
        headers={"Authorization": f"Bearer {SERVICE_TOKEN}"},
    )
    assert response.status_code == 422
    assert response.json() == {"detail": "invalid request"}
    assert secret not in response.text


def test_a_bad_tag_with_a_correct_aad_spends_its_owners_operation(service, service_client):
    response = request_unwrap(service_client, SERVICE_TOKEN, totp_aad(1), b64(bytes(60)))
    assert response.status_code == 400
    assert response.json() == {"detail": "unwrap failed"}
    assert service._BUDGETS.state_size() == 1


def test_a_wrong_login_never_opens_another_logins_envelope(service_client):
    wrapped = request_wrap(service_client, SERVICE_TOKEN, totp_aad(1)).json()["wrapped"]
    assert request_unwrap(service_client, SERVICE_TOKEN, totp_aad(2), wrapped).status_code == 400


def test_the_service_never_holds_a_familys_key(service, service_client):
    """A family's keys are made and kept on its devices, so nothing may wrap or open one here."""
    for refused in (
        request_wrap(service_client, SERVICE_TOKEN, family_aad(1)),
        request_unwrap(service_client, WORKER_TOKEN, family_aad(1), b64(bytes(60))),
    ):
        assert refused.status_code == 403
        assert refused.json() == {"detail": "tno_enforce_forbids_family_dek"}
    assert service._BUDGETS.state_size() == 0


def test_inbound_owner_is_one_budget_across_addresses(service_client):
    owner = str(uuid.UUID(int=500))
    for n in range(100, 160):
        assert (
            request_wrap(service_client, WORKER_TOKEN, inbound_aad(n), owner_id=owner).status_code
            == 200
        )
    assert (
        request_wrap(service_client, WORKER_TOKEN, inbound_aad(999), owner_id=owner).status_code
        == 503
    )
    other = str(uuid.UUID(int=501))
    assert (
        request_wrap(service_client, WORKER_TOKEN, inbound_aad(999), owner_id=other).status_code
        == 200
    )


# --- the starvation regression ---------------------------------------------------


def test_exhaust_a_while_b_still_unwraps(service, service_client):
    master = base64.b64decode(__import__("os").environ["DM_MASTER_KEY"])
    wrapped_b = {
        "wrapped": b64(LocalKMS(master).wrap(bytes(32), aad=totp_aad(2))),
        "aad": b64(totp_aad(2)),
    }
    for _ in range(60):
        assert request_wrap(service_client, SERVICE_TOKEN, totp_aad(1)).status_code == 200
    busy = request_wrap(service_client, SERVICE_TOKEN, totp_aad(1))
    assert busy.status_code == 503
    assert busy.json() == {"detail": {"code": "kms_busy", "message": "This is busy."}}
    assert int(busy.headers["Retry-After"]) >= 1
    response = service_client.post(
        "/unwrap", headers={"Authorization": f"Bearer {SERVICE_TOKEN}"}, json=wrapped_b
    )
    assert response.status_code == 200
    assert base64.b64decode(response.json()["dek"]) == bytes(32)


# --- readiness keeps its reserve -----------------------------------------------------------


def _readiness_over(service, monkeypatch):
    from app.api import health

    seen: list[tuple[str, bytes]] = []

    class _Recording(httpx.ASGITransport):
        async def handle_async_request(self, request):
            body = __import__("json").loads(request.content)
            seen.append((request.headers["authorization"], base64.b64decode(body["aad"])))
            assert base64.b64decode(body["dek"]) == bytes(32)
            return await super().handle_async_request(request)

    probe = ServiceKMS(url="http://kms", token=PROBE_TOKEN)
    transport = _Recording(app=service.app)
    monkeypatch.setattr(probe, "_async_client", lambda: httpx.AsyncClient(transport=transport))
    monkeypatch.setattr(health, "get_readiness_kms", lambda: probe)
    monkeypatch.setattr(health, "get_settings", lambda: SimpleNamespace(kms_backend="service"))
    health._kms_probe.clear()
    health._kms_probe_task.clear()
    return health, seen


@pytest.mark.asyncio
async def test_readiness_reserve_survives_patient_and_identity_saturation(
    service, service_client, monkeypatch
):
    counts = exhaust_patient_and_identity(service_client)
    assert counts == {"patient": 5400, "identity": 540}
    assert request_mac(service_client, SERVICE_TOKEN, 10).status_code == 503
    health, seen = _readiness_over(service, monkeypatch)
    assert health._PROBE_TTL_S == 10.0
    assert health._KMS_PROBE_TIMEOUT_S == 3.0
    assert await health.kms_ready() is True
    assert seen == [(f"Bearer {PROBE_TOKEN}", b"readyz")]


@pytest.mark.asyncio
async def test_probe_61_is_refused_and_readiness_reports_unready(service, monkeypatch):
    with TestClient(service.app) as client:
        for _ in range(60):
            assert request_wrap(client, PROBE_TOKEN, b"readyz").status_code == 200
    health, _ = _readiness_over(service, monkeypatch)
    assert await health.kms_ready() is False


# --- the app's client: one typed busy, everything else unchanged ---------------------------


def _backend(handler) -> ServiceKMS:
    backend = ServiceKMS(url="http://kms", token=SERVICE_TOKEN)
    backend._client = httpx.Client(transport=httpx.MockTransport(handler))
    return backend


def _abackend(handler) -> ServiceKMS:
    backend = ServiceKMS(url="http://kms", token=SERVICE_TOKEN)
    backend._async_client = lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler))  # type: ignore[method-assign]
    return backend


_BUSY = {"detail": {"code": "kms_busy", "message": "This is busy."}}


@pytest.mark.parametrize(
    ("status", "body", "header", "expected"),
    [
        (503, _BUSY, "7", 7),
        (429, {"detail": "rate limited"}, "7", 7),
        (503, _BUSY, None, 1),
        (503, _BUSY, "soon", 1),
        (503, _BUSY, "Wed, 21 Oct 2015 07:28:00 GMT", 1),
        (503, _BUSY, "999", 60),
        (503, _BUSY, "0", 1),
    ],
)
@pytest.mark.parametrize("op", ["wrap", "unwrap", "wrap_async", "unwrap_async"])
@pytest.mark.asyncio
async def test_every_service_call_turns_a_refusal_into_kms_busy(op, status, body, header, expected):
    calls: list[httpx.Request] = []

    def handler(request):
        calls.append(request)
        headers = {"Retry-After": header} if header is not None else {}
        return httpx.Response(status, json=body, headers=headers)

    backend = (_abackend if op.endswith("_async") else _backend)(handler)
    method = getattr(backend, op)
    with pytest.raises(KMSBusy) as busy:
        result = method(bytes(32 if op.startswith("wrap") else 60), aad=family_aad(1))
        if op.endswith("_async"):
            await result
    assert busy.value.retry_after_seconds == expected
    assert str(busy.value) == "kms_busy"
    assert SERVICE_TOKEN not in repr(busy.value.__dict__)
    assert len(calls) == 1  # never retried implicitly


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (503, {"detail": "kms unavailable"}),
        (503, {"detail": {"code": "other"}}),
        (400, {}),
        (401, {}),
        (403, {}),
        (500, {}),
    ],
)
def test_other_statuses_keep_their_operational_meaning(status, body):
    backend = _backend(lambda request: httpx.Response(status, json=body))
    with pytest.raises(httpx.HTTPStatusError):
        backend.unwrap(bytes(60), aad=family_aad(1))


def test_a_transport_failure_is_not_busy():
    def handler(request):
        raise httpx.ConnectError("down")

    with pytest.raises(httpx.ConnectError):
        _backend(handler).wrap(bytes(32), aad=family_aad(1))


def test_owner_metadata_rides_only_when_given():
    bodies: list[dict] = []

    def handler(request):
        bodies.append(__import__("json").loads(request.content))
        return httpx.Response(200, json={"wrapped": b64(bytes(60))})

    backend = _backend(handler)
    owner = uuid.uuid4()
    backend.wrap(bytes(32), aad=inbound_aad(1), owner_id=owner)
    backend.wrap(bytes(32), aad=family_aad(1))
    assert bodies[0]["owner_id"] == str(owner)
    assert "owner_id" not in bodies[1]


def test_the_readiness_backend_uses_the_probe_token_and_is_reset(monkeypatch):
    settings = SimpleNamespace(
        kms_backend="service",
        kms_service_url="http://kms:8002",
        kms_service_token=SimpleNamespace(get_secret_value=lambda: SERVICE_TOKEN),
        kms_probe_token=SimpleNamespace(get_secret_value=lambda: PROBE_TOKEN),
        kms_service_timeout_seconds=5.0,
    )
    monkeypatch.setattr(kms_mod, "get_settings", lambda: settings)
    kms_mod.reset_kms_cache()
    try:
        probe = kms_mod.get_readiness_kms()
        assert isinstance(probe, ServiceKMS) and probe._token == PROBE_TOKEN
        assert kms_mod.get_kms()._token == SERVICE_TOKEN
        assert kms_mod.get_readiness_kms() is probe
    finally:
        kms_mod.reset_kms_cache()
    assert kms_mod._readiness_kms is None


# --- API settings ----------------------------------------------------------------------------


def _probe_settings(monkeypatch, environment: str, probe: str):
    from tests.test_kms_service_mode import _settings

    return _settings(monkeypatch, environment, kms_probe_token=probe)


@pytest.mark.parametrize("environment", ["production", "staging"])
@pytest.mark.parametrize(
    ("probe", "message"),
    [
        ("", "at least 32"),
        ("x" * 31, "at least 32"),
        ("dev-only-kms-probe-not-for-production-use!!", "development default"),
    ],
)
def test_the_api_refuses_a_bad_probe_token_at_startup(monkeypatch, environment, probe, message):
    settings = _probe_settings(monkeypatch, environment, probe)
    with pytest.raises(RuntimeError, match=message) as error:
        settings.validate_kms_probe_settings()
    if probe:
        assert probe not in str(error.value)


def test_the_api_refuses_a_probe_token_equal_to_the_service_token(monkeypatch):
    settings = _probe_settings(monkeypatch, "production", "")
    settings = settings.model_copy(update={"kms_probe_token": settings.kms_service_token})
    with pytest.raises(RuntimeError, match="must differ"):
        settings.validate_kms_probe_settings()


def test_a_good_probe_token_and_local_mode_pass(monkeypatch):
    _probe_settings(
        monkeypatch, "production", secrets.token_urlsafe(48)
    ).validate_kms_probe_settings()
    from app.config import Settings

    Settings(_env_file=None, kms_backend="local").validate_kms_probe_settings()


# --- TOTP: busy is never "incorrect code" ----------------------------------------------------


class _Raising(LocalKMS):
    def __init__(self, exc: BaseException) -> None:
        super().__init__(secrets.token_bytes(32))
        self._exc = exc

    async def unwrap_async(self, wrapped, *, aad, owner_id=None):
        raise self._exc


@pytest.mark.parametrize(
    "exc",
    [
        KMSBusy(7),
        httpx.ConnectError("down"),
        httpx.HTTPStatusError(
            "x",
            request=httpx.Request("POST", "http://kms/unwrap"),
            response=httpx.Response(403),
        ),
        # A structural refusal (422) is never a bad tag: no legacy-plaintext fallback.
        httpx.HTTPStatusError(
            "x",
            request=httpx.Request("POST", "http://kms/unwrap"),
            response=httpx.Response(422),
        ),
    ],
)
@pytest.mark.asyncio
async def test_totp_decryption_propagates_operational_failures(monkeypatch, exc):
    from app.api.auth import _dec_totp

    monkeypatch.setattr(kms_mod, "_kms", _Raising(exc))
    with pytest.raises(type(exc)):
        await _dec_totp(b64(secrets.token_bytes(60)), uuid.uuid4())


@pytest.mark.asyncio
async def test_totp_decryption_keeps_the_legacy_plaintext_fallback(monkeypatch):
    from app.api.auth import _dec_totp

    local = LocalKMS(secrets.token_bytes(32))
    monkeypatch.setattr(kms_mod, "_kms", local)
    assert await _dec_totp("JBSWY3DPEHPK3PXP!", uuid.uuid4()) == "JBSWY3DPEHPK3PXP!"
    legacy = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"  # base64-valid base32: InvalidTag → legacy
    assert await _dec_totp(legacy, uuid.uuid4()) == legacy
    uid = uuid.uuid4()
    stored = b64(local.wrap(b"S" * 32, aad=f"totp:{uid}".encode()))
    assert await _dec_totp(stored, uid) == "S" * 32


# --- the API surface: retryable 503, never a session end -------------------------------------


class _BusyOnUnwrap(LocalKMS):
    async def unwrap_async(self, wrapped, *, aad, owner_id=None):
        raise KMSBusy(7)


@pytest.mark.asyncio
async def test_root_and_v1_answer_kms_busy_without_ending_the_session(client, monkeypatch):
    from app import db
    from app.models.user import User
    from tests.test_api_v1 import _auth, _ctx, _mint

    token, family_id, member_id = await _ctx(client, "kms-busy@example.com")
    pat = await _mint(client, token, ["measurements:read"])
    logged = await client.post(
        f"/families/{family_id}/measurements",
        json={"member_id": member_id, "metric_type": "weight", "value": 70, "unit": "kg"},
        headers=_auth(token),
    )
    assert logged.status_code == 201, logged.text
    async with db.SessionLocal() as session:
        before = (await session.scalars(__import__("sqlalchemy").select(User))).one().token_version
    from app.security import boundary

    # Opening a family checks its public key with the key service.
    async def busy(*_args, **_kwargs):
        raise KMSBusy(7)

    current = boundary.ensure_vault_bundle_checked
    monkeypatch.setattr(boundary, "ensure_vault_bundle_checked", busy)
    root = await client.get(f"/families/{family_id}/measurements", headers=_auth(token))
    assert root.status_code == 503
    assert root.json() == {"detail": {"code": "kms_busy", "message": "This is busy."}}
    assert root.headers["Retry-After"] == "7"
    assert root.headers["Cache-Control"] == "no-store"
    v1 = await client.get("/api/v1/measurements", headers=_auth(pat))
    assert v1.status_code == 503
    assert v1.json() == {"error": {"code": "kms_busy", "message": "This is busy."}}
    assert v1.headers["Retry-After"] == "7"
    monkeypatch.setattr(boundary, "ensure_vault_bundle_checked", current)
    assert (await client.get("/me", headers=_auth(token))).status_code == 200
    async with db.SessionLocal() as session:
        after = (await session.scalars(__import__("sqlalchemy").select(User))).one().token_version
    assert after == before


# --- TOTP busy cancels its ceremony lease (never counts toward the cap of 5) ------------------


async def _enrolled(client, email):
    from tests.test_twofa import _code, _register

    token = await _register(client, email)
    headers = {"Authorization": f"Bearer {token}"}
    secret = (
        await client.post(
            "/auth/2fa/setup",
            headers=headers,
            json={"current_password": "correct horse battery staple"},
        )
    ).json()["secret"]
    enable = await client.post(
        "/auth/2fa/enable",
        json={"code": _code(secret), "current_password": "correct horse battery staple"},
        headers=headers,
    )
    assert enable.status_code == 200, enable.text
    # The enable ended every session; go on with the fresh pair.
    return {"Authorization": f"Bearer {enable.json()['session']['access_token']}"}, secret


@pytest.mark.asyncio
async def test_busy_totp_retries_never_lock_the_sign_in_ceremony_out(client, monkeypatch):
    from tests.test_twofa import _code

    _, secret = await _enrolled(client, "kms-2fa-login@example.com")
    login = await client.post(
        "/auth/login",
        json={"email": "kms-2fa-login@example.com", "password": "correct horse battery staple"},
    )
    await forget_used_codes()
    challenge = login.json()["challenge"]
    current = kms_mod.get_kms()
    monkeypatch.setattr(kms_mod, "_kms", _BusyOnUnwrap(secrets.token_bytes(32)))
    for _ in range(6):  # more than the ceremony's cap of 5
        busy = await client.post(
            "/auth/2fa/verify", json={"challenge": challenge, "code": _code(secret)}
        )
        assert busy.status_code == 503, busy.text
        assert busy.json()["detail"]["code"] == "kms_busy"
    monkeypatch.setattr(kms_mod, "_kms", current)
    ok = await client.post("/auth/2fa/verify", json={"challenge": challenge, "code": _code(secret)})
    assert ok.status_code == 200, ok.text


@pytest.mark.asyncio
async def test_busy_totp_retries_never_lock_a_reauth_ceremony_out(client, monkeypatch):
    from tests.test_twofa import _code

    headers, secret = await _enrolled(client, "kms-2fa-reauth@example.com")
    body = {"code": _code(secret), "current_password": "correct horse battery staple"}
    current = kms_mod.get_kms()
    monkeypatch.setattr(kms_mod, "_kms", _BusyOnUnwrap(secrets.token_bytes(32)))
    # Each try is a password proof of its own, and a fifth unfinished one would have to wait.
    for _ in range(3):
        busy = await client.post("/auth/2fa/disable", json=body, headers=headers)
        assert busy.status_code == 503, busy.text
    monkeypatch.setattr(kms_mod, "_kms", current)
    await forget_used_codes()
    body["code"] = _code(secret)
    done = await client.post("/auth/2fa/disable", json=body, headers=headers)
    assert done.status_code in (200, 204), done.text


# --- only a real integrity failure is 400 ----------------------------------------------------


def test_structural_refusals_are_422_and_only_a_bad_tag_is_400(service, service_client):
    headers = {"Authorization": f"Bearer {SERVICE_TOKEN}"}
    assert request_wrap(service_client, SERVICE_TOKEN, b"nonsense:x").status_code == 422
    assert request_wrap(service_client, SERVICE_TOKEN, totp_aad(1), bytes(31)).status_code == 422
    not_b64 = service_client.post(
        "/unwrap", json={"wrapped": "*" * 80, "aad": b64(totp_aad(1))}, headers=headers
    )
    assert not_b64.status_code == 422
    malformed = service_client.post("/wrap", json={"dek": 1}, headers=headers)
    assert malformed.status_code == 422
    assert malformed.json() == {"detail": "invalid request"}
    bad_tag = request_unwrap(service_client, SERVICE_TOKEN, totp_aad(1), b64(bytes(60)))
    assert (bad_tag.status_code, bad_tag.json()) == (400, {"detail": "unwrap failed"})


@pytest.mark.parametrize(("status_code", "integrity"), [(400, True), (422, False), (503, False)])
def test_only_a_400_from_unwrap_is_an_integrity_failure(status_code, integrity):
    from app.security.kms import is_integrity_failure

    request = httpx.Request("POST", "http://kms/unwrap")
    exc = httpx.HTTPStatusError("x", request=request, response=httpx.Response(status_code))
    assert is_integrity_failure(exc) is integrity
