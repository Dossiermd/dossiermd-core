"""A person's copy keeps the protection of sources that cannot travel with it."""

import datetime
import io
import json
import uuid
import zipfile

import pytest
from pydantic import TypeAdapter

from app import db
from app.export import portable
from app.models.document import Document, ScanStatus
from app.models.record import MedicalRecord
from app.models.schedule import CalendarEvent
from app.models.supplement import Supplement
from app.models.treatment import TreatmentCycle
from app.schemas.hubs import HubWindow, Tile
from app.security.boundary import open_family_cipher
from app.security.principal import Principal
from app.services.hubs.resolve import resolve_tiles
from tests.account_acceptance import valid_acceptance
from tests.hub_helpers import resolve_ctx
from tests.invitation_helpers import complete_invite_signup
from tests.recent_auth_cases import proof_headers
from tests.test_api_v1 import _auth, _ctx, _mint
from tests.test_api_v1_events_privacy import _event, _record
from tests.test_graduation import PASSWORD, _add_member, _graduation_invite
from tests.test_leave_family import _add_subject, _self_member
from tests.test_privacy_archive import _document
from tests.test_schedule import _enable_treatments_for_family
from tests.test_viewer_emit import shard_payload

TITLE = "Synthetic appointment with another person's source"


async def _source(client, token, family, member, kind, private):
    if kind == "record":
        return await _record(client, token, family, member, private=private)
    if kind == "document":
        return await _document(client, token, family, member, private=private)
    day = datetime.datetime.now(datetime.UTC).date().isoformat()
    if kind == "supplement":
        url = f"/families/{family}/supplements"
        body = {"member_id": member, "name": "Synthetic regimen", "started_on": day}
    else:
        await _enable_treatments_for_family(family)
        url = f"/families/{family}/treatment-cycles"
        body = {
            "member_id": member,
            "regimen": "Synthetic course",
            "started_on": day,
            "cycle_length_days": 7,
            "cycles_planned": 3,
        }
    response = await client.post(
        url, headers=_auth(token), json={**body, "exclude_from_processing": private}
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


_SOURCE_MODELS = {
    "record_id": MedicalRecord,
    "document_id": Document,
    "supplement_id": Supplement,
    "treatment_cycle_id": TreatmentCycle,
}


async def _assert_copied_source_flag(key, source_id, private):
    # Every fixture links the event to ANOTHER person's source, which egress hides whatever
    # its privacy, so the egress checks cannot tell private from public. The
    # copied source's own flag is what proves the copy kept the protection.
    async with db.SessionLocal() as session:
        copied_source = await session.get(_SOURCE_MODELS[key], uuid.UUID(source_id))
    assert copied_source is not None
    assert copied_source.exclude_from_processing is private


async def _visibility(client, token, family, member, event_id, private, *, cross_member=False):
    # "A missing referenced parent, foreign
    # family/member ... denies": an event whose linked source belongs to ANOTHER
    # person of the family is hidden from egress (PAT, hub) even when that source is
    # public. The session list below still shows it, with its title.
    hidden = private or cross_member
    pat = await _mint(client, token, ["events:read"])
    response = await client.get("/api/v1/events", headers=_auth(pat))
    assert response.status_code == 200, response.text
    assert (event_id in {e["id"] for e in response.json()}) is not hidden
    tiles = TypeAdapter(list[Tile]).validate_python([{"id": "a", "kind": "appointments"}])
    async with resolve_ctx(uuid.UUID(family), uuid.UUID(member), mode="egress") as context:
        result = await resolve_tiles(context, tiles, HubWindow(preset="30d"))
    assert (event_id in {str(e.id) for e in result.tiles[0].events}) is not hidden
    response = await client.get(f"/families/{family}/events", headers=_auth(token))
    assert response.status_code == 200, response.text
    assert next(e for e in response.json() if e["id"] == event_id)["title"] == TITLE


def _legacy_archive(blob, *, supplement_id=None, privacy_version=None):
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(blob)) as src, zipfile.ZipFile(out, "w") as dst:
        for name in src.namelist():
            data = src.read(name)
            if name == "manifest.json":
                manifest = json.loads(data)
                manifest.pop("event_source_privacy", None)
                if privacy_version is not None:
                    manifest["event_source_privacy"] = privacy_version
                data = json.dumps(manifest).encode()
            elif name == "data/events.json" and supplement_id:
                rows = json.loads(data)
                rows[0]["supplement_id"] = supplement_id
                data = json.dumps(rows).encode()
            dst.writestr(name, data)
    return out.getvalue()


