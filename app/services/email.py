"""Outbound email — a tiny pluggable sender, mirroring the KMS backend pattern.

Explicit non-hosted ``ConsoleEmailSender`` prints local mail. Hosted staging and
production require verified SMTP; set
``DM_EMAIL_BACKEND=smtp`` + the ``DM_SMTP_*`` vars to send real mail. Sending is
always **best-effort** at the call site — a delivery failure must never break the
action that triggered it (the invite token/link is also returned from the API as
a fallback). No third-party SDK; SMTP uses the stdlib in a worker thread.
"""

from __future__ import annotations

import asyncio
import datetime
import io
import logging
import smtplib
import ssl
import time
from collections.abc import AsyncIterator, Buffer, Callable, Coroutine
from contextlib import AbstractAsyncContextManager, asynccontextmanager, nullcontext
from email.message import EmailMessage
from functools import lru_cache
from typing import Any, Literal, Protocol
from urllib.parse import quote
from uuid import uuid4

from fastapi import HTTPException

from app.config import get_settings
from app.services.email_budgets import (
    SEND_LEASE_SECONDS,
    MailBodyUnconfirmed,
    MailOutcome,
    begin_email,
    finish_email,
    mark_email_body,
    opaque_id,
)
from app.services.email_budgets import (
    MailIntent as MailIntent,
)
from app.services.email_budgets import (
    MailReservation as MailReservation,
)
from app.services.email_budgets import (
    reserve_email as reserve_email,
)
from app.services.email_html import render_html

_logger = logging.getLogger(__name__)


class MailResult(str):
    """String outcome retained for best-effort callers, with a bounded retry hint."""

    retry_after: int

    def __new__(cls, outcome: MailOutcome, *, retry_after: int = 0) -> MailResult:
        result = super().__new__(cls, outcome)
        result.retry_after = retry_after
        return result


class MailTransportError(Exception):
    def __init__(self, error_type: str, *, uncertain: bool, refused: bool = False) -> None:
        super().__init__(error_type)
        self.error_type = error_type
        self.uncertain = uncertain
        self.refused = refused


class _SMTPReplyReader(io.RawIOBase):
    """Recheck the send deadline even within a dribbling or multiline reply."""

    def __init__(self, smtp: _SMTP) -> None:
        self._smtp = smtp

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Buffer) -> int:
        self._smtp._bound_socket()
        sock = self._smtp.sock
        if sock is None:
            raise smtplib.SMTPServerDisconnected("mail socket closed")
        return sock.recv_into(buffer)


class _SMTP(smtplib.SMTP):
    delivery_uncertain = False
    accepted = False
    before_data: Callable[[], None] | None = None

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self._deadline = time.monotonic() + SEND_LEASE_SECONDS - 1
        super().__init__(*args, **kwargs)

    def _bound_socket(self) -> None:
        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("mail send deadline")
        if self.sock is not None:
            self.sock.settimeout(min(15, remaining))

    def send(self, s: str | Buffer) -> None:
        self._bound_socket()
        super().send(s)

    def getreply(self) -> tuple[int, bytes]:
        self._bound_socket()
        if self.file is None:
            self.file = io.BufferedReader(_SMTPReplyReader(self))
        return super().getreply()

    def data(self, msg: str | Buffer) -> tuple[int, bytes]:
        self.putcmd("data")
        code, reply = self.getreply()
        if code != 354:
            raise smtplib.SMTPDataError(code, reply)
        # Prepare ALL bytes before recording body: even MemoryError here is retryable.
        if isinstance(msg, str):
            msg = smtplib._fix_eols(msg).encode("ascii")  # type: ignore[attr-defined]
        body = smtplib._quote_periods(msg)  # type: ignore[attr-defined]
        if not body.endswith(b"\r\n"):
            body += b"\r\n"
        body += b".\r\n"
        if self.before_data is not None:
            self.before_data()
        self._bound_socket()
        self.delivery_uncertain = True
        self.send(body)
        code, reply = self.getreply()
        if 400 <= code <= 599:
            self.delivery_uncertain = False
        elif code == 250:
            self.accepted = True
            self.delivery_uncertain = False
        return code, reply


# How often a send thread waiting for the event loop checks that the loop still runs.
_BODY_MARK_WAIT_S = 5.0


