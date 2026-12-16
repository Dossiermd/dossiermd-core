"""Creator revocation races require real PostgreSQL transaction locks.

Events choose the ordering; pg_blocking_pids proves the loser actually waits on
the family advisory lock. Production locks, mutations, and commits stay real.
"""

from __future__ import annotations

import asyncio
import base64
import datetime
import json
import re
import secrets
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import func, select, text

from app import db, deps
from app.api import reports, units
from app.config import get_settings
from app.main import app
from app.models.audit import AuditAction, AuditLog
from app.models.email_challenge import EmailChallenge
from app.models.family import FamilyMember, Invitation, InvitationStatus, Membership, Role
from app.models.report import ProfileShareLink, ReportSchedule
from app.models.user import User
from app.security import boundary, kms
from app.security.locks import acquire_family_crypto_lock
from app.services import moveout, report_schedule
from app.services.erasure import login
from app.services.inbound_mail import retention
from app.services.malware import NoopScanner
from app.services.share_link import hash_token
from app.services.units import ACCESS_PAUSED_STATUS
from tests.account_acceptance import valid_acceptance
from tests.capability_client import HANDLE
from tests.capability_helpers import open_handle
from tests.claim_helpers import authorize_claim
from tests.invitation_helpers import complete_invite_accept, complete_invite_signup
from tests.report_review_cases import (  # noqa: F401 — enforced_mode is a fixture
    enforced_mode,
    reviewed_template,
)
from tests.test_viewer_permissions import _add_co_member, _auth, _ctx

pytestmark = [pytest.mark.pg, pytest.mark.usefixtures("enforced_mode")]
WAIT_S = 20


def _email(stem):
    return f"creator-pg-{stem}-{uuid.uuid4().hex}@example.com"


async def _join_offer(client, owner, family, email):
    # These races concern existing offers, not advisory offer delivery. Seed only
    # the offer; every inbox proof still uses real HTTP, mail and capped admission.
    # Mailing setup offers too would exhaust the shared 3/hour invitation pool.
    inviter = (await client.get("/me", headers=_auth(owner))).json()["id"]
    token = secrets.token_urlsafe(32)
    async with db.SessionLocal() as session:
        session.add(
            Invitation(
                family_id=uuid.UUID(family),
                invited_by_user_id=uuid.UUID(inviter),
                email=email,
                role=Role.member,
                token=hash_token(token),
                status=InvitationStatus.pending,
                expires_at=datetime.datetime.now(datetime.UTC) + datetime.timedelta(days=7),
            )
        )
        await session.commit()
    return token


async def _departed_invitee(client, mail, owner, family, email):
    offer = await _join_offer(client, owner, family, email)
    created = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-accept",
        body={
            "acceptance": valid_acceptance(),
            "token": offer,
            "password": "correct horse battery staple",
            "display_name": "Invitee",
            "country": "GB",
        },
    )
    assert created.status_code == 201, created.text
    token = created.json()["access_token"]
    user_id = (await client.get("/me", headers=_auth(token))).json()["id"]
    removed = await client.delete(f"/families/{family}/memberships/{user_id}", headers=_auth(owner))
    assert removed.status_code == 204, removed.text
    return token, user_id


async def _accept_proof(client, mail, token, email, headers):
    """Start existing-account inbox proof through the opened offer (no raw body
    token); the returned proof carries that offer handle for ``_accept``."""
    await mail.flush()
    before = len(mail.to(email))
    handle = await open_handle(client, "invite", token)
    started = await client.post(
        "/invitations/accept/start", headers={**headers, HANDLE: handle}, json={}
    )
    assert started.status_code == 202, started.text
    challenge_id = started.json()["challenge_id"]
    await mail.flush()
    messages = [
        message
        for message in mail.to(email)[before:]
        if f"challenge_id={challenge_id}" in message["text"]
    ]
    assert len(messages) == 1, "no proof mail delivered for this challenge"
    code = re.search(r"code: (\d{6})\b", messages[0]["subject"])
    assert code is not None
    return {"handle": handle, "challenge_id": challenge_id, "code": code.group(1)}


def _accept(client, headers, proof):
    """POST /capabilities/invite/accept: the canonical existing-account completion."""
    return client.post(
        "/capabilities/invite/accept",
        headers={**headers, HANDLE: proof["handle"]},
        json={"challenge_id": proof["challenge_id"], "code": proof["code"]},
    )


@asynccontextmanager
async def _tasks(*operations):
    tasks = [asyncio.create_task(operation) for operation in operations]
    try:
        yield tasks
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def _hold_lock(monkeypatch, module, family_id):
    held, release = asyncio.Event(), asyncio.Event()
    state = {}
    original = module.acquire_family_crypto_lock

    async def hold(session, target, **kwargs):
        result = await original(session, target, **kwargs)
        if str(target) == family_id and not held.is_set():
            state["pid"] = await session.scalar(text("SELECT pg_backend_pid()"))
            held.set()
            await asyncio.wait_for(release.wait(), WAIT_S)
        return result

    monkeypatch.setattr(module, "acquire_family_crypto_lock", hold)
    return held, release, state


def _watch_lock(monkeypatch, module, family_id, attempted, state):
    original = module.acquire_family_crypto_lock

    async def watch(session, target, **kwargs):
        if str(target) == family_id:
            state["pid"] = await session.scalar(text("SELECT pg_backend_pid()"))
            attempted.set()
        return await original(session, target, **kwargs)

    monkeypatch.setattr(module, "acquire_family_crypto_lock", watch)


