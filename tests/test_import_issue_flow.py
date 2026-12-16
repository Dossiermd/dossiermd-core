"""Import issues across real HTTP authority, framed runner results, staging and writes."""

import json
import re
import uuid

import httpx
import pytest
from sqlalchemy import func, select

from app.services.health_import import FORMAT_LABELS, parse_health
from app.services.parser_algorithms import health_header
from parser_runner.algorithms import encode_health
from tests.account_acceptance import valid_acceptance
from tests.import_issue_fixtures import (
    EXPECTED_SAMPLE_BYTES,
    EXPECTED_SAMPLE_TUPLES,
    FORMAT_FIXTURES,
    ROW_8_CSV,
)
from tests.parser_runner_helpers import ScriptedTransport

pytestmark = pytest.mark.security_foundation
HTTP_PATHS = [("/measurements/import/preview", "format", 201), ("/measurements/import", "fmt", 201)]
ROW_8_ISSUE = {
    "row": 8,
    "column": "Value",
    "code": "not_number",
    "value": "abc",
    "message": "Row 8: 'abc' isn't a number.",
}


@pytest.mark.parametrize(
    "path",
    [
        "web/src/lib/importPreview.test.ts",
        "web/src/components/ImportPreviewCard.test.tsx",
        "android/app/src/test/java/com/dossiermd/ImportPreviewTest.kt",
        "android/app/src/test/java/com/dossiermd/ui/ImportPreviewScreenshotTest.kt",
        "ios/DossierMDTests/ImportPreviewTests.swift",
    ],
)
def test_warning_only_client_fixture_matches_backend_message_codec(path):
    """Pin the fixtures exercised by the clients to the parser's actual warning vocabulary."""
    from pathlib import Path

    from app.schemas import ImportPreviewOut
    from app.services.measurement_import import (
        _decode_messages,
        _encode_messages,
        safe_import_messages,
    )
    from app.services.parser_limits import STOP_WARNING, TAIL_WARNING

    text = (Path(__file__).resolve().parents[1] / path).read_text()
    fixture = text.split("warningPreviewJSON =", 1)[1]
    wire, _ = json.JSONDecoder().raw_decode(fixture[fixture.index("{") :])
    preview = ImportPreviewOut.model_validate(wire)
    expected = [
        STOP_WARNING,
        TAIL_WARNING,
        "only the first 10000 new readings will be imported (10000 more are ready for a second import)",
    ]
    assert preview.warnings == expected
    assert (
        preview.rows,
        preview.staged,
        preview.duplicates,
        preview.skipped,
        preview.truncated,
    ) == (10000, 10000, 0, 0, 10000)
    for issues in (None, []):
        messages = safe_import_messages(preview.warnings + preview.errors, issues)
        assert messages.warnings == expected
        assert messages.issues == messages.errors == []
        restored = _decode_messages(_encode_messages(messages.warnings, [], [], messages.issues))
        assert restored.warnings == expected and restored.issues == restored.errors == []


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


async def _ctx(client, email):
    response = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": "Import fixture",
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert response.status_code == 201, response.text
    token = response.json()["access_token"]
    me = (await client.get("/me", headers=_auth(token))).json()
    unit = me["units"][0]["id"]
    members = (await client.get(f"/families/{unit}/members", headers=_auth(token))).json()
    member = next(m["id"] for m in members if m["is_self"])
    return token, unit, member


def _scripted(monkeypatch, unit, data, fmt="csv"):
    from app.services import parser_client

    result = parse_health(data, format=fmt)
    transport = ScriptedTransport(
        result=b"".join(encode_health(result, health_header(uuid.UUID(unit), fmt)))
    )
    parser = parser_client.ParserClient("http://parser-unit", "t" * 32, transport=transport)
    monkeypatch.setattr(parser_client, "get_parser_client", lambda: parser)
    return transport


async def _upload(
    client, token, unit, member, data, path="/measurements/import/preview", form="format", fmt="csv"
):
    return await client.post(
        f"/families/{unit}{path}",
        headers=_auth(token),
        data={"member_id": member, form: fmt},
        files={"file": ("fixture.dat", data, "application/octet-stream")},
    )


