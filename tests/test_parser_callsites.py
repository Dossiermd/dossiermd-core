"""Extraction has one async entry and no local escape."""

import ast
import subprocess
import sys
from pathlib import Path
from uuid import UUID

import pytest

from tests.report_review_cases import (  # noqa: F401 — enforced_mode is a fixture
    enforced_mode,
)
from tests.source_roots import python_sources


@pytest.mark.security_foundation
def test_algorithm_route_security_regressions_are_in_strict_selection():
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(  # noqa: S603 -- fixed local collection, no runtime or network
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "-W",
            "ignore",
            "--collect-only",
            "-m",
            "pg_race or foundation_redis or security_foundation or parser_runtime",
            "tests/test_parser_protocol.py",
            "tests/test_parser_callsites.py",
            "tests/test_import_issues.py",
            "tests/test_import_issue_flow.py",
            "tests/test_parser_runtime.py",
            "tests/test_file_preview_protocol.py",
        ],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    selected = set(result.stdout.splitlines())
    expected = {
        f"tests/test_parser_protocol.py::test_algorithm_route_result_rejects_compromised_child[{case}]"
        for case in (
            "count",
            "unknown",
            "nan",
            "nested",
            "wrong_type",
            "missing_terminal",
            "bad_point",
            "oversized_point",
        )
    }
    expected.update(
        {
            "tests/test_parser_protocol.py::test_algorithm_route_worker_roundtrip",
            "tests/test_parser_protocol.py::test_algorithm_route_encoder_refuses_before_first_over_budget_frame",
            "tests/test_parser_callsites.py::test_no_parent_route_decoder_import",
            "tests/test_file_preview_protocol.py::test_oversized_preview_source_is_not_reloaded",
            "tests/test_file_preview_protocol.py::test_preview_payload_total_is_separate_from_framing[1]",
        }
    )
    expected.update(
        f"tests/test_parser_callsites.py::test_algorithm_route_refusal_has_no_parent_fallback[{enabled}]"
        for enabled in (True, False)
    )
    expected.update(
        f"tests/test_parser_callsites.py::test_algorithm_route_reservation_rejects_mismatch_before_submission[{case}]"
        for case in ("family", "operation", "limits")
    )
    expected.update(
        {
            "tests/test_parser_callsites.py::test_no_parent_health_decoder_import",
            "tests/test_parser_protocol.py::test_algorithm_health_string_admission_precedes_json_expansion",
            "tests/test_parser_protocol.py::test_algorithm_health_midstream_limit_failure_remains_typed",
        }
    )
    expected.update(
        f"tests/test_parser_protocol.py::test_algorithm_health_worker_roundtrip[{zipped}-{doctype}]"
        for zipped in (False, True)
        for doctype in (False, True)
    )
    expected.update(
        f"tests/test_parser_protocol.py::test_algorithm_health_runtime_fixture_reaches_mixed_sample_ceiling[{cap}]"
        for cap in (1, 2, 200)
    )
    expected.update(
        f"tests/test_parser_callsites.py::test_algorithm_health_refusal_has_no_parent_fallback[{enabled}]"
        for enabled in (True, False)
    )
    expected.update(
        f"tests/test_parser_protocol.py::test_algorithm_health_result_rejects_compromised_child[{case}]"
        for case in (
            "count",
            "combined_count",
            "unknown",
            "nested",
            "nan",
            "wrong_type",
            "missing_terminal",
            "oversized",
            "wrong_kind",
        )
    )
    assert expected <= selected, f"Missing strict regressions: {sorted(expected - selected)}"
    for prefix, count in (
        ("tests/test_parser_protocol.py::test_health_issue_result_refusal_is_atomic[", 20),
        (
            "tests/test_parser_protocol.py::test_health_issues_survive_fragmented_algorithm_frames",
            1,
        ),
        (
            "tests/test_parser_protocol.py::test_health_issue_worker_collects_before_returning_frames",
            1,
        ),
        (
            "tests/test_import_issue_flow.py::test_isolated_health_issue_reaches_both_http_routes[",
            2,
        ),
        ("tests/test_import_issue_flow.py::test_parser_refusal_does_not_stage_or_fallback[", 8),
        ("tests/test_parser_runtime.py::test_health_issues_from_real_image_reach_both_routes[", 2),
        ("tests/test_parser_runtime.py::test_health_issue_cap_from_real_image", 1),
        ("tests/test_parser_runtime.py::test_file_preview_runtime_isolation[", 2),
        ("tests/test_parser_runtime.py::test_file_preview_runtime_adversarial_and_clinical[", 9),
    ):
        assert sum(node.startswith(prefix) for node in selected) == count, prefix


@pytest.mark.security_foundation
@pytest.mark.parametrize("enabled", [True, False])
async def test_algorithm_route_refusal_has_no_parent_fallback(
    monkeypatch, refusing_parser_client, enabled
):
    from app.config import get_settings
    from app.services.parser_algorithms import parse_route_isolated
    from parser_runner.contract import ParserFailure

    monkeypatch.setattr(get_settings(), "parser_sandbox", enabled)

    def forbidden(*args, **kwargs):
        raise AssertionError("parent route decoder invoked")

    monkeypatch.setattr("app.services.route_import.parse_route_file", forbidden)
    with pytest.raises(ParserFailure, match="parser_unavailable"):
        await parse_route_isolated(b"<gpx/>", family_id=UUID(int=1))


@pytest.mark.security_foundation
@pytest.mark.parametrize("mismatch", ["family", "operation", "limits"])
async def test_algorithm_route_reservation_rejects_mismatch_before_submission(
    monkeypatch, mismatch
):
    from dataclasses import replace
    from types import SimpleNamespace

    from app.services.parser_algorithms import parse_route_isolated, route_header
    from parser_runner.contract import JobLimits, Operation, ParserFailure

    header = route_header(UUID(int=1))
    if mismatch == "family":
        header = replace(header, family_id=UUID(int=2))
    elif mismatch == "operation":
        header = replace(header, operation=Operation.document_extract)
    else:
        header = replace(header, limits=JobLimits(input_file_bytes=1, input_total_bytes=1))
    with pytest.raises(ParserFailure, match="invalid_request"):
        await parse_route_isolated(
            b"<gpx/>", family_id=UUID(int=1), reservation=SimpleNamespace(header=header)
        )


@pytest.mark.security_foundation
def test_no_parent_route_decoder_import():
    root = Path(__file__).resolve().parents[1]
    for path, _ in python_sources(root):
        if path.name in ("route_import.py", "sandbox_worker.py"):
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ImportFrom) and node.module == "app.services.route_import":
                assert "parse_route_file" not in {alias.name for alias in node.names}, path


