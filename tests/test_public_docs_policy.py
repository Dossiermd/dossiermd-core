"""Docs are local opt-in only; public ingress never publishes them."""

import json
import logging
import os
import socket
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import NamedTuple
from urllib.parse import quote, unquote

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import create_app
from tests.edition import hosted

ROOT = Path(__file__).resolve().parents[1]
DOC_PATHS = (
    "/docs",
    "/redoc",
    "/openapi.json",
    "/docs/oauth2-redirect",
    "/api/v1/docs",
    "/api/v1/redoc",
    "/api/v1/openapi.json",
    "/api/v1/docs/oauth2-redirect",
)


@pytest.fixture(scope="module")
def docs_application():
    return create_app()


@pytest.mark.parametrize("method", ["GET", "HEAD", "POST", "OPTIONS", "PUT", "PATCH", "DELETE"])
@pytest.mark.parametrize("path", DOC_PATHS)
async def test_default_docs_are_absent(docs_application, path, method):
    async with AsyncClient(
        transport=ASGITransport(app=docs_application), base_url="http://test"
    ) as c:
        response = await c.request(method, path, follow_redirects=False)
    assert response.status_code == 404
    assert "location" not in response.headers
    assert "swagger" not in response.text.lower()


@pytest.mark.parametrize("method", ["GET", "POST", "OPTIONS"])
@pytest.mark.parametrize("path", ["/docs", "/api/v1/openapi.json", "/api/api/v1/whoami"])
async def test_docs_denial_is_access_logged_before_all_inner_work(
    path, method, monkeypatch, caplog
):
    from app import main

    application = create_app()

    async def unexpected_inner_work(*args, **kwargs):
        raise AssertionError("Denied docs must not enter CORS or inner middleware")

    stamp_calls = []
    stamp_security_headers = main._stamp_security_headers

    def stamp_denial_headers(headers, request_path, *, status_code=200):
        # The outer denial owns its fixed headers without entering the inner
        # response wrapper. It reuses the pure baseline helper exactly once.
        stamp_calls.append((request_path, status_code))
        stamp_security_headers(headers, request_path, status_code=status_code)

    monkeypatch.setattr(main.CORSMiddleware, "__call__", unexpected_inner_work)
    monkeypatch.setattr(main.RateLimitResponses, "__call__", unexpected_inner_work)
    monkeypatch.setattr(main, "_stamp_security_headers", stamp_denial_headers)
    logger = logging.getLogger("dossiermd.access")
    monkeypatch.setattr(logger, "handlers", [caplog.handler])
    monkeypatch.setattr(logger, "propagate", False)
    with caplog.at_level(logging.INFO, logger="dossiermd.access"):
        async with AsyncClient(
            transport=ASGITransport(app=application), base_url="https://test"
        ) as client:
            response = await client.request(
                method,
                path + "?record=PHI_SENTINEL",
                headers={
                    "Origin": "http://localhost:7401",
                    "Access-Control-Request-Method": "POST",
                    "Access-Control-Request-Headers": "X-DossierMD-CSRF",
                    "X-Session-Transport": "browser",
                    "Cookie": "fictional=COOKIE_SENTINEL",
                    "Authorization": "Bearer TOKEN_SENTINEL",
                },
            )
    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found"}
    assert stamp_calls == [(path, 404)]
    assert response.headers.get_list("cache-control") == ["no-store"]
    assert response.headers.get_list("x-frame-options") == ["DENY"]
    assert response.headers.get_list("x-content-type-options") == ["nosniff"]
    assert response.headers.get_list("referrer-policy") == ["no-referrer"]
    assert response.headers.get_list("vary") == ["Authorization"]
    assert "content-security-policy" not in response.headers
    assert "content-security-policy-report-only" not in response.headers
    assert "access-control-allow-origin" not in response.headers
    assert "location" not in response.headers
    assert "set-cookie" not in response.headers
    events = [json.loads(r.message) for r in caplog.records if r.name == "dossiermd.access"]
    assert len(events) == 1
    assert events[0]["route_template"] == "<unmatched>"
    assert events[0]["status"] == 404
    assert events[0]["method"] == method
    assert events[0]["request_id"] == response.headers["x-request-id"]
    assert all(
        secret not in caplog.text
        for secret in ("PHI_SENTINEL", "COOKIE_SENTINEL", "TOKEN_SENTINEL")
    )


