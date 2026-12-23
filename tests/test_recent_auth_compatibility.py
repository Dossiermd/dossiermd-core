# ruff: noqa: F811
"""Enforced bulk downloads preserve artifacts and refuse previous clients safely."""

import datetime
import hashlib
import io
import zipfile
from types import SimpleNamespace

import pytest

from app.deps import get_redis
from app.main import app
from app.observability.metrics import METRICS
from tests.recent_auth_cases import clock, egress_actor, mint_receipt, receipt_store  # noqa: F401
from tests.window_counter import CountsInWindow

pytestmark = pytest.mark.asyncio
CASES = [
    "json",
    "fhir",
    "backup",
    "archive",
    "wrapped",
    "measurement_csv",
    "prepare_archive",
    "prepare_backup",
    "download_archive",
    "download_backup",
]


@pytest.fixture(autouse=True)
async def stable_export_inputs(client, egress_actor, monkeypatch):
    from app.backup import archive
    from app.export import portable
    from app.services import viewer_context

    class ExportDateTime(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            instant = datetime.datetime(2026, 10, 18, 12, tzinfo=datetime.UTC)
            return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)

    # Freeze only the builders' clock, keeping every ZIP member's content intact.
    export_clock = SimpleNamespace(**(vars(datetime) | {"datetime": ExportDateTime}))
    monkeypatch.setattr(archive, "datetime", export_clock)
    monkeypatch.setattr(portable, "datetime", export_clock)
    monkeypatch.setattr(viewer_context, "datetime", export_clock)
    root = f"/families/{egress_actor.family_id}"
    r = await client.post(
        root + "/records",
        headers=egress_actor.headers,
        json={
            "member_id": egress_actor.self_id,
            "record_type": "condition",
            "title": "Compatibility fixture",
            "occurred_on": "2026-10-17",
        },
    )
    assert r.status_code == 201, r.text
    r = await client.post(
        root + "/measurements",
        headers=egress_actor.headers,
        json={
            "member_id": egress_actor.self_id,
            "metric_type": "weight",
            "unit": "kg",
            "value": 81.25,
            "measured_at": "2026-10-17T12:00:00Z",
            "source": "manual",
        },
    )
    assert r.status_code == 201, r.text


def payload_bytes(response, case):
    if case != "wrapped":
        return response.content
    from app.export.archive_crypto import unwrap_stream

    plain = io.BytesIO()
    unwrap_stream(io.BytesIO(response.content), plain, "test-wrap-password")
    return plain.getvalue()


def assert_no_proof(response, headers, *, payload=None):
    parts = [response.content, *(k + b":" + v for k, v in response.headers.raw)]
    if payload is not None:
        parts.append(payload)
        if zipfile.is_zipfile(io.BytesIO(payload)):
            with zipfile.ZipFile(io.BytesIO(payload)) as z:
                parts.append(z.comment)
                for info in z.infolist():
                    parts.extend([info.filename.encode(), info.comment, info.extra, z.read(info)])
    forbidden = [b"x-step-up-token", b"step_up_token", b"recent-auth:v1:receipt:"]
    if token := headers.get("X-Step-Up-Token"):
        forbidden.extend(
            [token.lower().encode(), hashlib.sha256(token.encode()).hexdigest().encode()]
        )
    for part in parts:
        assert all(secret not in part.lower() for secret in forbidden)


def zip_contents(payload):
    with zipfile.ZipFile(io.BytesIO(payload)) as z:
        return z.comment, [
            (info.filename, hashlib.sha256(z.read(info)).hexdigest(), info.comment, info.extra)
            for info in z.infolist()
        ]


async def assert_matches_repeat(client, actor, headers, case, responses):
    if case.startswith(("prepare_", "download_")):
        baseline = [await client.get(responses[-1].request.url, headers=headers)]
    else:
        _, baseline = await exercise(client, actor, headers, case)
    actual = payload_bytes(responses[-1], case)
    expected = payload_bytes(baseline[-1], case)
    assert baseline[-1].status_code == 200
    for response in responses + baseline:
        assert_no_proof(response, headers)
    assert_no_proof(responses[-1], headers, payload=actual)
    assert_no_proof(baseline[-1], headers, payload=expected)
    assert responses[-1].headers["content-type"] == baseline[-1].headers["content-type"]
    if case in {"json", "fhir", "measurement_csv"}:
        assert actual == expected
    else:
        assert zip_contents(actual) == zip_contents(expected)


