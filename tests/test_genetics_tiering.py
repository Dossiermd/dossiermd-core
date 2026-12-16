"""Structured genetics (Tier-2 by default, most identifying data class),
and its portable-archive round-trip. Treatment cycles + break-glass have their
own test modules."""

from __future__ import annotations

import pytest
from sqlalchemy import inspect as sa_inspect
from sqlalchemy import select

from app import db
from app.models.feature_flag import FeatureFlag
from app.models.genetics import GeneticVariant
from app.models.treatment import TreatmentCycle
from tests.account_acceptance import valid_acceptance
from tests.recent_auth_cases import proof_headers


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
    async with db.SessionLocal() as session:
        # The CRUD/round-trip controls explicitly exercise these launch-held features.
        for key in ("genetics", "treatments"):
            flag = await session.scalar(select(FeatureFlag).where(FeatureFlag.key == key))
            if flag is None:
                flag = FeatureFlag(key=key)
                session.add(flag)
            flag.default_enabled, flag.rules = True, {}
        await session.commit()
    return token, unit_id, self_id


def test_variant_clinical_fields_are_not_tier0():
    """The privacy point: gene/variant/classification — the most identifying data in the
    app — must live ONLY in the encrypted payload, never as plaintext columns."""
    cols = {c.key for c in sa_inspect(GeneticVariant).columns}
    assert "gene" not in cols and "variant" not in cols and "classification" not in cols
    assert {"member_id", "tested_on", "exclude_from_processing", "payload_ciphertext"} <= cols


def test_variants_default_to_tier2():
    """exclude_from_processing must default TRUE on the model (unlike records/documents)."""
    default = GeneticVariant.__table__.c.exclude_from_processing.default.arg
    assert default is True


