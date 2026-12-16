"""Critical paths: the clinical record surfaces — medical records, family history,
documents (+ zip unpack), labs, immunizations, genetics, insurance, care team, episodes.

One happy path per feature (deep edge cases live in the per-feature test_*.py). Every
test drives the real ASGI app over the in-memory SQLite harness: register → act →
observe the core effect (encrypted content round-trips through the crypto boundary).
"""

from __future__ import annotations

import io
import zipfile

import pytest

from tests.integration.helpers import add_member, enable_flag, register


@pytest.mark.asyncio
async def test_record_create_list_read(client):
    """records.py: create a condition → it lists + reads back with a decrypted title."""
    ctx = await register(client)
    created = await client.post(
        f"/families/{ctx.family_id}/records",
        json={"member_id": ctx.self_member_id, "record_type": "condition", "title": "Asthma"},
        headers=ctx.h,
    )
    assert created.status_code == 201, created.text
    record_id = created.json()["id"]

    listed = (await client.get(f"/families/{ctx.family_id}/records", headers=ctx.h)).json()
    assert any(r["title"] == "Asthma" for r in listed)

    one = await client.get(f"/families/{ctx.family_id}/records/{record_id}", headers=ctx.h)
    assert one.status_code == 200, one.text
    assert one.json()["title"] == "Asthma"  # Tier-1 decrypted through the boundary


@pytest.mark.asyncio
async def test_family_history_and_hereditary_risk(client):
    """history.py + members.py: logging a hereditary condition on a blood relative surfaces
    it in the rooted person's hereditary-risk view; the family-history feed also responds."""
    ctx = await register(client)
    mom = await add_member(client, ctx, "Maria", sex="female")
    # Mother is a parent of self (parent edge: from=parent, to=child) → degree-1 blood relative.
    rel = await client.post(
        f"/families/{ctx.family_id}/relationships",
        json={"from_member_id": mom, "to_member_id": ctx.self_member_id, "relation_type": "parent"},
        headers=ctx.h,
    )
    assert rel.status_code == 201, rel.text
    logged = await client.post(
        f"/families/{ctx.family_id}/records",
        json={
            "member_id": mom,
            "record_type": "condition",
            "title": "Breast cancer",
            "is_hereditary": True,
        },
        headers=ctx.h,
    )
    assert logged.status_code == 201, logged.text

    risk = await client.get(
        f"/families/{ctx.family_id}/members/{ctx.self_member_id}/hereditary-risk", headers=ctx.h
    )
    assert risk.status_code == 200, risk.text
    assert any(item["relative_name"] == "Maria" for item in risk.json())

    # history.py's aggregated feed responds (empty for a single, unconnected unit).
    hist = await client.get(f"/families/{ctx.family_id}/family-history", headers=ctx.h)
    assert hist.status_code == 200, hist.text
    assert "entries" in hist.json()


@pytest.mark.asyncio
async def test_document_upload_list_download_roundtrip(client):
    """documents.py: upload a file (multipart) → it lists → download returns the exact bytes."""
    ctx = await register(client)
    payload = b"CONSULTATION\nBP 120/80\n"
    up = await client.post(
        f"/families/{ctx.family_id}/documents",
        files={"file": ("visit.txt", payload, "text/plain")},
        data={"member_id": ctx.self_member_id, "document_type": "other"},
        headers=ctx.h,
    )
    assert up.status_code == 201, up.text
    doc = up.json()[0]  # a single file → one document
    assert doc["filename"] == "visit.txt"
    assert doc["size_bytes"] == len(payload)

    listed = (await client.get(f"/families/{ctx.family_id}/documents", headers=ctx.h)).json()
    assert [d["id"] for d in listed] == [doc["id"]]

    content = await client.get(
        f"/families/{ctx.family_id}/documents/{doc['id']}/content", headers=ctx.h
    )
    assert content.status_code == 200
    assert content.content == payload  # decrypted with the family key


@pytest.mark.asyncio
async def test_zip_upload_unpacks_into_documents(client):
    """documents.py upload path (the zip-unpack critical path; app/api/uploads.py is a shared
    size-guard helper, not a distinct HTTP surface — its guard is unit-tested in test_uploads.py).
    A .zip is unpacked into one document per member file."""
    ctx = await register(client)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("letter.txt", b"a clinic letter")
        zf.writestr("scan.pdf", b"%PDF-1.4 scan")
    up = await client.post(
        f"/families/{ctx.family_id}/documents",
        files={"file": ("bundle.zip", buf.getvalue(), "application/zip")},
        data={"member_id": ctx.self_member_id, "document_type": "other"},
        headers=ctx.h,
    )
    assert up.status_code == 201, up.text
    assert {d["filename"] for d in up.json()} == {"letter.txt", "scan.pdf"}
    listed = (await client.get(f"/families/{ctx.family_id}/documents", headers=ctx.h)).json()
    assert len(listed) == 2