def _skip_source(blob, source, source_id):
    dataset = {"record": "records", "document": "documents", "treatment": "treatment_cycles"}[
        source
    ]
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(blob)) as src, zipfile.ZipFile(out, "w") as dst:
        rows = json.loads(src.read(f"data/{dataset}.json"))
        row = next(r for r in rows if r["id"] == source_id)
        missing_path = None
        if source == "record":
            row["member_id"] = str(uuid.uuid4())
        elif source == "document":
            missing_path = row["file_path"]
            assert missing_path in src.namelist()
        else:
            row["regimen"] = ""
        for name in src.namelist():
            if name == missing_path:
                continue
            data = json.dumps(rows).encode() if name == f"data/{dataset}.json" else src.read(name)
            dst.writestr(name, data)
    return out.getvalue()


async def _assert_copy(
    client,
    transport,
    source,
    private,
    *,
    legacy=False,
    pending=False,
    privacy_version=None,
    skipped=False,
    event_private=False,
    empty_regimen=False,
    mail,
):
    owner, family, source_person = await _ctx(client, f"source-{uuid.uuid4()}@example.com")
    moving_token = owner
    if transport in {"move-out", "leave"}:
        moving_token = await _add_subject(
            client, owner, family, f"person-{uuid.uuid4()}@example.com", mail=mail
        )
        person = (await _self_member(client, moving_token, family))["id"]
    else:
        person = (await _add_member(client, owner, family, "Synthetic person"))["id"]
    source_id = await _source(client, owner, family, source_person, source, private)
    event = await _event(
        client,
        owner,
        family,
        person,
        title=TITLE,
        days=1,
        record=source_id if source == "record" else None,
    )
    key = {
        "record": "record_id",
        "document": "document_id",
        "supplement": "supplement_id",
        "treatment": "treatment_cycle_id",
    }[source]
    async with db.SessionLocal() as session:
        stored = await session.get(CalendarEvent, uuid.UUID(event["id"]))
        setattr(stored, key, uuid.UUID(source_id))
        assert not stored.exclude_from_processing
        stored.exclude_from_processing = event_private
        if pending:
            document = await session.get(Document, uuid.UUID(source_id))
            document.scan_status = ScanStatus.pending
        if empty_regimen:
            course = await session.get(TreatmentCycle, uuid.UUID(source_id))
            async with open_family_cipher(
                session,
                uuid.UUID(family),
                Principal.worker("test-fixture"),
                reason="synthetic empty course fixture",
            ) as cipher:
                course.payload_ciphertext = cipher.encrypt_str(
                    json.dumps({"regimen": ""}), context=course.aad_context("payload_ciphertext")
                )
        await session.commit()
    await _visibility(
        client, owner, family, person, event["id"], private or event_private, cross_member=True
    )
    exported = None
    if transport in {"person", "family"}:
        response = await client.get(
            f"/families/{family}/archive",
            headers=await proof_headers(client, _auth(owner), family),
            params={"member_id": person} if transport == "person" else {},
        )
        assert response.status_code == 200, response.text
        blob = response.content
        with zipfile.ZipFile(io.BytesIO(blob)) as archive:
            assert json.loads(archive.read("manifest.json"))["event_source_privacy"] == 1
            dataset_name = {
                "record": "records",
                "document": "documents",
                "supplement": "supplements",
                "treatment": "treatment_cycles",
            }[source]
            source_rows = json.loads(archive.read(f"data/{dataset_name}.json"))
            assert (source_id in {r["id"] for r in source_rows}) is (transport == "family")
            exported = next(
                r for r in json.loads(archive.read("data/events.json")) if r["id"] == event["id"]
            )
            # The viewer keeps the event, using the existing EventOut-shaped shard.
            boot = shard_payload(archive.read("viewer/data/boot.js").decode(), "boot")
            dataset = next(d for d in boot["datasets"] if d["key"] == "events")
            rows = [
                r
                for part, name in enumerate(dataset["files"])
                for r in shard_payload(
                    archive.read(f"viewer/data/{name}").decode(), "events", part
                )["rows"]
            ]
            viewer_event = next(r for r in rows if r["id"] == event["id"])
            assert viewer_event["title"] == TITLE
            assert viewer_event["exclude_from_processing"] == exported["exclude_from_processing"]
        if skipped:
            blob = _skip_source(blob, source, source_id)
        if legacy:
            blob = _legacy_archive(
                blob,
                supplement_id=source_id if source == "supplement" else None,
                privacy_version=privacy_version,
            )
        moving_token, destination, _ = await _ctx(client, f"dest-{uuid.uuid4()}@example.com")
        response = await client.post(
            f"/families/{destination}/archive/import",
            headers=_auth(moving_token),
            files={"file": ("archive.zip", blob, "application/zip")},
        )
        assert response.status_code == 200, response.text
    elif transport == "move-out":
        response = await client.post(
            f"/families/{family}/members/{person}/move-out",
            headers=_auth(moving_token),
            json={"create_connection": False, "password": "correct horse battery staple"},
        )
        assert response.status_code == 200, response.text
        destination = response.json()["new_family_id"]
    elif transport == "leave":
        response = await client.post(
            f"/families/{family}/leave",
            headers=_auth(moving_token),
            json={"stays": "everything", "take_copy": True, "password": PASSWORD},
        )
        assert response.status_code == 202, response.text
        destination = response.json()["copy_family_id"]
    else:
        invite = await _graduation_invite(
            client,
            owner,
            family,
            person,
            f"adult-{uuid.uuid4()}@example.com",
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
        moving_token = response.json()["access_token"]
        destination = (await client.get("/me", headers=_auth(moving_token))).json()["units"][0][
            "id"
        ]
    response = await client.get(f"/families/{destination}/events", headers=_auth(moving_token))
    assert response.status_code == 200, response.text
    copied = next(e for e in response.json() if e["title"] == TITLE)
    # Faithful metadata-only import: a document still pending its scan at export
    # travels as a metadata-only row (file_available false, own scan state and privacy flag),
    # so the event link to it is KEPT; only other transports/sources still drop the source.
    export_dropped = transport != "family" or source == "supplement" or empty_regimen
    dropped = export_dropped or skipped
    expected_private = (
        private
        or event_private
        or (legacy and export_dropped and (transport != "family" or source == "supplement"))
    )
    await _visibility(
        client,
        moving_token,
        destination,
        copied["member_id"],
        copied["id"],
        expected_private,
        cross_member=copied[key] is not None,
    )
    if copied[key] is not None:
        await _assert_copied_source_flag(key, copied[key], private)
    if pending and copied[key] is not None:
        async with db.SessionLocal() as session:
            kept = await session.get(Document, uuid.UUID(copied[key]))
        assert kept.file_available is False and kept.scan_status is ScanStatus.pending
    # The exporter still counts a source as "carried" only when its bytes ride
    # (portable.py carried_ids), so a PRIVATE metadata-only document marks its event
    # private even though the link survives: safe over-protection, tracked as an issue.
    marked = dropped or pending
    assert copied["exclude_from_processing"] is (event_private or (expected_private and marked))
    if dropped:
        assert copied[key] is None
    else:
        assert copied[key] is not None and copied[key] != source_id
    if exported is not None:
        assert exported["exclude_from_processing"] is (
            event_private or (private and (export_dropped or pending))
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["person", "family", "move-out", "graduation", "leave"])
@pytest.mark.parametrize("source", ["record", "document"])
@pytest.mark.parametrize("private", [True, False], ids=["private", "public"])
async def test_copied_event_preserves_omitted_source_privacy(
    client, transport, source, private, *, mail
):
    await _assert_copy(client, transport, source, private, mail=mail)


@pytest.mark.pg
@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["person", "family", "move-out", "graduation", "leave"])
@pytest.mark.parametrize("source", ["record", "document"])
@pytest.mark.parametrize("private", [True, False], ids=["private", "public"])
async def test_copied_event_preserves_omitted_source_privacy_pg(
    pg_client, transport, source, private, *, mail
):
    await _assert_copy(pg_client, transport, source, private, mail=mail)


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["record", "document", "supplement", "treatment"])
async def test_older_archive_unresolved_source_is_private(client, source, *, mail):
    await _assert_copy(client, "person", source, False, legacy=True, mail=mail)


