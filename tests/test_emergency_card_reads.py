"""The emergency card shows "Keep private" entries too, so its reads must never drop them silently."""

from __future__ import annotations

import pytest

from tests.device_transport import DeviceTransport
from tests.hub_helpers import auth, ctx


@pytest.mark.asyncio
async def test_a_read_without_the_private_key_asks_for_it_instead_of_leaving_rows_out(
    client, monkeypatch
):
    token, fid, me = await ctx(client, "emergency-card-private-key@example.com")
    base = f"/families/{fid}"
    person = {"member_id": str(me)}
    for private, medicine in ((False, "Salbutamol"), (True, "Adrenaline")):
        made = await client.post(
            f"{base}/records",
            json=person
            | {"record_type": "allergy", "title": "Peanuts", "exclude_from_processing": private},
            headers=auth(token),
        )
        assert made.status_code == 201, made.text
        made = await client.post(
            f"{base}/supplements",
            json=person
            | {"kind": "medication", "name": medicine, "exclude_from_processing": private},
            headers=auth(token),
        )
        assert made.status_code == 201, made.text

    reads = (
        (f"{base}/records", person | {"limit": 2000, "offset": 0}),
        (f"{base}/supplements", person | {"kind": "medication"}),
    )
    grant = DeviceTransport._grant

    def without_private_key(request, device, family_id):
        held = device.bundle

        def standard(family):
            keys = held(family)
            keys.dk_private = keys.priv_vault_private_seed = None
            return keys

        with monkeypatch.context() as patch:
            patch.setattr(device, "bundle", standard)
            return grant(request, device, family_id)

    with monkeypatch.context() as patch:
        patch.setattr(DeviceTransport, "_grant", staticmethod(without_private_key))
        for path, params in reads:
            asked = await client.get(path, params=params, headers=auth(token))
            assert asked.status_code == 428, asked.text
            assert asked.json()["detail"]["code"] == "vault_private_key_required"
    for path, params in reads:
        rows = (await client.get(path, params=params, headers=auth(token))).json()
        assert {row["exclude_from_processing"] for row in rows} == {False, True}
