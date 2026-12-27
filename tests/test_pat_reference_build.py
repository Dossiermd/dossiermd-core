"""CLI-only PAT contract provenance and the finite public reference build boundary."""

import hashlib
import json
import os
import shutil
import socket
import subprocess
from copy import deepcopy
from pathlib import Path

import pytest
from fastapi import APIRouter, Depends, FastAPI
from fastapi.routing import APIRoute, iter_route_contexts

from app.api.v1 import api_v1
from app.deps import require_scope
from app.main import app
from scripts import export_openapi

ROOT = Path(__file__).resolve().parents[1]


def test_export_contains_the_separately_mounted_pat_schema():
    before = deepcopy(app.openapi())
    result = export_openapi.build_contract()
    untagged = deepcopy(result["paths"])
    for item in untagged.values():
        for operation in item.values():
            if isinstance(operation, dict):
                operation.pop("x-edition", None)
    assert untagged == before["paths"]
    assert result["components"] == before["components"]
    extension = result["x-dossiermd-pat-v1"]
    assert extension["base_path"] == "/api/v1"
    assert extension["schema"] == api_v1.openapi()
    assert {"/whoami", "/measurements"} <= extension["schema"]["paths"].keys()
    assert not any(
        p.startswith(("/admin", "/auth", "/families")) for p in extension["schema"]["paths"]
    )
    result["x-dossiermd-pat-v1"]["schema"]["paths"].clear()
    assert "/whoami" in api_v1.openapi()["paths"]
    assert app.openapi() == before


def test_export_works_without_opening_a_socket(monkeypatch, tmp_path):
    def deny(*args, **kwargs):
        raise AssertionError("contract export must stay offline")

    monkeypatch.setattr(socket, "socket", deny)
    monkeypatch.setattr(socket, "create_connection", deny)
    monkeypatch.setattr(export_openapi, "OUT", tmp_path / "contract.json")
    monkeypatch.setattr(export_openapi, "EXTENSION_DIR", "")
    export_openapi.main()
    assert (
        json.loads(export_openapi.OUT.read_text())["x-dossiermd-pat-v1"]["schema"]
        == api_v1.openapi()
    )


def test_committed_pat_extension_matches_the_mounted_app():
    extension = json.loads((ROOT / "openapi.json").read_text())["x-dossiermd-pat-v1"]
    assert extension["base_path"] == "/api/v1"
    assert extension["schema"] == api_v1.openapi()
    operations = {
        f"{method.upper()} {path}"
        for path, item in extension["schema"]["paths"].items()
        for method in item
        if method in {"get", "post", "put", "patch", "delete", "head", "options", "trace"}
    }
    assert set(extension["scopes"]) == operations
    assert extension["scopes"] == export_openapi.build_contract()["x-dossiermd-pat-v1"]["scopes"]


def test_export_tracks_actual_scope_dependency_changes(monkeypatch):
    before = export_openapi.build_contract()["x-dossiermd-pat-v1"]
    route = next(route for route in iter_route_contexts(api_v1.routes) if route.path == "/whoami")
    dependency = route.dependant.dependencies[0].call
    cells = dict(zip(dependency.__code__.co_freevars, dependency.__closure__, strict=True))
    monkeypatch.setattr(cells["scope"], "cell_contents", "measurements:read")
    after = export_openapi.build_contract()["x-dossiermd-pat-v1"]
    assert after != before
    assert before["scopes"]["GET /whoami"] == ["profile:read"]
    assert after["scopes"]["GET /whoami"] == ["measurements:read"]
    assert after["schema"] == before["schema"]


def test_export_resolves_nested_and_router_scopes_and_explicit_empty_lists(monkeypatch):
    child = FastAPI()
    router = APIRouter(prefix="/nested", dependencies=[Depends(require_scope("profile:read"))])

    async def nested_scope(caller=Depends(require_scope("measurements:read"))):
        return caller

    @router.get("/scoped")
    async def scoped(caller=Depends(nested_scope)):
        return {}

    @child.get("/unscoped")
    async def unscoped():
        return {}

    child.include_router(router)
    monkeypatch.setattr(export_openapi, "api_v1", child)
    assert export_openapi.build_contract()["x-dossiermd-pat-v1"]["scopes"] == {
        "GET /unscoped": [],
        "GET /nested/scoped": ["measurements:read", "profile:read"],
    }


