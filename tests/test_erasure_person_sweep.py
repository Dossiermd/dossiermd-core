"""Pending-person reads return 404, including member-filtered measurements.

The data is still present between the synchronous access cut and the worker sweep;
member resolution must hide it immediately rather than waiting for row deletion.
"""

from __future__ import annotations

import datetime
import io
import json
import uuid
import zipfile

import pytest
import pytest_asyncio
from fastapi import HTTPException

from app import db
from app.api.members import _get_member
from app.main import app
from app.models.family import FamilyMember
from app.models.record import MedicalRecord
from tests.account_acceptance import valid_acceptance
from tests.invitation_helpers import complete_invite_signup
from tests.report_review_cases import (  # noqa: F401 — enforced_mode is a fixture
    enforced_mode,
)


@pytest.fixture(autouse=True)
def ledger_dir(tmp_path, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "erasure_ledger_dir", str(tmp_path / "ledger"))


def test_person_sweep_covers_every_member_fk():
    """Every member FK, including SET NULL, is swept or deliberately excluded."""
    from app.models import Base
    from app.services.erasure.sweep import PERSON_SWEEP_EXCLUDED, person_fk_columns

    covered = {(table.name, col.name) for table, col in person_fk_columns()}
    found = set()
    for table in Base.metadata.tables.values():
        for col in table.c:
            for fk in col.foreign_keys:
                if fk.column.table.name == "family_members" and table.name != "family_members":
                    key = (table.name, col.name)
                    found.add(key)
                    assert key in covered or table.name in PERSON_SWEEP_EXCLUDED, key
    assert found == covered
    assert PERSON_SWEEP_EXCLUDED.keys() <= Base.metadata.tables.keys()
    assert all(PERSON_SWEEP_EXCLUDED.values())


async def _person_context(client, email):
    from tests.erasure_helpers import _add_member, _auth, _ctx

    token, family_id = await _ctx(client, email)
    headers = _auth(token)
    me = (await client.get("/me", headers=headers)).json()
    member = await _add_member(client, token, family_id, "Subject")
    return family_id, member["id"], me["id"], headers


@pytest.mark.asyncio
async def test_delete_member_removes_insurance_and_expenses(client):
    """Person deletion removes the original rows rather than orphaning their health data."""
    from sqlalchemy import func, or_, select

    from app.models import Base
    from app.models.feature_flag import FeatureFlag

    family_id, member_id, _, headers = await _person_context(client, "person-insurance@example.com")
    async with db.SessionLocal() as session:
        session.add(FeatureFlag(key="insurance", default_enabled=True))
        await session.commit()
    base = f"/families/{family_id}"
    policy = await client.post(
        f"{base}/insurance-policies",
        json={"member_id": member_id, "insurer": "Test insurer"},
        headers=headers,
    )
    assert policy.status_code == 201, policy.text
    claim = await client.post(
        f"{base}/insurance-claims",
        json={"member_id": member_id, "policy_id": policy.json()["id"], "status": "submitted"},
        headers=headers,
    )
    assert claim.status_code == 201, claim.text
    expense = await client.post(
        f"{base}/medical-expenses",
        json={
            "member_id": member_id,
            "claim_id": claim.json()["id"],
            "policy_id": policy.json()["id"],
            "expense_date": "2026-10-01",
            "category": "copay",
            "amount": 25,
        },
        headers=headers,
    )
    assert expense.status_code == 201, expense.text
    provider = await client.post(
        f"{base}/care-providers",
        json={"member_id": member_id, "name": "Test provider"},
        headers=headers,
    )
    assert provider.status_code == 201, provider.text
    created = {
        "insurance_policies": policy.json()["id"],
        "insurance_claims": claim.json()["id"],
        "medical_expenses": expense.json()["id"],
        "care_providers": provider.json()["id"],
    }
    deleted = await client.request(
        "DELETE",
        f"{base}/members/{member_id}",
        json={"password": "correct horse battery staple"},
        headers=headers,
    )
    assert deleted.status_code == 202, deleted.text
    request_id = uuid.UUID(deleted.json()["request_id"])
    from app.models.erasure import ErasureRequest

    async with db.SessionLocal() as session:
        request = await session.get(ErasureRequest, request_id)
        assert request.status == "completed", request.last_error
        for name, row_id in created.items():
            table = Base.metadata.tables[name]
            assert (
                await session.execute(select(table.c.id).where(table.c.id == uuid.UUID(row_id)))
            ).first() is None
            assert (
                await session.execute(
                    select(func.count())
                    .select_from(table)
                    .where(
                        table.c.family_id == uuid.UUID(family_id),
                        or_(table.c.member_id == uuid.UUID(member_id), table.c.member_id.is_(None)),
                    )
                )
            ).scalar_one() == 0, name


