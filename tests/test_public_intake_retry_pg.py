"""Real public submit contention. Requires the owner's migrated disposable PG lane."""

from __future__ import annotations

import asyncio
import uuid
from contextvars import ContextVar

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import public as endpoint
from app.db import get_session
from app.main import app
from app.models.audit import AuditAction, AuditLog
from app.models.intake import IntakeLink, IntakeSubmission, IntakeSubmitReceipt
from tests.capability_client import HANDLE, intake_submit
from tests.capability_helpers import link_token, open_handle
from tests.test_intake import _ctx, _member, _mint_link, _rich_answers

pytestmark = [pytest.mark.pg_race, pytest.mark.asyncio]


@pytest.mark.parametrize("rollback_winner", [False, True])
async def test_public_intake_same_key_commits_one_pending_submission(
    pg_race, pg_client, monkeypatch, rollback_winner
):
    token, family, member = await _ctx(pg_client, f"w2b-public-race-{uuid.uuid4().hex}@example.com")
    link = await _mint_link(pg_client, token, family, member)
    link_id = uuid.UUID(link["id"])
    # Both submitters hold a handle opened before the race.
    url = "/capabilities/intake/submit"
    headers = {
        "Idempotency-Key": "w2b-public-race-0001",
        "X-Share-Password": link["password"],
        HANDLE: await open_handle(pg_client, "intake", link_token(link["url"])),
    }
    request_session: ContextVar[AsyncSession] = ContextVar("intake_race_session")
    original = app.dependency_overrides[get_session]
    pids = {}
    reserved, release = asyncio.Event(), asyncio.Event()
    # The share-password KDF runs one per family and refuses an overlapping request, so
    # the two submissions prepare one after the other and only then compete for the lock.
    label_of: ContextVar[str] = ContextVar("intake_race_label")
    first_ready, second_ready = asyncio.Event(), asyncio.Event()
    winner_pid = None
    lock, reserve = endpoint.acquire_family_crypto_lock, endpoint.reserve_public_intake

    async def participant_session():
        session = request_session.get()
        try:
            yield session
            await session.commit()
        except BaseException:
            await session.rollback()
            raise

    async def synchronized_lock(session, *args, **kwargs):
        # Both have completed unlocked password/body preparation before competing.
        if label_of.get() == "first":
            first_ready.set()
            await second_ready.wait()
        else:
            second_ready.set()
        return await lock(session, *args, **kwargs)

    async def held_receipt(session, *args, **kwargs):
        nonlocal winner_pid
        result = await reserve(session, *args, **kwargs)
        if result is True and winner_pid is None:
            winner_pid = pids[session]
            reserved.set()
            await release.wait()
            if rollback_winner:
                raise RuntimeError("injected winner rollback after real receipt flush")
        return result

    async def post(label):
        if label == "second":
            await first_ready.wait()  # the first has finished its password preparation
        async with pg_race.participant(label) as participant:
            pids[participant.session] = participant.pid
            context = request_session.set(participant.session)
            label_context = label_of.set(label)
            try:
                return await pg_client.post(url, json=_rich_answers(), headers=headers)
            finally:
                label_of.reset(label_context)
                request_session.reset(context)

    async def witness():
        await reserved.wait()
        loser = next(pid for pid in pids.values() if pid != winner_pid)
        await pg_race.assert_blocked(loser, winner_pid)
        release.set()

    monkeypatch.setattr(endpoint, "acquire_family_crypto_lock", synchronized_lock)
    monkeypatch.setattr(endpoint, "reserve_public_intake", held_receipt)
    app.dependency_overrides[get_session] = participant_session
    try:
        first, second, _ = await pg_race.run(lambda: post("first"), lambda: post("second"), witness)
    finally:
        app.dependency_overrides[get_session] = original
    assert sorted([first.status_code, second.status_code]) == (
        [200, 500] if rollback_winner else [200, 200]
    )
    for response in (first, second):
        if response.status_code == 200:
            assert response.json() == {"ok": True}
    async with pg_race.observer() as session:
        assert (
            await session.scalar(
                select(func.count())
                .select_from(IntakeSubmitReceipt)
                .where(IntakeSubmitReceipt.link_id == link_id)
            )
            == 1
        )
        assert (
            await session.scalar(
                select(func.count())
                .select_from(IntakeSubmission)
                .where(IntakeSubmission.family_id == uuid.UUID(family))
            )
            == 1
        )
        assert (
            await session.scalar(
                select(func.count())
                .select_from(AuditLog)
                .where(
                    AuditLog.family_id == uuid.UUID(family),
                    AuditLog.action == AuditAction.intake_link_submit,
                )
            )
            == 1
        )
        assert (await session.get(IntakeLink, link_id)).use_count == 1


async def test_public_intake_different_links_keep_independent_receipts(pg_race, pg_client):
    token, family, member = await _ctx(
        pg_client, f"w2b-public-scope-{uuid.uuid4().hex}@example.com"
    )
    second = await _member(pg_client, token, family, "Fictional Robin")
    links = [await _mint_link(pg_client, token, family, person) for person in (member, second)]
    for link in links:
        response = await intake_submit(
            pg_client,
            link_token(link["url"]),
            _rich_answers(),
            password=link["password"],
            headers={"Idempotency-Key": "w2b-independent-0001"},
        )
        assert response.status_code == 200
    async with pg_race.observer() as session:
        rows = (
            await session.scalars(
                select(IntakeSubmitReceipt).where(
                    IntakeSubmitReceipt.link_id.in_([uuid.UUID(link["id"]) for link in links])
                )
            )
        ).all()
        assert len(rows) == 2