# The review digest is SHA-256 over sorted-key, whitespace-free UTF-8 JSON of
# {method, path, path_parameters, scopes, operation, components}; arrays retain order.
# These miniature fixtures use integer numbers (JSON.stringify's numeric form).
GENERATOR = ROOT / "devdocs/scripts/generate-pat-reference.mjs"
NODE = shutil.which("node")


def run_node(args, **kwargs):
    # Only fixed local test scripts; fixture values travel as structured stdin JSON.
    return subprocess.run([NODE, *args], **kwargs)  # noqa: S603


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def fixture_inputs():
    operation = {
        "operationId": "whoami",
        "summary": "Token identity",
        "parameters": [
            {
                "name": "limit",
                "in": "query",
                "schema": {"type": "integer", "minimum": 1, "maximum": 10},
            }
        ],
        "responses": {
            "200": {
                "description": "OK",
                "content": {
                    "application/json": {"schema": {"$ref": "#/components/schemas/Identity"}}
                },
            },
            "422": {"description": "Invalid request"},
        },
    }
    components = {
        "schemas": {
            "Identity": {
                "type": "object",
                "required": ["id"],
                "properties": {
                    "id": {"type": "string"},
                    "parent": {"$ref": "#/components/schemas/Identity"},
                },
            }
        }
    }
    child = {"paths": {"/whoami": {"get": operation}}, "components": deepcopy(components)}
    child["components"]["schemas"]["Unreachable"] = {"description": "INTERNAL_SENTINEL"}
    contract = {
        "paths": {"/admin/leak": {"get": {"description": "INTERNAL_SENTINEL"}}},
        "components": {"schemas": {"AdminSecret": {"description": "INTERNAL_SENTINEL"}}},
        "x-dossiermd-pat-v1": {
            "base_path": "/api/v1",
            "schema": child,
            "scopes": {"GET /whoami": ["profile:read"]},
        },
    }
    digest = hashlib.sha256(
        canonical(
            {
                "method": "get",
                "path": "/whoami",
                "path_parameters": [],
                "scopes": ["profile:read"],
                "operation": operation,
                "components": components,
            }
        )
    ).hexdigest()
    review = {
        "schema_version": 1,
        "operations": [
            {
                "method": "get",
                "path": "/whoami",
                "scope": "profile:read",
                "group": "core",
                "operation_sha256": digest,
            }
        ],
    }
    return contract, review


@pytest.fixture
def project_reference():
    if not NODE:
        if os.environ.get("DM_TEST_BUILT_POLICY") == "1":
            pytest.fail("required static reference gate needs Node")
        pytest.skip("Node unavailable; required browser build gate still owed")

    def project(contract=None, review=None):
        default_contract, default_review = fixture_inputs()
        process = run_node(
            [
                "--input-type=module",
                "-e",
                f"""
                import {{ projectPatReference }} from {json.dumps(GENERATOR.as_uri())};
                let input = ''; for await (const chunk of process.stdin) input += chunk;
                const {{contract, review}} = JSON.parse(input);
                try {{ process.stdout.write(JSON.stringify(projectPatReference(contract, review))); }}
                catch (error) {{ process.stderr.write(error.message); process.exitCode = 1; }}
            """,
            ],
            input=json.dumps(
                {
                    "contract": contract if contract is not None else default_contract,
                    "review": review if review is not None else default_review,
                }
            ),
            text=True,
            capture_output=True,
        )
        if process.returncode:
            raise ValueError(process.stderr)
        return json.loads(process.stdout)

    return project


