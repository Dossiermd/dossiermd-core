"""Admission and spawned sends cannot retain creation-time source permission."""

import asyncio
import uuid

import pytest
from sqlalchemy import select, update

from app import db
from app.models.document import Document, DocumentShareLink
from app.models.family import FamilyMember, Membership
from app.models.record import MedicalRecord
from app.models.report import ProfileShareLink
from app.services import email
from tests.private_egress_helpers import prepare_egress_case
from tests.report_review_cases import enforced_mode  # noqa: F401 — a fixture

# Report mints bind the validated session (enforce mode).
pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.security_foundation,
    pytest.mark.usefixtures("enforced_mode"),
]


async def deny(case, mutation):
    async with db.SessionLocal() as session:
        if mutation == "departed":
            from sqlalchemy import delete

            await session.execute(delete(Membership).where(Membership.user_id == case.user_id))
        elif mutation == "erasing":
            import datetime

            await session.execute(
                update(FamilyMember)
                .where(FamilyMember.id == case.member_id)
                .values(erasure_requested_at=datetime.datetime.now(datetime.UTC))
            )
        else:
            model = MedicalRecord if case.operation == "report_mint" else Document
            where = model.id == case.source_id
            if case.operation == "collection_mint":
                where = Document.collection_id == case.source_id
            await session.execute(update(model).where(where).values(exclude_from_processing=True))
        await session.commit()


@pytest.mark.parametrize("operation", ["document_mint", "collection_mint", "report_mint"])
@pytest.mark.parametrize("mutation", ["private", "departed", "erasing"])
async def test_link_mail_rechecks_after_admission(client, mail, monkeypatch, operation, mutation):
    case = await prepare_egress_case(client, operation=operation, state="public")
    begin = email.begin_email
    marks = []
    minted_ids = []
    mark = email.mark_email_body

    async def admitted(reservation):
        state = await begin(reservation)
        minted_ids.append(uuid.UUID(reservation.intent.dedupe_id))
        await deny(case, mutation)
        return state

    async def marked(reservation):
        marks.append(True)
        return await mark(reservation)

    monkeypatch.setattr(email, "begin_email", admitted)
    monkeypatch.setattr(email, "mark_email_body", marked)
    # This test is about the recheck, not the response deadline. On a loaded CI runner the send
    # sometimes did not reach the guard within the 3 s wait. The route then answered 200 with
    # emailed=false, as designed (CI failed twice like this). Make the wait long here.
    monkeypatch.setattr("app.api.documents.EMAIL_WAIT_S", 60.0)
    monkeypatch.setattr("app.api.members.EMAIL_WAIT_S", 60.0)
    response = await case.invoke()
    assert response.status_code == 404, response.text
    assert response.json() == {"detail": "feature not available"}
    await mail.flush()
    assert not mail.to("recipient@example.com")
    assert marks == []
    async with db.SessionLocal() as session:
        model = ProfileShareLink if operation == "report_mint" else DocumentShareLink
        rows = list(await session.scalars(select(model)))
        assert len(rows) == 1
        assert [row.id for row in rows] == minted_ids
        assert rows[0].revoked_at is not None


async def test_known_mail_denial_survives_timeout_during_budget_finalization(
    client, mail, monkeypatch
):
    case = await prepare_egress_case(client, operation="document_mint", state="public")
    begin, finish = email.begin_email, email.finish_email
    finalized, release = asyncio.Event(), asyncio.Event()

    async def admitted(reservation):
        state = await begin(reservation)
        await deny(case, "private")
        return state

    async def finishing(reservation, outcome):
        assert outcome == "suppressed"
        finalized.set()
        await release.wait()
        return await finish(reservation, outcome)

    monkeypatch.setattr(email, "begin_email", admitted)
    monkeypatch.setattr(email, "finish_email", finishing)
    monkeypatch.setattr("app.api.documents.EMAIL_WAIT_S", 1)
    try:
        response = await asyncio.wait_for(case.invoke(), 5)
        assert finalized.is_set()
        assert response.status_code == 404, response.text
        assert response.json() == {"detail": "feature not available"}
    finally:
        release.set()
        await mail.flush()
    assert not mail.to("recipient@example.com")


@pytest.mark.parametrize("cancel_request", [False, True])
async def test_spawned_mail_rechecks_after_timeout_or_disconnect(
    client, mail, monkeypatch, cancel_request
):
    case = await prepare_egress_case(client, operation="document_mint", state="public")
    parked, release = asyncio.Event(), asyncio.Event()
    begin = email.begin_email

    async def admitted(reservation):
        state = await begin(reservation)
        parked.set()
        await release.wait()
        return state

    monkeypatch.setattr(email, "begin_email", admitted)
    monkeypatch.setattr("app.api.documents.EMAIL_WAIT_S", 0.01 if not cancel_request else 3)
    request = asyncio.create_task(case.invoke())
    try:
        await asyncio.wait_for(parked.wait(), 5)
        if cancel_request:
            request.cancel()
            with pytest.raises(asyncio.CancelledError):
                await request
        else:
            response = await request
            assert response.status_code == 201
            assert response.json()["emailed"] is False
        await deny(case, "private")
    finally:
        release.set()
        await mail.flush()
    assert not mail.to("recipient@example.com")
    async with db.SessionLocal() as session:
        assert (await session.scalars(select(DocumentShareLink))).one().revoked_at is not None


@pytest.mark.parametrize("mutation", ["erasing", "departed"])
async def test_scheduled_mail_rechecks_at_dispatch_and_pauses_without_remint(
    client, mail, monkeypatch, mutation
):
    from app.models.report import ReportSchedule
    from app.services import report_schedule
    from tests.test_share_password_email import _run, _schedule

    case = await prepare_egress_case(client, operation="report_mint", state="public")
    created = await _schedule(client, case.token, str(case.family_id), str(case.member_id))
    begin = email.begin_email

    async def admitted(reservation):
        state = await begin(reservation)
        await deny(case, mutation)
        return state

    monkeypatch.setattr(email, "begin_email", admitted)
    assert await _run(created["id"]) == 0
    await mail.flush()
    assert not mail.to("recipient@example.com")
    async with db.SessionLocal() as session:
        schedule = await session.get(ReportSchedule, uuid.UUID(created["id"]))
        links = list(await session.scalars(select(ProfileShareLink)))
        assert not schedule.active and schedule.last_status == "policy_denied"
        assert len(links) == 1 and links[0].revoked_at is not None
        assert await report_schedule.send_due_report_schedules(session) == 0
        assert len(list(await session.scalars(select(ProfileShareLink)))) == 1


async def test_denied_guard_retry_cannot_send_old_link_after_privacy_restored(client, mail):
    from app.services.private_egress import capability_egress_guard

    case = await prepare_egress_case(client, operation="document_mint", state="public")
    case.body.pop("recipient_email")
    response = await case.invoke()
    assert response.status_code == 201
    guard = capability_egress_guard(
        kind="document",
        link_id=uuid.UUID(response.json()["id"]),
        family_id=case.family_id,
        creator_id=case.user_id,
    )
    await deny(case, "private")
    async with guard() as allowed:
        assert not allowed
    async with db.SessionLocal() as session:
        await session.execute(
            update(Document)
            .where(Document.id == case.source_id)
            .values(exclude_from_processing=False)
        )
        await session.commit()
    async with guard() as allowed:
        assert not allowed
    assert not mail.to("recipient@example.com")
