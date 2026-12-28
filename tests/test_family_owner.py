"""An operator gives a family without an owner an owner: only then, only one of its members,
and never more access to records than that member already had."""

from __future__ import annotations

import argparse
import asyncio
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

import app.db as appdb
from app import selfhost_cli
from app.models.admin_user import AdminRole, AdminUser
from app.models.audit import ActorType, AuditAction, AuditLog
from app.models.erasure import ErasureRequest
from app.models.family import Family, Membership, Role
from app.models.family_key import FamilyMemberKey
from app.models.user import User
from app.services import family_owner
from app.services.password_reset_hold import wrap_digest
from tests.erasure_helpers import _auth, _ctx
from tests.operator_cases import step_up_receipt, with_step_up
from tests.test_admin_realm import _admin_login, _seed_admin
from tests.test_tno_account_support import register

pytestmark = pytest.mark.asyncio

ANNA = "anna@example.com"
BEN = "ben@example.com"


async def _update(model, row_id, **values) -> None:
    async with appdb.SessionLocal() as session:
        row = await session.get(model, row_id)
        for name, value in values.items():
            setattr(row, name, value)
        await session.commit()


async def _get(model, row_id):
    async with appdb.SessionLocal() as session:
        return await session.get(model, row_id)


async def _join(family_id, user_id, role=Role.member) -> uuid.UUID:
    async with appdb.SessionLocal() as session:
        row = Membership(family_id=family_id, user_id=user_id, role=role)
        session.add(row)
        await session.commit()
        return row.id


async def _share_key(family_id, user_id) -> None:
    """A login that was given the family's key, as far as the server can tell."""
    async with appdb.SessionLocal() as session:
        source = await session.scalar(
            select(FamilyMemberKey).where(FamilyMemberKey.family_id == family_id)
        )
        columns = {
            c.key: getattr(source, c.key)
            for c in FamilyMemberKey.__table__.columns
            if c.key not in ("id", "user_id", "created_at", "updated_at")
        }
        session.add(FamilyMemberKey(**columns, user_id=user_id))
        await session.commit()


async def _pending_erasure(user_id) -> None:
    async with appdb.SessionLocal() as session:
        session.add(
            ErasureRequest(
                scope="login",
                target_user_id=user_id,
                requested_via="operator",
                status="accepted",
                accepted_at=func.now(),
                next_attempt_at=func.now(),
            )
        )
        await session.commit()


async def _login(client, email) -> tuple[str, uuid.UUID, uuid.UUID]:
    token, family_id = await _ctx(client, email)
    me = (await client.get("/me", headers=_auth(token))).json()
    user_id = uuid.UUID(me["id"])
    async with appdb.SessionLocal() as session:
        user = await session.get(User, user_id)
        user.email_verified_at = user.created_at
        await session.commit()
    return token, uuid.UUID(family_id), user_id


async def _ownerless(client, anna_email=ANNA, ben_email=BEN) -> SimpleNamespace:
    """Anna's family, where Anna is only an admin now and Ben is a member."""
    anna_token, family_id, anna = await _login(client, anna_email)
    ben_token, ben_family, ben = await _login(client, ben_email)
    async with appdb.SessionLocal() as session:
        own = await session.scalar(select(Membership.id).where(Membership.family_id == family_id))
    await _update(Membership, own, role=Role.admin)
    await _share_key(family_id, ben)
    return SimpleNamespace(
        id=family_id,
        anna=anna,
        anna_token=anna_token,
        anna_membership=own,
        ben=ben,
        ben_token=ben_token,
        ben_family=ben_family,
        ben_membership=await _join(family_id, ben),
    )


async def _operator(client, role=AdminRole.super_admin):
    admin_id = await _seed_admin(role=role)
    return admin_id, _auth(await _admin_login(client))


def _path(family_id, membership_id) -> str:
    return f"/admin/families/{family_id}/memberships/{membership_id}/owner"


async def _assign(client, headers, family_id, membership_id):
    return await client.post(
        _path(family_id, membership_id),
        headers=await with_step_up(client, headers, "destructive", membership_id),
    )


async def _role_changes() -> list[AuditLog]:
    async with appdb.SessionLocal() as session:
        return list(
            await session.scalars(
                select(AuditLog).where(AuditLog.action == AuditAction.membership_role_change)
            )
        )


