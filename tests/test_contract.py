"""Cross-platform API contract guard — what keeps web + mobile integrations from breaking.

``openapi.json`` is the versioned source of truth both clients derive their DTOs from
(web ``api.gen.ts``, Android ``ApiModels.generated.kt``). If a request/response model or
endpoint changes and the committed spec isn't regenerated, the generated client types go
stale and integrations break at runtime. These tests fail loudly when that happens, and
assert the integration surface (device sync, file import, connected sources, CGM pull,
barcode) stays present and correctly shaped in the contract.

(The CI ``contract`` job additionally regenerates the Android/web/admin client artifacts
from this spec and diffs them, covering the generated-client side.)
"""

from __future__ import annotations

import json
import pathlib

import pytest
from fastapi.routing import APIRoute
from pydantic import TypeAdapter

from app.api import auth, auth_email
from app.api.sleep import router as sleep_router
from app.main import app
from app.schemas import ValidationErrorResponse
from scripts.export_openapi import build_contract, core_contract
from tests.form_write_adoption import (
    DEFERRED_FORM_WRITE_OPERATIONS,
    form_write_manifest,
    full_form_write_adoption,
)
from tests.test_sleep import _auth, _ctx, _night

ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_catalog_repair_contract_is_additive_and_typed():
    for spec in (_live_schema(), _committed_schema()):
        schemas = spec["components"]["schemas"]
        record = schemas["RecordOut"]
        assert "catalog_repair_status" not in record["required"]
        assert record["properties"]["catalog_repair_status"]["anyOf"] == [
            {"enum": ["available", "needs_review"], "type": "string"},
            {"type": "null"},
        ]
        action = spec["paths"]["/families/{family_id}/records/{record_id}/repair-catalog"]["post"]
        assert "requestBody" not in action
        for code, model in (
            ("200", "RecordOut"),
            ("404", "CatalogRepairNotFoundOut"),
            ("409", "CatalogRepairConflictOut"),
        ):
            response = action["responses"][code]
            assert response["description"]
            assert response["content"]["application/json"]["schema"] == {
                "$ref": f"#/components/schemas/{model}"
            }
        status = spec["paths"]["/families/{family_id}/catalog-repair"]["get"]
        assert status["responses"]["200"]["content"]["application/json"]["schema"] == {
            "$ref": "#/components/schemas/CatalogRepairStatusOut"
        }
        for name in ("scanned", "changed", "ambiguous", "private_skipped", "unresolved"):
            assert schemas["CatalogRepairStatusOut"]["properties"][name]["minimum"] == 0
        assert not any(
            "repair-catalog" in path or "catalog-repair" in path
            for path in spec["paths"]
            if path.startswith("/api/v1")
        )


def test_usage_plan_summary_is_additive_and_preserves_legacy_usage():
    for spec in (_live_schema(), _committed_schema()):
        schemas = spec["components"]["schemas"]
        usage = schemas["UsageOut"]
        assert "plan_summary" not in usage["required"]
        assert usage["properties"]["plan_summary"]["anyOf"] == [
            {"$ref": "#/components/schemas/UsagePlanSummaryOut"},
            {"type": "null"},
        ]
        assert {
            "billing_enabled",
            "plan",
            "plan_status",
            "member_seats",
            "user_seats",
            "storage_quota_bytes",
            "archive_import_enabled",
        } <= usage["properties"].keys()
        summary = schemas["UsagePlanSummaryOut"]
        assert summary["properties"]["mode"]["enum"] == ["early_access", "self_hosted", "billing"]
        assert set(summary["required"]) == {
            "mode",
            "display_name",
            "included_features",
            "excluded_features",
            "upgrade_available",
            "manage_available",
        }
        assert set(schemas["PlanFeatureOut"]["required"]) == {"key", "label"}


def test_document_review_contract_is_additive_and_describes_refusals():
    for spec in (_live_schema(), _committed_schema()):
        schemas = spec["components"]["schemas"]
        for model, fields in (
            ("DocumentOut", ("extraction_review_method", "extraction_review_version")),
            ("DocumentUpdate", ("review_version",)),
            ("DocumentExtractOut", ("extraction_review_version",)),
            ("DocumentLabExtractOut", ("extraction_review_version",)),
        ):
            for field in fields:
                assert schemas[model]["properties"][field]["description"]
                assert field not in schemas[model].get("required", [])
        responses = spec["paths"]["/families/{family_id}/documents/{document_id}"]["patch"][
            "responses"
        ]
        assert {"200", "409", "422"} <= responses.keys()
        assert all(response["description"] for response in responses.values())


def test_document_review_validation_error_keeps_json_body_schema():
    for spec in (_live_schema(), _committed_schema()):
        response = spec["paths"]["/families/{family_id}/documents/{document_id}"]["patch"][
            "responses"
        ]["422"]
        assert response["content"]["application/json"]["schema"] == {
            "$ref": "#/components/schemas/HTTPValidationError"
        }
        schemas = spec["components"]["schemas"]
        assert schemas["HTTPValidationError"]["properties"]["detail"] == {
            "items": {"$ref": "#/components/schemas/ValidationError"},
            "title": "Detail",
            "type": "array",
        }
        assert {"loc", "msg", "type"} <= schemas["ValidationError"]["properties"].keys()


PASSWORD_ROUTES = (
    "register",
    "register-and-accept",
    "register-and-graduate",
    "invitations/verify",
    "change-password",
    "reset-password",
    "recover-account",
    "register/verify",
)

SESSION_SCHEMAS = (
    "NativeSessionOut",
    "BrowserSessionOut",
    "NativeRefreshRequest",
    "BrowserRefreshRequest",
)


def test_caregiver_coverage_contract():
    for contract in (build_contract(), _committed_schema()):
        schemas = contract["components"]["schemas"]
        row = schemas["CaregiverMemberRow"]["properties"]
        for field in ("supplements_assessed", "supplements_unassessed"):
            assert row[field]["type"] == "integer"
            assert row[field]["minimum"] == 0
        window = schemas["CaregiverOverviewOut"]["properties"]["adherence_window_days"]
        assert window["type"] == "integer"
        assert window["default"] == 14
        assert window["exclusiveMinimum"] == 0


def test_measurement_create_receipt_contract():
    spec = app.openapi()
    post = spec["paths"]["/families/{family_id}/measurements"]["post"]
    header = next(p for p in post.get("parameters", []) if p["name"] == "Idempotency-Key")
    assert header["in"] == "header" and header["required"] is False
    response = post["responses"]["201"]
    assert response["description"]
    assert response["content"]["application/json"]["schema"]["anyOf"] == [
        {"$ref": "#/components/schemas/MeasurementOut"},
        {"$ref": "#/components/schemas/MeasurementCreateReplayOut"},
    ]
    replay = spec["components"]["schemas"]["MeasurementCreateReplayOut"]
    assert set(replay["required"]) == {"id", "idempotent_replay"}
    assert replay["properties"]["id"]["format"] == "uuid"
    assert replay["properties"]["idempotent_replay"]["const"] is True


def test_prepare_refresh_accepts_additive_native_request_id():
    from app.schemas import RefreshRequest

    request = RefreshRequest.model_validate(
        {
            "refresh_token": "fictional",
            "request_id": "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8",
        }
    )
    assert request.refresh_token == "fictional"


def test_session_contract_preserves_prepare_branches_and_adds_browser_routes():
    spec = app.openapi()
    schemas = spec["components"]["schemas"]
    for name in SESSION_SCHEMAS:
        assert name in schemas
        assert schemas[name]["description"]
        assert all(field.get("description") for field in schemas[name]["properties"].values())
    assert "refresh_token" in schemas["NativeSessionOut"]["required"]
    assert "refresh_token" not in schemas["BrowserSessionOut"]["properties"]
    assert schemas["BrowserRefreshRequest"]["additionalProperties"] is False
    for name in ("NativeSessionOut", "BrowserSessionOut"):
        assert set(schemas[name]["required"]) == {
            "access_token",
            "session_id",
            "refresh_generation",
            "session_expires_at",
            "idle_expires_at",
            *({"refresh_token"} if name == "NativeSessionOut" else set()),
        }
        generation = schemas[name]["properties"]["refresh_generation"]
        assert generation["minimum"] == 0 and generation["format"] == "int64"
    assert set(schemas["NativeRefreshRequest"]["required"]) == {"refresh_token", "request_id"}
    assert schemas["BrowserRefreshRequest"]["required"] == ["request_id"]
    assert set(schemas["RefreshRequest"]["properties"]) == {"refresh_token"}
    assert set(schemas["TokenPair"]["properties"]) == {
        "access_token",
        "refresh_token",
        "token_type",
    }
    assert set(schemas["LoginResult"]["properties"]) == {
        "access_token",
        "refresh_token",
        "token_type",
        "totp_required",
        "challenge",
    }
    for path in (
        "/auth/browser-context",
        "/admin/auth/browser-context",
        "/auth/legacy-exchange",
        "/admin/auth/logout",
    ):
        assert path in spec["paths"]
    assert "/admin/auth/legacy-exchange" not in spec["paths"]
    for path, model in (("/auth/login", "LoginResult"), ("/auth/refresh", "TokenPair")):
        response = spec["paths"][path]["post"]["responses"]["200"]
        assert response["description"]
        branches = response["content"]["application/json"]["schema"]["anyOf"]
        assert {"$ref": f"#/components/schemas/{model}"} in branches
        assert any(
            branch.get("discriminator", {}).get("propertyName") == "transport"
            for branch in branches
        )


