"""Executed per-operation admission references; strict real-store selection is required."""

import pytest

from app.services import browser_sessions as contexts
from tests.browser_session_cases import (  # noqa: F401 -- pytest fixtures
    browser_case,
    browser_redis,
    exhausted_browser_network,
)

CASES = [
    "user-context",
    "admin-context",
    "user-begin",
    "admin-begin",
    "user-refresh",
    "admin-refresh",
    "user-logout",
    "admin-logout",
    "user-legacy",
]


@pytest.mark.pg
@pytest.mark.security_foundation
@pytest.mark.foundation_redis
@pytest.mark.parametrize("case", CASES)
async def test_browser_admission(pg_race, monkeypatch, exhausted_browser_network, case):  # noqa: F811 -- imported pytest fixture
    realm, operation = case.split("-")
    async with browser_case(pg_race, realm=realm, legacy=operation == "legacy") as c:
        if operation == "legacy":
            await c.reserve()
            body = {"legacy_refresh_token": await c.legacy_pair(), "request_id": c.operation_id(1)}
            suffix = "/legacy-exchange"
        elif operation == "begin":
            body, suffix = (
                {
                    "action": "begin_signin",
                    "expected_epoch": c.epoch,
                    "operation_id": c.operation_id(8),
                },
                "/browser-context",
            )
        elif operation == "context":
            body, suffix = {"action": "read"}, "/browser-context"
        elif operation == "refresh":
            body, suffix = {"request_id": c.operation_id(1)}, "/refresh"
        else:
            body = {
                "context_id": str(c.context_id),
                "target_epoch": c.epoch,
                "operation_id": c.operation_id(1),
            }
            suffix = "/logout"
        before = await c.store.hget(c.network_key, "count")
        invalid = await c.post(suffix, [])
        assert invalid.status_code == 422 and not invalid.headers.get_list("set-cookie")
        assert await c.store.hget(c.network_key, "count") == before
        allowed = await c.post(suffix, body)
        assert allowed.status_code == (204 if operation == "logout" else 200)
        assert "no-store" in allowed.headers["cache-control"]
        # The exact route already executed the actual allowed budget. Exhaust its own
        # real Redis bucket, then require a refusal before any context/session lookup.
        await exhausted_browser_network(c)

        async def forbidden(*args, **kwargs):
            raise AssertionError("lookup preceded admission")

        for name in ("read_context", "capture_binding", "logout_context"):
            monkeypatch.setattr(contexts, name, forbidden)
        denied = await c.post(suffix, body)
        assert denied.status_code == 429 and int(denied.headers["Retry-After"]) >= 1
        assert not denied.headers.get_list("set-cookie")
        csrf = await c.post(suffix, body, headers={"Origin": "https://attacker.test"})
        assert csrf.status_code == 400 and csrf.json()["detail"]["code"] == "csrf_failed"
        # Outage is a nonterminal, fixed 503 before lookup, never a vault-ending 401.
        from app.deps import get_redis

        c.app.dependency_overrides[get_redis] = lambda: None
        unavailable = await c.post(suffix, body)
        assert unavailable.status_code == 503 and unavailable.headers["Retry-After"] == "5"


def test_reviewed_browser_operations_have_exact_guard_and_budget_bindings():
    from app.config import get_settings
    from app.main import create_app
    from scripts.generate_route_policy import inventory_app, reviewed_policies
    from scripts.limiter_policy import limiter_registry
    from scripts.route_policy import OperationKey, enforcement_matches

    observations = {row.key: row for row in inventory_app(create_app())}
    budgets = limiter_registry(get_settings())
    for case in CASES:
        realm, operation = case.split("-")
        prefix = "/admin/auth" if realm == "admin" else "/auth"
        suffix = {
            "context": "/browser-context",
            "begin": "/browser-context",
            "legacy": "/legacy-exchange",
        }.get(operation, "/" + operation)
        key = OperationKey("POST", prefix + suffix)
        policy = reviewed_policies()[key]
        assert policy.realm == ("operator-session" if realm == "admin" else "patient-session")
        if operation == "begin":
            continue
        if policy.legacy_cost_debt is None:
            assert f"browser.{realm}.network" in policy.limiter_ids
            assert "anonymous.global" in policy.limiter_ids
        else:
            assert any(
                ref.regression_node
                == f"tests/test_browser_route_policy.py::test_browser_admission[{case}]"
                for ref in policy.authority.enforcement
            )
        for limiter in (f"browser.{realm}.network", "anonymous.global"):
            assert any(
                enforcement_matches(ref, observations[key], budget=True)
                and ref.regression_node
                == f"tests/test_browser_route_policy.py::test_browser_admission[{case}]"
                for ref in budgets[limiter].enforcement
            )