@pytest.mark.security_foundation
@pytest.mark.parametrize("outcome", ["success", "busy"])
async def test_api_route_algorithm_admission_evidence(
    client, monkeypatch, local_admission_evidence, request, outcome
):
    from app.services import parser_client
    from tests.parser_runner_helpers import ScriptedTransport
    from tests.test_workout_route import _GPX, _auth, _ctx

    token, family, member = await _ctx(client, "route-admission@example.com")
    refusing = parser_client.ParserClient(
        "http://parser-unit",
        "t" * 32,
        transport=ScriptedTransport(result=b'{"detail":{"code":"parser_busy"}}'),
    )

    async def refuse_response(*args, **kwargs):
        import httpx

        return httpx.Response(503, json={"detail": {"code": "parser_busy"}})

    monkeypatch.setattr(refusing.transport, "handle_async_request", refuse_response)
    if outcome == "busy":
        monkeypatch.setattr(parser_client, "get_parser_client", lambda: refusing)
    response = await client.post(
        f"/families/{family}/workout-sessions/import",
        headers=_auth(token),
        data={"member_id": member},
        files={"file": ("opaque", _GPX, "application/octet-stream")},
    )
    if outcome == "busy":
        assert response.status_code == 503 and response.headers["Retry-After"] == "1"
        assert response.json()["detail"]["code"] == "parser_busy"
    else:
        assert response.status_code == 201, response.text
        assert response.json()["title"] == "Morning Run"
    if local_admission_evidence is not None:
        from scripts.route_policy import OperationKey

        assert (
            "api",
            "parser.admission",
            OperationKey("POST", "/families/{family_id}/workout-sessions/import"),
        ) in local_admission_evidence.observations[request.node.nodeid]
        if outcome == "success":
            assert (
                "api",
                "parser.route",
                OperationKey("POST", "/families/{family_id}/workout-sessions/import"),
            ) in local_admission_evidence.observations[request.node.nodeid]
            assert (
                "api",
                "decoded-limit",
                OperationKey("POST", "/families/{family_id}/workout-sessions/import"),
            ) in local_admission_evidence.observations[request.node.nodeid]
        assert not local_admission_evidence.violations


@pytest.mark.parametrize("enabled", [True, False])
async def test_unavailable_runner_never_calls_local_extractor(monkeypatch, enabled):
    from app.config import get_settings
    from app.services import documents, parser_client
    from parser_runner.contract import ParserFailure
    from tests.parser_runner_helpers import ScriptedTransport

    monkeypatch.setattr(get_settings(), "parser_sandbox", enabled)
    client = parser_client.ParserClient(
        "http://127.0.0.1", "t" * 32, transport=ScriptedTransport(error=True), allow_loopback=True
    )
    monkeypatch.setattr(parser_client, "get_parser_client", lambda: client)
    calls = []

    def forbidden(*a, **kw):
        calls.append(True)
        raise AssertionError("local extraction")

    monkeypatch.setattr("app.services.extract.extract_with_coverage", forbidden)
    with pytest.raises(ParserFailure, match="parser_unavailable"):
        await documents.extract_text_isolated(
            "text/plain", "opaque.txt", b"BP 128/82", family_id=UUID(int=1)
        )
    assert calls == []


def test_no_parent_binary_extractor_calls():
    root = Path(__file__).resolve().parents[1]
    allowed = {"app/services/extract.py", "app/services/sandbox_worker.py"}
    for path, _ in python_sources(root):
        if str(path.relative_to(root)) in allowed:
            continue
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "app.services.extract":
                assert not {
                    "extract_text",
                    "extract_with_coverage",
                    "rasterize_pages",
                    "has_text_layer",
                } & {a.name for a in node.names}, path
    source = (root / "app/services/sandbox.py").read_text()
    assert "def parse_document_sandboxed(" not in source
    assert "subprocess.run" not in source


def test_extraction_entry_routes_have_reviewed_parser_admission():
    import json

    root = Path(__file__).resolve().parents[1]
    rows = json.loads((root / "tests/snapshots/route-policy-review.json").read_text())["operations"]
    # Reparse only queues a durable job; its parser admission happens in the worker,
    # so the request row no longer claims it (test_preparation_routes_start_no_request_parser).
    owned = {
        "app.api.documents.extract_document",
        "app.api.documents.lab_extract_document",
        "app.api.documents.upload_document",
        "app.api.documents.upload_collection",
        "app.api.v1.documents.upload_document",
        "app.api.inbox_filing.file_inbox_item",
    }
    found = {row["endpoint"] for row in rows if "parser.admission" in row["limiter_ids"]}
    assert owned <= found


@pytest.mark.security_foundation
@pytest.mark.parametrize("action", ["extract", "lab-extract", "reparse"])
async def test_preparation_routes_start_no_request_parser(
    client, monkeypatch, action, local_admission_evidence, request
):
    """A NULL-text preview refuses with extraction_not_ready and reparse queues one
    durable job — neither takes a parser reservation in the request."""
    import app.db as db
    from app.models.document import Document
    from app.services import parser_client
    from tests.test_documents import _auth, _ctx, _upload_bytes

    token, family, member = await _ctx(client, "no-parser-" + action + "@example.com")
    response = await _upload_bytes(
        client, token, family, member, "report.txt", b"BP 128/82 mmHg", "text/plain"
    )
    assert response.status_code == 201, response.text
    ident = response.json()[0]["id"]
    async with db.SessionLocal() as session:
        doc = await session.get(Document, UUID(ident))
        doc.text_ciphertext = None
        await session.commit()

    def forbidden(*args, **kwargs):
        raise AssertionError("no parser reservation may start in this request")

    monkeypatch.setattr(parser_client, "extraction_reservation", forbidden)
    monkeypatch.setattr(parser_client.ParserClient, "reserve", forbidden)
    response = await client.post(
        f"/families/{family}/documents/{ident}/" + action, headers=_auth(token)
    )
    if action == "reparse":
        assert response.status_code == 200, response.text
        assert response.json()["parse_status"] == "pending"
    else:
        assert response.status_code == 409, response.text
        assert response.json()["detail"]["code"] == "extraction_not_ready"
    if local_admission_evidence is not None:
        # The setup upload legitimately records its own admission; only this route counts.
        path = "/families/{family_id}/documents/{document_id}/" + action
        observed = local_admission_evidence.observations.get(request.node.nodeid, set())
        assert not {
            entry for entry in observed if entry[1] == "parser.admission" and entry[2].path == path
        }


