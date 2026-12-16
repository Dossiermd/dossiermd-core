"""Episode / flare diary: CRUD round-trip, tiering (kind is encrypted — never a
Tier-0 column), interval validation, and the portable-archive round-trip."""

from __future__ import annotations

import pytest
from sqlalchemy import inspect as sa_inspect

from app.models.episode import Episode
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
    return token, unit_id, self_id


def test_kind_is_not_a_tier0_column():
    """The privacy invariant this model was redesigned around: an episode kind
    ("seizure", "ibd_flare") is a diagnosis, so it must live ONLY inside the
    encrypted payload — never as a plaintext column."""
    cols = {c.key for c in sa_inspect(Episode).columns}
    assert "kind" not in cols and "severity" not in cols
    assert {"started_at", "ended_at", "payload_ciphertext"} <= cols


@pytest.mark.asyncio
async def test_episode_crud_round_trip(client):
    token, unit_id, self_id = await _ctx(client, "flare@example.com")

    # Ongoing episode (no end).
    r = await client.post(
        f"/families/{unit_id}/episodes",
        json={
            "member_id": self_id,
            "started_at": "2026-06-20T14:00:00Z",
            "kind": "migraine",
            "severity": 7,
            "notes": "left side, light sensitivity",
            "fields": {"aura": "yes"},
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    ep = r.json()
    assert ep["kind"] == "migraine" and ep["severity"] == 7 and ep["ended_at"] is None
    assert ep["fields"] == {"aura": "yes"}

    # End it (the common "resolve" edit).
    r = await client.patch(
        f"/families/{unit_id}/episodes/{ep['id']}",
        json={"ended_at": "2026-06-20T17:30:00Z", "severity": 5},
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    assert r.json()["ended_at"].startswith("2026-06-20T17:30") and r.json()["severity"] == 5

    # Listed, decrypted, newest-first.
    listed = (await client.get(f"/families/{unit_id}/episodes", headers=_auth(token))).json()
    assert len(listed) == 1 and listed[0]["kind"] == "migraine"

    # An end before the start is rejected.
    r = await client.post(
        f"/families/{unit_id}/episodes",
        json={
            "member_id": self_id,
            "started_at": "2026-06-21T10:00:00Z",
            "ended_at": "2026-06-21T09:00:00Z",
            "kind": "hypo",
        },
        headers=_auth(token),
    )
    assert r.status_code == 422

    # Delete.
    r = await client.delete(f"/families/{unit_id}/episodes/{ep['id']}", headers=_auth(token))
    assert r.status_code == 204
    assert (await client.get(f"/families/{unit_id}/episodes", headers=_auth(token))).json() == []


@pytest.mark.asyncio
async def test_episodes_ride_the_portable_archive(client):
    token, unit_id, self_id = await _ctx(client, "flare-archive@example.com")
    await client.post(
        f"/families/{unit_id}/episodes",
        json={
            "member_id": self_id,
            "started_at": "2026-06-01T08:00:00Z",
            "ended_at": "2026-06-01T11:00:00Z",
            "kind": "asthma_attack",
            "severity": 6,
        },
        headers=_auth(token),
    )
    archive = await client.get(
        f"/families/{unit_id}/archive", headers=await proof_headers(client, _auth(token), unit_id)
    )
    assert archive.status_code == 200

    token2, unit2, _ = await _ctx(client, "flare-restore@example.com")
    imported = await client.post(
        f"/families/{unit2}/archive/import",
        files={"file": ("a.zip", archive.content, "application/zip")},
        headers=_auth(token2),
    )
    assert imported.status_code == 200, imported.text
    assert imported.json()["counts"]["episodes"] == 1
    eps = (await client.get(f"/families/{unit2}/episodes", headers=_auth(token2))).json()
    assert len(eps) == 1
    assert eps[0]["kind"] == "asthma_attack" and eps[0]["severity"] == 6


@pytest.mark.asyncio
async def test_episode_window_filters_and_accepts_naive_datetimes(client):
    """The list window must bound results and must not blow up on a naive datetime.

    The regimen overlay passes start/end here, which turns a previously UNBOUNDED call into
    a bounded one — worth pinning, because nothing covered these two params before.
    """
    token, unit_id, self_id = await _ctx(client, "ep-window@example.com")
    h = _auth(token)
    for iso in ("2026-01-05T09:00:00Z", "2026-06-05T09:00:00Z"):
        r = await client.post(
            f"/families/{unit_id}/episodes",
            json={"member_id": self_id, "started_at": iso, "kind": "migraine"},
            headers=h,
        )
        assert r.status_code == 201, r.text

    # A NAIVE datetime must not 500 against the timezone-aware column.
    r = await client.get(
        f"/families/{unit_id}/episodes",
        params={
            "member_id": self_id,
            "start": "2026-05-01T00:00:00",
            "end": "2026-07-01T00:00:00",
        },
        headers=h,
    )
    assert r.status_code == 200, r.text
    assert len(r.json()) == 1

    # No window still returns everything.
    assert len((await client.get(f"/families/{unit_id}/episodes", headers=h)).json()) == 2