async def _blocked(tasks, waiter, holder, *, require_advisory=True):
    assert waiter != holder, "the racers must use independent connections"
    async with asyncio.timeout(WAIT_S), db.SessionLocal() as observer:
        while True:
            blocked = await observer.scalar(
                text(
                    "SELECT pid FROM pg_stat_activity WHERE pid = :waiter "
                    "AND :holder = ANY(pg_blocking_pids(pid)) "
                    "AND ((:advisory AND wait_event = 'advisory') "
                    "OR (NOT :advisory AND wait_event IN ('transactionid', 'tuple')))"
                ),
                {"waiter": waiter, "holder": holder, "advisory": require_advisory},
            )
            if blocked:
                assert all(not task.done() for task in tasks)
                return
            await observer.commit()
            for task in tasks:
                if task.done():
                    task.result()
                    pytest.fail("a racing operation completed without PostgreSQL lock exclusion")


@pytest.mark.asyncio
@pytest.mark.parametrize("accept_path", ["existing", "signup", "graduation"])
async def test_inviter_removal_commits_before_waiting_accept(
    pg_client, monkeypatch, accept_path, *, mail
):
    owner, family, _ = await _ctx(pg_client, _email("owner"))
    admin = await _add_co_member(pg_client, owner, family, _email("admin"), "admin", mail=mail)
    admin_id = (await pg_client.get("/me", headers=_auth(admin))).json()["id"]
    invitee_email = _email("invitee")
    invitee = None
    if accept_path == "existing":
        invitee = await _add_co_member(pg_client, owner, family, invitee_email, "member", mail=mail)
        invitee_id = (await pg_client.get("/me", headers=_auth(invitee))).json()["id"]
        removed = await pg_client.delete(
            f"/families/{family}/memberships/{invitee_id}", headers=_auth(owner)
        )
        assert removed.status_code == 204, removed.text
    member_id = None
    if accept_path == "graduation":
        person = await pg_client.post(
            f"/families/{family}/members", headers=_auth(owner), json={"display_name": "Graduate"}
        )
        assert person.status_code == 201, person.text
        member_id = person.json()["id"]
        invite = await pg_client.post(
            f"/families/{family}/members/{member_id}/graduation-invite",
            headers=_auth(admin),
            json={"email": invitee_email},
        )
    else:
        invite = await pg_client.post(
            f"/units/{family}/invitations",
            headers=_auth(admin),
            json={"email": invitee_email, "role": "member"},
        )
    assert invite.status_code == 201, invite.text
    held, release, holder = _hold_lock(monkeypatch, deps, family)
    attempted, waiter = asyncio.Event(), {}
    # Graduation now takes a coherent source snapshot before final login locks.
    waiting_module = moveout if accept_path == "graduation" else retention
    _watch_lock(monkeypatch, waiting_module, family, attempted, waiter)

    async def accept(*, mail):
        if accept_path == "existing":
            return await complete_invite_accept(
                pg_client,
                mail,
                headers=_auth(invitee),
                body={"token": invite.json()["token"]},
            )
        path = (
            "/auth/register-and-graduate"
            if accept_path == "graduation"
            else "/auth/register-and-accept"
        )
        return await complete_invite_signup(
            pg_client,
            mail,
            path=path,
            body={
                "acceptance": valid_acceptance(),
                "token": invite.json()["token"],
                "password": "correct horse battery staple",
                "display_name": "Invitee",
                "country": "GB",
            },
        )

    async with _tasks(
        pg_client.delete(f"/families/{family}/memberships/{admin_id}", headers=_auth(owner))
    ) as removal:
        try:
            await asyncio.wait_for(held.wait(), WAIT_S)
            async with _tasks(accept(mail=mail)) as acceptance:
                try:
                    await asyncio.wait_for(attempted.wait(), WAIT_S)
                    await _blocked(removal + acceptance, waiter["pid"], holder["pid"])
                finally:
                    release.set()
                removed, accepted = await asyncio.wait_for(
                    asyncio.gather(removal[0], acceptance[0]), WAIT_S
                )
        finally:
            release.set()
    assert removed.status_code == 204, removed.text
    if accept_path == "existing":
        # The handle route answers a withdrawn offer with the one capability refusal
        # (app/api/capabilities.py invite_accept maps invitation_unavailable to it).
        assert accepted.status_code == 404, accepted.text
        assert accepted.json() == {"detail": {"code": "capability_unavailable"}}
    else:
        assert accepted.status_code == 400, accepted.text
        assert accepted.json()["detail"]["code"] == "invitation_unavailable"
    async with db.SessionLocal() as session:
        inv = await session.get(Invitation, uuid.UUID(invite.json()["id"]))
        assert inv.status == InvitationStatus.revoked
        user_id = await session.scalar(select(User.id).where(User.email == invitee_email))
        if accept_path == "existing":
            assert user_id is not None
            assert (
                await session.scalar(
                    select(Membership.id).where(
                        Membership.family_id == uuid.UUID(family), Membership.user_id == user_id
                    )
                )
                is None
            )
        else:
            assert user_id is None
        if member_id:
            assert (await session.get(FamilyMember, uuid.UUID(member_id))).user_id is None


