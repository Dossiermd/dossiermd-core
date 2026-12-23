"""Reference range sources: where each lab result's range came from (`ref_source`), the
report's own flag
(`report_flag`), and no more critical flags from our catalogue.

The row-flag vectors are shared with web `labs.test.ts`, Android `TwinLogicTest.kt` and iOS
`TwinLogicTests.swift` through `tests/fixtures/lab_reference_ranges_v1.json`.
"""

from __future__ import annotations

import datetime
import json
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select

from app import db
from tests.account_acceptance import valid_acceptance
from tests.recent_auth_cases import proof_headers

FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "lab_reference_ranges_v1.json").read_text()
)

# The result keys a lab explanation's canonical dump carried before this change.
LEGACY_RESULT_KEYS = {
    "id",
    "analyte",
    "value",
    "value_text",
    "unit",
    "ref_low",
    "ref_high",
    "ref_text",
    "flag",
    "notes",
}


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


async def _create(client, token, unit_id, member_id, results, *, name="Chem panel", offset=-1):
    r = await client.post(
        f"/families/{unit_id}/lab-panels",
        json={
            "member_id": member_id,
            "panel_type": "custom",
            "panel_name": name,
            "collected_on": _date(offset),
            "results": results,
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    return r.json()


def _by_analyte(panel: dict) -> dict[str, dict]:
    return {r["analyte"]: r for r in panel["results"]}


@pytest.mark.parametrize("vector", FIXTURE["row_flag"], ids=lambda v: v["name"])
def test_row_flag_vectors_match_auto_and_resolve_flag(vector):
    from app.models.lab import ResultFlag
    from app.services.lab import ResultInput, _result_data, auto_flag, resolve_flag

    fields = {
        "value": vector["value"],
        "value_text": vector["value_text"],
        "ref_low": vector["ref_low"],
        "ref_high": vector["ref_high"],
        "ref_text": vector["ref_text"],
    }
    # Potassium is one of the analytes the catalogue used to carry panic thresholds for, so
    # the first vector (6.9 against 3.5-5.1) would read critical_high if any survived.
    analyte = "potassium"
    if vector["report_flag"] is None:
        assert auto_flag(**fields).value == vector["expected"]
        assert resolve_flag(fields, analyte).value == vector["expected"]
    else:
        recorded = {**fields, "flag": vector["report_flag"], "flag_source": "user"}
        assert resolve_flag(recorded, analyte).value == vector["expected"]
    stored = _result_data(
        ResultInput(
            analyte=analyte,
            flag=ResultFlag(vector["report_flag"]) if vector["report_flag"] else None,
            **fields,
        )
    )
    assert resolve_flag(stored, analyte).value == vector["expected"]


async def test_catalogue_thresholds_no_longer_flag_critical(client):
    token, unit_id, self_id = await _ctx(client, "nocritical@example.com")
    ranged = await _create(
        client,
        token,
        unit_id,
        self_id,
        [{"analyte": "potassium", "value": 6.9, "unit": "mmol/L", "ref_low": 3.5, "ref_high": 5.1}],
    )
    assert ranged["results"][0]["flag"] == "high"

    bare = await _create(
        client,
        token,
        unit_id,
        self_id,
        [{"analyte": "potassium", "value": 6.9, "unit": "mmol/L"}],
        name="Bare",
        offset=-2,
    )
    assert bare["results"][0]["flag"] == "indeterminate"

    cat = (await client.get(f"/families/{unit_id}/lab-catalog", headers=_auth(token))).json()
    for entry in cat["analytes"]:
        assert "critical_low" not in entry, entry["key"]
        assert "critical_high" not in entry, entry["key"]
    potassium = next(a for a in cat["analytes"] if a["key"] == "potassium")
    assert (potassium["ref_low"], potassium["ref_high"]) == (3.5, 5.1)


async def test_ref_source_round_trips_and_is_dropped_without_a_range(client):
    from app.models.lab import LabResult
    from app.services.lab import result_out

    token, unit_id, self_id = await _ctx(client, "refsource@example.com")
    panel = await _create(
        client,
        token,
        unit_id,
        self_id,
        [
            {
                "analyte": "potassium",
                "value": 4.2,
                "unit": "mmol/L",
                "ref_low": 3.5,
                "ref_high": 5.1,
                "ref_source": "suggested",
            },
            {
                "analyte": "hep_c_ab",
                "value_text": "Negative",
                "ref_text": "Negative",
                "ref_source": "report",
            },
            {"analyte": "sodium", "value": 140.0, "unit": "mmol/L", "ref_source": "user"},
        ],
    )
    rows = _by_analyte(panel)
    assert rows["potassium"]["ref_source"] == "suggested"
    assert rows["hep_c_ab"]["ref_source"] == "report"
    assert rows["sodium"]["ref_source"] is None  # no range, so no source

    listed = (await client.get(f"/families/{unit_id}/lab-panels", headers=_auth(token))).json()
    assert {r["analyte"]: r["ref_source"] for r in listed[0]["results"]} == {
        "potassium": "suggested",
        "hep_c_ab": "report",
        "sodium": None,
    }

    # A blank printed range is no range.
    blank = (
        await client.patch(
            f"/families/{unit_id}/lab-panels/{panel['id']}",
            json={
                "results": [
                    {
                        "analyte": "hep_c_ab",
                        "value_text": "Negative",
                        "ref_text": "   ",
                        "ref_source": "report",
                    }
                ]
            },
            headers=_auth(token),
        )
    ).json()
    assert blank["results"][0]["ref_source"] is None

    # PATCH replaces the rows, so it keeps exactly what it sends.
    patched = await client.patch(
        f"/families/{unit_id}/lab-panels/{panel['id']}",
        json={
            "results": [
                {
                    "analyte": "potassium",
                    "value": 4.2,
                    "unit": "mmol/L",
                    "ref_low": 3.6,
                    "ref_high": 5.1,
                    "ref_source": "user",
                },
                {"analyte": "sodium", "value": 140.0, "unit": "mmol/L", "ref_low": 135.0},
            ]
        },
        headers=_auth(token),
    )
    assert patched.status_code == 200, patched.text
    rows = _by_analyte(patched.json())
    assert rows["potassium"]["ref_source"] == "user"
    assert rows["sodium"]["ref_source"] is None  # sent none

    bad = await client.post(
        f"/families/{unit_id}/lab-panels",
        json={
            "member_id": self_id,
            "panel_type": "custom",
            "panel_name": "Bad",
            "collected_on": _date(-3),
            "results": [{"analyte": "tsh", "value": 2.0, "ref_low": 0.4, "ref_source": "lab"}],
        },
        headers=_auth(token),
    )
    assert bad.status_code == 422

    # A stored string outside the three sources reads as unknown, never guessed.
    row = LabResult(id=uuid.uuid4(), analyte="tsh")
    stored = {"value": 2.0, "ref_low": 0.4, "ref_high": 4.0, "ref_source": "catalogue"}
    assert result_out(row, stored).ref_source is None
    assert result_out(row, {**stored, "ref_source": "suggested"}).ref_source == "suggested"


async def test_report_flag_is_exposed_and_survives_patch(client):
    token, unit_id, self_id = await _ctx(client, "reportflag@example.com")
    kalium = {
        "analyte": "potassium",
        "value": 6.9,
        "unit": "mmol/L",
        "ref_low": 3.5,
        "ref_high": 5.1,
    }
    sodium = {
        "analyte": "sodium",
        "value": 140.0,
        "unit": "mmol/L",
        "ref_low": 135.0,
        "ref_high": 145.0,
    }
    panel = await _create(
        client, token, unit_id, self_id, [{**kalium, "flag": "critical_high"}, sodium]
    )
    rows = _by_analyte(panel)
    assert rows["potassium"]["flag"] == rows["potassium"]["report_flag"] == "critical_high"
    assert rows["sodium"]["flag"] == "normal"
    assert rows["sodium"]["report_flag"] is None

    url = f"/families/{unit_id}/lab-panels/{panel['id']}"
    kept = await client.patch(
        url, json={"results": [{**kalium, "flag": "critical_high"}, sodium]}, headers=_auth(token)
    )
    assert kept.status_code == 200, kept.text
    assert _by_analyte(kept.json())["potassium"]["report_flag"] == "critical_high"
    assert _by_analyte(kept.json())["potassium"]["flag"] == "critical_high"

    dropped = await client.patch(url, json={"results": [kalium, sodium]}, headers=_auth(token))
    assert dropped.status_code == 200, dropped.text
    potassium = _by_analyte(dropped.json())["potassium"]
    assert potassium["report_flag"] is None
    assert potassium["flag"] == "high"  # back to the range comparison


async def test_archive_round_trip_keeps_report_flag_and_ref_source(client):
    token, unit_id, self_id = await _ctx(client, "labarchive-src@example.com")
    await _create(
        client,
        token,
        unit_id,
        self_id,
        [
            {
                "analyte": "potassium",
                "value": 6.9,
                "unit": "mmol/L",
                "ref_low": 3.5,
                "ref_high": 5.1,
                "ref_source": "report",
                "flag": "critical_high",
            },
            {
                "analyte": "sodium",
                "value": 150.0,
                "unit": "mmol/L",
                "ref_low": 135.0,
                "ref_high": 145.0,
                "ref_source": "suggested",
            },
        ],
    )
    archive = (
        await client.get(
            f"/families/{unit_id}/archive",
            headers=await proof_headers(client, _auth(token), unit_id),
        )
    ).content

    token2, unit2, _ = await _ctx(client, "labarchive-dst@example.com")
    imp = await client.post(
        f"/families/{unit2}/archive/import",
        files={"file": ("archive.zip", archive, "application/zip")},
        headers=_auth(token2),
    )
    assert imp.status_code == 200, imp.text
    assert imp.json()["counts"]["lab_panels"] == 1

    panels = (await client.get(f"/families/{unit2}/lab-panels", headers=_auth(token2))).json()
    rows = _by_analyte(panels[0])
    assert rows["potassium"]["report_flag"] == "critical_high"
    assert rows["potassium"]["flag"] == "critical_high"
    assert rows["potassium"]["ref_source"] == "report"
    # The archive wrote sodium's RESOLVED flag ("high"); it must come back automatic, not as
    # a flag the person recorded.
    assert rows["sodium"]["report_flag"] is None
    assert rows["sodium"]["ref_source"] == "suggested"
    assert rows["sodium"]["flag"] == "high"

    # Stored as automatic: editing the range later re-judges it.
    edited = await client.patch(
        f"/families/{unit2}/lab-panels/{panels[0]['id']}",
        json={
            "results": [{"analyte": "sodium", "value": 150.0, "unit": "mmol/L", "ref_high": 155.0}]
        },
        headers=_auth(token2),
    )
    assert edited.json()["results"][0]["flag"] == "normal"


async def test_archive_import_treats_a_legacy_row_as_automatic(client):
    """An archived row with no `flag_source` (written before it existed) or an unknown
    `ref_source` imports as automatic with no source — never a guessed one."""
    import io
    import zipfile

    token, unit_id, self_id = await _ctx(client, "labarchive-legacy@example.com")
    await _create(
        client,
        token,
        unit_id,
        self_id,
        [
            {
                "analyte": "sodium",
                "value": 150.0,
                "unit": "mmol/L",
                "ref_low": 135.0,
                "ref_high": 145.0,
            }
        ],
    )
    archive = (
        await client.get(
            f"/families/{unit_id}/archive",
            headers=await proof_headers(client, _auth(token), unit_id),
        )
    ).content

    src = zipfile.ZipFile(io.BytesIO(archive))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as dst:
        for info in src.infolist():
            data = src.read(info.filename)
            if info.filename == "data/lab_panels.json":
                panels = json.loads(data)
                result = panels[0]["results"][0]
                result.pop("flag_source")
                result["flag"] = "critical_high"
                result["ref_source"] = "catalogue"
                data = json.dumps(panels).encode()
            dst.writestr(info, data)

    token2, unit2, _ = await _ctx(client, "labarchive-legacy-dst@example.com")
    imp = await client.post(
        f"/families/{unit2}/archive/import",
        files={"file": ("archive.zip", out.getvalue(), "application/zip")},
        headers=_auth(token2),
    )
    assert imp.status_code == 200, imp.text
    row = (await client.get(f"/families/{unit2}/lab-panels", headers=_auth(token2))).json()[0][
        "results"
    ][0]
    assert row["report_flag"] is None
    assert row["flag"] == "high"
    assert row["ref_source"] is None


async def test_physician_report_carries_ref_source(client):
    token, unit_id, self_id = await _ctx(client, "labreport@example.com")
    await _create(
        client,
        token,
        unit_id,
        self_id,
        [
            {
                "analyte": "ldl",
                "value": 3.1,
                "unit": "mmol/L",
                "ref_high": 3.0,
                "ref_source": "suggested",
            },
            {"analyte": "hdl", "value": 1.2, "unit": "mmol/L", "ref_low": 1.0},
        ],
    )
    report = (
        await client.get(f"/families/{unit_id}/members/{self_id}/report", headers=_auth(token))
    ).json()
    items = {r["analyte"]: r for p in report["labs"] for r in p["results"]}
    assert items["ldl"]["ref_source"] == "suggested"
    assert items["ldl"]["flag"] == "high"
    assert items["hdl"]["ref_source"] is None


async def test_trend_points_carry_ref_source(client):
    token, unit_id, self_id = await _ctx(client, "labtrend@example.com")
    for offset, source in ((-20, "report"), (-10, "suggested"), (-5, None)):
        row = {"analyte": "tsh", "value": 2.0, "unit": "mIU/L", "ref_low": 0.4, "ref_high": 4.0}
        if source is not None:
            row["ref_source"] = source
        await _create(client, token, unit_id, self_id, [row], name=f"TSH {offset}", offset=offset)
    points = (
        await client.get(
            f"/families/{unit_id}/lab-results",
            params={"member_id": self_id, "analyte": "tsh"},
            headers=_auth(token),
        )
    ).json()
    assert [p["ref_source"] for p in points] == ["report", "suggested", None]


async def _lab_snapshot(unit_id: str, panel_id: str, rewrite=None):
    """The lab explanation snapshot of a panel, optionally after rewriting each stored
    result payload with ``rewrite(payload) -> payload`` (to build a legacy row)."""
    from app.models.lab import LabPanel, LabResult
    from app.schemas import LabPanelOut
    from app.security.principal import Principal
    from app.services.lab import decrypt_panel, decrypt_result, result_out
    from app.services.record_explanations.lab_source import lab_snapshot
    from app.services.record_explanations.sources import structured_snapshot
    from tests.device_transport import open_family_cipher

    async with db.SessionLocal() as session:
        panel = await session.get(LabPanel, uuid.UUID(panel_id))
        results = list(
            (
                await session.scalars(
                    select(LabResult).where(LabResult.panel_id == panel.id).order_by(LabResult.id)
                )
            ).all()
        )
        async with open_family_cipher(
            session, uuid.UUID(unit_id), Principal.worker("test"), reason="test fixture"
        ) as cipher:
            if rewrite is not None:
                for row in results:
                    row.data_ciphertext = cipher.encrypt_str(
                        json.dumps(rewrite(decrypt_result(cipher, row))),
                        context=row.aad_context("data_ciphertext"),
                    )
            snapshot = lab_snapshot(panel, results, cipher)
            # The same snapshot as it was computed before the two new keys existed.
            content = decrypt_panel(cipher, panel)
            decoded = [(row, decrypt_result(cipher, row)) for row in results]
            old_canonical = LabPanelOut(
                id=panel.id,
                member_id=panel.member_id,
                document_id=panel.document_id,
                panel_type=panel.panel_type,
                panel_name=content.panel_name,
                collected_on=panel.collected_on,
                fasting=panel.fasting,
                source=panel.source,
                lab_name=content.lab_name,
                notes=content.notes,
                exclude_from_processing=panel.exclude_from_processing,
                results=[result_out(row, data) for row, data in decoded],
                created_at=panel.created_at,
            ).model_dump(
                mode="json", exclude={"results": {"__all__": {"ref_source", "report_flag"}}}
            )
            before = structured_snapshot(
                source=snapshot.source,
                family_id=panel.family_id,
                member_id=panel.member_id,
                title=content.panel_name,
                occurred_on=panel.collected_on,
                canonical=old_canonical,
                revision_metadata={
                    "results": [
                        {
                            "id": str(row.id),
                            "collected_on": row.collected_on.isoformat(),
                            "payload": data,
                        }
                        for row, data in decoded
                    ]
                },
            )
        await session.commit()
    return snapshot, before


async def test_lab_explanation_revision_is_stable_for_legacy_rows(client):
    token, unit_id, self_id = await _ctx(client, "labrevision@example.com")
    panel = await _create(
        client,
        token,
        unit_id,
        self_id,
        [{"analyte": "tsh", "value": 2.0, "unit": "mIU/L", "ref_low": 0.4, "ref_high": 4.0}],
    )

    def legacy(payload: dict) -> dict:
        payload.pop("ref_source", None)
        payload["flag_source"] = "auto"
        return payload

    snapshot, before = await _lab_snapshot(unit_id, panel["id"], legacy)
    assert set(snapshot.canonical["results"][0]) == LEGACY_RESULT_KEYS
    assert snapshot.revision == before.revision

    def suggested(payload: dict) -> dict:
        return {**payload, "ref_source": "suggested"}

    changed, _ = await _lab_snapshot(unit_id, panel["id"], suggested)
    assert changed.canonical["results"][0]["ref_source"] == "suggested"
    assert changed.revision != snapshot.revision

    def recorded(payload: dict) -> dict:
        return {**legacy(payload), "flag": "high", "flag_source": "user"}

    flagged, _ = await _lab_snapshot(unit_id, panel["id"], recorded)
    assert flagged.canonical["results"][0]["report_flag"] == "high"
    assert flagged.revision != snapshot.revision
