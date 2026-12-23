from __future__ import annotations

import datetime
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import event, func, select

import app.db as db
from app.models.erasure import ErasureRequest, ErasureSideEffect
from app.models.family import Family
from app.models.family_key import FamilyKey
from app.models.record import MedicalRecord
from tests.erasure_helpers import _add_co_member, _add_member, _add_record, _auth, _ctx
from tests.session_cases import forget_used_codes


@pytest.fixture(autouse=True)
def ledger_dir(tmp_path, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "erasure_ledger_dir", str(tmp_path / "ledger"))


@pytest.mark.asyncio
async def test_close_account_hard_deletes_login(client, monkeypatch):
    from app.models.api_key import PersonalAccessToken
    from app.models.audit import AuditAction, AuditLog
    from app.models.device import UserDevice
    from app.models.passkey import WebauthnCredential
    from app.models.user import User
    from app.services.erasure.engine import run_due_erasures

    token, _unit_id = await _ctx(client, "hard-delete@example.com")
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    pat = await client.post(
        "/me/api-tokens",
        json={"current_password": "correct horse battery staple", "name": "closure"},
        headers=_auth(token),
    )
    assert pat.status_code == 201, pat.text
    async with db.SessionLocal() as session:
        session.add_all(
            [
                UserDevice(
                    user_id=uid,
                    client_device_id="close-device",
                    last_seen_at=datetime.datetime.now(datetime.UTC),
                ),
                WebauthnCredential(user_id=uid, credential_id="close-passkey", public_key=b"key"),
            ]
        )
        await session.commit()
    # The passkey row is here to be deleted, not to prove anything: closing a passkey-only
    # account needs the assertion, covered in tests/test_passkey_reauth.py.
    from app.api import auth as auth_api

    monkeypatch.setattr(auth_api, "passkey_is_only_factor", AsyncMock(return_value=False))
    resp = await client.post(
        "/auth/close-account",
        json={"confirm": True, "password": "correct horse battery staple"},
        headers=_auth(token),
    )
    assert resp.status_code == 202, resp.text
    assert resp.json()["closed"] is True and resp.json()["request_id"]
    async with db.SessionLocal() as session:
        assert await session.get(User, uid) is None
        parent = await session.get(ErasureRequest, uuid.UUID(resp.json()["request_id"]))
        assert parent.status == "completed" and parent.attempts == 0
    assert (
        await run_due_erasures(
            now=datetime.datetime.now(datetime.UTC) + datetime.timedelta(minutes=2)
        )
        == 0
    )
    async with db.SessionLocal() as session:
        assert await session.get(User, uid) is None
        for model in (
            UserDevice,
            WebauthnCredential,
            PersonalAccessToken,
        ):
            assert (
                await session.execute(
                    select(func.count()).select_from(model).where(model.user_id == uid)
                )
            ).scalar_one() == 0, model.__name__
        audit = (
            await session.execute(
                select(AuditLog).where(AuditLog.action == AuditAction.account_close)
            )
        ).scalar_one()
        assert audit.actor_id == str(uid)
        req = await session.get(ErasureRequest, uuid.UUID(resp.json()["request_id"]))
        assert req.scope == "login" and req.status == "completed"
        assert req.counts["users"] == 1
    assert (await client.get("/me", headers=_auth(token))).status_code == 401
    assert (
        await client.get("/api/v1/whoami", headers=_auth(pat.json()["token"]))
    ).status_code == 401


@pytest.mark.asyncio
@pytest.mark.parametrize("configured", [True, False])
async def test_close_account_completion_email_sent_once_after_delete_commits(
    client, monkeypatch, configured, *, mail
):
    from app.config import get_settings
    from app.models.user import User

    token, unit_id = await _ctx(client, "bye@example.com")
    await _add_co_member(client, token, unit_id, "bye-co@example.com", mail=mail)
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    settings = get_settings()
    monkeypatch.setattr(settings, "email_backend", "smtp" if configured else "console")
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com" if configured else "")
    sent = []

    class Sender:
        async def send(self, *, to, subject, text):
            async with db.SessionLocal() as session:
                assert await session.get(User, uid) is None
                request = await session.scalar(
                    select(ErasureRequest).where(
                        ErasureRequest.scope == "login", ErasureRequest.target_user_id == uid
                    )
                )
                assert request.status == "completed"
            sent.append((to, subject))

    monkeypatch.setattr("app.services.email.get_email_sender", lambda: Sender())
    resp = await client.post(
        "/auth/close-account",
        json={"confirm": True, "password": "correct horse battery staple"},
        headers=_auth(token),
    )
    assert resp.status_code == 202, resp.text
    assert sent == (
        [("bye@example.com", "Your DossierMD account has been deleted")] if configured else []
    )
    async with db.SessionLocal() as session:
        assert await session.get(User, uid) is None


@pytest.mark.asyncio
async def test_close_account_email_failure_does_not_block_delete(
    client, monkeypatch, caplog, *, mail
):
    from app.models.user import User
    from app.services.erasure import login as login_mod

    token, unit_id = await _ctx(client, "smtp-failure@example.com")
    await _add_co_member(client, token, unit_id, "smtp-co@example.com", mail=mail)
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    await mail.flush()
    monkeypatch.setattr(login_mod, "email_delivery_configured", lambda: True)
    sender = SimpleNamespace(
        send=AsyncMock(side_effect=OSError("private@example.com sensitive health data"))
    )
    monkeypatch.setattr("app.services.email.get_email_sender", lambda: sender)
    resp = await client.post(
        "/auth/close-account",
        json={"confirm": True, "password": "correct horse battery staple"},
        headers=_auth(token),
    )
    assert resp.status_code == 202, resp.text
    await mail.flush()
    # The inbox-proof mail fixture also enables the promoted owner's recovery notice.
    assert sorted(
        (call.kwargs for call in sender.send.await_args_list), key=lambda message: message["to"]
    ) == [
        {
            "to": "smtp-co@example.com",
            "subject": "Replace your DossierMD recovery phrase",
            "text": "Your family's recovery phrase should be replaced — Settings → Security.",
        },
        {
            "to": "smtp-failure@example.com",
            "subject": "Your DossierMD account has been deleted",
            "text": (
                "Your account and the data you asked us to delete have been removed. Copies you "
                "downloaded, and emails already sent, aren't affected."
            ),
        },
    ]
    async with db.SessionLocal() as session:
        assert await session.get(User, uid) is None
        assert (
            await session.get(ErasureRequest, uuid.UUID(resp.json()["request_id"]))
        ).status == "completed"
    assert "private@example.com" not in caplog.text and "sensitive health data" not in caplog.text


@pytest.mark.asyncio
async def test_login_waits_for_children(client):
    from app.models.device import UserDevice
    from app.models.user import User
    from app.services.erasure.cut import cut_login
    from app.services.erasure.engine import run_due_erasures
    from app.services.erasure.login import execute_login

    token, unit_id = await _ctx(client, "wait-children@example.com")
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    async with db.SessionLocal() as session:
        user = await session.get(User, uid)
        session.add(
            UserDevice(
                user_id=uid,
                client_device_id="waiting-device",
                last_seen_at=datetime.datetime.now(datetime.UTC),
            )
        )
        await session.commit()  # The device exists before the retryable access cut starts.
        parent, fams, persons = await cut_login(
            session,
            user,
            shared={},
            sole_family_ids={uuid.UUID(unit_id)},
            via="self",
            actor_id=str(uid),
        )
        parent_id = parent.id
        assert (fams, persons) == (1, 0)
        assert user.is_active is False and user.token_version == 1
        assert (
            await session.execute(
                select(UserDevice).where(UserDevice.client_device_id == "waiting-device")
            )
        ).scalar_one().revoked_at is not None
        assert await execute_login(session, parent) is False
        assert await session.get(User, uid) is user
        assert parent.status == "accepted"
        await session.commit()
    assert (await client.get("/me", headers=_auth(token))).status_code == 401
    now = datetime.datetime.now(datetime.UTC)
    assert await run_due_erasures(now=now) == 1
    async with db.SessionLocal() as session:
        parent = await session.get(ErasureRequest, parent_id)
        assert parent.status == "accepted" and parent.attempts == 0
        assert parent.heartbeat_at is None
        assert parent.next_attempt_at == now.replace(tzinfo=None)
        assert await session.get(User, uid) is not None
    assert await run_due_erasures(now=now) == 1
    async with db.SessionLocal() as session:
        parent = await session.get(ErasureRequest, parent_id)
        assert parent.status == "completed"
        assert await session.get(User, uid) is None
        assert await execute_login(session, parent) is True


