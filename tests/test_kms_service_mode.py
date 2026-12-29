"""Service-mode gaps not covered by test_security_hardening.py.

Run with --noconftest: these checks need no external database or Docker.
The existing suite covers production master-key rejection, short tokens,
public service URLs, local/service wire compatibility and startup key loading.
"""

from __future__ import annotations

import base64
import importlib.util
import logging
import os
import secrets
import uuid
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.config import Settings
from tests.auth_settings import AUTH_SETTINGS

SECRET_A = f"totp:{uuid.UUID(int=1)}".encode()
SECRET_B = f"totp:{uuid.UUID(int=2)}".encode()


def _settings(monkeypatch: pytest.MonkeyPatch, environment: str, **overrides) -> Settings:
    for name in list(os.environ):
        if name.startswith("DM_"):
            monkeypatch.delenv(name)
    values = dict(
        **AUTH_SETTINGS,
        environment=environment,
        client_ip_mode="direct",
        jwt_secret=secrets.token_urlsafe(48),
        kms_backend="service",
        kms_service_token=secrets.token_urlsafe(48),
        master_key="",
        auto_create_schema=False,
        web_base_url="https://app.example.com",
        email_backend="smtp",
        smtp_host="smtp.internal",
        webauthn_rp_id="example.com",
        webauthn_origins="https://app.example.com",
    )
    values.update(overrides)
    return Settings(_env_file=None, **values)


@pytest.mark.parametrize("environment", ["production", "staging"])
def test_service_mode_baseline_passes_production_validation(monkeypatch, environment):
    _settings(monkeypatch, environment).validate_for_production()


@pytest.mark.parametrize("environment", ["production", "staging"])
@pytest.mark.parametrize("token", [None, ""])
def test_service_mode_refuses_missing_or_empty_token(monkeypatch, environment, token):
    settings = _settings(monkeypatch, environment, kms_service_token="")
    if token is not None:
        monkeypatch.setenv("DM_KMS_SERVICE_TOKEN", token)
    # Construct from the environment, as the API and worker do at startup.
    settings = Settings(_env_file=None, **settings.model_dump(exclude={"kms_service_token"}))
    with pytest.raises(RuntimeError, match="DM_KMS_SERVICE_TOKEN"):
        settings.validate_for_production()


def test_staging_service_mode_refuses_master_key(monkeypatch):
    key = base64.b64encode(secrets.token_bytes(32)).decode()
    settings = _settings(monkeypatch, "staging", master_key=key)
    with pytest.raises(RuntimeError, match="DM_MASTER_KEY must NOT be set") as error:
        settings.validate_for_production()
    assert key not in str(error.value)