async def _commit(client, token, unit, run):
    return await client.post(
        f"/families/{unit}/measurements/import/{run}/commit",
        headers=_auth(token),
    )


async def _no_writes():
    import app.db as db
    from app.models.import_run import ImportRun
    from app.models.measurement import HealthDataSource, Measurement

    async with db.SessionLocal() as session:
        for model in (ImportRun, Measurement, HealthDataSource):
            assert await session.scalar(select(func.count()).select_from(model)) == 0


@pytest.mark.parametrize("path,form,status", HTTP_PATHS)
async def test_isolated_health_issue_reaches_both_http_routes(
    client, monkeypatch, path, form, status, caplog
):
    token, unit, member = await _ctx(client, "s08-row@example.com")
    transport = _scripted(monkeypatch, unit, ROW_8_CSV)
    response = await _upload(client, token, unit, member, ROW_8_CSV, path, form)
    assert response.status_code == status, response.text
    data = response.json()
    assert data["issues"] == [ROW_8_ISSUE]
    assert data["errors"] == [ROW_8_ISSUE["message"]]
    assert data["skipped"] == 1
    if form == "format":
        assert (data["rows"], data["staged"]) == (6, 6)
    else:
        assert data["created"] == 6
    assert transport.job_ids, "request bypassed the framed parser client"
    # As a token: "abc" is also a substring of hex request/resource ids in the log.
    assert not re.search(r"\babc\b", caplog.text)


@pytest.mark.parametrize("path,form,status", HTTP_PATHS)
async def test_csv_source_line_and_secondary_value_reach_both_http_routes(
    client, monkeypatch, path, form, status
):
    token, unit, member = await _ctx(client, "s08-source-lines@example.com")
    source = (
        b"metric,value,value2,unit,date,notes\r\n\r\n"
        b'weight,70,,kg,2026-10-16T12:00:00Z,"first\r\nsecond"\r\n\r\n'
        b'weight,70,abc,kg,2026-10-16T12:01:00Z,"bad\r\nrecord"'
    )
    _scripted(monkeypatch, unit, source)
    response = await _upload(client, token, unit, member, source, path, form)
    assert response.status_code == status, response.text
    data = response.json()
    assert data["issues"] == [
        {
            "row": 6,
            "column": "Value",
            "code": "not_number",
            "value": "abc",
            "message": "Row 6: 'abc' isn't a number.",
        }
    ]
    assert data["errors"] == ["Row 6: 'abc' isn't a number."]
    assert data["skipped"] == 1
    if form == "format":
        assert (data["rows"], data["staged"], data["duplicates"], data["truncated"]) == (1, 1, 0, 0)
    else:
        assert (data["created"], data["duplicates"]) == (1, 0)


@pytest.mark.parametrize("path,form,status", HTTP_PATHS)
async def test_row_8_issue_and_legacy_route_are_safe(
    client, monkeypatch, path, form, status, caplog
):
    import app.db as db
    from app.audit.log import AUDIT_FIXED_REASON
    from app.models.audit import AuditAction, AuditLog

    token, unit, member = await _ctx(client, "s08-safe@example.com")
    data = ROW_8_CSV + b"weight,/srv/PHI_SENTINEL.xml,kg,2026-10-16T12:07:00Z,fixture\n"
    _scripted(monkeypatch, unit, data)
    response = await _upload(client, token, unit, member, data, path, form)
    assert response.status_code == status, response.text
    body = response.json()
    assert body["issues"][0] == ROW_8_ISSUE
    assert body["issues"][1] == {
        "row": 9,
        "column": "Value",
        "code": "not_number",
        "value": None,
        "message": "Row 9: enter a number.",
    }
    assert body["skipped"] == 2
    for sentinel in ("PHI_SENTINEL", "/srv/", "ValueError", "<Record>"):
        assert sentinel not in response.text + caplog.text
    async with db.SessionLocal() as session:
        audits = list(
            await session.scalars(select(AuditLog).where(AuditLog.family_id == uuid.UUID(unit)))
        )
    action = AuditAction.import_run_create if form == "format" else AuditAction.measurement_create
    assert any(row.action == action for row in audits)
    for row in audits:
        # The audit writer admits only its closed count template or fixed reason here.
        expected = {
            AuditAction.key_unwrap: "1 key unwrap",
            AuditAction.measurement_create: "bulk create 6 measurements",
        }.get(row.action, AUDIT_FIXED_REASON)
        assert row.reason == expected
        assert not re.search(r"\babc\b", json.dumps([row.resource, row.reason, row.evidence_ids]))


