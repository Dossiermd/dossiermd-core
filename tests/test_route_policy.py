"""Synthetic safety checks and fail-closed complete-application policy gates."""

import json
import os
import subprocess
import sys
from contextlib import asynccontextmanager, contextmanager
from dataclasses import FrozenInstanceError, asdict, replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import APIRouter, Depends, FastAPI
from fastapi.routing import APIRoute
from httpx import ASGITransport, AsyncClient
from starlette.middleware.cors import CORSMiddleware
from starlette.responses import JSONResponse
from starlette.routing import BaseRoute, Route, WebSocketRoute
from starlette.staticfiles import StaticFiles

from app.config import Settings
from app.deps import require_scope as scope_factory
from app.route_policy import (
    OPERATION_POLICIES,
    AuthorityPolicy,
    BaselineOperation,
    CapabilityPolicy,
    DenialProofResult,
    FeatureAction,
    LegacyCostDebt,
    OperationKey,
    OperationPolicy,
    validate_policies,
)
from app.services.ratelimit import EnforcementRef, LimiterDefinition, limiter_registry
from scripts.generate_route_policy import InventoryError, callable_marker, inventory_app
from tests.edition import HOSTED_REVIEW_DIR, hosted
from tests.shared_inventory import registered_inventory, registered_openapi

ROOT = Path(__file__).resolve().parents[1]
EVENTS = []


@pytest.mark.asyncio
@pytest.mark.parametrize("mounted", [False, True])
async def test_lifespan_added_kdf_route_is_rejected(mounted):
    from scripts.generate_route_policy import inventory_after_startup

    @asynccontextmanager
    async def lifespan(app):
        app.add_api_route("/runtime-kdf", kdf_probe)
        yield

    child = FastAPI(openapi_url=None, lifespan=lifespan)
    root = FastAPI(openapi_url=None)
    if mounted:
        root.mount("/child", child)
    else:
        root = child
    with pytest.raises(InventoryError, match="startup_route_mutation"):
        async with inventory_after_startup(root):
            pytest.fail("startup mutation was accepted")


@pytest.mark.asyncio
async def test_post_startup_inventory_freezes_root_mounts_and_included_routers():
    from scripts.generate_route_policy import inventory_after_startup

    root = fixture_app()
    child = FastAPI(openapi_url=None)
    router = APIRouter()
    router.add_api_route("/included", probe)
    child.include_router(router, prefix="/prefix")
    root.mount("/child", child)
    before = inventory_app(root)
    async with inventory_after_startup(root) as observed:
        assert observed == before
        for app in (root, child, router):
            with pytest.raises((AttributeError, TypeError)):
                app.add_api_route("/late", kdf_probe)
        with pytest.raises((AttributeError, TypeError)):
            root.include_router(APIRouter(routes=[APIRoute("/later", probe)]))
        async with AsyncClient(transport=ASGITransport(app=root), base_url="http://test") as client:
            assert (await client.get("/child/prefix/included")).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["root", "mounted", "included"])
@pytest.mark.parametrize("assignment", ["augment", "replace"])
async def test_frozen_route_tables_reject_assignment(target, assignment):
    from scripts.generate_route_policy import inventory_after_startup

    root = fixture_app()
    child = FastAPI(openapi_url=None)
    included = APIRouter()
    included.add_api_route("/included", probe)
    child.include_router(included)
    root.mount("/child", child)
    router = {"root": root.router, "mounted": child.router, "included": included}[target]
    async with inventory_after_startup(root):
        before = router.routes
        with pytest.raises(AttributeError, match="frozen"):
            if assignment == "augment":
                router.routes += (APIRoute("/late", kdf_probe),)
            else:
                router.routes = [*router.routes, APIRoute("/late", kdf_probe)]
        assert router.routes is before


@pytest.mark.asyncio
async def test_frozen_routers_support_lifespan_reentry_and_framework_reads():
    from scripts.generate_route_policy import inventory_after_startup

    root = FastAPI()
    child = FastAPI()
    included = APIRouter()
    included.add_api_route("/included", probe, name="included")
    child.include_router(included)
    root.mount("/child", child, name="child")
    for _ in range(2):
        async with inventory_after_startup(root):
            assert str(root.url_path_for("child:included")) == "/child/included"
            assert "/included" in child.openapi()["paths"]
            root.openapi_schema = None  # Exercise schema generation after each freeze.
            assert root.openapi()["openapi"]
            async with AsyncClient(
                transport=ASGITransport(app=root), base_url="http://test"
            ) as client:
                assert (await client.get("/child/included")).status_code == 200
                assert (await client.get("/child/openapi.json")).status_code == 200


def test_generator_cli_rejects_lifespan_added_route(monkeypatch, capsys):
    from app import main
    from scripts import generate_route_policy as generator

    @asynccontextmanager
    async def lifespan(app):
        app.add_api_route("/runtime-kdf", kdf_probe)
        yield

    monkeypatch.setattr(main, "create_app", lambda: FastAPI(openapi_url=None, lifespan=lifespan))
    monkeypatch.setattr(sys, "argv", ["generate_route_policy.py", "--inventory"])
    assert generator.main() == 1
    assert "startup_route_mutation" in capsys.readouterr().err


@pytest.mark.parametrize("deferred", [False, True])
def test_unreviewed_api_route_wrapper_cannot_hide_kdf(deferred):
    class KdfRoute(APIRoute):
        def get_route_handler(self):
            handler = super().get_route_handler()

            async def wrapped(request):
                from app.security.passwords import hash_password_async

                await hash_password_async("synthetic")
                return await handler(request)

            return wrapped

    app = FastAPI(openapi_url=None)
    router = APIRouter(route_class=KdfRoute)
    router.add_api_route("/wrapped", probe)
    if deferred:
        app.include_router(router)
    else:
        app.router.routes.extend(router.routes)
    with pytest.raises(InventoryError, match="unknown_route_type.*KdfRoute"):
        inventory_app(app)


def name(fn):
    return f"{fn.__module__}.{fn.__qualname__}"


async def finite_admission():
    from fastapi import HTTPException

    if EVENTS.count("budget") >= 10:
        raise HTTPException(503, "Synthetic budget exhausted")
    EVENTS.append("budget")


async def enforced_budget():
    await finite_admission()


async def unused_budget():
    pass


async def recorded_budget():
    from app.services.cost_admission import admit_anonymous, run_kdf

    class Redis:
        async def eval(self, *args):
            return 1

    await admit_anonymous(Redis())
    await run_kdf(lambda: 1)


async def dead_recorded_budget():
    if False:
        await recorded_budget()


async def forged_observation_probe():
    from app.services.admission_observer import record

    if False:
        await recorded_budget()
    record("anonymous.global")
    record("kdf.process")
    return {}


@pytest.mark.asyncio
async def test_admission_recorder_rejects_bare_endpoint_observations(monkeypatch):
    from tests.route_policy_evidence import AdmissionEvidence, regression_node

    evidence = AdmissionEvidence()
    evidence.install(monkeypatch)
    token = regression_node.set("forged-regression")
    try:
        app = fixture_app(endpoint=forged_observation_probe)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.get("/probe")).status_code == 200
        assert not evidence.observations
        assert evidence.violations == {name(forged_observation_probe)}
    finally:
        regression_node.reset(token)


@pytest.mark.asyncio
@pytest.mark.parametrize("refused", [False, True])
async def test_admission_recorder_uses_matched_template_method_and_mount(monkeypatch, refused):
    from app.services.cost_admission import admit_anonymous
    from tests.route_policy_evidence import AdmissionEvidence, regression_node, request_scope
    from tests.test_cost_admission import ScriptClient

    evidence = AdmissionEvidence()
    evidence.install(monkeypatch)
    token = regression_node.set("synthetic-regression")
    try:

        async def admission_dependency():
            await admit_anonymous(ScriptClient(result=0 if refused else 1))

        child = FastAPI(openapi_url=None)
        router = APIRouter()
        router.add_api_route(
            "/items/{item_id}",
            probe,
            methods=["POST"],
            dependencies=[Depends(admission_dependency)],
        )
        child.include_router(router, prefix="/included")
        root = FastAPI(openapi_url=None)
        root.mount("/mounted", child)
        async with AsyncClient(transport=ASGITransport(app=root), base_url="http://test") as client:
            response = await client.post("/mounted/included/items/secret-value")
        assert response.status_code == (503 if refused else 200)
        assert evidence.observations == {
            "synthetic-regression": {
                (
                    "api",
                    "anonymous.global",
                    OperationKey("POST", "/mounted/included/items/{item_id}"),
                ),
            }
        }
        assert request_scope.get() is None
        await admit_anonymous(ScriptClient())  # No request: cannot prove a route.
        assert len(evidence.observations["synthetic-regression"]) == 1
    finally:
        regression_node.reset(token)


@pytest.mark.asyncio
@pytest.mark.parametrize("refused", [False, True])
async def test_registered_budget_primitives_report_actual_decisions(monkeypatch, refused):
    import threading
    from uuid import uuid4

    from fastapi import HTTPException

    from app.services import admission_observer, api_key, cost_admission, ratelimit
    from tests.route_policy_evidence import AdmissionEvidence, regression_node

    class Redis:
        async def incr(self, key):
            return 100000 if refused else 1

        async def expire(self, *args):
            return True

        async def get(self, key):
            return 100000 if refused else 0

        async def ttl(self, key):
            return 60

        async def eval(self, script, *args):
            if script == ratelimit._TWOFA_ADMIT:
                return -1 if refused else 1
            return 100000 if refused else 1

    evidence = AdmissionEvidence()
    evidence.install(monkeypatch)
    token = regression_node.set("primitives")
    try:

        async def endpoint():
            calls = [
                ratelimit.rate_limit(Redis(), "login:ip:synthetic", limit=20, window_seconds=300),
                ratelimit.twofa_rate_limit(Redis(), uuid4()),
                ratelimit.check_twofa_challenge(Redis(), "synthetic"),
                ratelimit.FailureLimit(
                    Redis(), "reauth-failure:user:synthetic", limit=5, window_seconds=3600
                ).check(),
                ratelimit.FailureLimit(
                    Redis(),
                    "2fa-failure:user:synthetic",
                    limit=10,
                    window_seconds=900,
                    fail_closed=True,
                ).check(),
                api_key.enforce_rate_limit(Redis(), uuid4()),
                ratelimit.ai_rate_limit(Redis(), uuid4()),
                cost_admission.run_kdf(lambda: 1),
            ]
            for call in calls:
                try:
                    await call
                except HTTPException:
                    assert refused
            return {}

        if refused:
            slots = threading.BoundedSemaphore(1)
            slots.acquire()
            monkeypatch.setattr(cost_admission, "_PROCESS_SLOTS", slots)
        app = fixture_app(endpoint=endpoint)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.get("/probe")).status_code == 200
        ids = {
            id
            for service, id, operation in evidence.observations["primitives"]
            if operation == OperationKey("GET", "/probe")
        }
        assert ids == {
            "auth.login.network",
            "auth.factor_checks",
            "auth.factor_challenge",
            "auth.reauth_failure",
            "auth.factor_failure",
            "pat.minute",
            "pat.day",
            "ai.minute",
            "kdf.process",
            *([] if refused else ["ai.day"]),
        }
    finally:
        regression_node.reset(token)
    assert admission_observer.recorder is not None  # Installed only for this test.


def test_counter_observation_namespaces_cover_the_typed_registry():
    from tests.route_policy_evidence import COUNTER_IDS

    registry = limiter_registry(Settings())
    # The hosted extension's limiters (contact, support) exist only when it is loaded.
    counter_ids = {id for id in COUNTER_IDS.values() if hosted() or id in registry}
    generic = {
        id
        for id, definition in registry.items()
        if any(
            ref.callable
            in (
                "app.services.ratelimit.rate_limit",
                "app.services.ratelimit.ai_rate_limit",
                "app.services.ratelimit.network_rate_limit",
            )
            for ref in definition.enforcement
        )
    }
    # Login/factor now use purpose admission and account leases.
    purpose_controls = {
        id
        for id in counter_ids
        if any(
            ref.callable
            in (
                "app.services.ratelimit.network_guess_admit",
                "app.services.ratelimit._reserve_auth",
            )
            for ref in registry[id].enforcement
        )
    }
    assert purpose_controls == {
        "auth.login.network",
        "auth.login.account",
        "auth.factor.network",
    }
    assert counter_ids == generic | purpose_controls


@pytest.mark.pg
@pytest.mark.pg_race
@pytest.mark.asyncio
async def test_family_budget_records_the_request_operation(pg_race, monkeypatch):
    from uuid import uuid4

    from app.services.cost_admission import run_kdf
    from tests.route_policy_evidence import AdmissionEvidence, regression_node

    evidence = AdmissionEvidence()
    evidence.install(monkeypatch)
    token = regression_node.set("family-regression")
    try:

        async def endpoint():
            return await run_kdf(lambda: 1, family_id=uuid4(), family_engine=pg_race.engine)

        app = fixture_app(endpoint=endpoint)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.get("/probe")).status_code == 200
        assert evidence.observations["family-regression"] == {
            ("api", "kdf.process", OperationKey("GET", "/probe")),
            ("api", "kdf.family", OperationKey("GET", "/probe")),
        }
    finally:
        regression_node.reset(token)


def execution_fixture_inputs(node, dead=False):
    dependency = dead_recorded_budget if dead else recorded_budget
    policy = replace(cheap_policy(), cost=("kdf",), limiter_ids=("anonymous.global", "kdf.process"))
    budgets = dict(limiter_registry(Settings()))
    for limiter, function in (("anonymous.global", "admit_anonymous"), ("kdf.process", "run_kdf")):
        chain = (name(recorded_budget), f"app.services.cost_admission.{function}")
        if dead:
            chain = (name(dead_recorded_budget), *chain)
        budgets[limiter] = replace(
            budgets[limiter],
            enforcement=(
                EnforcementRef(
                    name(dependency),
                    kind="dependency",
                    phase="pre-lookup",
                    call_chain=chain,
                    regression_node=node,
                ),
            ),
        )
    return observe_fixture(dependencies=(dependency,)), {policy.key: policy}, budgets, {}, {}


@pytest.mark.parametrize(
    "case",
    ["dead", "correct", "forged", "wrong-route", "deselected", "skipped", "teardown", "other-node"],
)
def test_strict_budget_evidence_is_executed_for_exact_operation(tmp_path, case):
    from tests.test_pg_races import GOOD_GROUPS, strict_run

    extra = (
        "from tests.test_route_policy import execution_fixture_inputs\n"
        "import app.route_policy as policy\n"
        "policy._regression_exists = lambda node: node == 'test_synthetic.py::test_observed'\n"
        f"foundation._policy_inputs = lambda: (foundation.PolicyInputs('api', *execution_fixture_inputs('test_synthetic.py::test_observed', dead={case in ('dead', 'forged')!r})), foundation.PolicyInputs('parser-runner', (), {{}}, {{}}, {{}}, {{}}))\n"
    )
    body = (
        GOOD_GROUPS
        + """
def test_observed():
    import asyncio
    from httpx import ASGITransport, AsyncClient
    from tests.test_route_policy import fixture_app, recorded_budget, dead_recorded_budget
    from app.route_policy import OperationKey
    async def request():
        app = fixture_app(OperationKey("GET", PATH), dependencies=(DEPENDENCY,))
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.get(PATH)).status_code == 200
    asyncio.run(request())
""".replace("PATH", repr("/other" if case == "wrong-route" else "/probe")).replace(
            "DEPENDENCY", "dead_recorded_budget" if case == "dead" else "recorded_budget"
        )
    )
    if case == "forged":
        body = body.replace(
            "from tests.test_route_policy import fixture_app, recorded_budget, dead_recorded_budget",
            "from tests.test_route_policy import fixture_app, recorded_budget, dead_recorded_budget, forged_observation_probe",
        ).replace(
            "dependencies=(recorded_budget,)",
            "endpoint=forged_observation_probe, dependencies=(dead_recorded_budget,)",
        )
    if case == "skipped":
        body = body.replace(
            "def test_observed():", '@pytest.mark.skip(reason="synthetic")\ndef test_observed():'
        )
    if case == "teardown":
        body += (
            "\n"
            '@pytest.fixture(autouse=True)\ndef bad_teardown(request):\n    yield\n    if request.node.name == "test_observed":\n        pytest.fail("synthetic teardown")\n'
        )
    if case == "other-node":
        body = body.replace("def test_observed():", "def test_different_regression():")
        body += "\ndef test_observed(): pass\n"
    result = strict_run(
        tmp_path,
        body,
        extra=extra,
        selection="pg_race or foundation_redis" if case == "deselected" else None,
    )
    output = result.stdout + result.stderr
    if case == "correct":
        assert result.returncode == 0, output
    else:
        assert result.returncode != 0, output
        assert "missing_admission_observation: GET /probe" in output, output
        assert "anonymous.global" in output, output


def test_strict_lane_rejects_unreviewed_observation_without_budget_claim(tmp_path):
    from tests.test_pg_races import GOOD_GROUPS, strict_run

    result = strict_run(
        tmp_path,
        GOOD_GROUPS
        + """
def test_forged():
    from app.services.admission_observer import record
    record("anonymous.global")
""",
    )
    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "unreviewed_admission_observer: test_synthetic.test_forged" in output, output


async def probe():
    EVENTS.append("work")
    return {"ok": True}


async def adapter():
    return await probe()


async def kdf_probe():
    from app.security.passwords import hash_password_async

    return await hash_password_async("synthetic")