@pytest.mark.asyncio
async def test_delete_member_deletes_offloaded_files(client, tmp_path, monkeypatch):
    from sqlalchemy import select

    from app.models.erasure import ErasureSideEffect
    from app.services.blobstore import FsBlobStore

    store = FsBlobStore(str(tmp_path / "blobs"))
    monkeypatch.setattr("app.services.documents.get_blob_store", lambda: store)
    monkeypatch.setattr("app.services.erasure.outbox.blob_store_for", lambda backend: store)
    family_id, member_id, _, headers = await _person_context(client, "person-files@example.com")
    upload = await client.post(
        f"/families/{family_id}/documents",
        data={"member_id": member_id},
        files={"file": ("scan.txt", b"test offloaded document", "text/plain")},
        headers=headers,
    )
    assert upload.status_code == 201, upload.text
    assert [path for path in (tmp_path / "blobs").rglob("*") if path.is_file()]
    deleted = await client.request(
        "DELETE",
        f"/families/{family_id}/members/{member_id}",
        json={"password": "correct horse battery staple"},
        headers=headers,
    )
    assert deleted.status_code == 202, deleted.text
    assert [path for path in (tmp_path / "blobs").rglob("*") if path.is_file()] == []
    async with db.SessionLocal() as session:
        effect = (
            await session.execute(
                select(ErasureSideEffect).where(
                    ErasureSideEffect.request_id == uuid.UUID(deleted.json()["request_id"]),
                    ErasureSideEffect.kind == "blob_delete",
                )
            )
        ).scalar_one()
        assert set(effect.payload) == {"backend", "ref"}
        assert effect.payload["backend"] == "fs"
        assert effect.completed_at is not None


