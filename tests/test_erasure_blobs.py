from __future__ import annotations

import datetime

import pytest
import pytest_asyncio


def test_every_blob_ref_column_is_collected():
    """A new storage_ref / artifact_ref must be collected or its files survive erasure."""
    from app.models import Base
    from app.services.erasure.sweep import BLOB_COLUMNS

    declared = {(t, ref) for t, _backend, ref in BLOB_COLUMNS}
    found = set()
    for table in Base.metadata.tables.values():
        for col in table.c:
            if col.name.endswith("storage_ref") or col.name == "artifact_ref":
                found.add((table.name, col.name))
    assert found == declared, f"uncollected blob columns: {sorted(found - declared)}"


def test_capability_tables_cover_known_token_tables():
    """Pin known capabilities so a rename cannot silently drop one from the cut."""
    from app.services.erasure.sweep import capability_tables

    names = {t.name for t in capability_tables()}
    for expected in (
        "document_share_links",
        "profile_share_links",  # Also carries break-glass emergency reports.
        "intake_links",
        "invitations",
        "personal_access_tokens",
    ):
        assert expected in names, f"{expected} missing from capability_tables()"


def test_bridge_tables_are_swept_on_erase():
    """Every non-family_id FK to families must be a swept bridge or SET NULL."""
    from app.models import Base
    from app.services.erasure.sweep import BRIDGE_TABLES

    for table in Base.metadata.tables.values():
        for col in table.c:
            for fk in col.foreign_keys:
                if fk.column.table.name != "families" or col.name == "family_id":
                    continue
                if (fk.ondelete or "").upper() == "SET NULL":
                    continue
                assert table.name in BRIDGE_TABLES, (table.name, col.name)


@pytest_asyncio.fixture
async def blob_session(client):
    import app.db as db
    from app.models.document import Document, DocumentType
    from app.models.exercise import WorkoutSession
    from app.models.export_job import ExportJob
    from app.models.family import Family, FamilyMember
    from app.models.nutrition import MealPhoto

    async with db.SessionLocal() as session:
        family = Family(name="Erasure test")
        other_family = Family(name="Untouched test")
        session.add_all([family, other_family])
        await session.flush()
        member = FamilyMember(
            family_id=family.id,
            display_name="Subject",
            photo_storage_backend="fs",
            photo_storage_ref="subject-photo",
        )
        other_member = FamilyMember(family_id=family.id, display_name="Other person")
        outsider = FamilyMember(family_id=other_family.id, display_name="Outsider")
        session.add_all([member, other_member, outsider])
        await session.flush()
        session.add_all(
            [
                Document(
                    family_id=family.id,
                    member_id=member.id,
                    filename="test.txt",
                    content_type="text/plain",
                    size_bytes=1,
                    document_type=DocumentType.letter,
                    content_ciphertext=b"",
                    storage_backend="fs",
                    storage_ref="subject-document",
                ),
                WorkoutSession(
                    family_id=family.id,
                    member_id=member.id,
                    performed_on=datetime.date(2026, 10, 4),
                    route_storage_backend="s3",
                    route_storage_ref="subject-route",
                ),
                ExportJob(
                    family_id=family.id,
                    kind="archive",
                    storage_backend="fs",
                    artifact_ref="family-export",
                    suggested_self_member_id=member.id,
                ),
            ]
        )
        for fid, mid, backend, ref in (
            (family.id, member.id, "fs", "subject-meal"),
            (family.id, member.id, "db", "inline-meal"),
            (family.id, member.id, "fs", None),
            (family.id, member.id, "fs", ""),
            (family.id, other_member.id, "fs", "other-meal"),
            (other_family.id, outsider.id, "fs", "outside-meal"),
            # A deliberately inconsistent FK: deleting the person also cascades this row.
            (other_family.id, member.id, "fs", "outside-subject-meal"),
        ):
            session.add(
                MealPhoto(
                    family_id=fid,
                    member_id=mid,
                    logged_on=datetime.date(2026, 10, 4),
                    image_storage_backend=backend,
                    image_storage_ref=ref,
                )
            )
        await session.flush()
        yield session, family.id, member.id