def test_session_schema_registration_belongs_to_each_app_and_preserves_mounts():
    from app.main import create_app

    first, second = create_app(), create_app()

    @second.get("/contract-test-only", response_model=str)
    def test_only() -> str:
        return "fixture"

    first_schema, second_schema = first.openapi(), second.openapi()
    assert first_schema is first.openapi()
    assert second_schema is second.openapi()
    assert first_schema is not second_schema
    assert "/contract-test-only" not in first_schema["paths"]
    assert "/contract-test-only" in second_schema["paths"]
    assert set(SESSION_SCHEMAS) <= second_schema["components"]["schemas"].keys()
    assert any(getattr(route, "path", None) == "/api/v1" for route in second.routes)
    mounted = next(
        route.app for route in second.routes if getattr(route, "path", None) == "/api/v1"
    )
    assert not set(SESSION_SCHEMAS) & mounted.openapi()["components"]["schemas"].keys()


def test_session_schema_registration_refuses_conflicting_definitions():
    from app.schemas.sessions import register_session_schemas

    schema = {"components": {"schemas": {"NativeSessionOut": {"type": "string"}}}}
    with pytest.raises(ValueError, match="Conflicting session schema: NativeSessionOut"):
        register_session_schemas(schema)


@pytest.mark.parametrize("name", ["NativeRefreshRequest", "BrowserRefreshRequest"])
@pytest.mark.parametrize(
    "request_id",
    [
        "A" * 42,
        "A" * 44,
        "A" * 42 + "B",
        "A" * 42 + "=",
        "+" * 43,
        "/" * 43,
        "é" * 43,
        " A" + "A" * 41,
        123,
        None,
    ],
    ids=[
        "short",
        "long",
        "noncanonical-tail",
        "padding",
        "plus",
        "slash",
        "unicode",
        "whitespace",
        "number",
        "null",
    ],
)
def test_session_refresh_rejects_noncanonical_request_ids(name, request_id):
    from pydantic import ValidationError

    import app.schemas as schemas

    model = getattr(schemas, name)
    with pytest.raises(ValidationError):
        model.model_validate(
            {"refresh_token": "fictional", "request_id": request_id}
            if name == "NativeRefreshRequest"
            else {"request_id": request_id}
        )


def test_session_request_and_result_shapes():
    import base64
    import datetime
    import uuid

    from pydantic import ValidationError

    from app.schemas import (
        BrowserRefreshRequest,
        BrowserSessionOut,
        NativeRefreshRequest,
        NativeSessionOut,
    )

    request_id = base64.urlsafe_b64encode(bytes(range(32))).decode().rstrip("=")
    assert (
        NativeRefreshRequest(refresh_token="fictional", request_id=request_id).request_id
        == request_id
    )
    assert BrowserRefreshRequest(request_id=request_id).model_dump() == {"request_id": request_id}
    for extra in ({"refresh_token": "fictional"}, {"refresh_token": None}, {"unknown": True}):
        with pytest.raises(ValidationError):
            BrowserRefreshRequest.model_validate({"request_id": request_id, **extra})
    common = dict(
        access_token="fictional",
        session_id=uuid.uuid4(),
        refresh_generation=2**40,
        session_expires_at=datetime.datetime(2026, 10, 18, tzinfo=datetime.UTC),
        idle_expires_at=datetime.datetime(2026, 10, 18, tzinfo=datetime.UTC),
    )
    assert "refresh_token" not in BrowserSessionOut(**common).model_dump()
    with pytest.raises(ValidationError):
        NativeSessionOut.model_validate(common)
    for model in (NativeSessionOut, BrowserSessionOut):
        data = {**common, **({"refresh_token": "fictional"} if model is NativeSessionOut else {})}
        assert model.model_validate(data).refresh_generation == 2**40
        with pytest.raises(ValidationError):
            model.model_validate({**data, "refresh_generation": -1})


def _live_schema() -> dict:
    return build_contract()


def _committed_schema() -> dict:
    return json.loads((ROOT / "openapi.json").read_text())


def test_report_contract_declares_optional_metadata_and_typed_refusal():
    schema = _live_schema()
    report = schema["components"]["schemas"]["ReportOut"]
    assert "measurement_window" not in report.get("required", [])
    variants = report["properties"]["measurement_window"]["anyOf"]
    assert {"$ref": "#/components/schemas/MeasurementWindowOut"} in variants
    assert {"type": "null"} in variants
    endpoint = schema["paths"]["/families/{family_id}/members/{member_id}/report"]["get"]
    zone = next(p for p in endpoint["parameters"] if p["name"] == "tz")
    assert not zone["required"]
    window_refusals = [
        {"$ref": "#/components/schemas/MeasurementWindowErrorResponse"},
        {"$ref": "#/components/schemas/MeasurementSummaryRefusalResponse"},
    ]
    # The physician's public read is the handle route; GET /shared/report/{token}
    # only answers the fixed 410.
    public = schema["paths"]["/capabilities/report/content"]["post"]["responses"]["422"]
    assert public["description"]
    # The authenticated report also refuses an empty/unknown section selection.
    refusal = endpoint["responses"]["422"]
    assert refusal["description"] == (
        "Invalid measurement window, summary window too large, or a refused section selection."
    )
    assert refusal["content"]["application/json"]["schema"]["anyOf"] == [
        *window_refusals,
        {"$ref": "#/components/schemas/ReportSelectionErrorResponse"},
    ]
    sections = next(p for p in endpoint["parameters"] if p["name"] == "sections")
    assert not sections["required"]


def test_s08p02_report_selection_contract():
    """Omitted sections mean the safe defaults; the request schema never offers null or
    include_tier2, and policy provenance is read-only output."""
    schema = _live_schema()["components"]["schemas"]
    for name in ("ReportShareCreate", "ReportTemplateCreate", "ReportTemplateUpdate"):
        model = schema[name]
        assert "sections" not in model.get("required", [])
        assert model["properties"]["sections"]["type"] == "array"
        assert "anyOf" not in model["properties"]["sections"]  # never nullable on the wire
        assert "selection_policy_version" not in model["properties"]
        assert "include_tier2" not in model["properties"]
    for name in ("ReportShareLinkOut", "ReportTemplateOut"):
        assert "selection_policy_version" in schema[name]["properties"]
    assert "review_required" in schema["ReportShareLinkOut"]["properties"]
    assert "review_required" in schema["ShareOverviewItem"]["properties"]
    overview = schema["ReportScheduleOverviewItem"]
    assert {"template_id", "active", "last_status"} <= set(overview["properties"])


def test_inbound_address_validation_error_keeps_json_body_schema():
    for spec in (_live_schema(), _committed_schema()):
        response = spec["paths"]["/me/inbound-address"]["post"]["responses"]["422"]
        assert response["content"]["application/json"]["schema"] == {
            "$ref": "#/components/schemas/HTTPValidationError"
        }
        schemas = spec["components"]["schemas"]
        assert schemas["HTTPValidationError"]["properties"]["detail"] == {
            "items": {"$ref": "#/components/schemas/ValidationError"},
            "title": "Detail",
            "type": "array",
        }
        assert {"loc", "msg", "type"} <= schemas["ValidationError"]["properties"].keys()


