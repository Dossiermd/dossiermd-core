"""One admission point for API and worker mail, with isolated recipient reserves."""

import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.services import email as mail
from app.services import email_budgets as budgets
from tests.source_roots import python_sources


@pytest.fixture(autouse=True)
def fresh_budget(monkeypatch):
    return budgets._console_store


def intent(purpose="invitation", to="recipient@example.test", **kw):
    import uuid

    return mail.MailIntent(purpose=purpose, to=to, dedupe_id=str(uuid.uuid4()), **kw)


async def test_recipient_coalescing_and_dedupe_do_not_resend(monkeypatch):
    sender = AsyncMock()
    monkeypatch.setattr(mail, "get_email_sender", lambda: sender)
    event = intent("access")
    assert await mail.send_email(event, "s", "body") == "sent"
    assert await mail.send_email(event, "s", "body") == "sent"
    assert await mail.send_email(intent("access"), "s", "body") == "suppressed"
    assert sender.send.await_count == 1


async def test_delivery_outcomes_distinguish_denial_from_existing_receipt(monkeypatch):
    monkeypatch.setattr(mail, "get_email_sender", lambda: AsyncMock())
    event = intent()
    sent = await mail.send_email(event, "s", "body")
    assert sent == "sent"
    duplicate = await mail.send_email(event, "s", "body")
    assert duplicate == "sent"
    for _ in range(2):
        await mail.send_email(intent(), "s", "body")
    denied = await mail.send_email(intent(), "s", "body")
    assert denied == "suppressed"
    assert denied.retry_after > 0


async def test_definite_failure_keeps_charge_for_all_retries(monkeypatch, fresh_budget):
    sender = AsyncMock()
    sender.send.side_effect = ConnectionRefusedError("private relay failure")
    monkeypatch.setattr(mail, "get_email_sender", lambda: sender)
    event = intent("ordinary")
    reservation = await mail.reserve_email(event)
    failed = await mail.send_email(event, "s", "body", reservation=reservation)
    assert failed == "failed"
    assert fresh_budget.values[budgets._event_key(event)][0]["state"] == "failed"
    counters = {k: v for k, v in fresh_budget.values.items() if ":event:" not in k}
    assert counters and all(value == 1 for value, _ in counters.values())
    assert failed == "failed"
    assert await mail.send_email(event, "s", "body", reservation=reservation) == "failed"
    sender.send.side_effect = None
    assert await mail.send_email(event, "s", "body") == "sent"
    assert all(fresh_budget.values[key][0] == 1 for key in counters)


@pytest.mark.parametrize(
    "stage",
    [
        *("connect", "tls", "auth", "mail", "rcpt", "rcpt_450", "rcpt_550"),
        *("data", "body", "body_451", "body_554", "quit"),
    ],
)
async def test_smtp_delivery_phase_controls_retry(monkeypatch, fresh_budget, stage):
    import smtplib
    import ssl

    failing = True
    bodies = []

    def connect(smtp, *args, **kwargs):
        if failing and stage == "connect":
            raise ConnectionRefusedError("private host")
        return 220, b"ready"

    def starttls(smtp, **kwargs):
        if failing and stage == "tls":
            raise ssl.SSLCertVerificationError("private host")

    def login(smtp, *args):
        if failing and stage == "auth":
            raise smtplib.SMTPAuthenticationError(535, b"private credentials")

    def send(smtp, command):
        smtp.command = command.encode() if isinstance(command, str) else command
        if smtp.command.endswith(b"\r\n.\r\n"):
            bodies.append(smtp.command)

    def reply(smtp):
        command = smtp.command.lower()
        phase = command.split(b" ", 1)[0].strip().decode()
        if command.endswith(b"\r\n.\r\n"):
            phase = "body"
            if failing and stage in {"body_451", "body_554"}:
                return int(stage.removeprefix("body_")), b"rejected"
        if failing and stage in {"rcpt_450", "rcpt_550"} and phase == "rcpt":
            return int(stage.removeprefix("rcpt_")), b"refused"
        if failing and phase == stage:
            raise smtplib.SMTPServerDisconnected("private relay reply")
        return {"data": (354, b"continue"), "quit": (221, b"bye")}.get(phase, (250, b"ok"))

    monkeypatch.setattr(smtplib.SMTP, "connect", connect)
    monkeypatch.setattr(smtplib.SMTP, "starttls", starttls)
    monkeypatch.setattr(smtplib.SMTP, "login", login)
    monkeypatch.setattr(smtplib.SMTP, "send", send)
    monkeypatch.setattr(smtplib.SMTP, "getreply", reply)
    sender = mail.SMTPEmailSender(
        host="smtp.example.test",
        port=587,
        username="account",
        password="secret",
        use_tls=True,
        from_addr="sender@example.test",
    )
    monkeypatch.setattr(mail, "get_email_sender", lambda: sender)
    event = intent("ordinary")
    reservation = await mail.reserve_email(event)
    result = await mail.send_email(event, "subject", "body", reservation=reservation)
    # Only the relay's permanent answer about this message is a refusal; an outage is not.
    assert reservation.refused is (stage in {"rcpt_550", "body_554"})
    assert result == ("sent" if stage == "quit" else "uncertain" if stage == "body" else "failed")
    uncertain = stage in {"body", "quit"}
    assert fresh_budget.values[budgets._event_key(event)][0]["state"] == (
        "accepted" if stage == "quit" else "uncertain" if uncertain else "failed"
    )
    failing = False
    assert await mail.send_email(event, "subject", "body") == (
        "uncertain" if stage == "body" else "sent"
    )
    assert len(bodies) == (2 if stage in {"body_451", "body_554"} else 1)


