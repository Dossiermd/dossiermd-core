# tests/test_inbox_filing.py
"""Filing: one transaction → separate documents + events,
parse dispatch BEFORE the commit, the payload purged, and the event↔email link surviving a
portable-archive round trip."""

from __future__ import annotations

import datetime
import hashlib
import uuid
from email import message_from_bytes, policy

import pytest
from sqlalchemy import select, update

import app.db as _db
from app.models.audit import AuditAction, AuditLog
from app.models.document import (
    Document,
    DocumentCollection,
    DocumentType,
    ParseStatus,
    ScanStatus,
)
from app.models.family import Family
from app.models.inbound_mail import InboundStatus
from app.models.schedule import CalendarEvent, EventStatus
from app.security.envelope import SLOT_PRIVATE
from app.security.tno_metadata import hydrate_document_names
from app.services.decrypt import detect_protected_kind
from app.services.inbound_mail.filing import ALREADY_MARKED, OTHER_VISIT, TWO_CHANGES
from tests.inbound_mail_fixtures import (
    forward_as_attachment_nested,
    forward_with_text_attachment,
    ics_cancel,
    ics_request,
    ics_text,
    password_pdf_forward,
)
from tests.inbound_mail_helpers import (
    LAB_TEXT,
    auth,
    deliver,
    drain,
    items,
    only_item,
    patch_trust,
    payload_of,
    register,
    setup_account,
    trust,
)
from tests.recent_auth_cases import proof_headers

SENDER = "maya@mail.example"
UID = "appt-1@clinic.example"


async def _ready(client, monkeypatch, email: str, raw: bytes | None = None):
    ctx = await setup_account(client, monkeypatch, email)
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    await deliver(
        raw or forward_with_text_attachment(sender=SENDER, filename="results.txt", text=LAB_TEXT),
        ctx.address,
    )
    await drain()
    msg = (await items(ctx.user_id))[-1]
    assert msg.status == InboundStatus.ready
    return ctx, msg


async def _detail(client, ctx, msg) -> dict:
    resp = await client.get(f"/families/{ctx.unit_id}/inbox/{msg.id}", headers=auth(ctx.token))
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _file(client, ctx, msg, **body):
    body.setdefault("member_id", ctx.self_id)
    return await client.post(
        f"/families/{ctx.unit_id}/inbox/{msg.id}/file", json=body, headers=auth(ctx.token)
    )


async def _documents(ids: list[str]) -> list[Document]:
    async with _db.SessionLocal() as session:
        rows = (
            await session.execute(
                select(Document).where(Document.id.in_([uuid.UUID(i) for i in ids]))
            )
        ).scalars()
        docs = sorted(rows, key=lambda d: ids.index(str(d.id)))
        await hydrate_document_names(session, docs[0].family_id, docs)
        return docs


