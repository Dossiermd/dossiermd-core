"""Hash-only SSE ticket store, shared session authority and cleanup.

Host feedback on SQLite. The lock/commit races are proven on PostgreSQL in
tests/test_sse_tickets_pg.py.
"""

from __future__ import annotations

import base64
import hashlib
from datetime import UTC, datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import delete, insert, select, update

from app.models import (
    AuthSession,
    BrowserAuthContext,
    Family,
    Membership,
    SseTicket,
    User,
    UserDevice,
)
from app.services import sessions as core
from app.services import sse_tickets as tickets
from tests.sse_cases import TICKET_NOW, sse_case
from tests.test_sessions_core import LocalHarness
from tests.test_sessions_pg import secret_absent

AUTH_REASON = "Account authentication state; never restored or exported with family health data."
A = "A" * 43
UNDERSCORE = "_" * 42 + "8"


def _ok(value):
    __tracebackhide__ = True
    accepted = True
    try:
        tickets.hash_ticket(value)
    except tickets.TicketRefused:
        accepted = False
    return accepted


# --- Schema and exclusions ------------------------------------------------------


def test_sse_ticket_is_account_state_with_no_plaintext_column():
    table = SseTicket.__table__
    assert table.name == "sse_tickets"
    assert "secret_hash" in table.c
    assert "family_id" not in table.c
    assert not {"ticket", "token", "url", "plaintext", "ip", "user_agent"}.intersection(
        table.c.keys()
    )
    targets = {fk.target_fullname for fk in table.foreign_keys}
    assert {"auth_sessions.id", "users.id", "user_devices.id"} == targets
    assert all(fk.ondelete == "CASCADE" for fk in table.foreign_keys)
    assert table.c.secret_hash.unique
    for column in table.columns:
        if hasattr(column.type, "timezone"):
            assert column.type.timezone, column.name


def test_sse_tickets_have_exact_auth_exclusions_and_retention():
    from app.backup.archive import BACKUP_EXCLUDED_TABLES, BACKUP_TABLES
    from app.export.portable import _DATA_KEYS, ARCHIVE_EXCLUDED_TABLES, ARCHIVE_TABLES
    from app.export.viewer import VIEWER_DATASETS
    from app.services.erasure.sweep import ERASE_EXCLUDED_TABLES, erase_tables
    from app.services.retention import RETENTION_RULES

    assert BACKUP_EXCLUDED_TABLES["sse_tickets"] == AUTH_REASON
    assert ARCHIVE_EXCLUDED_TABLES["sse_tickets"] == AUTH_REASON
    assert "sse_tickets" in ERASE_EXCLUDED_TABLES
    assert RETENTION_RULES["sse_tickets"].action == "existing"
    assert "five minutes" in RETENTION_RULES["sse_tickets"].reason
    assert "sse_tickets" not in {model.__tablename__ for model, _, _ in BACKUP_TABLES}
    assert "sse_tickets" not in ARCHIVE_TABLES
    assert "sse_tickets" not in _DATA_KEYS
    assert "sse_tickets" not in VIEWER_DATASETS
    assert "sse_tickets" not in {t.name for t in erase_tables()}


def test_prune_runs_every_minute():
    from app.worker.main import WorkerSettings

    jobs = [
        job
        for job in WorkerSettings.cron_jobs
        if getattr(job.coroutine, "__wrapped__", job.coroutine).__name__ == "prune_sse_tickets_job"
    ]
    assert len(jobs) == 1 and jobs[0].minute == set(range(60))


# --- Format, hash, issuance and atomic redemption --------------------------------


def test_ticket_format_is_canonical_43_character_base64url():
    assert _ok(A) and _ok(UNDERSCORE) and _ok("-" * 42 + "w")
    for bad in (
        "A" * 42,
        "A" * 44,
        "A" * 42 + "B",  # non-canonical trailing bits
        "A" * 42 + "=",
        "A" * 41 + "==",
        "A" * 42 + ".",
        " " + "A" * 42,
        "A" * 42 + "Ä",
        "",
        None,
        b"A" * 43,
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJl",
    ):
        assert not _ok(bad), repr(bad)[:12]
    digest = tickets.hash_ticket(A)
    expected = hashlib.sha256(b"dossiermd/sse-ticket/v1\x00" + A.encode("ascii")).hexdigest()
    assert digest == expected and len(digest) == 64
    # A purpose hash: never the refresh-secret hash of the same bytes.
    assert digest != core.hash_refresh(A)
    for _ in range(32):
        raw = tickets._mint()
        assert len(raw) == 43 and _ok(raw)
        assert len(base64.urlsafe_b64decode(raw + "=")) == 32
    assert repr(tickets.TicketRefused()) == "TicketRefused()"
    assert str(tickets.TicketRefused()) == ""


