"""The report-link email never holds up the response that returns the link.

Creating a report link for a person can email it to a clinician. The send used to be
awaited inside the request, and smtplib's 15 s timeout is per socket operation, so a slow or
black-holed relay held the response past every client deadline (iOS 10 s). The client then
retried a create that had already committed: a second live link to the person's health
record, and the first one's token and password — returned only once — lost.

``emailed`` still means the relay TOOK the message: clients show it as delivered, and a user
who believes it closes the sheet without copying the link. So the request waits a bounded
``EMAIL_WAIT_S`` for an honest answer and says False when it has none.
"""

from __future__ import annotations

import asyncio

import pytest

from app.services import email as email_service
from tests.report_review_cases import (  # noqa: F401 — enforced_mode is a fixture
    enforced_mode,
    mint_report_link,
)
from tests.test_idempotency import _auth, _ctx

pytestmark = pytest.mark.usefixtures("enforced_mode")


class _Relay:
    def __init__(self, *, answer: bool) -> None:
        self.release = asyncio.Event()
        if answer:
            self.release.set()
        self.sent: list[str] = []

    async def send(self, *, to: str, subject: str, text: str) -> None:
        await self.release.wait()
        self.sent.append(to)


async def _create_link(client, email: str):
    token, unit_id, self_id = await _ctx(client, email)
    return await asyncio.wait_for(
        mint_report_link(
            client,
            unit_id,
            self_id,
            {"sections": ["profile"], "recipient_email": "gp@example.org"},
            _auth(token),
        ),
        # An awaited send never returns here; the bounded wait returns just after its limit.
        timeout=email_service.EMAIL_WAIT_S + 5,
    )


@pytest.mark.asyncio
async def test_a_stalled_relay_does_not_hold_the_report_link_response(client, monkeypatch):
    relay = _Relay(answer=False)  # black-holed: smtplib would sit 15 s per socket operation
    monkeypatch.setattr("app.services.email.get_email_sender", lambda: relay)

    resp = await _create_link(client, "report-link-stalled@example.com")

    assert resp.status_code == 201, resp.text
    assert resp.json()["url"] and resp.json()["password"]
    assert resp.json()["emailed"] is False  # unconfirmed: the client says to copy the link
    # Still trying in the background — not abandoned with the response.
    relay.release.set()
    await email_service.drain_spawned_emails(timeout=5)
    assert relay.sent == ["gp@example.org"]


@pytest.mark.asyncio
async def test_a_relay_that_answers_in_time_reports_the_link_emailed(client, monkeypatch):
    relay = _Relay(answer=True)
    monkeypatch.setattr("app.services.email.get_email_sender", lambda: relay)

    resp = await _create_link(client, "report-link-sent@example.com")

    assert resp.status_code == 201, resp.text
    assert resp.json()["emailed"] is True
    assert relay.sent == ["gp@example.org"]


# --- Queued/admitted report mail is not an already-started disclosure -----


@pytest.fixture
def ledger_dir(tmp_path, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "erasure_ledger_dir", str(tmp_path / "ledger"))


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["manual", "spawned", "schedule"])
async def test_queued_report_email_is_suppressed_after_cut(
    client, monkeypatch, caplog, frozen_app_clock, ledger_dir, entry
):
    from app import db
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
    parked = await park_dispatch(case, monkeypatch, entry)
    try:
        await case.cut("person")
        with no_policy_effects(monkeypatch) as effects:
            result = await parked.resume()
    finally:
        await parked.cancel_and_drain()
    assert result.emailed is False
    assert result.body_marks == 0 and result.transport_sends == 0
    if entry == "schedule":
        # The mail guard refused the parked send and kept the cut's own pause status.
        import uuid

        from sqlalchemy import select

        from app.models.report import ReportSchedule
        from app.services.erasure.guard import SUBJECT_DELETING_STATUS

        async with db.SessionLocal() as session:
            statuses = set(
                await session.scalars(
                    select(ReportSchedule.last_status).where(
                        ReportSchedule.family_id == uuid.UUID(case.family_id)
                    )
                )
            )
        assert statuses == {SUBJECT_DELETING_STATUS}
    if entry == "manual":
        # The bounded request wait observed the refusal; no link/password left the server.
        assert result.status == 404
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
