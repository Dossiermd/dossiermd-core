# tests/test_inbound_process.py
"""The inbound-mail worker job: trust → sandboxed split → extraction →
encrypted summary → bell notification. The DKIM verdict itself is tested elsewhere; most tests here pin the
behaviour AFTER it via `patch_trust`."""

from __future__ import annotations

import asyncio
import datetime
import functools
import logging
import uuid
from contextlib import asynccontextmanager
from dataclasses import replace
from email import policy
from email.parser import BytesParser
from pathlib import PurePath

import pytest
from sqlalchemy import select

import app.db as _db
from app.models.ai_job import AiJob
from app.models.document import DocumentType
from app.models.family import FamilyMember
from app.models.inbound_mail import InboundMessage, InboundStatus, SenderTrust
from app.models.schedule import CalendarEvent, Notification
from app.services import ai_queue
from app.services.inbound_mail import process as inbound_process
from app.services.inbound_mail.appointments import validate_items
from app.services.inbound_mail.constants import AI_TEXT_MAX
from app.services.inbound_mail.trust import classify as real_classify
from app.services.inbound_mail.types import Proposal
from app.services.malware import MalwareFound, ScannerUnavailable
from parser_runner.contract import ParserCode, ParserFailure
from tests.inbound_mail_fixtures import (
    forward_with_text_attachment,
    ics_request,
    password_pdf_forward,
    plain_trusted_forward,
)
from tests.inbound_mail_helpers import (
    LAB_TEXT,
    add_person,
    auth,
    deliver,
    dkim_sign,
    drain,
    only_item,
    patch_trust,
    payload_of,
    setup_account,
    summary_of,
    trust,
)

SENDER = "maya@mail.example"


async def _notifications(message_id) -> list[Notification]:
    async with _db.SessionLocal() as session:
        return list(
            (
                await session.execute(
                    select(Notification).where(Notification.source_record_id == message_id)
                )
            ).scalars()
        )


def _never(*_a, **_k):
    raise AssertionError("this mail must not be read")


async def _never_async(*_a, **_k):
    raise AssertionError("this mail must not be read")


@pytest.mark.asyncio
async def test_trusted_forward_with_labs_becomes_ready(client, monkeypatch):
    ctx = await setup_account(client, monkeypatch, "proc-ready@example.com")
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    raw = forward_with_text_attachment(sender=SENDER, filename="results.txt", text=LAB_TEXT)
    assert (await deliver(raw, ctx.address)).accepted == 1
    assert await drain() == 1

    msg = await only_item(ctx.user_id)
    assert msg.status == InboundStatus.ready
    assert msg.sender_trust == SenderTrust.trusted
    assert msg.is_private is False
    assert msg.attachment_count == 1
    assert msg.lab_hint_count == 2
    assert str(msg.suggested_member_id) == ctx.self_id

    summary = await summary_of(msg.id)
    assert summary.from_address == SENDER
    part = next(p for p in summary.parts if p.kind == "attachment")
    assert part.filename == "results.txt"
    assert part.lab_hint == 2
    assert part.suggested_type == DocumentType.lab_report
    assert "See attached" in summary.body_text

    notes = await _notifications(msg.id)
    assert [(n.kind, n.user_id, str(n.member_id)) for n in notes] == [
        ("inbox", ctx.user_id, ctx.self_id)
    ]


@pytest.mark.asyncio
async def test_an_attachment_with_one_very_long_line_only_loses_its_lab_hint(client, monkeypatch):
    ctx = await setup_account(client, monkeypatch, "proc-long-line@example.com")
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    raw = forward_with_text_attachment(sender=SENDER, filename="results.txt", text=LAB_TEXT)
    mail = BytesParser(policy=policy.default).parsebytes(raw)
    mail.add_attachment(b"A" * 70_000, maintype="text", subtype="plain", filename="long.txt")
    assert (await deliver(mail.as_bytes(), ctx.address)).accepted == 1
    assert await drain() == 1

    msg = await only_item(ctx.user_id)
    assert msg.status == InboundStatus.ready
    hints = {p.filename: p.lab_hint for p in (await summary_of(msg.id)).parts}
    assert (hints["results.txt"], hints["long.txt"]) == (2, 0)


@pytest.mark.asyncio
async def test_a_lab_hint_past_the_readers_limits_never_fails_the_email(client, monkeypatch):
    ctx = await setup_account(client, monkeypatch, "proc-hint-limit@example.com")
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)

    async def limited(*args, **kwargs):
        raise ParserFailure(ParserCode.input_limit_exceeded)

    monkeypatch.setattr(inbound_process, "extract_candidates_isolated", limited)
    raw = forward_with_text_attachment(sender=SENDER, filename="results.txt", text=LAB_TEXT)
    assert (await deliver(raw, ctx.address)).accepted == 1
    assert await drain() == 1
    # A reader killed for memory reports the same code, so the first attempts try again.
    assert (await only_item(ctx.user_id)).status != InboundStatus.ready
    later = datetime.datetime.now(datetime.UTC)
    assert await drain(later + datetime.timedelta(hours=1)) == 2  # both retries are due by then
    msg = await only_item(ctx.user_id)
    assert (msg.status, msg.lab_hint_count) == (InboundStatus.ready, 0)