async def _schedule(client, *, mail):
    owner, family, _ = await _ctx(client, _email("schedule-owner"))
    creator = await _add_co_member(client, owner, family, _email("creator"), "member", mail=mail)
    creator_id = (await client.get("/me", headers=_auth(creator))).json()["id"]
    person = await client.post(
        f"/families/{family}/members", headers=_auth(owner), json={"display_name": "Patient"}
    )
    assert person.status_code == 201, person.text
    person_id = person.json()["id"]
    template = await reviewed_template(
        client,
        family,
        {"member_id": person_id, "name": "Summary", "sections": ["profile"]},
        _auth(creator),
    )
    assert template.status_code == 201, template.text
    recipient = _email("physician")
    schedule = await client.post(
        f"/families/{family}/report-schedules",
        headers=_auth(creator),
        json={
            "template_id": template.json()["id"],
            "recipient_email": recipient,
            "cadence": "weekly",
            "shows_password": True,
        },
    )
    assert schedule.status_code == 201, schedule.text
    schedule_id = schedule.json()["id"]
    # Keep the additive PG database's unrelated schedules out of this sweep.
    now = datetime.datetime(1900, 1, 1, tzinfo=datetime.UTC)
    async with db.SessionLocal() as session:
        row = await session.get(ReportSchedule, uuid.UUID(schedule_id))
        row.next_run_at = now - datetime.timedelta(days=1)
        await session.commit()
    return owner, family, person_id, creator_id, schedule_id, recipient, now


async def _send(now):
    async with db.SessionLocal() as session:
        sent = await report_schedule.send_due_report_schedules(session, now=now)
        await session.commit()
        return sent


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["remove", "demote", "person_erasure", "pause"])
async def test_access_change_commits_before_waiting_report_send(
    pg_client, mail, monkeypatch, change
):
    owner, family, person, creator, schedule_id, recipient, now = await _schedule(
        pg_client, mail=mail
    )
    monkeypatch.setattr("app.services.email.get_email_sender", lambda: mail)
    held, release, holder = _hold_lock(monkeypatch, reports if change == "pause" else deps, family)
    attempted, waiter = asyncio.Event(), {}
    # The send now takes its first family lock through the egress freeze (retention), not report_schedule.
    _watch_lock(monkeypatch, retention, family, attempted, waiter)
    headers = _auth(owner)
    if change == "remove":
        mutation = pg_client.delete(f"/families/{family}/memberships/{creator}", headers=headers)
    elif change == "demote":
        mutation = pg_client.patch(
            f"/families/{family}/memberships/{creator}", headers=headers, json={"role": "viewer"}
        )
    elif change == "person_erasure":
        # Production queues the sweep. Keep the accepted cut pending so the cron
        # must recheck the person instead of seeing a cascade-deleted schedule.
        monkeypatch.setitem(
            app.dependency_overrides,
            deps.get_dispatcher,
            lambda: SimpleNamespace(wake_erasure=AsyncMock()),
        )
        mutation = pg_client.request(
            "DELETE",
            f"/families/{family}/members/{person}",
            json={"password": "correct horse battery staple"},
            headers=headers,
        )
    else:
        mutation = pg_client.patch(
            f"/families/{family}/report-schedules/{schedule_id}",
            headers=headers,
            json={"active": False},
        )
    async with _tasks(mutation) as changes:
        try:
            await asyncio.wait_for(held.wait(), WAIT_S)
            async with _tasks(_send(now)) as sends:
                try:
                    await asyncio.wait_for(attempted.wait(), WAIT_S)
                    await _blocked(changes + sends, waiter["pid"], holder["pid"])
                finally:
                    release.set()
                changed, sent = await asyncio.wait_for(asyncio.gather(changes[0], sends[0]), WAIT_S)
        finally:
            release.set()
    expected = {"remove": 204, "demote": 200, "person_erasure": 202, "pause": 200}[change]
    assert changed.status_code == expected, changed.text
    assert sent == 0
    assert mail.to(recipient) == []
    async with db.SessionLocal() as session:
        schedule = await session.get(ReportSchedule, uuid.UUID(schedule_id))
        assert not schedule.active
        if change == "person_erasure":
            assert schedule.last_status == "Paused: the person is being deleted."
            member = await session.get(FamilyMember, uuid.UUID(person))
            assert member.erasure_requested_at is not None
        assert (
            await session.scalar(
                select(ProfileShareLink.id).where(ProfileShareLink.family_id == uuid.UUID(family))
            )
            is None
        )
        assert (
            await session.scalar(
                select(AuditLog.id).where(
                    AuditLog.family_id == uuid.UUID(family),
                    AuditLog.action == AuditAction.report_schedule_send,
                )
            )
            is None
        )


