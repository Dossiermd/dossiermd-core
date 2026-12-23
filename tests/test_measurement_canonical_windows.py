"""Canonical values and account windows share exact observation membership."""

import csv
import datetime
import io
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import select

from app import db
from app.models.measurement import Measurement, MeasurementChunk, MetricType, ObservationSource
from app.security.principal import Principal
from app.services.measurement import MeasurementValue, explode_chunk, write_measurement_value
from app.services.measurement_compaction import compact_family
from app.services.measurement_window import parse_measurement_window
from tests.capability_client import open_capability
from tests.capability_helpers import link_token
from tests.device_transport import open_family_cipher
from tests.measurement_window_cases import VECTORS, as_utc
from tests.recent_auth_cases import proof_headers
from tests.report_review_cases import (  # noqa: F401 — enforced_mode is a fixture
    enforced_mode,
    mint_report_link,
)
from tests.test_measurements import _auth, _ctx

pytestmark = pytest.mark.usefixtures("enforced_mode")

CASES = [(vector, storage) for vector in VECTORS[:3] for storage in ("rows", "chunks")]
REPORT_STARTS = {
    "2026-03-29": "2026-03-24T00:00:00Z",
    "2026-10-25": "2026-10-19T23:00:00Z",
    "2026-10-16": "2026-10-10T18:15:00Z",
}


def test_summary_declares_canonical_and_window_refusals():
    from app.main import app

    response = app.openapi()["paths"]["/families/{family_id}/measurements/summary"]["get"][
        "responses"
    ]["422"]
    assert {
        variant["$ref"].rsplit("/", 1)[-1]
        for variant in response["content"]["application/json"]["schema"]["anyOf"]
    } == {
        "MeasurementSummaryRefusalResponse",
        "MeasurementSchemaValidationResponse",
        "MeasurementSummaryQueryRefusalResponse",
        "MeasurementWindowErrorResponse",
    }


@pytest_asyncio.fixture(
    params=CASES, ids=[f"{v['tz']}-{v['date']}-{storage}" for v, storage in CASES]
)
async def canonical_window_case(client, request):
    vector, storage = request.param
    start, end = as_utc(vector["start"]), as_utc(vector["end"])
    resolved = parse_measurement_window(vector["date"], vector["date"], vector["tz"])
    assert (resolved.start, resolved.end_exclusive) == (start, end)
    assert (end - start).total_seconds() == vector["hours"] * 3600
    us = datetime.timedelta(microseconds=1)
    expected = {start: (5, "mmol/L"), end - us: (90.091, "mg/dL")}
    for edge in ("start", "end"):
        for minute in range(1, 49):
            at = (
                start + datetime.timedelta(minutes=minute)
                if edge == "start"
                else end - datetime.timedelta(minutes=minute)
            )
            assert start < at < end and at not in expected
            expected[at] = (5, "mmol/L") if minute % 2 else (90.091, "mg/dL")
    if vector["hours"] == 25:
        for literal in ("2026-10-25T01:30:00+01:00", "2026-10-25T01:30:00+00:00"):
            expected[as_utc(literal)] = (5, "mmol/L")
    assert len(expected) == (100 if vector["hours"] == 25 else 98)
    token, family, member = await _ctx(client, f"canonical-window-{uuid.uuid4().hex}@example.com")
    family_id, member_id = uuid.UUID(family), uuid.UUID(member)
    principal = Principal.worker("test")
    originals = {start - us: (25, "mmol/L"), **expected, end: (25, "mmol/L")}
    async with db.SessionLocal() as session:
        async with open_family_cipher(
            session, family_id, principal, reason="canonical window fixture"
        ) as cipher:
            for at, (value, unit) in originals.items():
                row = Measurement(
                    id=uuid.uuid4(),
                    family_id=family_id,
                    member_id=member_id,
                    metric_type=MetricType.blood_glucose,
                    unit=unit,
                    source=ObservationSource.device,
                    measured_at=at,
                    created_at=start - datetime.timedelta(days=1),
                    value_ciphertext=b"",
                )
                write_measurement_value(
                    cipher, row, reading=MeasurementValue(value, None, None), mode="archive"
                )
                session.add(row)
        await session.commit()
        if storage == "chunks":
            stats = await compact_family(
                session, family_id, mode="on", now=end + datetime.timedelta(days=120)
            )
            assert stats.rows_packed >= len(expected)
            await session.commit()
        chunks = list(
            await session.scalars(
                select(MeasurementChunk).where(MeasurementChunk.family_id == family_id)
            )
        )
        if storage == "rows":
            assert chunks == []
        else:
            packed = {}
            async with open_family_cipher(
                session, family_id, principal, reason="verify packed canonical window"
            ) as cipher:
                for chunk in chunks:
                    await session.refresh(chunk, ["payload_ciphertext"])
                    packed.update(
                        (as_utc(row.measured_at), (value.value, row.unit))
                        for row, value in explode_chunk(cipher, chunk)
                    )
            assert {at: packed[at] for at in expected} == expected
            assert {packed[start][1], packed[end - us][1]} == {"mmol/L", "mg/dL"}
            raw = list(
                await session.scalars(
                    select(Measurement.measured_at).where(Measurement.family_id == family_id)
                )
            )
            assert not set(expected).intersection(map(as_utc, raw))
    override = await client.put(
        f"/families/{family}/metric-ranges",
        headers=_auth(token),
        json={
            "member_id": member,
            "metric_type": "blood_glucose",
            "unit": "mmol/L",
            "low": 3,
            "high": 4,
        },
    )
    assert override.status_code == 200, override.text
    return {
        **vector,
        "start": start,
        "end": end,
        "token": token,
        "family": family,
        "member": member,
        "expected": expected,
        "storage": storage,
    }