async def test_concurrent_invites_share_recipient_cap(monkeypatch):
    sender = AsyncMock()
    monkeypatch.setattr(mail, "get_email_sender", lambda: sender)
    outcomes = await asyncio.gather(*(mail.send_email(intent(), "s", "body") for _ in range(20)))
    assert outcomes.count("sent") == 3
    assert sender.send.await_count == 3


async def test_user_and_family_limits():
    for n in range(10):
        await mail.reserve_email(intent(to=f"{n}@example.test", user_id="user"))
    with pytest.raises(HTTPException) as exc:
        await mail.reserve_email(intent(to="other@example.test", user_id="user"))
    assert exc.value.status_code == 429
    assert exc.value.detail["code"] == "mail_rate_limited"
    for n in range(30):
        await mail.reserve_email(intent(to=f"family{n}@example.test", family_id="family"))
    with pytest.raises(HTTPException):
        await mail.reserve_email(intent(to="family-full@example.test", family_id="family"))


async def test_ordinary_partition_cannot_spend_access_or_security_reserve(monkeypatch):
    clock = [86400 * 20000 + 1]
    monkeypatch.setattr(budgets.time, "time", lambda: clock[0])
    for n in range(44):
        # Different ordinary pools can fill the partition without exceeding a pool's daily cap.
        purpose = "invitation" if n < 10 else ("sharing" if n < 34 else "ordinary")
        await mail.reserve_email(intent(purpose))
        clock[0] += 121  # span hours so the hourly caps cannot mask the daily partition
        if n % 3 == 2:
            clock[0] += 3600
    with pytest.raises(HTTPException):
        await mail.reserve_email(intent("ordinary"))
    await mail.reserve_email(intent("access"))
    clock[0] += 61  # Access and inbox-proven mail coalesce without sharing their quotas.
    await mail.reserve_email(intent("inbox_reset"))
    await mail.reserve_email(intent("security"))
    await mail.reserve_email(intent("verification"))


async def test_secops_has_its_own_partition(monkeypatch):
    clock = [86400 * 20000 + 1]
    monkeypatch.setattr(budgets.time, "time", lambda: clock[0])
    for _ in range(30):
        await mail.reserve_email(intent("security"))
        clock[0] += 360  # ten an hour, so only the daily partition can deny
    with pytest.raises(HTTPException):
        await mail.reserve_email(intent("security"))
    await mail.reserve_email(intent("secops"))


async def test_export_notices_cannot_spend_the_security_reserve(monkeypatch):
    """Co-members ordering exports, from any number of logins, run out of their own
    export_notice allowance (10 a day) and leave every security mail to the sign-in alerts."""
    clock = [86400 * 20000 + 1]
    monkeypatch.setattr(budgets.time, "time", lambda: clock[0])
    for _ in range(10):
        await mail.reserve_email(intent("export_notice"))
        clock[0] += 721  # five an hour, so only the daily cap can deny
    with pytest.raises(HTTPException) as exc:
        await mail.reserve_email(intent("export_notice"))
    assert exc.value.status_code == 429
    for _ in range(30):
        await mail.reserve_email(intent("security"))
        clock[0] += 360


async def test_takeover_alerts_cannot_spend_the_digests_allowance(monkeypatch):
    monkeypatch.setattr(budgets.time, "time", lambda: 86400 * 20000 + 1)
    for _ in range(30):
        await mail.reserve_email(intent("takeover_alert"))
    with pytest.raises(HTTPException) as exc:
        await mail.reserve_email(intent("takeover_alert"))
    assert exc.value.status_code == 429
    await mail.reserve_email(intent("secops"))


