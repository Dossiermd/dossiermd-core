from __future__ import annotations

import datetime
import json
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import event, select

import app.db as db
from app.config import get_settings
from app.models.audit import AuditLog
from app.models.erasure import ErasureRequest, ErasureSideEffect
from app.models.family import Family, FamilyMember, Membership, Role
from app.models.user import User
from tests.account_acceptance import valid_acceptance
from tests.capability_client import invite_post
from tests.claim_helpers import authorize_claim
from tests.erasure_helpers import _add_co_member, _add_member, _add_record, _auth, _ctx
from tests.recent_auth_cases import proof_headers
from tests.session_cases import forget_used_codes
from tests.window_counter import CountsInWindow

PW = "correct horse battery staple"


@pytest.mark.asyncio
@pytest.mark.parametrize("take_copy", [False, True])
async def test_leave_recovery_code_is_consumed_only_after_family_set_retry(
    client, monkeypatch, take_copy, *, mail
):
    from app.api.auth import _enc_totp
    from app.security import totp
    from app.services.inbound_mail import retention

    owner, unit = await _ctx(client, "recovery-cut-owner@example.com")
    subject = await _add_subject(client, owner, unit, "recovery-cut-subject@example.com", mail=mail)
    user_id = uuid.UUID((await client.get("/me", headers=_auth(subject))).json()["id"])
    recovery = totp.generate_recovery_codes(1)[0]
    async with db.SessionLocal() as session:
        user = await session.get(User, user_id)
        user.totp_enabled = True
        user.totp_secret = await _enc_totp("JBSWY3DPEHPK3PXP", user_id)
        user.totp_recovery = json.dumps([totp.hash_recovery_code(recovery)])
        await session.commit()

    locked = False
    discoveries = 0
    original_families = retention._user_family_ids
    original_lock = retention.acquire_family_crypto_lock

    async def growing_once(session, target):
        nonlocal discoveries
        families = await original_families(session, target)
        discoveries += 1
        return families if discoveries == 1 else families | {uuid.UUID(int=1)}

    async def lock_family(session, target, **kwargs):
        nonlocal locked
        locked = True
        return await original_lock(session, target, **kwargs)

    def guard_write(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("UPDATE users"):
            assert locked, "recovery preflight must not autoflush a user write before family locks"

    monkeypatch.setattr(retention, "_user_family_ids", growing_once)
    monkeypatch.setattr(retention, "acquire_family_crypto_lock", lock_family)
    engine = db.SessionLocal.kw["bind"].sync_engine
    event.listen(engine, "before_cursor_execute", guard_write)
    try:
        response = await client.post(
            f"/families/{unit}/leave",
            headers=_auth(subject),
            json={
                "password": PW,
                "totp_code": recovery,
                "stays": "everything",
                "take_copy": take_copy,
            },
        )
    finally:
        event.remove(engine, "before_cursor_execute", guard_write)
    assert response.status_code == 202, response.text
    assert discoveries == 4
    async with db.SessionLocal() as session:
        assert json.loads((await session.get(User, user_id)).totp_recovery) == []


@pytest.fixture(autouse=True)
def ledger_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "erasure_ledger_dir", str(tmp_path / "ledger"))


