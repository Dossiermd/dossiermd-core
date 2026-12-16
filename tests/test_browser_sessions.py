"""Cookie adapter boundaries; these tests never substitute for PostgreSQL races."""

from datetime import UTC, datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException, Request, Response
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from app.config import Settings
from app.security import browser_transport as adapter
from app.services.sessions import SessionOutcome, SessionResult
from tests.session_cases import request_id

NOW = datetime(2026, 10, 18, 12, tzinfo=UTC)
ORIGINS = {"user": "https://app.eu.example.test", "admin": "https://admin.eu.example.test"}


@pytest.fixture
def browser_settings(monkeypatch):
    from app import main
    from app.security import tokens
    from app.services import sessions

    settings = Settings(
        _env_file=None,
        session_mode="enforce",
        auth_region="eu",
        auth_deployment_epoch=UUID(int=701),
        auth_user_issuer=ORIGINS["user"],
        auth_admin_issuer=ORIGINS["admin"],
        auth_user_audience="dossiermd:eu:user",
        auth_admin_audience="dossiermd:eu:admin",
        browser_user_origins=[ORIGINS["user"]],
        browser_admin_origins=[ORIGINS["admin"]],
    )
    for module in (adapter, main, tokens, sessions):
        monkeypatch.setattr(module, "get_settings", lambda: settings)
    monkeypatch.setattr(tokens, "_now", lambda: NOW)
    return settings


def request_with(headers=(), *, realm="user", host="app.eu.example.test"):
    if isinstance(headers, dict):
        headers = headers.items()
    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/auth/refresh",
            "scheme": "https",
            "server": (host, 443),
            "query_string": b"",
            "headers": [(k.lower().encode(), v.encode()) for k, v in headers],
        }
    )


def browser_headers(realm="user"):
    return {"Origin": ORIGINS[realm], "X-DossierMD-CSRF": "1", "X-Session-Transport": "browser"}


@pytest.mark.parametrize("realm", ["user", "admin"])
@pytest.mark.parametrize("zone", ["UTC", "Europe/London", "Asia/Kathmandu"])
@pytest.mark.parametrize("seconds", [0, 0.9, 1, 3600.9])
def test_cookie_authority_flags_and_elapsed_deadlines(browser_settings, realm, zone, seconds):
    response = Response()
    result = SessionResult(
        UUID(int=22),
        2**40,
        "fictional-refresh",
        NOW,
        NOW + timedelta(days=2),
        NOW + timedelta(seconds=seconds),
    )
    args = dict(
        realm=realm,
        outcome=SessionOutcome(result, None),
        access_token="fictional-access",
        now=NOW.astimezone(ZoneInfo(zone)),
    )
    if seconds < 1:
        with pytest.raises(HTTPException) as exc:
            adapter.complete_browser_session(request_with(browser_headers(realm)), response, **args)
        assert exc.value.status_code == 401 and exc.value.detail["code"] == "refresh_expired"
        assert response.headers.getlist("set-cookie") == []
        return
    out = adapter.complete_browser_session(request_with(browser_headers(realm)), response, **args)
    assert "refresh_token" not in out.model_dump()
    assert out.refresh_generation == 2**40
    cookie = response.headers.getlist("set-cookie")[0]
    assert cookie.startswith(adapter.cookie_names(browser_settings, realm)[0] + "=")
    assert all(flag in cookie for flag in ("Secure", "HttpOnly", "SameSite=strict", "Path=/"))
    assert "Domain=" not in cookie and f"Max-Age={int(seconds)}" in cookie


@pytest.mark.parametrize("realm", ["user", "admin"])
@pytest.mark.parametrize(
    "origin",
    [
        None,
        "null",
        "https://evil.test",
        "https://app.us.example.test",
        "https://app.eu.example.test.evil.test",
        "https://u@app.eu.example.test",
        "https://app.eu.example.test/",
    ],
)
def test_exact_origin_barrier(browser_settings, realm, origin):
    headers = browser_headers(realm)
    if origin is None:
        del headers["Origin"]
    else:
        headers["Origin"] = origin
    with pytest.raises(HTTPException) as exc:
        adapter.select_session_transport(request_with(headers), realm=realm, issuing=True)
    assert (exc.value.status_code, exc.value.detail["code"]) == (400, "csrf_failed")


