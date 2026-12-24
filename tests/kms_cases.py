"""Shared KMS fixtures: the real key service (kms/main.py) loaded with throwaway tokens."""

from __future__ import annotations

import base64
import importlib.util
import secrets
import uuid
from pathlib import Path
from typing import Any

import pytest

_KMS_MAIN = Path(__file__).resolve().parents[1] / "kms" / "main.py"
SERVICE_TOKEN = "s" * 40
WORKER_TOKEN = "w" * 40
PROBE_TOKEN = "p" * 40


def family_aad(n: int) -> bytes:
    return f"family:{uuid.UUID(int=n)}".encode()


def totp_aad(n: int) -> bytes:
    return f"totp:{uuid.UUID(int=n)}".encode()


def inbound_aad(n: int) -> bytes:
    return f"inbound_address:{uuid.UUID(int=n)}".encode()


def b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def load_service(monkeypatch: pytest.MonkeyPatch, **env: str) -> Any:
    for name in (
        "DM_KMS_WORKER_TOKEN",
        "DM_KMS_API_SPREAD_ALERT",
        "DM_KMS_API_SPREAD_LIMIT",
        "DM_KMS_CANARY_FAMILIES",
        "DM_KMS_RATE_LIMIT_PER_MIN",
        "DM_ENVIRONMENT",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DM_MASTER_KEY", b64(secrets.token_bytes(32)))
    monkeypatch.setenv("DM_KMS_SERVICE_TOKEN", SERVICE_TOKEN)
    monkeypatch.setenv("DM_KMS_WORKER_TOKEN", WORKER_TOKEN)
    monkeypatch.setenv("DM_KMS_PROBE_TOKEN", PROBE_TOKEN)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    spec = importlib.util.spec_from_file_location(f"kms_d5_{uuid.uuid4().hex}", _KMS_MAIN)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def request_wrap(client, token: str, aad: bytes, value: bytes = bytes(32), **fields):
    return client.post(
        "/wrap",
        json={"dek": b64(value), "aad": b64(aad), **fields},
        headers={"Authorization": f"Bearer {token}"},
    )


def request_unwrap(client, token: str, aad: bytes, wrapped: str, **fields):
    return client.post(
        "/unwrap",
        json={"wrapped": wrapped, "aad": b64(aad), **fields},
        headers={"Authorization": f"Bearer {token}"},
    )


def request_mac(client, token: str, family: int, **headers: str):
    """Authenticate a family's public key: the one call that spends a family's own budget."""
    return client.post(
        "/pub-vault/mac",
        json={"family_id": str(uuid.UUID(int=family)), "pub_key": b64(bytes(1216))},
        headers={"Authorization": f"Bearer {token}", **headers},
    )


def exhaust_patient_and_identity(client) -> dict[str, int]:
    """Spend 5,400 patient and 540 identity operations through REAL requests (nine families,
    nine TOTP owners), counting only what the service admitted."""
    counts = {"patient": 0, "identity": 0}
    for n in range(1, 10):
        for _ in range(600):
            counts["patient"] += request_mac(client, SERVICE_TOKEN, n).status_code == 200
    for n in range(1, 10):
        for _ in range(60):
            counts["identity"] += request_wrap(client, WORKER_TOKEN, totp_aad(n)).status_code == 200
    return counts


class ArmedKMS:
    """The configured key service, refusing every call for a family, a connector or a login with
    ``KMSBusy`` while armed.

    Adapter tests inject ONLY the remote refusal (``retry_after`` seconds) and
    run the real API/service/worker entrypoint around it."""

    def __init__(self, inner: Any, retry_after: int = 7) -> None:
        self._inner = inner
        self.retry_after = retry_after
        self.armed = False
        self.times: int | None = None  # refusals before disarming; None = while armed
        self.refused = 0

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def admit(self) -> None:
        if self.armed:
            from app.security.kms import KMSBusy

            self.refused += 1
            if self.times is not None and self.refused >= self.times:
                self.armed = False  # a transient refusal: the next call is admitted
            raise KMSBusy(self.retry_after)

    async def wrap_async(self, *args: Any, **kwargs: Any) -> bytes:
        self.admit()
        return await self._inner.wrap_async(*args, **kwargs)

    async def unwrap_async(self, *args: Any, **kwargs: Any) -> bytes:
        self.admit()
        return await self._inner.unwrap_async(*args, **kwargs)


def install_armed_kms(monkeypatch: pytest.MonkeyPatch) -> ArmedKMS:
    """Route every key-service call through an :class:`ArmedKMS` (the ``armed_kms`` fixture)."""
    from app.security import kms
    from app.security.khs_client import KhsClient

    proxy = ArmedKMS(kms.get_kms())
    monkeypatch.setattr(kms, "_kms", proxy)
    for name in ("compute_pub_vault_mac", "verify_pub_vault_mac"):
        real = getattr(KhsClient, name)

        async def call(self: Any, *args: Any, _real: Any = real, **kwargs: Any) -> Any:
            proxy.admit()
            return await _real(self, *args, **kwargs)

        monkeypatch.setattr(KhsClient, name, call)
    return proxy