def _bounds(case, *, civil=True):
    return {
        "member_id": case["member"],
        "metric_type": "blood_glucose",
        "start": case["date"] if civil else case["start"].isoformat(),
        "end": case["date"] if civil else case["end"].isoformat(),
        "tz": case["tz"],
    }


def _assert_originals(rows, expected, *, excluded=None, outside=None):
    assert sorted(as_utc(row["measured_at"]) for row in rows) == sorted(expected)
    for row in rows:
        at = as_utc(row["measured_at"])
        assert (row["value"], row["unit"]) == expected[at]
        assert row["canonical_value"] == (None if at == excluded else 25 if at == outside else 5)
        assert row["canonical_status"] == ("unconvertible" if at == excluded else "ready")


async def _read_surfaces(client, case, *, civil=True):
    responses = {}
    for suffix in ("", "/summary", "/outliers", "/export.csv"):
        headers = _auth(case["token"])
        if suffix == "/export.csv":  # a bulk download needs recent auth
            headers = await proof_headers(client, headers, case["family"])
        response = await client.get(
            f"/families/{case['family']}/measurements{suffix}",
            headers=headers,
            params=_bounds(case, civil=civil),
        )
        assert response.status_code == 200, response.text
        assert response.headers["x-measurement-time-zone"] == case["tz"]
        responses[suffix] = (
            list(csv.DictReader(io.StringIO(response.text)))
            if suffix == "/export.csv"
            else response.json()
        )
    return responses


@pytest.mark.asyncio
async def test_list_summary_outliers_csv_have_identical_canonical_membership(
    client, canonical_window_case
):
    case = canonical_window_case
    for civil in (True, False):
        outputs = await _read_surfaces(client, case, civil=civil)
        for suffix in ("", "/outliers"):
            _assert_originals(outputs[suffix], case["expected"])
        summary = outputs["/summary"]
        assert len(summary) == 1
        assert (summary[0]["n"], summary[0]["n_total"], summary[0]["excluded_unconvertible"]) == (
            len(case["expected"]),
            len(case["expected"]),
            0,
        )
        assert summary[0]["unit"] == "mmol/L"
        assert all(summary[0][key] == 5 for key in ("mean", "min", "max", "first", "last"))
        rows = outputs["/export.csv"]
        assert sorted(as_utc(row["measured_at"]) for row in rows) == sorted(case["expected"])
        for row in rows:
            assert float(row["value"]) == 5 and row["unit"] == "mmol/L"
            assert (float(row["entered_value"]), row["entered_unit"]) == case["expected"][
                as_utc(row["measured_at"])
            ]