@pytest.mark.security_foundation
@pytest.mark.parametrize("realm", ["user", "admin"])
@pytest.mark.parametrize("csrf", ["missing", "wrong", "other_realm"])
@pytest.mark.parametrize("operation", ["read", "begin_signin", "refresh", "logout"])
async def test_csrf_header_refused_before_admission_or_mutation(db_session, realm, csrf, operation):
    from tests.browser_session_cases import browser_case
    from tests.session_cases import session_case
    from tests.test_sessions_core import LocalHarness
    from tests.test_sessions_pg import same_secret

    harness = LocalHarness(db_session.bind)
    other_realm = "admin" if realm == "user" else "user"
    async with (
        browser_case(harness, realm=realm) as c,
        session_case(harness, realm=other_realm, transport="browser") as other,
    ):
        headers = browser_headers(realm) | {"X-Auth-Context-Epoch": str(c.epoch)}
        if csrf == "missing":
            del headers["X-DossierMD-CSRF"]
        else:
            headers["X-DossierMD-CSRF"] = (
                "wrong" if csrf == "wrong" else other.initial.refresh_token
            )
        if operation in ("read", "begin_signin"):
            suffix, body = "/browser-context", {"action": operation}
            if operation == "begin_signin":
                body |= {"expected_epoch": c.epoch, "operation_id": c.operation_id(11)}
        elif operation == "refresh":
            suffix, body = "/refresh", {"request_id": c.operation_id(11)}
        else:
            suffix, body = (
                "/logout",
                {
                    "context_id": str(c.context_id),
                    "target_epoch": c.epoch,
                    "operation_id": c.operation_id(11),
                },
            )
        before = await c.authority_rows()
        reply = await c.client.post(c.prefix + suffix, json=body, headers=headers)
        assert reply.status_code == 400
        assert reply.json()["detail"]["code"] == "csrf_failed"
        assert reply.headers.get_list("set-cookie") == []
        assert c.store.calls == []
        same_secret(await c.authority_rows(), before)


@pytest.mark.parametrize("header", ["Origin", "Sec-Fetch-Site", "Sec-Fetch-Mode", "Sec-Fetch-Dest"])
def test_old_browser_cannot_request_native_credentials(browser_settings, header):
    with pytest.raises(HTTPException) as exc:
        adapter.select_session_transport(
            request_with({header: "synthetic"}), realm="user", issuing=True
        )
    assert (exc.value.status_code, exc.value.detail["code"]) == (426, "client_upgrade_required")


def test_transport_and_duplicate_security_headers(browser_settings):
    for name in (
        "Origin",
        "X-Session-Transport",
        "X-DossierMD-CSRF",
        "X-Auth-Context-Epoch",
        "Authorization",
        "Cookie",
    ):
        headers = [*browser_headers().items(), (name, "0"), (name, "0")]
        with pytest.raises(HTTPException) as exc:
            adapter.select_session_transport(request_with(headers), realm="user", issuing=True)
        assert exc.value.status_code == 400
    with pytest.raises(HTTPException):
        adapter.select_session_transport(
            request_with({"X-Session-Transport": "unknown"}), realm="user", issuing=True
        )
    assert (
        adapter.select_session_transport(
            request_with({"Cookie": "ignored=ambient"}), realm="user", issuing=True
        )
        == "native"
    )
    headers = browser_headers() | {"Authorization": "Bearer fictional"}
    with pytest.raises(HTTPException) as exc:
        adapter.select_session_transport(request_with(headers), realm="user", issuing=True)
    assert exc.value.detail["code"] == "ambiguous_credentials"
    assert (
        adapter.select_session_transport(
            request_with(headers), realm="user", issuing=True, replacement=True
        )
        == "browser"
    )


@pytest.mark.parametrize(
    "epoch", ["-1", "01", "true", "1.0", "+1", "", " 1", "9223372036854775808"]
)
def test_epoch_is_canonical(browser_settings, epoch):
    with pytest.raises(HTTPException) as exc:
        adapter.context_epoch(request_with(browser_headers() | {"X-Auth-Context-Epoch": epoch}))
    assert exc.value.status_code == 400


