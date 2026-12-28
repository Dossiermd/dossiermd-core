"""Capabilities must stop when their creator loses authority in the family."""

from __future__ import annotations

import datetime
import uuid

import pytest
from sqlalchemy import select

from app import db
from app.models.erasure import ErasureRequest
from app.models.family import FamilyMember, Invitation, InvitationStatus, Membership, Role
from app.models.report import ProfileShareLink, ReportSchedule
from app.models.user import User
from app.services.feature_flags import POLICY_DENIED
from app.services.invitations import apply_acceptance, get_valid_invitation_by_hash
from app.services.report_schedule import send_due_report_schedules
from app.services.share_link import hash_token
from tests.account_acceptance import valid_acceptance
from tests.claim_helpers import authorize_claim
from tests.invitation_helpers import complete_invite_accept, complete_invite_signup
from tests.report_review_cases import (  # noqa: F401 — enforced_mode is a fixture
    enforced_mode,
    mint_report_link,
    reviewed_template,
)
from tests.test_viewer_permissions import _add_co_member, _auth, _ctx

pytestmark = pytest.mark.usefixtures("enforced_mode")


@pytest.mark.asyncio
@pytest.mark.parametrize("loss", ["remove", "demote", "inactive", "pending", "deleted"])
async def test_inviter_authority_is_required_on_both_accept_paths(client, loss, *, mail):
    owner, unit, _ = await _ctx(client, "invite-owner@example.com")
    admin = await _add_co_member(
        client, owner, unit, "invite-admin@example.com", "admin", mail=mail
    )
    invitee, _, _ = await _ctx(client, "invitee@example.com")
    uid = (await client.get("/me", headers=_auth(admin))).json()["id"]
    invite = await client.post(
        f"/units/{unit}/invitations",
        headers=_auth(admin),
        json={"email": "invitee@example.com", "role": "member"},
    )
    assert invite.status_code == 201, invite.text
    token = invite.json()["token"]
    signup_invite = await client.post(
        f"/units/{unit}/invitations",
        headers=_auth(admin),
        json={"email": "signup-invitee@example.com", "role": "member"},
    )
    assert signup_invite.status_code == 201, signup_invite.text
    if loss == "remove":
        assert (
            await client.delete(f"/families/{unit}/memberships/{uid}", headers=_auth(owner))
        ).status_code == 204
    elif loss == "demote":
        assert (
            await client.patch(
                f"/families/{unit}/memberships/{uid}", headers=_auth(owner), json={"role": "member"}
            )
        ).status_code == 200
    else:
        async with db.SessionLocal() as session:
            user = await session.get(User, uuid.UUID(uid))
            if loss == "inactive":
                user.is_active = False
            elif loss == "deleted":
                await session.delete(user)
            else:
                now = datetime.datetime.now(datetime.UTC)
                session.add(
                    ErasureRequest(
                        scope="login",
                        target_user_id=user.id,
                        requested_via="self",
                        accepted_at=now,
                        next_attempt_at=now,
                    )
                )
            await session.commit()
    # Both endpoints must fail before creating an account or joining another family.
    existing = await complete_invite_accept(
        client, mail, headers=_auth(invitee), body={"token": token}
    )
    signup = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-accept",
        body={
            "acceptance": valid_acceptance(),
            "token": signup_invite.json()["token"],
            "password": "correct horse battery staple",
            "display_name": "Invitee",
            "country": "GB",
        },
    )
    # The offer's live inviter check runs at open, so a lost inviter means the
    # link no longer opens — the same uniform capability refusal on both paths.
    assert existing.status_code == 404, existing.text
    assert existing.json() == {"detail": {"code": "capability_unavailable"}}
    assert signup.status_code == 404, signup.text
    assert signup.json()["detail"] == existing.json()["detail"]
    async with db.SessionLocal() as session:
        inv = await session.get(Invitation, uuid.UUID(invite.json()["id"]))
        if loss in ("remove", "demote"):
            assert inv.status == InvitationStatus.revoked
        assert (
            await session.scalar(select(User.id).where(User.email == "signup-invitee@example.com"))
            is None
        )
        invitee_id = await session.scalar(
            select(User.id).where(User.email == "invitee@example.com")
        )
        assert (
            await session.scalar(
                select(Membership.id).where(
                    Membership.user_id == invitee_id, Membership.family_id == uuid.UUID(unit)
                )
            )
            is None
        )