@pytest.mark.parametrize(
    "environment,opt_in,enabled",
    [
        ("development", "false", False),
        ("development", "true", True),
        ("staging", "false", False),
        ("production", "false", False),
        ("staging", "true", False),
        ("production", "true", False),
        ("Development", "true", True),  # Settings lower-cases the name
    ],
)
def test_both_apps_use_the_same_explicit_opt_in(environment, opt_in, enabled):
    code = """
import asyncio, sys
from httpx import ASGITransport, AsyncClient
from app.config import get_settings
from app.main import app
from app.api.v1 import api_v1
expected = sys.argv[1] == 'true'
settings = get_settings()
assert settings.docs_enabled is expected
for application in (app, api_v1):
    assert application.docs_url == ('/docs' if expected else None)
    assert application.redoc_url == ('/redoc' if expected else None)
    assert application.openapi_url == ('/openapi.json' if expected else None)
    assert application.openapi()['paths']
if settings.environment in ('staging', 'production') and settings.development_docs:
    try:
        settings.validate_for_production()
    except RuntimeError as exc:
        assert 'DM_DEVELOPMENT_DOCS must be false outside development.' in str(exc)
    else:
        raise AssertionError('hosted docs opt-in accepted')
async def check():
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as c:
        for path in __import__('json').loads(sys.argv[2]):
            for method in ('GET', 'HEAD'):
                response = await c.request(method, path, follow_redirects=False)
                assert response.status_code == 404, (method, path, response.status_code)
                assert 'location' not in response.headers
asyncio.run(check())
"""
    env = {
        **os.environ,
        "DM_ENVIRONMENT": environment,
        "DM_DEVELOPMENT_DOCS": opt_in,
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": str(ROOT),
    }
    result = subprocess.run(  # noqa: S603 -- fixed interpreter/code and literal settings matrix
        [sys.executable, "-c", code, str(enabled).lower(), json.dumps(DOC_PATHS)],
        env=env,
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr


def test_cli_schema_generation_needs_no_http(tmp_path, monkeypatch):
    from scripts import export_openapi

    def no_socket(*args, **kwargs):
        raise AssertionError("CLI schema generation must not open a socket")

    monkeypatch.setattr(socket, "socket", no_socket)
    out = tmp_path / "openapi.json"
    monkeypatch.setattr(export_openapi, "OUT", out)
    export_openapi.main()
    schema = json.loads(out.read_text())
    assert "/auth/opaque/login/start" in schema["paths"]
    if hosted():  # openapi.json is the full edition's contract
        assert schema == json.loads((ROOT / "openapi.json").read_text())


EDGE_DOCS = (
    *DOC_PATHS[:4],
    "/api/docs",
    "/api/redoc",
    "/api/openapi.json",
    "/api/docs/oauth2-redirect",
    *DOC_PATHS[4:],
    "/api/api/v1",
    "/api/api/v1/whoami",
    "/api/api/v1/docs",
    "/api/api/v1/redoc",
    "/api/api/v1/openapi.json",
    "/api/api/v1/docs/oauth2-redirect",
)
# v2.11.9 — the reviewed Caddy base for the edge-docs gate.
CADDY_IMAGE = "caddy:2@sha256:4851e54a46b206517c574821bb5cc67f170d2156041e9fbc4c9193b45e84a75b"
METHODS = ("GET", "HEAD", "POST", "OPTIONS", "PUT", "PATCH", "DELETE")
# Every literal also gets trailing, repeated, encoded, double-encoded and query forms.
EDGE_VARIANTS = tuple(
    dict.fromkeys(
        variant
        for path in EDGE_DOCS
        for variant in (
            path,
            path + "/",
            path + "/child",
            path + "?record=PHI_SENTINEL",
            path.replace("/", "//"),
            path.replace("/", "%2f"),
            path.replace("/", "%2F"),
            path.replace("/", "%252f"),
            path.replace("/", "%252F"),
            "/" + path[1:].replace("/", "%2f"),
            "/" + path[1:].replace("/", "%2F"),
            "/" + path[1:].replace("/", "%252f"),
            "/" + path[1:].replace("/", "%252F"),
            path.replace("/", "%5c"),
            path.replace("/", "%5C"),
            path.replace("/", "%255c"),
            path.replace("/", "%255C"),
            "/" + path[1:].replace("/", "%5c"),
            "/" + path[1:].replace("/", "%255c"),
            "/" + path.replace("/", "%5c"),
            "/" + path.replace("/", "%255c"),
            path.rsplit("/", 1)[0] + "%5c" + path.rsplit("/", 1)[1],
            path.rsplit("/", 1)[0] + "%255c" + path.rsplit("/", 1)[1],
            "/x/.." + path,
            "/%2e" + path,
            "/x/%2e%2e" + path,
        )
    )
) + (
    "/api/v1/x/../docs",
    "/api/%76%31/docs",
    "/api%2fv1%2fdocs",
    "/%64ocs",
    "/%72edoc",
    "/openapi%2ejson",
    "/api/%61pi/v1/whoami",
    "/api/api/%76%31/whoami",
    "/api/api/v1%252fwhoami",
    "/x/y/../../docs",
    "/api/x/../v1/docs",
    "/x%252f..%252fdocs",
    "/x%255c..%255cdocs",
    "/%2564ocs",
    "/api/%2576%2531/docs",
    # Round 2: Caddy cleans before path_regexp, uppercase escaped bytes, deeper
    # encodings and Unicode folding cannot be modelled by the old RE2 helper.
    "/docs%252fx/../anything",
    "/api%252fv1%252fdocs%252fx/../anything",
    "/%2544ocs",
    "/%252544ocs",
    "/%25252544ocs",
    "/%2552edoc",
    "/%254fpenapi.json",
    "/api/%2541pi/v1/whoami",
    "/api%25252fv1%25252fdocs",
    "/api%25255cv1%25255cdocs",
    "/DOCS/child",
    quote("/docſ"),
    quote("/ｄｏｃｓ"),
    quote("/api／v1／docs"),
    quote("/x/．．/docs"),
    quote("/api/ａｐｉ/v１/whoami"),
)

# Literal expected upstream targets pin forwarding, including residual escapes.
LEGITIMATE_API_PATHS = (
    ("/api/families/f/food-barcode/LOT%252F12", "/families/f/food-barcode/LOT%252F12"),
    (
        "/api/families/f/food-barcode/LOT%252F..%252Fdocs",
        "/families/f/food-barcode/LOT%252F..%252Fdocs",
    ),
    ("/api/shared/token.a_b-12", "/shared/token.a_b-12"),
    ("/api/shared/report/token.a_b-12?download=1", "/shared/report/token.a_b-12?download=1"),
    ("/api/families/f/documents/file.pdf", "/families/f/documents/file.pdf"),
    ("/api/events?ticket=synthetic.a_b-12", "/events?ticket=synthetic.a_b-12"),
)
LEGITIMATE_STATIC_PATHS = (
    "/assets/app.a1b2c3.js",
    "/documents/scan.v2.pdf",
    "/reports/visit.2026.10",
    "/share/token.a_b-12",
    "/report/token.a_b-12",
    "/visits/x/../scan.v2",
    "/docs/../documents",
    "/report/unused/../docs",
)


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("/a//b/./c/../d", "/a/b/d"),
        ("/a/b/..", "/a/"),
        ("/../../docs", "/docs"),
        ("/docs/../documents", "/documents"),
        ("/report/unused/../docs", "/report/docs"),
        ("/docs%252fx/../anything", "/docs/anything"),
        ("/%2544ocs", "/docs"),
        ("/%252544ocs", "/docs"),
        ("/%25252544ocs", "/docs"),
        ("/%2525252544ocs", None),
        ("/food-barcode/LOT%2F12", "/food-barcode/lot/12"),
        ("/food-barcode/LOT%252F..%252Fdocs", "/food-barcode/docs"),
        ("/a%5Cb%255c..%255cdocs", "/a/docs"),
        ("/docſ", "/docs"),
        ("/ｄｏｃｓ", "/docs"),
        ("/api／v1／docs", "/api/v1/docs"),
        ("/x/．．/docs", "/docs"),
        ("/DOCS/İ", "/docs/i\u0307"),
        ("/openapİ.json", "/openapi\u0307.json"),
        ("/apı/docs", "/apı/docs"),
        ("/docs%", "/docs%"),
    ],
)
def test_docs_normaliser(raw, expected):
    from app.main import _normalise_docs_path

    assert _normalise_docs_path(raw) == expected
    assert _normalise_docs_path(raw.encode()) == expected


