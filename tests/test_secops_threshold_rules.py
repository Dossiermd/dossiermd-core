"""The basic tier's threshold rules, through the real hooks and real rediscovery, each with its near miss."""

from collections.abc import Iterable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app import db
from app.audit.log import record_audit
from app.config import get_settings
from app.main import app
from app.models.audit import ActorType, AuditAction
from app.models.secops import SecopsAlert, SecopsEvent
from app.models.user import User
from app.services.file_scan import SCAN_PRINCIPAL
from app.services.secops import pseudonym
from app.services.secops.detectors import Window
from app.services.secops.detectors.threshold import evaluate_threshold
from app.services.secops.rules import RULE_BY_ID
from tests.operator_cases import HOSTED, ConsoleBrowser, operator_settings
from tests.secops_helpers import alerts, tick_now
from tests.test_admin_issuer import EMAIL as OPERATOR_EMAIL
from tests.test_admin_issuer import _seed
from tests.test_auth_session_end import _register
from tests.test_secops_hooks_auth import _enable_totp, _login, _totp_challenge

pytestmark = pytest.mark.usefixtures("secops_on")

DEVICE = "threshold-device"
WRONG = "not the right password at all"
LOCAL = "127.0.0.1"
LOGIN_FAILED = "login.failed"
HOUR_AGO = timedelta(hours=1)


async def _fired(rule_id: str) -> list[SecopsAlert]:
    result = await tick_now()
    assert result.ran and result.failed_rules == ()
    async with db.SessionLocal() as session:
        return await alerts(session, rule_id)


async def _stored(rule_id: str) -> list[SecopsAlert]:
    async with db.SessionLocal() as session:
        return await alerts(session, rule_id)


@pytest.fixture
def open_limits(memory_auth_policy):
    """The volume is the point of these tests: forgets every admission decision made so far."""

    def forget() -> None:
        memory_auth_policy.failures.clear()
        memory_auth_policy.counters.clear()
        memory_auth_policy.reservations.clear()
        memory_auth_policy.pending.clear()

    return forget


@asynccontextmanager
async def _from_address(ip: str):
    transport = ASGITransport(app=app, client=(ip, 50000))
    async with AsyncClient(transport=transport, base_url="http://test") as http:
        yield http


async def _failed_logins(http, emails: Iterable[str], forget) -> None:
    for email in emails:
        reply = await _login(http, email, WRONG, DEVICE)
        assert reply.status_code == 401, reply.text
        forget()


def _strangers(count: int) -> list[str]:
    return [f"stranger-{index}@example.com" for index in range(count)]


def _network(ip: str = LOCAL) -> str:
    return pseudonym.network_keys(ip)[0].hex()


def _coarse(ip: str) -> str:
    return pseudonym.network_keys(ip)[1].hex()


async def _account(client, email: str) -> UUID:
    await _register(client, email, DEVICE)
    async with db.SessionLocal() as session:
        return await session.scalar(select(User.id).where(User.email == email))


async def _audit(
    action: AuditAction,
    *,
    actor_type: ActorType,
    actor_id: str,
    count: int = 1,
    family_id: UUID | None = None,
    reason: str | None = None,
    resource: bool = False,
) -> None:
    async with db.SessionLocal() as session:
        for _ in range(count):
            await record_audit(
                session,
                actor_type=actor_type,
                actor_id=actor_id,
                action=action,
                family_id=family_id,
                resource=str(uuid4()) if resource else None,
                reason=reason,
            )
        await session.commit()


# --- ato ---------------------------------------------------------------------------------------


async def test_credential_stuffing_fires(client, open_limits):
    await _failed_logins(client, _strangers(10), open_limits)

    fired = await _fired("ato.credential_stuffing")

    by_entity = {(row.entity_type, row.entity_key): row for row in fired}
    assert ("network", _network()) in by_entity
    assert by_entity["network", _network()].evidence["observed"] == 10
    assert ("coarse", _coarse(LOCAL)) in by_entity