async def test_member_becomes_owner_audited_signed_out_and_family_told(client, mail, monkeypatch):
    monkeypatch.setattr(family_owner, "email_delivery_configured", lambda: True)
    family = await _ownerless(client)
    admin_id, headers = await _operator(client)
    before = await _get(User, family.ben)

    listed = await client.get("/admin/ownerless-families", headers=headers)
    assert listed.status_code == 200, listed.text
    assert [row["family_id"] for row in listed.json()] == [str(family.id)]
    assert {(m["email"], m["role"], m["blocker"]) for m in listed.json()[0]["members"]} == {
        (ANNA, "admin", None),
        (BEN, "member", None),
    }
    # Logins only: the operator learns nothing about the family's people or records.
    assert set(listed.json()[0]) == {"family_id", "members"}

    response = await _assign(client, headers, family.id, family.ben_membership)
    assert response.status_code == 200, response.text
    assert response.json() == {"family_id": str(family.id), "user_id": str(family.ben)}
    assert (await _get(Membership, family.ben_membership)).role == Role.owner
    assert (await _get(Membership, family.anna_membership)).role == Role.admin
    assert (await _get(User, family.ben)).token_version == before.token_version + 1
    assert (await client.get("/me", headers=_auth(family.ben_token))).status_code == 401
    assert (await client.get("/me", headers=_auth(family.anna_token))).status_code == 200

    [row] = await _role_changes()
    assert (row.actor_type, row.actor_id) == (ActorType.admin, str(admin_id))
    assert (row.family_id, row.resource) == (family.id, str(family.ben))
    assert row.reason == "owner assigned by operator"
    # The family reads the same entry in its own activity log.
    activity = await client.get(f"/families/{family.id}/audit", headers=_auth(family.anna_token))
    assert ("System", "owner assigned by operator") in {
        (entry["actor_label"], entry["reason"]) for entry in activity.json()
    }

    await asyncio.sleep(0.05)
    for email in (ANNA, BEN):
        assert [m["subject"] for m in mail.to(email)].count(
            "Your DossierMD family has a new owner"
        ) == 1
    assert (await client.get("/admin/ownerless-families", headers=headers)).json() == []


async def test_refused_while_the_family_has_an_owner_even_a_deactivated_one(client):
    family = await _ownerless(client)
    _, headers = await _operator(client)
    await _update(Membership, family.anna_membership, role=Role.owner)
    for active in (True, False):
        await _update(User, family.anna, is_active=active)
        response = await _assign(client, headers, family.id, family.ben_membership)
        assert response.status_code == 409
        assert response.json()["detail"]["code"] == "family_has_owner"
        assert (await client.get("/admin/ownerless-families", headers=headers)).json() == []
    assert (await _get(Membership, family.ben_membership)).role == Role.member
    assert await _role_changes() == []


async def test_an_owner_being_erased_does_not_count(client):
    family = await _ownerless(client)
    _, headers = await _operator(client)
    await _update(Membership, family.anna_membership, role=Role.owner)
    await _pending_erasure(family.anna)
    response = await _assign(client, headers, family.id, family.ben_membership)
    assert response.status_code == 200, response.text


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"is_active": False}, "member_inactive"),
        ({"is_demo": True}, "member_demo"),
        ({"email_verified_at": None}, "member_email_unverified"),
        (None, "member_erasure_pending"),
    ],
)
async def test_a_login_that_cannot_own_is_refused_and_the_confirmation_kept(
    client, monkeypatch, change, code
):
    family = await _ownerless(client)
    monkeypatch.setattr("app.services.email_verification.verification_enabled", lambda: True)
    _, headers = await _operator(client)
    if change is None:
        await _pending_erasure(family.ben)
    else:
        await _update(User, family.ben, **change)
    listed = (await client.get("/admin/ownerless-families", headers=headers)).json()
    # Ben's own family is listed too while his login is being erased.
    [members] = [row["members"] for row in listed if row["family_id"] == str(family.id)]
    assert {m["email"]: m["blocker"] for m in members} == {ANNA: None, BEN: code}

    confirmed = await with_step_up(client, headers, "destructive", family.ben_membership)
    path = _path(family.id, family.ben_membership)
    refused = await client.post(path, headers=confirmed)
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == code
    assert (await _get(Membership, family.ben_membership)).role == Role.member
    assert await _role_changes() == []
    if code == "member_email_unverified":
        await _update(
            User, family.ben, email_verified_at=(await _get(User, family.anna)).created_at
        )
        assert (await client.post(path, headers=confirmed)).status_code == 200


async def test_waiting_role_is_settled_by_the_assignment(client):
    family = await _ownerless(client)
    _, headers = await _operator(client)
    await _update(Membership, family.ben_membership, role=Role.viewer)
    await _update(Membership, family.ben_membership, pending_role=Role.admin)
    assert (await _assign(client, headers, family.id, family.ben_membership)).status_code == 200
    row = await _get(Membership, family.ben_membership)
    assert (row.role, row.pending_role) == (Role.owner, None)