@pytest.mark.parametrize("schema", [_live_schema, _committed_schema])
def test_condition_catalogue_has_typed_compatible_response(schema):
    spec = schema()
    operation = spec["paths"]["/families/{family_id}/condition-catalog"]["get"]
    response = operation["responses"]["200"]
    assert response["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/ConditionCatalogOut"
    }
    models = spec["components"]["schemas"]
    concept = models["ConditionConceptOut"]
    fields = {"label", "icd10", "snomed", "loinc", "category"}
    assert set(concept["properties"]) == fields
    assert set(concept["required"]) == fields
    assert all(prop["type"] == "string" for prop in concept["properties"].values())
    assert models["ConditionCatalogOut"]["properties"]["concepts"]["items"] == {
        "$ref": "#/components/schemas/ConditionConceptOut"
    }
    assert response["description"] == "Curated and imported coded suggestions"


def test_regimen_dose_refusal_contract_preserves_existing_422_alternatives():
    spec = _live_schema()
    schemas = spec["components"]["schemas"]
    timing = schemas["ScheduleLabelTimeConflictDetail"]
    assert timing["properties"]["code"]["const"] == "schedule_label_time_conflict"
    assert set(timing["required"]) == {
        "code",
        "message",
        "slot_index",
        "label",
        "time",
        "default_time",
    }
    detail = schemas["RegimenDoseInvalidDetail"]["properties"]
    assert detail["code"]["const"] == "regimen_dose_invalid"
    assert detail["message"]["const"] == ("Enter an amount and unit, or choose Dose not known.")
    for path, method, success in (
        ("/families/{family_id}/supplements", "post", "201"),
        ("/families/{family_id}/supplements/{supplement_id}", "patch", "200"),
    ):
        responses = spec["paths"][path][method]["responses"]
        assert success in responses
        assert responses["422"]["description"] == (
            "Invalid regimen class, dose, schedule timing or request"
        )
        name = responses["422"]["content"]["application/json"]["schema"]["$ref"].rsplit("/", 1)[-1]
        variants = schemas[name]["properties"]["detail"]["anyOf"]
        assert {"$ref": "#/components/schemas/RegimenDoseInvalidDetail"} in variants
        assert {"$ref": "#/components/schemas/RegimenClassInvalidDetail"} in variants
        # The typed timing refusal joins the existing alternatives.
        assert {"$ref": "#/components/schemas/ScheduleLabelTimeConflictDetail"} in variants
        assert {"type": "string"} in variants
        assert {
            "type": "array",
            "items": {"$ref": "#/components/schemas/ValidationIssue"},
        } in variants
    for model in ("SupplementCreate", "SupplementUpdate"):
        dose = schemas[model]["properties"]["dose"]
        assert all("minimum" not in variant for variant in dose["anyOf"])
        assert "dose" not in schemas[model].get("required", [])
        assert "dose_unit" not in schemas[model].get("required", [])
    # Read DTOs still decode legacy missing/null amounts without write-time constraints.
    from app.schemas import SupplementOut

    minimal = {
        "id": "00000000-0000-0000-0000-000000000001",
        "member_id": "00000000-0000-0000-0000-000000000002",
        "name": "Ramipril",
        "frequency": "daily",
        "active": True,
        "started_on": None,
        "ended_on": None,
        "schedule": {"pattern": "as_needed"},
    }
    for pair in ({}, {"dose": None, "dose_unit": None}, {"dose": 0, "dose_unit": "mg"}):
        out = SupplementOut.model_validate({**minimal, **pair})
        assert out.dose == pair.get("dose")
        assert out.dose_unit == pair.get("dose_unit")


def _assert_same_contract(live: dict, committed: dict, name: str) -> None:
    live_paths, committed_paths = set(live["paths"]), set(committed["paths"])
    assert live_paths - committed_paths == set(), (
        f"endpoints missing from {name} (regenerate it): {live_paths - committed_paths}"
    )
    assert committed_paths - live_paths == set(), (
        f"stale endpoints in {name} (regenerate it): {committed_paths - live_paths}"
    )

    live_models = set(live["components"]["schemas"])
    committed_models = set(committed["components"]["schemas"])
    assert live_models == committed_models, (
        f"schema set drifted (regenerate {name}): "
        f"added={live_models - committed_models} removed={committed_models - live_models}"
    )

    # Catch-all: any field/type/description change too. Same fix — regenerate + commit.
    assert live == committed, f"{name} is stale — run scripts/export_openapi.py and commit it."


def test_openapi_matches_committed_contract():
    """The live app's core edition must equal the committed openapi.json, in both lanes: with
    the hosted extension loaded (derived) and with the core alone (what it serves). If this
    fails, run ``python scripts/export_openapi.py`` (then regenerate the clients) and commit."""
    _assert_same_contract(core_contract(build_contract()), _committed_schema(), "openapi.json")


def _operations(contract: dict) -> dict[tuple[str, str], dict]:
    return {
        (path, method): operation
        for path, item in contract["paths"].items()
        for method, operation in item.items()
        if isinstance(operation, dict) and "responses" in operation
    }


def test_core_contract_drops_tagged_operations_and_their_schemas():
    ref = "#/components/schemas/"
    full = {
        "paths": {
            "/a": {
                "get": {"responses": {"200": {"$ref": ref + "Shared"}}},
                "post": {"x-edition": "ee", "responses": {"200": {"$ref": ref + "Hosted"}}},
            },
            "/b": {
                "parameters": [],
                "get": {"x-edition": "ee", "responses": {"200": {"$ref": ref + "Shared"}}},
            },
        },
        "components": {
            "schemas": {
                "Shared": {"properties": {"n": {"$ref": ref + "Nested"}}},
                "Nested": {"type": "integer"},
                "Hosted": {"properties": {"s": {"$ref": ref + "Shared"}}},
            }
        },
    }
    core = core_contract(full)
    assert core["paths"] == {"/a": {"get": full["paths"]["/a"]["get"]}}
    assert set(core["components"]["schemas"]) == {"Shared", "Nested"}
    assert "post" in full["paths"]["/a"], "the full contract is left as it was"


def test_account_format_contract_is_additive_nullable_and_independent():
    for spec in (_live_schema(), _committed_schema()):
        for name in ("MeResponse", "ProfileUpdate"):
            schema = spec["components"]["schemas"][name]
            for field, values in (
                ("date_style", ["auto", "dmy", "mdy", "ymd", "long"]),
                ("time_style", ["auto", "h12", "h24"]),
            ):
                assert field not in schema.get("required", [])
                variants = schema["properties"][field]["anyOf"]
                assert {"type": "null"} in variants
                assert {"type": "string", "enum": values} in variants
        assert spec["paths"]["/me"]["patch"]["responses"]["200"]["content"]["application/json"][
            "schema"
        ] == {"$ref": "#/components/schemas/MeResponse"}


@pytest.mark.parametrize(
    "path,method",
    [
        ("/families/{family_id}/sleep-entries", "post"),
        ("/families/{family_id}/sleep-entries", "get"),
        ("/families/{family_id}/sleep-entries/{entry_id}", "patch"),
        ("/families/{family_id}/sleep-entries/{entry_id}", "delete"),
        ("/families/{family_id}/integrations/oauth/{provider}/complete", "post"),
    ],
)
def test_sleep_and_oauth_422_responses_describe_json_errors(path, method):
    schema = _live_schema()
    response = schema["paths"][path][method]["responses"]["422"]
    assert response["description"]
    error = response["content"]["application/json"]["schema"]
    model = schema["components"]["schemas"][error["$ref"].rsplit("/", 1)[-1]]
    # Service validation returns a string detail; schema validation returns an array.
    variants = model["properties"]["detail"]["anyOf"]
    assert {v["type"] for v in variants} == {"string", "array"}
    items = next(v for v in variants if v["type"] == "array")["items"]
    assert items == {"$ref": "#/components/schemas/MeasurementValidationErrorOut"}
    item = schema["components"]["schemas"]["MeasurementValidationErrorOut"]
    assert set(item["required"]) == {"loc", "msg", "type"}
    assert set(item["properties"]) == {"loc", "msg", "type", "ctx"}
    assert item["properties"]["loc"]["items"]["anyOf"] == [
        {"type": "string"},
        {"type": "integer"},
    ]


