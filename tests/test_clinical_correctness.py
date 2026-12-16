"""Independent mixed-unit oracle, always read with fixed explicit bounds."""

import json
from pathlib import Path

import pytest

from tests.report_review_cases import enforced_mode  # noqa: F401 — fixture
from tests.test_measurement_summary import _auth, _ctx
from tests.test_measurement_summary import rclient as rclient

CLINICAL_BOUNDS = {"start": "2026-10-02T23:00:00Z", "end": "2026-10-16T23:00:00Z"}
FIXTURE = json.loads((Path(__file__).parent / "fixtures/clinical_correctness.json").read_text())


async def seed_clinical_readings(client, token, family, member, *, source=None):
    ids = []
    for r in FIXTURE["readings"]:
        body = {k: r[k] for k in ("value", "unit", "measured_at")}
        import datetime

        body["measured_at"] = (
            datetime.datetime.fromisoformat(body["measured_at"])
            .astimezone(datetime.UTC)
            .isoformat()
        )
        if source is not None:
            body.update(source=source, source_id="clinical-oracle", source_app="fixture")
        response = await client.post(
            f"/families/{family}/measurements",
            headers=_auth(token),
            json={**body, "member_id": member, "metric_type": "blood_glucose"},
        )
        assert response.status_code == 201, response.text
        ids.append(response.json()["id"])
    return ids


@pytest.mark.asyncio
async def test_complete_canonical_summary_uses_the_five_original_observations(rclient):
    token, fid, member = await _ctx(rclient, "canonical-summary@example.com")
    await seed_clinical_readings(rclient, token, fid, member)
    r = await rclient.get(
        f"/families/{fid}/measurements/summary",
        headers=_auth(token),
        params={"member_id": member, "metric_type": "blood_glucose", **CLINICAL_BOUNDS},
    )
    assert r.status_code == 200, r.text
    s = r.json()[0]
    assert (s["n"], s["n_total"], s["excluded_unconvertible"]) == (5, 5, 0)
    assert s["unit"] == "mmol/L" and s["mixed_units"] is False
    assert s["mean"] == pytest.approx(7.58)
    assert s["sd_population"] == pytest.approx(3.030775478322339)
    assert (s["min"], s["max"], s["last"]) == (3.9, 12, 12)
    rows = (
        await rclient.get(
            f"/families/{fid}/measurements",
            headers=_auth(token),
            params={"member_id": member, **CLINICAL_BOUNDS},
        )
    ).json()
    assert [r["value"] for r in rows] == [3.9, 90.091, 7, 180.182, 12]
    assert [r["canonical_value"] for r in rows] == [3.9, 5, 7, 10, 12]


@pytest.mark.asyncio
async def test_summary_bands_convert_declared_units_with_nonempty_counts_and_seconds(rclient):
    token, fid, member = await _ctx(rclient, "canonical-bands@example.com")
    await seed_clinical_readings(rclient, token, fid, member)
    for bands, unit in [
        ("70,180", "mg/dL"),
        (f"{70 / 18.0182:.17g},{180 / 18.0182:.17g}", "mmol/L"),
    ]:
        r = await rclient.get(
            f"/families/{fid}/measurements/summary",
            headers=_auth(token),
            params={
                "member_id": member,
                "metric_type": "blood_glucose",
                **CLINICAL_BOUNDS,
                "bands": bands,
                "threshold_unit": unit,
            },
        )
        assert r.status_code == 200, r.text
        b = r.json()[0]["bands"]
        assert [v["count"] for v in b] == [0, 3, 2]
        middle = 1800 + 300 * (180 / 18.0182 - 7)
        assert [v["seconds"] for v in b] == pytest.approx([0, middle, 3600 - middle], abs=1e-8)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "unit,metric",
    [(None, "blood_glucose"), ("cups", "blood_glucose"), ("mg/dL", None), ("cups", "other")],
)
async def test_summary_bands_refuse_missing_or_unsupported_declared_unit(
    rclient, monkeypatch, unit, metric
):
    token, fid, member = await _ctx(rclient, "canonical-refuse@example.com")

    def forbidden(*a, **kw):
        raise AssertionError("invalid bands entered reducer")

    monkeypatch.setattr("app.api.measurement.summarise_series", forbidden)
    params = {"member_id": member, **CLINICAL_BOUNDS, "bands": "70,180"}
    if unit is not None:
        params["threshold_unit"] = unit
    if metric is not None:
        params["metric_type"] = metric
    r = await rclient.get(
        f"/families/{fid}/measurements/summary", headers=_auth(token), params=params
    )
    assert r.status_code == 422
    assert r.json()["detail"] == {
        "code": "measurement_threshold_unit_invalid",
        "message": "Choose a supported unit for range thresholds.",
    }
    assert (await rclient.get("/me", headers=_auth(token))).status_code == 200