def test_loopback_is_explicit_and_realm_names_are_separate(browser_settings):
    browser_settings.browser_cookie_mode = "loopback"
    browser_settings.browser_user_origins = ["http://localhost:7401"]
    browser_settings.browser_admin_origins = ["http://localhost:7402"]
    assert adapter.cookie_names(browser_settings, "user") == (
        "dossier-dev-refresh",
        "dossier-dev-context",
    )
    assert adapter.cookie_names(browser_settings, "admin") == (
        "dossier-dev-admin-refresh",
        "dossier-dev-admin-context",
    )
    headers = browser_headers() | {"Origin": "http://localhost:7401"}
    adapter.require_browser_origin(request_with(headers, host="localhost"), realm="user")
    with pytest.raises(HTTPException):
        adapter.require_browser_origin(request_with(headers), realm="user")


@pytest.mark.parametrize(
    "origin",
    [
        "*",
        "null",
        "https://u@host.test",
        "https://host.test/",
        "https://host.test?q=x",
        "https://host.test#x",
    ],
)
def test_settings_reject_non_origins(origin):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, browser_user_origins=[origin])


@pytest.mark.security_foundation
@pytest.mark.parametrize(
    "path",
    [
        "/auth/login",
        "/admin/auth/login",
        "/auth/register",
        "/auth/2fa/verify",
        "/auth/passkeys/login/complete",
        "/auth/passkey-factor/complete",
        "/auth/register/verify",
        "/auth/demo-session",
        "/auth/invitations/verify",
        "/auth/change-password",
        "/auth/2fa/enable",
        "/auth/2fa/disable",
        "/capabilities/verify_email/confirm",
        # The password-never-sent issuers and the OPAQUE credential replacement.
        "/auth/opaque/login/finish",
        "/auth/opaque/register/finish",
        "/auth/opaque/invitations/finish",
        "/auth/opaque/change-password/finish",
    ],
)
async def test_issuer_guard_precedes_body_and_work(browser_settings, path):
    from app.main import create_app

    async with AsyncClient(
        transport=ASGITransport(app=create_app()), base_url=ORIGINS["user"]
    ) as client:
        realm = "admin" if path.startswith("/admin") else "user"
        r = await client.post(path, json={}, headers={"Origin": ORIGINS[realm]})
        assert r.status_code == 426
        r = await client.post(path, json={}, headers=browser_headers(realm))
        assert r.headers.get_list("set-cookie") == []
        if realm == "admin":
            # The UV-gated operator ceremony is live behind the same guard, so a
            # browser request now reaches body validation like a patient issuer.
            assert r.status_code == 422
        else:
            # Every patient issuer is wired: the guard opens onto the body.
            assert "session_issuance_unavailable" not in r.text
            if path in (
                "/auth/change-password",
                "/auth/2fa/enable",
                "/auth/2fa/disable",
                "/auth/opaque/change-password/finish",
            ):
                assert r.status_code == 401  # replacement authenticates before its body
            elif path == "/capabilities/verify_email/confirm":
                # `{}` is a valid body (the password is optional), so the missing
                # handle answers the uniform capability refusal.
                assert r.status_code == 404
                assert r.json() == {"detail": {"code": "capability_unavailable"}}
            elif path != "/auth/demo-session":
                assert r.status_code == 422


async def test_prepare_browser_refuses_before_cookie_and_resources_ignore_cookies(browser_settings):
    from app.main import create_app

    browser_settings.session_mode = "prepare"
    async with AsyncClient(
        transport=ASGITransport(app=create_app()), base_url=ORIGINS["user"]
    ) as client:
        for path in (
            "/auth/refresh",
            "/auth/browser-context",
            "/auth/logout",
            "/admin/auth/browser-context",
        ):
            realm = "admin" if path.startswith("/admin") else "user"
            r = await client.post(path, json={}, headers=browser_headers(realm))
            assert r.status_code == 503 and r.json()["detail"]["code"] == "session_not_enabled"
            assert not r.headers.get_list("set-cookie")
        client.cookies.set("__Host-dossier-refresh", "fictional-refresh")
        for path in ("/me", "/admin/auth/me"):
            assert (await client.get(path)).status_code == 401