async def _blob_receipts(session, request_id):
    from sqlalchemy import select

    from app.models.erasure import ErasureSideEffect

    effects = (
        await session.scalars(
            select(ErasureSideEffect).where(
                ErasureSideEffect.request_id == request_id, ErasureSideEffect.kind == "blob_delete"
            )
        )
    ).all()
    return [(effect.payload["backend"], effect.payload["ref"]) for effect in effects]


async def _request(session, family_id, member_id=None):
    from app.services.erasure.cut import new_request

    return await new_request(
        session,
        scope="person" if member_id else "family",
        via="operator",
        requested_by=None,
        target_family_id=family_id,
        target_member_id=member_id,
    )


# A person purge marks the family's condition-catalog repair pending, which
# locks its repair-state row: one more target lock than the blob work alone.
CATALOG_REPAIR_LOCK = 1


def _assert_crypto_bookkeeping(session, *, family_id=None, target_locks=0):
    # Crypto preparation keeps lock ownership in Session.info until the root
    # transaction ends. Blob cleanup remains wholly in durable outbox rows.
    scopes = (session.sync_session.get_transaction(),)
    expected = {}
    if family_id is not None:
        expected["family_crypto_locks"] = {family_id: scopes}
    if target_locks:
        expected["crypto_target_locked"] = [scopes] * target_locks
    assert session.info == expected


@pytest.mark.asyncio
async def test_family_sweep_records_all_external_blob_receipts(blob_session):
    from app.services.erasure.sweep import sweep_family

    session, family_id, _member_id = blob_session
    req = await _request(session, family_id)
    await sweep_family(session, family_id, request_id=req.id)
    receipts = await _blob_receipts(session, req.id)
    assert set(receipts) == {
        ("fs", "subject-document"),
        ("s3", "subject-route"),
        ("fs", "subject-meal"),
        ("fs", "other-meal"),
        ("fs", "subject-photo"),
        ("fs", "family-export"),
        ("fs", "outside-subject-meal"),
    }
    assert len(receipts) == 7
    _assert_crypto_bookkeeping(session, family_id=family_id, target_locks=4)


@pytest.mark.asyncio
@pytest.mark.parametrize("stays", ["nothing", "placeholder", "placeholder_hereditary"])
async def test_person_sweep_records_only_departing_person_blob_receipts(blob_session, stays):
    from app.services.erasure.sweep import sweep_person

    session, family_id, member_id = blob_session
    req = await _request(session, family_id, member_id)
    await sweep_person(session, family_id, member_id, stays=stays, request_id=req.id)
    receipts = await _blob_receipts(session, req.id)
    expected = {
        ("fs", "subject-document"),
        ("s3", "subject-route"),
        ("fs", "subject-meal"),
        ("fs", "family-export"),
    }
    if stays == "nothing":
        expected.update({("fs", "subject-photo"), ("fs", "outside-subject-meal")})
    assert set(receipts) == expected
    assert len(receipts) == len(expected)
    _assert_crypto_bookkeeping(
        session,
        family_id=family_id,
        target_locks=(5 if stays == "nothing" else 3) + CATALOG_REPAIR_LOCK,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["archive", "backup", "import"])
