"""Erasure regressions: the choices, retries and refusals a move-out and an erase make."""

import datetime
import uuid

import pytest
from sqlalchemy import select

from app import db
from app.models.erasure import ErasureRequest
from app.models.family import FamilyMember, Membership
from app.services.erasure.cut import cut_person
from app.services.erasure.engine import run_due_erasures
from app.services.erasure.ledger import (
    ReapplySummary,
    ledger_entry,
    reapply_erasures,
    startup_guard,
    write_mirror,
)
from tests.capability_client import document_content
from tests.erasure_helpers import _add_member, _auth, _ctx
from tests.recent_auth_cases import proof_headers


@pytest.fixture
def ledger_dir(tmp_path, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "erasure_ledger_dir", str(tmp_path))
    monkeypatch.setattr(get_settings(), "blob_backend", "db")
    return tmp_path


@pytest.mark.asyncio
@pytest.mark.parametrize("stays", ["placeholder", "placeholder_hereditary"])
async def test_completed_placeholder_survives_reapply_and_worker_startup(client, ledger_dir, stays):
    from app.worker.main import on_startup

    token, fid = await _ctx(client, "placeholder-restart@example.com")
    person = await _add_member(client, token, fid, "Relative")
    mid = uuid.UUID(person["id"])
    async with db.SessionLocal() as session:
        req = await cut_person(
            session,
            uuid.UUID(fid),
            member_id=mid,
            stays=stays,
            new_owner_user_id=None,
            via="owner",
            actor_id="owner",
        )
        await session.commit()
        request_id = req.id
    assert await run_due_erasures() == 1
    assert await reapply_erasures() == ReapplySummary(0, 0, 0, 0)
    await on_startup({})
    await startup_guard(production=True)
    async with db.SessionLocal() as session:
        assert await session.get(FamilyMember, mid) is not None
        assert (await session.execute(select(ErasureRequest.id))).scalars().all() == [request_id]


@pytest.mark.asyncio
async def test_worker_restart_does_not_recut_ordinary_backoff(client, ledger_dir):
    from app.services.erasure.cut import cut_family
    from app.worker.main import on_startup

    token, fid = await _ctx(client, "backoff-restart@example.com")
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    async with db.SessionLocal() as session:
        cut = await cut_family(
            session, uuid.UUID(fid), requested_by=uid, via="self", actor_id=str(uid)
        )
        cut.request.status = "retrying"
        cut.request.next_attempt_at = datetime.datetime.now(datetime.UTC) + datetime.timedelta(
            hours=1
        )
        await session.commit()
        request_id = cut.request.id
    await on_startup({})
    await startup_guard(production=True)
    async with db.SessionLocal() as session:
        assert (await session.execute(select(ErasureRequest.id))).scalars().all() == [request_id]


@pytest.mark.asyncio
@pytest.mark.parametrize("stays", ["placeholder", "placeholder_hereditary"])
async def test_mirror_reapply_preserves_recorded_stays_and_reclaimed_login(
    client, ledger_dir, stays
):
    token, fid = await _ctx(client, "reclaimed-replay@example.com")
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    person = await _add_member(client, token, fid, "Reclaimed")
    mid = uuid.UUID(person["id"])
    now = datetime.datetime.now(datetime.UTC)
    original_uid = uuid.uuid4()
    history = ErasureRequest(
        id=uuid.uuid4(),
        scope="person",
        target_family_id=uuid.UUID(fid),
        target_member_id=mid,
        target_user_id=original_uid,
        options={"stays": stays},
        requested_via="self",
        accepted_at=now,
        next_attempt_at=now,
    )
    entry = ledger_entry(history)
    assert entry["stays"] == stays
    await write_mirror(entry)
    async with db.SessionLocal() as session:
        member = await session.get(FamilyMember, mid)
        member.user_id = uid
        await session.commit()
    assert await reapply_erasures() == ReapplySummary(1, 0, 1, 0)
    async with db.SessionLocal() as session:
        member = await session.get(FamilyMember, mid)
        assert member is not None and member.user_id == uid
        assert await session.scalar(
            select(Membership.id).where(
                Membership.family_id == uuid.UUID(fid), Membership.user_id == uid
            )
        )
    await startup_guard(production=True)


