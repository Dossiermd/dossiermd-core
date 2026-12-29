"""Refresh authority and capability rows after waiting for the family lock.

SQLite cannot model lock contention. These tests keep old ORM instances alive,
then commit another session's change BEFORE acquisition returns, modeling the
snapshot a PostgreSQL waiter held before the winning transaction committed.
"""

from __future__ import annotations

import datetime
import uuid

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app import db, deps
from app.models.family import Family, FamilyMember, Invitation, InvitationStatus, Membership, Role
from app.models.measurement import Measurement
from app.models.report import ProfileShareLink, ReportSchedule, ReportTemplate
from app.models.user import User
from app.services import invitations, report_schedule
from app.services.inbound_mail import retention
from app.services.share_link import hash_token
from tests.report_review_cases import enforced_mode  # noqa: F401 — a fixture
from tests.test_creator_access import _schedule
from tests.test_viewer_permissions import _add_co_member, _auth, _ctx

# Report mints and template reviews bind the validated session.
pytestmark = pytest.mark.usefixtures("enforced_mode")


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["person_erasure", "actor_access", "login_replaced"])
async def test_moveout_rechecks_authority_and_person_state(client, monkeypatch, change, *, mail):
    from tests.claim_helpers import claim_case, issue_grant, person_url

    case = await claim_case(client, mail)
    grant = await issue_grant(client, case)
    claimed = await client.post(
        person_url(case) + "/claim-self",
        headers=_auth(case["claimant"]),
        json={"grant_token": grant["token"]},
    )
    assert claimed.status_code == 200, claimed.text
    owner, family, person_id, creator_id = case["owner"], case["fid"], case["mid"], case["uid"]
    subject = case["claimant"]
    actor_id = uuid.UUID(creator_id)
    replacement_id = None
    if change == "login_replaced":
        replacement = await _add_co_member(
            client, owner, family, "moveout-replacement@example.com", "member", mail=mail
        )
        replacement_id = uuid.UUID(
            (await client.get("/me", headers=_auth(replacement))).json()["id"]
        )

    async def mutate(other):
        if change == "actor_access":
            membership = await other.scalar(
                select(Membership).where(
                    Membership.family_id == uuid.UUID(family), Membership.user_id == actor_id
                )
            )
            await other.delete(membership)
        else:
            person = await other.get(FamilyMember, uuid.UUID(person_id))
            if change == "login_replaced":
                person.user_id = replacement_id
            else:
                person.erasure_requested_at = datetime.datetime.now(datetime.UTC)

    state = _change_before_lock(monkeypatch, retention, family, mutate)
    response = await client.post(
        f"/families/{family}/members/{person_id}/move-out",
        headers=_auth(subject),
        json={
            "create_connection": False,
            "retention": "full_copy",
            "password": "correct horse battery staple",
        },
    )
    assert state["changed"]
    assert (
        response.status_code
        == {"actor_access": 404, "person_erasure": 404, "login_replaced": 409}[change]
    ), response.json().get("detail")
    if change == "actor_access":
        assert response.json() == {"detail": "person not found in this family"}
        assert (await client.get("/me", headers=_auth(subject))).status_code == 200
    if change == "login_replaced":
        assert response.json()["detail"]["code"] == "person_has_login"
    async with db.SessionLocal() as session:
        assert list(
            await session.scalars(
                select(Membership.family_id).where(Membership.user_id == uuid.UUID(creator_id))
            )
        ) == ([] if change == "actor_access" else [uuid.UUID(family)]), (
            "lost authority must never detach or create a destination"
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("writer", ["moving_person", "other_person"])
async def test_moveout_rejects_measurement_writes_after_archive_staging(
    client, monkeypatch, writer, *, mail
):
    from tests.claim_helpers import claim_case, issue_grant, person_url

    case = await claim_case(client, mail)
    grant = await issue_grant(client, case)
    claimed = await client.post(
        person_url(case) + "/claim-self",
        headers=_auth(case["claimant"]),
        json={"grant_token": grant["token"]},
    )
    assert claimed.status_code == 200, claimed.text
    owner, family, person_id, creator_id = case["owner"], case["fid"], case["mid"], case["uid"]
    subject = case["claimant"]
    subject_email = (await client.get("/me", headers=_auth(subject))).json()["email"]
    writing_person = person_id
    if writer == "other_person":
        person = await client.post(
            f"/families/{family}/members",
            headers=_auth(owner),
            json={"display_name": "Other person"},
        )
        assert person.status_code == 201, person.text
        writing_person = person.json()["id"]
    async with db.SessionLocal() as session:
        family_ids_before = set(await session.scalars(select(Family.id)))
        memberships_before = set(
            await session.execute(select(Membership.user_id, Membership.family_id))
        )
    readings = []

    async def record(_other):
        reading = await client.post(
            f"/families/{family}/measurements",
            headers=_auth(owner),
            json={"member_id": writing_person, "metric_type": "weight", "unit": "kg", "value": 60},
        )
        assert reading.status_code == 201, reading.text
        readings.append(uuid.UUID(reading.json()["id"]))

    # Crypto preparation and its move-out orchestration inventory require the staged
    # source revision to survive reacquisition before any destination is created.
    state = _change_before_lock(monkeypatch, retention, family, record)
    response = await client.post(
        f"/families/{family}/members/{person_id}/move-out",
        headers=_auth(subject),
        json={
            "create_connection": False,
            "retention": "full_copy",
            "password": "correct horse battery staple",
        },
    )
    assert state["changed"] and response.status_code == 409, response.text
    assert response.json()["detail"] == "This person's history changed. Please try again."
    async with db.SessionLocal() as session:
        assert (await session.get(Measurement, readings[0])).family_id == uuid.UUID(family)
        assert (await session.get(FamilyMember, uuid.UUID(person_id))).user_id == uuid.UUID(
            creator_id
        )
        assert set(await session.scalars(select(Family.id))) == family_ids_before
        assert (
            set(await session.execute(select(Membership.user_id, Membership.family_id)))
            == memberships_before
        )

    retry = await client.post(
        f"/families/{family}/members/{person_id}/move-out",
        headers=_auth(subject),
        json={
            "create_connection": False,
            "retention": "full_copy",
            "password": "correct horse battery staple",
        },
    )
    assert retry.status_code == 200, retry.text
    assert retry.json()["imported_counts"]["measurements"] == (
        1 if writer == "moving_person" else 0
    )
    login = await client.post(
        "/auth/login",
        json={"email": subject_email, "password": "correct horse battery staple"},
    )
    assert login.status_code == 200, login.text
    copied = await client.get(
        f"/families/{retry.json()['new_family_id']}/measurements",
        headers=_auth(login.json()["access_token"]),
        params={"metric_type": "weight"},
    )
    assert copied.status_code == 200, copied.text
    assert [row["value"] for row in copied.json()] == ([60] if writer == "moving_person" else [])


@pytest.mark.asyncio
@pytest.mark.parametrize("create_connection", [False, True])
async def test_self_moveout_rejects_token_revoked_during_staging(
    client, monkeypatch, create_connection, *, mail
):
    from app.models.family import Family

    owner, family, person_id = await _ctx(client, "moveout-revoked@example.com")
    await _add_co_member(client, owner, family, "moveout-survivor@example.com", "owner", mail=mail)
    user_id = uuid.UUID((await client.get("/me", headers=_auth(owner))).json()["id"])
    async with db.SessionLocal() as session:
        families_before = set(await session.scalars(select(Family.id)))

    async def revoke(other):
        (await other.get(User, user_id)).token_version += 1

    state = _change_before_lock(monkeypatch, retention, family, revoke)
    response = await client.post(
        f"/families/{family}/members/{person_id}/move-out",
        headers=_auth(owner),
        json={"create_connection": create_connection, "password": "correct horse battery staple"},
    )
    assert state["changed"] and response.status_code == 401, response.text
    async with db.SessionLocal() as session:
        assert set(await session.scalars(select(Family.id))) == families_before
        assert (await session.get(FamilyMember, uuid.UUID(person_id))).user_id == user_id
        assert list(
            await session.scalars(select(Membership.family_id).where(Membership.user_id == user_id))
        ) == [uuid.UUID(family)]


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["detached", "deleted"])
async def test_moveout_rejects_login_detached_during_staging_with_retained_families(
    client, monkeypatch, change, *, mail
):
    from app.services import moveout

    owner, family, person_id, creator_id, _ = await _schedule(client, mail=mail)
    login = await client.post(
        "/auth/login",
        json={"email": "schedule-creator@example.com", "password": "correct horse battery staple"},
    )
    assert login.status_code == 200, login.text
    subject = login.json()["access_token"]
    moving_id = uuid.UUID(creator_id)
    async with db.SessionLocal() as session:
        (await session.get(FamilyMember, uuid.UUID(person_id))).user_id = moving_id
        await session.commit()
        families_before = set(await session.scalars(select(Family.id)))

    original_families = retention._user_family_ids
    original_build = moveout.build_portable_archive

    async def retained_families(session, user_id):
        families = await original_families(session, user_id)
        # Retained mail can require a former family below both current/destination
        # UUIDs. SQLite witnesses the sorted-set contract, not advisory contention.
        return families | {uuid.UUID(int=1)} if user_id == moving_id else families

    async def detach_after_staging(*args, **kwargs):
        result = await original_build(*args, **kwargs)
        async with db.SessionLocal() as session:
            if change == "deleted":
                await session.delete(await session.get(User, moving_id))
            else:
                (await session.get(FamilyMember, uuid.UUID(person_id))).user_id = None
            await session.commit()
        return result

    monkeypatch.setattr(retention, "_user_family_ids", retained_families)
    monkeypatch.setattr(moveout, "build_portable_archive", detach_after_staging)
    response = await client.post(
        f"/families/{family}/members/{person_id}/move-out",
        headers=_auth(subject),
        json={"create_connection": False, "password": "correct horse battery staple"},
    )
    assert response.status_code == (401 if change == "deleted" else 409), response.text
    if change == "deleted":
        assert response.json()["detail"]["code"] == "revoked"
    else:
        assert response.json()["detail"] == "Your family access changed. Please try again."
    async with db.SessionLocal() as session:
        assert (await session.get(FamilyMember, uuid.UUID(person_id))).user_id is None
        assert set(await session.scalars(select(Family.id))) == families_before
        assert list(
            await session.scalars(
                select(Membership.family_id).where(Membership.user_id == moving_id)
            )
        ) == ([] if change == "deleted" else [uuid.UUID(family)])


