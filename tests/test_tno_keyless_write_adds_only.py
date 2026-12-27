"""A keyless background write may only ADD.

``X-DossierMD-Background-Write: 1`` lets a session token with no vault grant write one-way.
Combined with ``overwrite`` it deleted readings written with keys (raw rows and packed chunk
samples) and put a one-way copy in their place: a bare session token replaced keyed data.

The phones send ``overwrite`` on every background sync as a "do not duplicate" signal, so a
keyless overwrite is accepted and degrades to add-only with a Tier-0 dedup: a reading already
stored is skipped (its row untouched, a changed value waits for a keyed sync), a new one is added.
"""

from __future__ import annotations

import datetime

import pytest

from app.security.envelope import ENVELOPE_V2_1, ENVELOPE_V3, envelope_version
from tests.session_cases import issue_access
from tests.test_tno_grants_and_lazy_batches import _seed_tno_family
from tests.test_tno_one_way_measurements import MARKER, _grant, _reading, _rows

AT = "2026-06-01T10:00:00Z"
AT2 = "2026-06-01T11:00:00Z"


def _snapshot(rows) -> list[tuple]:
    return sorted(
        (str(m.id), m.value_ciphertext, m.notes_ciphertext, m.measured_at, m.source) for m in rows
    )


@pytest.mark.asyncio
async def test_a_keyless_batch_overwrite_adds_only_and_never_replaces(client):
    uid, fid, mid, tv, dk_std, _dkp, _vkp, _vpkp = await _seed_tno_family(
        email="bg-overwrite-batch@example.com"
    )
    token = await issue_access(uid)
    auth = {"Authorization": f"Bearer {token}"}
    batch = f"/families/{fid}/measurements/batch"
    r = await client.post(
        batch,
        headers={**auth, "X-Vault-Grant": _grant(fid, dk_std, token, "POST", batch)},
        json={"measurements": [_reading(mid, AT, overwrite=True)]},
    )
    assert r.status_code == 201, r.text
    keyed = await _rows(fid)
    assert [envelope_version(m.value_ciphertext) for m in keyed] == [ENVELOPE_V2_1]

    # Before the fix: the keyed reading deleted and a one-way copy written in its place.
    # Then (an earlier version): 428 on every background sync.
    r = await client.post(
        batch,
        headers={**auth, **MARKER},
        json={
            "measurements": [
                _reading(mid, AT, overwrite=True) | {"value": 140.0},
                _reading(mid, AT2, overwrite=True),
            ]
        },
    )
    assert r.status_code == 201, r.text
    assert [m["measured_at"][:19] for m in r.json()] == [AT2[:19]]
    after = await _rows(fid)
    assert len(after) == 2
    kept = [m for m in after if m.id == keyed[0].id]
    assert _snapshot(kept) == _snapshot(keyed)
    added = [m for m in after if m.id != keyed[0].id]
    assert [envelope_version(m.value_ciphertext) for m in added] == [ENVELOPE_V3]

    # The counted receipt says how many were left out because they are already stored.
    r = await client.post(
        f"{batch}?report_skipped_cloud=true",
        headers={**auth, **MARKER},
        json={
            "measurements": [_reading(mid, AT, overwrite=True), _reading(mid, AT2, overwrite=True)]
        },
    )
    assert r.status_code == 201, r.text
    assert (r.json()["measurements"], r.json()["skipped_stored"]) == ([], 2)
    assert (r.json()["skipped_cloud"], r.json()["skipped_invalid"]) == (0, 0)

    # A re-post of the one-way reading (still in an un-folded batch) is not duplicated either.
    r = await client.post(
        batch,
        headers={**auth, **MARKER},
        json={"measurements": [_reading(mid, AT2, overwrite=True)]},
    )
    assert r.status_code == 201, r.text
    assert r.json() == []
    assert _snapshot(await _rows(fid)) == _snapshot(after)


@pytest.mark.asyncio
async def test_a_keyless_single_overwrite_acknowledges_a_stored_reading(client):
    uid, fid, mid, tv, dk_std, _dkp, _vkp, _vpkp = await _seed_tno_family(
        email="bg-overwrite-single@example.com"
    )
    token = await issue_access(uid)
    auth = {"Authorization": f"Bearer {token}"}
    single = f"/families/{fid}/measurements"
    r = await client.post(
        single,
        headers={**auth, "X-Vault-Grant": _grant(fid, dk_std, token, "POST", single)},
        json=_reading(mid, AT),
    )
    assert r.status_code == 201, r.text
    keyed = await _rows(fid)

    r = await client.post(
        single,
        headers={**auth, **MARKER},
        json=_reading(mid, AT, overwrite=True) | {"value": 140.0},
    )
    assert r.status_code == 201, r.text
    assert r.json() == {"id": str(keyed[0].id), "idempotent_replay": True}
    assert _snapshot(await _rows(fid)) == _snapshot(keyed)

    # A reading not yet stored is added one-way.
    r = await client.post(
        single, headers={**auth, **MARKER}, json=_reading(mid, AT2, overwrite=True)
    )
    assert r.status_code == 201, r.text
    after = await _rows(fid)
    assert len(after) == 2
    assert _snapshot([m for m in after if m.id == keyed[0].id]) == _snapshot(keyed)

    # A keyless caller cannot probe for another writer's reading: one stamped by a different
    # source at a stored instant is not acknowledged with the stored row's id, it is added.
    r = await client.post(
        single,
        headers={**auth, **MARKER},
        json=_reading(mid, AT, overwrite=True, source="device", source_app="Probe"),
    )
    assert r.status_code == 201, r.text
    assert r.json().get("id") != str(keyed[0].id)
    assert "idempotent_replay" not in r.json() or r.json()["idempotent_replay"] is False
    assert len(await _rows(fid)) == 3


