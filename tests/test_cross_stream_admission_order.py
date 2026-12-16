"""Cross-stream admission and crypto ordering retained by the bundle merge."""

import asyncio
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

import app.db as db
from app.api import units
from app.security.locks import _HELD
from app.security.principal import Principal
from app.services import moveout
from tests.test_devices import PASSWORD, _auth, _register

pytestmark = pytest.mark.asyncio


async def test_reissue_prepares_before_family_then_credential_lock(client, monkeypatch):
    reg = await _register(client, "bundle2-reissue@example.com")
    headers = _auth(reg["access_token"])
    me = (await client.get("/me", headers=headers)).json()
    family_id = uuid.UUID(me["units"][0]["id"])
    events = []
    materials = []
    request_session = None
    locked_user = None
    real_verify = units.prepare_reauth
    real_prepare = units.recovery.prepare_recovery_wrap
    real_access = units.require_locked_family_access
    real_lock = units.lock_credential_user
    real_recheck = units.recheck_reauth
    real_reissue = units.reissue_recovery_phrase

    async def verify(*args, **kwargs):
        nonlocal request_session
        request_session = args[3]
        proof = await real_verify(*args, **kwargs)
        events.append("verified")
        return proof

    async def prepare(*args, **kwargs):
        assert events == ["verified"]
        assert not request_session.info.get(_HELD)
        assert not request_session.info.get("crypto_target_locked")
        material = await real_prepare(*args, **kwargs)
        materials.append(material)
        events.append("prepared")
        return material

    async def access(*args, **kwargs):
        result = await real_access(*args, **kwargs)
        events.append("family_locked")
        return result

    async def lock(session, user_id, **kwargs):
        nonlocal locked_user
        assert events == ["verified", "prepared", "family_locked"]
        assert family_id in session.info.get(_HELD, {})
        locked_user = await real_lock(session, user_id, **kwargs)
        events.append("credential_locked")
        return locked_user

    async def recheck(session, user, proof):
        assert user is locked_user
        assert events[-1] == "credential_locked"
        await real_recheck(session, user, proof)
        events.append("proof_rechecked")

    async def reissue(*args, **kwargs):
        assert events[-1] == "proof_rechecked"
        phrase = await real_reissue(*args, **kwargs)
        events.append("phrase_applied")
        return phrase

    monkeypatch.setattr(units, "prepare_reauth", verify)
    monkeypatch.setattr(units.recovery, "prepare_recovery_wrap", prepare)
    monkeypatch.setattr(units, "require_locked_family_access", access)
    monkeypatch.setattr(units, "lock_credential_user", lock)
    monkeypatch.setattr(units, "recheck_reauth", recheck)
    monkeypatch.setattr(units, "reissue_recovery_phrase", reissue)

    response = await client.post(
        f"/units/{family_id}/recovery-phrase", headers=headers, json={"password": PASSWORD}
    )
    assert response.status_code == 200, response.text
    assert events == [
        "verified",
        "prepared",
        "family_locked",
        "credential_locked",
        "proof_rechecked",
        "phrase_applied",
    ]
    assert materials and all(material._closed for material in materials)
    assert all(not any(material.derived_key) for material in materials)


