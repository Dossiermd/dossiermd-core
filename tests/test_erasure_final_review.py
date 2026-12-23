"""Regressions for the final erasure review's five findings."""

import datetime
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import event, select
from sqlalchemy.dialects import postgresql

from app import db
from app.deps import get_dispatcher
from app.main import app
from app.models.audit import AuditAction, AuditLog
from app.models.erasure import ErasureRequest
from app.models.family import Family, FamilyMember, Membership, Role
from app.models.family_key import FamilyKey
from app.models.user import User
from app.services.erasure import engine
from app.services.erasure.cut import cut_person, new_request
from app.tasks import ArqDispatcher
from tests.erasure_helpers import _add_co_member, _auth, _ctx

PASSWORD = "correct horse battery staple"
STAYS = ["everything", "placeholder_hereditary", "placeholder", "nothing"]


@pytest.fixture(autouse=True)
def isolated_erasure(client, tmp_path, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "erasure_ledger_dir", str(tmp_path / "ledger"))
    app.dependency_overrides[get_dispatcher] = lambda: ArqDispatcher(
        SimpleNamespace(enqueue_job=AsyncMock())
    )


async def _shared(client, *, mail):
    owner, fid = await _ctx(client, "final-owner@example.com")
    other = await _add_co_member(client, owner, fid, "final-other@example.com", mail=mail)
    uid = uuid.UUID((await client.get("/me", headers=_auth(owner))).json()["id"])
    other_id = uuid.UUID((await client.get("/me", headers=_auth(other))).json()["id"])
    return owner, uuid.UUID(fid), uid, other_id


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["close", "leave"])
@pytest.mark.parametrize("stays", STAYS)
async def test_departure_with_only_suspended_survivor_preserves_family(
    client, path, stays, *, mail
):
    owner, fid, uid, other_id = await _shared(client, mail=mail)
    async with db.SessionLocal() as session:
        (await session.get(User, other_id)).is_active = False
        mid = await session.scalar(
            select(FamilyMember.id).where(
                FamilyMember.family_id == fid, FamilyMember.user_id == uid
            )
        )
        await session.commit()
    if path == "close":
        preview = await client.get("/auth/close-account/preview", headers=_auth(owner))
        assert preview.status_code == 200
        shared = preview.json()["shared"]
        assert preview.json()["erase"] == [] and len(shared) == 1
        assert shared[0]["candidates"] == []
        assert shared[0]["is_last_owner"] is False
        assert shared[0]["left_without_owner"] is True
        response = await client.post(
            "/auth/close-account",
            headers=_auth(owner),
            json={
                "confirm": True,
                "password": PASSWORD,
                "shared_families": [
                    {"family_id": f["family_id"], "stays": stays, "accept_no_owner": True}
                    for f in shared
                ],
            },
        )
    else:
        response = await client.post(
            f"/families/{fid}/leave",
            headers=_auth(owner),
            json={"password": PASSWORD, "stays": stays, "accept_no_owner": True},
        )
    assert response.status_code == 202, response.text
    async with db.SessionLocal() as session:
        survivor = await session.scalar(
            select(Membership).where(Membership.family_id == fid, Membership.user_id == other_id)
        )
        assert survivor.role == Role.owner
        assert (await session.get(Family, fid)).erasure_requested_at is None
        assert await session.scalar(select(FamilyKey.id).where(FamilyKey.family_id == fid))
        assert not await session.scalar(
            select(Membership.id).where(Membership.family_id == fid, Membership.user_id == uid)
        )
        audits = list(
            await session.scalars(
                select(AuditLog).where(
                    AuditLog.family_id == fid, AuditLog.action == AuditAction.membership_role_change
                )
            )
        )
        assert len(audits) == 1 and audits[0].resource == str(other_id)
        if stays != "everything":
            child = await session.scalar(
                select(ErasureRequest).where(
                    ErasureRequest.scope == "person", ErasureRequest.target_member_id == mid
                )
            )
            assert child.options == {"stays": stays}
    await engine.run_due_erasures()
    await engine.run_due_erasures()
    async with db.SessionLocal() as session:
        assert await session.get(Family, fid) is not None
        member = await session.get(FamilyMember, mid)
        assert (member is None) == (stays == "nothing")
        if member is not None:
            assert member.user_id is None and member.erasure_requested_at is None
        if path == "close":
            assert await session.get(User, uid) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["close", "leave"])
async def test_active_successor_still_requires_explicit_choice(client, path, *, mail):
    owner, fid, uid, _ = await _shared(client, mail=mail)
    preview = await client.get("/auth/close-account/preview", headers=_auth(owner))
    assert preview.json()["shared"][0]["is_last_owner"] is True
    assert len(preview.json()["shared"][0]["candidates"]) == 1
    if path == "close":
        response = await client.post(
            "/auth/close-account",
            headers=_auth(owner),
            json={
                "confirm": True,
                "password": PASSWORD,
                "shared_families": [{"family_id": str(fid), "stays": "nothing"}],
            },
        )
    else:
        response = await client.post(
            f"/families/{fid}/leave",
            headers=_auth(owner),
            json={
                "password": PASSWORD,
                "stays": "nothing",
            },
        )
    assert response.status_code == 422 and response.json()["detail"] == "new_owner_required"
    async with db.SessionLocal() as session:
        assert (await session.get(User, uid)).is_active
        assert not await session.scalar(select(ErasureRequest.id))


