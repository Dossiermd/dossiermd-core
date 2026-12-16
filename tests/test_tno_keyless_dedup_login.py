"""Keyless dedup is bound to the login that wrote the row.

A keyless ``overwrite`` acknowledged a stored reading matched on ``source`` + ``source_app``,
both taken from the request body, and the single endpoint answered with the stored row's id.
A write-only caller could therefore probe (person, metric, exact instant, guessed app) for
another writer's readings and learn their ids. The match now also requires
``Measurement.written_by_user_id`` — the login the server stamped on the row — to be the
caller's. A keyless caller can also never edit or delete a stored reading.
"""

from __future__ import annotations

import pytest
from sqlalchemy import update

import app.db as _db
from app.models.measurement import Measurement
from app.security.tokens import create_token
from tests.test_tno_grants_and_lazy_batches import _seed_tno_family
from tests.test_tno_one_way_measurements import MARKER, _grant, _reading, _rows

AT = "2026-06-01T10:00:00Z"
AT2 = "2026-06-01T11:00:00Z"
FITBIT = {"source": "device", "source_app": "Fitbit"}


async def _keyed_reading(client, fid, mid, uid, tv, dk_std, at=AT) -> Measurement:
    token = create_token(str(uid), "access", token_version=tv)
    path = f"/families/{fid}/measurements"
    r = await client.post(
        path,
        headers={
            "Authorization": f"Bearer {token}",
            "X-Vault-Grant": _grant(fid, dk_std, token, "POST", path),
        },
        json=_reading(mid, at, **FITBIT),
    )
    assert r.status_code == 201, r.text
    (row,) = [m for m in await _rows(fid) if str(m.id) == r.json()["id"]]
    return row


async def _forget_writer(row_id) -> None:
    """Make the row one this login did not write (another login's, or a pre-0378 row)."""
    async with _db.SessionLocal() as s:
        await s.execute(
            update(Measurement).where(Measurement.id == row_id).values(written_by_user_id=None)
        )
        await s.commit()


@pytest.mark.asyncio
async def test_rows_are_stamped_with_the_writing_login(client):
    uid, fid, mid, tv, dk_std, *_ = await _seed_tno_family(email="tno-stamp@example.com")
    row = await _keyed_reading(client, fid, mid, uid, tv, dk_std)
    assert row.written_by_user_id == uid

    token = create_token(str(uid), "access", token_version=tv)
    r = await client.post(
        f"/families/{fid}/measurements/batch",
        headers={"Authorization": f"Bearer {token}", **MARKER},
        json={"measurements": [_reading(mid, AT2)]},
    )
    assert r.status_code == 201, r.text
    assert {m.written_by_user_id for m in await _rows(fid)} == {uid}


@pytest.mark.asyncio
async def test_a_keyless_single_overwrite_never_answers_with_another_writers_id(client):
    uid, fid, mid, tv, dk_std, *_ = await _seed_tno_family(email="tno-probe@example.com")
    stored = await _keyed_reading(client, fid, mid, uid, tv, dk_std)
    await _forget_writer(stored.id)
    token = create_token(str(uid), "access", token_version=tv)

    # The probe guesses person, metric, instant AND app right. Before the fix the answer was
    # {"id": <stored id>, "idempotent_replay": true}.
    r = await client.post(
        f"/families/{fid}/measurements",
        headers={"Authorization": f"Bearer {token}", **MARKER},
        json=_reading(mid, AT, overwrite=True, **FITBIT),
    )
    assert r.status_code == 201, r.text
    assert r.json()["id"] != str(stored.id)
    assert r.json().get("idempotent_replay") is not True
    rows = await _rows(fid)
    assert len(rows) == 2
    # Nothing stored was touched.
    (kept,) = [m for m in rows if m.id == stored.id]
    assert kept.value_ciphertext == stored.value_ciphertext


@pytest.mark.asyncio
async def test_a_keyless_batch_overwrite_matches_only_the_callers_own_rows(client):
    uid, fid, mid, tv, dk_std, *_ = await _seed_tno_family(email="tno-batch@example.com")
    theirs = await _keyed_reading(client, fid, mid, uid, tv, dk_std, at=AT)
    await _keyed_reading(client, fid, mid, uid, tv, dk_std, at=AT2)
    await _forget_writer(theirs.id)
    token = create_token(str(uid), "access", token_version=tv)

    r = await client.post(
        f"/families/{fid}/measurements/batch",
        headers={"Authorization": f"Bearer {token}", **MARKER},
        json={
            "measurements": [
                _reading(mid, AT, overwrite=True, **FITBIT),
                _reading(mid, AT2, overwrite=True, **FITBIT),
            ]
        },
    )
    assert r.status_code == 201, r.text
    # Only the caller's own reading is recognised; the other writer's instant is added.
    assert [m["measured_at"][:19] for m in r.json()] == [AT[:19]]
    assert len(await _rows(fid)) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("verb", ["delete", "patch", "bulk_delete"])
async def test_a_keyless_caller_cannot_edit_or_delete_a_stored_reading(client, verb):
    uid, fid, mid, tv, dk_std, *_ = await _seed_tno_family(email=f"tno-{verb}@example.com")
    stored = await _keyed_reading(client, fid, mid, uid, tv, dk_std)
    token = create_token(str(uid), "access", token_version=tv)
    for extra in ({}, MARKER):
        headers = {"Authorization": f"Bearer {token}", **extra}
        if verb == "delete":
            r = await client.delete(f"/families/{fid}/measurements/{stored.id}", headers=headers)
        elif verb == "patch":
            r = await client.patch(
                f"/families/{fid}/measurements/{stored.id}", headers=headers, json={"value": 1.0}
            )
        else:
            r = await client.delete(
                f"/families/{fid}/measurements",
                headers=headers,
                params={"member_id": str(mid), "source": "device"},
            )
        assert r.status_code == 428, r.text
        assert r.json()["detail"]["code"] == "vault_locked"
    (after,) = await _rows(fid)
    assert after.id == stored.id and after.value_ciphertext == stored.value_ciphertext