@pytest.mark.parametrize("path,form,status", HTTP_PATHS)
@pytest.mark.parametrize(
    "code,http_status", [("input_limit_exceeded", 413), ("parser_unavailable", 503)]
)
@pytest.mark.parametrize("enabled", [False, True])
async def test_parser_refusal_does_not_stage_or_fallback(
    client,
    monkeypatch,
    path,
    form,
    status,
    code,
    http_status,
    enabled,
):
    from app.config import get_settings
    from app.services import health_import, parser_client
    from parser_runner.contract import frame, metadata

    token, unit, member = await _ctx(client, "s08-refused@example.com")
    transport = ScriptedTransport(result=frame(metadata({"type": "failure", "code": code})))
    parser = parser_client.ParserClient("http://parser-unit", "t" * 32, transport=transport)
    monkeypatch.setattr(parser_client, "get_parser_client", lambda: parser)
    monkeypatch.setattr(get_settings(), "parser_sandbox", enabled)

    def forbidden(*args, **kwargs):
        pytest.fail("parent executed a decoder or format sniffer")

    for name in ("parse_health", "detect_format", "_detect_prefix", "_bytes_parser"):
        monkeypatch.setattr(health_import, name, forbidden)
    for fmt in FORMAT_FIXTURES:
        monkeypatch.setattr(health_import, f"parse_{fmt}", forbidden)
        monkeypatch.setitem(health_import.IMPORTERS, fmt, forbidden)
        monkeypatch.setitem(health_import._CHUNK_IMPORTERS, fmt, forbidden)
    response = await _upload(client, token, unit, member, ROW_8_CSV, path, form)
    assert response.status_code == http_status, response.text
    assert response.json()["detail"]["code"] == code
    await _no_writes()


