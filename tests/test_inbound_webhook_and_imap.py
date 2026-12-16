"""Inbound-path regressions (synthetic mail only)."""

from __future__ import annotations

import datetime
import functools
import json
import subprocess
import uuid
from email.message import EmailMessage

import pytest
from sqlalchemy import select

import app.db as _db
from app.config import get_settings
from app.models.family import Membership, Role
from app.models.inbound_mail import (
    InboundAddress,
    InboundStatus,
    InboundVia,
    SenderTrust,
    TrustedSender,
)
from app.models.schedule import CalendarEvent
from app.security.boundary import open_family_cipher
from app.services.extract import extract_text
from app.services.inbound_mail import appointments, process, split_sandbox
from app.services.inbound_mail.adapters import imap
from app.services.inbound_mail.constants import INBOUND_PRINCIPAL
from app.services.inbound_mail.ics import parse_ics
from app.services.inbound_mail.mime_split import result_to_json, split_message
from app.services.inbound_mail.trust import classify, from_address
from tests.inbound_mail_fixtures import forward_with_text_attachment, plain_trusted_forward
from tests.inbound_mail_helpers import (
    auth,
    deliver,
    dkim_sign,
    drain,
    items,
    only_item,
    patch_trust,
    setup_account,
    summary_of,
    trust,
)
from tests.test_inbound_foundation import consent_body
from tests.test_inbound_imap import FakeRedis, _fake_imap
from tests.test_inbound_webhook import URL, _basic


def _mail(*, subject="Results", sender="sender@clinic.example.org", to=None, date=None):
    msg = EmailMessage()
    msg["From"] = sender
    if to:
        msg["To"] = to
    if date:
        msg["Date"] = date
    msg["Subject"] = subject
    msg["Message-ID"] = f"<{uuid.uuid4()}@fixture.example.org>"
    msg.set_content("Synthetic readable body")
    return msg


def _raw_from(value):
    # Preserve obsolete/invalid source syntax rather than normalising through EmailMessage.
    return (f"From: {value}\r\nSubject: Fixture\r\n\r\nSynthetic body\r\n").encode()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "recipient_field", ["OriginalRecipient", "To", "ToFull", "CcFull", "BccFull"]
)
async def test_webhook_skips_bad_entries_and_receives_each_valid_source(
    client, monkeypatch, recipient_field
):
    ctx = await setup_account(
        client, monkeypatch, "webhook-review@fixture.example.org", via=InboundVia.postmark
    )
    settings = get_settings()
    monkeypatch.setattr(settings, "inbound_postmark_user", "postmark")
    monkeypatch.setattr(
        settings,
        "inbound_postmark_password",
        type(settings.inbound_postmark_password)("pm-secret-0123456789"),
    )
    payload = {
        "RawEmail": _mail().as_bytes().decode(),
        "OriginalRecipient": None,
        "To": "bare name",
        "ToFull": [None, {}, {"Email": " "}],
        "CcFull": [{"Email": 42}, {"Email": ""}],
        "BccFull": ["bad", {"Name": "Only a name"}],
    }
    payload[recipient_field] = (
        (f"Recipient <{ctx.address}>" if recipient_field == "To" else ctx.address)
        if recipient_field in ("OriginalRecipient", "To")
        else [None, {"Email": ctx.address}, {"Email": ""}]
    )
    response = await client.post(URL, json=payload, headers=_basic())
    assert response.status_code == 200
    assert len(await items(ctx.user_id)) == 1


@pytest.mark.asyncio
async def test_webhook_no_usable_recipient_is_a_200_drop(client, monkeypatch):
    ctx = await setup_account(
        client, monkeypatch, "webhook-drop@fixture.example.org", via=InboundVia.postmark
    )
    settings = get_settings()
    monkeypatch.setattr(settings, "inbound_postmark_user", "postmark")
    monkeypatch.setattr(
        settings,
        "inbound_postmark_password",
        type(settings.inbound_postmark_password)("pm-secret-0123456789"),
    )
    response = await client.post(
        URL,
        json={"RawEmail": _mail().as_bytes().decode(), "To": "(" * 2000, "CcFull": [None]},
        headers=_basic(),
    )
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert await items(ctx.user_id) == []


