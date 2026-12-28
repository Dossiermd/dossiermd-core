"""Privileged invitation links grant read access until an owner approves."""

import asyncio
import datetime
import uuid

import pytest
from sqlalchemy import select

import app.db as db
from app.models.audit import AuditAction, AuditLog
from app.models.family import Membership, Role
from app.models.user import User
from tests.account_acceptance import valid_acceptance
from tests.capability_client import invite_preview, verify_email_link
from tests.invitation_helpers import complete_invite_accept, complete_invite_signup
from tests.test_auth_flow import _auth, _register


async def _verified(uid):
    async with db.SessionLocal() as session:
        user = await session.get(User, uuid.UUID(uid))
        user.email_verified_at = datetime.datetime.now(datetime.UTC)
        await session.commit()


async def _add_co_member(client, owner, fid, email, role, member_id=None, *, mail):
    body = {"email": email, "role": role}
    if member_id is not None:
        body["member_id"] = member_id
    invitation = await client.post(f"/units/{fid}/invitations", json=body, headers=_auth(owner))
    assert invitation.status_code == 201, invitation.text
    lookup = (await invite_preview(client, invitation.json()["token"])).json()
    assert lookup["role"] == role
    assert lookup["family_id"] == fid
    joined = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-accept",
        body={
            "acceptance": valid_acceptance(),
            "token": invitation.json()["token"],
            "password": "correct horse battery staple",
            "display_name": "Invitee",
            "country": "GB",
        },
    )
    assert joined.status_code == 201, joined.text
    # A spent invitation no longer opens: the uniform refusal reveals no family.
    spent_lookup = (await invite_preview(client, invitation.json()["token"])).json()
    assert spent_lookup == {"detail": {"code": "capability_unavailable"}}
    return joined.json()["access_token"]


async def _pending(client, role, *, mail):
    owner = (await _register(client, "pending-owner@example.com"))["access_token"]
    fid = (await client.get("/me", headers=_auth(owner))).json()["units"][0]["id"]
    invitee = await _add_co_member(
        client, owner, fid, "pending-invitee@example.com", role, mail=mail
    )
    me = (await client.get("/me", headers=_auth(invitee))).json()
    # These elevation/succession cases include historical unverified pending logins.
    # The fixture's inbox ceremony is real; explicitly revoke verification for this state.
    async with db.SessionLocal() as session:
        user = await session.get(User, uuid.UUID(me["id"]))
        user.email_verified_at = None
        await session.commit()
    return owner, fid, invitee, me


