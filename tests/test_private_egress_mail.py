"""Admission and spawned sends cannot retain creation-time source permission."""

import uuid

import pytest
from sqlalchemy import select, update

from app import db
from app.models.document import Document
from app.models.family import FamilyMember, Membership
from app.models.record import MedicalRecord
from app.models.report import ProfileShareLink
from app.services import email
from tests.private_egress_helpers import prepare_egress_case
from tests.report_review_cases import enforced_mode  # noqa: F401 — a fixture

# Report mints bind the validated session.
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


async def test_a_password_set_at_dispatch_retires_the_link_and_keeps_the_schedule(
    client, mail, monkeypatch
):
    """The email would carry a link under the replaced password, so it is not sent. Nothing was
    denied: the schedule goes on under the new password with the status that change gave it."""
    from app.models.report import ReportSchedule
    from tests.schedule_helpers import set_schedule_password
    from tests.test_share_password_email import _run, _schedule

    case = await prepare_egress_case(client, operation="report_mint", state="public")
    family = str(case.family_id)
    created = await _schedule(client, case.token, family, str(case.member_id))
    begin = email.begin_email

    async def admitted(reservation):
        state = await begin(reservation)
        await set_schedule_password(
            client, {"Authorization": f"Bearer {case.token}"}, family, created["id"]
        )
        return state

    monkeypatch.setattr(email, "begin_email", admitted)
    assert await _run(created["id"]) == 0
    await mail.flush()
    assert not mail.to("recipient@example.com")
    async with db.SessionLocal() as session:
        schedule = await session.get(ReportSchedule, uuid.UUID(created["id"]))
        [link] = await session.scalars(select(ProfileShareLink))
        assert link.revoked_at is not None
        assert schedule.active
        assert schedule.last_status == "Password set. Future links use the new password."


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