@pytest.fixture
def service(monkeypatch):
    monkeypatch.setenv("DM_MASTER_KEY", base64.b64encode(secrets.token_bytes(32)).decode())
    monkeypatch.setenv("DM_KMS_SERVICE_TOKEN", secrets.token_urlsafe(48))
    monkeypatch.setenv("DM_KMS_PROBE_TOKEN", secrets.token_urlsafe(48))
    spec = importlib.util.spec_from_file_location(
        "rehearsal_kms", Path(__file__).resolve().parents[1] / "kms" / "main.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_key_service_requires_bearer_authentication(service):
    """A missing/wrong credential or a credential without Bearer is refused."""
    token = os.environ["DM_KMS_SERVICE_TOKEN"]
    body = {
        "dek": base64.b64encode(secrets.token_bytes(32)).decode(),
        "aad": base64.b64encode(SECRET_A).decode(),
    }
    with TestClient(service.app) as client:
        for headers in ({}, {"Authorization": "Bearer incorrect"}, {"Authorization": token}):
            response = client.post("/wrap", json=body, headers=headers)
            assert response.status_code == 401
            assert response.json() == {"detail": "bad token"}
        assert (
            client.post(
                "/wrap", json=body, headers={"Authorization": f"Bearer {token}"}
            ).status_code
            == 200
        )


def test_key_service_refuses_non_ascii_wrong_token(service):
    """Unrecognised credentials must be a refusal, not a comparison TypeError."""
    with pytest.raises(HTTPException) as error:
        service._authorize("Bearer incorrect-é")
    assert error.value.status_code == 401


def test_key_service_round_trip_preserves_aad_and_logs_no_secrets(service, caplog):
    token = os.environ["DM_KMS_SERVICE_TOKEN"]
    master = os.environ["DM_MASTER_KEY"]
    dek = base64.b64encode(secrets.token_bytes(32)).decode()
    aad = base64.b64encode(SECRET_A).decode()
    caplog.set_level(logging.INFO, logger="kms")
    with TestClient(service.app, headers={"Authorization": f"Bearer {token}"}) as client:
        wrapped = client.post("/wrap", json={"dek": dek, "aad": aad}).json()["wrapped"]
        assert client.post("/unwrap", json={"wrapped": wrapped, "aad": aad}).json() == {"dek": dek}
        refused = client.post(
            "/unwrap",
            json={"wrapped": wrapped, "aad": base64.b64encode(SECRET_B).decode()},
        )
        assert refused.status_code == 400
        assert refused.json() == {"detail": "unwrap failed"}
    assert f"wrap aad={SECRET_A.decode()} caller=app" in caplog.text
    for secret in (token, master, dek, wrapped):
        assert secret not in caplog.text


def _rewrap_totp(monkeypatch, tmp_path, *, stored_for, service_status):
    """Run ``rewrap_all_totp_secrets`` with a service-backed OLD kms whose HTTP layer is a
    mock transport. ``service_status`` is a status code, or an exception to raise.
    Returns ``(result_or_exception, stored_after, local_old_kms, uid)``."""
    monkeypatch.chdir(tmp_path)  # do not load a developer .env via lazy settings imports
    import asyncio
    import uuid

    import httpx
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.models.user import User
    from app.security.kms import LocalKMS, ServiceKMS
    from app.security.rotation import rewrap_all_totp_secrets

    async def check():
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        try:
            async with engine.begin() as connection:
                await connection.run_sync(
                    lambda sync: User.metadata.create_all(sync, tables=[User.__table__])
                )
            uid = uuid.uuid4()
            local = LocalKMS(secrets.token_bytes(32))
            stored = stored_for(local, uid)
            old = ServiceKMS(url="http://kms:8002", token=secrets.token_urlsafe(48))

            def answer(request):
                if isinstance(service_status, Exception):
                    raise service_status.__class__(str(service_status), request=request)
                return httpx.Response(service_status, json={"detail": "unwrap failed"})

            async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as transport:
                monkeypatch.setattr(old, "_async_client", lambda: transport)
                async with async_sessionmaker(engine)() as session:
                    session.add(
                        User(
                            id=uid,
                            email="kms-rehearsal@example.com",
                            password_hash="synthetic-unused-hash",
                            display_name="Synthetic rehearsal",
                            totp_secret=stored,
                        )
                    )
                    await session.commit()
                    try:
                        outcome = await rewrap_all_totp_secrets(
                            session, old, LocalKMS(secrets.token_bytes(32))
                        )
                    except Exception as exc:  # noqa: BLE001 - the test inspects the type
                        return exc, stored
                    return outcome, stored
        finally:
            await engine.dispose()

    return asyncio.run(check())


def _wrapped_totp(local, uid):
    return base64.b64encode(
        local.wrap(secrets.token_bytes(20), aad=f"totp:{uid}".encode())
    ).decode()


def test_totp_transport_failure_aborts_master_rotation(monkeypatch, tmp_path):
    """An unreachable key service is NOT a legacy secret: rotation must abort, or the
    secret stays wrapped under the retiring key and its owner's 2FA breaks after the swap."""
    import httpx

    outcome, _ = _rewrap_totp(
        monkeypatch,
        tmp_path,
        stored_for=_wrapped_totp,
        service_status=httpx.ConnectError("synthetic KMS unavailable"),
    )
    assert isinstance(outcome, httpx.ConnectError)


@pytest.mark.parametrize("status_code", [401, 500, 503])
def test_totp_service_errors_other_than_400_abort_rotation(monkeypatch, tmp_path, status_code):
    """A rejected token (401) or a service fault (5xx) is operational, never 'legacy'."""
    import httpx

    outcome, _ = _rewrap_totp(
        monkeypatch, tmp_path, stored_for=_wrapped_totp, service_status=status_code
    )
    assert isinstance(outcome, httpx.HTTPStatusError)
    assert outcome.response.status_code == status_code


def test_totp_undecryptable_wrap_is_skipped_not_fatal(monkeypatch, tmp_path):
    """The key service answers an unwrap it cannot decrypt (a legacy plaintext enrolment
    that happens to be valid base64 of nonce length) with HTTP 400: skip it, leave it as-is."""
    legacy = base64.b64encode(secrets.token_bytes(32)).decode()  # >= 12 bytes, not a wrap
    outcome, stored = _rewrap_totp(
        monkeypatch, tmp_path, stored_for=lambda _local, _uid: legacy, service_status=400
    )
    assert outcome == (0, 1)


def test_totp_malformed_or_truncated_secrets_are_skipped_without_a_kms_call(monkeypatch, tmp_path):
    """Not base64, or shorter than a nonce: permanently not a wrap, so the service (which here
    would answer 500) is never consulted."""
    for stored in ("JBSWY3DP-not*base64!", base64.b64encode(b"short").decode()):
        outcome, _ = _rewrap_totp(
            monkeypatch,
            tmp_path,
            stored_for=lambda _local, _uid, value=stored: value,
            service_status=500,
        )
        assert outcome == (0, 1), stored


class _FakeEngine:
    """Stands in for ``app.db.engine``: a DB that always answers ``SELECT 1`` and has no
    unfinished restore/replay generation (the readiness check reads it first)."""

    def connect(self):
        from types import SimpleNamespace

        class _Conn:
            dialect = SimpleNamespace(name="sqlite")

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def execute(self, *_args, **_kwargs):
                return None

            async def scalar(self, *_args, **_kwargs):
                return False

        return _Conn()


def _health(monkeypatch, tmp_path, *, backend, wrap):
    """Import the health module with a chosen KMS backend and a scripted ``wrap_async``."""
    monkeypatch.chdir(tmp_path)  # do not load a developer .env via lazy settings imports
    from types import SimpleNamespace

    from app.api import health

    calls = {"n": 0}

    class _Kms:
        async def wrap_async(self, dek, *, aad, owner_id=None):
            calls["n"] += 1
            return await wrap()

    health._kms_probe.clear()
    health._kms_probe_task.clear()
    # Self-hosted: the hosted-only file-safety readiness gate is not under test.
    monkeypatch.setattr(
        health,
        "get_settings",
        lambda: SimpleNamespace(kms_backend=backend, deployment_kind="self_hosted"),
    )
    monkeypatch.setattr(health, "get_readiness_kms", lambda: _Kms())
    monkeypatch.setattr(health, "engine", _FakeEngine())
    return health, calls


def test_readyz_is_unready_when_the_key_service_is_down(monkeypatch, tmp_path):
    """A KMS outage must take the instance out of rotation (503), with no detail leaked."""
    import asyncio

    import httpx

    async def down():
        raise httpx.ConnectError("synthetic KMS unavailable")

    health, _ = _health(monkeypatch, tmp_path, backend="service", wrap=down)
    with pytest.raises(HTTPException) as unready:
        asyncio.run(health.readyz(redis=None))
    assert unready.value.status_code == 503
    assert unready.value.detail == "kms unavailable"  # the cause stays in the log


def test_readyz_is_unready_when_the_key_service_hangs(monkeypatch, tmp_path):
    """The probe is bounded: a KMS that never answers cannot hang the health check."""
    import asyncio

    async def hang():
        await asyncio.sleep(60)

    health, _ = _health(monkeypatch, tmp_path, backend="service", wrap=hang)
    monkeypatch.setattr(health, "_KMS_PROBE_TIMEOUT_S", 0.05)
    with pytest.raises(HTTPException) as unready:
        asyncio.run(health.readyz(redis=None))
    assert unready.value.status_code == 503


def test_readyz_is_ready_when_the_key_service_answers(monkeypatch, tmp_path):
    import asyncio

    async def ok():
        return b"wrapped"

    health, _ = _health(monkeypatch, tmp_path, backend="service", wrap=ok)
    monkeypatch.setenv("DOSSIERMD_BUILD", "abc123")
    body = asyncio.run(health.readyz(redis=None))
    assert (body["status"], body["build"]) == ("ready", "abc123")


def test_readyz_does_not_probe_a_local_kms(monkeypatch, tmp_path):
    import asyncio

    async def boom():
        raise AssertionError("a local KMS has nothing to ask")

    health, calls = _health(monkeypatch, tmp_path, backend="local", wrap=boom)
    assert asyncio.run(health.readyz(redis=None))["status"] == "ready"
    assert calls["n"] == 0


def test_readyz_caches_the_probe_so_health_checks_do_not_hammer_the_kms(monkeypatch, tmp_path):
    import asyncio

    async def ok():
        return b"wrapped"

    health, calls = _health(monkeypatch, tmp_path, backend="service", wrap=ok)

    async def many():
        for _ in range(5):
            await health.readyz(redis=None)

    asyncio.run(many())
    assert calls["n"] == 1


def test_a_burst_of_readyz_calls_shares_one_kms_probe(monkeypatch, tmp_path):
    """/readyz is reachable unauthenticated through the edge, so concurrent callers that all
    find an expired cache must share ONE probe — the TTL must cap KMS calls under a burst."""
    import asyncio

    async def slow_ok():
        await asyncio.sleep(0.05)
        return b"wrapped"

    health, calls = _health(monkeypatch, tmp_path, backend="service", wrap=slow_ok)

    async def burst():
        return await asyncio.gather(*(health.readyz(redis=None) for _ in range(50)))

    results = asyncio.run(burst())
    assert all(r["status"] == "ready" for r in results)
    assert calls["n"] == 1


def test_a_burst_during_an_outage_is_also_one_probe_and_all_503(monkeypatch, tmp_path):
    import asyncio

    import httpx

    async def slow_down():
        await asyncio.sleep(0.05)
        raise httpx.ConnectError("synthetic KMS unavailable")

    health, calls = _health(monkeypatch, tmp_path, backend="service", wrap=slow_down)

    async def burst():
        return await asyncio.gather(
            *(health.readyz(redis=None) for _ in range(50)), return_exceptions=True
        )

    results = asyncio.run(burst())
    assert all(isinstance(r, HTTPException) and r.status_code == 503 for r in results)
    assert calls["n"] == 1


def test_a_slow_failed_probe_still_earns_its_full_ttl(monkeypatch, tmp_path):
    """The cache is stamped after the probe: a 3 s timeout must not eat into the 10 s TTL."""
    import asyncio

    import httpx

    clock = {"t": 0.0}

    async def slow_failure():
        clock["t"] += 2.5  # the probe "takes" 2.5 s of the cache clock, then fails
        raise httpx.ConnectError("synthetic KMS unavailable")

    health, _ = _health(monkeypatch, tmp_path, backend="service", wrap=slow_failure)
    monkeypatch.setattr(
        health, "_now", lambda: clock["t"]
    )  # module seam; the loop's clock is untouched

    assert asyncio.run(health.kms_ready()) is False
    stamped_at, _ok = health._kms_probe["last"]
    assert stamped_at == 2.5  # read after the probe; a stamp taken before it would be 0.0


def test_a_caller_cancelled_mid_probe_does_not_cost_the_kms_another_call(monkeypatch, tmp_path):
    """A client that disconnects while it is the one probing must not strand the cache: the
    probe finishes for the others, so a brownout with cancelling callers is still ONE call."""
    import asyncio

    async def slow_ok():
        await asyncio.sleep(0.05)
        return b"wrapped"

    health, calls = _health(monkeypatch, tmp_path, backend="service", wrap=slow_ok)

    async def scenario():
        first = asyncio.ensure_future(health.readyz(redis=None))
        await asyncio.sleep(0.01)  # first is now mid-probe
        second = asyncio.ensure_future(health.readyz(redis=None))
        await asyncio.sleep(0)
        first.cancel()
        third = asyncio.ensure_future(health.readyz(redis=None))
        return await asyncio.gather(second, third)

    assert [r["status"] for r in asyncio.run(scenario())] == ["ready", "ready"]
    assert calls["n"] == 1


def test_healthz_stays_green_during_a_kms_outage(monkeypatch, tmp_path):
    """Liveness never asks the KMS: the platform must not restart an instance for it."""
    import asyncio

    async def boom():
        raise AssertionError("liveness must not touch the KMS")

    health, calls = _health(monkeypatch, tmp_path, backend="service", wrap=boom)
    assert asyncio.run(health.healthz()) == {"status": "ok"}
    assert calls["n"] == 0