async def _self_member(client, token, unit_id):
    user_id = (await client.get("/me", headers=_auth(token))).json()["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    return next(m for m in members if m["user_id"] == user_id)


async def _add_subject(client, owner, unit, email, *, mail):
    """A plain invitation creates only a login; claim a person for the leave fixture."""
    co = await _add_co_member(client, owner, unit, email, mail=mail)
    member = await _add_member(client, owner, unit, email.split("@")[0])
    grant = await authorize_claim(
        client, mail, co, unit, member["id"], issuer=owner, adult_year=1990
    )
    claimed = await client.post(
        f"/families/{unit}/members/{member['id']}/claim-self",
        headers=_auth(co),
        json={"grant_token": grant["token"]},
    )
    assert claimed.status_code == 200, claimed.text
    return co


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["member", "viewer"])
@pytest.mark.parametrize(
    "stays", ["everything", "placeholder", "placeholder_hereditary", "nothing"]
)
@pytest.mark.parametrize("take_copy", [False, True])
async def test_leave_without_claimed_person(client, role, stays, take_copy, *, mail):
    owner, unit = await _ctx(client, "unclaimed-owner@example.com")
    co = await _add_co_member(client, owner, unit, "unclaimed-co@example.com", mail=mail)
    user_id = (await client.get("/me", headers=_auth(co))).json()["id"]
    if role == "viewer":
        demoted = await client.patch(
            f"/families/{unit}/memberships/{user_id}",
            json={"role": "viewer"},
            headers=_auth(owner),
        )
        assert demoted.status_code == 200, demoted.text
    before = (await client.get(f"/families/{unit}/members", headers=_auth(owner))).json()
    assert not any(m["user_id"] == user_id for m in before)
    response = await client.post(
        f"/families/{unit}/leave",
        json={"stays": stays, "take_copy": take_copy, "password": PW},
        headers=_auth(co),
    )
    if take_copy:
        assert response.status_code == 422, response.text
        assert response.json()["detail"] == {"code": "nothing_to_copy"}
    else:
        assert response.status_code == 202, response.text
        assert response.json() == {
            "request_id": None,
            "copy_family_id": None,
            "recovery_code": None,
            "new_family_id": response.json()["new_family_id"],
        }
        assert response.json()["new_family_id"] is not None
    access = await client.get(f"/families/{unit}/records", headers=_auth(co))
    assert access.status_code == (200 if take_copy else 403)
    after = (await client.get(f"/families/{unit}/members", headers=_auth(owner))).json()
    assert after == before
    assert (await client.get(f"/families/{unit}/notifications", headers=_auth(owner))).json() == []
    async with db.SessionLocal() as session:
        assert list((await session.execute(select(ErasureRequest))).scalars()) == []
        assert list((await session.execute(select(ErasureSideEffect))).scalars()) == []
        expected = {uuid.UUID(unit)}
        if not take_copy:
            expected.add(uuid.UUID(response.json()["new_family_id"]))
        assert {f.id for f in (await session.execute(select(Family))).scalars()} == expected
        leaves = list(
            (
                await session.execute(select(AuditLog).where(AuditLog.action == "family_leave"))
            ).scalars()
        )
        assert len(leaves) == (0 if take_copy else 1)
        if leaves:
            assert leaves[0].actor_id == user_id and leaves[0].resource is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stays", ["everything", "placeholder", "placeholder_hereditary", "nothing"]
)
async def test_leave_unclaimed_last_owner_requires_and_promotes_successor(client, stays, *, mail):
    owner, unit = await _ctx(client, "unclaimed-transfer-owner@example.com")
    co = await _add_co_member(client, owner, unit, "unclaimed-transfer-co@example.com", mail=mail)
    co_id = (await client.get("/me", headers=_auth(co))).json()["id"]
    owner_id = (await client.get("/me", headers=_auth(owner))).json()["id"]
    promoted = await client.patch(
        f"/families/{unit}/memberships/{co_id}", json={"role": "owner"}, headers=_auth(owner)
    )
    assert promoted.status_code == 200, promoted.text
    demoted = await client.patch(
        f"/families/{unit}/memberships/{owner_id}", json={"role": "member"}, headers=_auth(co)
    )
    assert demoted.status_code == 200, demoted.text
    body = {"stays": stays, "password": PW}
    rejected = await client.post(f"/families/{unit}/leave", json=body, headers=_auth(co))
    assert rejected.status_code == 422 and rejected.json()["detail"] == "new_owner_required"
    copy = await client.post(
        f"/families/{unit}/leave",
        json={**body, "take_copy": True, "new_owner_user_id": owner_id},
        headers=_auth(co),
    )
    assert copy.status_code == 422 and copy.json()["detail"] == {"code": "nothing_to_copy"}
    roster = (await client.get(f"/families/{unit}/memberships", headers=_auth(co))).json()
    assert next(m for m in roster if m["user_id"] == owner_id)["role"] == "member"
    accepted = await client.post(
        f"/families/{unit}/leave", json={**body, "new_owner_user_id": owner_id}, headers=_auth(co)
    )
    assert accepted.status_code == 202 and accepted.json()["request_id"] is None
    roster = (await client.get(f"/families/{unit}/memberships", headers=_auth(owner))).json()
    assert [(m["user_id"], m["role"]) for m in roster] == [(owner_id, "owner")]


