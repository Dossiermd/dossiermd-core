"""Inventory and generate only from explicit review; never write baseline or debt."""

from __future__ import annotations

import argparse
import ast
import asyncio
import hashlib
import io
import json
import subprocess
import sys
import tokenize
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
from dataclasses import asdict, fields, replace
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from fastapi.routing import APIRoute, APIWebSocketRoute, _IncludedRouter
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.staticfiles import StaticFiles

from app.extensions import extension_module_prefixes, extension_operation_policy_modules
from app.route_policy import (
    AuthorityPolicy,
    BaselineOperation,
    CallableMarker,
    CapabilityPolicy,
    DependencyEdge,
    FeatureAction,
    LegacyCostDebt,
    OperationKey,
    OperationPolicy,
    PayloadBound,
    RouteObservation,
    SessionAdapterPolicy,
    callable_marker,
    session_adapter_violations,
    source_calls,
    source_cost_evidence,
    validate_policies,
)
from app.services.ratelimit import EnforcementRef

ROOT = Path(__file__).resolve().parents[1]


class InventoryError(ValueError):
    pass


# No repository-defined subclasses exist. FastAPI's private include adapter is
# handled separately; it is not permission for arbitrary route wrappers.
ALLOWED_ROUTE_TYPES = frozenset({APIRoute, APIWebSocketRoute, Route, WebSocketRoute, Mount})


def _validate_children(routes):
    for route in routes:
        if type(route) is _IncludedRouter:
            if route.original_router.route_class not in ALLOWED_ROUTE_TYPES:
                raise InventoryError(
                    "unknown_route_type: " + route.original_router.route_class.__qualname__
                )
            _validate_children(route.original_router.routes)
        elif type(route) not in ALLOWED_ROUTE_TYPES:
            raise InventoryError("unknown_route_type: " + type(route).__qualname__)


def _effective(routes):
    _validate_children(routes)
    for route in routes:
        if type(route) is _IncludedRouter:
            # Only this pinned FastAPI adapter knows the private include representation.
            for context in route.effective_route_contexts():
                if isinstance(context.original_route, APIRoute):
                    yield context
                else:
                    yield context.starlette_route
        else:
            yield route


def _dependencies(dependant):
    edges = []

    def walk(parent):
        for child in parent.dependencies:
            edges.append(
                DependencyEdge(
                    callable_marker(parent.call), callable_marker(child.call), len(edges)
                )
            )
            walk(child)

    if dependant:
        walk(dependant)
    return tuple(edges)


def _direct_calls(endpoint, parse_cache=None):
    try:
        return tuple(
            sorted(
                {
                    callable_marker(fn).callable
                    for fn in source_calls(endpoint, parse_cache)
                    if (getattr(fn, "__module__", None) or "").startswith(
                        ("app.", "parser_runner.", *extension_module_prefixes())
                    )
                }
            )
        )
    except (TypeError, OSError, ValueError, ImportError, SyntaxError):
        return ()


def _cost_evidence(endpoint, dependant, cost_cache, call_cache, parse_cache):
    roots = [endpoint]

    def walk(parent):
        for child in parent.dependencies:
            roots.append(child.call)
            walk(child)

    if dependant:
        walk(dependant)
    for root in dict.fromkeys(roots):
        if root not in cost_cache:
            cost_cache[root] = source_cost_evidence(
                root, call_cache=call_cache, parse_cache=parse_cache
            )
    return tuple(
        sorted({evidence for root in dict.fromkeys(roots) for evidence in cost_cache[root]})
    )


def _credential_response(route):
    """Walk the complete response schema, including nested unions and references."""
    from pydantic import TypeAdapter

    models = [getattr(route, "response_model", None)]
    responses = getattr(route, "responses", {})
    models.extend(options.get("model") for options in responses.values())
    schemas = [
        TypeAdapter(model).json_schema(
            mode="serialization", by_alias=getattr(route, "response_model_by_alias", True)
        )
        for model in models
        if model is not None
    ]
    schemas.extend(options.get("content", {}) for options in responses.values())
    # FastAPI deep-merges these into the documented operation, including schemas
    # and local definitions referenced by alternate response bodies.
    schemas.append(getattr(route, "openapi_extra", None))

    def walk(value):
        if isinstance(value, dict):
            if {"access_token", "refresh_token"} & value.get("properties", {}).keys():
                return True
            return any(walk(child) for child in value.values())
        return isinstance(value, list) and any(walk(child) for child in value)

    return walk(schemas)


