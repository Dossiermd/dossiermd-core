"""A scheduled report's mail that was already queued is not sent once its person is deleted."""

from __future__ import annotations

import pytest

from tests.report_review_cases import enforced_mode  # noqa: F401 — fixture

pytestmark = pytest.mark.usefixtures("enforced_mode")


@pytest.fixture
def ledger_dir(tmp_path, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "erasure_ledger_dir", str(tmp_path / "ledger"))


@pytest.mark.asyncio
async def test_queued_report_email_is_suppressed_after_cut(
    client, monkeypatch, caplog, frozen_app_clock, ledger_dir
):
    import uuid

    from sqlalchemy import select

    from app import db
    from app.models.report import ReportSchedule
    from app.services.erasure.guard import SUBJECT_DELETING_STATUS
    from app.services.report_schedule import send_due_report_schedules
    from tests.policy_assertions import no_policy_effects
    from tests.report_erasure_helpers import (
        make_report_erasure_case,
        park_dispatch,
        pending_release_count,
        public_status,
    )

    case = await make_report_erasure_case(client, state="live")
    before = await case.counts()
    parked = await park_dispatch(case, monkeypatch)
    try:
        await case.cut("person")
        with no_policy_effects(monkeypatch) as effects:
            result = await parked.resume()
    finally:
        await parked.cancel_and_drain()
    assert result.emailed is False
    assert result.body_marks == 0 and result.transport_sends == 0
    # The mail guard refused the parked send and kept the cut's own pause status.
    async with db.SessionLocal() as session:
        statuses = set(
            await session.scalars(
                select(ReportSchedule.last_status).where(
                    ReportSchedule.family_id == uuid.UUID(case.family_id)
                )
            )
        )
    assert statuses == {SUBJECT_DELETING_STATUS}
    effects.assert_zero()
    assert await public_status(case) == 404
    assert await pending_release_count() == 0
    after = await case.counts()
    # The cut removed every capability row, including one minted while mail waited.
    assert after["links"] == 0 < before["links"] and after["active_schedules"] == 0
    # No cadence retry re-mints for the cancelled subject.
    async with db.SessionLocal() as session:
        assert await send_due_report_schedules(session) == 0
        await session.commit()
    assert (await case.counts())["live_links"] == 0
    assert "Subject" not in caplog.text and "gp@example.org" not in caplog.text
