"""Tests for per-unit quotas, medical taxonomy coding, custom metrics, and
recognised niche file types."""

from __future__ import annotations

import uuid

import pytest

from app import db
from app.models.family import Family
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


async def _set_quota(unit_id: str, *, seats=..., storage=...):
    async with db.SessionLocal() as s:
        family = await s.get(Family, uuid.UUID(unit_id))
        if seats is not ...:
            family.member_seats = seats
        if storage is not ...:
            family.storage_quota_bytes = storage
        await s.commit()


@pytest.mark.asyncio
async def test_unlimited_by_default_and_usage(client):
    token, unit_id, _ = await _ctx(client, "usage@example.com")
    usage = (await client.get(f"/families/{unit_id}/usage", headers=_auth(token))).json()
    assert usage["member_seats"] is None  # unlimited (self-hosting default)
    assert usage["storage_quota_bytes"] is None
    assert usage["members_used"] == 1  # the owner's "self" person
    assert usage["preferred_taxonomy"] == "icd10"
    assert usage["default_private"] is False  # opt-in


@pytest.mark.asyncio
async def test_default_private_setting_round_trips(client):
    token, unit_id, _ = await _ctx(client, "defpriv@example.com")
    patched = await client.patch(
        f"/units/{unit_id}", json={"default_private": True}, headers=_auth(token)
    )
    assert patched.status_code == 200, patched.text
    usage = (await client.get(f"/families/{unit_id}/usage", headers=_auth(token))).json()
    assert usage["default_private"] is True


@pytest.mark.asyncio
async def test_member_seat_limit_enforced(client):
    token, unit_id, _ = await _ctx(client, "seats@example.com")
    await _set_quota(unit_id, seats=1)  # already 1 member (self) -> at limit
    blocked = await client.post(
        f"/families/{unit_id}/members", json={"display_name": "Mum"}, headers=_auth(token)
    )
    assert blocked.status_code == 409  # Capacity, not authority
    assert blocked.json()["detail"]["code"] == "member_limit_reached"

    await _set_quota(unit_id, seats=5)
    ok = await client.post(
        f"/families/{unit_id}/members", json={"display_name": "Mum"}, headers=_auth(token)
    )
    assert ok.status_code == 201


@pytest.mark.asyncio
async def test_storage_quota_enforced(client):
    token, unit_id, self_id = await _ctx(client, "storage@example.com")
    await _set_quota(unit_id, storage=10)  # 10 bytes
    blocked = await client.post(
        f"/families/{unit_id}/documents",
        data={"member_id": self_id, "document_type": "other"},
        files={"file": ("big.txt", b"this is more than ten bytes", "text/plain")},
        headers=_auth(token),
    )
    assert blocked.status_code == 413


@pytest.mark.asyncio
async def test_taxonomy_setting_and_coded_record(client):
    token, unit_id, self_id = await _ctx(client, "tax@example.com")
    cat = (await client.get(f"/families/{unit_id}/condition-catalog", headers=_auth(token))).json()
    assert set(cat) == {"concepts"}
    assert cat["concepts"]
    for concept in cat["concepts"]:
        assert set(concept) == {"label", "icd10", "snomed", "loinc", "category"}
        assert all(isinstance(value, str) for value in concept.values())
        assert concept["loinc"] == ""
    diabetes = next(c for c in cat["concepts"] if c["label"].startswith("Type 2 diabetes"))
    assert diabetes["icd10"] == "E11" and diabetes["snomed"] == "44054006"

    # Switch the unit's preferred taxonomy.
    patched = await client.patch(
        f"/units/{unit_id}", json={"preferred_taxonomy": "snomed"}, headers=_auth(token)
    )
    assert patched.status_code == 200
    usage = (await client.get(f"/families/{unit_id}/usage", headers=_auth(token))).json()
    assert usage["preferred_taxonomy"] == "snomed"

    # A coded condition round-trips (code/display decrypted on read), with an
    # approximate occurred-on date.
    created = await client.post(
        f"/families/{unit_id}/records",
        json={
            "member_id": self_id,
            "record_type": "condition",
            "title": "Type 2 diabetes mellitus",
            "occurred_on": "2015-01-01",
            "occurred_on_approximate": True,
            "code_system": "snomed",
            "code": "44054006",
            "code_display": "Type 2 diabetes mellitus",
        },
        headers=_auth(token),
    )
    assert created.json()["occurred_on_approximate"] is True
    recs = (await client.get(f"/families/{unit_id}/records", headers=_auth(token))).json()
    coded = next(r for r in recs if r["code"] == "44054006")
    assert coded["code_system"] == "snomed"
    assert coded["code_display"] == "Type 2 diabetes mellitus"
    assert coded["occurred_on_approximate"] is True

    # Free-text still works (no code).
    await client.post(
        f"/families/{unit_id}/records",
        json={"member_id": self_id, "record_type": "note", "title": "Something rare and uncoded"},
        headers=_auth(token),
    )
    recs = (await client.get(f"/families/{unit_id}/records", headers=_auth(token))).json()
    free = next(r for r in recs if r["title"] == "Something rare and uncoded")
    assert free["code_system"] is None and free["code"] is None