async def pack_clinical_rows(family, member, ids, *, pending=False, mixed=False):
    import uuid

    from sqlalchemy import select

    from app import db
    from app.models.measurement import Measurement, MeasurementChunk
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal
    from app.services.measurement import decrypt_measurement, write_measurement_value
    from app.services.measurement_codec import ChunkSample

    async with db.SessionLocal() as session:
        rows = list(
            (
                await session.execute(
                    select(Measurement).where(Measurement.id.in_([uuid.UUID(i) for i in ids]))
                )
            ).scalars()
        )
        if pending:
            for row in rows:
                row.canonical_version, row.canonical_status = None, "pending"
        else:
            async with open_family_cipher(
                session, uuid.UUID(family), Principal.worker("test"), reason="fixture pack"
            ) as c:
                for i, row in enumerate(rows):
                    if mixed and i % 2:
                        continue
                    v = decrypt_measurement(c, row)
                    at = row.measured_at
                    import datetime

                    at = at.replace(tzinfo=datetime.UTC) if at.tzinfo is None else at
                    ch = MeasurementChunk(
                        id=uuid.uuid4(),
                        family_id=row.family_id,
                        member_id=row.member_id,
                        metric_type=row.metric_type,
                        unit=row.unit,
                        source=row.source,
                        source_id=row.source_id,
                        source_app=row.source_app,
                        day=at.date(),
                        start_at=at,
                        end_at=at,
                        count=1,
                        payload_ciphertext=b"",
                    )
                    write_measurement_value(
                        c,
                        ch,
                        samples=[
                            ChunkSample(at, v.value, v.value2, original_unit=row.original_unit)
                        ],
                        mode="archive",
                    )
                    session.add(ch)
                    await session.delete(row)
        await session.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("layout", ["pending", "chunks", "mixed"])
async def test_canonical_summary_is_independent_of_primary_storage(rclient, layout):
    token, fid, member = await _ctx(rclient, "canonical-layout@example.com")
    ids = await seed_clinical_readings(rclient, token, fid, member)
    await pack_clinical_rows(fid, member, ids, pending=layout == "pending", mixed=layout == "mixed")
    r = await rclient.get(
        f"/families/{fid}/measurements/summary",
        headers=_auth(token),
        params={"member_id": member, "metric_type": "blood_glucose", **CLINICAL_BOUNDS},
    )
    assert r.status_code == 200, r.text
    assert r.json()[0]["n"] == 5
    assert r.json()[0]["mean"] == pytest.approx(7.58)
    assert r.json()[0]["sd_population"] == pytest.approx(3.030775478322339)


@pytest.mark.asyncio
async def test_fixed_clinical_window_survives_a_future_api_clock(rclient, monkeypatch):
    import datetime
    from types import SimpleNamespace

    token, fid, member = await _ctx(rclient, "canonical-future@example.com")
    await seed_clinical_readings(rclient, token, fid, member)

    class Future(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2030, 1, 1, 12, tzinfo=datetime.UTC)

    proxy = SimpleNamespace(
        **{name: getattr(datetime, name) for name in dir(datetime) if not name.startswith("__")}
    )
    proxy.datetime = Future
    monkeypatch.setattr("app.api.measurement.datetime", proxy)
    for suffix in ("", "/summary"):
        r = await rclient.get(
            f"/families/{fid}/measurements{suffix}",
            headers=_auth(token),
            params={"member_id": member, **CLINICAL_BOUNDS},
        )
        assert r.status_code == 200, r.text
        if suffix:
            assert (r.json()[0]["n"], r.json()[0]["mean"]) == (5, 7.58)
        else:
            assert len(r.json()) == 5