@pytest.mark.asyncio
async def test_unknown_sender_is_held_and_never_read(client, monkeypatch):
    ctx = await setup_account(client, monkeypatch, "proc-held@example.com")
    patch_trust(monkeypatch)
    monkeypatch.setattr(inbound_process, "extract_text_isolated", _never_async)
    monkeypatch.setattr(inbound_process, "extract_free_text", _never_async)
    monkeypatch.setattr(inbound_process, "suggest_person", _never)
    monkeypatch.setattr(inbound_process, "extract_candidates_isolated", _never_async)
    monkeypatch.setattr(inbound_process, "parse_ics_isolated", _never_async)
    monkeypatch.setattr(inbound_process, "get_email_in_scanner", _never)
    splits = []
    real_split = inbound_process.split_isolated

    async def split_spy(raw, *, include_data):
        splits.append(include_data)
        result = await real_split(raw, include_data=include_data)
        assert result.body_text == ""
        return result

    monkeypatch.setattr(inbound_process, "split_isolated", split_spy)
    raw = forward_with_text_attachment(
        sender="stranger@elsewhere.example",
        subject="Invoice",
        filename="invoice.txt",
        text=LAB_TEXT,
    )
    await deliver(raw, ctx.address)
    await drain()

    assert splits == [False]
    msg = await only_item(ctx.user_id)
    assert msg.status == InboundStatus.held
    assert msg.sender_trust == SenderTrust.unknown
    assert (msg.lab_hint_count, msg.proposal_count) == (0, 0)
    summary = await summary_of(msg.id)
    assert summary.subject == "Invoice"
    assert summary.body_text == ""
    assert [p.filename for p in summary.parts if p.kind == "attachment"] == ["invoice.txt"]
    assert [n.kind for n in await _notifications(msg.id)] == ["inbox_held"]


@pytest.mark.asyncio
async def test_confirmed_sender_without_dkim_is_unverified(client, monkeypatch):
    """The real classifier: a From that claims a trusted sender but carries no signature."""
    ctx = await setup_account(client, monkeypatch, "proc-unverified@example.com")
    await trust(ctx.user_id, SENDER)
    await deliver(plain_trusted_forward(sender=SENDER), ctx.address)
    await drain()
    msg = await only_item(ctx.user_id)
    assert msg.status == InboundStatus.held
    assert msg.sender_trust == SenderTrust.unverified


@pytest.mark.asyncio
async def test_a_dkim_signed_forward_from_a_trusted_sender_is_ready(client, monkeypatch):
    ctx = await setup_account(client, monkeypatch, "proc-dkim@example.com")
    await trust(ctx.user_id, SENDER)
    signed, dnsfunc = dkim_sign(plain_trusted_forward(sender=SENDER), domain="mail.example")
    monkeypatch.setattr(
        inbound_process, "classify", functools.partial(real_classify, dnsfunc=dnsfunc)
    )
    await deliver(signed, ctx.address)
    await drain()
    msg = await only_item(ctx.user_id)
    assert (msg.status, msg.sender_trust) == (InboundStatus.ready, SenderTrust.trusted)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "subject", ["Fwd: my results #PRIVATE", "x " * 600 + "#PRIVATE"], ids=["early", "late-folded"]
)
async def test_private_tag_skips_extraction_suggestion_and_ai(client, monkeypatch, subject):
    ctx = await setup_account(client, monkeypatch, "proc-private@example.com")
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    monkeypatch.setattr(inbound_process, "extract_text_isolated", _never_async)
    monkeypatch.setattr(inbound_process, "extract_free_text", _never_async)
    monkeypatch.setattr(inbound_process, "suggest_person", _never)
    monkeypatch.setattr(inbound_process, "extract_candidates_isolated", _never_async)
    monkeypatch.setattr(inbound_process, "parse_ics_isolated", _never_async)
    monkeypatch.setattr(inbound_process, "get_email_in_scanner", _never)
    splits = []
    real_split = inbound_process.split_isolated

    async def split_spy(raw, *, include_data):
        splits.append(include_data)
        result = await real_split(raw, include_data=include_data)
        assert result.body_text == ""
        return result

    monkeypatch.setattr(inbound_process, "split_isolated", split_spy)
    raw = forward_with_text_attachment(
        sender=SENDER, subject=subject, filename="r.txt", text=LAB_TEXT
    )
    await deliver(raw, ctx.address)
    await drain()
    assert splits == [False]
    msg = await only_item(ctx.user_id)
    assert msg.status == InboundStatus.ready
    assert msg.is_private is True
    assert msg.lab_hint_count == 0
    assert str(msg.suggested_member_id) == ctx.self_id
    summary = await summary_of(msg.id)
    assert summary.body_text == ""
    assert [p.filename for p in summary.parts if p.kind == "attachment"] == ["r.txt"]


@pytest.mark.asyncio
async def test_a_named_child_is_suggested_by_date_of_birth(client, monkeypatch):
    ctx = await setup_account(client, monkeypatch, "proc-person@example.com")
    leo = await add_person(client, ctx.token, ctx.unit_id, "Leo Patel", birth_date="2019-04-03")
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    text = "Patient: Leo Patel\nDOB: 03/04/2019\n" + LAB_TEXT
    await deliver(forward_with_text_attachment(sender=SENDER, text=text), ctx.address)
    await drain()
    msg = await only_item(ctx.user_id)
    assert str(msg.suggested_member_id) == leo
    summary = await summary_of(msg.id)
    assert str(summary.suggestion_member_id) == leo
    # The family's names are sealed, so the worker can only compare the date of birth.
    assert summary.suggestion_reason == "Date of birth matches"