def cheap_policy(key=OperationKey("GET", "/probe")):
    return OperationPolicy(
        key=key,
        realm="anonymous",
        authentication=(),
        authority=AuthorityPolicy(reason="Public synthetic probe"),
        family_source="none",
        capability=None,
        feature_actions=(),
        cost=("cheap",),
        limiter_ids=(),
        exposure="public",
        absence_reasons=(
            ("authentication", "Public probe"),
            ("family", "No family"),
            ("capability", "No token"),
            ("feature", "Always on"),
            ("limiter", "No expensive work"),
        ),
        legacy_cost_debt=None,
    )


def fixture_app(key=OperationKey("GET", "/probe"), dependencies=(), endpoint=probe):
    app = FastAPI(openapi_url=None)
    app.add_api_route(
        key.path, endpoint, methods=[key.method], dependencies=[Depends(fn) for fn in dependencies]
    )
    return app


def observe_fixture(key=OperationKey("GET", "/probe"), dependencies=(), endpoint=probe):
    return inventory_app(fixture_app(key, dependencies, endpoint))


def codes(observed, policies, **kwargs):
    return {
        v.code
        for v in validate_policies(
            observed,
            policies,
            budgets=kwargs.pop("budgets", {}),
            baseline=kwargs.pop("baseline", {}),
            debt=kwargs.pop("debt", {}),
            **kwargs,
        )
    }


def baseline_for(policy, endpoint=None):
    return {policy.key: BaselineOperation(policy.key, endpoint or name(probe), policy.cost)}


def debt_for(policy, **changes):
    debt = LegacyCostDebt(
        policy.key,
        name(probe),
        policy.cost,
        ("closed-admission", "pre-lookup-admission", "kdf-concurrency"),
        "admission-general",
        "foreground-preparation",
        "Existing synthetic operation awaiting adoption",
    )
    return {policy.key: replace(debt, **changes)}


def fixture_budget(id="fixture.kdf", required_dependency=enforced_budget):
    return LimiterDefinition(
        id=id,
        key_source="global",
        ceiling=10,
        window_seconds=60,
        maximum_concurrency=2,
        wait_deadline_seconds=1,
        outage_mode="closed",
        body_limit_bytes=None,
        decoded_limit_bytes=None,
        enforcement=(
            EnforcementRef(
                name(required_dependency),
                kind="dependency",
                phase="pre-lookup",
                call_chain=(name(required_dependency), name(finite_admission)),
                regression_node="tests/test_route_policy.py::test_budget_runs_before_work",
            ),
        ),
    )


def test_policy_models_and_generated_mapping_are_immutable():
    policy = cheap_policy()
    with pytest.raises(FrozenInstanceError):
        policy.realm = "PAT"
    with pytest.raises(TypeError):
        OPERATION_POLICIES[policy.key] = policy
    assert codes(observe_fixture(), {policy.key: policy}) == set()


def test_refreshing_snapshot_does_not_authorize_unbudgeted_work():
    policy = replace(cheap_policy(), cost=("kdf",))
    assert codes(observe_fixture(), {policy.key: policy}) >= {
        "anonymous_expensive_without_budget",
        "expensive_without_budget",
    }


def test_only_exact_reviewed_existing_debt_is_tolerated():
    policy = replace(cheap_policy(), cost=("kdf",))
    base, debt = baseline_for(policy), debt_for(policy)
    policy = replace(policy, legacy_cost_debt=debt[policy.key])
    assert codes(observe_fixture(), {policy.key: policy}, baseline=base, debt=debt) == set()
    assert "legacy_cost_debt_at_launch" in codes(
        observe_fixture(), {policy.key: policy}, baseline=base, debt=debt, launch=True
    )
    alias = replace(policy, key=OperationKey("POST", "/new-probe"))
    assert "anonymous_expensive_without_budget" in codes(
        observe_fixture(alias.key), {alias.key: alias}, baseline=base, debt=debt
    )


@pytest.mark.parametrize(
    "change",
    [
        {"key": OperationKey("POST", "/probe")},
        {"key": OperationKey("GET", "/alias")},
        {"key": OperationKey("GET", "/*")},
        {"endpoint": "fixture.other"},
        {"cost": ("kdf", "decrypt")},
        {"owner_finding": ""},
        {"owner_package": ""},
        {"reason": ""},
        {"missing_controls": ()},
    ],
)
def test_debt_cannot_change_identity_cost_or_ownership(change):
    policy = replace(cheap_policy(), cost=("kdf",))
    debt = debt_for(policy)
    claimed = replace(debt[policy.key], **change)
    policy = replace(policy, legacy_cost_debt=claimed)
    assert "invalid_legacy_cost_debt" in codes(
        observe_fixture(), {policy.key: policy}, baseline=baseline_for(policy), debt=debt
    )


def test_ledger_cannot_expand_sealed_baseline_or_hide_expensive_cost():
    policy = replace(cheap_policy(), cost=("kdf",))
    debt = debt_for(policy)
    policy = replace(policy, legacy_cost_debt=debt[policy.key])
    assert "invalid_legacy_cost_debt" in codes(observe_fixture(), {policy.key: policy}, debt=debt)
    cheap = replace(policy, cost=("cheap",), legacy_cost_debt=None)
    assert "cost_downgrade" in codes(
        observe_fixture(), {cheap.key: cheap}, baseline=baseline_for(policy), debt=debt
    )
    assert "invalid_legacy_cost_debt" in codes(
        observe_fixture(endpoint=adapter),
        {policy.key: policy},
        baseline=baseline_for(policy),
        debt=debt,
    )


@pytest.mark.parametrize(
    "missing", [None, "body", "decoded", "concurrency", "binding", "closed-store", "deadline"]
)
def test_added_parser_cost_needs_full_admission_beside_unchanged_sealed_debt(missing):
    historical = replace(cheap_policy(), cost=("bounded-db",))
    baseline = baseline_for(historical)
    debt = debt_for(historical, missing_controls=("closed-admission", "pre-lookup-admission"))
    policy = replace(
        historical,
        cost=("bounded-db", "parser"),
        limiter_ids=("parser.fixture",),
        legacy_cost_debt=debt[historical.key],
    )
    budget = replace(
        fixture_budget("parser.fixture"),
        body_limit_bytes=None if missing == "body" else 65536,
        decoded_limit_bytes=None if missing == "decoded" else 1048576,
        maximum_concurrency=None if missing == "concurrency" else 1,
        enforcement=() if missing == "binding" else fixture_budget().enforcement,
        outage_mode="open" if missing == "closed-store" else "closed",
        wait_deadline_seconds=None if missing == "deadline" else 1,
    )
    violations = codes(
        observe_fixture(dependencies=(enforced_budget,)),
        {policy.key: policy},
        budgets={budget.id: budget},
        baseline=baseline,
        debt=debt,
    )
    if missing is None:
        assert violations == set()
        assert "missing_admission_observation" in codes(
            observe_fixture(dependencies=(enforced_budget,)),
            {policy.key: policy},
            budgets={budget.id: budget},
            baseline=baseline,
            debt=debt,
            admission_evidence={},
        )
    else:
        assert "invalid_legacy_cost_debt" in violations
        assert "expensive_without_budget" in violations


def test_added_cost_cannot_borrow_historical_debt_or_parser_resource_bounds():
    historical = replace(cheap_policy(), cost=("bounded-db",))
    baseline = baseline_for(historical)
    debt = debt_for(historical, missing_controls=("closed-admission", "pre-lookup-admission"))
    policy = replace(
        historical,
        cost=("bounded-db", "parser", "kdf"),
        family_source="stored-binding",
        limiter_ids=("parser.fixture",),
        legacy_cost_debt=debt[historical.key],
    )
    budget = replace(
        fixture_budget("parser.fixture"), body_limit_bytes=65536, decoded_limit_bytes=1048576
    )
    assert "invalid_legacy_cost_debt" in codes(
        observe_fixture(dependencies=(enforced_budget,)),
        {policy.key: policy},
        budgets={budget.id: budget},
        baseline=baseline,
        debt=debt,
    )


def test_added_parser_evidence_does_not_claim_credit_for_historical_open_counters():
    historical = replace(cheap_policy(), cost=("bounded-db",))
    debt = debt_for(historical, missing_controls=("closed-admission", "pre-lookup-admission"))
    policy = replace(
        historical,
        cost=("bounded-db", "parser"),
        limiter_ids=("legacy.open", "parser.fixture"),
        legacy_cost_debt=debt[historical.key],
    )
    closed = replace(
        fixture_budget("parser.fixture"), body_limit_bytes=65536, decoded_limit_bytes=1048576
    )
    legacy = replace(fixture_budget("legacy.open"), outage_mode="open", wait_deadline_seconds=None)
    node = closed.enforcement[0].regression_node
    inputs = {
        "baseline": baseline_for(historical),
        "debt": debt,
        "admission_evidence": {node: frozenset({(closed.id, policy.key)})},
    }
    observed = observe_fixture(dependencies=(enforced_budget,))
    assert (
        codes(
            observed, {policy.key: policy}, budgets={legacy.id: legacy, closed.id: closed}, **inputs
        )
        == set()
    )
    # The open counter cannot supply any of the added parser resource contract.
    assert "invalid_legacy_cost_debt" in codes(
        observed,
        {policy.key: policy},
        budgets={legacy.id: legacy, closed.id: replace(closed, maximum_concurrency=None)},
        **inputs,
    )


def test_budget_declaration_must_match_enforcement():
    policy = replace(cheap_policy(), cost=("kdf",), limiter_ids=("fixture.kdf",))
    assert "unknown_limiter" in codes(observe_fixture(), {policy.key: policy})
    budget = fixture_budget()
    assert "unenforced_limiter" in codes(
        observe_fixture(), {policy.key: policy}, budgets={budget.id: budget}
    )
    assert (
        codes(
            observe_fixture(dependencies=(enforced_budget,)),
            {policy.key: policy},
            budgets={budget.id: budget},
        )
        == set()
    )
    budget = fixture_budget(required_dependency=unused_budget)
    assert "unenforced_limiter" in codes(
        observe_fixture(dependencies=(unused_budget,)),
        {policy.key: policy},
        budgets={budget.id: budget},
    )


@pytest.mark.asyncio
async def test_budget_runs_before_work():
    EVENTS.clear()
    app = fixture_app(dependencies=(enforced_budget,))
    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
        assert (await client.get("/probe")).status_code == 200
    assert EVENTS == ["budget", "work"]


@pytest.mark.parametrize(
    "change",
    [
        {"outage_mode": "open"},
        {"ceiling": 0},
        {"window_seconds": None},
        {"wait_deadline_seconds": float("inf")},
        {"maximum_concurrency": None},
        {"key_source": "capability"},
    ],
)
def test_invalid_resource_contract_does_not_count_as_admission(change):
    policy = replace(cheap_policy(), cost=("kdf",), limiter_ids=("fixture.kdf",))
    budget = replace(fixture_budget(), **change)
    assert "anonymous_expensive_without_budget" in codes(
        observe_fixture(dependencies=(enforced_budget,)),
        {policy.key: policy},
        budgets={budget.id: budget},
    )


def test_service_evidence_requires_actual_chain_and_executable_regression():
    policy = replace(cheap_policy(), cost=("kdf",), limiter_ids=("fixture.kdf",))
    ref = EnforcementRef(
        name(finite_admission),
        kind="service-call",
        phase="pre-lookup",
        call_chain=(name(enforced_budget), name(finite_admission)),
        regression_node="tests/test_route_policy.py::test_budget_runs_before_work",
    )
    budget = replace(fixture_budget(), enforcement=(ref,))
    assert (
        codes(
            observe_fixture(endpoint=enforced_budget),
            {policy.key: policy},
            budgets={budget.id: budget},
        )
        == set()
    )
    for endpoint, node in [
        (adapter, ref.regression_node),
        (enforced_budget, "tests/missing.py::test_nope"),
    ]:
        bad = replace(budget, enforcement=(replace(ref, regression_node=node),))
        assert "unenforced_limiter" in codes(
            observe_fixture(endpoint=endpoint), {policy.key: policy}, budgets={bad.id: bad}
        )


def test_direct_adapter_does_not_inherit_dependencies():
    budget = fixture_budget()
    policy = replace(cheap_policy(), cost=("kdf",), limiter_ids=(budget.id,))
    assert "unenforced_limiter" in codes(
        observe_fixture(endpoint=adapter), {policy.key: policy}, budgets={budget.id: budget}
    )


def test_missing_stale_and_duplicate_rows_fail():
    policy = cheap_policy()
    assert codes(observe_fixture(), {}) == {"unclassified_operation"}
    assert codes((), {policy.key: policy}) == {"stale_policy"}
    app = fixture_app()
    app.add_api_route("/probe", probe)
    assert "duplicate_operation" in codes(inventory_app(app), {policy.key: policy})


def test_equivalent_templates_and_ordered_overlap_are_reviewed_exactly():
    app = FastAPI(openapi_url=None)
    app.add_api_route("/items/{id}", probe)
    app.add_api_route("/items/{other}", probe)
    observed = inventory_app(app)
    assert "shadow_alias" in codes(observed, {o.key: cheap_policy(o.key) for o in observed})
    app = FastAPI(openapi_url=None)
    app.add_api_route("/items/special", probe)
    app.add_api_route("/items/{id}", probe)
    observed = inventory_app(app)
    policies = {o.key: cheap_policy(o.key) for o in observed}
    assert [o.registration_order for o in observed] == [0, 1]
    assert "unreviewed_overlap" in codes(observed, policies)
    key = OperationKey("GET", "/items/{id}")
    policies[key] = replace(
        policies[key],
        overlap_reasons=(
            (OperationKey("GET", "/items/special"), "Literal first intentionally wins"),
        ),
    )
    assert codes(observed, policies) == set()


def test_effective_nested_includes_keep_dependencies_order_and_mounts():
    inner = APIRouter(prefix="/inside", dependencies=[Depends(scope_factory("inner"))])
    inner.add_api_route("/probe", probe)
    outer = APIRouter(prefix="/outer", dependencies=[Depends(scope_factory("outer"))])
    outer.include_router(inner, prefix="/inc", dependencies=[Depends(scope_factory("include"))])
    sub = FastAPI(openapi_url=None)
    sub.include_router(outer, prefix="/v1", dependencies=[Depends(scope_factory("root"))])
    app = FastAPI(openapi_url=None)
    app.mount("/api", sub)
    observed = inventory_app(app)
    assert [o.key for o in observed] == [OperationKey("GET", "/api/v1/outer/inc/inside/probe")]
    assert [
        dict(d.marker.arguments)["scope"]
        for d in observed[0].dependencies
        if "scope" in dict(d.marker.arguments)
    ] == [
        "root",
        "outer",
        "include",
        "inner",
    ]
    assert observed[0].mounts == ("/api",)


def test_docs_methods_websockets_and_static_are_observed(tmp_path):
    app = FastAPI()
    app.add_api_route("/probe", probe)
    app.routes.append(Route("/raw", lambda request: JSONResponse({})))
    app.routes.append(WebSocketRoute("/socket", probe))
    app.mount("/assets", StaticFiles(directory=tmp_path))
    observed = inventory_app(app)
    keys = {o.key for o in observed}
    assert {OperationKey(m, "/docs") for m in ("GET", "HEAD")} <= keys
    assert {OperationKey(m, "/raw") for m in ("GET", "HEAD")} <= keys
    assert OperationKey("HEAD", "/probe") not in keys
    assert OperationKey("WEBSOCKET", "/socket") in keys
    assert {
        (o.key.method, o.key.path, o.route_kind) for o in observed if o.route_kind == "static-mount"
    } == {
        ("GET", "/assets/{path:path}", "static-mount"),
        ("HEAD", "/assets/{path:path}", "static-mount"),
    }


@pytest.mark.parametrize("deferred", [False, True])
def test_unknown_routes_are_rejected_even_when_effective_iterator_drops_them(deferred):
    class UnknownRoute(BaseRoute):
        pass

    app = FastAPI(openapi_url=None)
    if deferred:
        router = APIRouter()
        router.routes.append(UnknownRoute())
        app.include_router(router)
    else:
        app.routes.append(UnknownRoute())
    with pytest.raises(InventoryError, match="unknown_route_type"):
        inventory_app(app)


def test_opaque_mount_is_rejected():
    async def opaque(scope, receive, send):
        pass

    app = FastAPI(openapi_url=None)
    app.mount("/opaque", opaque)
    with pytest.raises(InventoryError, match="opaque_mount"):
        inventory_app(app)


def test_factory_arguments_are_compared_and_secrets_omitted():
    from app.deps import require_flag, require_scope

    assert callable_marker(require_scope("profile:read")) != callable_marker(
        require_scope("profile:write")
    )
    assert callable_marker(require_flag("exercise")) != callable_marker(require_flag("sleep"))
    policy = replace(
        cheap_policy(),
        authentication=(EnforcementRef(name(scope_factory("one")), arguments=(("scope", "one"),)),),
    )
    assert "missing_required_marker" in codes(
        observe_fixture(dependencies=(scope_factory("two"),)), {policy.key: policy}
    )
    assert (
        codes(observe_fixture(dependencies=(scope_factory("one"),)), {policy.key: policy}) == set()
    )

    def factory(secret):
        async def dependency():
            return secret

        return dependency

    assert callable_marker(factory("must-not-snapshot")).arguments == ()


def test_feature_capability_and_operator_semantics():
    from app.deps import get_current_user

    policy = replace(cheap_policy(), feature_actions=(FeatureAction("not-a-flag", "use"),))
    assert "unknown_feature" in codes(observe_fixture(), {policy.key: policy})
    policy = replace(
        cheap_policy(),
        realm="capability",
        family_source="stored-binding",
        capability=CapabilityPolicy("link", None, True),
    )
    assert "missing_capability_resolver" in codes(observe_fixture(), {policy.key: policy})
    policy = replace(cheap_policy(), realm="operator-session")
    assert "operator_uses_patient_auth" in codes(
        observe_fixture(dependencies=(get_current_user,)), {policy.key: policy}
    )


