"""Email changes and role confirmation serialize through real family advisory locks."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from app import db, deps
from app.config import get_settings
from app.models.api_key import PersonalAccessToken
from app.models.email_challenge import EmailChallenge
from app.models.family import Family, Membership, Role
from app.models.user import User
from app.services.inbound_mail import retention
from tests.capability_client import verify_email_link
from tests.test_creator_access_pg import _blocked, _hold_lock, _tasks, _watch_lock
from tests.test_devices import PASSWORD
from tests.test_privileged_joins import _add_co_member
from tests.test_viewer_permissions import _auth, _ctx

pytestmark = [pytest.mark.pg, pytest.mark.asyncio]


@pytest.mark.parametrize("confirmation", ["off", "code", "link"])
async def test_email_change_clears_elevations_before_waiting_role_confirmation(
    pg_client, mail, monkeypatch, confirmation
):
    owner, family_id, _ = await _ctx(pg_client, f"email-owner-{uuid.uuid4().hex}@example.com")
    invitee = await _add_co_member(
        pg_client,
        owner,
        family_id,
        f"email-invitee-{uuid.uuid4().hex}@example.com",
        "admin",
        mail=mail,
    )
    me = (await pg_client.get("/me", headers=_auth(invitee))).json()
    user_id = uuid.UUID(me["id"])
    async with db.SessionLocal() as session:
        user = await session.get(User, user_id)
        user.email_verified_at = datetime.now(UTC)
        second = Family(name="Another email-change family")
        session.add(second)
        await session.flush()
        session.add(
            Membership(
                family_id=second.id, user_id=user_id, role=Role.viewer, pending_role=Role.owner
            )
        )
        await session.commit()
        family_ids = {uuid.UUID(family_id), second.id}
    token = await pg_client.post(
        "/me/api-tokens",
        headers=_auth(invitee),
        json={"name": "Email-change regression", "current_password": PASSWORD},
    )
    assert token.status_code == 201, token.text
    monkeypatch.setattr(get_settings(), "email_verification", confirmation != "off")
    new_email = f"email-changed-{uuid.uuid4().hex}@example.com"
    body = {"new_email": new_email, "current_password": PASSWORD}
    if confirmation != "off":
        started = await pg_client.post("/auth/change-email", headers=_auth(invitee), json=body)
        assert started.status_code == 202, started.text
        await mail.flush()

    # Pause after the complete sorted family set, before the user and challenge locks.
    held, release, holder = _hold_lock(monkeypatch, retention, str(max(family_ids)))
    attempted, waiter = asyncio.Event(), {}
    _watch_lock(monkeypatch, deps, family_id, attempted, waiter)

    async def change():
        if confirmation == "off":
            return await pg_client.post("/auth/change-email", headers=_auth(invitee), json=body)
        if confirmation == "code":
            return await pg_client.post(
                "/auth/email/confirm",
                headers=_auth(invitee),
                json={"code": mail.last_code(new_email)},
            )
        return await verify_email_link(pg_client, mail.last_link_token(new_email))

    async with _tasks(change()) as change_tasks:
        try:
            await asyncio.wait_for(held.wait(), timeout=20)
            async with _tasks(
                pg_client.post(
                    f"/families/{family_id}/memberships/{user_id}/confirm-role",
                    headers=_auth(owner),
                )
            ) as role_tasks:
                await asyncio.wait_for(attempted.wait(), timeout=20)
                await _blocked(change_tasks + role_tasks, waiter["pid"], holder["pid"])
                release.set()
                changed, confirmed = await asyncio.wait_for(
                    asyncio.gather(change_tasks[0], role_tasks[0]), timeout=20
                )
                assert changed.status_code in (200, 204), changed.text
                assert confirmed.status_code == 409, confirmed.text
        finally:
            release.set()

    async with db.SessionLocal() as session:
        user = await session.get(User, user_id)
        assert user.email == new_email
        assert user.token_version == 1
        memberships = list(
            await session.scalars(select(Membership).where(Membership.user_id == user_id))
        )
        assert {membership.family_id for membership in memberships} == family_ids
        assert all(m.role == Role.viewer and m.pending_role is None for m in memberships)
        pat = await session.get(PersonalAccessToken, uuid.UUID(token.json()["id"]))
        assert pat.revoked_at is not None
        if confirmation != "off":
            challenge = await session.scalar(
                select(EmailChallenge).where(
                    EmailChallenge.user_id == user_id, EmailChallenge.email == new_email
                )
            )
            assert challenge.consumed_at is not None
    assert (await pg_client.get("/me", headers=_auth(invitee))).status_code == 401


@pytest.mark.parametrize("first", ["cancel", "confirm"])
async def test_cancelling_and_confirming_a_change_have_one_winner(
    pg_client, mail, monkeypatch, first
):
    old_email = f"cancel-race-{uuid.uuid4().hex}@example.com"
    owner, _, _ = await _ctx(pg_client, old_email)
    monkeypatch.setattr(get_settings(), "email_verification", True)
    user_id = uuid.UUID((await pg_client.get("/me", headers=_auth(owner))).json()["id"])
    new_email = f"cancel-race-new-{uuid.uuid4().hex}@example.com"
    started = await pg_client.post(
        "/auth/change-email",
        headers=_auth(owner),
        json={"new_email": new_email, "current_password": PASSWORD},
    )
    assert started.status_code == 202, started.text
    await mail.flush()
    code = mail.last_code(new_email)
    calls = {
        "cancel": lambda: pg_client.delete("/auth/change-email", headers=_auth(owner)),
        "confirm": lambda: pg_client.post(
            "/auth/email/confirm", headers=_auth(owner), json={"code": code}
        ),
    }
    # Both wait for the account row, so neither can finish before the other has begun.
    async with db.SessionLocal() as holder:
        await holder.execute(select(User.id).where(User.id == user_id).with_for_update())
        async with _tasks(calls[first]()) as one:
            await asyncio.sleep(0.5)
            async with _tasks(calls["confirm" if first == "cancel" else "cancel"]()) as two:
                await asyncio.sleep(0.5)
                assert not one[0].done() and not two[0].done()
                await holder.rollback()
                replies = await asyncio.wait_for(asyncio.gather(one[0], two[0]), timeout=20)
    cancelled, confirmed = replies if first == "cancel" else reversed(replies)
    async with db.SessionLocal() as session:
        email = await session.scalar(select(User.email).where(User.id == user_id))
        pending = await session.scalar(
            select(EmailChallenge.id).where(
                EmailChallenge.user_id == user_id, EmailChallenge.consumed_at.is_(None)
            )
        )
    assert pending is None
    if confirmed.status_code == 204:
        assert email == new_email
        assert cancelled.status_code == 401  # the change signed this session out
    else:
        assert (confirmed.status_code, cancelled.status_code) == (400, 204), confirmed.text
        assert email == old_email