@pytest.mark.asyncio
@pytest.mark.parametrize("stays", ["placeholder", "placeholder_hereditary", "nothing"])
async def test_cut_login_erases_shared_person_with_chosen_stays(client, stays, *, mail):
    from app.models.family import Family, FamilyMember, Membership
    from app.models.record import MedicalRecord
    from app.models.user import User
    from app.services.erasure.cut import cut_login
    from app.services.erasure.engine import run_due_erasures

    token, unit_id = await _ctx(client, "person-seam@example.com")
    co_token = await _add_co_member(client, token, unit_id, "person-seam-co@example.com", mail=mail)
    uid = uuid.UUID((await client.get("/me", headers=_auth(co_token))).json()["id"])
    fid = uuid.UUID(unit_id)
    async with db.SessionLocal() as session:
        member = FamilyMember(family_id=fid, user_id=uid, display_name="Subject")
        session.add(member)
        await session.flush()
        mid = member.id
        await session.commit()
    for hereditary in (False, True):
        response = await client.post(
            f"/families/{fid}/records",
            json={
                "member_id": str(mid),
                "record_type": "condition",
                # Distinct titles: the same active condition twice is a 409 condition_exists.
                "title": "Hereditary condition" if hereditary else "Condition",
                "is_hereditary": hereditary,
            },
            headers=_auth(token),
        )
        assert response.status_code == 201, response.text
    async with db.SessionLocal() as session:
        user = await session.get(User, uid)
        parent, families, persons = await cut_login(
            session,
            user,
            shared={fid: (stays, None)},
            sole_family_ids=set(),
            via="self",
            actor_id=str(uid),
        )
        assert (families, persons) == (0, 1)
        parent_id = parent.id
        child = (
            await session.execute(
                select(ErasureRequest).where(ErasureRequest.parent_id == parent_id)
            )
        ).scalar_one()
        assert child.scope == "person" and child.target_member_id == mid
        assert child.options == {"stays": stays}
        await session.commit()
    assert (await client.get("/me", headers=_auth(co_token))).status_code == 401
    now = datetime.datetime.now(datetime.UTC)
    assert await run_due_erasures(now=now) == 1
    assert await run_due_erasures(now=now + datetime.timedelta(minutes=2)) == 1
    async with db.SessionLocal() as session:
        assert await session.get(User, uid) is None
        assert (await session.get(ErasureRequest, parent_id)).status == "completed"
        assert await session.get(Family, fid) is not None
        member = await session.get(FamilyMember, mid)
        assert (member is not None) == (stays != "nothing")
        if member is not None:
            assert member.user_id is None and member.erasure_requested_at is None
        records = list(
            (
                await session.execute(select(MedicalRecord).where(MedicalRecord.member_id == mid))
            ).scalars()
        )
        assert len(records) == int(stays == "placeholder_hereditary")
        assert all(record.is_hereditary for record in records)
        memberships = list(
            (await session.execute(select(Membership).where(Membership.family_id == fid))).scalars()
        )
        assert len(memberships) == 1 and memberships[0].role.value == "owner"
    assert (await client.get("/me", headers=_auth(token))).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "roles,expected",
    [
        (["viewer", "member", "admin", "admin"], 2),
        (["viewer", "member", "member"], 1),
        (["viewer", "viewer"], 0),
        (["member", "owner"], None),
    ],
)
async def test_close_account_auto_promotes_remaining_owner(client, roles, expected, *, mail):
    from app.models.audit import AuditAction, AuditLog
    from app.models.family import Membership, Role

    token, unit_id = await _ctx(client, "promote-owner@example.com")
    fid = uuid.UUID(unit_id)
    candidate_ids = []
    for index, role in enumerate(roles):
        co = await _add_co_member(client, token, unit_id, f"promote-{index}@example.com", mail=mail)
        uid = uuid.UUID((await client.get("/me", headers=_auth(co))).json()["id"])
        candidate_ids.append(uid)
        async with db.SessionLocal() as session:
            membership = (
                await session.execute(
                    select(Membership).where(Membership.family_id == fid, Membership.user_id == uid)
                )
            ).scalar_one()
            membership.role = Role(role)
            membership.created_at = datetime.datetime(2026, 1, index + 1, tzinfo=datetime.UTC)
            await session.commit()
    resp = await client.post(
        "/auth/close-account",
        json={"confirm": True, "password": "correct horse battery staple"},
        headers=_auth(token),
    )
    assert resp.status_code == 202, resp.text
    async with db.SessionLocal() as session:
        memberships = list(
            (await session.execute(select(Membership).where(Membership.family_id == fid))).scalars()
        )
        assert len(memberships) == len(roles)
        owners = [m.user_id for m in memberships if m.role == Role.owner]
        assert owners == [candidate_ids[expected if expected is not None else roles.index("owner")]]
        audits = list(
            (
                await session.execute(
                    select(AuditLog).where(
                        AuditLog.action == AuditAction.membership_role_change,
                        AuditLog.family_id == fid,
                    )
                )
            ).scalars()
        )
        assert len(audits) == (1 if expected is not None else 0)
        if audits:
            assert audits[0].reason == "auto-promoted on owner closure"
            assert audits[0].resource == str(candidate_ids[expected])


@pytest.mark.asyncio
@pytest.mark.parametrize("stays", ["everything", "nothing"])
async def test_cut_login_explicit_last_owner_requires_successor_before_cut(client, stays, *, mail):
    from app.models.family import Membership
    from app.models.user import User
    from app.services.erasure.cut import cut_login

    owner, unit = await _ctx(client, "cut-explicit-owner@example.com")
    await _add_co_member(client, owner, unit, "cut-explicit-co@example.com", mail=mail)
    uid = uuid.UUID((await client.get("/me", headers=_auth(owner))).json()["id"])
    async with db.SessionLocal() as session:
        user = await session.get(User, uid)
        with pytest.raises(ValueError, match="new_owner_required"):
            await cut_login(
                session,
                user,
                shared={uuid.UUID(unit): (stays, None)},
                sole_family_ids=set(),
                via="self",
                actor_id=str(uid),
            )
        assert user.is_active is True and user.token_version == 0
        assert (
            await session.execute(select(func.count()).select_from(ErasureRequest))
        ).scalar_one() == 0
        memberships = list(
            (
                await session.execute(
                    select(Membership).where(Membership.family_id == uuid.UUID(unit))
                )
            ).scalars()
        )
        assert len(memberships) == 2 and sum(m.role.value == "owner" for m in memberships) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("close_login", [False, True], ids=["family", "login"])
async def test_erase_totp_leg(client, close_login):
    from tests.test_twofa import _code

    token, unit_id = await _ctx(client, "erase-totp@example.com")
    setup = await client.post(
        "/auth/2fa/setup",
        headers=_auth(token),
        json={"current_password": "correct horse battery staple"},
    )
    assert setup.status_code == 200, setup.text
    secret = setup.json()["secret"]
    enabled = await client.post(
        "/auth/2fa/enable",
        json={"code": _code(secret), "current_password": "correct horse battery staple"},
        headers=_auth(token),
    )
    assert enabled.status_code == 200, enabled.text
    token = enabled.json()["session"]["access_token"]  # the enable ended the old pair
    path = "/auth/close-account" if close_login else f"/families/{unit_id}/erase"
    body = {
        "password": "correct horse battery staple",
        "confirm": True if close_login else "DELETE",
    }
    missing = await client.post(path, json=body, headers=_auth(token))
    assert missing.status_code == 400 and missing.json()["detail"] == "two-factor code is required"
    await forget_used_codes()
    body["totp_code"] = _code(secret)
    valid = await client.post(path, json=body, headers=_auth(token))
    assert valid.status_code == 202, valid.text


@pytest.mark.asyncio
async def test_close_account_queues_login_after_cut_commit(client):
    from app.deps import get_dispatcher
    from app.main import app
    from app.models.user import User
    from app.services.erasure.engine import run_due_erasures
    from app.tasks import _DEFER, ArqDispatcher

    token, unit_id = await _ctx(client, "queued-close@example.com")
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])

    async def enqueue(*args, **kwargs):
        async with db.SessionLocal() as session:
            user = await session.get(User, uid)
            assert user is not None and user.is_active is False and user.token_version == 1
            assert (
                await session.execute(
                    select(FamilyKey).where(FamilyKey.family_id == uuid.UUID(unit_id))
                )
            ).scalar_one_or_none() is None

    pool = SimpleNamespace(enqueue_job=AsyncMock(side_effect=enqueue))
    app.dependency_overrides[get_dispatcher] = lambda: ArqDispatcher(pool)
    response = await client.post(
        "/auth/close-account",
        headers=_auth(token),
        json={"confirm": True, "password": "correct horse battery staple"},
    )
    assert response.status_code == 202, response.text
    pool.enqueue_job.assert_awaited_once_with("erasure_wake", _defer_by=_DEFER)
    request_id = uuid.UUID(response.json()["request_id"])
    async with db.SessionLocal() as session:
        parent = await session.get(ErasureRequest, request_id)
        assert parent.scope == "login" and parent.status == "accepted"
        child = (
            await session.execute(
                select(ErasureRequest).where(ErasureRequest.parent_id == request_id)
            )
        ).scalar_one()
        assert child.scope == "family" and child.status == "accepted"
    assert (await client.get("/me", headers=_auth(token))).status_code == 401
    assert await run_due_erasures() == 1
    async with db.SessionLocal() as session:
        assert (await session.get(ErasureRequest, request_id)).status == "accepted"
        assert (await session.get(ErasureRequest, child.id)).status == "completed"
        assert await session.get(User, uid) is not None
    assert (
        await run_due_erasures(
            now=datetime.datetime.now(datetime.UTC) + datetime.timedelta(minutes=2)
        )
        == 1
    )
    async with db.SessionLocal() as session:
        assert (await session.get(ErasureRequest, request_id)).status == "completed"
        assert await session.get(User, uid) is None