async def _events(client, ctx) -> list[dict]:
    resp = await client.get(
        f"/families/{ctx.unit_id}/events?start=2026-01-01&end=2027-12-31", headers=auth(ctx.token)
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


@pytest.mark.asyncio
@pytest.mark.parametrize("scanner_configured", [False, True])
async def test_filing_saves_the_email_and_each_attachment_as_separate_documents(
    client, monkeypatch, scanner_configured
):
    ctx, msg = await _ready(client, monkeypatch, f"file-basic-{scanner_configured}@example.com")
    if scanner_configured:
        from app.config import get_settings
        from app.services.inbound_mail import filing

        class CleanScanner:
            async def scan(self, data, filename):
                return None

        monkeypatch.setattr(get_settings(), "clamav_host", "synthetic-clamd")
        monkeypatch.setattr(filing, "get_email_in_scanner", CleanScanner)
    resp = await _file(client, ctx, msg)
    assert resp.status_code == 200, resp.text
    result = resp.json()
    assert result["event_ids"] == []
    email_doc, attachment = await _documents(result["document_ids"])

    assert email_doc.document_type == DocumentType.email
    assert email_doc.content_type == "message/rfc822"
    assert email_doc.filename.startswith("email-") and email_doc.filename.endswith(".eml")
    assert attachment.filename == "results.txt"
    assert attachment.document_type == DocumentType.lab_report
    # The day an email was sent is not the day its attachment was written.
    assert email_doc.document_date is not None and attachment.document_date is None
    assert attachment.parse_status == ParseStatus.parsed  # dispatched before the commit
    # Filing scans synchronously before it stores, so with a scanner configured
    # the documents already have their verdict; without one nothing scanned them.
    expected_scan = ScanStatus.clean if scanner_configured else ScanStatus.not_scanned
    assert {email_doc.scan_status, attachment.scan_status} == {expected_scan}
    # Filed separately: the email and each attachment are standalone documents, never grouped
    # into a "Forwarded email" collection (which also opened in the scan viewer).
    assert result["collection_id"] is None
    assert email_doc.collection_id is None and attachment.collection_id is None
    assert str(attachment.member_id) == ctx.self_id
    async with _db.SessionLocal() as session:
        assert (await session.execute(select(DocumentCollection))).scalars().all() == []

    after = await only_item(ctx.user_id)
    assert after.status == InboundStatus.filed
    assert await payload_of(msg.id) == (None, None)
    listing = await client.get(f"/families/{ctx.unit_id}/inbox", headers=auth(ctx.token))
    assert listing.json() == []


@pytest.mark.asyncio
async def test_filing_resplits_to_the_same_part_ids(client, monkeypatch):
    """The real PDF sits two message/rfc822 levels down; the part id shown
    at processing must address the same bytes when filing re-splits the raw email."""
    ctx, msg = await _ready(
        client, monkeypatch, "file-nested@example.com", forward_as_attachment_nested(sender=SENDER)
    )
    inner = next(
        p
        for p in (await _detail(client, ctx, msg))["parts"]
        if p["filename"] == "inner-results.pdf"
    )
    others = [
        {"part_id": p["part_id"], "include": False}
        for p in (await _detail(client, ctx, msg))["parts"]
        if p["kind"] == "attachment" and p["part_id"] != inner["part_id"]
    ]
    resp = await _file(
        client,
        ctx,
        msg,
        keep_email=False,
        parts=[
            {"part_id": inner["part_id"], "include": True, "document_type": "lab_report"},
            *others,
        ],
    )
    assert resp.status_code == 200, resp.text
    [doc] = await _documents(resp.json()["document_ids"])
    assert (doc.filename, doc.document_type) == ("inner-results.pdf", DocumentType.lab_report)
    assert doc.size_bytes == inner["size"]


@pytest.mark.asyncio
async def test_filing_twice_is_409(client, monkeypatch):
    ctx, msg = await _ready(client, monkeypatch, "file-twice@example.com")
    assert (await _file(client, ctx, msg)).status_code == 200
    assert (await _file(client, ctx, msg)).status_code == 409


@pytest.mark.asyncio
async def test_a_held_item_cannot_be_filed(client, monkeypatch):
    ctx = await setup_account(client, monkeypatch, "file-held@example.com")
    patch_trust(monkeypatch)
    await deliver(forward_with_text_attachment(sender="x@elsewhere.example", text="x"), ctx.address)
    await drain()
    msg = await only_item(ctx.user_id)
    assert msg.status == InboundStatus.held
    assert (await _file(client, ctx, msg)).status_code == 409


@pytest.mark.asyncio
async def test_nothing_to_file_is_422_and_changes_nothing(client, monkeypatch):
    ctx, msg = await _ready(client, monkeypatch, "file-nothing@example.com")
    part_id = next(
        p["part_id"]
        for p in (await _detail(client, ctx, msg))["parts"]
        if p["kind"] == "attachment"
    )
    resp = await _file(
        client, ctx, msg, keep_email=False, parts=[{"part_id": part_id, "include": False}]
    )
    assert resp.status_code == 422
    assert (await only_item(ctx.user_id)).status == InboundStatus.ready


@pytest.mark.asyncio
async def test_unknown_part_is_422(client, monkeypatch):
    ctx, msg = await _ready(client, monkeypatch, "file-badpart@example.com")
    resp = await _file(client, ctx, msg, parts=[{"part_id": "7.7", "include": True}])
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_private_filing_sets_exclude_and_never_parses(client, monkeypatch):
    ctx, msg = await _ready(client, monkeypatch, "file-private@example.com")
    resp = await _file(client, ctx, msg, private=True)
    assert resp.status_code == 200, resp.text
    for doc in await _documents(resp.json()["document_ids"]):
        assert doc.exclude_from_processing is True
        assert doc.parse_status == ParseStatus.pending


@pytest.mark.asyncio
@pytest.mark.parametrize("sent", [{}, {"private": False}], ids=["omitted", "chosen_off"])
async def test_filing_follows_private_by_default_unless_the_person_chose(client, monkeypatch, sent):
    ctx, msg = await _ready(client, monkeypatch, "file-family-private@example.com")
    async with _db.SessionLocal() as session:
        await session.execute(update(Family).values(default_private=True))
        await session.commit()
    resp = await _file(client, ctx, msg, **sent)
    assert resp.status_code == 200, resp.text
    documents = await _documents(resp.json()["document_ids"])
    assert documents
    assert {doc.exclude_from_processing for doc in documents} == {not sent}


@pytest.mark.asyncio
async def test_private_by_default_turned_on_during_the_scan_stops_the_filing(client, monkeypatch):
    from app.services.inbound_mail import filing

    ctx, msg = await _ready(client, monkeypatch, "file-private-meanwhile@example.com")
    original_split = filing.split_isolated

    async def turn_on_then_split(*args, **kwargs):
        async with _db.SessionLocal() as session:
            await session.execute(update(Family).values(default_private=True))
            await session.commit()
        return await original_split(*args, **kwargs)

    monkeypatch.setattr(filing, "split_isolated", turn_on_then_split)
    resp = await _file(client, ctx, msg)
    assert resp.status_code == 409, resp.text
    async with _db.SessionLocal() as session:
        assert (await session.scalars(select(Document))).all() == []
    retried = await _file(client, ctx, msg)
    assert retried.status_code == 200, retried.text
    for doc in await _documents(retried.json()["document_ids"]):
        assert doc.exclude_from_processing is True


@pytest.mark.asyncio
async def test_a_person_from_another_family_is_404(client, monkeypatch):
    ctx, msg = await _ready(client, monkeypatch, "file-xfam@example.com")
    _t, _u, other_self, _id = await register(client, "file-xfam-other@example.com")
    resp = await _file(client, ctx, msg, member_id=other_self)
    assert resp.status_code == 404
    assert (await only_item(ctx.user_id)).status == InboundStatus.ready


@pytest.mark.asyncio
async def test_adding_an_appointment_links_it_to_the_email_document(client, monkeypatch):
    ctx, msg = await _ready(
        client, monkeypatch, "file-ics@example.com", ics_request(sender=SENDER, uid=UID)
    )
    proposal = (await _detail(client, ctx, msg))["proposals"][0]
    resp = await _file(
        client, ctx, msg, appointments=[{"proposal_id": proposal["proposal_id"], "action": "add"}]
    )
    assert resp.status_code == 200, resp.text
    result = resp.json()
    [event_id] = result["event_ids"]
    [event] = [e for e in await _events(client, ctx) if e["id"] == event_id]
    assert event["title"] == "Asthma review"
    assert (event["scheduled_for"], event["scheduled_time"]) == ("2026-10-14", "09:30")
    assert event["event_type"] == "appointment"
    assert event["document_id"] == result["document_ids"][0]  # the email document
    assert len(event["external_uid_hash"]) == 64


@pytest.mark.asyncio
async def test_a_cancellation_cancels_the_matched_event(client, monkeypatch):
    ctx, first = await _ready(
        client, monkeypatch, "file-cancel@example.com", ics_request(sender=SENDER, uid=UID)
    )
    pid = (await _detail(client, ctx, first))["proposals"][0]["proposal_id"]
    added = (
        await _file(client, ctx, first, appointments=[{"proposal_id": pid, "action": "add"}])
    ).json()
    [event_id] = added["event_ids"]

    await deliver(ics_cancel(sender=SENDER, uid=UID), ctx.address)
    await drain()
    second = (await items(ctx.user_id))[-1]
    proposal = (await _detail(client, ctx, second))["proposals"][0]
    assert proposal["kind"] == "cancel"
    assert proposal["match_event_id"] == event_id
    resp = await _file(
        client,
        ctx,
        second,
        keep_email=False,
        appointments=[
            {"proposal_id": proposal["proposal_id"], "action": "cancel", "event_id": event_id}
        ],
    )
    assert resp.status_code == 200, resp.text
    async with _db.SessionLocal() as session:
        event = await session.get(CalendarEvent, uuid.UUID(event_id))
    assert event.status == EventStatus.cancelled


@pytest.mark.asyncio
async def test_a_private_cancellation_seals_the_event_it_links_to_as_private(client, monkeypatch):
    ctx, first = await _ready(
        client, monkeypatch, "file-cancel-private@example.com", ics_request(sender=SENDER, uid=UID)
    )
    pid = (await _detail(client, ctx, first))["proposals"][0]["proposal_id"]
    added = await _file(client, ctx, first, appointments=[{"proposal_id": pid, "action": "add"}])
    [event_id] = added.json()["event_ids"]
    [before] = await _events(client, ctx)

    await deliver(ics_cancel(sender=SENDER, uid=UID), ctx.address)
    await drain()
    second = (await items(ctx.user_id))[-1]
    pid = (await _detail(client, ctx, second))["proposals"][0]["proposal_id"]
    resp = await _file(
        client,
        ctx,
        second,
        private=True,
        appointments=[{"proposal_id": pid, "action": "cancel", "event_id": event_id}],
    )
    assert resp.status_code == 200, resp.text
    async with _db.SessionLocal() as session:
        event = await session.get(CalendarEvent, uuid.UUID(event_id))
    assert (event.status, event.exclude_from_processing) == (EventStatus.cancelled, False)
    assert event.title_ciphertext[1] == SLOT_PRIVATE
    [after] = await _events(client, ctx)
    assert after["effective_private"] is True
    assert [after[k] for k in ("title", "notes", "location")] == [
        before[k] for k in ("title", "notes", "location")
    ]

    # The copy in another family is linked to a private copy of the email.
    archive = await client.get(
        f"/families/{ctx.unit_id}/archive",
        headers=await proof_headers(client, auth(ctx.token), ctx.unit_id),
    )
    token2, unit2, _self2, _uid2 = await register(client, "file-cancel-private-dst@example.com")
    imported = await client.post(
        f"/families/{unit2}/archive/import",
        files={"file": ("archive.zip", archive.content, "application/zip")},
        headers=auth(token2),
    )
    assert imported.status_code == 200, imported.text
    async with _db.SessionLocal() as session:
        copy = await session.scalar(
            select(CalendarEvent).where(CalendarEvent.family_id == uuid.UUID(unit2))
        )
    assert copy.document_id is not None and copy.exclude_from_processing is False
    assert copy.title_ciphertext[1] == SLOT_PRIVATE


@pytest.mark.asyncio
async def test_one_filing_cannot_move_and_cancel_the_same_appointment(client, monkeypatch):
    mail = message_from_bytes(ics_request(sender=SENDER, uid=UID), policy=policy.default)
    second = ics_text(method="CANCEL", uid="other@x", dtstart="20261021T093000", tzid=None)
    mail.add_attachment(second, maintype="text", subtype="calendar", filename="second.ics")
    ctx, msg = await _ready(client, monkeypatch, "file-both@example.com", mail.as_bytes())
    proposals = (await _detail(client, ctx, msg))["proposals"]
    assert len(proposals) == 2
    created = await client.post(
        f"/families/{ctx.unit_id}/events",
        json={"member_id": ctx.self_id, "scheduled_for": "2026-10-14", "title": "Review"},
        headers=auth(ctx.token),
    )
    target = created.json()["id"]
    resp = await _file(
        client,
        ctx,
        msg,
        appointments=[
            {"proposal_id": p["proposal_id"], "action": action, "event_id": target}
            for p, action in zip(proposals, ("update", "cancel"), strict=True)
        ],
    )
    assert (resp.status_code, resp.json()["detail"]) == (422, TWO_CHANGES)
    [event] = await _events(client, ctx)
    assert (event["scheduled_for"], event["status"]) == ("2026-10-14", "scheduled")


async def _file_cancellation(client, ctx, event_id):
    await deliver(ics_cancel(sender=SENDER, uid=UID), ctx.address)
    await drain()
    msg = (await items(ctx.user_id))[-1]
    [proposal] = (await _detail(client, ctx, msg))["proposals"]
    action = {"proposal_id": proposal["proposal_id"], "action": "cancel", "event_id": event_id}
    return proposal, await _file(client, ctx, msg, appointments=[action])


@pytest.mark.asyncio
async def test_cancelling_one_visit_keeps_the_repeating_appointment(client, monkeypatch):
    """As in the calendar: the visit is cancelled and the next one is booked, once."""
    ctx, first = await _ready(
        client, monkeypatch, "file-cancel-series@example.com", ics_request(sender=SENDER, uid=UID)
    )
    pid = (await _detail(client, ctx, first))["proposals"][0]["proposal_id"]
    added = await _file(client, ctx, first, appointments=[{"proposal_id": pid, "action": "add"}])
    [event_id] = added.json()["event_ids"]
    repeating = await client.patch(
        f"/families/{ctx.unit_id}/events/{event_id}",
        headers=auth(ctx.token),
        json={"recurrence_interval": 4, "recurrence_unit": "week"},
    )
    assert repeating.status_code == 200, repeating.text

    proposal, resp = await _file_cancellation(client, ctx, event_id)
    assert proposal["match_event_id"] == event_id
    assert resp.status_code == 200, resp.text
    assert resp.json()["event_ids"] == [event_id]
    visits = sorted(await _events(client, ctx), key=lambda e: e["scheduled_for"])
    assert [(e["scheduled_for"], e["status"], e["title"]) for e in visits] == [
        ("2026-10-14", "cancelled", "Asthma review"),
        ("2026-11-11", "scheduled", "Asthma review"),
    ]
    # The cancellation email belongs to the visit it cancelled, not to the next one.
    [email_document] = resp.json()["document_ids"]
    assert visits[0]["document_id"] == email_document != visits[1]["document_id"]
    async with _db.SessionLocal() as session:
        audited = await session.scalars(
            select(AuditLog.id).where(
                AuditLog.action == AuditAction.event_update, AuditLog.resource == event_id
            )
        )
        assert len(list(audited)) == 2  # the edit above and the cancellation, once each

    # The same email again, whose UID the next visit carries, must not cancel that one too.
    proposal, resp = await _file_cancellation(client, ctx, visits[1]["id"])
    assert proposal["match_event_id"] is None
    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"] == OTHER_VISIT
    after = sorted(await _events(client, ctx), key=lambda e: e["scheduled_for"])
    assert [e["status"] for e in after] == ["cancelled", "scheduled"]


async def _series_cancelled_by_email(client, monkeypatch, email: str, days: int, raw=None):
    """A visit every four weeks, ``days`` from today, one rebooked by itself two days later, and
    the email that cancels them all."""
    raw = raw or ics_cancel(
        sender=SENDER, uid=UID, dtstart="20250108T093000", extra=("RRULE:FREQ=WEEKLY;INTERVAL=4",)
    )
    ctx, msg = await _ready(client, monkeypatch, email, raw)
    day = datetime.datetime.now(datetime.UTC).date() + datetime.timedelta(days=days)
    ids = []
    for offset, repeats in ((0, {"recurrence_interval": 4, "recurrence_unit": "week"}), (2, {})):
        created = await client.post(
            f"/families/{ctx.unit_id}/events",
            json={
                "member_id": ctx.self_id,
                "scheduled_for": str(day + datetime.timedelta(days=offset)),
                "title": "Asthma review",
                **repeats,
            },
            headers=auth(ctx.token),
        )
        ids.append(created.json()["id"])
    async with _db.SessionLocal() as session:
        await session.execute(
            update(CalendarEvent).values(external_uid_hash=hashlib.sha256(UID.encode()).hexdigest())
        )
        await session.commit()
    proposal = (await _detail(client, ctx, msg))["proposals"][-1]
    assert (proposal["kind"], proposal["date"]) == ("cancel_series", str(day))
    assert proposal["match_event_id"] == ids[0]
    return ctx, msg, {"proposal_id": proposal["proposal_id"], "event_id": ids[0]}


async def _visits() -> list[tuple[str, bool]]:
    async with _db.SessionLocal() as session:
        rows = await session.scalars(select(CalendarEvent).order_by(CalendarEvent.scheduled_for))
        return [(row.status.value, row.recurrence_interval is not None) for row in rows]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("days", "action", "visits"),
    [
        (14, "cancel_series", [("cancelled", True), ("cancelled", False)]),
        (14, "cancel", [("cancelled", True), ("scheduled", False), ("scheduled", True)]),
        # Nobody marked the last visit, which may have taken place: it only stops repeating.
        (-1, "cancel_series", [("scheduled", False), ("cancelled", False)]),
    ],
)
async def test_a_cancelled_series_ends_unless_only_its_visit_is_chosen(
    client, monkeypatch, days, action, visits
):
    ctx, msg, chosen = await _series_cancelled_by_email(
        client, monkeypatch, f"file-end-{action.replace('_', '-')}{days}@example.com", days
    )
    resp = await _file(client, ctx, msg, appointments=[{**chosen, "action": action}])
    assert resp.status_code == 200, resp.text
    assert await _visits() == visits


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("days", "moved_from", "action", "visits"),
    [
        (20, 5, "add", [("cancelled", True), ("cancelled", False), ("scheduled", False)]),
        # The visit two days after the series is right already, or its move is not wanted.
        (16, 5, "skip", [("cancelled", True), ("scheduled", False)]),
        (20, 16, "skip", [("cancelled", True), ("scheduled", False)]),
    ],
)
async def test_a_visit_the_email_keeps_stays(client, monkeypatch, days, moved_from, action, visits):
    now = datetime.datetime.now(datetime.UTC)
    kept = now + datetime.timedelta(days=days)
    named = now + datetime.timedelta(days=moved_from)
    raw = ics_request(
        sender=SENDER,
        uid=UID,
        dtstart=f"{kept:%Y%m%d}T093000",
        extra=(
            f"RECURRENCE-ID;TZID=Europe/London:{named:%Y%m%d}T093000",
            "END:VEVENT",
            "BEGIN:VEVENT",
            f"UID:{UID}",
            "DTSTART;TZID=Europe/London:20250108T093000",
            "RRULE:FREQ=WEEKLY;INTERVAL=4",
            "STATUS:CANCELLED",
        ),
    )
    ctx, msg, chosen = await _series_cancelled_by_email(
        client, monkeypatch, f"file-kept-{action}{days}@example.com", 14, raw
    )
    first = (await _detail(client, ctx, msg))["proposals"][0]
    added = {"proposal_id": first["proposal_id"]}
    resp = await _file(
        client,
        ctx,
        msg,
        appointments=[{**added, "action": action}, {**chosen, "action": "cancel_series"}],
    )
    assert resp.status_code == 200, resp.text
    assert await _visits() == visits


