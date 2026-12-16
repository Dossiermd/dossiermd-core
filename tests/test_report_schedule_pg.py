"""Combined report replay and erasure races use real PostgreSQL transaction locks."""

from __future__ import annotations

import asyncio
import datetime
import uuid
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select, text

from app import db, deps
from app.api import reports
from app.models.audit import AuditAction, AuditLog
from app.models.family import Family, Membership, Role
from app.models.idempotency import IdempotencyKey
from app.models.report import ProfileShareLink, ReportSchedule
from app.services import report_schedule
from app.services.erasure import sweep
from app.services.idempotency import form_endpoint
from app.services.inbound_mail import retention
from app.services.units import ACCESS_PAUSED_STATUS
from app.tasks import InlineDispatcher
from tests.report_review_cases import (  # noqa: F401 — enforced_mode is a fixture
    enforced_mode,
    mint_report_link,
)
from tests.test_creator_access_pg import WAIT_S, _blocked, _tasks, _watch_lock
from tests.test_report_schedule_safety import _make_due
from tests.test_share_links import _auth, _ctx
from tests.test_share_password_email import _schedule
from tests.test_viewer_permissions import _add_co_member

pytestmark = [pytest.mark.pg, pytest.mark.usefixtures("enforced_mode")]


async def test_reservation_collision_preserves_family_lock_until_replay_commits(
    pg_client, monkeypatch, *, mail
):
    owner, family, person = await _ctx(pg_client, f"replay-owner-{uuid.uuid4().hex}@example.com")
    creator = await _add_co_member(
        pg_client,
        owner,
        family,
        f"replay-creator-{uuid.uuid4().hex}@example.com",
        "member",
        mail=mail,
    )
    creator_id = uuid.UUID((await pg_client.get("/me", headers=_auth(creator))).json()["id"])
    created = await _schedule(pg_client, creator, family, person)
    key = f"report-collision-{uuid.uuid4().hex}"
    reserving, replaying, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    replay_state, cutter_state, cutting = {}, {}, asyncio.Event()
    original_reserve, original_lock = reports.reserve, reports._locked_schedule

    async def observe_reserve(session, *args, **kwargs):
        replay_state["pid"] = await session.scalar(text("SELECT pg_backend_pid()"))
        reserving.set()
        return await original_reserve(session, *args, **kwargs)

    async def pause_replay(session, *args):
        replaying.set()
        await asyncio.wait_for(release.wait(), WAIT_S)
        return await original_lock(session, *args)

    monkeypatch.setattr(reports, "reserve", observe_reserve)
    monkeypatch.setattr(reports, "_locked_schedule", pause_replay)
    async with db.SessionLocal() as winner:
        # A receipt transaction on another worker is still uncommitted when the
        # replay checks. Its UNIQUE collision must roll back only the savepoint.
        winner.add(
            IdempotencyKey(
                user_id=creator_id,
                key=key,
                endpoint=form_endpoint("report_schedule", uuid.UUID(family)),
                resource_id=uuid.UUID(created["id"]),
                response_status=201,
            )
        )
        await winner.flush()
        winner_pid = await winner.scalar(text("SELECT pg_backend_pid()"))
        async with _tasks(
            pg_client.post(
                f"/families/{family}/report-schedules",
                headers={**_auth(creator), "Idempotency-Key": key},
                json={
                    "template_id": created["template_id"],
                    "recipient_email": "changed-retry@example.com",
                    "cadence": "monthly",
                    "shows_password": True,
                },
            )
        ) as replay:
            try:
                await asyncio.wait_for(reserving.wait(), WAIT_S)
                await _blocked(replay, replay_state["pid"], winner_pid, require_advisory=False)
                await winner.commit()
                await asyncio.wait_for(replaying.wait(), WAIT_S)
                _watch_lock(monkeypatch, deps, family, cutting, cutter_state)
                async with _tasks(
                    pg_client.patch(
                        f"/families/{family}/memberships/{creator_id}",
                        headers=_auth(owner),
                        json={"role": "viewer"},
                    )
                ) as cut:
                    try:
                        await asyncio.wait_for(cutting.wait(), WAIT_S)
                        await _blocked(replay + cut, cutter_state["pid"], replay_state["pid"])
                    finally:
                        release.set()
                    replayed, demoted = await asyncio.wait_for(
                        asyncio.gather(replay[0], cut[0]), WAIT_S
                    )
            finally:
                release.set()
    assert replayed.status_code == 201, replayed.text
    assert demoted.status_code == 200, demoted.text
    assert replayed.json()["id"] == created["id"]
    assert replayed.json()["recipient_email"] == created["recipient_email"]
    assert replayed.json()["cadence"] == created["cadence"]
    assert replayed.json()["password"] != created["password"]
    async with db.SessionLocal() as session:
        schedule = await session.get(ReportSchedule, uuid.UUID(created["id"]))
        assert not schedule.active and schedule.last_status == ACCESS_PAUSED_STATUS
        assert (
            await session.scalar(
                select(Membership.role).where(
                    Membership.family_id == uuid.UUID(family), Membership.user_id == creator_id
                )
            )
            == Role.viewer
        )


