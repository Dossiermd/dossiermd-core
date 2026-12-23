"""The pending one-way batch cap cannot become an outage.

1. Only a keyed WRITE folded pending batches, so a family that only reads on the web while a
   phone and a connector sync keyless reached ``MAX_PENDING_VAULT_BATCHES`` after a few weeks
   and every keyless writer was refused. A keyed read now folds them too.
2. Outsiders (forwarded mail, public intake submitters, another family's shares) counted
   against the same allowance and could exhaust it on purpose. They now have their own.
"""

from __future__ import annotations

import time

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

import app.db as _db
import app.security.boundary as _boundary
from app.models.family_key import VaultBatch
from app.security.boundary import open_public_family_cipher
from app.security.grant_context import EPOCH_STORE
from app.security.tokens import create_token
from app.security.vault_grant import VaultKeyBundle, seal_vault_grant
from tests.source_roots import python_sources
from tests.test_tno_grants_and_lazy_batches import _seed_tno_family
from tests.test_tno_one_way_measurements import MARKER, _reading


async def _batches(fid, outsider: bool | None = None) -> int:
    async with _db.SessionLocal() as s:
        stmt = select(func.count()).select_from(VaultBatch).where(VaultBatch.family_id == fid)
        if outsider is not None:
            stmt = stmt.where(VaultBatch.outsider == outsider)
        return int(await s.scalar(stmt) or 0)


async def _open(fid, mid=None, *, outsider: bool) -> None:
    async with _db.SessionLocal() as s:
        async with open_public_family_cipher(s, fid, member_id=mid, outsider=outsider):
            pass
        await s.commit()


@pytest.mark.asyncio
async def test_a_keyed_read_folds_pending_batches(client):
    uid, fid, mid, tv, dk_std, _dkp, vault_kp, _ = await _seed_tno_family(
        email="tno-read-fold@example.com"
    )
    token = create_token(str(uid), "access", token_version=tv)
    for at in ("2026-06-01T10:00:00Z", "2026-06-01T11:00:00Z"):
        r = await client.post(
            f"/families/{fid}/measurements",
            headers={"Authorization": f"Bearer {token}", **MARKER},
            json=_reading(mid, at),
        )
        assert r.status_code == 201, r.text
    assert await _batches(fid) == 2

    path = f"/families/{fid}/measurements"
    grant = seal_vault_grant(
        epoch=EPOCH_STORE.current_epoch(),
        bundle=VaultKeyBundle(
            family_id=fid,
            key_epoch=1,
            dk_standard=bytearray(dk_std),
            priv_vault_seed=bytearray(vault_kp.seed),
        ),
        bearer_token=token,
        method="GET",
        path=path,
        timestamp=int(time.time()),
    )
    r = await client.get(
        f"{path}?start=2026-06-01T00:00:00Z&end=2026-06-02T00:00:00Z",
        headers={"Authorization": f"Bearer {token}", "X-Vault-Grant": grant},
    )
    assert r.status_code == 200, r.text
    assert sorted(item["value"] for item in r.json()) == [68.0, 68.0]
    # Before the fix a read never folded: both batches stayed pending.
    assert await _batches(fid) == 0


@pytest.mark.asyncio
async def test_a_keyed_read_without_the_seed_folds_nothing_and_stays_a_read(client):
    uid, fid, mid, tv, dk_std, *_ = await _seed_tno_family(email="tno-read-noseed@example.com")
    token = create_token(str(uid), "access", token_version=tv)
    r = await client.post(
        f"/families/{fid}/measurements",
        headers={"Authorization": f"Bearer {token}", **MARKER},
        json=_reading(mid, "2026-06-01T10:00:00Z"),
    )
    assert r.status_code == 201, r.text
    path = f"/families/{fid}/measurements"
    grant = seal_vault_grant(
        epoch=EPOCH_STORE.current_epoch(),
        bundle=VaultKeyBundle(family_id=fid, key_epoch=1, dk_standard=bytearray(dk_std)),
        bearer_token=token,
        method="GET",
        path=path,
        timestamp=int(time.time()),
    )
    r = await client.get(
        f"{path}?start=2026-06-01T00:00:00Z&end=2026-06-02T00:00:00Z",
        headers={"Authorization": f"Bearer {token}", "X-Vault-Grant": grant},
    )
    assert r.status_code == 428, r.text
    assert r.json()["detail"]["code"] == "vault_pending_batches"
    assert await _batches(fid) == 1


@pytest.mark.asyncio
async def test_outsiders_cannot_use_up_the_familys_own_allowance(client, monkeypatch):
    _uid, fid, mid, *_ = await _seed_tno_family(email="tno-outsider@example.com")
    monkeypatch.setattr(_boundary, "MAX_PENDING_VAULT_BATCHES", 3)
    monkeypatch.setattr(_boundary, "MAX_OUTSIDER_PENDING_VAULT_BATCHES", 2)

    for _ in range(2):
        await _open(fid, outsider=True)
    # The outsiders' allowance is spent ...
    with pytest.raises(HTTPException) as caught:
        await _open(fid, outsider=True)
    assert caught.value.status_code == 428
    assert caught.value.detail["code"] == "vault_pending_batches"
    assert await _batches(fid, outsider=True) == 2

    # ... and the family's own devices still have all of theirs. Before the fix the outsiders'
    # batches counted against the one shared allowance.
    for _ in range(3):
        await _open(fid, mid, outsider=False)
    with pytest.raises(HTTPException):
        await _open(fid, mid, outsider=False)
    assert await _batches(fid, outsider=False) == 3


@pytest.mark.asyncio
async def test_forwarded_mail_intake_and_shares_write_as_outsiders(client):
    """The three outsider call sites pass ``outsider=True`` (a source-level pin: each path is
    exercised end to end by its own suite)."""
    import inspect

    from app.services import intake, sharing
    from app.services.inbound_mail import process, receive

    assert 'outsider=source == "link"' in inspect.getsource(intake._store_submission)
    assert "outsider=True" in inspect.getsource(sharing)
    assert "outsider=True" in inspect.getsource(receive._store)
    # Processing the forwarded mail later is still the outsider's write.
    src = inspect.getsource(process)
    assert src.count("open_public_family_cipher(") == src.count("outsider=True")


@pytest.mark.asyncio
async def test_every_one_way_writer_outside_the_family_is_marked_outsider():
    """Every ``open_public_family_cipher`` call site is classified: the family's own writers
    (devices, connectors, registration, unit creation, recovery,
    keeping a disconnected family's people) or an outsider that passes ``outsider``. A
    new call site must be added to one list or the other."""
    import pathlib
    import re

    own = {
        "app/api/connections.py",
        "app/services/measurement.py",
        "app/services/connector_ingest.py",
        "app/services/recovery/registry.py",
        "app/api/opaque_auth.py",
        "app/services/units.py",
    }
    outsiders = {
        "app/services/intake.py",
        "app/services/sharing.py",
        "app/services/inbound_mail/receive.py",
        "app/services/inbound_mail/process.py",
    }
    found = set()
    for path, _ in python_sources(pathlib.Path(".")):
        text = path.read_text()
        if re.search(r"open_public_family_cipher\(\s*(?:\w|\n)", text) and (
            path.as_posix() != "app/security/boundary.py"
        ):
            found.add(path.as_posix())
    assert found == own | outsiders
    for path in outsiders:
        calls = re.findall(
            r"open_public_family_cipher\((.*?)\) as", pathlib.Path(path).read_text(), re.S
        )
        assert calls and all("outsider=" in call for call in calls), path