def inventory_app(app: FastAPI) -> tuple[RouteObservation, ...]:
    """Inspect registration without lifespan, OpenAPI, settings or a store connection."""
    observations = []
    order = 0
    # Shared dependency roots/call sites are inspected once per inventory, never
    # cached across inventories where bindings or settings may have changed.
    cost_cache, call_cache, parse_cache = {}, {}, {}

    def walk(application, prefix="", middleware=(), mounts=()):
        nonlocal order
        route_class = getattr(getattr(application, "router", application), "route_class", APIRoute)
        if route_class not in ALLOWED_ROUTE_TYPES:
            raise InventoryError("unknown_route_type: " + route_class.__qualname__)
        # These wrappers sit outside Starlette's user_middleware list, in order.
        from app.main import _CorsOutermostApp

        if isinstance(application, _CorsOutermostApp):
            middleware += (
                CallableMarker("app.main.GeneratedDocsDenialMiddleware"),
                CallableMarker(
                    "starlette.middleware.cors.CORSMiddleware",
                    (
                        ("allow_credentials", True),
                        ("allow_headers", ("*",)),
                        ("allow_methods", ("*",)),
                        ("allow_origins", tuple(application._cors_origins)),
                        ("expose_headers", ("Retry-After",)),
                    ),
                ),
            )
        for item in getattr(application, "user_middleware", ()):
            marker = callable_marker(item.cls)
            if marker.callable == "starlette.middleware.cors.CORSMiddleware":
                safe = {
                    "allow_origins",
                    "allow_methods",
                    "allow_headers",
                    "allow_credentials",
                    "expose_headers",
                    "max_age",
                    "allow_origin_regex",
                }
                marker = replace(
                    marker,
                    arguments=tuple(
                        sorted(
                            (key, tuple(value) if isinstance(value, list) else value)
                            for key, value in item.kwargs.items()
                            if key in safe
                        )
                    ),
                )
            middleware += (marker,)
        for route in _effective(application.routes):
            path = prefix + route.path
            if isinstance(route, Mount):
                if isinstance(route.app, StaticFiles):
                    for method in ("GET", "HEAD"):
                        observations.append(
                            RouteObservation(
                                OperationKey(method, path + "/{path:path}"),
                                "static-mount",
                                ("GET", "HEAD"),
                                "starlette.staticfiles.StaticFiles",
                                (),
                                order,
                                middleware,
                                (*mounts, path),
                            )
                        )
                    order += 1
                elif hasattr(route.app, "routes"):
                    walk(route.app, path, middleware, (*mounts, path))
                else:
                    raise InventoryError("opaque_mount: " + path)
                continue
            websocket = isinstance(route, (WebSocketRoute, APIWebSocketRoute))
            methods = ("WEBSOCKET",) if websocket else tuple(sorted(route.methods))
            kind = "websocket" if websocket else "api" if hasattr(route, "dependant") else "route"
            for method in methods:
                observations.append(
                    RouteObservation(
                        OperationKey(method, path),
                        kind,
                        methods,
                        callable_marker(route.endpoint).callable,
                        _dependencies(getattr(route, "dependant", None)),
                        order,
                        middleware,
                        mounts,
                        _cost_evidence(
                            route.endpoint,
                            getattr(route, "dependant", None),
                            cost_cache,
                            call_cache,
                            parse_cache,
                        ),
                        _direct_calls(route.endpoint, parse_cache),
                        _credential_response(route),
                    )
                )
            order += 1

    try:
        walk(app)
        return tuple(observations)
    finally:
        # The nested walks are self-referencing closures, so they sit in reference cycles and
        # the caches they close over (every parsed AST: ~1.2 million objects for the real app)
        # would wait for a full cyclic collection. That collection stopped the whole process
        # for 2-5 s in CI and pushed unrelated tests past their deadlines. Emptying
        # the caches here lets reference counting free them at once.
        cost_cache.clear()
        call_cache.clear()
        parse_cache.clear()


@asynccontextmanager
async def inventory_after_startup(app):
    """Run real lifespans, reject registration drift, and classify the started app."""
    from app.route_freeze import freeze_routes

    before = inventory_app(app)
    async with AsyncExitStack() as stack:
        started = set()

        async def start(application):
            router = getattr(application, "router", application)
            if id(router) in started:
                return
            started.add(id(router))
            if hasattr(router, "lifespan_context"):
                await stack.enter_async_context(router.lifespan_context(application))
            for route in _effective(application.routes):
                if type(route) is Mount and hasattr(route.app, "routes"):
                    await start(route.app)

        await start(app)
        after = inventory_app(app)
        if after != before:
            raise InventoryError(
                "startup_route_mutation: post-startup inventory differs from registration"
            )
        freeze_routes(app)
        yield after


