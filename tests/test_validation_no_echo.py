"""Validation responses identify invalid fields without echoing submitted secrets."""

from __future__ import annotations

import json
import uuid

import pytest
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.schemas.inbound_mail import InboxFileRequest
from tests.account_acceptance import valid_acceptance


def _assert_no_echo(errors: list[dict], body: str, secret: str) -> None:
    # Avoid printing even fake passwords in assertion diagnostics on the RED run.
    if any("input" in error for error in errors):
        pytest.fail("validation response includes submitted input")
    if secret in body:
        pytest.fail("validation response echoes a submitted secret")


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid_field", ["password", "email"])
async def test_register_validation_never_echoes_password(client, invalid_field: str) -> None:
    secret = "tiny-pw" if invalid_field == "password" else "fake-valid-password-123"
    response = await client.post(
        "/auth/register",
        json={
            "email": "invalid" if invalid_field == "email" else "validation@example.com",
            "password": secret,
            "display_name": "Validation",
            "family_name": "Validation",
            "country": "GB",
            "acceptance": valid_acceptance(),
        },
    )

    assert response.status_code == 422
    if invalid_field == "password":
        # Password length is a screening refusal, not a schema error.
        assert secret not in response.text
        assert response.json()["detail"] == {
            "code": "password_length",
            "field": "password",
            "message": "Use 12 to 256 characters.",
        }
        return
    errors = response.json()["detail"]
    _assert_no_echo(errors, response.text, secret)
    assert errors[0]["loc"] == ["body", "email"]
    assert errors[0]["type"] == "value_error"
    assert errors[0]["msg"]


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid_case", ["oversized_parts", "invalid_password"])
async def test_inbox_validation_never_echoes_attachment_password(invalid_case: str) -> None:
    test_app = FastAPI()
    test_app.add_exception_handler(
        RequestValidationError, app.exception_handlers[RequestValidationError]
    )

    @test_app.post("/file")
    async def file_item(body: InboxFileRequest) -> dict[str, bool]:
        return {"filed": True}

    secret = "s3cret-pw" if invalid_case == "oversized_parts" else "s3cret-pw" + "x" * 248
    parts = [
        {"part_id": str(i), "password": secret}
        for i in range(21 if invalid_case == "oversized_parts" else 1)
    ]
    async with AsyncClient(transport=ASGITransport(app=test_app), base_url="http://test") as client:
        response = await client.post("/file", json={"member_id": str(uuid.uuid4()), "parts": parts})

    assert response.status_code == 422
    errors = response.json()["detail"]
    _assert_no_echo(errors, response.text, secret)
    assert errors[0]["loc"] == (
        ["body", "parts"] if invalid_case == "oversized_parts" else ["body", "parts", 0, "password"]
    )
    assert errors[0]["type"] == (
        "too_long" if invalid_case == "oversized_parts" else "string_too_long"
    )
    assert errors[0]["msg"]
    assert errors[0]["ctx"]["max_length"] == (20 if invalid_case == "oversized_parts" else 256)


@pytest.mark.asyncio
async def test_validation_context_keeps_non_finite_float_handling() -> None:
    secret = "fake-validation-secret"
    handler = app.exception_handlers[RequestValidationError]
    response = await handler(
        Request({"type": "http", "path": "/validation-test", "headers": []}),
        RequestValidationError(
            [
                {
                    "type": "value_error",
                    "loc": ("body", "amount"),
                    "msg": "Invalid amount",
                    "input": secret,
                    "ctx": {"limit": float("inf"), "sample": float("nan")},
                }
            ]
        ),
    )

    assert response.status_code == 422
    body = response.body.decode()
    errors = json.loads(body)["detail"]
    _assert_no_echo(errors, body, secret)
    assert errors == [
        {
            "type": "value_error",
            "loc": ["body", "amount"],
            "msg": "Invalid amount",
            "ctx": {"limit": "inf", "sample": "nan"},
        }
    ]