@pytest.mark.asyncio
async def test_in_flight_upload_after_person_cut_deletes_file(client, tmp_path, monkeypatch):
    from sqlalchemy import select

    from app.api import documents as documents_api
    from app.models.document import Document
    from app.models.erasure import ErasureRequest, ErasureSideEffect
    from app.services.blobstore import FsBlobStore
    from app.services.erasure.cut import cut_person
    from app.services.erasure.engine import run_due_erasures
    from app.services.erasure.outbox import run_due_side_effects

    store = FsBlobStore(str(tmp_path / "blobs"))
    monkeypatch.setattr("app.services.documents.get_blob_store", lambda: store)
    monkeypatch.setattr("app.services.erasure.outbox.blob_store_for", lambda backend: store)
    family_id, member_id, actor_id, headers = await _person_context(
        client, "in-flight-person@example.com"
    )
    store_documents = documents_api.store_documents
    request_id = None

    async def cut_before_storage(session, **kwargs):
        # The real upload has passed member validation and quota checks, but has
        # not inserted its document or written its file when the cut commits.
        nonlocal request_id
        assert kwargs["member_id"] == uuid.UUID(member_id)
        async with db.SessionLocal() as cutting_session:
            req = await cut_person(
                cutting_session,
                uuid.UUID(family_id),
                member_id=uuid.UUID(member_id),
                stays="nothing",
                new_owner_user_id=None,
                via="owner",
                actor_id=actor_id,
                detach=False,
            )
            assert req is not None
            request_id = req.id
            await cutting_session.commit()
        return await store_documents(session, **kwargs)

    monkeypatch.setattr(documents_api, "store_documents", cut_before_storage)
    upload = await client.post(
        f"/families/{family_id}/documents",
        data={"member_id": member_id, "exclude_from_processing": "true"},
        files={"file": ("late.txt", b"in-flight upload", "text/plain")},
        headers=headers,
    )
    assert upload.status_code == 201, upload.text
    document_id = uuid.UUID(upload.json()[0]["id"])
    async with db.SessionLocal() as session:
        document = await session.get(Document, document_id)
        assert document is not None
        payload = {"backend": "fs", "ref": document.storage_ref}
        assert await store.get(document.storage_ref)
        assert (
            await session.execute(
                select(ErasureSideEffect).where(ErasureSideEffect.kind == "blob_delete")
            )
        ).scalars().all() == []

    assert await run_due_erasures() == 1
    await run_due_side_effects()
    async with db.SessionLocal() as session:
        assert await session.get(Document, document_id) is None
        req = await session.get(ErasureRequest, request_id)
        assert req.status == "completed"
        effects = (
            (
                await session.execute(
                    select(ErasureSideEffect).where(
                        ErasureSideEffect.request_id == request_id,
                        ErasureSideEffect.kind == "blob_delete",
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(effects) == 1
        assert effects[0].payload == payload
        assert effects[0].completed_at is not None
    assert [path for path in (tmp_path / "blobs").rglob("*") if path.is_file()] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("winner_finishes", [False, True])
async def test_concurrent_person_acceptance_is_404(client, monkeypatch, winner_finishes):
    from unittest.mock import AsyncMock

    from sqlalchemy import select

    from app.models.erasure import ErasureRequest, ErasureSideEffect
    from app.services.erasure import cut
    from app.services.erasure.engine import run_due_erasures
    from app.tasks import InlineDispatcher

    family_id, member_id, actor_id, headers = await _person_context(
        client, "concurrent-person@example.com"
    )
    monkeypatch.setattr(InlineDispatcher, "wake_erasure", AsyncMock())
    new_request = cut.new_request
    winner_id = None
    competing = False
    duplicate_conflicts = []

    async def commit_competitor_after_check(session, **kwargs):
        nonlocal winner_id, competing
        if not competing:
            competing = True
            # The endpoint's session has already passed cut_person's pending
            # check. A second session passes it too, and commits first.
            async with db.SessionLocal() as first:
                member = await _get_member(first, uuid.UUID(family_id), uuid.UUID(member_id))
                assert member.erasure_requested_at is None
                winner = await cut.cut_person(
                    first,
                    uuid.UUID(family_id),
                    member_id=uuid.UUID(member_id),
                    stays="nothing",
                    new_owner_user_id=None,
                    via="owner",
                    actor_id=actor_id,
                    detach=False,
                )
                assert winner is not None
                winner_id = winner.id
                await first.commit()
        try:
            return await new_request(session, **kwargs)
        except LookupError as exc:
            duplicate_conflicts.append(exc)
            raise

    cut_person = cut.cut_person

    async def finish_winner_after_conflict(*args, **kwargs):
        try:
            return await cut_person(*args, **kwargs)
        except LookupError:
            # After the losing savepoint rolls back, the winner can finish before
            # the endpoint translates the conflict to its 404 response.
            if winner_finishes:
                assert await run_due_erasures() == 1
            raise

    monkeypatch.setattr("app.api.members.cut_person", finish_winner_after_conflict)
    monkeypatch.setattr(cut, "new_request", commit_competitor_after_check)
    response = await client.request(
        "DELETE",
        f"/families/{family_id}/members/{member_id}",
        json={"password": "correct horse battery staple"},
        headers=headers,
    )
    assert response.status_code == 404, response.text
    assert response.json()["detail"] == "family member not found"
    assert len(duplicate_conflicts) == 1
    async with db.SessionLocal() as session:
        requests = (await session.execute(select(ErasureRequest))).scalars().all()
        assert [req.id for req in requests] == [winner_id]
        assert requests[0].status == ("completed" if winner_finishes else "accepted")
        member = await session.get(FamilyMember, uuid.UUID(member_id))
        if winner_finishes:
            assert member is None
        else:
            assert member.erasure_requested_at is not None
        assert {
            effect.request_id
            for effect in (await session.execute(select(ErasureSideEffect))).scalars()
        } == {winner_id}


@pytest.mark.asyncio
async def test_person_cut_refreshes_pending_marker_under_lock(client, monkeypatch):
    from unittest.mock import AsyncMock

    from app.services.erasure import cut

    family_id, member_id, actor_id, _headers = await _person_context(
        client, "stale-person@example.com"
    )
    kwargs = dict(
        member_id=uuid.UUID(member_id),
        stays="nothing",
        new_owner_user_id=None,
        via="owner",
        actor_id=actor_id,
        detach=False,
    )
    async with db.SessionLocal() as stale:
        member = await stale.get(FamilyMember, uuid.UUID(member_id))
        assert member.erasure_requested_at is None
        async with db.SessionLocal() as first:
            await cut.cut_person(first, uuid.UUID(family_id), **kwargs)
            await first.commit()
        create = AsyncMock(side_effect=AssertionError("pending person must not create a request"))
        monkeypatch.setattr(cut, "new_request", create)
        with pytest.raises(LookupError, match="person not found"):
            await cut.cut_person(stale, uuid.UUID(family_id), **kwargs)
        create.assert_not_awaited()
        assert member.erasure_requested_at is not None
        assert stale.is_active


@pytest.mark.asyncio
@pytest.mark.parametrize("stored_year,kept", [(None, 1961), (1960, 1960)])
async def test_placeholder_keeps_the_year_of_birth(client, stored_year, kept):
    """The full date goes, but the year promised on the erasure screen stays."""
    import datetime

    from app.services.erasure.cut import cut_person
    from app.services.erasure.engine import run_due_erasures

    family_id, member_id, actor_id, _ = await _person_context(client, "person-year@example.com")
    mid = uuid.UUID(member_id)
    async with db.SessionLocal() as session:
        member = await session.get(FamilyMember, mid)
        member.birth_date, member.birth_year = datetime.date(1961, 4, 3), stored_year
        await session.commit()
        await cut_person(
            session,
            uuid.UUID(family_id),
            member_id=mid,
            stays="placeholder",
            new_owner_user_id=None,
            via="owner",
            actor_id=actor_id,
        )
        await session.commit()
    assert await run_due_erasures() == 1
    async with db.SessionLocal() as session:
        member = await session.get(FamilyMember, mid)
        assert (member.birth_date, member.birth_year) == (None, kept)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stays,person_row,hereditary_left",
    [
        ("placeholder", True, 0),
        ("placeholder_hereditary", True, 1),
        ("nothing", False, 0),
        ("everything", True, 1),
    ],
)
async def test_person_sweep_modes(client, stays, person_row, hereditary_left):
    from sqlalchemy import func, or_, select

    from app.models.erasure import ErasureRequest
    from app.models.relationship import MemberRelationship
    from app.services.erasure.cut import cut_person
    from app.services.erasure.engine import run_due_erasures

    family_id, member_id, actor_id, headers = await _person_context(
        client, "person-modes@example.com"
    )
    base = f"/families/{family_id}"
    owner_id = next(
        m["id"]
        for m in (await client.get(f"{base}/members", headers=headers)).json()
        if m["is_self"]
    )
    for title, hereditary in (("Ordinary", False), ("Hereditary", True)):
        record = await client.post(
            f"{base}/records",
            json={
                "member_id": member_id,
                "record_type": "condition",
                "title": title,
                "is_hereditary": hereditary,
            },
            headers=headers,
        )
        assert record.status_code == 201, record.text
    edge = await client.post(
        f"{base}/relationships",
        json={
            "from_member_id": owner_id,
            "to_member_id": member_id,
            "relation_type": "parent",
        },
        headers=headers,
    )
    assert edge.status_code == 201, edge.text
    fid, mid = uuid.UUID(family_id), uuid.UUID(member_id)
    async with db.SessionLocal() as session:
        request = await cut_person(
            session,
            fid,
            member_id=mid,
            stays=stays,
            new_owner_user_id=None,
            via="owner",
            actor_id=actor_id,
        )
        request_id = request.id
        await session.commit()
    pending = await client.get(f"{base}/members/{member_id}", headers=headers)
    assert pending.status_code == (200 if stays == "everything" else 404)
    assert await run_due_erasures() == 1
    async with db.SessionLocal() as session:
        request = await session.get(ErasureRequest, request_id)
        assert request.status == "completed", request.last_error
        member = await session.get(FamilyMember, mid)
        assert (member is not None) == person_row
        for hereditary, expected in ((False, int(stays == "everything")), (True, hereditary_left)):
            assert (
                await session.execute(
                    select(func.count())
                    .select_from(MedicalRecord)
                    .where(
                        MedicalRecord.member_id == mid,
                        MedicalRecord.is_hereditary == hereditary,
                    )
                )
            ).scalar_one() == expected
        edges = (
            await session.execute(
                select(func.count())
                .select_from(MemberRelationship)
                .where(
                    or_(
                        MemberRelationship.from_member_id == mid,
                        MemberRelationship.to_member_id == mid,
                    ),
                )
            )
        ).scalar_one()
        assert edges == int(person_row)
    if person_row:
        visible = await client.get(f"{base}/members/{member_id}", headers=headers)
        assert visible.status_code == 200, visible.text


@pytest.mark.asyncio
async def test_second_person_erasure_is_404(client):
    from unittest.mock import AsyncMock

    from app.deps import get_dispatcher

    family_id, member_id, _, headers = await _person_context(client, "person-repeat@example.com")
    app.dependency_overrides[get_dispatcher] = lambda: AsyncMock()
    url = f"/families/{family_id}/members/{member_id}"
    first = await client.request(
        "DELETE", url, json={"password": "correct horse battery staple"}, headers=headers
    )
    assert first.status_code == 202, first.text
    second = await client.request(
        "DELETE", url, json={"password": "correct horse battery staple"}, headers=headers
    )
    assert second.status_code == 404, second.text
    async with db.SessionLocal() as session:
        member = await session.get(FamilyMember, uuid.UUID(member_id))
        assert member is not None and member.erasure_requested_at is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("via,notice_count", [("self", 1), ("owner", 0)])
async def test_person_cut_detaches_login_and_revokes_capabilities(
    client, via, notice_count, *, mail
):
    from sqlalchemy import select

    from app.models.erasure import ErasureSideEffect
    from app.models.family import Membership
    from app.models.intake import IntakeLink
    from app.models.report import ProfileShareLink
    from app.services.erasure.cut import cut_person
    from tests.erasure_helpers import _add_co_member, _auth, _ctx

    owner_token, family_id = await _ctx(client, "person-cut-owner@example.com")
    subject_token = await _add_co_member(
        client, owner_token, family_id, "person-cut-subject@example.com", mail=mail
    )
    subject_id = uuid.UUID((await client.get("/me", headers=_auth(subject_token))).json()["id"])
    fid = uuid.UUID(family_id)
    async with db.SessionLocal() as session:
        subject = FamilyMember(family_id=fid, user_id=subject_id, display_name="Subject")
        session.add(subject)
        await session.flush()
        mid = subject.id
        expires = datetime.datetime.now(datetime.UTC) + datetime.timedelta(days=1)
        profile = ProfileShareLink(
            family_id=fid, member_id=mid, token="profile", expires_at=expires
        )
        intake = IntakeLink(family_id=fid, member_id=mid, token_hash="intake", expires_at=expires)
        session.add_all([profile, intake])
        await session.flush()
        profile_id, intake_id = profile.id, intake.id
        request = await cut_person(
            session,
            fid,
            user_id=subject_id,
            stays="placeholder",
            new_owner_user_id=None,
            via=via,
            actor_id=str(subject_id),
        )
        assert request.target_user_id == subject_id
        assert request.options == {"stays": "placeholder"}
        request_id = request.id
        await session.commit()
    async with db.SessionLocal() as session:
        assert (
            await session.execute(
                select(Membership.id).where(
                    Membership.family_id == fid,
                    Membership.user_id == subject_id,
                )
            )
        ).first() is None
        subject = await session.get(FamilyMember, mid)
        assert subject.user_id is None
        assert subject.journal_author_user_id is None
        assert subject.erasure_requested_at is not None
        assert await session.get(ProfileShareLink, profile_id) is None
        assert await session.get(IntakeLink, intake_id) is None
        notices = (
            (
                await session.execute(
                    select(ErasureSideEffect).where(
                        ErasureSideEffect.request_id == request_id,
                        ErasureSideEffect.kind == "notice",
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(notices) == notice_count
        assert all(effect.payload["template"] == "member_left" for effect in notices)
        assert all(effect.payload["user_id"] != str(subject_id) for effect in notices)
        with pytest.raises(LookupError):
            await cut_person(
                session,
                fid,
                member_id=mid,
                stays="nothing",
                new_owner_user_id=None,
                via=via,
                actor_id=str(subject_id),
            )


@pytest.mark.asyncio
async def test_person_cut_detaches_login_without_a_person(client, *, mail):
    from sqlalchemy import select

    from app.models.family import Membership
    from app.services.erasure.cut import cut_person
    from tests.erasure_helpers import _add_co_member, _auth, _ctx

    token, family_id = await _ctx(client, "no-person-owner@example.com")
    subject_token = await _add_co_member(
        client, token, family_id, "no-person-subject@example.com", mail=mail
    )
    user_id = uuid.UUID((await client.get("/me", headers=_auth(subject_token))).json()["id"])
    fid = uuid.UUID(family_id)
    async with db.SessionLocal() as session:
        request = await cut_person(
            session,
            fid,
            user_id=user_id,
            stays="nothing",
            new_owner_user_id=None,
            via="self",
            actor_id=str(user_id),
        )
        assert request is None
        await session.commit()
        assert (
            await session.execute(
                select(Membership.id).where(
                    Membership.family_id == fid,
                    Membership.user_id == user_id,
                )
            )
        ).first() is None
        with pytest.raises(LookupError):
            await cut_person(
                session,
                fid,
                member_id=uuid.uuid4(),
                stays="nothing",
                new_owner_user_id=None,
                via="self",
                actor_id=str(user_id),
            )


@pytest.mark.asyncio
async def test_person_cut_revokes_pending_invites_before_sweep(client, *, mail):
    """An old token cannot reclaim either a pending person or the retained placeholder."""
    from app.models.family import Invitation, InvitationStatus
    from app.services.erasure.cut import cut_person
    from app.services.erasure.engine import run_due_erasures

    family_id, member_id, actor_id, headers = await _person_context(
        client, "invite-cut-owner@example.com"
    )
    invited = await client.post(
        f"/units/{family_id}/invitations",
        json={"email": "invite-cut-subject@example.com", "role": "member", "member_id": member_id},
        headers=headers,
    )
    assert invited.status_code == 201, invited.text
    async with db.SessionLocal() as session:
        await cut_person(
            session,
            uuid.UUID(family_id),
            member_id=uuid.UUID(member_id),
            stays="placeholder",
            new_owner_user_id=None,
            via="owner",
            actor_id=actor_id,
        )
        await session.commit()
    accepted = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-accept",
        body={
            "acceptance": valid_acceptance(),
            "token": invited.json()["token"],
            "password": "correct horse battery staple",
            "country": "GB",
        },
    )
    # The revoked offer no longer opens: the capability transport's one refusal.
    assert accepted.status_code == 404, accepted.text
    assert accepted.json()["detail"]["code"] == "capability_unavailable"
    assert await run_due_erasures() == 1
    accepted = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-accept",
        body={
            "acceptance": valid_acceptance(),
            "token": invited.json()["token"],
            "password": "correct horse battery staple",
            "country": "GB",
        },
    )
    # The revoked offer no longer opens: the capability transport's one refusal.
    assert accepted.status_code == 404, accepted.text
    assert accepted.json()["detail"]["code"] == "capability_unavailable"
    async with db.SessionLocal() as session:
        row = await session.get(Invitation, uuid.UUID(invited.json()["id"]))
        assert row is not None and row.status == InvitationStatus.revoked


@pytest_asyncio.fixture
async def pending_person(client):
    registered = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": "pending-person@example.com",
            "password": "correct horse battery staple",
            "display_name": "Owner",
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert registered.status_code == 201, registered.text
    headers = {"Authorization": f"Bearer {registered.json()['access_token']}"}
    me = await client.get("/me", headers=headers)
    assert me.status_code == 200, me.text
    family_id = me.json()["units"][0]["id"]
    base = f"/families/{family_id}"
    members = await client.get(f"{base}/members", headers=headers)
    assert members.status_code == 200, members.text
    active_id = members.json()[0]["id"]
    created = await client.post(
        f"{base}/members", json={"display_name": "Managed person"}, headers=headers
    )
    assert created.status_code == 201, created.text
    member_id = created.json()["id"]
    day = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
    payloads = {
        "records": {"record_type": "condition", "title": "Test condition"},
        "measurements": {
            "metric_type": "weight",
            "unit": "kg",
            "value": 70,
            "measured_at": f"{day}T08:00:00Z",
        },
        "lab-panels": {
            "panel_type": "hba1c",
            "panel_name": "Test panel",
            "collected_on": day,
            "results": [{"analyte": "hba1c", "value": 5.0, "unit": "%"}],
        },
        "supplements": {"name": "Test supplement", "frequency": "daily"},
    }
    record_id = None
    for endpoint, payload in payloads.items():
        response = await client.post(
            f"{base}/{endpoint}", json={"member_id": member_id, **payload}, headers=headers
        )
        assert response.status_code == 201, response.text
        if endpoint == "records":
            record_id = response.json()["id"]
    document = await client.post(
        f"{base}/documents",
        files={"file": ("test.txt", b"Test document", "text/plain")},
        data={"member_id": member_id},
        headers=headers,
    )
    assert document.status_code == 201, document.text
    journal = await client.put(
        f"{base}/journal-entries",
        json={"member_id": member_id, "entry_date": day, "text": "Test entry"},
        headers=headers,
    )
    assert journal.status_code == 200, journal.text
    for endpoint in (*payloads, "documents", "journal-entries"):
        response = await client.get(
            f"{base}/{endpoint}", params={"member_id": member_id}, headers=headers
        )
        assert response.status_code == 200, response.text
        assert len(response.json()) == 1, endpoint

    async with db.SessionLocal() as session:
        member = await session.get(FamilyMember, uuid.UUID(member_id))
        assert member is not None
        member.erasure_requested_at = datetime.datetime.now(datetime.UTC)
        await session.commit()
    return base, family_id, member_id, active_id, record_id, headers


@pytest.mark.asyncio
async def test_member_list_omits_pending_person_without_waiting_for_sweep(client, pending_person):
    base, _, member_id, active_id, record_id, headers = pending_person
    response = await client.get(f"{base}/members", headers=headers)
    assert response.status_code == 200, response.text
    assert {member["id"] for member in response.json()} == {active_id}
    async with db.SessionLocal() as session:
        member = await session.get(FamilyMember, uuid.UUID(member_id))
        assert member is not None and member.erasure_requested_at is not None
        assert await session.get(MedicalRecord, uuid.UUID(record_id)) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "endpoint",
    ["records", "documents", "measurements", "lab-panels", "supplements", "journal-entries"],
)
async def test_pending_person_domain_reads_are_404(client, pending_person, endpoint):
    """Member-filtered measurements return 404, rather than an empty list."""
    base, _, member_id, _, _, headers = pending_person
    response = await client.get(
        f"{base}/{endpoint}", params={"member_id": member_id}, headers=headers
    )
    assert response.status_code == 404, response.text


@pytest.mark.asyncio
async def test_pending_person_detail_and_second_delete_are_404(client, pending_person):
    base, _, member_id, active_id, _, headers = pending_person
    detail = await client.get(f"{base}/members/{member_id}", headers=headers)
    assert detail.status_code == 404, detail.text
    active = await client.get(f"{base}/members/{active_id}", headers=headers)
    assert active.status_code == 200, active.text
    deleted = await client.request(
        "DELETE",
        f"{base}/members/{member_id}",
        json={"password": "correct horse battery staple"},
        headers=headers,
    )
    assert deleted.status_code == 404, deleted.text


@pytest.mark.asyncio
async def test_member_resolution_rejects_pending_and_foreign_people(pending_person):
    _, family_id, member_id, active_id, _, _ = pending_person
    async with db.SessionLocal() as session:
        active = await _get_member(session, uuid.UUID(family_id), uuid.UUID(active_id))
        assert str(active.id) == active_id
        for target_family, target_member in (
            (uuid.UUID(family_id), uuid.UUID(member_id)),
            (uuid.uuid4(), uuid.UUID(active_id)),
        ):
            with pytest.raises(HTTPException) as exc:
                await _get_member(session, target_family, target_member)
            assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_pending_person_cannot_receive_new_records(client, pending_person):
    base, _, member_id, _, _, headers = pending_person
    response = await client.post(
        f"{base}/records",
        json={"member_id": member_id, "record_type": "condition", "title": "New condition"},
        headers=headers,
    )
    assert response.status_code == 404, response.text


@pytest.mark.asyncio
async def test_token_authenticated_reads_reject_pending_person(client, pending_person):
    """Public v1 adapters use the same resolution gate as session-authenticated reads."""
    _, _, member_id, _, _, headers = pending_person
    minted = await client.post(
        "/me/api-tokens",
        json={
            "current_password": "correct horse battery staple",
            "name": "Test token",
            "scopes": ["read"],
        },
        headers=headers,
    )
    assert minted.status_code == 201, minted.text
    token_headers = {"Authorization": f"Bearer {minted.json()['token']}"}
    for endpoint in ("records", "documents", "measurements", "labs", "supplements"):
        response = await client.get(
            f"/api/v1/{endpoint}", params={"member_id": member_id}, headers=token_headers
        )
        assert response.status_code == 404, f"{endpoint}: {response.text}"


@pytest.mark.asyncio
async def test_batch_measurements_skip_pending_people(client, pending_person):
    """A pending person is unknown to the batch's existing skip-unknown-person policy."""
    base, _, member_id, _, _, headers = pending_person
    response = await client.post(
        f"{base}/measurements/batch",
        json={"measurements": [{"member_id": member_id, "metric_type": "weight", "value": 71}]},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    assert response.json() == []


@pytest.mark.asyncio
async def test_pending_person_cannot_be_claimed_as_self(client, pending_person):
    base, _, member_id, _, _, headers = pending_person
    response = await client.post(f"{base}/members/{member_id}/claim-self", headers=headers)
    assert response.status_code == 404, response.text


@pytest.mark.asyncio
async def test_unknown_member_filters_keep_existing_empty_results(client, pending_person):
    """Unknown archive selectors are silently excluded, as the API contract promises."""
    base, _, _, _, _, headers = pending_person
    unknown_id = str(uuid.uuid4())
    records = await client.get(f"{base}/records", params={"member_id": unknown_id}, headers=headers)
    assert records.status_code == 200, records.text
    assert records.json() == []
    from tests.recent_auth_cases import proof_headers

    archive = await client.get(
        f"{base}/archive",
        params={"member_id": unknown_id},
        headers=await proof_headers(client, headers, base.split("/")[-1]),
    )
    assert archive.status_code == 200, archive.text
    with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
        assert json.loads(zipped.read("data/members.json")) == []


@pytest.mark.asyncio
async def test_all_member_addressed_family_gets_reject_pending_person(client, pending_person):
    """Walk path and query member ids, including root selectors and archive slices."""
    _, family_id, member_id, _, _, headers = pending_person
    walked = 0
    for path, operations in app.openapi()["paths"].items():
        operation = operations.get("get")
        if "{family_id}" not in path or operation is None:
            continue
        selectors = [
            parameter
            for parameter in operation.get("parameters", [])
            if parameter["name"] in {"member_id", "root_member_id"}
        ]
        if not selectors:
            continue
        url = path.replace("{family_id}", family_id)
        params = {}
        for selector in selectors:
            if selector["in"] == "path":
                url = url.replace("{" + selector["name"] + "}", member_id)
            else:
                params[selector["name"]] = member_id
        for parameter in {part.split("}")[0] for part in url.split("{")[1:]}:
            url = url.replace("{" + parameter + "}", str(uuid.uuid4()))
        response = await client.get(url, params=params, headers=headers)
        assert response.status_code == 404, f"{path}: {response.status_code} {response.text}"
        walked += 1
    assert walked >= 6, f"only walked {walked} member-addressed reads"


@pytest.mark.asyncio
async def test_voice_default_person_pending_erasure_is_404(client, pending_person):
    base, _, _, active_id, _, headers = pending_person
    payload = {"text": "my weight is 82 kilos"}
    before = await client.post(f"{base}/voice-intent", json=payload, headers=headers)
    assert before.status_code == 200, before.text
    assert before.json()["member_id"] == active_id

    async with db.SessionLocal() as session:
        member = await session.get(FamilyMember, uuid.UUID(active_id))
        assert member is not None
        member.erasure_requested_at = datetime.datetime.now(datetime.UTC)
        await session.commit()

    default = await client.post(f"{base}/voice-intent", json=payload, headers=headers)
    assert default.status_code == 404, default.text
    assert default.json()["detail"] == "person not found"
    explicit = await client.post(
        f"{base}/voice-intent", json={**payload, "member_id": active_id}, headers=headers
    )
    assert explicit.status_code == 404, explicit.text
    assert explicit.json() == default.json()


@pytest.mark.asyncio
@pytest.mark.usefixtures("enforced_mode", "patient_hsm")  # _release_world mints reviewed reports
async def test_person_cut_rollback_restores_report_intents(client, *, mail):
    """The cut and its report-intent retirement commit or roll back together."""
    from sqlalchemy import select

    from app.models.breakglass import BreakGlassRequest
    from app.models.report import ProfileShareLink, ReportSchedule
    from app.services.erasure import cut
    from tests.test_breakglass_release import _release_world

    world = await _release_world(client, "l9-rollback", "person", mail=mail)
    owner = await client.get("/me", headers={"Authorization": f"Bearer {world['owner_tok']}"})
    owner_id = owner.json()["id"]

    async def snapshot():
        async with db.SessionLocal() as session:
            request = await session.get(BreakGlassRequest, uuid.UUID(world["pending"]))
            schedule = await session.get(ReportSchedule, uuid.UUID(world["subject_schedule"]))
            links = await session.scalar(
                select(ProfileShareLink.id).where(
                    ProfileShareLink.member_id == uuid.UUID(world["subject"]),
                    ProfileShareLink.revoked_at.is_(None),
                )
            )
            return request.status, schedule.active, links is not None

    assert await snapshot() == ("pending", True, True)
    async with db.SessionLocal() as session:
        await cut.cut_person(
            session,
            uuid.UUID(world["owner_fid"]),
            member_id=uuid.UUID(world["subject"]),
            stays="nothing",
            new_owner_user_id=None,
            via="owner",
            actor_id=owner_id,
            detach=False,
        )
        cancelled = await session.get(BreakGlassRequest, uuid.UUID(world["pending"]))
        assert cancelled.status == "cancelled"
        await session.rollback()
    assert await snapshot() == ("pending", True, True)


@pytest.mark.asyncio
async def test_person_cut_retires_family_archives_made_before_it(client):
    """A family-wide archive holds every person, so the person cut expires each open or
    ready one and queues its stored artifact for deletion. Backups replay erasures on restore
    and stay; a cut that keeps everything (stays=everything) erases nothing and retires nothing.
    """
    from sqlalchemy import select

    from app.models.erasure import ErasureSideEffect
    from app.models.export_job import ExportJob
    from tests.erasure_helpers import _add_member, _auth, _ctx

    token, family_id = await _ctx(client, "l02-archives@example.com")
    member_id = (await _add_member(client, token, family_id, "Subject"))["id"]
    future = datetime.datetime.now(datetime.UTC) + datetime.timedelta(hours=12)
    fid = uuid.UUID(family_id)
    async with db.SessionLocal() as session:
        jobs = {
            "db_ready": ExportJob(
                family_id=fid,
                kind="archive",
                status="ready",
                storage_backend="db",
                artifact_bytes=b"PK old archive",
                byte_size=14,
                expires_at=future,
            ),
            "fs_ready": ExportJob(
                family_id=fid,
                kind="archive",
                status="ready",
                storage_backend="fs",
                artifact_ref="exports/old-archive.zip",
                byte_size=14,
                expires_at=future,
            ),
            "running": ExportJob(family_id=fid, kind="archive", status="running"),
            "backup": ExportJob(
                family_id=fid,
                kind="backup",
                status="ready",
                storage_backend="db",
                artifact_bytes=b"PK backup",
                expires_at=future,
            ),
        }
        session.add_all(jobs.values())
        await session.commit()
        ids = {name: job.id for name, job in jobs.items()}

    deleted = await client.request(
        "DELETE",
        f"/families/{family_id}/members/{member_id}",
        json={"password": "correct horse battery staple"},
        headers=_auth(token),
    )
    assert deleted.status_code == 202, deleted.text
    request_id = uuid.UUID(deleted.json()["request_id"])
    async with db.SessionLocal() as session:
        rows = {name: await session.get(ExportJob, job_id) for name, job_id in ids.items()}
        for name in ("db_ready", "fs_ready", "running"):
            await session.refresh(rows[name], ["artifact_bytes"])
            assert rows[name].status == "expired", name
            assert (rows[name].artifact_ref, rows[name].artifact_bytes) == (None, None), name
        assert rows["backup"].status == "ready"
        effects = list(
            await session.scalars(
                select(ErasureSideEffect).where(
                    ErasureSideEffect.request_id == request_id,
                    ErasureSideEffect.kind == "blob_delete",
                )
            )
        )
        assert {"backend": "fs", "ref": "exports/old-archive.zip"} in [e.payload for e in effects]
