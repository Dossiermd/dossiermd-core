"""Security emails are queued with their change and survive a stopped process."""

import asyncio
import json
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select, update

from app import db
from app.models.account_rescue import AccountRescueLink
from app.models.email_outbox import QueuedEmail
from app.models.user import User
from app.services import email_outbox as outbox
from app.services.email import MailTransportError
from app.services.security_mail import FIXED, RESCUE
from app.services.share_link import hash_token
from tests.account_takeover_support import RESCUE_LINK

pytestmark = pytest.mark.asyncio
EMAIL = "owner@example.com"


@pytest.fixture
async def user(client):
    async with db.SessionLocal() as session:
        row = User(email=EMAIL, password_hash="synthetic", display_name="Owner")
        session.add(row)
        await session.commit()
    return row


async def _queue(user, kind="passkey_added", **kwargs):
    async with db.SessionLocal() as session:
        await outbox.queue_email(session, kind, user_id=user.id, to=user.email, **kwargs)
        await session.commit()


async def _queue_rescue(user, kind, purpose, **facts):
    async with db.SessionLocal() as session:
        await outbox.queue_rescue_email(
            session,
            kind,
            await session.get(User, user.id),
            purpose,
            **facts,
        )
        await session.commit()


async def _queue_sign_in(user):
    await _queue_rescue(
        user,
        "new_device",
        "new_device",
        device="Old phone",
        ip_line="IP unavailable",
        when="2026-12-29 09:00 UTC",
    )


async def _rows():
    async with db.SessionLocal() as session:
        return list(await session.scalars(select(QueuedEmail)))