@pytest.mark.asyncio
async def test_leave_unclaimed_sole_login_is_still_refused(client, *, mail):
    owner, unit = await _ctx(client, "unclaimed-sole-owner@example.com")
    co = await _add_co_member(client, owner, unit, "unclaimed-sole-co@example.com", mail=mail)
    co_id = (await client.get("/me", headers=_auth(co))).json()["id"]
    owner_id = (await client.get("/me", headers=_auth(owner))).json()["id"]
    promoted = await client.patch(
        f"/families/{unit}/memberships/{co_id}", json={"role": "owner"}, headers=_auth(owner)
    )
    assert promoted.status_code == 200, promoted.text
    removed = await client.delete(f"/families/{unit}/memberships/{owner_id}", headers=_auth(co))
    assert removed.status_code == 204, removed.text
    rejected = await client.post(
        f"/families/{unit}/leave", json={"stays": "nothing", "password": PW}, headers=_auth(co)
    )
    assert rejected.status_code == 409 and rejected.json()["detail"] == "sole_login"


@pytest.mark.asyncio
async def test_member_leaves_and_removes_everything(client, *, mail):
    owner, unit = await _ctx(client, "leave-owner@example.com")
    co = await _add_subject(client, owner, unit, "leaver@example.com", mail=mail)
    me = await _self_member(client, co, unit)
    await _add_record(client, co, unit, me["id"], "Leaver-Condition")
    resp = await client.post(
        f"/families/{unit}/leave", json={"stays": "nothing", "password": PW}, headers=_auth(co)
    )
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body["request_id"] and body["copy_family_id"] is None
    assert body["recovery_code"] is None
    assert (await client.get(f"/families/{unit}/records", headers=_auth(co))).status_code == 403
    titles = [
        r["title"]
        for r in (await client.get(f"/families/{unit}/records", headers=_auth(owner))).json()
    ]
    assert "Leaver-Condition" not in titles
    members = (await client.get(f"/families/{unit}/members", headers=_auth(owner))).json()
    assert me["id"] not in {m["id"] for m in members}
    progress = await client.get(f"/erasure-requests/{body['request_id']}", headers=_auth(co))
    assert progress.status_code == 200 and progress.json()["status"] == "completed"
    assert (
        await client.get(f"/erasure-requests/{body['request_id']}", headers=_auth(owner))
    ).status_code == 404
    actor_id = (await client.get("/me", headers=_auth(co))).json()["id"]
    async with db.SessionLocal() as session:
        audit = (
            await session.execute(select(AuditLog).where(AuditLog.action == "family_leave"))
        ).scalar_one()
        assert audit.family_id == uuid.UUID(unit)
        assert audit.actor_id == actor_id
        assert audit.reason == "Action recorded."
        assert audit.retention_class == "security"


@pytest.mark.asyncio
@pytest.mark.parametrize("take_copy", [False, True])
async def test_leave_everything_keeps_data_as_managed_person(client, take_copy, *, mail):
    owner, unit = await _ctx(client, "keep-owner@example.com")
    co = await _add_subject(client, owner, unit, "keeper@example.com", mail=mail)
    me = await _self_member(client, co, unit)
    await _add_record(client, co, unit, me["id"], "Kept-Condition")
    resp = await client.post(
        f"/families/{unit}/leave",
        json={"stays": "everything", "take_copy": take_copy, "password": PW},
        headers=_auth(co),
    )
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body["request_id"] is None
    assert bool(body["copy_family_id"]) == take_copy
    assert bool(body["recovery_code"]) == take_copy
    titles = [
        r["title"]
        for r in (await client.get(f"/families/{unit}/records", headers=_auth(owner))).json()
    ]
    assert "Kept-Condition" in titles
    members = (await client.get(f"/families/{unit}/members", headers=_auth(owner))).json()
    assert next(m for m in members if m["id"] == me["id"])["user_id"] is None
    assert (await client.get(f"/families/{unit}/records", headers=_auth(co))).status_code == 403
    notices = (await client.get(f"/families/{unit}/notifications", headers=_auth(owner))).json()
    assert [(n["kind"], n["member_id"], n["due_on"]) for n in notices] == [
        ("moved_out", me["id"], datetime.datetime.now(datetime.UTC).date().isoformat())
    ]
    if take_copy:
        copied = await client.get(f"/families/{body['copy_family_id']}/records", headers=_auth(co))
        assert copied.status_code == 200
        assert [r["title"] for r in copied.json()] == ["Kept-Condition"]


