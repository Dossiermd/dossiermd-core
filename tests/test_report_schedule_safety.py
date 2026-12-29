"""A create retry keeps its one schedule; cron sends only committed, current links."""

import asyncio
import datetime
import uuid

import pytest
from sqlalchemy import delete, event, select, text, update
from sqlalchemy.exc import OperationalError

from app import db
from app.models.audit import AuditAction, AuditLog
from app.models.family import Family, FamilyMember
from app.models.idempotency import IdempotencyKey
from app.models.outward import OutwardBlob, ReportScheduleRun
from app.models.report import ProfileShareLink, ReportSchedule
from app.security.locks import FamilyKeyChangeRunning
from app.services import report_schedule
from app.services.instance_settings import DEMO_KEY, set_setting
from app.services.units import ACCESS_PAUSED_STATUS
from tests.report_review_cases import (  # noqa: F401 — enforced_mode is a fixture
    enforced_mode,
    reviewed_template,
)
from tests.schedule_helpers import prepare_run, ready_to_send, set_schedule_password
from tests.test_breakglass import _connect, _register
from tests.test_share_links import _auth, _ctx
from tests.test_share_password_email import _run, _schedule

pytestmark = pytest.mark.usefixtures("enforced_mode")

PASSWORD_SET = "Password set. Future links use the new password."  # noqa: S105 — UI copy
PAUSED = "Set a password to resume sending this schedule."


async def _make_due(schedule_id, *, now=None):
    async with db.SessionLocal() as session:
        schedule = await session.get(ReportSchedule, uuid.UUID(schedule_id))
        schedule.next_run_at = (now or datetime.datetime.now(datetime.UTC)) - datetime.timedelta(
            days=1
        )
        await session.commit()


async def _only_these_schedules(*schedule_ids):
    """The sweep sends EVERY due schedule, and the PG lane's database keeps every earlier test's:
    switch the others off so a count below is this test's own."""
    async with db.SessionLocal() as session:
        await session.execute(
            update(ReportSchedule)
            .where(ReportSchedule.id.not_in([uuid.UUID(i) for i in schedule_ids]))
            .values(active=False)
        )
        await session.commit()


async def test_cron_freezes_connected_families_before_schedule_mutation(client, mail, monkeypatch):
    monkeypatch.setattr("app.services.email.get_email_sender", lambda: mail)
    token, fid, mid = await _ctx(client, "freeze-schedule@example.com")
    other_token, other_fid, _ = await _register(client, "freeze-connected@example.com")
    await _connect(client, token, fid, other_token, other_fid)
    created = await _schedule(client, token, fid, mid)
    await _make_due(created["id"])
    expected = {uuid.UUID(fid), uuid.UUID(other_fid)}
    observed = []
    async with db.SessionLocal() as session:

        def check_first_row_lock(state):
            if getattr(state.statement, "_for_update_arg", None) is not None and not observed:
                frozen = session.info.get("login_family_locks")
                assert frozen is not None, "freeze the complete set before the schedule row lock"
                assert frozen[0] is session.sync_session.get_transaction()
                assert expected <= frozen[1]
                assert not session.new and not session.dirty and not session.deleted
                observed.append(True)

        event.listen(session.sync_session, "do_orm_execute", check_first_row_lock)
        assert await report_schedule.send_due_report_schedules(session) == 1
    assert observed
    await mail.flush()
    messages = mail.to("recipient@example.com")
    assert len(messages) == 1
    async with db.SessionLocal() as session:
        link = (await session.scalars(select(ProfileShareLink))).one()
        schedule = await session.get(ReportSchedule, uuid.UUID(created["id"]))
        assert link.family_id == uuid.UUID(fid) and link.member_id == uuid.UUID(mid)
        assert link.auth_verifier == schedule.auth_verifier
        assert schedule.last_status == "sent"
        assert schedule.last_run_at is not None
        assert report_schedule._aware(schedule.next_run_at) > report_schedule._aware(
            schedule.last_run_at
        )


@pytest.mark.parametrize("key_change", [False, True])
async def test_cron_continues_after_retryable_family_freeze_timeout(
    client, mail, monkeypatch, key_change
):
    from app.services.inbound_mail import retention

    monkeypatch.setattr("app.services.email.get_email_sender", lambda: mail)
    token, fid, mid = await _ctx(client, "freeze-timeout@example.com")
    created = [await _schedule(client, token, fid, mid) for _ in range(2)]
    for row in created:
        await _make_due(row["id"])
    acquire = retention.acquire_family_crypto_lock
    failed = False

    class LockTimeout(Exception):
        sqlstate = "55P03"

    async def timeout_once(session, family_id, **kwargs):
        nonlocal failed
        if not failed:
            failed = True
            if key_change:
                raise FamilyKeyChangeRunning()
            raise OperationalError("synthetic lock timeout", {}, LockTimeout())
        return await acquire(session, family_id, **kwargs)

    monkeypatch.setattr(retention, "acquire_family_crypto_lock", timeout_once)
    async with db.SessionLocal() as session:
        assert await report_schedule.send_due_report_schedules(session) == 1
        assert failed and not session.in_transaction()
    async with db.SessionLocal() as session:
        schedules = list((await session.scalars(select(ReportSchedule))).all())
        assert sorted(row.last_status for row in schedules) == [PASSWORD_SET, "sent"]
        assert len((await session.scalars(select(ProfileShareLink))).all()) == 1
        # The skipped occurrence remains due and can send on the next sweep.
        assert await report_schedule.send_due_report_schedules(session) == 1
    await mail.flush()
    assert len(mail.to("recipient@example.com")) == 2


async def test_a_new_schedule_sends_nothing_before_it_has_a_password(client, mail, monkeypatch):
    monkeypatch.setattr("app.services.email.get_email_sender", lambda: mail)
    token, fid, mid = await _ctx(client, "old-schedule@example.com")
    created = await _schedule(client, token, fid, mid, ready=False)
    assert created["password_set"] is False
    assert created["last_status"] == PAUSED
    async with db.SessionLocal() as session:
        row = await session.get(ReportSchedule, uuid.UUID(created["id"]))
        assert row.auth_verifier is None
    await mail.flush()
    mail.sent.clear()
    assert await _run(created["id"]) == 0
    assert mail.sent == []
    async with db.SessionLocal() as session:
        assert (await session.scalars(select(ProfileShareLink))).all() == []


@pytest.mark.parametrize(
    "password_set,status,expected",
    [
        (False, "", PAUSED),
        (False, "sent", PAUSED),
        (
            False,
            "Recipient changed. Set a new password to resume sending.",
            "Recipient changed. Set a new password to resume sending.",
        ),
        (False, "template or person no longer exists", "template or person no longer exists"),
        (False, ACCESS_PAUSED_STATUS, ACCESS_PAUSED_STATUS),
        (
            False,
            "Paused: the person is being deleted.",
            "Paused: the person is being deleted.",
        ),
        (False, PAUSED, PAUSED),
        (True, "sent", "sent"),
    ],
)
async def test_schedule_output_has_one_server_pause_explanation(
    client, password_set, status, expected
):
    token, fid, mid = await _ctx(client, "pause-explanation@example.com")
    created = await _schedule(
        client, token, fid, mid, ready=password_set, key="pause-explanation-0001"
    )
    async with db.SessionLocal() as session:
        row = await session.get(ReportSchedule, uuid.UUID(created["id"]))
        row.last_status = status
        await session.commit()
    url = f"/families/{fid}/report-schedules"
    listed = await client.get(url, headers=_auth(token))
    assert listed.status_code == 200, listed.text
    assert listed.json()[0]["last_status"] == expected
    assert listed.json()[0]["password_set"] is password_set
    if not password_set:
        replay = await client.post(
            url,
            json={
                "template_id": created["template_id"],
                "recipient_email": created["recipient_email"],
                "cadence": created["cadence"],
            },
            headers={**_auth(token), "Idempotency-Key": "pause-explanation-0001"},
        )
        assert replay.status_code == 201, replay.text
        assert replay.json()["last_status"] == expected