def test_docs_normaliser_covers_every_review_repro():
    from app.main import _normalise_docs_path

    for target in EDGE_VARIANTS:
        path = _normalise_docs_path(target.partition("?")[0].encode())
        assert path is not None, target
        assert any(path == prefix or path.startswith(prefix + "/") for prefix in EDGE_DOCS), (
            target,
            path,
        )


def _http_scope(target, method="GET"):
    path, _, query = target.partition("?")
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "root_path": "",
        "path": unquote(path),
        "raw_path": path.encode(),
        "query_string": query.encode(),
        "headers": [
            (b"origin", b"http://localhost:7401"),
            (b"access-control-request-method", b"GET"),
        ],
        "server": ("test", 80),
        "client": ("127.0.0.1", 1234),
    }


async def _no_receive():
    raise AssertionError("docs denial must not read a body")


@pytest.mark.parametrize("method", METHODS)
async def test_normalised_denial_before_routing_and_preflight(docs_application, method):
    for target in (*EDGE_VARIANTS, "/%2525252544ocs"):
        scope = _http_scope(target, method)
        # Model the review repro: raw target retains docs while an earlier
        # component's clean path no longer does. raw_path must be authoritative.
        if target == "/docs%252fx/../anything":
            scope["path"] = "/anything"
        messages = []

        async def send(message, messages=messages):
            messages.append(message)

        await docs_application(scope, _no_receive, send)
        assert messages[0]["status"] == 404, (method, target, messages)
        headers = dict(messages[0]["headers"])
        assert headers[b"cache-control"] == b"no-store"
        assert headers[b"content-type"] == b"application/json"
        assert b"location" not in headers
        assert messages[1]["body"] == b'{"detail":"Not Found"}'