async def test_cors_exact_lists_and_session_preflight_cache(browser_settings):
    from app.main import create_app

    headers = [
        "Authorization",
        "Content-Type",
        "X-Client",
        "X-Device-Id",
        "X-Device-Name",
        "X-Session-Transport",
        "X-Auth-Context-Epoch",
        "X-DossierMD-CSRF",
        "Idempotency-Key",
        "X-Archive-Passphrase",
        "X-Share-Password",
        "X-Step-Up-Token",
        "X-Operator-Step-Up",
        "X-Capability-Handle",
        "X-DossierMD-Schedule-Contract",
        "X-Display-Locale",
        "X-Display-Timezone",
    ]
    async with AsyncClient(
        transport=ASGITransport(app=create_app()), base_url=ORIGINS["user"]
    ) as client:
        for origin in [*ORIGINS.values(), "http://localhost:7401", "http://localhost:7402"]:
            for method in ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"):
                r = await client.options(
                    "/auth/refresh",
                    headers={
                        "Origin": origin,
                        "Access-Control-Request-Method": method,
                        "Access-Control-Request-Headers": ", ".join(headers),
                    },
                )
                assert r.status_code == 200
                assert "*" not in r.headers["access-control-allow-methods"]
                assert "no-store" in r.headers["cache-control"]
                assert {"origin", "cookie", "authorization"} <= set(
                    r.headers["vary"].lower().split(", ")
                )
        r = await client.options(
            "/auth/refresh",
            headers={
                "Origin": ORIGINS["user"],
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "X-Unreviewed",
            },
        )
        assert r.status_code == 400


async def test_operator_step_up_header_preflight_same_site(browser_settings):
    """The console may send X-Operator-Step-Up cross-origin on the same site;
    a successful preflight authorizes nothing (the receipt is checked by the mutation)."""
    from app.main import create_app

    origin = ORIGINS["admin"]
    headers = {
        "Origin": origin,
        "Access-Control-Request-Method": "PUT",
        "Access-Control-Request-Headers": "Authorization, Content-Type, X-Operator-Step-Up",
    }
    async with AsyncClient(
        transport=ASGITransport(app=create_app()),
        base_url="https://api.eu.example.test",
    ) as client:
        response = await client.options("/admin/audit-retention", headers=headers)
        assert response.status_code == 200
        assert response.headers["access-control-allow-origin"] == origin
        assert response.headers["access-control-allow-credentials"] == "true"
        allowed = {
            value.strip().lower()
            for value in response.headers["access-control-allow-headers"].split(",")
        }
        assert {"authorization", "content-type", "x-operator-step-up"} <= allowed
        assert "*" not in allowed
        rejected = await client.options(
            "/admin/audit-retention",
            headers={**headers, "Access-Control-Request-Headers": "X-Unreviewed"},
        )
        assert rejected.status_code == 400
        foreign = await client.options(
            "/admin/audit-retention",
            headers={**headers, "Origin": "https://foreign.example.test"},
        )
        assert foreign.status_code == 400
        assert "access-control-allow-origin" not in foreign.headers


def test_browser_models_forbid_refresh_and_non_strict_epochs():
    from app.schemas.sessions import (
        BrowserContextBegin,
        BrowserLogoutRequest,
        BrowserRefreshRequest,
    )

    for epoch in (-1, True, "1", 1.5):
        with pytest.raises(ValidationError):
            BrowserContextBegin(
                action="begin_signin", expected_epoch=epoch, operation_id=request_id(1)
            )
        with pytest.raises(ValidationError):
            BrowserLogoutRequest(
                context_id=UUID(int=1), target_epoch=epoch, operation_id=request_id(1)
            )
    with pytest.raises(ValidationError):
        BrowserRefreshRequest(request_id=request_id(1), refresh_token="forbidden")


@pytest.mark.parametrize(
    "cutoff,until",
    [
        (NOW, NOW),
        (NOW, NOW + timedelta(days=30, seconds=1)),
        (NOW.replace(tzinfo=None), NOW + timedelta(days=1)),
    ],
)
def test_legacy_window_configuration_is_aware_and_bounded(cutoff, until):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, legacy_issuance_cutoff=cutoff, legacy_refresh_until=until)


@pytest.mark.parametrize("realm", ["user", "admin"])
def test_context_cookie_ttl_and_deletion_attributes(browser_settings, realm):
    req = request_with(browser_headers(realm))
    response = Response()
    adapter.set_context_cookie(req, response, realm=realm, secret="fictional-context")
    cookie = response.headers.getlist("set-cookie")[0]
    assert "Max-Age=7776000" in cookie
    assert all(flag in cookie for flag in ("Secure", "HttpOnly", "SameSite=strict", "Path=/"))
    response = Response()
    adapter.clear_refresh_cookie(req, response, realm=realm)
    cookie = response.headers.getlist("set-cookie")[0]
    assert "Max-Age=0" in cookie and "Domain=" not in cookie
    assert all(flag in cookie for flag in ("Secure", "HttpOnly", "SameSite=strict", "Path=/"))


