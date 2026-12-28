"""Privacy survives pagination, source deletion and portable/encrypted round trips."""

from __future__ import annotations

import datetime
import io
import json
import uuid
import zipfile

import pytest
import sqlalchemy as sa
from pydantic import TypeAdapter

from app import db
from app.backup.archive import create_backup_archive, restore_backup_archive
from app.models.document import Document
from app.models.schedule import CalendarEvent
from app.schemas.hubs import HubWindow, Tile
from app.security.principal import Principal
from app.services.hubs.resolve import resolve_tiles
from tests.event_helpers import resolve_body
from tests.hub_helpers import resolve_ctx
from tests.recent_auth_cases import proof_headers
from tests.restore_helpers import restore_in_scope
from tests.test_api_v1 import _auth, _ctx, _mint
from tests.test_api_v1_events_privacy import _event
from tests.test_scaling_backup import _ctx as _backup_ctx
from tests.test_schedule import _enable_treatments_for_family
from tests.test_viewer_emit import shard_payload


async def _document(client, token, family, member, *, private, date="2026-01-01"):
    response = await client.post(
        f"/families/{family}/documents",
        files={"file": ("synthetic.txt", b"Synthetic document", "text/plain")},
        data={
            "member_id": member,
            "document_date": date,
            "exclude_from_processing": str(private).lower(),
        },
        headers=_auth(token),
    )
    assert response.status_code == 201, response.text
    return response.json()[0]["id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("offset,want", [(0, ["2026-01-03", "2026-01-01"]), (1, ["2026-01-01"])])
async def test_pat_document_limit_and_offset_count_only_public_rows(client, offset, want):
    token, family, member = await _ctx(client, f"doc-page-{offset}@example.com")
    for day, private in [(4, True), (3, False), (2, True), (1, False)]:
        await _document(client, token, family, member, private=private, date=f"2026-01-0{day}")
    pat = await _mint(client, token, ["documents:read"])
    response = await client.get(
        "/api/v1/documents", params={"limit": 2, "offset": offset}, headers=_auth(pat)
    )
    assert response.status_code == 200, response.text
    assert [d["document_date"] for d in response.json()] == want
    session = await client.get(f"/families/{family}/documents", headers=_auth(token))
    assert len(session.json()) == 4


@pytest.mark.asyncio
async def test_pat_document_list_never_loads_private_metadata_or_decrypts(client, monkeypatch):
    from app.api import documents
    from app.models.document import Document
    from app.security.envelope import FamilyCipher

    token, family, member = await _ctx(client, "doc-no-decrypt@example.com")
    await _document(client, token, family, member, private=True)
    public = await _document(client, token, family, member, private=False)
    pat = await _mint(client, token, ["documents:read"])
    original = documents._to_out

    def public_out(row, links):
        assert not row.exclude_from_processing, "private metadata reached serialization"
        return original(row, links)

    decrypt = FamilyCipher.decrypt
    name = Document(id=uuid.UUID(public)).aad_context("filename_ciphertext")

    def names_only(self, blob, **kwargs):
        assert kwargs["context"] == name, "a metadata list decrypted more than the public name"
        return decrypt(self, blob, **kwargs)

    monkeypatch.setattr(documents, "_to_out", public_out)
    monkeypatch.setattr(FamilyCipher, "decrypt", names_only)
    response = await client.get("/api/v1/documents", headers=_auth(pat))
    assert response.status_code == 200, response.text
    assert [d["id"] for d in response.json()] == [public]


@pytest.mark.asyncio
@pytest.mark.parametrize("poison_private", [False, True])
async def test_pat_lab_page_is_full_without_decrypting_hidden_rows(client, poison_private):
    from app.models.lab import LabPanel, LabResult

    token, family, member = await _ctx(client, f"lab-page-{poison_private}@example.com")
    public = []
    for day, private in [(4, True), (3, False), (2, True), (1, False)]:
        response = await client.post(
            f"/families/{family}/lab-panels",
            json={
                "member_id": member,
                "collected_on": f"2026-01-0{day}",
                "panel_type": "hba1c",
                "panel_name": "Synthetic panel",
                "exclude_from_processing": private,
                "results": [{"analyte": "hba1c", "name": "HbA1c", "value": 5.5, "unit": "%"}],
            },
            headers=_auth(token),
        )
        assert response.status_code == 201, response.text
        if not private:
            public.append(response.json()["id"])
    if poison_private:
        # Unreadable private ciphertext proves the real decrypt path never touches it.
        async with db.SessionLocal() as session:
            panels = list((await session.scalars(sa.select(LabPanel))).all())
            private_ids = [p.id for p in panels if p.exclude_from_processing]
            for panel in panels:
                if panel.id in private_ids:
                    panel.panel_name_ciphertext = b"unreadable private ciphertext"
            for result in await session.scalars(
                sa.select(LabResult).where(LabResult.panel_id.in_(private_ids))
            ):
                result.data_ciphertext = b"unreadable private ciphertext"
            await session.commit()
    pat = await _mint(client, token, ["labs:read"])
    response = await client.get("/api/v1/labs", params={"limit": 2}, headers=_auth(pat))
    assert response.status_code == 200, response.text
    assert [p["id"] for p in response.json()] == public
    if not poison_private:
        session = await client.get(f"/families/{family}/lab-panels", headers=_auth(token))
        assert len(session.json()) == 4


async def _assert_deleted_document_privacy(client, private):
    token, family, member = await _ctx(client, f"deleted-doc-{private}@example.com")
    document = await _document(client, token, family, member, private=private)
    event = await _event(client, token, family, member, title="Synthetic appointment", days=1)
    history = await _event(client, token, family, member, title="Synthetic history", days=0)
    async with db.SessionLocal() as session:
        for event_id in (event["id"], history["id"]):
            stored = await session.get(CalendarEvent, uuid.UUID(event_id))
            stored.document_id = uuid.UUID(document)
        await session.commit()
    resolved = await client.post(
        f"/families/{family}/events/{history['id']}/resolve",
        json=await resolve_body(history["id"]),
        headers=_auth(token),
    )
    assert resolved.status_code == 200, resolved.text
    deleted = await client.delete(f"/families/{family}/documents/{document}", headers=_auth(token))
    assert deleted.status_code == 204, deleted.text
    pat = await _mint(client, token, ["events:read"])
    response = await client.get("/api/v1/events", headers=_auth(pat))
    assert response.status_code == 200, response.text
    expected = set() if private else {event["id"], history["id"]}
    assert {e["id"] for e in response.json()} == expected
    tiles = TypeAdapter(list[Tile]).validate_python([{"id": "a", "kind": "appointments"}])
    async with resolve_ctx(uuid.UUID(family), uuid.UUID(member), mode="egress") as context:
        hub = await resolve_tiles(context, tiles, HubWindow(preset="30d"))
    assert {str(e.id) for e in hub.tiles[0].events} == (set() if private else {event["id"]})
    session_events = await client.get(f"/families/{family}/events", headers=_auth(token))
    assert {e["id"] for e in session_events.json()} == {event["id"], history["id"]}
    assert all(e["exclude_from_processing"] is private for e in session_events.json())
    async with db.SessionLocal() as session:
        for event_id in (event["id"], history["id"]):
            stored = await session.get(CalendarEvent, uuid.UUID(event_id))
            assert stored.document_id is None
            assert stored.exclude_from_processing is private


@pytest.mark.asyncio
@pytest.mark.parametrize("private", [True, False])
async def test_deleted_document_events_keep_their_privacy(client, private):
    await _assert_deleted_document_privacy(client, private)


@pytest.mark.asyncio
async def test_private_document_delete_and_event_marker_roll_back_together(client):
    from app.services.documents import delete_document

    token, family, member = await _ctx(client, "delete-rollback@example.com")
    document = await _document(client, token, family, member, private=True)
    event = await _event(client, token, family, member, title="Retained appointment", days=1)
    async with db.SessionLocal() as session:
        row = await session.get(CalendarEvent, uuid.UUID(event["id"]))
        row.document_id = uuid.UUID(document)
        await session.commit()
        source = await session.get(Document, uuid.UUID(document))
        await delete_document(session, source)
        await session.flush()
        assert row.exclude_from_processing
        await session.rollback()
    async with db.SessionLocal() as session:
        assert await session.get(Document, uuid.UUID(document)) is not None
        row = await session.get(CalendarEvent, uuid.UUID(event["id"]))
        assert row.document_id == uuid.UUID(document)
        assert not row.exclude_from_processing


@pytest.mark.pg
@pytest.mark.asyncio
async def test_deleted_private_document_events_on_postgres(pg_client):
    await _assert_deleted_document_privacy(pg_client, True)


async def _assert_private_recurrence(client, source):
    token, family, member = await _ctx(client, f"private-recurrence-{source}@example.com")
    event = await _event(client, token, family, member, title="Private recurring visit", days=1)
    patched = await client.patch(
        f"/families/{family}/events/{event['id']}",
        json={"recurrence_interval": 1, "recurrence_unit": "week", "recurrence_count": 2},
        headers=_auth(token),
    )
    assert patched.status_code == 200, patched.text
    async with db.SessionLocal() as session:
        row = await session.get(CalendarEvent, uuid.UUID(event["id"]))
        row.exclude_from_processing = True
        await session.commit()
    if source == "document":
        document = await _document(client, token, family, member, private=True)
        async with db.SessionLocal() as session:
            row = await session.get(CalendarEvent, uuid.UUID(event["id"]))
            row.document_id = uuid.UUID(document)
            row.exclude_from_processing = False  # The canonical deletion sets it.
            await session.commit()
        deleted = await client.delete(
            f"/families/{family}/documents/{document}", headers=_auth(token)
        )
        assert deleted.status_code == 204, deleted.text
    pat = await _mint(client, token, ["events:read"])
    before = await client.get("/api/v1/events", headers=_auth(pat))
    assert before.status_code == 200 and before.json() == []
    resolved = await client.post(
        f"/families/{family}/events/{event['id']}/resolve",
        json=await resolve_body(event["id"]),
        headers=_auth(token),
    )
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["id"] != event["id"]
    after = await client.get("/api/v1/events", headers=_auth(pat))
    assert after.status_code == 200 and after.json() == []
    tiles = TypeAdapter(list[Tile]).validate_python([{"id": "a", "kind": "appointments"}])
    async with resolve_ctx(uuid.UUID(family), uuid.UUID(member), mode="egress") as context:
        hub = await resolve_tiles(context, tiles, HubWindow(preset="30d"))
    assert hub.tiles[0].events == []
    session_events = await client.get(f"/families/{family}/events", headers=_auth(token))
    assert len(session_events.json()) == 2
    assert all(e["exclude_from_processing"] is True for e in session_events.json())


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["direct", "document"])
async def test_private_recurrence_stays_hidden_from_pat_and_hub(client, source):
    await _assert_private_recurrence(client, source)