@pytest.mark.asyncio
@pytest.mark.parametrize("stays", ["everything", "placeholder"])
@pytest.mark.parametrize("take_copy", [False, True])
async def test_leave_last_owner_requires_and_promotes_new_owner(client, stays, take_copy, *, mail):
    owner, unit = await _ctx(client, "last-owner@example.com")
    co = await _add_subject(client, owner, unit, "heir@example.com", mail=mail)
    body = {"stays": stays, "take_copy": take_copy, "password": PW}
    no_heir = await client.post(f"/families/{unit}/leave", json=body, headers=_auth(owner))
    assert no_heir.status_code == 422 and no_heir.json()["detail"] == "new_owner_required"
    assert (await client.get(f"/families/{unit}/records", headers=_auth(owner))).status_code == 200
    heir_id = (await client.get("/me", headers=_auth(co))).json()["id"]
    ok = await client.post(
        f"/families/{unit}/leave", json={**body, "new_owner_user_id": heir_id}, headers=_auth(owner)
    )
    assert ok.status_code == 202, ok.text
    roles = (await client.get(f"/families/{unit}/memberships", headers=_auth(co))).json()
    assert [(r["user_id"], r["role"]) for r in roles] == [(heir_id, "owner")]


@pytest.mark.asyncio
@pytest.mark.parametrize("owner_state", ["suspended", "pending_erasure"])
@pytest.mark.parametrize("take_copy", [False, True])
async def test_leave_requires_successor_when_other_owner_cannot_survive(
    client, owner_state, take_copy, *, mail
):
    owner, unit = await _ctx(client, "surviving-leave-owner@example.com")
    other = await _add_co_member(
        client, owner, unit, "unavailable-leave-owner@example.com", mail=mail
    )
    heir = await _add_co_member(
        client, owner, unit, "surviving-leave-member@example.com", mail=mail
    )
    owner_id = uuid.UUID((await client.get("/me", headers=_auth(owner))).json()["id"])
    other_id = uuid.UUID((await client.get("/me", headers=_auth(other))).json()["id"])
    heir_id = uuid.UUID((await client.get("/me", headers=_auth(heir))).json()["id"])
    async with db.SessionLocal() as session:
        other_membership = await session.scalar(
            select(Membership).where(Membership.user_id == other_id)
        )
        other_membership.role = Role.owner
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

    body = {"stays": "everything", "take_copy": take_copy, "password": PW}
    rejected = await client.post(f"/families/{unit}/leave", json=body, headers=_auth(owner))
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

    accepted = await client.post(
        f"/families/{unit}/leave",
        json={**body, "new_owner_user_id": str(heir_id)},
        headers=_auth(owner),
    )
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
        assert not await session.scalar(
            select(Membership.id).where(
                Membership.family_id == uuid.UUID(unit), Membership.user_id == owner_id
            )
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("candidate", ["self", "foreign", "missing"])
async def test_leave_rejects_new_owner_outside_remaining_memberships(client, candidate, *, mail):
    owner, unit = await _ctx(client, "invalid-owner@example.com")
    await _add_subject(client, owner, unit, "invalid-co@example.com", mail=mail)
    if candidate == "self":
        token = owner
    elif candidate == "foreign":
        token, _ = await _ctx(client, "foreign-owner@example.com")
    successor = (
        str(uuid.uuid4())
        if candidate == "missing"
        else (await client.get("/me", headers=_auth(token))).json()["id"]
    )
    resp = await client.post(
        f"/families/{unit}/leave",
        json={
            "stays": "nothing",
            "take_copy": True,
            "new_owner_user_id": successor,
            "password": PW,
        },
        headers=_auth(owner),
    )
    assert resp.status_code == 422, resp.text
    assert (await client.get(f"/families/{unit}/records", headers=_auth(owner))).status_code == 200
    async with db.SessionLocal() as session:
        assert list((await session.execute(select(ErasureRequest))).scalars()) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["member", "viewer"])
async def test_leave_non_owner_cannot_grant_ownership(client, role, *, mail):
    owner, unit = await _ctx(client, "promotion-owner@example.com")
    co = await _add_subject(client, owner, unit, "promotion-co@example.com", mail=mail)
    target = await _add_subject(client, owner, unit, "promotion-target@example.com", mail=mail)
    target_id = (await client.get("/me", headers=_auth(target))).json()["id"]
    if role == "viewer":
        user_id = (await client.get("/me", headers=_auth(co))).json()["id"]
        demoted = await client.patch(
            f"/families/{unit}/memberships/{user_id}", json={"role": role}, headers=_auth(owner)
        )
        assert demoted.status_code == 200, demoted.text
    response = await client.post(
        f"/families/{unit}/leave",
        json={"stays": "everything", "new_owner_user_id": target_id, "password": PW},
        headers=_auth(co),
    )
    assert response.status_code == 403, response.text
    roster = (await client.get(f"/families/{unit}/memberships", headers=_auth(owner))).json()
    assert len(roster) == 3
    assert next(r for r in roster if r["user_id"] == target_id)["role"] == "member"


