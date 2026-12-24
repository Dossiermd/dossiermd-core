"""Contract tests for the hubs schemas.

These pin the WIRE shape the three clients depend on: flat tile objects, object windows,
strict per-kind validation. No DB, no app — pure Pydantic.
"""

from __future__ import annotations

import subprocess
import sys
import uuid

import pytest
from pydantic import TypeAdapter, ValidationError

from app.main import app as _app
from app.schemas.hubs import (
    MAX_TILES,
    HubDataRequest,
    HubPayload,
    HubShareOut,
    HubUpdate,
    HubWindow,
    MoodPoint,
    SeriesRef,
    Tile,
    TileResult,
)
from tests.account_acceptance import valid_acceptance
from tests.report_review_cases import enforced_mode  # noqa: F401 — a fixture

_TILE = TypeAdapter(Tile)


def _stat(tile_id: str = "t1") -> dict:
    return {
        "id": tile_id,
        "kind": "stat",
        "ref": {"domain": "measurement", "key": "weight", "field": "value"},
        "stat": "latest",
    }


def test_minimal_tiles_validate_with_nulls_omitted():
    # Gson/Codable omit nulls: only kind + required fields present.
    assert _TILE.validate_python(_stat()).width == "half"
    assert _TILE.validate_python({"id": "n", "kind": "note", "text": "hi"}).height == "short"
    assert _TILE.validate_python({"id": "g", "kind": "glucose"}).kind == "glucose"
    overlay = _TILE.validate_python(
        {
            "id": "o",
            "kind": "overlay",
            "series": [{"ref": {"domain": "measurement", "key": "blood_glucose"}}],
        }
    )
    assert overlay.series[0].axis == "left"


def test_foreign_field_on_a_tile_is_rejected():
    bad = _stat() | {"x": {"domain": "measurement", "key": "weight"}}
    with pytest.raises(ValidationError):
        _TILE.validate_python(bad)


def test_unknown_kind_is_rejected():
    with pytest.raises(ValidationError):
        _TILE.validate_python({"id": "z", "kind": "pie"})


def test_series_ref_field_must_match_domain():
    SeriesRef(domain="sleep", key="night", field="duration")
    with pytest.raises(ValidationError):
        SeriesRef(domain="sleep", key="night", field="value2")
    with pytest.raises(ValidationError):
        SeriesRef(domain="measurement", key="")


def test_window_is_preset_xor_range():
    HubWindow(preset="90d")
    HubWindow(start="2026-01-01", end="2026-02-01")
    with pytest.raises(ValidationError):
        HubWindow()
    with pytest.raises(ValidationError):
        HubWindow(preset="90d", start="2026-01-01", end="2026-02-01")
    with pytest.raises(ValidationError):
        HubWindow(start="2026-02-01", end="2026-01-01")


def test_overlay_and_compare_series_are_capped_at_four():
    ref = {"domain": "measurement", "key": "weight"}
    with pytest.raises(ValidationError):
        _TILE.validate_python({"id": "o", "kind": "overlay", "series": [{"ref": ref}] * 5})
    with pytest.raises(ValidationError):
        _TILE.validate_python({"id": "c", "kind": "compare", "refs": [ref] * 5, "stat": "mean"})


def test_correlation_axes_must_differ():
    ref = {"domain": "measurement", "key": "weight"}
    with pytest.raises(ValidationError):
        _TILE.validate_python({"id": "c", "kind": "correlation", "x": ref, "y": ref})


def test_compare_mode_requires_its_fields():
    ref = {"domain": "measurement", "key": "weight"}
    base = {"id": "c", "kind": "compare", "refs": [ref], "stat": "mean"}
    _TILE.validate_python(base)  # previous_period default
    with pytest.raises(ValidationError):
        _TILE.validate_python(base | {"mode": "custom"})
    with pytest.raises(ValidationError):
        _TILE.validate_python(base | {"mode": "regimen_change", "days": 30})
    _TILE.validate_python(
        base
        | {
            "mode": "regimen_change",
            "supplement_id": str(uuid.uuid4()),
            "edge": "start",
            "days": 30,
        }
    )