async def test_secops_allows_60_an_hour_per_recipient(monkeypatch):
    monkeypatch.setattr(budgets.time, "time", lambda: 86400 * 20000 + 1)
    for _ in range(60):
        await mail.reserve_email(intent("secops"))
    with pytest.raises(HTTPException) as exc:
        await mail.reserve_email(intent("secops"))
    assert exc.value.status_code == 429
    await mail.reserve_email(intent("secops", to="other@example.test"))


async def test_digest_dedupe_is_at_most_once(monkeypatch):
    sender = AsyncMock()
    monkeypatch.setattr(mail, "get_email_sender", lambda: sender)
    digest = mail.MailIntent("secops", "operator@example.test", "sha256-of-sorted-alert-ids")
    assert await mail.send_email(digest, "s", "body") == "sent"
    assert await mail.send_email(digest, "s", "body") == "sent"
    assert sender.send.await_count == 1


async def test_denied_digest_can_retry(monkeypatch, fresh_budget):
    clock = [86400 * 20000 + 1]
    monkeypatch.setattr(budgets.time, "time", lambda: clock[0])
    sender = AsyncMock()
    monkeypatch.setattr(mail, "get_email_sender", lambda: sender)
    for _ in range(60):
        await mail.reserve_email(intent("secops"))
    digest = intent("secops")
    assert await mail.send_email(digest, "s", "body") == "suppressed"
    assert budgets._event_key(digest) not in fresh_budget.values
    sender.send.assert_not_called()
    clock[0] += 3600
    assert await mail.send_email(digest, "s", "body") == "sent"
    assert sender.send.await_count == 1


async def test_rejection_does_not_change_store_and_recipient_is_hmac(fresh_budget):
    for _ in range(3):
        await mail.reserve_email(intent())
    before = dict(fresh_budget.values)
    with pytest.raises(HTTPException):
        await mail.reserve_email(intent())
    assert fresh_budget.values == before
    assert "recipient@example.test" not in repr(before)


@pytest.mark.parametrize("hang", [False, True])
async def test_store_outage_fails_closed_and_is_bounded(monkeypatch, hang):
    async def failed(*args):
        if hang:
            await asyncio.Event().wait()
        raise ConnectionError("TOKEN-SECRET")

    monkeypatch.setattr(budgets, "_eval", failed)
    monkeypatch.setattr(budgets, "ADMISSION_TIMEOUT_S", 0.02)
    monkeypatch.setattr(budgets, "_use_console_store", lambda: False)
    sender = AsyncMock()
    monkeypatch.setattr(mail, "get_email_sender", lambda: sender)
    with pytest.raises(HTTPException) as exc:
        await asyncio.wait_for(mail.reserve_email(intent()), timeout=0.5)
    assert exc.value.status_code == 503
    assert exc.value.headers["Retry-After"] == "5"
    assert await mail.send_email(intent(), "s", "body") == "failed"
    sender.send.assert_not_called()


async def test_reservation_cannot_be_reused_or_transferred(monkeypatch):
    sender = AsyncMock()
    monkeypatch.setattr(mail, "get_email_sender", lambda: sender)
    event = intent()
    reservation = await mail.reserve_email(event)
    assert (
        await mail.send_email(
            replace(event, to="other@example.test"), "s", "body", reservation=reservation
        )
        == "failed"
    )
    assert await mail.send_email(event, "s", "body", reservation=reservation) == "sent"
    assert await mail.send_email(event, "s", "body", reservation=reservation) == "sent"
    assert (
        await mail.send_email(
            replace(event, to="other@example.test"), "s", "body", reservation=reservation
        )
        == "failed"
    )
    assert await mail.send_email(event, "s", "body") == "sent"
    assert sender.send.await_count == 1


async def test_resumed_reservations_share_one_handover(monkeypatch, fresh_budget):
    sender = AsyncMock()
    monkeypatch.setattr(mail, "get_email_sender", lambda: sender)
    event = intent()
    first = await mail.reserve_email(event)
    retry = await mail.reserve_email(event)
    charged = dict(fresh_budget.values)
    assert await mail.send_email(event, "s", "body", reservation=first) == "sent"
    for _ in range(2):
        duplicate = await mail.send_email(event, "s", "body", reservation=retry)
        assert duplicate == "sent"
    assert sender.send.await_count == 1
    assert all(fresh_budget.values[k] == v for k, v in charged.items() if ":event:" not in k)