@pytest.fixture
def harness(db_session):
    return LocalHarness(db_session.bind)


async def test_ticket_consumes_once_and_never_extends_session(harness, monkeypatch):
    async with sse_case(harness, monkeypatch) as c:
        before = await c.core.read_session()
        issued = await c.issue()
        row = await c.row(issued.ticket)
        assert row.secret_hash == tickets.hash_ticket(issued.ticket)
        assert row.expires_at - row.issued_at == timedelta(seconds=60)
        assert issued.expires_at == TICKET_NOW + timedelta(seconds=60)
        assert row.consumed_at is None and row.scope == "events:read"
        assert row.family_ids == [str(c.core.family_id)]
        for text_form in (repr(row), repr(issued), str(vars(row))):
            secret_absent(issued.ticket, text_form)
        grant = await c.consume(issued.ticket)
        assert grant.authority.session_id == c.core.initial.session_id
        assert grant.family_ids == frozenset({c.core.family_id})
        secret_absent(issued.ticket, repr(grant))
        with pytest.raises(tickets.TicketRefused):
            await c.consume(issued.ticket)
        assert (await c.row(issued.ticket)).consumed_at is not None
        after = await c.core.read_session()
        assert after.idle_expires_at == before.idle_expires_at
        assert after.absolute_expires_at == before.absolute_expires_at
        assert after.current_generation == before.current_generation
        assert after.last_refreshed_at == before.last_refreshed_at


async def test_each_issue_is_a_distinct_ticket(harness, monkeypatch):
    async with sse_case(harness, monkeypatch) as c:
        first, second = await c.issue(), await c.issue()
        distinct = first.ticket != second.ticket
        assert distinct
        assert len(await c.rows()) == 2


@pytest.mark.parametrize(
    "offset,admitted",
    [
        (timedelta(seconds=59, microseconds=999999), True),
        (timedelta(seconds=60), False),
        (timedelta(seconds=61), False),
    ],
)
@pytest.mark.parametrize("zone", ["UTC", "Europe/London", "Asia/Kathmandu"])
async def test_admission_window_is_sixty_elapsed_seconds(
    harness, monkeypatch, offset, admitted, zone
):
    async with sse_case(harness, monkeypatch) as c:
        issued = await c.issue()
        c.at((TICKET_NOW + offset).astimezone(ZoneInfo(zone)))
        if admitted:
            await c.consume(issued.ticket)
            consumed = (await c.row(issued.ticket)).consumed_at
            assert consumed.replace(tzinfo=UTC) == TICKET_NOW + offset
        else:
            with pytest.raises(tickets.TicketRefused):
                await c.consume(issued.ticket)
            assert (await c.row(issued.ticket)).consumed_at is None


async def test_london_dst_fold_is_the_same_instant(harness, monkeypatch):
    """2026-10-25 01:30 London occurs twice; elapsed seconds, not wall time, decide."""
    async with sse_case(harness, monkeypatch) as c:
        first_fold = datetime(2026, 10, 25, 1, 30, tzinfo=ZoneInfo("Europe/London"))
        c.at(first_fold)
        issued = await c.issue()
        second_fold = first_fold.replace(fold=1)
        c.at(second_fold)  # one hour later in UTC: wall clock equal, ticket expired
        with pytest.raises(tickets.TicketRefused):
            await c.consume(issued.ticket)


async def _mutate(c, change):
    async with c.harness.observer() as session:
        if change == "session_revoked":
            await session.execute(
                update(AuthSession).values(revoked_at=TICKET_NOW, revocation_reason="logout")
            )
        elif change == "account_version":
            await session.execute(update(User).values(token_version=User.token_version + 1))
        elif change == "inactive":
            await session.execute(update(User).values(is_active=False))
        elif change == "device_revoked":
            await session.execute(update(UserDevice).values(revoked_at=TICKET_NOW))
        elif change == "device_epoch":
            await session.execute(update(UserDevice).values(auth_epoch=UserDevice.auth_epoch + 1))
        elif change == "ticket_device_epoch":
            await session.execute(update(SseTicket).values(device_epoch=SseTicket.device_epoch + 1))
        elif change == "ticket_version":
            await session.execute(update(SseTicket).values(token_version=7))
        elif change == "ticket_session":
            other = await c.core.create(device_id=None)
            await session.execute(update(SseTicket).values(session_id=other.result.session_id))
        elif change == "ticket_region":
            await session.execute(update(SseTicket).values(region="us"))
        elif change == "ticket_issuer":
            await session.execute(update(SseTicket).values(issuer="https://app.us.example.org"))
        elif change == "ticket_deployment":
            await session.execute(update(SseTicket).values(deployment_epoch=uuid4()))
        elif change == "ticket_context":
            await session.execute(
                update(SseTicket).values(browser_context_id=uuid4(), browser_epoch=0)
            )
        await session.commit()
    if change == "deployment_restored":
        from app.config import get_settings

        c.monkeypatch.setattr(get_settings(), "auth_deployment_epoch", uuid4())
    elif change == "region_moved":
        from app.config import get_settings

        c.monkeypatch.setattr(get_settings(), "auth_region", "us")


