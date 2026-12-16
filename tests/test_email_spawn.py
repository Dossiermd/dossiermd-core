"""spawn_email: outbound mail never holds up the response.

An awaited send stalls the request for as long as SMTP takes — smtplib's 15 s timeout is per
socket operation, so a slow or black-holed relay outlasts every client deadline (iOS 10 s,
web 30 s). The client then retries a request that had already succeeded, duplicating the
invitation, share link or seat it created. These tests pin the primitives the call sites use:
``spawn_email`` (no outcome needed) and ``send_link_email(wait_s=...)`` (the response reports
whether the link was emailed, so it waits a bounded time for an honest answer).
"""

from __future__ import annotations

import asyncio
import logging

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.services import email as email_service
from app.services.email import spawn_email


async def test_a_hanging_send_does_not_delay_the_response():
    release = asyncio.Event()
    started = asyncio.Event()
    delivered: list[str] = []

    async def hanging_send() -> None:
        started.set()
        await release.wait()  # an SMTP relay that never answers
        delivered.append("sent")

    app = FastAPI()

    @app.post("/invite")
    async def invite() -> dict[str, bool]:
        spawn_email(hanging_send())
        return {"ok": True}

    before = set(email_service._BG_EMAIL_TASKS)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        # Bounded well under any client deadline: an awaited send would never return here.
        resp = await asyncio.wait_for(client.post("/invite"), timeout=2)
    assert resp.status_code == 200

    # The send outlives the response and is still in flight — held, not dropped.
    await asyncio.wait_for(started.wait(), timeout=2)
    (task,) = email_service._BG_EMAIL_TASKS - before
    assert not task.done()
    assert delivered == []

    release.set()
    await task
    assert delivered == ["sent"]
    assert task not in email_service._BG_EMAIL_TASKS  # released once finished


async def test_a_failed_send_is_logged_and_never_raised(caplog):
    async def refused_send() -> None:
        raise ConnectionRefusedError("smtp relay down")

    before = set(email_service._BG_EMAIL_TASKS)
    with caplog.at_level(logging.WARNING, logger="app.services.email"):
        spawn_email(refused_send())
        (task,) = email_service._BG_EMAIL_TASKS - before
        await task  # raises here if the failure escaped the wrapper

    # No "Task exception was never retrieved": there is no response left to fail.
    assert task.exception() is None
    failures = [r for r in caplog.records if "ConnectionRefusedError" in r.getMessage()]
    assert len(failures) == 1
    assert failures[0].exc_info is None
    assert task not in email_service._BG_EMAIL_TASKS


async def test_the_send_does_not_start_until_the_caller_yields():
    """Callers commit BEFORE spawning; the send must not run synchronously inside spawn_email
    (it would then race ahead of anything the caller does before its next await)."""
    ran: list[str] = []

    async def send() -> None:
        ran.append("sent")

    before = set(email_service._BG_EMAIL_TASKS)
    spawn_email(send())
    assert ran == []
    (task,) = email_service._BG_EMAIL_TASKS - before
    await task
    assert ran == ["sent"]


async def test_a_send_cancelled_at_shutdown_is_logged(caplog):
    """Process shutdown cancels pending tasks. The cancellation must propagate (the loop is
    tearing down) but must not drop the mail without a trace."""
    started = asyncio.Event()

    async def queued_send() -> None:
        started.set()
        await asyncio.Event().wait()

    before = set(email_service._BG_EMAIL_TASKS)
    with caplog.at_level(logging.WARNING, logger="app.services.email"):
        spawn_email(queued_send())
        (task,) = email_service._BG_EMAIL_TASKS - before
        await asyncio.wait_for(started.wait(), timeout=2)
        task.cancel()
        await asyncio.wait({task}, timeout=2)

    assert task.cancelled()  # re-raised, not swallowed
    assert [r for r in caplog.records if "cancelled" in r.getMessage()], caplog.text


# --- share-link mail: bounded wait keeps ``emailed`` truthful --------------------------------
# The share/report/intake link is returned ONCE and only its hash is stored. Clients present
# ``emailed=True`` as delivered ("The server emailed the link to your recipient"), so a user
# who believes it closes the sheet without copying the link. It must therefore mean "the relay
# accepted it" — never "queued" — while a stalled relay still cannot hold up the response.


