"""Ingress validation for readings.

Before this suite the API accepted ``-999 kg``, ``0 kg``, ``999999 Kilogrammes`` and a unit
of ``zzz`` at every ingress (log dialog, edit, ``/batch``, CSV import), because
``MeasurementCreate`` declared ``value: float`` with no bounds and ``unit: str`` with no
vocabulary. One imported ``-999 kg`` row was enough to make the weight page report a trend
of "+232%", an average of 9.2 kg and a range of "-999-77.1 kg", with the real six-month
trend squashed into a single pixel.

Two rules, deliberately different in strength:

* **Hard bounds reject (422).** Values outside physiological possibility for the metric.
* **Soft bounds do NOT reject.** A real fever, a real hypertensive crisis and a real
  post-meal glucose spike are all "unusual" and must remain loggable. They are reported to
  clients so the UI can ask for confirmation, and they are never enforced server-side.

Known metrics accept their registry units and aliases; custom free text belongs to `other`.
Measurements preserve entered spellings alongside canonical encrypted storage; reads retain originals.
"""

from __future__ import annotations

import datetime

import pytest

from app.models.measurement import MetricType
from app.services.measurement_units import (
    METRIC_BOUNDS,
    canonical_unit,
    normalise_unit,
    to_canonical,
    within_hard_bounds,
    within_soft_bounds,
)
from tests.account_acceptance import valid_acceptance


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _ctx(client, email: str):
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    token = resp.json()["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


async def _log(client, token, unit_id, member_id, **over):
    body = {
        "member_id": member_id,
        "metric_type": "weight",
        "unit": "kg",
        "value": 76.0,
        "measured_at": (
            datetime.datetime.now(tz=datetime.UTC) - datetime.timedelta(hours=1)
        ).isoformat(),
    }
    body.update(over)
    return await client.post(f"/families/{unit_id}/measurements", json=body, headers=_auth(token))


# --------------------------------------------------------------------------- units


@pytest.mark.parametrize(
    ("metric", "raw", "expected"),
    [
        (MetricType.weight, "KG", "kg"),
        (MetricType.weight, "Kg", "kg"),
        (MetricType.weight, "kilogram", "kg"),
        (MetricType.weight, "kilograms", "kg"),
        (MetricType.weight, "Kilogrammes", "kg"),
        (MetricType.weight, "lbs", "lb"),
        (MetricType.weight, "POUNDS", "lb"),
        (MetricType.weight, "stone", "st"),
        (MetricType.height, "centimetre", "cm"),
        (MetricType.height, "CM", "cm"),
        (MetricType.height, "inches", "in"),
        (MetricType.height, '"', "in"),
        (MetricType.temperature, "C", "°C"),
        (MetricType.temperature, "celsius", "°C"),
        (MetricType.temperature, "degC", "°C"),
        (MetricType.temperature, "F", "°F"),
        (MetricType.temperature, "fahrenheit", "°F"),
        (MetricType.blood_glucose, "MMOL/L", "mmol/L"),
        (MetricType.blood_glucose, "mmol/l", "mmol/L"),
        (MetricType.blood_glucose, "mg/dl", "mg/dL"),
        (MetricType.blood_pressure, "MMHG", "mmHg"),
        (MetricType.heart_rate, "BPM", "bpm"),
        (MetricType.oxygen_saturation, "percent", "%"),
    ],
)
def test_known_unit_aliases_canonicalise(metric, raw, expected):
    assert normalise_unit(metric, raw) == expected


def test_unrecognised_units_pass_through_untouched():
    """Lookup preserves unknown text; request preparation enforces known-metric policy."""
    assert normalise_unit(MetricType.other, "cups") == "cups"
    assert normalise_unit(MetricType.weight, "zzz") == "zzz"
    assert normalise_unit(MetricType.weight, None) == "kg"
    # ...but whitespace is still tidied, so " kg " and "kg" are one series, not two.
    assert normalise_unit(MetricType.weight, "  kg  ") == "kg"


def test_canonical_unit_conversion_is_exact_where_defined():
    v, u = to_canonical(MetricType.weight, 10.0, "lb")
    assert u == "kg" and v == pytest.approx(4.5359237)
    v, u = to_canonical(MetricType.temperature, 98.6, "°F")
    assert u == "°C" and v == pytest.approx(37.0)
    v, u = to_canonical(MetricType.blood_glucose, 90.0, "mg/dL")
    assert u == "mmol/L" and v == pytest.approx(4.9950, abs=1e-3)
    # An unknown unit is NOT silently assumed to be canonical.
    assert to_canonical(MetricType.weight, 5.0, "zzz") == (None, "zzz")


def test_canonical_unit_is_the_metrics_own():
    assert canonical_unit(MetricType.weight) == "kg"
    assert canonical_unit(MetricType.temperature) == "°C"
    assert canonical_unit(MetricType.blood_glucose) == "mmol/L"


# -------------------------------------------------------------------------- bounds


def test_every_bounded_metric_has_a_sane_bound_table():
    for metric, b in METRIC_BOUNDS.items():
        assert b.hard_min < b.hard_max, metric
        assert b.hard_min <= b.soft_min <= b.soft_max <= b.hard_max, metric


@pytest.mark.parametrize(
    ("metric", "value", "unit", "ok"),
    [
        (MetricType.weight, 76.0, "kg", True),
        (MetricType.weight, -12.0, "kg", False),
        (MetricType.weight, 0.0, "kg", False),
        (MetricType.weight, 999999.0, "kg", False),
        (MetricType.weight, 168.0, "lb", True),  # 76 kg expressed imperially
        (MetricType.weight, -100.0, "lb", False),
        (MetricType.height, 174.0, "cm", True),
        (MetricType.height, 0.0, "cm", False),
        (MetricType.temperature, 38.4, "°C", True),
        (MetricType.temperature, 101.1, "°F", True),
        (MetricType.temperature, 500.0, "°C", False),
        (MetricType.oxygen_saturation, 97.0, "%", True),
        (MetricType.oxygen_saturation, 140.0, "%", False),
        (MetricType.blood_glucose, 5.4, "mmol/L", True),
        (MetricType.blood_glucose, -1.0, "mmol/L", False),
        (MetricType.steps, 12000.0, "steps", True),
        (MetricType.steps, -5.0, "steps", False),
        # A known metric must use a supported unit.
        (MetricType.weight, 5.0, "zzz", False),
        # A metric with no bounds table accepts anything finite.
        (MetricType.other, 12345.0, "widgets", True),
    ],
)
def test_hard_bounds(metric, value, unit, ok):
    assert within_hard_bounds(metric, value, unit) is ok


def test_soft_bounds_flag_without_rejecting():
    """A 3-day fever and a hypertensive crisis are unusual but real — flagged, never blocked."""
    assert within_hard_bounds(MetricType.temperature, 41.5, "°C") is True
    assert within_soft_bounds(MetricType.temperature, 41.5, "°C") is False
    assert within_soft_bounds(MetricType.temperature, 36.8, "°C") is True
    assert within_hard_bounds(MetricType.blood_pressure, 220.0, "mmHg") is True
    assert within_soft_bounds(MetricType.blood_pressure, 220.0, "mmHg") is False


# ------------------------------------------------------------------- through the API


@pytest.mark.asyncio
async def test_api_rejects_impossible_values(client):
    token, unit_id, self_id = await _ctx(client, "val-hard@example.com")
    for bad in (-12.0, 0.0, 999999.0):
        r = await _log(client, token, unit_id, self_id, value=bad)
        assert r.status_code == 422, f"{bad} should be rejected, got {r.status_code}"
        assert "weight" in r.text.lower() or "value" in r.text.lower()


@pytest.mark.asyncio
async def test_api_accepts_a_real_outlier(client):
    """The soft band must not become a hard one — a genuine fever still logs."""
    token, unit_id, self_id = await _ctx(client, "val-soft@example.com")
    r = await _log(
        client, token, unit_id, self_id, metric_type="temperature", unit="°C", value=41.5
    )
    assert r.status_code == 201, r.text


@pytest.mark.asyncio
async def test_api_keeps_legacy_normalised_unit_storage(client):
    """Aliases retain the legacy normalized public/storage unit; provenance has its own column."""
    token, unit_id, self_id = await _ctx(client, "val-unit@example.com")
    r = await _log(client, token, unit_id, self_id, unit="Kilogrammes", value=76.4)
    assert r.status_code == 201, r.text
    assert r.json()["unit"] == "kg"

    r = await _log(client, token, unit_id, self_id, unit="KG", value=76.2)
    assert r.status_code == 201
    assert r.json()["unit"] == "kg"

    rows = (
        await client.get(
            f"/families/{unit_id}/measurements",
            params={"member_id": self_id, "metric_type": "weight"},
            headers=_auth(token),
        )
    ).json()
    assert {m["unit"] for m in rows} == {"kg"}


@pytest.mark.asyncio
async def test_api_preserves_a_genuinely_custom_unit(client):
    token, unit_id, self_id = await _ctx(client, "val-custom@example.com")
    r = await _log(
        client,
        token,
        unit_id,
        self_id,
        metric_type="other",
        custom_metric="Ketones",
        unit="mmol",
        value=0.4,
    )
    assert r.status_code == 201, r.text
    assert r.json()["unit"] == "mmol"


@pytest.mark.asyncio
async def test_batch_skips_bad_rows_and_reports_them(client):
    """Bulk ingest must never fail wholesale on one bad reading — but it must say what it
    dropped, not silently report everything as imported."""
    token, unit_id, self_id = await _ctx(client, "val-batch@example.com")
    now = datetime.datetime.now(tz=datetime.UTC)
    rows = [
        {
            "member_id": self_id,
            "metric_type": "weight",
            "unit": "kg",
            "value": 76.0,
            "measured_at": (now - datetime.timedelta(days=1)).isoformat(),
        },
        {
            "member_id": self_id,
            "metric_type": "weight",
            "unit": "kg",
            "value": -999.0,
            "measured_at": (now - datetime.timedelta(days=2)).isoformat(),
        },
        {
            "member_id": self_id,
            "metric_type": "weight",
            "unit": "Kilogrammes",
            "value": 75.5,
            "measured_at": (now - datetime.timedelta(days=3)).isoformat(),
        },
    ]
    r = await client.post(
        f"/families/{unit_id}/measurements/batch",
        json={"measurements": rows, "source": "health_app"},
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    out = r.json()
    assert len(out) == 2, "the impossible row is skipped, the other two land"
    assert {m["unit"] for m in out} == {"kg"}


@pytest.mark.asyncio
async def test_patch_is_bounded_too(client):
    """The edit path was unbounded even where the create path was not."""
    token, unit_id, self_id = await _ctx(client, "val-patch@example.com")
    created = (await _log(client, token, unit_id, self_id, value=76.0)).json()
    r = await client.patch(
        f"/families/{unit_id}/measurements/{created['id']}",
        json={"value": -999.0},
        headers=_auth(token),
    )
    assert r.status_code == 422, r.text

    r = await client.patch(
        f"/families/{unit_id}/measurements/{created['id']}",
        json={"value": 75.0, "unit": "KG"},
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    assert r.json()["unit"] == "kg"


@pytest.mark.asyncio
async def test_bounds_are_published_on_the_contract(client):
    """Clients mirror the hard bounds onto their number inputs and use the soft band to ask
    for confirmation, so the numbers have to come from the server, not be duplicated."""
    token, unit_id, _ = await _ctx(client, "val-contract@example.com")
    r = await client.get("/measurement-bounds", headers=_auth(token))
    assert r.status_code == 200, r.text
    body = {b["metric_type"]: b for b in r.json()}
    assert body["weight"]["hard_min"] > 0
    assert body["weight"]["hard_max"] < 1000
    assert body["weight"]["unit"] == "kg"
    assert body["temperature"]["soft_max"] < body["temperature"]["hard_max"]


@pytest.mark.asyncio
async def test_csv_import_refuses_impossible_values_and_reports_them(client):
    """The file importer builds drafts directly rather than through ``MeasurementCreate``, so it
    was the one ingress still accepting `-999 kg` and a unit of `zzz` — and it reported the
    whole file as "7 imported" regardless.
    """
    token, unit_id, self_id = await _ctx(client, "csv-import-bounds@example.com")
    csv = (
        "metric,value,unit,date\n"
        "weight,76.4,kg,2026-08-01\n"
        "weight,-999,kg,2026-08-02\n"
        "weight,75.9,Kilogrammes,2026-08-03\n"
        "weight,999999,kg,2026-08-04\n"
    )
    r = await client.post(
        f"/families/{unit_id}/measurements/import",
        files={"file": ("readings.csv", csv.encode(), "text/csv")},
        data={"member_id": self_id, "format": "csv"},
        headers=_auth(token),
    )
    assert r.status_code in (200, 201), r.text
    body = r.json()

    assert body["created"] == 2, "only the two plausible rows land"
    assert len(body["rejected"]) == 2
    assert {round(x["value"]) for x in body["rejected"]} == {-999, 999999}
    for x in body["rejected"]:
        assert "plausible" in x["reason"]
    # The alias was folded rather than dropped, and the report says so.
    assert body["normalised_units"].get("Kilogrammes") == "kg"

    rows = (
        await client.get(
            f"/families/{unit_id}/measurements",
            # An explicit start: the list defaults to the last 90 days, which the CSV's
            # fixed dates fall out of as the calendar moves on.
            params={"member_id": self_id, "metric_type": "weight", "start": "1900-01-01T00:00:00Z"},
            headers=_auth(token),
        )
    ).json()
    assert {m["unit"] for m in rows} == {"kg"}
    assert all(0 < m["value"] < 1000 for m in rows)


@pytest.mark.asyncio
async def test_csv_import_reports_duplicates_separately(client):
    """Re-uploading the same export is a duplicate, not a rejection — the report tells them
    apart so "nothing imported" has a cause the user can act on."""
    token, unit_id, self_id = await _ctx(client, "csv-import-dupes@example.com")
    csv = "metric,value,unit,date\nweight,76.4,kg,2026-08-01\nweight,76.2,kg,2026-08-02\n"
    files = {"file": ("readings.csv", csv.encode(), "text/csv")}
    data = {"member_id": self_id, "format": "csv"}

    first = await client.post(
        f"/families/{unit_id}/measurements/import", files=files, data=data, headers=_auth(token)
    )
    assert first.json()["created"] == 2

    second = await client.post(
        f"/families/{unit_id}/measurements/import",
        files={"file": ("readings.csv", csv.encode(), "text/csv")},
        data=data,
        headers=_auth(token),
    )
    body = second.json()
    assert body["created"] == 0
    assert body["duplicates"] == 2
    assert body["rejected"] == []


@pytest.mark.asyncio
async def test_outlier_review_finds_readings_worth_a_second_look(client):
    """The bounds stop NEW corruption, but rows written before them are still stored, and a
    migration must not rewrite someone's readings unasked. This is the remedy: a list of
    readings outside the SOFT band, so a person can find and fix them themselves.

    It is deliberately the soft band, not the hard one — a hard-bound row can no longer be
    written, so a review built on hard bounds would find nothing on a healthy install and
    miss exactly the legacy rows it exists for.
    """
    token, unit_id, self_id = await _ctx(client, "outliers@example.com")
    now = datetime.datetime.now(tz=datetime.UTC)

    # Ordinary readings, plus one plausible-but-unusual weight and one real fever.
    rows = [
        {
            "member_id": self_id,
            "metric_type": "weight",
            "unit": "kg",
            "value": 76 + i * 0.1,
            "measured_at": (now - datetime.timedelta(days=i + 1)).isoformat(),
        }
        for i in range(5)
    ]
    rows.append(
        {
            "member_id": self_id,
            "metric_type": "weight",
            "unit": "kg",
            "value": 420.0,
            "measured_at": (now - datetime.timedelta(days=10)).isoformat(),
        }
    )
    rows.append(
        {
            "member_id": self_id,
            "metric_type": "temperature",
            "unit": "°C",
            "value": 41.4,
            "measured_at": (now - datetime.timedelta(days=11)).isoformat(),
        }
    )
    r = await client.post(
        f"/families/{unit_id}/measurements/batch",
        json={"measurements": rows, "source": "manual"},
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text

    r = await client.get(
        f"/families/{unit_id}/measurements/outliers",
        params={"member_id": self_id},
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    out = r.json()
    values = sorted(x["value"] for x in out)
    assert values == [41.4, 420.0], "only the unusual readings, and both of them"
    for x in out:
        assert x["reason"]
        assert x["id"] and x["metric_type"]
        # Plausibility of an ENTRY, never a clinical reference range.
        assert "usual entry range" in x["reason"]
        assert "normal" not in x["reason"] and "reference" not in x["reason"]

    # Every ordinary reading is left alone.
    assert all(x["value"] not in (76.0, 76.1, 76.2) for x in out)


@pytest.mark.asyncio
async def test_outlier_review_is_empty_for_ordinary_data(client):
    """Silence is a result: a person with nothing odd must see nothing, not a near-miss list."""
    token, unit_id, self_id = await _ctx(client, "outliers-clean@example.com")
    now = datetime.datetime.now(tz=datetime.UTC)
    rows = [
        {
            "member_id": self_id,
            "metric_type": "weight",
            "unit": "kg",
            "value": 76 + i * 0.2,
            "measured_at": (now - datetime.timedelta(days=i + 1)).isoformat(),
        }
        for i in range(10)
    ]
    await client.post(
        f"/families/{unit_id}/measurements/batch",
        json={"measurements": rows, "source": "manual"},
        headers=_auth(token),
    )
    r = await client.get(
        f"/families/{unit_id}/measurements/outliers",
        params={"member_id": self_id},
        headers=_auth(token),
    )
    assert r.status_code == 200
    assert r.json() == []


@pytest.mark.asyncio
async def test_outlier_review_respects_a_personal_range_override(client):
    """A person who set their own band has told us what normal means for them."""
    token, unit_id, self_id = await _ctx(client, "outliers-override@example.com")
    now = datetime.datetime.now(tz=datetime.UTC)
    await client.post(
        f"/families/{unit_id}/measurements",
        json={
            "member_id": self_id,
            "metric_type": "resting_heart_rate",
            "unit": "bpm",
            "value": 34.0,
            "measured_at": (now - datetime.timedelta(days=1)).isoformat(),
        },
        headers=_auth(token),
    )
    # 34 bpm is below the generic soft floor, so it shows up...
    r = await client.get(
        f"/families/{unit_id}/measurements/outliers",
        params={"member_id": self_id},
        headers=_auth(token),
    )
    assert [x["value"] for x in r.json()] == [34.0]

    # ...until this athlete records that 30-60 is their normal.
    r = await client.put(
        f"/families/{unit_id}/metric-ranges",
        json={
            "member_id": self_id,
            "metric_type": "resting_heart_rate",
            "unit": "bpm",
            "low": 30,
            "high": 60,
        },
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    r = await client.get(
        f"/families/{unit_id}/measurements/outliers",
        params={"member_id": self_id},
        headers=_auth(token),
    )
    assert r.json() == [], "their own band is the one that counts"


@pytest.mark.asyncio
async def test_registry_typed_refusal_and_merged_patch(client, monkeypatch):
    token, fid, mid = await _ctx(client, "registry-refusal@example.com")
    bad = await _log(client, token, fid, mid, unit="zzz")
    assert bad.status_code == 422
    assert bad.json()["detail"]["code"] == "measurement_unit_unsupported"
    assert bad.json()["detail"]["allowed_units"] == ["kg", "lb", "st", "g"]
    made = (await _log(client, token, fid, mid, value=100)).json()
    before = next(
        row
        for row in (
            await client.get(
                f"/families/{fid}/measurements", headers=_auth(token), params={"member_id": mid}
            )
        ).json()
        if row["id"] == made["id"]
    )
    import app.api.measurement as api

    calls = []

    async def publish(*args, **kwargs):
        calls.append(args)

    monkeypatch.setattr(api, "publish_change", publish)
    for patch in [{"unit": "g"}, {"unit": "zzz"}, {"value": -1}]:
        r = await client.patch(
            f"/families/{fid}/measurements/{before['id']}", headers=_auth(token), json=patch
        )
        assert r.status_code == 422
        assert isinstance(r.json()["detail"], dict)
    assert calls == []
    rows = (
        await client.get(
            f"/families/{fid}/measurements", headers=_auth(token), params={"member_id": mid}
        )
    ).json()
    assert next(row for row in rows if row["id"] == before["id"]) == before


@pytest.mark.asyncio
async def test_registry_paired_patch_and_null_semantics(client):
    token, fid, mid = await _ctx(client, "registry-pair@example.com")
    before = (
        await _log(
            client, token, fid, mid, metric_type="blood_pressure", value=120, value2=80, unit="mmHg"
        )
    ).json()
    url = f"/families/{fid}/measurements/{before['id']}"
    r = await client.patch(url, headers=_auth(token), json={"unit": "kPa"})
    assert r.status_code == 422
    assert r.json()["detail"]["field"] == "value"
    r = await client.patch(url, headers=_auth(token), json={"unit": "kPa", "value": 16})
    assert r.status_code == 422
    assert r.json()["detail"]["field"] == "value2"
    r = await client.patch(url, headers=_auth(token), json={"value": 121})
    assert r.status_code == 200 and r.json()["value2"] == 80
    r = await client.patch(url, headers=_auth(token), json={"value2": None})
    assert r.status_code == 200 and r.json()["value2"] is None
    assert (await client.patch(url, headers=_auth(token), json={"value": None})).status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["report_rejections=true", "report_skipped_cloud=true", ""])
async def test_registry_batch_receipt_and_safe_logs(client, caplog, query):
    token, fid, mid = await _ctx(client, "receipt-" + str(len(query)) + "@example.com")
    base = {"member_id": mid, "metric_type": "weight", "unit": "kg", "value": 70}
    r = await client.post(
        f"/families/{fid}/measurements/batch?{query}",
        headers=_auth(token),
        json={
            "measurements": [
                base,
                {**base, "unit": "secretunit"},
                {**base, "value": 999999},
                {**base, "value": None},
            ]
        },
    )
    assert r.status_code == 201
    body = r.json()
    # Text refuses the whole batch, and is never echoed or logged.
    refused = await client.post(
        f"/families/{fid}/measurements/batch?{query}",
        headers=_auth(token),
        json={"measurements": [base, {**base, "value": "secretvalue"}]},
    )
    assert refused.status_code == 422 and "secretvalue" not in refused.text
    if query:
        assert len(body["measurements"]) == 1
        assert body["skipped_invalid"] == 3
        assert [x["index"] for x in body["rejected"]] == [1, 2, 3]
        assert [x["detail"]["code"] for x in body["rejected"]] == [
            "measurement_unit_unsupported",
            "measurement_value_out_of_bounds",
            "validation_error",
        ]
    else:
        assert len(body) == 1
    assert (
        "secretunit" not in caplog.text
        and "secretvalue" not in caplog.text
        and "999999" not in caplog.text
    )


@pytest.mark.asyncio
async def test_phone_health_wire_units_pass_batch_without_refusals(client):
    from tests.test_measurement_unit_registry import (
        PHONE_CUSTOM_SENDER_SAMPLES,
        PHONE_SENDER_SAMPLES,
    )

    token, fid, mid = await _ctx(client, "phone-wire-units@example.com")
    samples = [
        {"metric_type": metric, "value": value, "unit": unit}
        for metric, value, unit in PHONE_SENDER_SAMPLES
    ] + [
        {"metric_type": "other", "custom_metric": custom, "value": value, "unit": unit}
        for custom, value, unit in PHONE_CUSTOM_SENDER_SAMPLES
    ]
    response = await client.post(
        f"/families/{fid}/measurements/batch?report_rejections=true",
        headers=_auth(token),
        json={
            "source": "health_app",
            "measurements": [{**sample, "member_id": mid} for sample in samples],
        },
    )
    assert response.status_code == 201, response.text
    receipt = response.json()
    assert receipt["skipped_invalid"] == receipt["skipped_cloud"] == 0
    assert receipt["rejected"] == []
    assert len(receipt["measurements"]) == len(samples)
    assert all(row["source"] == "health_app" for row in receipt["measurements"])


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["NaN", "Infinity", "-Infinity"])
async def test_registry_nonfinite_json(client, value):
    import json

    token, fid, mid = await _ctx(client, "finite-" + value.replace("-", "") + "@example.com")
    for field in ["value", "value2"]:
        body = {
            "member_id": mid,
            "metric_type": "weight",
            "unit": "kg",
            "value": 70,
            field: "PLACEHOLDER",
        }
        raw = json.dumps(body).replace('"PLACEHOLDER"', value)
        r = await client.post(
            f"/families/{fid}/measurements",
            headers={**_auth(token), "Content-Type": "application/json"},
            content=raw,
        )
        assert r.status_code == 422
        assert r.json()["detail"]["field"] == field


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "metric,value,unit",
    [
        ("blood_glucose", 5.40546, "mg/dL"),
        ("blood_glucose", 1081.092, "mg/dL"),
        ("blood_glucose", 999, "mg/dL"),
        ("blood_glucose", 6.2, "  "),
        ("blood_glucose", 6.2, None),
        ("inr", 1.2, ""),
        ("temperature", 41.5, "°C"),
        ("other", -2, "cups"),
    ],
)
async def test_registry_single_entry_contract_defaults_and_urgent_possible_values(
    client, metric, value, unit
):
    token, fid, mid = await _ctx(client, "entry-defaults@example.com")
    r = await _log(client, token, fid, mid, metric_type=metric, value=value, unit=unit)
    assert r.status_code == 201, r.text
    assert r.json()["value"] == value
    assert r.json()["unit"] == (
        "mmol/L" if metric == "blood_glucose" and (unit is None or not unit.strip()) else unit
    )