@pytest.mark.asyncio
async def test_close_account_keeps_shared_family_connections_and_links(client, *, mail):
    from app.models.connection import ConnectionStatus, UnitConnection
    from app.models.member_link import LinkStatus, MemberLink
    from app.models.user import User

    token, unit_id = await _ctx(client, "bridge-close@example.com")
    await _add_co_member(client, token, unit_id, "bridge-co@example.com", mail=mail)
    other_token, other_id = await _ctx(client, "bridge-other@example.com")
    member = await _add_member(client, token, unit_id, "A")
    other_member = await _add_member(client, other_token, other_id, "B")
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    async with db.SessionLocal() as session:
        connection = UnitConnection(
            requester_family_id=uuid.UUID(unit_id),
            addressee_family_id=uuid.UUID(other_id),
            requested_by_user_id=uid,
            status=ConnectionStatus.accepted,
        )
        session.add(connection)
        await session.flush()
        link = MemberLink(
            connection_id=connection.id,
            a_family_id=uuid.UUID(unit_id),
            b_family_id=uuid.UUID(other_id),
            a_member_id=uuid.UUID(member["id"]),
            b_member_id=uuid.UUID(other_member["id"]),
            status=LinkStatus.confirmed,
        )
        session.add(link)
        await session.commit()
    resp = await client.post(
        "/auth/close-account",
        json={"confirm": True, "shared_data": "keep", "password": "correct horse battery staple"},
        headers=_auth(token),
    )
    assert resp.status_code == 202, resp.text
    async with db.SessionLocal() as session:
        assert await session.get(User, uid) is None
        stored_connection = await session.get(UnitConnection, connection.id)
        assert stored_connection is not None and stored_connection.requested_by_user_id is None
        assert stored_connection.status == ConnectionStatus.accepted
        stored_link = await session.get(MemberLink, link.id)
        assert stored_link is not None
        assert stored_link.status == LinkStatus.confirmed


async def _cut(client, token, unit_id):
    from app.services.erasure.cut import cut_family

    me = (await client.get("/me", headers=_auth(token))).json()
    async with db.SessionLocal() as session:
        result = await cut_family(
            session,
            uuid.UUID(unit_id),
            requested_by=uuid.UUID(me["id"]),
            via="self",
            actor_id=me["id"],
        )
        await session.commit()
        return result.request.id


@pytest.mark.asyncio
async def test_family_sweep_deletes_blob_committed_after_cut(client, tmp_path, monkeypatch):
    from app.models.document import Document, DocumentType
    from app.services.blobstore import FsBlobStore
    from app.services.erasure.engine import run_due_erasures
    from app.services.erasure.outbox import run_due_side_effects

    token, family_id = await _ctx(client, "late-family-file@example.com")
    member = await _add_member(client, token, family_id, "Subject")
    request_id = await _cut(client, token, family_id)
    store = FsBlobStore(str(tmp_path / "blobs"))
    monkeypatch.setattr("app.services.erasure.outbox.blob_store_for", lambda backend: store)
    ref = f"{family_id}/late-upload"
    await store.put(ref, b"already encrypted in-flight upload")
    async with db.SessionLocal() as session:
        document = Document(
            family_id=uuid.UUID(family_id),
            member_id=uuid.UUID(member["id"]),
            filename="late.txt",
            content_type="text/plain",
            size_bytes=1,
            document_type=DocumentType.other,
            content_ciphertext=b"",
            storage_backend="fs",
            storage_ref=ref,
        )
        session.add(document)
        await session.commit()
        document_id = document.id
        assert (
            await session.execute(
                select(ErasureSideEffect).where(ErasureSideEffect.kind == "blob_delete")
            )
        ).scalars().all() == []

    assert await run_due_erasures() == 1
    await run_due_side_effects()
    async with db.SessionLocal() as session:
        req = await session.get(ErasureRequest, request_id)
        assert req.status == "completed" and req.counts["documents"] == 1
        assert await session.get(Document, document_id) is None
        effect = (
            await session.execute(
                select(ErasureSideEffect).where(
                    ErasureSideEffect.request_id == request_id,
                    ErasureSideEffect.kind == "blob_delete",
                )
            )
        ).scalar_one()
        assert effect.payload == {"backend": "fs", "ref": ref}
        assert effect.completed_at is not None
    assert [path for path in (tmp_path / "blobs").rglob("*") if path.is_file()] == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scope,target_column", [("person", "target_member_id"), ("family", "target_family_id")]
)
@pytest.mark.parametrize("status", ["accepted", "running", "retrying", "stuck", "completed"])
async def test_unfinished_erasure_target_is_unique(client, scope, target_column, status):
    from sqlalchemy.exc import IntegrityError

    from app.services.erasure.cut import new_request

    target = uuid.uuid4()
    kwargs = {"scope": scope, "via": "operator", "requested_by": None, target_column: target}
    async with db.SessionLocal() as first, db.SessionLocal() as second:
        assert (await first.execute(select(ErasureRequest))).first() is None
        assert (await second.execute(select(ErasureRequest))).first() is None
        req = await new_request(first, **kwargs)
        req.status = status
        await first.commit()
        with pytest.raises(IntegrityError):
            await new_request(second, **kwargs)
        await second.rollback()
        assert second.is_active
        req.completed_at = datetime.datetime.now(datetime.UTC)
        await first.commit()
        replacement = await new_request(second, **kwargs)
        await second.commit()
        assert replacement.id != req.id


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scope,target_column",
    [("person", "target_member_id"), ("family", "target_family_id"), ("login", "target_user_id")],
)
async def test_reapply_uniqueness_is_separate_from_other_origins(client, scope, target_column):
    from sqlalchemy.exc import IntegrityError

    from app.services.erasure.cut import new_request

    target = uuid.uuid4()
    kwargs = {"scope": scope, "requested_by": None, target_column: target}
    async with db.SessionLocal() as session:
        await new_request(session, via="owner", **kwargs)
        await session.commit()
        replay = await new_request(session, via="reapply", options={"stays": "nothing"}, **kwargs)
        replay_id = replay.id
        await session.commit()
        with pytest.raises(IntegrityError):
            await new_request(session, via="reapply", options={"stays": "nothing"}, **kwargs)
        await session.rollback()
        replay = await session.get(ErasureRequest, replay_id)
        replay.status, replay.completed_at = "completed", datetime.datetime.now(datetime.UTC)
        await session.commit()
        replacement = await new_request(
            session, via="reapply", options={"stays": "nothing"}, **kwargs
        )
        assert replacement.id != replay_id
        await session.commit()


@pytest.mark.asyncio
async def test_cut_makes_family_unreadable_before_sweep(client):
    token, unit_id = await _ctx(client, "cut-only@example.com")
    alice = await _add_member(client, token, unit_id, "Alice")
    await _add_record(client, token, unit_id, alice["id"], "Cut-Condition")
    req_id = await _cut(client, token, unit_id)

    assert (
        await client.get(f"/families/{unit_id}/records", headers=_auth(token))
    ).status_code == 403
    async with db.SessionLocal() as session:
        assert (
            await session.execute(
                select(FamilyKey).where(FamilyKey.family_id == uuid.UUID(unit_id))
            )
        ).scalar_one_or_none() is None
        req = await session.get(ErasureRequest, req_id)
        assert req.status == "accepted" and req.target_family_id == uuid.UUID(unit_id)
        assert (await session.get(Family, uuid.UUID(unit_id))).erasure_requested_at is not None
        assert (
            await session.execute(
                select(func.count())
                .select_from(MedicalRecord)
                .where(MedicalRecord.family_id == uuid.UUID(unit_id))
            )
        ).scalar_one() == 1


