"""An event that is private through what it is linked to is sealed under the private key.

``effective_private`` answers for one event what ``public_event_filters`` answers for a list,
and every path that writes an event's text asks it.
"""

from __future__ import annotations

import datetime
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import select

import app.db as _db
from app.api import records as record_api
from app.export.portable import build_portable_archive, import_portable_archive
from app.models.document import Document, DocumentType
from app.models.record import MedicalRecord, RecordType
from app.models.schedule import CalendarEvent, EventStatus, EventType
from app.models.supplement import Supplement
from app.models.treatment import TreatmentCycle
from app.security.envelope import SLOT_PRIVATE, SLOT_STANDARD
from app.security.grant_context import with_vault_bundle
from app.security.principal import Principal
from app.services.schedule import effective_private, public_event_filters
from app.tasks import InlineDispatcher
from tests.test_tno_sealed_series import Fam

KEY_REQUIRED = "vault_private_key_required"


@pytest_asyncio.fixture
async def fam(client):
    return await Fam.seed(client, "private-event-sealing@example.com")


async def _record(fam, *, private: bool = True) -> str:
    record = await fam.send(
        "POST",
        "records",
        json={
            "member_id": str(fam.mid),
            "record_type": "condition",
            "title": f"Diagnosis {private}",
            "exclude_from_processing": private,
        },
        bundle=fam.keys(private=True),
    )
    return record["id"]


def _visit(fam, record_id: str) -> dict:
    return {
        "member_id": str(fam.mid),
        "record_id": record_id,
        "event_type": "appointment",
        "title": "Oncology",
        "notes": "Bring the scans",
        "location": "Ward 3",
        "scheduled_for": datetime.datetime.now(tz=datetime.UTC).date().isoformat(),
        "recurrence_interval": 1,
        "recurrence_unit": "month",
    }


async def _rows() -> list[CalendarEvent]:
    async with _db.SessionLocal() as s:
        return list(await s.scalars(select(CalendarEvent).order_by(CalendarEvent.scheduled_for)))


def _slots(event: CalendarEvent) -> set[int]:
    return {
        sealed[1]
        for sealed in (event.title_ciphertext, event.notes_ciphertext, event.location_ciphertext)
        if sealed
    }


@pytest.mark.asyncio
async def test_a_visit_linked_to_a_private_record_is_sealed_as_private_or_refused(fam):
    full = {"bundle": fam.keys(private=True)}
    visit = _visit(fam, await _record(fam))
    await fam.send("POST", "events", json=visit, asks=KEY_REQUIRED)
    assert await _rows() == []

    event = await fam.send("POST", "events", json=visit, **full)
    assert (event["effective_private"], event["exclude_from_processing"]) == (True, False)
    [row] = await _rows()
    assert _slots(row) == {SLOT_PRIVATE}

    resolve = {"status": "completed", "scheduled_for": visit["scheduled_for"]}
    await fam.send("POST", f"events/{event['id']}/resolve", json=resolve, asks=KEY_REQUIRED)
    [row] = await _rows()
    assert row.status == EventStatus.scheduled

    upcoming = await fam.send("POST", f"events/{event['id']}/resolve", json=resolve, **full)
    assert upcoming["title"] == "Oncology"
    rows = await _rows()
    assert [_slots(r) for r in rows] == [{SLOT_PRIVATE}] * 2
    # The record alone makes them private, so a public record would make them public again.
    assert not any(r.exclude_from_processing for r in rows)