@pytest.mark.asyncio
async def test_family_restore_reapplies_only_its_person_history(client, ledger_dir):
    token, fid = await _ctx(client, "restored-person@example.com")
    person = await _add_member(client, token, fid, "Retained")
    mid = uuid.UUID(person["id"])
    async with db.SessionLocal() as session:
        req = await cut_person(
            session,
            uuid.UUID(fid),
            member_id=mid,
            stays="placeholder",
            new_owner_user_id=None,
            via="owner",
            actor_id="owner",
        )
        await session.commit()
        request_id = req.id
    assert await run_due_erasures() == 1
    assert await reapply_erasures(restored_family_id=uuid.UUID(fid)) == ReapplySummary(0, 0, 1, 0)
    async with db.SessionLocal() as session:
        assert await session.get(FamilyMember, mid) is not None
        replay = await session.scalar(select(ErasureRequest).where(ErasureRequest.id != request_id))
        assert replay.options["stays"] == "placeholder" and replay.status == "completed"


def test_family_user_foreign_keys_preserve_shared_data():
    from app.models import Base

    login_owned = {
        ("memberships", "user_id"): "Login access, not family history.",
        ("claim_grants", "issuer_user_id"): "Non-portable claim authority ends with its issuer.",
        (
            "claim_grants",
            "claimant_user_id",
        ): "Non-portable claim authority ends with its claimant.",
        ("personal_access_tokens", "user_id"): "The closing login's credentials.",
        ("mcp_grants", "user_id"): "The closing login's AI assistant connector grants.",
        ("notifications", "user_id"): "A login's personal delivery inbox.",
        ("idempotency_keys", "user_id"): "A login's request replay receipts.",
        ("inbound_addresses", "user_id"): "The login's own forwarding address.",
        # Unfiled mail the login forwarded; filing copies it into family data first, and
        # the login sweep records its raw-mail blob deletions.
        ("inbound_messages", "owner_user_id"): "The login's own unfiled Inbox items.",
        ("family_member_keys", "user_id"): "The closing login's wrapped vault key copy.",
    }
    unexpected = []
    for table in Base.metadata.tables.values():
        if "family_id" not in table.c:
            continue
        for fk in table.foreign_keys:
            if fk.target_fullname != "users.id":
                continue
            key = (table.name, fk.parent.name)
            if key in login_owned:
                assert login_owned[key]
            elif fk.ondelete != "SET NULL" or not fk.parent.nullable:
                unexpected.append(key)
    assert unexpected == []


@pytest.mark.asyncio
async def test_close_everything_keeps_shared_breakglass_history(client, ledger_dir, *, mail):
    from app.models.breakglass import BreakGlassGrant, BreakGlassRequest
    from app.models.connection import ConnectionStatus, UnitConnection
    from tests.erasure_helpers import _add_co_member

    token, fid = await _ctx(client, "grant-closer@example.com")
    await _add_co_member(client, token, fid, "grant-survivor@example.com", mail=mail)
    _, other_fid = await _ctx(client, "grant-connected@example.com")
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    async with db.SessionLocal() as session:
        mid = await session.scalar(
            select(FamilyMember.id).where(
                FamilyMember.family_id == uuid.UUID(fid), FamilyMember.user_id == uid
            )
        )
        connection = UnitConnection(
            requester_family_id=uuid.UUID(fid),
            addressee_family_id=uuid.UUID(other_fid),
            requested_by_user_id=uid,
            status=ConnectionStatus.accepted,
        )
        session.add(connection)
        await session.flush()
        grant = BreakGlassGrant(
            family_id=uuid.UUID(fid),
            member_id=mid,
            connection_id=connection.id,
            created_by_user_id=uid,
        )
        session.add(grant)
        await session.flush()
        request = BreakGlassRequest(
            family_id=uuid.UUID(fid),
            grant_id=grant.id,
            requested_by_user_id=uid,
            veto_deadline=datetime.datetime.now(datetime.UTC),
        )
        session.add(request)
        await session.commit()
        grant_id, request_id = grant.id, request.id
    response = await client.post(
        "/auth/close-account",
        headers=_auth(token),
        json={"confirm": True, "password": "correct horse battery staple"},
    )
    assert response.status_code == 202, response.text
    async with db.SessionLocal() as session:
        grant = await session.get(BreakGlassGrant, grant_id)
        request = await session.get(BreakGlassRequest, request_id)
        assert grant is not None and grant.created_by_user_id is None
        assert request is not None and request.requested_by_user_id is None


