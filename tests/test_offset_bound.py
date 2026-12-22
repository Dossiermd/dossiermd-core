"""Every list ``offset`` shares one upper bound: past it the answer is a 422, not a 500."""

from __future__ import annotations

import pytest

from app.api.v1 import api_v1
from app.deps import OFFSET_MAX
from app.main import app

OFFSETS = [
    (prefix + path, param["schema"])
    for prefix, api in (("", app), ("/api/v1", api_v1))
    for path, operations in api.openapi()["paths"].items()
    for operation in operations.values()
    for param in operation.get("parameters", [])
    if param["name"] == "offset"
]


def test_the_lists_that_page_by_offset_are_found() -> None:
    paths = {path for path, _ in OFFSETS}
    assert {
        "/families/{family_id}/measurements",
        "/families/{family_id}/records",
        "/families/{family_id}/documents",
        "/families/{family_id}/treatment-cycles",
        "/families/{family_id}/audit",
        "/api/v1/measurements",
        "/admin/users",
    } <= paths, paths


@pytest.mark.parametrize(("path", "schema"), OFFSETS, ids=[p for p, _ in OFFSETS])
def test_offset_is_bounded(path: str, schema: dict) -> None:
    [number] = [s for s in schema.get("anyOf", [schema]) if s.get("type") == "integer"]
    assert (number["minimum"], number["maximum"]) == (0, OFFSET_MAX), path