async def exercise(client, actor, headers, case):
    root = f"/families/{actor.family_id}"
    if case.startswith(("prepare_", "download_")):
        kind = case.split("_")[1]
        r = await client.post(root + "/exports", headers=headers, json={"kind": kind})
        assert r.status_code == 202, r.text
        assert r.json()["status"] == "ready", r.text
        # The inline worker builds a real artifact; also exercise the release adapter.
        result = await client.get(root + f"/exports/{r.json()['id']}/download", headers=headers)
        assert result.status_code == 200
        assert zipfile.is_zipfile(io.BytesIO(result.content))
        return kind, [r, result]
    route = (
        "/export?fmt=" + case
        if case in {"json", "fhir"}
        else (
            "/measurements/export.csv"
            if case == "measurement_csv"
            else "/archive"
            if case == "wrapped"
            else "/" + case
        )
    )
    r = await client.get(
        root + route,
        headers={
            **headers,
            **({"X-Archive-Passphrase": "test-wrap-password"} if case == "wrapped" else {}),
        },
    )
    assert r.status_code == 200, r.text
    if case in {"backup", "archive"}:
        assert zipfile.is_zipfile(io.BytesIO(r.content))
    elif case in {"json", "fhir"}:
        assert isinstance(r.json(), dict)
    elif case == "measurement_csv":
        assert "text/csv" in r.headers["content-type"]
    else:
        assert r.content and not zipfile.is_zipfile(io.BytesIO(r.content))
    return ("archive" if case == "wrapped" else case), [r]


async def target(client, actor, headers, case):
    root = f"/families/{actor.family_id}"
    if case.startswith("download_"):
        _, responses = await exercise(client, actor, headers, case)
        return "GET", str(responses[-1].request.url), {}, None
    if case.startswith("prepare_"):
        return "POST", root + "/exports", {}, {"kind": case.split("_")[1]}
    suffix = (
        "/export?fmt=" + case
        if case in {"json", "fhir"}
        else "/measurements/export.csv"
        if case == "measurement_csv"
        else "/archive"
        if case == "wrapped"
        else "/" + case
    )
    extra = {"X-Archive-Passphrase": "test-wrap-password"} if case == "wrapped" else {}
    return "GET", root + suffix, extra, None


@pytest.mark.parametrize("case", CASES)
async def test_enforced_server_refuses_previous_client(client, egress_actor, receipt_store, case):
    headers = await mint_receipt(client, egress_actor)
    method, path, extra, body = await target(client, egress_actor, headers, case)
    response = await client.request(
        method, path, headers={**egress_actor.headers, **extra}, json=body
    )
    assert response.status_code == 428, response.text
    assert response.json() == {
        "detail": {
            "code": "recent_auth_required",
            "message": "Confirm it's you before downloading your data.",
            "purpose": "bulk_egress",
            "max_age_seconds": 300,
        }
    }
    assert "content-disposition" not in response.headers


