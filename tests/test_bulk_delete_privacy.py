"""Bulk deletion must preserve privacy before a surviving event's source FK clears."""

import asyncio
import uuid

import pytest
from pydantic import TypeAdapter
from sqlalchemy import delete, insert, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import undefer

from app import db
from app.models.document import Document
from app.models.family import FamilyMember
from app.models.record import MedicalRecord
from app.models.schedule import CalendarEvent
from app.schemas.hubs import HubWindow, Tile
from app.services.erasure import sweep
from app.services.hubs.resolve import resolve_tiles
from tests.erasure_helpers import _add_member
from tests.hub_helpers import resolve_ctx
from tests.invitation_helpers import complete_invite_signup
from tests.test_api_v1 import _auth, _ctx, _mint
from tests.test_api_v1_events_privacy import _event, _record
from tests.test_creator_access_pg import WAIT_S, _blocked, _tasks
from tests.test_graduation import PASSWORD, _graduation_invite
from tests.test_privacy_archive import _document


async def _linked_source(client, token, family, subject, owner, source, private, title=None):
    if source == "record":
        source_id = await _record(client, token, family, subject, private=private, title=title)
    else:
        source_id = await _document(client, token, family, subject, private=private)
    event = await _event(
        client,
        token,
        family,
        owner,
        title="Synthetic cross-person appointment",
        days=1,
        record=source_id if source == "record" else None,
    )
    if source == "document":
        async with db.SessionLocal() as session:
            stored = await session.get(CalendarEvent, uuid.UUID(event["id"]))
            stored.document_id = uuid.UUID(source_id)
            await session.commit()
    return source_id, event["id"]


async def _assert_visibility(client, token, family, owner, event_id, private):
    pat = await _mint(client, token, ["events:read"])
    response = await client.get("/api/v1/events", headers=_auth(pat))
    assert response.status_code == 200, response.text
    assert {e["id"] for e in response.json()} == (set() if private else {event_id})
    tiles = TypeAdapter(list[Tile]).validate_python([{"id": "a", "kind": "appointments"}])
    async with resolve_ctx(uuid.UUID(family), uuid.UUID(owner), mode="egress") as context:
        result = await resolve_tiles(context, tiles, HubWindow(preset="30d"))
    assert {str(e.id) for e in result.tiles[0].events} == (set() if private else {event_id})
    response = await client.get(f"/families/{family}/events", headers=_auth(token))
    assert response.status_code == 200, response.text
    event = next(e for e in response.json() if e["id"] == event_id)
    assert event["exclude_from_processing"] is private
    assert event["record_id"] is None
    assert event["document_id"] is None


async def _assert_person_sweep(client, source, private, keep_hereditary):
    token, family, owner = await _ctx(client, f"bulk-{uuid.uuid4()}@example.com")
    subject = (await _add_member(client, token, family, "Synthetic subject"))["id"]
    source_id, event_id = await _linked_source(
        client, token, family, subject, owner, source, private
    )
    if source == "record" and keep_hereditary:
        # A retained private hereditary record and its event must not be marked/deleted.
        # A second private condition beside the source record's: same title would be condition_exists.
        retained_id = await _record(
            client, token, family, subject, private=True, title="Retained private condition"
        )
        async with db.SessionLocal() as session:
            retained = await session.get(MedicalRecord, uuid.UUID(retained_id))
            retained.is_hereditary = True
            await session.commit()
        retained_event = await _event(
            client,
            token,
            family,
            owner,
            title="Synthetic retained appointment",
            days=2,
            record=retained_id,
        )
    async with db.SessionLocal() as session:
        counts = await sweep.sweep_person_rows(
            session,
            uuid.UUID(family),
            uuid.UUID(subject),
            keep_hereditary_records=keep_hereditary,
        )
        await session.commit()
        model = MedicalRecord if source == "record" else Document
        assert await session.get(model, uuid.UUID(source_id)) is None
        if source == "record" and keep_hereditary:
            assert await session.get(MedicalRecord, uuid.UUID(retained_id)) is not None
            untouched = await session.get(CalendarEvent, uuid.UUID(retained_event["id"]))
            assert not untouched.exclude_from_processing
            assert untouched.record_id == uuid.UUID(retained_id)
        assert counts.get(model.__tablename__) == 1
        repeated = await sweep.sweep_person_rows(
            session,
            uuid.UUID(family),
            uuid.UUID(subject),
            keep_hereditary_records=keep_hereditary,
        )
        await session.commit()
        assert repeated.get(model.__tablename__, 0) == 0
    await _assert_visibility(client, token, family, owner, event_id, private)


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["record", "document"])
@pytest.mark.parametrize("private", [True, False])
@pytest.mark.parametrize("keep_hereditary", [True, False])
async def test_person_sweep_keeps_surviving_cross_person_events_private(
    client, source, private, keep_hereditary
):
    await _assert_person_sweep(client, source, private, keep_hereditary)


