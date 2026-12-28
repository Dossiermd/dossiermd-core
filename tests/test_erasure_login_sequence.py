"""Login access cuts share the family-first lock order across every entry point."""

import datetime
import json
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import event, select

from app import cli, db
from app.audit.log import record_audit
from app.models.audit import ActorType, AuditAction
from app.models.erasure import ErasureRequest
from app.models.family_key import FamilyKey
from app.models.user import User
from tests.erasure_helpers import _add_co_member, _auth, _ctx


@pytest.mark.parametrize("families", [1, 18, 19, 40])
async def test_login_erasure_bounds_ownerless_audit_without_losing_ids(client, families):
    from app.models.audit import AuditLog
    from app.models.family import Family, Membership, Role
    from app.services.erasure.login import erase_login

    token, _ = await _ctx(client, "ownerless-many@example.com")
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    async with db.SessionLocal() as session:
        # An unverified pending co-member cannot become the successor owner.
        ids = [uuid.UUID(int=i) for i in range(1, families + 1)]
        pending = User(
            email="ownerless-pending@example.com", display_name="Pending", password_hash="unused"
        )
        session.add(pending)
        session.add_all([Family(id=fid, name="Unit") for fid in ids])
        await session.flush()
        session.add_all([Membership(family_id=fid, user_id=uid, role=Role.owner) for fid in ids])
        session.add_all(
            [
                Membership(
                    family_id=fid, user_id=pending.id, role=Role.viewer, pending_role=Role.admin
                )
                for fid in ids
            ]
        )
        await session.commit()
        user = await session.get(User, uid)
        parent, _, _ = await erase_login(
            session, user, via="operator", actor_id="operator", reason="CASE_PRIVATE_SENTINEL"
        )
        await session.flush()
        rows = list(
            await session.scalars(
                select(AuditLog).where(AuditLog.action == AuditAction.admin_erasure)
            )
        )
        assert len(rows) == (families + 17) // 18
        assert set().union(*(set(row.evidence_ids) for row in rows)) == {
            str(parent.id),
            *(str(fid) for fid in ids),
        }
        assert all(len(row.evidence_ids) <= 19 for row in rows)
        assert all(row.resource == str(parent.id) for row in rows)
        assert all(row.reason == "Action recorded." for row in rows)
        assert set(parent.options["ownerless_families"]) == {str(fid) for fid in ids}


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["operator", "cli", "legacy", "reapply"])
@pytest.mark.parametrize("shared", [False, True])
async def test_login_erasure_locks_families_before_user_or_membership_rows(
    client, monkeypatch, tmp_path, path, shared, *, mail
):
    from app.config import get_settings
    from app.services.erasure import cut
    from app.services.erasure.ledger import ledger_entry, reapply_erasures, write_mirror
    from app.services.inbound_mail import retention
    from tests.operator_cases import with_step_up
    from tests.test_erasure_admin import _operator

    token, fid = await _ctx(client, "sequence@example.com")
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    claimed_id = None
    if shared:
        from app.models.family import FamilyMember
        from tests.claim_helpers import authorize_claim
        from tests.erasure_helpers import _add_member, _add_record

        peer = await _add_co_member(client, token, fid, "sequence-co@example.com", mail=mail)
        peer_id = (await client.get("/me", headers=_auth(peer))).json()["id"]
        elevated = await client.patch(
            f"/families/{fid}/memberships/{peer_id}", headers=_auth(token), json={"role": "admin"}
        )
        assert elevated.status_code == 200, elevated.text
        person = await _add_member(client, token, fid, "Claimed sequence subject")
        grant = await authorize_claim(
            client, mail, token, fid, person["id"], issuer=peer, adult_year=1990
        )
        claimed = await client.post(
            f"/families/{fid}/members/{person['id']}/claim-self",
            headers=_auth(token),
            json={"grant_token": grant["token"]},
        )
        assert claimed.status_code == 200, claimed.text
        claimed_id = uuid.UUID(person["id"])
        await _add_record(client, token, fid, person["id"], "Retained by recorded choice")
    monkeypatch.setattr(cli, "SessionLocal", db.SessionLocal)
    monkeypatch.setattr(get_settings(), "erasure_ledger_dir", str(tmp_path / "ledger"))
    headers = None
    if path == "operator":
        _, headers = await _operator(client)
    elif path == "legacy":
        async with db.SessionLocal() as session:
            (await session.get(User, uid)).is_active = False
            await record_audit(
                session,
                actor_type=ActorType.user,
                actor_id=str(uid),
                action=AuditAction.account_close,
            )
            await session.commit()
    elif path == "reapply":
        now = datetime.datetime.now(datetime.UTC)
        async with db.SessionLocal() as session:
            history = ErasureRequest(
                scope="login",
                target_user_id=uid,
                requested_via="self",
                requested_by=uid,
                status="completed",
                accepted_at=now,
                completed_at=now,
                next_attempt_at=now,
                options={},
                counts={},
            )
            session.add(history)
            await session.commit()
            await write_mirror(ledger_entry(history))
            await session.delete(history)
            await session.commit()

    acquired, operations = set(), []
    lock = retention.acquire_family_crypto_lock

    async def track_lock(session, family_id, *, blocking=False):
        result = await lock(session, family_id, blocking=blocking)
        if result:
            acquired.add(family_id)
        return result

    def track_sql(connection, cursor, statement, parameters, context, executemany):
        if context.compiled is None:
            return
        query = context.compiled.statement
        if context.compiled.isupdate and query.table.name == "users":
            operations.append(("user write", set(acquired)))
        elif getattr(query, "_for_update_arg", None) is not None:
            tables = {table.name for table in query.get_final_froms() if hasattr(table, "name")}
            if tables & {"users", "memberships"}:
                operations.append(("row lock", set(acquired)))

    engine = db.SessionLocal.kw["bind"].sync_engine
    monkeypatch.setattr(retention, "acquire_family_crypto_lock", track_lock)
    monkeypatch.setattr(cut, "acquire_family_crypto_lock", track_lock)
    event.listen(engine, "before_cursor_execute", track_sql)
    try:
        if path == "operator":
            response = await client.post(
                f"/admin/users/{uid}/erase",
                headers=await with_step_up(client, headers, "patient_erase", uid),
                json={"reason": "case-R2"},
            )
            assert response.status_code == 202, response.text
        elif path == "cli":
            await cli._erase(
                cli.build_parser().parse_args(
                    [
                        "erase",
                        "--scope",
                        "login",
                        "--email",
                        "sequence@example.com",
                        "--reason",
                        "case-R2",
                    ]
                )
            )
        elif path == "legacy":
            await cli._erase_closed_accounts(
                cli.build_parser().parse_args(["erase-closed-accounts"])
            )
        else:
            assert (await reapply_erasures()).logins == 1
    finally:
        event.remove(engine, "before_cursor_execute", track_sql)
    assert operations
    assert all(uuid.UUID(fid) in held for _, held in operations), operations
    async with db.SessionLocal() as session:
        requests = list(
            await session.scalars(
                select(ErasureRequest).where(
                    ErasureRequest.scope == "login", ErasureRequest.target_user_id == uid
                )
            )
        )
        if claimed_id is not None:
            person = await session.get(FamilyMember, claimed_id)
            assert person is not None and person.user_id is None
        assert len(requests) == (2 if path == "reapply" else 1)
        if path == "reapply":
            assert any(req.requested_via == "reapply" for req in requests)