async def test_only_a_member_of_that_family(client):
    family = await _ownerless(client)
    _, headers = await _operator(client)
    async with appdb.SessionLocal() as session:
        elsewhere = await session.scalar(
            select(Membership.id).where(Membership.family_id == family.ben_family)
        )
    response = await _assign(client, headers, family.id, elsewhere)
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "membership_not_found"
    missing = await _assign(client, headers, uuid.uuid4(), family.ben_membership)
    assert missing.status_code == 404
    assert missing.json()["detail"]["code"] == "family_not_found"


async def test_a_family_being_erased_is_left_alone(client):
    family = await _ownerless(client)
    _, headers = await _operator(client)
    await _update(Family, family.id, erasure_requested_at=(await _get(User, family.ben)).created_at)
    response = await _assign(client, headers, family.id, family.ben_membership)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "family_being_erased"
    assert (await client.get("/admin/ownerless-families", headers=headers)).json() == []


async def test_needs_a_fresh_confirmation_of_exactly_this_member(client):
    family = await _ownerless(client)
    _, headers = await _operator(client)
    token = headers["Authorization"].removeprefix("Bearer ")
    path = _path(family.id, family.ben_membership)
    wrong = [None]
    for purpose, target in (
        ("destructive", family.anna_membership),
        ("destructive", family.ben),
        ("destructive", family.id),
        ("patient_erase", family.ben_membership),
    ):
        wrong.append(await step_up_receipt(client, token, purpose, target))
    for receipt in wrong:
        sent = headers if receipt is None else {**headers, "X-Operator-Step-Up": receipt}
        response = await client.post(path, headers=sent)
        assert (response.status_code, response.json()["detail"]) == (
            403,
            "operator_step_up_required",
        )
    assert (await _get(Membership, family.ben_membership)).role == Role.member
    assert await _role_changes() == []

    # One confirmation makes one owner.
    confirmed = await with_step_up(client, headers, "destructive", family.ben_membership)
    assert (await client.post(path, headers=confirmed)).status_code == 200
    await _update(Membership, family.ben_membership, role=Role.member)
    assert (await client.post(path, headers=confirmed)).status_code == 403


@pytest.mark.parametrize("role", [AdminRole.support, AdminRole.admin])
async def test_super_admin_only(client, role):
    family = await _ownerless(client)
    _, headers = await _operator(client, role)
    path = _path(family.id, family.ben_membership)
    assert (await client.post(path, headers=headers)).status_code == 403
    assert (await client.get("/admin/ownerless-families", headers=headers)).status_code == 403
    for sent in (_auth(family.anna_token), {}):
        assert (await client.post(path, headers=sent)).status_code == 401
        assert (await client.get("/admin/ownerless-families", headers=sent)).status_code == 401


async def test_operator_demoted_after_the_role_check_is_refused(client, monkeypatch):
    family = await _ownerless(client)
    admin_id, headers = await _operator(client)
    confirmed = await with_step_up(client, headers, "destructive", family.ben_membership)
    original = family_owner.acquire_family_crypto_lock

    async def demote_first(session, family_id, **kwargs):
        (await session.get(AdminUser, admin_id)).role = AdminRole.admin
        await session.flush()
        return await original(session, family_id, **kwargs)

    monkeypatch.setattr(family_owner, "acquire_family_crypto_lock", demote_first)
    response = await client.post(_path(family.id, family.ben_membership), headers=confirmed)
    assert response.status_code == 403
    assert (await _get(Membership, family.ben_membership)).role == Role.member


@pytest.mark.security_foundation
async def test_budget_denies_before_effects(client):
    from tests.test_admin_step_up import _with_store
    from tests.test_cost_admission import ScriptClient

    family = await _ownerless(client)
    _, headers = await _operator(client)
    confirmed = await with_step_up(client, headers, "destructive", family.ben_membership)
    path = _path(family.id, family.ben_membership)

    async def assign():
        return await client.post(path, headers=confirmed)

    async def read():
        return await client.get("/admin/ownerless-families", headers=headers)

    for store, status in ((ScriptClient(result=0), 429), (None, 503)):
        assert (await _with_store(store, assign)).status_code == status
        assert (await _with_store(store, read)).status_code == status
    assert (await _get(Membership, family.ben_membership)).role == Role.member
    assert (await assign()).status_code == 200


