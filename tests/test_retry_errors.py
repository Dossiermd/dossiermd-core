"""Every 429 has one safe retry contract, including direct ASGI responses."""

import json
from unittest.mock import AsyncMock

import httpx
import pytest
from starlette.exceptions import HTTPException

from tests.source_roots import python_sources


@pytest.mark.parametrize(
    "detail,headers,seconds",
    [
        ("private input", None, 60),
        ("private input", {"Retry-After": "7"}, 7),
        (
            {"code": "mail_rate_limited", "message": "private input", "input": "secret"},
            {"Retry-After": "2"},
            2,
        ),
        ({"retry_after_seconds": 1}, {"Retry-After": "120"}, 120),
        ({"code": "unknown", "next_action": "evil"}, {"Retry-After": "-1"}, 60),
        ({"message": "private input"}, {"retry-after": "0"}, 60),
    ],
)
def test_all_429s_have_canonical_body(detail, headers, seconds):
    from app.services.retry_errors import rate_limit_response

    response = rate_limit_response(HTTPException(429, detail, headers=headers))
    body = json.loads(response.body)
    assert response.headers["Retry-After"] == str(seconds)
    assert body["detail"]["retry_after_seconds"] == seconds
    assert body["detail"]["code"] in {"rate_limited", "mail_rate_limited"}
    assert isinstance(body["detail"]["message"], str)
    assert "private input" not in response.body.decode()
    assert "input" not in body["detail"]
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.asyncio
async def test_actual_cors_errors_expose_retry_after(client, monkeypatch):
    from app.api import auth
    from app.services.ratelimit import security_store_unavailable

    monkeypatch.setattr(auth, "auth_admit", AsyncMock(side_effect=security_store_unavailable()))
    response = await client.post(
        "/auth/login",
        json={"email": "cors@example.com", "password": "bad"},
        headers={"Origin": "http://localhost:7401"},
    )
    assert response.status_code == 503
    assert "retry-after" in response.headers["access-control-expose-headers"].lower()
    response = await client.get("/health", headers={"Origin": "http://localhost:7401"})
    assert "retry-after" in response.headers["access-control-expose-headers"].lower()


@pytest.mark.asyncio
async def test_direct_middleware_429_is_normalized():
    from app.services.retry_errors import RateLimitResponses

    async def source(scope, receive, send):
        from starlette.responses import JSONResponse

        await JSONResponse({"error": {"code": "rate_limited", "message": "secret"}}, 429)(
            scope, receive, send
        )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=RateLimitResponses(source)), base_url="http://test"
    ) as client:
        r = await client.get("/")
    assert r.status_code == 429
    assert r.headers["Retry-After"] == "60"
    assert r.json()["detail"]["retry_after_seconds"] == 60
    assert "secret" not in r.text


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [401, 403])
async def test_session_rejections_are_unchanged(code):
    from app.services.retry_errors import RateLimitResponses

    async def source(scope, receive, send):
        from starlette.responses import JSONResponse

        await JSONResponse({"detail": "unchanged"}, code, headers={"X-Test": "kept"})(
            scope, receive, send
        )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=RateLimitResponses(source)), base_url="http://test"
    ) as client:
        r = await client.get("/")
    assert r.status_code == code
    assert r.json() == {"detail": "unchanged"}
    assert r.headers["x-test"] == "kept"


@pytest.mark.asyncio
async def test_mounted_pat_keeps_legacy_error():
    from app.api.v1 import _stable_error_shape

    r = await _stable_error_shape(None, HTTPException(429, "secret", headers={"Retry-After": "9"}))
    body = json.loads(r.body)
    assert body["error"]["code"] == "rate_limited"
    assert body["error"]["message"] == body["detail"]["message"]
    assert body["detail"]["retry_after_seconds"] == 9


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_production_requires_configured_redis(environment):
    from app.config import Settings

    with pytest.raises(RuntimeError, match="DM_REDIS_URL"):
        Settings(environment=environment, redis_url=" ").validate_for_production()


def durationless_producers(source, module):
    """Resolve status constants and imported constructor aliases, preserving exact call shape."""
    import ast

    tree = ast.parse(source)
    names = {
        "HTTPException": "HTTPException",
        "JSONResponse": "JSONResponse",
        "Response": "Response",
    }
    assignments = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                names[alias.asname or alias.name] = alias.name
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                if isinstance(target, ast.Name) and node.value is not None:
                    assignments.setdefault(target.id, []).append(node.value)

    def is_429(node, seen=frozenset()):
        if isinstance(node, ast.Constant):
            return node.value == 429
        if isinstance(node, ast.Name) and node.id not in seen:
            return names.get(node.id, node.id) == "HTTP_429_TOO_MANY_REQUESTS" or any(
                is_429(value, seen | {node.id}) for value in assignments.get(node.id, [])
            )
        return isinstance(node, ast.Attribute) and node.attr == "HTTP_429_TOO_MANY_REQUESTS"

    def constructors(node, seen=frozenset()):
        if isinstance(node, ast.Name) and node.id not in seen:
            result = {names.get(node.id, node.id)}
            for value in assignments.get(node.id, []):
                result |= constructors(value, seen | {node.id})
            return result
        return {node.attr} if isinstance(node, ast.Attribute) else set()

    result = []

    class Walk(ast.NodeVisitor):
        stack = []

        def visit_FunctionDef(self, node):
            self.stack.append(node.name)
            self.generic_visit(node)
            self.stack.pop()

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_ClassDef(self, node):
            self.stack.append(node.name)
            self.generic_visit(node)
            self.stack.pop()

        def visit_Call(self, node):
            possible = constructors(node.func) & {"HTTPException", "JSONResponse", "Response"}
            if possible:
                name = "HTTPException" if "HTTPException" in possible else next(iter(possible))
                status = next((v.value for v in node.keywords if v.arg == "status_code"), None)
                if status is None:
                    index = 0 if name == "HTTPException" else 1
                    status = node.args[index] if len(node.args) > index else None
                if is_429(status):
                    literals = {
                        n.value.lower()
                        for n in ast.walk(node)
                        if isinstance(n, ast.Constant) and isinstance(n.value, str)
                    }
                    if not ({"retry-after", "retry_after_seconds"} & literals):
                        result.append(
                            {
                                "callable": module + "." + ".".join(self.stack),
                                "shape": ast.unparse(node),
                            }
                        )
            self.generic_visit(node)

    Walk().visit(tree)
    return result