async def test_invalid_create_body_does_not_reserve_key_and_corrected_replay_creates_once(client):
    token, fid, mid = await _ctx(client, "validation-retry@example.com")
    template = await reviewed_template(
        client,
        fid,
        {"member_id": mid, "name": "Weekly summary", "sections": ["profile"]},
        _auth(token),
    )
    assert template.status_code == 201, template.text
    key = "report-validation-retry-0001"
    headers = {**_auth(token), "Idempotency-Key": key}
    url = f"/families/{fid}/report-schedules"
    body = {
        "template_id": template.json()["id"],
        "recipient_email": "bad address@",
        "cadence": "weekly",
    }
    for _ in range(2):
        refused = await client.post(url, json=body, headers=headers)
        assert refused.status_code == 422, refused.text
        # The clients map exactly this location to the inline field error.
        assert any(
            issue["loc"] == ["body", "recipient_email"] for issue in refused.json()["detail"]
        )
        async with db.SessionLocal() as session:
            keys = (
                await session.scalars(select(IdempotencyKey).where(IdempotencyKey.key == key))
            ).all()
            assert keys == []
            assert (await session.scalars(select(ReportSchedule))).all() == []

    body["recipient_email"] = "corrected@example.com"
    created = await client.post(url, json=body, headers=headers)
    assert created.status_code == 201, created.text
    replay = await client.post(url, json=body, headers=headers)
    assert replay.status_code == 201, replay.text
    assert replay.json()["id"] == created.json()["id"]
    async with db.SessionLocal() as session:
        schedules = (await session.scalars(select(ReportSchedule))).all()
        assert len(schedules) == 1
        assert str(schedules[0].id) == created.json()["id"]
        receipt = (
            await session.scalars(select(IdempotencyKey).where(IdempotencyKey.key == key))
        ).one()
        assert receipt.resource_id == schedules[0].id


async def test_failed_create_rolls_back_schedule_reservation(client, monkeypatch):
    from app.api import reports

    token, fid, mid = await _ctx(client, "schedule-reservation-rollback@example.com")
    template = await reviewed_template(
        client, fid, {"member_id": mid, "name": "Summary", "sections": ["profile"]}, _auth(token)
    )
    assert template.status_code == 201, template.text
    key = "report-reservation-rollback-0001"
    headers = {**_auth(token), "Idempotency-Key": key}
    url = f"/families/{fid}/report-schedules"
    body = {
        "template_id": template.json()["id"],
        "recipient_email": "recipient@example.com",
        "cadence": "weekly",
    }

    async def fail_after_reserve(*args, **kwargs):
        raise RuntimeError("schedule creation failed")

    with monkeypatch.context() as patch:
        patch.setattr(reports, "record_audit", fail_after_reserve)
        failed = await client.post(url, json=body, headers=headers)
        assert failed.status_code == 500
        assert failed.json() == {"detail": "Internal Server Error"}
    async with db.SessionLocal() as session:
        assert (
            await session.scalar(select(IdempotencyKey.id).where(IdempotencyKey.key == key)) is None
        )
        assert await session.scalar(select(ReportSchedule.id)) is None
    corrected = await client.post(url, json=body, headers=headers)
    assert corrected.status_code == 201, corrected.text


async def test_a_create_retry_returns_the_same_schedule_and_keeps_its_password(client):
    token, fid, mid = await _ctx(client, "retry-schedule@example.com")
    created = await _schedule(client, token, fid, mid, key="report-retry-0001")
    async with db.SessionLocal() as session:
        before = (await session.get(ReportSchedule, uuid.UUID(created["id"]))).auth_verifier
    replay = await client.post(
        f"/families/{fid}/report-schedules",
        json={
            "template_id": created["template_id"],
            "recipient_email": "changed-retry@example.com",
            "cadence": "weekly",
        },
        headers={**_auth(token), "Idempotency-Key": "report-retry-0001"},
    )
    assert replay.status_code == 201, replay.text
    replayed = replay.json()
    assert replayed["id"] == created["id"]
    assert replayed["password_set"] is True
    assert replayed["recipient_email"] == created["recipient_email"]
    async with db.SessionLocal() as session:
        schedule = (await session.scalars(select(ReportSchedule))).one()
        assert schedule.auth_verifier == before


async def test_deleted_schedule_retry_does_not_create_another(client):
    token, fid, mid = await _ctx(client, "deleted-retry@example.com")
    created = await _schedule(client, token, fid, mid, key="report-deleted-0001")
    url = f"/families/{fid}/report-schedules"
    assert (await client.delete(f"{url}/{created['id']}", headers=_auth(token))).status_code == 204
    replay = await client.post(
        url,
        json={
            "template_id": created["template_id"],
            "recipient_email": "recipient@example.com",
            "cadence": "weekly",
        },
        headers={**_auth(token), "Idempotency-Key": "report-deleted-0001"},
    )
    assert replay.status_code == 404
    assert (await client.get(url, headers=_auth(token))).json() == []


@pytest.mark.parametrize("change", ["auth_verifier", "active", "next_run_at"])
async def test_cron_refreshes_changes_after_due_query(client, monkeypatch, change):
    token, fid, mid = await _ctx(client, "refresh-schedule@example.com")
    created = await _schedule(client, token, fid, mid)
    await _make_due(created["id"])
    new_verifier = b"\x02" * 32
    values = {
        "auth_verifier": new_verifier,
        "active": False,
        "next_run_at": datetime.datetime.now(datetime.UTC) + datetime.timedelta(days=7),
    }
    monkeypatch.setattr(report_schedule, "send_link_email", _sent)
    async with db.SessionLocal() as session:
        # Keep the old ORM instance alive to exercise populate_existing as well.
        stale = await session.get(ReportSchedule, uuid.UUID(created["id"]))
        execute = session.execute
        changed = False

        async def after_due_query(statement, *args, **kwargs):
            nonlocal changed
            result = await execute(statement, *args, **kwargs)
            if not changed:
                changed = True
                async with db.SessionLocal() as writer:
                    await writer.execute(
                        update(ReportSchedule)
                        .where(ReportSchedule.id == stale.id)
                        .values(**{change: values[change]})
                    )
                    await writer.commit()
            return result

        monkeypatch.setattr(session, "execute", after_due_query)
        assert await report_schedule.send_due_report_schedules(session) == (
            change == "auth_verifier"
        )
        await session.commit()
    async with db.SessionLocal() as session:
        links = (await session.scalars(select(ProfileShareLink))).all()
        if change == "auth_verifier":
            assert len(links) == 1
            assert links[0].auth_verifier == new_verifier
        else:
            assert links == []


async def _sent(**kwargs):
    return True


@pytest.mark.parametrize("delivery", ["uncertain", "failed"])
async def test_schedule_uncertainty_advances_but_definite_failure_retries(
    client, monkeypatch, delivery
):
    from unittest.mock import AsyncMock

    from app.services import email, email_budgets

    token, fid, mid = await _ctx(client, "mail-state-schedule@example.com")
    created = await _schedule(client, token, fid, mid)
    await _make_due(created["id"])
    sender = AsyncMock()
    sender.send.side_effect = (
        ConnectionError() if delivery == "uncertain" else ConnectionRefusedError()
    )
    monkeypatch.setattr(email, "get_email_sender", lambda: sender)
    now = report_schedule._now()
    async with db.SessionLocal() as session:
        assert await report_schedule.send_due_report_schedules(session, now=now) == 0
    async with db.SessionLocal() as session:
        row = await session.get(ReportSchedule, uuid.UUID(created["id"]))
        assert (report_schedule._aware(row.next_run_at) > now) is (delivery == "uncertain")
        if delivery == "uncertain":
            assert row.last_status == "Link created; email delivery unconfirmed."
    charged = {k: v for k, v in email_budgets._console_store.values.items() if ":event:" not in k}
    sender.send.side_effect = None
    async with db.SessionLocal() as session:
        assert await report_schedule.send_due_report_schedules(session, now=now) == int(
            delivery == "failed"
        )
    assert sender.send.await_count == (1 if delivery == "uncertain" else 2)
    assert {
        k: v for k, v in email_budgets._console_store.values.items() if ":event:" not in k
    } == charged