@pytest.mark.parametrize("fmt", FORMAT_FIXTURES)
async def test_seven_formats_preview_commit_reimport_keeps_semantics(client, monkeypatch, fmt):
    import app.db as db
    from app.models.import_run import ImportRun
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal
    from app.services.measurement_import import _decode_messages

    token, unit, member = await _ctx(client, f"s08-{fmt.replace('_', '-')}@example.com")
    _scripted(monkeypatch, unit, FORMAT_FIXTURES[fmt], fmt)
    response = await _upload(client, token, unit, member, FORMAT_FIXTURES[fmt], fmt=fmt)
    assert response.status_code == 201, response.text
    preview = response.json()
    assert tuple(preview[k] for k in ("rows", "staged", "duplicates", "skipped", "truncated")) == (
        1,
        1,
        0,
        0,
        0,
    )
    assert preview["issues"] == []
    user = (await client.get("/me", headers=_auth(token))).json()["id"]
    async with db.SessionLocal() as session:
        run = await session.get(ImportRun, uuid.UUID(preview["run_id"]))
        await session.refresh(run, ["staged_ciphertext", "errors_ciphertext"])
        async with open_family_cipher(
            session, uuid.UUID(unit), Principal.user(user), reason="test import payload"
        ) as cipher:
            assert (
                cipher.decrypt(run.staged_ciphertext, context=run.aad_context("staged_ciphertext"))
                == EXPECTED_SAMPLE_BYTES[fmt]
            )
            assert (
                _decode_messages(
                    cipher.decrypt(
                        run.errors_ciphertext, context=run.aad_context("errors_ciphertext")
                    )
                ).issues
                == []
            )
    committed = await _commit(client, token, unit, preview["run_id"])
    assert committed.status_code == 200, committed.text
    assert tuple(
        committed.json()[k]
        for k in ("rows", "created", "duplicates", "skipped", "truncated", "rejected_count")
    ) == (1, 1, 0, 0, 0, 0)

    async def read():
        rows = (
            await client.get(
                f"/families/{unit}/measurements",
                headers=_auth(token),
                params={"member_id": member, "start": "2026-10-16", "end": "2026-10-17"},
            )
        ).json()
        sources = (
            await client.get(
                f"/families/{unit}/health-sources",
                headers=_auth(token),
                params={"member_id": member},
            )
        ).json()
        assert len(rows) == len(sources) == 1
        source = sources[0]
        assert source["kind"] == "file_import"
        assert source["external_id"] == f"file_import:{fmt}"
        assert source["label"] == FORMAT_LABELS[fmt] + " · file import"
        assert source["reading_count"] == 1
        row = rows[0]
        assert row["source_id"] == source["id"] and row["source"] == "health_app"
        metric, value, value2, unit_value, notes = EXPECTED_SAMPLE_TUPLES[fmt]
        from app.models.measurement import Measurement

        async with db.SessionLocal() as session:
            stored = await session.scalar(
                select(Measurement).where(
                    Measurement.family_id == uuid.UUID(unit),
                    Measurement.id == uuid.UUID(row["id"]),
                )
            )
            async with open_family_cipher(
                session, uuid.UUID(unit), Principal.user(user), reason="Action recorded."
            ) as cipher:
                original = json.loads(
                    cipher.decrypt(
                        stored.value_ciphertext, context=stored.aad_context("value_ciphertext")
                    )
                )
        projection = {k: row[k] for k in ("metric_type", "notes", "custom_metric", "source")}
        projection.update(
            original_value=original["value"],
            original_value2=original["value2"],
            original_unit=stored.original_unit,
            source_format=source["external_id"],
        )
        assert projection == {
            "metric_type": metric,
            "original_value": value,
            "original_value2": value2,
            "original_unit": unit_value,
            "notes": notes,
            "custom_metric": None,
            "source": "health_app",
            "source_format": f"file_import:{fmt}",
        }
        if metric == "blood_pressure":
            assert (row["value"], row["value2"]) == (128, 82)
            assert (preview["series"][0]["min_value"], preview["series"][0]["min_value2"]) == (
                128,
                82,
            )
        return json.dumps(projection, sort_keys=True), source["id"]

    before = await read()
    again = (await _upload(client, token, unit, member, FORMAT_FIXTURES[fmt], fmt=fmt)).json()
    assert tuple(again[k] for k in ("rows", "staged", "duplicates", "skipped", "truncated")) == (
        1,
        0,
        1,
        0,
        0,
    )
    again_run = await _commit(client, token, unit, again["run_id"])
    assert again_run.status_code == 200 and again_run.json()["created"] == 0
    assert await read() == before