@pytest.fixture
def docs_enabled_application(monkeypatch):
    from fastapi import FastAPI

    from app import main

    # The subprocess settings matrix proves both real constructors register
    # docs with the dev flag. Keep the mounted app singleton isolated here.

    settings = main.get_settings().model_copy(
        update={"environment": "development", "development_docs": True}
    )
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    mounted = FastAPI()
    monkeypatch.setattr(main, "api_v1", mounted)
    application = main.create_app()
    assert application.docs_url == mounted.docs_url == "/docs"
    assert {"/docs", "/openapi.json"} <= {getattr(r, "path", None) for r in application.routes}
    assert {"/docs", "/openapi.json"} <= {r.path for r in mounted.routes}
    return application


async def test_docs_enabled_backend_denies_normalised_forms(docs_enabled_application):
    for method in METHODS:
        await test_normalised_denial_before_routing_and_preflight(docs_enabled_application, method)


@pytest.mark.parametrize("transport", ["scope", "uvicorn"])
@pytest.mark.parametrize(
    "target", ["/%64ocs", "/openapi.json", "/api/v1/%64ocs", "/api/v1/openapi.json"]
)
@pytest.mark.parametrize("fallback", [False, True])
async def test_docs_enabled_backend_denies_root_path(
    docs_enabled_application, transport, target, fallback
):
    if transport == "scope":
        # A proxy supplies a prefixed request and root_path separately in ASGI.
        scope = _http_scope("/prefix" + target)
        scope["root_path"] = "/prefix"
    else:
        # Both uvicorn HTTP protocols prepend --root-path to decoded AND raw paths.
        scope = _http_scope(target)
        scope["root_path"] = "/prefix"
        scope["path"] = "/prefix" + scope["path"]
        scope["raw_path"] = b"/prefix" + scope["raw_path"]
    if fallback:
        scope.pop("raw_path")
    messages = []

    async def send(message):
        messages.append(message)

    await docs_enabled_application(scope, _no_receive, send)
    assert messages[0]["status"] == 404
    assert dict(messages[0]["headers"])[b"cache-control"] == b"no-store"
    assert messages[1]["body"] == b'{"detail":"Not Found"}'