def test_projection_never_contains_internal_paths_or_unreachable_models(project_reference):
    result = project_reference()
    assert set(result["paths"]) == {"/api/v1/whoami"}
    assert set(result["components"]["schemas"]) == {"Identity"}
    assert "/admin/leak" not in json.dumps(result)
    assert "INTERNAL_SENTINEL" not in json.dumps(result)
    assert result["operations"][0]["scope"] == "profile:read"


@pytest.mark.parametrize(
    "change", ["description", "operation_id", "reachable_schema", "path_parameter"]
)
def test_changed_operation_or_reachable_schema_needs_review(project_reference, change):
    contract, review = fixture_inputs()
    child = contract["x-dossiermd-pat-v1"]["schema"]
    operation = child["paths"]["/whoami"]["get"]
    if change == "description":
        operation["responses"]["200"]["description"] = "Unreviewed change"
    elif change == "operation_id":
        operation["operationId"] = "unreviewed"
    elif change == "path_parameter":
        child["paths"]["/whoami"]["parameters"] = [{"in": "query", "name": "new"}]
    else:
        child["components"]["schemas"]["Identity"]["description"] = "Unreviewed change"
    with pytest.raises(ValueError, match="review_digest_mismatch"):
        project_reference(contract, review)


@pytest.mark.parametrize("scopes", [["measurements:read"], [], ["profile:read", "records:read"]])
def test_changed_contract_scopes_refuse_stale_review_labels(project_reference, scopes):
    contract, review = fixture_inputs()
    contract["x-dossiermd-pat-v1"]["scopes"]["GET /whoami"] = scopes
    with pytest.raises(ValueError, match="review_scope_mismatch"):
        project_reference(contract, review)


@pytest.mark.parametrize("change", ["missing_map", "missing_operation", "not_a_list"])
def test_missing_or_malformed_exported_scopes_are_refused(project_reference, change):
    contract, review = fixture_inputs()
    extension = contract["x-dossiermd-pat-v1"]
    if change == "missing_map":
        del extension["scopes"]
    elif change == "missing_operation":
        del extension["scopes"]["GET /whoami"]
    else:
        extension["scopes"]["GET /whoami"] = "profile:read"
    with pytest.raises(ValueError, match="review_scope_mismatch"):
        project_reference(contract, review)


def test_scope_change_requires_digest_review_even_after_label_update(project_reference):
    contract, review = fixture_inputs()
    contract["x-dossiermd-pat-v1"]["scopes"]["GET /whoami"] = ["measurements:read"]
    review["operations"][0]["scope"] = "measurements:read"
    with pytest.raises(ValueError, match="review_digest_mismatch"):
        project_reference(contract, review)


def test_unreviewed_pat_operation_stays_unpublished(project_reference):
    contract, review = fixture_inputs()
    contract["x-dossiermd-pat-v1"]["schema"]["paths"]["/future-private-preview"] = {
        "get": {"summary": "Unreviewed"}
    }
    assert set(project_reference(contract, review)["paths"]) == {"/api/v1/whoami"}


@pytest.mark.parametrize(
    "path",
    [
        "/admin",
        "/admin/leak",
        "/auth",
        "/families/{id}",
        "/docs",
        "/redoc",
        "/openapi.json",
        "/docs/oauth2-redirect",
        "/api/api/v1/whoami",
        "/api/v1/whoami",
        "https://example.invalid/whoami",
        "/measurements/../admin",
        "/measurements/%2e%2e/admin",
        "/measurements/*",
    ],
)
def test_forbidden_reviewed_paths_are_refused(project_reference, path):
    contract, review = fixture_inputs()
    review["operations"][0]["path"] = path
    contract["x-dossiermd-pat-v1"]["schema"]["paths"][path] = {"get": {}}
    with pytest.raises(ValueError, match="invalid_review_path"):
        project_reference(contract, review)


