"""Key-service tripwires against bulk key theft after an api compromise.

Run with --noconftest: these load kms/main.py directly and need no database or Docker.
"""

from __future__ import annotations

import base64
import importlib.util
import json
import logging
import re
import secrets
import uuid
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

_KMS_MAIN = Path(__file__).resolve().parents[1] / "kms" / "main.py"
API_TOKEN = "a" * 40
WORKER_TOKEN = "w" * 40
PROBE_TOKEN = "p" * 40


def _load(monkeypatch, **env):
    for name in (
        "DM_KMS_WORKER_TOKEN",
        "DM_KMS_API_SPREAD_ALERT",
        "DM_KMS_API_SPREAD_LIMIT",
        "DM_KMS_SPREAD_WINDOW_SECONDS",
        "DM_KMS_CANARY_FAMILIES",
        "DM_KMS_RATE_LIMIT_PER_MIN",
        "DM_ENVIRONMENT",
        "DM_KHS_SEED",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DM_MASTER_KEY", base64.b64encode(secrets.token_bytes(32)).decode())
    monkeypatch.setenv("DM_KMS_SERVICE_TOKEN", API_TOKEN)
    monkeypatch.setenv("DM_KMS_PROBE_TOKEN", PROBE_TOKEN)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    spec = importlib.util.spec_from_file_location(f"kms_tripwire_{uuid.uuid4().hex}", _KMS_MAIN)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


# An inbound_address AAD is admitted only with its trusted login owner beside it.
INBOUND_OWNER = str(uuid.UUID(int=77))


def _owner(aad: bytes) -> dict[str, str]:
    return {"owner_id": INBOUND_OWNER} if aad.startswith(b"inbound_address:") else {}


def _wrapped(client, token: str, aad: bytes) -> str:
    response = client.post(
        "/wrap",
        json={"dek": _b64(secrets.token_bytes(32)), "aad": _b64(aad), **_owner(aad)},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    return response.json()["wrapped"]


def _unwrap(client, token: str, aad: bytes, wrapped: str):
    return client.post(
        "/unwrap",
        json={"wrapped": wrapped, "aad": _b64(aad), **_owner(aad)},
        headers={"Authorization": f"Bearer {token}"},
    )


def _families(n: int) -> list[bytes]:
    return [f"family:{uuid.uuid4()}".encode() for _ in range(n)]


def test_each_token_is_logged_as_its_own_caller(monkeypatch, caplog):
    kms = _load(monkeypatch, DM_KMS_WORKER_TOKEN=WORKER_TOKEN)
    caplog.set_level(logging.INFO, logger="kms")
    aad = f"family:{uuid.UUID(int=5)}".encode()
    with TestClient(kms.app) as client:
        wrapped = _wrapped(client, API_TOKEN, aad)
        assert _unwrap(client, API_TOKEN, aad, wrapped).status_code == 200
        assert _unwrap(client, WORKER_TOKEN, aad, wrapped).status_code == 200
        assert _unwrap(client, "x" * 40, aad, wrapped).status_code == 401
    assert f"unwrap aad={aad.decode()} caller=api" in caplog.text
    assert f"unwrap aad={aad.decode()} caller=worker" in caplog.text
    for token in (API_TOKEN, WORKER_TOKEN):
        assert token not in caplog.text


def test_a_single_shared_token_is_the_app_caller(monkeypatch):
    kms = _load(monkeypatch)
    assert kms._authorize(f"Bearer {API_TOKEN}") == "app"


@pytest.mark.parametrize(
    "env, message",
    [
        ({"DM_KMS_WORKER_TOKEN": "short"}, "DM_KMS_WORKER_TOKEN must be at least 32"),
        ({"DM_KMS_WORKER_TOKEN": API_TOKEN}, "must differ"),
        ({"DM_KMS_API_SPREAD_LIMIT": "10"}, "needs DM_KMS_WORKER_TOKEN"),
        ({"DM_KMS_CANARY_FAMILIES": "not-a-uuid"}, "DM_KMS_CANARY_FAMILIES"),
        ({"DM_KMS_API_SPREAD_ALERT": "-1"}, "must not be negative"),
    ],
)
def test_misconfiguration_refuses_to_start(monkeypatch, env, message):
    with pytest.raises(RuntimeError, match=message):
        _load(monkeypatch, **env)


@pytest.mark.parametrize("environment", ["development", "production"])
@pytest.mark.parametrize(
    "key",
    [
        "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",  # 32 zero bytes, base64 (the old CI key)
        "0" * 64,  # 32 zero bytes, hex
        "ab" * 32,  # one repeated byte
        "0102" * 16,  # a two-byte pattern
    ],
)
def test_a_degenerate_master_key_refuses_to_start(monkeypatch, environment, key):
    """The key service holds the root of trust; a published or patterned key protects nothing,
    whatever DM_ENVIRONMENT says (twin of app/config.py degenerate_master_key_problem)."""
    with pytest.raises(RuntimeError, match="DM_MASTER_KEY is a degenerate key") as error:
        _load(monkeypatch, DM_MASTER_KEY=key, DM_ENVIRONMENT=environment)
    assert "os.urandom(32)" in str(error.value)
    # Word for word the app's refusal, including the rewrap step: under Compose the kms log is
    # often the only place an operator sees it, and "just generate a new key" would strand data.
    from app.config import degenerate_master_key_problem

    assert str(error.value) == degenerate_master_key_problem(bytes(32))


@pytest.mark.parametrize("environment", ["production", "staging"])
def test_the_published_test_key_is_refused_in_production_and_staging(monkeypatch, environment):
    test_key = "DossierMDTestOnlyMasterKeyNotARealSecret000="
    for encoded in (test_key, base64.b64decode(test_key).hex()):
        with pytest.raises(RuntimeError, match="published test-only key"):
            _load(monkeypatch, DM_MASTER_KEY=encoded, DM_ENVIRONMENT=environment)


def test_a_random_master_key_starts(monkeypatch):
    kms = _load(monkeypatch, DM_MASTER_KEY="DossierMDTestOnlyMasterKeyNotARealSecret000=")
    assert kms._authorize(f"Bearer {API_TOKEN}") == "app"


def test_api_spread_alerts_once_at_the_threshold(monkeypatch, caplog):
    kms = _load(monkeypatch, DM_KMS_API_SPREAD_ALERT="3")
    caplog.set_level(logging.INFO, logger="kms")
    with TestClient(kms.app) as client:
        for aad in _families(5):
            assert (
                _unwrap(client, API_TOKEN, aad, _wrapped(client, API_TOKEN, aad)).status_code == 200
            )
    alerts = [r for r in caplog.records if r.getMessage().startswith("kms.alert spread")]
    assert len(alerts) == 1
    assert alerts[0].levelno == logging.CRITICAL
    assert "caller=app namespace=family contexts=3" in alerts[0].getMessage()


def test_repeat_unwraps_of_one_family_are_not_spread(monkeypatch, caplog):
    """A busy user hammering one unit is normal traffic, not a sweep."""
    kms = _load(monkeypatch, DM_KMS_API_SPREAD_ALERT="2")
    caplog.set_level(logging.INFO, logger="kms")
    aad = f"family:{uuid.UUID(int=6)}".encode()
    with TestClient(kms.app) as client:
        wrapped = _wrapped(client, API_TOKEN, aad)
        for _ in range(20):
            assert _unwrap(client, API_TOKEN, aad, wrapped).status_code == 200
    assert "kms.alert" not in caplog.text


def test_api_spread_limit_refuses_new_contexts_but_not_known_ones(monkeypatch, caplog):
    kms = _load(
        monkeypatch,
        DM_KMS_WORKER_TOKEN=WORKER_TOKEN,
        DM_KMS_API_SPREAD_LIMIT="2",
        DM_KMS_API_SPREAD_ALERT="0",
    )
    caplog.set_level(logging.INFO, logger="kms")
    first, second, third = _families(3)
    with TestClient(kms.app) as client:
        wraps = {aad: _wrapped(client, API_TOKEN, aad) for aad in (first, second, third)}
        assert _unwrap(client, API_TOKEN, first, wraps[first]).status_code == 200
        assert _unwrap(client, API_TOKEN, second, wraps[second]).status_code == 200
        refused = _unwrap(client, API_TOKEN, third, wraps[third])
        assert refused.status_code == 429
        assert refused.json() == {"detail": "rate limited"}
        assert _unwrap(client, API_TOKEN, third, wraps[third]).status_code == 429
        # Units already open this window keep working: an active user is never locked out.
        assert _unwrap(client, API_TOKEN, first, wraps[first]).status_code == 200
        # The worker is not capped: its crons legitimately touch every family.
        assert _unwrap(client, WORKER_TOKEN, third, wraps[third]).status_code == 200
    limit_alerts = [r for r in caplog.records if "kms.alert spread_limit" in r.getMessage()]
    assert len(limit_alerts) == 1
    assert "caller=api" in limit_alerts[0].getMessage()


def test_worker_sweeps_raise_no_spread_alert(monkeypatch, caplog):
    kms = _load(monkeypatch, DM_KMS_WORKER_TOKEN=WORKER_TOKEN, DM_KMS_API_SPREAD_ALERT="2")
    caplog.set_level(logging.INFO, logger="kms")
    with TestClient(kms.app) as client:
        for aad in _families(5):
            wrapped = _wrapped(client, WORKER_TOKEN, aad)
            assert _unwrap(client, WORKER_TOKEN, aad, wrapped).status_code == 200
    assert "kms.alert" not in caplog.text


def test_the_window_resets_and_logs_its_totals(monkeypatch, caplog):
    kms = _load(
        monkeypatch,
        DM_KMS_WORKER_TOKEN=WORKER_TOKEN,
        DM_KMS_API_SPREAD_LIMIT="1",
        DM_KMS_SPREAD_WINDOW_SECONDS="60",
    )
    caplog.set_level(logging.INFO, logger="kms")
    now = [1_000_000.0]
    monkeypatch.setattr(kms.time, "time", lambda: now[0])
    first, second = _families(2)
    with TestClient(kms.app) as client:
        wraps = {aad: _wrapped(client, API_TOKEN, aad) for aad in (first, second)}
        assert _unwrap(client, API_TOKEN, first, wraps[first]).status_code == 200
        assert _unwrap(client, API_TOKEN, first, wraps[first]).status_code == 200
        assert _unwrap(client, API_TOKEN, second, wraps[second]).status_code == 429
        now[0] += 60
        assert _unwrap(client, API_TOKEN, second, wraps[second]).status_code == 200
    assert (
        "kms.window caller=api namespace=family contexts=1 unwraps=2 window_seconds=60"
        in caplog.text
    )


def test_a_canary_unwrap_alerts_and_answers_normally(monkeypatch, caplog):
    canary = uuid.uuid4()
    kms = _load(monkeypatch, DM_KMS_CANARY_FAMILIES=f" {uuid.uuid4()} ,{canary}")
    caplog.set_level(logging.INFO, logger="kms")
    aad = f"family:{canary}".encode()
    with TestClient(kms.app) as client:
        dek = _b64(secrets.token_bytes(32))
        wrapped = client.post(
            "/wrap",
            json={"dek": dek, "aad": _b64(aad)},
            headers={"Authorization": f"Bearer {API_TOKEN}"},
        ).json()["wrapped"]
        assert "kms.alert" not in caplog.text  # creating a canary is not reading one
        response = _unwrap(client, API_TOKEN, aad, wrapped)
        # Never refused: rewrap-master unwraps every unit, and a different answer would tell an
        # attacker which units to skip.
        assert response.status_code == 200
        assert response.json() == {"dek": dek}
    alerts = [r for r in caplog.records if r.getMessage().startswith("kms.alert canary")]
    assert len(alerts) == 1
    assert alerts[0].levelno == logging.CRITICAL
    assert f"aad=family:{canary} caller=app" in alerts[0].getMessage()


def test_other_contexts_are_not_canaries(monkeypatch, caplog):
    canary = uuid.uuid4()
    kms = _load(monkeypatch, DM_KMS_CANARY_FAMILIES=str(canary))
    caplog.set_level(logging.INFO, logger="kms")
    with TestClient(kms.app) as client:
        for aad in (f"totp:{canary}".encode(), b"family:" + str(uuid.uuid4()).encode()):
            assert (
                _unwrap(client, API_TOKEN, aad, _wrapped(client, API_TOKEN, aad)).status_code == 200
            )
    assert "kms.alert" not in caplog.text


@pytest.mark.parametrize("environment", ["production", "staging"])
def test_the_compose_dev_token_is_refused_outside_development(monkeypatch, environment):
    from tests.test_kms_service_mode import _settings

    token = "dev-only-kms-api-token-not-for-production-use"
    settings = _settings(monkeypatch, environment, kms_service_token=token)
    with pytest.raises(RuntimeError, match="published development default") as error:
        settings.validate_for_production()
    assert token not in str(error.value)


def test_per_user_contexts_never_count_towards_the_family_limit(monkeypatch, caplog):
    """2FA sign-ins unwrap totp:<user>; counting them as families would let logins trip the cap."""
    kms = _load(
        monkeypatch,
        DM_KMS_WORKER_TOKEN=WORKER_TOKEN,
        DM_KMS_API_SPREAD_LIMIT="1",
        DM_KMS_API_SPREAD_ALERT="0",
    )
    caplog.set_level(logging.INFO, logger="kms")
    with TestClient(kms.app) as client:
        for aad in (
            f"totp:{uuid.uuid4()}".encode(),
            f"totp:{uuid.uuid4()}".encode(),
            f"inbound_address:{uuid.uuid4()}".encode(),
        ):
            assert (
                _unwrap(client, API_TOKEN, aad, _wrapped(client, API_TOKEN, aad)).status_code == 200
            )
        (family,) = _families(1)
        assert (
            _unwrap(client, API_TOKEN, family, _wrapped(client, API_TOKEN, family)).status_code
            == 200
        )
    assert "kms.alert spread_limit" not in caplog.text


@pytest.mark.parametrize("namespace", ["totp", "inbound_address"])
def test_a_sweep_of_per_user_secrets_still_alerts(monkeypatch, caplog, namespace):
    """Exempting them from the family limit must not make a bulk 2FA-secret theft silent."""
    kms = _load(monkeypatch, DM_KMS_API_SPREAD_ALERT="3")
    caplog.set_level(logging.INFO, logger="kms")
    with TestClient(kms.app) as client:
        for _ in range(4):
            aad = f"{namespace}:{uuid.uuid4()}".encode()
            assert (
                _unwrap(client, API_TOKEN, aad, _wrapped(client, API_TOKEN, aad)).status_code == 200
            )
    alerts = [
        r.getMessage() for r in caplog.records if r.getMessage().startswith("kms.alert spread")
    ]
    assert alerts == [
        f"kms.alert spread caller=app namespace={namespace} contexts=3 window_seconds=600"
    ]


def _report(client, token: str):
    return client.get("/tripwires", headers={"Authorization": f"Bearer {token}"})


def test_the_report_counts_alarms_and_holds_no_family_id(monkeypatch):
    canary = uuid.uuid4()
    kms = _load(
        monkeypatch,
        DM_KMS_WORKER_TOKEN=WORKER_TOKEN,
        DM_KMS_CANARY_FAMILIES=str(canary),
        DM_KMS_API_SPREAD_ALERT="2",
    )
    aad = f"family:{canary}".encode()
    families = _families(3)
    with TestClient(kms.app) as client:
        before = _report(client, WORKER_TOKEN).json()
        wrapped = _wrapped(client, API_TOKEN, aad)
        assert _unwrap(client, API_TOKEN, aad, wrapped).status_code == 200
        assert _unwrap(client, WORKER_TOKEN, aad, wrapped).status_code == 200
        for family in families:
            wrapped = _wrapped(client, API_TOKEN, family)
            assert _unwrap(client, API_TOKEN, family, wrapped).status_code == 200
        response = _report(client, WORKER_TOKEN)
    assert re.fullmatch(r"[0-9a-f]{32}", before["boot_id"])
    assert before["canary"] == {"api": 0, "worker": 0, "app": 0}
    assert before["spread"] == {"family": 0, "totp": 0, "inbound_address": 0, "other": 0}
    assert response.json() == {
        "boot_id": before["boot_id"],
        "canary": {"api": 1, "worker": 1, "app": 0},
        # One alarm for the window, however many families pass the threshold.
        "spread": {"family": 1, "totp": 0, "inbound_address": 0, "other": 0},
        "spread_limit": {"family": 0},
        "config": {
            "split_tokens": True,
            "canaries_configured": True,
            "spread_alert_on": True,
            "spread_limit_on": False,
        },
    }
    assert str(canary) not in response.text
    for family in families:
        assert family.decode().split(":")[1] not in response.text


def test_the_spread_limit_is_counted_once_per_window(monkeypatch):
    kms = _load(
        monkeypatch,
        DM_KMS_WORKER_TOKEN=WORKER_TOKEN,
        DM_KMS_API_SPREAD_LIMIT="1",
        DM_KMS_API_SPREAD_ALERT="0",
        DM_KMS_SPREAD_WINDOW_SECONDS="60",
    )
    now = [1_000_000.0]
    monkeypatch.setattr(kms.time, "time", lambda: now[0])
    families = _families(4)
    with TestClient(kms.app) as client:
        wraps = {aad: _wrapped(client, API_TOKEN, aad) for aad in families}
        assert _unwrap(client, API_TOKEN, families[0], wraps[families[0]]).status_code == 200
        for family in families[1:3]:
            assert _unwrap(client, API_TOKEN, family, wraps[family]).status_code == 429
        assert _report(client, WORKER_TOKEN).json()["spread_limit"] == {"family": 1}
        now[0] += 60  # a new window, and the counters are for the process, so they keep rising
        assert _unwrap(client, API_TOKEN, families[1], wraps[families[1]]).status_code == 200
        assert _unwrap(client, API_TOKEN, families[2], wraps[families[2]]).status_code == 429
        report = _report(client, WORKER_TOKEN).json()
    assert report["spread_limit"] == {"family": 2}
    assert report["config"]["spread_limit_on"] is True
    assert report["config"]["spread_alert_on"] is False
    assert report["config"]["canaries_configured"] is False


def test_the_api_token_gets_403_and_a_bad_token_401(monkeypatch):
    kms = _load(monkeypatch, DM_KMS_WORKER_TOKEN=WORKER_TOKEN)
    with TestClient(kms.app) as client:
        assert _report(client, API_TOKEN).status_code == 403
        assert _report(client, "x" * 40).status_code == 401
        assert client.get("/tripwires").status_code == 401


def test_the_report_still_answers_at_the_rate_limit(monkeypatch):
    """An attacker driving unwraps past the limit must not blind the reader (the
    limit is now a family's 600 a minute, refused as a retryable 503 kms_busy)."""
    from kms.budgets import Budgets

    kms = _load(monkeypatch, DM_KMS_WORKER_TOKEN=WORKER_TOKEN)
    kms._BUDGETS = Budgets(clock=lambda: 1000.0)
    aad = f"family:{uuid.UUID(int=8)}".encode()
    with TestClient(kms.app) as client:
        wrapped = _wrapped(client, API_TOKEN, aad)
        for _ in range(599):
            assert _unwrap(client, API_TOKEN, aad, wrapped).status_code == 200
        busy = _unwrap(client, API_TOKEN, aad, wrapped)
        assert busy.status_code == 503
        assert busy.json() == {"detail": {"code": "kms_busy", "message": "This is busy."}}
        assert busy.headers["Retry-After"] == "60"
        size = kms._BUDGETS.state_size()
        for _ in range(3):
            assert _report(client, WORKER_TOKEN).status_code == 200
    assert kms._BUDGETS.state_size() == size


def test_a_new_process_has_a_new_boot_id(monkeypatch):
    first = _load(monkeypatch, DM_KMS_WORKER_TOKEN=WORKER_TOKEN)
    second = _load(monkeypatch, DM_KMS_WORKER_TOKEN=WORKER_TOKEN)
    with TestClient(first.app) as one, TestClient(second.app) as two:
        assert (
            _report(one, WORKER_TOKEN).json()["boot_id"]
            != _report(two, WORKER_TOKEN).json()["boot_id"]
        )


def test_a_single_shared_token_gets_the_reduced_report(monkeypatch):
    """The worker's nightly crons count as guarded traffic here, so a spread count means nothing."""
    canary = uuid.uuid4()
    kms = _load(monkeypatch, DM_KMS_CANARY_FAMILIES=str(canary), DM_KMS_API_SPREAD_ALERT="1")
    aad = f"family:{canary}".encode()
    with TestClient(kms.app) as client:
        assert _unwrap(client, API_TOKEN, aad, _wrapped(client, API_TOKEN, aad)).status_code == 200
        response = _report(client, API_TOKEN)
    assert response.status_code == 200
    report = response.json()
    assert set(report) == {"boot_id", "canary", "config"}
    assert report["canary"] == {"api": 0, "worker": 0, "app": 1}
    assert report["config"] == {"split_tokens": False}


@pytest.mark.parametrize(
    "aad",
    [
        b"",
        b"family:forged\nkms.alert canary aad=family:x caller=api peer=1.2.3.4",
        b"family:with space",
        b"family:\xff",
        b"family:\x7f",
        b"x" * 129,
    ],
)
@pytest.mark.parametrize("route", ["/wrap", "/unwrap"])
def test_an_unprintable_or_oversized_aad_is_refused_before_counting(
    monkeypatch, caplog, route, aad
):
    canary = uuid.uuid4()
    kms = _load(
        monkeypatch,
        DM_KMS_WORKER_TOKEN=WORKER_TOKEN,
        DM_KMS_CANARY_FAMILIES=str(canary),
        DM_KMS_API_SPREAD_ALERT="1",
    )
    caplog.set_level(logging.INFO, logger="kms")
    body = {"aad": _b64(aad)}
    body |= (
        {"dek": _b64(secrets.token_bytes(32))}
        if route == "/wrap"
        else {"wrapped": _b64(secrets.token_bytes(60))}
    )
    with TestClient(kms.app) as client:
        response = client.post(route, json=body, headers={"Authorization": f"Bearer {API_TOKEN}"})
        report = _report(client, WORKER_TOKEN).json()
    assert response.status_code == 422
    assert report["spread"] == {"family": 0, "totp": 0, "inbound_address": 0, "other": 0}
    assert kms._spread.contexts == {}
    assert "kms.alert" not in caplog.text
    assert "unwrap FAILED" not in caplog.text


def test_an_aad_that_is_not_base64_is_refused_as_a_bad_request(monkeypatch):
    kms = _load(monkeypatch)
    with TestClient(kms.app, raise_server_exceptions=False) as client:
        response = client.post(
            "/unwrap",
            json={"wrapped": _b64(secrets.token_bytes(60)), "aad": "family:not*base64"},
            headers={"Authorization": f"Bearer {API_TOKEN}"},
        )
    assert response.status_code == 422
    assert kms._spread.contexts == {}


def test_a_non_canonical_aad_is_refused_before_counting(monkeypatch):
    """A 128-byte printable AAD used to be admitted; only the closed canonical shapes
    are now, so nothing else reaches AES or keyed admission state."""
    kms = _load(monkeypatch)
    with TestClient(kms.app) as client:
        for aad in (b"x" * 128, b"family:rehearsal"):
            response = client.post(
                "/wrap",
                json={"dek": _b64(secrets.token_bytes(32)), "aad": _b64(aad)},
                headers={"Authorization": f"Bearer {API_TOKEN}"},
            )
            assert response.status_code == 422
    assert kms._BUDGETS.state_size() == 0


def _in_use_aads() -> list[bytes]:
    from app.api.health import _KMS_PROBE_AAD
    from app.services.secops.sensors import _PROBE_AAD

    subject = uuid.uuid4()
    return [
        f"family:{subject}".encode(),
        f"totp:{subject}".encode(),
        f"inbound_address:{subject}".encode(),
        _PROBE_AAD,
        _KMS_PROBE_AAD,
    ]


def test_every_aad_in_use_still_works(monkeypatch):
    assert [aad.partition(b":")[0] for aad in _in_use_aads()] == [
        b"family",
        b"totp",
        b"inbound_address",
        b"secops",
        b"readyz",
    ]
    kms = _load(monkeypatch)
    with TestClient(kms.app) as client:
        for aad in _in_use_aads()[:-1]:
            assert (
                _unwrap(client, API_TOKEN, aad, _wrapped(client, API_TOKEN, aad)).status_code == 200
            )
        # readyz belongs to the probe credential alone, and only as a wrap of 32 zero bytes.
        probe = client.post(
            "/wrap",
            json={"dek": _b64(bytes(32)), "aad": _b64(b"readyz")},
            headers={"Authorization": f"Bearer {PROBE_TOKEN}"},
        )
        assert probe.status_code == 200


def test_junk_namespaces_are_refused_before_counting(monkeypatch, caplog):
    """Junk used to be admitted and counted under "other"; it is now refused before
    the spread sets, the budgets or AES ever see it."""
    kms = _load(monkeypatch, DM_KMS_WORKER_TOKEN=WORKER_TOKEN, DM_KMS_API_SPREAD_ALERT="3")
    caplog.set_level(logging.INFO, logger="kms")
    with TestClient(kms.app) as client:
        for aad in (b"one:a", b"two:b", b"nocolon", b"familyish:c", b"FAMILY:d"):
            response = client.post(
                "/unwrap",
                json={"wrapped": _b64(secrets.token_bytes(60)), "aad": _b64(aad)},
                headers={"Authorization": f"Bearer {API_TOKEN}"},
            )
            assert response.status_code == 422
        report = _report(client, WORKER_TOKEN).json()
    assert kms._spread.contexts == {}
    assert kms._BUDGETS.state_size() == 0
    assert report["spread"] == {"family": 0, "totp": 0, "inbound_address": 0, "other": 0}
    assert "kms.alert" not in caplog.text


def test_the_largest_legitimate_body_is_far_below_the_cap(monkeypatch):
    """Measured, so the cap is a bound on abuse and never on real traffic: the longest AAD in
    use is inbound_address:<uuid>, and an unwrap body carries it beside a 60-byte wrap."""
    kms = _load(monkeypatch)
    aad = max(_in_use_aads(), key=len)
    assert len(aad) == 52
    body = json.dumps({"wrapped": _b64(secrets.token_bytes(60)), "aad": _b64(aad)})
    assert len(body) < 200
    assert kms._MAX_BODY_BYTES == 4096


def test_a_body_of_exactly_the_cap_reaches_the_route(monkeypatch):
    kms = _load(monkeypatch)
    body = json.dumps({"dek": "", "aad": "", "padding": ""}).ljust(4096)
    with TestClient(kms.app) as client:
        response = client.post(
            "/wrap",
            content=body,
            headers={
                "Authorization": f"Bearer {API_TOKEN}",
                "Content-Type": "application/json",
            },
        )
    assert response.status_code != 413


def test_a_declared_5_kib_body_gets_413(monkeypatch):
    kms = _load(monkeypatch)
    with TestClient(kms.app) as client:
        response = client.post(
            "/unwrap", content=b"x" * 5120, headers={"Authorization": f"Bearer {API_TOKEN}"}
        )
    assert response.status_code == 413


def test_a_chunked_5_kib_body_gets_413(monkeypatch):
    kms = _load(monkeypatch)

    def chunks():
        for _ in range(5):
            yield b"x" * 1024

    with TestClient(kms.app) as client:
        response = client.post(
            "/unwrap", content=chunks(), headers={"Authorization": f"Bearer {API_TOKEN}"}
        )
    assert "content-length" not in response.request.headers
    assert response.status_code == 413


async def _drive_cap(kms, headers, messages):
    reached: list[bytes] = []

    async def inner(scope, receive, send):
        reached.append((await receive())["body"])
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    pending = iter(messages)

    async def receive():
        return next(pending)

    sent: list[dict] = []

    async def send(message):
        sent.append(message)

    await kms._BodyCap(inner)({"type": "http", "headers": headers}, receive, send)
    return reached, sent


async def test_bytes_past_the_cap_never_reach_the_app_whatever_the_framing(monkeypatch):
    kms = _load(monkeypatch)
    chunk = {"type": "http.request", "body": b"x" * 2048, "more_body": True}
    # A declared length that lies low is no help: received bytes are what count.
    reached, sent = await _drive_cap(kms, [(b"content-length", b"10")], [chunk] * 3)
    assert reached == []
    assert sent[0]["status"] == 413


async def test_a_body_split_across_chunks_arrives_whole(monkeypatch):
    kms = _load(monkeypatch)
    messages = [
        {"type": "http.request", "body": b"ab", "more_body": True},
        {"type": "http.request", "body": b"cd", "more_body": False},
    ]
    reached, sent = await _drive_cap(kms, [], messages)
    assert reached == [b"abcd"]
    assert sent[0]["status"] == 204


async def test_an_absurdly_long_content_length_is_refused_without_parsing(monkeypatch):
    kms = _load(monkeypatch)
    reached, sent = await _drive_cap(kms, [(b"content-length", b"9" * 5000)], [])
    assert reached == []
    assert sent[0]["status"] == 413


async def test_the_client_reads_the_report_and_raises_on_a_refusal(monkeypatch):
    from app.security.kms import KMS, LocalKMS, ServiceKMS, VaultKMS

    kms = _load(monkeypatch, DM_KMS_WORKER_TOKEN=WORKER_TOKEN)
    transport = httpx.ASGITransport(app=kms.app)
    async with httpx.AsyncClient(transport=transport) as pooled:
        worker = ServiceKMS(url="http://kms:8002/", token=WORKER_TOKEN)
        api = ServiceKMS(url="http://kms:8002/", token=API_TOKEN)
        monkeypatch.setattr(worker, "_async_client", lambda: pooled)
        monkeypatch.setattr(api, "_async_client", lambda: pooled)
        report = await worker.tripwires_async()
        with pytest.raises(httpx.HTTPStatusError):
            await api.tripwires_async()
    assert report["config"]["split_tokens"] is True
    for backend in (KMS, LocalKMS, VaultKMS):
        assert not hasattr(backend, "tripwires_async")


def test_a_pinned_khs_seed_keeps_the_sign_in_keys_across_a_master_key_swap(monkeypatch):
    """The sign-in and signing keys are derived, not wrapped: rewrap-master cannot move them.
    With DM_KHS_SEED pinned they do not depend on the master key at all."""
    seed = _b64(secrets.token_bytes(32))
    before = _load(monkeypatch, DM_KHS_SEED=seed, DM_KMS_WORKER_TOKEN=WORKER_TOKEN)
    after = _load(monkeypatch, DM_KHS_SEED=seed, DM_KMS_WORKER_TOKEN=WORKER_TOKEN)
    assert before._MASTER_BYTES != after._MASTER_BYTES  # _load draws a fresh master key
    for name in ("_OPRF_MASTER_SEED", "_OPAQUE_STATIC_SEED", "_PUB_VAULT_MAC_KEY"):
        assert getattr(before, name) == getattr(after, name)
    assert before._IDENTITY_PUB_BYTES == after._IDENTITY_PUB_BYTES
    unpinned = _load(monkeypatch, DM_KMS_WORKER_TOKEN=WORKER_TOKEN)
    assert unpinned._OPRF_MASTER_SEED != before._OPRF_MASTER_SEED

    client = TestClient(after.app)
    assert client.get("/khs-seed", headers={"Authorization": f"Bearer {WORKER_TOKEN}"}).json() == {
        "pinned": True
    }
    assert (
        client.get("/khs-seed", headers={"Authorization": f"Bearer {API_TOKEN}"}).status_code == 403
    )
    unpinned_client = TestClient(unpinned.app)
    answer = unpinned_client.get("/khs-seed", headers={"Authorization": f"Bearer {WORKER_TOKEN}"})
    assert answer.json() == {"pinned": False}


def test_a_degenerate_khs_seed_is_refused(monkeypatch):
    with pytest.raises(RuntimeError, match="DM_KHS_SEED"):
        _load(monkeypatch, DM_KHS_SEED=_b64(bytes(32)))