def _mark_body(reservation: MailReservation, loop: asyncio.AbstractEventLoop) -> None:
    """From a send thread: record on ``loop`` that the body is about to go out. A busy loop gets
    to it, but one that stopped at shutdown never does, and the thread would hold up the exit."""
    marked = asyncio.run_coroutine_threadsafe(mark_email_body(reservation), loop)
    while True:
        try:
            return marked.result(timeout=_BODY_MARK_WAIT_S)
        except TimeoutError:
            if not loop.is_running():
                raise MailBodyUnconfirmed() from None


class EmailSender(Protocol):
    async def send(self, *, to: str, subject: str, text: str) -> None: ...


class ConsoleEmailSender(EmailSender):
    """Prints the email instead of sending — the default, so the link is always
    visible in the server console (dev / self-host / air-gapped) with no setup.
    Uses print (not the logger) so it shows regardless of log configuration."""

    async def send(self, *, to: str, subject: str, text: str) -> None:
        print(
            f"\n=== [DossierMD email · console backend] ===\n"
            f"To: {to}\nSubject: {subject}\n\n{text}\n"
            f"============================================\n",
            flush=True,
        )


class SMTPEmailSender(EmailSender):
    def __init__(
        self,
        *,
        host: str,
        port: int,
        username: str,
        password: str,
        use_tls: bool,
        from_addr: str,
    ) -> None:
        self._host, self._port = host, port
        self._username, self._password = username, password
        self._use_tls, self._from = use_tls, from_addr

    def _send_sync(
        self,
        to: str,
        subject: str,
        text: str,
        before_data: Callable[[], None] | None = None,
        purpose: str | None = None,
    ) -> None:
        smtp = None
        refused = False
        try:
            msg = EmailMessage()
            msg["From"] = self._from
            msg["To"] = to
            msg["Subject"] = subject
            msg.set_content(text)  # the plain-text part, exactly as the caller wrote it
            try:
                html = render_html(subject, text, purpose, web_base_url())
            except Exception:  # noqa: BLE001 — styling must never block the plain-text mail
                html = None
            if html is not None:
                msg.add_alternative(html, subtype="html")  # multipart/alternative, same words
            with _SMTP(self._host, self._port, timeout=15) as smtp:
                smtp.before_data = before_data
                if self._use_tls:
                    smtp.starttls(context=ssl.create_default_context())
                if self._username:
                    smtp.login(self._username, self._password)
                try:
                    smtp.send_message(msg)
                except smtplib.SMTPRecipientsRefused as exc:
                    refused = all(code >= 500 for code, _ in exc.recipients.values())
                    raise
                except smtplib.SMTPDataError as exc:
                    refused = exc.smtp_code >= 500
                    raise
                except smtplib.SMTPNotSupportedError:  # an address the relay cannot take
                    refused = True
                    raise
        except Exception as exc:
            if smtp is not None and getattr(smtp, "accepted", False) is True:
                return  # QUIT failure cannot undo the final DATA 250.
            raise MailTransportError(
                type(exc).__name__,
                uncertain=isinstance(exc, MailBodyUnconfirmed)
                or bool(smtp and smtp.delivery_uncertain),
                refused=refused,
            ) from None

    async def send(
        self, *, to: str, subject: str, text: str, reservation: MailReservation | None = None
    ) -> None:
        # Run blocking SMTP off the event loop.
        loop = asyncio.get_running_loop()

        def before_data() -> None:
            if reservation is not None:
                _mark_body(reservation, loop)

        purpose = reservation.intent.purpose if reservation is not None else None
        await asyncio.to_thread(self._send_sync, to, subject, text, before_data, purpose)


def email_delivery_configured() -> bool:
    """True when SMTP delivery is configured rather than console output."""
    settings = get_settings()
    return settings.email_backend == "smtp" and bool(settings.smtp_host.strip())


@lru_cache
def get_email_sender() -> EmailSender:
    s = get_settings()
    s.validate_hosted_mail()
    if s.email_backend == "smtp" and not s.smtp_host.strip():
        raise RuntimeError("DM_SMTP_HOST is required for the SMTP backend.")
    if s.email_backend == "smtp":
        return SMTPEmailSender(
            host=s.smtp_host,
            port=s.smtp_port,
            username=s.smtp_username,
            password=s.smtp_password.get_secret_value(),
            use_tls=s.smtp_use_tls,
            from_addr=s.email_from,
        )
    if s.email_backend != "console":
        raise RuntimeError("DM_EMAIL_BACKEND must be console or smtp.")
    return ConsoleEmailSender()