async def _due_now():
    async with db.SessionLocal() as session:
        await session.execute(
            update(QueuedEmail).values(next_attempt_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await session.commit()


async def test_a_queued_email_leaves_once(user, mail):
    await _queue(user)
    assert await outbox.send_due_emails() == 1
    assert [(m["to"], m["subject"], m["text"]) for m in mail.sent] == [
        (EMAIL, *FIXED["passkey_added"])
    ]
    assert await _rows() == [] and await outbox.send_due_emails() == 0


async def test_a_change_that_rolls_back_mails_nothing(user, mail):
    async with db.SessionLocal() as session:
        await outbox.queue_email(session, "passkey_added", user_id=user.id, to=EMAIL)
        await session.rollback()
        async with session.begin_nested() as inner:
            await outbox.queue_email(session, "passkey_added", user_id=user.id, to=EMAIL)
            await inner.rollback()
        await session.commit()
    await outbox.send_due_emails()
    assert mail.sent == []


async def test_an_email_whose_worker_died_goes_out_later(user, mail, monkeypatch):
    await _queue_sign_in(user)

    async def killed(*_):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(outbox, "_attempt", killed)
        with pytest.raises(KeyboardInterrupt):
            await outbox.send_due_emails()
    # Another worker leaves the row alone while the first may still be sending.
    assert await outbox.send_due_emails() == 0 and mail.sent == []
    await _due_now()
    assert await outbox.send_due_emails() == 1
    assert "Old phone" in mail.sent[0]["text"]


async def test_the_row_holds_no_secret_and_the_mailed_link_is_the_live_one(user, mail):
    await _queue_sign_in(user)
    [row] = await _rows()
    async with db.SessionLocal() as session:
        link = await session.scalar(select(AccountRescueLink))
        waiting = link.token_hash
    assert row.params == {
        "device": "Old phone",
        "ip_line": "IP unavailable",
        "when": "2026-12-29 09:00 UTC",
        "link": str(link.id),
    }
    assert "token" not in json.dumps(row.params) and waiting not in json.dumps(row.params)

    await outbox.send_due_emails()
    token = RESCUE_LINK.search(mail.sent[0]["text"]).group(1)
    async with db.SessionLocal() as session:
        live = await session.scalar(select(AccountRescueLink.token_hash))
    assert live == hash_token(token) != waiting


async def test_an_email_that_may_have_left_is_not_sent_again(user, mail, monkeypatch):
    await _queue_sign_in(user)
    sent = []

    class Unsure:
        async def send(self, *, to, subject, text):
            sent.append(RESCUE_LINK.search(text).group(1))
            raise MailTransportError("lost", uncertain=True)

    monkeypatch.setattr("app.services.email.get_email_sender", lambda: Unsure())
    assert await outbox.send_due_emails() == 1
    assert await _rows() == [] and len(sent) == 1
    async with db.SessionLocal() as session:
        assert await session.scalar(select(AccountRescueLink.token_hash)) == hash_token(sent[0])


async def test_a_mail_server_that_is_down_is_tried_again(user, mail, monkeypatch):
    await _queue(user)

    class Down:
        async def send(self, **_):
            raise ConnectionRefusedError

    with monkeypatch.context() as patch:
        patch.setattr("app.services.email.get_email_sender", lambda: Down())
        assert await outbox.send_due_emails() == 0
    [row] = await _rows()
    assert row.attempts == 1
    assert row.next_attempt_at.replace(tzinfo=UTC) > datetime.now(UTC) + timedelta(seconds=50)
    await _due_now()
    assert await outbox.send_due_emails() == 1 and len(mail.sent) == 1


async def test_a_refused_address_is_not_tried_again(user, mail, monkeypatch):
    await _queue(user)

    class Refuses:
        async def send(self, **_):
            raise MailTransportError("refused", uncertain=False, refused=True)

    monkeypatch.setattr("app.services.email.get_email_sender", lambda: Refuses())
    assert await outbox.send_due_emails() == 1 and await _rows() == []


async def test_a_spent_mail_budget_holds_back_only_the_warnings_that_must_arrive(
    user, mail, monkeypatch
):
    await _queue(user)
    await _queue_rescue(user, "email_changed", "email_change")

    async def spent(_):
        raise HTTPException(429, "later", headers={"Retry-After": "1200"})

    monkeypatch.setattr(outbox, "reserve_email", spent)
    assert await outbox.send_due_emails() == 1
    [row] = await _rows()
    assert (row.kind, row.attempts) == ("email_changed", 0)
    assert row.next_attempt_at.replace(tzinfo=UTC) > datetime.now(UTC) + timedelta(minutes=19)


async def test_an_old_email_is_dropped_only_once_tried(user, mail):
    await _queue(user)
    await _queue(user, "passkey_removed")
    async with db.SessionLocal() as session:
        await session.execute(
            update(QueuedEmail).values(created_at=datetime.now(UTC) - outbox.EMAIL_LIFE)
        )
        await session.execute(
            update(QueuedEmail).where(QueuedEmail.kind == "passkey_added").values(attempts=1)
        )
        await session.commit()
    await outbox.send_due_emails()  # the worker was down for a day: the untried one still goes
    assert await _rows() == [] and [m["subject"] for m in mail.sent] == [
        FIXED["passkey_removed"][0]
    ]


async def test_a_spent_link_gets_no_email(user, mail):
    await _queue_sign_in(user)
    async with db.SessionLocal() as session:
        await session.execute(update(AccountRescueLink).values(consumed_at=datetime.now(UTC)))
        await session.commit()
    await outbox.send_due_emails()
    assert await _rows() == [] and mail.sent == []


async def test_closing_the_login_does_not_silence_a_warning(user, mail):
    await _queue_rescue(user, "email_changed", "email_change")
    async with db.SessionLocal() as session:
        await session.execute(update(User).values(is_active=False))
        await session.commit()
    await outbox.send_due_emails()
    assert [m["subject"] for m in mail.sent] == ["Your DossierMD email was changed"]


async def test_runs_do_not_pile_up_behind_a_mail_server_that_hangs(user, mail, monkeypatch):
    from app.worker.main import send_queued_emails

    redis = SimpleNamespace(set=AsyncMock(return_value=None))  # another run holds the lock
    await _queue(user)
    assert await send_queued_emails({"redis": redis}) == 0 and len(await _rows()) == 1
    monkeypatch.setattr(outbox, "RUN_BUDGET_S", -1)
    assert await send_queued_emails({}) == 0 and len(await _rows()) == 1


async def test_the_warning_goes_to_the_address_of_the_time(user, mail):
    await _queue(user)
    async with db.SessionLocal() as session:
        await session.execute(update(User).values(email="thief@example.com"))
        await session.commit()
    await outbox.send_due_emails()
    assert [m["to"] for m in mail.sent] == [EMAIL]


async def test_one_bad_row_does_not_stop_the_next(user, mail):
    async with db.SessionLocal() as session:
        await outbox.queue_email(
            session, "new_device", user_id=user.id, to=EMAIL, params={"link": "not-an-id"}
        )
        await session.commit()
    await _queue(user)
    assert await outbox.send_due_emails() == 1 and len(mail.sent) == 1


async def test_an_unknown_kind_is_refused(user):
    assert not FIXED.keys() & RESCUE.keys()
    async with db.SessionLocal() as session:
        with pytest.raises(ValueError, match="unknown email kind"):
            await outbox.queue_email(session, "nope", user_id=uuid.uuid4(), to=EMAIL)


@pytest.mark.pg
async def test_two_workers_send_one_email_once_and_a_deleted_login_none(pg_client, monkeypatch):
    sent = []

    class Slow:
        async def send(self, *, to, **_):
            await asyncio.sleep(0.2)
            sent.append(to)

    monkeypatch.setattr("app.services.email.get_email_sender", lambda: Slow())
    kept, gone = (f"outbox-{uuid.uuid4().hex}@example.com" for _ in range(2))
    async with db.SessionLocal() as session:
        users = [User(email=e, password_hash="x", display_name="Owner") for e in (kept, gone)]
        session.add_all(users)
        await session.flush()
        for row in users:
            await outbox.queue_email(session, "passkey_added", user_id=row.id, to=row.email)
        await session.commit()
        await session.execute(delete(User).where(User.email == gone))
        await session.commit()
    await asyncio.gather(outbox.send_due_emails(), outbox.send_due_emails())
    assert sent.count(kept) == 1 and gone not in sent
