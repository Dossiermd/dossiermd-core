"""Versioned resolved measurement policies in the portable archive.

The offline viewer may never resolve a condition or a personal target itself. The exporter
resolves the measurement policy for every authorised series inside the archive's own cipher boundary,
in two scopes: ``app`` (the owner's policy) and ``report`` (egress-neutralised provenance).
"""

from __future__ import annotations

import datetime
import io
import json
import uuid
import zipfile
from pathlib import Path
from typing import Any

import pytest

import app.db as db
from app.security.principal import Principal
from app.services.hubs.archive import VIEWER_WINDOWS
from tests.hub_helpers import add_condition, add_reading, auth, ctx
from tests.recent_auth_cases import proof_headers
from tests.test_viewer_emit import shard_payload

FIXTURES = Path(__file__).parent / "fixtures"
CLINICAL = json.loads((FIXTURES / "clinical_correctness.json").read_text())
EXPORT = json.loads((FIXTURES / "measurement_policy_export_v1.json").read_text())
AS_OF = datetime.datetime(2026, 10, 16, 9, 1, tzinfo=datetime.UTC)


async def _glucose(client, token, fid, me) -> None:
    for r in CLINICAL["readings"]:
        await add_reading(
            client,
            token,
            fid,
            me,
            "blood_glucose",
            r["value"],
            datetime.datetime.fromisoformat(r["measured_at"]),
            unit=r["unit"],
        )


async def _accept(client, token, fid, me, metric, unit, **band) -> None:
    """The person's own range (user-owned ranges: nothing is judged until one exists)."""
    put = await client.put(
        f"/families/{fid}/metric-ranges",
        headers=auth(token),
        json={"member_id": str(me), "metric_type": metric, "unit": unit, **band},
    )
    assert put.status_code == 200, put.text


async def _export(fid, user_id, *, member_ids=None) -> tuple[dict, dict, zipfile.ZipFile]:
    from app.export.portable import build_portable_archive

    async with db.SessionLocal() as s:
        spool, _ = await build_portable_archive(
            s, fid, Principal.user(user_id), member_ids=member_ids, now=AS_OF
        )
    with spool:
        archive = zipfile.ZipFile(io.BytesIO(spool.read()))
    manifest = json.loads(archive.read("manifest.json"))
    boot = shard_payload(archive.read("viewer/data/boot.js").decode(), "boot")
    return manifest, boot, archive


def _snapshot(ranges: dict, scope: str, member: Any, metric: str, custom=None) -> dict:
    return next(
        p
        for p in ranges[scope]
        if p["member_id"] == str(member)
        and p["metric_type"] == metric
        and p["custom_metric"] == custom
    )


def _strings(value: Any) -> list[str]:
    if isinstance(value, dict):
        return [s for k, v in value.items() for s in [k, *_strings(v)]]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return [value] if isinstance(value, str) else []


def assert_policy_metadata(manifest, boot):
    assert manifest["schema_version"] == 6  # an optional key: no schema bump
    assert boot["boot_protocol"] == 1
    assert manifest["measurement_policy_version"] == 1
    assert boot["measurement_policy_version"] == 1
    assert boot["resolved_measurement_ranges"] == manifest["resolved_measurement_ranges"]
    ranges = manifest["resolved_measurement_ranges"]
    assert ranges["policy_version"] == 1
    assert ranges["generated_at"] == manifest["created_at"]
    return ranges


