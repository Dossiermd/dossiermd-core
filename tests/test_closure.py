"""Tests for the revoke-vs-keep disconnection and account-closure semantics."""

from __future__ import annotations

import pytest

from tests.account_acceptance import valid_acceptance
from tests.invitation_helpers import complete_invite_signup


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, email: str) -> dict:
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": f"{email.split('@')[0]}'s unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _ctx(client, email: str):
    token = (await _register(client, email))["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


async def _connect(client, a_token, a_unit, b_token, b_unit) -> str:
    conn = (
        await client.post(
            f"/units/{a_unit}/connections",
            json={"target_family_id": b_unit},
            headers=_auth(a_token),
        )
    ).json()
    await client.post(f"/connections/{conn['id']}/accept", headers=_auth(b_token))
    return conn["id"]


async def _share(client, a_token, a_unit, a_self, b_unit) -> str:
    rec = await client.post(
        f"/families/{a_unit}/records",
        json={"member_id": a_self, "record_type": "condition", "title": "Coeliac disease"},
        headers=_auth(a_token),
    )
    shared = await client.post(
        f"/families/{a_unit}/records/{rec.json()['id']}/shares",
        json={"recipient_family_id": b_unit},
        headers=_auth(a_token),
    )
    return shared.json()["id"]


async def _can_read(client, b_token, b_unit, shared_id) -> bool:
    resp = await client.get(
        f"/families/{b_unit}/shares/incoming/{shared_id}", headers=_auth(b_token)
    )
    return resp.status_code == 200


@pytest.mark.asyncio
async def test_revoke_connection_keeps_shares_by_default(client):
    a_token, a_unit, a_self = await _ctx(client, "ada@example.com")
    b_token, b_unit, _ = await _ctx(client, "bo@example.com")
    conn_id = await _connect(client, a_token, a_unit, b_token, b_unit)
    shared_id = await _share(client, a_token, a_unit, a_self, b_unit)

    # Default: sever the link but LEAVE shared data in place.
    revoke = await client.post(f"/connections/{conn_id}/revoke", headers=_auth(a_token))
    assert revoke.status_code == 200
    assert await _can_read(client, b_token, b_unit, shared_id) is True


@pytest.mark.asyncio
async def test_revoke_connection_can_revoke_shares(client):
    a_token, a_unit, a_self = await _ctx(client, "cy@example.com")
    b_token, b_unit, _ = await _ctx(client, "di@example.com")
    conn_id = await _connect(client, a_token, a_unit, b_token, b_unit)
    shared_id = await _share(client, a_token, a_unit, a_self, b_unit)

    revoke = await client.post(
        f"/connections/{conn_id}/revoke?revoke_shares=true", headers=_auth(a_token)
    )
    assert revoke.status_code == 200
    assert await _can_read(client, b_token, b_unit, shared_id) is False


@pytest.mark.asyncio
async def test_close_account_keep_leaves_shares(client, *, mail):
    a_token, a_unit, a_self = await _ctx(client, "eli@example.com")
    b_token, b_unit, _ = await _ctx(client, "fi@example.com")
    await _connect(client, a_token, a_unit, b_token, b_unit)
    shared_id = await _share(client, a_token, a_unit, a_self, b_unit)

    # A co-member on a_unit, so `a` is NOT the family's only login — closing `a`'s
    # account must NOT trigger the whole-family erase (which would sever the share
    # regardless of `shared_data`, since a crypto-shredded family can't leave anything
    # readable behind). That keeps this test about the `keep` vs `revoke` choice, not
    # about erasure.
    invite = await client.post(
        f"/units/{a_unit}/invitations",
        json={"email": "eli-co@example.com", "role": "member"},
        headers=_auth(a_token),
    )
    assert invite.status_code == 201, invite.text
    accept = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-accept",
        body={
            "acceptance": valid_acceptance(),
            "token": invite.json()["token"],
            "password": "correct horse battery staple",
            "display_name": "Co",
            "country": "GB",
        },
    )
    assert accept.status_code == 201, accept.text

    resp = await client.post(
        "/auth/close-account",
        json={
            "confirm": True,
            "shared_data": "keep",
            "password": "correct horse battery staple",
        },
        headers=_auth(a_token),
    )
    assert resp.status_code == 202
    assert resp.json()["shares_revoked"] == 0
    assert resp.json()["families_erased"] == 0

    # Account is closed...
    assert (await client.get("/me", headers=_auth(a_token))).status_code == 401
    # ...but the relative keeps what was shared with them.
    assert await _can_read(client, b_token, b_unit, shared_id) is True