async def _report(case, monkeypatch):
    from app.services.report_share import assemble_report

    monkeypatch.setattr("app.services.report_share._now", lambda: case["end"])
    # HTTP/create retain their existing seven-day minimum; the assembler accepts
    # the exact two-calendar-day window without changing that public contract.
    async with db.SessionLocal() as session:
        report = await assemble_report(
            session,
            family_id=uuid.UUID(case["family"]),
            member_id=uuid.UUID(case["member"]),
            sections=["measurements"],
            principal=Principal.worker("test"),
            reason="canonical account window regression",
            window_days=2,
            measurement_tz=case["tz"],
        )
        return report.model_dump(mode="json")


def _assert_report_window(report, case, *, start=None):
    window = report["measurement_window"]
    assert (as_utc(window["start"]), as_utc(window["end_exclusive"]), window["tz"]) == (
        start or case["start"],
        case["end"],
        case["tz"],
    )
    assert window["assumed_utc"] is False


@pytest.mark.asyncio
async def test_report_matches_its_exact_window_and_canonical_membership(
    client, canonical_window_case, monkeypatch
):
    case = canonical_window_case
    report = await _report(case, monkeypatch)
    _assert_report_window(report, case)
    _assert_originals(report["measurements"], case["expected"])
    assert report["measurement_excluded_unconvertible"] == 0
    outside = case["start"] - datetime.timedelta(microseconds=1)
    expected = {**case["expected"], outside: (25, "mmol/L")}
    response = await client.get(
        f"/families/{case['family']}/members/{case['member']}/report",
        headers=_auth(case["token"]),
        params={"sections": "measurements", "window_days": 7, "tz": case["tz"]},
    )
    assert response.status_code == 200, response.text
    live = response.json()
    _assert_report_window(live, case, start=as_utc(REPORT_STARTS[case["date"]]))
    _assert_originals(live["measurements"], expected, outside=outside)
    assert live["measurement_excluded_unconvertible"] == 0
    changed = await client.patch("/me", headers=_auth(case["token"]), json={"timezone": case["tz"]})
    assert changed.status_code == 200, changed.text
    # Mint on the real clock: a capability minted at the fixture's past instant is already
    # expired (the audit's share-capability check); the shared read then uses that instant.
    from app.services import report_share

    monkeypatch.setattr(report_share, "_now", lambda: datetime.datetime.now(datetime.UTC))
    link = await mint_report_link(
        client,
        case["family"],
        case["member"],
        {"sections": ["measurements"], "window_days": 7, "password_protect": False},
        _auth(case["token"]),
    )
    assert link.status_code == 201, link.text
    monkeypatch.setattr(report_share, "_now", lambda: case["end"])
    token = link_token(link.json()["url"])
    # The recipient reads through the opened handle; the viewer-zone hint the old
    # URL carried still changes nothing.
    opened = await open_capability(client, "report", token)
    assert opened.status_code == 200, opened.text
    response = await client.post(
        "/capabilities/report/content",
        json={},
        params={"tz": "Pacific/Auckland"},
        headers={"X-Capability-Handle": opened.json()["handle"]},
    )
    assert response.status_code == 200, response.text
    shared = response.json()
    _assert_report_window(shared, case, start=as_utc(REPORT_STARTS[case["date"]]))
    _assert_originals(shared["measurements"], expected, outside=outside)
    assert shared["measurement_excluded_unconvertible"] == 0