@pytest.mark.asyncio
@pytest.mark.parametrize("collection", [False, True])
async def test_person_cut_revokes_public_document_capability_before_worker(
    client, ledger_dir, collection
):
    from app.models.document import Document, DocumentCollection
    from tests.test_share_links import _upload

    token, fid = await _ctx(client, "pending-public@example.com")
    person = await _add_member(client, token, fid, "Relative")
    doc_id = await _upload(client, token, fid, person["id"])
    if collection:
        async with db.SessionLocal() as session:
            group = DocumentCollection(
                family_id=uuid.UUID(fid), member_id=uuid.UUID(person["id"]), name="Collection"
            )
            session.add(group)
            await session.flush()
            doc = await session.get(Document, uuid.UUID(doc_id))
            doc.collection_id = group.id
            await session.commit()
            path = f"collections/{group.id}"
    else:
        path = f"documents/{doc_id}"
    link = await client.post(
        f"/families/{fid}/{path}/share-links",
        headers=_auth(token),
        json={"password_protect": False},
    )
    assert link.status_code == 201, link.text
    public_token = link.json()["token"]
    assert (await document_content(client, public_token)).status_code == 200
    async with db.SessionLocal() as session:
        await cut_person(
            session,
            uuid.UUID(fid),
            member_id=uuid.UUID(person["id"]),
            stays="nothing",
            new_owner_user_id=None,
            via="owner",
            actor_id="owner",
        )
        await session.commit()
    assert (await document_content(client, public_token)).status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("dry_run", [False, True])