def test_all_purpose_limits_and_partitions():
    assert budgets.POLICY == {
        "access": (3, 6, None, None, None),
        "inbox_reset": (3, 10, None, None, None),
        "verification": (3, 10, 10, None, None),
        "invitation": (3, 10, 10, 30, 100),
        "sharing": (10, 30, 20, 50, 200),
        "security": (10, 30, 10, None, None),
        "export_notice": (5, 10, None, None, None),
        "takeover_alert": (30, 240, None, None, None),
        "secops": (60, 1440, None, None, None),
        "ordinary": (10, 30, 20, 50, 200),
    }
    assert budgets.PARTITIONS == {
        "ordinary": 44,
        "verification": 10,
        "access": 6,
        "inbox_reset": 10,
        "security": 30,
        "export_notice": 10,
        "takeover_alert": 240,
        "secops": 1440,
        "invite_proof": 20,
    }


def test_no_producer_can_bypass_the_facade():
    import ast
    from pathlib import Path

    offenders = []
    for path, _ in python_sources(Path(".")):
        if path.name == "email.py":
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ImportFrom) and any(
                n.name == "get_email_sender" for n in node.names
            ):
                offenders.append(str(path))
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr in {"send", "send_message", "_send_sync", "get_email_sender"}:
                    offenders.append(str(path))
    assert not offenders


async def test_verification_reservation_precedes_rotation(monkeypatch):
    from app.services import email_verification as verification

    session = AsyncMock()
    monkeypatch.setattr(
        verification,
        "reserve_email",
        AsyncMock(side_effect=HTTPException(503, "unavailable")),
        raising=False,
    )
    with pytest.raises(HTTPException):
        await verification.issue_challenge(
            session, purpose=verification.ChallengePurpose.signup, email="new@example.test"
        )
    session.execute.assert_not_called()
    session.add.assert_not_called()


async def test_anonymous_reset_known_and_unknown_spend_identically(monkeypatch, memory_auth_policy):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from starlette.requests import Request

    from app.api import auth
    from app.schemas import RequestResetRequest
    from app.services import password_reset

    sender = AsyncMock()
    monkeypatch.setattr(mail, "get_email_sender", lambda: sender)
    reservations = AsyncMock(wraps=auth.reserve_email)
    monkeypatch.setattr(auth, "reserve_email", reservations)
    request = Request(
        {
            "type": "http",
            "headers": [],
            "client": ("127.0.0.1", 123),
            "method": "POST",
            "path": "/auth/request-reset",
        }
    )

    class MailSession:
        """The spawned send owns a fresh session (SessionLocal), so serve the known account."""

        def __init__(self):
            self.commit = AsyncMock()
            self.flush = AsyncMock()
            self.add = Mock()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, model, key):
            return known_user

    known_user = None
    monkeypatch.setattr("app.db.SessionLocal", MailSession)
    for known in (True, False):
        address = "known@example.com" if known else "unknown@example.com"
        # A real user id: create_token refuses a non-UUID subject.
        user = SimpleNamespace(
            id="00000000-0000-4000-8000-000000000001",
            email=address,
            password_hash="hash",
            is_demo=False,
            is_active=True,
            token_version=0,
            totp_enabled=False,
            totp_secret=None,
            totp_recovery=None,
            email_verified_at=None,
        )
        if known:
            known_user = user
            # The spawned send runs after the loop: it must still find the KNOWN account.
            monkeypatch.setattr(
                password_reset, "lock_credential_user", AsyncMock(return_value=user)
            )
        session = AsyncMock()
        session.scalar.return_value = user if known else None
        session.execute.return_value = Mock(
            scalar_one_or_none=Mock(return_value=user if known else None)
        )
        for _ in range(2):
            assert (
                await auth.request_password_reset(
                    RequestResetRequest(email=address), request, session, None
                )
                is None
            )
    await mail.drain_spawned_emails(timeout=1)
    assert reservations.await_count == 4
    assert sender.send.await_count == 1


async def test_real_redis_atomic_recipient_limit(monkeypatch):
    """Deployment/CI integration gate; local fakes do not prove distributed atomicity."""
    import os
    from uuid import uuid4

    url = os.environ.get("DM_TEST_REDIS_URL")
    if not url:
        pytest.skip("DM_TEST_REDIS_URL not supplied; real Redis atomicity not exercised")
    monkeypatch.setattr(budgets.get_settings(), "redis_url", url)
    monkeypatch.setattr(budgets, "_use_console_store", lambda: False)
    sender = AsyncMock()
    monkeypatch.setattr(mail, "get_email_sender", lambda: sender)
    recipient = f"{uuid4().hex}@example.com"
    results = await asyncio.gather(
        *(mail.send_email(intent(to=recipient), "s", "body") for _ in range(30))
    )
    assert results.count("sent") == 3
    assert results.count("suppressed") == 27
    assert sender.send.await_count == 3