async def _refused(**kwargs):
    kwargs["reservation"].refused = True
    return False


async def _outage(**kwargs):
    return False


async def _daily_sweep(schedule_id, monkeypatch, now, send):
    monkeypatch.setattr(report_schedule, "send_link_email", send)
    async with db.SessionLocal() as session:
        sent = await report_schedule.send_due_report_schedules(session, now=now)
    async with db.SessionLocal() as session:
        row = await session.get(ReportSchedule, uuid.UUID(schedule_id))
        links = (await session.scalars(select(ProfileShareLink))).all()
        return sent, row, links


async def test_a_refused_address_stops_retrying_and_moves_to_the_next_date(client, monkeypatch):
    token, fid, mid = await _ctx(client, "refused-schedule@example.com")
    created = await _schedule(client, token, fid, mid)
    now = report_schedule._now()
    await _make_due(created["id"], now=now)
    run_at = now - datetime.timedelta(days=1)
    day = datetime.timedelta(days=1)
    for attempt in (1, 2):
        sent, row, links = await _daily_sweep(created["id"], monkeypatch, now, _refused)
        assert sent == 0 and len(links) == attempt
        assert report_schedule._aware(row.next_run_at) == run_at
        assert row.last_status == report_schedule.DELIVERY_RETRY_STATUS
        now += day
    # The last attempt gives up on this run: next cadence date, every unsent link revoked.
    sent, row, links = await _daily_sweep(created["id"], monkeypatch, now, _refused)
    next_at = report_schedule.next_run_after(run_at, row.cadence)
    assert sent == 0 and len(links) == 3 and all(link.revoked_at for link in links)
    assert row.active and report_schedule._aware(row.next_run_at) == next_at
    assert row.last_status == report_schedule.DELIVERY_SKIPPED_STATUS
    _, _, links = await _daily_sweep(created["id"], monkeypatch, now + day, _refused)
    assert len(links) == 3, "a skipped run must not be tried again"
    # A device seals a new copy for the next date.
    await prepare_run(client, _auth(token), fid, created["id"])
    # The next date starts a fresh set of attempts, and a delivery clears the count.
    _, row, _ = await _daily_sweep(created["id"], monkeypatch, next_at, _refused)
    assert row.last_status == report_schedule.DELIVERY_RETRY_STATUS and row.delivery_failures == 1
    sent, row, _ = await _daily_sweep(created["id"], monkeypatch, next_at + day, _sent)
    assert sent == 1 and row.last_status == "sent" and row.delivery_failures == 0


async def test_a_relay_outage_never_skips_a_report(client, monkeypatch):
    token, fid, mid = await _ctx(client, "outage-schedule@example.com")
    created = await _schedule(client, token, fid, mid)
    now = report_schedule._now()
    await _make_due(created["id"], now=now)
    for _ in range(report_schedule.MAX_DELIVERY_ATTEMPTS + 1):
        _, row, _ = await _daily_sweep(created["id"], monkeypatch, now, _outage)
        assert row.delivery_failures == 0
        assert row.last_status == report_schedule.DELIVERY_RETRY_STATUS
    assert (await _daily_sweep(created["id"], monkeypatch, now, _sent))[0] == 1


@pytest.mark.parametrize("edit", ["cadence", "password"])
async def test_editing_a_schedule_gives_its_email_fresh_attempts(client, monkeypatch, edit):
    token, fid, mid = await _ctx(client, "refused-edit@example.com")
    created = await _schedule(client, token, fid, mid)
    now = report_schedule._now()
    await _make_due(created["id"], now=now)
    for _ in range(2):
        _, row, _ = await _daily_sweep(created["id"], monkeypatch, now, _refused)
    assert row.delivery_failures == 2
    url = f"/families/{fid}/report-schedules/{created['id']}"
    if edit == "cadence":
        edited = await client.patch(url, json={"cadence": "monthly"}, headers=_auth(token))
        assert edited.status_code == 200, edited.text
    else:
        await set_schedule_password(client, _auth(token), fid, created["id"])
    async with db.SessionLocal() as session:
        row = await session.get(ReportSchedule, uuid.UUID(created["id"]))
        assert row.delivery_failures == 0


async def test_a_cadence_edited_during_a_refused_send_keeps_its_new_date(client, monkeypatch):
    token, fid, mid = await _ctx(client, "refused-race@example.com")
    created = await _schedule(client, token, fid, mid)
    now = report_schedule._now()
    await _make_due(created["id"], now=now)

    async def edited_while_sending(**kwargs):
        edited = await client.patch(
            f"/families/{fid}/report-schedules/{created['id']}",
            json={"cadence": "monthly"},
            headers=_auth(token),
        )
        assert edited.status_code == 200, edited.text
        return await _refused(**kwargs)

    _, row, links = await _daily_sweep(created["id"], monkeypatch, now, edited_while_sending)
    assert report_schedule._aware(row.next_run_at) > now + datetime.timedelta(days=27)
    assert row.delivery_failures == 0 and links[0].revoked_at is not None


@pytest.mark.parametrize("ok", [True, False])
async def test_cron_sends_after_commit_and_audits_real_link_id(client, monkeypatch, ok):
    token, fid, mid = await _ctx(client, "commit-schedule@example.com")
    created = await _schedule(client, token, fid, mid)
    await _make_due(created["id"])
    async with db.SessionLocal() as session:
        commit = session.commit
        commits = 0

        async def counted_commit():
            nonlocal commits
            await commit()
            commits += 1

        async def send(**kwargs):
            assert commits >= 1, "email preceded the link transaction's commit"
            assert not session.in_transaction(), (
                "the schedule transaction must be released before admission"
            )
            async with kwargs["egress_guard"]() as allowed:
                assert allowed, "the actual send must obtain fresh source/family authority"
            assert not session.info.get("crypto_target_locked"), "email held a row lock"
            async with db.SessionLocal() as reader:
                row = await reader.get(ReportSchedule, uuid.UUID(created["id"]))
                assert row.last_status == "Link created; email delivery unconfirmed."
            return ok

        monkeypatch.setattr(session, "commit", counted_commit)
        monkeypatch.setattr(report_schedule, "send_link_email", send)
        assert await report_schedule.send_due_report_schedules(session) == int(ok)
        assert commits == 4  # discovery, intent, release preflight locks, delivery outcome
        assert not session.in_transaction()
    async with db.SessionLocal() as session:
        link = (await session.scalars(select(ProfileShareLink))).one()
        audits = (
            await session.scalars(
                select(AuditLog).where(AuditLog.action == AuditAction.report_schedule_send)
            )
        ).all()
        assert len(audits) == 2
        assert all(str(link.id) in audit.evidence_ids for audit in audits)
        assert all(audit.reason == "Action recorded." for audit in audits)
        row = await session.get(ReportSchedule, uuid.UUID(created["id"]))
        assert row.last_status == ("sent" if ok else report_schedule.DELIVERY_RETRY_STATUS)
        assert (link.revoked_at is None) is ok


class _Killed(BaseException):
    """The worker process dies here: nothing after it runs."""