async def test_erase_closed_accounts_only_queues_audited_legacy_closures(
    client, ledger_dir, monkeypatch, capsys, dry_run
):
    from app import cli
    from app.audit.log import record_audit
    from app.models.audit import ActorType, AuditAction
    from app.models.user import User

    ids = []
    for kind in ("closed", "deactivated", "already_queued", "active"):
        token, _ = await _ctx(client, f"legacy-{kind}@example.com")
        ids.append(uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"]))
    async with db.SessionLocal() as session:
        for index, uid in enumerate(ids):
            user = await session.get(User, uid)
            user.is_active = index == 3
            if index != 1:
                await record_audit(
                    session,
                    actor_type=ActorType.user,
                    actor_id=str(uid),
                    action=AuditAction.account_close,
                )
        now = datetime.datetime.now(datetime.UTC)
        session.add(
            ErasureRequest(
                scope="login",
                target_user_id=ids[2],
                requested_via="self",
                accepted_at=now,
                next_attempt_at=now,
            )
        )
        await session.commit()
    monkeypatch.setattr(cli, "SessionLocal", db.SessionLocal)
    capsys.readouterr()
    args = cli.build_parser().parse_args(
        ["erase-closed-accounts", *(["--dry-run"] if dry_run else [])]
    )
    await cli._erase_closed_accounts(args)
    output = capsys.readouterr().out
    assert "@" not in output
    import json

    assert json.loads(output) == {"count": 1, "ids": [str(ids[0])], "ownerless_families": []}
    async with db.SessionLocal() as session:
        req = await session.scalar(
            select(ErasureRequest).where(
                ErasureRequest.scope == "login", ErasureRequest.target_user_id == ids[0]
            )
        )
        if dry_run:
            assert req is None
        else:
            assert req.requested_via == "operator" and req.requested_by is None
        assert await session.get(User, ids[1]) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("stays", ["placeholder", "placeholder_hereditary"])
async def test_placeholder_clears_exact_demographics_and_keeps_tree_context(
    client, ledger_dir, stays
):
    from app.models.family import BiologicalSex
    from app.services.erasure.sweep import sweep_person

    token, fid = await _ctx(client, "placeholder-demographics@example.com")
    person = await _add_member(client, token, fid, "Relative", "Parent")
    mid = uuid.UUID(person["id"])
    async with db.SessionLocal() as session:
        member = await session.get(FamilyMember, mid)
        member.birth_date = datetime.date(1950, 1, 2)
        member.birth_year = 1950
        member.sex = BiologicalSex.female
        member.blood_type = "O+"
        member.is_deceased = True
        member.deceased_on = datetime.date(2020, 2, 3)
        member.deceased_on_approximate = True
        await session.commit()
        await sweep_person(session, uuid.UUID(fid), mid, stays=stays)
        await session.commit()
    async with db.SessionLocal() as session:
        member = await session.get(FamilyMember, mid)
        assert (
            member.birth_date is None and member.blood_type is None and member.deceased_on is None
        )
        assert not member.deceased_on_approximate
        assert (
            member.relationship_label,
            member.sex,
            member.birth_year,
            member.is_deceased,
        ) == ("Parent", BiologicalSex.female, 1950, True)
    people = (await client.get(f"/families/{fid}/members", headers=_auth(token))).json()
    assert next(p["display_name"] for p in people if p["id"] == str(mid)) == "Relative"


@pytest.mark.asyncio
async def test_backup_jobs_require_owner_admin_for_create_list_and_download(
    client, ledger_dir, *, mail
):
    from app.models.family import Role
    from tests.erasure_helpers import _add_co_member

    owner, fid = await _ctx(client, "backup-owner@example.com")
    member = await _add_co_member(client, owner, fid, "backup-member@example.com", mail=mail)
    response = await client.post(
        f"/families/{fid}/exports",
        json={"kind": "backup"},
        headers=await proof_headers(client, _auth(owner), fid),
    )
    assert response.status_code == 202, response.text
    job = response.json()
    response = await client.post(
        f"/families/{fid}/exports", json={"kind": "backup"}, headers=_auth(member)
    )
    assert response.status_code == 403, response.text
    uid = uuid.UUID((await client.get("/me", headers=_auth(member))).json()["id"])
    async with db.SessionLocal() as session:
        membership = await session.scalar(
            select(Membership).where(
                Membership.family_id == uuid.UUID(fid), Membership.user_id == uid
            )
        )
        membership.role = Role.viewer
        await session.commit()
    listed = await client.get(f"/families/{fid}/exports", headers=_auth(member))
    assert listed.status_code == 200 and job["id"] not in [j["id"] for j in listed.json()]
    response = await client.get(
        f"/families/{fid}/exports/{job['id']}/download", headers=_auth(member)
    )
    assert response.status_code in (403, 404), response.text


@pytest.mark.asyncio
@pytest.mark.parametrize("stays", ["everything", "placeholder", "nothing"])
async def test_leaving_only_family_reprovisions_personal_unit(client, ledger_dir, stays, *, mail):
    from app.models.family import Family
    from tests.erasure_helpers import _add_co_member

    owner, fid = await _ctx(client, "last-family-owner@example.com")
    other = await _add_co_member(client, owner, fid, "last-family-successor@example.com", mail=mail)
    successor = (await client.get("/me", headers=_auth(other))).json()["id"]
    response = await client.post(
        f"/families/{fid}/leave",
        headers=_auth(owner),
        json={
            "stays": stays,
            "take_copy": False,
            "new_owner_user_id": successor,
            "password": "correct horse battery staple",
        },
    )
    assert response.status_code == 202, response.text
    new_id = response.json()["new_family_id"]
    assert new_id and new_id != fid and response.json()["recovery_code"] is None
    me = (await client.get("/me", headers=_auth(owner))).json()
    assert [unit["id"] for unit in me["units"]] == [new_id]
    async with db.SessionLocal() as session:
        assert (await session.get(Family, uuid.UUID(new_id))).is_personal


@pytest.mark.asyncio
async def test_operator_person_cut_reprovisions_active_subject_but_login_closure_does_not(
    client, ledger_dir, *, mail
):
    from app.models.user import User
    from app.services.erasure.cut import cut_login
    from app.services.family_erase import sole_owner_family_ids
    from tests.erasure_helpers import _add_co_member

    token, fid = await _ctx(client, "operator-person-fallback@example.com")
    await _add_co_member(client, token, fid, "operator-survivor@example.com", mail=mail)
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    async with db.SessionLocal() as session:
        mid = await session.scalar(
            select(FamilyMember.id).where(
                FamilyMember.family_id == uuid.UUID(fid), FamilyMember.user_id == uid
            )
        )
        await cut_person(
            session,
            uuid.UUID(fid),
            member_id=mid,
            stays="nothing",
            new_owner_user_id=None,
            via="operator",
            actor_id="cli",
        )
        await session.commit()
        new_id = await session.scalar(select(Membership.family_id).where(Membership.user_id == uid))
        assert new_id is not None and new_id != uuid.UUID(fid)
        user = await session.get(User, uid)
        sole = set(await sole_owner_family_ids(session, uid))
        await cut_login(
            session, user, shared={}, sole_family_ids=sole, via="operator", actor_id="cli"
        )
        await session.commit()
        assert await session.scalar(select(Membership.id).where(Membership.user_id == uid)) is None


@pytest.mark.asyncio
async def test_leave_wake_failure_keeps_accepted_recovery_phrase(
    client, ledger_dir, monkeypatch, caplog, *, mail
):
    from unittest.mock import AsyncMock

    from app.deps import get_dispatcher
    from app.main import app
    from tests.test_leave_family import _add_subject

    owner, fid = await _ctx(client, "wake-owner@example.com")
    subject = await _add_subject(client, owner, fid, "wake-subject@example.com", mail=mail)
    dispatcher = app.dependency_overrides[get_dispatcher]()
    monkeypatch.setitem(app.dependency_overrides, get_dispatcher, lambda: dispatcher)
    monkeypatch.setattr(
        dispatcher, "wake_erasure", AsyncMock(side_effect=OSError("private@example.com"))
    )
    response = await client.post(
        f"/families/{fid}/leave",
        headers=_auth(subject),
        json={
            "stays": "placeholder",
            "take_copy": True,
            "password": "correct horse battery staple",
        },
    )
    assert response.status_code == 202, response.text
    assert response.json()["recovery_code"] and response.json()["copy_family_id"]
    assert "private@example.com" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["family", "person"])