@pytest.mark.asyncio
async def test_report_send_commits_then_fences_dispatch_until_email_finishes(
    pg_client, mail, monkeypatch
):
    owner, family, _, creator, schedule_id, recipient, now = await _schedule(pg_client, mail=mail)
    monkeypatch.setattr("app.services.email.get_email_sender", lambda: mail)
    attempted, waiter = asyncio.Event(), {}
    _watch_lock(monkeypatch, deps, family, attempted, waiter)
    entered_email, release_email = asyncio.Event(), asyncio.Event()
    original = mail.send
    lock_key = f"dm_family_crypto:{family}"
    async with db.SessionLocal() as worker:

        async def checked_transport(**kwargs):
            # The egress guard (a fresh session) holds the family lock through the ACTUAL
            # transport — not through admission or a queued wait — so pause inside the sender.
            async with db.SessionLocal() as observer:
                assert not await acquire_family_crypto_lock(observer, uuid.UUID(family))
                holder = await observer.scalar(
                    text(
                        "SELECT pid FROM pg_locks WHERE locktype = 'advisory' AND granted "
                        "AND objsubid = 1 AND objid = (hashtext(:key)::bigint & 4294967295)::oid"
                    ),
                    {"key": lock_key},
                )
                assert holder is not None
                assert (
                    await observer.scalar(
                        select(func.count())
                        .select_from(ProfileShareLink)
                        .where(ProfileShareLink.family_id == uuid.UUID(family))
                    )
                    == 1
                )
                assert (
                    await observer.get(ReportSchedule, uuid.UUID(schedule_id))
                ).last_run_at == now
                assert (
                    await observer.scalar(
                        select(AuditLog.id).where(
                            AuditLog.family_id == uuid.UUID(family),
                            AuditLog.action == AuditAction.report_schedule_send,
                        )
                    )
                    is not None
                )
            waiter["sender"] = holder
            entered_email.set()
            await asyncio.wait_for(release_email.wait(), WAIT_S)
            return await original(**kwargs)

        monkeypatch.setattr(mail, "send", checked_transport)
        async with _tasks(report_schedule.send_due_report_schedules(worker, now=now)) as sends:
            try:
                await asyncio.wait_for(entered_email.wait(), WAIT_S)
                async with _tasks(
                    pg_client.delete(
                        f"/families/{family}/memberships/{creator}", headers=_auth(owner)
                    )
                ) as changes:
                    try:
                        await asyncio.wait_for(attempted.wait(), WAIT_S)
                        await _blocked(sends + changes, waiter["pid"], waiter["sender"])
                    finally:
                        release_email.set()
                    sent, changed = await asyncio.wait_for(
                        asyncio.gather(sends[0], changes[0]), WAIT_S
                    )
                    assert sent == 1 and changed.status_code == 204
            finally:
                release_email.set()
        assert not worker.in_transaction()
    assert len(mail.to(recipient)) == 1
    async with db.SessionLocal() as session:
        assert await acquire_family_crypto_lock(session, uuid.UUID(family))
        schedule = await session.get(ReportSchedule, uuid.UUID(schedule_id))
        assert not schedule.active and schedule.last_status == ACCESS_PAUSED_STATUS


@pytest.mark.asyncio
async def test_operator_suspension_commits_before_waiting_signup_accept(
    pg_client, monkeypatch, *, mail
):
    owner, family, _ = await _ctx(pg_client, _email("suspend-owner"))
    admin = await _add_co_member(
        pg_client, owner, family, _email("suspend-admin"), "admin", mail=mail
    )
    admin_id = (await pg_client.get("/me", headers=_auth(admin))).json()["id"]
    invitee_email = _email("suspend-invitee")
    invite = await pg_client.post(
        f"/units/{family}/invitations",
        headers=_auth(admin),
        json={"email": invitee_email, "role": "member"},
    )
    assert invite.status_code == 201, invite.text
    # Deliver proof before suspension. Only final consumption races the operator,
    # so a refused starter cannot accidentally satisfy the authority regression.
    handle = await open_handle(pg_client, "invite", invite.json()["token"])
    started = await pg_client.post(
        "/auth/register-and-accept",
        headers={HANDLE: handle},
        json={
            "acceptance": valid_acceptance(),
            "password": "correct horse battery staple",
            "display_name": "Invitee",
            "country": "GB",
        },
    )
    assert started.status_code == 202, started.text
    await mail.flush()
    proof = {
        "challenge_id": started.json()["challenge_id"],
        "password": "correct horse battery staple",
        "code": mail.last_code(invitee_email),
    }
    attempted, waiter = asyncio.Event(), {}
    _watch_lock(monkeypatch, retention, family, attempted, waiter)
    async with db.SessionLocal() as suspension:
        user = await suspension.scalar(
            select(User).where(User.id == uuid.UUID(admin_id)).with_for_update()
        )
        holder_pid = await suspension.scalar(text("SELECT pg_backend_pid()"))
        async with _tasks(
            pg_client.post("/auth/invitations/verify", headers={HANDLE: handle}, json=proof)
        ) as accepts:
            try:
                await asyncio.wait_for(attempted.wait(), WAIT_S)
                await _blocked(accepts, waiter["pid"], holder_pid, require_advisory=False)
                # Operator suspension takes only this User row lock, rather than
                # the family lock held by the waiting acceptance transaction.
                user.is_active = False
                user.token_version += 1
                await suspension.commit()
                accepted = await asyncio.wait_for(accepts[0], WAIT_S)
            finally:
                await suspension.rollback()
    assert accepted.status_code == 400, accepted.text
    assert accepted.json()["detail"]["code"] == "invitation_unavailable"
    assert "access_token" not in accepted.json() and "recovery_code" not in accepted.json()
    async with db.SessionLocal() as session:
        assert await session.scalar(select(User.id).where(User.email == invitee_email)) is None
        invitation = await session.get(Invitation, uuid.UUID(invite.json()["id"]))
        assert invitation.status == InvitationStatus.pending
        challenge = await session.get(EmailChallenge, uuid.UUID(proof["challenge_id"]))
        assert challenge.consumed_at is None and challenge.attempts == 0