def test_note_text_is_capped():
    with pytest.raises(ValidationError):
        _TILE.validate_python({"id": "n", "kind": "note", "text": "x" * 2001})


def test_payload_rejects_duplicate_ids_and_too_many_tiles():
    with pytest.raises(ValidationError):
        HubPayload(title="T", tiles=[_stat("a"), _stat("a")])
    with pytest.raises(ValidationError):
        HubPayload(title="T", tiles=[_stat(f"t{i}") for i in range(MAX_TILES + 1)])
    ok = HubPayload(title="T", tiles=[_stat("a"), _stat("b")])
    assert ok.default_window.preset == "90d"


def test_data_request_is_hub_id_xor_tiles():
    HubDataRequest(hub_id="r:" + str(uuid.uuid4()) + ":0")
    HubDataRequest(tiles=[_stat()])
    with pytest.raises(ValidationError):
        HubDataRequest()
    with pytest.raises(ValidationError):
        HubDataRequest(hub_id="x", tiles=[_stat()])


_EXPECTED_PATHS = {
    ("get", "/families/{family_id}/hub-templates"),
    ("get", "/families/{family_id}/members/{member_id}/hubs"),
    ("post", "/families/{family_id}/members/{member_id}/hubs"),
    ("get", "/families/{family_id}/hubs/{hub_id}"),
    ("put", "/families/{family_id}/hubs/{hub_id}"),
    ("delete", "/families/{family_id}/hubs/{hub_id}"),
    ("post", "/families/{family_id}/hubs/{hub_id}/hide"),
    ("post", "/families/{family_id}/hubs/{hub_id}/unhide"),
    ("get", "/families/{family_id}/members/{member_id}/hub-series"),
    ("post", "/families/{family_id}/members/{member_id}/hub-data"),
    ("get", "/families/{family_id}/hubs/{hub_id}/share-preview"),
}


def test_every_hub_route_is_in_the_openapi_contract():
    spec = _app.openapi()
    present = {(m, p) for p, ops in spec["paths"].items() for m in ops}
    assert _EXPECTED_PATHS <= present


def test_report_contract_carries_the_hub_fields():
    schemas = _app.openapi()["components"]["schemas"]
    assert "hub_ref" in schemas["ReportShareCreate"]["properties"]
    assert "hub_ref" in schemas["ReportShareLinkOut"]["properties"]
    assert "hub" in schemas["ReportOut"]["properties"]
    for name in ("HubOut", "HubDataOut", "TileResult", "HubSharePreviewOut", "HubSeriesOut"):
        assert name in schemas
    # A clinician must never learn that a private item was left out.
    assert "dropped" not in schemas["HubShareOut"]["properties"]
    assert "egress" in schemas["HubDataRequest"]["properties"]


def test_schemas_import_without_initialising_api_routes():
    # A schema consumer must work in a fresh process, before app.main imports the router.
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from app.schemas.hubs import HubWindow; "
            "assert HubWindow(preset='90d').preset == '90d'",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_update_conflict_contract_wraps_current_hub_in_detail():
    spec = _app.openapi()
    response = spec["paths"]["/families/{family_id}/hubs/{hub_id}"]["put"]["responses"]["409"]
    ref = response["content"]["application/json"]["schema"]["$ref"].split("/")[-1]
    schemas = spec["components"]["schemas"]
    conflict_ref = schemas[ref]["properties"]["detail"]["$ref"].split("/")[-1]
    assert conflict_ref == "HubVersionConflict"
    assert schemas[conflict_ref]["properties"]["code"]["const"] == "hub_version_conflict"
    assert schemas[conflict_ref]["properties"]["current"]["$ref"] == "#/components/schemas/HubOut"