async def _waiter_of(holder):
    """The backend queued behind ``holder`` (found, not assumed)."""
    async with asyncio.timeout(WAIT_S), db.SessionLocal() as observer:
        while True:
            pid = await observer.scalar(
                text("SELECT pid FROM pg_stat_activity WHERE :holder = ANY(pg_blocking_pids(pid))"),
                {"holder": holder},
            )
            if pid is not None:
                return pid
            await asyncio.sleep(0.05)
            await observer.rollback()


@pytest.mark.parametrize("operation", ["family_erase", "sole_account_closure"])
async def test_family_cut_capability_delete_window_blocks_cron(pg_client, monkeypatch, operation):
    owner, family, person = await _ctx(pg_client, f"cut-window-{uuid.uuid4().hex}@example.com")
    created = await _schedule(pg_client, owner, family, person)
    # This database is additive: old scenarios/demo schedules may also be due.
    # A historical clock isolates this schedule without mutating anyone else's.
    now = datetime.datetime(2000, 1, 1, tzinfo=datetime.UTC)
    async with db.SessionLocal() as session:
        schedule = await session.get(ReportSchedule, uuid.UUID(created["id"]))
        schedule.next_run_at = now
        await session.commit()
    old_link = await mint_report_link(
        pg_client,
        family,
        person,
        {"sections": ["profile"], "password_protect": False},
        _auth(owner),
    )
    assert old_link.status_code == 201, old_link.text
    deleted, release, attempted = asyncio.Event(), asyncio.Event(), asyncio.Event()
    holder, waiter, sends = {}, {}, []
    original_delete = sweep.delete_where

    async def pause_after_capability_delete(session, table, *args, **kwargs):
        result = await original_delete(session, table, *args, **kwargs)
        if table.name == ProfileShareLink.__tablename__ and not deleted.is_set():
            holder["pid"] = await session.scalar(text("SELECT pg_backend_pid()"))
            deleted.set()
            await asyncio.wait_for(release.wait(), WAIT_S)
        return result

    async def no_email(**kwargs):
        sends.append(kwargs)
        return True

    monkeypatch.setattr(sweep, "delete_where", pause_after_capability_delete)
    # Keep this test at the synchronous cut; the asynchronous sweep is separate.
    monkeypatch.setattr(InlineDispatcher, "wake_erasure", AsyncMock())
    monkeypatch.setattr(report_schedule, "send_link_email", no_email)
    # The cron's first family lock is taken through the egress freeze (retention). The cut
    # (an account closure locks through retention too) has already paused by then: only the
    # cron's attempt counts.
    real_lock = retention.acquire_family_crypto_lock

    async def watch_cron_lock(session, target, **kwargs):
        if str(target) == family and deleted.is_set() and not attempted.is_set():
            waiter["pid"] = await session.scalar(text("SELECT pg_backend_pid()"))
            attempted.set()
        return await real_lock(session, target, **kwargs)

    monkeypatch.setattr(retention, "acquire_family_crypto_lock", watch_cron_lock)
    if operation == "family_erase":
        mutation = pg_client.post(
            f"/families/{family}/erase",
            headers=_auth(owner),
            json={"password": "correct horse battery staple", "confirm": "DELETE"},
        )
    else:
        mutation = pg_client.post(
            "/auth/close-account",
            headers=_auth(owner),
            json={"password": "correct horse battery staple", "confirm": True},
        )
    async with _tasks(mutation) as cut:
        try:
            await asyncio.wait_for(deleted.wait(), WAIT_S)
            async with db.SessionLocal() as observer:
                # The committed view still has no marker. Row-marker checks alone
                # would allow the cron through this earlier capability-delete window.
                assert (await observer.get(Family, uuid.UUID(family))).erasure_requested_at is None
            async with db.SessionLocal() as worker:
                async with _tasks(
                    report_schedule.send_due_report_schedules(worker, now=now)
                ) as cron:
                    try:
                        await asyncio.wait_for(attempted.wait(), WAIT_S)
                        await _blocked(cut + cron, waiter["pid"], holder["pid"])
                        assert sends == []
                    finally:
                        release.set()
                    erased, sent = await asyncio.wait_for(asyncio.gather(cut[0], cron[0]), WAIT_S)
        finally:
            release.set()
    assert erased.status_code == 202, erased.text
    assert sent == 0 and sends == []
    async with db.SessionLocal() as session:
        assert (await session.get(Family, uuid.UUID(family))).erasure_requested_at is not None
        assert (
            await session.scalar(
                select(func.count())
                .select_from(ProfileShareLink)
                .where(ProfileShareLink.family_id == uuid.UUID(family))
            )
            == 0
        )
        assert (
            await session.scalar(
                select(AuditLog.id).where(
                    AuditLog.family_id == uuid.UUID(family),
                    AuditLog.action == AuditAction.report_schedule_send,
                )
            )
            is None
        )