async def test_credential_stuffing_fires_on_coarse(client, open_limits):
    for index in range(10):
        address = f"198.51.100.{index + 1}"
        async with _from_address(address) as http:
            await _failed_logins(http, [f"spread-{index}@example.com"], open_limits)

    fired = await _fired("ato.credential_stuffing")

    assert [(row.entity_type, row.entity_key) for row in fired] == [
        ("coarse", _coarse("198.51.100.1"))
    ]


async def test_credential_stuffing_near_miss(client, open_limits):
    await _failed_logins(client, _strangers(9), open_limits)
    assert await _fired("ato.credential_stuffing") == []


async def test_brute_force_fires(client, open_limits):
    email = "brute@example.com"
    user_id = await _account(client, email)
    await _failed_logins(client, [email] * 10, open_limits)

    [alert] = await _fired("ato.brute_force")

    assert (alert.entity_type, alert.entity_key) == ("account", str(user_id))
    assert alert.evidence["observed"] == 10
    assert await _stored("ato.credential_stuffing") == []


async def test_brute_force_near_miss(client, open_limits):
    email = "almost-brute@example.com"
    await _account(client, email)
    await _failed_logins(client, [email] * 9, open_limits)
    assert await _fired("ato.brute_force") == []


async def _second_factor_failures(client, email: str, count: int, forget) -> UUID:
    registered = await _register(client, email, DEVICE)
    await _enable_totp(client, registered["access_token"])
    for _ in range(count):
        wrong = await client.post(
            "/auth/2fa/verify",
            json={"challenge": await _totp_challenge(client, email), "code": "000000"},
        )
        assert wrong.status_code == 400, wrong.text
        forget()
    async with db.SessionLocal() as session:
        return await session.scalar(select(User.id).where(User.email == email))


async def test_second_factor_burst_fires(client, open_limits):
    user_id = await _second_factor_failures(client, "burst@example.com", 5, open_limits)
    [alert] = await _fired("ato.second_factor_burst")
    assert (alert.entity_type, alert.entity_key) == ("account", str(user_id))


async def test_second_factor_burst_near_miss(client, open_limits):
    await _second_factor_failures(client, "almost-burst@example.com", 4, open_limits)
    assert await _fired("ato.second_factor_burst") == []


async def _recover(client, email: str, phrase: str):
    return await client.post(
        "/auth/recover-account",
        json={"email": email, "recovery_code": phrase, "new_password": "brand-new-password-1"},
    )


async def test_recovery_used_fires(client, mail):
    email = "recovered@example.com"
    phrase = (await _register(client, email, DEVICE))["recovery_code"]
    reply = await _recover(client, email, phrase)
    assert reply.status_code == 204, reply.text

    [alert] = await _fired("ato.recovery_used")

    async with db.SessionLocal() as session:
        user_id = await session.scalar(select(User.id).where(User.email == email))
    assert (alert.entity_type, alert.entity_key) == ("account", str(user_id))


async def test_recovery_used_near_miss(client, mail):
    email = "wrong-phrase@example.com"
    await _register(client, email, DEVICE)
    reply = await _recover(client, email, "abandon " * 23 + "art")
    assert reply.status_code == 400
    assert await _fired("ato.recovery_used") == []


async def test_refresh_reuse_fires(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "session_mode", "enforce")
    user_id = await _account(client, "replayed@example.com")
    await _audit(
        AuditAction.session_reuse,
        actor_type=ActorType.user,
        actor_id=str(user_id),
        resource=True,
    )

    [alert] = await _fired("ato.refresh_reuse")

    assert (alert.entity_type, alert.entity_key) == ("account", str(user_id))


async def test_refresh_reuse_near_miss(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "session_mode", "enforce")
    await _audit(
        AuditAction.session_reuse,
        actor_type=ActorType.admin,
        actor_id=str(uuid4()),
        resource=True,
    )
    assert await _fired("ato.refresh_reuse") == []


