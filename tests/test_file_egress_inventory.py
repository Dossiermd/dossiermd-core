"""Mutation tests for exact operations, resolved response helpers and byte readers."""

from copy import deepcopy
from typing import Any

import pytest
from fastapi import FastAPI, Response, WebSocket
from fastapi.responses import FileResponse, HTMLResponse
from starlette.responses import Response as AliasedResponse

pytestmark = pytest.mark.security_foundation


def json_only():
    return {"ok": True}


def helper_bytes():
    return AliasedResponse(content=b"unreviewed", media_type="application/octet-stream")


def helper_returned():
    return helper_bytes()


def empty_status():
    return Response(status_code=204)


def body_status():
    return Response(content=b"unreviewed", status_code=200)


def raw_member(member):
    return member.photo_ciphertext


def raw_document(document):
    return document.content_ciphertext


async def attribute_reader():
    from app.services import photo

    return await photo.load_photo_ciphertext(None, None)


async def aliased_reader():
    from app.services.photo import load_photo_ciphertext as renamed

    return await renamed(None, None)


def test_current_inventory():
    from tests.file_egress_inventory import assert_main_app_inventory

    assert_main_app_inventory()


def test_framework_documentation_html_has_explicit_response_sinks(monkeypatch):
    from app import main
    from tests.file_egress_inventory import describe_app

    # Docs exist only under the development opt-in, so the default app (and the
    # reviewed inventory) has none. Build the opted-in app, as test_public_docs_policy does.
    settings = main.get_settings().model_copy(
        update={"environment": "development", "development_docs": True}
    )
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    monkeypatch.setattr(main, "api_v1", FastAPI())
    rows = describe_app(main.create_app())
    for prefix in ("", "/api/v1"):
        for suffix in ("/docs", "/docs/oauth2-redirect", "/redoc"):
            key = f"GET {prefix}{suffix}"
            assert any(" -> response-shape:HTMLResponse:" in edge for edge in rows[key]), key


@pytest.mark.parametrize(
    "handler",
    [helper_bytes, helper_returned, raw_member, raw_document, attribute_reader, aliased_reader],
)
def test_new_byte_route_is_refused(handler):
    from tests.file_egress_inventory import assert_file_egress_inventory

    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    app.get("/unreviewed-file")(handler)
    with pytest.raises(AssertionError, match="unregistered_file_egress"):
        assert_file_egress_inventory(app, reviewed={})


def hidden_response(store):
    return store.answer()  # a method on an instance: the walker cannot follow it


def hidden_response_typed_any(store) -> Any:
    return store.answer()


def hidden_response_typed_response(store) -> Response | None:
    return store.answer()


async def hidden_socket(websocket: WebSocket) -> None:
    await websocket.send_bytes(b"")


def declared_text(store) -> str:
    return store.path()


def declared_json() -> dict[str, bool]:
    return {"ok": True}


def declared_nothing() -> None:
    return None


@pytest.mark.parametrize(
    "add",
    [
        lambda app: app.get("/hidden")(hidden_response),
        lambda app: app.get("/hidden")(hidden_response_typed_any),
        lambda app: app.get("/hidden", response_model=dict)(hidden_response),
        lambda app: app.get("/hidden", response_model=dict)(hidden_response_typed_any),
        lambda app: app.get("/hidden", response_model=dict)(hidden_response_typed_response),
        lambda app: app.get("/hidden", response_class=FileResponse)(declared_text),
        lambda app: app.get("/hidden", response_class=HTMLResponse)(declared_text),
        lambda app: app.websocket("/hidden")(hidden_socket),
    ],
)
def test_an_unlisted_route_must_declare_its_answer(add):
    from tests.file_egress_inventory import assert_file_egress_inventory

    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    app.get("/declared")(declared_json)
    app.get("/nothing")(declared_nothing)
    assert_file_egress_inventory(app, reviewed={})
    add(app)
    with pytest.raises(AssertionError, match=r"unregistered_file_egress: \w+ /hidden"):
        assert_file_egress_inventory(app, reviewed={})


def test_a_reviewed_route_that_lost_its_edges_is_refused(monkeypatch):
    from tests import file_egress_inventory as inventory

    route = "GET /api/v1/documents/{document_id}/content"
    rows = {k: v for k, v in inventory._main_app_rows().items() if k != route}
    monkeypatch.setattr(inventory, "_main_app_rows", lambda: rows)
    with pytest.raises(AssertionError, match="stale_file_egress"):
        inventory.assert_main_app_inventory()


def test_newly_mounted_subapp_is_refused():
    from tests.file_egress_inventory import assert_file_egress_inventory

    root = FastAPI(openapi_url=None)
    child = FastAPI(openapi_url=None)
    child.get("/file")(helper_returned)
    root.mount("/new", child)
    with pytest.raises(AssertionError, match="unregistered_file_egress"):
        assert_file_egress_inventory(root, reviewed={})


