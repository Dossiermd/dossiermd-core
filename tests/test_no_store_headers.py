"""Authenticated PHI responses must not be cacheable.

The written invariant in `SECURITY.md` covered **public/unauthenticated** responses only —
share links and the intake form carry `no-store` because they hand decrypted content to an
anonymous browser. The *authenticated* surface once carried
no cache directive at all: `/treatment-cycles`, `/members`, `/documents` and even `/me` came
back with no `Cache-Control`.

Without a directive a shared/intermediary cache is free to apply its own heuristic freshness
(RFC 9111 §4.2.2) — and the browser will write the body to its disk cache. That is a
decrypted regimen name, which is a diagnosis, sitting in a file on disk after the user logs
out. The whole encryption model exists to stop exactly that, so the header is not a nicety.

`private` alone is not enough: it permits a *browser* cache, which is the copy that outlives
the session on a shared machine. `no-store` is the one that means "do not write this down".
"""

from __future__ import annotations

import http.client
import json
import os
import shlex
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from starlette.datastructures import MutableHeaders
from starlette.responses import JSONResponse, Response

from tests.account_acceptance import valid_acceptance
from tests.test_schedule import _enable_treatments_for_family


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _ctx(client, email: str = "nostore@example.com"):
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": "No Store",
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    token = resp.json()["access_token"]
    unit = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    return token, unit


async def test_authenticated_reads_are_never_stored(client):
    """Every authenticated read that can carry decrypted content says no-store."""
    token, unit = await _ctx(client)
    # Treatments is launch-gated; exercise real PHI responses for this fixture family.
    await _enable_treatments_for_family(unit)
    paths = [
        "/me",
        f"/families/{unit}/members",
        f"/families/{unit}/treatment-cycles",
        f"/families/{unit}/documents",
        f"/families/{unit}/records",
        f"/families/{unit}/events",
    ]
    missing = []
    for path in paths:
        r = await client.get(path, headers=_auth(token))
        assert r.status_code == 200, f"{path}: {r.status_code} {r.text[:120]}"
        cc = r.headers.get("cache-control", "")
        if "no-store" not in cc:
            missing.append(f"{path} → {cc!r}")
    assert not missing, "authenticated PHI responses missing no-store:\n  " + "\n  ".join(missing)


async def test_no_store_carries_the_full_directive(client):
    """`private` and `no-cache` alongside it, so an intermediary that ignores one still
    refuses to serve a stored copy to the next person."""
    token, _ = await _ctx(client, "full@example.com")
    cc = (await client.get("/me", headers=_auth(token))).headers.get("cache-control", "")
    assert "no-store" in cc
    assert "private" in cc


async def test_authenticated_responses_vary_on_authorization(client):
    """Two people hitting the same URL must never share a cached entry."""
    token, _ = await _ctx(client, "vary@example.com")
    vary = (await client.get("/me", headers=_auth(token))).headers.get("vary", "")
    assert "authorization" in vary.lower()


