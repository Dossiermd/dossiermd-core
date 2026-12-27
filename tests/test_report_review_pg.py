"""Report review on real PostgreSQL and Redis: the report-work admission budget, and template
scope edits racing the schedule worker under the shared family lock (both orderings)."""

from __future__ import annotations

import asyncio
import datetime
import os
import uuid
from contextvars import ContextVar
from typing import Any
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select, text

from app import db
from app.api import members, outward, reports
from app.models.report import ProfileShareLink, ReportSchedule
from app.services import report_schedule
from app.services.report_sections import REVIEW_REQUIRED_STATUS
from tests.device_transport import open_families_on_the_server
from tests.report_review_cases import enforced_mode, reviewed_template  # noqa: F401
from tests.schedule_helpers import ready_to_send
from tests.test_creator_access_pg import WAIT_S, _blocked, _tasks
from tests.test_report_review import Case

pytestmark = [pytest.mark.pg, pytest.mark.usefixtures("enforced_mode")]


@pytest.mark.pg_race
@pytest.mark.foundation_redis
@pytest.mark.asyncio
async def test_report_work_admission(pg_client, monkeypatch):
    """The reviewed row's evidence: the real script on real Redis, through the real preview route,
    up to the refusal; a refused preview assembles nothing."""
    from redis.asyncio import Redis

    from app.deps import get_redis
    from app.main import app
    from app.services import report_review

    c = await Case(pg_client, monkeypatch, f"work-{uuid.uuid4().hex[:8]}@example.com").setup()
    key = f"rl:report-work:family:{c.family}"
    previous = app.dependency_overrides.get(get_redis)
    async with Redis.from_url(os.environ["DM_TEST_REDIS_URL"]) as redis:
        app.dependency_overrides[get_redis] = lambda: redis
        try:
            first = await c.preview({"sections": ["records"]})
            assert first.status_code == 200, first.text
            assert await redis.hget(key, "count") == b"1"
            assert 0 < await redis.pttl(key) <= 60_000
            await redis.hset(key, "count", 29)
            assert (await c.preview({"sections": ["records"]})).status_code == 200
            assert await redis.hget(key, "count") == b"30"

            async def forbidden(*_args, **_kwargs):
                pytest.fail("report work started after admission refused")

            monkeypatch.setattr(report_review, "resolve_report_scope", forbidden)
            monkeypatch.setattr(report_review, "preview_report", forbidden)
            refused = await c.preview({"sections": ["records"]})
            assert refused.status_code == 429, refused.text
            assert refused.headers["Retry-After"] == "60"
            assert await redis.hget(key, "count") == b"30"
        finally:
            await redis.delete(key)
            if previous is None:
                app.dependency_overrides.pop(get_redis, None)
            else:
                app.dependency_overrides[get_redis] = previous