@pytest.mark.asyncio
@pytest.mark.parametrize("layout", ["rows", "chunks"])
async def test_report_fixed_as_of_includes_all_five_canonical_readings(
    rclient, monkeypatch, layout
):
    import datetime
    import uuid

    from tests.hub_helpers import add_supplement

    token, fid, member = await _ctx(rclient, "canonical-report@example.com")
    ids = await seed_clinical_readings(rclient, token, fid, member)
    if layout == "chunks":
        await pack_clinical_rows(fid, member, ids)
    await add_supplement(
        rclient, token, uuid.UUID(fid), uuid.UUID(member), "PRIVATE_CANARY_MED", private=True
    )
    monkeypatch.setattr(
        "app.services.report_share._now",
        lambda: datetime.datetime.fromisoformat(FIXTURE["as_of"]).astimezone(datetime.UTC),
    )
    r = await rclient.get(
        f"/families/{fid}/members/{member}/report",
        headers=_auth(token),
        params={"sections": "measurements,supplements", "window_days": 14},
    )
    assert r.status_code == 200, r.text
    assert "PRIVATE_CANARY_MED" not in r.text
    report = r.json()
    assert report["measurement_excluded_unconvertible"] == 0
    rows = sorted(report["measurements"], key=lambda r: r["measured_at"])
    assert [r["canonical_value"] for r in rows] == [3.9, 5, 7, 10, 12]
    assert [r["value"] for r in rows] == [3.9, 90.091, 7, 180.182, 12]


@pytest.mark.asyncio
@pytest.mark.parametrize("layout", ["rows", "pending", "chunks", "header0", "mixed"])
async def test_csv_uses_canonical_primary_and_preserves_the_five_entered_pairs(rclient, layout):
    import csv
    import io
    import uuid

    from sqlalchemy import update

    from app import db
    from app.models.measurement import MeasurementChunk

    token, family, member = await _ctx(rclient, "clinical-csv@example.com")
    ids = await seed_clinical_readings(rclient, token, family, member)
    if layout != "rows":
        await pack_clinical_rows(
            family, member, ids, pending=layout == "pending", mixed=layout == "mixed"
        )
    if layout == "header0":
        async with db.SessionLocal() as s:
            await s.execute(
                update(MeasurementChunk)
                .where(MeasurementChunk.family_id == uuid.UUID(family))
                .values(canonical_version=0)
            )
            await s.commit()
    from tests.recent_auth_cases import proof_headers

    response = await rclient.get(
        f"/families/{family}/measurements/export.csv",
        headers=await proof_headers(rclient, _auth(token), family),
        params={"member_id": member, **CLINICAL_BOUNDS},
    )
    assert response.status_code == 200, response.text
    rows = sorted(csv.DictReader(io.StringIO(response.text)), key=lambda r: r["measured_at"])
    assert len(rows) == 5
    assert [float(r["value"]) for r in rows] == [3.9, 5, 7, 10, 12]
    assert {r["unit"] for r in rows} == {"mmol/L"}
    assert sum(float(r["value"]) for r in rows) / 5 == pytest.approx(7.58)
    assert [float(r["entered_value"]) for r in rows] == [3.9, 90.091, 7, 180.182, 12]
    assert [r["entered_unit"] for r in rows] == ["mmol/L", "mg/dL", "mmol/L", "mg/dL", "mmol/L"]
    assert {(r["canonical_status"], r["canonical_version"]) for r in rows} == {("ready", "1")}

    import json
    import zipfile

    from tests.test_portable import fixed_measurement_archive

    blob = await fixed_measurement_archive(family)
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        archived = sorted(
            json.loads(archive.read("data/measurements.json")), key=lambda r: r["measured_at"]
        )
        assert len(archived) == 5
        assert [r["canonical_value"] for r in archived] == [3.9, 5, 7, 10, 12]
        assert [r["value"] for r in archived] == [3.9, 90.091, 7, 180.182, 12]


# --- The one fixture through every server output -------------------------------