def test_webhook_collects_all_recipient_fields_even_with_original_recipient():
    from app.api.inbound_webhook import _recipients

    result = _recipients(
        {
            "OriginalRecipient": "first@fixture.example.org",
            "To": "Second <second@fixture.example.org>",
            "ToFull": [{"Email": "third@fixture.example.org"}],
            "CcFull": [{"Email": "fourth@fixture.example.org"}],
            "BccFull": [{"Email": "fifth@fixture.example.org"}],
        }
    )
    assert set(result) == {
        f"{name}@fixture.example.org" for name in ("first", "second", "third", "fourth", "fifth")
    }


def test_recipient_list_skips_bare_name_without_losing_valid_mailbox():
    from app.api.inbound_webhook import _recipients

    assert _recipients({"To": "Bare name, recipient@fixture.example.org"}) == [
        "recipient@fixture.example.org"
    ]


def test_imap_nested_comment_header_does_not_prevent_delivery_header_parsing():
    raw = (
        b"Delivered-To: first@fixture.example.org\r\nTo: a@b.c "
        + b"(" * 2000
        + b")" * 2000
        + b"\r\n\r\nbody"
    )
    assert imap.recipients_from_headers(raw) == ["first@fixture.example.org"]


@pytest.mark.asyncio
@pytest.mark.parametrize("batch", [50, 100])
async def test_imap_sixty_hostile_messages_cannot_starve_valid_mail(client, monkeypatch, batch):
    ctx = await setup_account(
        client, monkeypatch, "imap-review@fixture.example.org", via=InboundVia.imap
    )
    settings = get_settings()
    monkeypatch.setattr(settings, "inbound_imap_host", "synthetic-imap")
    monkeypatch.setattr(settings, "inbound_imap_user", "synthetic-login")
    monkeypatch.setattr(
        settings,
        "inbound_imap_password",
        type(settings.inbound_imap_password)("synthetic-password"),
    )
    monkeypatch.setattr(imap, "IMAP_BATCH", batch)
    hostile = b"To: a@b.c " + b"(" * 2000 + b")" * 2000 + b"\r\n\r\nbody"
    mailbox = {str(i).zfill(3).encode(): hostile for i in range(60)}
    mailbox[b"999"] = _mail(to=ctx.address).as_bytes()
    fake, state = _fake_imap(mailbox)
    monkeypatch.setattr(imap.imaplib, "IMAP4_SSL", fake)
    redis = FakeRedis()
    redis.store[imap.FAILURES_KEY] = 4
    removed = await imap.poll_imap_once(_db.SessionLocal, redis)
    if batch == 50:
        assert removed == 50
        removed += await imap.poll_imap_once(_db.SessionLocal, redis)
    assert removed == 61
    assert mailbox == {}
    assert len(state["removed"]) == 61
    assert len(await items(ctx.user_id)) == 1
    assert imap.FAILURES_KEY not in redis.store
    assert imap.BACKOFF_KEY not in redis.store


@pytest.mark.asyncio
async def test_imap_unparseable_message_is_handled_without_retrying_it(client, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "inbound_imap_host", "synthetic-imap")
    monkeypatch.setattr(settings, "inbound_imap_user", "synthetic-login")
    monkeypatch.setattr(
        settings,
        "inbound_imap_password",
        type(settings.inbound_imap_password)("synthetic-password"),
    )
    monkeypatch.setattr(settings, "inbound_address_domain", "fixture.example.org")
    mailbox = {b"1": b"unparseable fixture"}
    fake, state = _fake_imap(mailbox)
    monkeypatch.setattr(imap.imaplib, "IMAP4_SSL", fake)

    def cannot_parse(raw):
        raise RecursionError

    monkeypatch.setattr(imap, "recipients_from_headers", cannot_parse)
    redis = FakeRedis()
    redis.store[imap.FAILURES_KEY] = 4
    assert await imap.poll_imap_once(_db.SessionLocal, redis) == 1
    assert mailbox == {} and state["removed"] == [b"1"]
    assert imap.FAILURES_KEY not in redis.store
    assert await imap.poll_imap_once(_db.SessionLocal, redis) == 0