@pytest.mark.asyncio
async def test_close_account_revoke_takes_back_shares(client):
    a_token, a_unit, a_self = await _ctx(client, "gus@example.com")
    b_token, b_unit, _ = await _ctx(client, "ho@example.com")
    await _connect(client, a_token, a_unit, b_token, b_unit)
    shared_id = await _share(client, a_token, a_unit, a_self, b_unit)

    resp = await client.post(
        "/auth/close-account",
        json={
            "confirm": True,
            "shared_data": "revoke",
            "password": "correct horse battery staple",
        },
        headers=_auth(a_token),
    )
    assert resp.status_code == 202
    assert resp.json()["shares_revoked"] == 1
    assert await _can_read(client, b_token, b_unit, shared_id) is False


@pytest.mark.asyncio
async def test_close_account_requires_confirmation(client):
    a_token, _, _ = await _ctx(client, "iris@example.com")
    resp = await client.post("/auth/close-account", json={"confirm": False}, headers=_auth(a_token))
    assert resp.status_code == 400


async def _shared_with_unavailable_owner(client, owner_state, *, mail):
    import datetime
    import uuid

    from sqlalchemy import select

    import app.db as db
    from app.models.erasure import ErasureRequest
    from app.models.family import Membership, Role
    from app.models.user import User
    from tests.erasure_helpers import _add_co_member

    owner, unit, _ = await _ctx(client, "surviving-close-owner@example.com")
    other = await _add_co_member(
        client, owner, unit, "unavailable-close-owner@example.com", mail=mail
    )
    heir = await _add_co_member(
        client, owner, unit, "surviving-close-member@example.com", mail=mail
    )
    owner_id = uuid.UUID((await client.get("/me", headers=_auth(owner))).json()["id"])
    other_id = uuid.UUID((await client.get("/me", headers=_auth(other))).json()["id"])
    heir_id = uuid.UUID((await client.get("/me", headers=_auth(heir))).json()["id"])
    async with db.SessionLocal() as session:
        membership = await session.scalar(select(Membership).where(Membership.user_id == other_id))
        membership.role = Role.owner
        if owner_state == "suspended":
            (await session.get(User, other_id)).is_active = False
        else:
            now = datetime.datetime.now(datetime.UTC)
            session.add(
                ErasureRequest(
                    scope="login",
                    target_user_id=other_id,
                    requested_via="operator",
                    accepted_at=now,
                    next_attempt_at=now + datetime.timedelta(days=1),
                )
            )
        await session.commit()
    return owner, unit, owner_id, other_id, heir, heir_id


@pytest.mark.asyncio
@pytest.mark.parametrize("owner_state", ["suspended", "pending_erasure"])
async def test_close_preview_and_explicit_choice_require_a_surviving_owner(
    client, owner_state, *, mail
):
    import uuid

    from sqlalchemy import select

    import app.db as db
    from app.models.family import Membership, Role
    from app.models.user import User

    owner, unit, owner_id, other_id, _heir, heir_id = await _shared_with_unavailable_owner(
        client, owner_state, mail=mail
    )
    preview = await client.get("/auth/close-account/preview", headers=_auth(owner))
    assert preview.status_code == 200, preview.text
    assert preview.json()["erase"] == []
    shared = preview.json()["shared"]
    assert len(shared) == 1 and shared[0]["is_last_owner"] is True
    assert shared[0]["candidates"] == [
        {"user_id": str(heir_id), "display_name": "surviving-close-member", "pending_role": None}
    ]
    body = {
        "confirm": True,
        "password": "correct horse battery staple",
        "shared_families": [{"family_id": unit, "stays": "everything"}],
    }
    rejected = await client.post("/auth/close-account", json=body, headers=_auth(owner))
    assert rejected.status_code == 422, rejected.text
    assert rejected.json()["detail"] == "new_owner_required"
    async with db.SessionLocal() as session:
        roles = dict(
            (
                await session.execute(
                    select(Membership.user_id, Membership.role).where(
                        Membership.family_id == uuid.UUID(unit)
                    )
                )
            ).all()
        )
        assert roles == {owner_id: Role.owner, other_id: Role.owner, heir_id: Role.member}
        assert (await session.get(User, owner_id)).is_active

    body["shared_families"][0]["new_owner_user_id"] = str(heir_id)
    accepted = await client.post("/auth/close-account", json=body, headers=_auth(owner))
    assert accepted.status_code == 202, accepted.text
    async with db.SessionLocal() as session:
        assert (
            await session.scalar(
                select(Membership.role).where(
                    Membership.family_id == uuid.UUID(unit), Membership.user_id == heir_id
                )
            )
            == Role.owner
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("owner_state", ["suspended", "pending_erasure"])
async def test_default_close_promotes_active_member_over_unavailable_owner(
    client, owner_state, *, mail
):
    import uuid

    from sqlalchemy import select

    import app.db as db
    from app.models.audit import AuditLog
    from app.models.family import Membership, Role

    owner, unit, _owner_id, other_id, heir, heir_id = await _shared_with_unavailable_owner(
        client, owner_state, mail=mail
    )
    response = await client.post(
        "/auth/close-account",
        json={"confirm": True, "password": "correct horse battery staple"},
        headers=_auth(owner),
    )
    assert response.status_code == 202, response.text
    assert response.json()["families_erased"] == 0
    async with db.SessionLocal() as session:
        roles = dict(
            (
                await session.execute(
                    select(Membership.user_id, Membership.role).where(
                        Membership.family_id == uuid.UUID(unit)
                    )
                )
            ).all()
        )
        assert roles == {other_id: Role.owner, heir_id: Role.owner}
        promotions = list(
            await session.scalars(
                select(AuditLog).where(
                    AuditLog.family_id == uuid.UUID(unit),
                    AuditLog.action == "membership_role_change",
                    AuditLog.reason == "auto-promoted on owner closure",
                )
            )
        )
        assert len(promotions) == 1 and promotions[0].resource == str(heir_id)
        assert promotions[0].evidence_ids == [str(heir_id)] and promotions[0].format_version == 1
    assert (await client.get("/me", headers=_auth(owner))).status_code == 401
    assert (
        await client.get(f"/families/{unit}/memberships", headers=_auth(heir))
    ).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [None, "everything", "nothing"])