async def test_person_sweep_records_only_member_linked_export_artifacts(blob_session, kind):
    from sqlalchemy import select

    from app.models.export_job import ExportJob
    from app.models.family import Family, FamilyMember
    from app.services.erasure.sweep import sweep_person

    session, family_id, member_id = blob_session
    subject_job = (await session.execute(select(ExportJob))).scalar_one()
    subject_job.kind = kind
    other_member_id = (
        await session.execute(
            select(FamilyMember.id).where(
                FamilyMember.family_id == family_id, FamilyMember.id != member_id
            )
        )
    ).scalar_one()
    other_family_id = (
        await session.execute(select(Family.id).where(Family.id != family_id))
    ).scalar_one()
    for fid, mid, backend, ref in (
        (family_id, other_member_id, "fs", "other-export"),
        (family_id, None, "fs", "unscoped-export"),
        (other_family_id, member_id, "fs", "outside-export"),
        (family_id, member_id, "db", "inline-export"),
        (family_id, member_id, "fs", None),
        (family_id, member_id, "fs", ""),
    ):
        session.add(
            ExportJob(
                family_id=fid,
                kind=kind,
                suggested_self_member_id=mid,
                storage_backend=backend,
                artifact_ref=ref,
            )
        )
    await session.flush()
    req = await _request(session, family_id, member_id)
    await sweep_person(session, family_id, member_id, stays="placeholder", request_id=req.id)
    receipts = await _blob_receipts(session, req.id)
    assert sorted(receipts) == sorted(
        [
            ("fs", "subject-document"),
            ("s3", "subject-route"),
            ("fs", "subject-meal"),
            ("fs", "family-export"),
        ]
    )
    _assert_crypto_bookkeeping(session, family_id=family_id, target_locks=3 + CATALOG_REPAIR_LOCK)


@pytest.mark.asyncio
@pytest.mark.parametrize("helper", ["delete_rows", "delete_where"])
@pytest.mark.parametrize(
    "table_name,expected",
    [
        ("documents", {("fs", "subject-document")}),
        ("workout_sessions", {("s3", "subject-route")}),
        ("meal_photos", {("fs", "subject-meal"), ("fs", "other-meal")}),
        ("family_members", {("fs", "subject-photo")}),
        ("export_jobs", {("fs", "family-export")}),
    ],
)
async def test_delete_helpers_record_exact_deleted_blob_receipts(
    blob_session, helper, table_name, expected
):
    from sqlalchemy import delete

    from app.models import Base
    from app.services.erasure.sweep import delete_rows, delete_where

    session, family_id, _member_id = blob_session
    req = await _request(session, family_id)
    table = Base.metadata.tables[table_name]
    predicate = table.c.family_id == family_id
    if helper == "delete_rows":
        await delete_rows(session, delete(table).where(predicate), request_id=req.id)
    else:
        await delete_where(session, table, predicate, {}, request_id=req.id)
    receipts = await _blob_receipts(session, req.id)
    if table_name == "family_members" and helper == "delete_where":
        expected = expected | {
            ("fs", "subject-document"),
            ("s3", "subject-route"),
            ("fs", "subject-meal"),
            ("fs", "other-meal"),
            ("fs", "outside-subject-meal"),
        }
    assert set(receipts) == expected
    assert len(receipts) == len(expected)
    # A person cascade locks both document and medical-record deletion cohorts.
    target_locks = (
        1
        if table_name == "documents"
        else 2
        if table_name == "family_members" and helper == "delete_where"
        else 0
    )
    _assert_crypto_bookkeeping(session, target_locks=target_locks)
    if helper == "delete_rows":
        assert await delete_rows(session, delete(table).where(predicate), request_id=req.id) == 0
    else:
        await delete_where(session, table, predicate, {}, request_id=req.id)
    assert await _blob_receipts(session, req.id) == receipts
    _assert_crypto_bookkeeping(session, target_locks=target_locks * 2)
    await session.rollback()
    assert session.info == {}


@pytest.mark.asyncio
async def test_login_sweep_records_cascaded_inbox_blob_receipt(blob_session):
    from sqlalchemy import select

    from app.models.inbound_mail import InboundAddress, InboundMessage, InboundVia
    from app.models.user import User
    from app.services.erasure.cut import new_request
    from app.services.erasure.login import execute_login

    session, family_id, _member_id = blob_session
    user = User(email="blob-login@example.com", display_name="Subject", password_hash="unused")
    session.add(user)
    await session.flush()
    address = InboundAddress(
        user_id=user.id,
        family_id=family_id,
        token_hash="blob-test",
        token_wrapped="unused",
        slug="blob",
    )
    session.add(address)
    await session.flush()
    now = datetime.datetime.now(datetime.UTC)
    message = InboundMessage(
        family_id=family_id,
        address_id=address.id,
        owner_user_id=user.id,
        received_at=now,
        expires_at=now,
        via=InboundVia.cli,
        dedup_hash="blob-test",
        raw_storage_backend="s3",
        raw_storage_ref="login-inbox",
    )
    session.add(message)
    await session.flush()
    req = await new_request(
        session, scope="login", via="operator", requested_by=None, target_user_id=user.id
    )
    assert await execute_login(session, req)
    assert await session.scalar(select(User.id).where(User.id == user.id)) is None
    assert (
        await session.scalar(select(InboundMessage.id).where(InboundMessage.id == message.id))
        is None
    )
    assert await _blob_receipts(session, req.id) == [("s3", "login-inbox")]
    assert await execute_login(session, req)
    assert await _blob_receipts(session, req.id) == [("s3", "login-inbox")]
    assert session.info == {}


