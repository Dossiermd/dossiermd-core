"""Measurement imports use inventoried routes and reuse FastAPI's parsed forms."""

import pytest
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from starlette.requests import Request

from app.api.measurement import _reject_measurement_canonical_fields, router
from app.main import app
from scripts.generate_route_policy import inventory_app


def test_measurement_import_operations_use_stock_inventoried_routes():
    paths = {
        "/families/{family_id}/measurements/import",
        "/families/{family_id}/measurements/import/preview",
        "/families/{family_id}/measurements/import/{run_id}/commit",
    }
    observed = inventory_app(app)
    assert paths <= {row.key.path for row in observed if row.key.method == "POST"}
    routes = [route for route in router.routes if route.path in paths]
    assert len(routes) == 3
    assert all(type(route) is APIRoute for route in routes)


@pytest.mark.asyncio
@pytest.mark.parametrize("canonical", [False, True])
@pytest.mark.parametrize("multipart", [False, True])
async def test_canonical_dependency_reuses_consumed_form(multipart, canonical):
    name = "canonical_value" if canonical else "member_id"
    if multipart:
        content_type = "multipart/form-data; boundary=upload"
        body = (
            f'--upload\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n'
            "ignored\r\n--upload--\r\n"
        ).encode()
    else:
        content_type = "application/x-www-form-urlencoded"
        body = f"{name}=ignored".encode()

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    request = Request(
        {"type": "http", "headers": [(b"content-type", content_type.encode())]}, receive
    )
    assert dict(await request.form()) == {name: "ignored"}
    if canonical:
        with pytest.raises(RequestValidationError) as caught:
            await _reject_measurement_canonical_fields(request)
        assert caught.value.errors() == [
            {
                "type": "server_derived_field",
                "loc": ("body",),
                "msg": "canonical_* fields are computed by the server and can't be sent.",
            }
        ]
    else:
        await _reject_measurement_canonical_fields(request)