async def test_close_account_membership_change_rolls_back_without_reauth(
    client, monkeypatch, choice, *, mail
):
    import uuid

    from sqlalchemy import func, select

    import app.db as db
    from app.models.erasure import ErasureRequest
    from app.models.family import Family, Membership, Role
    from app.models.family_key import FamilyKey
    from app.models.user import User
    from app.services.units import detach_login
    from tests.erasure_helpers import _add_co_member

    token, unit_id, _self_id = await _ctx(client, "changing-close@example.com")
    co_token = await _add_co_member(client, token, unit_id, "changing-co@example.com", mail=mail)
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    co_uid = uuid.UUID((await client.get("/me", headers=_auth(co_token))).json()["id"])
    fid = uuid.UUID(unit_id)
    async with db.SessionLocal() as session:
        membership = (
            await session.execute(
                select(Membership).where(Membership.family_id == fid, Membership.user_id == co_uid)
            )
        ).scalar_one()
        membership.role = Role.owner
        await session.commit()

    from app.services.erasure import login

    original_cut = login.cut_login

    async def other_owner_closes_before_cut(session, user, **kwargs):
        # Simulate the interleaving in this transaction: a conflict must roll back
        # even the detach, along with any changes the outer endpoint already made.
        await detach_login(session, fid, co_uid, actor_id=str(co_uid), reason="orphan")
        await session.flush()
        return await original_cut(session, user, **kwargs)

    monkeypatch.setattr(login, "cut_login", other_owner_closes_before_cut)
    body = {"confirm": True, "password": "correct horse battery staple"}
    if choice is not None:
        body["shared_families"] = [
            {"family_id": unit_id, "stays": choice, "new_owner_user_id": str(co_uid)}
        ]
    response = await client.post("/auth/close-account", json=body, headers=_auth(token))
    assert response.status_code == 409, response.text
    assert response.json()["detail"] == {
        "code": "membership_changed",
        "message": "Your families changed while closing. Please try again.",
    }
    async with db.SessionLocal() as session:
        for user_id in (uid, co_uid):
            user = await session.get(User, user_id)
            assert user is not None and user.is_active and user.token_version == 0
        assert await session.get(Family, fid) is not None
        assert (
            await session.execute(select(FamilyKey).where(FamilyKey.family_id == fid))
        ).scalar_one_or_none() is not None
        assert set(
            (
                await session.execute(select(Membership.user_id).where(Membership.family_id == fid))
            ).scalars()
        ) == {uid, co_uid}
        assert (
            await session.execute(select(func.count()).select_from(ErasureRequest))
        ).scalar_one() == 0
    assert (await client.get("/me", headers=_auth(token))).status_code == 200
    assert (await client.get("/me", headers=_auth(co_token))).status_code == 200