REFUSALS = [
    "session_revoked",
    "account_version",
    "inactive",
    "device_revoked",
    "device_epoch",
    "ticket_device_epoch",
    "ticket_version",
    "ticket_session",
    "ticket_region",
    "ticket_issuer",
    "ticket_deployment",
    "ticket_context",
    "deployment_restored",
    "region_moved",
    "idle_expired",
]


@pytest.mark.parametrize("change", REFUSALS)
async def test_refused_admission_mutates_nothing(harness, monkeypatch, change):
    async with sse_case(harness, monkeypatch) as c:
        if change == "idle_expired":
            # Issue a ticket that is itself still fresh when the session idles out.
            c.at(c.core.initial.idle_expires_at - timedelta(seconds=50))
        issued = await c.issue()
        await _mutate(c, change)
        if change == "idle_expired":
            c.at(c.core.initial.idle_expires_at)
        before = await c.core.read_session()
        with pytest.raises(tickets.TicketRefused) as refused:
            await c.consume(issued.ticket)
        assert refused.value.args == ()
        assert (await c.row(issued.ticket)).consumed_at is None
        after = await c.core.read_session()
        for name in ("revoked_at", "idle_expires_at", "current_generation", "last_refreshed_at"):
            assert getattr(after, name) == getattr(before, name), name


async def test_browser_ticket_binds_its_context(harness, monkeypatch):
    async with sse_case(harness, monkeypatch, transport="browser") as c:
        issued = await c.issue()
        row = await c.row(issued.ticket)
        assert row.browser_context_id == c.core.browser.context_id
        assert row.browser_epoch == 0
        later = await c.issue()
        async with harness.observer() as session:
            await session.execute(update(BrowserAuthContext).values(epoch=1))
            await session.commit()
        with pytest.raises(tickets.TicketRefused):
            await c.consume(issued.ticket)
        async with harness.observer() as session:
            await session.execute(update(BrowserAuthContext).values(epoch=0, state="signed_out"))
            await session.commit()
        with pytest.raises(tickets.TicketRefused):
            await c.consume(later.ticket)


async def test_issue_refuses_an_ended_session_without_writing(harness, monkeypatch):
    async with sse_case(harness, monkeypatch) as c:
        authority = await c.authority()
        await _mutate(c, "session_revoked")
        async with harness.observer() as session:
            with pytest.raises(tickets.TicketRefused):
                await tickets.issue_ticket(session, authority=authority)
        assert await c.rows() == []


async def test_header_binding_uses_install_id_and_mismatch_leaves_ticket_unspent(
    harness, monkeypatch
):
    async with sse_case(harness, monkeypatch) as c:
        install = (await c.core.device()).client_device_id
        native, browser = await c.issue(), await c.issue()
        for wrong in (str(c.core.device_id), install + "x", "", "é"):
            with pytest.raises(tickets.TicketRefused):
                await c.consume(native.ticket, device_header=wrong)
        assert (await c.row(native.ticket)).consumed_at is None
        await c.consume(native.ticket, device_header=install)
        await c.consume(browser.ticket)  # browser EventSource and Android send no header


async def test_rollback_after_update_leaves_ticket_unused(harness, monkeypatch):
    async with sse_case(harness, monkeypatch) as c:
        issued = await c.issue()
        async with harness.observer() as session:
            await tickets.consume_ticket(session, presented=issued.ticket, device_header=None)
            await session.rollback()
        assert (await c.row(issued.ticket)).consumed_at is None
        await c.consume(issued.ticket)


async def _add_family(c):
    family_id = uuid4()
    async with c.harness.observer() as session:
        session.add(Family(id=family_id, name="Synthetic second family"))
        await session.flush()
        session.add(Membership(user_id=c.core.user_id, family_id=family_id))
        await session.commit()
    return family_id


async def _remove_membership(c, family_id):
    async with c.harness.observer() as session:
        await session.execute(
            delete(Membership).where(
                Membership.user_id == c.core.user_id, Membership.family_id == family_id
            )
        )
        await session.commit()