async def test_refresh_reuse_stays_off_in_prepare(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "session_mode", "prepare")
    user_id = await _account(client, "prepare-mode@example.com")
    await _audit(
        AuditAction.session_reuse,
        actor_type=ActorType.user,
        actor_id=str(user_id),
        resource=True,
    )
    assert await _fired("ato.refresh_reuse") == []


# --- exfil -------------------------------------------------------------------------------------


async def _probe_links(client, count: int, *, first: int = 0) -> None:
    # A link is guessed through the one open route (the /shared token URLs answer a
    # fixed 410 and are no longer a link lookup); each miss is the open's uniform 404.
    for index in range(first, first + count):
        reply = await client.post(
            "/capabilities/open", json={"purpose": "report", "token": f"guess-{index}"}
        )
        assert (reply.status_code, reply.json()) == (
            404,
            {"detail": {"code": "capability_unavailable"}},
        ), reply.text


async def test_link_enumeration_fires(client):
    await _probe_links(client, 30)
    [alert] = await _fired("exfil.link_enumeration")
    assert (alert.entity_type, alert.entity_key) == ("network", _network())
    assert alert.evidence["observed"] == 30


async def test_link_enumeration_near_miss(client):
    await _probe_links(client, 29)
    assert await _fired("exfil.link_enumeration") == []


# --- operator ----------------------------------------------------------------------------------


async def _operator_failures(client, count: int, forget) -> None:
    await _seed()
    with operator_settings():
        async with ConsoleBrowser(client, HOSTED[1]) as browser:
            for _ in range(count):
                await browser.begin_signin()
                reply = await browser.post(
                    "/admin/auth/login", {"email": OPERATOR_EMAIL, "password": WRONG}
                )
                assert reply.status_code == 401, reply.text
                forget()


async def test_operator_signin_failures_fires(client, open_limits):
    await _operator_failures(client, 5, open_limits)
    [alert] = await _fired("insider.operator_signin_failures")
    assert (alert.entity_type, alert.entity_key) == ("instance", "instance")
    assert alert.evidence["observed"] == 5


async def test_operator_signin_failures_near_miss(client, open_limits):
    await _operator_failures(client, 4, open_limits)
    assert await _fired("insider.operator_signin_failures") == []


async def test_operator_session_reuse_fires(client):
    admin_id = uuid4()
    await _audit(
        AuditAction.session_reuse,
        actor_type=ActorType.admin,
        actor_id=str(admin_id),
        resource=True,
    )

    [alert] = await _fired("insider.operator_session_reuse")

    assert (alert.entity_type, alert.entity_key) == ("operator", str(admin_id))


async def test_operator_session_reuse_near_miss(client):
    user_id = await _account(client, "patient-reuse@example.com")
    await _audit(
        AuditAction.session_reuse,
        actor_type=ActorType.user,
        actor_id=str(user_id),
        resource=True,
    )
    assert await _fired("insider.operator_session_reuse") == []


# --- platform ----------------------------------------------------------------------------------


async def test_malware_upload_fires(client):
    await _audit(
        AuditAction.document_malware_blocked,
        actor_type=SCAN_PRINCIPAL.actor_type,
        actor_id=SCAN_PRINCIPAL.actor_id,
        family_id=uuid4(),
        resource=True,
    )
    [alert] = await _fired("platform.malware_upload")
    assert (alert.entity_type, alert.entity_key) == ("instance", "instance")


async def test_malware_upload_near_miss(client):
    await _audit(
        AuditAction.admin_user_deactivate,
        actor_type=ActorType.admin,
        actor_id=str(uuid4()),
        resource=True,
    )
    assert await _fired("platform.malware_upload") == []


# --- Threshold semantics -----------------------------------------------------------------------


NOW = datetime(2026, 11, 6, 12, 0, tzinfo=UTC)
WINDOW = Window(start=NOW - HOUR_AGO, end=NOW)
STUFFING = RULE_BY_ID["ato.credential_stuffing"]
SPRAYED = RULE_BY_ID["ato.brute_force"]
NETWORK = b"\xaa" * 32


