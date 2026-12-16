"""Dump the live FastAPI OpenAPI schema to ``openapi.json`` at the repo root.

This file is the **versioned API contract** — the single source of truth both clients
generate their DTOs/types from (web: openapi-typescript → ``web/src/lib/api.gen.ts``;
Android: ``scripts/gen_android_models.py`` → ``ApiModels.generated.kt``). Regenerate it
after ANY change to a request/response model or endpoint, then regenerate both clients.

Two editions (ADR-0063). ``openapi.json`` is the **core** contract: what a server with no
extension serves. When an extension is loaded (``DM_EXTENSIONS``), every operation it adds is
tagged ``x-edition: ee``, and the core is derived by dropping those operations and the schemas
only they use, so a core-alone server serves exactly ``openapi.json`` (``tests/test_contract.py``
holds both lanes to it). With ``DM_EXTENSION_DIR`` naming the extension's own source tree, the
**full** contract (the core plus the extension's operations) is also written to
``<DM_EXTENSION_DIR>/openapi.json``, for that tree's client code.

The CLI-only ``x-dossiermd-pat-v1`` extension contains the separately mounted PAT
app's schema and authoritative operation scopes for the reviewed static reference.
Its refs stay local to that child schema; root paths/components remain the internal
client-codegen contract. Neither
application's cached schema or HTTP publication settings are changed.

Run inside the api container (it has the app + deps + env):

    docker compose exec -T api python scripts/export_openapi.py
    # then: cd web && npm run gen:api   AND   python scripts/gen_android_models.py
"""

from __future__ import annotations

import inspect
import json
import os
import pathlib
from copy import deepcopy

from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute, iter_route_contexts

from app.api.v1 import api_v1
from app.deps import require_scope
from app.extensions import loaded_extensions
from app.main import app

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "openapi.json"
EXTENSION_DIR = os.environ.get("DM_EXTENSION_DIR", "").strip("/")

EDITION_KEY = "x-edition"
EE = "ee"
_REF = "#/components/schemas/"


def required_scopes(dependant: Dependant) -> list[str]:
    """Read require_scope factory closures from the resolved dependency tree."""
    scope_code = require_scope("").__code__
    scopes = set()
    pending = [dependant]
    while pending:
        dependency = pending.pop()
        call = dependency.call
        if inspect.isfunction(call) and call.__code__ is scope_code:
            scopes.add(inspect.getclosurevars(call).nonlocals["scope"])
        pending.extend(dependency.dependencies)
    return sorted(scopes)


def _extension_operations() -> set[tuple[str, str]]:
    """(path, method) of every operation whose handler lives in a loaded extension."""
    packages = tuple(name for name, _ in loaded_extensions())
    return {
        (route.path_format, method.lower())
        for route in iter_route_contexts(app.routes)
        if isinstance(route.original_route, APIRoute)
        and route.include_in_schema
        and route.original_route.endpoint.__module__.split(".")[0] in packages
        for method in route.methods
    }


def build_contract() -> dict:
    """The contract the running app serves: the full edition when an extension is loaded,
    with each operation the extension adds tagged ``x-edition: ee``."""
    schema = deepcopy(app.openapi())
    for path, method in _extension_operations():
        operation = schema["paths"].get(path, {}).get(method)
        if operation is not None:
            operation[EDITION_KEY] = EE
    schema["x-dossiermd-pat-v1"] = {
        "base_path": "/api/v1",
        "schema": deepcopy(api_v1.openapi()),
        "scopes": {
            f"{method} {route.path_format}": required_scopes(route.dependant)
            for route in iter_route_contexts(api_v1.routes)
            if isinstance(route.original_route, APIRoute) and route.include_in_schema
            for method in route.methods
        },
    }
    return schema


def _refs(node: object) -> set[str]:
    if isinstance(node, dict):
        found = {node["$ref"][len(_REF) :]} if str(node.get("$ref", "")).startswith(_REF) else set()
        return found.union(*(_refs(value) for value in node.values()))
    if isinstance(node, list):
        return set().union(*(_refs(value) for value in node))
    return set()


def core_contract(full: dict) -> dict:
    """The core edition of ``full``: no ``x-edition`` operation, no schema only they use."""
    core = deepcopy(full)
    paths = {}
    for path, item in core["paths"].items():
        kept = {
            key: value
            for key, value in item.items()
            if not (isinstance(value, dict) and value.get(EDITION_KEY))
        }
        if any(isinstance(value, dict) and "responses" in value for value in kept.values()):
            paths[path] = kept
    core["paths"] = paths
    schemas = core["components"]["schemas"]
    used: set[str] = set()
    pending = _refs(paths)
    while pending:
        name = pending.pop()
        if name not in used:
            used.add(name)
            pending |= _refs(schemas[name]) - used
    core["components"]["schemas"] = {name: schemas[name] for name in schemas if name in used}
    return core


def _write(path: pathlib.Path, schema: dict) -> None:
    path.write_text(json.dumps(schema, indent=2, sort_keys=True) + "\n")
    paths = len(schema.get("paths", {}))
    models = len(schema.get("components", {}).get("schemas", {}))
    print(f"wrote {path} — {paths} paths, {models} schemas")


def main() -> None:
    full = build_contract()
    _write(OUT, core_contract(full))
    if EXTENSION_DIR:
        if not loaded_extensions():
            raise SystemExit(
                "DM_EXTENSION_DIR is set but no extension is loaded: set DM_EXTENSIONS."
            )
        _write(ROOT / EXTENSION_DIR / "openapi.json", full)


if __name__ == "__main__":
    main()