@pytest.mark.asyncio
async def test_family_set_growth_restarts_before_any_late_lock(client, monkeypatch):
    token, family, _ = await _ctx(client, "family-set-growth@example.com")
    user_id = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    initial = {uuid.UUID(family)}
    added = uuid.UUID(int=1)
    calls = 0
    acquired = []
    row_locked = False
    original_lock_user = retention._lock_login_user

    async def discovered(session, target):
        nonlocal calls
        calls += 1
        return initial if calls == 1 else initial | {added}

    async def lock_user(session, target, **kwargs):
        nonlocal row_locked
        row_locked = True
        await original_lock_user(session, target, **kwargs)

    async def family_lock(session, target, **kwargs):
        assert not row_locked, "new family locks must precede every row lock"
        acquired.append(target)
        return True

    monkeypatch.setattr(retention, "_user_family_ids", discovered)
    monkeypatch.setattr(retention, "_lock_login_user", lock_user)
    monkeypatch.setattr(retention, "acquire_family_crypto_lock", family_lock)
    async with db.SessionLocal() as session:
        original_rollback = session.rollback

        async def rollback():
            nonlocal row_locked
            await original_rollback()
            row_locked = False

        monkeypatch.setattr(session, "rollback", rollback)
        await retention.lock_user_inbound_families(session, user_id)
        assert calls == 4
        assert acquired == [uuid.UUID(family), *sorted(initial | {added})]
        await retention.lock_user_inbound_families(session, user_id)
        assert calls == 4, "nested cuts reuse the frozen set"