@pytest.mark.asyncio
async def test_sweep_completes_request_and_deletes_rows(client):
    from app.services.erasure.engine import run_due_erasures

    token, unit_id = await _ctx(client, "sweep@example.com")
    alice = await _add_member(client, token, unit_id, "Alice")
    await _add_record(client, token, unit_id, alice["id"], "Sweep-Condition")
    from app.models.clinical_data_repair import ClinicalDataRepairState

    async with db.SessionLocal() as session:
        checkpoint = ClinicalDataRepairState(
            family_id=uuid.UUID(unit_id), repair_key="measurement_rollup_v1", phase="complete"
        )
        session.add(checkpoint)
        await session.commit()
        checkpoint_id = checkpoint.id
    req_id = await _cut(client, token, unit_id)

    assert await run_due_erasures() == 1
    async with db.SessionLocal() as session:
        req = await session.get(ErasureRequest, req_id)
        assert req.status == "completed" and req.completed_at is not None
        assert req.counts.get("medical_records") == 1
        assert await session.get(Family, uuid.UUID(unit_id)) is None
        assert await session.get(ClinicalDataRepairState, checkpoint_id) is None
        assert (
            await session.execute(
                select(func.count())
                .select_from(MedicalRecord)
                .where(MedicalRecord.family_id == uuid.UUID(unit_id))
            )
        ).scalar_one() == 0
    assert await run_due_erasures() == 0


@pytest.mark.asyncio
async def test_erase_endpoint_returns_202_with_request_id(client):
    token, unit_id = await _ctx(client, "erase202@example.com")
    resp = await client.post(
        f"/families/{unit_id}/erase",
        headers=_auth(token),
        json={"password": "correct horse battery staple", "confirm": "DELETE"},
    )
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body["erased"] is True and body["request_id"] and body["new_family_id"]
    status = await client.get(f"/erasure-requests/{body['request_id']}", headers=_auth(token))
    assert status.status_code == 200 and status.json()["status"] == "completed"
    assert set(status.json()) == {"id", "scope", "status", "accepted_at", "completed_at"}


@pytest.mark.asyncio
async def test_second_erase_of_same_family_is_404(client):
    token, unit_id = await _ctx(client, "twice@example.com")
    body = {"password": "correct horse battery staple", "confirm": "DELETE"}
    assert (
        await client.post(f"/families/{unit_id}/erase", json=body, headers=_auth(token))
    ).status_code == 202
    assert (
        await client.post(f"/families/{unit_id}/erase", json=body, headers=_auth(token))
    ).status_code == 404


@pytest.mark.asyncio
async def test_status_is_requester_only(client, *, mail):
    token, unit_id = await _ctx(client, "status-owner@example.com")
    co_token = await _add_co_member(client, token, unit_id, "status-co@example.com", mail=mail)
    req_id = await _cut(client, token, unit_id)
    assert (await client.get(f"/erasure-requests/{req_id}", headers=_auth(token))).json()[
        "status"
    ] == "accepted"
    assert (
        await client.get(f"/erasure-requests/{req_id}", headers=_auth(co_token))
    ).status_code == 404
    assert (
        await client.get(f"/erasure-requests/{uuid.uuid4()}", headers=_auth(token))
    ).status_code == 404
    assert (await client.get(f"/erasure-requests/{req_id}")).status_code == 401


@pytest.mark.asyncio
async def test_stale_running_request_is_reclaimed(client):
    from app.services.erasure.engine import HEARTBEAT_STALE, run_due_erasures

    token, unit_id = await _ctx(client, "stale@example.com")
    req_id = await _cut(client, token, unit_id)
    async with db.SessionLocal() as session:
        req = await session.get(ErasureRequest, req_id)
        req.status = "running"
        req.heartbeat_at = datetime.datetime.now(datetime.UTC) - HEARTBEAT_STALE * 2
        await session.commit()
    assert await run_due_erasures() == 1


@pytest.mark.asyncio
async def test_fresh_running_request_is_not_reclaimed(client):
    from app.services.erasure.engine import run_due_erasures

    token, unit_id = await _ctx(client, "fresh@example.com")
    req_id = await _cut(client, token, unit_id)
    async with db.SessionLocal() as session:
        req = await session.get(ErasureRequest, req_id)
        req.status = "running"
        req.heartbeat_at = datetime.datetime.now(datetime.UTC)
        await session.commit()
    assert await run_due_erasures() == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "cron_name,scan_name,day",
    [
        ("weekly_digest", "digest_counts", 4),
        ("caregiver_digest", "members_needing_attention", 5),
    ],
)
async def test_cron_over_erasure_pending_family_is_skipped(
    client, monkeypatch, cron_name, scan_name, day
):
    from app.services.digest import DigestCounts
    from app.worker import main as worker

    token, unit_id = await _ctx(client, "digest-skip@example.com")
    _control_token, control_id = await _ctx(client, "digest-control@example.com")
    async with db.SessionLocal() as session:
        for fid in (unit_id, control_id):
            fam = await session.get(Family, uuid.UUID(fid))
            fam.digest_email_enabled = fam.caregiver_digest_enabled = True
        await session.commit()
    await _cut(client, token, unit_id)

    class FixedDatetime(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 10, day, 18, tzinfo=datetime.UTC)

    monkeypatch.setattr(
        worker, "datetime", SimpleNamespace(datetime=FixedDatetime, UTC=datetime.UTC)
    )
    scan = AsyncMock(return_value=DigestCounts(1, 0, 0) if cron_name == "weekly_digest" else 1)
    module = "app.services.digest" if cron_name == "weekly_digest" else "app.services.caregiver"
    monkeypatch.setattr(f"{module}.{scan_name}", scan)
    sender = SimpleNamespace(send=AsyncMock())
    monkeypatch.setattr("app.services.email.get_email_sender", lambda: sender)
    assert await getattr(worker, cron_name)({}) == 1
    # The control is counted twice: by the cron's scan, then again by the dispatch guard
    # (`_digest_dispatch_callbacks`), which recomputes the body under its own freeze. The
    # erasure-pending family is counted by neither.
    assert [call.args[1] for call in scan.await_args_list] == [uuid.UUID(control_id)] * 2
    sender.send.assert_awaited_once()
    assert sender.send.await_args.kwargs["to"] == "digest-control@example.com"
    assert "digest-skip" not in sender.send.await_args.kwargs["text"]


@pytest.mark.asyncio
async def test_engine_failure_rolls_back_and_retries_until_stuck(client, monkeypatch, caplog):
    from app.services.erasure import engine, sweep
    from app.services.erasure.outbox import STUCK_AFTER_ATTEMPTS, backoff

    token, unit_id = await _ctx(client, "retry@example.com")
    req_id = await _cut(client, token, unit_id)

    async def fail(session, req):
        await sweep.sweep_family(session, req.target_family_id, request_id=req.id)
        raise OSError("private@example.com sensitive health data")

    monkeypatch.setattr(engine, "execute_request", fail)
    now = datetime.datetime.now(datetime.UTC)
    for attempt in range(1, STUCK_AFTER_ATTEMPTS + 1):
        assert await engine.run_due_erasures(now=now) == 0
        async with db.SessionLocal() as session:
            req = await session.get(ErasureRequest, req_id)
            assert req.attempts == attempt
            assert req.status == ("stuck" if attempt == 12 else "retrying")
            assert req.last_error == "OSError: erasure step failed"
            assert req.heartbeat_at is None
            assert req.next_attempt_at.replace(tzinfo=datetime.UTC) == now + backoff(attempt)
            assert await session.get(Family, uuid.UUID(unit_id)) is not None
        assert await engine.run_due_erasures(now=now) == 0
        now += backoff(attempt)
    assert "private@example.com" not in caplog.text
    assert "sensitive health data" not in caplog.text


@pytest.mark.asyncio
async def test_sweep_enqueues_recorded_blob_backends(client):
    from app.models.document import Document, DocumentType
    from app.services.erasure.engine import run_due_erasures

    token, unit_id = await _ctx(client, "backends@example.com")
    member = await _add_member(client, token, unit_id, "Subject")
    async with db.SessionLocal() as session:
        for backend in ("fs", "s3"):
            session.add(
                Document(
                    family_id=uuid.UUID(unit_id),
                    member_id=uuid.UUID(member["id"]),
                    filename="test.txt",
                    content_type="text/plain",
                    size_bytes=1,
                    document_type=DocumentType.letter,
                    content_ciphertext=b"",
                    storage_backend=backend,
                    storage_ref=f"{backend}/ref",
                )
            )
        await session.commit()
    req_id = await _cut(client, token, unit_id)
    async with db.SessionLocal() as session:
        effects = list(
            (
                await session.execute(
                    select(ErasureSideEffect).where(ErasureSideEffect.request_id == req_id)
                )
            ).scalars()
        )
        assert [e.payload for e in effects if e.kind == "blob_delete"] == []
        assert [e.payload for e in effects if e.kind == "ledger_mirror"] == [{}]
    assert await run_due_erasures() == 1
    async with db.SessionLocal() as session:
        effects = (
            (
                await session.execute(
                    select(ErasureSideEffect).where(ErasureSideEffect.request_id == req_id)
                )
            )
            .scalars()
            .all()
        )
        assert sorted(
            (e.payload for e in effects if e.kind == "blob_delete"), key=lambda p: p["backend"]
        ) == [{"backend": "fs", "ref": "fs/ref"}, {"backend": "s3", "ref": "s3/ref"}]