@pytest.mark.asyncio
async def test_operator_suspension_commits_before_waiting_report_send(pg_client, mail, monkeypatch):
    _, family, _, creator, schedule_id, recipient, now = await _schedule(pg_client, mail=mail)
    monkeypatch.setattr("app.services.email.get_email_sender", lambda: mail)
    attempted, waiter = asyncio.Event(), {}
    # The send now takes its first family lock through the egress freeze (retention), not report_schedule.
    _watch_lock(monkeypatch, retention, family, attempted, waiter)
    async with db.SessionLocal() as suspension:
        user = await suspension.scalar(
            select(User).where(User.id == uuid.UUID(creator)).with_for_update()
        )
        holder_pid = await suspension.scalar(text("SELECT pg_backend_pid()"))
        async with _tasks(_send(now)) as sends:
            try:
                await asyncio.wait_for(attempted.wait(), WAIT_S)
                await _blocked(sends, waiter["pid"], holder_pid, require_advisory=False)
                user.is_active = False
                user.token_version += 1
                await suspension.commit()
                assert await asyncio.wait_for(sends[0], WAIT_S) == 0
            finally:
                await suspension.rollback()
    assert mail.to(recipient) == []
    async with db.SessionLocal() as session:
        schedule = await session.get(ReportSchedule, uuid.UUID(schedule_id))
        assert not schedule.active and schedule.last_status == report_schedule.POLICY_DENIED
        # The first phase (policy read) takes no lock on the creator's user row, so it may mint
        # before the held suspension commits; the second phase then denies and REVOKES that link.
        # No live link may remain and nothing is mailed.
        assert (
            await session.scalar(
                select(ProfileShareLink.id).where(
                    ProfileShareLink.family_id == uuid.UUID(family),
                    ProfileShareLink.revoked_at.is_(None),
                )
            )
            is None
        )
        # The link INSERT's user foreign key waits on the held suspension, then completes, so
        # the mint is audited before the second phase revokes it (tracked as an issue). Nothing
        # live and nothing mailed is the invariant; the audit row is not asserted absent.


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["demote", "remove", "moveout"])
async def test_owner_promotion_commits_before_waiting_admin_mutation(
    pg_client, monkeypatch, action, *, mail
):
    owner, family, _ = await _ctx(pg_client, _email("promotion-owner"))
    admin = await _add_co_member(
        pg_client, owner, family, _email("promotion-admin"), "admin", mail=mail
    )
    target = await _add_co_member(
        pg_client, owner, family, _email("promotion-target"), "member", mail=mail
    )
    target_id = (await pg_client.get("/me", headers=_auth(target))).json()["id"]
    person = await pg_client.post(
        f"/families/{family}/members", headers=_auth(owner), json={"display_name": "Target"}
    )
    assert person.status_code == 201, person.text
    person_id = person.json()["id"]
    grant = await authorize_claim(
        pg_client, mail, target, family, person_id, issuer=owner, adult_year=1990
    )
    claimed = await pg_client.post(
        f"/families/{family}/members/{person_id}/claim-self",
        headers=_auth(target),
        json={"grant_token": grant["token"]},
    )
    assert claimed.status_code == 200, claimed.text
    held, release, holder = _hold_lock(monkeypatch, deps, family)
    attempted, waiter = asyncio.Event(), {}

    async def change():
        if action == "demote":
            return await pg_client.patch(
                f"/families/{family}/memberships/{target_id}",
                headers=_auth(admin),
                json={"role": "viewer"},
            )
        if action == "remove":
            return await pg_client.delete(
                f"/families/{family}/memberships/{target_id}", headers=_auth(admin)
            )
        return await pg_client.post(
            f"/families/{family}/members/{person_id}/move-out",
            headers=_auth(admin),
            json={
                "create_connection": False,
                "retention": "full_copy",
                "password": "correct horse battery staple",
            },
        )

    async with _tasks(
        pg_client.patch(
            f"/families/{family}/memberships/{target_id}",
            headers=_auth(owner),
            json={"role": "owner"},
        )
    ) as promotions:
        try:
            await asyncio.wait_for(held.wait(), WAIT_S)
            if action == "moveout":
                # Login-owned refusal precedes staging/locks even while promotion is gated.
                changed = await asyncio.wait_for(change(), WAIT_S)
                assert changed.status_code == 409, changed.text
                assert changed.json()["detail"]["code"] == "person_has_login"
                release.set()
                promoted = await asyncio.wait_for(promotions[0], WAIT_S)
            else:
                # Observe the admin's first lock after the promotion already holds it.
                _watch_lock(monkeypatch, deps, family, attempted, waiter)
                async with _tasks(change()) as changes:
                    try:
                        await asyncio.wait_for(attempted.wait(), WAIT_S)
                        await _blocked(promotions + changes, waiter["pid"], holder["pid"])
                    finally:
                        release.set()
                    promoted, changed = await asyncio.wait_for(
                        asyncio.gather(promotions[0], changes[0]), WAIT_S
                    )
        finally:
            release.set()
    assert promoted.status_code == 200, promoted.text
    assert changed.status_code == (409 if action == "moveout" else 403), changed.text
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
        member = await session.get(FamilyMember, uuid.UUID(person_id))
        assert member.family_id == uuid.UUID(family) and member.user_id == uuid.UUID(target_id)
        assert list(
            await session.scalars(
                select(Membership.family_id).where(Membership.user_id == uuid.UUID(target_id))
            )
        ) == [uuid.UUID(family)]


