"""The public developer API data plane.

Mounted as a SEPARATE FastAPI sub-app at /api/v1 in app/main.py. Its direct
OpenAPI schema is decoupled from the internal contract used by client codegen.
Docs registration is disabled unless opted in during development; the root app
guard denies HTTP docs even then, including mounted aliases. Direct codegen works.

Every handler is a thin adapter: authenticate via a personal access token
(``ApiCaller``, resolved from ``Authorization: Bearer dmk_…`` — app.deps
resolve_api_caller/require_scope), then either call the SAME app.api.* endpoint
function the session-authenticated routers use (reusing 100% of the encryption/
audit/realtime logic — no parallel write path), or, where Tier-2
(exclude_from_processing) filtering must differ from the in-app view (records,
supplements), a small dedicated read path.
"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.base import BaseHTTPMiddleware

from app.api.restore_gate import RESTORE_REFUSALS, restore_refusal_handler
from app.api.v1 import (
    core,
    documents,
    events,
    labs,
    measurements,
    oauth,
    records,
    supplements,
)
from app.api.v1.state import get_v1_redis
from app.config import get_settings
from app.mcp_patient import server as mcp_patient_server
from app.observability.recent_errors import describe
from app.schemas.foreground import KMS_BUSY_CODE, KMS_BUSY_MESSAGE, kms_busy_headers
from app.security.kms import KMSBusy
from app.services.measurement import MeasurementDataUnreadable, MeasurementReadTooLarge
from app.services.measurement_units import MeasurementRefusal
from app.services.retry_errors import rate_limit_response

settings = get_settings()
api_v1 = FastAPI(
    title="DossierMD API",
    version="1",
    docs_url="/docs" if settings.docs_enabled else None,
    redoc_url="/redoc" if settings.docs_enabled else None,
    openapi_url="/openapi.json" if settings.docs_enabled else None,
    description=(
        "Public developer API for integrating your own DossierMD data with your own "
        "scripts and tools. See the in-app Help Center 'Using the DossierMD API' article "
        "for a quickstart. Authenticate with a personal access token minted in "
        "Settings -> Advanced -> Developer on the web or Settings -> Advanced -> API keys "
        "on Android or iOS: `Authorization: Bearer dmk_...`."
    ),
)


for _refusal in RESTORE_REFUSALS:
    # The sub-app's own error middleware would otherwise answer a plain 500.
    api_v1.add_exception_handler(_refusal, restore_refusal_handler)


@api_v1.exception_handler(Exception)
async def _json_internal_error(request: Request, exc: Exception) -> JSONResponse:
    """The root app's JSON 500 in the v1 envelope: the sub-app's own error middleware would
    otherwise answer ``text/plain``. It re-raises after sending, so the outer middlewares
    still record the failure and add their headers."""
    return JSONResponse(
        status_code=500,
        content={"error": {"code": "error", "message": "Internal Server Error"}},
        headers={"Cache-Control": "no-store"},
    )


@api_v1.exception_handler(MeasurementDataUnreadable)
async def _measurement_data_unreadable(
    request: Request, exc: MeasurementDataUnreadable
) -> JSONResponse:
    return JSONResponse(
        status_code=409,
        content={
            "error": {
                "code": "measurement_data_unreadable",
                "message": "Measurement data could not be read",
            }
        },
        headers={"Cache-Control": "no-store"},
    )


@api_v1.exception_handler(KMSBusy)
async def _kms_busy(request: Request, exc: KMSBusy) -> JSONResponse:
    """The same retryable 503 as the root app, in the v1 error envelope."""
    request.state.failure = describe(exc)
    return JSONResponse(
        status_code=503,
        content={"error": {"code": KMS_BUSY_CODE, "message": KMS_BUSY_MESSAGE}},
        headers=kms_busy_headers(exc.retry_after_seconds),
    )


@api_v1.exception_handler(MeasurementReadTooLarge)
async def _raw_window_too_large(request: Request, exc: MeasurementReadTooLarge) -> JSONResponse:
    from app.schemas.read_budgets import RAW_READING_CAP, RAW_WINDOW_TOO_LARGE_MESSAGE

    return JSONResponse(
        status_code=422,
        content={
            "error": {
                "code": "raw_window_too_large",
                "message": RAW_WINDOW_TOO_LARGE_MESSAGE,
                "max_readings": RAW_READING_CAP,
            }
        },
        headers={"Cache-Control": "no-store"},
    )


# The sentences a token gets for the key boundary's 428 codes; the error guide
# (devdocs handle-errors.mdx, "Specific codes") lists the same codes.
_VAULT_REFUSAL_MESSAGES = {
    "vault_pending_batches": (
        "Too much data added without the family key is waiting. "
        "A member opening the app clears it; do not retry in a loop."
    ),
    "vault_key_epoch_mismatch": (
        "This family's keys changed after the token was made. Ask for a new token."
    ),
    "vault_locked": (
        "This token holds no copy of the family key, so it cannot open this family's data. "
        "Ask for a new token."
    ),
}
_VAULT_REFUSAL_FALLBACK = "The server could not open this family's data for this request."


@api_v1.exception_handler(StarletteHTTPException)
async def _stable_error_shape(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    """One stable JSON error shape across the public surface:
    ``{"error": {"code": ..., "message": ...}}``. FastAPI's HTTPException subclasses
    Starlette's, so this catches both."""
    if exc.status_code == 429:
        return rate_limit_response(exc, legacy_error={})
    if exc.status_code >= 500:
        request.state.failure = describe(exc)
    from app.schemas.measurement_reference import MeasurementRefusalOut

    if isinstance(exc.detail, dict) and exc.detail.get("code") == "measurement_window_invalid":
        from app.schemas.measurement_window import MeasurementWindowErrorOut

        detail = MeasurementWindowErrorOut.model_validate(exc.detail).model_dump()
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": detail, "detail": detail},
            headers={"Cache-Control": "no-store"},
        )
    if isinstance(exc.detail, dict) and exc.detail.get("code") in {
        "invalid_history_cursor",
        "history_page_too_large",
    }:
        # The published HistoryReadErrorOut detail, kept rather than stringified.
        from app.schemas.read_budgets import HistoryReadErrorDetail

        detail = HistoryReadErrorDetail.model_validate(exc.detail).model_dump()
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": detail, "detail": detail},
            headers={"Cache-Control": "no-store"},
        )
    if isinstance(exc.detail, dict) and exc.detail.get("code") in {
        "measurement_unit_unsupported",
        "measurement_value_out_of_bounds",
    }:
        detail = MeasurementRefusalOut.model_validate(exc.detail).model_dump(exclude_unset=True)
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": {"code": detail["code"], "message": "Measurement entry refused"},
                "detail": detail,
            },
            headers={"Cache-Control": "no-store"},
        )
    headers = getattr(exc, "headers", None) or {}
    if (
        exc.status_code == 428
        and isinstance(exc.detail, dict)
        and isinstance(exc.detail.get("code"), str)
    ):
        # The key boundary's refusals (app/security/grant_context.py) name why the family
        # could not be opened. Keep that code; their own sentences tell an app holding the
        # keys to retry, which a token cannot do, so a token gets one written for it.
        code = exc.detail["code"]
        return JSONResponse(
            status_code=428,
            content={
                "error": {
                    "code": code,
                    "message": _VAULT_REFUSAL_MESSAGES.get(code, _VAULT_REFUSAL_FALLBACK),
                }
            },
            headers={**headers, "Cache-Control": "no-store"},
        )
    code = {
        401: "unauthorized",
        403: "forbidden",
        404: "not_found",
        409: "conflict",
        410: "gone",
        413: "payload_too_large",
        422: "validation_error",
        429: "rate_limited",
    }.get(exc.status_code, "error")
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": {"code": code, "message": str(exc.detail)}},
        headers={**headers, "Cache-Control": "no-store"},
    )