@pytest.mark.asyncio
async def test_arq_wake_runs_after_cut_commit_and_worker_crons_finish(client):
    from app.deps import get_dispatcher
    from app.main import app
    from app.services.erasure.ledger import read_mirror
    from app.tasks import _DEFER, ArqDispatcher
    from app.worker.main import erasure_effects_sweep, erasure_sweep

    token, unit_id = await _ctx(client, "queued@example.com")
    pool = SimpleNamespace(enqueue_job=AsyncMock())

    async def enqueue(*args, **kwargs):
        async with db.SessionLocal() as session:
            req = (await session.execute(select(ErasureRequest))).scalar_one()
            assert req.status == "accepted"
            assert (
                await session.execute(
                    select(FamilyKey).where(FamilyKey.family_id == uuid.UUID(unit_id))
                )
            ).scalar_one_or_none() is None

    pool.enqueue_job.side_effect = enqueue
    app.dependency_overrides[get_dispatcher] = lambda: ArqDispatcher(pool)
    response = await client.post(
        f"/families/{unit_id}/erase",
        headers=_auth(token),
        json={"password": "correct horse battery staple", "confirm": "DELETE"},
    )
    assert response.status_code == 202, response.text
    pool.enqueue_job.assert_awaited_once_with("erasure_wake", _defer_by=_DEFER)
    req_id = response.json()["request_id"]
    assert (await client.get(f"/erasure-requests/{req_id}", headers=_auth(token))).json()[
        "status"
    ] == "accepted"
    assert await erasure_sweep({}) == 1
    assert await erasure_effects_sweep({}) == 1
    assert [entry["request_id"] for entry in await read_mirror()] == [req_id]


@pytest.mark.asyncio
async def test_arq_wake_failure_falls_back_to_inline(client, caplog):
    from app.tasks import ArqDispatcher

    token, unit_id = await _ctx(client, "fallback@example.com")
    req_id = await _cut(client, token, unit_id)
    pool = SimpleNamespace(enqueue_job=AsyncMock(side_effect=OSError("private@example.com")))
    await ArqDispatcher(pool).wake_erasure()
    async with db.SessionLocal() as session:
        assert (await session.get(ErasureRequest, req_id)).status == "completed"
        assert all(
            effect.completed_at is not None
            for effect in (await session.execute(select(ErasureSideEffect))).scalars()
        )
    assert "private@example.com" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("configured", [True, False])
async def test_co_member_notice_uses_outbox_and_configured_delivery(
    client, monkeypatch, configured, *, mail
):
    from app.config import get_settings
    from app.services.erasure.outbox import NOTICE_TEMPLATES

    settings = get_settings()
    monkeypatch.setattr(settings, "email_backend", "smtp" if configured else "console")
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com" if configured else "")
    token, unit_id = await _ctx(client, "notice-owner@example.com")
    co_token = await _add_co_member(client, token, unit_id, "notice-co@example.com", mail=mail)
    co_id = (await client.get("/me", headers=_auth(co_token))).json()["id"]
    sender = SimpleNamespace(send=AsyncMock())
    monkeypatch.setattr("app.services.email.get_email_sender", lambda: sender)
    response = await client.post(
        f"/families/{unit_id}/erase",
        headers=_auth(token),
        json={"password": "correct horse battery staple", "confirm": "DELETE"},
    )
    assert response.status_code == 202, response.text
    async with db.SessionLocal() as session:
        notices = list(
            (
                await session.execute(
                    select(ErasureSideEffect).where(ErasureSideEffect.kind == "notice")
                )
            ).scalars()
        )
        assert len(notices) == 1 and notices[0].completed_at is not None
        assert notices[0].payload == {"user_id": co_id, "template": "family_erased"}
    if configured:
        subject, text = NOTICE_TEMPLATES["family_erased"]
        sender.send.assert_awaited_once_with(to="notice-co@example.com", subject=subject, text=text)
    else:
        sender.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_cut_deletes_capabilities_and_children_before_sweep(client):
    from app.models.api_key import ApiUsageDaily, PersonalAccessToken
    from app.models.document import Document, DocumentShareLink, DocumentType
    from app.models.family import Invitation, Role
    from app.models.intake import IntakeLink
    from app.models.report import ProfileShareLink
    from app.services.erasure.sweep import capability_tables

    token, unit_id = await _ctx(client, "capabilities@example.com")
    user_id = (await client.get("/me", headers=_auth(token))).json()["id"]
    member = await _add_member(client, token, unit_id, "Subject")
    fid, mid = uuid.UUID(unit_id), uuid.UUID(member["id"])
    expires = datetime.datetime.now(datetime.UTC) + datetime.timedelta(days=1)
    async with db.SessionLocal() as session:
        document = Document(
            family_id=fid,
            member_id=mid,
            filename="doc.txt",
            content_type="text/plain",
            size_bytes=1,
            document_type=DocumentType.letter,
            content_ciphertext=b"",
        )
        pat = PersonalAccessToken(
            family_id=fid,
            user_id=uuid.UUID(user_id),
            name="test",
            token_hash="pat",
            last_four="test",
            scopes=[],
        )
        session.add_all([document, pat])
        await session.flush()
        session.add_all(
            [
                ApiUsageDaily(key_id=pat.id, day=datetime.date.today()),
                DocumentShareLink(
                    family_id=fid, document_id=document.id, token="document", expires_at=expires
                ),
                ProfileShareLink(family_id=fid, member_id=mid, token="profile", expires_at=expires),
                IntakeLink(family_id=fid, member_id=mid, token_hash="intake", expires_at=expires),
                Invitation(
                    family_id=fid,
                    invited_by_user_id=uuid.UUID(user_id),
                    email="invited@example.com",
                    role=Role.member,
                    token="invitation",
                    expires_at=expires,
                ),
            ]
        )
        await session.commit()
    await _cut(client, token, unit_id)
    async with db.SessionLocal() as session:
        for table in capability_tables():
            assert (
                await session.execute(
                    select(func.count()).select_from(table).where(table.c.family_id == fid)
                )
            ).scalar_one() == 0, table.name
        assert (
            await session.execute(select(func.count()).select_from(ApiUsageDaily))
        ).scalar_one() == 0
        assert await session.get(Document, document.id) is not None


@pytest.mark.asyncio
async def test_waiting_request_rescheduled_without_failure_attempt(client, monkeypatch):
    from app.services.erasure import engine

    token, unit_id = await _ctx(client, "waiting@example.com")
    req_id = await _cut(client, token, unit_id)
    monkeypatch.setattr(engine, "execute_request", AsyncMock(return_value=False))
    now = datetime.datetime.now(datetime.UTC)
    assert await engine.run_due_erasures(now=now) == 0
    async with db.SessionLocal() as session:
        req = await session.get(ErasureRequest, req_id)
        assert req.status == "accepted" and req.attempts == 0
        assert req.heartbeat_at is None and req.completed_at is None
        assert req.next_attempt_at.replace(tzinfo=datetime.UTC) == now + datetime.timedelta(
            minutes=1
        )


def test_erasure_actions_are_security_retained():
    from app.models.audit import RETENTION_SECURITY, AuditAction, retention_class_for

    for action in (AuditAction.erasure_accept, AuditAction.erasure_complete):
        assert retention_class_for(action) == RETENTION_SECURITY