@pytest.mark.parametrize("target", ["/p%72efix/%64ocs", "/p%72efix/api/v1/openapi.json"])
async def test_docs_enabled_backend_denies_encoded_root_prefix(docs_enabled_application, target):
    scope = _http_scope(target)
    scope["root_path"] = "/prefix"
    messages = []

    async def send(message):
        messages.append(message)

    await docs_enabled_application(scope, _no_receive, send)
    assert messages[0]["status"] == 404
    assert dict(messages[0]["headers"])[b"cache-control"] == b"no-store"
    assert messages[1]["body"] == b'{"detail":"Not Found"}'


@pytest.mark.parametrize(
    "target",
    ["/docs", "/redoc", "/openapi.json", "/api/v1/docs", "/api/v1/redoc", "/api/v1/openapi.json"],
)
async def test_docs_enabled_backend_denies_literally_encoded_root_path(
    docs_enabled_application, target
):
    # Repro: a root_path that is itself percent-encoded. Starlette strips it
    # literally from the decoded path and would serve the docs; the guard's decoded
    # readings never matched it. Starlette's own routing view must be checked as well.
    scope = _http_scope("/p%2572efix" + target)
    scope["root_path"] = "/p%72efix"
    assert scope["path"] == "/p%72efix" + target
    messages = []

    async def send(message):
        messages.append(message)

    await docs_enabled_application(scope, _no_receive, send)
    assert messages[0]["status"] == 404
    assert dict(messages[0]["headers"])[b"cache-control"] == b"no-store"
    assert messages[1]["body"] == b'{"detail":"Not Found"}'


@pytest.mark.parametrize(
    "target",
    [
        "/docs%0A",
        "/redoc%0a",
        "/openapi.json%0A",
        "/api/v1/docs%0A",
        "/api/v1//docs%0A",
        "/api/v1/openapi.json%0A",
        "/docs%250A",
        "/docs%0D",
        "/docs%09",
        "/docs%C2%85",
    ],
)
async def test_docs_enabled_backend_denies_trailing_control_characters(
    docs_enabled_application, target
):
    # Repro: Starlette's route regex "$" also matches before a final newline,
    # so "/docs\n" served Swagger. A decoded control character is refused outright.
    scope = _http_scope(target)
    messages = []

    async def send(message):
        messages.append(message)

    await docs_enabled_application(scope, _no_receive, send)
    assert messages[0]["status"] == 404
    assert messages[1]["body"] == b'{"detail":"Not Found"}'