@pytest.mark.asyncio
async def test_chunk_replacement_needs_this_familys_keys_for_every_caller(client):
    """The gate is keys for THIS family, not the marker: a worker or write-only token with no
    bundle (keyless without any marker) cannot reach raw-row or chunk replacement either."""
    import datetime

    from fastapi import HTTPException

    import app.db as _db
    from app.models.measurement import MetricType, ObservationSource
    from app.security.principal import Principal
    from app.services.measurement import (
        MeasurementDraft,
        MeasurementValue,
        overwrite_chunk_readings,
    )

    uid, fid, mid, tv, dk_std, _dkp, _vkp, _vpkp = await _seed_tno_family(
        email="bg-overwrite-worker@example.com"
    )
    token = await issue_access(uid)
    single = f"/families/{fid}/measurements"
    r = await client.post(
        single,
        headers={
            "Authorization": f"Bearer {token}",
            "X-Vault-Grant": _grant(fid, dk_std, token, "POST", single),
        },
        json=_reading(mid, AT),
    )
    assert r.status_code == 201, r.text
    keyed = await _rows(fid)

    draft = MeasurementDraft(
        member_id=mid,
        metric_type=MetricType.heart_rate,
        unit="bpm",
        measured_at=datetime.datetime(2026, 6, 1, 10, tzinfo=datetime.UTC),
        reading=MeasurementValue(140.0, None, None),
        source=ObservationSource.manual,
    )
    async with _db.SessionLocal() as s:
        with pytest.raises(HTTPException) as caught:
            async with overwrite_chunk_readings(
                s,
                family_id=fid,
                drafts=[draft],
                overwrites=[True],
                raw_overwrites=[draft],
                replaced=[],
                principal=Principal.worker("test"),
            ):
                pass
        await s.rollback()
    assert caught.value.status_code == 428
    assert caught.value.detail["code"] == "vault_locked"
    assert [m.id for m in await _rows(fid)] == [m.id for m in keyed]


def _steps(mid, value: float) -> dict:
    """A phone's total for one day, stamped at local noon on every sync."""
    return {
        "member_id": str(mid),
        "metric_type": "steps",
        "value": value,
        "unit": "steps",
        "measured_at": AT,
        "source": "health_app",
        "overwrite": True,
    }


@pytest.mark.asyncio
async def test_a_fuller_day_total_replaces_the_partial_one_once_the_keys_are_there(client):
    """A step total grows until the day is over. The keyless figure stays only until a sync that
    holds the keys; an unmarked write without them is refused, so the phone knows to send it again
    (it was answered 201 with nothing stored, and the day kept its partial total for good)."""
    uid, fid, mid, tv, dk_std, _dkp, _vkp, _vpkp = await _seed_tno_family(
        email="partial-day-total@example.com"
    )
    token = await issue_access(uid)
    auth = {"Authorization": f"Bearer {token}"}
    batch = f"/families/{fid}/measurements/batch"
    single = f"/families/{fid}/measurements"

    r = await client.post(
        batch, headers={**auth, **MARKER}, json={"measurements": [_steps(mid, 3000.0)]}
    )
    assert r.status_code == 201, r.text
    partial = await _rows(fid)
    assert len(partial) == 1

    for path, body in (
        (batch, {"measurements": [_steps(mid, 9000.0)]}),
        (single, _steps(mid, 9000.0)),
    ):
        r = await client.post(path, headers=auth, json=body)
        assert r.status_code == 428, r.text
        assert r.json()["detail"]["code"] == "vault_locked"
    assert _snapshot(await _rows(fid)) == _snapshot(partial)

    r = await client.post(
        batch,
        headers={**auth, "X-Vault-Grant": _grant(fid, dk_std, token, "POST", batch)},
        json={"measurements": [_steps(mid, 9000.0)]},
    )
    assert r.status_code == 201, r.text
    assert [m["value"] for m in r.json()] == [9000.0]
    after = await _rows(fid)
    assert len(after) == 1
    assert after[0].id != partial[0].id


@pytest.mark.asyncio
async def test_a_keyless_day_total_is_stored_once_whatever_time_it_was_sent(client):
    """The total's time moves until noon; its day does not. A sync without keys leaves the stored
    one as it is and never adds a second."""
    uid, fid, mid, _tv, _dk_std, _dkp, _vkp, _vpkp = await _seed_tno_family(
        email="keyless-day-total@example.com"
    )
    auth = {"Authorization": f"Bearer {await issue_access(uid)}", **MARKER}
    batch = f"/families/{fid}/measurements/batch"
    noon = datetime.datetime.fromisoformat(AT)
    morning = (noon - datetime.timedelta(hours=4)).isoformat()
    day = {"total_day": noon.date().isoformat()}
    for row in (_steps(mid, 800.0) | day | {"measured_at": morning}, _steps(mid, 9000.0) | day):
        r = await client.post(batch, headers=auth, json={"measurements": [row]})
        assert r.status_code == 201, r.text
    [stored] = await _rows(fid)
    assert stored.measured_at.isoformat()[:19] == morning[:19]