@pytest.mark.asyncio
async def test_family_sweep_checkpoints_counts_and_resumes_after_failure(
    client, tmp_path, monkeypatch
):
    from app.models.document import Document
    from app.services.blobstore import FsBlobStore
    from app.services.erasure import sweep
    from app.services.erasure.engine import run_due_erasures
    from app.services.erasure.outbox import backoff, run_due_side_effects

    token, unit_id = await _ctx(client, "checkpoint@example.com")
    member = await _add_member(client, token, unit_id, "Subject")
    await _add_record(client, token, unit_id, member["id"], "Condition")
    store = FsBlobStore(str(tmp_path / "blobs"))
    monkeypatch.setattr("app.services.documents.get_blob_store", lambda: store)
    monkeypatch.setattr("app.services.erasure.outbox.blob_store_for", lambda backend: store)
    uploaded = await client.post(
        f"/families/{unit_id}/documents",
        data={"member_id": member["id"], "exclude_from_processing": "true"},
        files={"file": ("checkpoint.txt", b"checkpoint upload", "text/plain")},
        headers=_auth(token),
    )
    assert uploaded.status_code == 201, uploaded.text
    document_id = uuid.UUID(uploaded.json()[0]["id"])
    req_id = await _cut(client, token, unit_id)
    real_delete = sweep.delete_where
    failed = False

    async def fail_once(session, table, predicate, counts, *, request_id):
        nonlocal failed
        if table.name == "family_members" and not failed:
            failed = True
            raise OSError("batch failed")
        await real_delete(session, table, predicate, counts, request_id=request_id)

    monkeypatch.setattr(sweep, "delete_where", fail_once)
    now = datetime.datetime.now(datetime.UTC)
    assert await run_due_erasures(now=now) == 0
    async with db.SessionLocal() as session:
        req = await session.get(ErasureRequest, req_id)
        assert req.status == "retrying" and req.attempts == 1
        assert req.counts["medical_records"] == 1
        assert req.counts["documents"] == 1
        assert await session.get(Document, document_id) is None
        effect = (
            await session.execute(
                select(ErasureSideEffect).where(
                    ErasureSideEffect.request_id == req_id,
                    ErasureSideEffect.kind == "blob_delete",
                )
            )
        ).scalar_one()
        effect_id = effect.id
        assert effect.payload["backend"] == "fs" and effect.completed_at is None
        assert (
            await session.execute(
                select(func.count())
                .select_from(MedicalRecord)
                .where(MedicalRecord.family_id == uuid.UUID(unit_id))
            )
        ).scalar_one() == 0
        assert await session.get(Family, uuid.UUID(unit_id)) is not None
    assert await run_due_erasures(now=now + backoff(1)) == 1
    async with db.SessionLocal() as session:
        req = await session.get(ErasureRequest, req_id)
        assert req.status == "completed"
        assert req.counts["medical_records"] == req.counts["families"] == 1
        assert req.counts["documents"] == 1
        assert await session.get(Family, uuid.UUID(unit_id)) is None
        assert (
            await session.execute(
                select(ErasureSideEffect.id).where(
                    ErasureSideEffect.request_id == req_id,
                    ErasureSideEffect.kind == "blob_delete",
                )
            )
        ).scalars().all() == [effect_id]
    await run_due_side_effects()
    assert [path for path in (tmp_path / "blobs").rglob("*") if path.is_file()] == []


@pytest.mark.asyncio
async def test_crash_after_last_batch_resumes_without_losing_counts(client, monkeypatch):
    from asyncio import CancelledError

    from app.services.erasure import engine

    token, unit_id = await _ctx(client, "last-batch@example.com")
    member = await _add_member(client, token, unit_id, "Subject")
    await _add_record(client, token, unit_id, member["id"], "Condition")
    req_id = await _cut(client, token, unit_id)
    now = datetime.datetime.now(datetime.UTC)
    real_audit = engine.record_audit
    monkeypatch.setattr(engine, "record_audit", AsyncMock(side_effect=CancelledError))
    with pytest.raises(CancelledError):
        await engine.run_due_erasures(now=now)
    async with db.SessionLocal() as session:
        req = await session.get(ErasureRequest, req_id)
        assert req.status == "running"
        assert req.counts["medical_records"] == req.counts["families"] == 1
        assert await session.get(Family, uuid.UUID(unit_id)) is None
    monkeypatch.setattr(engine, "record_audit", real_audit)
    assert await engine.run_due_erasures(now=now + engine.HEARTBEAT_STALE * 2) == 1
    async with db.SessionLocal() as session:
        req = await session.get(ErasureRequest, req_id)
        assert req.status == "completed" and req.attempts == 0
        assert req.counts["medical_records"] == req.counts["families"] == 1


@pytest.mark.asyncio
async def test_completion_audit_failure_retries_with_counts_preserved(client, monkeypatch):
    from app.services.erasure import engine
    from app.services.erasure.outbox import backoff

    token, unit_id = await _ctx(client, "audit-retry@example.com")
    req_id = await _cut(client, token, unit_id)
    real_audit = engine.record_audit
    monkeypatch.setattr(
        engine, "record_audit", AsyncMock(side_effect=OSError("private@example.com"))
    )
    now = datetime.datetime.now(datetime.UTC)
    assert await engine.run_due_erasures(now=now) == 0
    async with db.SessionLocal() as session:
        req = await session.get(ErasureRequest, req_id)
        assert req.status == "retrying" and req.attempts == 1
        assert req.counts["families"] == 1 and req.completed_at is None
        assert req.last_error == "OSError: erasure step failed"
        assert req.heartbeat_at is None
    monkeypatch.setattr(engine, "record_audit", real_audit)
    assert await engine.run_due_erasures(now=now + backoff(1)) == 1
    async with db.SessionLocal() as session:
        req = await session.get(ErasureRequest, req_id)
        assert req.status == "completed" and req.counts["families"] == 1


@pytest.mark.asyncio
async def test_erasure_request_round_trip(client):
    import app.db as _db
    from app.models.erasure import ErasureRequest, ErasureSideEffect

    now = datetime.datetime.now(datetime.UTC)
    target_family_id = uuid.uuid4()
    async with _db.SessionLocal() as session:
        req = ErasureRequest(
            scope="family",
            target_family_id=target_family_id,
            requested_via="self",
            options={},
            status="accepted",
            next_attempt_at=now,
            accepted_at=now,
        )
        session.add(req)
        await session.flush()
        effect = ErasureSideEffect(
            request_id=req.id, kind="ledger_mirror", payload={}, next_attempt_at=now
        )
        session.add(effect)
        await session.commit()
        request_id, effect_id = req.id, effect.id

    async with _db.SessionLocal() as session:
        fetched = await session.get(ErasureRequest, request_id)
        assert fetched is not None and fetched.attempts == 0 and fetched.counts == {}
        assert fetched.target_family_id == target_family_id
        assert fetched.status == "accepted" and fetched.options == {}
        assert fetched.completed_at is None and fetched.last_error is None
        assert fetched.created_at is not None and fetched.updated_at is not None
        side_effect = await session.get(ErasureSideEffect, effect_id)
        assert side_effect is not None and side_effect.request_id == request_id
        assert side_effect.kind == "ledger_mirror" and side_effect.payload == {}
        assert side_effect.attempts == 0 and side_effect.completed_at is None
        assert side_effect.last_error is None
        assert side_effect.created_at is not None and side_effect.updated_at is not None


@pytest.mark.asyncio
async def test_erasure_requested_at_round_trip(client):
    import app.db as _db
    from app.models.family import Family, FamilyMember

    now = datetime.datetime.now(datetime.UTC)
    async with _db.SessionLocal() as session:
        family = Family(name="Test family")
        session.add(family)
        await session.flush()
        member = FamilyMember(family_id=family.id, display_name="Test member")
        session.add(member)
        await session.flush()
        assert family.erasure_requested_at is None
        assert member.erasure_requested_at is None
        family.erasure_requested_at = now
        member.erasure_requested_at = now
        await session.commit()
        family_id, member_id = family.id, member.id

    async with _db.SessionLocal() as session:
        family = await session.get(Family, family_id)
        member = await session.get(FamilyMember, member_id)
        assert family is not None and member is not None
        # SQLite drops timezone information; the Postgres columns retain it.
        assert family.erasure_requested_at == now.replace(tzinfo=None)
        assert member.erasure_requested_at == now.replace(tzinfo=None)