@pytest.mark.asyncio
async def test_owner_demotion_revokes_only_owner_invitations(client, *, mail):
    owner, unit, _ = await _ctx(client, "rank-invite-owner@example.com")
    coowner = await _add_co_member(
        client, owner, unit, "rank-invite-coowner@example.com", "owner", mail=mail
    )
    uid = (await client.get("/me", headers=_auth(coowner))).json()["id"]
    invites = []
    for role in ("owner", "member"):
        response = await client.post(
            f"/units/{unit}/invitations",
            headers=_auth(coowner),
            json={"email": f"new-{role}@example.com", "role": role},
        )
        assert response.status_code == 201, response.text
        invites.append(response.json())
    response = await client.patch(
        f"/families/{unit}/memberships/{uid}", headers=_auth(owner), json={"role": "admin"}
    )
    assert response.status_code == 200, response.text
    async with db.SessionLocal() as session:
        assert (
            await session.get(Invitation, uuid.UUID(invites[0]["id"]))
        ).status == InvitationStatus.revoked
        assert (
            await get_valid_invitation_by_hash(session, hash_token(invites[1]["token"]))
        ).status == InvitationStatus.pending


async def _schedule(client, *, mail):
    owner, unit, person = await _ctx(client, "schedule-owner@example.com")
    creator = await _add_co_member(
        client, owner, unit, "schedule-creator@example.com", "member", mail=mail
    )
    uid = (await client.get("/me", headers=_auth(creator))).json()["id"]
    template = await reviewed_template(
        client,
        unit,
        {"member_id": person, "name": "Summary", "sections": ["profile"]},
        _auth(creator),
    )
    assert template.status_code == 201, template.text
    response = await client.post(
        f"/families/{unit}/report-schedules",
        headers=_auth(creator),
        json={
            "template_id": template.json()["id"],
            "recipient_email": "gp@example.com",
            "cadence": "weekly",
            "shows_password": True,
        },
    )
    assert response.status_code == 201, response.text
    return owner, unit, person, uid, response.json()["id"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "loss",
    [
        "remove",
        "demote",
        "inactive",
        "pending",
        "deleted",
        "stale_membership",
        "pending_role",
        "person_erasure",
    ],
)
async def test_report_schedule_requires_surviving_creator_and_person(client, mail, loss):
    owner, unit, person, uid, sid = await _schedule(client, mail=mail)
    if loss == "remove":
        assert (
            await client.delete(f"/families/{unit}/memberships/{uid}", headers=_auth(owner))
        ).status_code == 204
    elif loss == "demote":
        assert (
            await client.patch(
                f"/families/{unit}/memberships/{uid}", headers=_auth(owner), json={"role": "viewer"}
            )
        ).status_code == 200
    async with db.SessionLocal() as session:
        sched = await session.get(ReportSchedule, uuid.UUID(sid))
        now = datetime.datetime.now(datetime.UTC)
        sched.next_run_at = now - datetime.timedelta(days=1)
        if loss in ("remove", "demote"):
            assert not sched.active
            assert sched.last_status == "Paused: the person who set this up no longer has access."
        elif loss == "person_erasure":
            (await session.get(FamilyMember, uuid.UUID(person))).erasure_requested_at = now
        elif loss == "inactive":
            (await session.get(User, uuid.UUID(uid))).is_active = False
        elif loss == "deleted":
            await session.delete(await session.get(User, uuid.UUID(uid)))
        elif loss == "pending":
            session.add(
                ErasureRequest(
                    scope="login",
                    target_user_id=uuid.UUID(uid),
                    requested_via="self",
                    accepted_at=now,
                    next_attempt_at=now,
                )
            )
        elif loss in ("stale_membership", "pending_role"):
            membership = await session.scalar(
                select(Membership).where(
                    Membership.user_id == uuid.UUID(uid), Membership.family_id == uuid.UUID(unit)
                )
            )
            if loss == "pending_role":
                membership.role = Role.viewer
                membership.pending_role = Role.admin
            else:
                await session.delete(membership)
        await session.commit()
    async with db.SessionLocal() as session:
        assert await send_due_report_schedules(session) == 0
        sched = await session.get(ReportSchedule, uuid.UUID(sid))
        assert not sched.active
        # A cut pauses with the access copy before dispatch; a loss first seen by the
        # dispatch policy check pauses as policy_denied (target policy), which every
        # client renders as the policy-denied message.
        assert sched.last_status == (
            "Paused: the person is being deleted."
            if loss == "person_erasure"
            else "Paused: the person who set this up no longer has access."
            if loss in ("remove", "demote")
            else POLICY_DENIED
        )
        assert await session.scalar(select(ProfileShareLink.id)) is None
        await session.commit()
    assert mail.to("gp@example.com") == []