@pytest.mark.security_foundation
def test_session_adapter_review_is_explicit_and_recursively_discovers_issuers(monkeypatch):
    from dataclasses import replace
    from pathlib import Path

    from fastapi import FastAPI
    from pydantic import BaseModel

    from app.main import create_app
    from scripts.generate_route_policy import inventory_app, load_review
    from scripts.route_policy import OperationKey, SessionAdapterPolicy, session_adapter_violations

    app = create_app()
    policies, _ = load_review(Path("tests/snapshots/route-policy-review.json"))
    observed = inventory_app(app)
    assert session_adapter_violations(observed, policies) == ()
    key = OperationKey("POST", "/auth/login")
    for adapter in (
        None,
        SessionAdapterPolicy("admin", "issue"),
        SessionAdapterPolicy("user", "refresh"),
    ):
        mutated = dict(policies) | {key: replace(policies[key], session_adapter=adapter)}
        assert session_adapter_violations(observed, mutated)
    removed = tuple(replace(row, dependencies=()) if row.key == key else row for row in observed)
    assert session_adapter_violations(removed, policies)
    from app.security import browser_transport

    monkeypatch.setattr(browser_transport, "patient_issuer_guard", _wrong_realm_guard)
    assert session_adapter_violations(observed, policies)

    class Tokens(BaseModel):
        access_token: str

    class Envelope(BaseModel):
        nested: list[Tokens]

    synthetic = FastAPI()
    synthetic.add_api_route("/new-issuer", lambda: None, methods=["POST"], response_model=Envelope)
    assert session_adapter_violations(inventory_app(synthetic), {})