async def test_real_redis_event_retry_ownership_and_begin_retention(monkeypatch):
    import os

    from redis.asyncio import Redis

    url = os.environ.get("DM_TEST_REDIS_URL")
    if not url:
        pytest.skip("DM_TEST_REDIS_URL not supplied; real Redis event transitions not exercised")
    monkeypatch.setattr(budgets.get_settings(), "redis_url", url)
    monkeypatch.setattr(budgets, "_use_console_store", lambda: False)
    event = intent("ordinary", to=intent().dedupe_id + "@example.test")
    first, second = await asyncio.gather(mail.reserve_email(event), mail.reserve_email(event))
    key = budgets._event_key(event)
    async with Redis.from_url(url) as redis:
        # A receipt about to expire is renewed by begin, without renewing counters.
        await redis.expire(key, 30)
        assert await budgets.begin_email(first) == "sending"
        assert await redis.ttl(key) >= 86398
        await budgets.finish_email(first, "failed")
        assert await budgets.begin_email(second) == "sending"
        with pytest.raises(RuntimeError):
            await budgets.mark_email_body(first)
        await budgets.finish_email(first, "failed")
        assert await redis.hget(key, "state") == b"sending"
        await budgets.mark_email_body(second)
        await budgets.finish_email(second, "accepted")
        await budgets.finish_email(first, "failed")
        assert await redis.hget(key, "state") == b"accepted"
        assert await redis.hget(key, "owner") == second.owner.encode()
        assert await redis.hget(key, "charged") == b"1"
        assert await mail.send_email(event, "subject", "body") == "sent"
        recipient = budgets.opaque_id(event.to)
        counter_keys = [
            k async for k in redis.scan_iter(match=f"mail:{{outbound}}:*:{recipient}:*")
        ]
        assert len(counter_keys) == 3
        assert await redis.mget(counter_keys) == [b"1"] * 3