@pytest.mark.asyncio
async def test_sole_login_gets_409(client):
    owner, unit = await _ctx(client, "alone@example.com")
    resp = await client.post(
        f"/families/{unit}/leave", json={"stays": "nothing", "password": PW}, headers=_auth(owner)
    )
    assert resp.status_code == 409 and resp.json()["detail"] == "sole_login"


@pytest.mark.asyncio
async def test_leave_wrong_password_changes_nothing(client, *, mail):
    owner, unit = await _ctx(client, "pw-owner@example.com")
    co = await _add_subject(client, owner, unit, "pw-co@example.com", mail=mail)
    resp = await client.post(
        f"/families/{unit}/leave",
        json={"stays": "nothing", "password": "wrong"},
        headers=_auth(co),
    )
    assert resp.status_code == 400
    assert resp.json()["detail"] == "current password is incorrect"
    assert (await client.get(f"/families/{unit}/records", headers=_auth(co))).status_code == 200
    async with db.SessionLocal() as session:
        assert list((await session.execute(select(ErasureRequest))).scalars()) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [429, 503])
async def test_a_suppressed_invite_start_is_logged_not_silent(
    client, status, monkeypatch, caplog, *, mail
):
    """A start the budget refuses answers the same 202 and mails nothing, so a test that then
    finds no code (``code_invalid`` in ``test_leave_wrong_password_changes_nothing``, seen only on
    loaded runners) had no way to say why. The refusal must leave a trace: status and code only."""
    from fastapi import HTTPException

    from app.services import invitation_proof

    owner, unit = await _ctx(client, "quiet-owner@example.com")
    invite = await client.post(
        f"/units/{unit}/invitations",
        json={"email": "quiet-co@example.com", "role": "member"},
        headers=_auth(owner),
    )
    assert invite.status_code == 201, invite.text

    async def refuse(intent):
        raise HTTPException(status, {"code": "budget_refused", "message": "no"})

    monkeypatch.setattr(invitation_proof, "reserve_email", refuse)
    with caplog.at_level("WARNING", logger="dossiermd.auth"):
        started = await invite_post(
            client,
            "/auth/register-and-accept",
            invite.json()["token"],
            {
                "acceptance": valid_acceptance(),
                "password": "correct horse battery staple",
                "display_name": "quiet-co",
                "country": "GB",
            },
        )
    await mail.flush()
    assert started.status_code == 202
    assert not [m for m in mail.to("quiet-co@example.com") if "code:" in m["subject"]]
    line = next(
        r.getMessage() for r in caplog.records if "invite start suppressed" in r.getMessage()
    )
    assert f"status={status} code=budget_refused kind=join" in line
    assert "quiet-co@example.com" not in caplog.text


@pytest.mark.asyncio
async def test_leave_take_copy_lands_slice_before_purge(client, *, mail):
    owner, unit = await _ctx(client, "copy-owner@example.com")
    co = await _add_subject(client, owner, unit, "copier@example.com", mail=mail)
    me = await _self_member(client, co, unit)
    await _add_record(client, co, unit, me["id"], "Copied-Condition")
    owner_self = await _self_member(client, owner, unit)
    await _add_record(client, owner, unit, owner_self["id"], "Owner-Condition")
    resp = await client.post(
        f"/families/{unit}/leave",
        json={"stays": "nothing", "take_copy": True, "password": PW},
        headers=_auth(co),
    )
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body["request_id"] and body["copy_family_id"] and body["recovery_code"]
    copied = await client.get(f"/families/{body['copy_family_id']}/records", headers=_auth(co))
    assert copied.status_code == 200
    assert [r["title"] for r in copied.json()] == ["Copied-Condition"]
    remaining = (await client.get(f"/families/{unit}/records", headers=_auth(owner))).json()
    assert [r["title"] for r in remaining] == ["Owner-Condition"]
    assert (await client.get(f"/units/{unit}/connections", headers=_auth(owner))).json() == []
    backup = await client.get(
        f"/families/{body['copy_family_id']}/backup",
        headers=await proof_headers(client, _auth(co), body["copy_family_id"]),
    )
    assert backup.status_code == 200 and backup.headers["content-type"] == "application/zip"