async def started_inventory(app):
    async with inventory_after_startup(app) as observed:
        return observed


@contextmanager
def offline_inventory_startup():
    """Replace external startup I/O only; keep real lifespans and route freezing.

    CLI inventory has no migrated stores. Strict startup tests call
    started_inventory directly and retain every production startup guard.
    """
    from app import main
    from app.services import authority_repair, extension_guard, sessions
    from app.services.erasure import ledger

    settings = main.get_settings().model_copy(update={"auto_create_schema": False})
    with (
        patch.multiple(
            main,
            get_settings=lambda: settings,
            engine=SimpleNamespace(dispose=AsyncMock()),
            open_redis=AsyncMock(return_value=AsyncMock()),
            _snapshot_loop=AsyncMock(),
        ),
        patch.object(authority_repair, "startup_guard", AsyncMock()),
        patch.object(extension_guard, "startup_guard", AsyncMock()),
        patch.object(ledger, "startup_guard", AsyncMock()),
        patch.object(sessions, "startup_guard", AsyncMock()),
    ):
        yield


def _record(cls, value):
    if not isinstance(value, dict) or set(value) != {f.name for f in fields(cls)}:
        raise InventoryError(f"invalid_fields: {cls.__name__} requires every explicit field")
    return dict(value)


def _key(value):
    data = _record(OperationKey, value)
    if not all(isinstance(v, str) and v for v in data.values()):
        raise InventoryError("invalid operation key")
    return OperationKey(**data)


def _reference(value):
    data = _record(EnforcementRef, value)
    data["arguments"] = tuple(
        (k, tuple(v) if isinstance(v, list) else v) for k, v in data["arguments"]
    )
    data["call_chain"] = tuple(data["call_chain"])
    return EnforcementRef(**data)


def extension_review_dirs():
    """Loaded extension -> the directory beside its route_policy.py that holds its review,
    its sealed inputs and its snapshot (``route_policy_review/``)."""
    return {
        name: Path(path).parent / "route_policy_review"
        for name, path in extension_operation_policy_modules().items()
    }


def moved_handlers(root=ROOT):
    """Sealed endpoint identity -> where that handler lives now.

    An extension's sealed baseline and debt ledger name each handler as it was reviewed,
    before it moved into the extension package. The moves are listed in each extension's
    ``route_policy_review/route-policy-moved-handlers.json`` instead of amending the sealed
    files. The core's own seals name no moved handler.
    """
    moved = {}
    for directory in extension_review_dirs().values():
        path = directory / "route-policy-moved-handlers.json"
        if not path.is_file():
            continue
        data = json.loads(path.read_text())
        if data.get("schema_version") != 1 or not isinstance(data.get("moved"), dict):
            raise InventoryError("invalid artifact schema: route-policy-moved-handlers.json")
        moved.update(data["moved"])
    return moved


def _identity(cls, value):
    data = _record(cls, value)
    data["key"] = _key(data["key"])
    data["endpoint"] = moved_handlers().get(data["endpoint"], data["endpoint"])
    data["cost"] = tuple(data["cost"])
    if cls is LegacyCostDebt:
        data["missing_controls"] = tuple(data["missing_controls"])
    return cls(**data)


def _policy(value):
    data = _record(OperationPolicy, value)
    data["key"] = _key(data["key"])
    if data.get("session_adapter") is not None:
        data["session_adapter"] = SessionAdapterPolicy(
            **_record(SessionAdapterPolicy, data["session_adapter"])
        )
    data["authentication"] = tuple(map(_reference, data["authentication"]))
    authority = _record(AuthorityPolicy, data["authority"])
    authority["enforcement"] = tuple(map(_reference, authority["enforcement"]))
    data["authority"] = AuthorityPolicy(**authority)
    if data["capability"] is not None:
        capability = _record(CapabilityPolicy, data["capability"])
        if capability["hash_resolver"] is not None:
            capability["hash_resolver"] = _reference(capability["hash_resolver"])
        data["capability"] = CapabilityPolicy(**capability)
    actions = []
    for row in data["feature_actions"]:
        action = _record(FeatureAction, row)
        if isinstance(action["flag"], list):
            action["flag"] = tuple(tuple(group) for group in action["flag"])
        actions.append(FeatureAction(**action))
    data["feature_actions"] = tuple(actions)
    bounds = []
    for row in data["payload_bounds"]:
        bound = _record(PayloadBound, row)
        bound["enforcement"] = _reference(bound["enforcement"])
        bounds.append(PayloadBound(**bound))
    data["payload_bounds"] = tuple(bounds)
    data["cost"] = tuple(data["cost"])
    data["limiter_ids"] = tuple(data["limiter_ids"])
    data["absence_reasons"] = tuple(tuple(pair) for pair in data["absence_reasons"])
    data["overlap_reasons"] = tuple((_key(k), reason) for k, reason in data["overlap_reasons"])
    if data["legacy_cost_debt"] is not None:
        data["legacy_cost_debt"] = _identity(LegacyCostDebt, data["legacy_cost_debt"])
    return OperationPolicy(**data)