@pytest.mark.asyncio
async def test_an_ics_invite_becomes_a_proposal(client, monkeypatch):
    ctx = await setup_account(client, monkeypatch, "proc-ics@example.com")
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    raw = ics_request(sender=SENDER, uid="appt-1@clinic.example", summary="Asthma review")
    await deliver(raw, ctx.address)
    await drain()
    msg = await only_item(ctx.user_id)
    assert msg.proposal_count == 1
    assert msg.attachment_count == 0  # an .ics becomes a proposal, not a document
    summary = await summary_of(msg.id)
    proposal = summary.proposals[0]
    assert proposal.kind == "new"
    assert proposal.source == "ics"
    assert proposal.date == datetime.date(2026, 10, 14)
    assert proposal.time == "09:30"
    assert proposal.title == "Asthma review"
    assert len(summary.proposal_uid_hashes[proposal.proposal_id]) == 64
    assert any(p.kind == "ics" for p in summary.parts)


@pytest.mark.parametrize(
    ("ics_time", "text_time", "text_day", "concordant"),
    [
        ("09:30", "09:30", 14, True),
        ("09:30", "10:40", 14, False),
        (None, None, 14, True),
        ("09:30", "09:30", 15, False),
        (None, "09:30", 14, False),
    ],
    ids=["same-time", "different-time", "all-day", "different-date", "timed-vs-all-day"],
)
def test_concordant_text_proposals_yield_to_ics(ics_time, text_time, text_day, concordant):
    ics = Proposal(
        proposal_id="ics:2:0",
        kind="new",
        date=datetime.date(2026, 10, 14),
        time=ics_time,
        end_time=None,
        tz="Europe/London",
        title="Asthma review",
        clinician=None,
        location="Clinic B",
        confidence=1.0,
        source="ics",
        uid_hash="a" * 64,
    )
    text = replace(
        ics,
        proposal_id="txt:0",
        date=datetime.date(2026, 10, text_day),
        time=text_time,
        tz="UTC",
        title="Appointment confirmation",
        source="text",
        uid_hash=None,
    )
    # The ICS source wins even when it follows text and its title/zone differ.
    kept = inbound_process._prefer_ics_proposals([text, ics])
    assert kept == ([ics] if concordant else [text, ics])
    assert kept[-1] is ics  # Preserve the complete proposal, including UID/provenance.
    # The same invite inline and as a file is one proposal.
    assert inbound_process._prefer_ics_proposals([ics, replace(ics, proposal_id="ics:3:0")]) == [
        ics
    ]
    corrected = replace(ics, proposal_id="ics:3:0", location="Clinic D")
    assert inbound_process._prefer_ics_proposals([ics, corrected]) == [ics, corrected]


@pytest.mark.asyncio
async def test_same_appointment_in_ics_and_body_is_proposed_and_filed_once(client, monkeypatch):
    ctx = await setup_account(client, monkeypatch, "proc-concordant@example.com")
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    body = "Your appointment is on 14 October 2026 at 09:30, Clinic B."
    mail = BytesParser(policy=policy.default).parsebytes(
        ics_request(sender=SENDER, uid="concordant@clinic.example")
    )
    mail.get_body(preferencelist=("plain",)).set_content(body)

    async def fake_extract(text, reference_date, tz):
        assert body in text
        return validate_items(
            [{"kind": "new", "date": "2026-10-14", "time": "09:30", "title": "Appointment"}],
            reference_date,
            tz,
        )

    monkeypatch.setattr(inbound_process, "extract_free_text", fake_extract)
    await deliver(mail.as_bytes(), ctx.address)
    await drain()
    msg = await only_item(ctx.user_id)
    summary = await summary_of(msg.id)
    assert msg.proposal_count == len(summary.proposals) == 1
    [proposal] = summary.proposals
    assert proposal.source == "ics"
    uid_hash = summary.proposal_uid_hashes[proposal.proposal_id]
    assert len(uid_hash) == 64

    # Mirror every client's default Add choice for each new proposal, without overrides.
    response = await client.post(
        f"/families/{ctx.unit_id}/inbox/{msg.id}/file",
        headers=auth(ctx.token),
        json={
            "member_id": ctx.self_id,
            "appointments": [
                {"proposal_id": p.proposal_id, "action": "add"} for p in summary.proposals
            ],
        },
    )
    assert response.status_code == 200
    assert len(response.json()["event_ids"]) == 1
    async with _db.SessionLocal() as session:
        events = list(
            (
                await session.execute(
                    select(CalendarEvent).where(CalendarEvent.family_id == msg.family_id)
                )
            ).scalars()
        )
    assert len(events) == 1
    assert events[0].external_uid_hash == uid_hash
    assert events[0].scheduled_for == datetime.date(2026, 10, 14)
    assert events[0].scheduled_time == "09:30"