async def test_write_responses_are_also_no_store(client):
    """A create echoes the row back — the same content, the same rule."""
    token, unit = await _ctx(client, "writes@example.com")
    await _enable_treatments_for_family(unit)
    members = (await client.get(f"/families/{unit}/members", headers=_auth(token))).json()
    r = await client.post(
        f"/families/{unit}/treatment-cycles",
        json={
            "member_id": members[0]["id"],
            "started_on": "2026-05-01",
            "cycle_length_days": 14,
            "status": "active",
            "regimen": "FOLFOX",
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    assert "no-store" in r.headers.get("cache-control", "")


async def test_unauthenticated_public_paths_keep_their_own_no_store(client):
    """The pre-existing public rule is untouched — this must not regress it."""
    r = await client.post(
        "/capabilities/open", json={"purpose": "report", "token": "definitely-not-a-real-token"}
    )
    assert r.status_code == 404
    assert "no-store" in r.headers.get("cache-control", "")
    # The retired token URL is a fixed refusal, still never cached.
    r = await client.get("/shared/report/definitely-not-a-real-token")
    assert r.status_code == 410
    assert "no-store" in r.headers.get("cache-control", "")


async def test_http_schema_is_absent_but_direct_codegen_still_works(client):
    from app.main import app

    r = await client.get("/openapi.json")
    assert r.status_code == 404
    assert "no-store" in r.headers["cache-control"]
    assert "/auth/login" in app.openapi()["paths"]


@pytest.mark.parametrize(
    "path",
    [
        "/families/fake/docs",
        "/api/v1/not-real/docs",
        "/private/openapi.json",
        "/private/redoc",
        "/docs/",
        "/favicon.ico",
        "/metrics",
        "/livez",
    ],
)
async def test_unknown_docs_suffixes_are_no_store(client, path):
    r = await client.get(path)
    assert r.status_code == 404
    assert "no-store" in r.headers["cache-control"]
    assert r.headers.get_list("x-frame-options") == ["DENY"]


def test_only_real_exact_probes_are_cache_exempt():
    from app.main import _is_cacheable_path

    assert all(_is_cacheable_path(p) for p in ("/health", "/healthz", "/health/ready", "/readyz"))
    assert not any(
        _is_cacheable_path(p)
        for p in (
            "/x/docs",
            "/healthz/anything",
            "/healthz/",
            "/openapi.json",
            "/docs",
            "/redoc",
            "/docs/oauth2-redirect",
            "/livez",
            "/metrics",
            "/favicon.ico",
        )
    )


def test_failed_probe_is_no_store():
    from app.main import _stamp_security_headers

    headers = MutableHeaders()
    _stamp_security_headers(headers, "/healthz", status_code=503)
    assert headers["cache-control"] == "no-store, private"


async def test_failed_probe_preflight_is_no_store():
    from app.main import create_app

    async with AsyncClient(
        transport=ASGITransport(app=create_app()), base_url="http://test"
    ) as client:
        response = await client.options(
            "/healthz",
            headers={
                "Origin": "https://untrusted.invalid",
                "Access-Control-Request-Method": "GET",
            },
        )
    assert response.status_code == 400
    assert response.headers.get_list("cache-control") == ["no-store, private"]
    assert response.headers.get_list("x-frame-options") == ["DENY"]
    assert "access-control-allow-origin" not in response.headers


@pytest.mark.parametrize(
    "vary",
    [
        "Cookie, Origin",
        "Cookie, Origin, X-Authorization-Method",
        "Cookie, authorization, Origin, AUTHORIZATION",
    ],
)
def test_vary_merges_case_insensitive_tokens_and_preserves_existing_values(vary):
    from app.main import _stamp_security_headers

    headers = MutableHeaders({"Vary": vary})
    _stamp_security_headers(headers, "/me")
    tokens = [token.strip().lower() for token in headers["vary"].split(",")]
    assert tokens.count("authorization") == 1
    assert "cookie" in tokens and "origin" in tokens
    if "X-Authorization-Method" in vary:
        assert "x-authorization-method" in tokens


async def test_handled_failed_probe_and_download_keep_app_headers():
    from app.main import create_app

    application = create_app()

    @application.get("/healthz")
    async def failed_probe():
        return JSONResponse({"status": "unavailable"}, status_code=503)

    # Exercise dispatch on an exact health path without changing the production route.
    application.router.routes.insert(0, application.router.routes.pop())

    @application.get("/__p06b/download")
    async def download():
        return Response(
            b"fixture",
            headers={
                "Content-Security-Policy": "default-src 'none'; sandbox",
                "Cache-Control": "no-store",
                "Vary": "Cookie, Origin",
            },
        )

    async with AsyncClient(transport=ASGITransport(app=application), base_url="http://test") as c:
        failed = await c.get("/healthz")
        downloaded = await c.get("/__p06b/download")
    assert failed.status_code == 503
    assert failed.headers["cache-control"] == "no-store, private"
    assert downloaded.headers.get_list("content-security-policy") == ["default-src 'none'; sandbox"]
    assert downloaded.headers.get_list("cache-control") == ["no-store"]
    assert downloaded.headers.get_list("x-frame-options") == ["DENY"]
    vary = [token.strip().lower() for token in downloaded.headers["vary"].split(",")]
    assert {"cookie", "origin", "authorization"} <= set(vary)
    assert vary.count("authorization") == 1
    assert "content-security-policy-report-only" not in downloaded.headers
    assert "cross-origin-opener-policy" not in downloaded.headers


@pytest.mark.parametrize("path", ["/__p06b/boom", "/healthz"])
async def test_unhandled_500_is_no_store_even_on_an_exact_probe(path):
    from app.main import create_app

    application = create_app()

    @application.get(path)
    async def boom():
        raise RuntimeError("test-only failure")

    application.router.routes.insert(0, application.router.routes.pop())
    async with AsyncClient(
        transport=ASGITransport(app=application, raise_app_exceptions=False), base_url="http://test"
    ) as c:
        r = await c.get(path)
    assert r.status_code == 500
    assert r.json() == {"detail": "Internal Server Error"}
    assert r.headers.get_list("cache-control") == ["no-store, private"]
    assert r.headers.get_list("x-frame-options") == ["DENY"]
    assert r.headers.get_list("referrer-policy") == ["no-referrer"]
    assert r.headers.get_list("x-content-type-options") == ["nosniff"]
    assert [x.strip().lower() for x in r.headers["vary"].split(",")].count("authorization") == 1


@pytest.mark.parametrize(
    "method,path,status",
    [
        ("POST", "/webhooks/inbound-mail/postmark", 404),
        ("GET", "/api/v1/whoami", 401),
        ("GET", "/api/v1/not-real", 404),
    ],
)
async def test_direct_webhook_and_mounted_errors_have_one_app_baseline(
    client, method, path, status
):
    r = await client.request(method, path)
    assert r.status_code == status
    assert "no-store" in r.headers["cache-control"]
    assert r.headers.get_list("x-frame-options") == ["DENY"]
    assert r.headers.get_list("referrer-policy") == ["no-referrer"]
    assert r.headers.get_list("x-content-type-options") == ["nosniff"]
    assert "content-security-policy" not in r.headers


async def test_mounted_validation_error_keeps_app_baseline(client):
    token, _ = await _ctx(client, "mounted-headers@example.com")
    minted = await client.post(
        "/me/api-tokens",
        headers=_auth(token),
        json={
            "name": "header fixture",
            "scopes": ["records:read"],
            "current_password": "correct horse battery staple",
        },
    )
    assert minted.status_code == 201, minted.text
    r = await client.get("/api/v1/records?limit=0", headers=_auth(minted.json()["token"]))
    assert r.status_code == 422, r.text
    assert "no-store" in r.headers["cache-control"]
    assert r.headers.get_list("x-frame-options") == ["DENY"]
    assert r.headers.get_list("referrer-policy") == ["no-referrer"]
    assert r.headers.get_list("x-content-type-options") == ["nosniff"]


@pytest.mark.skipif(
    os.environ.get("DM_TEST_REAL_CADDY") != "1",
    reason="real HTTP/production uvicorn gate requires DM_TEST_REAL_CADDY=1",
)
def test_production_uvicorn_command_has_no_server_header(tmp_path):
    """ASGITransport cannot prove uvicorn's wire banner; run the actual CMD options."""
    root = Path(__file__).resolve().parents[1]
    command_line = next(
        line for line in (root / "Dockerfile").read_text().splitlines() if line.startswith("CMD ")
    )
    shell_command = json.loads(command_line.removeprefix("CMD "))[2]
    args = shlex.split(shell_command)
    assert args[:3] == ["exec", "uvicorn", "app.main:app"]
    args = args[2:]
    args[0] = "fixture_app:app"
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    for flag, value in (("--host", "127.0.0.1"), ("--port", str(port)), ("--workers", "1")):
        args[args.index(flag) + 1] = value
    (tmp_path / "fixture_app.py").write_text(
        "from fastapi import FastAPI\napp = FastAPI()\n"
        '@app.get("/")\nasync def root():\n    return {"fixture": True}\n'
    )
    with (tmp_path / "uvicorn.log").open("w+") as log:
        process = subprocess.Popen(  # noqa: S603 -- fixed local CMD/test app, no shell
            [sys.executable, "-m", "uvicorn", *args],
            cwd=tmp_path,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                assert process.poll() is None, "test uvicorn exited before serving"
                connection = http.client.HTTPConnection("127.0.0.1", port, timeout=0.5)
                try:
                    connection.request("GET", "/")
                    response = connection.getresponse()
                    assert response.status == 200
                    assert json.loads(response.read()) == {"fixture": True}
                    assert not [
                        value for name, value in response.getheaders() if name.lower() == "server"
                    ]
                    break
                except OSError:
                    time.sleep(0.05)
                finally:
                    connection.close()
            else:
                pytest.fail("test uvicorn did not become ready")
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


async def test_private_search_results_are_never_stored(client):
    from tests.regimen_search_cases import make_private_search_case

    case = await make_private_search_case(client)
    response = await case.search(client, include=True)
    assert response.status_code == 200
    assert case.own_id in {hit["id"] for hit in response.json()["hits"]}
    assert {"no-store", "private"} <= set(response.headers["cache-control"].split(", "))
    assert "authorization" in response.headers["vary"].lower()