@pytest.mark.usefixtures("enforced_mode")
@pytest.mark.asyncio
@pytest.mark.parametrize("packed", [False, True])
@pytest.mark.parametrize("max_points", [2, 200])
@pytest.mark.parametrize("legacy_invalid", [False, True])
async def test_clinical_outputs_share_one_complete_summary(
    rclient, packed, max_points, legacy_invalid
):
    import csv
    import io
    import statistics
    import zipfile

    from app.schemas.measurement_summary import ResolvedRangeOut
    from app.services.measurement_policy import classify_range
    from tests.clinical_output_cases import clinical_outputs
    from tests.test_viewer_emit import shard_payload

    out = await clinical_outputs(
        rclient, packed=packed, max_points=max_points, legacy_invalid=legacy_invalid
    )
    summaries = [
        out.summary,
        out.report["measurement_summaries"][0],
        out.public_report["measurement_summaries"][0],
        out.hub["g"]["glucose_summary"],
    ]
    canonical = [r["expected_canonical_value"] for r in FIXTURE["readings"]]
    for summary in summaries:
        assert summary["complete"] is True
        assert summary["n"] == 5
        assert summary["n_total"] == 5 + int(legacy_invalid)
        assert summary["mean"] == pytest.approx(statistics.fmean(canonical))
        assert summary["mean"] == pytest.approx(7.58)
        assert summary["percentages"]["within"] == 75
        assert summary["counts"]["within"] == 4
        assert summary["covered_seconds"] == 3600
        assert summary["glucose_estimates"]["cv_population_percent"] == pytest.approx(
            100 * statistics.pstdev(canonical) / statistics.fmean(canonical)
        )
        # The person's own 3.9–10 mmol/L, both edges available and included.
        rng = summary["resolved_range"]
        assert (rng["low"], rng["high"], rng["unit"]) == (3.9, 10.0, "mmol/L")
        assert rng["states"]["low"] == rng["states"]["high"] == "available"
        assert rng["lo_inclusive"] and rng["hi_inclusive"]
        # The latest observation is the 12 mmol/L reading, identified, not a window figure.
        assert summary["latest"]["value"] == 12
        latest = [v for v in summary["verdicts"] if v["basis"] == "latest_reading"]
        assert latest and latest[0]["code"] == "high_range"
        assert latest[0]["observation_id"] == summary["latest"]["id"]
    # The owner's surfaces (endpoint, app hub) name the source; both report copies are neutral.
    for owner in (out.summary, out.hub["g"]["glucose_summary"]):
        assert owner["resolved_range"]["label"] == "Personal target"
    for egress in summaries[1:3]:
        assert egress["resolved_range"]["label"] == "Shared target"
        assert set(egress["resolved_range"]["sources"].values()) <= {"shared", "none"}
    assert "no-store" in out.public_headers["cache-control"]
    # Own-reading labels through the Python authority: canonical 10 is inside, while the
    # literal 180 mg/dL consensus edge stays a separate, named table.
    policy = ResolvedRangeOut.model_validate(out.summary["resolved_range"])
    assert [classify_range(v, None, policy) for v in canonical] == [
        "normal",
        "normal",
        "normal",
        "normal",
        "high",
    ]
    assert out.summary["consensus_distributions"]["mg/dL"]["bands"][2]["hi"] == 180
    # The report's drawing cap thins its rows, never its summary.
    assert 2 <= len(out.report["measurements"]) <= 5 + int(legacy_invalid)
    # CSV: canonical primary values for the included rows, every original row, independent mean.
    rows = sorted(csv.DictReader(io.StringIO(out.csv_text)), key=lambda r: r["measured_at"])
    included = [r for r in rows if r["canonical_status"] == "ready"]
    assert [float(r["value"]) for r in included] == canonical
    assert statistics.fmean(float(r["value"]) for r in included) == pytest.approx(7.58)
    assert len(rows) == 5 + int(legacy_invalid)
    # Archive: every original, and the exported scoped policies for the offline viewer.
    with zipfile.ZipFile(io.BytesIO(out.archive)) as archive:
        archived = json.loads(archive.read("data/measurements.json"))
        manifest = json.loads(archive.read("manifest.json"))
        boot = shard_payload(archive.read("viewer/data/boot.js").decode(), "boot")
    assert len(archived) == 5 + int(legacy_invalid)
    assert boot["resolved_measurement_ranges"] == manifest["resolved_measurement_ranges"]
    report_policy = next(
        p
        for p in manifest["resolved_measurement_ranges"]["report"]
        if p["member_id"] == out.member_id and p["metric_type"] == "blood_glucose"
    )
    assert report_policy["policy"]["resolved_range"]["high"] == 10.0
    assert report_policy["policy"]["resolved_range"]["label"] == "Shared target"