def test_erasure_settings_defaults_and_environment_overrides(monkeypatch, tmp_path):
    from app.config import Settings

    for key in ("ERASURE_LEDGER_DIR", "BACKUP_MAX_DAYS", "AUDIT_RETENTION_DAYS_SECURITY"):
        monkeypatch.delenv(f"DM_{key}", raising=False)
    settings = Settings(_env_file=None)
    assert settings.erasure_ledger_dir == "/var/lib/dossiermd/erasure-ledger"
    assert settings.backup_max_days == 35
    assert settings.audit_retention_days_security == 730

    ledger_dir = str(tmp_path / "erasure-ledger")
    monkeypatch.setenv("DM_ERASURE_LEDGER_DIR", ledger_dir)
    monkeypatch.setenv("DM_BACKUP_MAX_DAYS", "30")
    monkeypatch.setenv("DM_AUDIT_RETENTION_DAYS_SECURITY", "365")
    settings = Settings(_env_file=None)
    assert settings.erasure_ledger_dir == ledger_dir
    assert settings.backup_max_days == 30
    assert settings.audit_retention_days_security == 365


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["failure", "waiting", "completed"])
@pytest.mark.parametrize("inject_now", [False, True])
async def test_engine_elapsed_attempt_uses_finish_time(client, monkeypatch, outcome, inject_now):
    from app.services.erasure import engine

    start = datetime.datetime(2026, 10, 4, 12, tzinfo=datetime.UTC)
    clock = SimpleNamespace(now=start)
    monkeypatch.setattr(
        engine,
        "datetime",
        SimpleNamespace(
            datetime=SimpleNamespace(now=lambda tz: clock.now),
            UTC=datetime.UTC,
            timedelta=datetime.timedelta,
        ),
    )
    async with db.SessionLocal() as session:
        req = ErasureRequest(
            scope="family",
            target_family_id=uuid.uuid4(),
            requested_via="self",
            accepted_at=start,
            next_attempt_at=start,
        )
        session.add(req)
        await session.commit()
        request_id = req.id

    async def elapsed_attempt(session, req):
        clock.now += datetime.timedelta(minutes=3)
        if outcome == "failure":
            raise OSError("erasure step failed")
        return outcome == "completed"

    execute = AsyncMock(side_effect=elapsed_attempt)
    monkeypatch.setattr(engine, "execute_request", execute)
    assert await engine.run_due_erasures(now=start if inject_now else None) == (
        outcome == "completed"
    )
    finish = start if inject_now else clock.now
    async with db.SessionLocal() as session:
        req = await session.get(ErasureRequest, request_id)
        if outcome == "completed":
            assert req.completed_at.replace(tzinfo=datetime.UTC) == finish
        else:
            retry_at = req.next_attempt_at.replace(tzinfo=datetime.UTC)
            assert retry_at == finish + datetime.timedelta(minutes=1)
            assert retry_at > finish
            assert req.attempts == (outcome == "failure")
    assert await engine.run_due_erasures(now=start if inject_now else None) == 0
    execute.assert_awaited_once()


@pytest.mark.asyncio
async def test_engine_later_claim_has_fresh_heartbeat(client, monkeypatch):
    from app.services.erasure import engine

    start = datetime.datetime(2026, 10, 4, 12, tzinfo=datetime.UTC)
    clock = SimpleNamespace(now=start)
    monkeypatch.setattr(
        engine,
        "datetime",
        SimpleNamespace(
            datetime=SimpleNamespace(now=lambda tz: clock.now),
            UTC=datetime.UTC,
            timedelta=datetime.timedelta,
        ),
    )
    async with db.SessionLocal() as session:
        for offset in range(2):
            session.add(
                ErasureRequest(
                    scope="family",
                    target_family_id=uuid.uuid4(),
                    requested_via="self",
                    accepted_at=start + datetime.timedelta(seconds=offset),
                    next_attempt_at=start,
                )
            )
        await session.commit()

    heartbeats = []

    async def elapsed_attempt(session, req):
        heartbeats.append(req.heartbeat_at.replace(tzinfo=datetime.UTC))
        clock.now += engine.HEARTBEAT_STALE * 2
        return True

    monkeypatch.setattr(engine, "execute_request", elapsed_attempt)
    assert await engine.run_due_erasures() == 2
    assert heartbeats == [start, start + engine.HEARTBEAT_STALE * 2]


async def test_ready_login_completes_despite_due_child_backlog(client):
    from app.models.user import User
    from app.services.erasure.cut import new_request
    from app.services.erasure.engine import run_due_erasures

    token, _unit_id = await _ctx(client, "backlog-close@example.com")
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    now = datetime.datetime.now(datetime.UTC)
    async with db.SessionLocal() as session:
        user = await session.get(User, uid)
        user.is_active = False
        ready = await new_request(
            session, scope="login", via="self", requested_by=uid, target_user_id=uid
        )
        ready.next_attempt_at = now - datetime.timedelta(minutes=2)
        ready.accepted_at = now - datetime.timedelta(hours=1)
        child = await new_request(
            session,
            scope="family",
            via="self",
            requested_by=uid,
            target_family_id=uuid.uuid4(),
            parent_id=ready.id,
        )
        child.status, child.completed_at = "completed", now
        backlog_parent = await new_request(
            session,
            scope="login",
            via="self",
            requested_by=None,
            target_user_id=uuid.uuid4(),
        )
        backlog_parent.next_attempt_at = now + datetime.timedelta(hours=1)
        for index in range(10):
            pending = await new_request(
                session,
                scope="family",
                via="self",
                requested_by=None,
                target_family_id=uuid.uuid4(),
                parent_id=backlog_parent.id,
            )
            # Two children precede the ready login by due time; the other eight
            # have older acceptance times but later due times and must follow it.
            pending.next_attempt_at = now - datetime.timedelta(minutes=3 if index < 2 else 1)
            pending.accepted_at = now - datetime.timedelta(hours=2)
        await session.commit()
        ready_id, backlog_id = ready.id, backlog_parent.id

    for _ in range(2):
        await run_due_erasures(now=now, limit=2)
    async with db.SessionLocal() as session:
        assert (await session.get(ErasureRequest, ready_id)).status == "completed"
        assert await session.get(User, uid) is None
        assert (
            await session.execute(
                select(func.count())
                .select_from(ErasureRequest)
                .where(
                    ErasureRequest.parent_id == backlog_id,
                    ErasureRequest.status != "completed",
                )
            )
        ).scalar_one() > 2


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_at", ["delete", "commit"])
async def test_login_delete_rollback_sends_no_email_and_successful_retry_sends_once(
    client, monkeypatch, failure_at, *, mail
):
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.models.user import User
    from app.services.erasure import login, sweep
    from app.services.erasure.engine import run_due_erasures

    token, fid = await _ctx(client, "email-rollback@example.com")
    await _add_co_member(client, token, fid, "email-rollback-co@example.com", mail=mail)
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    monkeypatch.setattr("app.tasks.InlineDispatcher.wake_erasure", AsyncMock())
    response = await client.post(
        "/auth/close-account",
        json={"confirm": True, "password": "correct horse battery staple"},
        headers=_auth(token),
    )
    assert response.status_code == 202
    request_id = uuid.UUID(response.json()["request_id"])
    sent = []

    class Sender:
        async def send(self, *, to, subject, text):
            sent.append(to)

    monkeypatch.setattr(login, "email_delivery_configured", lambda: True)
    monkeypatch.setattr("app.services.email.get_email_sender", lambda: Sender())
    delete_where, commit = sweep.delete_where, AsyncSession.commit
    fail = True

    async def failing_delete(session, table, *args, **kwargs):
        nonlocal fail
        result = await delete_where(session, table, *args, **kwargs)
        if fail and table.name == "users":
            fail = False
            raise RuntimeError("delete failed")
        return result

    async def failing_commit(session):
        nonlocal fail
        if fail and any(
            isinstance(row, ErasureRequest) and row.id == request_id and row.status == "completed"
            for row in session.identity_map.values()
        ):
            fail = False
            await session.flush()
            raise RuntimeError("commit failed")
        await commit(session)

    if failure_at == "delete":
        monkeypatch.setattr(sweep, "delete_where", failing_delete)
    else:
        monkeypatch.setattr(AsyncSession, "commit", failing_commit)
    now = datetime.datetime.now(datetime.UTC)
    assert await run_due_erasures(now=now) == 0
    assert sent == []
    async with db.SessionLocal() as session:
        assert await session.get(User, uid) is not None
        request = await session.get(ErasureRequest, request_id)
        assert request.status == "retrying" and request.attempts == 1
    assert await run_due_erasures(now=now + datetime.timedelta(minutes=2)) == 1
    assert sent == ["email-rollback@example.com"]
    async with db.SessionLocal() as session:
        assert await session.get(User, uid) is None
        assert (await session.get(ErasureRequest, request_id)).status == "completed"
    assert await run_due_erasures(now=now + datetime.timedelta(minutes=3)) == 0
    assert sent == ["email-rollback@example.com"]


@pytest.mark.asyncio
async def test_inline_closure_completes_sole_family_and_login_in_one_request(client):
    from app.models.family import Family
    from app.models.user import User

    token, fid = await _ctx(client, "inline-sole@example.com")
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    response = await client.post(
        "/auth/close-account",
        headers=_auth(token),
        json={"confirm": True, "password": "correct horse battery staple"},
    )
    assert response.status_code == 202, response.text
    async with db.SessionLocal() as session:
        parent = await session.get(ErasureRequest, uuid.UUID(response.json()["request_id"]))
        child = await session.scalar(
            select(ErasureRequest).where(ErasureRequest.parent_id == parent.id)
        )
        assert child.scope == "family" and child.status == "completed"
        assert await session.get(Family, uuid.UUID(fid)) is None
        assert parent.status == "completed"
        assert await session.get(User, uid) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("parent_status", ["accepted", "retrying", "running", "stuck", "completed"])