@pytest.mark.asyncio
async def test_free_text_proposals_join_the_summary(client, monkeypatch):
    ctx = await setup_account(client, monkeypatch, "proc-text@example.com")
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    seen: dict[str, object] = {}

    async def fake_extract(text, reference_date, tz):
        seen.update(text=text, tz=tz)
        return [
            Proposal(
                proposal_id="txt:0",
                kind="new",
                date=datetime.date(2026, 11, 2),
                time="10:40",
                end_time=None,
                tz=tz,
                title="Dermatology",
                clinician="Dr Rao",
                location="Clinic 4",
                confidence=0.9,
                source="text",
            )
        ]

    monkeypatch.setattr(inbound_process, "extract_free_text", fake_extract)
    body = "Your appointment with Dr Rao is on 2 Nov at 10:40, Clinic 4."
    await deliver(plain_trusted_forward(sender=SENDER, body=body), ctx.address)
    await drain()
    msg = await only_item(ctx.user_id)
    assert msg.proposal_count == 1
    assert "Dr Rao" in str(seen["text"])
    assert seen["tz"] is None  # times as written when the owner has no account timezone
    summary = await summary_of(msg.id)
    assert (summary.proposals[0].clinician, summary.proposals[0].source) == ("Dr Rao", "text")


class _FlagScanner:
    def __init__(self, bad: str) -> None:
        self.bad = bad

    async def scan(self, data: bytes, filename: str = "file") -> None:
        if data.strip() == self.bad.encode():
            raise MalwareFound(filename, "Eicar-Test-Signature")


class _DownScanner:
    async def scan(self, data: bytes, filename: str = "file") -> None:
        raise ScannerUnavailable()


@pytest.mark.asyncio
async def test_an_infected_attachment_is_left_out(client, monkeypatch):
    ctx = await setup_account(client, monkeypatch, "proc-virus@example.com")
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    monkeypatch.setattr(inbound_process, "get_email_in_scanner", lambda: _FlagScanner("x"))
    await deliver(
        forward_with_text_attachment(sender=SENDER, filename="bad.txt", text="x"), ctx.address
    )
    await drain()
    msg = await only_item(ctx.user_id)
    assert msg.status == InboundStatus.ready
    assert msg.attachment_count == 0
    summary = await summary_of(msg.id)
    bad = next(p for p in summary.parts if p.filename == "bad.txt")
    assert (bad.kind, bad.drop_reason, bad.infected) == ("dropped", "infected", True)


@pytest.mark.asyncio
async def test_scanner_outage_retries_then_fails_the_item(client, monkeypatch):
    ctx = await setup_account(client, monkeypatch, "proc-down@example.com")
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    monkeypatch.setattr(inbound_process, "get_email_in_scanner", lambda: _DownScanner())
    await deliver(forward_with_text_attachment(sender=SENDER, text="x"), ctx.address)
    later = datetime.datetime.now(tz=datetime.UTC)
    for _ in range(ai_queue.MAX_ATTEMPTS):
        later += datetime.timedelta(hours=1)
        assert await ai_queue.process_next_ai_job(_db.SessionLocal, now=later) is True
    assert (
        await ai_queue.process_next_ai_job(
            _db.SessionLocal, now=later + datetime.timedelta(hours=1)
        )
        is False
    )

    msg = await only_item(ctx.user_id)
    assert msg.status == InboundStatus.failed
    async with _db.SessionLocal() as session:
        job = (
            await session.execute(select(AiJob).where(AiJob.family_id == msg.family_id))
        ).scalar_one()
    assert job.status == ai_queue.STATUS_FAILED
    assert job.error == "ScannerUnavailable"  # class name only — never a filename


@pytest.mark.asyncio
@pytest.mark.parametrize("previous_error", [None, "ScannerUnavailable"])
async def test_a_stale_job_out_of_attempts_fails_the_item(client, monkeypatch, previous_error):
    ctx = await setup_account(client, monkeypatch, "proc-stale@example.com")
    await deliver(plain_trusted_forward(sender=SENDER), ctx.address)
    msg = await only_item(ctx.user_id)
    raw_before, _ = await payload_of(msg.id)
    assert raw_before is not None
    old = datetime.datetime.now(tz=datetime.UTC) - datetime.timedelta(hours=2)
    async with _db.SessionLocal() as session:
        job = (await session.execute(select(AiJob))).scalar_one()
        job.status = ai_queue.STATUS_RUNNING
        job.attempts = ai_queue.MAX_ATTEMPTS
        job.started_at = old
        job.error = previous_error
        await session.commit()
    async with _db.SessionLocal() as session:
        assert await ai_queue.requeue_stale_ai_jobs(session) == 1
        await session.commit()
    assert (await only_item(ctx.user_id)).status == InboundStatus.failed
    raw_after, _ = await payload_of(msg.id)
    assert raw_after == raw_before  # Try again needs the same encrypted raw mail.
    async with _db.SessionLocal() as session:
        job = (await session.execute(select(AiJob))).scalar_one()
        assert job.status == ai_queue.STATUS_FAILED
        assert job.error == (previous_error or "WorkerLost")
        from app.services.inbound_mail.storage import decrypt_raw

        row = await session.get(InboundMessage, msg.id)
        assert await decrypt_raw(session, row, reason="test failed mail remains retryable")


@pytest.mark.asyncio
async def test_a_password_protected_pdf_is_marked_not_read(client, monkeypatch):
    ctx = await setup_account(client, monkeypatch, "proc-pw@example.com")
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    read: list[str] = []
    real = inbound_process.extract_text_isolated

    async def spy(content_type, filename, data, **kwargs):
        read.append(filename)
        return await real(content_type, filename, data, **kwargs)

    monkeypatch.setattr(inbound_process, "extract_text_isolated", spy)
    await deliver(password_pdf_forward(sender=SENDER, pdf_name="locked.pdf"), ctx.address)
    await drain()
    summary = await summary_of((await only_item(ctx.user_id)).id)
    locked = next(p for p in summary.parts if p.filename == "locked.pdf")
    assert locked.password_needed is True
    assert locked.lab_hint == 0
    assert read == []