@pytest.mark.asyncio
@pytest.mark.parametrize("accepted", [True, False])
async def test_archive_carries_both_scoped_policies_without_condition_facts(client, accepted):
    token, fid, me = await ctx(client, f"policy-export-{accepted}@example.com")
    user_id = (await client.get("/me", headers=auth(token))).json()["id"]
    record = await add_condition(client, token, fid, me, "Type 2 diabetes")
    await _glucose(client, token, fid, me)
    if accepted:
        await _accept(client, token, fid, me, "blood_glucose", "mmol/L", low=3.9, high=10.0)
    manifest, boot, archive = await _export(fid, user_id)
    ranges = assert_policy_metadata(manifest, boot)

    app_policy = _snapshot(ranges, "app", me, "blood_glucose")
    report = _snapshot(ranges, "report", me, "blood_glucose")
    assert app_policy["unit"] == report["unit"] == "mmol/L"
    for snapshot in (app_policy, report):
        rng = snapshot["policy"]["resolved_range"]
        if accepted:
            assert (rng["low"], rng["high"], rng["target"]) == (3.9, 10.0, None)
            assert rng["states"]["low"] == rng["states"]["high"] == "available"
            assert rng["lo_inclusive"] and rng["hi_inclusive"]
        else:
            assert (rng["low"], rng["high"], rng["target"]) == (None, None, None)
            assert rng["states"]["low"] == rng["states"]["high"] == "absent"
        # The suggestion is the owner's affordance and is never archived (viewer is read-only).
        assert snapshot["policy"]["suggested_range"] is None
        assert snapshot["policy"]["cumulative"] is False
        assert snapshot["policy"]["sparse_readings"] == 5
        assert set(snapshot["policy"]["consensus_bands"]) == {"mmol/L", "mg/dL"}
    if accepted:
        assert app_policy["policy"]["resolved_range"]["label"] == "Personal target"
        assert app_policy["policy"]["resolved_range"]["sources"]["low"] == "personal"
        # The report scope neutralises provenance.
        assert report["policy"]["resolved_range"]["label"] == "Shared target"
        assert set(report["policy"]["resolved_range"]["sources"].values()) <= {"shared", "none"}
    else:
        for snapshot in (app_policy, report):
            assert snapshot["policy"]["resolved_range"]["label"] == "No reference"
    assert report["policy"]["prompts"] == []
    # No condition title, code or record id anywhere in the policy metadata.
    strings = _strings(ranges)
    assert not any("diabetes" in s.lower() for s in strings)
    assert str(record) not in strings and "condition" not in _strings(ranges["report"])
    assert "Condition-based target" not in strings
    # The owner's data still carries the record itself.
    assert any(
        r["title"] == "Type 2 diabetes" for r in json.loads(archive.read("data/records.json"))
    )
    # An unrecorded metric gets no fabricated policy.
    assert not any(p["metric_type"] == "heart_rate" for p in ranges["app"] + ranges["report"])


@pytest.mark.asyncio
@pytest.mark.parametrize("accepted", [True, False])
async def test_exported_policy_matches_the_literal_fixture(client, accepted):
    token, fid, me = await ctx(client, f"policy-fixture-{accepted}@example.com")
    user_id = (await client.get("/me", headers=auth(token))).json()["id"]
    await add_condition(client, token, fid, me, "Type 2 diabetes")
    await _glucose(client, token, fid, me)
    if accepted:
        await _accept(client, token, fid, me, "blood_glucose", "mmol/L", low=3.9, high=10.0)
    manifest, _, _ = await _export(fid, user_id)
    expected = EXPORT["ranges" if accepted else "unaccepted_ranges"]
    assert EXPORT["fixture_version"] == 1
    got = json.loads(
        json.dumps(manifest["resolved_measurement_ranges"]).replace(str(me), EXPORT["member_id"])
    )
    assert got == expected


@pytest.mark.asyncio
async def test_eligibility_follows_the_condition_rules_in_both_scopes(client):
    # An ended diabetes record and a PRIVATE one cannot set a target in either scope.
    token, fid, me = await ctx(client, "policy-eligible@example.com")
    user_id = (await client.get("/me", headers=auth(token))).json()["id"]
    await add_condition(client, token, fid, me, "Type 2 diabetes", ended_on="2026-01-01")
    await add_condition(client, token, fid, me, "Type 1 diabetes", private=True)
    await _glucose(client, token, fid, me)
    manifest, _, archive = await _export(fid, user_id)
    ranges = manifest["resolved_measurement_ranges"]
    # No personal range: neither record can set (or even suggest) a target in the archive.
    for scope in ("app", "report"):
        policy = _snapshot(ranges, scope, me, "blood_glucose")["policy"]
        assert (policy["resolved_range"]["low"], policy["resolved_range"]["high"]) == (None, None)
        assert policy["resolved_range"]["label"] == "No reference"
        assert policy["suggested_range"] is None
    # The private canary stays in the owner's own records file only.
    assert any(
        r["title"] == "Type 1 diabetes" for r in json.loads(archive.read("data/records.json"))
    )
    assert not any("diabetes" in s.lower() for s in _strings(ranges))