@pytest.mark.parametrize(
    "path,method,models",
    [
        (
            "/families/{family_id}/sleep-entries",
            "post",
            {
                "SleepDataUnreadableResponse",
                "SleepNightConflictResponse",
                "CloudPrecedenceResponse",
                "IdempotencyConflictResponse",
            },
        ),
        ("/families/{family_id}/sleep-entries", "get", {"SleepDataUnreadableResponse"}),
        (
            "/families/{family_id}/sleep-entries/{entry_id}",
            "patch",
            {"SleepDataUnreadableResponse", "SleepNightConflictResponse"},
        ),
    ],
)
def test_sleep_409_responses_describe_all_conflicts(path, method, models):
    schema = _live_schema()
    response = schema["paths"][path][method]["responses"]["409"]
    descriptions = {
        "post": "Unreadable sleep data, duplicate night, cloud precedence or reused key",
        "get": "Unreadable sleep data",
        "patch": "Unreadable sleep data or duplicate night",
    }
    assert response["description"] == descriptions[method]
    error = response["content"]["application/json"]["schema"]
    alternatives = error.get("anyOf", [error])
    assert {v["$ref"].rsplit("/", 1)[-1] for v in alternatives} == models
    schemas = schema["components"]["schemas"]
    assert schemas["SleepDataUnreadableOut"]["properties"]["code"]["const"] == (
        "sleep_data_unreadable"
    )
    if "SleepNightConflictResponse" in models:
        conflict = schemas["SleepNightConflictOut"]
        assert set(conflict["required"]) == {"message", "entry_id", "night_of"}
        assert conflict["properties"]["entry_id"]["format"] == "uuid"
        assert conflict["properties"]["night_of"]["format"] == "date"


def _assert_declared_error(response, path: str):
    route = next(
        route
        for route in sleep_router.routes
        if isinstance(route, APIRoute)
        and route.path == path
        and response.request.method in route.methods
    )
    model = route.responses[response.status_code]["model"]
    decoded = TypeAdapter(model).validate_python(response.json())
    assert decoded.model_dump(mode="json", exclude_unset=True) == response.json()


async def test_sleep_409_bodies_match_declared_alternatives(client, monkeypatch):
    import uuid

    from app import db
    from app.api import sleep
    from app.models.sleep import SleepEntry

    token, family, member = await _ctx(client, "sleep-contract-conflicts@example.com")
    path, headers = f"/families/{family}/sleep-entries", _auth(token)
    first = await client.post(path, headers=headers, json=_night(member))
    assert first.status_code == 201, first.text
    duplicate = await client.post(path, headers=headers, json=_night(member))
    assert duplicate.status_code == 409, duplicate.text
    assert duplicate.json()["detail"] == {
        "message": "That night is already logged.",
        "entry_id": first.json()["id"],
        "night_of": first.json()["night_of"],
    }
    _assert_declared_error(duplicate, "/families/{family_id}/sleep-entries")

    second = await client.post(path, headers=headers, json=_night(member, offset=-1))
    assert second.status_code == 201, second.text
    duplicate = await client.patch(
        f"{path}/{second.json()['id']}",
        headers=headers,
        json={"night_of": first.json()["night_of"]},
    )
    assert duplicate.status_code == 409, duplicate.text
    assert duplicate.json()["detail"]["entry_id"] == first.json()["id"]
    _assert_declared_error(duplicate, "/families/{family_id}/sleep-entries/{entry_id}")

    async def covered(*args, **kwargs):
        return True

    monkeypatch.setattr(sleep, "upload_is_cloud_covered", covered)
    cloud = await client.post(path, headers=headers, json=_night(member, offset=-2))
    assert cloud.status_code == 409, cloud.text
    assert cloud.json()["detail"]["code"] == "cloud_precedence"
    _assert_declared_error(cloud, "/families/{family_id}/sleep-entries")

    keyed_headers = {**headers, "Idempotency-Key": "sleep-contract-conflict"}
    person = await client.post(
        f"/families/{family}/members", headers=keyed_headers, json={"display_name": "Partner"}
    )
    assert person.status_code == 201, person.text
    reused_key = await client.post(path, headers=keyed_headers, json=_night(member, offset=-2))
    assert reused_key.status_code == 409, reused_key.text
    assert reused_key.json() == {"detail": "idempotency key already used for a different request"}
    _assert_declared_error(reused_key, "/families/{family_id}/sleep-entries")

    async with db.SessionLocal() as session:
        entry = await session.get(SleepEntry, uuid.UUID(second.json()["id"]))
        entry.payload_ciphertext = b"broken"
        await session.commit()
    for method, url, kwargs, declared_path in [
        ("GET", path, {}, "/families/{family_id}/sleep-entries"),
        (
            "PATCH",
            f"{path}/{second.json()['id']}",
            {"json": {"journal": "must preserve the unreadable night"}},
            "/families/{family_id}/sleep-entries/{entry_id}",
        ),
    ]:
        response = await client.request(method, url, headers=headers, **kwargs)
        assert response.status_code == 409, response.text
        assert response.json() == {"detail": {"code": "sleep_data_unreadable"}}
        assert response.headers["cache-control"] == "no-store"
        _assert_declared_error(response, declared_path)


async def test_sleep_422_bodies_match_shared_validation_items(client):
    token, family, member = await _ctx(client, "sleep-contract-validation@example.com")
    path, headers = f"/families/{family}/sleep-entries", _auth(token)
    for body, loc, has_ctx in [
        ({}, ["body", "member_id"], False),
        (_night(member, quality=6), ["body", "quality"], True),
        (
            _night(member, stages=[{"stage": "deep", "start": "invalid", "end": "invalid"}]),
            ["body", "stages", 0, "start"],
            True,
        ),
    ]:
        response = await client.post(path, headers=headers, json=body)
        assert response.status_code == 422, response.text
        detail = response.json()["detail"]
        assert detail[0]["loc"] == loc
        assert ("ctx" in detail[0]) == has_ctx
        assert all("input" not in item for item in detail)
        decoded = ValidationErrorResponse.model_validate(response.json())
        assert not isinstance(decoded.detail, str)
        assert all(isinstance(item.loc, list) and item.msg and item.type for item in decoded.detail)
        _assert_declared_error(response, "/families/{family_id}/sleep-entries")

    response = await client.get(path, headers=headers, params={"limit": "invalid"})
    assert response.status_code == 422, response.text
    assert response.json()["detail"][0]["loc"] == ["query", "limit"]
    _assert_declared_error(response, "/families/{family_id}/sleep-entries")

    response = await client.post(path, headers=headers, json=_night(member, duration_min=481))
    assert response.status_code == 422, response.text
    assert response.json() == {"detail": "Time asleep can't be longer than time in bed."}
    _assert_declared_error(response, "/families/{family_id}/sleep-entries")


def test_integration_endpoints_present_in_contract():
    """The seams web + mobile clients integrate through must stay in the contract."""
    paths = _committed_schema()["paths"]
    required_suffixes = [
        "/measurements/batch",  # mobile-companion bulk ingest
        "/measurements/import",  # file import (CSV / platform exports)
        "/health-sources",  # connected-source registry
        "/integrations/libreview",  # server-pulled CGM
        "/food-barcode/{barcode}",  # barcode-scan lookup
    ]
    for suffix in required_suffixes:
        assert any(p.endswith(suffix) for p in paths), f"missing integration endpoint: {suffix}"


def test_integration_schemas_present_and_shaped():
    schemas = _committed_schema()["components"]["schemas"]
    for name in (
        "MeasurementBatch",
        "MeasurementCreate",
        "MeasurementImportResult",
        "HealthSourceCreate",
        "LibreViewConnect",
        "IntegrationOut",
    ):
        assert name in schemas, f"integration DTO missing from contract: {name}"

    # The device-sync envelope keeps its fields (clients build batches against these).
    batch_props = set(schemas["MeasurementBatch"]["properties"])
    assert {"source", "source_id", "measurements"} <= batch_props

    # Connected-source registration shape.
    source_props = set(schemas["HealthSourceCreate"]["properties"])
    assert {"member_id", "kind", "label"} <= source_props

    # LibreView credentials are required, and the region stays charset-restricted
    # (it is interpolated into a request host — an SSRF guard that must not regress).
    llu = schemas["LibreViewConnect"]
    assert {"email", "password"} <= set(llu.get("required", []))
    # region is `str | None`, so OpenAPI nests the charset pattern under anyOf.
    region = llu["properties"]["region"]
    region_variants = region.get("anyOf", [region])
    assert any("pattern" in v for v in region_variants), "region must keep its charset pattern"

    # Credentials must NEVER appear in the integration's response contract.
    integration_out = set(schemas["IntegrationOut"]["properties"])
    assert "password" not in integration_out and "email" not in integration_out
    assert {"sync_state", "sync_error_code", "next_attempt_at", "provider_coverage"}.isdisjoint(
        integration_out
    )
    assert "sidecar" not in schemas["IntegrationAdminOut"]["properties"]
    assert "SidecarStatusOut" not in schemas