@pytest.mark.asyncio
async def test_processing_a_finished_item_again_is_a_no_op(client, monkeypatch):
    ctx = await setup_account(client, monkeypatch, "proc-idem@example.com")
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    await deliver(plain_trusted_forward(sender=SENDER), ctx.address)
    await drain()
    msg = await only_item(ctx.user_id)
    before = await summary_of(msg.id)
    async with _db.SessionLocal() as session:
        assert await inbound_process.process_inbound_message(session, msg.id) == "ready"
    assert await summary_of(msg.id) == before
    assert len(await _notifications(msg.id)) == 1


@pytest.mark.asyncio
async def test_notification_rows_are_owner_scoped_and_carry_no_text(client, monkeypatch):
    ctx = await setup_account(client, monkeypatch, "proc-bell@example.com")
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    await deliver(plain_trusted_forward(sender=SENDER, subject="Fwd: HIV result"), ctx.address)
    await drain()
    msg = await only_item(ctx.user_id)
    async with _db.SessionLocal() as session:
        row = (
            await session.execute(
                select(Notification).where(Notification.source_record_id == msg.id)
            )
        ).scalar_one()
        assert row.user_id == ctx.user_id
        assert row.event_id is None
        assert row.family_id == msg.family_id
        assert row.kind == "inbox"
    # Operational only: no Notification column can hold the subject.
    text_columns = {
        c.key for c in Notification.__table__.columns if str(c.type).startswith(("VARCHAR", "TEXT"))
    }
    assert "HIV" not in " ".join(str(getattr(row, k) or "") for k in text_columns)


@pytest.mark.asyncio
async def test_accepted_mail_skips_trust_and_replaces_held_bell(client, monkeypatch):
    ctx = await setup_account(client, monkeypatch, "proc-accept@example.com")
    patch_trust(monkeypatch)
    await deliver(forward_with_text_attachment(sender=SENDER, text=LAB_TEXT), ctx.address)
    await drain()
    msg = await only_item(ctx.user_id)
    assert msg.status == InboundStatus.held
    accepted = await client.post(
        f"/families/{ctx.unit_id}/inbox/{msg.id}/accept", json={}, headers=auth(ctx.token)
    )
    assert accepted.status_code == 200, accepted.text
    monkeypatch.setattr(inbound_process, "classify", _never_async)
    await drain()
    msg = await only_item(ctx.user_id)
    assert (msg.status, msg.sender_trust) == (InboundStatus.ready, SenderTrust.unknown)
    assert msg.lab_hint_count == 2
    assert [n.kind for n in await _notifications(msg.id)] == ["inbox"]


@pytest.mark.asyncio
async def test_no_owner_person_means_no_default_or_bell(client, monkeypatch):
    ctx = await setup_account(client, monkeypatch, "proc-no-person@example.com")
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    async with _db.SessionLocal() as session:
        person = await session.get(FamilyMember, uuid.UUID(ctx.self_id))
        person.user_id = None  # is_self remains true: never use it to infer ownership.
        await session.commit()
    await deliver(plain_trusted_forward(sender=SENDER), ctx.address)
    await drain()
    msg = await only_item(ctx.user_id)
    assert msg.status == InboundStatus.ready
    assert msg.suggested_member_id is None
    assert await _notifications(msg.id) == []


@pytest.mark.asyncio
async def test_person_match_gets_each_text_bounded_and_ai_gets_total_bounded(client, monkeypatch):
    ctx = await setup_account(client, monkeypatch, "proc-bounded@example.com")
    child = await add_person(client, ctx.token, ctx.unit_id, "Leo Patel", "2019-04-03")
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)

    async def extract(*args, **kwargs):
        return "x " * AI_TEXT_MAX + "Patient: Leo Patel DOB: 03/04/2019"

    real_match = inbound_process.suggest_person
    seen = []

    def match(texts, members, owner):
        seen.extend(texts)
        return real_match(texts, members, owner)

    async def ai(text, reference_date, tz):
        assert len(text) <= AI_TEXT_MAX
        return []

    monkeypatch.setattr(inbound_process, "extract_text_isolated", extract)
    monkeypatch.setattr(inbound_process, "suggest_person", match)
    monkeypatch.setattr(inbound_process, "extract_free_text", ai)
    await deliver(forward_with_text_attachment(sender=SENDER, text="x"), ctx.address)
    await drain()
    msg = await only_item(ctx.user_id)
    assert all(len(t) <= AI_TEXT_MAX for t in seen)
    assert msg.suggested_member_id == uuid.UUID(ctx.self_id)
    assert str(msg.suggested_member_id) != child