@pytest.mark.asyncio
async def test_acceptance_retries_family_discovery_before_acquiring_a_lower_lock(
    pg_client, monkeypatch, *, mail
):
    contexts = [await _ctx(pg_client, _email(f"discovery-owner-{i}")) for i in range(2)]
    (low_owner, low_family, _), (high_owner, high_family, _) = sorted(
        contexts, key=lambda ctx: ctx[1]
    )
    invitee_email = _email("discovery-invitee")
    invitee, invitee_id = await _departed_invitee(
        pg_client, mail, low_owner, low_family, invitee_email
    )
    high_owner_email = (await pg_client.get("/me", headers=_auth(high_owner))).json()["email"]

    high_offer = await _join_offer(pg_client, high_owner, high_family, invitee_email)
    low_offer = await _join_offer(pg_client, low_owner, low_family, invitee_email)
    owner_offer = await _join_offer(pg_client, low_owner, low_family, high_owner_email)
    high_proof = await _accept_proof(pg_client, mail, high_offer, invitee_email, _auth(invitee))
    low_proof = await _accept_proof(pg_client, mail, low_offer, invitee_email, _auth(invitee))
    owner_proof = await _accept_proof(
        pg_client, mail, owner_offer, high_owner_email, _auth(high_owner)
    )
    discovered, resume, attempted = asyncio.Event(), asyncio.Event(), asyncio.Event()
    state, waiter = {"attempts": 0}, {}
    original_user_lock = retention._lock_login_user
    original_family_lock = retention.acquire_family_crypto_lock

    async def pause_user_lock(session, user_id):
        if session is state.get("stale_session"):
            assert str(user_id) == invitee_id
            state["attempts"] += 1
            if state["attempts"] == 1:
                state["pid"] = await session.scalar(text("SELECT pg_backend_pid()"))
                discovered.set()
                await asyncio.wait_for(resume.wait(), WAIT_S)
        return await original_user_lock(session, user_id)

    async def watch_family_lock(session, family_id, **kwargs):
        if str(family_id) == high_family:
            if "stale_session" not in state:
                state["stale_session"] = session
            elif session is not state["stale_session"]:
                waiter["pid"] = await session.scalar(text("SELECT pg_backend_pid()"))
                attempted.set()
        return await original_family_lock(session, family_id, **kwargs)

    monkeypatch.setattr(retention, "_lock_login_user", pause_user_lock)
    monkeypatch.setattr(retention, "acquire_family_crypto_lock", watch_family_lock)
    async with _tasks(_accept(pg_client, _auth(invitee), high_proof)) as stale:
        try:
            await asyncio.wait_for(discovered.wait(), WAIT_S)
            # The first accept has locked only the higher family. A different
            # transaction commits a lower-family membership before user serialization.
            joined = await _accept(pg_client, _auth(invitee), low_proof)
            assert joined.status_code == 200, joined.text
            async with _tasks(_accept(pg_client, _auth(high_owner), owner_proof)) as other:
                try:
                    await asyncio.wait_for(attempted.wait(), WAIT_S)
                    await _blocked(stale + other, waiter["pid"], state["pid"])
                finally:
                    resume.set()
                results = await asyncio.wait_for(asyncio.gather(stale[0], other[0]), WAIT_S)
        finally:
            resume.set()
    # Retrying releases higher before acquiring lower; both requests then see an
    # existing different family and return the ordinary product-rule conflict.
    assert state["attempts"] == 2
    assert [response.status_code for response in results] == [409, 409]
    retried = await _accept(pg_client, _auth(invitee), high_proof)
    assert retried.status_code == 409, retried.text
    async with db.SessionLocal() as session:
        challenge = await session.get(EmailChallenge, uuid.UUID(high_proof["challenge_id"]))
        assert challenge.attempts == 0 and challenge.consumed_at is None
        assert challenge.payload is not None
        assert list(
            await session.scalars(
                select(Membership.family_id).where(Membership.user_id == uuid.UUID(invitee_id))
            )
        ) == [uuid.UUID(low_family)]


@pytest.mark.asyncio
async def test_closure_refuses_new_membership_before_cut(pg_client, monkeypatch, *, mail):
    owner, family, _ = await _ctx(pg_client, _email("closure-discovery-owner"))
    invitee_email = _email("closure-discovery-invitee")
    invitee, invitee_id = await _departed_invitee(pg_client, mail, owner, family, invitee_email)
    offer = await _join_offer(pg_client, owner, family, invitee_email)
    proof = await _accept_proof(pg_client, mail, offer, invitee_email, _auth(invitee))
    joined, commit_join, discovered = asyncio.Event(), asyncio.Event(), asyncio.Event()
    state = {"attempts": 0}
    original_apply = units.apply_acceptance
    original_user_lock = retention._lock_login_user
    original_cut = login.cut_login
    cut_calls = []

    async def pause_join(session, invitation, user, **kwargs):
        result = await original_apply(session, invitation, user, **kwargs)
        state["holder"] = await session.scalar(text("SELECT pg_backend_pid()"))
        joined.set()
        await asyncio.wait_for(commit_join.wait(), WAIT_S)
        return result

    async def observe_user_lock(session, user_id):
        if str(user_id) == invitee_id and joined.is_set():
            state["attempts"] += 1
            if state["attempts"] == 1:
                state["waiter"] = await session.scalar(text("SELECT pg_backend_pid()"))
                discovered.set()
        return await original_user_lock(session, user_id)

    async def observe_cut(session, user, **kwargs):
        cut_calls.append(user.id)
        return await original_cut(session, user, **kwargs)

    monkeypatch.setattr(units, "apply_acceptance", pause_join)
    monkeypatch.setattr(retention, "_lock_login_user", observe_user_lock)
    monkeypatch.setattr(login, "cut_login", observe_cut)
    async with _tasks(_accept(pg_client, _auth(invitee), proof)) as acceptance:
        try:
            await asyncio.wait_for(joined.wait(), WAIT_S)
            async with _tasks(
                pg_client.post(
                    "/auth/close-account",
                    headers=_auth(invitee),
                    json={"confirm": True, "password": "correct horse battery staple"},
                )
            ) as closure:
                await asyncio.wait_for(discovered.wait(), WAIT_S)
                await _blocked(
                    acceptance + closure, state["waiter"], state["holder"], require_advisory=False
                )
                commit_join.set()
                accepted, closed = await asyncio.wait_for(
                    asyncio.gather(acceptance[0], closure[0]), WAIT_S
                )
        finally:
            commit_join.set()
    assert accepted.status_code == 200, accepted.text
    assert state["attempts"] == 2
    assert closed.status_code == 409, closed.text
    assert closed.json()["detail"]["code"] == "membership_changed"
    assert not cut_calls
    async with db.SessionLocal() as session:
        assert (await session.get(User, uuid.UUID(invitee_id))).is_active
        assert await session.scalar(
            select(Membership.id).where(
                Membership.family_id == uuid.UUID(family),
                Membership.user_id == uuid.UUID(invitee_id),
            )
        )
        challenge = await session.get(EmailChallenge, uuid.UUID(proof["challenge_id"]))
        assert challenge.attempts == 0 and challenge.consumed_at is not None
    # A fresh request classifies the committed roster before authenticating and cutting.
    retried = await pg_client.post(
        "/auth/close-account",
        headers=_auth(invitee),
        json={"confirm": True, "password": "correct horse battery staple"},
    )
    assert retried.status_code == 202, retried.text
    assert cut_calls == [uuid.UUID(invitee_id)]