@pytest.mark.asyncio
async def test_condition_catalog_synonyms_and_corrected_tree_nut(client):
    token, unit_id, _ = await _ctx(client, "catalogue-search@example.com")
    path = f"/families/{unit_id}/condition-catalog"
    response = await client.get(path, params={"q": "heart attack"}, headers=_auth(token))
    assert response.status_code == 200, response.text
    assert "no-store" in response.headers["cache-control"]
    concepts = response.json()["concepts"]
    assert [row["label"] for row in concepts] == [
        "Myocardial infarction",
        "Acute myocardial infarction",
        "Previous myocardial infarction",
    ]
    assert [(row["icd10"], row["snomed"], row["loinc"]) for row in concepts] == [
        ("", "", ""),
        ("I21.9", "", ""),
        ("I25.2", "", ""),
    ]
    allergies = await client.get(
        path, params={"q": "heart attack", "category": "Allergy"}, headers=_auth(token)
    )
    assert allergies.status_code == 200, allergies.text
    assert allergies.json() == {"concepts": []}
    tree_nut = await client.get(
        path, params={"q": "Tree nut", "category": "Allergy"}, headers=_auth(token)
    )
    assert tree_nut.status_code == 200, tree_nut.text
    assert tree_nut.json()["concepts"] == [
        {
            "label": "Tree nut allergy",
            "category": "Allergy",
            "icd10": "Z91.018",
            "snomed": "",
            "loinc": "",
        }
    ]

    other_token, _, _ = await _ctx(client, "catalogue-other-family@example.com")
    denied = await client.get(path, headers=_auth(other_token))
    assert denied.status_code == 403, denied.text


@pytest.mark.asyncio
async def test_record_update_and_delete(client):
    token, unit_id, self_id = await _ctx(client, "crud@example.com")
    created = (
        await client.post(
            f"/families/{unit_id}/records",
            json={
                "member_id": self_id,
                "record_type": "condition",
                "title": "Ashma",  # typo to fix
                "occurred_on": "2020-01-01",
            },
            headers=_auth(token),
        )
    ).json()
    rid = created["id"]

    upd = await client.patch(
        f"/families/{unit_id}/records/{rid}",
        json={
            "title": "Asthma",
            "body": "mild, exercise-induced",
            "is_hereditary": True,
            "inheritance_pattern": "multifactorial",
            "occurred_on_approximate": True,
        },
        headers=_auth(token),
    )
    assert upd.status_code == 200, upd.text
    j = upd.json()
    assert j["title"] == "Asthma" and j["body"] == "mild, exercise-induced"
    assert j["is_hereditary"] is True and j["occurred_on_approximate"] is True
    assert j["occurred_on"] == "2020-01-01"  # untouched field preserved

    # Persisted (decrypted) on a fresh read.
    recs = (await client.get(f"/families/{unit_id}/records", headers=_auth(token))).json()
    r = next(x for x in recs if x["id"] == rid)
    assert r["title"] == "Asthma" and r["is_hereditary"] is True

    d = await client.delete(f"/families/{unit_id}/records/{rid}", headers=_auth(token))
    assert d.status_code == 204
    recs2 = (await client.get(f"/families/{unit_id}/records", headers=_auth(token))).json()
    assert all(x["id"] != rid for x in recs2)


@pytest.mark.asyncio
async def test_custom_metric_and_optional_time(client):
    token, unit_id, self_id = await _ctx(client, "custom@example.com")
    # metric_type=other with a canonical custom name; no measured_at (optional).
    r = await client.post(
        f"/families/{unit_id}/measurements",
        json={
            "member_id": self_id,
            "metric_type": "other",
            "custom_metric": "ketones",
            "unit": "mmol/L",
            "value": 0.4,
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    assert r.json()["custom_metric"] == "ketones"
    assert r.json()["measured_at"]  # defaulted to now


@pytest.mark.asyncio
async def test_ket_file_is_accepted_and_labelled(client):
    """.ket = a Kettering UK primary-care medical report (text-based), so it's stored as
    text/plain — readable + previewable, not opaque octet-stream."""
    token, unit_id, self_id = await _ctx(client, "ket@example.com")
    up = await client.post(
        f"/families/{unit_id}/documents",
        data={"member_id": self_id, "document_type": "other"},
        files={
            "file": (
                "discharge.ket",
                b"MSG|Out-of-hours report\nPatient discharged.",
                "application/octet-stream",
            )
        },
        headers=_auth(token),
    )
    assert up.status_code == 201, up.text
    assert up.json()[0]["content_type"] == "text/plain"