def _rows(path):
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise InventoryError(f"missing_or_invalid_artifact: {path.name}") from exc
    if (
        not isinstance(data, dict)
        or data.get("schema_version") != 1
        or not isinstance(data.get("operations"), list)
    ):
        raise InventoryError(f"invalid artifact schema: {path.name}")
    return data["operations"]


def _mapping(rows):
    result = {}
    for row in rows:
        if row.key in result:
            raise InventoryError(f"duplicate review/input row: {row.key.method} {row.key.path}")
        result[row.key] = row
    return MappingProxyType(result)


def load_baseline(path):
    return _mapping(_identity(BaselineOperation, row) for row in _rows(path))


def load_debt(path):
    return _mapping(_identity(LegacyCostDebt, row) for row in _rows(path))


def load_review(path):
    policies, endpoints = [], {}
    for row in _rows(path):
        if not isinstance(row, dict) or not isinstance(row.get("endpoint"), str):
            raise InventoryError("review row requires endpoint identity")
        data = dict(row)
        endpoint = data.pop("endpoint")
        policy = _policy(data)
        policies.append(policy)
        endpoints[policy.key] = endpoint
    return _mapping(policies), MappingProxyType(endpoints)


def _json(value):
    return json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def _wrap_literals(source: str) -> str:
    tokens = []
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        value = token.string
        if token.type == tokenize.STRING and len(value) > 56:
            # Split by encoded literal length so escaped characters also fit.
            # Adjacent literals preserve every character, including whitespace.
            chunks, chunk = [], ""
            for char in ast.literal_eval(value):
                if chunk and len(repr(chunk + char)) > 56:
                    chunks.append(repr(chunk))
                    chunk = ""
                chunk += char
            chunks.append(repr(chunk))
            value = "(\n" + "\n".join(chunks) + "\n)"
        tokens.append((token.type, value))
    return tokenize.untokenize(tokens)


def _generated_module(source, policies, filename="app/route_policy.py"):
    begin = "# BEGIN GENERATED OPERATION POLICIES\n"
    end = "# END GENERATED OPERATION POLICIES"
    if source.count(begin) != 1 or source.count(end) != 1:
        raise InventoryError("invalid generated-section sentinels")
    prefix, remaining = source.split(begin)
    _, suffix = remaining.split(end)
    rows = "\n".join(f"    {key!r}: {policies[key]!r}," for key in sorted(policies))
    literal = (
        "OPERATION_POLICIES: Mapping[OperationKey, OperationPolicy] = MappingProxyType({\n"
        + rows
        + "\n})\n"
    )
    result = subprocess.run(  # noqa: S603 -- fixed local formatter command; no shell
        [
            sys.executable,
            "-m",
            "ruff",
            "format",
            "--config",
            str(ROOT / "pyproject.toml"),
            "--stdin-filename",
            filename,
            "-",
        ],
        input=_wrap_literals(literal),
        capture_output=True,
        text=True,
        timeout=60,
    )
    if result.returncode:
        raise InventoryError("generated table could not be formatted")
    # S106 mistakes this descriptor for a credential. Scope the exception to
    # the generated kind field; actual tokens are never part of this table.
    formatted = (
        "\n".join(
            line + "  # noqa: S106" if line.lstrip().startswith("token_kind=") else line
            for line in result.stdout.splitlines()
        )
        + "\n"
    )
    return prefix.rstrip() + "\n\n\n" + begin + formatted + end + suffix