@pytest.mark.pg
@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["record", "document"])
async def test_person_sweep_keeps_surviving_events_private_on_postgres(pg_client, source):
    await _assert_person_sweep(pg_client, source, True, True)


@pytest.mark.pg
@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["record", "document"])
async def test_sweep_waits_for_privacy_edit_before_marking(pg_client, monkeypatch, source):
    token, family, owner = await _ctx(pg_client, f"privacy-race-{uuid.uuid4()}@example.com")
    subject = (await _add_member(pg_client, token, family, "Synthetic subject"))["id"]
    source_id, event_id = await _linked_source(
        pg_client, token, family, subject, owner, source, False
    )
    model = MedicalRecord if source == "record" else Document
    held, release, attempted = asyncio.Event(), asyncio.Event(), asyncio.Event()
    holder, waiter = {}, {}
    original = sweep.preserve_linked_event_privacy

    async def watch_mark(session, table, predicate):
        if table.name == model.__tablename__:
            waiter["pid"] = await session.scalar(text("SELECT pg_backend_pid()"))
            attempted.set()
        return await original(session, table, predicate)

    monkeypatch.setattr(sweep, "preserve_linked_event_privacy", watch_mark)

    async def privacy_edit():
        async with db.SessionLocal() as session:
            await session.execute(
                update(model)
                .where(model.id == uuid.UUID(source_id))
                .values(exclude_from_processing=True)
            )
            holder["pid"] = await session.scalar(text("SELECT pg_backend_pid()"))
            held.set()
            await asyncio.wait_for(release.wait(), WAIT_S)
            await session.commit()

    async def erase():
        async with db.SessionLocal() as session:
            await sweep.sweep_person_rows(
                session, uuid.UUID(family), uuid.UUID(subject), keep_hereditary_records=False
            )
            await session.commit()

    async with _tasks(privacy_edit()) as edits:
        try:
            await asyncio.wait_for(held.wait(), WAIT_S)
            async with _tasks(erase()) as erasures:
                try:
                    await asyncio.wait_for(attempted.wait(), WAIT_S)
                    await _blocked(
                        edits + erasures, waiter["pid"], holder["pid"], require_advisory=False
                    )
                finally:
                    release.set()
                await asyncio.wait_for(asyncio.gather(*edits, *erasures), WAIT_S)
        finally:
            release.set()
    await _assert_visibility(pg_client, token, family, owner, event_id, True)