async def test_warning_only_capped_import_commits_and_continues_without_counting_tail(
    client, monkeypatch
):
    import app.db as db
    from app.api import measurement
    from app.models.import_run import ImportRun
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal
    from app.services import parser_limits
    from app.services.measurement_import import _decode_messages

    token, unit, member = await _ctx(client, "s08-warning-commit@example.com")
    monkeypatch.setattr(parser_limits, "MAX_PARSE_ROWS", 3)
    monkeypatch.setattr(measurement, "MAX_IMPORT_ROWS", 2)
    transport = _scripted(monkeypatch, unit, ROW_8_CSV)
    source_ids = set()
    for counts in ((2, 2, 0, 0, 1), (3, 1, 2, 0, 0), (3, 0, 3, 0, 0)):
        response = await _upload(client, token, unit, member, ROW_8_CSV)
        assert response.status_code == 201, response.text
        preview = response.json()
        assert (
            tuple(preview[k] for k in ("rows", "staged", "duplicates", "skipped", "truncated"))
            == counts
        )
        assert preview["issues"] == preview["errors"] == []
        assert preview["warnings"][:2] == [
            "stopped after 20000 readings (very large export)",
            "Additional input was not counted; split the file to import the rest.",
        ]
        # Commit must neither decode diagnostics nor reparse the upload.
        async with db.SessionLocal() as session:
            run = await session.get(ImportRun, uuid.UUID(preview["run_id"]))
            await session.refresh(run, ["errors_ciphertext"])
            encrypted_messages = run.errors_ciphertext
        jobs_before_commit = list(transport.job_ids)
        with monkeypatch.context() as commit_patch:
            from app.services import measurement_import, parser_algorithms

            def forbidden(*args, **kwargs):
                pytest.fail("commit attempted to parse input or decode diagnostic messages")

            commit_patch.setattr(measurement_import, "_decode_messages", forbidden)
            commit_patch.setattr(parser_algorithms, "parse_health_isolated", forbidden)
            committed = await _commit(client, token, unit, preview["run_id"])
        assert committed.status_code == 200, committed.text
        completed = committed.json()
        assert (
            tuple(completed[k] for k in ("rows", "created", "duplicates", "skipped", "truncated"))
            == counts
        )
        assert completed["status"] == "completed" and completed["rejected_count"] == 0
        source_ids.add(completed["source_id"])
        assert transport.job_ids == jobs_before_commit
        async with db.SessionLocal() as session:
            run = await session.get(ImportRun, uuid.UUID(preview["run_id"]))
            await session.refresh(run, ["staged_ciphertext", "errors_ciphertext"])
            assert run.staged_ciphertext == b""
            assert run.errors_ciphertext == encrypted_messages
            async with open_family_cipher(
                session, uuid.UUID(unit), Principal.worker("test"), reason="Action recorded."
            ) as cipher:
                messages = _decode_messages(
                    cipher.decrypt(
                        run.errors_ciphertext, context=run.aad_context("errors_ciphertext")
                    )
                )
            assert messages.warnings == preview["warnings"]
            assert messages.issues == messages.errors == []
    sources = (await client.get(f"/families/{unit}/health-sources", headers=_auth(token))).json()
    assert len(sources) == 1 and source_ids == {sources[0]["id"]}
    assert sources[0]["reading_count"] == 3
    assert sources[0]["external_id"] == "file_import:csv"
    rows = (await client.get(f"/families/{unit}/measurements", headers=_auth(token))).json()
    assert len(rows) == 3
    assert all(
        (row["value"], row["value2"], row["source"]) == (128, 82, "health_app") for row in rows
    )
    audit_path = f"/families/{unit}/audit?action=key_unwrap&limit=500"
    before = (await client.get(audit_path, headers=_auth(token))).json()
    history = await client.get(f"/families/{unit}/import-runs", headers=_auth(token))
    assert history.status_code == 200
    assert len(history.json()["runs"]) == 3
    assert not {"issues", "warnings", "errors", "series"} & history.json()["runs"][0].keys()
    assert (await client.get(audit_path, headers=_auth(token))).json() == before


async def test_capped_preview_preserves_operational_warning_without_false_issue(
    client, monkeypatch
):
    from app.api import measurement
    from app.services import parser_limits

    token, unit, member = await _ctx(client, "s08-capped@example.com")
    monkeypatch.setattr(parser_limits, "MAX_PARSE_ROWS", 3)
    monkeypatch.setattr(measurement, "MAX_IMPORT_ROWS", 2)
    _scripted(monkeypatch, unit, ROW_8_CSV)
    response = await _upload(client, token, unit, member, ROW_8_CSV)
    assert response.status_code == 201, response.text
    preview = response.json()
    assert (preview["rows"], preview["staged"], preview["skipped"], preview["truncated"]) == (
        2,
        2,
        0,
        1,
    )
    assert preview["issues"] == preview["errors"] == []
    assert preview["warnings"] == [
        parser_limits.STOP_WARNING,
        parser_limits.TAIL_WARNING,
        "only the first 2 new readings will be imported (1 more are ready for a second import)",
    ]