@pytest.mark.asyncio
async def test_login_cut_uses_no_key_update_user_lock(client, *, mail):
    owner, _, _, _ = await _shared(client, mail=mail)
    clauses = []

    def track_sql(connection, cursor, statement, parameters, context, executemany):
        if context.compiled is None:
            return
        query = context.compiled.statement
        if (
            getattr(query, "_for_update_arg", None) is not None
            and "password_hash" in query.selected_columns.keys()
            and any(getattr(table, "name", None) == "users" for table in query.get_final_froms())
        ):
            clauses.append(str(query.compile(dialect=postgresql.dialect())))

    sql_engine = db.SessionLocal.kw["bind"].sync_engine
    event.listen(sql_engine, "before_cursor_execute", track_sql)
    try:
        response = await client.post(
            "/auth/close-account",
            headers=_auth(owner),
            json={"confirm": True, "password": "correct horse battery staple"},
        )
        assert response.status_code == 202, response.text
    finally:
        event.remove(sql_engine, "before_cursor_execute", track_sql)
    assert len(clauses) == 1
    assert "FOR NO KEY UPDATE" in clauses[0] and "NOWAIT" not in clauses[0]


async def _pending_person(client, stays, *, mail):
    owner, fid, uid, other_id = await _shared(client, mail=mail)
    async with db.SessionLocal() as session:
        member = await session.scalar(
            select(FamilyMember).where(FamilyMember.family_id == fid, FamilyMember.user_id == uid)
        )
        member.erasure_requested_at = datetime.datetime.now(datetime.UTC)
        child = await new_request(
            session,
            scope="person",
            via="owner",
            requested_by=other_id,
            target_family_id=fid,
            target_member_id=member.id,
            target_user_id=uid,
            options={"stays": stays},
        )
        child_id, mid = child.id, member.id
        await session.commit()
    return owner, fid, uid, other_id, mid, child_id


@pytest.mark.asyncio
@pytest.mark.parametrize("existing,requested", [(a, b) for a in STAYS for b in STAYS])
async def test_pending_person_reuse_preserves_subject_choice(client, existing, requested, *, mail):
    owner, fid, uid, other_id, mid, child_id = await _pending_person(client, existing, mail=mail)
    response = await client.post(
        f"/families/{fid}/leave",
        headers=_auth(owner),
        json={
            "password": PASSWORD,
            "stays": requested,
            "new_owner_user_id": str(other_id),
        },
    )
    weaker = STAYS.index(existing) < STAYS.index(requested)
    assert response.status_code == (409 if weaker else 202), response.text
    if weaker:
        assert response.json()["detail"] == "erasure_pending"
    else:
        assert response.json()["request_id"] == str(child_id)
    async with db.SessionLocal() as session:
        child = await session.get(ErasureRequest, child_id)
        assert child.options == {"stays": existing} and child.parent_id is None
        assert len(list(await session.scalars(select(ErasureRequest)))) == 1
        assert ((await session.get(FamilyMember, mid)).user_id == uid) == weaker
        assert (
            bool(
                await session.scalar(
                    select(Membership.id).where(
                        Membership.family_id == fid, Membership.user_id == uid
                    )
                )
            )
            == weaker
        )
        if weaker:
            assert (
                await session.scalar(
                    select(Membership).where(
                        Membership.family_id == fid, Membership.user_id == other_id
                    )
                )
            ).role == Role.member


@pytest.mark.asyncio
async def test_close_rejects_weaker_pending_person_without_deactivating_login(client, *, mail):
    owner, fid, uid, other_id, mid, child_id = await _pending_person(
        client, "placeholder_hereditary", mail=mail
    )
    response = await client.post(
        "/auth/close-account",
        headers=_auth(owner),
        json={
            "confirm": True,
            "password": PASSWORD,
            "shared_families": [
                {"family_id": str(fid), "stays": "nothing", "new_owner_user_id": str(other_id)}
            ],
        },
    )
    assert response.status_code == 409 and response.json()["detail"] == "erasure_pending"
    async with db.SessionLocal() as session:
        assert (await session.get(User, uid)).is_active
        assert (await session.get(FamilyMember, mid)).user_id == uid
        assert (await session.get(ErasureRequest, child_id)).parent_id is None
        assert len(list(await session.scalars(select(ErasureRequest)))) == 1
        assert (
            await session.scalar(
                select(Membership).where(
                    Membership.family_id == fid, Membership.user_id == other_id
                )
            )
        ).role == Role.member