def test_authenticated_expensive_operations_also_need_budgets():
    policy = replace(cheap_policy(), realm="PAT", cost=("decrypt",))
    assert "expensive_without_budget" in codes(observe_fixture(), {policy.key: policy})


@pytest.mark.asyncio
async def test_optional_off_requires_executed_pre_work_denial_proof():
    from fastapi import HTTPException

    counts = dict(db_reads=0, cipher=0, kms=0, kdf=0, vendor=0, mail=0)
    enabled = False

    async def optional():
        if not enabled:
            raise HTTPException(404, "unavailable")
        counts["kdf"] += 1
        return {}

    policy = replace(
        cheap_policy(), cost=("kdf",), feature_actions=(FeatureAction("exercise", "use"),)
    )
    debt = debt_for(policy, endpoint=name(optional))
    base = baseline_for(policy, endpoint=name(optional))
    policy = replace(policy, legacy_cost_debt=debt[policy.key])
    app = fixture_app(endpoint=optional)
    observed = inventory_app(app)
    assert "legacy_cost_debt_at_launch" in codes(
        observed, {policy.key: policy}, baseline=base, debt=debt, launch=True
    )
    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
        response = await client.get("/probe")
    proof = DenialProofResult(profile="launch", refused_status=response.status_code, **counts)
    assert (
        codes(
            observed,
            {policy.key: policy},
            baseline=base,
            debt=debt,
            launch=True,
            disabled_proofs={policy.key: proof},
        )
        == set()
    )
    for bad in (
        replace(proof, kdf=1),
        replace(proof, refused_status=200),
        replace(proof, profile="dev"),
    ):
        assert "legacy_cost_debt_at_launch" in codes(
            observed,
            {policy.key: policy},
            baseline=base,
            debt=debt,
            launch=True,
            disabled_proofs={policy.key: bad},
        )


@pytest.mark.asyncio
async def test_cors_behavior_is_middleware_not_an_invented_options_operation():
    app = fixture_app()
    app.add_middleware(
        CORSMiddleware, allow_origins=["https://allowed.test"], allow_methods=["GET"]
    )
    observed = inventory_app(app)
    assert [o.key.method for o in observed] == ["GET"]
    assert observed[0].middleware[0].callable == "starlette.middleware.cors.CORSMiddleware"
    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
        for origin, expected in [("https://allowed.test", 200), ("https://denied.test", 400)]:
            response = await client.options(
                "/probe", headers={"Origin": origin, "Access-Control-Request-Method": "GET"}
            )
            assert response.status_code == expected
    app.add_api_route("/probe", probe, methods=["OPTIONS"])
    assert OperationKey("OPTIONS", "/probe") in {o.key for o in inventory_app(app)}


def test_existing_registry_resolves_settings_and_reports_open_outages_honestly():
    registry = limiter_registry(Settings(ai_rate_per_minute=7, ai_rate_per_day=17))
    assert registry["ai.minute"].ceiling == 7
    assert registry["ai.day"].ceiling == 17
    assert registry["ai.minute"].outage_mode == "open"
    # The purpose matrix; pending account reservations are capped at five.
    network, account = registry["auth.login.network"], registry["auth.login.account"]
    assert (network.ceiling, network.window_seconds, network.outage_mode) == (60, 60, "closed")
    assert (account.ceiling, account.maximum_concurrency, account.outage_mode) == (
        None,
        5,
        "closed",
    )
    with pytest.raises(TypeError):
        registry["new"] = fixture_budget()


def test_arbitrary_key_named_closures_are_not_serialized_as_policy_captures():
    def factory(key):
        async def dependency():
            return key

        return dependency

    assert callable_marker(factory("secret-key-material")).arguments == ()


def test_cost_cannot_be_reclassified_cheap_when_source_still_calls_kdf():
    from app.security.passwords import hash_password

    async def expensive():
        return hash_password("synthetic")

    observed = observe_fixture(endpoint=expensive)
    policy = cheap_policy()
    assert "cost_downgrade" in codes(observed, {policy.key: policy})


def test_known_family_kdf_needs_family_and_process_limits():
    budget = replace(fixture_budget(), key_source="process", ceiling=None, window_seconds=None)
    policy = replace(
        cheap_policy(),
        realm="patient-session",
        family_source="path",
        cost=("kdf",),
        limiter_ids=(budget.id,),
    )
    assert "expensive_without_budget" in codes(
        observe_fixture(dependencies=(enforced_budget,)),
        {policy.key: policy},
        budgets={budget.id: budget},
    )


@pytest.mark.parametrize("cost", ["parser", "zip"])
def test_parser_and_build_require_body_decoded_and_concurrency_bounds(cost):
    budget = fixture_budget()
    policy = replace(cheap_policy(), cost=(cost,), limiter_ids=(budget.id,))
    observed = observe_fixture(dependencies=(enforced_budget,))
    assert "expensive_without_budget" in codes(
        observed, {policy.key: policy}, budgets={budget.id: budget}
    )
    budget = replace(budget, body_limit_bytes=1024, decoded_limit_bytes=4096)
    assert codes(observed, {policy.key: policy}, budgets={budget.id: budget}) == set()


def test_middleware_observations_record_safe_preflight_configuration():
    app = fixture_app()
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["https://allowed.test"],
        allow_methods=["GET"],
        allow_credentials=True,
    )
    marker = inventory_app(app)[0].middleware[0]
    assert dict(marker.arguments) == {
        "allow_origins": ("https://allowed.test",),
        "allow_methods": ("GET",),
        "allow_credentials": True,
    }


@pytest.mark.parametrize(
    "field,value",
    [
        ("cost", ()),
        ("cost", ("made-up",)),
        ("realm", "made-up"),
        ("family_source", "caller-input"),
        ("exposure", "made-up"),
    ],
)
def test_invalid_policy_vocabulary_fails_closed(field, value):
    policy = replace(cheap_policy(), **{field: value})
    assert "invalid_policy" in codes(observe_fixture(), {policy.key: policy})


def test_actual_scope_and_flag_captures_must_match_required_marker():
    from app.deps import require_flag, require_scope

    for factory, first, second in [
        (require_scope, "profile:read", "profile:write"),
        (require_flag, "exercise", "sleep"),
    ]:
        marker = callable_marker(factory(first))
        ref = EnforcementRef(marker.callable, arguments=marker.arguments)
        policy = replace(cheap_policy(), authentication=(ref,))
        assert codes(observe_fixture(dependencies=(factory(first),)), {policy.key: policy}) == set()
        assert "missing_required_marker" in codes(
            observe_fixture(dependencies=(factory(second),)), {policy.key: policy}
        )


def test_unknown_factories_cannot_snapshot_arbitrary_scope_or_role_state():
    def factory(scope, role):
        async def dependency():
            return scope, role

        return dependency

    assert callable_marker(factory("private scope", "private role")).arguments == ()


def test_pat_registry_reports_actual_settings_and_unbounded_open_store_wait():
    registry = limiter_registry(Settings(api_rate_per_minute=11, api_rate_per_day=19))
    assert (registry["pat.minute"].ceiling, registry["pat.day"].ceiling) == (11, 19)
    assert registry["pat.minute"].outage_mode == "open"
    assert registry["pat.minute"].wait_deadline_seconds == float("inf")


def test_reviewed_cost_debt_can_describe_an_existing_open_but_executed_control():
    policy = replace(cheap_policy(), cost=("kdf",), limiter_ids=("fixture.kdf",))
    debt = debt_for(policy)
    base = baseline_for(policy)
    policy = replace(policy, legacy_cost_debt=debt[policy.key])
    budget = replace(fixture_budget(), outage_mode="open")
    assert (
        codes(
            observe_fixture(dependencies=(enforced_budget,)),
            {policy.key: policy},
            baseline=base,
            debt=debt,
            budgets={budget.id: budget},
        )
        == set()
    )
    assert "unenforced_limiter" in codes(
        observe_fixture(),
        {policy.key: policy},
        baseline=base,
        debt=debt,
        budgets={budget.id: budget},
    )


def test_a_global_bucket_does_not_excuse_capability_counters_before_hash_match():
    global_budget = fixture_budget()
    token_budget = replace(fixture_budget("fixture.token"), key_source="capability")
    policy = replace(cheap_policy(), cost=("kdf",), limiter_ids=(global_budget.id, token_budget.id))
    assert "capability_limiter_before_proof" in codes(
        observe_fixture(dependencies=(enforced_budget,)),
        {policy.key: policy},
        budgets={b.id: b for b in (global_budget, token_budget)},
    )


def test_shared_budget_can_have_exact_bindings_for_more_than_one_handler():
    budget = fixture_budget()
    other_binding = replace(
        budget.enforcement[0],
        callable=name(unused_budget),
        call_chain=(name(unused_budget), name(finite_admission)),
    )
    budget = replace(budget, enforcement=(other_binding, *budget.enforcement))
    policy = replace(cheap_policy(), cost=("kdf",), limiter_ids=(budget.id,))
    assert (
        codes(
            observe_fixture(dependencies=(enforced_budget,)),
            {policy.key: policy},
            budgets={budget.id: budget},
        )
        == set()
    )


def test_unmatched_prelookup_binding_does_not_prove_order_for_this_operation():
    budget = fixture_budget()
    other_binding = replace(
        budget.enforcement[0],
        callable=name(unused_budget),
        call_chain=(name(unused_budget), name(finite_admission)),
    )
    budget = replace(
        budget, enforcement=(other_binding, replace(budget.enforcement[0], phase="post-proof"))
    )
    policy = replace(cheap_policy(), cost=("kdf",), limiter_ids=(budget.id,))
    assert "anonymous_expensive_without_budget" in codes(
        observe_fixture(dependencies=(enforced_budget,)),
        {policy.key: policy},
        budgets={budget.id: budget},
    )


def test_existing_debt_cannot_expand_when_an_enforced_control_is_removed():
    policy = replace(cheap_policy(), cost=("kdf",), limiter_ids=("fixture.kdf",))
    budget = replace(fixture_budget(), maximum_concurrency=None)
    debt = debt_for(policy, missing_controls=("kdf-concurrency",))
    base = baseline_for(policy)
    policy = replace(policy, legacy_cost_debt=debt[policy.key])
    assert (
        codes(
            observe_fixture(dependencies=(enforced_budget,)),
            {policy.key: policy},
            baseline=base,
            debt=debt,
            budgets={budget.id: budget},
        )
        == set()
    )
    removed = replace(policy, limiter_ids=())
    assert "invalid_legacy_cost_debt" in codes(
        observe_fixture(),
        {policy.key: removed},
        baseline=base,
        debt=debt,
        budgets={budget.id: budget},
    )
    opened = replace(budget, outage_mode="open")
    assert "invalid_legacy_cost_debt" in codes(
        observe_fixture(dependencies=(enforced_budget,)),
        {policy.key: policy},
        baseline=base,
        debt=debt,
        budgets={opened.id: opened},
    )


def test_crossed_parameter_templates_require_exact_overlap_review():
    app = FastAPI(openapi_url=None)
    app.add_api_route("/items/{id}/details", probe)
    app.add_api_route("/items/special/{other}", probe)
    observed = inventory_app(app)
    policies = {o.key: cheap_policy(o.key) for o in observed}
    assert "unreviewed_overlap" in codes(observed, policies)
    later = observed[1].key
    policies[later] = replace(
        policies[later],
        overlap_reasons=((observed[0].key, "The first route handles /items/special/details"),),
    )
    assert codes(observed, policies) == set()


@pytest.mark.parametrize(
    "first,second",
    [
        ("/assets/{path:path}", "/assets/a/b"),
        ("/items/{id}/details", "/items/special/{other}"),
        ("/items/{id:int}", "/items/{other:float}"),
        ("/files/{name}.csv", "/files/report.{ext}"),
    ],
)
def test_intersecting_templates_do_not_escape_with_different_parameter_samples(first, second):
    app = FastAPI(openapi_url=None)
    app.add_api_route(first, probe)
    app.add_api_route(second, probe)
    observed = inventory_app(app)
    assert "unreviewed_overlap" in codes(observed, {o.key: cheap_policy(o.key) for o in observed})


def test_disjoint_literal_segments_need_no_overlap_exception():
    app = FastAPI(openapi_url=None)
    for path in ("/items/{id}/left", "/items/special/right", "/other/{name}"):
        app.add_api_route(path, probe)
    observed = inventory_app(app)
    assert codes(observed, {o.key: cheap_policy(o.key) for o in observed}) == set()


_SHARED_VALIDATIONS: dict[bool, tuple] = {}


def validate_current_app(observed, *, launch=False):
    """The process-shared started inventory is validated once per launch profile: its rows,
    the reviewed policies, budgets and sealed inputs are fixed for the process, and the result
    is a tuple of frozen violations. Any other inventory is validated on every call."""
    from tests.shared_inventory import is_shared_started

    if not is_shared_started(observed):
        return _validate_current_app(observed, launch=launch)
    if launch not in _SHARED_VALIDATIONS:
        _SHARED_VALIDATIONS[launch] = tuple(_validate_current_app(observed, launch=launch))
    return _SHARED_VALIDATIONS[launch]


def _validate_current_app(observed, *, launch=False):
    from scripts.generate_route_policy import load_inputs

    # The core's sealed inputs merged with those of each loaded extension.
    _, _, baseline, debt, _ = load_inputs()
    return validate_policies(
        observed,
        OPERATION_POLICIES,
        budgets=limiter_registry(Settings()),
        baseline=baseline,
        debt=debt,
        launch=launch,
    )


@pytest.fixture
def policy_startup(request):
    # The strict lane runs real startup against its migrated stores. Local policy
    # tests execute the same lifespan with external IO replaced, never the hook.
    if request.config.getoption("--require-security-foundation"):
        # Real startup runs the session guard against the lane's shared database, which holds
        # earlier tests' opaque sessions: "prepare" refuses to start over them, "enforce"
        # starts, and the route inventory is identical in both modes.
        from app.config import get_settings

        settings = get_settings()
        previous_mode = settings.session_mode
        settings.session_mode = "enforce"
        try:
            yield
        finally:
            settings.session_mode = previous_mode
        return
    from scripts.generate_route_policy import offline_inventory_startup

    with offline_inventory_startup():
        yield


@pytest.fixture
async def started_app_inventory(request, policy_startup):
    """The started default app's inventory, for tests that only read it. The strict lane
    starts the real app against its stores in every test; elsewhere one offline start per
    process is shared (a tuple of frozen rows)."""
    if request.config.getoption("--require-security-foundation"):
        from app.main import create_app
        from scripts.generate_route_policy import started_inventory
        from tests.conftest import pair_shared_pg_ledger

        # Startup verifies the erasure ledger against the lane's shared database. Pair it with
        # this test's ledger directory first (as the PG-body hook does), or an index left by an
        # earlier test reads as lost history: startup commits the verification fence and every
        # later fence-checked test on the database refuses.
        url = os.environ.get("DM_TEST_DATABASE_URL", "")
        if "postgresql" in url:
            await pair_shared_pg_ledger(url)
        return await started_inventory(create_app())
    from tests.shared_inventory import offline_started_inventory

    return await offline_started_inventory()


def test_generator_inventory_needs_no_database_or_redis(monkeypatch, capsys):
    from app import db, main
    from scripts import generate_route_policy as generator

    def no_database(*args, **kwargs):
        raise AssertionError("route inventory attempted database access")

    monkeypatch.setattr(db, "SessionLocal", no_database)
    monkeypatch.setattr(main, "SessionLocal", no_database)
    monkeypatch.setattr(main, "open_redis", AsyncMock(side_effect=AssertionError("Redis access")))
    monkeypatch.setattr(sys, "argv", ["generate_route_policy.py", "--inventory"])
    assert generator.main() == 0
    observed = json.loads(capsys.readouterr().out)["operations"]
    assert any(row["key"] == {"method": "GET", "path": "/healthz"} for row in observed)


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_strict_policy_startup_after_sqlite_fixture_keeps_erasure_guard(
    db_session, monkeypatch, tmp_path, request, configured_parser_client, memory_auth_policy
):
    import datetime as dt
    from inspect import unwrap

    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app import db, main
    from app.models.erasure import ErasureRequest
    from app.models.instance_setting import InstanceSetting
    from app.services.authority_repair import _REPAIR_KEYS
    from app.services.erasure import ledger
    from scripts.generate_route_policy import started_inventory
    from tests import conftest

    settings = main.get_settings().model_copy(
        update={
            "auto_create_schema": False,
            "blob_backend": "db",
            "erasure_ledger_dir": str(tmp_path),
        }
    )
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    monkeypatch.setattr(ledger, "get_settings", lambda: settings)
    monkeypatch.setattr(db, "SessionLocal", async_sessionmaker(db_session.bind))
    monkeypatch.setattr(main, "engine", SimpleNamespace(dispose=AsyncMock()))
    monkeypatch.setattr(main, "open_redis", AsyncMock(return_value=AsyncMock()))
    monkeypatch.setattr(main, "_snapshot_loop", AsyncMock())
    # db_session creates tables without running the migrations' startup repairs.
    # Supply their completion metadata while leaving both startup guards real.
    for key in _REPAIR_KEYS.values():
        db_session.add(InstanceSetting(key=key, value={"state": "complete", "version": 1}))
    await db_session.commit()
    # Match client -> nested monkeypatch -> client disposal -> monkeypatch undo.
    # Mixing manual restoration with monkeypatch resurrected the disposed SQLite DB.
    client_fixture = asynccontextmanager(unwrap(conftest.client))
    with monkeypatch.context() as fixture_patch:
        async with client_fixture(
            configured_parser_client, fixture_patch, request, memory_auth_policy, tmp_path
        ):
            fixture_patch.setattr(db, "SessionLocal", db.SessionLocal)

    strict_request = SimpleNamespace(config=SimpleNamespace(getoption=lambda _: True))
    with contextmanager(policy_startup.__wrapped__)(strict_request):
        observed = await started_inventory(main.create_app())
        assert {row.key for row in observed} == set(OPERATION_POLICIES)

        now = dt.datetime.now(dt.UTC)
        db_session.add(
            ErasureRequest(
                scope="family", requested_via="reapply", accepted_at=now, next_attempt_at=now
            )
        )
        await db_session.commit()
        with pytest.raises(RuntimeError, match="1 unfinished reapply requests"):
            await ledger.startup_guard(production=True)


