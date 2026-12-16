"""On-device CGM (LibreView) ingest contract.

The **on-device** LibreLinkUp path — the Android app pulls glucose on the phone (its own IP) and
POSTs it, so the LibreView password never reaches the server — rides two existing endpoints: it
registers a ``HealthDataSource`` then POSTs ``/measurements/batch`` with ``overwrite=true``. This
suite pins the contract the device relies on:

* readings land as **device-sourced** ``blood_glucose`` in mmol/L, attributed to the source;
* re-posting the overlapping window is **idempotent** — the watermark + ``overwrite`` strategy
  that replaces the server-pull connector's minute-dedup (there is no implicit dedup on batch);
* the registered source's counters bump.

No CGM code runs here — this is purely the API seam, so it stays green as the client evolves. The
server-pull connector keeps its own suite (``tests/test_integrations_libreview.py``).
"""

from __future__ import annotations

from tests.account_acceptance import valid_acceptance

CGM_LABEL = "FreeStyle Libre (CGM)"
_READINGS = [
    ("2024-03-01T09:00:00Z", 5.0),
    ("2024-03-01T09:15:00Z", 5.3),
    ("2024-03-01T09:30:00Z", 5.6),
]


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, email: str) -> str:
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
    return resp.json()["access_token"]


async def _ctx(client, email: str):
    token = await _register(client, email)
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


async def _register_source(client, token, unit_id, member_id) -> str:
    resp = await client.post(
        f"/families/{unit_id}/health-sources",
        headers=_auth(token),
        json={"member_id": member_id, "kind": "device", "label": CGM_LABEL},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def _batch(member_id, source_id, readings, *, overwrite=True):
    return {
        "source": "device",
        "source_id": source_id,
        "measurements": [
            {
                "member_id": member_id,
                "metric_type": "blood_glucose",
                "unit": "mmol/L",
                "measured_at": iso,
                "value": mmol,
                "source": "device",
                "overwrite": overwrite,
            }
            for iso, mmol in readings
        ],
    }


async def _glucose(client, token, unit_id, member_id):
    resp = await client.get(
        f"/families/{unit_id}/measurements",
        headers=_auth(token),
        params={
            "member_id": member_id,
            "metric_type": "blood_glucose",
            "start": "2024-01-01T00:00:00Z",  # our readings predate the 90-day default window
        },
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


async def test_registers_source_and_ingests_device_glucose(client):
    token, unit_id, self_id = await _ctx(client, "cgm-device@example.com")
    source_id = await _register_source(client, token, unit_id, self_id)

    resp = await client.post(
        f"/families/{unit_id}/measurements/batch",
        headers=_auth(token),
        json=_batch(self_id, source_id, _READINGS),
    )
    assert resp.status_code == 201, resp.text
    created = resp.json()
    assert len(created) == 3
    assert all(r["source"] == "device" for r in created)

    rows = await _glucose(client, token, unit_id, self_id)
    assert sorted(r["value"] for r in rows) == [5.0, 5.3, 5.6]
    assert all(r["unit"] == "mmol/L" and r["source"] == "device" for r in rows)

    # The registered source's counters bumped (used by the UI to show "synced N").
    sources = (await client.get(f"/families/{unit_id}/health-sources", headers=_auth(token))).json()
    src = next(s for s in sources if s["id"] == source_id)
    assert src["reading_count"] == 3
    assert src["last_synced_at"] is not None


async def test_reposting_overlap_with_overwrite_is_idempotent(client):
    # The device re-posts LibreLinkUp's ~12h window each sync; overwrite=true (byte-identical,
    # deterministic FactoryTimestamp) must keep it from duplicating the overlap.
    token, unit_id, self_id = await _ctx(client, "cgm-idem@example.com")
    source_id = await _register_source(client, token, unit_id, self_id)
    body = _batch(self_id, source_id, _READINGS)

    for _ in range(3):  # sync three times over the same window
        resp = await client.post(
            f"/families/{unit_id}/measurements/batch", headers=_auth(token), json=body
        )
        assert resp.status_code == 201, resp.text

    rows = await _glucose(client, token, unit_id, self_id)
    assert len(rows) == 3  # no duplicates — the whole point of overwrite


async def test_without_overwrite_the_overlap_duplicates(client):
    # Documents WHY the on-device client sends overwrite=true: batch has NO implicit dedup, so a
    # re-posted window without overwrite creates duplicate rows.
    token, unit_id, self_id = await _ctx(client, "cgm-dup@example.com")
    source_id = await _register_source(client, token, unit_id, self_id)
    body = _batch(self_id, source_id, _READINGS, overwrite=False)

    for _ in range(2):
        resp = await client.post(
            f"/families/{unit_id}/measurements/batch", headers=_auth(token), json=body
        )
        assert resp.status_code == 201, resp.text

    rows = await _glucose(client, token, unit_id, self_id)
    assert len(rows) == 6  # duplicated — exactly what overwrite=true prevents