def load_inputs(root=ROOT):
    """The reviewed policies, their endpoints, the sealed baseline and debt ledger, and each
    row's owning extension (None for the core): the core's files merged with those of every
    extension named in DM_EXTENSIONS."""
    directory = root / "tests/snapshots"
    policies, endpoints = load_review(directory / "route-policy-review.json")
    baseline = load_baseline(directory / "route-policy-baseline.json")
    debt = load_debt(directory / "route-policy-legacy-debt.json")
    # Each extension brings its own review and sealed inputs (ADR-0063:
    # a fresh core baseline, the earlier whole-product seals kept with the
    # extension). Only an extension's own rows are read from its seals.
    # Extensions live beside the real tree: a generation over another root (a test's synthetic
    # tree) reads and writes none of their files.
    review_dirs = extension_review_dirs() if root == ROOT else {}
    # A row belongs to the review it is read from: an extension may mount a core helper
    # (the operator MCP endpoint's method-not-allowed handler) under its own route.
    owners = {}
    policies, endpoints, baseline, debt = (
        dict(policies),
        dict(endpoints),
        dict(baseline),
        dict(debt),
    )
    for name, review_dir in review_dirs.items():
        own_policies, own_endpoints = load_review(review_dir / "route-policy-review.json")
        own_baseline = load_baseline(review_dir / "route-policy-baseline.json")
        own_debt = load_debt(review_dir / "route-policy-legacy-debt.json")
        for key in own_policies:
            if key in policies:
                raise InventoryError(f"extension_review_row: {key.method} {key.path}")
            owners[key] = name
        policies.update(own_policies)
        endpoints.update(own_endpoints)
        for merged, own in ((baseline, own_baseline), (debt, own_debt)):
            for key, row in own.items():
                if row.endpoint.startswith(f"{name}."):
                    if key in merged:
                        raise InventoryError(f"extension_sealed_row: {key.method} {key.path}")
                    merged[key] = row
    return (
        MappingProxyType(policies),
        MappingProxyType(endpoints),
        MappingProxyType(baseline),
        MappingProxyType(debt),
        MappingProxyType(owners),
    )


# Retired link formats whose routes were deleted on purpose; their sealed rows stay as history.
REMOVED_OWNED_OPERATIONS = frozenset(
    {OperationKey("GET", "/invitations/lookup"), OperationKey("POST", "/auth/email/verify-link")}
)