from parser_runner.contract import ParserCode, ParserFailure, failure_status  # noqa: E402


@api_v1.exception_handler(ParserFailure)
async def _parser_error_shape(request: Request, exc: ParserFailure) -> JSONResponse:
    request.state.failure = describe(exc)
    status = failure_status(exc.code)
    headers = {"Cache-Control": "no-store"}
    if status == 503:
        headers["Retry-After"] = "1" if exc.code == ParserCode.parser_busy else "5"
    # Keep the PAT error envelope; only parser refusals gain their specific machine code.
    if status == 422:
        return await _stable_error_shape(request, StarletteHTTPException(status, exc.code.value))
    return JSONResponse({"error": exc.detail}, status_code=status, headers=headers)


@api_v1.exception_handler(MeasurementRefusal)
async def _measurement_refusal(request: Request, exc: MeasurementRefusal) -> JSONResponse:
    from app.schemas.measurement_reference import MeasurementRefusalOut

    detail = MeasurementRefusalOut.model_validate(exc.detail).model_dump(exclude_unset=True)
    return await _stable_error_shape(request, StarletteHTTPException(422, detail))


@api_v1.exception_handler(RequestValidationError)
async def _stable_validation_error_shape(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    """Name each failing field and why, never what was sent: ``exc.errors()`` carries the
    submitted ``input`` (and ``ctx`` can quote it), which on this surface is PHI."""
    from app.schemas.measurement_reference import measurement_refusal_from_errors

    refusal = measurement_refusal_from_errors(exc.errors())
    if refusal is not None:
        return JSONResponse(
            status_code=422,
            content={
                "error": {"code": refusal["code"], "message": "Measurement entry refused"},
                "detail": refusal,
            },
            headers={"Cache-Control": "no-store"},
        )
    message = "; ".join(
        f"{'.'.join(str(part) for part in error.get('loc', ()))}: {error.get('msg', '')}"
        for error in exc.errors()
    )
    return JSONResponse(
        status_code=422,
        content={"error": {"code": "validation_error", "message": message}},
        headers={"Cache-Control": "no-store"},
    )


class _HeadersAndUsageMiddleware(BaseHTTPMiddleware):
    """Every /api/v1 response: `Cache-Control: no-store` (PHI),
    `X-RateLimit-*` (from the status resolve_api_caller stashed on request.state),
    and best-effort usage metering (a Redis counter per token per day — see
    app.services.api_key.record_usage)."""

    async def dispatch(self, request: Request, call_next):  # type: ignore[override]
        response = await call_next(request)
        response.headers.setdefault("Cache-Control", "no-store")
        rl = getattr(request.state, "api_rate_limit", None)
        if rl is not None:
            response.headers["X-RateLimit-Limit"] = str(rl.limit)
            response.headers["X-RateLimit-Remaining"] = str(rl.remaining)
            response.headers["X-RateLimit-Reset"] = str(rl.reset)
        key_id = getattr(request.state, "api_key_id", None)
        if key_id is not None:
            from app.services.api_key import record_usage

            await record_usage(get_v1_redis(), key_id, is_error=response.status_code >= 400)
        return response


api_v1.add_middleware(_HeadersAndUsageMiddleware)

api_v1.include_router(core.router)
api_v1.include_router(measurements.router)
api_v1.include_router(records.router)
api_v1.include_router(supplements.router)
api_v1.include_router(events.router)
api_v1.include_router(documents.router)
api_v1.include_router(labs.router)
# The patient MCP connector's OAuth authorization server (anonymous; app/api/v1/oauth.py).
api_v1.include_router(oauth.router)
# The patient MCP connector's endpoint, POST /api/v1/mcp (app/mcp_patient/server.py).
api_v1.include_router(mcp_patient_server.router)