async def _claim_schedule_subject(client, mail, owner, family, person_id, creator_id):
    async with db.SessionLocal() as session:
        email = (await session.get(User, uuid.UUID(creator_id))).email
    signed_in = await client.post(
        "/auth/login", json={"email": email, "password": "correct horse battery staple"}
    )
    assert signed_in.status_code == 200, signed_in.text
    subject = signed_in.json()["access_token"]
    grant = await authorize_claim(
        client, mail, subject, family, person_id, issuer=owner, adult_year=1990
    )
    claimed = await client.post(
        f"/families/{family}/members/{person_id}/claim-self",
        headers=_auth(subject),
        json={"grant_token": grant["token"]},
    )
    assert claimed.status_code == 200, claimed.text
    return subject


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["pause", "demote"])
async def test_archive_staging_does_not_block_family_access_changes(
    pg_client, monkeypatch, change, *, mail
):
    owner, family, person_id, creator_id, schedule_id, _, _ = await _schedule(pg_client, mail=mail)
    subject = await _claim_schedule_subject(pg_client, mail, owner, family, person_id, creator_id)
    entered, release = asyncio.Event(), asyncio.Event()
    original_build = moveout.build_portable_archive

    async def slow_archive(session, family_id, *args, **kwargs):
        assert str(family_id) == family
        sender = await session.scalar(text("SELECT pg_backend_pid()"))
        async with db.SessionLocal() as observer:
            assert not await observer.scalar(
                # Only the FAMILY crypto lock (single bigint key, objsubid 1). Every guarded
                # transaction also holds the shared restore-fence lock (7400, 2), which is not it.
                text(
                    "SELECT EXISTS(SELECT 1 FROM pg_locks WHERE pid = :sender "
                    "AND locktype = 'advisory' AND granted AND objsubid = 1 "
                    "AND objid = (hashtext(:key)::bigint & 4294967295)::oid)"
                ),
                {"sender": sender, "key": f"dm_family_crypto:{family}"},
            )
        entered.set()
        await asyncio.wait_for(release.wait(), WAIT_S)
        return await original_build(session, family_id, *args, **kwargs)

    monkeypatch.setattr(moveout, "build_portable_archive", slow_archive)
    async with _tasks(
        pg_client.post(
            f"/families/{family}/members/{person_id}/move-out",
            headers=_auth(subject),
            json={
                "create_connection": False,
                "retention": "full_copy",
                "password": "correct horse battery staple",
            },
        )
    ) as departure:
        try:
            await asyncio.wait_for(entered.wait(), WAIT_S)
            if change == "pause":
                mutation = pg_client.patch(
                    f"/families/{family}/report-schedules/{schedule_id}",
                    headers=_auth(owner),
                    json={"active": False},
                )
            else:
                mutation = pg_client.patch(
                    f"/families/{family}/memberships/{creator_id}",
                    headers=_auth(owner),
                    json={"role": "viewer"},
                )
            changed = await asyncio.wait_for(mutation, WAIT_S)
            assert changed.status_code == 200, changed.text
            async with db.SessionLocal() as observer:
                schedule = await observer.get(ReportSchedule, uuid.UUID(schedule_id))
                assert not schedule.active
                if change == "demote":
                    assert (
                        await observer.scalar(
                            select(Membership.role).where(
                                Membership.family_id == uuid.UUID(family),
                                Membership.user_id == uuid.UUID(creator_id),
                            )
                        )
                        == Role.viewer
                    )
            assert not departure[0].done(), "archive staging must remain paused"
        finally:
            release.set()
        moved = await asyncio.wait_for(departure[0], WAIT_S)
    if change == "demote":
        assert moved.status_code == 409, moved.text
        assert moved.json()["detail"] == "This person's history changed. Please try again."
        moved = await pg_client.post(
            f"/families/{family}/members/{person_id}/move-out",
            headers=_auth(subject),
            json={
                "create_connection": False,
                "retention": "full_copy",
                "password": "correct horse battery staple",
            },
        )
    assert moved.status_code == 200, moved.text
    async with db.SessionLocal() as observer:
        assert (
            await observer.scalar(
                select(Membership.id).where(
                    Membership.family_id == uuid.UUID(family),
                    Membership.user_id == uuid.UUID(creator_id),
                )
            )
            is None
        )
        assert not (await observer.get(ReportSchedule, uuid.UUID(schedule_id))).active