def generate(observed, *, root=ROOT, budgets, write=False):
    """Validate everything before touching the two generated outputs.

    The review, sealed baseline and finite ledger are read-only inputs, including in
    write mode. No classification, cost, owner or grant is inferred by this code.
    """
    directory = root / "tests/snapshots"
    policies, endpoints, baseline, debt, owners = load_inputs(root)
    review_dirs = extension_review_dirs() if root == ROOT else {}
    violations = validate_policies(
        observed, policies, budgets=budgets, baseline=baseline, debt=debt
    )
    violations += session_adapter_violations(observed, policies)
    errors = [f"{v.code}: {v.operation.method} {v.operation.path}: {v.reason}" for v in violations]
    # Retiring auth admission debt never authorizes deleting a patient's route.
    observed_keys = {row.key for row in observed}
    errors.extend(
        f"missing_owned_operation: {key.method} {key.path}"
        for key, sealed in debt.items()
        if sealed.owner_package == "account-admission"
        and key not in observed_keys
        and key not in REMOVED_OWNED_OPERATIONS
    )
    for row in observed:
        if row.key in endpoints and endpoints[row.key] != row.endpoint:
            errors.append(f"review_identity_changed: {row.key.method} {row.key.path}")
    if errors:
        raise InventoryError("\n".join(errors))
    # Each row is written beside its handler: an extension's routes go to that extension's
    # route_policy.py, every other row to the core's table.
    extension_files = {
        name: Path(path)
        for name, path in extension_operation_policy_modules().items()
        if name in review_dirs
    }

    def owner(key):
        return owners.get(key)

    module = root / "app/route_policy.py"
    source = _generated_module(
        module.read_text(), {k: v for k, v in policies.items() if owner(k) is None}
    )
    extension_outputs = {
        path: _generated_module(
            path.read_text(),
            {k: v for k, v in policies.items() if owner(k) == name},
            filename=str(path.relative_to(root)) if path.is_relative_to(root) else str(path),
        )
        for name, path in extension_files.items()
    }

    def reachability(review):
        """A review's ingress review and the reviewed edge files it names, hashed so that an
        edge change makes the snapshot stale. A source is a file in the repository: the core
        reviews the public self-host sample, an extension its own deployment's edge."""
        reachability_review = review.get("reachability_review", {})
        ingress_sources = []
        for path in reachability_review.get("sources", ()):
            file = (root / path).resolve()
            if not file.is_file() or not file.is_relative_to(root.resolve()):
                raise InventoryError("invalid_ingress_source")
            ingress_sources.append(
                {"path": path, "sha256": hashlib.sha256(file.read_bytes()).hexdigest()}
            )
        return {"review": reachability_review, "sources": ingress_sources}

    review = json.loads((directory / "route-policy-review.json").read_text())

    def operations(name):
        rows = [row for row in observed if owner(row.key) == name]
        # Registration order is recorded as the rank among the file's own rows, so the core's
        # snapshot reads the same whether or not an extension's routers were registered.
        rank = {
            id(row): index
            for index, row in enumerate(sorted(rows, key=lambda row: row.registration_order))
        }
        return [
            {
                "observation": {**asdict(row), "registration_order": rank[id(row)]},
                "policy": asdict(policies[row.key]),
            }
            for row in sorted(rows, key=lambda row: row.key)
        ]

    snapshot = _json(
        {
            "schema_version": 1,
            "reachability": reachability(review),
            "payload_validation_review": review.get("payload_validation_review", []),
            "operations": operations(None),
        }
    )

    def extension_snapshot(name):
        own_review = json.loads((review_dirs[name] / "route-policy-review.json").read_text())
        extra = (
            {"reachability": reachability(own_review)}
            if "reachability_review" in own_review
            else {}
        )
        return _json({"schema_version": 1, **extra, "operations": operations(name)})

    extension_snapshots = {
        review_dirs[name] / "route-policy.json": extension_snapshot(name)
        for name in extension_files
    }
    outputs = {
        module: source,
        **extension_outputs,
        directory / "route-policy.json": snapshot,
        **extension_snapshots,
    }
    protected = tuple(
        folder / f"route-policy-{name}.json"
        for folder in (directory, *review_dirs.values())
        for name in ("review", "baseline", "legacy-debt", "moved-handlers")
    )
    for path in outputs:
        if any(
            path.resolve() == input_path.resolve()
            or (path.exists() and input_path.exists() and path.samefile(input_path))
            for input_path in protected
        ):
            raise InventoryError(f"protected_artifact_alias: {path.name}")
    if write:
        for path, content in outputs.items():
            path.write_text(content)
    else:
        for path, expected in outputs.items():
            if not path.is_file() or path.read_text() != expected:
                raise InventoryError(f"stale_artifact: {path.name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--inventory", action="store_true")
    modes.add_argument("--write", action="store_true")
    modes.add_argument("--check", action="store_true")
    parser.add_argument("--service", choices=("api", "parser-runner"), default="api")
    options = parser.parse_args()
    from app.config import get_settings
    from app.main import create_app
    from app.services.ratelimit import limiter_registry

    try:
        if options.service == "parser-runner":
            from parser_runner.main import create_app as broker_app
            from parser_runner.policy import policy_inputs
            from tests.parser_runner_helpers import InventoryRefusalRuntime

            observed = asyncio.run(started_inventory(broker_app(runtime=InventoryRefusalRuntime())))
        else:
            with offline_inventory_startup():
                observed = asyncio.run(started_inventory(create_app()))
        if options.inventory:
            print(
                _json(
                    {
                        "schema_version": 1,
                        "operations": [
                            asdict(row) for row in sorted(observed, key=lambda row: row.key)
                        ],
                    }
                ),
                end="",
            )
        else:
            if options.service == "parser-runner":
                policies, budgets = policy_inputs()
                violations = validate_policies(
                    observed, policies, budgets=budgets, baseline={}, debt={}
                )
                if violations:
                    raise InventoryError(
                        "\n".join(
                            f"{v.code}: {v.operation.method} {v.operation.path}: {v.reason}"
                            for v in violations
                        )
                    )
                snapshot = ROOT / "tests/snapshots/parser-runner-policy.json"
                expected = _json(
                    {
                        "schema_version": 1,
                        "service": "parser-runner",
                        "operations": [
                            {"observation": asdict(row), "policy": asdict(policies[row.key])}
                            for row in sorted(observed, key=lambda row: row.key)
                        ],
                    }
                )
                if options.write:
                    snapshot.write_text(expected)
                elif not snapshot.is_file() or snapshot.read_text() != expected:
                    raise InventoryError("stale_artifact: parser-runner-policy.json")
            else:
                generate(observed, budgets=limiter_registry(get_settings()), write=options.write)
    except (InventoryError, TypeError, KeyError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