@pytest.mark.security_foundation
@pytest.mark.parametrize("action", ["upload", "collection", "PAT", "inbox"])
async def test_api_extraction_admission_evidence(
    client, monkeypatch, action, local_admission_evidence, request
):
    from sqlalchemy import select

    import app.db as db
    from app.models.document import Document
    from tests.test_documents import _auth, _ctx, _upload_bytes

    if action == "inbox":
        from tests.test_inbox_filing import _file, _ready

        ctx, msg = await _ready(client, monkeypatch, "parser-inbox@example.com")
        response = await _file(client, ctx, msg)
        assert response.status_code == 200, response.text
        if local_admission_evidence is not None:
            from scripts.route_policy import OperationKey

            assert (
                "api",
                "parser.admission",
                OperationKey("POST", "/families/{family_id}/inbox/{item_id}/file"),
            ) in local_admission_evidence.observations[request.node.nodeid]
            assert (
                "api",
                "parser.preparation",
                OperationKey("POST", "/families/{family_id}/inbox/{item_id}/file"),
            ) in local_admission_evidence.observations[request.node.nodeid]
            assert not local_admission_evidence.violations
        return
    token, family, member = await _ctx(client, "parser-" + action.lower() + "@example.com")
    if action == "PAT":
        from tests.test_api_v1 import _mint

        pat = await _mint(client, token, ["documents:write"])
        response = await client.post(
            "/api/v1/documents",
            headers=_auth(pat),
            files={"file": ("report.txt", b"BP 128/82 mmHg", "text/plain")},
            data={"member_id": member},
        )
    elif action == "collection":
        response = await client.post(
            f"/families/{family}/collections",
            headers=_auth(token),
            files=[("files", ("report.txt", b"BP 128/82 mmHg", "text/plain"))],
            data={"member_id": member, "name": "Synthetic collection"},
        )
    else:
        response = await _upload_bytes(
            client, token, family, member, "report.txt", b"BP 128/82 mmHg", "text/plain"
        )
    assert response.status_code in (200, 201), response.text
    if local_admission_evidence is not None:
        from scripts.route_policy import OperationKey

        path = (
            "/api/v1/documents"
            if action == "PAT"
            else "/families/{family_id}/collections"
            if action == "collection"
            else "/families/{family_id}/documents"
        )
        assert (
            "api",
            "parser.admission",
            OperationKey("POST", path),
        ) in local_admission_evidence.observations[request.node.nodeid]
        assert (
            "api",
            "parser.preparation",
            OperationKey("POST", path),
        ) in local_admission_evidence.observations[request.node.nodeid]
        assert not local_admission_evidence.violations
    async with db.SessionLocal() as session:
        docs = list(
            (
                await session.scalars(select(Document).where(Document.family_id == UUID(family)))
            ).all()
        )
        assert docs and all(doc.parse_status.value == "parsed" for doc in docs)


@pytest.mark.security_foundation
async def test_admission_refusal_precedes_document_decryption(
    client, monkeypatch, configured_parser_client
):
    from app.services import documents
    from tests.test_documents import _auth, _ctx, _upload_bytes

    token, family, member = await _ctx(client, "parser-no-read@example.com")
    response = await _upload_bytes(
        client, token, family, member, "report.txt", b"Original", "text/plain"
    )
    assert response.status_code == 201, response.text
    ident = response.json()[0]["id"]
    import app.db as db
    from app.models.document import Document

    async with db.SessionLocal() as session:
        document = await session.get(Document, UUID(ident))
        document.text_ciphertext = None
        await session.commit()
    from app.services import parser_client
    from tests.parser_runner_helpers import ScriptedTransport

    refusing = parser_client.ParserClient(
        "http://parser-unit", "t" * 32, transport=ScriptedTransport(error=True)
    )
    monkeypatch.setattr(parser_client, "get_parser_client", lambda: refusing)

    def forbidden(*a, **kw):
        raise AssertionError("admission refusal read plaintext")

    monkeypatch.setattr(documents, "load_document_blob", forbidden)
    monkeypatch.setattr(documents, "open_family_cipher", forbidden)
    from app.api import documents as document_api

    monkeypatch.setattr(document_api, "open_family_cipher", forbidden)
    response = await client.post(
        f"/families/{family}/documents/{ident}/extract", headers=_auth(token)
    )
    # A NULL-text preview never reaches parser admission at all; it refuses as
    # extraction_not_ready before any blob read or decryption.
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "extraction_not_ready"


def test_parent_protection_and_zip_decoders_are_child_only():
    root = Path(__file__).resolve().parents[1]
    names = {"detect_protected_kind", "decrypt_file", "zip_is_encrypted", "unpack_zip"}
    found = set()
    for path, _ in python_sources(root):
        if path.name in {"zip_decode.py", "decrypt.py"}:
            continue
        tree = ast.parse(path.read_text())
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for node in ast.walk(fn):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id in names
                ):
                    found.add((str(path.relative_to(root)), fn.name, node.func.id))
    assert found == set()


@pytest.fixture
def local_admission_evidence(request, monkeypatch):
    if request.config.getoption("--require-security-foundation"):
        return None  # Keep the session's actual passing-node evidence recorder installed.
    from tests.route_policy_evidence import AdmissionEvidence

    evidence = AdmissionEvidence()
    evidence.install(monkeypatch)
    return evidence


def test_reviewed_api_runner_bindings_follow_actual_call_chains():
    from app.config import get_settings
    from app.main import create_app
    from scripts.generate_route_policy import inventory_app, load_review
    from scripts.limiter_policy import limiter_registry
    from scripts.route_policy import enforcement_matches

    root = Path(__file__).resolve().parents[1]
    policies, _ = load_review(root / "tests/snapshots/route-policy-review.json")
    observed = {row.key: row for row in inventory_app(create_app())}
    for control in ("parser.admission", "parser.preparation"):
        budget = limiter_registry(get_settings())[control]
        for key, policy in policies.items():
            if control in policy.limiter_ids:
                assert any(
                    enforcement_matches(ref, observed[key], budget=True)
                    for ref in budget.enforcement
                ), (control, key)