@pytest.mark.pg
@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["record", "document", "supplement", "treatment"])
async def test_older_archive_unresolved_source_is_private_pg(pg_client, source, *, mail):
    await _assert_copy(pg_client, "person", source, False, legacy=True, mail=mail)


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["supplement", "treatment"])
@pytest.mark.parametrize("transport", ["person", "family", "move-out", "graduation", "leave"])
@pytest.mark.parametrize("private", [True, False])
async def test_course_or_regimen_copy_preserves_privacy(
    client, source, transport, private, *, mail
):
    await _assert_copy(client, transport, source, private, mail=mail)


@pytest.mark.pg
@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["supplement", "treatment"])
@pytest.mark.parametrize("transport", ["person", "family", "move-out", "graduation", "leave"])
@pytest.mark.parametrize("private", [True, False])
async def test_course_or_regimen_copy_preserves_privacy_pg(
    pg_client, source, transport, private, *, mail
):
    await _assert_copy(pg_client, transport, source, private, mail=mail)


@pytest.mark.asyncio
@pytest.mark.parametrize("private", [True, False])
async def test_whole_family_copy_without_document_bytes_keeps_source_privacy(
    client, private, *, mail
):
    await _assert_copy(client, "family", "document", private, pending=True, mail=mail)


@pytest.mark.pg
@pytest.mark.asyncio
@pytest.mark.parametrize("private", [True, False])
async def test_whole_family_copy_without_document_bytes_keeps_source_privacy_pg(
    pg_client, private, *, mail
):
    await _assert_copy(pg_client, "family", "document", private, pending=True, mail=mail)