@pytest.mark.asyncio
async def test_family_set_growth_has_a_bounded_plain_retry_response(client, monkeypatch):
    token, family, _ = await _ctx(client, "family-set-retries@example.com")
    user_id = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    calls = 0

    async def growing(session, target):
        nonlocal calls
        calls += 1
        return {uuid.UUID(family), *(uuid.UUID(int=i) for i in range(1, calls + 1))}

    monkeypatch.setattr(retention, "_user_family_ids", growing)
    async with db.SessionLocal() as session:
        with pytest.raises(HTTPException) as refused:
            await retention.lock_user_inbound_families(session, user_id)
        assert refused.value.status_code == 409
        assert refused.value.detail == "Your family access changed. Please try again."
        assert calls == 6
        assert session.sync_session.get_transaction() is None


def _change_before_lock(monkeypatch, module, family_id, change):
    original = module.acquire_family_crypto_lock
    state = {"changed": False}

    async def changed(session, target, **kwargs):
        if str(target) == family_id and not state["changed"]:
            state["changed"] = True
            async with db.SessionLocal() as other:
                await change(other)
                await other.commit()
        return await original(session, target, **kwargs)

    monkeypatch.setattr(module, "acquire_family_crypto_lock", changed)
    return state


def _change_before_source_lock(monkeypatch, module, family_id, change):
    """`_change_before_lock` for a module that freezes the family through the shared
    `lock_source_egress_families` (the sweep's first lock), keyword-only like the real one."""
    original = module.lock_source_egress_families
    state = {"changed": False}

    async def changed(session, *, family_id: uuid.UUID, **kwargs):
        if str(family_id) == target_family and not state["changed"]:
            state["changed"] = True
            async with db.SessionLocal() as other:
                await change(other)
                await other.commit()
        return await original(session, family_id=family_id, **kwargs)

    target_family = family_id
    monkeypatch.setattr(module, "lock_source_egress_families", changed)
    return state


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["lookup", "accept"])
async def test_revoked_invitation_is_refreshed_after_family_lock(client, monkeypatch, entry):
    owner, family, _ = await _ctx(client, "refresh-invite-owner@example.com")
    invitee, _, _ = await _ctx(client, "refresh-invitee@example.com")
    user_id = (await client.get("/me", headers=_auth(invitee))).json()["id"]
    response = await client.post(
        f"/units/{family}/invitations",
        headers=_auth(owner),
        json={"email": "refresh-invitee@example.com", "role": "member"},
    )
    assert response.status_code == 201, response.text
    invitation_id = uuid.UUID(response.json()["id"])

    async def revoke(other):
        (await other.get(Invitation, invitation_id)).status = InvitationStatus.revoked

    state = _change_before_lock(monkeypatch, retention, family, revoke)
    # Existing-account acceptance locks the user's family set in sorted order.
    retention_state = _change_before_lock(monkeypatch, retention, family, revoke)
    async with db.SessionLocal() as session:
        stale = await session.get(Invitation, invitation_id)
        user = await session.get(User, uuid.UUID(user_id))
        assert stale.status == InvitationStatus.pending
        with pytest.raises(HTTPException) as refused:
            if entry == "lookup":
                await invitations.get_valid_invitation_by_hash(
                    session, hash_token(response.json()["token"])
                )
            else:
                await invitations.apply_acceptance(session, stale, user, tz="UTC")
        assert refused.value.status_code == 404
        assert refused.value.detail == "invitation not found or already used"
        assert stale.status == InvitationStatus.revoked
        assert (
            await session.scalar(
                select(Membership.id).where(
                    Membership.family_id == uuid.UUID(family), Membership.user_id == user.id
                )
            )
            is None
        )
    assert state["changed"] or retention_state["changed"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "loss", ["pause", "person_erasure", "creator_inactive", "membership_removed"]
)
async def test_report_send_refreshes_preloaded_rows_after_family_lock(
    client, mail, monkeypatch, loss
):
    _, family, person, creator, schedule_id = await _schedule(client, mail=mail)
    monkeypatch.setattr("app.services.email.get_email_sender", lambda: mail)
    now = datetime.datetime.now(datetime.UTC)
    sid, pid, uid = uuid.UUID(schedule_id), uuid.UUID(person), uuid.UUID(creator)
    async with db.SessionLocal() as session:
        (await session.get(ReportSchedule, sid)).next_run_at = now - datetime.timedelta(days=1)
        await session.commit()

    async def revoke(other):
        if loss == "pause":
            (await other.get(ReportSchedule, sid)).active = False
        elif loss == "person_erasure":
            (await other.get(FamilyMember, pid)).erasure_requested_at = now
        elif loss == "creator_inactive":
            (await other.get(User, uid)).is_active = False
        else:
            membership = await other.scalar(
                select(Membership).where(
                    Membership.family_id == uuid.UUID(family), Membership.user_id == uid
                )
            )
            await other.delete(membership)

    # The sweep's first lock is the shared source freeze, taken before any link is minted.
    state = _change_before_source_lock(monkeypatch, report_schedule, family, revoke)
    async with db.SessionLocal() as session:
        stale_schedule = await session.get(ReportSchedule, sid)
        stale_template = await session.get(ReportTemplate, stale_schedule.template_id)
        stale_person = await session.get(FamilyMember, pid)
        stale_creator = await session.get(User, uid)
        assert stale_schedule.active and stale_person.erasure_requested_at is None
        assert stale_creator.is_active and stale_template.member_id == pid
        assert await report_schedule.send_due_report_schedules(session, now=now) == 0
        await session.commit()
        assert not (await session.get(ReportSchedule, sid)).active
        assert (
            await session.scalar(
                select(ProfileShareLink.id).where(ProfileShareLink.family_id == uuid.UUID(family))
            )
            is None
        )
    assert state["changed"]
    assert mail.to("gp@example.com") == []


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["demote", "remove"])
async def test_admin_rechecks_target_promoted_before_family_lock(
    client, monkeypatch, action, *, mail
):
    owner, family, _ = await _ctx(client, "refresh-rank-owner@example.com")
    admin = await _add_co_member(
        client, owner, family, "refresh-rank-admin@example.com", "admin", mail=mail
    )
    target = await _add_co_member(
        client, owner, family, "refresh-rank-target@example.com", "member", mail=mail
    )
    target_id = (await client.get("/me", headers=_auth(target))).json()["id"]

    async def promote(other):
        membership = await other.scalar(
            select(Membership).where(
                Membership.family_id == uuid.UUID(family),
                Membership.user_id == uuid.UUID(target_id),
            )
        )
        membership.role = Role.owner

    state = _change_before_lock(monkeypatch, deps, family, promote)
    if action == "demote":
        response = await client.patch(
            f"/families/{family}/memberships/{target_id}",
            headers=_auth(admin),
            json={"role": "viewer"},
        )
    else:
        response = await client.delete(
            f"/families/{family}/memberships/{target_id}", headers=_auth(admin)
        )
    assert state["changed"]
    assert response.status_code == 403, response.text
    async with db.SessionLocal() as session:
        assert (
            await session.scalar(
                select(Membership.role).where(
                    Membership.family_id == uuid.UUID(family),
                    Membership.user_id == uuid.UUID(target_id),
                )
            )
            == Role.owner
        )