async def send_email(
    intent: MailIntent,
    subject: str,
    text: str,
    *,
    reservation: MailReservation | None = None,
    _transport: EmailSender | None = None,
    egress_guard: Callable[[], AbstractAsyncContextManager[bool]] | None = None,
    text_factory: Callable[[], str] | None = None,
) -> MailResult:
    """Only outbound entry point. Advisory delivery never fails a committed domain action."""
    event_id = opaque_id(intent.dedupe_id)
    begun = False
    outcome: MailOutcome = "failed"
    error_type: str | None = None

    def result(outcome: MailOutcome, *, retry_after: int = 0) -> MailResult:
        if reservation is not None and reservation.intent == intent:
            reservation.outcome = outcome
        if error_type:
            _logger.warning(
                "mail purpose=%s event=%s outcome=%s error=%s",
                intent.purpose,
                event_id,
                outcome,
                error_type,
            )
        else:
            log = _logger.warning if outcome == "uncertain" else _logger.info
            log("mail purpose=%s event=%s outcome=%s", intent.purpose, event_id, outcome)
        return MailResult(outcome, retry_after=retry_after)

    try:
        if reservation is None:
            reservation = await reserve_email(intent)
        if reservation.intent != intent:
            raise ValueError("mail reservation scope mismatch")
        if reservation.used:
            return result(reservation.outcome, retry_after=reservation.retry_after)
        reservation.used = True
        state = await begin_email(reservation)
        if state == "accepted":  # the relay took it on an earlier attempt
            return result("sent")
        if state in {"body", "uncertain"}:
            return result("uncertain")
        if state != "sending" or reservation.retry_after:
            return result("failed", retry_after=reservation.retry_after)
        begun = True  # No transport or body write without a confirmed begin reply.
        async with egress_guard() if egress_guard is not None else nullcontext(True) as allowed:
            if not allowed:
                outcome = "suppressed"
            else:
                get_settings().validate_hosted_mail()
                sender = _transport or get_email_sender()
                if text_factory is not None:
                    text = text_factory()
                if isinstance(sender, SMTPEmailSender):
                    await sender.send(
                        to=intent.to, subject=subject, text=text, reservation=reservation
                    )
                else:
                    await mark_email_body(reservation)
                    await sender.send(to=intent.to, subject=subject, text=text)
                outcome = "sent"
    except HTTPException as exc:
        outcome = "suppressed" if exc.status_code == 429 else "failed"
        error_type = type(exc).__name__
        return result(outcome, retry_after=int((exc.headers or {}).get("Retry-After", "5")))
    except Exception as exc:  # noqa: BLE001 — advisory delivery
        uncertain = bool(begun and reservation and reservation.body_started) and not isinstance(
            exc, (ConnectionRefusedError, ssl.SSLError, smtplib.SMTPAuthenticationError)
        )
        if isinstance(exc, MailTransportError):
            uncertain = exc.uncertain
            if reservation is not None:
                reservation.refused = exc.refused
        elif isinstance(exc, MailBodyUnconfirmed):
            uncertain = True
        outcome = "uncertain" if uncertain else "failed"
        error_type = exc.error_type if isinstance(exc, MailTransportError) else type(exc).__name__
    if reservation is not None and begun:
        try:
            await finish_email(reservation, "accepted" if outcome == "sent" else outcome)
        except Exception as exc:  # noqa: BLE001 — a missing outcome write never permits resend
            error_type = error_type or type(exc).__name__
            if reservation.body_started:
                outcome = "uncertain"
    return result(outcome)


# Strong refs for fire-and-forget sends: the event loop keeps only a weak reference to a
# task, so an unreferenced send could be garbage-collected mid-flight and silently dropped.
_BG_EMAIL_TASKS: set[asyncio.Task[bool]] = set()

# How long a request waits for SMTP before it answers without the outcome. A healthy relay
# accepts a message in about a second; a stalled one holds each socket operation for smtplib's
# 15 s timeout, past the tightest client deadline (iOS 10 s), and the client's retry then
# duplicates what the request created. Well under that deadline: the request has its own work
# to do and, on a degraded connection, a slow network to cross.
EMAIL_WAIT_S = 3.0


