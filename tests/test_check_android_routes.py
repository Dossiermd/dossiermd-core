"""The Android endpoint guard (`scripts/check_android_routes.py`)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts import check_android_routes

_SPEC = {
    "/families/{family_id}/members": {"get": {}, "post": {}},
    "/families/{family_id}/members/{member_id}": {"delete": {}},
}


def _check(tmp_path: Path, kotlin: str, full: dict[str, object] | None = None) -> int:
    service = tmp_path / "ApiService.kt"
    service.write_text(kotlin)
    spec = tmp_path / "openapi.json"
    spec.write_text(json.dumps({"paths": _SPEC}))
    full_spec = None
    if full is not None:
        full_spec = tmp_path / "full.json"
        full_spec.write_text(json.dumps({"paths": full}))
    return check_android_routes.main(service, spec, full_spec)


def test_the_current_tree_passes() -> None:
    assert check_android_routes.main() == 0


@pytest.mark.parametrize(
    "annotation",
    [
        '@GET("families/{fid}/members")',
        '@GET("/families/{fid}/members?limit=1")',
        '@HTTP(method = "DELETE", path = "families/{f}/members/{m}", hasBody = true)',
        '@POST(value = "families/{fid}/members")',
    ],
)
def test_a_contract_route_passes_whatever_its_parameters_are_called(
    tmp_path: Path, annotation: str
) -> None:
    assert _check(tmp_path, annotation) == 0


@pytest.mark.parametrize(
    ("annotation", "named"),
    [
        ('@GET("families/{fid}/people")', "GET /families/{}/people"),
        ('@PUT("families/{fid}/members")', "PUT /families/{}/members"),
        (
            '@HTTP(method = "PATCH", path = "families/{f}/members/{m}")',
            "PATCH /families/{}/members/{}",
        ),
    ],
)
def test_a_renamed_path_or_method_fails_by_name(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], annotation: str, named: str
) -> None:
    assert _check(tmp_path, annotation) == 1
    assert named in capsys.readouterr().out


def test_a_path_that_cannot_be_read_is_not_skipped(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        _check(tmp_path, "@GET(MEMBERS_PATH)")


def test_an_extension_route_is_checked_when_the_full_contract_is_there(tmp_path: Path) -> None:
    kotlin = '@POST("feedback")'
    assert _check(tmp_path, kotlin) == 0
    assert _check(tmp_path, kotlin, full={"/feedback": {"post": {}}}) == 0
    assert _check(tmp_path, kotlin, full={}) == 1