async def test_legacy_cap_warnings_precede_25_diagnostics(client, monkeypatch):
    from app.services import parser_limits

    token, unit, member = await _ctx(client, "s08-legacy-cap@example.com")
    monkeypatch.setattr(parser_limits, "MAX_PARSE_ROWS", 40)
    data = b"metric,value,date\n" + b"weight,abc,2026-10-16\n" * 41
    _scripted(monkeypatch, unit, data)
    response = await _upload(client, token, unit, member, data, "/measurements/import", "fmt")
    assert response.status_code == 201, response.text
    result = response.json()
    assert (result["created"], result["skipped"], len(result["issues"])) == (0, 40, 25)
    assert result["errors"][:2] == [parser_limits.STOP_WARNING, parser_limits.TAIL_WARNING]
    assert len(result["errors"]) == 25


async def test_late_duplicate_does_not_change_provenance(client, monkeypatch):
    token, unit, member = await _ctx(client, "s08-late@example.com")
    _scripted(monkeypatch, unit, FORMAT_FIXTURES["csv"])
    preview = (await _upload(client, token, unit, member, FORMAT_FIXTURES["csv"])).json()
    original = await client.post(
        f"/families/{unit}/measurements",
        headers=_auth(token),
        json={
            "member_id": member,
            "metric_type": "blood_pressure",
            "value": 128,
            "value2": 82,
            "unit": "mmHg",
            "measured_at": "2026-10-16T12:00:00Z",
            "notes": "original",
        },
    )
    assert original.status_code == 201, original.text
    before = (
        await client.get(
            f"/families/{unit}/measurements",
            headers=_auth(token),
            params={"member_id": member, "start": "2026-10-16", "end": "2026-10-17"},
        )
    ).json()
    response = await _commit(client, token, unit, preview["run_id"])
    assert response.status_code == 200, response.text
    assert (response.json()["created"], response.json()["duplicates"]) == (0, 1)
    rows = (
        await client.get(
            f"/families/{unit}/measurements",
            headers=_auth(token),
            params={"member_id": member, "start": "2026-10-16", "end": "2026-10-17"},
        )
    ).json()
    assert rows == before
    assert len(rows) == 1 and rows[0]["id"] == original.json()["id"]
    assert (rows[0]["value"], rows[0]["value2"], rows[0]["notes"], rows[0]["source_id"]) == (
        128,
        82,
        "original",
        None,
    )


async def test_issue_preview_rejects_foreign_family_and_viewer(client, monkeypatch, mail):
    from tests.invitation_helpers import complete_invite_signup

    owner, unit, member = await _ctx(client, "s08-owner@example.com")
    foreign, other_unit, other_member = await _ctx(client, "s08-foreign@example.com")
    _scripted(monkeypatch, unit, ROW_8_CSV)
    denial = await _upload(client, owner, unit, other_member, ROW_8_CSV)
    assert denial.status_code == 404, denial.text
    preview = (await _upload(client, owner, unit, member, ROW_8_CSV)).json()
    denial = await _commit(client, foreign, other_unit, preview["run_id"])
    assert denial.status_code == 404
    invite = await client.post(
        f"/units/{unit}/invitations",
        headers=_auth(owner),
        json={"email": "s08-viewer@example.com", "role": "viewer"},
    )
    assert invite.status_code == 201, invite.text
    accepted = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-accept",
        body={
            "acceptance": valid_acceptance(),
            "token": invite.json()["token"],
            "password": "correct horse battery staple",
            "display_name": "Viewer",
            "country": "GB",
        },
    )
    assert accepted.status_code == 201, accepted.text
    viewer = accepted.json()["access_token"]
    denied = await _upload(client, viewer, unit, member, ROW_8_CSV)
    assert denied.status_code == 404
    assert denied.json() == {"detail": "feature not available"}
    # The locked source-write gate hides families without write authority.
    denial = await _commit(client, viewer, unit, preview["run_id"])
    assert denial.status_code == 404, denial.text
    assert denial.json() == {"detail": "family not found"}
    assert (await client.get(f"/families/{unit}/measurements", headers=_auth(owner))).json() == []
    assert (await client.get(f"/families/{unit}/health-sources", headers=_auth(owner))).json() == []