def _event(at: datetime, **columns) -> SecopsEvent:
    columns.setdefault("key_id", pseudonym.key_id())
    return SecopsEvent(
        bucket=at.replace(second=0, microsecond=0),
        dedupe_key=uuid4().bytes * 2,
        kind=LOGIN_FAILED,
        category="account",
        attrs={},
        count=columns.pop("count", 1),
        first_seen_at=columns.pop("first_seen_at", at.replace(microsecond=0)),
        last_seen_at=at,
        **columns,
    )


async def _user() -> UUID:
    user = User(email=f"{uuid4().hex}@example.com", password_hash="unused", display_name="Test")
    async with db.SessionLocal() as session:
        session.add(user)
        await session.commit()
        return user.id


async def _evaluate(rule, *rows, window=WINDOW):
    async with db.SessionLocal() as session:
        session.add_all(rows)
        await session.commit()
        return await evaluate_threshold(session, rule, window)


def _subject() -> bytes:
    return uuid4().bytes * 2


async def test_a_row_with_no_principal_is_not_a_principal(client):
    at = NOW - timedelta(minutes=5)
    rows = [_event(at, network_hash=NETWORK, subject_hash=_subject()) for _ in range(9)]
    # The collector's last degrade step keeps the signal and drops who it was about.
    rows += [_event(at, network_hash=NETWORK) for _ in range(5)]
    assert await _evaluate(STUFFING, *rows) == []


async def test_user_and_subject_count_as_separate_principals(client):
    at = NOW - timedelta(minutes=5)
    rows = [_event(at, network_hash=NETWORK, subject_hash=_subject()) for _ in range(9)]
    rows.append(_event(at, network_hash=NETWORK, user_id=await _user()))
    [fire] = await _evaluate(STUFFING, *rows)
    assert (fire.rule_id, fire.observed) == (STUFFING.id, 10)


async def test_a_coalesced_row_counts_its_count(client):
    user_id = await _user()
    [fire] = await _evaluate(
        SPRAYED, _event(NOW - timedelta(minutes=5), user_id=user_id, count=12), window=WINDOW
    )
    assert fire.observed == 12
    assert (fire.entity_type, fire.entity_key) == ("account", str(user_id))


async def test_evidence_until_is_the_latest_reading(client):
    user_id = await _user()
    latest = NOW - timedelta(minutes=2)
    [fire] = await _evaluate(
        SPRAYED,
        _event(NOW - timedelta(minutes=5), user_id=user_id, count=9),
        _event(latest, user_id=user_id),
    )
    assert fire.evidence_until == latest


async def test_rows_outside_the_window_do_not_count(client):
    user_id = await _user()
    window = Window(start=NOW - timedelta(minutes=15), end=NOW)
    assert (
        await _evaluate(
            SPRAYED,
            _event(window.start - timedelta(seconds=1), user_id=user_id, count=10),
            _event(window.end + timedelta(seconds=1), user_id=user_id, count=10),
            window=window,
        )
        == []
    )


async def test_a_row_that_began_before_the_window_counts_while_it_still_reads(client):
    user_id = await _user()
    window = Window(start=NOW - timedelta(minutes=15), end=NOW)
    begins = window.start - timedelta(seconds=20)
    row = _event(
        window.start + timedelta(seconds=20), user_id=user_id, count=10, first_seen_at=begins
    )
    row.bucket = begins.replace(second=0)
    [fire] = await _evaluate(SPRAYED, row, window=window)
    assert fire.observed == 10


async def test_a_row_under_a_rotated_key_is_not_counted(client):
    user_id = await _user()
    assert (
        await _evaluate(
            SPRAYED, _event(NOW - timedelta(minutes=5), user_id=user_id, count=10, key_id="0" * 16)
        )
        == []
    )


async def test_a_row_with_no_entity_groups_under_nothing(client):
    # An erased account's rows lose their user id, and must not fire as an account called None.
    assert await _evaluate(SPRAYED, _event(NOW - timedelta(minutes=5), count=10)) == []