@pytest.mark.parametrize("surface", ["admin", "support", "contact"])
def test_non_file_exclusions_reject_new_byte_sinks(surface, monkeypatch):
    from tests.file_egress_inventory import assert_file_egress_inventory, describe_app

    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    app.get(f"/{surface}")(json_only)
    reviewed = describe_app(app)
    app.routes.clear()
    monkeypatch.setattr(helper_returned, "__qualname__", json_only.__qualname__)
    app.get(f"/{surface}")(helper_returned)
    with pytest.raises(AssertionError, match="unregistered_file_egress"):
        assert_file_egress_inventory(app, reviewed=reviewed)


def test_bodyless_exception_cannot_gain_a_body(monkeypatch):
    from tests.file_egress_inventory import assert_file_egress_inventory, describe_app

    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    app.get("/status")(empty_status)
    reviewed = describe_app(app)
    app.routes.clear()
    monkeypatch.setattr(body_status, "__qualname__", empty_status.__qualname__)
    app.get("/status")(body_status)
    with pytest.raises(AssertionError, match="unregistered_file_egress"):
        assert_file_egress_inventory(app, reviewed=reviewed)


@pytest.mark.parametrize(
    "route",
    [
        "GET /families/{family_id}/members/{member_id}/photo",
        "GET /families/{family_id}/meal-photos/{photo_id}",
    ],
)
def test_conditional_image_helper_inventory_and_headers(route):
    from starlette.requests import Request

    from app.api.uploads import conditional_image_response
    from app.services.file_safety import classify_file, file_response_headers
    from tests.file_egress_inventory import REVIEWED, assert_main_app_inventory
    from tests.file_safety_helpers import CORPUS, FILE_ID, FIXTURE_NOW

    reviewed = deepcopy(REVIEWED)
    edges = reviewed[route]
    helper = [edge for edge in edges if "conditional_image_response" in edge]
    assert helper, route
    reviewed[route] = [edge for edge in edges if edge not in helper]
    with pytest.raises(AssertionError, match="unregistered_file_egress"):
        assert_main_app_inventory(reviewed=reviewed)

    safety = classify_file("photo.jpg", "image/jpeg", (CORPUS / "control.jpg").read_bytes())
    headers = file_response_headers(FILE_ID, safety, download=False)
    etag = f'"{FIXTURE_NOW.timestamp()}"'
    request = Request({"type": "http", "headers": [(b"if-none-match", etag.encode())]})
    response = conditional_image_response(request, FIXTURE_NOW, headers=headers)
    assert response.status_code == 304
    assert response.body == b""
    assert response.headers["etag"] == etag
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in response.headers["content-security-policy"]
    assert "allow-scripts" not in response.headers["content-security-policy"]
    assert response.headers["content-disposition"] == (
        f"inline; filename=\"{FILE_ID}.jpg\"; filename*=UTF-8''{FILE_ID}.jpg"
    )
    for key, value in headers.items():
        assert response.headers[key] == value


def test_stale_entry_is_rejected():
    from tests.file_egress_inventory import assert_file_egress_inventory

    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    with pytest.raises(AssertionError, match="stale_file_egress"):
        assert_file_egress_inventory(app, reviewed={"GET /removed": ["reader"]})


def test_outbound_email_is_a_closed_text_only_exception(monkeypatch):
    from app.services.email import EmailSender
    from tests.file_egress_inventory import assert_outbound_email_exception

    assert_outbound_email_exception()

    async def attachments(self, *, to: str, subject: str, text: str, attachment: bytes):
        pass

    monkeypatch.setattr(EmailSender, "send", attachments)
    with pytest.raises(AssertionError, match="unregistered_file_egress"):
        assert_outbound_email_exception()


def test_required_file_regressions_reject_missing_or_nonpassing_execution():
    from types import SimpleNamespace

    from tests.file_egress_inventory import REQUIRED_FILE_REGRESSIONS, missing_file_regressions
    from tests.route_policy_evidence import AdmissionEvidence

    node = "tests/test_file_egress.py::test_active_bytes_leave_only_as_inert_download[pat]"
    assert node in REQUIRED_FILE_REGRESSIONS
    evidence = AdmissionEvidence()
    assert node in missing_file_regressions(evidence)
    for phase in ("setup", "call", "teardown"):
        evidence.report(SimpleNamespace(nodeid=node, when=phase, passed=True))
    assert node not in missing_file_regressions(evidence)
    for nonpass in ("skipped", "failed", "xfail"):
        report = SimpleNamespace(nodeid=node, when="call", passed=nonpass == "xfail")
        if nonpass == "xfail":
            report.wasxfail = "selected race must execute"
        evidence.report(report)
        assert node in missing_file_regressions(evidence)
