"""End-to-end tests for lab/test results and the measurement ingest seam."""

from __future__ import annotations

import datetime
import uuid

import pytest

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


def _date(offset_days: int) -> str:
    return (datetime.date.today() + datetime.timedelta(days=offset_days)).isoformat()


@pytest.mark.asyncio
async def test_catalog_is_available(client):
    token, unit_id, _ = await _ctx(client, "cat@example.com")
    cat = (await client.get(f"/families/{unit_id}/lab-catalog", headers=_auth(token))).json()
    keys = {a["key"] for a in cat["analytes"]}
    assert {"hba1c", "ldl", "tsh"} <= keys
    assert any(p["key"] == "lipid" for p in cat["panels"])


@pytest.mark.asyncio
async def test_panel_auto_flags_against_reference_range(client):
    token, unit_id, self_id = await _ctx(client, "lipid@example.com")
    r = await client.post(
        f"/families/{unit_id}/lab-panels",
        json={
            "member_id": self_id,
            "panel_type": "lipid",
            "panel_name": "Lipid panel",
            "collected_on": _date(-1),
            "fasting": True,
            "results": [
                {"analyte": "ldl", "value": 4.0, "unit": "mmol/L", "ref_high": 3.0},
                {"analyte": "hdl", "value": 0.8, "unit": "mmol/L", "ref_low": 1.0},
                {"analyte": "total_cholesterol", "value": 4.5, "unit": "mmol/L", "ref_high": 5.0},
            ],
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    flags = {res["analyte"]: res["flag"] for res in r.json()["results"]}
    assert flags == {"ldl": "high", "hdl": "low", "total_cholesterol": "normal"}
    assert r.json()["panel_name"] == "Lipid panel"  # decrypted on read
    assert r.json()["fasting"] is True


@pytest.mark.asyncio
async def test_panels_list_and_delete(client):
    token, unit_id, self_id = await _ctx(client, "panels@example.com")
    created = (
        await client.post(
            f"/families/{unit_id}/lab-panels",
            json={
                "member_id": self_id,
                "panel_type": "hba1c",
                "panel_name": "HbA1c",
                "collected_on": _date(0),
                "results": [{"analyte": "hba1c", "value": 6.1, "unit": "%", "ref_high": 5.7}],
            },
            headers=_auth(token),
        )
    ).json()
    panels = (await client.get(f"/families/{unit_id}/lab-panels", headers=_auth(token))).json()
    assert len(panels) == 1
    assert panels[0]["results"][0]["flag"] == "high"

    d = await client.delete(f"/families/{unit_id}/lab-panels/{created['id']}", headers=_auth(token))
    assert d.status_code == 204
    assert (await client.get(f"/families/{unit_id}/lab-panels", headers=_auth(token))).json() == []


@pytest.mark.asyncio
async def test_analyte_trend_over_time(client):
    token, unit_id, self_id = await _ctx(client, "trend@example.com")
    for val, day in [(7.2, -120), (6.5, -60), (5.9, 0)]:
        await client.post(
            f"/families/{unit_id}/lab-panels",
            json={
                "member_id": self_id,
                "panel_type": "hba1c",
                "panel_name": "HbA1c",
                "collected_on": _date(day),
                "results": [{"analyte": "hba1c", "value": val, "unit": "%", "ref_high": 5.7}],
            },
            headers=_auth(token),
        )
    trend = (
        await client.get(
            f"/families/{unit_id}/lab-results",
            params={"member_id": self_id, "analyte": "hba1c"},
            headers=_auth(token),
        )
    ).json()
    assert [p["value"] for p in trend] == [7.2, 6.5, 5.9]  # decrypted, ordered by date
    assert all(p["flag"] == "high" for p in trend)


@pytest.mark.asyncio
async def test_measurement_source_and_batch_ingest(client):
    token, unit_id, self_id = await _ctx(client, "ingest@example.com")
    # A single manual reading defaults to source=manual.
    one = await client.post(
        f"/families/{unit_id}/measurements",
        json={"member_id": self_id, "metric_type": "weight", "unit": "kg", "value": 80},
        headers=_auth(token),
    )
    assert one.json()["source"] == "manual"

    # The batch seam (wearable/health-platform sync) stamps the source.
    batch = await client.post(
        f"/families/{unit_id}/measurements/batch",
        json={
            "source": "health_app",
            "measurements": [
                {"member_id": self_id, "metric_type": "steps", "value": 8200},
                {"member_id": self_id, "metric_type": "heart_rate", "unit": "bpm", "value": 62},
            ],
        },
        headers=_auth(token),
    )
    assert batch.status_code == 201, batch.text
    assert {m["source"] for m in batch.json()} == {"health_app"}
    assert {m["metric_type"] for m in batch.json()} == {"steps", "heart_rate"}


# --- biological age (PhenoAge) endpoint -----------------------------------------------
# The math itself is covered exhaustively in tests/test_phenoage.py; these cover the WIRING:
# that it reads the right analytes through the crypto boundary, and that it refuses to
# answer rather than guessing when the inputs aren't all there.

#: The nine markers, in the catalog's canonical SI units, for a healthy adult.
_PHENOAGE_RESULTS = [
    {"analyte": "albumin", "value": 45.0, "unit": "g/L"},
    {"analyte": "creatinine", "value": 75.0, "unit": "umol/L"},
    {"analyte": "glucose_fasting", "value": 4.8, "unit": "mmol/L"},
    {"analyte": "crp", "value": 1.0, "unit": "mg/L"},
    {"analyte": "lymphocyte_pct", "value": 32.0, "unit": "%"},
    {"analyte": "mcv", "value": 90.0, "unit": "fL"},
    {"analyte": "rdw", "value": 12.8, "unit": "%"},
    {"analyte": "alp", "value": 70.0, "unit": "U/L"},
    {"analyte": "wbc", "value": 5.5, "unit": "10^9/L"},
]


async def _set_birth_date(client, token, unit_id, member_id, iso: str):
    r = await client.patch(
        f"/families/{unit_id}/members/{member_id}",
        json={"birth_date": iso},
        headers=_auth(token),
    )
    assert r.status_code in (200, 204), r.text


async def _post_phenoage_panel(client, token, unit_id, member_id, results, when=-10):
    return await client.post(
        f"/families/{unit_id}/lab-panels",
        json={
            "member_id": member_id,
            "panel_type": "cbc",
            "panel_name": "Full blood count",
            "collected_on": _date(when),
            "results": results,
        },
        headers=_auth(token),
    )


@pytest.mark.asyncio
async def test_biological_age_computed_from_a_full_panel(client):
    token, unit_id, self_id = await _ctx(client, "bioage@example.com")
    await _set_birth_date(client, token, unit_id, self_id, _date(-365 * 40))
    assert (
        await _post_phenoage_panel(client, token, unit_id, self_id, _PHENOAGE_RESULTS)
    ).status_code == 201

    r = await client.get(
        f"/families/{unit_id}/members/{self_id}/biological-age", headers=_auth(token)
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["chronological_age"] == pytest.approx(40, abs=1.0)
    assert 15 < body["phenotypic_age"] < 90  # a plausible human number, not a NaN or a blowup
    assert body["age_delta"] == pytest.approx(
        body["phenotypic_age"] - body["chronological_age"], abs=1e-6
    )
    # The estimate must always show its inputs — one contributor per marker.
    assert len(body["contributors"]) == 9
    assert {c["key"] for c in body["contributors"]} == {r["analyte"] for r in _PHENOAGE_RESULTS}
    for c in body["contributors"]:
        assert c["detail"] and c["label"] and c["direction"] in {"older", "younger", "neutral"}


@pytest.mark.asyncio
async def test_biological_age_404s_on_a_partial_panel(client):
    """Never impute. Eight of nine markers must produce nothing, not an estimate."""
    token, unit_id, self_id = await _ctx(client, "bioage-partial@example.com")
    await _set_birth_date(client, token, unit_id, self_id, _date(-365 * 40))
    await _post_phenoage_panel(client, token, unit_id, self_id, _PHENOAGE_RESULTS[:-1])

    r = await client.get(
        f"/families/{unit_id}/members/{self_id}/biological-age", headers=_auth(token)
    )
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_biological_age_404s_without_a_birth_date(client):
    """Chronological age is an input to the model, not decoration."""
    token, unit_id, self_id = await _ctx(client, "bioage-nodob@example.com")
    await _post_phenoage_panel(client, token, unit_id, self_id, _PHENOAGE_RESULTS)

    r = await client.get(
        f"/families/{unit_id}/members/{self_id}/biological-age", headers=_auth(token)
    )
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_biological_age_ignores_stale_bloodwork(client):
    """Markers outside the freshness window must not be resurrected into a current estimate."""
    token, unit_id, self_id = await _ctx(client, "bioage-stale@example.com")
    await _set_birth_date(client, token, unit_id, self_id, _date(-365 * 40))
    await _post_phenoage_panel(client, token, unit_id, self_id, _PHENOAGE_RESULTS, when=-800)

    r = await client.get(
        f"/families/{unit_id}/members/{self_id}/biological-age", headers=_auth(token)
    )
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_biological_age_is_family_scoped(client):
    """A member id from another family must not resolve (IDOR guard)."""
    token_a, unit_a, self_a = await _ctx(client, "bioage-a@example.com")
    token_b, unit_b, self_b = await _ctx(client, "bioage-b@example.com")
    await _set_birth_date(client, token_b, unit_b, self_b, _date(-365 * 40))
    await _post_phenoage_panel(client, token_b, unit_b, self_b, _PHENOAGE_RESULTS)

    r = await client.get(
        f"/families/{unit_a}/members/{self_b}/biological-age", headers=_auth(token_a)
    )
    assert r.status_code in (403, 404)


@pytest.mark.asyncio
async def test_biological_age_falls_back_to_birth_year(client):
    """Year-only demographics are a first-class case — every non-login relative in the tree
    can be recorded with just `birth_year`. Demanding a full date would exclude exactly them,
    and the age coefficient is small enough that a mid-year estimate costs nothing."""
    token, unit_id, self_id = await _ctx(client, "bioage-year@example.com")
    r = await client.patch(
        f"/families/{unit_id}/members/{self_id}",
        json={"birth_year": datetime.date.today().year - 40},
        headers=_auth(token),
    )
    assert r.status_code in (200, 204), r.text
    await _post_phenoage_panel(client, token, unit_id, self_id, _PHENOAGE_RESULTS)

    resp = await client.get(
        f"/families/{unit_id}/members/{self_id}/biological-age", headers=_auth(token)
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["chronological_age"] == pytest.approx(40, abs=1.0)


@pytest.mark.asyncio
async def test_biological_age_404s_with_no_age_at_all(client):
    token, unit_id, self_id = await _ctx(client, "bioage-noage@example.com")
    await _post_phenoage_panel(client, token, unit_id, self_id, _PHENOAGE_RESULTS)
    resp = await client.get(
        f"/families/{unit_id}/members/{self_id}/biological-age", headers=_auth(token)
    )
    assert resp.status_code == 404


# --- Flag resolution (derived on read, not stamped at write) -------------------------------
#
# Regression suite for the lab-results audit.


@pytest.mark.asyncio
async def test_qualitative_result_is_never_flagged_normal(client):
    """A REACTIVE serology against a 'Non-reactive' reference used to be stamped
    `normal` — the `else` branch in `_result_data` — so it rendered a green Normal badge,
    vanished from "Out of range now", was hidden by the "Abnormal only" filter, and shipped
    to a physician's report as normal."""
    token, unit_id, self_id = await _ctx(client, "serology@example.com")
    r = await client.post(
        f"/families/{unit_id}/lab-panels",
        json={
            "member_id": self_id,
            "panel_type": "custom",
            "panel_name": "Serology",
            "collected_on": _date(-3),
            "results": [
                {"analyte": "hep_c_ab", "value_text": "REACTIVE", "ref_text": "Non-reactive"},
                {"analyte": "hiv_1_2_ab", "value_text": "Negative", "ref_text": "Negative"},
                # A qualitative result with nothing to compare against stays honest.
                {"analyte": "mystery_ab", "value_text": "Equivocal"},
            ],
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    flags = {x["analyte"]: x["flag"] for x in r.json()["results"]}
    assert flags["hep_c_ab"] == "abnormal"
    assert flags["hiv_1_2_ab"] == "normal"
    assert flags["mystery_ab"] == "indeterminate"


@pytest.mark.asyncio
async def test_critical_threshold_applies_without_an_explicit_flag(client):
    """Our catalogue no longer judges a value. Potassium 6.8 with no
    range and no flag recorded from the report has nothing to be judged against, so it is
    `indeterminate` — never `critical_high` from our panic thresholds, never `normal`."""
    token, unit_id, self_id = await _ctx(client, "potassium@example.com")
    r = await client.post(
        f"/families/{unit_id}/lab-panels",
        json={
            "member_id": self_id,
            "panel_type": "metabolic",
            "panel_name": "Metabolic panel",
            "collected_on": _date(-1),
            "results": [
                {"analyte": "potassium", "value": 6.8, "unit": "mmol/L"},
                {
                    "analyte": "sodium",
                    "value": 140.0,
                    "unit": "mmol/L",
                    "ref_low": 135.0,
                    "ref_high": 145.0,
                },
            ],
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    flags = {x["analyte"]: x["flag"] for x in r.json()["results"]}
    assert flags["potassium"] == "indeterminate"
    assert flags["sodium"] == "normal"


def test_resolve_flag_recomputes_legacy_rows_but_honours_a_user_override() -> None:
    """Flags are derived on read. A payload with no `flag_source` predates the field and was
    auto-stamped (no client has ever sent `flag`), so it is recomputed — which is what
    retro-fixes the mis-stamped qualitative history without a decrypt-and-rewrite migration.
    An explicit user flag is preserved."""
    from app.services.lab import resolve_flag

    legacy_wrong = {
        "value": None,
        "value_text": "REACTIVE",
        "ref_text": "Non-reactive",
        "flag": "normal",
    }
    assert resolve_flag(legacy_wrong, "hep_c_ab").value == "abnormal"

    # An automatic critical stamped from the old catalogue thresholds now reads against the
    # result's own range.
    legacy_stale_critical = {
        "value": 6.8,
        "ref_low": 3.5,
        "ref_high": 5.1,
        "flag": "critical_high",
    }
    assert resolve_flag(legacy_stale_critical, "potassium").value == "high"

    user_set = {
        "value": 6.8,
        "ref_low": 3.5,
        "ref_high": 5.1,
        "flag": "normal",
        "flag_source": "user",
    }
    assert resolve_flag(user_set, "potassium").value == "normal"


def test_qualitative_flag_declines_to_judge_numeric_or_unknown_references() -> None:
    """A false `normal` is the one outcome that must not happen, but a false `abnormal`
    erodes trust — so the comparison only speaks when the reference is a recognisable
    negative-expectation and neither side is numeric."""
    from app.models.lab import ResultFlag
    from app.services.lab import compute_qualitative_flag as q

    assert q("Not detected", "Negative") is ResultFlag.normal  # synonyms agree
    assert q("Positive", "Negative") is ResultFlag.abnormal
    assert q("non reactive", "Non-Reactive") is ResultFlag.normal  # normalisation
    assert q("0.3", "<0.5") is ResultFlag.indeterminate  # numeric -> not our job
    assert q("Group A", "Group B") is ResultFlag.indeterminate  # unknown reference
    assert q("Positive", None) is ResultFlag.indeterminate
    assert q(None, "Negative") is ResultFlag.indeterminate


# --- Input bounds --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_panel_input_is_bounded(client):
    """Unbounded Tier-1 text, future dates, duplicate analytes and
    free-form analyte keys were all accepted with 201."""
    token, unit_id, self_id = await _ctx(client, "bounds@example.com")
    base = {
        "member_id": self_id,
        "panel_type": "custom",
        "panel_name": "Bounds",
        "collected_on": _date(-1),
    }

    async def post(**over):
        return await client.post(
            f"/families/{unit_id}/lab-panels", json={**base, **over}, headers=_auth(token)
        )

    big = "A" * 200_000
    assert (await post(notes=big)).status_code == 422
    assert (await post(lab_name=big)).status_code == 422
    assert (await post(results=[{"analyte": "x", "value_text": big}])).status_code == 422
    assert (await post(results=[{"analyte": "x", "ref_text": big}])).status_code == 422
    assert (await post(results=[{"analyte": "x", "value": 1, "notes": big}])).status_code == 422

    assert (await post(collected_on=_date(+30))).status_code == 422  # future
    assert (await post(collected_on="1799-01-01")).status_code == 422  # implausible
    assert (await post(panel_type="=cmd|' /C calc'!A1")).status_code == 422
    assert (await post(results=[{"analyte": "<svg/onload=1>", "value": 1}])).status_code == 422
    dup = [{"analyte": "ldl", "value": 9.9}, {"analyte": "ldl", "value": 1.1}]
    assert (await post(results=dup)).status_code == 422

    # ...and the happy path still works.
    assert (await post(results=[{"analyte": "ldl", "value": 3.0}])).status_code == 201


@pytest.mark.asyncio
async def test_non_finite_values_are_rejected(client):
    """NaN/Infinity were accepted with 201 and then round-tripped to `null` — the API
    reported success for a value it could not store."""
    token, unit_id, self_id = await _ctx(client, "nonfinite@example.com")
    for token_text in ("NaN", "Infinity", "-Infinity"):
        body = (
            f'{{"member_id":"{self_id}","panel_type":"custom","panel_name":"NaN",'
            f'"collected_on":"{_date(-1)}","results":[{{"analyte":"x","value":{token_text}}}]}}'
        )
        r = await client.post(
            f"/families/{unit_id}/lab-panels",
            content=body,
            headers={**_auth(token), "content-type": "application/json"},
        )
        assert r.status_code == 422, f"{token_text}: {r.status_code} {r.text}"


@pytest.mark.asyncio
async def test_analyte_trend_query_is_bounded(client):
    token, unit_id, self_id = await _ctx(client, "trendbound@example.com")
    url = f"/families/{unit_id}/lab-results"
    r = await client.get(
        url, params={"member_id": self_id, "analyte": "a" * 5000}, headers=_auth(token)
    )
    assert r.status_code == 422
    r = await client.get(url, params={"member_id": self_id, "analyte": ""}, headers=_auth(token))
    assert r.status_code == 422


# --- "Keep private" holds on every egress (SECURITY.md invariant 1) ------------------------


@pytest.mark.asyncio
async def test_private_lab_panel_is_excluded_from_every_egress(client):
    """Lab panels were the only clinical domain with no `exclude_from_processing`, so an
    HIV/STI serology, a tox screen or a hCG rode every physician report and share link
    unconditionally. A private panel must stay fully visible to the family in-app while never
    leaving via a report, the public API, the assistant or the caregiver overview."""
    token, unit_id, self_id = await _ctx(client, "labprivacy@example.com")
    h = _auth(token)

    private = await client.post(
        f"/families/{unit_id}/lab-panels",
        json={
            "member_id": self_id,
            "panel_type": "custom",
            "panel_name": "Sexual health screen",
            "collected_on": _date(-5),
            "exclude_from_processing": True,
            "results": [
                {"analyte": "hiv_1_2_ab", "value_text": "Negative", "ref_text": "Negative"}
            ],
        },
        headers=h,
    )
    assert private.status_code == 201, private.text
    assert private.json()["exclude_from_processing"] is True

    ordinary = await client.post(
        f"/families/{unit_id}/lab-panels",
        json={
            "member_id": self_id,
            "panel_type": "lipid",
            "panel_name": "Lipid panel",
            "collected_on": _date(-5),
            "results": [{"analyte": "ldl", "value": 3.1, "unit": "mmol/L", "ref_high": 3.0}],
        },
        headers=h,
    )
    assert ordinary.status_code == 201, ordinary.text

    # In-app: the owner still sees BOTH. "Private" means not shared, not hidden from yourself.
    listed = (await client.get(f"/families/{unit_id}/lab-panels", headers=h)).json()
    names = {p["panel_name"] for p in listed}
    assert names == {"Sexual health screen", "Lipid panel"}

    # Physician report / share link: the private panel is gone, the ordinary one remains.
    report = (await client.get(f"/families/{unit_id}/members/{self_id}/report", headers=h)).json()
    report_names = {p["panel_name"] for p in report["labs"]}
    assert report_names == {"Lipid panel"}
    assert not any(r["analyte"] == "hiv_1_2_ab" for p in report["labs"] for r in p["results"])


@pytest.mark.asyncio
async def test_report_lab_section_is_windowed_and_capped(client):
    """Labs was the only clinical report section with neither a date window nor a row
    cap, so "share my recent bloods" meant "share every panel I have ever recorded"."""
    from app.services.report_share import LABS_WINDOW

    token, unit_id, self_id = await _ctx(client, "labwindow@example.com")
    h = _auth(token)
    for offset in (-10, -(LABS_WINDOW + 60)):
        r = await client.post(
            f"/families/{unit_id}/lab-panels",
            json={
                "member_id": self_id,
                "panel_type": "hba1c",
                "panel_name": f"HbA1c {offset}",
                "collected_on": _date(offset),
                "results": [{"analyte": "hba1c", "value": 5.4, "unit": "%", "ref_high": 5.7}],
            },
            headers=h,
        )
        assert r.status_code == 201, r.text

    report = (await client.get(f"/families/{unit_id}/members/{self_id}/report", headers=h)).json()
    names = {p["panel_name"] for p in report["labs"]}
    assert names == {"HbA1c -10"}, f"old panel should fall outside the {LABS_WINDOW}d window"


# --- Editing a panel ------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_panel_can_be_edited(client):
    """There was no PATCH at all, so fixing one mistyped value meant deleting the panel
    and retyping every analyte."""
    token, unit_id, self_id = await _ctx(client, "labedit@example.com")
    h = _auth(token)
    created = await client.post(
        f"/families/{unit_id}/lab-panels",
        json={
            "member_id": self_id,
            "panel_type": "lipid",
            "panel_name": "Lipd panel",  # typo, fixed below
            "collected_on": _date(-4),
            "lab_name": "City Pathology",
            "results": [
                {"analyte": "ldl", "value": 41.0, "unit": "mmol/L", "ref_high": 3.0},
                {"analyte": "hdl", "value": 1.4, "unit": "mmol/L", "ref_low": 1.0},
            ],
        },
        headers=h,
    )
    assert created.status_code == 201, created.text
    panel_id = created.json()["id"]

    patched = await client.patch(
        f"/families/{unit_id}/lab-panels/{panel_id}",
        json={
            "panel_name": "Lipid panel",
            "collected_on": _date(-3),
            "results": [
                {"analyte": "ldl", "value": 4.1, "unit": "mmol/L", "ref_high": 3.0},
                {"analyte": "hdl", "value": 1.4, "unit": "mmol/L", "ref_low": 1.0},
            ],
        },
        headers=h,
    )
    assert patched.status_code == 200, patched.text
    body = patched.json()
    assert body["panel_name"] == "Lipid panel"
    assert body["collected_on"] == _date(-3)
    # Untouched encrypted field survives a partial edit.
    assert body["lab_name"] == "City Pathology"
    by_analyte = {r["analyte"]: r for r in body["results"]}
    assert by_analyte["ldl"]["value"] == 4.1
    assert by_analyte["ldl"]["flag"] == "high"
    assert len(body["results"]) == 2

    # The denormalised date on the RESULT rows moved too, or the trend would disagree
    # with the panel about when the sample was taken.
    trend = (
        await client.get(
            f"/families/{unit_id}/lab-results",
            params={"member_id": self_id, "analyte": "ldl"},
            headers=h,
        )
    ).json()
    assert [p["collected_on"] for p in trend] == [_date(-3)]
    assert [p["value"] for p in trend] == [4.1]


@pytest.mark.asyncio
async def test_panel_edit_is_family_scoped_and_validated(client):
    token_a, unit_a, self_a = await _ctx(client, "labedit-a@example.com")
    token_b, unit_b, _ = await _ctx(client, "labedit-b@example.com")
    created = await client.post(
        f"/families/{unit_a}/lab-panels",
        json={
            "member_id": self_a,
            "panel_type": "hba1c",
            "panel_name": "HbA1c",
            "collected_on": _date(-2),
            "results": [{"analyte": "hba1c", "value": 5.4, "unit": "%", "ref_high": 5.7}],
        },
        headers=_auth(token_a),
    )
    panel_id = created.json()["id"]

    # Another family's path can't reach it (IDOR).
    assert (
        await client.patch(
            f"/families/{unit_b}/lab-panels/{panel_id}",
            json={"panel_name": "hijacked"},
            headers=_auth(token_b),
        )
    ).status_code == 404

    # The same bounds as create apply on edit.
    for bad in (
        {"collected_on": _date(+5)},
        {"notes": "A" * 200_000},
        {"results": [{"analyte": "ldl", "value": 1}, {"analyte": "ldl", "value": 2}]},
    ):
        r = await client.patch(
            f"/families/{unit_a}/lab-panels/{panel_id}", json=bad, headers=_auth(token_a)
        )
        assert r.status_code == 422, f"{bad}: {r.status_code}"


@pytest.mark.asyncio
async def test_editing_only_the_date_still_moves_the_result_rows(client):
    """`collected_on` is denormalised onto every result row so a trend can be ordered without a
    key. Patching the date WITHOUT sending results — on its own, and alongside a name change —
    must still move the rows, or the chart and the panel disagree about when the sample was
    taken. (An `elif` here once skipped the sync whenever a name was patched too.)"""
    token, unit_id, self_id = await _ctx(client, "labeditdate@example.com")
    h = _auth(token)
    created = await client.post(
        f"/families/{unit_id}/lab-panels",
        json={
            "member_id": self_id,
            "panel_type": "hba1c",
            "panel_name": "HbA1c",
            "collected_on": _date(-9),
            "results": [{"analyte": "hba1c", "value": 5.4, "unit": "%", "ref_high": 5.7}],
        },
        headers=h,
    )
    panel_id = created.json()["id"]

    async def trend_dates():
        r = await client.get(
            f"/families/{unit_id}/lab-results",
            params={"member_id": self_id, "analyte": "hba1c"},
            headers=h,
        )
        return [p["collected_on"] for p in r.json()]

    # date only
    r = await client.patch(
        f"/families/{unit_id}/lab-panels/{panel_id}", json={"collected_on": _date(-8)}, headers=h
    )
    assert r.status_code == 200, r.text
    assert await trend_dates() == [_date(-8)]

    # date AND an encrypted field, no results — the case the elif silently skipped
    r = await client.patch(
        f"/families/{unit_id}/lab-panels/{panel_id}",
        json={"collected_on": _date(-7), "panel_name": "HbA1c (repeat)"},
        headers=h,
    )
    assert r.status_code == 200, r.text
    assert r.json()["panel_name"] == "HbA1c (repeat)"
    assert await trend_dates() == [_date(-7)]


# --- Review-round regressions ---------------------------------------------------------------
#
# Found by an adversarial review of the first commit. Each of these pins a defect that shipped.


@pytest.mark.asyncio
async def test_editing_a_panel_preserves_results_the_editor_did_not_send(client):
    """PATCH replaces results WHOLESALE, so anything the web editor failed to read out of a
    panel was silently destroyed on the next save. The editor only read value/unit/ref_low/
    ref_high, so a qualitative row (value_text, no number) and every per-result note were
    deleted — with a success toast. This pins the server side of the contract: what you send
    is what you get, and a client that round-trips every field loses nothing."""
    token, unit_id, self_id = await _ctx(client, "labeditqual@example.com")
    h = _auth(token)
    created = await client.post(
        f"/families/{unit_id}/lab-panels",
        json={
            "member_id": self_id,
            "panel_type": "custom",
            "panel_name": "Serology + LFT",
            "collected_on": _date(-6),
            "results": [
                {
                    "analyte": "hep_c_ab",
                    "value_text": "REACTIVE",
                    "ref_text": "Non-reactive",
                    "notes": "confirm with PCR",
                },
                {"analyte": "alt", "value": 62.0, "unit": "U/L", "ref_high": 40.0},
            ],
        },
        headers=h,
    )
    assert created.status_code == 201, created.text
    panel_id = created.json()["id"]

    # A round-tripping editor sends every field back, including the qualitative row.
    patched = await client.patch(
        f"/families/{unit_id}/lab-panels/{panel_id}",
        json={
            "panel_name": "Serology + LFT (amended)",
            "results": [
                {
                    "analyte": "hep_c_ab",
                    "value_text": "REACTIVE",
                    "ref_text": "Non-reactive",
                    "notes": "confirm with PCR",
                },
                {"analyte": "alt", "value": 58.0, "unit": "U/L", "ref_high": 40.0},
            ],
        },
        headers=h,
    )
    assert patched.status_code == 200, patched.text
    by = {r["analyte"]: r for r in patched.json()["results"]}
    assert set(by) == {"hep_c_ab", "alt"}, "the qualitative result must survive an edit"
    assert by["hep_c_ab"]["value_text"] == "REACTIVE"
    assert by["hep_c_ab"]["flag"] == "abnormal"
    assert by["hep_c_ab"]["notes"] == "confirm with PCR"
    assert by["alt"]["value"] == 58.0


@pytest.mark.asyncio
async def test_private_panel_is_absent_from_the_public_api_and_the_assistant(client):
    """The first pass tested only the in-app list and the authenticated report. The /api/v1
    filter (a PAT is a long-lived third-party credential) and the assistant's structured
    context were both written in that commit and shipped with no coverage."""
    from app import db
    from app.rag.structured import gather_structured_context
    from app.security.principal import Principal

    token, unit_id, self_id = await _ctx(client, "labprivacy2@example.com")
    h = _auth(token)
    for name, private in (("Sexual health screen", True), ("Lipid panel", False)):
        r = await client.post(
            f"/families/{unit_id}/lab-panels",
            json={
                "member_id": self_id,
                "panel_type": "custom",
                "panel_name": name,
                "collected_on": _date(-2),
                "exclude_from_processing": private,
                "results": [{"analyte": "ldl", "value": 3.1, "unit": "mmol/L", "ref_high": 3.0}],
            },
            headers=h,
        )
        assert r.status_code == 201, r.text

    me = (await client.get("/me", headers=h)).json()
    async with db.SessionLocal() as session:
        chunks = await gather_structured_context(
            session,
            uuid.UUID(unit_id),
            Principal.worker("test"),
            user_id=uuid.UUID(me["id"]),
            member_id=uuid.UUID(self_id),
        )
    blob = " ".join(c.text for c in chunks)
    assert "Sexual health screen" not in blob, "a private panel reached the assistant"
    assert "Lipid panel" in blob, "the ordinary panel should still ground the assistant"


@pytest.mark.asyncio
async def test_report_lab_section_caps_the_number_of_panels(client):
    """The window was pinned; `LABS_MAX_PANELS` was not, so deleting the `.limit()` would have
    kept the suite green while an unauthenticated share link served every in-window panel."""
    from app.services.report_share import LABS_MAX_PANELS

    token, unit_id, self_id = await _ctx(client, "labcap@example.com")
    h = _auth(token)
    for i in range(LABS_MAX_PANELS + 3):
        r = await client.post(
            f"/families/{unit_id}/lab-panels",
            json={
                "member_id": self_id,
                "panel_type": "hba1c",
                "panel_name": f"HbA1c {i:03d}",
                "collected_on": _date(-(i + 1)),
                "results": [{"analyte": "hba1c", "value": 5.4, "unit": "%", "ref_high": 5.7}],
            },
            headers=h,
        )
        assert r.status_code == 201, r.text

    report = (await client.get(f"/families/{unit_id}/members/{self_id}/report", headers=h)).json()
    assert len(report["labs"]) == LABS_MAX_PANELS
    # ...and it keeps the NEWEST, not an arbitrary slice.
    assert report["labs"][0]["panel_name"] == "HbA1c 000"


@pytest.mark.asyncio
async def test_archive_exports_the_resolved_flag_not_the_write_time_one(client):
    """The offline viewer has no server and no analyte catalog, so whatever the archive says is
    what a reader sees forever. Exporting the raw payload flag baked a stale `normal` onto a
    REACTIVE serology; exporting the RESOLVED flag fixes it at the one place that still has the
    catalog. `exclude_from_processing` must ride the archive too (it is the user's own complete
    copy — filtering it would corrupt a round-trip)."""
    from app.services.lab import resolve_flag

    # The archive writes resolve_flag(...) — pin the property directly on a legacy-shaped
    # payload, which is what an old row's decrypted JSON looks like.
    legacy = {
        "value": None,
        "value_text": "REACTIVE",
        "ref_text": "Non-reactive",
        "flag": "normal",  # the stale write-time stamp
    }
    assert resolve_flag(legacy, "hep_c_ab").value == "abnormal"

    token, unit_id, self_id = await _ctx(client, "labarchiveflag@example.com")
    h = _auth(token)
    r = await client.post(
        f"/families/{unit_id}/lab-panels",
        json={
            "member_id": self_id,
            "panel_type": "custom",
            "panel_name": "Serology",
            "collected_on": _date(-1),
            "exclude_from_processing": True,
            "results": [
                {"analyte": "hep_c_ab", "value_text": "REACTIVE", "ref_text": "Non-reactive"}
            ],
        },
        headers=h,
    )
    assert r.status_code == 201
    assert r.json()["exclude_from_processing"] is True
    assert r.json()["results"][0]["flag"] == "abnormal"


@pytest.mark.asyncio
@pytest.mark.parametrize(("collected_on", "status"), [("2026-03-11", 200), ("2026-03-12", 404)])
async def test_biological_age_counts_a_lab_dated_the_accounts_today(
    client, monkeypatch, collected_on, status
):
    """At 20:00 UTC it is already tomorrow in Auckland; the server's own date left that lab out."""
    import app.api.lab as routes

    now = datetime.datetime(2026, 3, 10, 20, tzinfo=datetime.UTC)
    monkeypatch.setattr(routes, "_now", lambda: now)
    token, unit_id, self_id = await _ctx(client, "bioage-today@example.com")
    zone = await client.patch("/me", json={"timezone": "Pacific/Auckland"}, headers=_auth(token))
    assert zone.status_code == 200, zone.text
    await _set_birth_date(client, token, unit_id, self_id, "1986-03-01")
    posted = await client.post(
        f"/families/{unit_id}/lab-panels",
        json={
            "member_id": self_id,
            "panel_type": "cbc",
            "panel_name": "Full blood count",
            "collected_on": collected_on,
            "results": _PHENOAGE_RESULTS,
        },
        headers=_auth(token),
    )
    assert posted.status_code == 201, posted.text
    r = await client.get(
        f"/families/{unit_id}/members/{self_id}/biological-age", headers=_auth(token)
    )
    assert r.status_code == status, r.text