@pytest.mark.asyncio
async def test_pending_everything_leave_promotes_successor_once(client, *, mail):
    owner, fid, _, other_id, _, _ = await _pending_person(client, "nothing", mail=mail)
    response = await client.post(
        f"/families/{fid}/leave",
        headers=_auth(owner),
        json={
            "password": PASSWORD,
            "stays": "everything",
            "new_owner_user_id": str(other_id),
        },
    )
    assert response.status_code == 202, response.text
    async with db.SessionLocal() as session:
        audits = list(
            await session.scalars(
                select(AuditLog).where(
                    AuditLog.family_id == fid,
                    AuditLog.action == AuditAction.membership_role_change,
                    AuditLog.resource == str(other_id),
                )
            )
        )
        assert len(audits) == 1


@pytest.mark.asyncio
async def test_reused_child_wakes_parent_linked_after_worker_load(client, monkeypatch, *, mail):
    _, fid, uid, _, _, child_id = await _pending_person(client, "placeholder", mail=mail)
    now = datetime.datetime.now(datetime.UTC)
    later = now + datetime.timedelta(hours=1)
    parent_ids, locks, cut_locks = [], [], []
    execute = engine.execute_request

    def track_sql(connection, cursor, statement, parameters, context, executemany):
        if context.compiled is None:
            return
        query = context.compiled.statement
        if getattr(query, "_for_update_arg", None) is not None and any(
            getattr(table, "name", None) == "erasure_requests" for table in query.get_final_froms()
        ):
            locks.append(str(query.compile(dialect=postgresql.dialect())))

    async def link_after_worker_load(session, req):
        assert req.id == child_id and req.parent_id is None
        async with db.SessionLocal() as closing:
            parent = await new_request(
                closing, scope="login", via="self", requested_by=uid, target_user_id=uid
            )
            parent.next_attempt_at = later
            (await closing.get(User, uid)).is_active = False
            locks.clear()  # Exclude the worker's separately committed claim lock.
            reused = await cut_person(
                closing,
                fid,
                user_id=uid,
                stays="placeholder",
                new_owner_user_id=None,
                via="self",
                actor_id=str(uid),
                parent_id=parent.id,
            )
            assert reused.id == child_id
            parent_ids.append(parent.id)
            await closing.commit()
            cut_locks.extend(locks)  # Not the worker's own holds on its claim.
        assert req.parent_id is None  # The worker still holds its originally loaded row.
        return await execute(session, req)

    monkeypatch.setattr(engine, "execute_request", link_after_worker_load)
    sql_engine = db.SessionLocal.kw["bind"].sync_engine
    event.listen(sql_engine, "before_cursor_execute", track_sql)
    try:
        assert await engine.run_due_erasures(now=now) == 1
    finally:
        event.remove(sql_engine, "before_cursor_execute", track_sql)
    async with db.SessionLocal() as session:
        child = await session.get(ErasureRequest, child_id)
        parent = await session.get(ErasureRequest, parent_ids[0])
        assert child.status == "completed" and child.parent_id == parent.id
        assert parent.next_attempt_at.replace(tzinfo=datetime.UTC) == now
    assert len(cut_locks) == 1 and "FOR NO KEY UPDATE" in cut_locks[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("older_history", [False, True])
async def test_child_completed_before_reuse_lock_does_not_block_parent(
    client, monkeypatch, older_history, *, mail
):
    from sqlalchemy.ext.asyncio import AsyncSession

    _, fid, uid, _, mid, child_id = await _pending_person(client, "placeholder", mail=mail)
    scalar = AsyncSession.scalar
    interleaved = False
    later = datetime.datetime.now(datetime.UTC) + datetime.timedelta(hours=1)

    async def complete_before_lock(session, statement, *args, **kwargs):
        nonlocal interleaved
        if (
            not interleaved
            and statement.is_select
            and statement.column_descriptions[0].get("entity") is ErasureRequest
        ):
            interleaved = True
            assert await engine.run_due_erasures() == 1
        return await scalar(session, statement, *args, **kwargs)

    async with db.SessionLocal() as session:
        if older_history:
            old = ErasureRequest(
                scope="person",
                requested_via="owner",
                requested_by=uid,
                target_family_id=fid,
                target_member_id=mid,
                target_user_id=uid,
                options={"stays": "everything"},
                status="completed",
                accepted_at=later - datetime.timedelta(days=1),
                completed_at=later - datetime.timedelta(days=1),
                next_attempt_at=later,
            )
            session.add(old)
        parent = await new_request(
            session, scope="login", via="self", requested_by=uid, target_user_id=uid
        )
        parent.next_attempt_at = later
        (await session.get(User, uid)).is_active = False
        await session.commit()
        monkeypatch.setattr(AsyncSession, "scalar", complete_before_lock)
        reused = await cut_person(
            session,
            fid,
            user_id=uid,
            stays="placeholder",
            new_owner_user_id=None,
            via="self",
            actor_id=str(uid),
            parent_id=parent.id,
        )
        assert (
            interleaved
            and reused.id == child_id
            and reused.status == "completed"
            and reused.parent_id is None
        )
        await session.commit()
    monkeypatch.setattr(AsyncSession, "scalar", scalar)
    assert await engine.run_due_erasures(now=later) == 1
    async with db.SessionLocal() as session:
        assert (await session.get(ErasureRequest, parent.id)).status == "completed"
        assert await session.get(User, uid) is None