def test_file_import_two_phase_contract_present():
    """The preview -> commit -> history seam web, Android and iOS derive their DTOs from.

    ``openapi.json`` is regenerated by ``scripts/export_openapi.py``. If this fails, the spec
    was not regenerated after the import endpoints landed (or was generated from a stale
    container image that does not have the mounted source on ``PYTHONPATH``).
    """
    spec = _committed_schema()
    paths = spec["paths"]
    for suffix in (
        "/measurements/import/preview",
        "/measurements/import/{run_id}/commit",
        "/import-runs",
    ):
        assert any(p.endswith(suffix) for p in paths), f"missing import endpoint: {suffix}"

    schemas = spec["components"]["schemas"]
    for name in (
        "ImportLimits",
        "ImportSeriesSummary",
        "ImportPreviewOut",
        "ImportRunOut",
        "ImportRunListOut",
    ):
        assert name in schemas, f"missing import schema: {name}"

    # The five count names, and ("would be written" is `staged`, never `created`).
    preview = schemas["ImportPreviewOut"]["properties"]
    for field in ("rows", "staged", "duplicates", "skipped", "truncated", "rejected", "limits"):
        assert field in preview, f"ImportPreviewOut lost `{field}`"
    assert "created" not in preview, "ImportPreviewOut must not carry `created`"

    # From the other side: a completed run reports `created`, never `staged`.
    run = schemas["ImportRunOut"]["properties"]
    for field in ("rows", "created", "duplicates", "skipped", "truncated", "rejected_count"):
        assert field in run, f"ImportRunOut lost `{field}`"
    assert "staged" not in run, "ImportRunOut must not carry `staged`"

    # The ceilings travel as ONE nested object on BOTH carriers, never as flat fields.
    assert "limits" in schemas["ImportRunListOut"]["properties"], (
        "ImportRunListOut must carry `limits` so the page can state its ceilings "
        "before any file is chosen"
    )
    for name in ("ImportPreviewOut", "ImportRunListOut"):
        assert "max_upload_mb" not in schemas[name]["properties"], (
            f"{name} must not carry a flat ceiling field — use the nested `limits`"
        )


def test_invitation_inbox_proof_contract():
    """The shipped clients require proof-first starters and a discriminated final result."""
    spec = _committed_schema()
    paths = spec["paths"]
    schemas = spec["components"]["schemas"]
    for path in (
        "/auth/register-and-accept",
        "/auth/register-and-graduate",
        "/invitations/accept/start",
    ):
        responses = paths[path]["post"]["responses"]
        assert "202" in responses, path
        assert not {"200", "201"} & responses.keys(), path
        assert responses["202"]["content"]["application/json"]["schema"] == {
            "$ref": "#/components/schemas/InvitationProofSentOut"
        }
    assert schemas["InvitationProofSentOut"]["properties"]["challenge_id"]["format"] == "uuid"
    assert "has_account" not in schemas["InvitationLookup"]["properties"]
    result = paths["/auth/invitations/verify"]["post"]["responses"]["201"]
    assert {"$ref": "#/components/schemas/InvitationVerifiedOut"} in result["content"][
        "application/json"
    ]["schema"]["anyOf"]
    verified = schemas["InvitationVerifiedOut"]
    assert verified["discriminator"]["propertyName"] == "kind"
    assert set(verified["discriminator"]["mapping"]) == {"accepted", "graduated"}
    assert len(verified["oneOf"]) == 2
    assert "recovery_code" not in schemas["InvitationAcceptedOut"]["properties"]
    assert "recovery_code" in schemas["InvitationGraduatedOut"]["properties"]
    verify = schemas["InvitationVerifyRequest"]
    # The X-Capability-Handle header carries the offer (and a proof handle the
    # challenge and proof); the raw body offer and link proof are retired (410).
    assert verify["required"] == ["password"]
    assert set(verify["properties"]) == {"challenge_id", "code", "password"}
    assert "InvitationAccept" not in schemas
    for path in (
        "/auth/register-and-accept",
        "/auth/register-and-graduate",
        "/auth/invitations/verify",
        "/invitations/accept/start",
    ):
        for response in paths[path]["post"]["responses"].values():
            assert response.get("description"), path
        assert "410" in paths[path]["post"]["responses"], path
    # The retired accept documents the fixed refusal and no success.
    retired = paths["/invitations/accept"]["post"]
    assert "410" in retired["responses"] and retired.get("deprecated") is True
    assert not any(code.startswith("2") for code in retired["responses"])
    assert "requestBody" not in retired


def test_password_writers_advertise_policy_and_safe_validation_errors():
    spec = _live_schema()
    schemas = spec["components"]["schemas"]
    detail = schemas["PasswordPolicyDetail"]["properties"]
    assert set(detail["code"]["enum"]) == {
        "password_too_common",
        "password_contains_context",
        "password_length",
    }
    assert set(detail["field"]["enum"]) == {"password", "new_password"}
    error_union = schemas["PasswordPolicyErrorOut"]["properties"]["detail"]["anyOf"]
    assert {"$ref": "#/components/schemas/PasswordPolicyDetail"} in error_union
    assert any(item.get("type") == "array" for item in error_union)
    assert set(schemas["ValidationIssue"]["properties"]) == {"loc", "msg", "type", "ctx"}
    for route, success in [
        ("register", "201"),
        ("register-and-accept", "202"),
        ("register-and-graduate", "202"),
        ("invitations/verify", "201"),
        ("change-password", "200"),
        ("reset-password", "204"),
        ("recover-account", "204"),
        ("register/verify", "201"),
    ]:
        responses = spec["paths"][f"/auth/{route}"]["post"]["responses"]
        assert success in responses
        assert responses["422"]["content"]["application/json"]["schema"] == {
            "$ref": "#/components/schemas/PasswordPolicyErrorOut"
        }
    assert "202" in spec["paths"]["/auth/register"]["post"]["responses"]
    for model, field in [
        ("RegisterRequest", "password"),
        ("RegisterAndAcceptRequest", "password"),
        ("RegisterAndGraduateRequest", "password"),
        ("ChangePasswordRequest", "new_password"),
        ("ResetPasswordRequest", "new_password"),
        ("RecoverAccountRequest", "new_password"),
    ]:
        prop = schemas[model]["properties"][field]
        assert prop["minLength"] == 12 and prop["maxLength"] == 256


@pytest.mark.parametrize("route", PASSWORD_ROUTES)
def test_password_route_422_includes_existing_nonpassword_alternatives(route):
    spec = _live_schema()
    response = spec["paths"][f"/auth/{route}"]["post"]["responses"]["422"]
    name = response["content"]["application/json"]["schema"]["$ref"].rsplit("/", 1)[-1]
    alternatives = spec["components"]["schemas"][name]["properties"]["detail"]["anyOf"]
    assert {"$ref": "#/components/schemas/PasswordPolicyDetail"} in alternatives
    assert {"$ref": "#/components/schemas/AccountPolicyChangedDetail"} in alternatives
    assert {"type": "string"} in alternatives
    assert {
        "type": "array",
        "items": {"$ref": "#/components/schemas/ValidationIssue"},
    } in alternatives


def _validate_declared_422(path, body):
    # Validate with the Pydantic model that generates this route's advertised schema.
    route = next(
        r
        for router in (auth.router, auth_email.router)
        for r in router.routes
        if isinstance(r, APIRoute) and r.path == path
    )
    model = route.responses[422]["model"]
    advertised = _live_schema()["paths"][path]["post"]["responses"]["422"]
    assert advertised["content"]["application/json"]["schema"] == {
        "$ref": f"#/components/schemas/{model.__name__}"
    }
    return model.model_validate(body)


@pytest.mark.parametrize("verification", [False, True])
@pytest.mark.parametrize("route", ["register", "register-and-accept", "register-and-graduate"])
async def test_stale_signup_policy_response_validates_declared_422(
    client, monkeypatch, route, verification
):
    from app.config import get_settings
    from tests.account_acceptance import valid_acceptance

    monkeypatch.setattr(get_settings(), "email_verification", verification)
    path = f"/auth/{route}"
    acceptance = {**valid_acceptance(), "terms_version": "outdated"}
    body = {
        "email": "contract@fiction.example",
        "password": "velvet kites over seven islands",
        "display_name": "Leonie",
        "family_name": "Records",
        "country": "GB",
        "acceptance": acceptance,
    }
    response = await client.post(path, json=body)
    assert response.status_code == 422, response.text
    assert response.json() == {
        "detail": {
            "code": "account_policy_changed",
            "message": "The account policy has changed. Review it and confirm again.",
        }
    }
    _validate_declared_422(path, response.json())