@pytest.mark.parametrize("role", ["owner", "admin"])
async def test_privileged_signup_is_read_only_until_owner_confirms(
    client, role, monkeypatch, *, mail
):
    owner, fid, invitee, me = await _pending(client, role, mail=mail)
    from app.api import units as unit_api

    events = []
    profile_events = []

    async def publish(redis, target_id, resource):
        events.append((str(target_id), resource))

    async def publish_profile(redis, user_id, resource):
        profile_events.append((str(user_id), resource))

    monkeypatch.setattr(unit_api, "publish_change", publish)
    monkeypatch.setattr(unit_api, "publish_user_change", publish_profile)
    assert me["units"][0]["role"] == "viewer"
    assert me["units"][0]["pending_role"] == role
    uid = me["id"]
    async with db.SessionLocal() as session:
        user = await session.get(User, uuid.UUID(uid))
        assert user.email_verified_at is None
    roster = (await client.get(f"/families/{fid}/memberships", headers=_auth(owner))).json()
    assert next(m for m in roster if m["user_id"] == uid)["pending_role"] == role
    units = (await client.get("/units", headers=_auth(invitee))).json()
    assert units[0]["pending_role"] == role
    member = (await client.get(f"/families/{fid}/members", headers=_auth(owner))).json()[0]
    for method, path, body in [
        ("post", f"/units/{fid}/invitations", {"email": "other@example.com"}),
        ("patch", f"/units/{fid}", {"name": "Changed"}),
        ("delete", f"/families/{fid}/members/{member['id']}", None),
        ("patch", f"/families/{fid}/memberships/{uid}", {"role": "admin"}),
        ("post", f"/families/{fid}/members", {"display_name": "Other"}),
    ]:
        response = await client.request(method, path, json=body, headers=_auth(invitee))
        assert response.status_code == 403, response.text
    confirmed = await client.post(
        f"/families/{fid}/memberships/{uid}/confirm-role", headers=_auth(owner)
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["role"] == role
    assert confirmed.json()["pending_role"] is None
    assert events == [(fid, "memberships")]
    assert profile_events == [(uid, "profile")]
    async with db.SessionLocal() as session:
        audit = (
            await session.execute(
                select(AuditLog).where(
                    AuditLog.action == AuditAction.membership_role_change,
                    AuditLog.resource == uid,
                )
            )
        ).scalar_one()
        assert audit.reason == "Action recorded."
    assert (await client.get("/me", headers=_auth(invitee))).json()["units"][0]["role"] == role
    assert (
        await client.patch(f"/units/{fid}", json={"name": "Approved"}, headers=_auth(invitee))
    ).status_code == 200
    assert (
        await client.post(f"/families/{fid}/memberships/{uid}/confirm-role", headers=_auth(owner))
    ).status_code == 409
    assert events == [(fid, "memberships")]
    assert profile_events == [(uid, "profile")]


@pytest.mark.parametrize("action", ["confirm-role", "decline-role"])
async def test_only_owner_resolves_pending_role_and_admin_cannot_bypass(client, action, *, mail):
    owner, fid, invitee, me = await _pending(client, "admin", mail=mail)
    admin = await _add_co_member(
        client, owner, fid, "existing-admin@example.com", "member", mail=mail
    )
    admin_uid = (await client.get("/me", headers=_auth(admin))).json()["id"]
    assert (
        await client.patch(
            f"/families/{fid}/memberships/{admin_uid}", json={"role": "admin"}, headers=_auth(owner)
        )
    ).status_code == 200
    path = f"/families/{fid}/memberships/{me['id']}"
    refused = await client.post(f"{path}/{action}", headers=_auth(admin))
    assert refused.status_code == 403
    assert refused.json()["detail"] == "only an owner can confirm or decline this role"
    assert (
        await client.patch(path, json={"role": "admin"}, headers=_auth(admin))
    ).status_code == 409
    assert (
        await client.patch(path, json={"role": "member"}, headers=_auth(owner))
    ).status_code == 409
    assert (await client.post(f"{path}/{action}", headers=_auth(invitee))).status_code == 403


@pytest.mark.parametrize("role", ["owner", "admin"])
async def test_decline_keeps_viewer_and_publishes_and_audits(client, monkeypatch, role, *, mail):
    owner, fid, invitee, me = await _pending(client, role, mail=mail)
    from app.api import units

    events = []
    profile_events = []

    async def publish(redis, family_id, resource):
        events.append((str(family_id), resource))

    async def publish_profile(redis, user_id, resource):
        profile_events.append((str(user_id), resource))

    monkeypatch.setattr(units, "publish_change", publish)
    monkeypatch.setattr(units, "publish_user_change", publish_profile)
    path = f"/families/{fid}/memberships/{me['id']}/decline-role"
    response = await client.post(path, headers=_auth(owner))
    assert response.status_code == 200, response.text
    assert response.json()["role"] == "viewer"
    assert response.json()["pending_role"] is None
    assert events == [(fid, "memberships")]
    assert profile_events == [(me["id"], "profile")]
    assert (await client.get("/me", headers=_auth(invitee))).json()["units"][0][
        "pending_role"
    ] is None
    assert (await client.post(path, headers=_auth(owner))).status_code == 409
    assert events == [(fid, "memberships")]
    assert profile_events == [(me["id"], "profile")]
    async with db.SessionLocal() as session:
        audits = (
            (
                await session.execute(
                    select(AuditLog).where(AuditLog.action == AuditAction.membership_role_change)
                )
            )
            .scalars()
            .all()
        )
    assert any(a.resource == me["id"] and a.reason == "Action recorded." for a in audits)


@pytest.mark.parametrize("role", ["owner", "admin"])
async def test_claimed_person_keeps_history_with_pending_privileges(client, role, *, mail):
    owner = (await _register(client, "claim-pending-owner@example.com"))["access_token"]
    fid = (await client.get("/me", headers=_auth(owner))).json()["units"][0]["id"]
    person = await client.post(
        f"/families/{fid}/members",
        json={"display_name": "Invited person"},
        headers=_auth(owner),
    )
    assert person.status_code == 201, person.text
    member_id = person.json()["id"]
    record = await client.post(
        f"/families/{fid}/records",
        json={"member_id": member_id, "record_type": "condition", "title": "Existing history"},
        headers=_auth(owner),
    )
    assert record.status_code == 201, record.text
    invitee = await _add_co_member(
        client,
        owner,
        fid,
        "claim-pending-invitee@example.com",
        role,
        member_id=member_id,
        mail=mail,
    )
    me = (await client.get("/me", headers=_auth(invitee))).json()
    assert me["units"][0]["role"] == "viewer"
    assert me["units"][0]["pending_role"] == role
    members = (await client.get(f"/families/{fid}/members", headers=_auth(invitee))).json()
    assert next(m for m in members if m["id"] == member_id)["user_id"] == me["id"]
    records = (
        await client.get(
            f"/families/{fid}/records", params={"member_id": member_id}, headers=_auth(invitee)
        )
    ).json()
    assert any(r["id"] == record.json()["id"] for r in records)
    blocked = await client.post(
        f"/families/{fid}/records",
        json={"member_id": member_id, "record_type": "condition", "title": "Blocked write"},
        headers=_auth(invitee),
    )
    assert blocked.status_code == 403, blocked.text
    confirmed = await client.post(
        f"/families/{fid}/memberships/{me['id']}/confirm-role", headers=_auth(owner)
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["role"] == role
    assert confirmed.json()["pending_role"] is None


@pytest.mark.parametrize("role", ["member", "viewer"])
async def test_ordinary_invites_have_no_pending_elevation(client, role, *, mail):
    _, _, _, me = await _pending(client, role, mail=mail)
    assert me["units"][0]["role"] == role
    assert me["units"][0]["pending_role"] is None


@pytest.mark.parametrize("role", ["owner", "admin"])
async def test_existing_account_accept_uses_actual_role(client, role, *, mail):
    owner = (await _register(client, "accept-owner@example.com"))["access_token"]
    invitee = (await _register(client, "accept-existing@example.com"))["access_token"]
    me = (await client.get("/me", headers=_auth(invitee))).json()
    # Model a verified login without a household; an existing login cannot join a second one.
    async with db.SessionLocal() as session:
        membership = (
            await session.execute(
                select(Membership).where(Membership.user_id == uuid.UUID(me["id"]))
            )
        ).scalar_one()
        await session.delete(membership)
        await session.commit()
    fid = (await client.get("/me", headers=_auth(owner))).json()["units"][0]["id"]
    invitation = await client.post(
        f"/units/{fid}/invitations", json={"email": me["email"], "role": role}, headers=_auth(owner)
    )
    accepted = await complete_invite_accept(
        client, mail, body={"token": invitation.json()["token"]}, headers=_auth(invitee)
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["role"] == "viewer"
    assert accepted.json()["pending_role"] == role


@pytest.mark.parametrize("action", ["confirm-role", "decline-role"])
async def test_no_pending_role_and_other_family_membership_are_refused(client, action, *, mail):
    owner, fid, _, me = await _pending(client, "member", mail=mail)
    path = f"/families/{fid}/memberships"
    assert (
        await client.post(f"{path}/{me['id']}/{action}", headers=_auth(owner))
    ).status_code == 409
    outsider = (await _register(client, "outside-pending@example.com"))["access_token"]
    outsider_uid = (await client.get("/me", headers=_auth(outsider))).json()["id"]
    assert (
        await client.post(f"{path}/{outsider_uid}/{action}", headers=_auth(owner))
    ).status_code == 404


@pytest.mark.parametrize("departure", ["leave", "close"])
async def test_owner_handoff_consumes_pending_elevation(client, departure, *, mail):
    owner, fid, invitee, me = await _pending(client, "admin", mail=mail)
    if departure == "leave":
        path = f"/families/{fid}/leave"
        body = {
            "password": "correct horse battery staple",
            "stays": "everything",
            "new_owner_user_id": me["id"],
        }
    else:
        path = "/auth/close-account"
        body = {
            "confirm": True,
            "password": "correct horse battery staple",
            "shared_families": [
                {"family_id": fid, "stays": "everything", "new_owner_user_id": me["id"]}
            ],
        }
    response = await client.post(path, json=body, headers=_auth(owner))
    assert response.status_code == 202, response.text
    unit = (await client.get("/me", headers=_auth(invitee))).json()["units"][0]
    assert unit["role"] == "owner"
    assert unit["pending_role"] is None
    confirmed = await client.post(
        f"/families/{fid}/memberships/{me['id']}/confirm-role", headers=_auth(invitee)
    )
    assert confirmed.status_code == 409, confirmed.text
    assert (await client.get("/me", headers=_auth(invitee))).json()["units"][0]["role"] == "owner"


@pytest.mark.pg
async def test_concurrent_confirmations_consume_pending_role_once(pg_client, *, mail):
    import asyncio

    tag = uuid.uuid4().hex
    owner = (await _register(pg_client, f"pg-owner-{tag}@example.com"))["access_token"]
    fid = (await pg_client.get("/me", headers=_auth(owner))).json()["units"][0]["id"]
    invitee = await _add_co_member(
        pg_client, owner, fid, f"pg-invitee-{tag}@example.com", "admin", mail=mail
    )
    me = (await pg_client.get("/me", headers=_auth(invitee))).json()
    assert me["units"][0]["role"] == "viewer"
    path = f"/families/{fid}/memberships/{me['id']}/confirm-role"
    responses = await asyncio.gather(
        pg_client.post(path, headers=_auth(owner)),
        pg_client.post(path, headers=_auth(owner)),
    )
    assert sorted(response.status_code for response in responses) == [200, 409]
    unit = (await pg_client.get("/me", headers=_auth(invitee))).json()["units"][0]
    assert unit["role"] == "admin"
    assert unit["pending_role"] is None
    async with db.SessionLocal() as session:
        audits = (
            (
                await session.execute(
                    select(AuditLog).where(
                        AuditLog.action == AuditAction.membership_role_change,
                        AuditLog.resource == me["id"],
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(audits) == 1


@pytest.mark.parametrize(
    "verified,enabled,expected",
    [(False, True, "unverified"), (True, True, "verified"), (False, False, "unchecked")],
)
async def test_confirmation_requires_trusted_email(
    client, monkeypatch, verified, enabled, expected, *, mail
):
    from app.config import get_settings

    owner, fid, _, me = await _pending(client, "admin", mail=mail)
    if verified:
        await _verified(me["id"])
    monkeypatch.setattr(get_settings(), "email_verification", enabled)
    roster = (await client.get(f"/families/{fid}/memberships", headers=_auth(owner))).json()
    assert next(m for m in roster if m["user_id"] == me["id"])["email_status"] == expected
    response = await client.post(
        f"/families/{fid}/memberships/{me['id']}/confirm-role", headers=_auth(owner)
    )
    if expected == "unverified":
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == {
            "code": "email_unverified",
            "message": "They need to verify their email address before you can confirm this role.",
        }
        declined = await client.post(
            f"/families/{fid}/memberships/{me['id']}/decline-role", headers=_auth(owner)
        )
        assert declined.status_code == 200, declined.text
        assert declined.json()["role"] == "viewer"
        assert declined.json()["email_status"] == expected
    else:
        assert response.status_code == 200, response.text
        assert response.json()["role"] == "admin"
        assert response.json()["email_status"] == expected


@pytest.mark.parametrize("departure", ["leave", "close", "cli"])
@pytest.mark.parametrize("verified", [False, True])
async def test_explicit_pending_successor_requires_trusted_email(
    client, monkeypatch, departure, verified, *, mail
):
    from app.config import get_settings
    from app.services.erasure.cut import SharedChoiceError, cut_person

    owner, fid, invitee, me = await _pending(client, "owner", mail=mail)
    if verified:
        await _verified(me["id"])
    monkeypatch.setattr(get_settings(), "email_verification", True)
    owner_uid = uuid.UUID((await client.get("/me", headers=_auth(owner))).json()["id"])
    if departure == "cli":
        async with db.SessionLocal() as session:
            kwargs = dict(
                user_id=owner_uid,
                stays="nothing",
                new_owner_user_id=uuid.UUID(me["id"]),
                via="operator",
                actor_id="operator",
            )
            if verified:
                await cut_person(session, uuid.UUID(fid), **kwargs)
                await session.commit()
            else:
                with pytest.raises(SharedChoiceError, match="successor_unverified"):
                    await cut_person(session, uuid.UUID(fid), **kwargs)
    else:
        path = f"/families/{fid}/leave" if departure == "leave" else "/auth/close-account"
        choice = {"stays": "everything", "new_owner_user_id": me["id"]}
        body = (
            {"password": "correct horse battery staple", **choice}
            if departure == "leave"
            else {
                "confirm": True,
                "password": "correct horse battery staple",
                "shared_families": [{"family_id": fid, **choice}],
            }
        )
        response = await client.post(path, json=body, headers=_auth(owner))
        assert response.status_code == (202 if verified else 422), response.text
        if not verified:
            assert response.json()["detail"] == (
                "That person needs to verify their email address before they can become an owner."
            )
    unit = (await client.get("/me", headers=_auth(invitee))).json()["units"][0]
    assert unit["role"] == ("owner" if verified else "viewer")
    assert unit["pending_role"] == (None if verified else "owner")
    if verified and departure == "leave":
        async with db.SessionLocal() as session:
            audit = await session.scalar(
                select(AuditLog).where(AuditLog.action == AuditAction.family_leave)
            )
            assert audit.reason == "Action recorded."


async def test_nonmember_successor_keeps_existing_refusal(client, *, mail):
    owner, fid, _, _ = await _pending(client, "owner", mail=mail)
    response = await client.post(
        f"/families/{fid}/leave",
        json={
            "password": "correct horse battery staple",
            "stays": "everything",
            "new_owner_user_id": str(uuid.uuid4()),
        },
        headers=_auth(owner),
    )
    assert response.status_code == 422, response.text
    assert response.json()["detail"] == "new owner must be another family membership"


@pytest.mark.parametrize("shape", ["operator", "legacy-close", "person-replay"])
async def test_automatic_handoffs_never_confirm_pending_invitee(client, shape, *, mail):
    from app.services.erasure.cut import cut_person
    from app.services.erasure.login import erase_login

    owner, fid, invitee, me = await _pending(client, "admin", mail=mail)
    owner_uid = uuid.UUID((await client.get("/me", headers=_auth(owner))).json()["id"])
    if shape == "legacy-close":
        response = await client.post(
            "/auth/close-account",
            json={"confirm": True, "password": "correct horse battery staple"},
            headers=_auth(owner),
        )
        assert response.status_code == 202, response.text
    else:
        async with db.SessionLocal() as session:
            if shape == "operator":
                await erase_login(
                    session, await session.get(User, owner_uid), via="operator", actor_id="operator"
                )
            else:
                await cut_person(
                    session,
                    uuid.UUID(fid),
                    user_id=owner_uid,
                    stays="everything",
                    new_owner_user_id=None,
                    via="reapply",
                    actor_id="reapply",
                )
            await session.commit()
    unit = (await client.get("/me", headers=_auth(invitee))).json()["units"][0]
    assert unit["role"] == "viewer"
    assert unit["pending_role"] == "admin"
    async with db.SessionLocal() as session:
        assert not list(
            await session.scalars(
                select(AuditLog).where(AuditLog.action == AuditAction.membership_role_change)
            )
        )
        assert not list(
            await session.scalars(
                select(Membership).where(
                    Membership.family_id == uuid.UUID(fid), Membership.role == Role.owner
                )
            )
        )
        if shape == "operator":
            audit = await session.scalar(
                select(AuditLog).where(AuditLog.action == AuditAction.admin_erasure)
            )
            assert fid in audit.evidence_ids
            assert audit.reason == "Action recorded."


@pytest.mark.parametrize(
    "verified,active,erasing,enabled,selectable",
    [
        (False, True, False, True, False),
        (True, True, False, True, True),
        (False, True, False, False, True),
        (True, False, False, True, False),
        (True, True, True, True, False),
    ],
)
async def test_pending_successor_preview_and_active_check(
    client, monkeypatch, verified, active, erasing, enabled, selectable, *, mail
):
    from app.config import get_settings
    from app.services.erasure.cut import has_active_successor, new_request

    owner, fid, _, me = await _pending(client, "admin", mail=mail)
    if verified:
        await _verified(me["id"])
    monkeypatch.setattr(get_settings(), "email_verification", enabled)
    owner_uid = uuid.UUID((await client.get("/me", headers=_auth(owner))).json()["id"])
    async with db.SessionLocal() as session:
        user = await session.get(User, uuid.UUID(me["id"]))
        user.is_active = active
        if erasing:
            await new_request(
                session, scope="login", via="operator", requested_by=None, target_user_id=user.id
            )
        await session.commit()
        memberships = list(
            await session.scalars(select(Membership).where(Membership.family_id == uuid.UUID(fid)))
        )
        assert await has_active_successor(session, memberships, owner_uid) == selectable
    shared = (await client.get("/auth/close-account/preview", headers=_auth(owner))).json()[
        "shared"
    ]
    if shared:
        assert shared[0]["is_last_owner"] == selectable
        assert shared[0]["candidates"] == (
            [{"user_id": me["id"], "display_name": me["display_name"], "pending_role": "admin"}]
            if selectable
            else []
        )
    else:
        assert erasing


async def test_user_change_publish_is_bounded(monkeypatch):
    from app import realtime

    class SilentRedis:
        async def publish(self, channel, payload):
            await asyncio.Event().wait()

    monkeypatch.setattr(realtime, "_PUBLISH_TIMEOUT_S", 0.01)
    await asyncio.wait_for(
        realtime.publish_user_change(SilentRedis(), uuid.uuid4(), "profile"), timeout=0.2
    )


@pytest.mark.parametrize("departure", ["leave", "close-choice"])
@pytest.mark.parametrize("verified", [False, True])
async def test_pending_successor_requires_an_explicit_pick_only_when_selectable(
    client, monkeypatch, departure, verified, *, mail
):
    from app.config import get_settings

    owner, fid, invitee, me = await _pending(client, "admin", mail=mail)
    if verified:
        await _verified(me["id"])
    monkeypatch.setattr(get_settings(), "email_verification", True)
    if departure == "leave":
        path, body = (
            f"/families/{fid}/leave",
            {"stays": "everything", "password": "correct horse battery staple"},
        )
    else:
        path, body = (
            "/auth/close-account",
            {
                "confirm": True,
                "password": "correct horse battery staple",
                "shared_families": [{"family_id": fid, "stays": "everything"}],
            },
        )
    preview = (await client.get("/auth/close-account/preview", headers=_auth(owner))).json()
    family = preview["shared"][0]
    assert (family["is_last_owner"], family["left_without_owner"]) == (verified, not verified)
    response = await client.post(path, json=body, headers=_auth(owner))
    assert response.status_code == (422 if verified else 409), response.text
    assert response.json()["detail"] == ("new_owner_required" if verified else "no_owner_left")
    # Nothing changed, and accepting an ownerless family never waives a possible successor.
    assert (await client.get("/me", headers=_auth(owner))).json()["units"][0]["role"] == "owner"
    target = body if departure == "leave" else body["shared_families"][0]
    target["accept_no_owner"] = True
    response = await client.post(path, json=body, headers=_auth(owner))
    assert response.status_code == (422 if verified else 202), response.text
    unit = (await client.get("/me", headers=_auth(invitee))).json()["units"][0]
    assert unit["role"] == "viewer" and unit["pending_role"] == "admin"


async def test_closing_without_naming_the_family_is_refused_when_it_would_have_no_owner(
    client, monkeypatch, *, mail
):
    from app.config import get_settings

    owner, _fid, _invitee, _me = await _pending(client, "admin", mail=mail)
    monkeypatch.setattr(get_settings(), "email_verification", True)
    refused = await client.post(
        "/auth/close-account",
        json={"confirm": True, "password": "correct horse battery staple"},
        headers=_auth(owner),
    )
    assert refused.status_code == 409 and refused.json()["detail"] == "no_owner_left"
    assert (await client.get("/me", headers=_auth(owner))).status_code == 200


async def test_automatic_promotion_prefers_confirmed_inactive_member_over_active_pending_invitee(
    client, *, mail
):
    from app.services.erasure.login import erase_login

    owner, fid, _, me = await _pending(client, "owner", mail=mail)
    ordinary = await _add_co_member(
        client, owner, fid, "confirmed-survivor@example.com", "member", mail=mail
    )
    ordinary_uid = uuid.UUID((await client.get("/me", headers=_auth(ordinary))).json()["id"])
    owner_uid = uuid.UUID((await client.get("/me", headers=_auth(owner))).json()["id"])
    async with db.SessionLocal() as session:
        (await session.get(User, ordinary_uid)).is_active = False
        # Setup must commit before the retryable family-set discovery can restart.
        await session.commit()
        await erase_login(
            session, await session.get(User, owner_uid), via="operator", actor_id="operator"
        )
        await session.commit()
        promoted = await session.scalar(
            select(Membership).where(Membership.user_id == ordinary_uid)
        )
        pending = await session.scalar(
            select(Membership).where(Membership.user_id == uuid.UUID(me["id"]))
        )
        assert promoted.role == Role.owner
        assert pending.role == Role.viewer and pending.pending_role == Role.owner
        audits = list(
            await session.scalars(
                select(AuditLog).where(AuditLog.action == AuditAction.membership_role_change)
            )
        )
        assert len(audits) == 1 and audits[0].resource == str(ordinary_uid)


@pytest.mark.parametrize("take_copy", [False, True])
@pytest.mark.parametrize("stays", ["everything", "placeholder", "nothing"])
async def test_ownerless_leave_reports_family_without_confirming_pending_invitee(
    client, monkeypatch, take_copy, stays, *, mail
):
    from app.config import get_settings

    owner, fid, invitee, _ = await _pending(client, "admin", mail=mail)
    monkeypatch.setattr(get_settings(), "email_verification", True)
    response = await client.post(
        f"/families/{fid}/leave",
        headers=_auth(owner),
        json={
            "password": "correct horse battery staple",
            "stays": stays,
            "take_copy": take_copy,
            "accept_no_owner": True,
        },
    )
    assert response.status_code == 202, response.text
    assert bool(response.json()["copy_family_id"]) == take_copy
    assert bool(response.json()["recovery_code"]) == take_copy
    unit = (await client.get("/me", headers=_auth(invitee))).json()["units"][0]
    assert unit["role"] == "viewer" and unit["pending_role"] == "admin"
    async with db.SessionLocal() as session:
        audit = await session.scalar(
            select(AuditLog).where(AuditLog.action == AuditAction.family_leave)
        )
        assert fid in audit.evidence_ids
        assert audit.reason == "Action recorded."
        assert not list(
            await session.scalars(
                select(Membership).where(
                    Membership.family_id == uuid.UUID(fid), Membership.role == Role.owner
                )
            )
        )
        assert not list(
            await session.scalars(
                select(AuditLog).where(AuditLog.action == AuditAction.membership_role_change)
            )
        )


async def test_cli_unverified_pending_successor_has_specific_refusal(
    client, monkeypatch, capsys, *, mail
):
    from app import cli
    from app.config import get_settings

    owner, fid, _, me = await _pending(client, "admin", mail=mail)
    monkeypatch.setattr(get_settings(), "email_verification", True)
    monkeypatch.setattr(cli, "SessionLocal", db.SessionLocal)
    owner_uid = (await client.get("/me", headers=_auth(owner))).json()["id"]
    people = (await client.get(f"/families/{fid}/members", headers=_auth(owner))).json()
    subject = next(p for p in people if p["user_id"] == owner_uid)
    capsys.readouterr()
    with pytest.raises(SystemExit) as error:
        await cli._erase(
            cli.build_parser().parse_args(
                [
                    "erase",
                    "--scope",
                    "person",
                    "--member",
                    subject["id"],
                    "--new-owner",
                    me["id"],
                    "--reason",
                    "case-24",
                ]
            )
        )
    assert error.value.code == 2
    assert capsys.readouterr().err == (
        "error: That person needs to verify their email address before they can become an owner.\n"
    )
    async with db.SessionLocal() as session:
        pending = await session.scalar(
            select(Membership).where(Membership.user_id == uuid.UUID(me["id"]))
        )
        assert pending.role == Role.viewer and pending.pending_role == Role.admin


@pytest.mark.parametrize("confirmation", ["code", "link"])
@pytest.mark.parametrize("verification_enabled", [False, True])
async def test_email_change_clears_all_pending_elevations(
    client, mail, monkeypatch, confirmation, verification_enabled
):
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.api import auth, auth_email
    from app.config import get_settings
    from app.models.family import Family
    from app.services.erasure.cut import successor_is_selectable

    owner, fid, invitee, me = await _pending(client, "admin", mail=mail)
    uid = uuid.UUID(me["id"])
    async with db.SessionLocal() as session:
        other_family = Family(name="Another pending family")
        session.add(other_family)
        await session.flush()
        session.add(
            Membership(
                family_id=other_family.id, user_id=uid, role=Role.viewer, pending_role=Role.owner
            )
        )
        await session.commit()
        family_ids = {uuid.UUID(fid), other_family.id}
    monkeypatch.setattr(get_settings(), "email_verification", verification_enabled)
    events = []
    sequence = []
    commit = AsyncSession.commit

    async def record_commit(session):
        await commit(session)
        sequence.append("commit")

    monkeypatch.setattr(AsyncSession, "commit", record_commit)

    async def publish(redis, family_id, resource):
        sequence.append("memberships")
        events.append((family_id, resource))

    monkeypatch.setattr(auth_email, "publish_change", publish, raising=False)
    monkeypatch.setattr(auth, "publish_change", publish)
    started = await client.post(
        "/auth/change-email",
        headers=_auth(invitee),
        json={
            "new_email": "changed-invitee@example.com",
            "current_password": "correct horse battery staple",
        },
    )
    assert started.status_code == (202 if verification_enabled else 204), started.text
    async with db.SessionLocal() as session:
        pending = list(await session.scalars(select(Membership).where(Membership.user_id == uid)))
        assert all((m.pending_role is not None) == verification_enabled for m in pending)
    if not verification_enabled:
        told = sequence.index("memberships")
        assert sequence[told - 1 : told + 2] == ["commit", "memberships", "memberships"]
        assert set(events) == {(family_id, "memberships") for family_id in family_ids}
        assert len(events) == len(family_ids)
        events.clear()
        # Turning verification on later must not restore the invitation's elevation.
        monkeypatch.setattr(get_settings(), "email_verification", True)
        login = await client.post(
            "/auth/login",
            json={
                "email": "changed-invitee@example.com",
                "password": "correct horse battery staple",
            },
        )
        assert login.status_code == 200, login.text
        invitee = login.json()["access_token"]
        started = await client.post("/auth/email/verify", headers=_auth(invitee))
        assert started.status_code == 202, started.text
    await mail.flush()
    if confirmation == "code":
        confirmed = await client.post(
            "/auth/email/confirm",
            headers=_auth(invitee),
            json={"code": mail.last_code("changed-invitee@example.com")},
        )
    else:
        confirmed = await verify_email_link(
            client, mail.last_link_token("changed-invitee@example.com")
        )
    assert confirmed.status_code in (200, 204), confirmed.text
    async with db.SessionLocal() as session:
        memberships = list(
            await session.scalars(select(Membership).where(Membership.user_id == uid))
        )
        user = await session.get(User, uid)
        assert user.email_verified_at is not None
        assert all(m.role == Role.viewer and m.pending_role is None for m in memberships)
        # The successor gate sees an ordinary viewer, not a trusted pending invitee.
        user.email_verified_at = None
        assert all(successor_is_selectable(m, user) for m in memberships)
        audits = list(
            await session.scalars(
                select(AuditLog).where(
                    AuditLog.action == AuditAction.membership_role_change,
                    AuditLog.resource == str(uid),
                )
            )
        )
        assert {a.family_id for a in audits} == family_ids
        assert all(a.reason == "Action recorded." for a in audits)
    assert set(events) == {(family_id, "memberships") for family_id in family_ids}
    assert len(events) == len(family_ids)
    response = await client.post(
        f"/families/{fid}/memberships/{uid}/confirm-role", headers=_auth(owner)
    )
    assert response.status_code == 409, response.text
    assert response.json()["detail"] == "no role is waiting for confirmation"


async def _set_verified(uid: str, verified: bool) -> None:
    async with db.SessionLocal() as session:
        user = await session.get(User, uuid.UUID(uid))
        user.email_verified_at = datetime.datetime.now(datetime.UTC) if verified else None
        await session.commit()


async def _admin_and_member(client, *, mail):
    owner = (await _register(client, "b01-owner@example.com"))["access_token"]
    fid = (await client.get("/me", headers=_auth(owner))).json()["units"][0]["id"]
    admin = await _add_co_member(client, owner, fid, "b01-admin@example.com", "member", mail=mail)
    admin_uid = (await client.get("/me", headers=_auth(admin))).json()["id"]
    promoted = await client.patch(
        f"/families/{fid}/memberships/{admin_uid}", json={"role": "admin"}, headers=_auth(owner)
    )
    assert promoted.status_code == 200, promoted.text
    target = await _add_co_member(client, owner, fid, "b01-target@example.com", "member", mail=mail)
    target_uid = (await client.get("/me", headers=_auth(target))).json()["id"]
    return owner, fid, admin, target, target_uid


async def test_admin_elevation_waits_for_an_owner_and_survives_a_decline(client, *, mail):
    """An admin asking to raise a member to admin only records a pending role; the
    member keeps their role until an owner confirms. (b): after an owner declines, the admin
    cannot override the decision with another PATCH — it is just a new request."""
    owner, fid, admin, target, uid = await _admin_and_member(client, mail=mail)
    path = f"/families/{fid}/memberships/{uid}"
    asked = await client.patch(path, json={"role": "admin"}, headers=_auth(admin))
    assert asked.status_code == 200, asked.text
    assert (asked.json()["role"], asked.json()["pending_role"]) == ("member", "admin")
    assert (await client.get("/me", headers=_auth(target))).json()["units"][0]["role"] == "member"
    declined = await client.post(f"{path}/decline-role", headers=_auth(owner))
    assert declined.status_code == 200, declined.text
    assert (declined.json()["role"], declined.json()["pending_role"]) == ("member", None)
    again = await client.patch(path, json={"role": "admin"}, headers=_auth(admin))
    assert again.status_code == 200, again.text
    assert (again.json()["role"], again.json()["pending_role"]) == ("member", "admin")
    assert (await client.get("/me", headers=_auth(target))).json()["units"][0]["role"] == "member"
    confirmed = await client.post(f"{path}/confirm-role", headers=_auth(owner))
    assert confirmed.status_code == 200, confirmed.text
    assert (confirmed.json()["role"], confirmed.json()["pending_role"]) == ("admin", None)
    # Lowering is still direct for an owner, and an admin may still manage plain roles.
    member_again = await client.patch(path, json={"role": "member"}, headers=_auth(owner))
    assert member_again.json()["role"] == "member"
    viewer = await client.patch(path, json={"role": "viewer"}, headers=_auth(admin))
    assert (viewer.json()["role"], viewer.json()["pending_role"]) == ("viewer", None)


@pytest.mark.parametrize("role", ["admin", "owner"])
async def test_owner_elevation_needs_a_verified_email(client, monkeypatch, role, *, mail):
    """An owner raising someone to admin/owner needs their address verified, the same
    rule as confirming a privileged invitation."""
    from app.config import get_settings

    owner, fid, _, target, uid = await _admin_and_member(client, mail=mail)
    monkeypatch.setattr(get_settings(), "email_verification", True)
    await _set_verified(uid, False)
    path = f"/families/{fid}/memberships/{uid}"
    refused = await client.patch(path, json={"role": role}, headers=_auth(owner))
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "email_unverified"
    assert (await client.get("/me", headers=_auth(target))).json()["units"][0]["role"] == "member"
    await _set_verified(uid, True)
    granted = await client.patch(path, json={"role": role}, headers=_auth(owner))
    assert granted.status_code == 200, granted.text
    assert (granted.json()["role"], granted.json()["pending_role"]) == (role, None)