async def test_family_sweep_waits_for_dispatch_and_preserves_delivery_count(
    pg_client, monkeypatch, mail
):
    owner, family, person = await _ctx(pg_client, f"smtp-sweep-{uuid.uuid4().hex}@example.com")
    created = await _schedule(pg_client, owner, family, person)
    now = datetime.datetime(1900, 1, 1, tzinfo=datetime.UTC)
    await _make_due(created["id"], now=now)
    sending, release = asyncio.Event(), asyncio.Event()
    pids, delivered = {}, []

    lock_key = f"dm_family_crypto:{family}"
    async with db.SessionLocal() as worker:

        async def send(**kwargs):
            # The egress guard (its own session) holds the family lock through the ACTUAL
            # transport, not through admission or a queued wait: pause inside the sender.
            async with db.SessionLocal() as observer:
                pids["sender"] = await observer.scalar(
                    text(
                        "SELECT pid FROM pg_locks WHERE locktype = 'advisory' AND granted "
                        "AND objsubid = 1 AND objid = (hashtext(:key)::bigint & 4294967295)::oid"
                    ),
                    {"key": lock_key},
                )
            assert pids["sender"] is not None
            sending.set()
            await asyncio.wait_for(release.wait(), WAIT_S)
            delivered.append(kwargs)

        monkeypatch.setattr(mail, "send", send)
        async with _tasks(report_schedule.send_due_report_schedules(worker, now=now)) as sends:
            try:
                await asyncio.wait_for(sending.wait(), WAIT_S)
                async with _tasks(
                    pg_client.post(
                        f"/families/{family}/erase",
                        headers=_auth(owner),
                        json={"password": "correct horse battery staple", "confirm": "DELETE"},
                    )
                ) as cuts:
                    try:
                        # The erase reaches the lock through several modules (preparation, the
                        # egress freeze); find the backend it parks on rather than patching one.
                        pids["pid"] = await _waiter_of(pids["sender"])
                        await _blocked(sends + cuts, pids["pid"], pids["sender"])
                        async with db.SessionLocal() as observer:
                            assert (
                                await observer.get(Family, uuid.UUID(family))
                            ).erasure_requested_at is None
                    finally:
                        release.set()
                    # Completion after release is not an assertion about blocking, so give a loaded runner room.
                    sent, erased = await asyncio.wait_for(asyncio.gather(sends[0], cuts[0]), 60)
                    assert sent == 1 and erased.status_code == 202 and len(delivered) == 1
            finally:
                release.set()
        assert not worker.in_transaction()
    async with db.SessionLocal() as observer:
        assert await observer.get(Family, uuid.UUID(family)) is None