@pytest.mark.asyncio
async def test_lab_panel_create_list_and_analyte_trend(client):
    """lab.py: create a panel with one analyte → it lists (decrypted, auto-flagged) → the
    analyte trend charts its value over time."""
    ctx = await register(client)
    created = await client.post(
        f"/families/{ctx.family_id}/lab-panels",
        json={
            "member_id": ctx.self_member_id,
            "panel_type": "hba1c",
            "panel_name": "HbA1c",
            "collected_on": "2026-06-01",
            "results": [{"analyte": "hba1c", "value": 6.1, "unit": "%", "ref_high": 5.7}],
        },
        headers=ctx.h,
    )
    assert created.status_code == 201, created.text
    assert created.json()["results"][0]["flag"] == "high"  # auto-flagged vs the reference range

    panels = (await client.get(f"/families/{ctx.family_id}/lab-panels", headers=ctx.h)).json()
    assert len(panels) == 1 and panels[0]["panel_name"] == "HbA1c"  # decrypted on read

    trend = await client.get(
        f"/families/{ctx.family_id}/lab-results",
        params={"member_id": ctx.self_member_id, "analyte": "hba1c"},
        headers=ctx.h,
    )
    assert trend.status_code == 200, trend.text
    assert [p["value"] for p in trend.json()] == [6.1]


@pytest.mark.asyncio
async def test_immunization_record_and_list(client):
    """immunization.py: record an administered dose (Tier-1 details round-trip) → it lists."""
    ctx = await register(client)
    created = await client.post(
        f"/families/{ctx.family_id}/immunizations",
        json={
            "member_id": ctx.self_member_id,
            "vaccine_code": "mmr",
            "dose_number": 1,
            "given_on": "2026-01-15",
            "lot": "ABC123",
            "provider": "Dr Smith",
        },
        headers=ctx.h,
    )
    assert created.status_code == 201, created.text
    assert created.json()["vaccine_code"] == "mmr"
    assert created.json()["lot"] == "ABC123"  # Tier-1 detail decrypted

    listed = (await client.get(f"/families/{ctx.family_id}/immunizations", headers=ctx.h)).json()
    assert len(listed) == 1 and listed[0]["provider"] == "Dr Smith"


@pytest.mark.asyncio
async def test_genetic_variant_create_and_list(client):
    """genetics.py: create a variant record → it lists with the decrypted clinical fields."""
    ctx = await register(client)
    await enable_flag("genetics")
    created = await client.post(
        f"/families/{ctx.family_id}/genetic-variants",
        json={
            "member_id": ctx.self_member_id,
            "gene": "BRCA1",
            "variant": "c.68_69del",
            "zygosity": "heterozygous",
            "classification": "pathogenic",
            "condition": "Hereditary breast cancer",
        },
        headers=ctx.h,
    )
    assert created.status_code == 201, created.text
    assert created.json()["gene"] == "BRCA1"

    listed = (await client.get(f"/families/{ctx.family_id}/genetic-variants", headers=ctx.h)).json()
    assert len(listed) == 1
    assert listed[0]["gene"] == "BRCA1" and listed[0]["classification"] == "pathogenic"


@pytest.mark.asyncio
async def test_insurance_policy_and_claim(client):
    """insurance.py: create a policy → it lists (financial fields decrypted); a claim against it
    lists too."""
    ctx = await register(client)
    await enable_flag("insurance")
    policy = await client.post(
        f"/families/{ctx.family_id}/insurance-policies",
        json={"insurer": "Aegis Health", "deductible": 1500, "currency": "USD"},
        headers=ctx.h,
    )
    assert policy.status_code == 201, policy.text
    policy_id = policy.json()["id"]

    policies = (
        await client.get(f"/families/{ctx.family_id}/insurance-policies", headers=ctx.h)
    ).json()
    assert len(policies) == 1 and policies[0]["deductible"] == 1500  # Tier-1 round-trip

    claim = await client.post(
        f"/families/{ctx.family_id}/insurance-claims",
        json={
            "member_id": ctx.self_member_id,
            "policy_id": policy_id,
            "service_date": "2026-06-01",
            "status": "submitted",
            "billed_amount": 1234.56,
        },
        headers=ctx.h,
    )
    assert claim.status_code == 201, claim.text
    claims = (await client.get(f"/families/{ctx.family_id}/insurance-claims", headers=ctx.h)).json()
    assert len(claims) == 1 and claims[0]["billed_amount"] == 1234.56


@pytest.mark.asyncio
async def test_care_provider_create_and_list(client):
    """care_team.py: create a care provider → it lists with the decrypted identity fields."""
    ctx = await register(client)
    created = await client.post(
        f"/families/{ctx.family_id}/care-providers",
        json={
            "member_id": ctx.self_member_id,
            "name": "Dr Aisha Bello",
            "specialty": "Pulmonology",
        },
        headers=ctx.h,
    )
    assert created.status_code == 201, created.text
    assert created.json()["name"] == "Dr Aisha Bello"

    listed = (await client.get(f"/families/{ctx.family_id}/care-providers", headers=ctx.h)).json()
    assert len(listed) == 1
    assert listed[0]["name"] == "Dr Aisha Bello" and listed[0]["specialty"] == "Pulmonology"


@pytest.mark.asyncio
async def test_episode_create_and_list(client):
    """episodes.py: log a flare/episode → it lists (kind/severity decrypted, newest-first)."""
    ctx = await register(client)
    created = await client.post(
        f"/families/{ctx.family_id}/episodes",
        json={
            "member_id": ctx.self_member_id,
            "started_at": "2026-06-20T14:00:00Z",
            "kind": "migraine",
            "severity": 7,
            "notes": "left side, light sensitivity",
        },
        headers=ctx.h,
    )
    assert created.status_code == 201, created.text
    assert created.json()["kind"] == "migraine" and created.json()["severity"] == 7

    listed = (await client.get(f"/families/{ctx.family_id}/episodes", headers=ctx.h)).json()
    assert len(listed) == 1 and listed[0]["kind"] == "migraine"
