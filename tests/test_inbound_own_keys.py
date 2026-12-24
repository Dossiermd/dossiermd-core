# tests/test_inbound_own_keys.py
"""Email in for a family that holds its own keys: the worker reads each email from a copy sealed
to it alone, and whatever needs the family's keys waits for the signed-in owner."""

import datetime
import uuid

from sqlalchemy import select

from app import db as _db
from app.models.ai_job import AiJob
from app.models.inbound_mail import InboundMessage, InboundStatus
from app.models.schedule import CalendarEvent
from app.services import ai_queue
from app.services.inbound_mail import process, storage
from app.services.inbound_mail.retention import clear_stale_staging
from tests.inbound_mail_fixtures import ics_cancel, ics_request, plain_trusted_forward
from tests.inbound_mail_helpers import (
    auth,
    deliver,
    drain,
    items,
    only_item,
    patch_trust,
    setup_account,
    summary_of,
    trust,
)

SENDER = "maya@mail.example"
UID = "appt-own-keys@clinic.example"


async def _staged(message_id) -> bool:
    async with _db.SessionLocal() as session:
        column = InboundMessage.worker_staging_envelope
        return bool(await session.scalar(select(column).where(InboundMessage.id == message_id)))


async def test_a_held_private_email_can_be_accepted(client, monkeypatch):
    ctx = await setup_account(client, monkeypatch, "own-accept@example.com")
    await deliver(plain_trusted_forward(subject="#private results"), ctx.address)
    await drain()
    msg = await only_item(ctx.user_id)
    assert msg.status == InboundStatus.held and msg.is_private
    async with _db.SessionLocal() as session:  # it waited in the Inbox for three days
        row = await session.get(InboundMessage, msg.id)
        row.received_at -= datetime.timedelta(days=3)
        await session.commit()

    url = f"/families/{ctx.unit_id}/inbox/{msg.id}/accept"
    accepted = await client.post(url, json={}, headers=auth(ctx.token))
    assert accepted.status_code == 200, accepted.text
    async with _db.SessionLocal() as session:
        jobs = [job.payload for job in await session.scalars(select(AiJob))]
    assert all("_worker_ticket" not in payload for payload in jobs)  # the worker gets no key
    async with _db.SessionLocal() as session:
        assert await clear_stale_staging(session) == 0  # the clean-up leaves the new copy alone
        await session.commit()
    await drain()
    msg = await only_item(ctx.user_id)
    assert msg.status == InboundStatus.ready and msg.is_private
    assert not await _staged(msg.id)


async def test_a_private_email_that_failed_can_be_tried_again(client, monkeypatch):
    ctx = await setup_account(client, monkeypatch, "own-retry@example.com")
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    await deliver(plain_trusted_forward(sender=SENDER, subject="#private results"), ctx.address)

    async def broken(*_args, **_kwargs):
        raise RuntimeError("synthetic")

    with monkeypatch.context() as patch:
        patch.setattr(process, "split_isolated", broken)
        patch.setattr(ai_queue, "MAX_ATTEMPTS", 1)
        await drain()
    msg = await only_item(ctx.user_id)
    assert msg.status == InboundStatus.failed and not await _staged(msg.id)

    url = f"/families/{ctx.unit_id}/inbox/{msg.id}/retry"
    assert (await client.post(url, headers=auth(ctx.token))).status_code == 200
    await drain()
    assert (await only_item(ctx.user_id)).status == InboundStatus.ready


async def test_a_forwarded_appointment_is_read_and_matched_when_opened(client, monkeypatch):
    ctx = await setup_account(client, monkeypatch, "own-appointment@example.com")
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    inbox = f"/families/{ctx.unit_id}/inbox"

    await deliver(ics_request(sender=SENDER, uid=UID), ctx.address)
    await drain()
    booked = (await items(ctx.user_id))[-1]
    assert booked.status == InboundStatus.ready
    [proposal] = (await client.get(f"{inbox}/{booked.id}", headers=auth(ctx.token))).json()[
        "proposals"
    ]
    assert (proposal["kind"], proposal["match_event_id"]) == ("new", None)
    filed = await client.post(
        f"{inbox}/{booked.id}/file",
        json={
            "member_id": ctx.self_id,
            "appointments": [{"proposal_id": proposal["proposal_id"], "action": "add"}],
        },
        headers=auth(ctx.token),
    )
    assert filed.status_code == 200, filed.text
    [event_id] = filed.json()["event_ids"]

    await deliver(ics_cancel(sender=SENDER, uid=UID), ctx.address)
    await drain()
    cancelled = (await items(ctx.user_id))[-1]
    assert cancelled.status == InboundStatus.ready
    [stored] = (await summary_of(cancelled.id)).proposals
    assert stored.match_event_id is None
    [proposal] = (await client.get(f"{inbox}/{cancelled.id}", headers=auth(ctx.token))).json()[
        "proposals"
    ]
    assert (proposal["kind"], proposal["match_event_id"]) == ("cancel", event_id)
    filed = await client.post(
        f"{inbox}/{cancelled.id}/file",
        json={
            "member_id": ctx.self_id,
            "keep_email": False,
            "appointments": [
                {"proposal_id": proposal["proposal_id"], "action": "cancel", "event_id": event_id}
            ],
        },
        headers=auth(ctx.token),
    )
    assert filed.status_code == 200, filed.text
    events = (await client.get(f"/families/{ctx.unit_id}/events", headers=auth(ctx.token))).json()
    assert next(e for e in events if e["id"] == event_id)["status"] == "cancelled"


async def test_an_email_whose_file_is_gone_gets_a_clear_answer(client, monkeypatch):
    ctx = await setup_account(client, monkeypatch, "own-gone@example.com")
    await deliver(plain_trusted_forward(subject="results"), ctx.address)
    await drain()
    msg = await only_item(ctx.user_id)

    async def gone(*_args):
        return None

    monkeypatch.setattr(storage, "load_raw_ciphertext", gone)
    url = f"/families/{ctx.unit_id}/inbox/{msg.id}/accept"
    answer = await client.post(url, json={}, headers=auth(ctx.token))
    assert (answer.status_code, answer.json()["detail"]) == (
        409,
        "This email's file is missing, so it can't be read",
    )
    assert (await only_item(ctx.user_id)).status == InboundStatus.held


async def test_an_unreadable_appointment_does_not_block_the_email(client, monkeypatch):
    ctx = await setup_account(client, monkeypatch, "own-unreadable@example.com")
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    created = await client.post(
        f"/families/{ctx.unit_id}/events",
        json={"member_id": ctx.self_id, "scheduled_for": "2026-10-14", "title": "Asthma review"},
        headers=auth(ctx.token),
    )
    assert created.status_code == 201, created.text
    await deliver(ics_cancel(sender=SENDER, uid=UID), ctx.address)
    await drain()
    msg = await only_item(ctx.user_id)
    url = f"/families/{ctx.unit_id}/inbox/{msg.id}"
    opened = await client.get(url, headers=auth(ctx.token))
    assert opened.json()["proposals"][0]["match_event_id"] == created.json()["id"]

    async with _db.SessionLocal() as session:
        event = await session.get(CalendarEvent, uuid.UUID(created.json()["id"]))
        event.title_ciphertext = event.title_ciphertext[:-1] + bytes(
            [event.title_ciphertext[-1] ^ 1]
        )
        await session.commit()
    opened = await client.get(url, headers=auth(ctx.token))
    assert opened.status_code == 200, opened.text
    assert opened.json()["proposals"][0]["match_event_id"] is None