@pytest.mark.parametrize("name", [None, "", "   "])
async def test_unnamed_invite_response_validates_declared_422(client, name):
    from tests.capability_client import invite_post
    from tests.test_password_screening import prepare_write

    path, body, headers, field = await prepare_write(client, "accept")
    body["display_name"] = name
    body[field] = "velvet kites over seven islands"
    # The offer travels as an opened handle, never as a body token.
    response = await invite_post(client, path, body["token"], body, headers)
    assert response.status_code == 422, response.text
    assert response.json() == {"detail": "a name is required"}
    _validate_declared_422(path, response.json())


@pytest.mark.parametrize("route", PASSWORD_ROUTES)
@pytest.mark.parametrize(
    "detail",
    [
        {
            "code": "password_too_common",
            "field": "password",
            "message": "Choose a less predictable password. Avoid common passwords, your name, your email address and DossierMD.",
        },
        "You must be 18 or older to create an account.",
        [{"loc": ["body", 0, "email"], "msg": "Invalid email", "type": "value_error"}],
    ],
)
def test_password_route_existing_422_details_validate(route, detail):
    _validate_declared_422(f"/auth/{route}", {"detail": detail})


def test_report_workout_seconds_are_additive_and_minutes_remain_integer():
    for spec in (_live_schema(), _committed_schema()):
        workout = spec["components"]["schemas"]["ReportWorkoutItem"]
        assert set(workout["required"]) == {"performed_on", "activity_type"}
        props = workout["properties"]
        assert set(props["duration_minutes"]["anyOf"][i]["type"] for i in range(2)) == {
            "integer",
            "null",
        }
        assert "duration_seconds" in props, "regenerate the locked Python 3.14 contract"
        seconds = props["duration_seconds"]
        assert {item["type"] for item in seconds["anyOf"]} == {"number", "null"}
        assert seconds["description"]
        assert props["performed_on"]["type"] == "string"
        assert props["performed_on"]["format"] == "date"
        assert props["activity_type"]["type"] == "string"
        assert {item["type"] for item in props["title"]["anyOf"]} == {"string", "null"}
        assert {item["type"] for item in props["distance_km"]["anyOf"]} == {"number", "null"}
        assert props["exercises"]["type"] == "array"


def test_audit_routes_declare_models_and_descriptions_without_changing_wire_fields():
    from app.api import admin, audit

    committed = _committed_schema()["components"]["schemas"]["AuditEntryOut"]
    live = _live_schema()["components"]["schemas"]["AuditEntryOut"]
    assert live["properties"] == committed["properties"]
    assert live["required"] == committed["required"]
    for router in (admin.router, audit.router):
        route = next(
            r for r in router.routes if isinstance(r, APIRoute) and r.path.endswith("/audit")
        )
        for status, declared in route.responses.items():
            assert declared.get("description") and declared.get("model"), status
        assert {200, 401, 403, 422} <= set(route.responses)


def test_audit_recent_changes_is_optional_and_preserves_the_response_contract():
    for spec in (_live_schema(), _committed_schema()):
        route = spec["paths"]["/families/{family_id}/audit"]["get"]
        view = next(param for param in route["parameters"] if param["name"] == "view")
        assert view["in"] == "query" and view["required"] is False
        assert view["schema"]["enum"] == ["all", "recent_changes"]
        assert view["schema"]["default"] == "all"
        response = route["responses"]["200"]["content"]["application/json"]["schema"]
        assert response["type"] == "array"
        assert response["items"] == {"$ref": "#/components/schemas/AuditEntryOut"}


def test_family_audit_401_contract_accepts_string_and_session_refusal():
    from pydantic import TypeAdapter

    from app.api.audit import router
    from app.deps import session_refused

    route = next(r for r in router.routes if isinstance(r, APIRoute))
    adapter = TypeAdapter(route.responses[401]["model"])
    for detail in (
        "missing bearer token",
        session_refused("invalid", "invalid token").detail,
        session_refused("device_revoked", "session expired, please sign in again").detail,
    ):
        assert adapter.validate_python({"detail": detail}).model_dump() == {"detail": detail}
    spec = _live_schema()
    response = spec["paths"]["/families/{family_id}/audit"]["get"]["responses"]["401"]
    assert response["description"]
    assert len(response["content"]["application/json"]["schema"]["anyOf"]) == 2


@pytest.mark.parametrize(
    "reason", [None, "Action recorded.", "Legacy audit detail removed.", "2 key unwraps"]
)
def test_audit_entry_preserves_old_installed_client_shape(reason):
    import datetime as dt
    import uuid

    from app.schemas import AuditEntryOut

    row = AuditEntryOut(
        id=uuid.UUID(int=1),
        created_at=dt.datetime(2026, 10, 18, 12, tzinfo=dt.UTC),
        actor_type="user",
        actor_label="Alex",
        action="record_update",
        resource=None,
        reason=reason,
    )
    payload = row.model_dump(mode="json")
    assert set(payload) == {
        "id",
        "created_at",
        "actor_type",
        "actor_label",
        "action",
        "resource",
        "reason",
    }
    assert payload["reason"] == reason and payload["resource"] is None
    assert payload["actor_label"] == "Alex" and payload["action"] == "record_update"


def test_audit_retention_response_descriptions_are_explicit():
    from app.api.admin import router

    found = {}
    for route in router.routes:
        if isinstance(route, APIRoute) and route.path in (
            "/admin/audit-retention",
            "/admin/audit-retention/prune",
        ):
            for description in route.responses.values():
                assert description["description"]
            for method in route.methods:
                found[method, route.path] = route.response_description
                if method in ("PUT", "POST"):
                    assert (
                        route.responses[403]["description"] == "Verified operator step-up required"
                    )
    assert found == {
        ("GET", "/admin/audit-retention"): "Effective audit retention windows",
        ("PUT", "/admin/audit-retention"): "Effective audit retention windows",
        ("POST", "/admin/audit-retention/prune"): "Audit prune result",
    }


def test_emergency_contact_contract_is_additive_and_documents_semantic_422():
    from app.api.care_team import router

    schemas = _live_schema()["components"]["schemas"]
    for name in ("CareProviderCreate", "CareProviderUpdate", "CareProviderOut"):
        props = schemas[name]["properties"]
        assert set(props["roles"]["items"]["enum"]) == {"care_provider", "emergency_contact"}
        assert props["roles"]["type"] == "array"
        assert "contact_relationship" in props
        if name != "CareProviderOut":
            assert props["contact_relationship"]["anyOf"][0]["maxLength"] == 100
    assert "roles" not in schemas["CareProviderCreate"].get("required", [])
    for route in router.routes:
        if isinstance(route, APIRoute) and route.methods & {"POST", "PATCH"}:
            assert route.responses[422]["description"]
            model = route.responses[422]["model"]
            assert model.model_validate(
                {
                    "detail": {
                        "code": "invalid_emergency_contact",
                        "message": "Choose a person and enter a name and phone number for an emergency contact.",
                    }
                }
            )
            assert model.model_validate({"detail": "a name is required"})
            assert model.model_validate(
                {"detail": [{"loc": ["body", "roles"], "msg": "invalid", "type": "value_error"}]}
            )
            assert route.responses[404]["description"]


def test_browser_flow_contracts_keep_flat_fields_and_transport_discrimination():
    spec = app.openapi()
    schemas = spec["components"]["schemas"]
    for name in (
        "BrowserContextRead",
        "BrowserContextBegin",
        "BrowserContextOut",
        "BrowserLogoutRequest",
        "BrowserLegacyExchangeRequest",
        "SessionErrorOut",
    ):
        assert schemas[name]["additionalProperties"] is False
        assert all(field.get("description") for field in schemas[name]["properties"].values())
    for name in (
        "BrowserRegisterResponse",
        "BrowserInvitationGraduatedOut",
        "BrowserSignupLinkOut",
    ):
        assert {"recovery_code", "recovery_message", "access_token", "session_id"} <= schemas[name][
            "properties"
        ].keys()
        assert "refresh_token" not in schemas[name]["properties"]
    assert "refresh_token" not in schemas["TwofaChallengeOut"]["properties"]
    assert "access_token" not in schemas["EmailNonIssuingOut"]["properties"]
    for path in (
        "/auth/browser-context",
        "/admin/auth/browser-context",
        "/auth/refresh",
        "/admin/auth/refresh",
        "/auth/logout",
        "/admin/auth/logout",
        "/auth/legacy-exchange",
    ):
        for status, response in spec["paths"][path]["post"]["responses"].items():
            assert response.get("description"), (path, status)
            if status not in ("204",):
                assert response.get("content", {}).get("application/json", {}).get("schema"), (
                    path,
                    status,
                )
            if status == "422":
                assert response["description"] == "Request validation failed."


