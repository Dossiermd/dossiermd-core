"""Warm search filters the whole corpus without a query per cached row."""

import time
import uuid

import pytest
from sqlalchemy import event, update

from app import db
from app.models.record import MedicalRecord
from app.services import search_index
from tests.private_egress_helpers import source_row
from tests.test_search import _auth, _ctx

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("size", [100, 1100])
@pytest.mark.parametrize("private", [False, True])
async def test_warm_search_query_budget_and_filter_before_ranking(
    client, monkeypatch, record_property, size, private
):
    token, fid, mid = await _ctx(client, "batch-search@example.com")
    fid, mid = uuid.UUID(fid), uuid.UUID(mid)
    entries = []
    async with db.SessionLocal() as session:
        for index in range(size):
            sid = await source_row(session, "medical_records", fid, mid)
            entries.append(
                search_index.SearchEntry(
                    "record",
                    str(sid),
                    str(mid),
                    f"Match {index:04}",
                    "Record",
                    "match",
                )
            )
        # Private entries rank ahead of the sole allowed match, beyond the result cap.
        if private:
            await session.execute(
                update(MedicalRecord)
                .where(MedicalRecord.id.in_([uuid.UUID(entry.id) for entry in entries[:-1]]))
                .values(exclude_from_processing=True)
            )
        await session.commit()
        engine = session.bind.sync_engine
    monkeypatch.setitem(
        search_index._cache,
        str(fid),
        search_index.FamilySearchIndex(
            entries,
            time.monotonic(),
            False,
        ),
    )
    statements = []

    def executed(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", executed)
    try:
        response = await client.get(f"/families/{fid}/search?q=match", headers=_auth(token))
    finally:
        event.remove(engine, "before_cursor_execute", executed)
    assert response.status_code == 200, response.text
    assert [hit["id"] for hit in response.json()["hits"]] == [
        entry.id for entry in (entries[-1:] if private else entries[:50])
    ]
    # Includes HTTP auth, Tier-0 queries, both eligibility passes and audit writes.
    # Batching may add a handful of queries for each bind-sized chunk, never per row.
    record_property("sql_statements", len(statements))
    assert len(statements) <= 100, len(statements)


async def test_cached_document_dependencies_are_batched(client, record_property):
    from app.models.document import RecordDocumentLink, ScanStatus

    _, fid, mid = await _ctx(client, "batch-documents@example.com")
    fid, mid = uuid.UUID(fid), uuid.UUID(mid)
    entries = []
    async with db.SessionLocal() as session:
        for index in range(100):
            parent = await source_row(session, "medical_records", fid, mid)
            collection = await source_row(session, "document_collections", fid, mid)
            did = await source_row(
                session,
                "documents",
                fid,
                mid,
                collection_id=collection,
                scan_status=ScanStatus.clean,
            )
            session.add(
                RecordDocumentLink(
                    family_id=fid,
                    record_id=parent,
                    collection_id=collection,
                )
            )
            entries.append(
                search_index.SearchEntry(
                    "document",
                    str(did),
                    str(mid),
                    f"Document {index}",
                    "Document",
                    "document",
                )
            )
        await session.commit()
        statements = []

        def executed(conn, cursor, statement, parameters, context, executemany):
            statements.append(statement)

        engine = session.bind.sync_engine
        event.listen(engine, "before_cursor_execute", executed)
        try:
            assert await search_index.current_search_entries(session, fid, entries) == entries
        finally:
            event.remove(engine, "before_cursor_execute", executed)
        record_property("sql_statements", len(statements))
        assert len(statements) <= 40, len(statements)


async def test_batched_search_preserves_subject_and_workout_roots(client):
    import datetime
    from dataclasses import replace

    from app.models.care_provider import CareProvider
    from app.models.exercise import WorkoutExercise, WorkoutSession
    from app.models.family import FamilyMember

    _, fid, mid = await _ctx(client, "batch-roots@example.com")
    fid, mid = uuid.UUID(fid), uuid.UUID(mid)
    entries = []
    async with db.SessionLocal() as session:
        for kind, model in search_index.SEARCH_SOURCES.items():
            privacy_choices = (
                (False, True) if hasattr(model, "exclude_from_processing") else (False,)
            )
            for private in privacy_choices:
                sid = await source_row(
                    session,
                    model.__tablename__,
                    fid,
                    mid,
                    **({"exclude_from_processing": private} if len(privacy_choices) == 2 else {}),
                )
                entries.append(
                    search_index.SearchEntry(
                        kind,
                        str(sid),
                        str(mid),
                        "Private" if private else "Allowed",
                        "",
                        "match",
                    )
                )
        wid = uuid.UUID(next(e.id for e in entries if e.kind == "workout" and e.title == "Allowed"))
        exercise = WorkoutExercise(session_id=wid, payload_ciphertext=b"unopened")
        provider = CareProvider(family_id=fid, payload_ciphertext=b"unopened")
        personal = CareProvider(family_id=fid, member_id=mid, payload_ciphertext=b"unopened")
        session.add_all([exercise, provider, personal])
        await session.commit()
        entries.extend(
            [
                search_index.SearchEntry(
                    "workout", str(exercise.id), str(mid), "Exercise", "", "match"
                ),
                search_index.SearchEntry(
                    "care_provider", str(provider.id), None, "Practice", "", "match"
                ),
                search_index.SearchEntry(
                    "care_provider", str(personal.id), str(mid), "Doctor", "", "match"
                ),
            ]
        )
        wrong_subject = replace(entries[0], member_id=str(uuid.uuid4()))
        missing = replace(entries[0], id=str(uuid.uuid4()))
        assert await search_index.current_search_entries(
            session, fid, [*entries, wrong_subject, missing]
        ) == [e for e in entries if e.title != "Private"]
        reassigned = FamilyMember(family_id=fid, display_name="Reassigned")
        session.add(reassigned)
        await session.flush()
        await session.execute(
            update(WorkoutSession).where(WorkoutSession.id == wid).values(member_id=reassigned.id)
        )
        await session.commit()
        assert all(
            e.title != "Exercise"
            for e in await search_index.current_search_entries(session, fid, entries)
        )
        await session.execute(
            update(FamilyMember)
            .where(FamilyMember.id == mid)
            .values(erasure_requested_at=datetime.datetime.now(datetime.UTC))
        )
        await session.commit()
        assert await search_index.current_search_entries(session, fid, entries) == [
            e for e in entries if e.title == "Practice"
        ]