async def test_in_a_zero_knowledge_family_only_a_member_who_can_open_it(client):
    """Ownership must not become a way to open records the member couldn't open before."""
    anna = await register(client, email=ANNA, password="Correct-Horse-Battery-77!")
    ben = await register(client, email=BEN, password="Correct-Horse-Battery-78!")
    family_id = uuid.UUID(str(anna["family_id"]))
    ben_id = uuid.UUID(str(ben["user_id"]))
    async with appdb.SessionLocal() as session:
        own = await session.scalar(select(Membership).where(Membership.family_id == family_id))
        own.role = Role.admin
        key = await session.scalar(
            select(FamilyMemberKey).where(FamilyMemberKey.family_id == family_id)
        )
        epoch, wrapped = key.key_epoch, key.wrapped_vk
        await session.commit()
    membership_id = await _join(family_id, ben_id)
    _, headers = await _operator(client)

    async def refused():
        response = await _assign(client, headers, family_id, membership_id)
        assert response.status_code == 409, response.text
        assert response.json()["detail"]["code"] == "member_has_no_key"

    await refused()
    await _share_key(family_id, ben_id)
    # A copy sealed to the key pair a password reset replaced opens nothing.
    dead = {"family_id": str(family_id), "key_epoch": epoch, "digest": wrap_digest(wrapped)}
    await _update(User, ben_id, rekeyed_family_wraps=[dead])
    await refused()
    await _update(User, ben_id, rekeyed_family_wraps=None)
    assert (await _assign(client, headers, family_id, membership_id)).status_code == 200


async def test_no_mail_for_a_refusal_or_to_logins_that_left(client, mail, monkeypatch):
    monkeypatch.setattr(family_owner, "email_delivery_configured", lambda: True)
    family = await _ownerless(client)
    _, headers = await _operator(client)
    await _update(User, family.anna, is_active=False)

    def notices(email):
        return [m for m in mail.to(email) if "new owner" in m["subject"]]

    await _assign(client, headers, family.id, family.anna_membership)
    await asyncio.sleep(0.05)
    assert not notices(ANNA) and not notices(BEN)
    assert (await _assign(client, headers, family.id, family.ben_membership)).status_code == 200
    await asyncio.sleep(0.05)
    assert not notices(ANNA)
    assert len(notices(BEN)) == 1


async def _cli(family_id, user_id=None) -> None:
    await selfhost_cli.assign_owner(
        argparse.Namespace(family=str(family_id), user=str(user_id) if user_id else None)
    )


async def test_cli_lists_then_assigns(client, capsys):
    family = await _ownerless(client)
    await _update(User, family.anna, is_active=False)
    await _cli(family.id)
    listed = capsys.readouterr()
    lines = {line.split("\t")[1]: line for line in listed.out.splitlines()}
    assert lines[ANNA].startswith(f"{family.anna}\t{ANNA}\tadmin\tcan't be the owner")
    assert lines[BEN] == f"{family.ben}\t{BEN}\tmember\t"
    assert "has not sent yet" in listed.err
    assert (await _get(Membership, family.ben_membership)).role == Role.member

    await _cli(family.id, family.ben)
    captured = capsys.readouterr()
    assert captured.out == f"{family.ben} is now the owner of family {family.id}.\n"
    assert "tell its members yourself" in captured.err
    assert (await _get(Membership, family.ben_membership)).role == Role.owner
    [row] = await _role_changes()
    assert (row.actor_type, row.actor_id) == (ActorType.admin, "cli")
    assert row.reason == "owner assigned by operator"


async def test_cli_refusals_change_nothing(client):
    family = await _ownerless(client)
    refusals = family_owner.REFUSALS
    for family_id, user_id, message in (
        ("not-an-id", None, "must be ids"),
        (uuid.uuid4(), None, refusals["family_not_found"]),
        (family.id, uuid.uuid4(), refusals["membership_not_found"]),
        (family.ben_family, None, refusals["family_has_owner"]),
        (family.ben_family, family.ben, refusals["family_has_owner"]),
    ):
        with pytest.raises(selfhost_cli.SelfHostCliError) as refused:
            await _cli(family_id, user_id)
        assert message in str(refused.value)
    assert await _role_changes() == []


async def test_cli_points_a_family_without_logins_to_claim_link(client):
    family = await _ownerless(client)
    async with appdb.SessionLocal() as session:
        for membership_id in (family.anna_membership, family.ben_membership):
            await session.delete(await session.get(Membership, membership_id))
        await session.commit()
    with pytest.raises(selfhost_cli.SelfHostCliError, match="claim-link"):
        await _cli(family.id)