@pytest.mark.security_foundation
@pytest.mark.parametrize(
    "action",
    [
        "member-create",
        "member-update",
        "photo-put",
        "photo-get",
        "photo-delete",
        "document-get",
        "record-create",
        "record-update",
        "collection",
        "archive",
        "export",
    ],
)
async def test_postcommit_parser_admission(
    client, monkeypatch, local_admission_evidence, request, action
):
    """The shared drain must admit parsing even when another producer owns the commit.

    Stage a real parse intent in that producer's transaction. This exercises the
    conservative source path, including its actual post-commit request attribution.
    """
    import json

    from app.db import get_session
    from app.main import app
    from app.models.document import Document, ParseStatus
    from app.tasks import InlineDispatcher
    from scripts.route_policy import OperationKey
    from tests.test_documents import _auth, _ctx, _upload_bytes
    from tests.test_photos import PNG

    token, family, member = await _ctx(client, f"followup-{action}@example.com")
    headers = _auth(token)
    uploaded = await _upload_bytes(
        client, token, family, member, "followup.txt", b"BP 128/82 mmHg", "text/plain"
    )
    assert uploaded.status_code == 201, uploaded.text
    document_id = UUID(uploaded.json()[0]["id"])
    base = f"/families/{family}"
    member_path = f"{base}/members/{member}"
    record_body = {"member_id": member, "record_type": "condition", "title": "Synthetic"}
    paths = {
        "member-create": ("POST", f"{base}/members", {"json": {"display_name": "Synthetic"}}),
        "member-update": ("PATCH", member_path, {"json": {"display_name": "Changed"}}),
        "photo-put": (
            "PUT",
            f"{member_path}/photo",
            {"files": {"file": ("me.png", PNG, "image/png")}},
        ),
        "photo-get": ("GET", f"{member_path}/photo", {}),
        "photo-delete": ("DELETE", f"{member_path}/photo", {}),
        "document-get": ("GET", f"{base}/documents/{document_id}/content", {}),
        "record-create": ("POST", f"{base}/records", {"json": record_body}),
        "archive": ("GET", f"{base}/archive", {}),
        "export": ("POST", f"{base}/exports", {"json": {"kind": "archive"}}),
    }
    if action == "record-update":
        record = await client.post(f"{base}/records", json=record_body, headers=headers)
        assert record.status_code == 201, record.text
        paths[action] = (
            "PATCH",
            f"{base}/records/{record.json()['id']}",
            {"json": {"title": "Changed"}},
        )
    elif action in {"photo-get", "photo-delete"}:
        response = await client.put(
            f"{member_path}/photo", headers=headers, **paths["photo-put"][2]
        )
        assert response.status_code == 200, response.text
    elif action == "collection":
        collection = await client.post(
            f"{base}/collections",
            headers=headers,
            files=[("files", ("report.txt", b"BP 128/82", "text/plain"))],
            data={"member_id": member, "name": "Synthetic"},
        )
        assert collection.status_code == 201, collection.text
        paths[action] = ("GET", f"{base}/collections/{collection.json()['id']}/download", {})

    if action in {"archive", "export"}:
        from tests.recent_auth_cases import proof_headers

        headers = await proof_headers(client, headers, family)

    async def stage_parse(session):
        document = await session.get(Document, document_id)
        document.parse_status = ParseStatus.pending
        document.text_ciphertext = None
        await InlineDispatcher().parse_document(session, document)

    original = app.dependency_overrides[get_session]

    async def producer_session():
        async for session in original():
            await stage_parse(session)
            yield session

    if action == "export":
        # The job is made only once the request's keys are checked, so the producer stages its
        # parse intent beside it.
        from app.api import data as data_api

        create_job = data_api.create_export_job

        async def producing_job(session, **kwargs):
            await stage_parse(session)
            return await create_job(session, **kwargs)

        monkeypatch.setattr(data_api, "create_export_job", producing_job)
    else:
        app.dependency_overrides[get_session] = producer_session
    method, path, body = paths[action]
    if local_admission_evidence is not None:
        local_admission_evidence.observations[request.node.nodeid].clear()
    response = await client.request(method, path, headers=headers, **body)
    assert response.status_code in ((204,) if action == "photo-delete" else (200, 201, 202)), (
        response.text
    )
    # Use the effective template recorded by the real route, not a hand-built scope.
    evidence = local_admission_evidence
    if evidence is not None:
        seen = evidence.observations[request.node.nodeid]
        controls = {id for service, id, key in seen if service == "api" and key.method == method}
        assert {"parser.admission", "body-limit", "decoded-limit"} <= controls
        assert not evidence.violations
    policies = json.loads(
        (Path(__file__).parent / "snapshots/route-policy-review.json").read_text()
    )
    key = (
        next(
            key
            for service, id, key in (seen if evidence is not None else [])
            if service == "api" and id == "parser.admission" and key.method == method
        )
        if evidence is not None
        else None
    )
    if key is not None:
        policy = next(row for row in policies["operations"] if OperationKey(**row["key"]) == key)
        assert "parser" in policy["cost"]
        assert "parser.admission" in policy["limiter_ids"]


def test_snapshot_commit_paths_retain_parser_cost():
    import json

    from app.config import get_settings
    from scripts.limiter_policy import limiter_registry

    review = json.loads((Path(__file__).parent / "snapshots/route-policy-review.json").read_text())
    for method, path in (
        ("DELETE", "/families/{family_id}/members/{member_id}/photo"),
        ("GET", "/families/{family_id}/documents/{document_id}/content"),
    ):
        row = next(
            row for row in review["operations"] if row["key"] == {"method": method, "path": path}
        )
        assert {"bounded-db", "decrypt", "parser"} <= set(row["cost"])
        assert "parser.admission" in row["limiter_ids"]
        assert {"body-limit", "decoded-limit"} <= {
            bound["requirement"] for bound in row["payload_bounds"]
        }
        expected = row["payload_bounds"][0]["enforcement"]["regression_node"]
        assert any(
            ref.regression_node == expected and ref.call_chain[0] == row["endpoint"]
            for ref in limiter_registry(get_settings())["parser.admission"].enforcement
        )


@pytest.mark.security_foundation
async def test_clean_background_parser_queues_for_family_capacity(
    client, configured_parser_client, monkeypatch
):
    import asyncio

    import app.db as db
    from app.models.document import ParseStatus
    from app.security.principal import Principal
    from app.services import documents
    from tests.test_documents import _ctx, _upload_bytes

    token, family, member = await _ctx(client, "parser-background-queue@example.com")
    ids = []
    for index in (1, 2):
        response = await _upload_bytes(
            client, token, family, member, f"report{index}.txt", b"BP 128/82 mmHg", "text/plain"
        )
        ids.append(UUID(response.json()[0]["id"]))
    arrived, release = asyncio.Event(), asyncio.Event()
    first_read, first_committed = asyncio.Event(), asyncio.Event()
    original = documents.parse_document_isolated
    original_current = documents._current_parse_document
    first = True

    async def pause(*args, **kwargs):
        nonlocal first
        if first:
            first = False
            arrived.set()
            await release.wait()
        return await original(*args, **kwargs)

    monkeypatch.setattr(documents, "parse_document_isolated", pause)

    async def current(session, ident, *args):
        if ident == ids[1]:
            # StaticPool shares one SQLite connection. Admission remains concurrent; the
            # second's SQL runs only while the first waits for its candidate job's slot...
            await first_read.wait()
        return await original_current(session, ident, *args)

    monkeypatch.setattr(documents, "_current_parse_document", current)
    from app.services import parser_algorithms

    original_candidates = parser_algorithms.extract_candidates_isolated

    async def candidates(*args, **kwargs):
        if first_read.is_set():
            await first_committed.wait()  # ...or after the first's commit.
        first_read.set()
        return await original_candidates(*args, **kwargs)

    monkeypatch.setattr(parser_algorithms, "extract_candidates_isolated", candidates)

    async def parse(ident):
        try:
            async with db.SessionLocal() as session:
                status = await documents.parse_document(
                    session,
                    ident,
                    Principal.worker("parser queue regression"),
                    retry_transient=True,
                )
                await session.commit()
                return status
        finally:
            if ident == ids[0]:
                first_committed.set()

    first_task = asyncio.create_task(parse(ids[0]))
    second = None
    try:
        async with asyncio.timeout(5):
            await arrived.wait()
            second = asyncio.create_task(parse(ids[1]))
            scheduler = configured_parser_client.transport.app.state.scheduler
            while scheduler.snapshot().pending == 0:
                assert not second.done(), "clean worker refused admission instead of queuing"
                await asyncio.sleep(0)
            release.set()
            # The queued extraction takes the released slot before the first worker's
            # second-stage candidate job, which waits its turn: a refusal would put the
            # first document off until the queue's next sweep, minutes later.
            assert await first_task == ParseStatus.parsed
            assert await second == ParseStatus.parsed
    finally:
        release.set()
        for task in (first_task, second):
            if task is not None and not task.done():
                task.cancel()
        await asyncio.gather(
            *(task for task in (first_task, second) if task is not None), return_exceptions=True
        )