async def _send_logging_failure(
    coro: Coroutine[Any, Any, object], label: str | None = None
) -> bool:
    """Keep arbitrary labels and exception text out of diagnostic logs."""
    try:
        result = await coro
    except asyncio.CancelledError:
        _logger.warning("mail outcome=cancelled")
        raise
    except Exception as exc:  # noqa: BLE001 — response already committed
        _logger.warning("mail outcome=failed error=%s", type(exc).__name__)
        return False
    return result not in (False, "failed", "suppressed", "uncertain")


def _spawn(coro: Coroutine[Any, Any, object], *, label: str | None = None) -> asyncio.Task[bool]:
    task = asyncio.get_running_loop().create_task(_send_logging_failure(coro, label))
    _BG_EMAIL_TASKS.add(task)
    task.add_done_callback(_BG_EMAIL_TASKS.discard)
    return task


async def drain_spawned_emails(timeout: float | None = None) -> None:
    """Wait (up to ``timeout``) for this event loop's spawned sends — for a test before it
    asserts on a captured sender, or shutdown before the loop cancels what is left.

    Only this loop's: a loop that closed with a send pending (every pytest-asyncio test has
    its own) leaves that task in the set forever, and awaiting it from another loop raises."""
    loop = asyncio.get_running_loop()
    mine = {t for t in _BG_EMAIL_TASKS if t.get_loop() is loop}
    if mine:
        await asyncio.wait(mine, timeout=timeout)


def spawn_email(
    coro: Coroutine[Any, Any, object], *, label: str | None = None
) -> asyncio.Task[bool]:
    """Send mail WITHOUT holding up the response.

    An awaited send stalls the request for as long as SMTP takes — smtplib's 15 s timeout is
    per socket operation, so a slow or black-holed relay outlasts every client deadline. The
    client then retries a request that had already succeeded and duplicates the invitation,
    share link or seat it created. Spawned, the response returns at once.

    Call it only AFTER ``await session.commit()``: the send starts at the caller's next await,
    and ``get_session``'s implicit commit runs after the handler returns, so mail spawned
    earlier can go out for a change that then fails to commit. The coroutine must not use the
    request's session (closed by the time it runs) — build it from values captured up front,
    and resolve anything that can fail loudly (``invite_link()`` refusing a missing base URL)
    before spawning, or the error becomes a logged warning after a 2xx.
    Failures are logged without exception text or caller labels: there is no response left
    to fail. ``label`` is retained for source compatibility but never emitted.
    Returns the task, for a caller that reports the outcome after a BOUNDED wait
    (``asyncio.wait({task}, timeout=EMAIL_WAIT_S)`` — never a bare await; see
    ``send_link_email`` and ``app/api/units.py _send_invite_email``)."""
    return _spawn(coro, label=label)


def web_base_url() -> str:
    """The origin every outward-facing link is built from. The localhost fallback exists for the
    dev loop ONLY: outside development a missing base URL is a configuration error, not a default
    (it silently minted unreachable share links)."""
    s = get_settings()
    configured = s.web_base_url.strip() or s.public_base_url.strip()
    if configured:
        return configured.rstrip("/")
    if s.environment != "development":
        raise RuntimeError(
            "DM_WEB_BASE_URL is not set; refusing to build a link that would point at localhost."
        )
    return "http://localhost:7401"


CapabilityLanding = Literal[
    "invite",
    "verify_email",
    "reset",
    "signin",
    "intake",
    "report",
    "document",
    "support",
    "gift",
    "sender_confirmation",
]
# The tokenless landing each mailed capability opens. The bearer token rides the URL
# FRAGMENT, which never reaches a server, proxy or referrer; the browser exchanges it for a
# memory-only handle. Pinned with the web reader by tests/fixtures/capability_links_v1.json.
CAPABILITY_LANDINGS: dict[str, str] = {
    "invite": "/accept-invite",
    "verify_email": "/verify-email",
    "reset": "/reset",
    "signin": "/login",
    "intake": "/intake",
    "report": "/report",
    "document": "/share",
    "support": "/contact/thread",
    "gift": "/gift",
    "sender_confirmation": "/confirm-sender",
}


def capability_fragment(token: str) -> str:
    """``token=<value>``, every byte except RFC 3986 unreserved characters percent-encoded.
    TWIN: web lib/invites.ts capabilityFragment ↔ Android ui/Invites.kt ↔ iOS UI/Invites.swift."""
    return "token=" + quote(token, safe="")


def capability_link(purpose: CapabilityLanding, token: str) -> str:
    """The one builder for a mailed or copied capability: a tokenless path, an empty query
    and the token in the fragment. Never interpolate a token into a path or query."""
    return f"{web_base_url()}{CAPABILITY_LANDINGS[purpose]}#{capability_fragment(token)}"