@pytest.mark.pg
@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["record", "document"])
async def test_sweep_blocks_new_event_link_after_marking(pg_client, monkeypatch, source):
    token, family, owner = await _ctx(pg_client, f"link-race-{uuid.uuid4()}@example.com")
    subject = (await _add_member(pg_client, token, family, "Synthetic subject"))["id"]
    _, event_id = await _linked_source(pg_client, token, family, subject, owner, source, True)
    model = MedicalRecord if source == "record" else Document
    async with db.SessionLocal() as session:
        template = await session.get(CalendarEvent, uuid.UUID(event_id))
        values = {
            column.name: getattr(template, column.name)
            for column in CalendarEvent.__table__.columns
        }
        values["id"] = uuid.uuid4()
    held, release, attempted = asyncio.Event(), asyncio.Event(), asyncio.Event()
    holder, waiter = {}, {}
    original = sweep.preserve_linked_event_privacy

    async def hold_mark(session, table, predicate):
        result = await original(session, table, predicate)
        if table.name == model.__tablename__:
            holder["pid"] = await session.scalar(text("SELECT pg_backend_pid()"))
            held.set()
            await asyncio.wait_for(release.wait(), WAIT_S)
        return result

    monkeypatch.setattr(sweep, "preserve_linked_event_privacy", hold_mark)

    async def erase():
        async with db.SessionLocal() as session:
            await sweep.sweep_person_rows(
                session, uuid.UUID(family), uuid.UUID(subject), keep_hereditary_records=False
            )
            await session.commit()

    async def insert_link():
        async with db.SessionLocal() as session:
            waiter["pid"] = await session.scalar(text("SELECT pg_backend_pid()"))
            attempted.set()
            with pytest.raises(IntegrityError):
                await session.execute(insert(CalendarEvent).values(values))
            await session.rollback()

    async with _tasks(erase()) as erasures:
        try:
            await asyncio.wait_for(held.wait(), WAIT_S)
            async with _tasks(insert_link()) as links:
                try:
                    await asyncio.wait_for(attempted.wait(), WAIT_S)
                    await _blocked(
                        erasures + links, waiter["pid"], holder["pid"], require_advisory=False
                    )
                finally:
                    release.set()
                await asyncio.wait_for(asyncio.gather(*erasures, *links), WAIT_S)
        finally:
            release.set()
    await _assert_visibility(pg_client, token, family, owner, event_id, True)


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["record", "document"])
async def test_bulk_source_deletion_and_privacy_marker_roll_back_together(client, source):
    token, family, owner = await _ctx(client, f"bulk-rollback-{source}@example.com")
    subject = (await _add_member(client, token, family, "Synthetic subject"))["id"]
    source_id, event_id = await _linked_source(client, token, family, subject, owner, source, True)
    model = MedicalRecord if source == "record" else Document
    async with db.SessionLocal() as session:
        await sweep.delete_rows(
            session, delete(model.__table__).where(model.id == uuid.UUID(source_id))
        )
        event = await session.get(CalendarEvent, uuid.UUID(event_id))
        assert event.exclude_from_processing
        await session.rollback()
    async with db.SessionLocal() as session:
        assert await session.get(model, uuid.UUID(source_id)) is not None
        event = await session.get(CalendarEvent, uuid.UUID(event_id))
        assert not event.exclude_from_processing
        assert getattr(event, f"{source}_id") == uuid.UUID(source_id)


@pytest.mark.pg
@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["record", "document"])
async def test_bulk_delete_marks_and_deletes_only_the_locked_cohort(pg_client, monkeypatch, source):
    token, family, owner = await _ctx(pg_client, f"source-race-{uuid.uuid4()}@example.com")
    subject = (await _add_member(pg_client, token, family, "Synthetic subject"))["id"]
    original_id, original_event = await _linked_source(
        pg_client, token, family, subject, owner, source, True
    )
    model = MedicalRecord if source == "record" else Document
    held, release = asyncio.Event(), asyncio.Event()
    original = sweep.preserve_linked_event_privacy

    async def hold_mark(session, table, predicate):
        result = await original(session, table, predicate)
        if table.name == model.__tablename__:
            held.set()
            await asyncio.wait_for(release.wait(), WAIT_S)
        return result

    monkeypatch.setattr(sweep, "preserve_linked_event_privacy", hold_mark)

    async def erase():
        async with db.SessionLocal() as session:
            await sweep.delete_rows(
                session,
                delete(model.__table__).where(
                    model.family_id == uuid.UUID(family), model.member_id == uuid.UUID(subject)
                ),
            )
            await session.commit()

    async with _tasks(erase()) as erasures:
        try:
            await asyncio.wait_for(held.wait(), WAIT_S)
            late_id, late_event = await asyncio.wait_for(
                # The original is still visible here, and a second active condition with its name
                # would be refused as a duplicate.
                _linked_source(
                    pg_client, token, family, subject, owner, source, True, title="Late condition"
                ),
                WAIT_S,
            )
        finally:
            release.set()
        await asyncio.wait_for(erasures[0], WAIT_S)
    async with db.SessionLocal() as session:
        assert await session.get(model, uuid.UUID(original_id)) is None
        assert await session.get(model, uuid.UUID(late_id)) is not None
        event = await session.get(CalendarEvent, uuid.UUID(late_event))
        assert getattr(event, f"{source}_id") == uuid.UUID(late_id)
        assert not event.exclude_from_processing
    await _assert_visibility(pg_client, token, family, owner, original_event, True)