def _calendar(start, end=None):
    return (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:fixture\r\n"
        + start
        + "\r\n"
        + (end + "\r\n" if end else "")
        + "END:VEVENT\r\nEND:VCALENDAR\r\n"
    ).encode()


@pytest.mark.parametrize(
    ("start", "time", "zone"),
    [
        ("DTSTART:20261014T094000Z", "09:40", "UTC"),
        ("DTSTART:20261014T104000", "10:40", None),
        ("DTSTART;TZID=Europe/London:20261014T104000", "10:40", "Europe/London"),
    ],
    ids=["utc-without-date", "floating", "tzid"],
)
def test_ics_without_account_timezone_preserves_explicit_or_floating_zone(start, time, zone):
    [proposal] = parse_ics(_calendar(start), None, part_id="1")
    assert (proposal.date, proposal.time, proposal.tz) == (datetime.date(2026, 10, 14), time, zone)


@pytest.mark.asyncio
async def test_london_invite_without_account_timezone_uses_outer_forward_offset(
    client, monkeypatch
):
    ctx = await setup_account(client, monkeypatch, "invite-review@fixture.example.org")
    await trust(ctx.user_id, "sender@clinic.example.org")
    patch_trust(monkeypatch)

    async def no_ai(*args):
        return []

    monkeypatch.setattr(process, "extract_free_text", no_ai)
    # The inner date is deliberately UTC: the outer forward's offset must win.
    msg = _mail(date="Wed, 30 Sep 2026 12:00:00 +0100")
    msg.set_content(
        "---------- Forwarded message ----------\nFrom: original@clinic.example.org\nDate: Wed, 30 Sep 2026 11:00:00 +0000\n\nInvite attached"
    )
    msg.add_attachment(
        _calendar("DTSTART:20261014T094000Z", "DTEND:20261014T101000Z"),
        maintype="text",
        subtype="calendar",
        filename="fixture.ics",
    )
    await deliver(msg.as_bytes(), ctx.address)
    assert await drain() == 1
    item = await only_item(ctx.user_id)
    assert item.status == InboundStatus.ready
    [proposal] = (await summary_of(item.id)).proposals
    assert (proposal.date, proposal.time, proposal.end_time, proposal.tz) == (
        datetime.date(2026, 10, 14),
        "10:40",
        "11:10",
        None,
    )
    response = await client.post(
        f"/families/{ctx.unit_id}/inbox/{item.id}/file",
        json={
            "member_id": ctx.self_id,
            "appointments": [{"proposal_id": proposal.proposal_id, "action": "add"}],
        },
        headers=auth(ctx.token),
    )
    assert response.status_code == 200
    [event_id] = response.json()["event_ids"]
    async with _db.SessionLocal() as session:
        event = await session.get(CalendarEvent, uuid.UUID(event_id))
        assert (event.scheduled_for, event.scheduled_time, event.timezone) == (
            datetime.date(2026, 10, 14),
            "10:40",
            None,
        )


def test_imap_recipient_cap_applies_across_bounded_header_values():
    values = [f"person{i}@fixture.example.org" for i in range(120)]
    raw = (
        "\r\n".join("To: " + ", ".join(values[i : i + 8]) for i in range(0, 120, 8)).encode()
        + b"\r\n\r\nbody"
    )
    assert imap.recipients_from_headers(raw) == values[:100]


@pytest.mark.asyncio
async def test_unlabelled_ai_proposals_keep_the_sidecar_string_timezone_contract(monkeypatch):
    from tests.test_inbound_appointments import _fake_ai

    calls = []
    monkeypatch.setattr(appointments, "llm_second_read_enabled", lambda: True)
    monkeypatch.setattr(
        appointments,
        "ai_service_client",
        _fake_ai({"appointments": [{"kind": "new", "date": "2026-10-14", "time": "10:40"}]}, calls),
    )
    [proposal] = await appointments.extract_free_text(
        "Synthetic appointment", datetime.date(2026, 9, 30), None
    )
    assert proposal.tz is None and proposal.time == "10:40"
    assert calls[1]["json"]["timezone"] == "UTC"


