"""Real foreground 422 responses must fit their explicitly declared schemas."""

import pytest
from fastapi.routing import APIRoute

from app.api import documents, inbox_filing
from tests.inbound_mail_fixtures import password_pdf_forward
from tests.test_inbox_filing import SENDER, _detail, _file, _ready
from tests.upload_harness import archive_part, encrypted_zip
from tests.upload_harness import upload_harness as upload_harness


def declared_422(router, suffix):
    route = next(
        route
        for route in router.routes
        if isinstance(route, APIRoute) and route.path.endswith(suffix) and "POST" in route.methods
    )
    return route.responses[422]["model"]


@pytest.mark.parametrize("entry", ["documents", "collections"])
async def test_real_upload_validation_422_matches_declared_model(upload_harness, entry):
    harness = upload_harness
    response = await harness.client.post(
        f"/families/{harness.family_id}/{entry}",
        headers=harness.headers(),
        data={"member_id": "invalid-uuid", "name": "Synthetic collection"},
        files={"file" if entry == "documents" else "files": ("one.txt", b"one", "text/plain")},
    )
    assert response.status_code == 422, response.text
    assert isinstance(response.json()["detail"], list)
    parsed = declared_422(documents.router, "/" + entry).model_validate(response.json())
    assert parsed.detail[0].loc == ["body", "member_id"]
    assert parsed.detail[0].type == "uuid_parsing"


@pytest.mark.parametrize("entry", ["documents", "collections"])
async def test_real_upload_parser_422_matches_declared_model(upload_harness, entry):
    part = archive_part(encrypted_zip())
    response = (
        await upload_harness.upload(part)
        if entry == "documents"
        else await upload_harness.collection([part])
    )
    assert response.status_code == 422, response.text
    parsed = declared_422(documents.router, "/" + entry).model_validate(response.json())
    assert parsed.detail == "password_required"


@pytest.mark.parametrize("validation", [True, False], ids=["validation", "parser"])
async def test_real_inbox_422_matches_declared_model(client, monkeypatch, validation):
    ctx, msg = await _ready(
        client,
        monkeypatch,
        "parser-error-contract@example.com",
        password_pdf_forward(sender=SENDER),
    )
    part = next(p for p in (await _detail(client, ctx, msg))["parts"] if p["password_needed"])
    body = (
        {"member_id": "invalid-uuid"}
        if validation
        else {"parts": [{"part_id": part["part_id"], "password": "incorrect"}]}
    )
    response = await _file(client, ctx, msg, **body)
    assert response.status_code == 422, response.text
    parsed = declared_422(inbox_filing.router, "/{item_id}/file").model_validate(response.json())
    if validation:
        assert isinstance(response.json()["detail"], list)
        assert parsed.detail[0].loc == ["body", "member_id"]
        assert parsed.detail[0].type == "uuid_parsing"
    else:
        assert parsed.detail == "password_incorrect"