@pytest.mark.asyncio
async def test_making_the_record_public_again_moves_its_visits_to_the_standard_key(
    fam, monkeypatch
):
    full = {"bundle": fam.keys(private=True)}
    record_id = await _record(fam)
    visit = _visit(fam, record_id)
    event_id = (await fam.send("POST", "events", json=visit, **full))["id"]
    own = await fam.send("POST", "events", json=visit | {"title": "Own"}, **full)
    async with _db.SessionLocal() as s:
        event = await s.get(CalendarEvent, uuid.UUID(own["id"]))
        event.exclude_from_processing = True
        await s.commit()

    published = []

    async def publish(_redis, _family_id, resource):
        published.append(resource)

    monkeypatch.setattr(record_api, "publish_change", publish)
    await fam.send("PATCH", f"records/{record_id}", json={"title": "Renamed"}, **full)
    assert "events" not in published
    public = {"exclude_from_processing": False}
    await fam.send("PATCH", f"records/{record_id}", json=public, **full)
    assert published.count("events") == 1
    slots = {r.exclude_from_processing: _slots(r) for r in await _rows()}
    assert slots == {False: {SLOT_STANDARD}, True: {SLOT_PRIVATE}}
    # Readable without the private key.
    read = await fam.send("PATCH", f"events/{event_id}", json={"reminder_days_before": 3})
    assert [read[k] for k in ("title", "notes", "location")] == [
        "Oncology",
        "Bring the scans",
        "Ward 3",
    ]


@pytest.mark.asyncio
async def test_a_visit_linked_to_a_public_record_needs_no_private_key(fam):
    visit = _visit(fam, await _record(fam, private=False))
    event = await fam.send("POST", "events", json=visit)
    resolve = {"status": "cancelled", "scheduled_for": visit["scheduled_for"]}
    await fam.send("POST", f"events/{event['id']}/resolve", json=resolve)
    assert [_slots(r) for r in await _rows()] == [{SLOT_STANDARD}] * 2


@pytest.mark.asyncio
async def test_an_imported_visit_is_sealed_as_its_record_is(fam):
    for private in (True, False):
        visit = _visit(fam, await _record(fam, private=private))
        await fam.send("POST", "events", json=visit, bundle=fam.keys(private=True))
    before = {r.id for r in await _rows()}
    principal = Principal.user(str(fam.uid))
    async with _db.SessionLocal() as s:
        with with_vault_bundle(fam.keys(private=True)):
            spool, _name = await build_portable_archive(s, fam.fid, principal)
    with spool:
        archive = spool.read()
    async with _db.SessionLocal() as s:
        with with_vault_bundle(fam.keys(private=True)):
            await import_portable_archive(
                s, fam.fid, archive, principal, dispatcher=InlineDispatcher()
            )
            await s.commit()
    copies = [r for r in await _rows() if r.id not in before]
    async with _db.SessionLocal() as s:
        privacy = {r.id: await effective_private(s, r) for r in copies}
    assert sorted(privacy.values()) == [False, True]
    for copy in copies:
        assert _slots(copy) == {SLOT_PRIVATE if privacy[copy.id] else SLOT_STANDARD}


@pytest.mark.asyncio
async def test_one_event_is_private_exactly_when_the_list_filter_leaves_it_out(fam):
    common = {"family_id": fam.fid, "member_id": fam.mid}
    events = {}
    async with _db.SessionLocal() as s:
        for private in (False, True):
            marked = common | {"exclude_from_processing": private}
            sources = {
                "record_id": MedicalRecord(
                    record_type=RecordType.condition, title_ciphertext=b"x", **marked
                ),
                "supplement_id": Supplement(payload_ciphertext=b"x", **marked),
                "treatment_cycle_id": TreatmentCycle(
                    payload_ciphertext=b"x",
                    started_on=datetime.date(2026, 1, 1),
                    cycle_length_days=21,
                    **marked,
                ),
                "document_id": Document(
                    filename="x",
                    content_type="text/plain",
                    size_bytes=1,
                    document_type=DocumentType.other,
                    content_ciphertext=b"x",
                    **marked,
                ),
            }
            s.add_all(sources.values())
            await s.flush()
            links = [{}, *({key: source.id} for key, source in sources.items())]
            for link in links:
                own_flag = private and not link
                event = CalendarEvent(
                    id=uuid.uuid4(),
                    event_type=EventType.appointment,
                    scheduled_for=datetime.date(2026, 6, 1),
                    title_ciphertext=b"x",
                    exclude_from_processing=own_flag,
                    **common,
                    **link,
                )
                # Asked before the row is stored, as create_event does.
                events[event.id] = await effective_private(s, event)
                assert events[event.id] is private
                s.add(event)
                await s.flush()
        public = set(await s.scalars(select(CalendarEvent.id).where(*public_event_filters())))
    assert public == {event_id for event_id, private in events.items() if not private}