@pytest.mark.asyncio
async def test_processing_names_are_opaque_but_display_name_survives(client, monkeypatch, caplog):
    ctx = await setup_account(client, monkeypatch, "proc-names@example.com")
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    names = []
    real_extract = inbound_process.extract_text_isolated

    class Scanner:
        async def scan(self, data, filename):
            names.append(filename)
            logging.getLogger("mm.malware").warning("scan %s", filename)

    async def extract(content_type, filename, data, **kwargs):
        names.append(filename)
        logging.getLogger("mm.sandbox").warning("extract %s", filename)
        return await real_extract(content_type, filename, data, **kwargs)

    monkeypatch.setattr(inbound_process, "get_email_in_scanner", Scanner)
    monkeypatch.setattr(inbound_process, "extract_text_isolated", extract)
    with caplog.at_level(logging.WARNING):
        await deliver(
            forward_with_text_attachment(
                sender=SENDER,
                filename="patient-lab-results.txt",
                text=LAB_TEXT,
            ),
            ctx.address,
        )
        await drain()
    summary = await summary_of((await only_item(ctx.user_id)).id)
    assert summary.parts[0].filename == "patient-lab-results.txt"
    assert summary.parts[0].lab_hint == 2
    assert len(names) == 2
    assert names[0] == names[1]
    assert all(PurePath(n).suffix == ".txt" and "patient" not in n for n in names)
    assert "patient-lab-results" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal", ["discarded", "expired", "filed", "deleted", "closed"])
async def test_suspended_worker_never_resurrects_terminal_mail(client, monkeypatch, terminal):
    from app.models.user import User

    ctx = await setup_account(client, monkeypatch, "proc-race@example.com")
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    await deliver(plain_trusted_forward(sender=SENDER), ctx.address)
    msg = await only_item(ctx.user_id)
    paused, resume = asyncio.Event(), asyncio.Event()

    async def wait_for_resume(*args):
        paused.set()
        await resume.wait()
        return []

    monkeypatch.setattr(inbound_process, "extract_free_text", wait_for_resume)
    task = asyncio.create_task(ai_queue.process_next_ai_job(_db.SessionLocal))
    try:
        await asyncio.wait_for(paused.wait(), timeout=15)
        async with _db.SessionLocal() as session:
            row = await session.get(InboundMessage, msg.id)
            if terminal == "deleted":
                await session.delete(row)
            else:
                row.status = (
                    InboundStatus.discarded if terminal == "closed" else InboundStatus(terminal)
                )
                row.raw_ciphertext = None
                row.summary_ciphertext = None
                row.terminal_at = datetime.datetime.now(datetime.UTC)
                if terminal == "closed":
                    owner = await session.get(User, ctx.user_id)
                    owner.is_active = False
            await session.commit()
    finally:
        resume.set()
        await asyncio.wait_for(task, timeout=15)
    async with _db.SessionLocal() as session:
        row = await session.get(InboundMessage, msg.id)
        if terminal == "deleted":
            assert row is None
        else:
            want = "discarded" if terminal == "closed" else terminal
            assert row.status.value == want
            assert await payload_of(msg.id) == (None, None)
    assert await _notifications(msg.id) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("job_state", ["reclaimed", "done", "deleted"])
async def test_suspended_worker_cannot_save_after_losing_claim(client, monkeypatch, job_state):
    ctx = await setup_account(client, monkeypatch, "proc-fence@example.com")
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    await deliver(plain_trusted_forward(sender=SENDER), ctx.address)
    msg = await only_item(ctx.user_id)
    paused, resume = asyncio.Event(), asyncio.Event()

    async def wait_for_resume(*args):
        paused.set()
        await resume.wait()
        return []

    monkeypatch.setattr(inbound_process, "extract_free_text", wait_for_resume)
    task = asyncio.create_task(ai_queue.process_next_ai_job(_db.SessionLocal))
    try:
        await asyncio.wait_for(paused.wait(), timeout=15)
        async with _db.SessionLocal() as session:
            job = (await session.execute(select(AiJob))).scalar_one()
            if job_state == "reclaimed":
                job.attempts += 1
            elif job_state == "deleted":
                await session.delete(job)
            else:
                job.status = "done"
            await session.commit()
    finally:
        resume.set()
        await asyncio.wait_for(task, timeout=15)
    row = await only_item(ctx.user_id)
    assert row.status == InboundStatus.processing
    assert (await payload_of(msg.id))[1] is None
    assert await _notifications(msg.id) == []


@pytest.mark.asyncio
async def test_summary_write_holds_same_family_lock_through_commit(client, monkeypatch):
    from sqlalchemy import event

    ctx = await setup_account(client, monkeypatch, "proc-lock@example.com")
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    locked = set()
    real_lock = inbound_process.acquire_family_crypto_lock
    real_open = inbound_process.open_family_cipher

    async def lock(session, family_id, *, blocking=False):
        assert blocking is True
        result = await real_lock(session, family_id, blocking=blocking)
        locked.add(id(session))

        def ended(_session, transaction):
            # Rollback/Session close releases a read lock too.
            if transaction.parent is None:
                locked.discard(id(session))

        event.listen(session.sync_session, "after_transaction_end", ended)
        return result

    @asynccontextmanager
    async def open_cipher(session, family_id, principal, *, reason, for_write=True):
        if reason == "store forwarded email summary":
            assert id(session) in locked
        async with real_open(
            session, family_id, principal, reason=reason, for_write=for_write
        ) as cipher:
            yield cipher
        if reason == "store forwarded email summary":
            assert id(session) in locked

    monkeypatch.setattr(inbound_process, "acquire_family_crypto_lock", lock)
    monkeypatch.setattr(inbound_process, "open_family_cipher", open_cipher)
    await deliver(plain_trusted_forward(sender=SENDER), ctx.address)
    await drain()
    msg = await only_item(ctx.user_id)
    assert msg.status == InboundStatus.ready
    assert (await summary_of(msg.id)).body_text
    assert not locked