async def test_clean_inline_dispatcher_refuses_busy_capacity_before_blob_read(
    client, configured_parser_client, monkeypatch
):
    import asyncio

    import app.db as db
    from app.models.document import Document, ParseStatus
    from app.services import documents
    from app.services.parser_client import extraction_reservation
    from app.tasks import InlineDispatcher, commit_and_run_followups
    from tests.test_documents import _ctx, _upload_bytes

    token, family, member = await _ctx(client, "parser-inline-busy@example.com")
    response = await _upload_bytes(
        client, token, family, member, "report.txt", b"BP 128/82 mmHg", "text/plain"
    )
    ident = UUID(response.json()[0]["id"])

    def forbidden(*args, **kwargs):
        raise AssertionError("busy inline parser read plaintext")

    monkeypatch.setattr(documents, "load_document_blob", forbidden)
    async with extraction_reservation(UUID(family)):
        async with db.SessionLocal() as session:
            doc = await session.get(Document, ident)
            assert not session.dirty
            async with asyncio.timeout(2):
                await InlineDispatcher().parse_document(session, doc)
                assert doc.parse_status == ParseStatus.parsed  # Producer has not committed.
                await commit_and_run_followups(session)
            assert doc.parse_status == ParseStatus.failed
            scheduler = configured_parser_client.transport.app.state.scheduler
            assert scheduler.snapshot().pending == 0


async def test_private_source_made_processable_is_admitted_before_decryption(
    client, configured_parser_client, monkeypatch
):
    import app.db as db
    from app.models.document import Document, ParseStatus
    from app.security.principal import Principal
    from app.services import documents
    from tests.test_documents import _ctx, _upload_bytes

    token, family, member = await _ctx(client, "parser-private-transition@example.com")
    uploaded = await _upload_bytes(
        client, token, family, member, "report.txt", b"Weight 80 kg", "text/plain"
    )
    ident = UUID(uploaded.json()[0]["id"])
    async with db.SessionLocal() as session:
        document = await session.get(Document, ident)
        document.exclude_from_processing = True
        await session.commit()
    original_read = documents._read_document_parse
    original_blob = documents.load_document_blob
    first = True
    observed = []

    async def read(*args, **kwargs):
        nonlocal first
        if first:
            first = False
            async with db.SessionLocal() as session:
                document = await session.get(Document, ident)
                document.exclude_from_processing = False
                await session.commit()
        return await original_read(*args, **kwargs)

    async def blob(*args, **kwargs):
        scheduler = configured_parser_client.transport.app.state.scheduler
        observed.append(scheduler.snapshot().active_by_family.get(UUID(family), 0))
        return await original_blob(*args, **kwargs)

    monkeypatch.setattr(documents, "_read_document_parse", read)
    monkeypatch.setattr(documents, "load_document_blob", blob)
    async with db.SessionLocal() as session:
        status = await documents.parse_document(session, ident, Principal.worker("private-race"))
        await session.commit()
    assert status == ParseStatus.parsed
    assert observed == [1], "The newly processable source was decrypted without parser admission"


@pytest.mark.parametrize(
    "change",
    [
        "none",
        "deleted",
        "private",
        "scan",
        "family_erasure",
        "member_erasure",
        "member_family",
        "authority",
    ],
)
async def test_queued_worker_releases_connection_and_revalidates(
    client, configured_parser_client, monkeypatch, change
):
    import asyncio
    import datetime

    from sqlalchemy import delete, event, select

    import app.db as db
    from app.models.document import Document, ParseStatus, ScanStatus
    from app.models.family import Family, FamilyMember, Membership
    from app.security.principal import Principal
    from app.services import documents
    from app.services.parser_client import extraction_reservation
    from tests.test_documents import _ctx, _upload_bytes

    token, family, member = await _ctx(client, "queued-revalidation@example.com")
    response = await _upload_bytes(
        client, token, family, member, "report.txt", b"BP 128/82 mmHg", "text/plain"
    )
    ident, family_id, member_id = UUID(response.json()[0]["id"]), UUID(family), UUID(member)
    async with db.SessionLocal() as session:
        doc = await session.get(Document, ident)
        doc.text_ciphertext = doc.extraction_metadata_ciphertext = doc.llm_candidates_ciphertext = (
            None
        )
        doc.parse_status, doc.extracted_count = ParseStatus.pending, 0
        user_id = await session.scalar(
            select(Membership.user_id).where(Membership.family_id == family_id)
        )
        await session.commit()
    reads = []
    original = documents.load_document_blob

    async def read(*args):
        reads.append(True)
        return await original(*args)

    monkeypatch.setattr(documents, "load_document_blob", read)
    engine = db.SessionLocal.kw["bind"].sync_engine
    checked_out = 0

    def checkout(*args):
        nonlocal checked_out
        checked_out += 1

    def checkin(*args):
        nonlocal checked_out
        checked_out -= 1

    event.listen(engine, "checkout", checkout)
    event.listen(engine, "checkin", checkin)

    async def parse():
        async with db.SessionLocal() as session:
            status = await documents.parse_document(session, ident, Principal.user(str(user_id)))
            await session.commit()
            return status

    task = None
    try:
        async with asyncio.timeout(5):
            async with extraction_reservation(family_id):
                task = asyncio.create_task(parse())
                scheduler = configured_parser_client.transport.app.state.scheduler
                while scheduler.snapshot().pending == 0:
                    assert not task.done()
                    await asyncio.sleep(0)
                # Observe the actual SQLAlchemy pool, with no other participant using SQL.
                if change == "none":
                    assert checked_out == 0, "queued worker retained a checked-out connection"
                assert reads == []
                async with db.SessionLocal() as session:
                    if change == "deleted":
                        await session.execute(delete(Document).where(Document.id == ident))
                    elif change == "authority":
                        await session.execute(
                            delete(Membership).where(Membership.family_id == family_id)
                        )
                    elif change == "family_erasure":
                        row = await session.get(Family, family_id)
                        row.erasure_requested_at = datetime.datetime.now(datetime.UTC)
                    elif change in ("member_erasure", "member_family"):
                        row = await session.get(FamilyMember, member_id)
                        if change == "member_erasure":
                            row.erasure_requested_at = datetime.datetime.now(datetime.UTC)
                        else:
                            other = Family(name="Other synthetic family")
                            session.add(other)
                            await session.flush()
                            row.family_id = other.id
                    elif change in ("private", "scan"):
                        doc = await session.get(Document, ident)
                        if change == "private":
                            doc.exclude_from_processing = True
                        else:
                            doc.scan_status = ScanStatus.pending
                    await session.commit()
            status = await task
        async with db.SessionLocal() as session:
            doc = await session.get(Document, ident)
            if doc is not None:
                await session.refresh(
                    doc,
                    [
                        "text_ciphertext",
                        "extraction_metadata_ciphertext",
                        "llm_candidates_ciphertext",
                    ],
                )
            if change == "none":
                assert status == ParseStatus.parsed and reads == [True]
                assert doc.text_ciphertext is not None
            else:
                assert reads == []
                if doc is not None:
                    assert doc.text_ciphertext is None
                    assert doc.extraction_metadata_ciphertext is None
                    assert doc.llm_candidates_ciphertext is None
                    assert doc.extracted_count == 0
    finally:
        if task is not None and not task.done():
            task.cancel()
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)
        event.remove(engine, "checkout", checkout)
        event.remove(engine, "checkin", checkin)