@pytest.mark.pg_race
@pytest.mark.foundation_redis
@pytest.mark.asyncio
async def test_report_work_admission_follows_authority(pg_client, monkeypatch, mail):
    """A stranger or a viewer is refused before the family's report-work
    budget is touched; a member's reviewed mint and template review/edit each charge it once —
    the real script on real Redis through each real route."""
    from redis.asyncio import Redis

    from app.deps import get_redis
    from app.main import app
    from tests.test_breakglass import _add_co_member

    c = await Case(pg_client, monkeypatch, f"auth-{uuid.uuid4().hex[:8]}@example.com").setup()
    stranger = await Case(
        pg_client, monkeypatch, f"stranger-{uuid.uuid4().hex[:8]}@example.com"
    ).setup()
    viewer = await _add_co_member(
        pg_client,
        c.token,
        c.family,
        f"viewer-{uuid.uuid4().hex[:8]}@example.com",
        "viewer",
        mail=mail,
    )
    key = f"rl:report-work:family:{c.family}"
    previous = app.dependency_overrides.get(get_redis)
    async with Redis.from_url(os.environ["DM_TEST_REDIS_URL"]) as redis:
        app.dependency_overrides[get_redis] = lambda: redis
        try:
            await redis.delete(key)
            body = {"sections": ["records"], "password_protect": False}
            for headers in (stranger.headers, {"Authorization": f"Bearer {viewer}"}):
                refused = await c.client.post(
                    f"/families/{c.family}/members/{c.member}/report-links",
                    json={**body, "review_token": "x"},
                    headers=headers,
                )
                assert refused.status_code in (403, 404), refused.text
                assert await redis.exists(key) == 0
            token = (await c.preview(body)).json()["review_token"]
            assert await redis.hget(key, "count") == b"1"
            minted = await c.mint({**body, "review_token": token})
            assert minted.status_code == 201, minted.text
            assert await redis.hget(key, "count") == b"2"
            template = await reviewed_template(
                c.client,
                c.family,
                {"member_id": c.member, "name": "GP", "sections": ["records"]},
                c.headers,
            )
            assert template.status_code == 201, template.text
            assert await redis.hget(key, "count") == b"4"  # its preview, then its review
            token = (await c.preview({"sections": ["records"], "window_days": 30})).json()[
                "review_token"
            ]
            edited = await c.client.patch(
                f"/families/{c.family}/report-templates/{template.json()['id']}",
                json={"window_days": 30, "review_token": token},
                headers=c.headers,
            )
            assert edited.status_code == 200, edited.text
            assert await redis.hget(key, "count") == b"6"
            # No family can reach the unsealed mint any more. Until that route goes, its work
            # and password budgets keep their proof.
            open_families_on_the_server(monkeypatch.setattr)
            monkeypatch.setattr(members, "is_tno_v3_family", AsyncMock(return_value=False))
            token = (await c.preview({"sections": ["records"]})).json()["review_token"]
            plain = await c.mint(
                {"sections": ["records"], "password_protect": True, "review_token": token}
            )
            assert plain.status_code == 201, plain.text
            assert await redis.hget(key, "count") == b"8"
        finally:
            await redis.delete(key)
            if previous is None:
                app.dependency_overrides.pop(get_redis, None)
            else:
                app.dependency_overrides[get_redis] = previous


async def _due_schedule(c: Case) -> tuple[str, str]:
    template = await reviewed_template(
        c.client,
        c.family,
        {"member_id": c.member, "name": "GP", "sections": ["records"]},
        c.headers,
    )
    assert template.status_code == 201, template.text
    created = await c.client.post(
        f"/families/{c.family}/report-schedules",
        json={
            "template_id": template.json()["id"],
            "recipient_email": "gp@example.com",
            "cadence": "weekly",
        },
        headers=c.headers,
    )
    assert created.status_code == 201, created.text
    schedule_id = created.json()["id"]
    async with db.SessionLocal() as session:
        await session.execute(
            ReportSchedule.__table__.update()
            .where(ReportSchedule.id != uuid.UUID(schedule_id))
            .values(active=False)
        )
        row = await session.get(ReportSchedule, uuid.UUID(schedule_id))
        row.next_run_at = datetime.datetime.now(datetime.UTC) - datetime.timedelta(minutes=1)
        await session.commit()
    await ready_to_send(c.client, c.headers, c.family, schedule_id)
    return template.json()["id"], schedule_id


async def _links(family: str) -> int:
    async with db.SessionLocal() as session:
        return await session.scalar(
            select(func.count())
            .select_from(ProfileShareLink)
            .where(ProfileShareLink.family_id == uuid.UUID(family))
        )


async def _live_links(family: str) -> list[uuid.UUID]:
    async with db.SessionLocal() as session:
        return list(
            await session.scalars(
                select(ProfileShareLink.id).where(
                    ProfileShareLink.family_id == uuid.UUID(family),
                    ProfileShareLink.revoked_at.is_(None),
                    ProfileShareLink.activated_at.is_not(None),
                )
            )
        )


def _park(monkeypatch, module, name):
    """Park the first call of ``module.name`` (reached only under the family lock)."""
    reached, release, state = asyncio.Event(), asyncio.Event(), {}
    original = getattr(module, name)

    async def parked(*args, **kwargs):
        if not reached.is_set():
            session = kwargs.get("session") or args[0]
            state["pid"] = await session.scalar(text("SELECT pg_backend_pid()"))
            reached.set()
            await asyncio.wait_for(release.wait(), WAIT_S)
        return await original(*args, **kwargs)

    monkeypatch.setattr(module, name, parked)
    return reached, release, state


async def _worker_pid_watch(monkeypatch, attempted, state):
    original = report_schedule.lock_source_egress_families

    async def watch(session, **kwargs):
        state["pid"] = await session.scalar(text("SELECT pg_backend_pid()"))
        attempted.set()
        return await original(session, **kwargs)

    monkeypatch.setattr(report_schedule, "lock_source_egress_families", watch)