@pytest.mark.asyncio
@pytest.mark.parametrize("stays", ["placeholder", "placeholder_hereditary"])
@pytest.mark.parametrize("take_copy", [False, True])
async def test_leave_placeholder_retention_and_owner_notice(client, stays, take_copy, *, mail):
    owner, unit = await _ctx(client, "placeholder-owner@example.com")
    co = await _add_subject(client, owner, unit, "placeholder-co@example.com", mail=mail)
    me = await _self_member(client, co, unit)
    for title, hereditary in (("Ordinary", False), ("Hereditary", True)):
        added = await client.post(
            f"/families/{unit}/records",
            json={
                "member_id": me["id"],
                "record_type": "condition",
                "title": title,
                "is_hereditary": hereditary,
            },
            headers=_auth(co),
        )
        assert added.status_code == 201, added.text
    resp = await client.post(
        f"/families/{unit}/leave",
        json={"stays": stays, "take_copy": take_copy, "password": PW},
        headers=_auth(co),
    )
    assert resp.status_code == 202, resp.text
    assert resp.json()["request_id"]
    members = (await client.get(f"/families/{unit}/members", headers=_auth(owner))).json()
    retained = next(m for m in members if m["id"] == me["id"])
    assert retained["display_name"] == "placeholder-co" and retained["user_id"] is None
    records = (await client.get(f"/families/{unit}/records", headers=_auth(owner))).json()
    assert [r["title"] for r in records] == (
        ["Hereditary"] if stays == "placeholder_hereditary" else []
    )
    notices = (await client.get(f"/families/{unit}/notifications", headers=_auth(owner))).json()
    assert [(n["kind"], n["member_id"]) for n in notices] == [("moved_out", me["id"])]


@pytest.mark.asyncio
@pytest.mark.parametrize("configured", [False, True])
@pytest.mark.parametrize("take_copy", [False, True])
async def test_leave_nothing_owner_notice_is_email_only(
    client, monkeypatch, configured, take_copy, *, mail
):
    from app.services.erasure.outbox import NOTICE_TEMPLATES

    owner, unit = await _ctx(client, "notice-owner@example.com")
    co = await _add_subject(client, owner, unit, "notice-co@example.com", mail=mail)
    owner_id = (await client.get("/me", headers=_auth(owner))).json()["id"]
    settings = get_settings()
    monkeypatch.setattr(settings, "email_backend", "smtp" if configured else "console")
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com" if configured else "")
    sender = SimpleNamespace(send=AsyncMock())
    monkeypatch.setattr("app.services.email.get_email_sender", lambda: sender)
    resp = await client.post(
        f"/families/{unit}/leave",
        json={"stays": "nothing", "take_copy": take_copy, "password": PW},
        headers=_auth(co),
    )
    assert resp.status_code == 202, resp.text
    assert (await client.get(f"/families/{unit}/notifications", headers=_auth(owner))).json() == []
    async with db.SessionLocal() as session:
        notices = list(
            (
                await session.execute(
                    select(ErasureSideEffect).where(ErasureSideEffect.kind == "notice")
                )
            ).scalars()
        )
        assert len(notices) == 1 and notices[0].completed_at is not None
        assert notices[0].payload == {"user_id": owner_id, "template": "member_left"}
    if configured:
        subject, text = NOTICE_TEMPLATES["member_left"]
        sender.send.assert_awaited_once_with(
            to="notice-owner@example.com", subject=subject, text=text
        )
    else:
        sender.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_leave_totp_required_before_copy_or_cut(client, *, mail):
    from tests.test_twofa import _code

    owner, unit = await _ctx(client, "totp-owner@example.com")
    co = await _add_subject(client, owner, unit, "totp-co@example.com", mail=mail)
    setup = await client.post(
        "/auth/2fa/setup",
        headers=_auth(co),
        json={"current_password": "correct horse battery staple"},
    )
    assert setup.status_code == 200, setup.text
    secret = setup.json()["secret"]
    enabled = await client.post(
        "/auth/2fa/enable",
        json={"code": _code(secret), "current_password": "correct horse battery staple"},
        headers=_auth(co),
    )
    assert enabled.status_code == 200, enabled.text
    co = enabled.json()["session"]["access_token"]  # the enable ended the old pair
    body = {"stays": "nothing", "take_copy": True, "password": PW}
    for code, detail in (
        (None, "two-factor code is required"),
        ("invalid", "invalid two-factor code"),
    ):
        rejected = await client.post(
            f"/families/{unit}/leave", json={**body, "totp_code": code}, headers=_auth(co)
        )
        assert rejected.status_code == 400 and rejected.json()["detail"] == detail
        assert (await client.get(f"/families/{unit}/records", headers=_auth(co))).status_code == 200
        async with db.SessionLocal() as session:
            assert [f.id for f in (await session.execute(select(Family))).scalars()] == [
                uuid.UUID(unit)
            ]
            assert list((await session.execute(select(ErasureRequest))).scalars()) == []
    await forget_used_codes()
    accepted = await client.post(
        f"/families/{unit}/leave", json={**body, "totp_code": _code(secret)}, headers=_auth(co)
    )
    assert accepted.status_code == 202, accepted.text