async def test_bad_epoch_is_refused_before_admission(browser_settings, monkeypatch):
    from app.deps import get_redis
    from app.main import create_app
    from tests.test_cost_admission import ScriptClient

    app = create_app()
    store = ScriptClient()
    app.dependency_overrides[get_redis] = lambda: store
    async with AsyncClient(transport=ASGITransport(app=app), base_url=ORIGINS["user"]) as client:
        reply = await client.post(
            "/auth/refresh",
            json={"request_id": request_id(1)},
            headers=browser_headers() | {"X-Auth-Context-Epoch": "01"},
        )
    assert reply.status_code == 400
    assert store.calls == []


async def test_browser_validation_has_fixed_error_envelope(browser_settings):
    from app.main import create_app

    async with AsyncClient(
        transport=ASGITransport(app=create_app()), base_url=ORIGINS["user"]
    ) as client:
        reply = await client.post(
            "/auth/browser-context",
            json={"action": "begin_signin", "expected_epoch": True, "operation_id": request_id(1)},
            headers=browser_headers() | {"X-Auth-Context-Epoch": "0"},
        )
    assert reply.status_code == 422
    assert reply.json() == {
        "detail": {
            "code": "invalid_request",
            "message": "The sign-in request could not be accepted.",
        }
    }


def test_vary_stamping_is_case_insensitive_and_idempotent():
    from starlette.datastructures import MutableHeaders

    from app.main import _stamp_security_headers

    headers = MutableHeaders(
        raw=[(b"vary", b"origin, COOKIE, Accept-Encoding"), (b"vary", b"Origin, authorization")]
    )
    for _ in range(2):
        _stamp_security_headers(headers, "/auth/refresh")
    entries = [entry.strip().lower() for entry in headers["vary"].split(",")]
    for entry in ("origin", "cookie", "authorization", "accept-encoding"):
        assert entries.count(entry) == 1
    assert len(headers.getlist("vary")) == 1
    assert headers["cache-control"] == "no-store, private"


async def test_cors_exposes_exact_response_headers_and_rejects_foreign_origins(browser_settings):
    from app.main import create_app

    expected = {
        "retry-after",
        "content-disposition",
        "x-next-cursor",
        "x-request-id",
        "x-ratelimit-limit",
        "x-ratelimit-remaining",
        "x-ratelimit-reset",
        # The catalogue typeahead reads its answer's scope (suggestions vs complete).
        "x-catalogue-scope",
        # Zero-standing-key custody: a 428 vault_locked answer carries the signed grant epoch
        # the browser seals its next X-Vault-Grant to (web/src/lib/api.ts reads it).
        "x-vault-epoch",
    }
    async with AsyncClient(
        transport=ASGITransport(app=create_app()), base_url=ORIGINS["user"]
    ) as client:
        response = await client.post("/auth/refresh", json={}, headers=browser_headers())
        assert {
            s.strip().lower() for s in response.headers["access-control-expose-headers"].split(",")
        } == expected
        refused = await client.options(
            "/auth/refresh",
            headers={"Origin": "https://attacker.test", "Access-Control-Request-Method": "POST"},
        )
        assert refused.status_code == 400
        assert "access-control-allow-origin" not in refused.headers
        assert refused.headers["cache-control"] == "no-store, private"


@pytest.mark.parametrize("path", ["/auth/refresh", "/admin/auth/refresh"])
async def test_browser_body_cannot_fall_through_native_prepare_decoder(browser_settings, path):
    from app.main import create_app

    browser_settings.session_mode = "prepare"
    async with AsyncClient(
        transport=ASGITransport(app=create_app(), raise_app_exceptions=False),
        base_url=ORIGINS["user"],
    ) as client:
        reply = await client.post(path, json={"request_id": request_id(1)})
    # There is no native operator refresh at all, so the operator route refuses the
    # transport before any decoder; the patient route refuses the ambiguous body.
    code = "browser_transport_required" if path.startswith("/admin") else "ambiguous_credentials"
    assert reply.status_code == 400 and reply.json()["detail"]["code"] == code