async def _run_worker() -> int:
    async with db.SessionLocal() as session:
        return await report_schedule.send_due_report_schedules(session)


@pytest.mark.pg_race
@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_scope_edit_first_leaves_the_worker_nothing_to_send(pg_client, monkeypatch, mail):
    monkeypatch.setattr("app.services.email.get_email_sender", lambda: mail)
    c = await Case(pg_client, monkeypatch, f"edit-first-{uuid.uuid4().hex[:8]}@example.com").setup()
    template_id, schedule_id = await _due_schedule(c)
    reached, release, holder = _park(monkeypatch, reports, "require_available_sections")
    attempted, waiter = asyncio.Event(), {}
    await _worker_pid_watch(monkeypatch, attempted, waiter)
    edit = c.client.patch(
        f"/families/{c.family}/report-templates/{template_id}",
        json={"sections": ["records", "documents"]},
        headers=c.headers,
    )
    async with _tasks(edit) as (edit_task,):
        await asyncio.wait_for(reached.wait(), WAIT_S)
        async with _tasks(_run_worker()) as (worker_task,):
            await asyncio.wait_for(attempted.wait(), WAIT_S)
            await _blocked([edit_task, worker_task], waiter["pid"], holder["pid"])
            release.set()
            edited = await edit_task
            sent = await worker_task
    assert edited.status_code == 200, edited.text
    assert sent == 0
    assert await _links(c.family) == 0
    async with db.SessionLocal() as session:
        row = await session.get(ReportSchedule, uuid.UUID(schedule_id))
        assert (row.active, row.last_status) == (False, REVIEW_REQUIRED_STATUS)


@pytest.mark.pg_race
@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_worker_first_finishes_its_occurrence_then_the_edit_pauses(
    pg_client, monkeypatch, mail
):
    monkeypatch.setattr("app.services.email.get_email_sender", lambda: mail)
    c = await Case(
        pg_client, monkeypatch, f"worker-first-{uuid.uuid4().hex[:8]}@example.com"
    ).setup()
    template_id, schedule_id = await _due_schedule(c)
    reached, release, holder = asyncio.Event(), asyncio.Event(), {}
    original_lock = report_schedule.lock_source_egress_families

    async def hold(session, **kwargs):
        result = await original_lock(session, **kwargs)
        if not reached.is_set():
            holder["pid"] = await session.scalar(text("SELECT pg_backend_pid()"))
            reached.set()
            await asyncio.wait_for(release.wait(), WAIT_S)
        return result

    monkeypatch.setattr(report_schedule, "lock_source_egress_families", hold)
    attempted, waiter = asyncio.Event(), {}
    original_edit_lock = reports.lock_source_egress_families

    async def watch(session, **kwargs):
        waiter["pid"] = await session.scalar(text("SELECT pg_backend_pid()"))
        attempted.set()
        return await original_edit_lock(session, **kwargs)

    monkeypatch.setattr(reports, "lock_source_egress_families", watch)
    async with _tasks(_run_worker()) as (worker_task,):
        await asyncio.wait_for(reached.wait(), WAIT_S)
        edit = c.client.patch(
            f"/families/{c.family}/report-templates/{template_id}",
            json={"sections": ["records", "documents"]},
            headers=c.headers,
        )
        async with _tasks(edit) as (edit_task,):
            await asyncio.wait_for(attempted.wait(), WAIT_S)
            await _blocked([edit_task, worker_task], waiter["pid"], holder["pid"])
            release.set()
            sent = await worker_task
            edited = await edit_task
    assert edited.status_code == 200, edited.text
    async with db.SessionLocal() as session:
        row = await session.get(ReportSchedule, uuid.UUID(schedule_id))
        assert (row.active, row.last_status) == (False, REVIEW_REQUIRED_STATUS)
        [link] = list(
            await session.scalars(
                select(ProfileShareLink).where(ProfileShareLink.family_id == uuid.UUID(c.family))
            )
        )
    # The worker minted its authorized occurrence first. Either it was mailed before the edit,
    # or the dispatch recheck found the edit's pause and revoked it unsent — never both.
    assert sent in (0, 1)
    assert (link.revoked_at is None) == (sent == 1)
    await mail.flush()
    assert len(mail.to("gp@example.com")) == sent
    # A resumed-by-nobody schedule sends nothing more.
    assert await _run_worker() == 0