async def test_request_insert_conflict_preserves_callers_transaction(client, ledger_dir, scope):
    from app.models.user import User
    from app.services.erasure.cut import cut_family

    token, fid = await _ctx(client, "savepoint@example.com")
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    person = await _add_member(client, token, fid, "Relative")
    async with db.SessionLocal() as session:
        if scope == "family":

            async def insert():
                return await cut_family(
                    session, uuid.UUID(fid), requested_by=uid, via="self", actor_id=str(uid)
                )
        else:

            async def insert():
                return await cut_person(
                    session,
                    uuid.UUID(fid),
                    member_id=uuid.UUID(person["id"]),
                    stays="nothing",
                    new_owner_user_id=None,
                    via="owner",
                    actor_id=str(uid),
                )

        await insert()
        await session.commit()
        if scope == "person":
            member = await session.get(FamilyMember, uuid.UUID(person["id"]))
            member.erasure_requested_at = None
        user = await session.get(User, uid)
        user.display_name = "Caller transaction retained"
        with pytest.raises(LookupError):
            await insert()
        await session.commit()
    async with db.SessionLocal() as session:
        assert (await session.get(User, uid)).display_name == "Caller transaction retained"


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["family", "person"])
async def test_reapply_index_conflict_is_not_an_ordinary_request_conflict(
    client, ledger_dir, monkeypatch, scope
):
    from unittest.mock import AsyncMock

    from sqlalchemy.exc import IntegrityError

    from app.services.erasure import cut

    token, fid = await _ctx(client, "exact-index@example.com")
    person = await _add_member(client, token, fid, "Relative")
    error = IntegrityError(
        "insert",
        {},
        Exception(
            f'duplicate key violates unique constraint "uq_erasure_requests_open_{scope}_reapply"'
        ),
    )
    monkeypatch.setattr(cut, "new_request", AsyncMock(side_effect=error))
    async with db.SessionLocal() as session:
        with pytest.raises(IntegrityError) as caught:
            if scope == "family":
                await cut.cut_family(
                    session, uuid.UUID(fid), requested_by=None, via="reapply", actor_id="reapply"
                )
            else:
                await cut.cut_person(
                    session,
                    uuid.UUID(fid),
                    member_id=uuid.UUID(person["id"]),
                    stays="nothing",
                    new_owner_user_id=None,
                    via="reapply",
                    actor_id="reapply",
                )
        assert caught.value is error


