"""One safe 429 vocabulary, including legacy and mounted API responses."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, Field
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send


class RetryDetail(BaseModel):
    # ``person_creation_limit`` keeps its fixed sentence; clients append the wait.
    code: Literal["rate_limited", "mail_rate_limited", "person_creation_limit"]
    message: str
    retry_after_seconds: int = Field(gt=0)
    next_action: Literal["retry", "security_check", "email_link"] | None = None
    email_link_available: bool | None = None


class RateLimitError(BaseModel):
    detail: RetryDetail


class SecurityStoreDetail(BaseModel):
    code: Literal["security_store_unavailable", "resource_busy", "kdf_busy", "zip_busy"]
    message: str


class SecurityStoreError(BaseModel):
    detail: SecurityStoreDetail


class SecurityHoldDetail(BaseModel):
    code: Literal["security_hold"]
    message: str
    retry_after_seconds: int = Field(gt=0)


class SecurityHoldError(BaseModel):
    detail: SecurityHoldDetail


class PayloadDetail(BaseModel):
    code: Literal["payload_too_large", "invalid_credential"]
    message: str


class PayloadError(BaseModel):
    detail: PayloadDetail


SECURITY_HOLD_RESPONSES: dict[int | str, dict[str, Any]] = {
    403: {
        "description": "This change waits until the device has been signed in for an hour.",
        "model": SecurityHoldError,
    },
}
AUTH_RESPONSES: dict[int | str, dict[str, Any]] = {
    400: {"description": "The credential or ceremony could not be verified."},
    413: {
        "description": "The request or decoded credential exceeds its size limit.",
        "model": PayloadError,
    },
    429: {"description": "Wait for Retry-After before retrying.", "model": RateLimitError},
    503: {
        "description": "Security admission is temporarily unavailable; retry after Retry-After.",
        "model": SecurityStoreError,
    },
}


def retry_after_seconds(headers: Mapping[str, str], default: int = 60) -> int:
    value = next((v for k, v in headers.items() if k.lower() == "retry-after"), "")
    # HTTP date, negative, zero, float and malformed values use the legacy default.
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        try:
            seconds = int(value)
            if seconds > 0:
                return seconds
        except ValueError:
            pass
    return default


def rate_limit_response(
    exc: HTTPException, *, legacy_error: dict[str, Any] | None = None
) -> JSONResponse:
    seconds = retry_after_seconds(exc.headers or {})
    raw: dict[str, Any] = exc.detail if isinstance(exc.detail, dict) else {}
    code = raw.get("code")
    if not isinstance(code, str) or code not in {
        "rate_limited",
        "mail_rate_limited",
        "person_creation_limit",
    }:
        code = "rate_limited"
    if code == "person_creation_limit":
        from app.schemas.quota import QUOTA_MESSAGES

        message = QUOTA_MESSAGES[code]
    else:
        message = f"Please wait {seconds} seconds and try again."
    detail = {"code": code, "message": message, "retry_after_seconds": seconds}
    if isinstance(raw.get("next_action"), str) and raw["next_action"] in {
        "retry",
        "security_check",
        "email_link",
    }:
        detail["next_action"] = raw["next_action"]
    if type(raw.get("email_link_available")) is bool:
        detail["email_link_available"] = raw["email_link_available"]
    body = {"detail": detail}
    if legacy_error is not None:
        body["error"] = {"code": code, "message": message}
    headers = {
        k: v
        for k, v in (exc.headers or {}).items()
        if k.lower() not in {"content-length", "content-type", "retry-after", "cache-control"}
    }
    return JSONResponse(
        body, 429, headers={**headers, "Retry-After": str(seconds), "Cache-Control": "no-store"}
    )


class RateLimitResponses:
    """Normalize returned responses too; exceptions alone miss middleware producers."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        start: Message | None = None
        chunks = bytearray()

        async def normalized(message: Message) -> None:
            nonlocal start
            if message["type"] == "http.response.start" and message["status"] == 429:
                start = message
                return
            if start is not None and message["type"] == "http.response.body":
                if len(chunks) + len(message.get("body", b"")) <= 65536:
                    chunks.extend(message.get("body", b""))
                if not message.get("more_body", False):
                    try:
                        body = json.loads(chunks)
                    except (ValueError, UnicodeError):
                        body = {}
                    body = body if isinstance(body, dict) else {}
                    response = rate_limit_response(
                        HTTPException(
                            429,
                            body.get("detail"),
                            headers={
                                **dict(Headers(raw=start["headers"])),
                                "Retry-After": str(
                                    retry_after_seconds(dict(Headers(raw=start["headers"])))
                                ),
                            },
                        ),
                        legacy_error=body.get("error")
                        if isinstance(body.get("error"), dict)
                        else None,
                    )
                    await send(
                        {
                            "type": "http.response.start",
                            "status": 429,
                            "headers": response.raw_headers,
                        }
                    )
                    await send({"type": "http.response.body", "body": response.body})
                return
            await send(message)

        await self.app(scope, receive, normalized)