@pytest.mark.asyncio
async def test_a_visit_marked_meanwhile_is_not_cancelled(client, monkeypatch):
    ctx, msg, chosen = await _series_cancelled_by_email(
        client, monkeypatch, "file-marked@example.com", 14
    )
    async with _db.SessionLocal() as session:
        event = await session.get(CalendarEvent, uuid.UUID(chosen["event_id"]))
        event.status = EventStatus.completed
        await session.commit()
    resp = await _file(client, ctx, msg, appointments=[{**chosen, "action": "cancel_series"}])
    assert (resp.status_code, resp.json()["detail"]) == (409, ALREADY_MARKED)
    assert await _visits() == [("completed", True), ("scheduled", False)]


@pytest.mark.asyncio
async def test_each_visit_of_a_series_typed_in_by_hand_can_be_cancelled_by_email(
    client, monkeypatch
):
    ctx, _ = await _ready(
        client, monkeypatch, "file-by-hand@example.com", ics_cancel(sender=SENDER, uid=UID)
    )
    created = await client.post(
        f"/families/{ctx.unit_id}/events",
        json={
            "member_id": ctx.self_id,
            "scheduled_for": "2026-10-14",
            "title": "Asthma review",
            "recurrence_interval": 1,
            "recurrence_unit": "week",
        },
        headers=auth(ctx.token),
    )
    assert created.status_code == 201, created.text
    for day in ("2026-10-14", "2026-10-21"):
        if day != "2026-10-14":
            raw = ics_cancel(sender=SENDER, uid=UID, dtstart="20261021T093000")
            await deliver(raw, ctx.address)
            await drain()
        msg = (await items(ctx.user_id))[-1]
        [proposal] = (await _detail(client, ctx, msg))["proposals"]
        [visit] = [e for e in await _events(client, ctx) if e["scheduled_for"] == day]
        assert proposal["match_event_id"] == visit["id"]
        action = {"proposal_id": proposal["proposal_id"], "action": "cancel"}
        resp = await _file(client, ctx, msg, appointments=[{**action, "event_id": visit["id"]}])
        assert resp.status_code == 200, resp.text
    visits = sorted(await _events(client, ctx), key=lambda e: e["scheduled_for"])
    assert [(e["scheduled_for"], e["status"]) for e in visits] == [
        ("2026-10-14", "cancelled"),
        ("2026-10-21", "cancelled"),
        ("2026-10-28", "scheduled"),
    ]
    hashes = {e["external_uid_hash"] for e in visits}
    assert len(hashes) == 1

    # A cancellation sent under another UID leaves the series its own.
    raw = ics_cancel(sender=SENDER, uid="one-off@x", dtstart="20261028T093000")
    await deliver(raw, ctx.address)
    await drain()
    msg = (await items(ctx.user_id))[-1]
    [proposal] = (await _detail(client, ctx, msg))["proposals"]
    action = {"proposal_id": proposal["proposal_id"], "action": "cancel"}
    resp = await _file(client, ctx, msg, appointments=[{**action, "event_id": visits[2]["id"]}])
    assert resp.status_code == 200, resp.text
    assert {e["external_uid_hash"] for e in await _events(client, ctx)} == hashes