@pytest.mark.asyncio
async def test_runtime_lifespan_freezes_root_and_mounted_registration(policy_startup):
    from app.main import create_app

    app = create_app()
    child = FastAPI(openapi_url=None)
    app.mount("/synthetic-child", child)
    async with app.router.lifespan_context(app):
        for application in (app, child):
            with pytest.raises((AttributeError, TypeError)):
                application.add_api_route("/late", probe)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.get("/healthz")).status_code == 200


def test_measurement_reference_sealed_input_amendment():
    directory = ROOT / "tests/snapshots"
    baseline = json.loads((directory / "route-policy-baseline.json").read_text())["operations"]
    debt = json.loads((directory / "route-policy-legacy-debt.json").read_text())["operations"]
    review = json.loads((directory / "route-policy-review.json").read_text())
    key = {"method": "GET", "path": "/measurement-reference"}
    expected_baseline = {
        "cost": ["bounded-db"],
        "endpoint": "app.api.measurement.get_measurement_reference",
        "key": key,
    }
    expected_debt = {
        **expected_baseline,
        "missing_controls": ["closed-admission"],
        "owner_finding": "admission-domain-records",
        "owner_package": "admission-domain-records",
        "reason": "bounded-db; missing closed-admission",
    }
    # 539 baseline / 520 debt rows were sealed; 47 rows belong to handlers outside this tree.
    assert len(baseline) == 539 - 47
    assert len(debt) == 520 - 47
    assert [row for row in baseline if row["key"] == key] == [expected_baseline]
    assert [row for row in debt if row["key"] == key] == [expected_debt]
    bounds_debt = next(row for row in debt if row["key"]["path"] == "/measurement-bounds")
    assert {field for field in expected_debt if expected_debt[field] != bounds_debt[field]} == {
        "key",
        "endpoint",
    }
    browser_operations = {
        ("POST", "/admin/auth/browser-context"),
        ("POST", "/admin/auth/logout"),
        ("POST", "/auth/browser-context"),
        ("POST", "/auth/legacy-exchange"),
    }
    # Browser transport, bulk proof and recovery acknowledgement add reviewed operations
    # without expanding sealed inputs.
    # Reviewed in the core's file or the hosted extension's (this file runs in the full edition).
    from scripts.generate_route_policy import load_inputs

    reviewed_keys = {(key.method, key.path) for key in load_inputs()[0]}
    step_up_operations = {
        ("POST", "/auth/step-up"),
        ("POST", "/auth/step-up/passkey/begin"),
    }
    assert step_up_operations <= reviewed_keys
    code_operations = {
        (method, "/units/{family_id}/connection-code") for method in ("GET", "POST", "DELETE")
    }
    assert code_operations <= reviewed_keys
    recovery_operations = {("POST", "/auth/2fa/recovery/acknowledge")}
    assert recovery_operations <= reviewed_keys
    claim_operations = {
        (method, "/families/{family_id}/members/{member_id}/claim-grants")
        for method in ("POST", "DELETE")
    }
    assert claim_operations <= reviewed_keys
    # Only the generated docs leave live review, not sealed history.
    disabled_docs = {(method, path) for method in ("GET", "HEAD") for path in DOC_PATHS}
    assert disabled_docs.isdisjoint(reviewed_keys)
    assert disabled_docs <= {(row["key"]["method"], row["key"]["path"]) for row in baseline}
    owner_operations = {
        ("POST", "/auth/signin-link/request"),
        ("POST", "/auth/signin-link/exchange"),
    }
    assert owner_operations <= reviewed_keys
    catalog_operations = {
        ("GET", "/families/{family_id}/catalog-repair"),
        ("POST", "/families/{family_id}/records/{record_id}/repair-catalog"),
    }
    assert catalog_operations <= reviewed_keys
    record_link_operations = {("GET", "/families/{family_id}/records/{record_id}/document-links")}
    assert record_link_operations <= reviewed_keys
    # The capability open/action adapters (no baseline or debt rows).
    from tests.test_capability_policy import CAPABILITY_ROUTES

    capability_operations = {("POST", path) for path in CAPABILITY_ROUTES}
    assert capability_operations <= reviewed_keys
    # The operator UV ceremony and self-only notices (no baseline or debt rows).
    operator_operations = {
        ("POST", "/admin/auth/factor/complete"),
        ("POST", "/admin/auth/enrollment/options"),
        ("POST", "/admin/auth/enrollment/complete"),
        ("GET", "/admin/auth/security-notices"),
        # Fresh step-up and the online factor reset.
        ("POST", "/admin/auth/step-up/options"),
        ("POST", "/admin/auth/step-up/complete"),
        ("POST", "/admin/admins/{admin_id}/factor-reset"),
        # The operator's own password and passkeys.
        ("POST", "/admin/auth/password"),
        ("GET", "/admin/auth/passkeys"),
        ("POST", "/admin/auth/passkeys/options"),
        ("POST", "/admin/auth/passkeys/complete"),
        ("DELETE", "/admin/auth/passkeys/{passkey_id}"),
        # Families without an owner.
        ("GET", "/admin/ownerless-families"),
        ("POST", "/admin/families/{family_id}/memberships/{membership_id}/owner"),
    }
    assert operator_operations <= reviewed_keys
    # The security console's routes (no baseline or debt rows).
    secops_operations = {key for key in reviewed_keys if key[1].startswith("/admin/secops/")}
    # 21 console routes; the hosted extension adds 4 agent-key + 2 proposal routes.
    assert len(secops_operations) == (27 if hosted() else 21)
    # The operator agent's MCP endpoint: POST, and GET/DELETE answering 405 (no baseline or debt).
    agent_mcp_operations = {("POST", "/admin/mcp"), ("GET", "/admin/mcp"), ("DELETE", "/admin/mcp")}
    if hosted():
        assert agent_mcp_operations <= reviewed_keys
    else:
        assert agent_mcp_operations.isdisjoint(reviewed_keys)
    # The patient AI-assistant connector: management + consent, the
    # anonymous OAuth server and its discovery documents (no baseline or debt rows).
    connector_operations = {
        ("GET", "/me/mcp"),
        ("POST", "/me/mcp/tokens"),
        ("DELETE", "/me/mcp/grants/{grant_id}"),
        ("GET", "/me/mcp/authorize/{handle}"),
        ("POST", "/me/mcp/authorize/{handle}"),
        ("POST", "/api/v1/oauth/register"),
        ("GET", "/api/v1/oauth/authorize"),
        ("POST", "/api/v1/oauth/token"),
        ("POST", "/api/v1/oauth/revoke"),
        ("GET", "/.well-known/oauth-protected-resource"),
        ("GET", "/.well-known/oauth-protected-resource/api/v1/mcp"),
        ("GET", "/.well-known/oauth-authorization-server"),
        ("GET", "/.well-known/oauth-authorization-server/api/v1/oauth"),
    }
    assert connector_operations <= reviewed_keys
    # The patient MCP endpoint: POST, and GET/DELETE answering 405 (no baseline or debt).
    patient_mcp_operations = {
        ("POST", "/api/v1/mcp"),
        ("GET", "/api/v1/mcp"),
        ("DELETE", "/api/v1/mcp"),
    }
    assert patient_mcp_operations <= reviewed_keys
    # The home tiles' per-series latest read, closed-admitted (no baseline or debt row).
    tile_operations = {("GET", "/families/{family_id}/measurements/latest")}
    assert tile_operations <= reviewed_keys
    # The review preview, under the closed report.work.family budget.
    review_operations = {("POST", "/families/{family_id}/members/{member_id}/report-preview")}
    assert review_operations <= reviewed_keys
    # Account-takeover hardening: new public and session routes (no baseline or debt rows).
    takeover_operations = {
        ("POST", "/auth/rescue"),
        ("DELETE", "/auth/reset-hold"),
        ("POST", "/auth/passkey-factor/begin"),
        ("POST", "/auth/passkey-factor/complete"),
        ("GET", "/me/security-activity"),
    }
    assert takeover_operations <= reviewed_keys
    # The authorised intake detail, closed-admitted (no baseline or debt row).
    intake_operations = {("GET", "/families/{family_id}/intake-submissions/{submission_id}")}
    assert intake_operations <= reviewed_keys
    # Medication supply: the stock read, write and removal, each closed-admitted (no baseline or
    # debt row).
    stock = "/families/{family_id}/supplements/{supplement_id}/stock"
    supply_operations = {("GET", stock), ("POST", stock), ("DELETE", stock + "/{event_id}")}
    assert supply_operations <= reviewed_keys
    tno_auth_operations = {
        ("GET", "/auth/vault-epoch"),
        ("POST", "/auth/opaque/register/start"),
        ("POST", "/auth/opaque/register/finish"),
        ("POST", "/auth/opaque/login/start"),
        ("POST", "/auth/opaque/login/finish"),
        ("GET", "/auth/vault-keys"),
        ("POST", "/auth/strict-tno"),
        ("POST", "/auth/recovery-escrow/start"),
        ("POST", "/auth/recovery-escrow/release"),
        ("GET", "/units/{family_id}/member-keys/public"),
        ("POST", "/units/{family_id}/member-keys"),
        # The recovery wrap a device opens to check a phrase without sending it.
        ("GET", "/units/{family_id}/recovery-phrase/wrap"),
        # The password-never-sent invitation, re-auth, password-change and reset ceremonies,
        # each closed-admitted on its own call path (no baseline or debt row).
        ("POST", "/auth/opaque/invitations/start"),
        ("POST", "/auth/opaque/invitations/finish"),
        ("POST", "/auth/opaque/reauth/start"),
        ("POST", "/auth/opaque/reauth/finish"),
        ("POST", "/auth/opaque/change-password/start"),
        ("POST", "/auth/opaque/change-password/finish"),
        ("POST", "/auth/opaque/reset/start"),
        ("POST", "/auth/opaque/reset/finish"),
    }
    assert tno_auth_operations <= reviewed_keys
    # ADR-0061 device-sealed outward sharing: the prepare/upload/activate/pending operations and
    # the emergency contact key, each closed-admitted on its own budget (no baseline or debt row).
    family = "/families/{family_id}"
    outward_operations = {
        ("POST", family + "/members/{member_id}/report-links/prepare"),
        ("POST", family + "/documents/{document_id}/share-links/prepare"),
        ("POST", family + "/collections/{collection_id}/share-links/prepare"),
        ("POST", family + "/report-links/{link_id}/activate"),
        ("POST", family + "/share-links/{link_id}/activate"),
        ("PUT", family + "/outward-blobs/{blob_id}"),
        ("GET", family + "/outward/pending"),
        ("POST", family + "/report-schedules/{schedule_id}/runs/prepare"),
        ("POST", family + "/report-schedules/{schedule_id}/runs/{run_id}/activate"),
        ("POST", family + "/breakglass/grants/{grant_id}/snapshot/prepare"),
        ("POST", family + "/breakglass/grants/{grant_id}/snapshot/activate"),
        ("GET", family + "/break-glass-contacts/{connection_id}/key"),
    }
    assert outward_operations <= reviewed_keys
    # ADR-0062: the public minimum-version policy read (no baseline or debt row).
    client_policy_operations = {("GET", "/client-policy")}
    assert client_policy_operations <= reviewed_keys
    # Retired with their handlers; their sealed baseline and debt rows stay as history.
    retired_operations = {
        ("POST", family + "/events/{event_id}/complete"),
        ("POST", family + "/records/{record_id}/shares"),
        ("GET", family + "/shares/incoming"),
        ("GET", family + "/shares/incoming/{shared_id}"),
        ("GET", family + "/shares/outgoing"),
        ("GET", family + "/records/{record_id}/documents"),
        ("DELETE", family + "/daily-checkins/{checkin_id}"),
        ("POST", "/admin/measurement-compaction/run"),
        ("POST", "/admin/reindex"),
        ("GET", "/invitations/lookup"),
        ("POST", "/invitations/accept"),
        ("POST", "/auth/email/verify-link"),
        ("POST", "/inbound/confirm-sender"),
        ("GET", "/shared/report/{token}"),
        ("GET", "/shared/report/{token}/meta"),
        ("GET", "/shared/intake/{token}"),
        ("GET", "/shared/intake/{token}/meta"),
        ("POST", "/shared/intake/{token}"),
        ("GET", "/shared/{token}"),
        ("GET", "/shared/{token}/meta"),
    }
    assert not retired_operations & reviewed_keys
    # A restored family's one-time claim link: the start closed-admitted, the finish under the
    # family-erase re-auth (no baseline or debt row).
    family_claim_operations = {("POST", "/family-claims/start"), ("POST", "/family-claims/finish")}
    assert family_claim_operations <= reviewed_keys
    assert len(reviewed_keys) == (
        # The core alone lacks the 47 operations of moved handlers with sealed rows (and the
        # agent MCP routes).
        541
        - (0 if hosted() else 47)
        + len(browser_operations)
        + len(step_up_operations)
        + len(code_operations)
        + len(recovery_operations)
        + len(claim_operations)
        - len(disabled_docs)
        - len(retired_operations)
        + len(owner_operations)
        + len(catalog_operations)
        + len(record_link_operations)
        + len(capability_operations)
        + len(operator_operations)
        + len(secops_operations)
        + (len(agent_mcp_operations) if hosted() else 0)
        + len(connector_operations)
        + len(patient_mcp_operations)
        + len(tile_operations)
        + len(review_operations)
        + len(takeover_operations)
        + len(intake_operations)
        + len(supply_operations)
        + len(tno_auth_operations)
        + len(outward_operations)
        + len(client_policy_operations)
        + len(family_claim_operations)
        # One hosted operation reviewed without a baseline row.
        + (1 if hosted() else 0)
    )
    assert browser_operations <= reviewed_keys
    # The change retires the request's live proposal; the sealed historical debt stays intact.
    connection_request = {"method": "POST", "path": "/units/{family_id}/connections"}
    assert any(row["key"] == connection_request for row in debt)
    assert not any(row["key"] == connection_request for row in review["debt_proposals"])
    # 519 proposals in all: the hosted extension's review holds the 47 of its moved handlers.
    assert len(review["debt_proposals"]) == 519 - 47 - len(retired_operations)
    if hosted():
        hosted_review = ROOT / HOSTED_REVIEW_DIR / "route-policy-review.json"
        assert len(json.loads(hosted_review.read_text())["debt_proposals"]) == 47
    assert [row for row in review["debt_proposals"] if row["key"] == key] == [expected_debt]
    policy = next(row for row in review["operations"] if row["key"] == key)
    assert policy["legacy_cost_debt"] == expected_debt
    bounds_policy = next(
        row for row in review["operations"] if row["key"]["path"] == "/measurement-bounds"
    )
    for field in ("realm", "authentication", "cost", "family_source", "feature_actions"):
        assert policy[field] == bounds_policy[field]


@pytest.mark.asyncio
async def test_every_effective_operation_has_a_reviewed_policy(started_app_inventory):
    observed = started_app_inventory
    assert {row.key for row in observed} == set(OPERATION_POLICIES)
    assert validate_current_app(observed) == ()


@pytest.mark.asyncio
async def test_record_document_links_policy_requires_closed_admission(started_app_inventory):
    """The combined reverse read is reviewed with its own closed family budget,
    bound to the handler's exact call chain and its real-store regression node."""
    key = {"method": "GET", "path": "/families/{family_id}/records/{record_id}/document-links"}
    review = json.loads((ROOT / "tests/snapshots/route-policy-review.json").read_text())
    row = next(row for row in review["operations"] if row["key"] == key)
    assert (
        row["endpoint"],
        row["realm"],
        row["cost"],
        row["family_source"],
        row["limiter_ids"],
        row["legacy_cost_debt"],
        row["authority"]["role"],
    ) == (
        "app.api.documents.record_document_links",
        "patient-session",
        ["bounded-db"],
        "path",
        ["record-links.family"],
        None,
        "viewer|member|admin|owner",
    )
    assert not any(debt["key"] == key for debt in review["debt_proposals"])
    budget = limiter_registry(Settings())["record-links.family"]
    assert (
        budget.key_source,
        budget.ceiling,
        budget.window_seconds,
        budget.wait_deadline_seconds,
        budget.outage_mode,
    ) == ("family", 120, 60, 1.0, "closed")
    [ref] = budget.enforcement
    assert (ref.kind, ref.phase, ref.call_chain, ref.regression_node) == (
        "service-call",
        "handler",
        (
            "app.api.documents.record_document_links",
            "app.services.cost_admission.admit_record_document_links",
        ),
        "tests/test_record_document_links_pg.py::test_record_document_links_admission",
    )
    observed = started_app_inventory
    assert [v for v in validate_current_app(observed) if v.operation.path == key["path"]] == []