@pytest.mark.asyncio
async def test_overview_lists_only_active_family_schedules_with_creator(client, *, mail):
    owner, unit, person, _, sid = await _schedule(client, mail=mail)
    link = await mint_report_link(client, unit, person, {"sections": ["profile"]}, _auth(owner))
    assert link.status_code == 201, link.text
    overview = await client.get(f"/families/{unit}/shares/overview", headers=_auth(owner))
    assert overview.status_code == 200, overview.text
    # Cached clients have a fixed item-kind map; schedules must remain additive.
    assert [(i["kind"], i["id"]) for i in overview.json()["items"]] == [
        ("report_link", link.json()["id"])
    ]
    row = overview.json()["report_schedules"][0]
    assert "kind" not in row
    assert row["id"] == sid and row["member_id"] == person
    assert row["created_by_name"] == "schedule-creator"
    assert row["title"] == "schedule-owner"
    assert row["cadence"] == "weekly" and row["recipient_email"] == "gp@example.com"
    outsider, other_unit, _ = await _ctx(client, "schedule-outsider@example.com")
    other_overview = await client.get(
        f"/families/{other_unit}/shares/overview", headers=_auth(outsider)
    )
    assert other_overview.json()["items"] == []
    assert other_overview.json()["report_schedules"] == []
    assert (
        await client.get(f"/families/{unit}/shares/overview", headers=_auth(outsider))
    ).status_code == 403
    assert (
        await client.patch(
            f"/families/{unit}/report-schedules/{sid}", headers=_auth(owner), json={"active": False}
        )
    ).status_code == 200
    paused_overview = await client.get(f"/families/{unit}/shares/overview", headers=_auth(owner))
    assert [(i["kind"], i["id"], i["status"]) for i in paused_overview.json()["items"]] == [
        ("report_link", link.json()["id"], "active")
    ]
    assert paused_overview.json()["report_schedules"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["join", "graduation"])
async def test_acceptance_rechecks_inviter_even_without_revocation_hook(client, kind, *, mail):
    from fastapi import HTTPException

    owner, unit, _ = await _ctx(client, "stale-owner@example.com")
    admin = await _add_co_member(client, owner, unit, "stale-admin@example.com", "admin", mail=mail)
    uid = (await client.get("/me", headers=_auth(admin))).json()["id"]
    if kind == "join":
        path = f"/units/{unit}/invitations"
        body = {"email": "stale-invitee@example.com", "role": "member"}
    else:
        person = await client.post(
            f"/families/{unit}/members",
            headers=_auth(admin),
            json={"display_name": "Graduate", "birth_year": 1990},
        )
        assert person.status_code == 201, person.text
        path = f"/families/{unit}/members/{person.json()['id']}/graduation-invite"
        body = {"email": "stale-invitee@example.com"}
    invite = await client.post(path, headers=_auth(admin), json=body)
    assert invite.status_code == 201, invite.text
    # A graduation link also carries the key the invited person's device opens their copy with.
    token = invite.json()["token"].partition("&gk=")[0]
    async with db.SessionLocal() as session:
        inv = await get_valid_invitation_by_hash(session, hash_token(token))
        membership = await session.scalar(
            select(Membership).where(
                Membership.user_id == uuid.UUID(uid), Membership.family_id == uuid.UUID(unit)
            )
        )
        membership.role = Role.member
        await session.flush()
        with pytest.raises(HTTPException) as error:
            await get_valid_invitation_by_hash(session, hash_token(token))
        assert error.value.status_code == 404
        if kind == "join":
            user = await session.get(User, uuid.UUID(uid))
            with pytest.raises(HTTPException) as error:
                await apply_acceptance(session, inv, user, tz=None)
            assert error.value.status_code == 404
        await session.commit()
    if kind == "graduation":
        response = await complete_invite_signup(
            client,
            mail,
            path="/auth/register-and-graduate",
            body={
                "acceptance": valid_acceptance(),
                "token": invite.json()["token"],
                "password": "correct horse battery staple",
                "display_name": "Graduate",
                "country": "GB",
            },
        )
        # The offer fails its live inviter check at open: the uniform capability refusal.
        assert response.status_code == 404, response.text
        assert response.json() == {"detail": {"code": "capability_unavailable"}}