@pytest.mark.asyncio
async def test_update_moves_the_chosen_event_and_inherits_proposal_title(client, monkeypatch):
    ctx, msg = await _ready(
        client, monkeypatch, "file-update@example.com", ics_request(sender=SENDER, uid="other@x")
    )
    created = await client.post(
        f"/families/{ctx.unit_id}/events",
        json={"member_id": ctx.self_id, "scheduled_for": "2026-10-01", "title": "Review"},
        headers=auth(ctx.token),
    )
    assert created.status_code == 201, created.text
    target = created.json()["id"]
    pid = (await _detail(client, ctx, msg))["proposals"][0]["proposal_id"]
    resp = await _file(
        client,
        ctx,
        msg,
        appointments=[{"proposal_id": pid, "action": "update", "event_id": target}],
    )
    assert resp.status_code == 200, resp.text
    [event] = [e for e in await _events(client, ctx) if e["id"] == target]
    assert (event["scheduled_for"], event["scheduled_time"]) == ("2026-10-14", "09:30")
    assert event["title"] == "Asthma review"
    assert event["location"] == "Clinic B"


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["update", "cancel"])
async def test_a_non_private_filing_cannot_change_a_private_event(client, monkeypatch, action):
    """A filed email is not private, so it may not decrypt a private event or link its file
    to one; the filing is refused whole."""
    ctx, msg = await _ready(
        client, monkeypatch, f"file-private-{action}@example.com", ics_request(sender=SENDER)
    )
    created = await client.post(
        f"/families/{ctx.unit_id}/events",
        json={"member_id": ctx.self_id, "scheduled_for": "2026-10-01", "title": "Review"},
        headers=auth(ctx.token),
    )
    assert created.status_code == 201, created.text
    target = created.json()["id"]
    async with _db.SessionLocal() as session:
        event = await session.get(CalendarEvent, uuid.UUID(target))
        event.exclude_from_processing = True
        await session.commit()
    pid = (await _detail(client, ctx, msg))["proposals"][0]["proposal_id"]
    resp = await _file(
        client,
        ctx,
        msg,
        appointments=[{"proposal_id": pid, "action": action, "event_id": target}],
    )
    assert resp.status_code == 422, resp.text
    assert resp.json()["detail"] == "A private appointment can't be changed from the Inbox."
    assert (await only_item(ctx.user_id)).status == InboundStatus.ready
    async with _db.SessionLocal() as session:
        event = await session.get(CalendarEvent, uuid.UUID(target))
        docs = (await session.execute(select(Document))).scalars().all()
    assert event.status == EventStatus.scheduled
    assert docs == []


async def _course_or_reminder(client, ctx, kind: str) -> str:
    """The event of an armed treatment course, a medication or a repeating reading."""
    from tests.test_schedule import _enable_treatments_for_family, _supplement_reminder
    from tests.test_treatment import _make

    if kind == "medication":
        return (await _supplement_reminder(client, ctx.token, ctx.unit_id, ctx.self_id))[1]
    if kind == "treatment":
        await _enable_treatments_for_family(ctx.unit_id)
        cycle = await _make(client, ctx.token, ctx.unit_id, ctx.self_id)
        r = await client.post(
            f"/families/{ctx.unit_id}/treatment-cycles/{cycle['id']}/reminders",
            headers=auth(ctx.token),
        )
        assert r.status_code == 201, r.text
        return r.json()["reminders_event_id"]
    r = await client.post(
        f"/families/{ctx.unit_id}/events",
        json={
            "member_id": ctx.self_id,
            "event_type": "measurement",
            "metric_type": "weight",
            "title": "Weigh in",
            "scheduled_for": "2026-10-01",
            "recurrence_interval": 1,
            "recurrence_unit": "week",
        },
        headers=auth(ctx.token),
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["update", "cancel"])
@pytest.mark.parametrize(
    ("kind", "detail"),
    [
        ("treatment", "Change this treatment day in Treatment cycles, not from the Inbox."),
        (
            "medication",
            "This is a repeating reminder. Change it in the calendar, not from the Inbox.",
        ),
        (
            "reading",
            "This is a repeating reminder. Change it in the calendar, not from the Inbox.",
        ),
    ],
)
async def test_filing_cannot_change_a_treatment_day_or_a_repeating_reminder(
    client, monkeypatch, kind, detail, action
):
    """One row stands for the whole course or reminder, so an email about a single
    appointment may not move or cancel it. The filing is refused whole."""
    ctx, msg = await _ready(
        client, monkeypatch, f"file-{kind}-{action}@example.com", ics_request(sender=SENDER)
    )
    target = await _course_or_reminder(client, ctx, kind)

    async def stored():
        async with _db.SessionLocal() as session:
            event = await session.get(CalendarEvent, uuid.UUID(target))
            docs = (await session.execute(select(Document))).scalars().all()
            return event.scheduled_for, event.scheduled_time, event.status, len(docs)

    before = await stored()
    pid = (await _detail(client, ctx, msg))["proposals"][0]["proposal_id"]
    resp = await _file(
        client,
        ctx,
        msg,
        appointments=[{"proposal_id": pid, "action": action, "event_id": target}],
    )
    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"] == detail
    assert await stored() == before
    assert before[3] == 0
    assert (await only_item(ctx.user_id)).status == InboundStatus.ready


@pytest.mark.asyncio
async def test_updating_an_event_that_is_gone_is_409_and_files_nothing(client, monkeypatch):
    ctx, msg = await _ready(
        client, monkeypatch, "file-gone@example.com", ics_request(sender=SENDER, uid=UID)
    )
    pid = (await _detail(client, ctx, msg))["proposals"][0]["proposal_id"]
    resp = await _file(
        client,
        ctx,
        msg,
        appointments=[{"proposal_id": pid, "action": "update", "event_id": str(uuid.uuid4())}],
    )
    assert resp.status_code == 409
    assert (await only_item(ctx.user_id)).status == InboundStatus.ready
    async with _db.SessionLocal() as session:
        docs = (await session.execute(select(Document))).scalars().all()
    assert docs == []  # the whole filing rolled back


@pytest.mark.asyncio
async def test_over_quota_keeps_the_item_ready(client, monkeypatch):
    ctx, msg = await _ready(client, monkeypatch, "file-quota@example.com")
    async with _db.SessionLocal() as session:
        family = await session.get(Family, uuid.UUID(ctx.unit_id))
        family.storage_quota_bytes = 1
        await session.commit()
    resp = await _file(client, ctx, msg)
    assert resp.status_code == 413
    assert (await only_item(ctx.user_id)).status == InboundStatus.ready


@pytest.mark.asyncio
async def test_a_password_part_is_unlocked_with_its_password(client, monkeypatch):
    ctx, msg = await _ready(
        client, monkeypatch, "file-pw@example.com", password_pdf_forward(sender=SENDER)
    )
    part = next(
        p for p in (await _detail(client, ctx, msg))["parts"] if p["filename"] == "locked.pdf"
    )
    assert part["password_needed"] is True
    wrong = await _file(
        client, ctx, msg, parts=[{"part_id": part["part_id"], "include": True, "password": "nope"}]
    )
    assert (wrong.status_code, wrong.json()["detail"]) == (422, "password_incorrect")
    assert (await only_item(ctx.user_id)).status == InboundStatus.ready
    ok = await _file(
        client,
        ctx,
        msg,
        parts=[{"part_id": part["part_id"], "include": True, "password": "secret"}],
    )
    assert ok.status_code == 200, ok.text
    pdf_id = ok.json()["document_ids"][1]
    content = await client.get(
        f"/families/{ctx.unit_id}/documents/{pdf_id}/content", headers=auth(ctx.token)
    )
    assert content.content.startswith(b"%PDF")
    assert detect_protected_kind(content.content) is None


@pytest.mark.asyncio
async def test_event_links_survive_the_portable_archive_round_trip(client, monkeypatch):
    ctx, msg = await _ready(
        client,
        monkeypatch,
        "file-archive@example.com",
        ics_request(sender=SENDER, uid=UID, tzid="America/New_York"),
    )
    pid = (await _detail(client, ctx, msg))["proposals"][0]["proposal_id"]
    filed = (
        await _file(client, ctx, msg, appointments=[{"proposal_id": pid, "action": "add"}])
    ).json()
    [original] = [e for e in await _events(client, ctx) if e["id"] == filed["event_ids"][0]]

    archive = (
        await client.get(
            f"/families/{ctx.unit_id}/archive",
            headers=await proof_headers(client, auth(ctx.token), ctx.unit_id),
        )
    ).content
    token2, unit2, _self2, _uid2 = await register(client, "file-archive-dst@example.com")
    imp = await client.post(
        f"/families/{unit2}/archive/import",
        files={"file": ("archive.zip", archive, "application/zip")},
        headers=auth(token2),
    )
    assert imp.status_code == 200, imp.text
    events = (
        await client.get(
            f"/families/{unit2}/events?start=2026-01-01&end=2027-12-31", headers=auth(token2)
        )
    ).json()
    [copy] = [e for e in events if e["title"] == "Asthma review"]
    assert copy["external_uid_hash"] == original["external_uid_hash"]
    assert copy["document_id"] is not None and copy["document_id"] != original["document_id"]
    async with _db.SessionLocal() as session:
        [doc] = await _documents([copy["document_id"]])
        copied_event = await session.get(CalendarEvent, uuid.UUID(copy["id"]))
        original_event = await session.get(CalendarEvent, uuid.UUID(original["id"]))
        assert copied_event.timezone == original_event.timezone == "America/New_York"
    assert str(doc.family_id) == unit2
    assert doc.filename.startswith("email-")