@pytest.mark.asyncio
async def test_leave_copy_failure_rolls_back_owner_promotion_and_new_family(
    client, monkeypatch, *, mail
):
    from app.api import erasure
    from app.services.moveout import MoveOutError, move_out_member

    owner, unit = await _ctx(client, "rollback-owner@example.com")
    co = await _add_subject(client, owner, unit, "rollback-co@example.com", mail=mail)
    heir_id = (await client.get("/me", headers=_auth(co))).json()["id"]

    async def fail_after_copy(*args, **kwargs):
        await move_out_member(*args, **kwargs)
        raise MoveOutError(409, "copy failed")

    monkeypatch.setattr(erasure, "move_out_member", fail_after_copy, raising=False)
    resp = await client.post(
        f"/families/{unit}/leave",
        json={"stays": "nothing", "take_copy": True, "new_owner_user_id": heir_id, "password": PW},
        headers=_auth(owner),
    )
    assert resp.status_code == 409 and resp.json()["detail"] == "copy failed"
    roster = (await client.get(f"/families/{unit}/memberships", headers=_auth(owner))).json()
    assert next(r for r in roster if r["user_id"] == heir_id)["role"] == "member"
    async with db.SessionLocal() as session:
        assert [f.id for f in (await session.execute(select(Family))).scalars()] == [
            uuid.UUID(unit)
        ]
        assert list((await session.execute(select(ErasureRequest))).scalars()) == []
        assert (
            list(
                (
                    await session.execute(select(AuditLog).where(AuditLog.action == "family_leave"))
                ).scalars()
            )
            == []
        )


@pytest.mark.asyncio
async def test_leave_async_cut_is_committed_before_wake_and_pending_person_is_gone(client, *, mail):
    from app.deps import get_dispatcher
    from app.main import app
    from app.services.erasure.engine import run_due_erasures
    from app.tasks import ArqDispatcher

    owner, unit = await _ctx(client, "async-owner@example.com")
    co = await _add_subject(client, owner, unit, "async-co@example.com", mail=mail)
    me = await _self_member(client, co, unit)

    async def enqueue(*args, **kwargs):
        async with db.SessionLocal() as session:
            person = await session.get(FamilyMember, uuid.UUID(me["id"]))
            assert person.user_id is None and person.erasure_requested_at is not None
            assert (await session.execute(select(ErasureRequest))).scalar_one().status == "accepted"

    app.dependency_overrides[get_dispatcher] = lambda: ArqDispatcher(
        SimpleNamespace(enqueue_job=enqueue)
    )
    resp = await client.post(
        f"/families/{unit}/leave", json={"stays": "placeholder", "password": PW}, headers=_auth(co)
    )
    assert resp.status_code == 202, resp.text
    assert (
        await client.get(f"/families/{unit}/members/{me['id']}", headers=_auth(owner))
    ).status_code == 404
    second = await client.post(
        f"/families/{unit}/leave", json={"stays": "nothing", "password": PW}, headers=_auth(co)
    )
    assert second.status_code == 403
    assert await run_due_erasures() == 1
    progress = await client.get(f"/erasure-requests/{resp.json()['request_id']}", headers=_auth(co))
    assert progress.json()["status"] == "completed"