async def test_completed_child_wakes_only_waiting_parent_in_same_transaction(client, parent_status):
    from app.services.erasure.cut import new_request
    from app.services.erasure.engine import run_due_erasures

    now = datetime.datetime.now(datetime.UTC)
    later = now + datetime.timedelta(hours=1)
    async with db.SessionLocal() as session:
        parent = await new_request(
            session, scope="login", via="self", requested_by=None, target_user_id=uuid.uuid4()
        )
        parent.status = parent_status
        parent.next_attempt_at = later
        parent.heartbeat_at = now
        child = await new_request(
            session,
            scope="family",
            via="self",
            requested_by=None,
            target_family_id=uuid.uuid4(),
            parent_id=parent.id,
        )
        parent_id, child_id = parent.id, child.id
        await session.commit()
    assert await run_due_erasures(now=now + datetime.timedelta(seconds=1)) == 1
    async with db.SessionLocal() as session:
        assert (await session.get(ErasureRequest, child_id)).status == "completed"
        parent = await session.get(ErasureRequest, parent_id)
        assert parent.status == parent_status
        expected = (
            later
            if parent_status in ("completed", "stuck")
            else now + datetime.timedelta(seconds=1)
        )
        assert parent.next_attempt_at == expected.replace(tzinfo=None)


@pytest.mark.asyncio
async def test_inline_closure_drains_past_batch_of_waiting_parents(client, monkeypatch):
    from app.models.user import User
    from app.services.erasure import engine
    from app.services.erasure.cut import new_request

    token, fid = await _ctx(client, "inline-backlog@example.com")
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    now = datetime.datetime.now(datetime.UTC)
    async with db.SessionLocal() as session:
        for _ in range(20):
            parent = await new_request(
                session,
                scope="login",
                via="self",
                requested_by=None,
                target_user_id=uuid.uuid4(),
            )
            parent.next_attempt_at = now - datetime.timedelta(minutes=2)
            child = await new_request(
                session,
                scope="family",
                via="self",
                requested_by=None,
                target_family_id=uuid.uuid4(),
                parent_id=parent.id,
            )
            child.next_attempt_at = now - datetime.timedelta(minutes=1)
        await session.commit()

    run, completions = engine.run_due_erasures, []

    async def track_pass():
        completed = await run()
        completions.append(completed)
        return completed

    monkeypatch.setattr(engine, "run_due_erasures", track_pass)
    response = await client.post(
        "/auth/close-account",
        headers=_auth(token),
        json={"confirm": True, "password": "correct horse battery staple"},
    )
    assert response.status_code == 202, response.text
    assert completions[0] == 0  # The first real batch only reschedules waiting parents.
    async with db.SessionLocal() as session:
        parent = await session.get(ErasureRequest, uuid.UUID(response.json()["request_id"]))
        child = await session.scalar(
            select(ErasureRequest).where(ErasureRequest.parent_id == parent.id)
        )
        assert child.status == parent.status == "completed"
        assert await session.get(Family, uuid.UUID(fid)) is None
        assert await session.get(User, uid) is None
        assert not list(
            await session.scalars(
                select(ErasureSideEffect).where(
                    ErasureSideEffect.request_id.in_([parent.id, child.id]),
                    ErasureSideEffect.completed_at.is_(None),
                )
            )
        )


@pytest.mark.asyncio
async def test_parent_wait_reschedule_preserves_child_wake_after_open_child_read(
    client, monkeypatch
):
    from app.models.user import User
    from app.services.erasure import engine
    from app.services.erasure.cut import new_request

    token, _ = await _ctx(client, "interleaved-wake@example.com")
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    now = datetime.datetime.now(datetime.UTC)
    async with db.SessionLocal() as session:
        (await session.get(User, uid)).is_active = False
        parent = await new_request(
            session,
            scope="login",
            via="self",
            requested_by=uid,
            target_user_id=uid,
        )
        parent.next_attempt_at = now - datetime.timedelta(minutes=2)
        child = await new_request(
            session,
            scope="family",
            via="self",
            requested_by=uid,
            target_family_id=uuid.uuid4(),
            parent_id=parent.id,
        )
        child.next_attempt_at = now - datetime.timedelta(minutes=1)
        parent_id, child_id = parent.id, child.id
        await session.commit()

    execute = engine.execute_request
    interleaved = False
    reads = []

    def track_sql(connection, cursor, statement, parameters, context, executemany):
        if context.compiled is None or not context.compiled.statement.is_select:
            return
        query = context.compiled.statement
        if getattr(query, "_for_update_arg", None) is not None:
            reads.append("lock")
        elif list(query.selected_columns.keys()) == ["count"]:
            reads.append("children")

    async def complete_child_after_parent_read(session, req):
        nonlocal interleaved
        if req.id == parent_id:
            reads.clear()  # Exclude the earlier claim lock, which commits separately.
        finished = await execute(session, req)
        if req.id == parent_id and not finished:
            assert reads == ["lock", "children"]
            # SQLite has no FOR UPDATE; run a real child pass in its own sessions
            # after the parent's open-child read, before its waiting-state commit.
            interleaved = True
            assert await engine.run_due_erasures(now=now, limit=1) == 1
        return finished

    monkeypatch.setattr(engine, "execute_request", complete_child_after_parent_read)
    sql_engine = db.SessionLocal.kw["bind"].sync_engine
    event.listen(sql_engine, "before_cursor_execute", track_sql)
    try:
        assert await engine.run_due_erasures(now=now, limit=1) == 0
    finally:
        event.remove(sql_engine, "before_cursor_execute", track_sql)
    assert interleaved
    async with db.SessionLocal() as session:
        assert (await session.get(ErasureRequest, child_id)).status == "completed"
        parent = await session.get(ErasureRequest, parent_id)
        assert parent.status == "accepted" and parent.attempts == 0
        assert parent.next_attempt_at.replace(tzinfo=datetime.UTC) == now
    assert await engine.run_due_erasures(now=now) == 1
    async with db.SessionLocal() as session:
        assert (await session.get(ErasureRequest, parent_id)).status == "completed"
        assert await session.get(User, uid) is None


async def test_login_deletion_preserves_other_family_discovery_code(client):
    from app.models.connection_code import ConnectionCode
    from app.models.family import Membership
    from app.models.user import User
    from app.services.connection_codes import connection_code_hash
    from tests.connection_code_support import make_code_case

    codes = await make_code_case(client)
    issued = await codes.mint()
    async with db.SessionLocal() as session:
        creator = await session.scalar(
            select(Membership.user_id).where(Membership.family_id == uuid.UUID(codes.source_id))
        )
        row = await session.scalar(
            select(ConnectionCode).where(ConnectionCode.family_id == uuid.UUID(codes.target_id))
        )
        # A co-admin may have minted for a family it later leaves; provenance is not authority.
        row.created_by_user_id = creator
        await session.flush()
        await session.delete(await session.get(User, creator))
        await session.flush()
        await session.refresh(row)
        assert row.created_by_user_id is None
        assert row.token_hash == connection_code_hash(issued["code"])
        await session.commit()


@pytest.mark.asyncio
async def test_family_cut_clears_every_emergency_key_at_once(client):
    """The cut switches each grant off and drops every key it held, the device-sealed
    emergency key and approval included, without waiting for the sweep."""
    from app.models.breakglass import BreakGlassGrant
    from app.models.connection import ConnectionStatus, UnitConnection

    token, family_id = await _ctx(client, "cut-grant-keys@example.com")
    _, other_id = await _ctx(client, "cut-grant-other@example.com")
    member = await _add_member(client, token, family_id, "Subject")
    async with db.SessionLocal() as session:
        connection = UnitConnection(
            requester_family_id=uuid.UUID(family_id),
            addressee_family_id=uuid.UUID(other_id),
            status=ConnectionStatus.accepted,
        )
        session.add(connection)
        await session.flush()
        grant = BreakGlassGrant(
            family_id=uuid.UUID(family_id),
            member_id=uuid.UUID(member["id"]),
            connection_id=connection.id,
            wrapped_emergency_key=b"e" * 60,
            sealed_approval=b"a" * 60,
        )
        session.add(grant)
        await session.commit()
        grant_id = grant.id
    await _cut(client, token, family_id)
    async with db.SessionLocal() as session:
        grant = await session.get(BreakGlassGrant, grant_id)
        assert grant.active is False
        assert (grant.wrapped_emergency_key, grant.sealed_approval) == (None, None)