@pytest.mark.asyncio
async def test_oversized_parts_validation_never_echoes_password(client, monkeypatch):
    from app.services.inbound_mail.constants import MAX_ATTACHMENTS

    ctx, msg = await _ready(client, monkeypatch, "file-validation@example.com")
    secret = "filing-validation-secret"
    resp = await _file(
        client,
        ctx,
        msg,
        parts=[{"part_id": "1", "password": secret}] * (MAX_ATTACHMENTS + 1),
    )
    assert resp.status_code == 422
    assert secret not in resp.text
    assert all("input" not in error for error in resp.json()["detail"])


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["add", "update"])
async def test_collected_appointment_explicit_null_clears_time_and_location(
    client, monkeypatch, action
):
    ctx, msg = await _ready(
        client, monkeypatch, f"file-clear-{action}@example.com", ics_request(sender=SENDER, uid=UID)
    )
    proposal = (await _detail(client, ctx, msg))["proposals"][0]
    assert proposal["time"] and proposal["location"]
    choice = {
        "proposal_id": proposal["proposal_id"],
        "action": action,
        "time": None,
        "location": None,
        "title": "  ",
    }
    if action == "update":
        created = await client.post(
            f"/families/{ctx.unit_id}/events",
            json={
                "member_id": ctx.self_id,
                "scheduled_for": "2026-10-01",
                "title": "Old",
                "scheduled_time": "12:00",
                "location": "Old location",
            },
            headers=auth(ctx.token),
        )
        assert created.status_code == 201
        choice["event_id"] = created.json()["id"]
    resp = await _file(client, ctx, msg, appointments=[choice])
    assert resp.status_code == 200
    [event] = [e for e in await _events(client, ctx) if e["id"] in resp.json()["event_ids"]]
    assert event["scheduled_time"] is None
    assert event["location"] is None
    assert event["title"] == proposal["title"]


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["update", "cancel"])
@pytest.mark.parametrize("scope", ["member", "family"])
async def test_event_target_must_belong_to_selected_person_and_family(
    client, monkeypatch, action, scope
):
    from tests.inbound_mail_helpers import add_person

    ctx, msg = await _ready(
        client,
        monkeypatch,
        f"file-target-{action}-{scope}@example.com",
        ics_request(sender=SENDER, uid=UID),
    )
    target_token, target_family = ctx.token, ctx.unit_id
    if scope == "family":
        target_token, target_family, member_id, _ = await register(
            client, f"file-target-other-{action}@example.com"
        )
    else:
        member_id = await add_person(client, ctx.token, ctx.unit_id, "Other person")
    created = await client.post(
        f"/families/{target_family}/events",
        json={"member_id": member_id, "scheduled_for": "2026-10-01", "title": "Keep"},
        headers=auth(target_token),
    )
    assert created.status_code == 201
    proposal = (await _detail(client, ctx, msg))["proposals"][0]
    before = await payload_of(msg.id)
    resp = await _file(
        client,
        ctx,
        msg,
        appointments=[
            {
                "proposal_id": proposal["proposal_id"],
                "action": action,
                "event_id": created.json()["id"],
            }
        ],
    )
    assert (resp.status_code, resp.json()["detail"]) == (409, "That event no longer exists")
    assert (await only_item(ctx.user_id)).status == InboundStatus.ready
    assert await payload_of(msg.id) == before
    async with _db.SessionLocal() as session:
        assert (await session.execute(select(Document))).scalars().all() == []
        assert (await session.execute(select(DocumentCollection))).scalars().all() == []
        event = await session.get(CalendarEvent, uuid.UUID(created.json()["id"]))
        assert event.status == EventStatus.scheduled
        assert event.scheduled_for == datetime.date(2026, 10, 1)


@pytest.mark.asyncio
async def test_filing_scans_before_mutation_and_audits_malware_with_opaque_name(
    client, monkeypatch
):
    from app.models.audit import AuditAction, AuditLog
    from app.services.inbound_mail import filing
    from app.services.malware import MalwareFound

    ctx, msg = await _ready(client, monkeypatch, "file-malware@example.com")

    class InfectedScanner:
        async def scan(self, data, filename):
            assert "results" not in filename
            assert filename.endswith(".txt")
            raise MalwareFound(filename, "test-signature")

    monkeypatch.setattr(filing, "get_email_in_scanner", InfectedScanner)
    resp = await _file(client, ctx, msg, keep_email=False)
    assert (resp.status_code, resp.json()["detail"]) == (422, "malware_detected")
    assert "test-signature" not in resp.text
    assert (await only_item(ctx.user_id)).status == InboundStatus.ready
    async with _db.SessionLocal() as session:
        [audit] = (
            (
                await session.execute(
                    select(AuditLog).where(AuditLog.action == AuditAction.document_malware_blocked)
                )
            )
            .scalars()
            .all()
        )
        assert audit.actor_id == str(ctx.user_id)
        assert "results" not in audit.resource
        assert (await session.execute(select(Document))).scalars().all() == []
        assert (await session.execute(select(DocumentCollection))).scalars().all() == []


@pytest.mark.asyncio
async def test_filing_scanner_outage_leaves_item_ready(client, monkeypatch):
    from app.services.inbound_mail import filing
    from app.services.malware import ScannerUnavailable

    ctx, msg = await _ready(client, monkeypatch, "file-scanner@example.com")

    class UnavailableScanner:
        async def scan(self, data, filename):
            raise ScannerUnavailable("unavailable")

    monkeypatch.setattr(filing, "get_email_in_scanner", UnavailableScanner)
    resp = await _file(client, ctx, msg)
    assert (resp.status_code, resp.json()["detail"]) == (503, "malware_scanner_unavailable")
    assert (await only_item(ctx.user_id)).status == InboundStatus.ready


@pytest.mark.asyncio
async def test_opaque_eml_fallback_can_be_filed(client, monkeypatch):
    from tests.inbound_mail_fixtures import deeply_nested

    ctx, msg = await _ready(
        client, monkeypatch, "file-opaque@example.com", deeply_nested(sender=SENDER, depth=5)
    )
    parts = (await _detail(client, ctx, msg))["parts"]
    assert any(p["content_type"] == "message/rfc822" and p["size"] > 0 for p in parts)
    resp = await _file(client, ctx, msg, keep_email=False, private=True)
    assert resp.status_code == 200
    docs = await _documents(resp.json()["document_ids"])
    assert any(d.content_type == "message/rfc822" and d.size_bytes > 0 for d in docs)


@pytest.mark.asyncio
async def test_filing_external_raw_blob_is_deleted_only_after_commit(client, monkeypatch, tmp_path):
    from app.models.inbound_mail import InboundMessage
    from app.services import blob_mutation
    from app.services.blobstore import BlobNotFound, FsBlobStore
    from app.services.inbound_mail import storage

    store = FsBlobStore(str(tmp_path))
    monkeypatch.setattr(storage, "get_blob_store", lambda: store)
    monkeypatch.setattr(storage, "blob_store_for", lambda backend: store)
    monkeypatch.setattr(blob_mutation, "blob_store_for", lambda backend: store)
    ctx, msg = await _ready(client, monkeypatch, "file-blob@example.com")
    ref = msg.raw_storage_ref
    assert await store.get(ref)
    delete = store.delete

    async def checked_delete(old_ref):
        async with _db.SessionLocal() as session:
            row = await session.get(InboundMessage, msg.id)
            assert row.status == InboundStatus.filed and row.raw_storage_ref is None
        await delete(old_ref)

    monkeypatch.setattr(store, "delete", checked_delete)
    assert (await _file(client, ctx, msg, private=True)).status_code == 200
    assert await store.get(ref)  # queued, not deleted in the request
    await blob_mutation.run_due_blob_deletes()
    with pytest.raises(BlobNotFound):
        await store.get(ref)