@pytest.mark.asyncio
async def test_deactivated_members_count_as_logins_but_active_successors_are_preferred(
    client, ledger_dir, *, mail
):
    from app.models.family import Role
    from app.models.user import User
    from tests.erasure_helpers import _add_co_member

    owner, fid = await _ctx(client, "inactive-owner@example.com")
    inactive = await _add_co_member(client, owner, fid, "inactive-admin@example.com", mail=mail)
    active = await _add_co_member(client, owner, fid, "active-member@example.com", mail=mail)
    inactive_id = uuid.UUID((await client.get("/me", headers=_auth(inactive))).json()["id"])
    active_id = uuid.UUID((await client.get("/me", headers=_auth(active))).json()["id"])
    async with db.SessionLocal() as session:
        (await session.get(User, inactive_id)).is_active = False
        membership = await session.scalar(
            select(Membership).where(Membership.user_id == inactive_id)
        )
        membership.role = Role.admin
        await session.commit()
    preview = (await client.get("/auth/close-account/preview", headers=_auth(owner))).json()
    assert [row["user_id"] for row in preview["shared"][0]["candidates"]] == [str(active_id)]
    response = await client.post(
        "/auth/close-account",
        headers=_auth(owner),
        json={"confirm": True, "password": "correct horse battery staple"},
    )
    assert response.status_code == 202
    async with db.SessionLocal() as session:
        membership = await session.scalar(
            select(Membership).where(
                Membership.user_id == active_id, Membership.family_id == uuid.UUID(fid)
            )
        )
        assert membership.role == Role.owner
    response = await client.post(
        f"/families/{fid}/leave",
        headers=_auth(active),
        json={
            "stays": "everything",
            "password": "correct horse battery staple",
            "accept_no_owner": True,
        },
    )
    assert response.status_code == 202, response.text


@pytest.mark.asyncio
@pytest.mark.parametrize("restore", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
async def test_reapply_preserves_each_recorded_choice_for_the_same_person(
    client, ledger_dir, restore, reverse
):
    token, fid = await _ctx(client, "multiple-history@example.com")
    person = await _add_member(client, token, fid, "Relative")
    mid = uuid.UUID(person["id"])
    now = datetime.datetime.now(datetime.UTC)
    choices = ["placeholder", "nothing"]
    if reverse:
        choices.reverse()
    async with db.SessionLocal() as session:
        for index, stays in enumerate(choices, start=1):
            req = ErasureRequest(
                id=uuid.UUID(int=index),
                scope="person",
                requested_via="owner",
                target_family_id=uuid.UUID(fid),
                target_member_id=mid,
                options={"stays": stays},
                status="completed",
                accepted_at=now,
                completed_at=now,
                next_attempt_at=now,
            )
            if restore:
                session.add(req)
            else:
                await write_mirror(ledger_entry(req))
        await session.commit()
    if restore:
        # Requests restored beside an empty ledger index are lost history until the
        # operator adopts them (`erasure-ledger-index --initialize`); this is that step.
        from app.services.erasure.ledger_index import verify_until_settled

        progress = await verify_until_settled(
            max_passes=50, session_factory=db.SessionLocal, initialize=True
        )
        assert progress.complete
    assert await reapply_erasures(
        restored_family_id=uuid.UUID(fid) if restore else None
    ) == ReapplySummary(0 if restore else 2, 0, 2, 0)
    async with db.SessionLocal() as session:
        assert await session.get(FamilyMember, mid) is None
        replay = list(
            await session.scalars(
                select(ErasureRequest).where(
                    ErasureRequest.requested_via == "reapply",
                    ErasureRequest.id.not_in([uuid.UUID(int=1), uuid.UUID(int=2)]),
                )
            )
        )
        assert {req.options["stays"] for req in replay} == {"placeholder", "nothing"}
        assert all(req.status == "completed" for req in replay)