def test_explicit_utc_tzid_is_kept_without_an_account_timezone():
    [proposal] = parse_ics(
        _calendar("DTSTART;TZID=UTC:20261014T094000"),
        None,
        part_id="1",
        forwarded_at=datetime.datetime(
            2026, 9, 30, tzinfo=datetime.timezone(datetime.timedelta(hours=1))
        ),
    )
    assert (proposal.time, proposal.tz) == ("09:40", "UTC")


@pytest.mark.asyncio
async def test_ai_proposals_without_account_timezone_are_unlabelled(client, monkeypatch):
    ctx = await setup_account(client, monkeypatch, "ai-zone-review@fixture.example.org")
    await trust(ctx.user_id, "sender@clinic.example.org")
    patch_trust(monkeypatch)

    async def extract(text, reference, tz):
        return appointments.validate_items(
            [{"kind": "new", "date": "2026-10-14", "time": "10:40"}], reference, tz
        )

    monkeypatch.setattr(process, "extract_free_text", extract)
    await deliver(_mail(date="Wed, 30 Sep 2026 12:00:00 +0100").as_bytes(), ctx.address)
    await drain()
    [proposal] = (await summary_of((await only_item(ctx.user_id)).id)).proposals
    assert (proposal.time, proposal.tz) == ("10:40", None)


@pytest.mark.asyncio
@pytest.mark.parametrize("already_confirmed", [True, False])
async def test_obsolete_display_name_is_trusted_after_confirmation_or_always_accept(
    client, monkeypatch, already_confirmed
):
    ctx = await setup_account(client, monkeypatch, "sender-review@fixture.example.org")
    if already_confirmed:
        await trust(ctx.user_id, "jsmith@clinic.example.org")
    raw = _raw_from("Dr. J. Smith <jsmith@clinic.example.org>")
    signed, dnsfunc = dkim_sign(raw, domain="clinic.example.org")
    monkeypatch.setattr(process, "classify", functools.partial(classify, dnsfunc=dnsfunc))
    await deliver(signed, ctx.address)
    await drain()
    item = await only_item(ctx.user_id)
    if not already_confirmed:
        assert item.status == InboundStatus.held
        response = await client.post(
            f"/families/{ctx.unit_id}/inbox/{item.id}/accept",
            json={"always_trust": True},
            headers=auth(ctx.token),
        )
        assert response.status_code == 200
        async with _db.SessionLocal() as session:
            assert (
                await session.scalar(
                    select(TrustedSender.address).where(
                        TrustedSender.user_id == ctx.user_id,
                        TrustedSender.confirmed_at.is_not(None),
                    )
                )
                == "jsmith@clinic.example.org"
            )
        await drain()
        signed, dnsfunc = dkim_sign(raw + b"\r\nAnother delivery", domain="clinic.example.org")
        monkeypatch.setattr(process, "classify", functools.partial(classify, dnsfunc=dnsfunc))
        await deliver(signed, ctx.address)
        await drain()
    rows = await items(ctx.user_id)
    assert len(rows) == (1 if already_confirmed else 2)
    assert rows[-1].status == InboundStatus.ready
    assert rows[-1].sender_trust == SenderTrust.trusted


@pytest.mark.parametrize(
    "header",
    [
        "one@clinic.example.org\r\nFrom: two@clinic.example.org",
        "Group: one@clinic.example.org;",
        "one@clinic.example.org, two@clinic.example.org",
        "broken..local@clinic.example.org",
        "local@broken..org",
        "Dr. J. Smith <local.@clinic.example.org>",
        "Dr. J. Smith <local@clinic.example.org> extra",
        "No mailbox",
    ],
)
def test_from_parser_still_refuses_multiple_groups_and_invalid_addresses(header):
    assert from_address(_raw_from(header)) is None
    assert split_message(_raw_from(header), include_data=False).from_address is None