OUTWARD_SHARE_SUBJECT = "A health report has been shared with you"


def outward_share_intro(
    sender: str | None, expires_at: datetime.datetime, *, password: bool
) -> str:
    """The one body for every outward share email: it names neither the person
    nor the report or file, which are health information in a mailbox and relay we do not
    control (and which the server cannot read in a device-held family). ``sender`` is the
    login's plain display name, ``Someone`` when blank."""
    who = (sender or "").strip() or "Someone"
    day = expires_at.astimezone(datetime.UTC) if expires_at.tzinfo else expires_at
    when = f"{day.day} {day.strftime('%B %Y')}"
    proof = " and enter the password you were given" if password else ""
    return (
        f"{who} has shared a health report with you through DossierMD. Open the link{proof}. "
        f"The link stops working on {when}."
    )


def invite_link(token: str) -> str:
    return capability_link("invite", token)


def signin_link(token: str) -> str:
    return capability_link("signin", token)


def reset_link(token: str) -> str:
    """Promoted together with enforce: only an enforce reset has the hash-indexed row
    a handle opens. A prepare link keeps its query form; its open answers
    ``reset_prepare_transport`` and the page posts the token to ``/auth/reset-password``."""
    if get_settings().session_mode == "enforce":
        return capability_link("reset", token)
    return f"{web_base_url()}/reset?token={token}"


def verify_email_link(token: str) -> str:
    return capability_link("verify_email", token)


def intake_link(token: str) -> str:
    return capability_link("intake", token)


async def send_link_email(
    *,
    to: str,
    subject: str,
    intro: str,
    url: str,
    password_protected: bool,
    wait_s: float | None = None,
    user_id: object | None = None,
    family_id: object | None = None,
    dedupe_id: str | None = None,
    reservation: MailReservation | None = None,
    egress_guard: Callable[[], AbstractAsyncContextManager[bool]] | None = None,
    raise_on_policy_denial: bool = False,
) -> bool:
    """Best-effort email of a capability link (document / report share link), with a
    reminder to get the password separately when protected. Returns True if the relay accepted;
    delivery failure must not fail the action that created the link. HTTP mint callers opt
    into a 404 for a known policy denial, which invalidates the capability itself.

    A request handler passes ``wait_s=EMAIL_WAIT_S`` (call it after the commit): the send then
    runs as a spawned task and this returns once it finishes or the wait runs out, whichever
    is first. True still means the relay took the message — never merely "queued": clients
    show ``emailed`` as delivered, and a user who believes it closes the sheet without copying
    a link and password that are returned only once. A send still in flight reads False (the
    client says to copy the link) and carries on in the background; neither running out of
    time nor the client disconnecting cancels it."""
    policy_denied = False

    @asynccontextmanager
    async def observed_guard() -> AsyncIterator[bool]:
        nonlocal policy_denied
        async with egress_guard() if egress_guard is not None else nullcontext(True) as allowed:
            policy_denied = not allowed
            yield allowed

    lines = [intro, "", url]
    if password_protected:
        lines += [
            "",
            "The sender will give you the password separately. You'll need it to open this link.",
        ]
    lines += [
        "",
        "This link will expire, and the sender can revoke it at any time. If you didn't "
        "expect it, you can ignore this email.",
    ]
    try:
        intent = (
            reservation.intent
            if reservation
            else MailIntent("sharing", to, dedupe_id or str(uuid4()), user_id, family_id)
        )
        send = send_email(
            intent, subject, "\n".join(lines), reservation=reservation, egress_guard=observed_guard
        )
        if wait_s is not None:
            task = _spawn(send)
            # asyncio.wait never cancels the task, on timeout or when this handler is cancelled.
            done, _ = await asyncio.wait({task}, timeout=wait_s)
            emailed = task in done and not task.cancelled() and task.result()
        else:
            emailed = await send == "sent"
    except Exception as exc:  # noqa: BLE001 — delivery is best-effort
        _logger.warning("mail purpose=sharing outcome=failed error=%s", type(exc).__name__)
        emailed = False
    # Propagate only an observed policy refusal, including one whose budget finalization
    # outlasted the wait. Never reacquire send-held locks or wait beyond the HTTP deadline.
    if raise_on_policy_denial and policy_denied:
        raise HTTPException(404, "feature not available")
    return emailed
