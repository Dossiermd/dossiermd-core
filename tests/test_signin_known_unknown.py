"""Sign-in start on the real key-service app: the answer never says whether an address has an
account, and a busy key service keeps its retry time."""

from __future__ import annotations

import uuid

import httpx
import pytest
from pydantic import SecretStr

from app.config import get_settings
from app.security.khs_client import get_khs_client
from app.security.opaque import b64u_decode, b64u_encode, opaque_client_start_login
from kms.budgets import BudgetBusy
from tests.kms_cases import SERVICE_TOKEN, load_service
from tests.test_tno_account_support import register_start
from tests.test_tno_opaque_auth import _opaque_login_helper, _opaque_register_helper


@pytest.fixture
async def key_service(client, monkeypatch):
    """The api on the real key-service app, as on an install that runs it."""
    module = load_service(monkeypatch)
    khs = get_khs_client()
    transport = httpx.ASGITransport(app=module.app)
    async with httpx.AsyncClient(transport=transport) as http:

        async def _http() -> httpx.AsyncClient:
            return http

        monkeypatch.setattr(khs, "_is_service", lambda: True)
        monkeypatch.setattr(khs, "_base_url", lambda: "http://kms:8002")
        monkeypatch.setattr(khs, "_headers", lambda: {"Authorization": f"Bearer {SERVICE_TOKEN}"})
        monkeypatch.setattr(khs, "_http", _http)
        yield module


def _long_address(local: str) -> str:
    return f"{local * 30}@{'d' * 60}.{'e' * 60}.example.com"


async def _login_start(client, email: str) -> httpx.Response:
    state = opaque_client_start_login("Any-Password-Here-1!", user_identity=email)
    return await client.post(
        "/auth/opaque/login/start", json={"email": email, "ke1": b64u_encode(state.ke1)}
    )


def _shape(response: httpx.Response) -> tuple:
    """Everything an answer shows apart from its per-request values."""
    body = response.json()
    if response.status_code == 200:
        body = {name: len(value) for name, value in body.items()}
    # A request id differs on every answer, so only its presence counts.
    headers = {k: v for k, v in response.headers.items() if k != "x-request-id"}
    return response.status_code, body, headers


@pytest.mark.parametrize("long", [False, True])
async def test_login_start_answers_a_known_and_an_unknown_address_alike(
    client, key_service, monkeypatch, long
):
    known = _long_address("ab") if long else "known@example.com"
    unknown = _long_address("xy") if long else "other@example.com"
    assert (len(known) > 128) is long and len(known) == len(unknown)
    await _opaque_register_helper(client, email=known, password="Known-Strong-Password-12!")

    sent = []
    evaluate = key_service._oprf_evaluate
    monkeypatch.setattr(
        key_service, "_oprf_evaluate", lambda body: sent.append(body) or evaluate(body)
    )
    answers = [await _login_start(client, email) for email in (known, unknown, unknown)]
    assert answers[0].status_code == 200
    assert _shape(answers[0]) == _shape(answers[1])

    real, dummy, again = sent
    assert (real.is_dummy, dummy.is_dummy) == (False, True)
    # The unknown address goes out as an id like a real account's, stable per address.
    assert str(uuid.UUID(dummy.user_ref)) == dummy.user_ref != real.user_ref
    assert again.user_ref == dummy.user_ref


async def test_a_busy_key_service_keeps_its_retry_time_at_login_start(
    client, key_service, monkeypatch
):
    await _opaque_register_helper(
        client, email="known@example.com", password="Known-Strong-Password-12!"
    )

    def busy(key):
        raise BudgetBusy(17)

    with monkeypatch.context() as patched:
        patched.setattr(key_service._BUDGETS, "admit", busy)
        # More refusals than the account's attempt budget: a refusal is no attempt.
        for _ in range(12):
            answers = [
                await _login_start(client, email)
                for email in ("known@example.com", "other@example.com")
            ]
            assert _shape(answers[0]) == _shape(answers[1])
            assert answers[0].status_code == 503
            assert answers[0].json() == {"detail": {"code": "kms_busy", "message": "This is busy."}}
            assert answers[0].headers["Retry-After"] == "17"
    code, _, _ = await _opaque_login_helper(
        client, email="known@example.com", password="Known-Strong-Password-12!"
    )
    assert code == 200


async def test_a_busy_key_service_costs_a_sign_up_neither_its_wait_nor_its_code(
    client, key_service, mail, verification_on, monkeypatch
):
    def busy(key):
        raise BudgetBusy(17)

    email = "new@example.com"
    with monkeypatch.context() as patched:
        patched.setattr(key_service._BUDGETS, "admit", busy)
        refused, _ = await register_start(client, email=email, password="New-Strong-Password-12!")
    assert refused.status_code == 503, refused.text
    assert refused.json()["detail"]["code"] == "kms_busy"
    assert refused.headers["Retry-After"] == "17"

    # The refused attempt mailed nothing, so it does not hold back the retry's code.
    again, _ = await register_start(client, email=email, password="New-Strong-Password-12!")
    assert again.status_code == 200, again.text
    await mail.flush()
    assert "Your DossierMD code" in mail.to(email)[-1]["subject"]


async def test_the_unknown_address_answers_outlive_a_new_jwt_secret(
    client, key_service, monkeypatch
):
    """A real account's evaluated element survives a new secret, so an unknown address's must."""
    ke1 = b64u_encode(
        opaque_client_start_login("Any-Password-1!", user_identity="other@example.com").ke1
    )

    async def evaluated() -> bytes:
        answer = await client.post(
            "/auth/opaque/login/start", json={"email": "other@example.com", "ke1": ke1}
        )
        assert answer.status_code == 200, answer.text
        return b64u_decode(answer.json()["ke2"])[:33]  # the evaluated element leads KE2

    before = await evaluated()
    monkeypatch.setattr(get_settings(), "jwt_secret", SecretStr("another-secret-" * 4))
    assert await evaluated() == before