@pytest.mark.asyncio
async def test_always_accept_rechecks_the_raw_from_of_an_older_held_summary(client, monkeypatch):
    ctx = await setup_account(client, monkeypatch, "older-summary@fixture.example.org")
    await deliver(_raw_from("Group: one@clinic.example.org;"), ctx.address)
    await drain()
    item = await only_item(ctx.user_id)
    summary = await summary_of(item.id)
    # Simulate the old splitter's lenient summary on an already-held item.
    summary.from_address = "one@clinic.example.org"
    async with _db.SessionLocal() as session:
        row = await session.get(type(item), item.id)
        async with open_family_cipher(
            session, row.family_id, INBOUND_PRINCIPAL, reason="synthetic old summary"
        ) as cipher:
            row.summary_ciphertext = process.encrypt_summary(cipher, row, summary)
        await session.commit()
    response = await client.post(
        f"/families/{ctx.unit_id}/inbox/{item.id}/accept",
        json={"always_trust": True},
        headers=auth(ctx.token),
    )
    assert response.status_code == 422
    async with _db.SessionLocal() as session:
        assert (
            await session.scalar(
                select(TrustedSender.id).where(
                    TrustedSender.user_id == ctx.user_id, TrustedSender.confirmed_at.is_not(None)
                )
            )
            is None
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("binding_change", ["removed", "viewer", "moved"])
async def test_stale_binding_reads_off_without_mutation_and_enable_rebinds(
    client, monkeypatch, binding_change
):
    ctx = await setup_account(client, monkeypatch, "binding-review@fixture.example.org")
    other = await setup_account(client, monkeypatch, "active-family@fixture.example.org")
    async with _db.SessionLocal() as session:
        membership = await session.scalar(
            select(Membership).where(
                Membership.user_id == ctx.user_id, Membership.family_id == uuid.UUID(ctx.unit_id)
            )
        )
        if binding_change == "removed":
            await session.delete(membership)
            session.add(
                Membership(
                    user_id=ctx.user_id, family_id=uuid.UUID(other.unit_id), role=Role.member
                )
            )
        elif binding_change == "viewer":
            membership.role = Role.viewer
            session.add(
                Membership(
                    user_id=ctx.user_id, family_id=uuid.UUID(other.unit_id), role=Role.member
                )
            )
        else:
            membership.family_id = uuid.UUID(other.unit_id)
        await session.commit()
    response = await client.get("/me/inbound-address", headers=auth(ctx.token))
    assert response.status_code == 200
    assert (response.json()["enabled"], response.json()["address"]) == (False, None)
    async with _db.SessionLocal() as session:
        old = await session.scalar(
            select(InboundAddress).where(InboundAddress.user_id == ctx.user_id)
        )
        old_id = old.id
        assert old.enabled and old.disabled_at is None
    assert (await deliver(_mail().as_bytes(), ctx.address)).accepted == 0
    response = await client.post(
        "/me/inbound-address", json=await consent_body(client, ctx.token), headers=auth(ctx.token)
    )
    assert response.status_code == 200
    fresh = response.json()["address"]
    assert fresh != ctx.address and response.json()["enabled"]
    async with _db.SessionLocal() as session:
        old = await session.get(InboundAddress, old_id)
        new = await session.scalar(
            select(InboundAddress).where(
                InboundAddress.user_id == ctx.user_id, InboundAddress.enabled.is_(True)
            )
        )
        assert old.enabled is False and old.disabled_at is not None
        assert str(new.family_id) == other.unit_id
    assert (await deliver(_mail().as_bytes(), ctx.address)).accepted == 0
    assert (await deliver(_mail().as_bytes(), fresh)).accepted == 1


def test_eml_bad_from_header_does_not_erase_readable_body():
    raw = (
        b"From: a@b.c "
        + b"(" * 2000
        + b")" * 2000
        + b"\r\nSubject: Synthetic report\r\n\r\nHaemoglobin 14.2 g/dL\r\n"
    )
    text = extract_text("message/rfc822", "synthetic.eml", raw)
    assert "Haemoglobin 14.2 g/dL" in text
    assert "Subject: Synthetic report" in text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "subject",
    ["Fwd: #private x =?utf-8?b?A?=", "results =?utf-8?b?A?="],
    ids=["private-tag", "no-private-tag"],
)
async def test_undecodable_subject_is_structural_private_without_extraction_or_ai(
    client, monkeypatch, subject
):
    ctx = await setup_account(client, monkeypatch, "subject-review@fixture.example.org")
    await trust(ctx.user_id, "sender@clinic.example.org")
    patch_trust(monkeypatch)
    raw = forward_with_text_attachment(
        sender="sender@clinic.example.org", text="Synthetic attachment body"
    )
    # Set raw bytes: EmailMessage would quote/normalise the broken encoded word.
    raw = raw.replace(b"Subject: Fwd: Your results", ("Subject: " + subject).encode())
    calls = {"extract": 0, "ai": 0}
    modes = []
    real_split = process.split_isolated

    async def split(raw, *, include_data):
        modes.append(include_data)
        return await real_split(raw, include_data=include_data)

    async def extract(*args, **kwargs):
        calls["extract"] += 1
        return "Synthetic extracted text"

    async def ai(*args):
        calls["ai"] += 1
        return []

    monkeypatch.setattr(process, "split_isolated", split)
    monkeypatch.setattr(process, "extract_text_isolated", extract)
    monkeypatch.setattr(process, "extract_free_text", ai)
    await deliver(raw, ctx.address)
    await drain()
    item = await only_item(ctx.user_id)
    assert item.status == InboundStatus.ready
    assert calls == {"extract": 0, "ai": 0}
    assert modes == [False]
    assert item.is_private is True
    summary = await summary_of(item.id)
    assert summary.body_text == "" and summary.proposals == []


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", [None, "false", 0, 1, [], {}])
async def test_split_child_rejects_non_boolean_subject_flag(monkeypatch, flag):
    monkeypatch.setattr(get_settings(), "parser_sandbox", True)
    frame = result_to_json(
        split_message(plain_trusted_forward(sender="sender@clinic.example.org"), include_data=False)
    )
    frame["subject_undecodable"] = flag
    outcome = subprocess.CompletedProcess(
        [], 0, json.dumps({"ok": True, "result": frame}).encode(), b""
    )
    monkeypatch.setattr(split_sandbox, "_run_child", lambda *args, **kwargs: outcome)
    with pytest.raises(split_sandbox.SplitFailed, match="unusable frame"):
        await split_sandbox.split_isolated(b"fixture", include_data=False)