def test_no_new_durationless_429_producers():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    allowed = json.loads((root / "tests/snapshots/legacy-429-producers.json").read_text())
    current = []
    for path, module in python_sources(root):
        current.extend(durationless_producers(path.read_text(), module))
    assert all(row in allowed for row in current), [row for row in current if row not in allowed]


@pytest.mark.parametrize(
    "source",
    [
        'from fastapi import HTTPException as Refusal\nasync def endpoint():\n raise Refusal(429, "wait")',
        "from starlette import status as codes\nfrom starlette.responses import JSONResponse as Reply\ndef endpoint():\n return Reply({}, status_code=codes.HTTP_429_TOO_MANY_REQUESTS)",
        'from fastapi import HTTPException\nLIMITED = 429\ndef endpoint():\n raise HTTPException(status_code=LIMITED, detail="wait")',
        "from starlette.status import HTTP_429_TOO_MANY_REQUESTS as LIMIT\nfrom starlette.responses import Response as Reply\ndef endpoint():\n return Reply(status_code=LIMIT)",
    ],
)
def test_429_gate_detects_aliases_and_named_statuses(source):
    assert len(durationless_producers(source, "probe")) == 1


def test_429_gate_accepts_explicit_duration():
    assert not durationless_producers(
        'from fastapi import HTTPException\ndef endpoint():\n raise HTTPException(429, "wait", headers={"Retry-After": "2"})',
        "probe",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("environment", ["staging", "production"])
async def test_production_startup_refuses_unreachable_redis(monkeypatch, environment):
    from types import SimpleNamespace

    from fastapi import FastAPI

    from app import main
    from app.config import Settings
    from app.services.erasure import ledger

    monkeypatch.setattr(ledger, "startup_guard", AsyncMock())
    # The lifespan also runs the authority and session guards, which read the
    # database; these tests boot without one.
    monkeypatch.setattr("app.services.authority_repair.startup_guard", AsyncMock())
    monkeypatch.setattr("app.services.sessions.startup_guard", AsyncMock())
    monkeypatch.setattr(main, "engine", SimpleNamespace(dispose=AsyncMock()))
    monkeypatch.setattr(main, "_verify_master_key_loadable", lambda settings: None)
    settings = Settings(environment=environment, auto_create_schema=False)
    monkeypatch.setattr(Settings, "validate_for_production", lambda self: None)
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    monkeypatch.setattr(main, "_open_redis", AsyncMock(side_effect=ConnectionError("not logged")))
    with pytest.raises(RuntimeError, match="DM_REDIS_URL"):
        async with main.lifespan(FastAPI()):
            pytest.fail("production started without security admission")


@pytest.mark.parametrize(
    "source",
    [
        'from fastapi import HTTPException\nfrom starlette import status\nLIMIT = status.HTTP_429_TOO_MANY_REQUESTS\ndef endpoint():\n raise HTTPException(LIMIT,"wait")',
        'from fastapi import HTTPException\nFIRST = 429\nSECOND = FIRST\ndef endpoint():\n raise HTTPException(SECOND,"wait")',
        "from starlette.responses import JSONResponse\nReply = JSONResponse\nLIMIT = 429\ndef endpoint():\n return Reply({},LIMIT)",
    ],
)
def test_429_gate_resolves_assigned_status_and_constructor_aliases(source):
    assert len(durationless_producers(source, "probe")) == 1


def test_429_drops_unrecognized_structured_fields():
    from app.services.retry_errors import rate_limit_response

    response = rate_limit_response(
        HTTPException(
            429,
            {
                "code": {},
                "next_action": [],
                "message": {"input": "secret"},
                "email_link_available": "secret",
            },
        )
    )
    assert response.status_code == 429
    assert json.loads(response.body) == {
        "detail": {
            "code": "rate_limited",
            "message": "Please wait 60 seconds and try again.",
            "retry_after_seconds": 60,
        }
    }


def test_payload_error_schema_and_old_auth_request_bodies():
    from app.api.passkeys import LoginComplete, RegisterComplete
    from app.schemas import LoginRequest, RefreshRequest, TwoFAVerifyRequest
    from app.services.retry_errors import AUTH_RESPONSES, PayloadError

    assert (
        PayloadError.model_validate(
            {"detail": {"code": "payload_too_large", "message": "Request too large."}}
        ).detail.code
        == "payload_too_large"
    )
    assert (
        LoginRequest.model_validate(
            {"email": "old@example.com", "password": "old-password"}
        ).password
        == "old-password"
    )
    assert (
        RefreshRequest.model_validate({"refresh_token": "old-token"}).refresh_token == "old-token"
    )
    assert (
        TwoFAVerifyRequest.model_validate({"challenge": "old-challenge", "code": "000000"}).code
        == "000000"
    )
    assert LoginComplete.model_validate({"handle": "old-handle", "credential": {}}).credential == {}
    assert RegisterComplete.model_validate({"credential": {}}).name == "Passkey"
    assert all(row["description"] for row in AUTH_RESPONSES.values())