@pytest.mark.parametrize("code,status", [("invalid_request", 400), ("input_limit_exceeded", 413)])
async def test_extraction_http_refusal_copy(client, monkeypatch, code, status):
    from parser_runner.contract import ParserFailure
    from tests.test_documents import _auth, _ctx, _upload_bytes

    token, family, member = await _ctx(client, "parser-copy@example.com")
    response = await _upload_bytes(
        client, token, family, member, "report.txt", b"Original", "text/plain"
    )
    ident = response.json()[0]["id"]

    # Previews no longer extract; the stored-text candidate runner is the parser
    # path whose refusal copy a preview can still return.
    async def refuse(*args, **kwargs):
        raise ParserFailure(code)

    from app.api import documents as document_api

    monkeypatch.setattr(document_api, "review_candidates_isolated", refuse)
    response = await client.post(
        f"/families/{family}/documents/{ident}/extract", headers=_auth(token)
    )
    assert response.status_code == status
    assert response.json() == {
        "detail": {
            "code": code,
            "message": "We could not read this file safely. Try a supported format or a smaller file.",
        }
    }


@pytest.mark.security_foundation
@pytest.mark.parametrize("phase", ["parser", "candidates", "second_read"])
@pytest.mark.parametrize(
    "change", ["deleted", "scan", "private", "family_erasure", "member_erasure", "authority"]
)
async def test_worker_revalidates_before_storing_result(client, monkeypatch, phase, change):
    import datetime

    from sqlalchemy import delete, select

    import app.db as db
    from app.models.document import Document, ParseStatus, ScanStatus
    from app.models.family import Family, FamilyMember, Membership
    from app.security.principal import Principal
    from app.services import documents, extract_llm
    from tests.test_documents import _ctx, _upload_bytes

    token, family, member = await _ctx(client, "parser-final-fence@example.com")
    response = await _upload_bytes(
        client, token, family, member, "report.txt", b"BP 128/82 mmHg", "text/plain"
    )
    ident, family_id, member_id = UUID(response.json()[0]["id"]), UUID(family), UUID(member)
    async with db.SessionLocal() as session:
        doc = await session.get(Document, ident)
        doc.text_ciphertext = doc.extraction_metadata_ciphertext = doc.llm_candidates_ciphertext = (
            None
        )
        doc.parse_status, doc.extracted_count = ParseStatus.pending, 0
        user_id = await session.scalar(
            select(Membership.user_id).where(Membership.family_id == family_id)
        )
        await session.commit()

    async def revoke():
        async with db.SessionLocal() as session:
            if change == "deleted":
                await session.execute(delete(Document).where(Document.id == ident))
            elif change == "authority":
                await session.execute(delete(Membership).where(Membership.family_id == family_id))
            elif change in ("family_erasure", "member_erasure"):
                row = await session.get(
                    Family if change == "family_erasure" else FamilyMember,
                    family_id if change == "family_erasure" else member_id,
                )
                row.erasure_requested_at = datetime.datetime.now(datetime.UTC)
            else:
                doc = await session.get(Document, ident)
                if change == "scan":
                    doc.scan_status = ScanStatus.pending
                else:
                    doc.exclude_from_processing = True
            await session.commit()

    if phase in ("parser", "candidates"):
        from app.services import parser_algorithms

        provider = documents if phase == "parser" else parser_algorithms
        name = "parse_document_isolated" if phase == "parser" else "extract_candidates_isolated"
        original = getattr(provider, name)

        async def parse(*args, **kwargs):
            result = await original(*args, **kwargs)
            await revoke()
            return result

        monkeypatch.setattr(provider, name, parse)
    else:

        async def second_read(*args, **kwargs):
            await revoke()
            return [], []

        monkeypatch.setattr(extract_llm, "llm_second_read_enabled", lambda: True)
        monkeypatch.setattr(extract_llm, "second_read", second_read)
    async with db.SessionLocal() as session:
        assert (
            await documents.parse_document(session, ident, Principal.user(str(user_id)))
            == ParseStatus.failed
        )
        await session.commit()
    async with db.SessionLocal() as session:
        stored = (
            await session.execute(
                select(
                    Document.text_ciphertext,
                    Document.extraction_metadata_ciphertext,
                    Document.llm_candidates_ciphertext,
                    Document.extracted_count,
                ).where(Document.id == ident)
            )
        ).one_or_none()
        assert stored is None if change == "deleted" else stored == (None, None, None, 0)


@pytest.mark.security_foundation
@pytest.mark.parametrize("enabled", [True, False])
async def test_algorithm_health_refusal_has_no_parent_fallback(
    monkeypatch, refusing_parser_client, enabled
):
    from app.config import get_settings
    from app.services import health_import
    from app.services.parser_algorithms import parse_health_isolated
    from parser_runner.contract import ParserFailure

    monkeypatch.setattr(get_settings(), "parser_sandbox", enabled)

    def forbidden(*args, **kwargs):
        raise AssertionError("parent health parser invoked")

    for key in health_import.IMPORTERS:
        monkeypatch.setitem(health_import.IMPORTERS, key, forbidden)
    monkeypatch.setattr(health_import, "detect_format", forbidden)
    with pytest.raises(ParserFailure, match="parser_unavailable"):
        await parse_health_isolated(b"metric,value,date\n", family_id=UUID(int=1), format=None)


@pytest.mark.security_foundation
def test_no_parent_health_decoder_import():
    root = Path(__file__).resolve().parents[1]
    for path, _ in python_sources(root):
        if path.name in ("health_import.py", "sandbox_worker.py"):
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ImportFrom) and node.module == "app.services.health_import":
                assert not (
                    {"IMPORTERS", "detect_format", "parse_health"}
                    & {alias.name for alias in node.names}
                ), path


@pytest.mark.security_foundation
@pytest.mark.parametrize("entry", ["legacy", "preview"])
@pytest.mark.parametrize("outcome", ["success", "busy"])
async def test_api_health_algorithm_admission_evidence(
    client, monkeypatch, local_admission_evidence, request, entry, outcome
):
    import httpx

    from app.services import parser_client
    from tests.parser_runner_helpers import ScriptedTransport
    from tests.test_integrations_api import _auth, _ctx

    token, family, member = await _ctx(client, "health-admission@example.com")
    if outcome == "busy":
        refusing = parser_client.ParserClient(
            "http://parser-unit", "t" * 32, transport=ScriptedTransport()
        )

        async def refuse(*args, **kwargs):
            return httpx.Response(503, json={"detail": {"code": "parser_busy"}})

        monkeypatch.setattr(refusing.transport, "handle_async_request", refuse)
        monkeypatch.setattr(parser_client, "get_parser_client", lambda: refusing)
    path = f"/families/{family}/measurements/import" + ("/preview" if entry == "preview" else "")
    response = await client.post(
        path,
        headers=_auth(token),
        data={"member_id": member},
        files={"file": ("opaque", b"metric,value,date\nweight,80,2026-10-16\n", "text/csv")},
    )
    assert response.status_code == (503 if outcome == "busy" else 201), response.text
    if outcome == "busy":
        assert (
            response.json()["detail"]["code"] == "parser_busy"
            and response.headers["Retry-After"] == "1"
        )
    if local_admission_evidence is not None:
        from scripts.route_policy import OperationKey

        key = OperationKey(
            "POST",
            "/families/{family_id}/measurements/import"
            + ("/preview" if entry == "preview" else ""),
        )
        controls = (
            ("parser.admission",)
            if outcome == "busy"
            else ("parser.admission", "parser.health", "decoded-limit")
        )
        for control in controls:
            assert ("api", control, key) in local_admission_evidence.observations[
                request.node.nodeid
            ]
        assert not local_admission_evidence.violations