@pytest.mark.asyncio
async def test_failed_filing_commit_keeps_raw_blob_and_rolls_back_every_write(
    client, monkeypatch, tmp_path
):
    from app.db import get_session
    from app.main import app
    from app.models.inbound_mail import InboundMessage
    from app.services.blobstore import FsBlobStore
    from app.services.inbound_mail import storage

    store = FsBlobStore(str(tmp_path))
    monkeypatch.setattr(storage, "get_blob_store", lambda: store)
    monkeypatch.setattr(storage, "blob_store_for", lambda backend: store)
    ctx, msg = await _ready(
        client, monkeypatch, "file-rollback@example.com", ics_request(sender=SENDER, uid=UID)
    )
    proposal = (await _detail(client, ctx, msg))["proposals"][0]
    msg = await only_item(ctx.user_id)  # opening it re-sealed the delivered copy
    ciphertext = await store.get(msg.raw_storage_ref)
    before = await payload_of(msg.id)

    async def fail_session():
        async with _db.SessionLocal() as session:
            commit = session.commit
            commits = 0

            async def failed_commit():
                nonlocal commits
                commits += 1
                if commits == 1:
                    await commit()  # Filing's locked read phase releases locks before preparation.
                    return
                raise RuntimeError("commit failed")

            monkeypatch.setattr(session, "commit", failed_commit)
            yield session

    app.dependency_overrides[get_session] = fail_session
    failed = await _file(
        client,
        ctx,
        msg,
        appointments=[{"proposal_id": proposal["proposal_id"], "action": "add"}],
    )
    assert failed.status_code == 500
    assert failed.json() == {"detail": "Internal Server Error"}
    assert await store.get(msg.raw_storage_ref) == ciphertext
    assert await payload_of(msg.id) == before
    async with _db.SessionLocal() as session:
        row = await session.get(InboundMessage, msg.id)
        assert row.status == InboundStatus.ready
        assert row.raw_storage_ref == msg.raw_storage_ref
        assert await storage.decrypt_raw(session, row, reason="test rollback")
        for model in (Document, DocumentCollection, CalendarEvent):
            assert (await session.execute(select(model))).scalars().all() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("private", [False, True])
async def test_durable_parse_dispatch_is_before_commit_and_never_private(
    client, monkeypatch, private
):
    from app.deps import get_dispatcher
    from app.main import app
    from app.models.ai_job import AiJob
    from app.models.inbound_mail import InboundMessage
    from app.services.inbound_mail import filing
    from app.tasks import ArqDispatcher, dispatch_document_parse
    from tests.test_inbound_foundation import FakeRedis

    ctx, msg = await _ready(client, monkeypatch, f"file-dispatch-{private}@example.com")
    dispatched = []

    async def observed_dispatch(dispatcher, session, document):
        assert document.family_id in session.info.get("family_crypto_locks", {})
        row = await session.get(InboundMessage, msg.id)
        assert row.status == InboundStatus.ready
        await dispatch_document_parse(dispatcher, session, document)
        assert session.info.get("crypto_followups")
        dispatched.append(str(document.id))

    monkeypatch.setattr(filing, "dispatch_document_parse", observed_dispatch)
    app.dependency_overrides[get_dispatcher] = lambda: ArqDispatcher(FakeRedis())
    resp = await _file(client, ctx, msg, private=private)
    assert resp.status_code == 200
    assert set(dispatched) == (set() if private else set(resp.json()["document_ids"]))
    async with _db.SessionLocal() as session:
        jobs = (
            (await session.execute(select(AiJob).where(AiJob.kind == "parse_document")))
            .scalars()
            .all()
        )
        assert len(jobs) == (0 if private else len(resp.json()["document_ids"]))
        assert {j.payload["document_id"] for j in jobs} == (
            set() if private else set(resp.json()["document_ids"])
        )
        row = await session.get(InboundMessage, msg.id)
        assert row.status == InboundStatus.filed


@pytest.mark.asyncio
@pytest.mark.parametrize("authority_change", ["viewer", "session_revoked"])
async def test_filing_revalidates_authority_after_unlocked_preparation(
    client, monkeypatch, authority_change
):
    from app.models.family import Membership, Role
    from app.models.inbound_mail import InboundMessage
    from app.models.user import User
    from app.services.inbound_mail import filing

    ctx, msg = await _ready(client, monkeypatch, f"file-authority-{authority_change}@example.com")
    await _detail(client, ctx, msg)  # the first reading re-seals the delivered copy
    before = await payload_of(msg.id)
    original_split = filing.split_isolated

    async def revoke_then_split(*args, **kwargs):
        async with _db.SessionLocal() as session:
            if authority_change == "viewer":
                membership = await session.scalar(
                    select(Membership).where(
                        Membership.family_id == uuid.UUID(ctx.unit_id),
                        Membership.user_id == ctx.user_id,
                    )
                )
                membership.role = Role.viewer
            else:
                user = await session.get(User, ctx.user_id)
                user.token_version += 1
            await session.commit()
        return await original_split(*args, **kwargs)

    monkeypatch.setattr(filing, "split_isolated", revoke_then_split)
    response = await _file(client, ctx, msg)
    assert response.status_code == (403 if authority_change == "viewer" else 401), response.text
    assert await payload_of(msg.id) == before
    async with _db.SessionLocal() as session:
        assert (await session.get(InboundMessage, msg.id)).status == InboundStatus.ready
        for model in (Document, DocumentCollection, CalendarEvent):
            assert (await session.scalars(select(model))).all() == []


@pytest.mark.asyncio
async def test_filing_rescans_unpacked_zip_and_password_decrypted_bytes(client, monkeypatch):
    import io
    import zipfile
    from email.message import EmailMessage

    from app.services.inbound_mail import filing

    raw = EmailMessage()
    raw["From"] = SENDER
    raw["Message-ID"] = "<zip-filing@example.com>"
    raw.set_content("Files")
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("test-member.txt", "zip-member-content")
    raw.add_attachment(
        out.getvalue(), maintype="application", subtype="zip", filename="test-bundle.zip"
    )
    ctx, msg = await _ready(client, monkeypatch, "file-zip@example.com", raw.as_bytes())
    scanned = []

    class RecordingScanner:
        async def scan(self, data, filename):
            assert "test-member" not in filename and "test-bundle" not in filename
            scanned.append(data)

    monkeypatch.setattr(filing, "get_email_in_scanner", RecordingScanner)
    resp = await _file(client, ctx, msg, keep_email=False, private=True)
    assert resp.status_code == 200
    [doc] = await _documents(resp.json()["document_ids"])
    assert doc.filename == "test-member.txt"
    assert scanned == [out.getvalue(), b"zip-member-content"]  # outer ZIP before unpacking

    await deliver(password_pdf_forward(sender=SENDER), ctx.address)
    await drain()
    second = (await items(ctx.user_id))[-1]
    part = next(p for p in (await _detail(client, ctx, second))["parts"] if p["password_needed"])
    scanned.clear()
    resp = await _file(
        client,
        ctx,
        second,
        keep_email=False,
        private=True,
        parts=[{"part_id": part["part_id"], "password": "secret"}],
    )
    assert resp.status_code == 200
    [plaintext] = scanned
    assert plaintext.startswith(b"%PDF") and detect_protected_kind(plaintext) is None


@pytest.mark.asyncio
async def test_filing_only_an_appointment_creates_no_collection(client, monkeypatch):
    ctx, msg = await _ready(
        client, monkeypatch, "file-only-event@example.com", ics_request(sender=SENDER, uid=UID)
    )
    proposal = (await _detail(client, ctx, msg))["proposals"][0]
    resp = await _file(
        client,
        ctx,
        msg,
        keep_email=False,
        appointments=[{"proposal_id": proposal["proposal_id"], "action": "add"}],
    )
    assert resp.status_code == 200
    assert resp.json()["collection_id"] is None
    assert resp.json()["document_ids"] == []
    [event] = await _events(client, ctx)
    assert event["document_id"] is None and event["external_uid_hash"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "subject", ["#private", "x " * 600 + "#private"], ids=["early", "late-folded"]
)
async def test_item_privacy_cannot_be_overridden_by_request(client, monkeypatch, subject):
    from app.deps import get_dispatcher
    from app.main import app

    ctx, msg = await _ready(
        client,
        monkeypatch,
        "file-tag-private@example.com",
        forward_with_text_attachment(sender=SENDER, subject=subject, text=LAB_TEXT),
    )
    assert msg.is_private

    class NoParsing:
        async def parse_document(self, session, document):
            pytest.fail("private item dispatched for parsing")

    app.dependency_overrides[get_dispatcher] = NoParsing
    resp = await _file(client, ctx, msg, private=False)
    assert resp.status_code == 200
    for doc in await _documents(resp.json()["document_ids"]):
        assert doc.exclude_from_processing and doc.parse_status == ParseStatus.pending