@pytest.mark.parametrize(
    "change,error",
    [
        ("missing_extension", "missing_pat_schema"),
        ("wrong_base", "invalid_base_path"),
        ("missing_path", "missing_reviewed_operation"),
        ("duplicate", "duplicate_review"),
        ("wrong_method", "invalid_review_method"),
        ("missing_method", "missing_reviewed_operation"),
        ("remote_ref", "invalid_local_ref"),
        ("broken_ref", "broken_local_ref"),
        ("external_server", "runtime_url_forbidden"),
        ("callback", "runtime_url_forbidden"),
    ],
)
def test_invalid_projection_is_refused(project_reference, change, error):
    contract, review = fixture_inputs()
    child = contract["x-dossiermd-pat-v1"]["schema"]
    if change == "missing_extension":
        del contract["x-dossiermd-pat-v1"]
    elif change == "wrong_base":
        contract["x-dossiermd-pat-v1"]["base_path"] = "/api/api/v1"
    elif change == "missing_path":
        child["paths"].clear()
    elif change == "duplicate":
        review["operations"] *= 2
    elif change in ("wrong_method", "missing_method"):
        review["operations"][0]["method"] = "trace" if change == "wrong_method" else "post"
    elif change in ("remote_ref", "broken_ref"):
        child["components"]["schemas"]["Identity"]["properties"]["parent"]["$ref"] = (
            "https://example.invalid/remote.json"
            if change == "remote_ref"
            else "#/components/schemas/Missing"
        )
    elif change == "external_server":
        child["servers"] = [{"url": "https://example.invalid"}]
    else:
        child["paths"]["/whoami"]["get"]["callbacks"] = {
            "external": {"https://example.invalid": {}}
        }
    with pytest.raises(ValueError, match=error):
        project_reference(contract, review)


def test_cycles_bounds_statuses_and_multipart_are_preserved(project_reference):
    contract, review = fixture_inputs()
    operation = contract["x-dossiermd-pat-v1"]["schema"]["paths"]["/whoami"]["get"]
    operation["requestBody"] = {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "properties": {"file": {"type": "string", "format": "binary"}},
                }
            }
        },
    }
    review["operations"][0]["operation_sha256"] = hashlib.sha256(
        canonical(
            {
                "method": "get",
                "path": "/whoami",
                "path_parameters": [],
                "scopes": ["profile:read"],
                "operation": operation,
                "components": {
                    "schemas": {
                        "Identity": contract["x-dossiermd-pat-v1"]["schema"]["components"][
                            "schemas"
                        ]["Identity"]
                    }
                },
            }
        )
    ).hexdigest()
    result = project_reference(contract, review)
    actual = result["paths"]["/api/v1/whoami"]["get"]
    assert actual == operation
    assert actual["parameters"][0]["schema"]["maximum"] == 10
    assert set(actual["responses"]) == {"200", "422"}
    assert "multipart/form-data" in actual["requestBody"]["content"]
    assert result == project_reference(contract, review)


def test_reviewed_batch_receipt_exposes_only_safe_rejection_metadata(project_reference):
    contract = json.loads((ROOT / "openapi.json").read_text())
    review = json.loads((ROOT / "devdocs/api/pat-v1.reviewed.json").read_text())
    reference = project_reference(contract, review)
    operation = reference["paths"]["/api/v1/measurements/batch"]["post"]
    parameters = {p["name"]: p for p in operation["parameters"]}
    for name in ("report_rejections", "report_skipped_cloud"):
        assert parameters[name]["schema"]["default"] is False
        assert parameters[name]["required"] is False
    response = operation["responses"]["201"]["content"]["application/json"]["schema"]
    assert response["anyOf"] == [
        {"$ref": "#/components/schemas/MeasurementBatchOut"},
        {"type": "array", "items": {"$ref": "#/components/schemas/MeasurementOut"}},
    ]
    schemas = reference["components"]["schemas"]
    assert set(schemas["MeasurementBatchOut"]["properties"]) == {
        "measurements",
        "skipped_cloud",
        "skipped_invalid",
        "skipped_stored",
        "rejected",
    }
    assert set(schemas["MeasurementBatchRejectionOut"]["properties"]) == {"index", "detail"}
    # Submitted values, notes, input objects and private-record fields must not ride refusals.
    assert set(schemas["MeasurementRefusalOut"]["properties"]) == {
        "code",
        "metric_type",
        "field",
        "entered_unit",
        "allowed_units",
        "min",
        "max",
    }
    assert set(schemas["MeasurementSchemaRejectionOut"]["properties"]) == {"code", "loc", "message"}