@pytest.mark.asyncio
async def test_secops_policies_require_closed_admission(started_app_inventory):
    """Each of the console's operations is reviewed on one closed per-operator budget, bound to
    its own gate, and none leans on sealed cost debt."""
    prefix = "/admin/secops/"
    review = json.loads((ROOT / "tests/snapshots/route-policy-review.json").read_text())
    # The agent-key and proposal routes are reviewed in the hosted extension's own file.
    hosted_review = ROOT / HOSTED_REVIEW_DIR / "route-policy-review.json"
    if hosted():
        extra = json.loads(hosted_review.read_text())
        review["operations"] = [*review["operations"], *extra["operations"]]
        review["debt_proposals"] = [*review["debt_proposals"], *extra["debt_proposals"]]
    rows = [row for row in review["operations"] if row["key"]["path"].startswith(prefix)]
    observed = started_app_inventory
    secops = tuple(row for row in observed if row.key.path.startswith(prefix))
    assert {OperationKey(**row["key"]) for row in rows} == {row.key for row in secops}
    assert len(rows) == (27 if hosted() else 21)

    for row in rows:
        assert row["realm"] == "operator-session"
        assert row["legacy_cost_debt"] is None
        assert len(row["limiter_ids"]) == 1
        assert not any(debt["key"] == row["key"] for debt in review["debt_proposals"])
        # A GET holds the read budget, and every effect holds the smaller one.
        expected = "read" if row["key"]["method"] == "GET" else "respond"
        assert row["limiter_ids"] == [f"admin.secops.{expected}.user"]

    budgets = limiter_registry(Settings())
    for id, shape in (
        ("admin.secops.read.user", ("user", 120, 60, 1.0, "closed")),
        ("admin.secops.respond.user", ("user", 30, 60, 1.0, "closed")),
    ):
        budget = budgets[id]
        assert shape == (
            budget.key_source,
            budget.ceiling,
            budget.window_seconds,
            budget.wait_deadline_seconds,
            budget.outage_mode,
        )

    assert [v for v in validate_current_app(observed) if v.operation.path.startswith(prefix)] == []
    for row in secops:
        policy = OPERATION_POLICIES[row.key]
        assert "expensive_without_budget" in codes(
            (row,), {row.key: replace(policy, limiter_ids=())}, budgets=budgets
        )


@pytest.mark.asyncio
async def test_sse_ticket_policies_bind_the_hash_and_the_live_session(started_app_inventory):
    """GET /events resolves a stored, hash-bound capability and rechecks the shared
    session authority; POST /events/ticket rechecks it under locks. Removing any of these, or
    pointing at a missing regression, fails; the sealed debt rows stay byte-identical."""
    from scripts.generate_route_policy import load_baseline, load_debt

    observed = started_app_inventory
    snapshots = ROOT / "tests/snapshots"
    baseline = load_baseline(snapshots / "route-policy-baseline.json")
    debt = load_debt(snapshots / "route-policy-legacy-debt.json")
    get_key, post_key = OperationKey("GET", "/events"), OperationKey("POST", "/events/ticket")

    def check(key, policy):
        rows = [row for row in observed if row.key == key]
        return codes(
            rows,
            {key: policy},
            baseline={k: v for k, v in baseline.items() if k == key},
            debt={k: v for k, v in debt.items() if k == key},
        )

    get_policy, post_policy = OPERATION_POLICIES[get_key], OPERATION_POLICIES[post_key]
    assert check(get_key, get_policy) == set() and check(post_key, post_policy) == set()
    cap = get_policy.capability
    assert (cap.token_kind, cap.stored_family_binding, get_policy.family_source) == (
        "sse-ticket",
        True,
        "stored-binding",
    )
    assert cap.hash_resolver.callable == "app.services.sse_tickets.hash_ticket"
    callables = {ref.callable for ref in get_policy.authority.enforcement}
    assert {
        "app.services.sessions.lock_session_authority",
        "app.services.sessions.validate_session_authority",
        "app.services.sse_tickets.current_stream_scope",
    } <= callables
    assert {ref.callable for ref in post_policy.authority.enforcement} == {
        "app.services.sessions.validate_session_authority"
    }
    # The sealed concurrency debt stays: one-use tickets are not an admission budget.
    assert get_policy.legacy_cost_debt is not None and post_policy.legacy_cost_debt is not None
    # Mutations: each must fail closed.
    no_resolver = replace(get_policy, capability=replace(cap, hash_resolver=None))
    assert "missing_capability_resolver" in check(get_key, no_resolver)
    unbound = replace(get_policy, capability=replace(cap, stored_family_binding=False))
    assert "missing_capability_resolver" in check(get_key, unbound)
    no_family = replace(get_policy, family_source="none")
    assert "missing_capability_resolver" in check(get_key, no_family)
    live = next(
        ref
        for ref in get_policy.authority.enforcement
        if ref.callable == "app.services.sse_tickets.current_stream_scope"
    )
    broken_chain = replace(
        get_policy,
        authority=replace(
            get_policy.authority,
            enforcement=(replace(live, call_chain=("app.api.events.events", live.callable)),),
        ),
    )
    assert "missing_required_marker" in check(get_key, broken_chain)
    missing_node = replace(
        get_policy,
        authority=replace(
            get_policy.authority,
            enforcement=(replace(live, regression_node="tests/test_events_pg.py::test_nope"),),
        ),
    )
    assert "missing_required_marker" in check(get_key, missing_node)
    [mint] = post_policy.authority.enforcement
    no_live_check = replace(
        post_policy,
        authority=replace(
            post_policy.authority,
            enforcement=(replace(mint, call_chain=(mint.call_chain[0], mint.callable)),),
        ),
    )
    assert "missing_required_marker" in check(post_key, no_live_check)


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_application_policy_for_selected_profile(request, started_app_inventory):
    observed = started_app_inventory
    violations = validate_current_app(
        observed, launch=request.config.getoption("--route-policy-launch")
    )
    assert not violations, "\n".join(
        f"{v.code}: {v.operation.method} {v.operation.path}: {v.reason}" for v in violations
    )


@pytest.mark.security_foundation
def test_invitation_admission_regressions_are_selected_by_strict_lane():
    refs = [ref for budget in limiter_registry(Settings()).values() for ref in budget.enforcement]
    for policy in OPERATION_POLICIES.values():
        refs.extend(policy.authentication)
        refs.extend(policy.authority.enforcement)
        refs.extend(bound.enforcement for bound in policy.payload_bounds)
        if policy.capability:
            refs.append(policy.capability.hash_resolver)
    required = {
        ref.regression_node
        for ref in refs
        if ref.regression_node.startswith("tests/test_invitation_proof.py::")
    }
    assert required
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "-W",
            "ignore",
            "--collect-only",
            "-m",
            "pg_race or foundation_redis or security_foundation",
            "tests/test_invitation_proof.py",
        ],
        cwd=ROOT,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    selected = {line.strip() for line in result.stdout.splitlines() if line.startswith("tests/")}
    assert required <= selected, sorted(required - selected)


@pytest.mark.security_foundation
def test_claim_grant_admission_regressions_are_selected_by_strict_lane():
    required = {
        ref.regression_node
        for budget in limiter_registry(Settings()).values()
        for ref in budget.enforcement
        if ref.regression_node.startswith("tests/test_claim_grants.py::")
    }
    assert required
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "-W",
            "ignore",
            "--collect-only",
            "-m",
            "pg_race or foundation_redis or security_foundation",
            "tests/test_claim_grants.py",
        ],
        cwd=ROOT,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    selected = {line.strip() for line in result.stdout.splitlines() if line.startswith("tests/")}
    assert required <= selected, sorted(required - selected)


@pytest.mark.asyncio
async def test_generated_artifacts_are_fresh(started_app_inventory):
    from scripts.generate_route_policy import generate

    generate(started_app_inventory, budgets=limiter_registry(Settings()))
    assert (ROOT / "tests/snapshots/route-policy.json").is_file()


def generator_tree(tmp_path, policy=None):
    policy = policy or cheap_policy()
    directory = tmp_path / "tests/snapshots"
    directory.mkdir(parents=True)
    (tmp_path / "app").mkdir()
    (tmp_path / "app/route_policy.py").write_text((ROOT / "app/route_policy.py").read_text())
    review = {"endpoint": name(probe), **asdict(policy)}
    (directory / "route-policy-review.json").write_text(
        json.dumps({"schema_version": 1, "operations": [review]})
    )
    (directory / "route-policy-baseline.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "operations": [asdict(BaselineOperation(policy.key, name(probe), policy.cost))],
            }
        )
    )
    (directory / "route-policy-legacy-debt.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "operations": [asdict(policy.legacy_cost_debt)] if policy.legacy_cost_debt else [],
            }
        )
    )
    return directory


def generate_fixture(root, observed=None, *, write=True):
    from scripts.generate_route_policy import generate

    return generate(
        observe_fixture() if observed is None else observed, root=root, budgets={}, write=write
    )


def edit_review(directory, change):
    path = directory / "route-policy-review.json"
    data = json.loads(path.read_text())
    change(data["operations"])
    path.write_text(json.dumps(data))


def test_generation_is_deterministic_and_never_writes_review_baseline_or_debt(tmp_path):
    directory = generator_tree(tmp_path)
    protected = {p: p.read_bytes() for p in directory.iterdir()}
    generate_fixture(tmp_path)
    paths = [directory / "route-policy.json", tmp_path / "app/route_policy.py"]
    first = {p: p.read_bytes() for p in paths}
    generate_fixture(tmp_path)
    assert first == {p: p.read_bytes() for p in paths}
    before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in paths}
    generate_fixture(tmp_path, write=False)
    assert before == {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in paths}
    assert protected == {p: p.read_bytes() for p in protected}
    assert all(p.read_bytes().endswith(b"\n") for p in paths)