@pytest.mark.asyncio
async def test_private_ics_survives_filing_and_raw_purge(client, monkeypatch):
    from email import policy
    from email.parser import BytesParser

    message = BytesParser(policy=policy.default).parsebytes(ics_request(sender=SENDER, uid=UID))
    message.replace_header("Subject", "#private")
    original = next(
        p.get_payload(decode=True)
        for p in message.walk()
        if p.get_content_type() == "text/calendar"
    )
    ctx, msg = await _ready(client, monkeypatch, "private-calendar@example.com", message.as_bytes())
    detail = await _detail(client, ctx, msg)
    assert detail["proposals"] == []
    [part] = detail["parts"]
    assert part["kind"] == "ics"
    resp = await _file(client, ctx, msg, parts=[{"part_id": part["part_id"]}], private=False)
    assert resp.status_code == 200
    docs = await _documents(resp.json()["document_ids"])
    assert len(docs) == 2
    assert all(d.exclude_from_processing and d.parse_status == ParseStatus.pending for d in docs)
    calendar = next(d for d in docs if d.filename.endswith(".ics"))
    assert await payload_of(msg.id) == (None, None)
    content = await client.get(
        f"/families/{ctx.unit_id}/documents/{calendar.id}/content", headers=auth(ctx.token)
    )
    assert content.status_code == 200 and content.content == original
    assert await _events(client, ctx) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "unfinished",
    [
        '<style>Report </style note="',
        '<script>Report </script note="',
        "<!-- unfinished ",
        '<div note="',
    ],
    ids=["style-closer", "script-closer", "comment", "start-tag"],
)
async def test_malformed_html_clinical_text_survives_filing_and_raw_purge(
    client, monkeypatch, unfinished
):
    from email import policy
    from email.parser import BytesParser

    message = BytesParser(policy=policy.default).parsebytes(
        b"From: maya@mail.example\r\nSubject: Synthetic results\r\nContent-Type: text/html; charset=utf-8\r\n\r\n"
        + ("<p>Please file.</p>" + unfinished + "<p>Haemoglobin 135 g/L</p>").encode()
    )
    ctx, msg = await _ready(
        client, monkeypatch, "html-preservation@example.com", message.as_bytes()
    )
    resp = await _file(client, ctx, msg)
    assert resp.status_code == 200
    [doc] = await _documents(resp.json()["document_ids"])
    assert await payload_of(msg.id) == (None, None)
    content = await client.get(
        f"/families/{ctx.unit_id}/documents/{doc.id}/content", headers=auth(ctx.token)
    )
    assert content.status_code == 200
    filed = BytesParser(policy=policy.default).parsebytes(content.content)
    assert "Haemoglobin 135 g/L" in filed.get_content()


@pytest.mark.asyncio
async def test_another_login_cannot_file_owned_mail(client, monkeypatch, *, mail):
    from tests.inbound_mail_helpers import add_co_member

    ctx, msg = await _ready(client, monkeypatch, "file-owner@example.com")
    other = await add_co_member(
        client, ctx.token, ctx.unit_id, "file-coowner@example.com", "admin", mail=mail
    )
    resp = await client.post(
        f"/families/{ctx.unit_id}/inbox/{msg.id}/file",
        json={"member_id": ctx.self_id},
        headers=auth(other),
    )
    assert resp.status_code == 404
    assert (await only_item(ctx.user_id)).status == InboundStatus.ready


@pytest.mark.asyncio
async def test_incorrect_event_target_writes_no_external_document_blobs(client, monkeypatch):
    from app.services import documents
    from app.services.blobstore import BlobStore

    ctx, msg = await _ready(
        client, monkeypatch, "file-target-no-blob@example.com", ics_request(sender=SENDER, uid=UID)
    )
    proposal = (await _detail(client, ctx, msg))["proposals"][0]

    class NoWrites(BlobStore):
        backend = "fs"

        async def put(self, ref, data):
            pytest.fail("document blob written before event target validation")

        async def get(self, ref):
            pytest.fail("unexpected blob read")

        async def iter_chunks(self, ref):
            pytest.fail("unexpected blob stream")
            yield b""

        async def delete(self, ref):
            pytest.fail("unexpected blob delete")

    monkeypatch.setattr(documents, "get_blob_store", NoWrites)
    resp = await _file(
        client,
        ctx,
        msg,
        appointments=[
            {
                "proposal_id": proposal["proposal_id"],
                "action": "cancel",
                "event_id": str(uuid.uuid4()),
            }
        ],
    )
    assert resp.status_code == 409


def _zip_bytes(entries, *, compression=0):
    import io
    import zipfile

    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression=compression) as archive:
        for name, data in entries:
            archive.writestr(name, data)
    return out.getvalue()


def _zip_forward(*archives):
    from email.message import EmailMessage

    msg = EmailMessage()
    msg["From"] = SENDER
    msg["Message-ID"] = f"<{uuid.uuid4()}@example.com>"
    msg.set_content("Files")
    for index, data in enumerate(archives):
        msg.add_attachment(
            data, maintype="application", subtype="zip", filename=f"bundle-{index}.zip"
        )
    return msg.as_bytes()


@pytest.mark.asyncio
@pytest.mark.parametrize("budget", ["bytes", "files"])
async def test_filing_zip_expansion_budget_is_shared_between_archives(client, monkeypatch, budget):
    import zipfile

    from app.config import get_settings

    entries = (
        [("part.txt", b"x" * 600_000)] if budget == "bytes" else [("a.txt", b"a"), ("b.txt", b"b")]
    )
    archive = _zip_bytes(entries, compression=zipfile.ZIP_DEFLATED)
    ctx, msg = await _ready(
        client, monkeypatch, f"file-budget-{budget}@example.com", _zip_forward(archive, archive)
    )
    monkeypatch.setattr(get_settings(), "max_unpacked_mb", 1)
    monkeypatch.setattr(get_settings(), "max_zip_files", 3)
    await _detail(client, ctx, msg)  # the first reading re-seals the delivered copy
    before = await payload_of(msg.id)
    resp = await _file(client, ctx, msg, private=True)
    assert resp.status_code == 413
    assert resp.json()["detail"]["code"] == "input_limit_exceeded"
    assert (await only_item(ctx.user_id)).status == InboundStatus.ready
    assert await payload_of(msg.id) == before
    async with _db.SessionLocal() as session:
        assert (await session.execute(select(Document))).scalars().all() == []
        assert (await session.execute(select(DocumentCollection))).scalars().all() == []


@pytest.mark.asyncio
async def test_filing_sanitizes_every_expanded_zip_member_name(client, monkeypatch):
    from app.services.inbound_mail.mime_split import safe_filename

    hostile = [r"C:\secret\results.txt", "test\r\nresult.txt", "\x01\x02\t ", "a" * 700 + ".txt"]
    archive = _zip_bytes([(name, b"test") for name in hostile])
    ctx, msg = await _ready(
        client, monkeypatch, "file-zip-names@example.com", _zip_forward(archive)
    )
    part = next(p for p in (await _detail(client, ctx, msg))["parts"] if p["kind"] == "attachment")
    resp = await _file(client, ctx, msg, private=True)
    assert resp.status_code == 200
    email_doc, *docs = await _documents(resp.json()["document_ids"])
    expected = [
        safe_filename(name, f"{part['part_id']}.{i}", doc.content_type)
        for i, (name, doc) in enumerate(zip(hostile, docs, strict=True), 1)
    ]
    assert [doc.filename for doc in docs] == expected
    assert all(doc.filename and len(doc.filename) <= 200 for doc in docs)
    assert all(not any(ord(c) < 32 or c in "/\\" for c in doc.filename) for doc in docs)
    content = await client.get(
        f"/families/{ctx.unit_id}/documents/{email_doc.id}/content", headers=auth(ctx.token)
    )
    assert all(name.encode() not in content.content for name in hostile)


@pytest.mark.asyncio
async def test_corrupt_zip_crc_is_controlled_400_and_writes_nothing(client, monkeypatch):
    data = b"unique-test-payload"
    archive = _zip_bytes([("private-test-name.txt", data)])
    archive = archive.replace(data, b"X" + data[1:], 1)
    ctx, msg = await _ready(client, monkeypatch, "file-zip-crc@example.com", _zip_forward(archive))
    await _detail(client, ctx, msg)  # the first reading re-seals the delivered copy
    before = await payload_of(msg.id)
    resp = await _file(client, ctx, msg, private=True)
    assert resp.status_code == 400
    assert resp.json()["detail"]["code"] == "invalid_archive"
    assert "private-test-name" not in resp.text and "unique-test-payload" not in resp.text
    assert (await only_item(ctx.user_id)).status == InboundStatus.ready
    assert await payload_of(msg.id) == before
    async with _db.SessionLocal() as session:
        assert (await session.execute(select(Document))).scalars().all() == []
        assert (await session.execute(select(DocumentCollection))).scalars().all() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("error_kind", ["zlib", "eof", "os", "value"])
async def test_zip_entry_read_failures_are_redacted_400(client, monkeypatch, error_kind):
    import zlib

    from app.services import zip_decode

    ctx, msg = await _ready(
        client,
        monkeypatch,
        f"file-zip-error-{error_kind}@example.com",
        _zip_forward(_zip_bytes([("test.txt", b"test")])),
    )
    errors = {"zlib": zlib.error, "eof": EOFError, "os": OSError, "value": ValueError}

    def broken_unpack(*args, **kwargs):
        raise errors[error_kind]("test-private-member-name")

    # Exercise real child error translation; the parent never opens a decoder.
    monkeypatch.setattr(zip_decode, "_decode", broken_unpack)
    resp = await _file(client, ctx, msg, private=True)
    assert resp.status_code == 400
    assert resp.json()["detail"]["code"] == "invalid_archive"
    assert "test-private-member-name" not in resp.text
    assert (await only_item(ctx.user_id)).status == InboundStatus.ready
    async with _db.SessionLocal() as session:
        assert (await session.execute(select(Document))).scalars().all() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["timeout", "crash", "invalid-output", "child-error"])