@pytest.mark.parametrize(
    "target",
    [
        "/families/f/food-barcode/LOT%250A12",
        "/families/f/food-barcode/LOT%2509",
        "/families/f/food-barcode/LOT%25C2%2585",
        "/families/f/food-barcode/LOT%250A",
        "/api/families/f/food-barcode/LOT%250D12",
    ],
)
async def test_docs_guard_forwards_barcodes_with_encoded_control_characters(target):
    # Refusing every decoded control character 404'd real barcodes whose literal
    # "%0A" decodes again into a newline. Only a final newline can make a route match.
    from app.main import GeneratedDocsDenialMiddleware

    scope = _http_scope(target)
    calls, messages = [], []

    async def upstream(seen, receive, send):
        calls.append(seen)

    async def send(message):
        messages.append(message)

    await GeneratedDocsDenialMiddleware(upstream)(scope, _no_receive, send)
    assert len(calls) == 1 and not messages


@pytest.mark.parametrize(
    "decoded", ["/docs", "/redoc", "/openapi.json", "/api/v1/docs", "/api/v1/openapi.json"]
)
async def test_docs_enabled_backend_checks_decoded_path_when_raw_disagrees(
    docs_enabled_application, decoded
):
    # Repro: a server whose raw_path and path disagree routes on path.
    scope = _http_scope("/ordinary")
    scope["path"] = decoded
    messages = []

    async def send(message):
        messages.append(message)

    await docs_enabled_application(scope, _no_receive, send)
    assert messages[0]["status"] == 404
    assert messages[1]["body"] == b'{"detail":"Not Found"}'


@pytest.mark.parametrize(
    "target,root_path,denied",
    [
        ("/prefix/%64ocs", "/prefix", True),
        ("/prefix/api/v1/%64ocs", "/prefix", True),
        ("/prefix//DOCS", "/prefix", True),
        ("/prefix/docs", "/pref", False),
        ("/prefix/docs", "/PREFIX", False),
        ("/prefix/docs", "/prefix/", False),
        ("/prefix", "/prefix", False),
        ("/prefix/%64ocs", "/prefix/%64ocs", False),
        ("/prefix/prefix/docs", "/prefix", False),
        # Refuse the unstripped reading too, even if stripping hides the docs.
        ("/docs/child", "/docs", True),
        ("/api/v1/docs", "/api/v1/docs", True),
        ("/%64ocs", "/unrelated", True),
    ],
)
async def test_docs_guard_root_path_matches_starlette_boundary(target, root_path, denied):
    from app.main import GeneratedDocsDenialMiddleware

    scope = _http_scope(target)
    scope["root_path"] = root_path
    original = dict(scope)
    calls, messages = [], []

    async def upstream(seen, receive, send):
        assert seen is scope and seen == original
        calls.append(seen)

    async def send(message):
        messages.append(message)

    await GeneratedDocsDenialMiddleware(upstream)(scope, _no_receive, send)
    assert bool(calls) is not denied
    if denied:
        assert messages[0]["status"] == 404
        assert dict(messages[0]["headers"])[b"cache-control"] == b"no-store"
        assert messages[1]["body"] == b'{"detail":"Not Found"}'


@pytest.mark.parametrize("size", [8191, 8192, 8193, 1_000_003])
@pytest.mark.parametrize("fallback", [False, True])
async def test_docs_guard_raw_target_size_boundary(size, fallback, monkeypatch):
    from app import main

    target = "/a/" + "x" * (size - 3)
    scope = _http_scope(target)
    if fallback:
        del scope["raw_path"]
    calls, messages = [], []

    async def upstream(seen, receive, send):
        assert seen is scope
        calls.append(seen)

    async def send(message):
        messages.append(message)

    if size > 8192:

        def unexpected_work(*args, **kwargs):
            raise AssertionError("oversized target must be refused before normalisation")

        monkeypatch.setattr(main, "unquote", unexpected_work)
        monkeypatch.setattr(main, "unicodedata", SimpleNamespace(normalize=unexpected_work))
        monkeypatch.setattr(main, "get_route_path", unexpected_work)
        scope["root_path"] = "/a"

    await main.GeneratedDocsDenialMiddleware(upstream)(scope, _no_receive, send)
    assert bool(calls) is (size <= 8192)
    if size > 8192:
        assert messages[0]["status"] == 404
        assert dict(messages[0]["headers"])[b"cache-control"] == b"no-store"
        assert messages[1]["body"] == b'{"detail":"Not Found"}'