@pytest.mark.asyncio
async def test_secondary_failure_recording_never_logs_exception_text(client, monkeypatch, caplog):
    ctx = await setup_account(client, monkeypatch, "proc-redact@example.com")
    await deliver(plain_trusted_forward(sender=SENDER), ctx.address)

    async def fail(*args, **kwargs):
        raise RuntimeError("sensitive-content-marker")

    # The recording transaction's failure is different from the processing failure.
    factory_calls = 0
    real_factory = _db.SessionLocal

    def factory():
        nonlocal factory_calls
        factory_calls += 1
        session = real_factory()
        if factory_calls == 3:
            monkeypatch.setattr(session, "commit", fail)
        return session

    monkeypatch.setattr(inbound_process, "process_inbound_message", fail)
    with caplog.at_level(logging.WARNING):
        assert await ai_queue.process_next_ai_job(factory)
    assert factory_calls == 3
    assert "sensitive-content-marker" not in caplog.text
    assert all(record.exc_info is None for record in caplog.records if record.name == "mm.ai_queue")
    assert "RuntimeError" in caplog.text


@pytest.mark.asyncio
async def test_primary_failure_stores_only_exception_class(client, monkeypatch, caplog):
    ctx = await setup_account(client, monkeypatch, "proc-error@example.com")
    await deliver(plain_trusted_forward(sender=SENDER), ctx.address)

    async def fail(*args, **kwargs):
        raise ValueError("sensitive-content-marker")

    monkeypatch.setattr(inbound_process, "process_inbound_message", fail)
    with caplog.at_level(logging.WARNING):
        assert await ai_queue.process_next_ai_job(_db.SessionLocal)
    async with _db.SessionLocal() as session:
        job = (await session.execute(select(AiJob))).scalar_one()
        assert job.error == "ValueError"
        assert job.status == "queued"
    assert "sensitive-content-marker" not in caplog.text


@pytest.mark.asyncio
async def test_mark_failed_never_changes_terminal_or_other_family_item(client, monkeypatch):
    ctx = await setup_account(client, monkeypatch, "proc-fail-guard@example.com")
    await deliver(plain_trusted_forward(sender=SENDER), ctx.address)
    msg = await only_item(ctx.user_id)
    async with _db.SessionLocal() as session:
        assert not await inbound_process.mark_failed(
            session, family_id=uuid.uuid4(), message_id=msg.id
        )
        row = await session.get(InboundMessage, msg.id)
        row.status = InboundStatus.discarded
        await session.commit()
        assert not await inbound_process.mark_failed(
            session, family_id=msg.family_id, message_id=msg.id
        )
        await session.commit()
    assert (await only_item(ctx.user_id)).status == InboundStatus.discarded


@pytest.mark.asyncio
async def test_rotation_while_processing_keeps_summary_readable(client, monkeypatch):
    from app.security.principal import Principal
    from tests.key_change_helpers import change_family_keys

    ctx = await setup_account(client, monkeypatch, "proc-rotate@example.com")
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    await deliver(plain_trusted_forward(sender=SENDER, body="Please file this."), ctx.address)
    msg = await only_item(ctx.user_id)
    paused, resume = asyncio.Event(), asyncio.Event()

    async def wait_for_resume(*args):
        paused.set()
        await resume.wait()
        return []

    monkeypatch.setattr(inbound_process, "extract_free_text", wait_for_resume)
    task = asyncio.create_task(ai_queue.process_next_ai_job(_db.SessionLocal))
    try:
        await asyncio.wait_for(paused.wait(), timeout=15)
        async with _db.SessionLocal() as session:
            await change_family_keys(session, msg.family_id, Principal.worker("test-rotation"))
            await session.commit()
    finally:
        resume.set()
        await asyncio.wait_for(task, timeout=15)
    assert (await only_item(ctx.user_id)).status == InboundStatus.ready
    assert (await summary_of(msg.id)).body_text == "Please file this."
    async with _db.SessionLocal() as session:
        from app.services.inbound_mail.storage import decrypt_raw

        row = await session.get(InboundMessage, msg.id)
        assert await decrypt_raw(session, row, reason="test rotated raw email")


@pytest.mark.asyncio
async def test_notification_realtime_only_follows_committed_summary(client, monkeypatch):
    ctx = await setup_account(client, monkeypatch, "proc-publish@example.com")
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    await deliver(plain_trusted_forward(sender=SENDER), ctx.address)
    msg = await only_item(ctx.user_id)
    changes = []

    async def publish(redis, family_id, resource):
        async with _db.SessionLocal() as session:
            row = await session.get(InboundMessage, msg.id)
            assert row.status == InboundStatus.ready
            assert await session.scalar(
                select(InboundMessage.summary_ciphertext).where(InboundMessage.id == msg.id)
            )
            assert await session.scalar(
                select(Notification.id).where(Notification.source_record_id == msg.id)
            )
        changes.append((family_id, resource))

    monkeypatch.setattr(inbound_process, "publish_change", publish)
    await drain()
    assert changes == [(msg.family_id, "inbox"), (msg.family_id, "notifications")]