@pytest.mark.parametrize(
    "route", ["register-and-accept", "register-and-graduate", "reset-password", "recover-account"]
)
async def test_browser_password_validation_matches_the_declared_422(client, route):
    path = f"/auth/{route}"
    response = await client.post(path, json={}, headers={"X-Session-Transport": "browser"})
    assert response.status_code == 422
    assert response.json() == {
        "detail": {
            "code": "invalid_request",
            "message": "The sign-in request could not be accepted.",
        }
    }
    _validate_declared_422(path, response.json())


def test_regimen_duplicate_review_contract_and_request_only_fields():
    spec = _live_schema()
    schemas = spec["components"]["schemas"]
    for name in ("SupplementCreate", "SupplementUpdate"):
        props = schemas[name]["properties"]
        assert props["confirm_duplicate"]["default"] is False
        assert props["review_version"]["anyOf"][0]["maxLength"] == 4096
    assert "confirm_duplicate" not in schemas["SupplementOut"]["properties"]
    for path, method in (
        ("/families/{family_id}/supplements", "post"),
        ("/families/{family_id}/supplements/{supplement_id}", "patch"),
    ):
        response = spec["paths"][path][method]["responses"]["409"]
        assert response["description"] == "Regimen requires review or intent changed"
        assert response["content"]["application/json"]["schema"]["$ref"].endswith(
            "/RegimenConflictResponse"
        )
    variants = schemas["RegimenConflictResponse"]["properties"]["detail"]["anyOf"]
    for name in ("RegimenDuplicateReviewDetail", "RegimenIntentChangedDetail"):
        assert {"$ref": f"#/components/schemas/{name}"} in variants


def test_intake_regimen_refusal_contract_preserves_processed_and_validation():
    spec = _live_schema()
    schemas = spec["components"]["schemas"]
    for path in (
        "/families/{family_id}/members/{member_id}/intake-submissions",
        "/families/{family_id}/intake-submissions/{submission_id}/apply",
    ):
        responses = spec["paths"][path]["post"]["responses"]
        apply = path.endswith("/apply")
        validation = (
            # Apply also refuses an unappliable saved questionnaire.
            (
                "422",
                "IntakeApplyValidationResponse",
                responses["422"]["description"],
            )
            if apply
            else (
                "422",
                "IntakeRegimenValidationResponse",
                "Invalid intake medication dose or request",
            )
        )
        for status, model, description in (
            (
                "409",
                "IntakeRegimenConflictResponse",
                "Intake medication requires review or submission already processed",
            ),
            validation,
        ):
            assert responses[status]["description"] == description
            assert responses[status]["content"]["application/json"]["schema"]["$ref"].endswith(
                "/" + model
            )
    assert {"type": "string"} in schemas["IntakeRegimenConflictResponse"]["properties"]["detail"][
        "anyOf"
    ]
    assert {"$ref": "#/components/schemas/RegimenDoseInvalidDetail"} in schemas[
        "IntakeRegimenValidationResponse"
    ]["properties"]["detail"]["anyOf"]
    apply_detail = schemas["IntakeApplyValidationResponse"]["properties"]["detail"]["anyOf"]
    assert {"$ref": "#/components/schemas/RegimenDoseInvalidDetail"} in apply_detail
    assert {"$ref": "#/components/schemas/IntakeAdmissionDetail"} in apply_detail


@pytest.mark.parametrize("suffix", ["apply", "apply-batch"])
def test_voice_apply_declares_typed_duplicate_review(suffix):
    spec = _live_schema()
    response = spec["paths"][f"/families/{{family_id}}/voice-intent/{suffix}"]["post"]["responses"][
        "409"
    ]
    assert response["description"] == "Regimen requires duplicate review"
    assert response["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/RegimenConflictResponse"
    }
    variants = spec["components"]["schemas"]["RegimenConflictResponse"]["properties"]["detail"][
        "anyOf"
    ]
    assert {"$ref": "#/components/schemas/RegimenDuplicateReviewDetail"} in variants


def test_device_history_and_recovery_contract_is_additive():
    schemas = _committed_schema()["components"]["schemas"]
    assert {"os_name", "browser_name"} <= schemas["DeviceOut"]["properties"].keys()
    assert {"recovery_acknowledged", "recovery_codes_remaining"} <= set(
        schemas["TwoFAStatus"]["required"]
    )
    assert set(schemas["TwoFAStatus"]["properties"]) == {
        "enabled",
        "recovery_acknowledged",
        "recovery_codes_remaining",
    }
    assert "recovery_generation" in schemas["TwoFAEnableResponse"]["required"]
    request = schemas["TwoFARecoveryAcknowledgeRequest"]
    assert set(request["required"]) == {"recovery_generation", "saved"}
    assert request["properties"]["saved"]["const"] is True
    responses = _committed_schema()["paths"]["/auth/2fa/recovery/acknowledge"]["post"]["responses"]
    assert {"204", "409", "422", "429", "503"} <= responses.keys()
    assert "content" not in responses["204"]
    assert responses["409"]["content"]["application/json"]["schema"]["$ref"].endswith(
        "/RecoveryCodesReplacedError"
    )
    assert responses["422"]["content"]["application/json"]["schema"]["$ref"].endswith(
        "/HTTPValidationError"
    )


def test_previous_client_request_and_response_shapes_keep_working():
    from uuid import UUID

    from pydantic import BaseModel

    from app.schemas import TwoFACodeRequest, TwoFAEnableRequest, TwoFAEnableResponse, TwoFAStatus

    class PreviousEnableReader(BaseModel):
        recovery_codes: list[str]

    class PreviousStatusReader(BaseModel):
        enabled: bool

    assert TwoFAEnableRequest(code="123456", current_password="legacy-password").code == "123456"
    assert TwoFACodeRequest(code="123456").code == "123456"
    response = TwoFAEnableResponse(
        recovery_codes=["synthetic-code"],
        recovery_generation=UUID("00000000-0000-4000-8000-000000000001"),
    )
    assert PreviousEnableReader.model_validate_json(response.model_dump_json()).recovery_codes == [
        "synthetic-code"
    ]
    status = TwoFAStatus(enabled=True, recovery_acknowledged=False, recovery_codes_remaining=10)
    assert PreviousStatusReader.model_validate_json(status.model_dump_json()).enabled is True


def test_claim_permission_and_unconditional_closure_contract():
    spec = _committed_schema()
    paths, schemas = spec["paths"], spec["components"]["schemas"]
    prefix = "/families/{family_id}/members/{member_id}"
    grants = paths[prefix + "/claim-grants"]
    assert grants["post"]["responses"]["201"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/ClaimGrantOut"
    }
    assert set(schemas["ClaimGrantOut"]["required"]) == {"id", "token", "expires_at"}
    assert "204" in grants["delete"]["responses"]
    claim = paths[prefix + "/claim-self"]["post"]
    assert not claim["requestBody"].get("required", False)
    assert schemas["ClaimSelfRequest"]["properties"]["grant_token"]["anyOf"][0]["maxLength"] == 128
    password = schemas["CloseAccountRequest"]["properties"]["password"]
    assert any(v.get("type") == "null" for v in password["anyOf"])
    assert "every" in password["description"].lower()
    for operation in (
        grants["post"],
        grants["delete"],
        claim,
        paths["/auth/close-account"]["post"],
    ):
        for response in operation["responses"].values():
            assert response.get("description")


def test_import_issue_contract_is_additive_and_commit_remains_bodyless():
    for spec in (_live_schema(), _committed_schema()):
        schemas = spec["components"]["schemas"]
        assert set(schemas["ImportIssue"]["properties"]) == {
            "row",
            "column",
            "code",
            "value",
            "message",
        }
        for name in ("ImportPreviewOut", "MeasurementImportResult"):
            assert "issues" not in schemas[name].get("required", [])
            alternatives = schemas[name]["properties"]["issues"]["anyOf"]
            assert {"type": "null"} in alternatives
            assert next(a for a in alternatives if a["type"] == "array")["maxItems"] == 25
        for name in ("min_value2", "max_value2", "value2_count"):
            summary = schemas["ImportSeriesSummary"]
            assert name in summary["properties"] and name not in summary["required"]
        commit = spec["paths"]["/families/{family_id}/measurements/import/{run_id}/commit"]["post"]
        assert "requestBody" not in commit
        for path in (
            "/families/{family_id}/measurements/import",
            "/families/{family_id}/measurements/import/preview",
        ):
            assert "201" in spec["paths"][path]["post"]["responses"]