# "stays_visible" names the SOURCE row: it keeps its public flag in the copy (asserted by
# _assert_copied_source_flag). The event itself is hidden from egress because its source
# belongs to another person. The node names are cited by the admission plan.
@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["record", "document"])
async def test_older_archive_resolved_public_source_stays_visible(client, source, *, mail):
    await _assert_copy(client, "family", source, False, legacy=True, mail=mail)


@pytest.mark.pg
@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["record", "document"])
async def test_older_archive_resolved_public_source_stays_visible_pg(pg_client, source, *, mail):
    await _assert_copy(pg_client, "family", source, False, legacy=True, mail=mail)


# "stays_visible" names the SOURCE row: it keeps its public flag in the copy (asserted by
# _assert_copied_source_flag). The event itself is hidden from egress because its source
# belongs to another person. The node names are cited by the admission plan.
@pytest.mark.asyncio
async def test_older_archive_public_document_without_bytes_stays_visible(client, *, mail):
    await _assert_copy(client, "family", "document", False, legacy=True, pending=True, mail=mail)


@pytest.mark.pg
@pytest.mark.asyncio
async def test_older_archive_public_document_without_bytes_stays_visible_pg(pg_client, *, mail):
    await _assert_copy(pg_client, "family", "document", False, legacy=True, pending=True, mail=mail)


@pytest.mark.asyncio
@pytest.mark.parametrize("version", [0, 2, True, "1"])
async def test_unrecognized_privacy_metadata_is_conservative(client, version, *, mail):
    await _assert_copy(
        client, "person", "record", False, legacy=True, privacy_version=version, mail=mail
    )


@pytest.mark.pg
@pytest.mark.asyncio
@pytest.mark.parametrize("version", [0, 2, True, "1"])
async def test_unrecognized_privacy_metadata_is_conservative_pg(pg_client, version, *, mail):
    await _assert_copy(
        pg_client, "person", "record", False, legacy=True, privacy_version=version, mail=mail
    )