async def test_shared_parser_failure_logs_never_contain_display_filename(
    monkeypatch, caplog, failure
):
    import logging
    from uuid import UUID

    from app.services import parser_client
    from app.services.documents import parse_document_isolated
    from parser_runner.contract import ParserFailure
    from tests.parser_runner_helpers import ScriptedTransport

    transport = ScriptedTransport(error=failure in ("timeout", "crash"), result=b"malformed")
    remote = parser_client.ParserClient(
        "http://127.0.0.1", "t" * 32, transport=transport, allow_loopback=True
    )
    monkeypatch.setattr(parser_client, "get_parser_client", lambda: remote)
    with caplog.at_level(logging.INFO), pytest.raises(ParserFailure):
        await parse_document_isolated(
            "application/pdf", "test-patient-diagnosis.PDF", b"test", family_id=UUID(int=1)
        )
    assert "test-patient-diagnosis" not in caplog.text.lower()
    assert "test-private-stderr" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("suffix", [".md", ".log"])
async def test_shared_parser_preserves_suffix_based_text_routing(configured_parser_client, suffix):
    from uuid import UUID

    from app.services.documents import parse_document_isolated

    parsed = await parse_document_isolated(
        "application/octet-stream", f"test{suffix}", b"clinical test text", family_id=UUID(int=1)
    )
    assert "clinical test text" in parsed.text


@pytest.mark.asyncio
async def test_filing_same_date_update_rearms_like_house_patch(client, monkeypatch):
    ctx, msg = await _ready(
        client, monkeypatch, "file-rearm@example.com", ics_request(sender=SENDER, uid=UID)
    )
    created = await client.post(
        f"/families/{ctx.unit_id}/events",
        headers=auth(ctx.token),
        json={"member_id": ctx.self_id, "scheduled_for": "2026-10-14", "title": "Test"},
    )
    event_id = uuid.UUID(created.json()["id"])
    async with _db.SessionLocal() as session:
        event = await session.get(CalendarEvent, event_id)
        event.reminder_generated = True
        await session.commit()
    proposal = (await _detail(client, ctx, msg))["proposals"][0]
    resp = await _file(
        client,
        ctx,
        msg,
        keep_email=False,
        appointments=[
            {"proposal_id": proposal["proposal_id"], "action": "update", "event_id": str(event_id)}
        ],
    )
    assert resp.status_code == 200
    async with _db.SessionLocal() as session:
        event = await session.get(CalendarEvent, event_id)
        assert not event.reminder_generated


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["cancel", "update"])
async def test_filing_reminder_rows_mirror_house_patch(client, monkeypatch, action):
    """An update retires the old reminder; cancellation leaves expiry to the tick."""
    from app.models.schedule import Notification

    ctx, msg = await _ready(
        client,
        monkeypatch,
        f"file-reminder-{action}@example.com",
        ics_request(sender=SENDER, uid=UID),
    )
    ids = []
    for _ in range(2):
        created = await client.post(
            f"/families/{ctx.unit_id}/events",
            headers=auth(ctx.token),
            json={"member_id": ctx.self_id, "scheduled_for": "2026-10-01", "title": "Test"},
        )
        ids.append(uuid.UUID(created.json()["id"]))
    async with _db.SessionLocal() as session:
        for event_id in ids:
            event = await session.get(CalendarEvent, event_id)
            event.reminder_generated = True
            session.add(
                Notification(
                    family_id=uuid.UUID(ctx.unit_id),
                    member_id=uuid.UUID(ctx.self_id),
                    event_id=event_id,
                    kind="reminder",
                    due_on=event.scheduled_for,
                )
            )
        await session.commit()
    patch = (
        {"status": "cancelled"}
        if action == "cancel"
        else {"scheduled_for": "2026-10-14", "scheduled_time": "09:30"}
    )
    assert (
        await client.patch(
            f"/families/{ctx.unit_id}/events/{ids[0]}", headers=auth(ctx.token), json=patch
        )
    ).status_code == 200
    proposal = (await _detail(client, ctx, msg))["proposals"][0]
    resp = await _file(
        client,
        ctx,
        msg,
        keep_email=False,
        appointments=[
            {"proposal_id": proposal["proposal_id"], "action": action, "event_id": str(ids[1])}
        ],
    )
    assert resp.status_code == 200
    async with _db.SessionLocal() as session:
        events = [await session.get(CalendarEvent, event_id) for event_id in ids]
        assert events[0].status == events[1].status
        assert events[0].scheduled_for == events[1].scheduled_for
        assert events[0].reminder_generated == events[1].reminder_generated
        rows = (
            (await session.execute(select(Notification).where(Notification.event_id.in_(ids))))
            .scalars()
            .all()
        )
        assert {row.event_id for row in rows} == (set(ids) if action == "cancel" else set())
        if action == "cancel":
            assert {row.due_on for row in rows} == {datetime.date(2026, 10, 1)}


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["date", "time", "timezone", "location"])
async def test_filing_update_retires_only_changed_reminder_timing(
    client, monkeypatch, tick_reminders, change
):
    from app.models.schedule import Notification
    from tests.test_family_realtime import (
        _capture_reminder_changes,
        _committed_before_first_publish,
    )

    ctx, msg = await _ready(
        client, monkeypatch, "file-move-reminder@example.com", ics_request(sender=SENDER, uid=UID)
    )
    created = await client.post(
        f"/families/{ctx.unit_id}/events",
        headers=auth(ctx.token),
        json={
            "member_id": ctx.self_id,
            "scheduled_for": "2026-10-14",
            "title": "Synthetic appointment",
            "scheduled_time": "09:30",
            "reminder_days_before": 0,
            "notes": "Synthetic note",
        },
    )
    assert created.status_code == 201, created.text
    event_id = uuid.UUID(created.json()["id"])
    async with _db.SessionLocal() as session:
        event = await session.get(CalendarEvent, event_id)
        event.timezone = "UTC" if change == "timezone" else "Europe/London"
        await session.commit()

    async def reminders():
        async with _db.SessionLocal() as session:
            return list(
                (
                    await session.execute(
                        select(Notification).where(Notification.event_id == event_id)
                    )
                ).scalars()
            )

    now = datetime.datetime(2026, 10, 14, 22, tzinfo=datetime.UTC)
    await tick_reminders(now)
    [before] = await reminders()
    proposal = (await _detail(client, ctx, msg))["proposals"][0]
    overrides = {
        "date": {"date": "2026-10-15"},
        "time": {"time": "10:30"},
        "timezone": {},
        "location": {"location": "Synthetic clinic"},
    }
    bus = _capture_reminder_changes(monkeypatch)
    result = await _file(
        client,
        ctx,
        msg,
        keep_email=False,
        appointments=[
            {
                "proposal_id": proposal["proposal_id"],
                "action": "update",
                "event_id": str(event_id),
                **overrides[change],
            }
        ],
    )
    assert result.status_code == 200, result.text
    assert (ctx.unit_id, "notifications") in bus.events
    assert _committed_before_first_publish(bus.log)
    assert len(await reminders()) == int(change == "location")
    await tick_reminders(now + datetime.timedelta(days=1))
    await tick_reminders(now + datetime.timedelta(days=1))
    [after] = await reminders()
    assert (after.id != before.id) == (change != "location")
    assert after.due_on == datetime.date(2026, 10, 15 if change == "date" else 14)
    assert after.due_at.replace(tzinfo=datetime.UTC) == datetime.datetime(
        2026,
        10,
        15 if change == "date" else 14,
        9 if change == "time" else 8,
        30,
        tzinfo=datetime.UTC,
    )
    async with _db.SessionLocal() as session:
        event = await session.get(CalendarEvent, event_id)
        assert event.reminder_days_before == 0
    [updated] = [e for e in await _events(client, ctx) if e["id"] == str(event_id)]
    assert updated["notes"] == "Synthetic note"


@pytest.mark.parametrize("action", ["file", "discard"])
async def test_ready_item_management_survives_receiving_shutdown(client, monkeypatch, action):
    from app.config import get_settings
    from tests.inbound_mail_helpers import set_flag

    ctx, msg = await _ready(client, monkeypatch, "off-history@example.com")
    await set_flag(False)
    monkeypatch.setattr(get_settings(), "inbound_address_domain", "")
    detail = await _detail(client, ctx, msg)
    assert detail["status"] == "ready"
    if action == "file":
        response = await _file(client, ctx, msg, keep_email=True)
        assert response.status_code == 200
        assert response.json()["document_ids"]
    else:
        response = await client.post(
            f"/families/{ctx.unit_id}/inbox/{msg.id}/discard", headers=auth(ctx.token)
        )
        assert response.status_code == 204
    assert await payload_of(msg.id) == (None, None)