F = "/families/{family_id}"
CONTRACT_CASES = [
    ("post", F + "/measurements", "201", "MeasurementOut", "Q"),
    ("post", F + "/doses", "201", "DoseLogOut", "Q"),
    ("post", F + "/sleep-entries", "201", "SleepEntryOut", "Q"),
    ("post", F + "/supplements/{supplement_id}/log", "201", "SupplementIntakeOut", "Q"),
    ("post", F + "/workout-sessions", "201", "WorkoutSessionOut", "Q"),
    ("post", F + "/food-entries", "201", "FoodEntryOut", "Q"),
    ("post", F + "/meal-presets/{preset_id}/log", "201", "FoodEntryOut", "Q"),
    ("post", F + "/daily-checkins", "201", "DailyCheckinOut", "Q"),
    ("post", F + "/stand-tests", "201", "StandTestOut", "Q"),
    ("post", F + "/episodes", "201", "EpisodeOut", "Q"),
    ("post", F + "/newborn-logs", "201", "NewbornLogOut", "Q"),
    ("post", F + "/pregnancy-logs", "201", "PregnancyLogOut", "Q"),
    ("post", F + "/intimacy-log", "201", "CycleLogOut", "Q"),
    ("post", F + "/cycle-logs", "201", "CycleLogOut", "Q"),
    ("put", F + "/journal-entries", "200", "JournalEntryOut", "Q"),
    ("post", F + "/members", "201", "FamilyMemberOut", "F"),
    ("post", F + "/relationships", "201", "RelationshipOut", "F"),
    ("post", F + "/records", "201", "RecordOut", "F"),
    ("post", F + "/supplements", "201", "SupplementOut", "F"),
    ("post", F + "/supplements/{supplement_id}/stock", "200", "SupplementOut", "F"),
    ("post", F + "/events", "201", "EventOut", "F"),
    ("post", F + "/events/{event_id}/complete", "200", "EventOut", "F"),
    ("post", F + "/events/{event_id}/resolve", "200", "EventOut", "F"),
    ("post", F + "/treatment-cycles", "201", "TreatmentCycleOut", "F"),
    ("post", F + "/assessments", "201", "AssessmentOut", "F"),
    ("post", F + "/lab-panels", "201", "LabPanelOut", "F"),
    ("post", F + "/immunizations", "201", "ImmunizationOut", "F"),
    ("post", F + "/documents", "201", "DocumentOut[]", "F"),
    ("post", F + "/members/{member_id}/hubs", "201", "HubOut", "F"),
    ("post", F + "/members/{member_id}/intake-submissions", "201", "IntakeSubmissionOut", "F"),
    ("post", F + "/voice-intent/apply", "200", "VoiceApplyOut", "F"),
    ("post", F + "/voice-intent/apply-batch", "200", "VoiceApplyBatchOut", "F"),
    ("post", "/units/{family_id}/invitations", "201", "InvitationOut", "F"),
    ("post", F + "/report-schedules", "201", "ReportScheduleCreated", "F"),
    ("post", F + "/food-entries/batch", "201", "FoodEntryOut[]", "B"),
    ("post", F + "/care-providers", "201", "CareProviderOut", "F"),
    ("post", F + "/insurance-policies", "201", "InsurancePolicyOut", "F"),
    ("post", F + "/insurance-claims", "201", "InsuranceClaimOut", "F"),
    ("post", F + "/medical-expenses", "201", "MedicalExpenseOut", "F"),
    ("post", F + "/genetic-variants", "201", "GeneticVariantOut", "F"),
    ("post", F + "/pregnancies", "201", "PregnancyOut", "F"),
    ("post", F + "/measurement-annotations", "201", "MeasurementAnnotationOut", "F"),
    ("post", F + "/food-catalog", "201", "FoodCatalogItemOut", "F"),
    ("post", F + "/meal-presets", "201", "MealPresetOut", "F"),
    ("post", F + "/exercise-catalog", "201", "ExerciseCatalogItemOut", "F"),
    ("post", F + "/workout-routines", "201", "RoutineOut", "F"),
    ("post", "/connections/{connection_id}/copy-routine", "201", "RoutineOut", "F"),
    ("post", F + "/workout-plans", "201", "WorkoutPlanOut", "F"),
    ("post", F + "/supplement-catalog", "201", "SupplementCatalogItemOut", "F"),
    ("post", F + "/report-templates", "201", "ReportTemplateOut", "F"),
    ("post", F + "/collections", "201", "CollectionDetailOut", "F"),
    ("post", F + "/meal-photos", "201", "MealPhotoOut", "F"),
    ("post", F + "/workout-sessions/import", "201", "WorkoutSessionOut", "F"),
    ("post", "/capabilities/intake/submit", "200", "IntakePublicSubmitResult", "C"),
]


def response_shape(name):
    if name.endswith("[]"):
        return {"type": "array", "items": response_shape(name[:-2])}
    return {"$ref": f"#/components/schemas/{name}"}


def without_title(schema):
    # FastAPI adds an annotation-only `title` to generated array/union schemas; type, items
    # and refs are still compared exactly.
    if isinstance(schema, dict):
        return {k: without_title(v) for k, v in schema.items() if k != "title"}
    if isinstance(schema, list):
        return [without_title(v) for v in schema]
    return schema


@pytest.mark.parametrize(
    ("method", "path", "code", "model", "mode"),
    [
        pytest.param(*case, marks=full_form_write_adoption)
        if (case[0].upper(), case[1]) in DEFERRED_FORM_WRITE_OPERATIONS
        else case
        for case in CONTRACT_CASES
    ],
)
def test_every_adopted_operation_declares_key_and_real_responses(method, path, code, model, mode):
    for spec in (_live_schema(), _committed_schema()):
        operation = spec["paths"][path][method]
        parameters = [*spec["paths"][path].get("parameters", []), *operation.get("parameters", [])]
        headers = [
            p
            for p in parameters
            if p.get("in") == "header" and p["name"].lower() == "idempotency-key"
        ]
        assert len(headers) == 1, (method, path)
        assert headers[0].get("required", False) is False
        assert headers[0].get("description")
        response = operation["responses"][code]
        assert response["description"]
        actual = without_title(response["content"]["application/json"]["schema"])
        if mode == "Q":
            assert actual.get("anyOf") == [
                response_shape(model),
                response_shape(
                    "MeasurementCreateReplayOut"
                    if model == "MeasurementOut"
                    else "IdempotentReplayOut"
                ),
            ]
        else:
            assert actual == response_shape(model)
        if mode == "B":
            replay = operation["responses"]["200"]
            assert replay["description"]
            assert without_title(replay["content"]["application/json"]["schema"]) == response_shape(
                "FoodEntryBatchReplayOut"
            )
        if mode == "C":
            assert not operation.get("security")  # no session/PAT requirement
            props = spec["components"]["schemas"][model]["properties"]
            assert set(props) == {"ok"}  # no submission/subject IDs, answers or replay flag


@pytest.mark.parametrize(
    ("method", "path", "code", "model", "mode"), [c for c in CONTRACT_CASES if c[4] == "Q"]
)
def test_queue_marker_validates_declared_success(method, path, code, model, mode):
    from importlib import import_module

    from pydantic import TypeAdapter, ValidationError

    modules = (
        "measurement",
        "sleep",
        "supplement",
        "exercise",
        "nutrition",
        "triggers",
        "episodes",
        "newborn",
        "pregnancy",
        "cycle",
        "journal",
    )
    routes = [r for name in modules for r in import_module(f"app.api.{name}").router.routes]
    route = next(
        r
        for r in routes
        if isinstance(r, APIRoute) and r.path == path and method.upper() in r.methods
    )
    adapter = TypeAdapter(route.response_model)
    marker = {"id": "b19f4184-e96f-4646-9841-27ccf08168b1", "idempotent_replay": True}
    assert adapter.validate_python(marker).model_dump(mode="json") == marker
    for bad in (
        {"idempotent_replay": True},
        {**marker, "id": ""},
        {"id": marker["id"]},
        {**marker, "idempotent_replay": False},
        {**marker, "answers": {}},
    ):
        with pytest.raises(ValidationError):
            adapter.validate_python(bad)


def test_contract_fixture_matches_adopted_manifest():
    manifest = form_write_manifest()
    assert {(method.upper(), path) for method, path, *_ in CONTRACT_CASES} == {
        (op["method"], op["path"])
        for op in manifest["operations"]
        if op["platform"] == "backend" and op["mode"] in ("form", "queue", "batch")
    }