# --- Selected-record privacy flip and creator demotion vs the actual mint -------------

WATCHDOG_S = 5
MINT_BODY = {"sections": ["records"], "password_protect": True, "recipient_email": "gp@example.com"}
_minting: ContextVar[bool] = ContextVar("report_review_pg_minting", default=False)


async def _as_mint(operation):
    """Run the mint in its own context so the observer charges only the mint's decrypts."""
    _minting.set(True)
    return await operation


def _egress_lock(monkeypatch, family: str, *, hold_call: int | None, watch_writer: bool):
    """Wrap the ACTUAL first shared family lock (``lock_source_egress_families``). The mint
    freezes with ``sources=()`` (its preflight pass is call 1, its final pass call 2); a record
    writer freezes its own source. Park the chosen mint pass after acquisition, or watch the
    mint's (or the writer's) first attempt from its own connection."""
    from app.services import private_egress

    reached, release, attempted = asyncio.Event(), asyncio.Event(), asyncio.Event()
    holder, waiter, calls = {}, {}, {"mint": 0}
    original = private_egress.lock_source_egress_families

    async def wrapped(session, **kwargs):
        mine = str(kwargs["family_id"]) == family
        writer = mine and bool(kwargs["sources"])
        mint = mine and not kwargs["sources"]
        if (writer if watch_writer else mint) and not attempted.is_set():
            waiter["pid"] = await session.scalar(text("SELECT pg_backend_pid()"))
            attempted.set()
        result = await original(session, **kwargs)
        if mint:
            calls["mint"] += 1
            if calls["mint"] == hold_call:
                holder["pid"] = await session.scalar(text("SELECT pg_backend_pid()"))
                reached.set()
                await asyncio.wait_for(release.wait(), WAIT_S)
        return result

    for module in (private_egress, outward):
        monkeypatch.setattr(module, "lock_source_egress_families", wrapped)
    return reached, release, attempted, holder, waiter


def _hold_writer_lock(monkeypatch, family: str):
    """Park the record writer after it acquires its family/source freeze."""
    from app.services import private_egress

    reached, release, holder = asyncio.Event(), asyncio.Event(), {}
    original = private_egress.lock_source_egress_families

    async def wrapped(session, **kwargs):
        result = await original(session, **kwargs)
        if str(kwargs["family_id"]) == family and kwargs["sources"] and not reached.is_set():
            holder["pid"] = await session.scalar(text("SELECT pg_backend_pid()"))
            reached.set()
            await asyncio.wait_for(release.wait(), WAIT_S)
        return result

    monkeypatch.setattr(private_egress, "lock_source_egress_families", wrapped)
    return reached, release, holder


async def _race(first, second, reached, attempted, release, waiter, holder):
    async with _tasks(first) as (first_task,):
        try:
            await asyncio.wait_for(reached.wait(), WATCHDOG_S)
            async with _tasks(second) as (second_task,):
                try:
                    await asyncio.wait_for(attempted.wait(), WATCHDOG_S)
                    await _blocked([first_task, second_task], waiter["pid"], holder["pid"])
                finally:
                    release.set()
                return await asyncio.wait_for(asyncio.gather(first_task, second_task), WAIT_S)
        finally:
            release.set()


async def _public(c: Case, minted) -> Any:
    from tests.capability_client import report_content
    from tests.capability_helpers import link_token

    link = minted.json()
    return await report_content(c.client, link_token(link["url"]), password=link["password"])