@pytest.mark.asyncio
async def test_excluded_edge_row_is_counted_without_resurrecting_a_chunk(
    client, canonical_window_case, monkeypatch
):
    case = canonical_window_case
    at = case["end"] - datetime.timedelta(microseconds=1)
    async with db.SessionLocal() as session:
        row = await session.scalar(
            select(Measurement).where(
                Measurement.family_id == uuid.UUID(case["family"]),
                Measurement.measured_at == at,
                Measurement.unit == "mg/dL",
            )
        )
        if row is None:
            row = Measurement(
                id=uuid.uuid4(),
                family_id=uuid.UUID(case["family"]),
                member_id=uuid.UUID(case["member"]),
                metric_type=MetricType.blood_glucose,
                unit="mg/dL",
                source=ObservationSource.device,
                measured_at=at,
                value_ciphertext=b"",
            )
            session.add(row)
        async with open_family_cipher(
            session, row.family_id, Principal.worker("test"), reason="correct edge observation"
        ) as cipher:
            write_measurement_value(
                cipher, row, reading=MeasurementValue(99999, None, None), mode="archive"
            )
        await session.commit()
    expected = {**case["expected"], at: (99999, "mg/dL")}
    outputs = await _read_surfaces(client, case)
    for suffix in ("", "/outliers"):
        _assert_originals(outputs[suffix], expected, excluded=at)
    excluded = next(row for row in outputs["/outliers"] if as_utc(row["measured_at"]) == at)
    assert excluded["reason"] == "Unit needs review — excluded from calculations"
    summary = outputs["/summary"][0]
    assert (summary["n"], summary["n_total"], summary["excluded_unconvertible"]) == (
        len(expected) - 1,
        len(expected),
        1,
    )
    assert summary["mean"] == 5
    rows = outputs["/export.csv"]
    assert sorted(as_utc(row["measured_at"]) for row in rows) == sorted(expected)
    corrected = next(row for row in rows if as_utc(row["measured_at"]) == at)
    assert (corrected["value"], corrected["canonical_status"]) == ("", "unconvertible")
    assert (float(corrected["entered_value"]), corrected["entered_unit"]) == (99999, "mg/dL")
    report = await _report(case, monkeypatch)
    _assert_report_window(report, case)
    # Reports carry drawing observations plus a complete-window exclusion count.
    _assert_originals(
        report["measurements"], {stamp: value for stamp, value in expected.items() if stamp != at}
    )
    assert report["measurement_excluded_unconvertible"] == 1
    assert len(report["measurements"]) + report["measurement_excluded_unconvertible"] == len(
        expected
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("populated", [False, True])
async def test_naive_bounds_keep_fixed_422_without_decryption(client, monkeypatch, populated):
    token, family, member = await _ctx(client, "canonical-window-refusal@example.com")
    if populated:
        from tests.test_measurement_canonical_consumers import seed_archival

        await seed_archival(family, member, unit="mg/dL", value=90.091)

    def forbidden(*args, **kwargs):
        pytest.fail("invalid measurement window reached the read/decrypt seam")

    for name in ("list_measurements", "summarise_series", "build_measurements_csv"):
        monkeypatch.setattr(f"app.api.measurement.{name}", forbidden)
    monkeypatch.setattr("app.services.measurement.read_series", forbidden)
    for suffix in ("", "/summary", "/outliers", "/export.csv"):
        for bounds in (
            {"start": "2026-10-16T00:00:00", "end": "2026-10-16T23:59:59"},
            {"start": "invalid-patient-bound", "tz": "Asia/Kathmandu"},
            {"start": "2026-10-16", "tz": "invalid-patient-zone"},
        ):
            response = await client.get(
                f"/families/{family}/measurements{suffix}",
                headers=_auth(token),
                params={"member_id": member, **bounds},
            )
            assert response.status_code == 422
            assert response.json() == {
                "detail": {
                    "code": "measurement_window_invalid",
                    "message": "Choose valid measurement dates and a time zone.",
                }
            }
            assert not any(value in response.text for value in bounds.values())
    assert (await client.get("/me", headers=_auth(token))).status_code == 200