@pytest.mark.asyncio
@pytest.mark.parametrize("departure", ["leave", "move-out", "close"])
async def test_departure_revokes_invites_and_schedules_at_cut(client, departure, *, mail):
    owner, unit, person, uid, sid = await _schedule(client, mail=mail)
    promoted = await client.patch(
        f"/families/{unit}/memberships/{uid}", headers=_auth(owner), json={"role": "admin"}
    )
    assert promoted.status_code == 200, promoted.text
    login = await client.post(
        "/auth/login",
        json={"email": "schedule-creator@example.com", "password": "correct horse battery staple"},
    )
    creator = login.json()["access_token"]
    invite = await client.post(
        f"/units/{unit}/invitations",
        headers=_auth(creator),
        json={"email": "departure-invitee@example.com", "role": "member"},
    )
    assert invite.status_code == 201, invite.text
    if departure == "close":
        response = await client.post(
            "/auth/close-account",
            headers=_auth(creator),
            json={"confirm": True, "password": "correct horse battery staple"},
        )
    else:
        made = await client.post(
            f"/families/{unit}/members", headers=_auth(owner), json={"display_name": "Creator"}
        )
        mid = made.json()["id"]
        grant = await authorize_claim(
            client, mail, creator, unit, mid, issuer=owner, adult_year=1990
        )
        claim = await client.post(
            f"/families/{unit}/members/{mid}/claim-self",
            headers=_auth(creator),
            json={"grant_token": grant["token"]},
        )
        assert claim.status_code == 200, claim.text
        if departure == "leave":
            response = await client.post(
                f"/families/{unit}/leave",
                headers=_auth(creator),
                json={
                    "password": "correct horse battery staple",
                    "stays": "everything",
                    "take_copy": False,
                },
            )
        else:
            response = await client.post(
                f"/families/{unit}/members/{mid}/move-out",
                headers=_auth(creator),
                json={"create_connection": False, "password": "correct horse battery staple"},
            )
    assert response.status_code == (200 if departure == "move-out" else 202), response.text
    async with db.SessionLocal() as session:
        assert (
            await session.get(Invitation, uuid.UUID(invite.json()["id"]))
        ).status == InvitationStatus.revoked
        sched = await session.get(ReportSchedule, uuid.UUID(sid))
        assert (
            not sched.active
            and sched.last_status == "Paused: the person who set this up no longer has access."
        )


@pytest.mark.asyncio
async def test_legacy_passwordless_schedule_remains_paused(client, mail):
    _, _, _, _, sid = await _schedule(client, mail=mail)
    now = datetime.datetime.now(datetime.UTC)
    async with db.SessionLocal() as session:
        sched = await session.get(ReportSchedule, uuid.UUID(sid))
        sched.password_hash = None
        sched.next_run_at = now - datetime.timedelta(days=1)
        await session.commit()
    async with db.SessionLocal() as session:
        assert await send_due_report_schedules(session, now=now) == 0
        sched = await session.get(ReportSchedule, uuid.UUID(sid))
        assert sched.active
        assert sched.last_status == "Set a password to resume sending this schedule."
        assert sched.next_run_at.replace(tzinfo=datetime.UTC) > now
        assert await session.scalar(select(ProfileShareLink.id)) is None
        await session.commit()
    assert mail.to("gp@example.com") == []