async def test_browser_network_refusal_uses_remaining_window(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from fastapi import HTTPException, Request

    from app.services.ratelimit import browser_auth_admission

    store = SimpleNamespace(eval=AsyncMock(return_value=0), pttl=AsyncMock(return_value=23001))
    request = Request({"type": "http", "headers": [], "client": ("127.0.0.1", 1)})
    with pytest.raises(HTTPException) as refused:
        await browser_auth_admission(request, store, realm="user")
    assert refused.value.status_code == 429
    assert refused.value.headers["Retry-After"] == "24"


def _wrong_realm_guard(request):
    from app.security.browser_transport import select_session_transport

    select_session_transport(request, realm="admin", issuing=True)


def test_alternate_openapi_response_models_cannot_hide_a_new_issuer():
    from fastapi import FastAPI
    from pydantic import BaseModel

    from scripts.generate_route_policy import inventory_app
    from scripts.route_policy import session_adapter_violations

    class Credential(BaseModel):
        refresh_token: str

    class Envelope(BaseModel):
        nested: list[Credential]

    application = FastAPI()
    application.add_api_route(
        "/alternate-issuer", lambda: None, methods=["POST"], responses={201: {"model": Envelope}}
    )
    assert session_adapter_violations(inventory_app(application), {})


def test_openapi_extra_response_schema_cannot_hide_a_new_issuer():
    from fastapi import FastAPI

    from scripts.generate_route_policy import inventory_app
    from scripts.route_policy import session_adapter_violations

    application = FastAPI()
    application.add_api_route(
        "/extra-issuer",
        lambda: None,
        methods=["POST"],
        response_model=None,
        openapi_extra={
            "responses": {
                "200": {
                    "content": {
                        "application/json": {
                            "schema": {"properties": {"access_token": {"type": "string"}}},
                        }
                    }
                }
            }
        },
    )
    assert session_adapter_violations(inventory_app(application), {})


def test_serialized_aliases_cannot_hide_a_new_issuer():
    from fastapi import FastAPI
    from pydantic import BaseModel, Field

    from scripts.generate_route_policy import inventory_app
    from scripts.route_policy import OperationKey, session_adapter_violations

    # Each model is inventoried separately so a visible sibling cannot mask a miss.
    for field in (
        Field(serialization_alias="access_token"),
        Field(alias="refresh_token"),
        Field(validation_alias="incoming", serialization_alias="refresh_token"),
        Field(alias="incoming", serialization_alias="access_token"),
    ):

        class Credential(BaseModel):
            token: str = field

        class Envelope(BaseModel):
            nested: list[Credential | None]

        application = FastAPI()
        application.add_api_route(
            "/aliased-issuer", lambda: None, methods=["POST"], response_model=Envelope
        )
        violations = session_adapter_violations(inventory_app(application), {})
        assert [(item.code, item.operation) for item in violations] == [
            ("session_adapter_policy", OperationKey("POST", "/aliased-issuer"))
        ]


def test_computed_serialization_alias_cannot_hide_a_new_issuer():
    from fastapi import FastAPI
    from pydantic import BaseModel, computed_field

    from scripts.generate_route_policy import inventory_app
    from scripts.route_policy import session_adapter_violations

    class Credential(BaseModel):
        @computed_field(alias="access_token")
        @property
        def token(self) -> str:
            return "fictional-access"

    class Envelope(BaseModel):
        nested: list[Credential]

    application = FastAPI()
    application.add_api_route(
        "/computed-issuer", lambda: None, methods=["POST"], responses={201: {"model": Envelope}}
    )
    assert session_adapter_violations(inventory_app(application), {})


@pytest.mark.parametrize("credential_name", ["access_token", "refresh_token"])
@pytest.mark.parametrize("response_kind", ["primary", "alternate", "computed"])
def test_unaliased_response_serialization_cannot_hide_a_new_issuer(credential_name, response_kind):
    from fastapi import FastAPI
    from pydantic import BaseModel, Field, computed_field, create_model

    from scripts.generate_route_policy import inventory_app
    from scripts.route_policy import OperationKey, session_adapter_violations

    if response_kind == "computed":
        credential = type(
            "Credential",
            (BaseModel,),
            {
                credential_name: computed_field(alias="token", return_type=str)(
                    property(lambda self: "fictional")
                ),
            },
        )
    else:
        credential = create_model("Credential", **{credential_name: (str, Field(alias="token"))})
    envelope = create_model("Envelope", nested=(list[credential | None], ...))
    application = FastAPI()
    options = (
        {"responses": {201: {"model": envelope}}}
        if response_kind == "alternate"
        else {
            "response_model": envelope,
        }
    )
    application.add_api_route(
        "/unaliased-issuer",
        lambda: None,
        methods=["POST"],
        response_model_by_alias=False,
        **options,
    )
    violations = session_adapter_violations(inventory_app(application), {})
    assert [(item.code, item.operation) for item in violations] == [
        ("session_adapter_policy", OperationKey("POST", "/unaliased-issuer"))
    ]


def test_model_serializer_return_schema_cannot_hide_a_new_issuer():
    from fastapi import FastAPI
    from pydantic import BaseModel, model_serializer
    from typing_extensions import TypedDict

    from scripts.generate_route_policy import inventory_app
    from scripts.route_policy import session_adapter_violations

    class CredentialBody(TypedDict):
        refresh_token: str

    class Credential(BaseModel):
        @model_serializer
        def serialize(self) -> CredentialBody:
            return {"refresh_token": "fictional-refresh"}

    class Envelope(BaseModel):
        nested: Credential | None

    application = FastAPI()
    application.add_api_route(
        "/serialized-issuer", lambda: None, methods=["POST"], response_model=Envelope
    )
    assert session_adapter_violations(inventory_app(application), {})


@pytest.mark.parametrize("realm", ["user", "admin"])
@pytest.mark.parametrize("operation", ["context", "logout"])
def test_nonissuing_adapter_cannot_classify_a_credential_response(realm, operation):
    from pathlib import Path

    from fastapi import Depends, FastAPI
    from pydantic import BaseModel

    from app.api import browser_sessions
    from scripts.generate_route_policy import inventory_app, load_review
    from scripts.route_policy import OperationKey, session_adapter_violations

    prefix = "/admin/auth" if realm == "admin" else "/auth"
    suffix = "/browser-context" if operation == "context" else "/logout"
    key = OperationKey("POST", prefix + suffix)
    guard = getattr(
        browser_sessions,
        f"{'admin' if realm == 'admin' else 'patient'}_"
        f"{'refresh' if realm == 'user' and operation == 'logout' else 'context'}_guard",
    )

    class Credential(BaseModel):
        access_token: str

    application = FastAPI()
    application.add_api_route(
        key.path,
        lambda: None,
        methods=["POST"],
        response_model=Credential,
        dependencies=[Depends(guard)],
    )
    policies, _ = load_review(Path("tests/snapshots/route-policy-review.json"))
    violations = session_adapter_violations(inventory_app(application), policies)
    assert [(item.code, item.operation) for item in violations] == [("session_adapter_policy", key)]


def test_browser_network_budget_uses_the_verified_opaque_network_group(monkeypatch):
    from fastapi import Request

    from app.config import Settings
    from app.services import ratelimit

    settings = Settings(_env_file=None, client_ip_mode="direct")
    monkeypatch.setattr(ratelimit, "get_settings", lambda: settings)

    def key(ip, realm="user"):
        request = Request({"type": "http", "headers": [], "client": (ip, 1)})
        return ratelimit.browser_network_key(request, realm)

    first = key("2001:db8:1:2::1")
    assert first == key("2001:db8:1:2::ffff")
    assert first != key("2001:db8:1:3::1")
    assert first != key("2001:db8:1:2::1", "admin")
    assert key("192.0.2.1") != key("192.0.2.2")
    assert first.startswith("rl:browser:user:network:v1:")
    from pydantic import SecretStr

    settings.jwt_secret = SecretStr("a-different-fictional-installation-key")
    assert first != key("2001:db8:1:2::1")


@pytest.mark.parametrize("mode", ["unverified_proxy", "caddy", "app_platform"])
async def test_browser_unavailable_identity_still_requires_closed_global_admission(
    monkeypatch, mode
):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from fastapi import HTTPException, Request

    from app.config import Settings
    from app.services import ratelimit
    from app.services.cost_admission import ANONYMOUS_KEY

    settings = Settings(
        _env_file=None,
        client_ip_mode=mode,
        trusted_proxy_peers=["192.0.2.100/32"] if mode != "unverified_proxy" else [],
    )
    monkeypatch.setattr(ratelimit, "get_settings", lambda: settings)
    request = Request(
        {
            "type": "http",
            "client": ("127.0.0.1", 1),
            "headers": [(b"x-forwarded-for", b"192.0.2.1")],
        }
    )
    store = SimpleNamespace(eval=AsyncMock(return_value=1), pttl=AsyncMock())
    await ratelimit.browser_auth_admission(request, store, realm="user")
    assert ratelimit.browser_network_key(request, "user") is None
    assert store.eval.await_count == 1
    assert store.eval.call_args.args[2] == ANONYMOUS_KEY
    store.pttl.assert_not_awaited()
    store.eval.return_value = 0
    with pytest.raises(HTTPException) as limited:
        await ratelimit.browser_auth_admission(request, store, realm="user")
    assert limited.value.status_code == 503
    assert limited.value.detail["code"] == "resource_busy"
    assert limited.value.headers["Retry-After"] == "1"
    store.eval.side_effect = TimeoutError
    with pytest.raises(HTTPException) as unavailable:
        await ratelimit.browser_auth_admission(request, store, realm="user")
    assert unavailable.value.status_code == 503
    assert unavailable.value.detail["code"] == "security_store_unavailable"
    assert unavailable.value.headers["Retry-After"] == "5"