class _Relay:
    """An email sender whose SMTP relay answers only when told to."""

    def __init__(self, *, refuse: bool = False, answer: bool = True) -> None:
        self.refuse = refuse
        self.release = asyncio.Event()
        if answer:
            self.release.set()
        self.started = asyncio.Event()
        self.sent: list[str] = []

    async def send(self, *, to: str, subject: str, text: str) -> None:
        self.started.set()
        await self.release.wait()
        if self.refuse:
            raise ConnectionRefusedError("smtp relay down")
        self.sent.append(to)


def _link_email(**kw):
    return email_service.send_link_email(
        to="doctor@example.test",
        subject="shared",
        intro="Open this:",
        url="https://app.example.test/share/tok",
        password_protected=True,
        **kw,
    )


async def test_a_link_email_the_relay_accepts_in_time_reports_emailed(monkeypatch):
    relay = _Relay()
    monkeypatch.setattr("app.services.email.get_email_sender", lambda: relay)

    assert await _link_email(wait_s=2) is True
    assert relay.sent == ["doctor@example.test"]


async def test_a_stalled_relay_returns_within_the_wait_and_is_not_reported_as_emailed(
    monkeypatch,
):
    relay = _Relay(answer=False)  # black-holed: smtplib would sit 15 s per socket operation
    monkeypatch.setattr("app.services.email.get_email_sender", lambda: relay)
    before = set(email_service._BG_EMAIL_TASKS)

    emailed = await asyncio.wait_for(_link_email(wait_s=0.05), timeout=2)

    assert emailed is False  # not confirmed: the client tells the user to copy the link
    (task,) = email_service._BG_EMAIL_TASKS - before
    assert not task.done()  # still trying in the background — not abandoned
    relay.release.set()
    await asyncio.wait_for(task, timeout=2)
    assert relay.sent == ["doctor@example.test"]


async def test_a_refused_link_email_is_not_reported_as_emailed(monkeypatch, caplog):
    relay = _Relay(refuse=True)
    monkeypatch.setattr("app.services.email.get_email_sender", lambda: relay)

    with caplog.at_level(logging.WARNING, logger="app.services.email"):
        emailed = await _link_email(wait_s=2)

    assert emailed is False
    assert any("ConnectionRefusedError" in r.getMessage() for r in caplog.records)
    assert "doctor@example.test" not in caplog.text
    assert all(r.exc_info is None for r in caplog.records)


async def test_a_disconnecting_client_does_not_cancel_the_link_email(monkeypatch):
    """A cancelled handler (client gave up — app/db.py rolls back on CancelledError) must not
    take the send down with it: the link was already committed and returned nowhere else."""
    relay = _Relay(answer=False)
    monkeypatch.setattr("app.services.email.get_email_sender", lambda: relay)
    before = set(email_service._BG_EMAIL_TASKS)

    handler = asyncio.get_running_loop().create_task(_link_email(wait_s=30))
    await asyncio.wait_for(relay.started.wait(), timeout=2)
    handler.cancel()
    await asyncio.wait({handler}, timeout=2)
    assert handler.cancelled()

    (task,) = email_service._BG_EMAIL_TASKS - before
    assert not task.done()
    relay.release.set()
    await asyncio.wait_for(task, timeout=2)
    assert relay.sent == ["doctor@example.test"]


def test_drain_waits_for_this_loops_sends_and_skips_a_dead_loops():
    """pytest-asyncio gives every test its own loop. A send left pending when a loop closed
    stays in the set forever; gathering it from a later loop raises "attached to a different
    loop" in an unrelated test. The drain must wait for this loop's sends only. (Sync test:
    it runs the dead loop and the live one in turn.)"""
    dead = asyncio.new_event_loop()

    async def spawn_on_dead_loop() -> asyncio.Task[bool]:
        before = set(email_service._BG_EMAIL_TASKS)
        spawn_email(asyncio.sleep(3600))
        (stale,) = email_service._BG_EMAIL_TASKS - before
        return stale

    stale = dead.run_until_complete(spawn_on_dead_loop())
    dead.run_until_complete(asyncio.sleep(0))  # let it start, then abandon it
    dead.close()
    stale._log_destroy_pending = False  # type: ignore[attr-defined]  # deliberate, see above

    async def live() -> list[str]:
        ran: list[str] = []

        async def send() -> None:
            await asyncio.sleep(0)
            ran.append("sent")

        spawn_email(send())
        await asyncio.wait_for(email_service.drain_spawned_emails(), timeout=2)
        return ran

    try:
        assert asyncio.run(live()) == ["sent"]
    finally:
        email_service._BG_EMAIL_TASKS.discard(stale)