@pytest.mark.parametrize("size", [8192, 8194])
def test_docs_normaliser_caps_utf8_bytes_in_path_fallback(size):
    from app.main import _normalise_docs_path

    target = "/a/" + "é" * ((size - 4) // 2) + "x"
    assert len(target.encode()) == size
    assert _normalise_docs_path(target) == (target if size == 8192 else None)


@pytest.mark.parametrize(
    "raw",
    [b"/a/\xff", b"/a/%ff", b"/a/%c0%af", b"/a/%ed%a0%80", b"/a/%25ff", b"/a/%2525ff", "/a/\udcff"],
)
async def test_docs_guard_refuses_invalid_utf8_on_every_pass(raw):
    from app.main import GeneratedDocsDenialMiddleware, _normalise_docs_path

    assert _normalise_docs_path(raw) is None
    scope = _http_scope("/a/placeholder")
    if isinstance(raw, bytes):
        scope["raw_path"] = raw
    else:
        scope.pop("raw_path")
        scope["path"] = raw
    messages = []

    async def upstream(scope, receive, send):
        raise AssertionError("invalid UTF-8 must never be forwarded")

    async def send(message):
        messages.append(message)

    await GeneratedDocsDenialMiddleware(upstream)(scope, _no_receive, send)
    assert messages[0]["status"] == 404
    assert dict(messages[0]["headers"])[b"cache-control"] == b"no-store"
    assert messages[1]["body"] == b'{"detail":"Not Found"}'


async def test_docs_guard_preserves_scope_body_and_streams():
    from app.main import GeneratedDocsDenialMiddleware

    targets = (
        *[p for p, _ in LEGITIMATE_API_PATHS],
        *LEGITIMATE_STATIC_PATHS,
        "/families/f/food-barcode/LOT%2F12",
        "/api/v1/documents/docS-1",
        "/docs-other",
        "/api/api/v10/whoami",
        "/documents/openapi.json",
        "/shared/docſ",
        "/openapİ.json",
        "/apı/docs",
        "/events?ticket=docs",
        "/api/families/f/food-barcode/LOT%2F12",
        "/families/00000000-0000-0000-0000-000000000001/record-explanations/"
        "00000000-0000-0000-0000-000000000002/saved-questions",
        "/shared/report/" + "a" * 43,
        "/families/f/food-barcode/" + quote("café-�"),
        "/families/f/food-barcode/" + quote(quote("café")),
    )
    for target in targets:
        scope = _http_scope(target, "POST")
        original = dict(scope)
        messages = []
        body = {"type": "http.request", "body": b"original", "more_body": False}

        async def receive(body=body):
            return body

        async def send(message, messages=messages):
            messages.append(message)

        async def upstream(seen, reader, writer, scope=scope, original=original, body=body):
            assert seen is scope and seen == original
            assert reader is receive and writer is send
            assert await reader() is body
            await writer(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": [(b"content-type", b"text/event-stream")],
                }
            )
            await writer(
                {"type": "http.response.body", "body": b"data: first\n\n", "more_body": True}
            )
            await writer({"type": "http.response.body", "body": b"data: last\n\n"})

        await GeneratedDocsDenialMiddleware(upstream)(scope, receive, send)
        assert [m.get("body") for m in messages[1:]] == [b"data: first\n\n", b"data: last\n\n"]


@pytest.mark.parametrize("target,denied", [("/api/v1/%64ocs", True), ("/families", False)])
async def test_docs_guard_treats_a_none_raw_path_as_absent(target, denied):
    # ASGI permits raw_path=None; it must fall back to path, never raise into a 500.
    from app.main import GeneratedDocsDenialMiddleware

    scope = _http_scope("/placeholder")
    scope["raw_path"] = None
    scope["path"] = target
    messages, calls = [], []

    async def upstream(seen, receive, send):
        calls.append(seen)

    async def send(message):
        messages.append(message)

    await GeneratedDocsDenialMiddleware(upstream)(scope, _no_receive, send)
    assert len(calls) == (0 if denied else 1)
    if denied:
        assert messages[0]["status"] == 404