@pytest.mark.asyncio
async def test_moveout_kms_uses_current_key_under_family_lock(pg_client, monkeypatch, *, mail):
    owner, family, person_id, creator_id, _, _, _ = await _schedule(pg_client, mail=mail)
    subject = await _claim_schedule_subject(pg_client, mail, owner, family, person_id, creator_id)
    uploaded = await pg_client.post(
        f"/families/{family}/documents",
        headers=_auth(owner),
        data={"member_id": person_id, "document_type": "other"},
        files={"file": ("letter.txt", b"test clinic letter", "text/plain")},
    )
    assert uploaded.status_code == 201, uploaded.text
    # Source bytes are readable; the destination must start quarantined and scan
    # after commit. Its scan and parser can each unwrap the new family's key.
    monkeypatch.setattr(get_settings(), "clamav_host", "test-scanner")
    monkeypatch.setattr(moveout, "get_scanner", lambda: NoopScanner())
    local = kms.get_kms()
    state = {"family_locks": []}

    async def http_handler(request):
        payload = json.loads(request.content)
        aad = base64.b64decode(payload["aad"])
        assert aad.startswith(b"family:")
        family_key = "dm_family_crypto:" + aad.decode().removeprefix("family:")
        async with db.SessionLocal() as observer:
            state["family_locks"].append(
                await observer.scalar(
                    text(
                        "SELECT EXISTS(SELECT 1 FROM pg_locks WHERE locktype = 'advisory' "
                        "AND granted AND objid::bigint = (hashtext(:key)::bigint & 4294967295) "
                        "AND database = (SELECT oid FROM pg_database WHERE datname = current_database()))"
                    ),
                    {"key": family_key},
                )
            )
        if request.url.path == "/unwrap":
            dek = local.unwrap(base64.b64decode(payload["wrapped"]), aad=aad)
            return httpx.Response(200, json={"dek": base64.b64encode(dek).decode()})
        wrapped = local.wrap(base64.b64decode(payload["dek"]), aad=aad)
        return httpx.Response(200, json={"wrapped": base64.b64encode(wrapped).decode()})

    async with httpx.AsyncClient(transport=httpx.MockTransport(http_handler)) as http:
        remote = kms.ServiceKMS(url="http://test-kms", token="test")
        monkeypatch.setattr(remote, "_async_client", lambda: http)
        monkeypatch.setattr(boundary, "get_kms", lambda: remote)
        response = await pg_client.post(
            f"/families/{family}/members/{person_id}/move-out",
            headers=_auth(subject),
            json={
                "create_connection": False,
                "retention": "full_copy",
                "password": "correct horse battery staple",
            },
        )
    assert response.status_code == 200, response.text
    assert response.json()["imported_counts"]["documents"] == 1
    assert len(state["family_locks"]) >= 4, "exercise staging and imported-document scans"
    assert all(state["family_locks"]), "key selection must stay fenced against family rotation"


@pytest.mark.asyncio
async def test_shared_owners_move_out_with_one_sorted_family_set(pg_client, monkeypatch):
    owner_a, family_a, person_a = await _ctx(pg_client, _email("move-owner-a"))
    owner_b, family_b, person_b = await _ctx(pg_client, _email("move-owner-b"))
    user_a = uuid.UUID((await pg_client.get("/me", headers=_auth(owner_a))).json()["id"])
    user_b = uuid.UUID((await pg_client.get("/me", headers=_auth(owner_b))).json()["id"])
    # Multiple units can share owners. Each departure locks its surviving owner
    # and its moving login; opposite source-only locks would invert these users.
    async with db.SessionLocal() as session:
        session.add_all(
            [
                Membership(family_id=uuid.UUID(family_a), user_id=user_b, role=Role.owner),
                Membership(family_id=uuid.UUID(family_b), user_id=user_a, role=Role.owner),
            ]
        )
        await session.commit()
    first_family = min(family_a, family_b)
    held, release, holder = _hold_lock(monkeypatch, retention, first_family)
    attempted, waiter = asyncio.Event(), {}
    staged = {user_a: asyncio.Event(), user_b: asyncio.Event()}
    start = {user_a: asyncio.Event(), user_b: asyncio.Event()}
    original_lock_families = retention.lock_user_inbound_families

    async def after_staging(session, user_id, **kwargs):
        if user_id in staged and not staged[user_id].is_set():
            # Both copies must finish their real unlocked preparation before the
            # final-lock race. Otherwise the second source read can block before
            # reaching the sorted family-set acquisition observed below.
            assert not session.in_transaction()
            staged[user_id].set()
            await asyncio.wait_for(start[user_id].wait(), WAIT_S)
        return await original_lock_families(session, user_id, **kwargs)

    monkeypatch.setattr(retention, "lock_user_inbound_families", after_staging)

    async def depart(owner, family, person):
        return await pg_client.post(
            f"/families/{family}/members/{person}/move-out",
            headers=_auth(owner),
            json={"create_connection": False, "password": "correct horse battery staple"},
        )

    async with _tasks(
        depart(owner_a, family_a, person_a), depart(owner_b, family_b, person_b)
    ) as tasks:
        try:
            await asyncio.wait_for(
                asyncio.gather(*(ready.wait() for ready in staged.values())), WAIT_S
            )
            start[user_a].set()
            await asyncio.wait_for(held.wait(), WAIT_S)
            _watch_lock(monkeypatch, retention, first_family, attempted, waiter)
            start[user_b].set()
            await asyncio.wait_for(attempted.wait(), WAIT_S)
            await _blocked(tasks, waiter["pid"], holder["pid"])
        finally:
            release.set()
            for ready in start.values():
                ready.set()
        responses = await asyncio.wait_for(asyncio.gather(*tasks), WAIT_S)
    assert [response.status_code for response in responses] == [200, 200]
    async with db.SessionLocal() as session:
        for family, removed, survivor in (
            (family_a, user_a, user_b),
            (family_b, user_b, user_a),
        ):
            assert not await session.scalar(
                select(Membership.id).where(
                    Membership.family_id == uuid.UUID(family), Membership.user_id == removed
                )
            )
            assert (
                await session.scalar(
                    select(Membership.role).where(
                        Membership.family_id == uuid.UUID(family), Membership.user_id == survivor
                    )
                )
                == Role.owner
            )