@pytest.mark.asyncio
async def test_legacy_cleanup_skips_login_reactivated_before_family_lock(
    client, monkeypatch, capsys
):
    from app.services.erasure import login
    from tests.operator_cases import with_step_up
    from tests.test_erasure_admin import _operator

    token, fid = await _ctx(client, "legacy-reactivated@example.com")
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    _, headers = await _operator(client)
    async with db.SessionLocal() as session:
        (await session.get(User, uid)).is_active = False
        await record_audit(
            session, actor_type=ActorType.user, actor_id=str(uid), action=AuditAction.account_close
        )
        await session.commit()
        key = await session.scalar(
            select(FamilyKey.recovery_wrapped_dek).where(FamilyKey.family_id == uuid.UUID(fid))
        )
        assert key is not None

    lock = login.lock_user_inbound_families

    async def reactivate_then_lock(session, user_id):
        response = await client.patch(
            f"/admin/users/{user_id}",
            headers=await with_step_up(client, headers, "destructive", user_id),
            json={"is_active": True},
        )
        assert response.status_code == 200, response.text
        await lock(session, user_id)

    monkeypatch.setattr(cli, "SessionLocal", db.SessionLocal)
    monkeypatch.setattr(login, "lock_user_inbound_families", reactivate_then_lock)
    capsys.readouterr()
    await cli._erase_closed_accounts(cli.build_parser().parse_args(["erase-closed-accounts"]))
    async with db.SessionLocal() as session:
        assert (await session.get(User, uid)).is_active
        assert (
            await session.scalar(
                select(FamilyKey.recovery_wrapped_dek).where(FamilyKey.family_id == uuid.UUID(fid))
            )
            == key
        )
        assert not list(await session.scalars(select(ErasureRequest)))
    assert json.loads(capsys.readouterr().out) == {"count": 0, "ids": [], "ownerless_families": []}


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["operator", "cli"])
async def test_competing_login_erasure_refused_after_first_cut_commits(
    client, monkeypatch, capsys, tmp_path, path
):
    from app.config import get_settings
    from app.deps import get_dispatcher
    from app.main import app
    from app.services.erasure import login
    from tests.operator_cases import with_step_up
    from tests.test_erasure_admin import _operator

    token, _ = await _ctx(client, "competing-cut@example.com")
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    _, headers = await _operator(client)
    monkeypatch.setattr(get_settings(), "erasure_ledger_dir", str(tmp_path / "ledger"))
    app.dependency_overrides[get_dispatcher] = lambda: SimpleNamespace(wake_erasure=AsyncMock())
    lock, first_id = login.lock_user_inbound_families, None
    interleaved = False

    async def first_cut_then_lock(session, user_id):
        nonlocal interleaved, first_id
        if not interleaved:
            interleaved = True
            response = await client.post(
                f"/admin/users/{user_id}/erase",
                headers=await with_step_up(client, headers, "patient_erase", user_id),
                json={"reason": "first-cut"},
            )
            assert response.status_code == 202, response.text
            first_id = uuid.UUID(response.json()["request_id"])
        await lock(session, user_id)

    monkeypatch.setattr(login, "lock_user_inbound_families", first_cut_then_lock)
    monkeypatch.setattr(cli, "SessionLocal", db.SessionLocal)
    if path == "operator":
        response = await client.post(
            f"/admin/users/{uid}/erase",
            headers=await with_step_up(client, headers, "patient_erase", uid),
            json={"reason": "second-cut"},
        )
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "erasure already requested"
    else:
        capsys.readouterr()
        with pytest.raises(SystemExit) as exc:
            await cli._erase(
                cli.build_parser().parse_args(
                    [
                        "erase",
                        "--scope",
                        "login",
                        "--email",
                        "competing-cut@example.com",
                        "--reason",
                        "second-cut",
                    ]
                )
            )
        assert exc.value.code == 2
        assert "erasure already requested" in capsys.readouterr().err
    async with db.SessionLocal() as session:
        requests = list(
            await session.scalars(
                select(ErasureRequest).where(
                    ErasureRequest.scope == "login", ErasureRequest.target_user_id == uid
                )
            )
        )
        assert [req.id for req in requests] == [first_id]


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["audit_removed", "request_recorded", "user_deleted"])
async def test_legacy_cleanup_rechecks_audit_request_and_existence_under_lock(
    client, monkeypatch, capsys, change
):
    from sqlalchemy import delete

    from app.models.audit import AuditLog
    from app.services.erasure import login
    from app.services.erasure.cut import new_request

    token, fid = await _ctx(client, "legacy-eligibility@example.com")
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    async with db.SessionLocal() as session:
        (await session.get(User, uid)).is_active = False
        await record_audit(
            session, actor_type=ActorType.user, actor_id=str(uid), action=AuditAction.account_close
        )
        await session.commit()
    lock = login.lock_user_inbound_families

    async def change_then_lock(session, user_id):
        async with db.SessionLocal() as other:
            if change == "audit_removed":
                await other.execute(
                    delete(AuditLog).where(
                        AuditLog.action == AuditAction.account_close, AuditLog.actor_id == str(uid)
                    )
                )
            elif change == "request_recorded":
                history = await new_request(
                    other,
                    scope="person",
                    via="self",
                    requested_by=uid,
                    target_user_id=uid,
                    target_family_id=uuid.UUID(fid),
                    target_member_id=uuid.uuid4(),
                )
                history.status = "completed"
                history.completed_at = datetime.datetime.now(datetime.UTC)
            else:
                await other.execute(delete(User).where(User.id == uid))
            await other.commit()
        await lock(session, user_id)

    monkeypatch.setattr(cli, "SessionLocal", db.SessionLocal)
    monkeypatch.setattr(login, "lock_user_inbound_families", change_then_lock)
    capsys.readouterr()
    await cli._erase_closed_accounts(cli.build_parser().parse_args(["erase-closed-accounts"]))
    assert json.loads(capsys.readouterr().out) == {"count": 0, "ids": [], "ownerless_families": []}
    async with db.SessionLocal() as session:
        assert await session.scalar(
            select(FamilyKey.id).where(FamilyKey.family_id == uuid.UUID(fid))
        )
        assert not list(
            await session.scalars(
                select(ErasureRequest).where(
                    ErasureRequest.scope == "login", ErasureRequest.target_user_id == uid
                )
            )
        )
