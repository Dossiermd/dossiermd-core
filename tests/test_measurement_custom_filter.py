"""``custom_metric`` narrows ``GET /measurements`` and ``GET /measurements/summary`` to ONE
custom series.

Every custom series shares ``metric_type=other``, so without this filter "the newest 50
readings of this series" was really "the newest 50 readings of ANY custom series": a person
who logs water several times a day had their one mood reading crowded out of the list, which
is exactly where the Measurements page looks for a series' newest reading and its all-time
count. It also meant a sparse custom series fetched raw decrypted every custom reading the
person had ever logged.
"""

from __future__ import annotations

import datetime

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


async def _seed_mood_under_water(client, token, unit_id, member_id):
    """One mood reading 32 days old, then 60 NEWER water readings — the crowding shape."""
    now = datetime.datetime.now(tz=datetime.UTC)
    rows = [
        {
            "member_id": member_id,
            "metric_type": "other",
            "custom_metric": "mood",
            "value": 4,
            "measured_at": (now - datetime.timedelta(days=32)).isoformat(),
        }
    ]
    for i in range(60):
        rows.append(
            {
                "member_id": member_id,
                "metric_type": "other",
                "custom_metric": "water",
                "unit": "ml",
                "value": 250,
                "measured_at": (now - datetime.timedelta(hours=2 * i)).isoformat(),
            }
        )
    r = await client.post(
        f"/families/{unit_id}/measurements/batch",
        json={"measurements": rows, "source": "manual"},
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    return now


@pytest.mark.asyncio
async def test_list_newest_n_of_one_custom_series_is_not_crowded_out(client):
    token, unit_id, self_id = await _ctx(client, "cm-list@example.com")
    await _seed_mood_under_water(client, token, unit_id, self_id)

    # Regression: without the filter the newest 50 `other` rows are all water.
    crowded = await client.get(
        f"/families/{unit_id}/measurements",
        params={"member_id": self_id, "metric_type": "other", "limit": 50},
        headers=_auth(token),
    )
    assert crowded.status_code == 200, crowded.text
    assert all(m["custom_metric"] == "water" for m in crowded.json())

    r = await client.get(
        f"/families/{unit_id}/measurements",
        params={
            "member_id": self_id,
            "metric_type": "other",
            "custom_metric": "mood",
            "limit": 50,
        },
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    body = r.json()
    # Exactly the one mood reading — so "fewer rows than the limit" really means "all of them".
    assert [m["custom_metric"] for m in body] == ["mood"]
    assert body[0]["value"] == 4


@pytest.mark.asyncio
async def test_list_custom_filter_windows_like_any_other_query(client):
    token, unit_id, self_id = await _ctx(client, "cm-window@example.com")
    now = await _seed_mood_under_water(client, token, unit_id, self_id)
    # A window that excludes the mood reading returns nothing for it, not a sibling series.
    r = await client.get(
        f"/families/{unit_id}/measurements",
        params={
            "member_id": self_id,
            "metric_type": "other",
            "custom_metric": "mood",
            "start": (now - datetime.timedelta(days=14)).isoformat(),
        },
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    assert r.json() == []


@pytest.mark.asyncio
async def test_summary_can_be_narrowed_to_one_custom_series(client):
    token, unit_id, self_id = await _ctx(client, "cm-summary@example.com")
    now = await _seed_mood_under_water(client, token, unit_id, self_id)
    start = (now - datetime.timedelta(days=90)).isoformat()

    both = await client.get(
        f"/families/{unit_id}/measurements/summary",
        params={"member_id": self_id, "metric_type": "other", "start": start},
        headers=_auth(token),
    )
    assert both.status_code == 200, both.text
    assert {s["custom_metric"] for s in both.json()} == {"mood", "water"}

    r = await client.get(
        f"/families/{unit_id}/measurements/summary",
        params={
            "member_id": self_id,
            "metric_type": "other",
            "custom_metric": "mood",
            "start": start,
        },
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(body) == 1
    assert body[0]["custom_metric"] == "mood"
    assert body[0]["n"] == 1