@pytest.mark.parametrize(
    ("kind", "config"),
    [
        ("stat", {"ref": {"domain": "measurement", "key": "weight"}}),
        ("chart", {"ref": {"domain": "measurement", "key": "weight"}}),
        ("adherence", {}),
        ("lab_trend", {"analyte": "hba1c"}),
        ("sleep", {}),
        ("mood", {}),
        ("appointments", {}),
        ("note", {}),
        ("overlay", {"series": [{"ref": {"domain": "measurement", "key": "weight"}}]}),
        (
            "correlation",
            {"x": {"domain": "sleep", "key": "night"}, "y": {"domain": "mood", "key": "journal"}},
        ),
        ("compare", {"refs": [{"domain": "measurement", "key": "weight"}]}),
        ("glucose", {}),
        ("insulin", {}),
        ("carbs", {}),
        ("triggers", {"pack": "migraine"}),
        ("stand_test", {}),
        ("episodes", {}),
        ("assessment", {"questionnaire_key": "phq9"}),
        ("documents", {}),
        ("screening", {}),
        ("medications", {}),
    ],
)
def test_each_kind_round_trips_with_only_its_own_fields(kind, config):
    tile = _TILE.validate_python({"id": "t1", "kind": kind, **config})
    encoded = tile.model_dump(mode="json", exclude_none=True)
    assert _TILE.validate_python(encoded) == tile
    assert encoded["width"] == "half"
    assert encoded["height"] == "short"
    with pytest.raises(ValidationError):
        _TILE.validate_python(encoded | {"unknown_field": True})


def test_update_and_draft_reject_duplicate_tile_ids():
    with pytest.raises(ValidationError, match="duplicate tile ids"):
        HubUpdate(version=0, title="T", default_window={"preset": "90d"}, tiles=[_stat(), _stat()])
    with pytest.raises(ValidationError, match="duplicate tile ids"):
        HubDataRequest(tiles=[_stat(), _stat()])


def test_notes_and_appointment_windows_accept_limits_and_reject_overflow():
    _TILE.validate_python({"id": "n", "kind": "note", "text": "x" * 2000})
    _TILE.validate_python({"id": "a", "kind": "appointments", "days_ahead": 90})
    for days in (0, 91):
        with pytest.raises(ValidationError):
            _TILE.validate_python({"id": "a", "kind": "appointments", "days_ahead": days})


def test_privacy_and_amendment_fields_are_frozen():
    schemas = _app.openapi()["components"]["schemas"]
    assert "title" in schemas["HubTemplateOut"]["required"]
    assert "template_key" in schemas["HubSummaryOut"]["properties"]
    assert "label" in schemas["StatData"]["properties"]
    for name in ("SeriesData", "CompareData"):
        assert schemas[name]["properties"]["omitted"]["items"]["$ref"] == (
            "#/components/schemas/OmittedSeries"
        )
    assert "no_reference_band" in schemas["TileResult"]["properties"]["reason"]["anyOf"][0]["enum"]
    assert HubDataRequest(tiles=[]).egress is False
    assert HubDataRequest(tiles=[], egress=True).egress is True
    with pytest.raises(ValidationError):
        MoodPoint(entry_date="2026-09-28", text="private journal text")
    with pytest.raises(ValidationError):
        HubShareOut(title="T", tiles=[], dropped=[])
    result = TileResult(
        tile_id="g",
        kind="glucose",
        status="client",
        window={"start": "2026-09-01T00:00:00Z", "end": "2026-09-28T00:00:00Z"},
    )
    assert result.series is None


@pytest.mark.usefixtures("enforced_mode", "hub_copies")  # A mint binds the validated session
async def test_hub_report_link_cannot_fall_back_to_a_profile_report(client):
    # Accepting hub_ref while ignoring it would share the whole profile for sections=[].
    registered = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": "hub-contract@example.com",
            "password": "correct horse battery staple",
            "display_name": "Hub owner",
            "family_name": "Hub unit",
            "country": "GB",
        },
    )
    assert registered.status_code == 201, registered.text
    headers = {"Authorization": f"Bearer {registered.json()['access_token']}"}
    me = (await client.get("/me", headers=headers)).json()
    family_id = me["units"][0]["id"]
    member_id = (await client.get(f"/families/{family_id}/members", headers=headers)).json()[0][
        "id"
    ]
    links = f"/families/{family_id}/members/{member_id}/report-links"
    response = await client.post(
        links, headers=headers, json={"hub_ref": str(uuid.uuid4()), "sections": []}
    )
    assert response.status_code == 404, response.text
    assert (await client.get(links, headers=headers)).json() == []