def test_generator_is_deterministic_and_check_refuses_stale_output(tmp_path, project_reference):
    # Run a copy so the stale-file check never edits the real generated reference.
    for relative in (
        "devdocs/scripts/generate-pat-reference.mjs",
        "devdocs/api/pat-v1.reviewed.json",
        "openapi.json",
    ):
        source = ROOT / relative
        assert source.is_file(), f"missing reference build input: {relative}"
        destination = tmp_path / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
    review_file = tmp_path / "devdocs/api/pat-v1.reviewed.json"
    # The caller names the output file; the script refuses to run without one.
    output = tmp_path / "out/pat-v1.generated.json"
    output.parent.mkdir()
    script = str(tmp_path / "devdocs/scripts/generate-pat-reference.mjs")
    missing = run_node([script], capture_output=True, text=True)
    assert missing.returncode != 0 and "usage" in missing.stderr
    command = [script, str(output)]
    run_node(command, check=True, capture_output=True)
    first = output.read_bytes()
    run_node(command, check=True, capture_output=True)
    assert output.read_bytes() == first
    run_node(command + ["--check"], check=True, capture_output=True)
    output.write_text("{}\n")
    stale = run_node(command + ["--check"], capture_output=True, text=True)
    assert stale.returncode != 0
    assert "stale_reference" in stale.stderr
    assert output.read_text() == "{}\n"
    reviewed = review_file.read_bytes()
    denied = run_node(command + ["--approve"], capture_output=True, text=True)
    assert denied.returncode != 0
    assert review_file.read_bytes() == reviewed


def test_canonical_digest_sorts_numeric_keys_lexically_and_keeps_utf8(project_reference):
    contract, review = fixture_inputs()
    child = contract["x-dossiermd-pat-v1"]["schema"]
    identity = child["components"]["schemas"]["Identity"]
    identity["properties"].update(
        {"2": {"title": "deux"}, "10": {"title": "dix"}, "é": {"title": "été"}}
    )
    review["operations"][0]["operation_sha256"] = hashlib.sha256(
        canonical(
            {
                "method": "get",
                "path": "/whoami",
                "path_parameters": [],
                "scopes": ["profile:read"],
                "operation": child["paths"]["/whoami"]["get"],
                "components": {"schemas": {"Identity": identity}},
            }
        )
    ).hexdigest()
    assert project_reference(contract, review)["components"]["schemas"]["Identity"] == identity


def test_reviewed_scopes_match_the_actual_pat_handler_dependencies():
    rows = json.loads((ROOT / "devdocs/api/pat-v1.reviewed.json").read_text())["operations"]
    assert len(rows) == 15
    routes = {
        (method.lower(), route.path): route
        for route in iter_route_contexts(api_v1.routes)
        if isinstance(route.original_route, APIRoute)
        for method in route.methods
    }
    for row in rows:
        route = routes[row["method"], row["path"]]
        scopes = export_openapi.required_scopes(route.dependant)
        assert scopes == [row["scope"]]


def test_digest_failure_prints_inspection_candidate_without_approving(project_reference):
    contract, review = fixture_inputs()
    operation = contract["x-dossiermd-pat-v1"]["schema"]["paths"]["/whoami"]["get"]
    operation["description"] = "Inspection candidate only"
    before = deepcopy(review)
    with pytest.raises(ValueError, match="review_digest_mismatch") as failure:
        project_reference(contract, review)
    assert "candidate_sha256=" in str(failure.value)
    assert "Inspection candidate only" in str(failure.value)
    assert review == before