async def _assert_null_reference(client, skipped_source=None):
    token, family, member = await _ctx(client, f"null-ref-{uuid.uuid4()}@example.com")
    source = skipped_source or "record"
    await _source(client, token, family, member, source, True)
    await _event(client, token, family, member, title=TITLE, days=1)
    archive = await client.get(
        f"/families/{family}/archive", headers=await proof_headers(client, _auth(token), family)
    )
    assert archive.status_code == 200, archive.text
    blob = io.BytesIO()
    dataset = "records" if source == "record" else "documents"
    with zipfile.ZipFile(io.BytesIO(archive.content)) as src, zipfile.ZipFile(blob, "w") as dst:
        for name in src.namelist():
            data = src.read(name)
            if name == f"data/{dataset}.json":
                rows = json.loads(data)
                if skipped_source:
                    rows[0].pop("id")
                    rows[0]["member_id"] = str(uuid.uuid4())
                else:
                    # An absent event reference must never bind an opaque key.
                    rows[0]["id"] = None
                data = json.dumps(rows).encode()
            dst.writestr(name, data)
    dest_token, destination, _ = await _ctx(client, f"null-dest-{uuid.uuid4()}@example.com")
    response = await client.post(
        f"/families/{destination}/archive/import",
        headers=_auth(dest_token),
        files={"file": ("archive.zip", blob.getvalue(), "application/zip")},
    )
    assert response.status_code == 200, response.text
    response = await client.get(f"/families/{destination}/events", headers=_auth(dest_token))
    copied = response.json()[0]
    assert copied["record_id"] is None
    await _visibility(client, dest_token, destination, copied["member_id"], copied["id"], False)


@pytest.mark.asyncio
async def test_null_record_reference_stays_unlinked(client):
    await _assert_null_reference(client)


@pytest.mark.pg
@pytest.mark.asyncio
async def test_null_record_reference_stays_unlinked_pg(pg_client):
    await _assert_null_reference(pg_client)


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["record", "document"])
async def test_unlinked_event_ignores_idless_skipped_source(client, source):
    await _assert_null_reference(client, source)


@pytest.mark.pg
@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["record", "document"])
async def test_unlinked_event_ignores_idless_skipped_source_pg(pg_client, source):
    await _assert_null_reference(pg_client, source)


async def _assert_export_interleaving(client, monkeypatch, source, private):
    token, family, person = await _ctx(client, f"interleave-{uuid.uuid4()}@example.com")
    original_emit = portable._PreparedArchiveFiles.emit
    added = {}

    async def emit(staged, *args, **kwargs):
        if not added:
            # The coherent source read has committed before preparation starts.
            # A real competing writer can now finish without waiting on the read's
            # family lock; the final revision check must still reject this archive.
            member = (await _add_member(client, token, family, "Synthetic late person"))["id"]
            source_id = await _source(client, token, family, member, source, private)
            event = await _event(
                client,
                token,
                family,
                person,
                title=TITLE,
                days=1,
                record=source_id if source == "record" else None,
            )
            if source != "record":
                async with db.SessionLocal() as link_session:
                    stored = await link_session.get(CalendarEvent, uuid.UUID(event["id"]))
                    key = "document_id" if source == "document" else "treatment_cycle_id"
                    setattr(stored, key, uuid.UUID(source_id))
                    await link_session.commit()
            added.update(member=member, source=source_id, event=event["id"])
        return await original_emit(staged, *args, **kwargs)

    monkeypatch.setattr(portable._PreparedArchiveFiles, "emit", emit)
    response = await client.get(
        f"/families/{family}/archive", headers=await proof_headers(client, _auth(token), family)
    )
    # Crypto preparation fences the complete source after the coherent read. A late
    # member/source/event cannot produce a partially stale archive; retry it fresh.
    assert response.status_code == 409, response.text
    assert (
        response.json()["detail"]
        == "The record changed while preparing the archive. Please try again."
    )
    assert not response.content.startswith(b"PK")
    assert added
    await _visibility(client, token, family, person, added["event"], private, cross_member=True)
    response = await client.get(
        f"/families/{family}/archive", headers=await proof_headers(client, _auth(token), family)
    )
    assert response.status_code == 200, response.text
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert added["member"] in {
            row["id"] for row in json.loads(archive.read("data/members.json"))
        }
        dataset = {"record": "records", "document": "documents", "treatment": "treatment_cycles"}[
            source
        ]
        exported_source = next(
            row
            for row in json.loads(archive.read(f"data/{dataset}.json"))
            if row["id"] == added["source"]
        )
        privacy_key = (
            "excluded_from_processing" if source == "record" else "exclude_from_processing"
        )
        assert exported_source[privacy_key] is private
        exported = next(
            row
            for row in json.loads(archive.read("data/events.json"))
            if row["id"] == added["event"]
        )
        key = {"record": "record_id", "document": "document_id", "treatment": "treatment_cycle_id"}[
            source
        ]
        assert exported[key] == added["source"]
        # The complete source now travels, so its own privacy protects this link;
        # the event tombstone marker is reserved for sources omitted from a copy.
        assert exported["exclude_from_processing"] is False
    dest_token, destination, _ = await _ctx(client, f"late-dest-{uuid.uuid4()}@example.com")
    imported = await client.post(
        f"/families/{destination}/archive/import",
        headers=_auth(dest_token),
        files={"file": ("archive.zip", response.content, "application/zip")},
    )
    assert imported.status_code == 200, imported.text
    events = await client.get(f"/families/{destination}/events", headers=_auth(dest_token))
    copied = next(row for row in events.json() if row["title"] == TITLE)
    key = {"record": "record_id", "document": "document_id", "treatment": "treatment_cycle_id"}[
        source
    ]
    assert copied[key] is not None
    assert copied["exclude_from_processing"] is False
    await _assert_copied_source_flag(key, copied[key], private)
    await _visibility(
        client,
        dest_token,
        destination,
        copied["member_id"],
        copied["id"],
        private,
        cross_member=True,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["record", "document", "treatment"])