@pytest.mark.asyncio
@pytest.mark.parametrize("claim_error", ["none", "attempt", "family", "payload", "kind"])
async def test_invalid_claim_never_decrypts_or_changes_item(client, monkeypatch, claim_error):
    ctx = await setup_account(client, monkeypatch, "proc-claim@example.com")
    await deliver(plain_trusted_forward(sender=SENDER), ctx.address)
    msg = await only_item(ctx.user_id)
    async with _db.SessionLocal() as session:
        job = await ai_queue.claim_next_ai_job(session)
        claim = ai_queue.AiJobClaim(job.id, job.attempts)
        if claim_error == "none":
            claim = None
        elif claim_error == "attempt":
            claim = ai_queue.AiJobClaim(job.id, job.attempts + 1)
        elif claim_error == "family":
            from app.models.family import Family

            other = Family(name="Other test unit")
            session.add(other)
            await session.flush()
            job.family_id = other.id
        elif claim_error == "payload":
            job.payload = {"message_id": str(uuid.uuid4())}
        else:
            job.kind = "parse_document"
        await session.commit()
    monkeypatch.setattr(inbound_process, "decrypt_raw", _never_async)
    monkeypatch.setattr(inbound_process, "split_isolated", _never_async)
    async with _db.SessionLocal() as session:
        assert (
            await inbound_process.process_inbound_message(session, msg.id, claim=claim)
            == "superseded"
        )
    assert (await only_item(ctx.user_id)).status == InboundStatus.received
    assert (await payload_of(msg.id))[1] is None
    assert await _notifications(msg.id) == []


@pytest.mark.asyncio
async def test_adversarial_suffix_never_reaches_real_helper_logs(client, monkeypatch, caplog):
    from app.config import get_settings
    from app.services import parser_client
    from app.services.malware import ClamAVScanner
    from tests.parser_runner_helpers import ScriptedTransport

    ctx = await setup_account(client, monkeypatch, "proc-suffix@example.com")
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    scanner = ClamAVScanner("localhost", 3310, timeout=1, fail_closed=False)

    async def unavailable(data):
        raise ConnectionError("test scanner unavailable")

    monkeypatch.setattr(scanner, "_instream", unavailable)
    monkeypatch.setattr(inbound_process, "get_email_in_scanner", lambda: scanner)
    monkeypatch.setattr(get_settings(), "parser_sandbox", True)
    remote = parser_client.ParserClient(
        "http://127.0.0.1", "t" * 32, transport=ScriptedTransport(error=True), allow_loopback=True
    )
    monkeypatch.setattr(parser_client, "get_parser_client", lambda: remote)
    with caplog.at_level(logging.WARNING):
        await deliver(
            forward_with_text_attachment(
                sender=SENDER,
                filename="report.Patient-HIV-positive",
                text="Test content",
            ),
            ctx.address,
        )
        await drain()
    msg = await only_item(ctx.user_id)
    assert msg.status == InboundStatus.processing
    raw, summary = await payload_of(msg.id)
    assert raw is not None and summary is None
    assert "malware scan skipped" in caplog.text
    leaked = "patient-hiv-positive" in caplog.text.lower()
    assert leaked is False
    assert "a bin file of" in caplog.text  # The scanner logs a kind, never the name


@pytest.mark.parametrize(
    ("filename", "extension"),
    [
        ("report.PDF", ".pdf"),
        ("report.TXT", ".txt"),
        ("report.md", ".md"),
        ("report.log", ".log"),
        ("report.cdax", ".cdax"),
        ("report.xml", ".xml"),
        ("report.eml", ".eml"),
        ("report.ics", ".ics"),
        ("report.zip", ".zip"),
        ("report.docx", ".docx"),
        ("report", ".bin"),
    ],
    ids=["pdf", "txt", "md", "log", "cdax", "xml", "eml", "ics", "zip", "docx", "unknown"],
)
def test_processing_name_preserves_only_canonical_format_extensions(filename, extension):
    from app.services.inbound_mail.types import SplitPart

    part = SplitPart("1", filename, "application/octet-stream", 1, "attachment", None, b"x")
    name = inbound_process._processing_name(part)
    assert PurePath(name).suffix == extension
    assert len(PurePath(name).stem) == 32
    assert "report" not in name


@pytest.mark.asyncio
async def test_dropped_parts_take_no_policy_checkpoint(client, monkeypatch):
    """A trusted message with hundreds of dropped parts costs a handful of locked
    checkpoints, not one per part, and its summary is capped."""
    from app.services.inbound_mail.constants import MAX_MIME_PARTS

    ctx = await setup_account(client, monkeypatch, "proc-parts@example.com")
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    calls = []
    real_checkpoint = inbound_process._policy_checkpoint

    async def counting(*args, **kwargs):
        calls.append(1)
        return await real_checkpoint(*args, **kwargs)

    monkeypatch.setattr(inbound_process, "_policy_checkpoint", counting)
    parts = b"".join(b"--b\r\nContent-Type: image/gif\r\n\r\n\r\n" for _ in range(500))
    raw = (
        (
            f"From: {SENDER}\r\nTo: {ctx.address}\r\nSubject: lots\r\nMIME-Version: 1.0\r\n"
            'Content-Type: multipart/mixed; boundary="b"\r\n\r\n'
        ).encode()
        + parts
        + b"--b--\r\n"
    )
    await deliver(raw, ctx.address)
    await drain()
    msg = await only_item(ctx.user_id)
    assert msg.status == InboundStatus.ready
    summary = await summary_of(msg.id)
    assert len(summary.parts) == MAX_MIME_PARTS + 1
    assert summary.parts[-1].drop_reason == "too_many_parts"
    assert len(calls) < 10
