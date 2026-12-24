"""The recovery service, run inside a test's own process."""

from __future__ import annotations

import datetime

import pytest
from httpx import ASGITransport
from pydantic import SecretStr


@pytest.fixture
async def hsm(monkeypatch):
    """The recovery service in this process, on a clock the test moves by hand. It runs on a
    generated seed and token, but as the untouched development stack: no relay, so its warnings
    need not be delivered unless a test sets DM_ENVIRONMENT. The real-deployment rule is pinned
    in ``test_tno_recovery_service_client.py``."""
    from app.config import get_settings
    from app.services.recovery_hsm_client import (
        RecoveryHsmClient,
        get_recovery_hsm_client,
        set_recovery_hsm_client_for_tests,
    )
    from recovery_hsm.main import RecoveryHsmState, create_recovery_hsm_app

    clock = [int(datetime.datetime.now(datetime.UTC).timestamp())]
    token = "hsm-service-token-" + "e" * 32
    monkeypatch.setattr("recovery_hsm.main._published_dev_pair", lambda _seed, _token: True)
    # Patch the live Settings: clearing the cache would drop every other fixture's settings
    # patch (the per-test erasure ledger directory among them) for the rest of the test.
    monkeypatch.setattr(get_settings(), "recovery_hsm_token", SecretStr(token))
    app = create_recovery_hsm_app(
        RecoveryHsmState(
            seed=b"\x24" * 32, service_token=token, db_path=":memory:", clock=lambda: clock[0]
        )
    )
    previous = get_recovery_hsm_client()
    set_recovery_hsm_client_for_tests(RecoveryHsmClient(transport=ASGITransport(app=app)))
    try:
        yield clock
    finally:
        set_recovery_hsm_client_for_tests(previous)


@pytest.fixture
def patient_hsm(hsm, monkeypatch):
    """The same service for a test that is not about its clock: every release it is asked for
    has waited the minute the service insists on."""
    from app.services.recovery_hsm_client import RecoveryHsmClient

    release = RecoveryHsmClient.release_breakglass_share_b

    async def after_a_minute(self, *args, **kwargs):
        hsm[0] += 61
        return await release(self, *args, **kwargs)

    monkeypatch.setattr(RecoveryHsmClient, "release_breakglass_share_b", after_a_minute)
    return hsm