@pytest.mark.asyncio
async def test_split_child_rejects_missing_subject_flag(monkeypatch):
    monkeypatch.setattr(get_settings(), "parser_sandbox", True)
    frame = result_to_json(
        split_message(plain_trusted_forward(sender="sender@clinic.example.org"), include_data=False)
    )
    frame.pop("subject_undecodable", None)
    outcome = subprocess.CompletedProcess(
        [], 0, json.dumps({"ok": True, "result": frame}).encode(), b""
    )
    monkeypatch.setattr(split_sandbox, "_run_child", lambda *args, **kwargs: outcome)
    with pytest.raises(split_sandbox.SplitFailed, match="unusable frame"):
        await split_sandbox.split_isolated(b"fixture", include_data=False)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "subject",
    [
        b"=?utf-8?b?/w==?=",
        b"=?unknown-charset?q?fixture?=",
        b"=?utf-7?q?+2AA-?=",
    ],
    ids=["invalid-utf8", "unknown-charset", "surrogate"],
)
async def test_subject_decode_replacement_still_signals_private(subject):
    raw = b"From: sender@clinic.example.org\r\nSubject: " + subject + b"\r\n\r\nSynthetic body"
    result = await split_sandbox.split_isolated(raw, include_data=False)
    assert result.subject_undecodable is True
    assert result.body_text == ""
