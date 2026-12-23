"""The real admitted transport receives a fresh count, never the scheduling snapshot."""

import datetime
from types import SimpleNamespace

import pytest

from app.services import email
from app.services.digest import DigestCounts, digest_email_text
from app.worker import main as worker
from tests.private_egress_helpers import prepare_digest_dispatch_case

pytestmark = [pytest.mark.asyncio, pytest.mark.security_foundation]


@pytest.mark.parametrize("kind", ["weekly", "caregiver"])
@pytest.mark.parametrize("source_kind", ["calendar_events", "medical_records", "supplements"])
@pytest.mark.parametrize("mixed", [False, True])
@pytest.mark.parametrize("pause_at", ["initial_count", "after_begin"])
async def test_digest_recomputes_after_privacy_flip(
    client, mail, monkeypatch, kind, source_kind, mixed, pause_at
):
    # Supplement-only counts belong to caregiver; weekly tests its typed notification too.
    case = await prepare_digest_dispatch_case(
        client, kind=kind, mixed=mixed, source_kind=source_kind
    )
    if kind == "weekly" and source_kind == "supplements":
        from app import db
        from app.models.schedule import Notification

        async with db.SessionLocal() as session:
            session.add(
                Notification(
                    family_id=case.family_id,
                    member_id=case.member_id,
                    kind="adherence_drop",
                    source_record_id=case.source_id,
                    due_on=case.today,
                )
            )
            await session.commit()

    class Clock(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            value = datetime.datetime.combine(case.today, datetime.time(12), tzinfo=datetime.UTC)
            return value.astimezone(tz) if tz else value.replace(tzinfo=None)

    monkeypatch.setattr(worker, "datetime", SimpleNamespace(datetime=Clock, UTC=datetime.UTC))
    begin, reserve = email.begin_email, email.reserve_email
    marks, finishes = [], []
    mark, finish = email.mark_email_body, email.finish_email

    async def reserve_after_count(intent):
        if pause_at == "initial_count":
            await case.privatize()
        return await reserve(intent)

    async def admitted(reservation):
        state = await begin(reservation)
        if pause_at == "after_begin":
            await case.privatize()
        return state

    async def marked(reservation):
        marks.append(True)
        return await mark(reservation)

    async def finished(reservation, outcome):
        finishes.append(outcome)
        return await finish(reservation, outcome)

    monkeypatch.setattr(email, "reserve_email", reserve_after_count)
    monkeypatch.setattr(email, "begin_email", admitted)
    monkeypatch.setattr(email, "mark_email_body", marked)
    monkeypatch.setattr(email, "finish_email", finished)
    sent = await (worker.weekly_digest({}) if kind == "weekly" else worker.caregiver_digest({}))
    assert sent == int(mixed)
    assert len(mail.sent) == int(mixed)
    assert len(marks) == int(mixed)
    assert finishes == ["accepted" if mixed else "suppressed"]
    if mixed:
        link = f"{email.web_base_url()}/{'digest' if kind == 'weekly' else 'caregiver'}"
        expected = (
            digest_email_text(DigestCounts(1, 1, 2), "Unit", link)
            if kind == "weekly"
            else f"2 people need a check-in in Unit this week.\n\nOpen your caregiver overview:\n{link}\n\n(You can turn these emails off in Settings.)"
        )
        assert mail.sent[0]["text"] == expected


@pytest.mark.parametrize("read", [False, True])
@pytest.mark.parametrize("private", [False, True])
async def test_weekly_dispatch_with_blocked_file_notice(client, mail, monkeypatch, read, private):
    from app import db
    from app.models.document import ScanStatus
    from app.models.schedule import CalendarEvent, EventStatus, EventType, Notification
    from app.services import private_egress
    from tests.private_egress_helpers import source_row

    case = await prepare_digest_dispatch_case(client, kind="weekly", mixed=False)
    async with db.SessionLocal() as session:
        # Keep one permitted upcoming appointment and its unread reminder.
        appointment = await session.get(CalendarEvent, case.source_id)
        appointment.scheduled_for = case.today + datetime.timedelta(days=2)
        document_id = await source_row(
            session,
            "documents",
            case.family_id,
            case.member_id,
            scan_status=ScanStatus.blocked,
            exclude_from_processing=private,
        )
        notice = Notification(
            family_id=case.family_id,
            member_id=case.member_id,
            kind="file_blocked",
            source_record_id=document_id,
            due_on=case.today - datetime.timedelta(days=100),
            read_at=datetime.datetime(2026, 10, 1, tzinfo=datetime.UTC) if read else None,
        )
        session.add(notice)
        # These rows cannot contribute to this week's counts or dependencies.
        irrelevant = []
        for offset, status, event_type, is_reminder in (
            (8, EventStatus.scheduled, EventType.appointment, False),
            (2, EventStatus.completed, EventType.appointment, False),
            (2, EventStatus.scheduled, EventType.other, True),
        ):
            irrelevant.append(
                await source_row(
                    session,
                    "calendar_events",
                    case.family_id,
                    case.member_id,
                    scheduled_for=case.today + datetime.timedelta(days=offset),
                    status=status,
                    event_type=event_type,
                    is_reminder=is_reminder,
                )
            )
        await session.commit()
        notice_id = notice.id

    class Clock(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 1, 12, tzinfo=datetime.UTC)

    monkeypatch.setattr(worker, "datetime", SimpleNamespace(datetime=Clock, UTC=datetime.UTC))
    checked = set()
    eligible = private_egress.processing_sources_eligible

    async def observed(session, **kwargs):
        checked.update(ref.source_id for ref in kwargs["sources"])
        return await eligible(session, **kwargs)

    monkeypatch.setattr(private_egress, "processing_sources_eligible", observed)
    assert await worker.weekly_digest({}) == 1
    assert len(mail.sent) == 1
    body = mail.sent[0]["text"]
    assert "1 appointment coming up in the next 7 days" in body
    expected_unread = 1 if read or private else 2
    assert f"{expected_unread} unread notification" in body
    assert not checked.intersection(irrelevant)
    assert (notice_id in checked) is (not read and not private)
    # The notice's scan exception must never authorize the file itself.
    async with db.SessionLocal() as session:
        assert not await eligible(
            session,
            family_id=case.family_id,
            sources=(private_egress.SourceRef("documents", document_id, case.member_id),),
            member_ids=frozenset({case.member_id}),
        )
        if not private:
            notice_ref = private_egress.SourceRef("notifications", notice_id, case.member_id)
            assert await eligible(
                session,
                family_id=case.family_id,
                sources=(notice_ref,),
                member_ids=frozenset({case.member_id}),
            )
            assert not await eligible(
                session,
                family_id=case.family_id,
                sources=(
                    notice_ref,
                    private_egress.SourceRef("documents", document_id, case.member_id),
                ),
                member_ids=frozenset({case.member_id}),
            )


@pytest.mark.parametrize("own", [False, True])
async def test_only_the_sharing_familys_own_erasure_hides_its_history_notice(client, own):
    from app import db
    from app.models.erasure import ErasureRequest
    from app.services.digest import digest_counts
    from tests.private_egress_helpers import prepare_egress_case

    case = await prepare_digest_dispatch_case(
        client, kind="weekly", mixed=False, source_kind="connected_record"
    )
    # Another family, which holds a record of its own.
    other = await prepare_egress_case(client, operation="connected_mint", state="public")
    now = datetime.datetime.now(datetime.UTC)
    erased = case.source_family_id if own else other.family_id
    async with db.SessionLocal() as session:
        session.add(
            ErasureRequest(
                scope="family",
                target_family_id=erased,
                requested_via="operator",
                accepted_at=now,
                next_attempt_at=now,
            )
        )
        await session.commit()
        counts = await digest_counts(session, case.family_id, case.today)
    assert counts.unread == (0 if own else 1)