@pytest.mark.asyncio
async def test_genetic_variant_crud_round_trip(client):
    token, unit_id, self_id = await _ctx(client, "genetics@example.com")

    r = await client.post(
        f"/families/{unit_id}/genetic-variants",
        json={
            "member_id": self_id,
            "gene": "BRCA1",
            "variant": "c.68_69delAG",
            "zygosity": "heterozygous",
            "classification": "Pathogenic",
            "condition": "Hereditary breast and ovarian cancer",
            "lab": "Acme Genomics",
            "tested_on": "2025-11-02",
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    v = r.json()
    assert v["gene"] == "BRCA1" and v["classification"] == "Pathogenic"
    # Tier-2 by default.
    assert v["exclude_from_processing"] is True

    # Patch: reclassify + clear the lab; flip the Tier-2 flag off (opt-in to processing).
    r = await client.patch(
        f"/families/{unit_id}/genetic-variants/{v['id']}",
        json={"classification": "Likely pathogenic", "lab": "", "exclude_from_processing": False},
        headers=_auth(token),
    )
    assert r.status_code == 200
    body = r.json()
    assert body["classification"] == "Likely pathogenic"
    assert body["lab"] is None
    assert body["exclude_from_processing"] is False

    listed = (
        await client.get(f"/families/{unit_id}/genetic-variants", headers=_auth(token))
    ).json()
    assert len(listed) == 1 and listed[0]["gene"] == "BRCA1"

    r = await client.delete(f"/families/{unit_id}/genetic-variants/{v['id']}", headers=_auth(token))
    assert r.status_code == 204


@pytest.mark.asyncio
async def test_genetic_variant_rejects_foreign_member(client):
    token, unit_id, _ = await _ctx(client, "genetics-a@example.com")
    _, _, other_member = await _ctx(client, "genetics-b@example.com")
    r = await client.post(
        f"/families/{unit_id}/genetic-variants",
        json={"member_id": other_member, "gene": "HFE"},
        headers=_auth(token),
    )
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_genetics_rides_the_portable_archive(client):
    token, unit_id, self_id = await _ctx(client, "genetics-archive@example.com")
    await client.post(
        f"/families/{unit_id}/genetic-variants",
        json={
            "member_id": self_id,
            "gene": "HFE",
            "variant": "p.Cys282Tyr",
            "zygosity": "homozygous",
            "classification": "Pathogenic",
            "condition": "Hereditary haemochromatosis",
        },
        headers=_auth(token),
    )
    archive = await client.get(
        f"/families/{unit_id}/archive", headers=await proof_headers(client, _auth(token), unit_id)
    )
    assert archive.status_code == 200

    token2, unit2, _ = await _ctx(client, "genetics-restore@example.com")
    imported = await client.post(
        f"/families/{unit2}/archive/import",
        files={"file": ("a.zip", archive.content, "application/zip")},
        headers=_auth(token2),
    )
    assert imported.status_code == 200, imported.text
    assert imported.json()["counts"]["genetic_variants"] == 1
    got = (await client.get(f"/families/{unit2}/genetic-variants", headers=_auth(token2))).json()
    assert len(got) == 1
    assert got[0]["gene"] == "HFE" and got[0]["zygosity"] == "homozygous"
    assert got[0]["exclude_from_processing"] is True


def test_regimen_name_is_not_tier0():
    """A regimen name is a diagnosis in a word — it must live in the encrypted payload,
    never as a plaintext column; the schedule is Tier-0."""
    cols = {c.key for c in sa_inspect(TreatmentCycle).columns}
    assert "regimen" not in cols
    assert {
        "started_on",
        "cycle_length_days",
        "cycles_planned",
        "status",
        "payload_ciphertext",
    } <= cols


@pytest.mark.asyncio
async def test_treatment_cycle_crud_round_trip(client):
    token, unit_id, self_id = await _ctx(client, "treatment@example.com")

    r = await client.post(
        f"/families/{unit_id}/treatment-cycles",
        json={
            "member_id": self_id,
            "regimen": "FOLFOX",
            "started_on": "2026-01-01",
            "cycle_length_days": 14,
            "cycles_planned": 6,
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    cyc = r.json()
    assert (
        cyc["regimen"] == "FOLFOX" and cyc["cycle_length_days"] == 14 and cyc["status"] == "active"
    )

    # Patch: pause it, clear notes, extend the plan.
    r = await client.patch(
        f"/families/{unit_id}/treatment-cycles/{cyc['id']}",
        json={"status": "paused", "cycles_planned": 8},
        headers=_auth(token),
    )
    assert r.status_code == 200
    assert r.json()["status"] == "paused" and r.json()["cycles_planned"] == 8

    # A bad status is rejected.
    r = await client.post(
        f"/families/{unit_id}/treatment-cycles",
        json={
            "member_id": self_id,
            "regimen": "X",
            "started_on": "2026-01-01",
            "cycle_length_days": 7,
            "status": "bogus",
        },
        headers=_auth(token),
    )
    assert r.status_code == 422

    listed = (
        await client.get(f"/families/{unit_id}/treatment-cycles", headers=_auth(token))
    ).json()
    assert len(listed) == 1 and listed[0]["regimen"] == "FOLFOX"

    r = await client.delete(
        f"/families/{unit_id}/treatment-cycles/{cyc['id']}", headers=_auth(token)
    )
    assert r.status_code == 204


@pytest.mark.asyncio
async def test_treatment_cycle_rides_the_portable_archive(client):
    token, unit_id, self_id = await _ctx(client, "treatment-archive@example.com")
    await client.post(
        f"/families/{unit_id}/treatment-cycles",
        json={
            "member_id": self_id,
            "regimen": "R-CHOP",
            "started_on": "2026-02-01",
            "cycle_length_days": 21,
            "cycles_planned": 6,
            "notes": "Every 3 weeks",
        },
        headers=_auth(token),
    )
    archive = await client.get(
        f"/families/{unit_id}/archive", headers=await proof_headers(client, _auth(token), unit_id)
    )
    assert archive.status_code == 200

    token2, unit2, _ = await _ctx(client, "treatment-restore@example.com")
    imported = await client.post(
        f"/families/{unit2}/archive/import",
        files={"file": ("a.zip", archive.content, "application/zip")},
        headers=_auth(token2),
    )
    assert imported.status_code == 200, imported.text
    assert imported.json()["counts"]["treatment_cycles"] == 1
    got = (await client.get(f"/families/{unit2}/treatment-cycles", headers=_auth(token2))).json()
    assert len(got) == 1
    assert got[0]["regimen"] == "R-CHOP" and got[0]["cycle_length_days"] == 21


@pytest.mark.asyncio
async def test_genetics_never_appears_in_global_search(client):
    """Genetics is deliberately isolated — a gene name must NOT be findable via search
    (the variant/gene strings are the most identifying data in the app)."""
    token, unit_id, self_id = await _ctx(client, "genetics-search@example.com")
    await client.post(
        f"/families/{unit_id}/genetic-variants",
        json={"member_id": self_id, "gene": "BRCA2", "condition": "Zebrafish syndrome"},
        headers=_auth(token),
    )
    hits = (await client.get(f"/families/{unit_id}/search?q=BRCA2", headers=_auth(token))).json()[
        "hits"
    ]
    assert all(h["kind"] != "genetic_variant" for h in hits)
    assert not any("BRCA2" in (h.get("title") or "") for h in hits)