@pytest.mark.parametrize("preparation_fails", [False, True])
async def test_moveout_holds_transport_admission_through_preparation(
    client, monkeypatch, preparation_fails
):
    reg = await _register(client, "bundle2-transport@example.com")
    headers = _auth(reg["access_token"])
    me = (await client.get("/me", headers=headers)).json()
    family_id = uuid.UUID(me["units"][0]["id"])
    member = (await client.get(f"/families/{family_id}/members", headers=headers)).json()[0]
    engine = SimpleNamespace()
    active = False
    events = []
    spools = []
    materials = []
    archives = []
    real_build = moveout.build_portable_archive
    real_prepare = moveout.prepare_portable_import
    real_wrap = moveout.prepare_recovery_wrap

    @asynccontextmanager
    async def admitted(purpose, *, family_id: uuid.UUID, family_engine):
        nonlocal active
        assert purpose == "family_leave"
        assert str(family_id) == me["units"][0]["id"]
        assert family_engine is engine
        active = True
        events.append("admitted")
        try:
            yield
        finally:
            active = False
            events.append("released")

    async def wrap(*args, **kwargs):
        assert active
        material = await real_wrap(*args, **kwargs)
        materials.append(material)
        return material

    async def build(*args, **kwargs):
        assert active
        result = await real_build(*args, **kwargs)
        spools.append(result[0])
        events.append("built")
        return result

    async def prepare(*args, **kwargs):
        assert active, "transport admission ended before archive preparation"
        events.append("preparing")
        await asyncio.sleep(0)
        assert active
        if preparation_fails:
            raise RuntimeError("synthetic preparation failure")
        archive = await real_prepare(*args, **kwargs)
        archives.append(archive)
        assert active
        events.append("prepared")
        return archive

    async def final_locks(new_family_id):
        assert new_family_id != family_id
        assert not active, "transport admission survived into the final mutation phase"
        events.append("final_locks")

    monkeypatch.setattr(moveout, "family_kdf_engine", lambda session: engine)
    monkeypatch.setattr(moveout, "auth_work_slot", admitted)
    monkeypatch.setattr(moveout, "prepare_recovery_wrap", wrap)
    monkeypatch.setattr(moveout, "build_portable_archive", build)
    monkeypatch.setattr(moveout, "prepare_portable_import", prepare)
    async with db.SessionLocal() as session:
        operation = moveout.prepare_move_out(
            session,
            family_id=family_id,
            member_id=uuid.UUID(member["id"]),
            principal=Principal.worker("bundle2-transport"),
            lock_families=final_locks,
        )
        if preparation_fails:
            with pytest.raises(RuntimeError, match="synthetic preparation failure"):
                async with operation:
                    pytest.fail("failed preparation reached the mutation phase")
            assert events == ["admitted", "built", "preparing", "released"]
        else:
            async with operation as prepared:
                assert not active
                assert prepared.archive is archives[0]
            assert events == [
                "admitted",
                "built",
                "preparing",
                "prepared",
                "released",
                "final_locks",
            ]
    assert materials and all(material._closed for material in materials)
    assert all(not any(material.derived_key) for material in materials)
    assert spools and all(spool.closed for spool in spools)
    assert all(archive.closed for archive in archives)


async def test_recovery_hashes_once_under_the_verified_family_admission(client, monkeypatch):
    from app.api import auth

    reg = await _register(client, "bundle2-recovery-admission@example.com")
    me = (await client.get("/me", headers=_auth(reg["access_token"]))).json()
    family_id = uuid.UUID(me["units"][0]["id"])
    engine = object()
    real_hash = auth.hash_password_async
    real_unwrap = auth.recovery_lib.unwrap_dek_async
    hashes = []

    async def hash_password(password, **options):
        hashes.append(options)
        assert options == {"family_id": family_id, "family_engine": engine}
        return await real_hash(password)

    async def unwrap(*args, **options):
        assert options.pop("family_engine") is engine
        return await real_unwrap(*args, **options)

    monkeypatch.setattr(auth, "family_kdf_engine", lambda session: engine)
    monkeypatch.setattr(auth, "hash_password_async", hash_password)
    monkeypatch.setattr(auth.recovery_lib, "unwrap_dek_async", unwrap)
    response = await client.post(
        "/auth/recover-account",
        json={
            "email": "bundle2-recovery-admission@example.com",
            "recovery_code": reg["recovery_code"],
            "new_password": PASSWORD + " new",
        },
    )
    assert response.status_code == 204, response.text
    assert len(hashes) == 1


async def test_moveout_maps_importer_size_refusal_before_any_archive_read(client, monkeypatch):
    import io
    import zipfile
    from unittest.mock import Mock

    from app.config import get_settings

    reg = await _register(client, "bundle2-transport-limit@example.com")
    headers = _auth(reg["access_token"])
    me = (await client.get("/me", headers=headers)).json()
    family_id = uuid.UUID(me["units"][0]["id"])
    member = (await client.get(f"/families/{family_id}/members", headers=headers)).json()[0]
    spool = io.BytesIO()
    with zipfile.ZipFile(spool, "w") as archive:
        archive.writestr("data/food_entries.json", b" " * 65)

    async def build(*args, **kwargs):
        return spool, "synthetic.zip"

    read = Mock(side_effect=AssertionError("oversized transport was read"))
    monkeypatch.setattr(get_settings(), "max_archive_mb", 64 / (1024 * 1024))
    monkeypatch.setattr(moveout, "build_portable_archive", build)
    monkeypatch.setattr(zipfile.ZipFile, "read", read)
    async with db.SessionLocal() as session:
        with pytest.raises(moveout.MoveOutError) as caught:
            async with moveout.prepare_move_out(
                session,
                family_id=family_id,
                member_id=uuid.UUID(member["id"]),
                principal=Principal.worker("bundle2-transport"),
                lock_families=None,
            ):
                pytest.fail("oversized transport reached the mutation phase")
    assert caught.value.status_code == 413
    assert caught.value.detail["code"] == "payload_too_large"
    read.assert_not_called()
    assert spool.closed