@pytest.mark.asyncio
async def test_delete_where_removes_children_first_and_accumulates_counts(blob_session):
    from sqlalchemy import select

    from app.models import Base
    from app.models.exercise import WorkoutExercise, WorkoutSession, WorkoutSet
    from app.models.family import FamilyMember
    from app.services.erasure.sweep import delete_where

    session, family_id, member_id = blob_session
    subject_workout_id = (await session.execute(select(WorkoutSession.id))).scalar_one()
    other_member_id = (
        await session.execute(
            select(FamilyMember.id).where(
                FamilyMember.family_id == family_id, FamilyMember.id != member_id
            )
        )
    ).scalar_one()
    other_workout = WorkoutSession(
        family_id=family_id,
        member_id=other_member_id,
        performed_on=datetime.date(2026, 10, 4),
    )
    session.add(other_workout)
    await session.flush()
    subject_exercise = WorkoutExercise(session_id=subject_workout_id)
    other_exercise = WorkoutExercise(session_id=other_workout.id)
    session.add_all([subject_exercise, other_exercise])
    await session.flush()
    other_set = WorkoutSet(exercise_id=other_exercise.id)
    session.add_all(
        [
            WorkoutSet(exercise_id=subject_exercise.id, position=0),
            WorkoutSet(exercise_id=subject_exercise.id, position=1),
            other_set,
        ]
    )
    await session.flush()

    table = Base.metadata.tables["workout_sessions"]
    predicate = table.c.family_id == family_id
    predicate &= table.c.member_id == member_id
    counts = {"workout_sets": 4}
    await delete_where(session, table, predicate, counts)
    assert counts == {"workout_sessions": 1, "workout_exercises": 1, "workout_sets": 6}
    assert (await session.execute(select(WorkoutSession.id))).scalars().all() == [other_workout.id]
    assert (await session.execute(select(WorkoutExercise.id))).scalars().all() == [
        other_exercise.id
    ]
    assert (await session.execute(select(WorkoutSet.id))).scalars().all() == [other_set.id]

    await delete_where(session, table, predicate, counts)
    assert counts == {"workout_sessions": 1, "workout_exercises": 1, "workout_sets": 6}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scope,stays",
    [
        ("family", "nothing"),
        ("person", "nothing"),
        ("person", "placeholder"),
        ("person", "placeholder_hereditary"),
    ],
)
async def test_sweep_blob_effects_roll_back_with_deleted_rows(blob_session, scope, stays):
    from sqlalchemy import select

    from app.models.document import Document
    from app.models.erasure import ErasureSideEffect
    from app.services.erasure.cut import new_request
    from app.services.erasure.sweep import sweep_family, sweep_person

    session, family_id, member_id = blob_session
    req = await new_request(
        session,
        scope=scope,
        via="operator",
        requested_by=None,
        target_family_id=family_id,
        target_member_id=member_id if scope == "person" else None,
        options={"stays": stays},
    )
    await session.commit()
    request_id = req.id
    document_id = (await session.execute(select(Document.id))).scalar_one()

    async def sweep():
        if scope == "family":
            return await sweep_family(session, family_id, request_id=request_id)
        return await sweep_person(session, family_id, member_id, stays=stays, request_id=request_id)

    expected = {
        ("fs", "subject-document"),
        ("s3", "subject-route"),
        ("fs", "subject-meal"),
        ("fs", "family-export"),
    }
    if stays == "nothing":
        expected.add(("fs", "subject-photo"))
        # Deleting the person cascades even to this deliberately cross-family
        # fixture row; its file must be collected because that row is deleted.
        expected.add(("fs", "outside-subject-meal"))
    if scope == "family":
        expected.add(("fs", "other-meal"))
    for _attempt in range(2):
        counts = await sweep()
        assert counts["documents"] == 1
        assert await session.get(Document, document_id) is None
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
        assert len(effects) == len(expected)
        assert {
            (effect.payload["backend"], effect.payload["ref"]) for effect in effects
        } == expected
        await session.rollback()
        assert session.info == {}, "rollback must discard the transaction's lock bookkeeping"
        assert await session.get(Document, document_id) is not None
        assert (
            await session.execute(
                select(ErasureSideEffect).where(ErasureSideEffect.kind == "blob_delete")
            )
        ).scalars().all() == []