async def test_commit_save_failure_keeps_safe_failed_counts(client, monkeypatch):
    from app.main import app
    from app.services import measurement_import

    token, unit, member = await _ctx(client, "s08-save-failed@example.com")
    _scripted(monkeypatch, unit, ROW_8_CSV)
    preview = (await _upload(client, token, unit, member, ROW_8_CSV)).json()

    async def fail_write(*args, **kwargs):
        raise RuntimeError("synthetic write failure")

    monkeypatch.setattr(measurement_import, "create_measurements_bulk", fail_write)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    ) as transport:
        failed = await _commit(transport, token, unit, preview["run_id"])
    assert failed.status_code == 500
    runs = (await client.get(f"/families/{unit}/import-runs", headers=_auth(token))).json()["runs"]
    assert len(runs) == 1
    assert (runs[0]["status"], runs[0]["created"], runs[0]["rows"], runs[0]["skipped"]) == (
        "failed",
        0,
        6,
        1,
    )
    assert (await client.get(f"/families/{unit}/measurements", headers=_auth(token))).json() == []
    assert (await client.get(f"/families/{unit}/health-sources", headers=_auth(token))).json() == []


async def test_issue_payload_cannot_retarget_commit(client, monkeypatch):
    token, unit, member = await _ctx(client, "s08-target@example.com")
    other = await client.post(
        f"/families/{unit}/members", headers=_auth(token), json={"display_name": "Other"}
    )
    assert other.status_code == 201, other.text
    _scripted(monkeypatch, unit, ROW_8_CSV)
    preview = (await _upload(client, token, unit, member, ROW_8_CSV)).json()
    rejected = await client.post(
        f"/families/{unit}/measurements/import/{preview['run_id']}/commit",
        headers=_auth(token),
        json={"member_id": other.json()["id"], "canonical_value": 1},
    )
    assert rejected.status_code == 422
    assert (await _commit(client, token, unit, preview["run_id"])).status_code == 200
    assert (
        await client.get(
            f"/families/{unit}/measurements",
            headers=_auth(token),
            params={"member_id": other.json()["id"]},
        )
    ).json() == []


async def test_old_staged_sample_array_commits_without_issue_version(client, monkeypatch):
    import app.db as db
    from app.models.import_run import ImportRun
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal

    token, unit, member = await _ctx(client, "s08-old-stage@example.com")
    _scripted(monkeypatch, unit, FORMAT_FIXTURES["csv"])
    preview = (await _upload(client, token, unit, member, FORMAT_FIXTURES["csv"])).json()
    user = (await client.get("/me", headers=_auth(token))).json()["id"]
    async with db.SessionLocal() as session:
        run = await session.get(ImportRun, uuid.UUID(preview["run_id"]))
        async with open_family_cipher(
            session, uuid.UUID(unit), Principal.user(user), reason="test old import"
        ) as cipher:
            run.staged_ciphertext = cipher.encrypt(
                EXPECTED_SAMPLE_BYTES["csv"], context=run.aad_context("staged_ciphertext")
            )
            run.errors_ciphertext = cipher.encrypt(
                b'{"warnings":[],"errors":["row 8: ValueError PHI_SENTINEL"],"rejected":[]}',
                context=run.aad_context("errors_ciphertext"),
            )
        await session.commit()
    response = await _commit(client, token, unit, preview["run_id"])
    assert response.status_code == 200 and response.json()["created"] == 1
    rows = (
        await client.get(
            f"/families/{unit}/measurements",
            headers=_auth(token),
            params={"member_id": member, "start": "2026-10-16", "end": "2026-10-17"},
        )
    ).json()
    assert len(rows) == 1
    assert (rows[0]["value"], rows[0]["value2"], rows[0]["notes"]) == (128, 82, "fixture")
    assert rows[0]["source"] == "health_app" and rows[0]["source_id"] is not None
