"""On a key-holding (tno_v3) family, a custom series name never sits in clear on a personal
range, a favourite or a chart note, and a medication's class never sits in a column at all."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select, text

import app.db as _appdb
from app.models.annotation import MeasurementAnnotation
from app.models.metric_range import MetricRange
from app.security.vault_grant import SignedGrantEpoch, VaultKeyBundle
from tests.test_tno_metadata_encryption import _grant_headers
from tests.test_tno_opaque_auth import _opaque_register_helper

pytestmark = pytest.mark.asyncio

SECRET_SERIES = "HIV viral load"


async def test_series_names_and_medication_class_stay_encrypted(client):
    epoch = SignedGrantEpoch.from_header_dict(
        (await client.get("/auth/vault-epoch")).json()["epoch"]
    )
    reg = await _opaque_register_helper(
        client, email="tno-series@example.com", password="Series-Names-Stay-Sealed-7!"
    )
    fid: uuid.UUID = reg["family_id"]
    access: str = reg["tokens"]["access_token"]
    bundle = VaultKeyBundle(
        family_id=fid,
        key_epoch=1,
        dk_standard=bytearray(reg["dk_std"]),
        dk_private=bytearray(reg["dk_priv"]),
        priv_vault_seed=bytearray(reg["pv_seed"]),
        priv_vault_private_seed=bytearray(reg["pvp_seed"]),
    )

    def h(method: str, path: str) -> dict[str, str]:
        return _grant_headers(epoch, bundle, access, method, path)

    members = f"/families/{fid}/members"
    me = await client.get(members, headers=h("GET", members))
    member = me.json()[0]["id"]

    ranges = f"/families/{fid}/metric-ranges"
    body = {"member_id": member, "metric_type": "other", "custom_metric": SECRET_SERIES}
    r = await client.put(ranges, headers=h("PUT", ranges), json={**body, "low": 0, "high": 50})
    assert r.status_code == 200, r.text
    assert r.json()["custom_metric"] == SECRET_SERIES
    # The same series again updates the one row (matched through its blind index).
    r = await client.put(ranges, headers=h("PUT", ranges), json={**body, "low": 0, "high": 40})
    assert r.status_code == 200, r.text
    fav = f"{ranges}/favorite"
    r = await client.put(fav, headers=h("PUT", fav), json={**body, "favorite": True})
    assert r.status_code == 200, r.text
    assert r.json()["custom_metric"] == SECRET_SERIES
    listed = await client.get(ranges, headers=h("GET", ranges))
    assert [(x["custom_metric"], x["high"], x["favorite"]) for x in listed.json()] == [
        (SECRET_SERIES, 40, True)
    ]

    notes = f"/families/{fid}/measurement-annotations"
    r = await client.post(
        notes,
        headers=h("POST", notes),
        json={**body, "at": "2026-05-04T09:00:00Z", "note": "started treatment"},
    )
    assert r.status_code == 201, r.text
    assert r.json()["custom_metric"] == SECRET_SERIES
    found = await client.get(
        notes,
        params={"metric_type": "other", "custom_metric": SECRET_SERIES},
        headers=h("GET", notes),
    )
    assert [n["custom_metric"] for n in found.json()] == [SECRET_SERIES]

    supps = f"/families/{fid}/supplements"
    r = await client.post(
        supps,
        headers=h("POST", supps),
        json={
            "member_id": member,
            "kind": "medication",
            "name": "Sertraline",
            "supplement_class": "ssri",
            "exclude_from_processing": True,
        },
    )
    assert r.status_code == 201, r.text
    assert r.json()["supplement_class"] == "ssri"

    async with _appdb.SessionLocal() as db:
        for model in (MetricRange, MeasurementAnnotation):
            rows = (await db.scalars(select(model).where(model.family_id == fid))).all()
            assert rows
            for row in rows:
                assert row.custom_metric.startswith("h1:")
                assert row.custom_metric_ciphertext
        columns = {c[1] for c in (await db.execute(text("PRAGMA table_info(supplements)"))).all()}
        assert "supplement_class" not in columns