async def test_scope_is_a_ceiling_intersected_with_current_memberships(harness, monkeypatch):
    async with sse_case(harness, monkeypatch) as c:
        second = await _add_family(c)
        issued = await c.issue()
        assert (await c.row(issued.ticket)).family_ids == sorted(
            [str(c.core.family_id), str(second)]
        )
        # Removed between issue and consume: admission drops only that family.
        await _remove_membership(c, second)
        grant = await c.consume(issued.ticket)
        assert grant.family_ids == frozenset({c.core.family_id})
        state = await c.scope(grant)
        assert state == tickets.StreamState(frozenset({c.core.family_id}), False)
        # Re-added after admission: an addition (fresh ticket), never an enlarged grant.
        async with harness.observer() as session:
            session.add(Membership(user_id=c.core.user_id, family_id=second))
            await session.commit()
        state = await c.scope(grant)
        assert state.family_ids == frozenset({c.core.family_id}) and state.added
        # Removed between two scope checks: dropped from the intersection.
        await _remove_membership(c, c.core.family_id)
        state = await c.scope(grant)
        assert state.family_ids == frozenset() and state.added


async def test_open_stream_scope_ends_with_the_session(harness, monkeypatch):
    async with sse_case(harness, monkeypatch) as c:
        grant = await c.consume((await c.issue()).ticket)
        # Ticket expiry alone never ends an admitted stream.
        c.at(TICKET_NOW + timedelta(hours=1))
        assert (await c.scope(grant)).family_ids == frozenset({c.core.family_id})
        await c.core.advance_device_epoch()
        with pytest.raises(tickets.StreamEnded):
            await c.scope(grant)


# --- Bounded cleanup ------------------------------------------------------


async def test_prune_boundary_batch_and_equal_treatment(harness, monkeypatch):
    async with sse_case(harness, monkeypatch) as c:
        spent = await c.issue()
        await c.consume(spent.ticket)
        unused = await c.issue()
        expires = TICKET_NOW + timedelta(seconds=60)

        async def prune(at, limit=1000):
            async with harness.observer() as session:
                count = await tickets.prune_sse_tickets(session, now=at, limit=limit)
                await session.commit()
                return count

        assert await prune(expires + timedelta(minutes=4, seconds=59, microseconds=999999)) == 0
        assert len(await c.rows()) == 2
        assert await prune(expires + timedelta(minutes=5), limit=1) == 1
        assert len(await c.rows()) == 1
        assert await prune(expires + timedelta(minutes=5)) == 1
        assert await c.rows() == []
        assert unused.expires_at == spent.expires_at
        # Pruning wrote nothing else: no session activity.
        assert (await c.core.read_session()).current_generation == 0


@pytest.mark.parametrize("parent", ["user", "session", "device"])
async def test_tickets_cascade_with_login_session_and_device(harness, monkeypatch, parent):
    async with sse_case(harness, monkeypatch) as c:
        await c.issue()
        async with harness.observer() as session:
            model, key = {
                "user": (User, c.core.user_id),
                "session": (AuthSession, c.core.initial.session_id),
                "device": (UserDevice, c.core.device_id),
            }[parent]
            await session.execute(delete(model).where(model.id == key))
            await session.commit()
        async with harness.observer() as session:
            assert (await session.scalars(select(SseTicket))).all() == []


async def _seed_expired(c, count):
    """Bulk rows expired well past the five-minute window (Core insert, distinct digests)."""
    authority = await c.authority()
    issued = datetime(2026, 10, 26, 11, tzinfo=UTC)
    rows = [
        {
            "id": uuid4(),
            "secret_hash": hashlib.sha256(f"bulk:{n}".encode()).hexdigest(),
            "session_id": authority.session_id,
            "user_id": authority.user_id,
            "device_id": authority.device_id,
            "device_epoch": authority.device_epoch,
            "token_version": authority.token_version,
            "realm": "user",
            "region": authority.region,
            "issuer": authority.issuer,
            "audience": authority.audience,
            "deployment_epoch": authority.deployment_epoch,
            "scope": "events:read",
            "family_ids": [],
            "issued_at": issued,
            "expires_at": issued + timedelta(seconds=60),
            "consumed_at": issued if n % 2 else None,
        }
        for n in range(count)
    ]
    async with c.harness.observer() as session:
        await session.execute(insert(SseTicket), rows)
        await session.commit()


@pytest.mark.parametrize("cap,remaining", [(10, 0), (2, 500)])
async def test_prune_job_drains_a_backlog_beyond_one_batch(
    harness, monkeypatch, db_session, cap, remaining
):
    """Review fold-in: one 1000-row batch a minute fell behind above ~1000 tickets/min."""
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app import db
    from app.worker.main import prune_sse_tickets_job

    async with sse_case(harness, monkeypatch) as c:
        await _seed_expired(c, 2500)
        monkeypatch.setattr(db, "SessionLocal", async_sessionmaker(db_session.bind))
        monkeypatch.setattr(tickets, "PRUNE_MAX_BATCHES", cap)
        assert await prune_sse_tickets_job({}) == 2500 - remaining
        assert len(await c.rows()) == remaining