@pytest.mark.parametrize("scope_type", ["http", "websocket", "lifespan"])
async def test_docs_guard_fallback_and_non_http(scope_type):
    from app.main import GeneratedDocsDenialMiddleware

    scope = {"type": scope_type, "path": "/api/v1/ＤＯＣＳ", "method": "GET", "headers": []}
    messages, calls = [], []

    async def upstream(seen, receive, send):
        calls.append(seen)

    async def send(message):
        messages.append(message)

    await GeneratedDocsDenialMiddleware(upstream)(scope, _no_receive, send)
    assert len(calls) == (0 if scope_type == "http" else 1)
    if scope_type == "http":
        assert messages[0]["status"] == 404


class EdgeEndpoint(NamedTuple):
    port: int
    host: str
    internal_admin: bool = False
    tls: bool = False
    redirects: bool = False


def _synthetic_docs_path(target):
    """Independent leak oracle; never use the production normaliser for expected results."""
    import posixpath
    import unicodedata

    path = target.partition("?")[0]
    for _ in range(8):
        path = unquote(path)
    path = posixpath.normpath(unicodedata.normalize("NFKC", path).casefold().replace("\\", "/"))
    path = "/" + path.lstrip("/")
    return any(
        path == prefix or path.startswith(prefix + "/")
        for prefix in (
            "/docs",
            "/redoc",
            "/openapi.json",
            "/api/docs",
            "/api/redoc",
            "/api/openapi.json",
            "/api/v1/docs",
            "/api/v1/redoc",
            "/api/v1/openapi.json",
            "/api/api/v1",
        )
    )


async def _synthetic_docs_enabled_upstream(scope, receive, send):
    from starlette.responses import Response

    path = scope["raw_path"].decode()
    if _synthetic_docs_path(path):
        status, body = 200, b"UPSTREAM-DOCS-LEAK"
    elif path == "/api/v1/whoami":
        status, body = 401, b"UPSTREAM"
    elif path in (
        "/auth/login",
        "/admin/settings",
        *(p.partition("?")[0] for _, p in LEGITIMATE_API_PATHS),
    ):
        status, body = 200, b"UPSTREAM"
    else:
        # A real backend has no catch-all successful API route. Exotic doubled
        # aliases can become unknown /v1 or residual-escape paths after stripping.
        status, body = 404, b'{"detail":"Not Found"}'
    await Response(body, status_code=status)(scope, receive, send)


async def test_synthetic_upstream_would_leak_docs_without_the_backend_guard():
    from app.main import GeneratedDocsDenialMiddleware

    for application, status, body in (
        (_synthetic_docs_enabled_upstream, 200, b"UPSTREAM-DOCS-LEAK"),
        (
            GeneratedDocsDenialMiddleware(_synthetic_docs_enabled_upstream),
            404,
            b'{"detail":"Not Found"}',
        ),
    ):
        for target in EDGE_VARIANTS:
            messages = []

            async def send(message, messages=messages):
                messages.append(message)

            await application(_http_scope(target), _no_receive, send)
            assert messages[0]["status"] == status, target
            assert messages[1]["body"] == body, target


async def test_synthetic_upstream_preserves_legitimate_query_targets():
    from app.main import GeneratedDocsDenialMiddleware

    application = GeneratedDocsDenialMiddleware(_synthetic_docs_enabled_upstream)
    for _, target in LEGITIMATE_API_PATHS:
        messages = []

        async def send(message, messages=messages):
            messages.append(message)

        await application(_http_scope(target), _no_receive, send)
        assert messages[0]["status"] == 200, target
        assert messages[1]["body"] == b"UPSTREAM", target

        # No real ACME order runs offline. An unclaimed token follows the usual
        # redirect; HTTP-01 interception remains an owner ACME integration gate.