@pytest.mark.parametrize("private", [True, False], ids=["private", "public"])
async def test_export_after_member_read_preserves_source_privacy(
    client, monkeypatch, source, private
):
    await _assert_export_interleaving(client, monkeypatch, source, private)


@pytest.mark.pg
@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["record", "document", "treatment"])
@pytest.mark.parametrize("private", [True, False], ids=["private", "public"])
async def test_export_after_member_read_preserves_source_privacy_pg(
    pg_client, monkeypatch, source, private
):
    await _assert_export_interleaving(pg_client, monkeypatch, source, private)


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["record", "document", "treatment"])
@pytest.mark.parametrize("legacy", [False, True], ids=["new", "old"])
@pytest.mark.parametrize(
    "private,event_private",
    [(True, False), (False, False), (False, True)],
    ids=["private-source", "public-source", "private-event"],
)
async def test_skipped_source_row_decides_privacy(
    client, source, legacy, private, event_private, *, mail
):
    await _assert_copy(
        client,
        "family",
        source,
        private,
        legacy=legacy,
        skipped=True,
        event_private=event_private,
        mail=mail,
    )


@pytest.mark.pg
@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["record", "document", "treatment"])
@pytest.mark.parametrize("legacy", [False, True], ids=["new", "old"])
@pytest.mark.parametrize(
    "private,event_private",
    [(True, False), (False, False), (False, True)],
    ids=["private-source", "public-source", "private-event"],
)
async def test_skipped_source_row_decides_privacy_pg(
    pg_client, source, legacy, private, event_private, *, mail
):
    await _assert_copy(
        pg_client,
        "family",
        source,
        private,
        legacy=legacy,
        skipped=True,
        event_private=event_private,
        mail=mail,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("private", [True, False], ids=["private", "public"])
async def test_export_empty_course_preserves_source_privacy(client, private, *, mail):
    await _assert_copy(client, "family", "treatment", private, empty_regimen=True, mail=mail)


@pytest.mark.pg
@pytest.mark.asyncio
@pytest.mark.parametrize("private", [True, False], ids=["private", "public"])
async def test_export_empty_course_preserves_source_privacy_pg(pg_client, private, *, mail):
    await _assert_copy(pg_client, "family", "treatment", private, empty_regimen=True, mail=mail)


@pytest.mark.asyncio
@pytest.mark.parametrize("private", [True, False], ids=["private", "public"])
async def test_event_link_is_egress_visible_only_for_a_public_source_of_the_same_person(
    client, private
):
    # The same-member parent rule: the source must be public AND belong to the
    # event's own person. A public record of another person hides the event too.
    token, family, own = await _ctx(client, f"same-person-{uuid.uuid4()}@example.com")
    other = (await _add_member(client, token, family, "Synthetic person"))["id"]
    record = await _record(client, token, family, own, private=private)
    same = await _event(client, token, family, own, title=TITLE, days=1, record=record)
    across = await _event(client, token, family, other, title=TITLE, days=2, record=record)
    await _visibility(client, token, family, own, same["id"], private)
    await _visibility(client, token, family, other, across["id"], private, cross_member=True)