@pytest.mark.security_foundation
@pytest.mark.parametrize("case", ["family", "operation", "limits", "format"])
async def test_algorithm_health_reservation_rejects_mismatch_before_submission(case):
    from dataclasses import replace
    from types import SimpleNamespace

    from app.services.parser_algorithms import health_header, parse_health_isolated
    from parser_runner.contract import JobLimits, Operation, ParserFailure

    header = health_header(UUID(int=1), "csv")
    if case == "family":
        header = replace(header, family_id=UUID(int=2))
    elif case == "operation":
        header = replace(header, operation=Operation.route_import, algorithm_options=None)
    elif case == "limits":
        header = replace(header, limits=JobLimits(input_file_bytes=1, input_total_bytes=1))
    else:
        header = replace(header, algorithm_options={"format": "garmin"})
    with pytest.raises(ParserFailure, match="invalid_request"):
        await parse_health_isolated(
            b"metric,value,date\n",
            family_id=UUID(int=1),
            format="csv",
            reservation=SimpleNamespace(header=header),
        )


@pytest.mark.security_foundation
@pytest.mark.parametrize("operation", ["candidates", "voice_member", "voice_parse"])
async def test_candidate_voice_refusal_has_no_parent_fallback(
    refusing_parser_client, monkeypatch, operation
):
    from datetime import UTC, datetime
    from uuid import UUID

    from app.services import extract, parser_algorithms, voice_intent
    from parser_runner.contract import ParserFailure

    def forbidden(*args, **kwargs):
        pytest.fail("parent grammar invoked")

    monkeypatch.setattr(extract, "extract_candidates", forbidden)
    monkeypatch.setattr(voice_intent, "detect_member", forbidden)
    monkeypatch.setattr(voice_intent, "parse_actions", forbidden)
    with pytest.raises(ParserFailure, match="parser_unavailable"):
        if operation == "candidates":
            await parser_algorithms.extract_candidates_isolated(
                "Weight 82 kg", family_id=UUID(int=1)
            )
        elif operation == "voice_member":
            await parser_algorithms.resolve_voice_member_isolated(
                "weight 82 kg", [], family_id=UUID(int=1)
            )
        else:
            await parser_algorithms.parse_voice_isolated(
                ("weight 82 kg",),
                family_id=UUID(int=1),
                supplements=[],
                members=[],
                custom_metrics=[],
                now=datetime(2026, 10, 16, 12, tzinfo=UTC),
                unit_system="metric",
                temperature_unit="C",
            )


@pytest.mark.security_foundation
@pytest.mark.parametrize("entry", ["voice", "extract", "lab-extract"])
async def test_candidate_voice_api_admission_evidence(
    client, entry, local_admission_evidence, request
):
    from scripts.route_policy import OperationKey
    from tests.test_documents import _auth, _ctx, _upload_bytes

    token, family, member = await _ctx(client, "candidate-voice-admission@example.com")
    if entry == "voice":
        path = "/families/{family_id}/voice-intent"
        response = await client.post(
            f"/families/{family}/voice-intent", json={"text": "weight 82 kg"}, headers=_auth(token)
        )
        assert response.status_code == 200, response.text
        assert response.json()["value"] == 82
        controls = ("parser.admission", "parser.voice_member", "parser.voice")
    else:
        upload = await _upload_bytes(
            client,
            token,
            family,
            member,
            "report.txt",
            b"Weight 82 kg\nSodium 142 mmol/L",
            "text/plain",
        )
        ident = upload.json()[0]["id"]
        path = "/families/{family_id}/documents/{document_id}/" + entry
        response = await client.post(
            f"/families/{family}/documents/{ident}/{entry}", headers=_auth(token)
        )
        assert response.status_code == 200, response.text
        assert response.json()["candidates"][0]["value"] == (82 if entry == "extract" else 142)
        controls = ("parser.admission", "parser.candidates")
    if local_admission_evidence is not None:
        observed = local_admission_evidence.observations[request.node.nodeid]
        for control in (*controls, "decoded-limit"):
            assert ("api", control, OperationKey("POST", path)) in observed
        assert not local_admission_evidence.violations


@pytest.mark.security_foundation
@pytest.mark.parametrize("path", ["app/services/image_sanitize.py", "app/export/dicom_preview.py"])
def test_preview_adapters_have_no_parent_decoder_or_subprocess(path):
    tree = ast.parse((Path(__file__).resolve().parents[1] / path).read_text())
    imports = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    imports.update(
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    )
    assert not any(
        name
        and name.startswith(
            (
                "PIL",
                "pydicom",
                "numpy",
                "subprocess",
                "app.services.image_worker",
                "app.export.dicom_preview_worker",
            )
        )
        for name in imports
    )
    assert "sanitize_image_sandboxed" not in {
        node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)
    }


@pytest.mark.security_foundation
async def test_api_image_admission_evidence(client):
    from tests.test_food_estimate import _jpeg_with_gps
    from tests.test_malware_scan import _auth, _ctx

    token, unit, member = await _ctx(client, "image-admission@example.com")
    response = await client.post(
        f"/families/{unit}/meal-photos",
        headers=_auth(token),
        data={"member_id": member, "logged_on": "2026-10-16", "meal": "lunch"},
        files={"file": ("meal.jpg", _jpeg_with_gps(40, 20), "image/jpeg")},
    )
    assert response.status_code == 201, response.text


@pytest.mark.security_foundation
async def test_api_dicom_admission_evidence(client):
    from tests.test_viewer_previews import test_slices_render_to_png_the_boot_payload_names

    await test_slices_render_to_png_the_boot_payload_names(client)


