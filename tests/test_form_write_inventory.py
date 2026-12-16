"""Independent backend AST/OpenAPI cross-check for the client create inventory."""

import ast
import re
from pathlib import Path

import pytest

from app.models.idempotency import IdempotencyKey
from app.services.idempotency import FORM_KINDS, QUEUE_KINDS
from scripts.export_openapi import build_contract
from tests.edition import hosted_cases
from tests.form_write_adoption import (
    DEFERRED_FORM_WRITE_OPERATIONS,
    form_write_manifest,
    full_form_write_adoption,
)

ROOT = Path(__file__).resolve().parents[1]


# A realm router included in the /api/v1 sub-app (app/api/v1/__init__.py), so its
# add_mcp_routes path constant is relative to /api/v1.
_V1_MOUNTED = {"app/mcp_patient/server.py"}


def _sources():
    # The MCP realm packages register their POST endpoint through app.mcp.http.add_mcp_routes
    # (the operator's /admin/mcp now, the patient's in app/mcp_patient later).
    for base in ("app/api", "app/mcp_operator", "app/mcp_patient"):
        if (ROOT / base).is_dir():
            yield from sorted((ROOT / base).rglob("*.py"))
    # The hosted extension mounts routers too, when it is loaded.
    extension = hosted_cases("form_write_sites")
    if extension is not None:
        yield from sorted(extension.ROUTE_SOURCES.rglob("*.py"))


def routes():
    found = []
    for file in _sources():
        tree = ast.parse(file.read_text())
        prefixes = {}
        constants = {}
        for node in tree.body:
            if (
                isinstance(node, ast.Assign)
                and isinstance(node.value, ast.Call)
                and isinstance(node.value.func, ast.Name)
                and node.value.func.id == "APIRouter"
            ):
                prefixes[node.targets[0].id] = next(
                    (ast.literal_eval(k.value) for k in node.value.keywords if k.arg == "prefix"),
                    "",
                )
            elif (
                isinstance(node, ast.Assign)
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
                and isinstance(node.targets[0], ast.Name)
            ):
                constants[node.targets[0].id] = node.value.value
        for node in tree.body:
            # add_mcp_routes(router, PATH, handler): one POST (GET/DELETE are a fixed 405).
            if (
                isinstance(node, ast.Expr)
                and isinstance(node.value, ast.Call)
                and isinstance(node.value.func, ast.Name)
                and node.value.func.id == "add_mcp_routes"
            ):
                router, path, handler = node.value.args[:3]
                path = constants[path.id] if isinstance(path, ast.Name) else path.value
                path = prefixes.get(router.id, "") + path
                if str(file.relative_to(ROOT)) in _V1_MOUNTED:
                    path = "/api/v1" + path
                found.append((str(file.relative_to(ROOT)), handler.id, "POST", path))
        for node in tree.body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for dec in node.decorator_list:
                if (
                    not isinstance(dec, ast.Call)
                    or not isinstance(dec.func, ast.Attribute)
                    or dec.func.attr not in ("post", "put")
                    or not dec.args
                    or not isinstance(dec.args[0], ast.Constant)
                ):
                    continue
                path = prefixes.get(dec.func.value.id, "") + dec.args[0].value
                if dec.func.attr == "put" and not path.endswith("/journal-entries"):
                    continue
                if "/v1/" in str(file):
                    path = "/api/v1" + path
                found.append((str(file.relative_to(ROOT)), node.name, dec.func.attr.upper(), path))
    return set(found)


def test_every_backend_post_and_journal_put_is_classified():
    manifest = form_write_manifest()
    declared = {
        (o["file"], o["adapter"], o["method"], o["path"])
        for o in manifest["operations"]
        if o["platform"] == "backend"
    }
    assert declared == routes()
    spec = build_contract()
    live = {
        (method.upper(), path)
        for path, methods in spec["paths"].items()
        for method in methods
        if method == "post" or method == "put" and path.endswith("/journal-entries")
    }
    from app.api.v1 import api_v1

    live.update(
        (method.upper(), "/api/v1" + path)
        for path, methods in api_v1.openapi()["paths"].items()
        for method in methods
        if method == "post"
    )
    # A POST hidden from the schema (include_in_schema=False: the patient connector's OAuth
    # endpoints) is still a write the manifest must classify.
    from fastapi.routing import APIRoute, iter_route_contexts

    from app.main import app

    for routes_of, prefix in ((app.routes, ""), (api_v1.routes, "/api/v1")):
        live.update(
            ("POST", prefix + route.path_format)
            for route in iter_route_contexts(routes_of)
            if isinstance(route.original_route, APIRoute)
            and not route.include_in_schema
            and "POST" in route.methods
        )
    assert {(method, path) for _, _, method, path in declared} == live


@pytest.mark.parametrize(
    "include_deferred",
    [
        pytest.param(False, id="adopted"),
        pytest.param(True, id="complete", marks=full_form_write_adoption),
    ],
)
def test_adopted_kinds_use_registered_receipts(include_deferred):
    manifest = form_write_manifest()
    missing = []
    for op in manifest["operations"]:
        if op["platform"] != "backend" or op["mode"] not in ("form", "queue", "batch"):
            continue
        if not include_deferred and (op["method"], op["path"]) in DEFERRED_FORM_WRITE_OPERATIONS:
            continue
        kind = op["kind"]
        if kind == "intake_public":
            assert op["receiptScope"] == "link"
            # The legacy token route and its handle twin share one receipt scope.
            assert op["path"] in {"/shared/intake/{token}", "/capabilities/intake/submit"}
            assert any(
                s["platform"] == "web" and s["adapter"] == "submitSharedIntake" and s["testCaseId"]
                for s in manifest["sites"]
            )
        else:
            if kind not in (QUEUE_KINDS if op["mode"] == "queue" else FORM_KINDS):
                missing.append(kind)
            assert len(kind) + 33 <= IdempotencyKey.__table__.c.endpoint.type.length
    # Supplement deliberately gets supplement the durable queue horizon too.
    assert FORM_KINDS & QUEUE_KINDS == {"supplement"}
    assert not missing, sorted(missing)


def test_form_endpoint_literals_are_registered():
    for file in (ROOT / "app/api").rglob("*.py"):
        for kind in re.findall(r'form_endpoint\("([a-z_]+)"', file.read_text()):
            assert kind in FORM_KINDS, (file, kind)