def test_generator_writes_a_ruff_formatted_complete_module(tmp_path):
    generator_tree(tmp_path)
    # Reproduce the former missing spacing at the hand-written/generated seam.
    module = tmp_path / "app/route_policy.py"
    module.write_text(
        module.read_text().replace(
            "    return tuple(violations)\n\n\n# BEGIN GENERATED",
            "    return tuple(violations)\n# BEGIN GENERATED",
        )
    )
    generate_fixture(tmp_path)
    result = subprocess.run(  # noqa: S603 -- fixed local formatter; no shell
        [
            sys.executable,
            "-m",
            "ruff",
            "format",
            "--check",
            "--config",
            str(ROOT / "pyproject.toml"),
            str(module),
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("which", ["review", "baseline", "legacy-debt"])
def test_duplicate_review_or_sealed_input_rows_are_rejected(tmp_path, which):
    policy = replace(cheap_policy(), cost=("kdf",))
    debt = next(iter(debt_for(policy).values()))
    directory = generator_tree(tmp_path, replace(policy, legacy_cost_debt=debt))
    path = directory / f"route-policy-{which}.json"
    data = json.loads(path.read_text())
    data["operations"].append(data["operations"][0])
    path.write_text(json.dumps(data))
    with pytest.raises(InventoryError, match="duplicate"):
        generate_fixture(tmp_path)


def test_generator_refuses_missing_review_and_unresolved_authentication(tmp_path):
    directory = generator_tree(tmp_path)
    edit_review(directory, lambda rows: rows.clear())
    with pytest.raises(InventoryError, match="unclassified_operation"):
        generate_fixture(tmp_path)
    bad = replace(cheap_policy(), authentication=(EnforcementRef("app.deps.missing"),))
    edit_review(directory, lambda rows: rows.append({"endpoint": name(probe), **asdict(bad)}))
    with pytest.raises(InventoryError, match="missing_required_marker"):
        generate_fixture(tmp_path)


def test_check_is_read_only_even_when_generated_snapshot_is_stale(tmp_path):
    directory = generator_tree(tmp_path)
    generate_fixture(tmp_path)
    snapshot = directory / "route-policy.json"
    snapshot.write_text("stale\n")
    before = {p: p.read_bytes() for p in directory.iterdir()}
    with pytest.raises(InventoryError, match="stale_artifact"):
        generate_fixture(tmp_path, write=False)
    assert before == {p: p.read_bytes() for p in directory.iterdir()}


def test_committed_parser_runner_policy_snapshot_is_current():
    # Nothing else regenerates or checks this snapshot, so a policy field added to the
    # dataclasses would otherwise leave it stale without any gate noticing.
    result = subprocess.run(  # noqa: S603 -- fixed local script; no shell
        [
            sys.executable,
            "scripts/generate_route_policy.py",
            "--check",
            "--service",
            "parser-runner",
        ],
        cwd=ROOT,
        env={**os.environ, "PYTHONPATH": str(ROOT), "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_removed_operation_requires_review_removal_and_refresh(tmp_path):
    directory = generator_tree(tmp_path)
    generate_fixture(tmp_path)
    with pytest.raises(InventoryError, match="stale_policy"):
        generate_fixture(tmp_path, inventory_app(FastAPI(openapi_url=None)))
    edit_review(directory, lambda rows: rows.clear())
    generate_fixture(tmp_path, ())
    assert json.loads((directory / "route-policy.json").read_text())["operations"] == []


@pytest.mark.parametrize("mutation", ["new", "method", "alias", "handler", "cheap", "fresh-debt"])
def test_regeneration_cannot_bypass_semantics_or_expand_sealed_debt(tmp_path, mutation):
    policy = replace(cheap_policy(), cost=("kdf",))
    debt = next(iter(debt_for(policy).values()))
    directory = generator_tree(tmp_path, replace(policy, legacy_cost_debt=debt))
    generate_fixture(tmp_path)
    original = (directory / "route-policy.json").read_bytes()
    app = fixture_app()
    if mutation == "handler":
        app = fixture_app(endpoint=adapter)
        edit_review(directory, lambda rows: rows[0].update(endpoint=name(adapter)))
    elif mutation == "cheap":
        edit_review(directory, lambda rows: rows[0].update(cost=["cheap"]))
    else:
        key = {
            "new": OperationKey("POST", "/fresh-kdf"),
            "method": OperationKey("POST", "/probe"),
            "alias": OperationKey("GET", "/alias"),
            "fresh-debt": OperationKey("POST", "/fresh-kdf"),
        }[mutation]
        new_endpoint = kdf_probe if mutation in ("new", "fresh-debt") else probe
        new_policy = replace(policy, key=key)
        if mutation == "fresh-debt":
            new_debt = replace(debt, key=key, endpoint=name(new_endpoint))
            new_policy = replace(new_policy, legacy_cost_debt=new_debt)
            ledger = directory / "route-policy-legacy-debt.json"
            data = json.loads(ledger.read_text())
            data["operations"].append(asdict(new_debt))
            ledger.write_text(json.dumps(data))
        edit_review(
            directory,
            lambda rows: rows.append({"endpoint": name(new_endpoint), **asdict(new_policy)}),
        )
        app.add_api_route(key.path, new_endpoint, methods=[key.method])
    with pytest.raises(
        InventoryError,
        match="without_budget|invalid_legacy_cost_debt|cost_downgrade|baseline_identity_changed",
    ):
        generate_fixture(tmp_path, inventory_app(app))
    assert (directory / "route-policy.json").read_bytes() == original


@pytest.mark.parametrize("root_docs", [False, True])
@pytest.mark.parametrize("child_docs", [False, True])
def test_docs_inventory_observes_each_app_configuration(root_docs, child_docs):
    root = FastAPI(openapi_url="/openapi.json" if root_docs else None)
    root.mount("/nested", FastAPI(openapi_url="/openapi.json" if child_docs else None))
    keys = {row.key for row in inventory_app(root)}
    assert (OperationKey("HEAD", "/docs") in keys) is root_docs
    assert (OperationKey("GET", "/nested/openapi.json") in keys) is child_docs


@pytest.mark.asyncio
async def test_real_v1_roster_adapter_propagates_pat_family_without_running_dependencies(
    monkeypatch,
):
    import uuid
    from unittest.mock import AsyncMock

    from app.api import members
    from app.api.v1 import core

    family = uuid.uuid4()
    caller = SimpleNamespace(family_id=family)
    session = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(all=lambda: [])))
    patient_roster = AsyncMock(side_effect=AssertionError("PAT must not load the patient DTO"))
    monkeypatch.setattr(members, "list_members", patient_roster)
    assert await core.list_members(caller=caller, session=session) == []
    statement = session.execute.await_args.args[0]
    assert list(statement.selected_columns.keys()) == ["id", "display_name", "relationship_label"]
    assert family in statement.compile().params.values()
    patient_roster.assert_not_called()
    from app.main import create_app

    row = next(
        r for r in inventory_app(create_app()) if r.key == OperationKey("GET", "/api/v1/members")
    )
    assert callable_marker(scope_factory("profile:read")) in {d.marker for d in row.dependencies}
    assert "app.deps.resolve_api_caller" in {d.marker.callable for d in row.dependencies}
    assert "app.deps.get_current_user" not in {d.marker.callable for d in row.dependencies}


def test_current_app_inventory_includes_outer_cors_configuration():

    for row in registered_inventory():
        cors = [
            m for m in row.middleware if m.callable == "starlette.middleware.cors.CORSMiddleware"
        ]
        assert cors and dict(cors[0].arguments)["allow_credentials"] is True


def test_generator_preserves_handwritten_module_bytes(tmp_path):
    generator_tree(tmp_path)
    path = tmp_path / "app/route_policy.py"
    source = path.read_text().replace("Cost = Literal[", "Cost  =  Literal[")
    path.write_text(source)
    before, rest = source.split("# BEGIN GENERATED OPERATION POLICIES\n")
    _, after = rest.split("# END GENERATED OPERATION POLICIES")
    generate_fixture(tmp_path)
    actual = path.read_text()
    assert actual.split("# BEGIN GENERATED OPERATION POLICIES\n")[0] == before
    assert actual.split("# END GENERATED OPERATION POLICIES")[1] == after


def test_real_v1_inventory_records_direct_roster_edge():

    row = next(r for r in registered_inventory() if r.key == OperationKey("GET", "/api/v1/members"))
    assert "app.api.members.list_members" not in row.direct_calls
    assert "app.api.v1.core.PatRosterMemberOut" in row.direct_calls


@pytest.mark.asyncio
async def test_real_outer_cors_answers_preflight_before_routing():
    from app.config import get_settings
    from app.main import create_app

    application = create_app()
    called = []

    async def unreachable():
        called.append("handler")
        return {}

    application.add_api_route("/policy-preflight", unreachable)
    origin = get_settings().cors_origins[0]
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        allowed = await client.options(
            "/policy-preflight",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "GET",
            },
        )
        refused = await client.options(
            "/policy-preflight",
            headers={
                "Origin": "https://unapproved.invalid",
                "Access-Control-Request-Method": "GET",
            },
        )
    assert allowed.status_code == 200
    assert allowed.headers["access-control-allow-origin"] == origin
    assert refused.status_code == 400
    assert "access-control-allow-origin" not in refused.headers
    assert called == []


def test_pat_registry_bindings_match_the_actual_resolver_call_chain():
    from app.deps import require_scope
    from app.route_policy import enforcement_matches

    row = observe_fixture(dependencies=(require_scope("profile:read"),))[0]
    for id in ("pat.minute", "pat.day"):
        refs = limiter_registry(Settings())[id].enforcement
        assert any(enforcement_matches(ref, row, budget=True) for ref in refs)
        assert all(ref.phase == "post-proof" for ref in refs)


@pytest.mark.parametrize("hardlink", [False, True])
def test_generated_output_cannot_alias_a_protected_input(tmp_path, hardlink):
    directory = generator_tree(tmp_path)
    baseline = directory / "route-policy-baseline.json"
    snapshot = directory / "route-policy.json"
    if hardlink:
        os.link(baseline, snapshot)
    else:
        snapshot.symlink_to(baseline)
    before = baseline.read_bytes()
    with pytest.raises(InventoryError, match="protected_artifact_alias"):
        generate_fixture(tmp_path)
    assert baseline.read_bytes() == before


def test_generation_order_is_independent_of_review_and_inventory_iteration(tmp_path):
    directory = generator_tree(tmp_path)
    other = replace(cheap_policy(), key=OperationKey("GET", "/another"))
    edit_review(directory, lambda rows: rows.insert(0, {"endpoint": name(probe), **asdict(other)}))
    app = fixture_app()
    app.add_api_route("/another", probe, methods=["GET"])
    observed = inventory_app(app)
    generate_fixture(tmp_path, observed)
    first = (directory / "route-policy.json").read_bytes()
    source = (tmp_path / "app/route_policy.py").read_bytes()
    edit_review(directory, lambda rows: rows.reverse())
    generate_fixture(tmp_path, tuple(reversed(observed)))
    assert (directory / "route-policy.json").read_bytes() == first
    assert (tmp_path / "app/route_policy.py").read_bytes() == source


@pytest.mark.parametrize("direct", [False, True])
def test_new_expensive_dependency_cannot_hide_behind_unchanged_cheap_handler(direct):
    from app.security.passwords import hash_password

    async def expensive_dependency():
        return hash_password("synthetic")

    observed = observe_fixture(dependencies=(hash_password if direct else expensive_dependency,))
    policy = cheap_policy()
    assert "cost_downgrade" in codes(observed, {policy.key: policy}, baseline=baseline_for(policy))
    assert any(cost == "kdf" for cost, _ in observed[0].cost_evidence)


def test_real_gate_registries_are_accepted_and_unknown_flags_still_fail():
    for flag in ("integration_file_import", "integration_libreview", "intimacy_log"):
        policy = replace(cheap_policy(), feature_actions=(FeatureAction(flag, "use"),))
        assert codes(observe_fixture(), {policy.key: policy}) == set()
    policy = replace(
        cheap_policy(), feature_actions=(FeatureAction("integration_nonexistent", "use"),)
    )
    assert "unknown_feature" in codes(observe_fixture(), {policy.key: policy})


def test_conditional_feature_alternatives_are_not_all_required(tmp_path):
    from scripts.generate_route_policy import load_review

    action = FeatureAction((("cycle",), ("intimacy_log",)), "use")
    policy = replace(cheap_policy(), feature_actions=(action,))
    directory = generator_tree(tmp_path, policy)
    loaded, _ = load_review(directory / "route-policy-review.json")
    assert loaded[policy.key].feature_actions == (action,)
    assert codes(observe_fixture(), loaded) == set()
    invalid = replace(policy, feature_actions=(FeatureAction((("cycle",), ("fake",)), "use"),))
    assert "unknown_feature" in codes(observe_fixture(), {policy.key: invalid})


@pytest.mark.parametrize("endpoint", ["list_outgoing_requests", "reissue_break_glass_link"])
def test_passwordless_break_glass_does_not_claim_a_kdf(endpoint):
    from app.api import breakglass
    from app.route_policy import source_cost_evidence

    evidence = source_cost_evidence(getattr(breakglass, endpoint))
    assert "kdf" not in {cost for cost, _ in evidence}


def conditional_report_link(password):
    from app.services.report_share import create_report_link

    return create_report_link(None, password=password)


def test_unknown_report_password_remains_expensive():
    from app.route_policy import source_cost_evidence

    assert "kdf" in {cost for cost, _ in source_cost_evidence(conditional_report_link)}


def test_independent_body_bound_cannot_supply_admission_or_decode_bounds():
    from app.main import PublicBodyCapMiddleware
    from app.route_policy import PayloadBound

    key = OperationKey("POST", "/families/{family_id}/measurements/import")
    app = fixture_app(key)
    app.add_middleware(PublicBodyCapMiddleware)
    observation = inventory_app(app)
    bound = PayloadBound(
        "body-limit",
        11 * 1024 * 1024,
        "bytes",
        EnforcementRef(
            "app.main.PublicBodyCapMiddleware",
            kind="middleware",
            phase="middleware",
            call_chain=("app.main.PublicBodyCapMiddleware", "app.main._upload_cap_bytes"),
            regression_node="tests/test_main_resilience.py::test_upload_size_gate_only_rejects_over_each_routes_own_cap",
        ),
    )
    policy = replace(cheap_policy(key), cost=("parser",), payload_bounds=(bound,))
    debt = next(
        iter(
            debt_for(
                policy,
                missing_controls=(
                    "closed-admission",
                    "pre-lookup-admission",
                    "decoded-limit",
                    "work-concurrency",
                ),
            ).values()
        )
    )
    policy = replace(policy, legacy_cost_debt=debt)
    base = baseline_for(policy)
    assert codes(observation, {key: policy}, baseline=base, debt={key: debt}) == set()
    # Removing middleware invalidates its evidence; byte bounds never become admission.
    assert "unenforced_payload_bound" in codes(
        observe_fixture(key), {key: policy}, baseline=base, debt={key: debt}
    )
    unbudgeted = replace(policy, legacy_cost_debt=None)
    assert "anonymous_expensive_without_budget" in codes(observation, {key: unbudgeted})


def test_admin_role_factory_capture_detects_role_weakening():
    from app.deps import require_admin_role
    from app.models.admin_user import AdminRole
    from app.route_policy import resolve_callable

    admin = require_admin_role(AdminRole.admin)
    marker = callable_marker(admin)
    assert marker.arguments == (("minimum", "admin"),)
    assert callable_marker(resolve_callable(marker.callable, marker.arguments)) == marker
    policy = replace(
        cheap_policy(),
        authentication=(EnforcementRef(marker.callable, arguments=marker.arguments),),
    )
    assert codes(observe_fixture(dependencies=(admin,)), {policy.key: policy}) == set()
    assert "missing_required_marker" in codes(
        observe_fixture(dependencies=(require_admin_role(AdminRole.support),)), {policy.key: policy}
    )


def test_reviewed_counter_bindings_match_their_actual_operations():
    from app.route_policy import RouteObservation, enforcement_matches

    expected = {
        "app.api.assistant.chat": ("ai.minute", "ai.day"),
        "app.api.assistant.chat_stream": ("ai.minute", "ai.day"),
        "app.api.nutrition_estimate.estimate_food": ("ai.minute", "ai.day"),
        "app.api.nutrition_estimate.upload_meal_photo": ("ai.minute", "ai.day"),
        "app.api.voice.transcribe": ("ai.minute", "ai.day"),
        "app.api.voice.parse_voice_intent": ("ai.minute", "ai.day"),
        "app.api.record_explanations.create": ("ai.minute", "ai.day"),
        "app.api.measurement.export_measurements_csv": ("measurements.csv",),
        "app.api.treatment.create_cycle": ("treatment.write",),
        "app.api.treatment.update_cycle": ("treatment.write",),
        "app.api.breakglass.reissue_break_glass_link": ("breakglass.reissue",),
        "app.api.connections.request_connection": (
            "connections.resolve.user",
            "connections.resolve.source",
            "connections.notify.target",
        ),
        "app.api.hubs.resolve_hub_data": ("hubs.data",),
        "app.api.units.reissue_unit_recovery_phrase": ("auth.recovery_reissue.session",),
        "app.api.units.verify_unit_recovery_phrase": ("recovery.verify",),
    }
    for handler in (
        "export_data",
        "download_backup",
        "download_archive",
        "import_archive",
        "request_export",
        "request_import",
        "import_data",
    ):
        expected[f"app.api.data.{handler}"] = (
            "data.export.user",
            "data.export.demo_network",
            "data.export.demo_global",
        )
    registry = limiter_registry(Settings())
    missing = []
    for endpoint, ids in expected.items():
        observation = RouteObservation(
            OperationKey("POST", "/probe"), "api", ("POST",), endpoint, (), 0
        )
        for id in ids:
            if not any(
                enforcement_matches(ref, observation, budget=True)
                for ref in registry[id].enforcement
            ):
                missing.append((endpoint, id))
            # Auth purposes and discovery use closed admission.
            expected_outage = (
                "closed"
                if endpoint
                in (
                    "app.api.units.reissue_unit_recovery_phrase",
                    "app.api.connections.request_connection",
                )
                else "open"
            )
            assert registry[id].outage_mode == expected_outage
    assert not missing, missing


@pytest.mark.parametrize(
    "endpoint,prefix",
    [
        ("app.api.measurement.export_measurements_csv", "measurecsv:user:"),
        ("app.api.treatment.create_cycle", "treatment:user:"),
        ("app.api.treatment.update_cycle", "treatment:user:"),
        ("app.api.nutrition_estimate.estimate_food", "ai:min:"),
        ("app.api.nutrition_estimate.estimate_food", "ai:day:"),
        ("app.api.nutrition_estimate.upload_meal_photo", "ai:min:"),
        ("app.api.nutrition_estimate.upload_meal_photo", "ai:day:"),
        ("app.api.assistant.chat", "ai:min:"),
        ("app.api.assistant.chat_stream", "ai:day:"),
        ("app.api.voice.transcribe", "ai:day:"),
        ("app.api.voice.parse_voice_intent", "ai:min:"),
    ],
)
async def test_bound_counter_refuses_before_handler_work(endpoint, prefix, client, monkeypatch):
    import inspect
    from uuid import UUID

    from fastapi import HTTPException

    from app.route_policy import resolve_callable

    user_id = UUID("00000000-0000-0000-0000-000000000001")
    seen = []

    class SaturatedRedis:
        async def incr(self, key):
            seen.append(key)
            return 10**9 if key.startswith(f"rl:{prefix}") else 1

        async def expire(self, key, window):
            return True

    handler = resolve_callable(endpoint)
    if endpoint in (
        "app.api.assistant.chat",
        "app.api.assistant.chat_stream",
        "app.api.voice.transcribe",
    ):
        from sqlalchemy import select

        from app import db
        from app.api.assistant import AssistantRequest
        from app.deps import CurrentUser
        from app.models.assistant import AssistantMessage, AssistantThread
        from app.models.user import User
        from app.security.principal import Principal
        from tests.test_assistant import _auth, _ctx
        from tests.test_assistant_authority import forbid_protected_work

        # Assistant/voice admission follows its local actor/target preflight. Supply real
        # metadata rather than bypassing it to keep this an executed pre-protected-work proof.
        token, fid, mid = await _ctx(client, f"budget-{prefix.replace(':', '-')}@example.com")
        user_id = UUID((await client.get("/me", headers=_auth(token))).json()["id"])
        forbid_protected_work(monkeypatch)
        async with db.SessionLocal() as session:
            current = CurrentUser(await session.get(User, user_id), Principal.user(str(user_id)))
            arguments = (
                {"file": None, "hints": ""}
                if endpoint == "app.api.voice.transcribe"
                else {"req": AssistantRequest(question="synthetic", member_id=UUID(mid))}
            )
            with pytest.raises(HTTPException) as refusal:
                await handler(
                    family_id=UUID(fid),
                    current=current,
                    session=session,
                    redis=SaturatedRedis(),
                    **arguments,
                )
            assert refusal.value.status_code == 429
            assert "Retry-After" in refusal.value.headers
            assert any(key.startswith(f"rl:{prefix}{user_id}:") for key in seen)
            assert list(await session.scalars(select(AssistantThread.id))) == []
            assert list(await session.scalars(select(AssistantMessage.id))) == []
        return
    kwargs = dict.fromkeys(inspect.signature(handler).parameters)
    kwargs.update(
        family_id=user_id,
        current=SimpleNamespace(user=SimpleNamespace(id=user_id)),
        redis=SaturatedRedis(),
    )
    if "family_id" not in inspect.signature(handler).parameters:
        kwargs.pop("family_id")
    # No session/file/request is supplied: reaching work after a saturated counter fails.
    with pytest.raises(HTTPException) as refusal:
        await handler(**kwargs)
    assert refusal.value.status_code == 429
    assert "Retry-After" in refusal.value.headers
    assert any(key.startswith(f"rl:{prefix}{user_id}:") for key in seen)


@pytest.mark.parametrize(
    "endpoint,body_debt",
    [
        ("app.api.auth.register_and_graduate", False),
        ("app.api.passkeys.register_complete", False),
        ("app.api.passkeys.login_complete", False),
        ("app.api.inbox.inbox_part", True),
        ("app.api.inbox.accept_inbox_item", True),
        ("app.api.inbox_filing.file_inbox_item", True),
        ("app.api.inbound_webhook.postmark_inbound", False),
        ("app.api.erasure.leave_family", True),
    ],
)
def test_fragment_a_debt_derivation_is_reconciled(endpoint, body_debt):
    from app.route_policy import BaselineOperation, RouteObservation
    from scripts.generate_route_policy import load_inputs

    policies, endpoints, _, _, _ = load_inputs()
    policy = next(p for k, p in policies.items() if endpoints[k] == endpoint)
    debt = policy.legacy_cost_debt
    if endpoint == "app.api.auth.register_and_graduate":
        # The 202 starter has only the received request bound. KDF/copy
        # admission and expanded transport bounds belong to proof completion.
        assert debt is None
        assert {bound.requirement for bound in policy.payload_bounds} == {"body-limit"}
        assert {"anonymous.global", "invitation.start", "auth.register_graduate.network"} <= set(
            policy.limiter_ids
        )
        completion = policies[OperationKey("POST", "/auth/invitations/verify")]
        assert {bound.requirement for bound in completion.payload_bounds} == {
            "body-limit",
            "decoded-limit",
        }
        assert {"auth.work.process", "auth.work.family", "kdf.process", "kdf.family"} <= set(
            completion.limiter_ids
        )
    elif endpoint in (
        "app.api.passkeys.register_complete",
        "app.api.passkeys.login_complete",
        "app.api.erasure.leave_family",
    ):
        # Executed controls replace live debt, never the sealed ledger.
        assert debt is None
        assert {bound.requirement for bound in policy.payload_bounds} == {
            "body-limit",
            "decoded-limit",
        }
        if endpoint == "app.api.passkeys.login_complete":
            assert set(policy.limiter_ids) == {
                "anonymous.global",
                "auth.passkey_complete.network",
                "auth.passkey_complete.account",
                "auth.passkey.verifier",
                "auth.work.process",
            }
        else:
            assert "auth.work.process" in policy.limiter_ids
    else:
        assert debt is not None
        assert ("body-limit" in debt.missing_controls) == body_debt
    # Cost derivation is checked separately from the real app's auth/dependency graph.
    minimal = replace(
        policy,
        authentication=(),
        authority=AuthorityPolicy(reason="cost probe"),
        capability=None,
        absence_reasons=(
            *policy.absence_reasons,
            ("authentication", "Synthetic cost probe"),
            ("capability", "Synthetic cost probe"),
        ),
    )
    middleware = ()
    if any(b.enforcement.kind == "middleware" for b in policy.payload_bounds):
        from app.route_policy import CallableMarker

        middleware = (CallableMarker("app.main.PublicBodyCapMiddleware"),)
    observed = (
        RouteObservation(
            policy.key, "api", (policy.key.method,), endpoint, (), 0, middleware=middleware
        ),
    )
    assert (
        codes(
            observed,
            {policy.key: minimal},
            budgets=limiter_registry(Settings()),
            baseline={policy.key: BaselineOperation(policy.key, endpoint, policy.cost)},
            debt={policy.key: debt} if debt is not None else {},
        )
        == set()
    )


def test_payload_validation_review_survives_generation_and_is_freshness_checked(tmp_path):
    directory = generator_tree(tmp_path)
    review_path = directory / "route-policy-review.json"
    review = json.loads(review_path.read_text())
    review["payload_validation_review"] = [
        {"guard": "decoded-field", "mutation_result": "HTTP denial regression failed"}
    ]
    review_path.write_text(json.dumps(review))
    generate_fixture(tmp_path)
    snapshot = json.loads((directory / "route-policy.json").read_text())
    assert snapshot["payload_validation_review"] == review["payload_validation_review"]
    review["payload_validation_review"][0]["mutation_result"] = "rechecked"
    review_path.write_text(json.dumps(review))
    with pytest.raises(InventoryError, match="stale_artifact"):
        generate_fixture(tmp_path, write=False)


def test_ingress_source_changes_make_reachability_snapshot_stale(tmp_path):
    directory = generator_tree(tmp_path)
    source = tmp_path / "deploy/edge/Caddyfile"
    source.parent.mkdir(parents=True)
    source.write_text("handle_path /api/* { reverse_proxy api:8000 }\n")
    review_path = directory / "route-policy-review.json"
    review = json.loads(review_path.read_text())
    review["reachability_review"] = {
        "sources": ["deploy/edge/Caddyfile"],
        "duplicate_v1_alias_owner": "synthetic-owner",
        "duplicate_v1_alias_reason": "Source-reviewed existing edge alias, no backend duplicate",
    }
    review_path.write_text(json.dumps(review))
    generate_fixture(tmp_path)
    snapshot = json.loads((directory / "route-policy.json").read_text())
    assert snapshot["reachability"]["review"] == review["reachability_review"]
    assert snapshot["reachability"]["sources"][0]["path"] == "deploy/edge/Caddyfile"
    source.write_text("respond 404\n")
    with pytest.raises(InventoryError, match="stale_artifact"):
        generate_fixture(tmp_path, write=False)


def test_ingress_source_outside_the_repository_is_refused(tmp_path):
    directory = generator_tree(tmp_path / "repo")
    (tmp_path / "Caddyfile").write_text("respond 404\n")
    review_path = directory / "route-policy-review.json"
    review = json.loads(review_path.read_text())
    review["reachability_review"] = {"sources": ["../Caddyfile"]}
    review_path.write_text(json.dumps(review))
    with pytest.raises(InventoryError, match="invalid_ingress_source"):
        generate_fixture(tmp_path / "repo")


def reassign_report_password(password=None):
    from app.services.report_share import create_report_link

    password = "server-generated"
    return create_report_link(None, password=password)


def explicit_none_then_reassigned():
    return reassign_report_password(password=None)


def test_explicit_none_cannot_hide_a_reassigned_password(monkeypatch):
    from app.route_policy import source_cost_evidence

    monkeypatch.setattr(reassign_report_password, "__module__", "app.test_cost_fixture")
    assert "kdf" in {cost for cost, _ in source_cost_evidence(explicit_none_then_reassigned)}


@pytest.mark.parametrize("reader", ["read_capped", "read_capped_spooled"])
async def test_upload_readers_refuse_over_limit_before_returning(reader):
    import io

    from fastapi import HTTPException, UploadFile

    from app.api import uploads

    file = UploadFile(io.BytesIO(b"x" * 1025), filename="probe.bin")
    try:
        with pytest.raises(HTTPException) as refusal:
            await getattr(uploads, reader)(file, max_bytes=1024)
        assert refusal.value.status_code == 413
    finally:
        await file.close()


def test_generated_long_review_rationales_pass_line_length_lint(tmp_path):
    import runpy

    policy = replace(
        cheap_policy(), authority=AuthorityPolicy(reason='Reviewed "rationale". \\ \n' * 30)
    )
    generator_tree(tmp_path, policy)
    generate_fixture(tmp_path)
    table = runpy.run_path(str(tmp_path / "app/route_policy.py"))["OPERATION_POLICIES"]
    assert asdict(next(iter(table.values()))) == asdict(policy)
    result = subprocess.run(  # noqa: S603 -- fixed local linter command; no shell
        [
            sys.executable,
            "-m",
            "ruff",
            "check",
            "--config",
            str(ROOT / "pyproject.toml"),
            "--select",
            "E501",
            "app/route_policy.py",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout


def exception_binds_password(password=None):
    from app.security.passwords import hash_password

    try:
        raise ValueError("synthetic")
    except ValueError as password:
        if password:
            return hash_password("synthetic")


def import_binds_password(password=None):
    import math as password

    from app.security.passwords import hash_password

    if password:
        return hash_password("synthetic")


def definition_binds_password(password=None):
    from app.security.passwords import hash_password

    def password():
        return True

    if password:
        return hash_password("synthetic")


def pattern_binds_password(password=None):
    from app.security.passwords import hash_password

    match (True,):
        case (password,):
            if password:
                return hash_password("synthetic")


def literal_none_binding_caller():
    return exception_binds_password(password=None)


@pytest.mark.parametrize(
    "helper",
    [
        exception_binds_password,
        import_binds_password,
        definition_binds_password,
        pattern_binds_password,
    ],
)
def test_literal_none_cannot_hide_other_python_bindings(monkeypatch, helper):
    from app.route_policy import source_cost_evidence

    monkeypatch.setattr(helper, "__module__", "app.test_cost_fixture")
    monkeypatch.setattr(sys.modules[__name__], "exception_binds_password", helper)
    assert "kdf" in {cost for cost, _ in source_cost_evidence(literal_none_binding_caller)}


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


def test_docs_absence_has_explicit_reachability_classifications():

    keys = {OperationKey(method, path) for method in ("GET", "HEAD") for path in DOC_PATHS}
    assert keys.isdisjoint({row.key for row in registered_inventory()})
    assert keys.isdisjoint(OPERATION_POLICIES)
    review = json.loads((ROOT / "tests/snapshots/route-policy-review.json").read_text())
    rows = review["reachability_review"]["disabled_docs"]
    assert len(rows) == len(keys)
    assert {(row["method"], row["path"]) for row in rows} == {(k.method, k.path) for k in keys}
    assert all(row["classification"] == "disabled-generated-doc" and row["reason"] for row in rows)
    snapshot = json.loads((ROOT / "tests/snapshots/route-policy.json").read_text())
    assert snapshot["reachability"]["review"] == review["reachability_review"]


def test_core_reachability_is_reviewed_against_the_edge_caddyfile():
    # The core's ingress review names only public edge files; the hosted edge is reviewed in
    # the hosted extension's own review.
    review = json.loads((ROOT / "tests/snapshots/route-policy-review.json").read_text())
    assert review["reachability_review"]["sources"] == ["deploy/edge/Caddyfile"]
    # Each host refuses what it should not pass on before any other rule.
    sample = (ROOT / "deploy/edge/Caddyfile").read_text()
    app_site, console_site = sample.split("{$DM_APP_ADDRESS} {")[1].split("{$DM_ADMIN_ADDRESS} {")
    for site, refused in ((app_site, "/api/admin/*"), (console_site, "/api/v1/*")):
        first_rule = site.strip().splitlines()[0]
        assert first_rule.startswith("@refused path ")
        assert {refused, "/api/docs/*", "/api/openapi.json/*", "/api/api/v1/*"} <= set(
            first_rule.split()[2:]
        )


def test_authoritative_docs_middleware_is_in_the_route_inventory():

    rows = registered_inventory()
    assert any(row.key.path.startswith("/api/v1/") for row in rows)
    for row in rows:
        assert row.middleware[0].callable == "app.main.GeneratedDocsDenialMiddleware"
        assert (
            sum(m.callable == "app.main.GeneratedDocsDenialMiddleware" for m in row.middleware) == 1
        )
    review = json.loads((ROOT / "tests/snapshots/route-policy-review.json").read_text())
    marker = review["reachability_review"]["backend_docs_denial"]
    assert marker["middleware"] == "app.main.GeneratedDocsDenialMiddleware"
    assert marker["classification"] == "denied-before-routing"
    assert "/api/api/v1" in marker["prefixes"]


@pytest.mark.parametrize("mounted", [False, True])
def test_reenabled_generated_docs_require_explicit_operation_review(mounted):
    application = FastAPI(openapi_url=None) if mounted else FastAPI()
    if mounted:
        application.mount("/api/v1", FastAPI())
    violations = validate_current_app(inventory_app(application))
    expected = {
        OperationKey(method, path)
        for method in ("GET", "HEAD")
        for path in DOC_PATHS
        if path.startswith("/api/v1/") == mounted
    }
    assert {v.operation for v in violations if v.code == "unclassified_operation"} == expected


def test_parser_response_contract_is_described():

    schema = registered_openapi()
    for suffix in ("extract", "lab-extract"):
        responses = schema["paths"]["/families/{family_id}/documents/{document_id}/" + suffix][
            "post"
        ]["responses"]
        for status in ("400", "413", "422", "503"):
            assert responses[status]["description"]
        assert "ParserErrorOut" in str(responses["503"]["content"])
    detail = schema["components"]["schemas"]["ParserErrorDetail"]["properties"]
    assert {"code", "message"} <= detail.keys()


@pytest.mark.security_foundation
def test_algorithm_route_policy_requires_its_exact_observation():
    from app.config import get_settings
    from scripts.generate_route_policy import load_baseline, load_debt, load_review

    policies, _ = load_review(ROOT / "tests/snapshots/route-policy-review.json")
    key = OperationKey("POST", "/families/{family_id}/workout-sessions/import")
    row = policies[key]
    assert {"parser.admission", "parser.route"} <= set(row.limiter_ids)
    observed = tuple(r for r in registered_inventory() if r.key == key)
    registry = limiter_registry(get_settings())
    expected = (
        "tests/test_parser_callsites.py::test_api_route_algorithm_admission_evidence[success]"
    )
    evidence = {expected: {(control, key) for control in (*row.limiter_ids, "decoded-limit")}}

    def validate(proof):
        return validate_policies(
            observed,
            {key: row},
            budgets=registry,
            baseline=load_baseline(ROOT / "tests/snapshots/route-policy-baseline.json"),
            debt=load_debt(ROOT / "tests/snapshots/route-policy-legacy-debt.json"),
            admission_evidence=proof,
        )

    assert not validate(evidence)
    for missing in row.limiter_ids:
        proof = {expected: evidence[expected] - {(missing, key)}}
        assert any(
            v.code == "missing_admission_observation" and v.operation == key
            for v in validate(proof)
        )
    assert any(
        v.code == "missing_admission_observation" and v.operation == key
        for v in validate({"unrelated-node": evidence[expected]})
    )


@pytest.mark.security_foundation
@pytest.mark.parametrize("artifact", ["registry", "snapshot"])
def test_algorithm_route_generated_policy_matches_review(artifact):
    from scripts.generate_route_policy import load_review

    key = OperationKey("POST", "/families/{family_id}/workout-sessions/import")
    policies, _ = load_review(ROOT / "tests/snapshots/route-policy-review.json")
    expected = json.loads(json.dumps(asdict(policies[key])))
    if artifact == "registry":
        actual = json.loads(json.dumps(asdict(OPERATION_POLICIES[key])))
    else:
        snapshot = json.loads((ROOT / "tests/snapshots/route-policy.json").read_text())
        actual = next(
            row["policy"]
            for row in snapshot["operations"]
            if row["policy"]["key"] == expected["key"]
        )
    assert actual == expected


def test_algorithm_route_contract_preserves_canonical_point_and_describes_errors():
    from app.schemas import RoutePoint
    from parser_runner.clinical_types import RoutePoint as PurePoint

    assert RoutePoint is PurePoint
    schema = registered_openapi()
    assert list(schema["components"]["schemas"]["RoutePoint"]["properties"]) == [
        "lat",
        "lng",
        "ele",
        "t",
        "hr",
        "cad",
    ]
    responses = schema["paths"]["/families/{family_id}/workout-sessions/import"]["post"][
        "responses"
    ]
    for status in ("400", "413", "503"):
        assert responses[status]["description"]
        assert "ParserErrorOut" in str(responses[status]["content"])
    assert responses["422"]["description"] == "No usable route, invalid form or malware detected."


def test_mixed_debt_parser_control_still_requires_executed_evidence():
    from app.config import get_settings
    from scripts.generate_route_policy import load_baseline, load_debt, load_review

    policies, _ = load_review(ROOT / "tests/snapshots/route-policy-review.json")
    key = OperationKey("POST", "/families/{family_id}/documents/{document_id}/extract")
    policy = policies[key]
    assert policy.legacy_cost_debt is not None and "parser.admission" in policy.limiter_ids
    observed = tuple(row for row in registered_inventory() if row.key == key)
    baseline = load_baseline(ROOT / "tests/snapshots/route-policy-baseline.json")
    debt = load_debt(ROOT / "tests/snapshots/route-policy-legacy-debt.json")
    violations = validate_policies(
        observed,
        {key: policy},
        budgets=limiter_registry(get_settings()),
        baseline=baseline,
        debt=debt,
        admission_evidence={},
    )
    assert any(v.code == "missing_admission_observation" and v.operation == key for v in violations)
    assert not any(v.code == "invalid_legacy_cost_debt" for v in violations)


@pytest.mark.security_foundation
@pytest.mark.security_foundation
def test_changed_routes_pin_strict_regressions():
    import ast

    # Jobs 1–2 attach every changed operation to its executed strict regression.
    expected = {
        (
            "GET",
            "/admin/audit",
        ): "tests/test_admin.py::test_support_audit_masks_legacy_text_and_patient_actor_name",
        (
            "GET",
            "/families/{family_id}/audit",
        ): "tests/test_audit.py::test_family_audit_safe_projection_and_family_authority",
        (
            "GET",
            "/admin/audit-retention",
        ): "tests/test_admin.py::test_audit_retention_read_projects_effective_policy_and_realm",
        (
            "PUT",
            "/admin/audit-retention",
        ): "tests/test_admin.py::test_audit_retention_put_requires_verified_operator",
        (
            "POST",
            "/admin/audit-retention/prune",
        ): "tests/test_admin.py::test_audit_retention_prune_requires_verified_operator",
    }
    operations = json.loads((ROOT / "tests/snapshots/route-policy-review.json").read_text())[
        "operations"
    ]
    found = {}
    for row in operations:
        key = row["key"]["method"], row["key"]["path"]
        if key not in expected:
            continue
        node = expected[key]
        assert row["authentication"][0]["regression_node"] == node
        assert row["authority"]["enforcement"][0]["regression_node"] == node
        file, name = node.split("::")
        source = (ROOT / file).read_text()
        function = next(
            n
            for n in ast.parse(source).body
            if isinstance(n, ast.AsyncFunctionDef) and n.name == name
        )
        decorators = {ast.get_source_segment(source, n) for n in function.decorator_list}
        assert {"pytest.mark.asyncio", "pytest.mark.security_foundation"} <= decorators
        found[key] = node
    assert found == expected


def test_invitation_email_budgets_have_executed_refs_for_all_proof_paths():
    registry = limiter_registry(Settings())
    for id, ceiling, window, handlers in [
        (
            "invitation.email.start.hour",
            3,
            3600,
            {
                "register_and_accept",
                "register_and_graduate",
                "start_accept_invitation",
                "opaque_invitation_start",
            },
        ),
        (
            "invitation.email.start.day",
            10,
            86400,
            {
                "register_and_accept",
                "register_and_graduate",
                "start_accept_invitation",
                "opaque_invitation_start",
            },
        ),
        (
            "invitation.email.verify.hour",
            10,
            3600,
            {"verify_invitation", "invite_accept", "opaque_invitation_finish"},
        ),
    ]:
        budget = registry[id]
        assert budget.key_source == "recipient"
        assert (budget.ceiling, budget.window_seconds, budget.outage_mode) == (
            ceiling,
            window,
            "closed",
        )
        assert {ref.call_chain[0].split(".")[-1] for ref in budget.enforcement} == handlers
        assert all(
            ref.call_chain[-1] == "app.services.ratelimit.invitation_email_limit"
            for ref in budget.enforcement
        )
        assert all(
            "app.services.ratelimit.invitation_attempt_limit" in ref.call_chain
            for ref in budget.enforcement
        )
        assert all(
            ref.regression_node.startswith(
                "tests/test_invitation_proof.py::test_pg_invitation_admission["
            )
            # The handle adapter shares the budget under its own strict regression.
            or ref.regression_node
            == "tests/test_capability_policy.py::test_real_redis_capability_route_enforcement"
            and ref.call_chain[0] == "app.api.capabilities.invite_accept"
            # The OPAQUE invitation twins share the budget under the TNO admission regression.
            or ref.regression_node
            == "tests/test_tno_opaque_auth.py::test_tno_route_admission_enforcement"
            and ref.call_chain[0].startswith("app.api.opaque_auth.opaque_invitation_")
            for ref in budget.enforcement
        )


def test_job_b_registry_pins_purpose_budgets_and_strict_regressions():
    # Authenticated 10/session + 30/user each minute;
    # enrollment is five STARTS/hour, signup 10/hour, confirmation 20/hour.
    registry = limiter_registry(Settings())
    for purpose in (
        "factor_setup",
        "factor_change",
        "passkey_enroll",
        "pat_mint",
        "credential_change",
        "account_close",
        "family_leave",
        "family_erase",
        "recovery_reissue",
    ):
        for dimension, cap in [("session", 10), ("user", 30)]:
            row = registry[f"auth.{purpose}.{dimension}"]
            assert (row.ceiling, row.window_seconds, row.outage_mode) == (cap, 60, "closed")
            assert all(
                ref.regression_node
                == (
                    "tests/test_tno_opaque_auth.py::test_tno_route_admission_enforcement"
                    if ref.call_chain[0].startswith("app.api.opaque_auth.")
                    or ref.call_chain[0]
                    in (
                        "app.api.units.list_member_public_keys",
                        "app.api.units.get_unit_recovery_wrap",
                        "app.api.units.wrap_family_key_for_member",
                        "app.api.units.start_family_claim",
                    )
                    else "tests/test_auth_admission_mutations.py::test_real_redis_mutation_enforcement"
                )
                for ref in row.enforcement
            )
    assert (
        registry["auth.enrollment.user"].ceiling,
        registry["auth.enrollment.user"].window_seconds,
    ) == (5, 3600)
    for purpose, cap in [
        ("register", 10),
        ("register_accept", 10),
        ("register_graduate", 10),
        ("signup_confirm", 20),
        ("email_confirm", 20),
        ("reset_password", 20),
        ("recover", 20),
        ("signup_resend", 30),
        ("email_resend", 30),
        ("email_verify", 30),
        ("request_reset", 30),
    ]:
        row = registry[f"auth.{purpose}.network"]
        assert (row.ceiling, row.window_seconds, row.outage_mode) == (cap, 3600, "closed")
        assert all(
            ref.regression_node
            == (
                "tests/test_auth_admission_tip_merge.py::test_real_redis_tip_invitation_admission"
                if purpose in ("register_accept", "register_graduate")
                or ref.call_chain[0] in {"app.api.units.start_accept_invitation"}
                # The capability adapters share the purpose budget under their own strict node.
                else "tests/test_capability_policy.py::test_real_redis_capability_route_enforcement"
                if ref.call_chain[0].startswith("app.api.capabilities.")
                else "tests/test_tno_opaque_auth.py::test_tno_route_admission_enforcement"
                if ref.call_chain[0].startswith("app.api.opaque_auth.")
                else "tests/test_auth_admission_routes.py::test_real_redis_signup_reset_enforcement"
            )
            for ref in row.enforcement
        )
    assert (
        registry["auth.verification.cooldown"].ceiling,
        registry["auth.verification.cooldown"].window_seconds,
    ) == (1, 60)


@pytest.mark.security_foundation
def test_connection_request_policy_keeps_path_source_and_secondary_target_proof():
    key = OperationKey("POST", "/units/{family_id}/connections")
    policy = OPERATION_POLICIES[key]
    assert policy.realm == "patient-session"
    assert policy.family_source == "path"
    assert policy.capability is None
    assert policy.authority.role == "owner|admin"
    refs = {ref.callable: ref for ref in policy.authority.enforcement}
    for callable_name in (
        "app.api.connections._require_admin",
        "app.services.connection_codes.resolve_connection_code",
        "app.services.connection_codes.lock_connection_code_target",
    ):
        ref = refs[callable_name]
        assert ref.kind == "service-call"
        assert ref.call_chain == ("app.api.connections.request_connection", callable_name)
        assert (
            ref.regression_node
            == "tests/test_connection_codes.py::test_connection_code_target_binding"
        )


@pytest.mark.security_foundation
@pytest.mark.parametrize("entry", ["legacy", "preview"])
def test_algorithm_health_policy_requires_its_exact_observation(entry):
    from app.config import get_settings
    from scripts.generate_route_policy import load_baseline, load_debt, load_review

    policies, _ = load_review(ROOT / "tests/snapshots/route-policy-review.json")
    key = OperationKey(
        "POST",
        "/families/{family_id}/measurements/import" + ("/preview" if entry == "preview" else ""),
    )
    row = policies[key]
    assert {"parser.admission", "parser.health"} <= set(row.limiter_ids)
    observed = tuple(r for r in registered_inventory() if r.key == key)
    registry = limiter_registry(get_settings())
    expected = f"tests/test_parser_callsites.py::test_api_health_algorithm_admission_evidence[success-{entry}]"
    evidence = {expected: {(control, key) for control in (*row.limiter_ids, "decoded-limit")}}

    def validate(proof):
        return validate_policies(
            observed,
            {key: row},
            budgets=registry,
            baseline=load_baseline(ROOT / "tests/snapshots/route-policy-baseline.json"),
            debt=load_debt(ROOT / "tests/snapshots/route-policy-legacy-debt.json"),
            admission_evidence=proof,
        )

    assert not validate(evidence)
    for missing in row.limiter_ids:
        proof = {expected: evidence[expected] - {(missing, key)}}
        assert any(
            v.code == "missing_admission_observation" and v.operation == key
            for v in validate(proof)
        )
    assert any(
        v.code == "missing_admission_observation" and v.operation == key
        for v in validate({"unrelated-node": evidence[expected]})
    )


@pytest.mark.security_foundation
@pytest.mark.parametrize("suffix", ["", "/preview"])
def test_algorithm_health_contract_preserves_enum_and_describes_errors(suffix):
    from app.models.measurement import MetricType
    from parser_runner.clinical_types import MetricType as PureMetric

    assert MetricType is PureMetric
    schema = registered_openapi()
    assert schema["components"]["schemas"]["MetricType"]["enum"] == [m.value for m in MetricType]
    responses = schema["paths"]["/families/{family_id}/measurements/import" + suffix]["post"][
        "responses"
    ]
    for code in ("400", "413", "503"):
        assert responses[code]["description"] and "ParserErrorOut" in str(
            responses[code]["content"]
        )
    assert responses["422"]["description"] == (
        "Invalid fields, unsupported format, protected file, supplied server-derived fields, "
        "or a span covering more than 100,000 existing readings (import_dedup_window_too_large)."
    )
    assert "ParserErrorOut" in str(responses["422"]["content"])
    assert "ImportDedupWindowTooLargeOut" in str(responses["422"]["content"])


def health_registry_cost_probe(format, data):
    from app.services.health_import import IMPORTERS

    return IMPORTERS[format](data)


@pytest.mark.security_foundation
def test_algorithm_health_registry_cannot_hide_parser_cost():
    from app.route_policy import source_cost_evidence

    assert "parser" in {cost for cost, _ in source_cost_evidence(health_registry_cost_probe)}


@pytest.mark.security_foundation
@pytest.mark.parametrize("entry", ["legacy", "preview"])
@pytest.mark.parametrize("artifact", ["registry", "snapshot"])
def test_algorithm_health_generated_policy_matches_review(entry, artifact):
    from scripts.generate_route_policy import load_review

    key = OperationKey(
        "POST",
        "/families/{family_id}/measurements/import" + ("/preview" if entry == "preview" else ""),
    )
    policies, _ = load_review(ROOT / "tests/snapshots/route-policy-review.json")
    expected = json.loads(json.dumps(asdict(policies[key])))
    if artifact == "registry":
        actual = json.loads(json.dumps(asdict(OPERATION_POLICIES[key])))
    else:
        snapshot = json.loads((ROOT / "tests/snapshots/route-policy.json").read_text())
        actual = next(
            row["policy"]
            for row in snapshot["operations"]
            if row["policy"]["key"] == expected["key"]
        )
    assert actual == expected


def health_registry_module_cost_probe(format, data):
    from app.services import health_import as provider

    return provider.IMPORTERS[format](data)


def health_registry_get_cost_probe(format, data):
    from app.services.health_import import IMPORTERS as registry

    parser = registry.get(format)
    return parser(data)


@pytest.mark.security_foundation
@pytest.mark.parametrize(
    "probe", [health_registry_module_cost_probe, health_registry_get_cost_probe]
)
def test_algorithm_health_registry_aliases_cannot_hide_parser_cost(probe):
    from app.route_policy import source_cost_evidence

    assert "parser" in {cost for cost, _ in source_cost_evidence(probe)}


@pytest.mark.security_foundation
@pytest.mark.parametrize(
    "path",
    [
        "/families/{family_id}/workout-sessions/import",
        "/families/{family_id}/measurements/import",
        "/families/{family_id}/measurements/import/preview",
        "/families/{family_id}/voice-intent",
    ],
)
def test_algorithm_error_responses_are_explicitly_described(path):

    responses = registered_openapi()["paths"][path]["post"]["responses"]
    for code in ("400", "413", "503"):
        assert responses[code]["description"]
        assert "ParserErrorOut" in str(responses[code]["content"]["application/json"])
    if path.endswith("voice-intent"):
        assert responses["422"]["description"] == "Request validation failed."


@pytest.mark.security_foundation
@pytest.mark.parametrize("entry", ["voice", "extract", "lab-extract"])
def test_candidate_voice_policy_requires_exact_node(entry):
    from app.config import get_settings
    from scripts.generate_route_policy import load_baseline, load_debt, load_review

    path = (
        "/families/{family_id}/voice-intent"
        if entry == "voice"
        else "/families/{family_id}/documents/{document_id}/" + entry
    )
    key = OperationKey("POST", path)
    policies, _ = load_review(ROOT / "tests/snapshots/route-policy-review.json")
    row = policies[key]
    controls = (
        ("parser.admission", "parser.voice_member", "parser.voice")
        if entry == "voice"
        else ("parser.admission", "parser.candidates")
    )
    assert set(controls) <= set(row.limiter_ids)
    # This regression owns parser evidence; existing AI counters retain their own exact nodes.
    row = replace(row, limiter_ids=controls)
    expected = (
        f"tests/test_parser_callsites.py::test_candidate_voice_api_admission_evidence[{entry}]"
    )
    evidence = {expected: {(control, key) for control in (*controls, "decoded-limit")}}
    observed = tuple(r for r in registered_inventory() if r.key == key)

    def validate(proof):
        return validate_policies(
            observed,
            {key: row},
            budgets=limiter_registry(get_settings()),
            baseline=load_baseline(ROOT / "tests/snapshots/route-policy-baseline.json"),
            debt=load_debt(ROOT / "tests/snapshots/route-policy-legacy-debt.json"),
            admission_evidence=proof,
        )

    assert not validate(evidence)
    for control in controls:
        proof = {expected: evidence[expected] - {(control, key)}}
        assert any(v.code == "missing_admission_observation" for v in validate(proof))
    assert any(
        v.code == "missing_admission_observation"
        for v in validate({"unrelated": evidence[expected]})
    )
    if entry == "voice":
        # Sealed vendor/decryption debt cannot authorise the newly classified parser work.
        row = replace(row, limiter_ids=(), payload_bounds=())
        assert any(v.code == "invalid_legacy_cost_debt" for v in validate({}))


# Dataset access is current-role authority, not a live feature toggle. These refs
# must retain their executed regressions without claiming new budget admission.
INTAKE_EXPORT_ROUTES = [
    (
        "GET",
        "/families/{family_id}/intake-submissions",
        "app.api.intake.list_submissions",
        "tests/test_intake_egress_policy.py::test_live_and_archive_intake_authority",
        (
            "app.security.locks.acquire_family_crypto_lock",
            "app.deps.refresh_current_user",
            "app.services.feature_flags.require_target_policy",
        ),
    ),
    (
        "GET",
        "/families/{family_id}/archive",
        "app.api.data.download_archive",
        "tests/test_intake_egress_policy.py::test_live_and_archive_intake_authority",
        (
            "app.services.feature_flags.require_target_policy",
            "app.services.feature_flags.evaluate_target_policy",
        ),
    ),
    (
        "POST",
        "/families/{family_id}/exports",
        "app.api.data.request_export",
        "tests/test_intake_egress_policy.py::test_queued_archive_uses_execution_authority",
        (
            "app.security.locks.acquire_family_crypto_lock",
            "app.deps.refresh_current_user",
            "app.services.feature_flags.require_target_policy",
            "app.services.export_jobs.run_export_job",
        ),
    ),
    (
        "GET",
        "/families/{family_id}/exports/{job_id}/download",
        "app.api.data.download_export",
        "tests/test_intake_egress_policy.py::test_ready_archive_rechecks_authority_before_loading_bytes",
        (
            "app.security.locks.acquire_family_crypto_lock",
            "app.deps.refresh_current_user",
            "app.services.feature_flags.require_target_policy",
            "app.services.export_jobs.require_archive_release",
        ),
    ),
    (
        "DELETE",
        "/families/{family_id}/exports/{job_id}",
        "app.api.data.delete_export",
        "tests/test_export_jobs.py::test_explicit_delete_preserves_row_on_storage_failure",
        ("app.api.data._load_export_job", "app.services.export_jobs.delete_artifact"),
    ),
]


@pytest.fixture(scope="module")
def intake_export_observations():
    from app.main import create_app

    return {row.key: row for row in inventory_app(create_app())}


@pytest.mark.parametrize(
    "suffix",
    [
        "measurement-annotations",
        "care-providers",
        "insurance-policies",
        "insurance-claims",
        "medical-expenses",
        "genetic-variants",
        "pregnancies",
        "food-catalog",
        "meal-presets",
        "exercise-catalog",
        "workout-routines",
        "workout-plans",
        "supplement-catalog",
    ],
)
def test_create_receipt_policy_requires_locked_membership(intake_export_observations, suffix):
    from app.route_policy import enforcement_matches
    from scripts.generate_route_policy import load_review

    reviewed, _ = load_review(ROOT / "tests/snapshots/route-policy-review.json")
    key = OperationKey("POST", f"/families/{{family_id}}/{suffix}")
    observation = intake_export_observations[key]
    for policies in (reviewed, OPERATION_POLICIES):
        refs = {ref.callable: ref for ref in policies[key].authority.enforcement}
        # Both the write role and its locked parent are required: naming the outer
        # wrapper alone would allow it to regress to unlocked membership checks.
        for name in ("require_locked_family_member", "require_locked_family_access"):
            marker = f"app.deps.{name}"
            assert marker in refs
            assert enforcement_matches(refs[marker], observation)
            unlocked = replace(
                observation,
                dependencies=tuple(
                    edge for edge in observation.dependencies if edge.marker.callable != marker
                ),
            )
            assert not enforcement_matches(refs[marker], unlocked)


@pytest.mark.security_foundation
@pytest.mark.parametrize("method,path,endpoint,node,required", INTAKE_EXPORT_ROUTES)
def test_intake_export_routes_require_current_authority_refs(
    intake_export_observations, method, path, endpoint, node, required
):
    from app.route_policy import enforcement_matches
    from scripts.generate_route_policy import load_review

    policies, endpoints = load_review(ROOT / "tests/snapshots/route-policy-review.json")
    key = OperationKey(method, path)
    policy = policies[key]
    assert endpoints[key] == endpoint
    assert policy.family_source == "path"
    assert policy.realm == "patient-session"
    assert policy.feature_actions == ()
    refs = {
        ref.callable: ref for ref in policy.authority.enforcement if ref.regression_node == node
    }
    assert set(required) <= refs.keys()
    observation = intake_export_observations[key]
    for name in required:
        ref = refs[name]
        assert ref.kind == "service-call"
        assert ref.call_chain[0] == endpoint
        assert ref.phase == "handler"
        assert enforcement_matches(ref, observation)
    if endpoint == "app.api.data.download_archive":
        assert refs["app.services.feature_flags.evaluate_target_policy"].call_chain == (
            endpoint,
            "app.export.portable.build_portable_archive",
            "app.export.portable._collect",
            "app.services.feature_flags.evaluate_target_policy",
        )
        publication_ref = next(
            ref
            for ref in policy.authority.enforcement
            if ref.callable == "app.services.export_jobs.require_archive_release"
        )
        assert publication_ref.regression_node == (
            "tests/test_intake_egress_policy.py::test_archive_publication_rechecks_intake_after_build"
        )
        assert enforcement_matches(publication_ref, observation)
    if endpoint == "app.api.data.download_export":
        snapshot_ref = next(
            ref
            for ref in policy.authority.enforcement
            if ref.callable == "app.services.export_jobs.valid_archive_authorization"
        )
        assert (
            snapshot_ref.regression_node
            == "tests/test_intake_egress_policy.py::test_missing_or_malformed_snapshot_refuses_before_bytes"
        )
        assert enforcement_matches(snapshot_ref, observation)


@pytest.mark.security_foundation
def test_intake_export_authority_regressions_are_selected_by_strict_lane():
    from scripts.generate_route_policy import load_review

    policies, _ = load_review(ROOT / "tests/snapshots/route-policy-review.json")
    required = {row[3] for row in INTAKE_EXPORT_ROUTES} | {
        "tests/test_intake_egress_policy.py::test_missing_or_malformed_snapshot_refuses_before_bytes",
        "tests/test_intake_egress_policy.py::test_departed_archive_refuses_before_crypto_boundary",
        "tests/test_intake_egress_policy.py::test_retained_import_source_is_not_a_downloadable_export",
        "tests/test_intake_egress_policy.py::test_archive_publication_rechecks_intake_after_build",
    }
    refs = {
        ref.regression_node
        for method, path, *_ in INTAKE_EXPORT_ROUTES
        for ref in policies[OperationKey(method, path)].authority.enforcement
    }
    assert required <= refs
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "-W",
            "ignore",
            "--collect-only",
            "-m",
            "pg_race or foundation_redis or security_foundation",
            "tests/test_intake_egress_policy.py",
            "tests/test_export_jobs.py",
        ],
        cwd=ROOT,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    selected = {
        line.strip().split("[")[0]
        for line in result.stdout.splitlines()
        if line.startswith("tests/")
    }
    assert required <= selected, sorted(required - selected)


@pytest.mark.security_foundation
@pytest.mark.parametrize("removed", ["require_target_policy", "rate_limit"])
def test_intake_export_policy_and_existing_limiter_cannot_be_removed(
    monkeypatch, intake_export_observations, removed
):
    from app.api import data
    from scripts.generate_route_policy import load_baseline, load_debt, load_review

    key = OperationKey("GET", "/families/{family_id}/archive")
    policies, _ = load_review(ROOT / "tests/snapshots/route-policy-review.json")

    def violations():
        return validate_policies(
            (intake_export_observations[key],),
            {key: policies[key]},
            budgets=limiter_registry(Settings()),
            baseline=load_baseline(ROOT / "tests/snapshots/route-policy-baseline.json"),
            debt=load_debt(ROOT / "tests/snapshots/route-policy-legacy-debt.json"),
        )

    assert violations() == ()

    async def bypass(*args, **kwargs):
        pass

    monkeypatch.setattr(data, removed, bypass)
    expected = (
        "missing_required_marker" if removed == "require_target_policy" else "unenforced_limiter"
    )
    assert expected in {violation.code for violation in violations()}


@pytest.mark.security_foundation
def test_export_delete_contract_describes_retry_without_changing_success():
    from scripts.export_openapi import build_contract

    for schema in (build_contract(), json.loads((ROOT / "openapi.json").read_text())):
        responses = schema["paths"]["/families/{family_id}/exports/{job_id}"]["delete"]["responses"]
        assert "204" in responses
        assert responses["503"]["description"] == "Artifact cleanup deferred; retry deletion."