@pytest.mark.pg
@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["record", "document"])
@pytest.mark.parametrize("stays", ["nothing", "placeholder"])
async def test_person_sweep_serializes_late_source_insert_before_parent_cascade(
    pg_client, monkeypatch, source, stays
):
    token, family, owner = await _ctx(pg_client, f"parent-race-{uuid.uuid4()}@example.com")
    subject = (await _add_member(pg_client, token, family, "Synthetic subject"))["id"]
    source_id, event_id = await _linked_source(
        pg_client, token, family, subject, owner, source, True
    )
    model = MedicalRecord if source == "record" else Document
    async with db.SessionLocal() as session:
        template = await session.get(model, uuid.UUID(source_id), options=[undefer("*")])
        values = {column.name: getattr(template, column.name) for column in model.__table__.columns}
        values["id"] = uuid.uuid4()
    held, release, attempted = asyncio.Event(), asyncio.Event(), asyncio.Event()
    holder, waiter = {}, {}
    original = sweep.preserve_linked_event_privacy

    async def hold_mark(session, table, predicate):
        result = await original(session, table, predicate)
        if table.name == model.__tablename__ and not held.is_set():
            holder["pid"] = await session.scalar(text("SELECT pg_backend_pid()"))
            held.set()
            await asyncio.wait_for(release.wait(), WAIT_S)
        return result

    monkeypatch.setattr(sweep, "preserve_linked_event_privacy", hold_mark)

    async def erase():
        async with db.SessionLocal() as session:
            await sweep.sweep_person(session, uuid.UUID(family), uuid.UUID(subject), stays=stays)
            await session.commit()

    async def insert_source():
        async with db.SessionLocal() as session:
            waiter["pid"] = await session.scalar(text("SELECT pg_backend_pid()"))
            attempted.set()
            if stays == "nothing":
                with pytest.raises(IntegrityError):
                    await session.execute(insert(model).values(values))
                await session.rollback()
            else:
                await session.execute(insert(model).values(values))
                await session.commit()

    async with _tasks(erase()) as erasures:
        try:
            await asyncio.wait_for(held.wait(), WAIT_S)
            async with _tasks(insert_source()) as inserts:
                try:
                    await asyncio.wait_for(attempted.wait(), WAIT_S)
                    # A late DOCUMENT insert parks on the family advisory lock; a record insert
                    # parks on the parent row (transactionid/tuple).
                    await _blocked(
                        erasures + inserts,
                        waiter["pid"],
                        holder["pid"],
                        require_advisory=source == "document",
                    )
                finally:
                    release.set()
                await asyncio.wait_for(asyncio.gather(*erasures, *inserts), WAIT_S)
        finally:
            release.set()
    async with db.SessionLocal() as session:
        assert (await session.get(FamilyMember, uuid.UUID(subject)) is not None) is (
            stays == "placeholder"
        )
        assert (await session.get(model, values["id"]) is not None) is (stays == "placeholder")
    await _assert_visibility(pg_client, token, family, owner, event_id, True)


@pytest.mark.asyncio
async def test_graduation_retention_purge_keeps_cross_person_event_sources_private(
    client, monkeypatch, tmp_path, *, mail
):
    from app.config import get_settings
    from tests.account_acceptance import valid_acceptance

    monkeypatch.setattr(get_settings(), "erasure_ledger_dir", str(tmp_path / "ledger"))
    token, family, owner = await _ctx(client, "bulk-graduation-owner@example.com")
    subject = (await _add_member(client, token, family, "Synthetic subject"))["id"]
    events = []
    for source in ("record", "document"):
        _, event_id = await _linked_source(client, token, family, subject, owner, source, True)
        events.append(event_id)
    invite = await _graduation_invite(
        client,
        token,
        family,
        subject,
        "bulk-graduation-subject@example.com",
        retention="placeholder",
        create_connection=False,
    )
    assert invite.status_code == 201, invite.text
    response = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-graduate",
        body={
            "acceptance": valid_acceptance(),
            "token": invite.json()["token"],
            "password": PASSWORD,
            "country": "GB",
        },
    )
    assert response.status_code == 201, response.text
    pat = await _mint(client, token, ["events:read"])
    response = await client.get("/api/v1/events", headers=_auth(pat))
    assert response.status_code == 200, response.text
    assert response.json() == []
    async with db.SessionLocal() as session:
        for event_id in events:
            event = await session.get(CalendarEvent, uuid.UUID(event_id))
            assert event.exclude_from_processing
            assert event.record_id is None and event.document_id is None
    tiles = TypeAdapter(list[Tile]).validate_python([{"id": "a", "kind": "appointments"}])
    async with resolve_ctx(uuid.UUID(family), uuid.UUID(owner), mode="egress") as context:
        result = await resolve_tiles(context, tiles, HubWindow(preset="30d"))
    assert result.tiles[0].events == []