@pytest.mark.asyncio
async def test_person_sweep_removes_member_export_and_retains_photo(blob_session):
    from sqlalchemy import select

    from app.models.export_job import ExportJob
    from app.models.family import FamilyMember
    from app.services.erasure.sweep import sweep_person

    session, family_id, member_id = blob_session
    counts = await sweep_person(session, family_id, member_id, stays="placeholder")
    assert counts["documents"] == 1
    assert counts["workout_sessions"] == 1
    assert counts["meal_photos"] == 4
    assert counts["export_jobs"] == 1
    _assert_crypto_bookkeeping(session, family_id=family_id, target_locks=3 + CATALOG_REPAIR_LOCK)
    assert (await session.execute(select(ExportJob.artifact_ref))).first() is None
    photo = (
        await session.execute(
            select(FamilyMember.photo_storage_ref).where(FamilyMember.id == member_id)
        )
    ).scalar_one()
    assert photo == "subject-photo"


@pytest.mark.asyncio
@pytest.mark.parametrize("active", ["fs", "db"])
async def test_an_unrecorded_sealed_upload_is_queued_at_its_deterministic_ref(
    blob_session, monkeypatch, active
):
    """``store_upload`` writes the object at ``outward/{family}/{id}.dmos`` before its commit;
    a failed commit leaves the row with no ``storage_ref``. Erasure deletes that ref too when
    the configured store offloads, not only the recorded refs."""
    import uuid
    from types import SimpleNamespace

    from sqlalchemy import delete

    from app.models.outward import OutwardBlob
    from app.services import blobstore
    from app.services.erasure.sweep import delete_rows
    from app.services.outward import storage_ref

    session, family_id, member_id = blob_session
    now = datetime.datetime.now(datetime.UTC)
    stored = OutwardBlob(
        id=uuid.uuid4(),
        family_id=family_id,
        purpose="report",
        subject_member_id=member_id,
        state="ready",
        storage_backend="s3",
        storage_ref="outward/recorded.dmos",
        flags=0,
        as_of=now,
        expires_at=now + datetime.timedelta(days=7),
    )
    unrecorded = OutwardBlob(
        id=uuid.uuid4(),
        family_id=family_id,
        purpose="report",
        subject_member_id=member_id,
        state="reserved",
        flags=0,
        as_of=now,
        expires_at=now + datetime.timedelta(days=7),
    )
    session.add_all([stored, unrecorded])
    await session.flush()
    monkeypatch.setattr(blobstore, "get_blob_store", lambda: SimpleNamespace(backend=active))
    req = await _request(session, family_id)
    table = OutwardBlob.__table__
    assert (
        await delete_rows(
            session, delete(table).where(table.c.family_id == family_id), request_id=req.id
        )
        == 2
    )
    expected = {("s3", "outward/recorded.dmos")}
    if active != "db":
        expected.add((active, storage_ref(family_id, unrecorded.id)))
    receipts = await _blob_receipts(session, req.id)
    assert set(receipts) == expected and len(receipts) == len(expected)
    await session.rollback()
