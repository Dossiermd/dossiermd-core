"""Recovery/password preparation must precede erasure's outermost locks."""

import pytest
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from app import db
from app.models.family import Family
from app.models.family_key import FamilyKey
from app.security import recovery
from tests.erasure_helpers import _auth, _ctx

pytestmark = pytest.mark.security_foundation
PASSWORD = "correct horse battery staple"


@pytest.fixture(autouse=True)
def ledger_dir(tmp_path, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "erasure_ledger_dir", str(tmp_path / "ledger"))


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["family", "leave"])
async def test_erasure_prepares_and_closes_recovery_before_outer_locks(
    client, mail, monkeypatch, operation
):
    token, fid = await _ctx(client, f"prepare-{operation}@example.com")
    if operation == "leave":
        from tests.erasure_helpers import _add_co_member

        other = await _add_co_member(client, token, fid, "prepare-survivor@example.com", mail=mail)
        successor = (await client.get("/me", headers=_auth(other))).json()["id"]
    sessions, locked_sessions, materials = set(), set(), []
    original = recovery.prepare_recovery_wrap

    def observe(execution):
        sessions.add(execution.session)
        if getattr(execution.statement, "_for_update_arg", None) is not None:
            locked_sessions.add(execution.session)

    async def prepare(*args, **kwargs):
        assert not locked_sessions, "KDF started after a target row lock"
        for session in sessions:
            assert not session.info.get("family_crypto_locks"), "KDF started under family lock"
            assert not session.new and not session.dirty and not session.deleted
        material = await original(*args, **kwargs)
        materials.append(material)
        return material

    event.listen(Session, "do_orm_execute", observe)
    monkeypatch.setattr(recovery, "prepare_recovery_wrap", prepare)
    try:
        body = (
            {"password": PASSWORD, "confirm": "DELETE"}
            if operation == "family"
            else {
                "password": PASSWORD,
                "stays": "everything",
                "new_owner_user_id": successor,
            }
        )
        response = await client.post(
            f"/families/{fid}/{'erase' if operation == 'family' else 'leave'}",
            headers=_auth(token),
            json=body,
        )
        assert response.status_code == 202, response.text
        assert materials and all(material._closed for material in materials)
        async with db.SessionLocal() as session:
            from uuid import UUID

            new_id = UUID(response.json()["new_family_id"])
            assert await session.get(Family, new_id) is not None
            assert await session.scalar(select(FamilyKey).where(FamilyKey.family_id == new_id))
    finally:
        event.remove(Session, "do_orm_execute", observe)


@pytest.mark.asyncio
async def test_close_password_preflight_has_no_family_or_user_lock(client, monkeypatch):
    from app.api import auth

    token, _fid = await _ctx(client, "prepare-close@example.com")
    sessions = set()
    original = auth.prepare_mutation_reauthentication
    verified = []

    def observe(execution):
        sessions.add(execution.session)

    async def verify(*args, **kwargs):
        assert not any(session.info.get("family_crypto_locks") for session in sessions), (
            "password verification started under family locks"
        )
        verified.append(True)
        return await original(*args, **kwargs)

    event.listen(Session, "do_orm_execute", observe)
    monkeypatch.setattr(auth, "prepare_mutation_reauthentication", verify)
    try:
        response = await client.post(
            "/auth/close-account",
            headers=_auth(token),
            json={"confirm": True, "password": PASSWORD},
        )
        assert response.status_code == 202, response.text
        assert verified
    finally:
        event.remove(Session, "do_orm_execute", observe)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["credentials", "membership"])
async def test_close_refuses_changed_preflight_before_factor_or_access_cut(
    client, monkeypatch, change
):
    import uuid

    from app.api import auth
    from app.models.erasure import ErasureRequest
    from app.models.family import Membership, Role
    from app.models.user import User

    token, fid = await _ctx(client, f"close-change-{change}@example.com")
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    original = auth.prepare_mutation_reauthentication

    async def verify_then_change(*args, **kwargs):
        result = await original(*args, **kwargs)
        async with db.SessionLocal() as session:
            if change == "credentials":
                (await session.get(User, uid)).password_hash += "changed"
            else:
                membership = await session.scalar(
                    select(Membership).where(Membership.user_id == uid)
                )
                membership.role = Role.admin
            await session.commit()
        return result

    async def must_not_consume(*args, **kwargs):
        pytest.fail("factor consumed for a stale preflight")

    monkeypatch.setattr(auth, "prepare_mutation_reauthentication", verify_then_change)
    monkeypatch.setattr(auth, "recheck_reauth", must_not_consume)
    response = await client.post(
        "/auth/close-account", headers=_auth(token), json={"confirm": True, "password": PASSWORD}
    )
    assert response.status_code == 409, response.text
    async with db.SessionLocal() as session:
        assert (await session.get(User, uid)).is_active
        assert await session.get(Family, uuid.UUID(fid)) is not None
        assert not await session.scalar(select(ErasureRequest.id))