async def test_all_100_daily_allocations_are_hard_isolated_partitions(monkeypatch):
    day = 86400 * 20000
    clock = [day + 1]
    monkeypatch.setattr(budgets.time, "time", lambda: clock[0])
    # Fill ordinary first, across independent purpose pools and hourly windows.
    for purpose, count, start_hour, hourly in (
        ("ordinary", 30, 0, 10),
        ("sharing", 14, 3, 10),
        ("verification", 10, 5, 3),
        ("access", 6, 9, 3),
        ("inbox_reset", 10, 11, 3),
        ("security", 30, 15, 10),
    ):
        for n in range(count):
            clock[0] = day + (start_hour + n // hourly) * 3600 + n % hourly * 61 + 1
            await mail.reserve_email(intent(purpose))
    clock[0] = day + 19 * 3600
    for purpose in (
        "invitation",
        "sharing",
        "ordinary",
        "verification",
        "access",
        "inbox_reset",
        "security",
    ):
        with pytest.raises(HTTPException) as exc:
            await mail.reserve_email(intent(purpose))
        assert exc.value.status_code == 429
    clock[0] = day + 86400 + 1
    await mail.reserve_email(intent("ordinary"))  # UTC rollover opens the fixed windows


async def test_third_party_mail_cannot_spend_recipient_requested_codes(monkeypatch):
    """Invitations, share links and other mail anyone can send to an address must not
    use up the budget for the invite-proof or verification codes that address needs."""
    import uuid

    day = 86400 * 20001
    clock = [day + 1]
    monkeypatch.setattr(budgets.time, "time", lambda: clock[0])
    attacker_family, real_family = uuid.uuid4(), uuid.uuid4()
    attacker = uuid.uuid4()
    # Account A invites X ten times (paced by the 3/h recipient cap) and then asks for
    # proof codes on its own invitation until its pool is spent.
    for n in range(10):
        clock[0] = day + (n // 3) * 3600 + n % 3 * 61 + 1
        await mail.reserve_email(intent("invitation", user_id=attacker, family_id=attacker_family))
    for n in range(10):
        clock[0] = day + (4 + n // 3) * 3600 + n % 3 * 61 + 1
        await mail.reserve_email(
            intent(
                "invitation",
                user_id=attacker,
                family_id=attacker_family,
                recipient_requested=True,
            )
        )
    clock[0] = day + 8 * 3600 + 1
    with pytest.raises(HTTPException) as exc:
        await mail.reserve_email(intent("invitation", family_id=attacker_family))
    assert exc.value.status_code == 429
    with pytest.raises(HTTPException) as exc:
        await mail.reserve_email(
            intent("invitation", family_id=attacker_family, recipient_requested=True)
        )
    assert exc.value.status_code == 429
    # X's real family's invite-proof code is still admitted.
    await mail.reserve_email(intent("invitation", family_id=real_family, recipient_requested=True))
    # Filling the rest of the shared ordinary partition (the ten invitations already count)
    # with share links and other mail leaves X's own verification codes alone.
    for n in range(34):
        clock[0] = day + (9 + n // 10) * 3600 + n % 10 * 61 + 1
        await mail.reserve_email(intent("sharing" if n < 24 else "ordinary"))
    with pytest.raises(HTTPException):
        await mail.reserve_email(intent("ordinary"))
    await mail.reserve_email(intent("verification", user_id=uuid.uuid4()))


async def test_invite_proof_codes_to_one_address_are_bounded_across_families(monkeypatch):
    """The per-family pool alone let N families each send one address the full
    per-family allowance of invite-proof codes. A per-recipient partition bounds the total,
    and third-party mail to that address cannot spend it."""
    import uuid

    day = 86400 * 20002
    clock = [day + 1]
    monkeypatch.setattr(budgets.time, "time", lambda: clock[0])
    # Third-party mail fills its own partitions first; proof codes still flow.
    for n in range(10):
        clock[0] = day + (n // 3) * 3600 + n % 3 * 61 + 1
        await mail.reserve_email(intent("invitation", family_id=uuid.uuid4()))
    sent = 0
    for n in range(30):
        # A new family each time, so no per-family pool is ever full.
        clock[0] = day + (4 + n // 3) * 3600 + n % 3 * 61 + 1
        try:
            await mail.reserve_email(
                intent("invitation", family_id=uuid.uuid4(), recipient_requested=True)
            )
        except HTTPException as exc:
            assert exc.status_code == 429
            continue
        sent += 1
    assert sent == budgets.PARTITIONS["invite_proof"]
    # Another address is unaffected.
    await mail.reserve_email(
        intent(
            "invitation",
            to="someone-else@example.test",
            family_id=uuid.uuid4(),
            recipient_requested=True,
        )
    )


async def test_unknown_transport_outcome_is_never_retried(monkeypatch, caplog):
    sender = AsyncMock()
    sender.send.side_effect = ConnectionError("TOKEN-PASSWORD-SEARCH-SENTINEL")
    monkeypatch.setattr(mail, "get_email_sender", lambda: sender)
    event = intent()
    assert await mail.send_email(event, "private subject", "private text") == "uncertain"
    assert await mail.send_email(event, "private subject", "private text") == "uncertain"
    assert sender.send.await_count == 1
    assert "TOKEN-PASSWORD-SEARCH-SENTINEL" not in caplog.text
    assert "recipient@example.test" not in caplog.text
    assert all(r.exc_info is None for r in caplog.records)


def _redis_process_reservations(url, secret, scope, identity, results):
    """Separate interpreter/pool, like the API and worker processes."""
    from uuid import uuid4

    async def run():
        settings = budgets.get_settings()
        settings.redis_url = url
        settings.jwt_secret = secret
        settings.email_backend = "smtp"
        accepted, refused, unavailable = 0, 0, 0
        for _ in range(20):
            event = mail.MailIntent(
                "invitation",
                f"{identity}@example.com" if scope == "recipient" else f"{uuid4().hex}@example.com",
                str(uuid4()),
                user_id=identity if scope == "user" else None,
                family_id=identity if scope == "family" else None,
            )
            try:
                await mail.reserve_email(event)
                accepted += 1
            except HTTPException as exc:
                if exc.status_code == 429:
                    refused += 1
                else:
                    unavailable += 1
        return accepted, refused, unavailable

    results.put(asyncio.run(run()))


@pytest.mark.parametrize("scope,limit", [("recipient", 3), ("user", 10), ("family", 30)])
def test_real_redis_budgets_span_api_and_worker_processes(scope, limit):
    import multiprocessing
    import os
    from uuid import uuid4

    url = os.environ.get("DM_TEST_REDIS_URL")
    if not url:
        pytest.skip("DM_TEST_REDIS_URL not supplied; multi-process Redis gate not exercised")
    context = multiprocessing.get_context("spawn")
    results = context.Queue()
    identity = uuid4().hex
    processes = [
        context.Process(
            target=_redis_process_reservations,
            args=(url, budgets.get_settings().jwt_secret, scope, identity, results),
        )
        for _ in range(2)
    ]
    try:
        for process in processes:
            process.start()
        outcomes = [results.get(timeout=30) for _ in processes]
        for process in processes:
            process.join(timeout=5)
            assert process.exitcode == 0
        assert sum(row[0] for row in outcomes) == limit
        assert sum(row[1] for row in outcomes) == 40 - limit
        assert sum(row[2] for row in outcomes) == 0
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
                process.join(timeout=5)
        results.close()


@pytest.fixture
def smtp_wire(monkeypatch):
    """Exercise smtplib serialization/DATA without a socket or relay."""
    import smtplib
    from types import SimpleNamespace

    wire = SimpleNamespace(bodies=[], final=250, partial=False)

    def send(smtp, command):
        smtp.command = command.encode() if isinstance(command, str) else command
        if smtp.command.endswith(b"\r\n.\r\n"):
            wire.bodies.append(smtp.command)
            if wire.partial:
                raise smtplib.SMTPServerDisconnected("private mid-body failure")

    def reply(smtp):
        if smtp.command.endswith(b"\r\n.\r\n"):
            if wire.final is None:
                raise smtplib.SMTPServerDisconnected("private final reply lost")
            return wire.final, b"final"
        phase = smtp.command.lower().split(b" ", 1)[0].strip()
        return {b"data": (354, b"continue"), b"quit": (221, b"bye")}.get(phase, (250, b"ok"))

    monkeypatch.setattr(smtplib.SMTP, "connect", lambda *a, **kw: (220, b"ready"))
    monkeypatch.setattr(smtplib.SMTP, "send", send)
    monkeypatch.setattr(smtplib.SMTP, "getreply", reply)
    sender = mail.SMTPEmailSender(
        host="relay",
        port=587,
        username="",
        password="",
        use_tls=False,
        from_addr="sender@example.test",
    )
    monkeypatch.setattr(mail, "get_email_sender", lambda: sender)
    return wire


def _counters(store):
    return {k: v for k, v in store.values.items() if ":event:" not in k and ":coalesce" not in k}


async def test_memory_error_after_354_before_body_can_retry_once(
    monkeypatch, fresh_budget, smtp_wire
):
    import smtplib

    quote = smtplib._quote_periods
    monkeypatch.setattr(
        smtplib, "_quote_periods", lambda value: (_ for _ in ()).throw(MemoryError())
    )
    event = intent("ordinary")
    assert await mail.send_email(event, "s", "body") == "failed"
    assert smtp_wire.bodies == []
    assert fresh_budget.values[budgets._event_key(event)][0]["state"] == "failed"
    charged = _counters(fresh_budget)
    monkeypatch.setattr(smtplib, "_quote_periods", quote)
    assert await mail.send_email(event, "s", "body") == "sent"
    assert await mail.send_email(event, "s", "body") == "sent"
    assert len(smtp_wire.bodies) == 1
    assert _counters(fresh_budget) == charged


@pytest.mark.parametrize("operation", ["admit", "begin", "body", "finish"])
@pytest.mark.parametrize("committed", [False, True])
async def test_lost_state_reply_never_recharges_or_duplicates(
    monkeypatch, fresh_budget, smtp_wire, operation, committed
):
    clock = [1800000001]
    monkeypatch.setattr(budgets.time, "time", lambda: clock[0])
    monkeypatch.setattr(budgets, "_use_console_store", lambda: False)
    evaluate = budgets._eval
    lost = False

    async def losing_reply(keys, args):
        nonlocal lost
        if args[0] == operation and not lost:
            lost = True
            if committed:
                await evaluate(keys, args)
            raise ConnectionError("private Redis detail")
        return await evaluate(keys, args)

    monkeypatch.setattr(budgets, "_eval", losing_reply)
    event = intent("ordinary")
    first = await mail.send_email(event, "s", "body")
    assert first == ("uncertain" if operation in {"body", "finish"} else "failed")
    assert len(smtp_wire.bodies) == int(operation == "finish")
    charged = _counters(fresh_budget)
    if operation == "begin" and committed:
        assert await mail.send_email(event, "s", "body") == "failed"
        assert smtp_wire.bodies == []
    clock[0] += budgets.SEND_LEASE_SECONDS + 1
    # A lost body reply is conservative if applied; no body was written otherwise.
    retryable = operation in {"admit", "begin"} or (operation == "body" and not committed)
    # An acceptance that was recorded is reported as sent, without sending again.
    recorded = operation == "finish" and committed
    assert await mail.send_email(event, "s", "body") == (
        "sent" if retryable or recorded else "uncertain"
    )
    assert len(smtp_wire.bodies) == int(retryable or operation == "finish")
    assert all(value == 1 for value, _ in _counters(fresh_budget).values())
    if charged:
        assert _counters(fresh_budget) == charged


async def test_send_near_expiry_retains_event_for_24_hours_from_begin(
    monkeypatch, fresh_budget, smtp_wire
):
    clock = [1800000001]
    monkeypatch.setattr(budgets.time, "time", lambda: clock[0])
    event = intent("ordinary")
    reservation = await mail.reserve_email(event)
    clock[0] += 86399
    begun_at = clock[0]
    original = mail.SMTPEmailSender._send_sync

    def cross_expiry(sender, *args):
        clock[0] += 2
        return original(sender, *args)

    monkeypatch.setattr(mail.SMTPEmailSender, "_send_sync", cross_expiry)
    assert await mail.send_email(event, "s", "body", reservation=reservation) == "sent"
    state, expires = fresh_budget.values[budgets._event_key(event)]
    assert state["charged"] == "1" and state["state"] == "accepted"
    assert expires >= begun_at + 86400
    assert await mail.send_email(event, "s", "body") == "sent"
    assert len(smtp_wire.bodies) == 1


async def test_losing_worker_cannot_release_new_owners_acceptance(
    monkeypatch, fresh_budget, smtp_wire
):
    import smtplib
    import threading

    clock = [1800000001]
    monkeypatch.setattr(budgets.time, "time", lambda: clock[0])
    entered = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    calls = 0

    def connect(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(timeout=5)
            raise ConnectionRefusedError("private loser")
        return 220, b"ready"

    monkeypatch.setattr(smtplib.SMTP, "connect", connect)
    event = intent("ordinary")
    first = asyncio.create_task(mail.send_email(event, "s", "body"))
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        charged = _counters(fresh_budget)
        assert await mail.send_email(event, "s", "body") == "failed"
        clock[0] += budgets.SEND_LEASE_SECONDS + 1
        assert await mail.send_email(event, "s", "body") == "sent"
        release.set()
        assert await first == "failed"
        assert fresh_budget.values[budgets._event_key(event)][0]["state"] == "accepted"
        assert await mail.send_email(event, "s", "body") == "sent"
        assert len(smtp_wire.bodies) == 1
        assert _counters(fresh_budget) == charged
    finally:
        release.set()
        await first


@pytest.mark.parametrize("phase", ["body", "body_and_finish", "finish"])
async def test_uncertain_logs_one_class_only_warning(monkeypatch, smtp_wire, caplog, phase):
    import logging

    caplog.set_level(logging.WARNING, logger=mail.__name__)
    event = intent()
    reservation = await mail.reserve_email(event)
    if phase in {"body_and_finish", "finish"}:
        monkeypatch.setattr(
            mail, "finish_email", AsyncMock(side_effect=ConnectionError("PRIVATE REDIS"))
        )
    caplog.clear()
    smtp_wire.partial = phase in {"body", "body_and_finish"}
    assert (
        await mail.send_email(
            event,
            "PRIVATE SUBJECT",
            "PRIVATE BODY",
            reservation=reservation,
        )
        == "uncertain"
    )
    records = [r for r in caplog.records if r.name == mail.__name__]
    assert len(records) == 1
    message = records[0].getMessage()
    assert "purpose=invitation" in message and "outcome=uncertain" in message
    assert f"event={budgets.opaque_id(event.dedupe_id)}" in message
    if phase in {"body", "body_and_finish"}:
        assert "SMTPServerDisconnected" in message
    elif phase == "finish":
        assert "ConnectionError" in message
    assert not any(word in message for word in (event.to, "PRIVATE", "private"))
    assert records[0].exc_info is None


async def test_a_stopped_event_loop_does_not_hold_the_send_thread(monkeypatch):
    """At shutdown the loop can stop while a send thread is about to write the body."""
    monkeypatch.setattr(mail, "_BODY_MARK_WAIT_S", 0.05)
    monkeypatch.setattr(mail, "mark_email_body", lambda _: asyncio.sleep(0))
    reservation = await mail.reserve_email(intent())
    stopped = asyncio.new_event_loop()
    try:
        async with asyncio.timeout(5):
            with pytest.raises(budgets.MailBodyUnconfirmed):
                await asyncio.to_thread(mail._mark_body, reservation, stopped)
        # Let the late marker finish before the loop closes.
        await asyncio.to_thread(stopped.run_until_complete, asyncio.sleep(0.01))
    finally:
        stopped.close()


async def test_a_busy_event_loop_does_not_lose_the_mail(monkeypatch, smtp_wire):
    import time

    mark = mail.mark_email_body

    async def busy(reservation):
        time.sleep(0.2)  # the loop is held for longer than one check
        await mark(reservation)

    monkeypatch.setattr(mail, "_BODY_MARK_WAIT_S", 0.05)
    monkeypatch.setattr(mail, "mark_email_body", busy)
    assert await mail.send_email(intent(), "s", "body") == "sent"
    assert len(smtp_wire.bodies) == 1
