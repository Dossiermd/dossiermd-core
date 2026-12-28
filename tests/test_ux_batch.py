"""UX batch regressions: profile rename propagates to the person, document folder
tags, and per-user favourite condition hubs."""

from __future__ import annotations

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
            "display_name": "Riley",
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


@pytest.mark.asyncio
async def test_profile_rename_leaves_the_sealed_person_to_the_app(client):
    """A person's name is sealed with the family's keys, which ``PATCH /me`` does not carry. The
    app renames the account's own person in each family with a second request
    (``renameSelfInFamilies`` on web, Android and iOS)."""
    token, unit_id, self_id = await _ctx(client, "rename@example.com")

    r = await client.patch("/me", json={"display_name": "Riley Renamed"}, headers=_auth(token))
    assert r.status_code == 200, r.text
    assert r.json()["display_name"] == "Riley Renamed"

    path = f"/families/{unit_id}/members"
    renamed = await client.patch(
        f"{path}/{self_id}", json={"display_name": "Riley Renamed"}, headers=_auth(token)
    )
    assert renamed.status_code == 200, renamed.text
    members = (await client.get(path, headers=_auth(token))).json()
    me_row = next(m for m in members if m["id"] == self_id)
    assert me_row["display_name"] == "Riley Renamed"


@pytest.mark.asyncio
async def test_document_tags_roundtrip_and_normalise(client):
    token, unit_id, self_id = await _ctx(client, "tags@example.com")
    up = await client.post(
        f"/families/{unit_id}/documents",
        files={"file": ("mri-report.pdf", b"%PDF-1.4 doc", "application/pdf")},
        data={"member_id": self_id, "document_type": "imaging"},
        headers=_auth(token),
    )
    assert up.status_code == 201, up.text
    doc_id = up.json()[0]["id"]

    # Trimmed, deduped case-insensitively (first casing wins), empties dropped.
    r = await client.patch(
        f"/families/{unit_id}/documents/{doc_id}",
        json={"tags": [" Insurance ", "mri", "insurance", "", "MRI"]},
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    assert r.json()["tags"] == ["Insurance", "mri"]

    listed = (await client.get(f"/families/{unit_id}/documents", headers=_auth(token))).json()
    assert next(d for d in listed if d["id"] == doc_id)["tags"] == ["Insurance", "mri"]

    # [] clears.
    r = await client.patch(
        f"/families/{unit_id}/documents/{doc_id}", json={"tags": []}, headers=_auth(token)
    )
    assert r.json()["tags"] == []


@pytest.mark.asyncio
async def test_favorite_hubs_roundtrip(client):
    token, unit_id, self_id = await _ctx(client, "favs@example.com")
    rec = await client.post(
        f"/families/{unit_id}/records",
        json={
            "member_id": self_id,
            "record_type": "condition",
            "title": "Migraine",
            "occurred_on": "2024-01-01",
        },
        headers=_auth(token),
    )
    assert rec.status_code == 201, rec.text
    rid = rec.json()["id"]

    r = await client.patch(
        "/me", json={"favorite_hubs": [rid, rid, "not-a-record"]}, headers=_auth(token)
    )
    assert r.status_code == 200, r.text
    # Deduped, order kept; unknown ids are tolerated (clients drop what they can't resolve).
    assert r.json()["favorite_hubs"] == [rid, "not-a-record"]

    # [] unstars everything.
    r = await client.patch("/me", json={"favorite_hubs": []}, headers=_auth(token))
    assert r.json()["favorite_hubs"] == []