@pytest.mark.usefixtures("enforced_mode")
@pytest.mark.asyncio
async def test_a_private_condition_cannot_set_any_clinical_output_target(rclient):
    from tests.clinical_output_cases import clinical_outputs

    out = await clinical_outputs(
        rclient, packed=False, max_points=200, private_condition=True, accepted_range=None
    )
    owner = (out.summary, out.hub["g"]["glucose_summary"])
    for summary in (
        *owner,
        out.report["measurement_summaries"][0],
        out.public_report["measurement_summaries"][0],
    ):
        # Nothing accepted: no range is applied, whatever the (private) record says.
        assert summary["resolved_range"]["label"] == "No reference"
        assert summary["resolved_range"]["high"] is None
        assert summary["counts"] is None and summary["percentages"] is None
        assert summary["n"] == 5
    # The owner's SUGGESTION is the general reference (3.9-7.8), never the private record's
    # condition-based 3.9-10; it never leaves the owner's surfaces.
    for summary in owner:
        assert summary["suggested_range"]["label"] == "General reference"
        assert summary["suggested_range"]["high"] == 7.8
    for summary in (
        out.report["measurement_summaries"][0],
        out.public_report["measurement_summaries"][0],
    ):
        assert summary["suggested_range"] is None
    assert "Type 1 diabetes" not in json.dumps(out.public_report)


@pytest.mark.usefixtures("enforced_mode")
@pytest.mark.asyncio
async def test_clinical_fixture_real_archives(rclient):
    """Production-emitted row and packed archives of the one fixture. Assertions always run;
    with DM_CLINICAL_ARCHIVE_DIR set they are also written (ZIP + extracted) for the viewer's
    real-archive Playwright run (`rows/index.html`, `packed/index.html`)."""
    import io
    import os
    import zipfile

    from tests.clinical_output_cases import clinical_outputs
    from tests.test_viewer_emit import shard_payload

    target = os.environ.get("DM_CLINICAL_ARCHIVE_DIR")
    for name, packed in (("rows", False), ("packed", True)):
        out = await clinical_outputs(rclient, packed=packed, max_points=200)
        with zipfile.ZipFile(io.BytesIO(out.archive)) as archive:
            assert "index.html" in archive.namelist()
            boot = shard_payload(archive.read("viewer/data/boot.js").decode(), "boot")
            rows = json.loads(archive.read("data/measurements.json"))
            assert [r["canonical_value"] for r in sorted(rows, key=lambda r: r["measured_at"])] == [
                3.9,
                5,
                7,
                10,
                12,
            ]
            assert boot["measurement_policy_version"] == 1
            hub_rows = [
                row
                for entry in boot["datasets"]
                if entry["key"] == "hub_data"
                for part, file in enumerate(entry["files"])
                for row in shard_payload(
                    archive.read(f"viewer/data/{file}").decode(), "hub_data", part
                )["rows"]
            ]
            assert {row["window"] for row in hub_rows} == {"14d", "30d", "90d", "1y", "all"}
            # The E10 condition's hub, exported at the 14D window the viewer gate opens: the
            # same complete summary as every live output.
            glucose_14d = [
                tile["glucose_summary"]
                for row in hub_rows
                if row["window"] == "14d"
                for tile in row["data"]["tiles"]
                if tile.get("glucose_summary")
            ]
            assert glucose_14d, "no 14D glucose tile in the exported hub snapshots"
            for summary in glucose_14d:
                assert (summary["n"], summary["complete"]) == (5, True)
                assert summary["mean"] == pytest.approx(7.58)
                assert summary["percentages"]["within"] == 75
            if target:
                directory = Path(target) / name
                directory.mkdir(parents=True, exist_ok=True)
                (Path(target) / f"{name}.zip").write_bytes(out.archive)
                archive.extractall(directory)