@pytest.mark.asyncio
async def test_custom_units_personal_targets_and_member_slices(client):
    token, fid, me = await ctx(client, "policy-custom@example.com")
    user_id = (await client.get("/me", headers=auth(token))).json()["id"]
    other = (
        await client.post(
            f"/families/{fid}/members", json={"display_name": "Other"}, headers=auth(token)
        )
    ).json()["id"]
    at = datetime.datetime(2026, 10, 15, 8, tzinfo=datetime.UTC)
    await add_reading(client, token, fid, me, "other", 1.5, at, unit="L", custom="Water intake")
    await add_reading(client, token, fid, me, "other", 6, at, unit="cups", custom="Water intake")
    await add_reading(client, token, fid, other, "blood_pressure", 130, at, value2=85, unit="mmHg")
    put = await client.put(
        f"/families/{fid}/metric-ranges",
        headers=auth(token),
        json={
            "member_id": str(me),
            "metric_type": "other",
            "custom_metric": "Water intake",
            "unit": "L",
            "low": 1.5,
            "high": 3,
        },
    )
    assert put.status_code == 200, put.text
    manifest, _, _ = await _export(fid, user_id)
    ranges = manifest["resolved_measurement_ranges"]
    water = [
        p
        for p in ranges["app"]
        if p["custom_metric"] == "Water intake" and p["member_id"] == str(me)
    ]
    assert {p["unit"] for p in water} == {"L", "cups"}  # exact custom units, never merged
    litres = next(p for p in water if p["unit"] == "L")["policy"]
    assert litres["cumulative"] is True
    assert (litres["resolved_range"]["low"], litres["resolved_range"]["high"]) == (1.5, 3)
    assert litres["resolved_range"]["label"] == "Personal target"
    cups = next(p for p in water if p["unit"] == "cups")["policy"]["resolved_range"]
    assert cups["states"]["low"] == "unavailable"  # a litre target never applies to cups
    bp = _snapshot(ranges, "app", other, "blood_pressure")["policy"]["resolved_range"]
    # Nobody accepted a blood-pressure range: no diastolic band is applied.
    assert (bp["value2_low"], bp["value2_high"]) == (None, None)
    assert bp["label"] == "No reference"
    # A one-person slice carries only that person's policies.
    sliced, _, _ = await _export(fid, user_id, member_ids={me})
    scoped = sliced["resolved_measurement_ranges"]
    assert {p["member_id"] for p in scoped["app"] + scoped["report"]} == {str(me)}