@pytest.mark.parametrize(
    "data",
    [
        b"A" * 70_000 + b"\nBP 128/82 mmHg\n",
        b"word " * 14_000 + b"\rBP 128/82 mmHg",  # one line for the reader's limit
        b"BP 128/82 mmHg\n" + b"word " * 900_000,  # as long as a text can be
    ],
    ids=["no spaces", "CR rows", "longest text"],
)
async def test_one_very_long_line_does_not_cost_a_document_its_readings(
    client, configured_parser_client, data
):
    import app.db as db
    from app.models.document import ParseStatus
    from app.security.principal import Principal
    from app.services import documents
    from tests.test_documents import _ctx, _upload_bytes

    token, family, member = await _ctx(client, "parser-long-line@example.com")
    response = await _upload_bytes(client, token, family, member, "long.txt", data, "text/plain")
    ident = UUID(response.json()[0]["id"])
    async with db.SessionLocal() as session:
        status = await documents.parse_document(session, ident, Principal.worker("long line"))
        await session.commit()
    assert status == ParseStatus.parsed
    review = await client.post(
        f"/families/{family}/documents/{ident}/extract",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert review.status_code == 200, review.text
    assert [(c["value"], c["value2"]) for c in review.json()["candidates"]] == [(128, 82)]


async def test_a_refused_or_killed_candidate_reader_still_raises(
    configured_parser_client, monkeypatch
):
    """The runner reports a killed job as a limit too: never "read, and nothing found"."""
    from app.services import parser_algorithms, parser_client
    from parser_runner.contract import ParserCode, ParserFailure

    async def killed(*args, **kwargs):
        raise ParserFailure(ParserCode.input_limit_exceeded)

    monkeypatch.setattr(parser_client.ClientReservation, "execute", killed)
    with pytest.raises(ParserFailure, match="input_limit_exceeded"):
        await parser_algorithms.extract_candidates_isolated("text", family_id=UUID(int=1))


def test_only_a_line_past_the_readers_limit_is_skipped():
    from app.services.parser_algorithms import readable_lines

    long, gap = "word " * 14_000, "-" * 250
    assert readable_lines("a\r\nb\n") == "a\r\nb\n"
    assert readable_lines(f"a\n{long}\nb") == f"a\n{gap}\nb"
    assert readable_lines(f"{long}\rGlucose 95 mg/dL") == f"{gap}\nGlucose 95 mg/dL"
    rows = "Glucose 95 mg/dL\r" * 5_000  # rows that end in CR alone are not one long line
    assert readable_lines(rows) == ("Glucose 95 mg/dL\n" * 5_000)[:-1]


def test_text_around_a_skipped_line_is_never_read_as_one():
    from app.services.extract import extract_lab_results, extract_measurements
    from app.services.parser_algorithms import readable_lines

    long = "word " * 14_000
    split = readable_lines(f"Heart rate\n{long}\n95 mL contrast given")
    assert extract_measurements(split) == []
    alone = extract_lab_results("Potassium 5.4 mmol/L")
    split = readable_lines(f"Potassium 5.4 mmol/L\n{long}\n(3.5 - 5.0)")
    assert [(c.value, c.ref_low) for c in extract_lab_results(split)] == [
        (c.value, c.ref_low) for c in alone
    ]


async def test_stored_suggestions_stay_when_the_text_is_one_long_line(configured_parser_client):
    from app.services.parser_algorithms import review_candidates_isolated
    from parser_runner.algorithms import candidate_json

    weight = {"metric_type": "weight", "value": 70, "value2": None, "unit": "kg", "label": "70 kg"}
    payload = candidate_json({"measurements": [{**weight, "source": "llm", "confidence": 0.5}]})
    found = await review_candidates_isolated("word " * 14_000, payload, family_id=UUID(int=1))
    assert [c.value for c in found.measurements] == [70]


async def test_a_document_without_text_has_no_suggestions(configured_parser_client):
    from app.services.parser_algorithms import extract_candidates_isolated

    result = await extract_candidates_isolated("", family_id=UUID(int=1))
    assert (result.measurements, result.labs) == ((), ())


@pytest.mark.parametrize(
    ("method", "total", "text", "pages", "expected"),
    [
        ("ocr", 8, "the local OCR text", 5, "the local OCR text"),
        ("ocr", 8, "local text", 8, "vision"),
        ("ocr", 8, "", 5, "vision"),
        ("unknown", None, "Page 1", 5, "vision"),
        (
            "unknown",
            None,
            "the local OCR text",
            5,
            "the local OCR text",
        ),  # a damaged PDF: how many is unknown
        ("ocr", None, "local text", 1, "vision"),  # a photo
    ],
)
async def test_vision_text_never_replaces_more_pages_than_it_read(
    monkeypatch, method, total, text, pages, expected
):
    from types import SimpleNamespace

    from app.services import documents, parser_algorithms
    from app.services.blob_codec import compress_blob
    from app.services.extract import CandidateResult
    from app.services.sandbox import ExtractionCoverage, ParsedDocument

    async def parse(*args, **kwargs):
        coverage = ExtractionCoverage(method=method, pages_total=total, pages_read=4)
        return ParsedDocument(text, (b"png",) * pages, coverage)

    async def vision(rendered, redis=None):
        return "vision" if rendered else ""

    async def candidates(*args, **kwargs):
        return CandidateResult((), (), None)

    monkeypatch.setattr(documents, "parse_document_isolated", parse)
    monkeypatch.setattr(documents, "vision_read", vision)
    monkeypatch.setattr(documents, "vision_ocr_available", lambda: True)
    monkeypatch.setattr(parser_algorithms, "extract_candidates_isolated", candidates)
    revision = SimpleNamespace(file_revision=SimpleNamespace(family_id=UUID(int=1)))
    snapshot = documents.DocumentParseSnapshot(
        revision, compress_blob(b"%PDF"), "application/pdf", "scan.pdf"
    )
    assert (await documents.prepare_document_parse(snapshot)).text == expected


async def test_a_buckets_own_error_reads_as_a_storage_outage(monkeypatch):
    from types import SimpleNamespace

    from app.services import documents

    class Store:
        async def get(self, ref):
            raise RuntimeError("EndpointConnectionError")

    monkeypatch.setattr(documents, "blob_store_for", lambda backend: Store())
    row = SimpleNamespace(file_available=True, storage_backend="s3", storage_ref="family/a.bin")
    with pytest.raises(OSError, match="blob store unavailable"):
        await documents.load_document_blob(None, row)  # type: ignore[arg-type]


@pytest.mark.parametrize("outage", ["network", "key service", "storage", "missing", "refused"])
async def test_an_outage_is_retried_and_a_missing_or_refused_file_is_a_failed_parse(
    client, configured_parser_client, monkeypatch, outage
):
    import httpx
    from fastapi import HTTPException

    import app.db as db
    from app.models.document import ParseStatus
    from app.security.principal import Principal
    from app.services import documents
    from app.services.blobstore import BlobNotFound
    from tests.test_documents import _ctx, _upload_bytes

    error: Exception = {
        "network": httpx.ConnectError("synthetic"),
        "key service": HTTPException(503),
        "storage": OSError("synthetic"),
        "missing": BlobNotFound("synthetic"),
        "refused": PermissionError("synthetic"),
    }[outage]
    token, family, member = await _ctx(client, "parser-outage@example.com")
    response = await _upload_bytes(
        client, token, family, member, "report.txt", b"BP 128/82 mmHg", "text/plain"
    )
    ident = UUID(response.json()[0]["id"])

    async def down(*args):
        raise error

    monkeypatch.setattr(documents, "load_document_blob", down)
    async with db.SessionLocal() as session:
        parse = documents.parse_document(
            session, ident, Principal.worker("outage"), retry_transient=True
        )
        if outage in ("missing", "refused"):
            assert await parse == ParseStatus.failed
        else:
            with pytest.raises(type(error)):
                await parse