@pytest.mark.parametrize("header_present", [False, True])
@pytest.mark.parametrize(
    "method,path,body,counter",
    [
        ("GET", "/export?fmt=json", None, "dataexport:user:"),
        ("GET", "/export?fmt=fhir", None, "dataexport:user:"),
        ("GET", "/backup", None, "dataexport:user:"),
        ("GET", "/archive", None, "dataexport:user:"),
        ("GET", "/measurements/export.csv", None, "measurecsv:user:"),
        ("POST", "/exports", {"kind": "archive"}, "dataexport:user:"),
        ("POST", "/exports", {"kind": "backup"}, "dataexport:user:"),
    ],
)
async def test_saturated_counter_records_no_prepare_observation(
    client, egress_actor, monkeypatch, method, path, body, counter, header_present
):
    from unittest.mock import AsyncMock

    from app.services import recent_auth

    admission = AsyncMock(side_effect=AssertionError("receipt read before saturated counter"))
    monkeypatch.setattr(recent_auth, "require_recent_auth", admission)
    observations = []
    charged = []

    class SaturatedRedis(CountsInWindow):
        async def incr(self, key):
            charged.append(key)
            return 7  # Every protected adapter has a six-per-hour bound counter.

        async def expire(self, key, window, *, nx=False):
            return True

    app.dependency_overrides[get_redis] = SaturatedRedis
    monkeypatch.setattr(
        METRICS,
        "incr",
        lambda key, n=1: (
            observations.append(key) if key.startswith("bulk_egress.prepare.") else None
        ),
    )
    headers = {
        **egress_actor.headers,
        **({"X-Step-Up-Token": "unvalidated-receipt"} if header_present else {}),
    }
    response = await client.request(
        method, f"/families/{egress_actor.family_id}" + path, headers=headers, json=body
    )
    assert response.status_code == 429, response.text
    assert int(response.headers["Retry-After"]) > 0
    assert "Content-Disposition" not in response.headers
    assert len(charged) == 1
    assert charged[0].startswith(f"rl:{counter}{egress_actor.user_id}:")
    assert observations == []
    admission.assert_not_awaited()


@pytest.mark.parametrize("case", CASES)
async def test_enforced_server_accepts_receipt_client(client, egress_actor, receipt_store, case):
    headers = await mint_receipt(client, egress_actor)
    _, responses = await exercise(client, egress_actor, headers, case)
    await assert_matches_repeat(client, egress_actor, headers, case, responses)


@pytest.mark.parametrize("proof_client", ["previous", "receipt"])
@pytest.mark.parametrize(
    "case",
    [
        "json",
        "fhir",
        "backup",
        "archive",
        "wrapped",
        "measurement_csv",
        "download_archive",
        "download_backup",
    ],
)
async def test_enforcement_preserves_range_requests(
    client, egress_actor, receipt_store, case, proof_client
):
    proof_headers = await mint_receipt(client, egress_actor)
    _, responses = await exercise(client, egress_actor, proof_headers, case)
    headers = proof_headers if proof_client == "receipt" else egress_actor.headers
    middle = len(responses[-1].content) // 2
    for range_value in ["bytes=0-15", f"bytes={middle}-{middle + 15}", "bytes=-16"]:
        range_headers = {**headers, "Range": range_value}
        if case == "wrapped":
            range_headers["X-Archive-Passphrase"] = "test-wrap-password"
        actual = await client.get(responses[-1].request.url, headers=range_headers)
        if proof_client == "previous":
            assert actual.status_code == 428
            assert "Content-Disposition" not in actual.headers
            continue
        assert actual.status_code == 200
        assert "Content-Range" not in actual.headers
        body = payload_bytes(actual, case)
        baseline = payload_bytes(responses[-1], case)
        assert_no_proof(actual, headers, payload=body)
        if case in {"json", "fhir", "measurement_csv", "download_archive", "download_backup"}:
            assert body == baseline
        else:
            assert zip_contents(body) == zip_contents(baseline)


async def test_prepared_contract_declares_optional_headers():
    schema = app.openapi()
    for path in [
        "/families/{family_id}/" + s
        for s in [
            "export",
            "backup",
            "archive",
            "measurements/export.csv",
            "exports",
            "exports/{job_id}/download",
        ]
    ]:
        op = schema["paths"][path]["post" if path.endswith("/exports") else "get"]
        header = next(p for p in op["parameters"] if p["name"] == "X-Step-Up-Token")
        assert header["in"] == "header" and not header["required"]
        assert op["responses"]["428"]["content"]["application/json"]["schema"]["$ref"].endswith(
            "RecentAuthRequiredResponse"
        )


async def test_prepare_preserves_import_job_status_refusal(client, egress_actor):
    import uuid

    from app import db
    from app.models.export_job import ExportJob

    async with db.SessionLocal() as session:
        job = ExportJob(
            family_id=uuid.UUID(egress_actor.family_id),
            requested_by=egress_actor.user_id,
            kind="import",
            status="pending",
        )
        session.add(job)
        await session.commit()
        job_id = job.id
    r = await client.get(
        f"/families/{egress_actor.family_id}/exports/{job_id}/download",
        headers=egress_actor.headers,
    )
    assert r.status_code == 409