@pytest.mark.asyncio
async def test_import_never_trusts_incoming_policy(client):
    token, fid, me = await ctx(client, "policy-tamper-src@example.com")
    await add_condition(client, token, fid, me, "Type 2 diabetes")
    await _glucose(client, token, fid, me)
    await _accept(client, token, fid, me, "blood_glucose", "mmol/L", low=3.9, high=10.0)
    blob = (
        await client.get(
            f"/families/{fid}/archive", headers=await proof_headers(client, auth(token), fid)
        )
    ).content
    with zipfile.ZipFile(io.BytesIO(blob)) as source:
        entries = {name: source.read(name) for name in source.namelist()}
    manifest = json.loads(entries["manifest.json"])
    for scope in ("app", "report"):
        for snapshot in manifest["resolved_measurement_ranges"][scope]:
            snapshot["policy"]["resolved_range"].update(low=0.123, high=0.456)
    entries["manifest.json"] = json.dumps(manifest).encode()
    tampered = io.BytesIO()
    with zipfile.ZipFile(tampered, "w") as out:
        for name, data in entries.items():
            out.writestr(name, data)

    token2, fid2, _ = await ctx(client, "policy-tamper-dst@example.com")
    user2 = (await client.get("/me", headers=auth(token2))).json()["id"]
    imported = await client.post(
        f"/families/{fid2}/archive/import",
        files={"file": ("a.zip", tampered.getvalue(), "application/zip")},
        headers=auth(token2),
    )
    assert imported.status_code == 200, imported.text
    again, _, _ = await _export(fid2, user2)
    values = json.dumps(again["resolved_measurement_ranges"])
    assert "0.123" not in values and "0.456" not in values
    members = (await client.get(f"/families/{fid2}/members", headers=auth(token2))).json()
    imported_me = next(m["id"] for m in members if m["display_name"] == "policy-tamper-src")
    rng = _snapshot(
        again["resolved_measurement_ranges"], "app", uuid.UUID(imported_me), "blood_glucose"
    )["policy"]["resolved_range"]
    # The imported MetricRange (the person's own range) is re-resolved; the tampered numbers are not.
    assert (rng["low"], rng["high"], rng["label"]) == (3.9, 10.0, "Personal target")


@pytest.mark.asyncio
async def test_chunk_only_series_get_policies_and_custom_units_are_trimmed(client):
    # A dense import stores only MeasurementChunk rows: those series still get a policy, and a
    # custom unit is keyed as the viewer reads it (trimmed).
    from app.models.measurement import MeasurementChunk, MetricType, ObservationSource
    from app.services.measurement_codec import ChunkSample, pack_samples
    from tests.device_transport import open_family_cipher

    token, fid, me = await ctx(client, "policy-chunks@example.com")
    user_id = (await client.get("/me", headers=auth(token))).json()["id"]
    await _accept(client, token, fid, me, "resting_heart_rate", "bpm", low=50, high=90)
    at = datetime.datetime(2026, 10, 15, 8, tzinfo=datetime.UTC)
    async with db.SessionLocal() as session:
        async with open_family_cipher(
            session, fid, Principal.worker("test"), reason="test"
        ) as cipher:
            for metric, custom, unit in (
                (MetricType.resting_heart_rate, None, "bpm"),
                (MetricType.other, "Water intake", " cups "),
            ):
                chunk = MeasurementChunk(
                    id=uuid.uuid4(),
                    family_id=fid,
                    member_id=me,
                    metric_type=metric,
                    custom_metric=custom,
                    source=ObservationSource.device,
                    unit=unit,
                    day=at.date(),
                    start_at=at,
                    end_at=at,
                    count=1,
                    payload_ciphertext=b"",
                )
                chunk.payload_ciphertext = cipher.encrypt(
                    pack_samples([ChunkSample(at, 60, None)]),
                    context=chunk.aad_context("payload_ciphertext"),
                )
                session.add(chunk)
        await session.commit()
    manifest, _, _ = await _export(fid, user_id)
    ranges = manifest["resolved_measurement_ranges"]
    for scope in ("app", "report"):
        rhr = _snapshot(ranges, scope, me, "resting_heart_rate")
        assert rhr["unit"] == "bpm"
        rng = rhr["policy"]["resolved_range"]
        assert (rng["low"], rng["high"]) == (50, 90)
        assert _snapshot(ranges, scope, me, "other", "Water intake")["unit"] == "cups"


def test_viewer_hub_windows_include_the_fourteen_day_window():
    assert VIEWER_WINDOWS == ("14d", "30d", "90d", "1y", "all")


def test_reducer_inputs_fixture_matches_the_contract_cases():
    # The viewer's reducer port reduces these literal inputs; they must stay
    # exactly what produced measurement_summary_contract_v1.json.
    from tests.summary_reducer_inputs import INPUTS, capture_contract_inputs

    assert json.loads(INPUTS.read_text()) == capture_contract_inputs()