@pytest.mark.asyncio
async def test_leave_shares_reauthentication_rate_limit_with_erase(
    client, memory_auth_policy, *, mail
):
    owner, unit = await _ctx(client, "limit-owner@example.com")
    co = await _add_subject(client, owner, unit, "limit-co@example.com", mail=mail)
    heir_id = (await client.get("/me", headers=_auth(co))).json()["id"]

    # Five misses start a 2 s wait in the first-failure-anchored 900 s ledger.
    for _ in range(5):
        failed = await client.post(
            f"/families/{unit}/erase",
            json={"confirm": "DELETE", "password": "wrong"},
            headers=_auth(owner),
        )
        assert failed.status_code == 400
        assert failed.json()["detail"] == "current password is incorrect"
    leave = await client.post(
        f"/families/{unit}/leave",
        json={"stays": "nothing", "new_owner_user_id": heir_id, "password": PW},
        headers=_auth(owner),
    )
    assert leave.status_code == 429 and leave.headers["retry-after"] == "2"
    memory_auth_policy.advance(1)
    still_waiting = await client.post(
        f"/families/{unit}/erase",
        json={"confirm": "DELETE", "password": PW},
        headers=_auth(owner),
    )
    assert still_waiting.status_code == 429 and still_waiting.headers["retry-after"] == "1"
    assert (
        await client.get(f"/families/{unit}/memberships", headers=_auth(owner))
    ).status_code == 200


@pytest.mark.asyncio
async def test_leave_publishes_changes_after_commit(client, *, mail):
    import json

    from app.deps import get_redis
    from app.main import app

    owner, unit = await _ctx(client, "realtime-owner@example.com")
    co = await _add_subject(client, owner, unit, "realtime-co@example.com", mail=mail)
    me = await _self_member(client, co, unit)
    events = []

    class Redis(CountsInWindow):
        async def incr(self, key):
            return 1

        async def expire(self, key, seconds, *, nx=False):
            return True

        async def publish(self, channel, payload):
            async with db.SessionLocal() as session:
                member = await session.get(FamilyMember, uuid.UUID(me["id"]))
                assert member is not None and member.user_id is None
            events.append((channel, json.loads(payload)))

    app.dependency_overrides[get_redis] = Redis
    response = await client.post(
        f"/families/{unit}/leave", json={"stays": "everything", "password": PW}, headers=_auth(co)
    )
    assert response.status_code == 202, response.text
    assert events == [
        (f"mm:events:{unit}", {"family_id": unit, "resource": resource})
        for resource in ("notifications", "members", "links", "tree", "family-history")
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stays", ["everything", "placeholder", "placeholder_hereditary", "nothing"]
)
@pytest.mark.parametrize("take_copy", [False, True])
async def test_subject_departure_still_works_with_login_protection(client, mail, stays, take_copy):
    from tests.claim_helpers import claim_case, issue_grant, person_url

    case = await claim_case(client, mail)
    grant = await issue_grant(client, case)
    assert (
        await client.post(
            person_url(case) + "/claim-self",
            headers=_auth(case["claimant"]),
            json={"grant_token": grant["token"]},
        )
    ).status_code == 200
    await _add_record(client, case["claimant"], case["fid"], case["mid"], "Subject history")
    # Extra selectors supplied by an old/malicious client cannot redirect self departure.
    owner_uid = (await client.get("/me", headers=_auth(case["owner"]))).json()["id"]
    owner_person = await _self_member(client, case["owner"], case["fid"])
    response = await client.post(
        f"/families/{case['fid']}/leave",
        headers=_auth(case["claimant"]),
        json={
            "password": PW,
            "stays": stays,
            "take_copy": take_copy,
            "member_id": owner_person["id"],
            "user_id": owner_uid,
        },
    )
    assert response.status_code == 202, response.text
    roster = (
        await client.get(f"/families/{case['fid']}/memberships", headers=_auth(case["owner"]))
    ).json()
    assert [row["user_id"] for row in roster] == [owner_uid]
    people = (
        await client.get(f"/families/{case['fid']}/members", headers=_auth(case["owner"]))
    ).json()
    assert next(p for p in people if p["id"] == owner_person["id"])["user_id"] == owner_uid
    records = (
        await client.get(f"/families/{case['fid']}/records", headers=_auth(case["owner"]))
    ).json()
    assert [r["title"] for r in records] == (["Subject history"] if stays == "everything" else [])
    if take_copy:
        assert response.json()["recovery_code"]
        new_fid = response.json()["copy_family_id"]
        copy = await client.get(f"/families/{new_fid}/records", headers=_auth(case["claimant"]))
        assert copy.status_code == 200 and [r["title"] for r in copy.json()] == ["Subject history"]
        assert (
            await client.get(f"/families/{new_fid}/records", headers=_auth(case["owner"]))
        ).status_code == 403