@pytest.mark.pg_race
@pytest.mark.security_foundation
@pytest.mark.asyncio
@pytest.mark.parametrize("first", ["privacy", "mint"])
async def test_selected_record_privacy_flip_races_the_actual_mint(pg_client, monkeypatch, first):
    from tests.policy_assertions import no_policy_effects

    c = await Case(
        pg_client, monkeypatch, f"flip-{first}-{uuid.uuid4().hex[:8]}@example.com"
    ).setup()
    token = (await c.preview({"sections": ["records"], "expires_in_days": 14})).json()[
        "review_token"
    ]
    mint = _as_mint(c.mint({**MINT_BODY, "review_token": token}))
    flip = c.client.patch(
        f"/families/{c.family}/records/{c.record}",
        json={"exclude_from_processing": True},
        headers=c.headers,
    )
    if first == "privacy":
        reached, release, holder = _hold_writer_lock(monkeypatch, c.family)
        _, _, attempted, _, waiter = _egress_lock(
            monkeypatch, c.family, hold_call=None, watch_writer=False
        )
    else:
        reached, release, attempted, holder, waiter = _egress_lock(
            monkeypatch, c.family, hold_call=2, watch_writer=True
        )
    with no_policy_effects(
        monkeypatch,
        forbidden_contexts=(f"record:{c.record}".encode(),),
        only_when=_minting.get,
    ) as effects:
        if first == "privacy":
            flipped, minted = await _race(flip, mint, reached, attempted, release, waiter, holder)
        else:
            minted, flipped = await _race(mint, flip, reached, attempted, release, waiter, holder)
        assert flipped.status_code == 200, flipped.text
        if first == "privacy":
            # The reassembly under the mint's freeze sees the private record: nothing is made,
            # and its ciphertext never enters a decrypt.
            assert effects.forbidden_decrypts == 0
            assert minted.status_code == 409, minted.text
            assert minted.json()["detail"]["code"] == "report_changed"
            assert (effects.tokens, effects.password_work) == (0, 0)
            assert await _links(c.family) == 0
            assert c.mail == []
            return
    # The prepare committed first under its own freeze (the record was still shared then). The
    # flip ends that copy, so the device can't finish the link, or can't be read through it.
    assert c.mail == []
    if minted.status_code == 201:
        assert (await _public(c, minted)).status_code == 404
    else:
        assert minted.status_code == 409, minted.text
        assert not await _live_links(c.family)


@pytest.mark.pg_race
@pytest.mark.security_foundation
@pytest.mark.asyncio
@pytest.mark.parametrize("first", ["demotion", "mint"])
async def test_creator_demotion_races_the_actual_mint(pg_client, monkeypatch, mail, first):
    from app import deps
    from tests.policy_assertions import no_policy_effects
    from tests.test_breakglass import _add_co_member
    from tests.test_creator_access_pg import _hold_lock, _watch_lock

    c = await Case(
        pg_client, monkeypatch, f"demote-{first}-{uuid.uuid4().hex[:8]}@example.com"
    ).setup()
    creator = await _add_co_member(
        pg_client,
        c.token,
        c.family,
        f"creator-{uuid.uuid4().hex[:8]}@example.com",
        "member",
        mail=mail,
    )
    creator_headers = {"Authorization": f"Bearer {creator}"}
    creator_id = (await c.client.get("/me", headers=creator_headers)).json()["id"]
    token = (
        await c.preview({"sections": ["records"], "expires_in_days": 14}, headers=creator_headers)
    ).json()["review_token"]
    mint = _as_mint(c.mint({**MINT_BODY, "review_token": token}, headers=creator_headers))
    demote = c.client.patch(
        f"/families/{c.family}/memberships/{creator_id}", headers=c.headers, json={"role": "viewer"}
    )
    if first == "demotion":
        reached, release, holder = _hold_lock(monkeypatch, deps, c.family)
        _, _, attempted, _, waiter = _egress_lock(
            monkeypatch, c.family, hold_call=None, watch_writer=False
        )
    else:
        reached, release, attempted, holder, waiter = _egress_lock(
            monkeypatch, c.family, hold_call=2, watch_writer=True
        )
        attempted = asyncio.Event()  # the demotion's own first lock is the waiter
        _watch_lock(monkeypatch, deps, c.family, attempted, waiter)
    with no_policy_effects(monkeypatch, only_when=_minting.get) as effects:
        if first == "demotion":
            demoted, minted = await _race(demote, mint, reached, attempted, release, waiter, holder)
        else:
            minted, demoted = await _race(mint, demote, reached, attempted, release, waiter, holder)
        assert demoted.status_code == 200, demoted.text
        if first == "demotion":
            # The locked recheck sees the viewer role before any token, password or mail.
            assert minted.status_code in (403, 404), minted.text
            assert (effects.tokens, effects.password_work) == (0, 0)
            assert await _links(c.family) == 0
            assert c.mail == []
            return
    # The prepare committed first. Whatever the device had finished, no live link survives.
    assert c.mail == []
    if minted.status_code == 201:
        assert (await _public(c, minted)).status_code == 404
    else:
        assert minted.status_code in (403, 404), minted.text
        assert not await _live_links(c.family)