async def _killed_sweep(monkeypatch, now, *, at):
    """One sweep that dies ``before`` the send, while the mail server reads the ``body``, or
    ``after`` the mail server took the email. Returns the sender."""
    from unittest.mock import AsyncMock

    from app.services import email

    sender = AsyncMock()
    if at == "body":
        sender.send.side_effect = _Killed()
    monkeypatch.setattr(email, "get_email_sender", lambda: sender)
    lock = report_schedule.acquire_family_crypto_lock
    calls = 0

    async def dying_lock(session, family_id, **kwargs):
        nonlocal calls
        calls += 1
        if calls == {"before": 1, "body": 0, "after": 2}[at]:
            raise _Killed()
        return await lock(session, family_id, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(report_schedule, "acquire_family_crypto_lock", dying_lock)
        async with db.SessionLocal() as session:
            with pytest.raises(_Killed):
                await report_schedule.send_due_report_schedules(session, now=now)
            await session.rollback()
    sender.send.side_effect = None
    return sender


async def _recover(now):
    async with db.SessionLocal() as session:
        return await report_schedule.send_due_report_schedules(
            session, now=now, interrupted_only=True
        )


async def _schedule_state(schedule_id):
    async with db.SessionLocal() as session:
        row = await session.get(ReportSchedule, uuid.UUID(schedule_id))
        links = list(await session.scalars(select(ProfileShareLink)))
        audits = list(
            await session.scalars(
                select(AuditLog).where(AuditLog.action == AuditAction.report_schedule_send)
            )
        )
        runs = list(await session.scalars(select(ReportScheduleRun)))
        return row, links, audits, runs


@pytest.mark.parametrize("at", ["before", "body", "after"])
async def test_a_worker_killed_around_the_send_loses_no_report_and_repeats_none(
    client, monkeypatch, at
):
    token, fid, mid = await _ctx(client, f"killed-{at}@example.com")
    created = await _schedule(client, token, fid, mid)
    now = report_schedule._now()
    await _make_due(created["id"], now=now)
    run_at = now - datetime.timedelta(days=1)
    sender = await _killed_sweep(monkeypatch, now, at=at)
    assert sender.send.await_count == (0 if at == "before" else 1)

    # Another worker may still be sending: a pass right after touches nothing.
    assert await _recover(now + datetime.timedelta(minutes=5)) == 0
    row, links, audits, _ = await _schedule_state(created["id"])
    assert len(links) == len(audits) == 1 and links[0].revoked_at is None

    later = now + datetime.timedelta(hours=1)
    assert await _recover(later) == int(at == "before")
    assert sender.send.await_count == 1
    row, links, audits, runs = await _schedule_state(created["id"])
    assert row.active
    assert report_schedule._aware(row.next_run_at) == report_schedule.next_run_after(
        run_at, row.cadence
    )
    assert row.last_status == (report_schedule.UNCONFIRMED_STATUS if at == "body" else "sent")
    live = [link for link in links if link.revoked_at is None]
    assert len(links) == (2 if at == "before" else 1) and len(live) == 1
    assert [(run.state, run.link_id) for run in runs] == [("sent", live[0].id)]
    # The intent, then the outcome; a new link has its own intent.
    assert len(audits) == (3 if at == "before" else 2)
    assert sum(str(live[0].id) in audit.evidence_ids for audit in audits) == 2

    assert await _recover(later + datetime.timedelta(hours=1)) == 0  # settled once
    assert len((await _schedule_state(created["id"]))[2]) == len(audits)


async def test_the_recovery_pass_starts_no_new_send_and_no_early_retry(client, monkeypatch):
    token, fid, mid = await _ctx(client, "recovery-only@example.com")
    created = await _schedule(client, token, fid, mid)
    now = report_schedule._now()
    await _make_due(created["id"], now=now)
    hour = datetime.timedelta(hours=1)
    monkeypatch.setattr(report_schedule, "send_link_email", _sent)
    assert await _recover(now) == 0
    _, row, links = await _daily_sweep(created["id"], monkeypatch, now, _refused)
    assert row.last_run_at is None and len(links) == 1
    monkeypatch.setattr(report_schedule, "send_link_email", _sent)
    assert await _recover(now + hour) == 0  # a refused email waits for the daily run
    # A worker killed in the retry keeps the count of refusals.
    await _killed_sweep(monkeypatch, now, at="before")
    assert (await _schedule_state(created["id"]))[0].delivery_failures == 1
    await _make_due(created["id"], now=now)
    async with db.SessionLocal() as session:
        await session.execute(update(ReportSchedule).values(last_run_at=None))
        await session.commit()
    await prepare_run(client, _auth(token), fid, created["id"])
    assert (await _daily_sweep(created["id"], monkeypatch, now + hour, _sent))[0] == 1


async def test_recovery_never_sends_a_copy_sealed_under_a_replaced_password(client, monkeypatch):
    token, fid, mid = await _ctx(client, "killed-password@example.com")
    created = await _schedule(client, token, fid, mid)
    now = report_schedule._now()
    await _make_due(created["id"], now=now)
    sender = await _killed_sweep(monkeypatch, now, at="before")
    await set_schedule_password(client, _auth(token), fid, created["id"])
    assert await _recover(now + datetime.timedelta(hours=1)) == 0
    row, links, _, _ = await _schedule_state(created["id"])
    assert sender.send.await_count == 1  # only the notice that no device has prepared it
    assert len(links) == 1 and links[0].revoked_at is None
    assert row.last_status == report_schedule.NOT_PREPARED_STATUS


@pytest.mark.parametrize("case", ["revoked", "swept", "deleted", "a day later"])
async def test_recovery_moves_on_when_the_email_must_not_go_again(client, monkeypatch, case):
    """A link someone revoked, or a send so old that no mail event says it never left."""
    token, fid, mid = await _ctx(client, "killed-settled@example.com")
    created = await _schedule(client, token, fid, mid)
    now = report_schedule._now()
    await _make_due(created["id"], now=now)
    sender = await _killed_sweep(monkeypatch, now, at="before")
    async with db.SessionLocal() as session:
        if case in ("revoked", "swept"):
            await session.execute(update(ProfileShareLink).values(revoked_at=now))
        if case == "swept":  # the sweep deletes a revoked link's copy, and the run with it
            await session.execute(delete(ReportScheduleRun))
        elif case == "deleted":  # "Clear share history" deletes a revoked link
            await session.execute(update(ReportScheduleRun).values(link_id=None))
            await session.execute(delete(ProfileShareLink))
        await session.commit()
    later = now + datetime.timedelta(hours=25 if case == "a day later" else 1)
    assert await _recover(later) == 0
    row, links, audits, _ = await _schedule_state(created["id"])
    assert sender.send.await_count == 0 and len(audits) == 2
    assert [link.revoked_at is None for link in links] == {
        "revoked": [False],
        "swept": [False],
        "deleted": [],
        "a day later": [True],
    }[case]
    assert row.active and report_schedule._aware(row.next_run_at) > later
    assert row.last_status == report_schedule.UNCONFIRMED_STATUS


async def test_settling_an_old_send_keeps_a_later_date_due(client, monkeypatch):
    token, fid, mid = await _ctx(client, "killed-long-stop@example.com")
    created = await _schedule(client, token, fid, mid)
    now = report_schedule._now()
    await _make_due(created["id"], now=now)
    await _killed_sweep(monkeypatch, now, at="before")
    later = now + datetime.timedelta(days=9)
    assert await _recover(later) == 0
    row, _, _, _ = await _schedule_state(created["id"])
    assert now < report_schedule._aware(row.next_run_at) < later


async def _start_upload(now) -> uuid.UUID:
    """A device reserves a newer copy and has not finished uploading it."""
    async with db.SessionLocal() as session:
        run = (await session.scalars(select(ReportScheduleRun))).one()
        sent = await session.get(OutwardBlob, run.blob_id)
        blob = OutwardBlob(
            family_id=sent.family_id,
            purpose=sent.purpose,
            state="reserved",
            flags=sent.flags,
            as_of=sent.as_of,
            expires_at=sent.expires_at,
            lease_expires_at=now + datetime.timedelta(minutes=10),
        )
        session.add(blob)
        await session.flush()
        session.add(
            ReportScheduleRun(
                schedule_id=run.schedule_id,
                family_id=run.family_id,
                run_for=run.run_for,
                blob_id=blob.id,
                state="reserved",
            )
        )
        await session.commit()
        return blob.id


async def test_recovery_waits_for_a_device_that_is_uploading(client, monkeypatch):
    token, fid, mid = await _ctx(client, "killed-upload@example.com")
    created = await _schedule(client, token, fid, mid)
    now = report_schedule._now()
    await _make_due(created["id"], now=now)
    sender = await _killed_sweep(monkeypatch, now, at="before")
    blob_id = await _start_upload(now)
    hour = datetime.timedelta(hours=1)
    assert await _recover(now + hour) == 0
    row, links, _, _ = await _schedule_state(created["id"])
    assert report_schedule._interrupted(row) and links[0].revoked_at is None
    assert sender.send.await_count == 0  # nobody is told that no device prepared it
    async with db.SessionLocal() as session:  # the upload never finished
        await session.execute(
            update(OutwardBlob).where(OutwardBlob.id == blob_id).values(lease_expires_at=now - hour)
        )
        await session.commit()
    assert await _recover(now + 2 * hour) == 1


async def test_a_refused_email_keeps_its_copy_while_a_device_is_uploading(client, monkeypatch):
    token, fid, mid = await _ctx(client, "refused-upload@example.com")
    created = await _schedule(client, token, fid, mid)
    now = report_schedule._now()
    await _make_due(created["id"], now=now)

    async def refused(*args, **kwargs):
        await _start_upload(now)
        return await _outage(*args, **kwargs)

    monkeypatch.setattr(report_schedule, "send_link_email", refused)
    async with db.SessionLocal() as session:
        assert await report_schedule.send_due_report_schedules(session, now=now) == 0
    monkeypatch.setattr(report_schedule, "send_link_email", _sent)
    async with db.SessionLocal() as session:
        assert await report_schedule.send_due_report_schedules(session, now=now) == 1


async def test_a_stalled_worker_leaves_a_send_that_recovery_took_over(client, monkeypatch):
    token, fid, mid = await _ctx(client, "stalled-worker@example.com")
    created = await _schedule(client, token, fid, mid)
    now = report_schedule._now()
    await _make_due(created["id"], now=now)
    monkeypatch.setattr(report_schedule, "send_link_email", _sent)
    lock = report_schedule.acquire_family_crypto_lock
    recovered = []

    async def stalls(session, family_id, **kwargs):
        if not recovered:
            recovered.append(0)
            recovered[0] = await _recover(now + datetime.timedelta(hours=1))
        return await lock(session, family_id, **kwargs)

    monkeypatch.setattr(report_schedule, "acquire_family_crypto_lock", stalls)
    async with db.SessionLocal() as session:
        assert await report_schedule.send_due_report_schedules(session, now=now) == 0
    assert recovered == [1]
    row, links, _, _ = await _schedule_state(created["id"])
    assert row.active and row.last_status == "sent"
    assert len([link for link in links if link.revoked_at is None]) == 1


async def test_recovery_after_a_revoke_and_a_new_password_keeps_the_schedule(client, monkeypatch):
    token, fid, mid = await _ctx(client, "killed-reset@example.com")
    created = await _schedule(client, token, fid, mid)
    now = report_schedule._now()
    await _make_due(created["id"], now=now)
    await _killed_sweep(monkeypatch, now, at="before")
    async with db.SessionLocal() as session:
        await session.execute(update(ProfileShareLink).values(revoked_at=now))
        await session.commit()
    await ready_to_send(client, _auth(token), fid, created["id"])
    assert await _recover(now + datetime.timedelta(hours=1)) == 1
    row, links, _, _ = await _schedule_state(created["id"])
    assert row.active and row.last_status == "sent" and len(links) == 2


async def test_recovery_sends_a_newer_copy_and_keeps_no_older_one(client, monkeypatch):
    token, fid, mid = await _ctx(client, "killed-newer@example.com")
    created = await _schedule(client, token, fid, mid)
    now = report_schedule._now()
    await _make_due(created["id"], now=now)
    await _killed_sweep(monkeypatch, now, at="before")
    _, links, _, (old,) = await _schedule_state(created["id"])
    await prepare_run(client, _auth(token), fid, created["id"])
    assert await _recover(now + datetime.timedelta(hours=1)) == 1
    _, links, _, runs = await _schedule_state(created["id"])
    assert [run.state for run in runs] == ["sent", "sent"]
    live = [link for link in links if link.revoked_at is None]
    assert [run.link_id for run in runs if run.id != old.id] == [live[0].id]


async def test_a_long_sweep_never_leaves_a_sent_report_looking_interrupted(client, monkeypatch):
    """The next date is later than the send even when it passed while the sweep ran."""
    token, fid, mid = await _ctx(client, "long-sweep@example.com")
    created = await _schedule(client, token, fid, mid)
    now = report_schedule._now()
    minute = datetime.timedelta(minutes=1)
    async with db.SessionLocal() as session:
        row = await session.get(ReportSchedule, uuid.UUID(created["id"]))
        row.next_run_at = now - datetime.timedelta(days=7) + minute  # the next one: in a minute
        await session.commit()
    clock = iter([now])
    monkeypatch.setattr(report_schedule, "_now", lambda: next(clock, now + 2 * minute))
    monkeypatch.setattr(report_schedule, "send_link_email", _sent)
    async with db.SessionLocal() as session:
        assert await report_schedule.send_due_report_schedules(session, now=now) == 1
    row, _, _, _ = await _schedule_state(created["id"])
    assert row.last_status == "sent" and not report_schedule._interrupted(row)


async def test_recovery_leaves_a_send_that_finished_before_its_lock(client, monkeypatch):
    """Selected while another worker was sending, refused before recovery locked the row."""
    token, fid, mid = await _ctx(client, "recovery-lock@example.com")
    created = await _schedule(client, token, fid, mid)
    now = report_schedule._now()
    await _make_due(created["id"], now=now)
    await _killed_sweep(monkeypatch, now, at="before")
    freeze = report_schedule.lock_source_egress_families

    async def finished_meanwhile(session, **kwargs):
        await session.execute(update(ReportSchedule).values(last_run_at=None))
        await freeze(session, **kwargs)

    monkeypatch.setattr(report_schedule, "lock_source_egress_families", finished_meanwhile)
    monkeypatch.setattr(report_schedule, "send_link_email", _sent)
    assert await _recover(now + datetime.timedelta(hours=1)) == 0
    assert len((await _schedule_state(created["id"]))[1]) == 1


async def test_failed_link_commit_sends_nothing(client, monkeypatch):
    token, fid, mid = await _ctx(client, "failed-commit@example.com")
    created = await _schedule(client, token, fid, mid)
    await _make_due(created["id"])
    sends = []

    async def send(**kwargs):
        sends.append(kwargs)
        return True

    async def fail_commit():
        raise RuntimeError("commit failed")

    monkeypatch.setattr(report_schedule, "send_link_email", send)
    async with db.SessionLocal() as session:
        monkeypatch.setattr(session, "commit", fail_commit)
        with pytest.raises(RuntimeError, match="commit failed"):
            await report_schedule.send_due_report_schedules(session)
            await session.commit()
        await session.rollback()
    assert sends == []
    async with db.SessionLocal() as session:
        assert (await session.scalars(select(ProfileShareLink))).all() == []


@pytest.mark.parametrize(
    ("sqlstate", "stage"),
    [
        ("40P01", "mint"),
        ("40P01", "outcome"),
        ("55P03", "mint"),
        ("55P03", "outcome"),
        ("23505", "mint"),
    ],
)
async def test_lock_error_rolls_back_one_schedule_and_continues(
    client, monkeypatch, caplog, sqlstate, stage
):
    token, fid, mid = await _ctx(client, "lock-error-schedule@example.com")
    created = [await _schedule(client, token, fid, mid) for _ in range(2)]
    ids = sorted(uuid.UUID(row["id"]) for row in created)
    for schedule_id in ids:
        await _make_due(str(schedule_id))
    sends = []

    async def send(**kwargs):
        sends.append(kwargs)
        return True

    class LockError(Exception):
        pass

    error = LockError("private database detail")
    error.sqlstate = sqlstate
    monkeypatch.setattr(report_schedule, "send_link_email", send)
    async with db.SessionLocal() as session:
        execute, rollback = session.execute, session.rollback
        due_query, failed, rollbacks = True, False, 0

        async def inject(statement, *args, **kwargs):
            nonlocal due_query, failed
            if due_query:
                due_query = False
                return await execute(statement.order_by(ReportSchedule.id), *args, **kwargs)
            entity = getattr(statement, "column_descriptions", [{}])[0].get("entity")
            if not failed and (
                (stage == "mint" and entity is Family)
                or (stage == "outcome" and len(sends) == 1 and entity is ReportSchedule)
            ):
                failed = True
                raise OperationalError("private SQL text", {}, error)
            return await execute(statement, *args, **kwargs)

        async def counted_rollback():
            nonlocal rollbacks
            rollbacks += 1
            await rollback()

        monkeypatch.setattr(session, "execute", inject)
        monkeypatch.setattr(session, "rollback", counted_rollback)
        if sqlstate == "23505":
            with pytest.raises(OperationalError) as raised:
                await report_schedule.send_due_report_schedules(session)
            assert raised.value.orig is error
            assert failed and rollbacks == 0 and sends == []
            await session.rollback()
            return
        assert await report_schedule.send_due_report_schedules(session) == (
            1 if stage == "mint" else 2
        )
        assert failed and rollbacks == 1
        assert not session.in_transaction()
    assert len(sends) == (1 if stage == "mint" else 2)
    async with db.SessionLocal() as session:
        links = (await session.scalars(select(ProfileShareLink))).all()
        assert len(links) == len(sends)
        first = await session.get(ReportSchedule, ids[0])
        second = await session.get(ReportSchedule, ids[1])
        assert first.last_status == (
            PASSWORD_SET if stage == "mint" else "Link created; email delivery unconfirmed."
        )
        assert (first.last_run_at is None) == (stage == "mint")
        # Without a written outcome the date stays due, and the recovery pass settles it.
        assert report_schedule._aware(first.next_run_at) < datetime.datetime.now(datetime.UTC)
        assert second.last_status == "sent"
    records = [record for record in caplog.records if record.name == report_schedule.__name__]
    assert len(records) == 1
    assert records[0].getMessage() == f"Report schedule lock failed; skipping {ids[0]}"
    assert "private" not in caplog.text


@pytest.mark.parametrize("has_password", [True, False])
async def test_demo_schedule_cron_leaves_everything_unchanged(client, monkeypatch, has_password):
    token, fid, mid = await _ctx(client, "demo-schedule-cron@example.com")
    created = await _schedule(client, token, fid, mid, ready=has_password)
    await _make_due(created["id"])
    async with db.SessionLocal() as session:
        await set_setting(session, DEMO_KEY, {"family_ids": [fid]})
        row = await session.get(ReportSchedule, uuid.UUID(created["id"]))
        before = (row.next_run_at, row.last_run_at, row.last_status, row.auth_verifier, row.active)
        await session.commit()

    async def no_email(**kwargs):
        pytest.fail("demo schedules must never send email")

    monkeypatch.setattr(report_schedule, "send_link_email", no_email)
    async with db.SessionLocal() as session:
        assert await report_schedule.send_due_report_schedules(session) == 0
        assert not session.in_transaction()
        assert (await session.scalars(select(ProfileShareLink))).all() == []
        assert (
            await session.scalars(
                select(AuditLog).where(AuditLog.action == AuditAction.report_schedule_send)
            )
        ).all() == []
        row = await session.get(ReportSchedule, uuid.UUID(created["id"]))
        assert (
            row.next_run_at,
            row.last_run_at,
            row.last_status,
            row.auth_verifier,
            row.active,
        ) == before


@pytest.mark.parametrize("model,target", [(Family, "family"), (FamilyMember, "person")])
async def test_pending_erasure_never_mints_a_link(client, monkeypatch, model, target):
    token, fid, mid = await _ctx(client, "erasure-schedule@example.com")
    created = await _schedule(client, token, fid, mid)
    await _make_due(created["id"])
    async with db.SessionLocal() as session:
        before = (await session.get(ReportSchedule, uuid.UUID(created["id"]))).next_run_at
        row = await session.get(model, uuid.UUID(fid if target == "family" else mid))
        row.erasure_requested_at = datetime.datetime.now(datetime.UTC)
        await session.commit()
    sends = []

    async def send(**kwargs):
        sends.append(kwargs)
        return True

    monkeypatch.setattr(report_schedule, "send_link_email", send)
    async with db.SessionLocal() as session:
        assert await report_schedule.send_due_report_schedules(session) == 0
        await session.commit()
        assert (await session.scalars(select(ProfileShareLink))).all() == []
        schedule = await session.get(ReportSchedule, uuid.UUID(created["id"]))
        assert schedule.active is False
        if target == "family":
            assert schedule.last_status == "policy_denied"
        if target == "person":
            assert schedule.last_status == "Paused: the person is being deleted."
        assert schedule.next_run_at == before
    assert sends == []


async def test_cut_between_mint_and_dispatch_keeps_its_pause_status(client, monkeypatch):
    """A cut that commits after the link mint and before the dispatch
    recheck has already paused the schedule with its own copy. The recheck sends nothing
    and does not rewrite that status as a policy denial."""
    from app.services.erasure.guard import SUBJECT_DELETING_STATUS

    token, fid, mid = await _ctx(client, "cut-gap-schedule@example.com")
    created = await _schedule(client, token, fid, mid)
    await _make_due(created["id"])
    lock = report_schedule.acquire_family_crypto_lock
    calls = 0

    async def cut_in_the_gap(session, family_id, *, blocking=False):
        nonlocal calls
        calls += 1
        if calls == 1:  # the re-freeze right after the mint commit
            await session.execute(
                update(ReportSchedule)
                .where(ReportSchedule.id == uuid.UUID(created["id"]))
                .values(active=False, last_status=SUBJECT_DELETING_STATUS)
            )
            await session.commit()
        return await lock(session, family_id, blocking=blocking)

    sends = []

    async def send(**kwargs):
        sends.append(kwargs)
        return True

    monkeypatch.setattr(report_schedule, "acquire_family_crypto_lock", cut_in_the_gap)
    monkeypatch.setattr(report_schedule, "send_link_email", send)
    async with db.SessionLocal() as session:
        assert await report_schedule.send_due_report_schedules(session) == 0
        await session.commit()
    assert calls == 1 and sends == []
    async with db.SessionLocal() as session:
        schedule = await session.get(ReportSchedule, uuid.UUID(created["id"]))
        assert (schedule.active, schedule.last_status) == (False, SUBJECT_DELETING_STATUS)


@pytest.mark.parametrize(
    "recipient,changed",
    [("new-recipient@example.com", True), ("RECIPIENT@EXAMPLE.COM", False), (None, False)],
)
async def test_recipient_change_pauses_until_a_new_password(
    client, monkeypatch, recipient, changed
):
    token, fid, mid = await _ctx(client, "recipient-change@example.com")
    created = await _schedule(client, token, fid, mid)
    async with db.SessionLocal() as session:
        original = (await session.get(ReportSchedule, uuid.UUID(created["id"]))).auth_verifier
    response = await client.patch(
        f"/families/{fid}/report-schedules/{created['id']}",
        json={"recipient_email": recipient} if recipient else {"cadence": "monthly"},
        headers=_auth(token),
    )
    assert response.status_code == 200, response.text
    assert response.json()["password_set"] is not changed
    listed = (await client.get(f"/families/{fid}/report-schedules", headers=_auth(token))).json()
    assert listed[0]["password_set"] is not changed
    async with db.SessionLocal() as session:
        schedule = await session.get(ReportSchedule, uuid.UUID(created["id"]))
        assert schedule.auth_verifier == (None if changed else original)
        assert schedule.last_status == (
            "Recipient changed. Set a new password to resume sending."
            if changed
            else created["last_status"]
        )
        if changed:
            audits = (
                await session.scalars(
                    select(AuditLog).where(AuditLog.action == AuditAction.report_schedule_update)
                )
            ).all()
            # The password this schedule was given first, then the new recipient.
            assert [audit.reason for audit in audits] == ["Action recorded."] * 2
    monkeypatch.setattr(report_schedule, "send_link_email", _sent)
    if changed:
        assert await _run(created["id"]) == 0
        async with db.SessionLocal() as session:
            schedule = await session.get(ReportSchedule, uuid.UUID(created["id"]))
            assert schedule.last_status == (
                "Recipient changed. Set a new password to resume sending."
            )
        await ready_to_send(client, _auth(token), fid, created["id"])
        listed = (
            await client.get(f"/families/{fid}/report-schedules", headers=_auth(token))
        ).json()
        assert listed[0]["password_set"] is True
        assert await _run(created["id"]) == 1


@pytest.mark.pg
async def test_concurrent_keyed_creates_reserve_before_writing(pg_client):
    token, fid, mid = await _ctx(pg_client, f"create-race-{uuid.uuid4().hex}@example.com")
    template = await reviewed_template(
        pg_client,
        fid,
        {
            "member_id": mid,
            "name": "Concurrent summary",
            "sections": ["profile"],
        },
        _auth(token),
    )
    assert template.status_code == 201, template.text
    body = {
        "template_id": template.json()["id"],
        "recipient_email": "recipient@example.com",
        "cadence": "weekly",
    }
    headers = {**_auth(token), "Idempotency-Key": "concurrent-report-0001"}
    responses = await asyncio.wait_for(
        asyncio.gather(
            pg_client.post(f"/families/{fid}/report-schedules", json=body, headers=headers),
            pg_client.post(f"/families/{fid}/report-schedules", json=body, headers=headers),
        ),
        5,
    )
    # The admitted password KDF runs one per family: a request that overlaps another's is
    # refused with a retryable 503. The keyed retry then replays the same schedule.
    final = []
    for response in responses:
        if response.status_code == 503:
            assert response.headers.get("retry-after")
            response = await pg_client.post(
                f"/families/{fid}/report-schedules", json=body, headers=headers
            )
        final.append(response)
    assert [response.status_code for response in final] == [201, 201]
    assert final[0].json()["id"] == final[1].json()["id"]
    listed = await pg_client.get(f"/families/{fid}/report-schedules", headers=_auth(token))
    assert len(listed.json()) == 1


@pytest.mark.pg
async def test_cron_skips_a_locked_schedule(pg_client, monkeypatch):
    token, fid, mid = await _ctx(pg_client, f"skip-locked-{uuid.uuid4().hex}@example.com")
    created = await _schedule(pg_client, token, fid, mid)
    # The additive PG fixture retains unrelated due schedules; isolate this run's clock.
    now = datetime.datetime(2000, 1, 1, tzinfo=datetime.UTC)
    await _make_due(created["id"], now=now)
    monkeypatch.setattr(report_schedule, "send_link_email", _sent)
    async with db.SessionLocal() as holder, db.SessionLocal() as worker:
        await holder.execute(
            select(ReportSchedule)
            .where(ReportSchedule.id == uuid.UUID(created["id"]))
            .with_for_update()
        )
        assert (
            await asyncio.wait_for(report_schedule.send_due_report_schedules(worker, now=now), 3)
            == 0
        )
        await worker.commit()
        await holder.rollback()
        schedule = await holder.get(ReportSchedule, uuid.UUID(created["id"]))
        schedule.active = False
        await holder.commit()


@pytest.fixture
def observe_password_replacement_lock(monkeypatch):
    from app.api import reports

    acquire = reports.acquire_family_crypto_lock

    def install(observe):
        async def replacement_lock(session, family_id, **kwargs):
            await observe(session, family_id)
            return await acquire(session, family_id, **kwargs)

        monkeypatch.setattr(reports, "acquire_family_crypto_lock", replacement_lock)

    return install


@pytest.mark.pg
@pytest.mark.pg_race
async def test_password_replacement_does_not_wait_for_an_authorized_send(
    pg_client, pg_race, monkeypatch, observe_password_replacement_lock
):
    """The authorized send runs UNLOCKED (its mint committed first), so a password
    replacement is not queued behind SMTP; the send's outcome write then preserves the
    replacement's own status instead of overwriting it."""

    token, fid, mid = await _ctx(pg_client, f"send-race-{uuid.uuid4().hex}@example.com")
    created = await _schedule(pg_client, token, fid, mid)
    # SMTP belongs to this schedule, not another test's retained due row.
    now = datetime.datetime(2000, 1, 1, tzinfo=datetime.UTC)
    await _make_due(created["id"], now=now)
    await _only_these_schedules(created["id"])
    sending, release, replacing = asyncio.Event(), asyncio.Event(), asyncio.Event()
    pids = {}

    async def replacement_lock(session, family_id):
        if family_id == uuid.UUID(fid):
            pids["replacement"] = await session.scalar(text("SELECT pg_backend_pid()"))
            replacing.set()

    observe_password_replacement_lock(replacement_lock)
    async with db.SessionLocal() as worker:

        async def send(**kwargs):
            pids["sender"] = await worker.scalar(text("SELECT pg_backend_pid()"))
            sending.set()
            await asyncio.wait_for(release.wait(), 5)
            return True

        monkeypatch.setattr(report_schedule, "send_link_email", send)
        task = asyncio.create_task(report_schedule.send_due_report_schedules(worker, now=now))
        try:
            await asyncio.wait_for(sending.wait(), 5)
            # While the send is parked in SMTP the replacement completes without waiting.
            await asyncio.wait_for(
                set_schedule_password(pg_client, _auth(token), fid, created["id"]), 5
            )
            assert replacing.is_set()
            release.set()
            assert await asyncio.wait_for(task, 5) == 1
        finally:
            release.set()
            await asyncio.gather(task, return_exceptions=True)
    async with db.SessionLocal() as session:
        schedule = await session.get(ReportSchedule, uuid.UUID(created["id"]))
        assert schedule.last_status == "Password set. Future links use the new password."
        # Return this synthetic historical schedule to the future for later global sweeps.
        schedule.next_run_at = datetime.datetime.fromisoformat(created["next_run_at"])
        await session.commit()


@pytest.mark.pg
async def test_locked_outcome_write_does_not_abandon_remaining_schedules(pg_client, monkeypatch):
    token, fid, mid = await _ctx(pg_client, f"outcome-lock-{uuid.uuid4().hex}@example.com")
    created = [await _schedule(pg_client, token, fid, mid) for _ in range(2)]
    now = datetime.datetime(1900, 1, 1, tzinfo=datetime.UTC)
    for row in created:
        await _make_due(row["id"], now=now)
    sends = 0
    async with db.SessionLocal() as holder, db.SessionLocal() as worker:

        async def send(**kwargs):
            nonlocal sends
            sends += 1
            if sends == 1:
                # The first link has committed; hold its schedule through the outcome
                # write, as a concurrent edit could. The next schedule must still send.
                await holder.execute(
                    select(ReportSchedule)
                    .where(
                        ReportSchedule.family_id == uuid.UUID(fid),
                        ReportSchedule.last_run_at.is_not(None),
                    )
                    .with_for_update()
                )
            return True

        monkeypatch.setattr(report_schedule, "send_link_email", send)
        try:
            assert (
                await asyncio.wait_for(
                    report_schedule.send_due_report_schedules(worker, now=now), 3
                )
                == 2
            )
        finally:
            await holder.rollback()
    assert sends == 2
    async with db.SessionLocal() as session:
        statuses = (
            await session.scalars(
                select(ReportSchedule.last_status).where(ReportSchedule.family_id == uuid.UUID(fid))
            )
        ).all()
        assert sorted(statuses) == ["Link created; email delivery unconfirmed.", "sent"]


@pytest.mark.pg
async def test_family_lock_timeout_does_not_abandon_next_schedule(pg_client, monkeypatch):
    created = []
    families = []
    for _ in range(2):
        token, fid, mid = await _ctx(pg_client, f"family-timeout-{uuid.uuid4().hex}@example.com")
        families.append(uuid.UUID(fid))
        created.append(await _schedule(pg_client, token, fid, mid))
        await _make_due(created[-1]["id"])
    ids = [uuid.UUID(row["id"]) for row in created]
    await _only_these_schedules(*[row["id"] for row in created])
    sends = []

    async def send(**kwargs):
        sends.append(kwargs)
        return True

    monkeypatch.setattr(report_schedule, "send_link_email", send)
    async with db.SessionLocal() as holder, db.SessionLocal() as worker:
        await holder.execute(select(Family).where(Family.id == families[0]).with_for_update())
        execute = worker.execute
        due_query = True

        async def short_timeout(statement, *args, **kwargs):
            nonlocal due_query
            if due_query:
                due_query = False
                # Put the contended schedule first so success proves continuation.
                statement = statement.order_by((ReportSchedule.id == ids[0]).desc())
            if getattr(statement, "column_descriptions", [{}])[0].get("entity") is Family:
                await execute(text("SET LOCAL lock_timeout = '100ms'"))
            return await execute(statement, *args, **kwargs)

        monkeypatch.setattr(worker, "execute", short_timeout)
        try:
            assert await asyncio.wait_for(report_schedule.send_due_report_schedules(worker), 5) == 1
            assert not worker.in_transaction()
        finally:
            await holder.rollback()
    assert len(sends) == 1
    async with db.SessionLocal() as session:
        blocked = await session.get(ReportSchedule, ids[0])
        other = await session.get(ReportSchedule, ids[1])
        assert blocked.last_run_at is None and blocked.last_status == created[0]["last_status"]
        assert report_schedule._aware(blocked.next_run_at) < datetime.datetime.now(datetime.UTC)
        assert other.last_status == "sent"
        assert (
            len(
                (
                    await session.scalars(
                        select(ProfileShareLink).where(ProfileShareLink.family_id.in_(families))
                    )
                ).all()
            )
            == 1
        )
        blocked.active = False  # PG fixtures are additive; don't leave a due row for later tests.
        await session.commit()


@pytest.mark.pg
@pytest.mark.parametrize("model,target", [(FamilyMember, "person"), (Family, "family")])
async def test_erasure_row_lock_serializes_the_recheck(pg_client, monkeypatch, model, target):
    token, fid, mid = await _ctx(pg_client, f"cut-lock-{uuid.uuid4().hex}@example.com")
    created = await _schedule(pg_client, token, fid, mid)
    await _make_due(created["id"])
    await _only_these_schedules(created["id"])
    sends = []

    async def send(**kwargs):
        sends.append(kwargs)
        return True

    monkeypatch.setattr(report_schedule, "send_link_email", send)
    async with db.SessionLocal() as holder, db.SessionLocal() as worker:
        statement = select(model).where(model.id == uuid.UUID(mid if target == "person" else fid))
        if target == "person":
            statement = statement.with_for_update()  # cut_person's explicit lock
        # cut_family writes its non-key erasure marker without an explicit row lock.
        row = (await holder.scalars(statement)).one()
        row.erasure_requested_at = datetime.datetime.now(datetime.UTC)
        await holder.flush()
        checking = asyncio.Event()
        execute = worker.execute

        async def observe(statement, *args, **kwargs):
            if getattr(statement, "column_descriptions", [{}])[0].get("entity") is model:
                checking.set()
            return await execute(statement, *args, **kwargs)

        monkeypatch.setattr(worker, "execute", observe)
        task = asyncio.create_task(report_schedule.send_due_report_schedules(worker))
        try:
            await asyncio.wait_for(checking.wait(), 3)
            await asyncio.sleep(0.05)
            assert not task.done(), "the erasure recheck must wait for the cut's row lock"
            assert sends == []
            await holder.commit()
            assert await asyncio.wait_for(task, 3) == 0
        finally:
            await holder.rollback()
            await asyncio.gather(task, return_exceptions=True)
    assert sends == []


async def test_mail_budget_rejection_mints_no_scheduled_link(client, mail, monkeypatch):
    from unittest.mock import AsyncMock

    from fastapi import HTTPException

    token, fid, mid = await _ctx(client, "budget-schedule@example.com")
    created = await _schedule(client, token, fid, mid)
    monkeypatch.setattr(
        report_schedule,
        "reserve_email",
        AsyncMock(
            side_effect=HTTPException(
                429, {"code": "mail_rate_limited"}, headers={"Retry-After": "60"}
            )
        ),
        raising=False,
    )
    assert await _run(created["id"]) == 0
    async with db.SessionLocal() as session:
        assert (await session.scalars(select(ProfileShareLink))).all() == []
        row = await session.get(ReportSchedule, uuid.UUID(created["id"]))
        assert row.last_status == "Email could not be sent yet. Retrying later."


async def test_throttled_schedule_preserves_weekly_anchor(client, mail, monkeypatch):
    from fastapi import HTTPException

    token, fid, mid = await _ctx(client, "cadence-budget@example.com")
    created = await _schedule(client, token, fid, mid)
    anchor = datetime.datetime(2026, 10, 16, 12, tzinfo=datetime.UTC)
    async with db.SessionLocal() as session:
        row = await session.get(ReportSchedule, uuid.UUID(created["id"]))
        row.next_run_at = anchor
        await session.commit()
    reserve = report_schedule.reserve_email

    async def throttled(intent):
        raise HTTPException(429, headers={"Retry-After": "3600"})

    monkeypatch.setattr(report_schedule, "reserve_email", throttled)
    async with db.SessionLocal() as session:
        assert await report_schedule.send_due_report_schedules(session, now=anchor) == 0
        assert (await session.scalars(select(ProfileShareLink))).all() == []
    monkeypatch.setattr(report_schedule, "reserve_email", reserve)
    async with db.SessionLocal() as session:
        assert (
            await report_schedule.send_due_report_schedules(
                session, now=anchor + datetime.timedelta(hours=1)
            )
            == 1
        )
        row = await session.get(ReportSchedule, uuid.UUID(created["id"]))
        assert report_schedule._aware(row.next_run_at) == anchor + datetime.timedelta(days=7)
        assert (
            await report_schedule.send_due_report_schedules(
                session, now=anchor + datetime.timedelta(hours=2)
            )
            == 0
        )
        assert len((await session.scalars(select(ProfileShareLink))).all()) == 1