@pytest.mark.pg
@pytest.mark.asyncio
async def test_private_document_recurrence_on_postgres(pg_client):
    await _assert_private_recurrence(pg_client, "document")


@pytest.mark.asyncio
async def test_event_privacy_marker_is_read_only(client):
    from app.schemas import EventCreate, EventOut, EventUpdate

    token, family, member = await _ctx(client, "read-only-event-privacy@example.com")
    created = await client.post(
        f"/families/{family}/events",
        json={
            "member_id": member,
            "title": "Synthetic visit",
            "scheduled_for": datetime.date.today().isoformat(),
            "exclude_from_processing": True,
        },
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    assert created.json()["exclude_from_processing"] is False
    event_id = created.json()["id"]
    async with db.SessionLocal() as session:
        row = await session.get(CalendarEvent, uuid.UUID(event_id))
        row.exclude_from_processing = True
        await session.commit()
    changed = await client.patch(
        f"/families/{family}/events/{event_id}",
        json={"exclude_from_processing": False, "title": "Updated private visit"},
        headers=_auth(token),
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["exclude_from_processing"] is True
    assert changed.json()["title"] == "Updated private visit"
    assert EventOut.model_json_schema()["properties"]["exclude_from_processing"]["readOnly"]
    assert "exclude_from_processing" not in EventCreate.model_fields
    assert "exclude_from_processing" not in EventUpdate.model_fields


async def _assert_archive_event_round_trip(client, legacy):
    token, family, member = await _ctx(client, f"event-archive-{legacy}@example.com")
    await _enable_treatments_for_family(family)
    cycle = await client.post(
        f"/families/{family}/treatment-cycles",
        json={
            "member_id": member,
            "started_on": datetime.date.today().isoformat(),
            "cycle_length_days": 7,
            "cycles_planned": 3,
            "regimen": "Synthetic private course",
            "exclude_from_processing": True,
        },
        headers=_auth(token),
    )
    assert cycle.status_code == 201, cycle.text
    cycle_id = cycle.json()["id"]
    armed = await client.post(
        f"/families/{family}/treatment-cycles/{cycle_id}/reminders", headers=_auth(token)
    )
    assert armed.status_code == 201, armed.text
    completed = await client.post(
        f"/families/{family}/events/{armed.json()['reminders_event_id']}/resolve",
        json=await resolve_body(armed.json()["reminders_event_id"]),
        headers=_auth(token),
    )
    assert completed.status_code == 200, completed.text
    detached = await _event(client, token, family, member, title="Detached private visit", days=1)
    async with db.SessionLocal() as session:
        event = await session.get(CalendarEvent, uuid.UUID(detached["id"]))
        event.exclude_from_processing = True
        await session.commit()
    archive = await client.get(
        f"/families/{family}/archive", headers=await proof_headers(client, _auth(token), family)
    )
    assert archive.status_code == 200, archive.text
    with zipfile.ZipFile(io.BytesIO(archive.content)) as source:
        events = json.loads(source.read("data/events.json"))
        if not legacy:
            cycles = json.loads(source.read("data/treatment_cycles.json"))
            assert cycles[0]["reminders_armed"] is True
            assert {e["treatment_cycle_id"] for e in events if e["event_type"] == "treatment"} == {
                cycle_id
            }
            assert (
                next(e for e in events if e["id"] == detached["id"])["exclude_from_processing"]
                is True
            )
            shard = shard_payload(source.read("viewer/data/events-000.js").decode(), "events", 0)
            assert (
                next(e for e in shard["rows"] if e["id"] == detached["id"])[
                    "exclude_from_processing"
                ]
                is True
            )
        blob = io.BytesIO()
        with zipfile.ZipFile(blob, "w") as target:
            for name in source.namelist():
                content = source.read(name)
                if legacy and name == "data/events.json":
                    for event in events:
                        event.pop("treatment_cycle_id", None)
                        event.pop("exclude_from_processing", None)
                    content = json.dumps(events).encode()
                target.writestr(name, content)
    token2, family2, _ = await _ctx(client, f"event-archive-dst-{legacy}@example.com")
    imported = await client.post(
        f"/families/{family2}/archive/import",
        files={"file": ("archive.zip", blob.getvalue(), "application/zip")},
        headers=_auth(token2),
    )
    assert imported.status_code == 200, imported.text
    assert imported.json()["counts"]["events"] == 3
    async with db.SessionLocal() as session:
        stored = list(
            await session.scalars(
                sa.select(CalendarEvent).where(CalendarEvent.family_id == uuid.UUID(family2))
            )
        )
        treatment = [e for e in stored if e.event_type.value == "treatment"]
        assert len(treatment) == 2
        if legacy:
            assert all(
                e.treatment_cycle_id is None and not e.exclude_from_processing for e in stored
            )
        else:
            from app.models.treatment import TreatmentCycle

            imported_cycle = (
                await session.scalars(
                    sa.select(TreatmentCycle).where(TreatmentCycle.family_id == uuid.UUID(family2))
                )
            ).one()
            assert str(imported_cycle.id) != cycle_id
            assert all(e.treatment_cycle_id == imported_cycle.id for e in treatment)
            assert next(
                e for e in stored if e.event_type.value != "treatment"
            ).exclude_from_processing
    if not legacy:
        from tests.test_portable import _assert_imported_treatment_usable

        await _assert_imported_treatment_usable(client, token2, family2)
    pat = await _mint(client, token2, ["events:read"])
    public = await client.get("/api/v1/events", headers=_auth(pat))
    assert public.status_code == 200, public.text
    assert len(public.json()) == (3 if legacy else 0)
    session_events = await client.get(f"/families/{family2}/events", headers=_auth(token2))
    assert len(session_events.json()) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy", [False, True])
async def test_archive_event_treatment_links_and_privacy_round_trip(client, legacy):
    await _assert_archive_event_round_trip(client, legacy)


@pytest.mark.pg
@pytest.mark.asyncio
async def test_archive_event_treatment_links_and_privacy_on_postgres(pg_client):
    await _assert_archive_event_round_trip(pg_client, False)


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy", [False, True])
async def test_backup_event_privacy_round_trip(client, db_session, legacy):
    token, family, member, recovery = await _backup_ctx(
        client, f"event-backup-{legacy}@example.com"
    )
    event = await _event(client, token, family, member, title="Private backup event", days=1)
    async with db.SessionLocal() as session:
        row = await session.get(CalendarEvent, uuid.UUID(event["id"]))
        row.exclude_from_processing = True
        await session.commit()
        spool, _ = await create_backup_archive(
            session, uuid.UUID(family), Principal.worker("backup")
        )
    blob = spool.read()
    spool.close()
    with zipfile.ZipFile(io.BytesIO(blob)) as source:
        manifest = json.loads(source.read("manifest.json"))
        if not legacy:
            assert manifest["tables"]["calendar_events"][0]["exclude_from_processing"] is True
        else:
            manifest["tables"]["calendar_events"][0].pop("exclude_from_processing", None)
            output = io.BytesIO()
            with zipfile.ZipFile(output, "w") as target:
                for name in source.namelist():
                    target.writestr(
                        name, json.dumps(manifest) if name == "manifest.json" else source.read(name)
                    )
            blob = output.getvalue()
    await restore_in_scope(
        restore_backup_archive, db_session, blob, recovery, Principal.worker("restore")
    )
    await db_session.commit()
    restored = await db_session.get(CalendarEvent, uuid.UUID(event["id"]))
    assert restored.exclude_from_processing is (not legacy)


pytestmark = pytest.mark.usefixtures("host_restore_runner")


@pytest.mark.asyncio
async def test_private_archive_is_copy_of_record_but_not_a_new_capability(client):
    from app.models.family import Membership, Role
    from tests.regimen_search_cases import make_egress_case

    case = await make_egress_case(client)
    archive = await client.get(
        f"/families/{case.family}/archive",
        headers=await proof_headers(client, _auth(case.token), case.family),
    )
    assert archive.status_code == 200, archive.text[:100] if archive.status_code != 200 else ""
    with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
        boot = shard_payload(zipped.read("viewer/data/boot.js").decode(), "boot")
        dataset = next(d for d in boot["datasets"] if d["key"] == "supplements")
        rows = [
            row
            for part, name in enumerate(dataset["files"])
            for row in shard_payload(
                zipped.read(f"viewer/data/{name}").decode(), "supplements", part
            )["rows"]
        ]
        private = next(row for row in rows if row["id"] == case.own_id)
        assert private["name"] == "Zinnia private name"
        assert private["exclude_from_processing"] is True
        assert private["kind"] == "medication"
        assert private["dose"] == 7.4813
        events = json.loads(zipped.read("data/events.json"))
        assert all(event.get("supplement_id") is None for event in events)
        assert all(event["event_type"] not in {"supplement", "medication"} for event in events)
    outsider, outside_family, _ = await _ctx(client, "s05-outsider@example.com")
    outside_headers = await proof_headers(client, _auth(outsider), outside_family)
    denied = await client.get(f"/families/{case.family}/archive", headers=outside_headers)
    assert denied.status_code in {403, 404}
    denied_import = await client.post(
        f"/families/{case.family}/archive/import",
        headers=outside_headers,
        files={"file": ("archive.zip", archive.content, "application/zip")},
    )
    assert denied_import.status_code in {403, 404}

    # Viewer is still a direct family reader, but not an editor.
    other_uid = (await client.get("/me", headers=_auth(case.other_token))).json()["id"]
    async with db.SessionLocal() as session:
        member = await session.scalar(
            sa.select(Membership).where(
                Membership.family_id == uuid.UUID(case.family),
                Membership.user_id == uuid.UUID(other_uid),
            )
        )
        member.role = Role.viewer
        await session.commit()
    direct = await client.get(
        f"/families/{case.family}/supplements", headers=_auth(case.other_token)
    )
    assert direct.status_code == 200, direct.text
    assert "Zinnia private name" in direct.text
    write = await client.patch(
        f"/families/{case.family}/supplements/{case.own_id}",
        headers=_auth(case.other_token),
        json={"notes": "must not save"},
    )
    assert write.status_code == 403, write.text