@pytest.mark.asyncio
async def test_partial_erasure_preparation_zeroes_unused_material_on_cancellation(
    client, mail, monkeypatch
):
    import asyncio
    import uuid

    from app.models.erasure import ErasureRequest
    from app.services.erasure.preparation import prepare_erasure
    from tests.erasure_helpers import _add_co_member

    token, fid = await _ctx(client, "prepare-cancel@example.com")
    await _add_co_member(client, token, fid, "prepare-cancel-co@example.com", mail=mail)
    original = recovery.prepare_recovery_wrap
    materials = []

    async def interrupt(*args, **kwargs):
        if materials:
            raise asyncio.CancelledError
        material = await original(*args, **kwargs)
        materials.append(material)
        return material

    monkeypatch.setattr(recovery, "prepare_recovery_wrap", interrupt)
    async with db.SessionLocal() as session:
        with pytest.raises(asyncio.CancelledError):
            async with prepare_erasure(session, family_ids=[uuid.UUID(fid)]):
                pytest.fail("cancelled preparation reached its locked cut")
        assert materials and all(m._closed and not any(m.derived_key) for m in materials)
        assert not session.info.get("family_crypto_locks")
        assert not await session.scalar(select(ErasureRequest.id))
        assert await session.get(Family, uuid.UUID(fid)) is not None


@pytest.mark.asyncio
async def test_family_erasure_refuses_changed_candidates_before_any_cut(client, monkeypatch):
    import uuid

    from app.models.erasure import ErasureRequest
    from app.models.family import Membership, Role

    token, fid = await _ctx(client, "prepare-drift-owner@example.com")
    other, _other_fid = await _ctx(client, "prepare-drift-other@example.com")
    uid = uuid.UUID((await client.get("/me", headers=_auth(other))).json()["id"])
    original = recovery.prepare_recovery_wrap
    materials = []

    async def prepare_then_join(*args, **kwargs):
        material = await original(*args, **kwargs)
        materials.append(material)
        async with db.SessionLocal() as session:
            session.add(Membership(user_id=uid, family_id=uuid.UUID(fid), role=Role.member))
            await session.commit()
        return material

    monkeypatch.setattr(recovery, "prepare_recovery_wrap", prepare_then_join)
    response = await client.post(
        f"/families/{fid}/erase",
        headers=_auth(token),
        json={"password": PASSWORD, "confirm": "DELETE"},
    )
    assert response.status_code == 409, response.text
    assert materials and all(m._closed and not any(m.derived_key) for m in materials)
    async with db.SessionLocal() as session:
        assert (await session.get(Family, uuid.UUID(fid))).erasure_requested_at is None
        assert await session.scalar(
            select(FamilyKey.id).where(FamilyKey.family_id == uuid.UUID(fid))
        )
        assert not await session.scalar(select(ErasureRequest.id))


@pytest.mark.asyncio
async def test_login_closure_never_prepares_a_replacement_for_its_inactive_login(
    client, monkeypatch
):
    import uuid

    from app.models.family import Membership
    from app.models.user import User

    token, _fid = await _ctx(client, "prepare-close-no-replacement@example.com")
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])

    async def must_not_prepare(*args, **kwargs):
        pytest.fail("closure cannot reprovision its deactivated login")

    monkeypatch.setattr(recovery, "prepare_recovery_wrap", must_not_prepare)
    response = await client.post(
        "/auth/close-account", headers=_auth(token), json={"confirm": True, "password": PASSWORD}
    )
    assert response.status_code == 202, response.text
    async with db.SessionLocal() as session:
        user = await session.get(User, uid)
        assert user is None or not user.is_active
        assert not await session.scalar(select(Membership.id).where(Membership.user_id == uid))


@pytest.mark.asyncio
async def test_dirty_inactive_login_without_login_parent_cannot_skip_preparation(client):
    import uuid

    from app.models.user import User
    from app.services.erasure.cut import cut_person

    token, fid = await _ctx(client, "prepare-parent-required@example.com")
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    async with db.SessionLocal() as session:
        user = await session.get(User, uid)
        user.is_active = False
        with pytest.raises(
            RuntimeError, match="prepare recovery material before locks or mutations"
        ):
            await cut_person(
                session,
                uuid.UUID(fid),
                user_id=uid,
                stays="nothing",
                new_owner_user_id=None,
                via="self",
                actor_id=str(uid),
            )
        await session.rollback()
    async with db.SessionLocal() as session:
        assert (await session.get(User, uid)).is_active
