"""Real-store consumption: two handles for one original authority consume it once.

Strict lane only (disposable migrated PostgreSQL + Redis): ``pg_race`` validates the store,
``pg_client`` drives the real router, and both final actions run as independent concurrent
requests on separate backends. Deleting a Redis handle is never the consumption mechanism.
"""

from __future__ import annotations

import asyncio
import os
import uuid

import pytest
from sqlalchemy import func, select

from tests.capability_helpers import open_handle
from tests.capability_pg import seed_operation
from tests.edition import hosted_cases, requires_hosted

pytestmark = [pytest.mark.pg_race, pytest.mark.foundation_redis, pytest.mark.asyncio]


@pytest.fixture
async def real_store(pg_race, pg_client, monkeypatch):
    from redis.asyncio import Redis

    from app.deps import get_redis
    from app.main import app

    url = os.environ.get("DM_TEST_REDIS_URL")
    if not url:
        pytest.fail("Explicit scratch Redis DM_TEST_REDIS_URL is required")
    redis = Redis.from_url(url)
    app.dependency_overrides[get_redis] = lambda: redis
    try:
        yield redis
    finally:
        await redis.aclose()


async def _race(client, case, second_handle: str):  # type: ignore[no-untyped-def]
    first = dict(case.headers)
    second = {**case.headers, "X-Capability-Handle": second_handle}
    return await asyncio.gather(
        client.post(case.action_path, json=case.action_body, headers=first),
        client.post(case.action_path, json=case.action_body, headers=second),
    )


@pytest.mark.parametrize(
    "operation",
    [
        "verify_email_confirm",
        "reset_confirm",
        "signin_exchange",
        pytest.param("gift_claim", marks=requires_hosted),
        "sender_confirmation",
    ],
)
async def test_two_handles_share_one_consumption(
    pg_race, pg_client, real_store, mail, monkeypatch, operation
):
    case = await seed_operation(pg_client, mail, monkeypatch, operation)
    other = await open_handle(pg_client, case.purpose, case.token)
    left, right = await _race(pg_client, case, other)
    statuses = sorted([left.status_code, right.status_code])
    # The loser sees unavailable authority (404), for gift the domain conflict (409), and for
    # the email link the shared action's own "code is wrong or has expired" refusal (400).
    ok = case.success_status
    accepted = [sorted([ok, 404]), sorted([ok, 409])]
    if operation == "verify_email_confirm":
        accepted.append(sorted([ok, 400]))
    assert statuses in accepted, (left.text, right.text)
    async with pg_race.observer() as session:
        if operation == "verify_email_confirm":
            from app.models.user import User

            assert await session.scalar(select(func.count()).select_from(User)) >= 1
        elif operation == "reset_confirm":
            from app.models.password_reset_authority import PasswordResetAuthority

            row = await session.get(PasswordResetAuthority, case.authority_id)
            assert row.consumed_at is not None
        elif operation == "gift_claim":
            cases = hosted_cases("capability_cases")
            assert await cases.gift_status(session, case.authority_id) == "redeemed"
        elif operation == "sender_confirmation":
            from app.models.inbound_mail import TrustedSender

            sender = await session.get(TrustedSender, case.authority_id)
            assert sender.confirmed_at is not None and sender.confirm_token_hash is None
    # A third, fresh open of the consumed original never mints a usable handle again.
    reopened = await pg_client.post(
        "/capabilities/open", json={"purpose": case.purpose, "token": case.token}
    )
    if operation == "gift_claim":
        assert reopened.status_code == 200  # claimed gifts stay readable; banking is once
    else:
        assert reopened.status_code == 404


async def test_existing_account_invite_accepts_once_across_two_proof_handles(
    pg_race, pg_client, real_store, mail, monkeypatch
):
    from app.models.email_challenge import EmailChallenge
    from app.models.family import Membership

    case = await seed_operation(pg_client, mail, monkeypatch, "invite_accept")
    other = await open_handle(pg_client, "invite", case.token)
    left, right = await _race(pg_client, case, other)
    assert sorted([left.status_code, right.status_code]) in ([200, 400], [200, 404])
    async with pg_race.observer() as session:
        challenge = await session.get(EmailChallenge, uuid.UUID(case.extra["challenge_id"]))
        assert challenge.consumed_at is not None
        joined = await session.scalar(
            select(func.count()).select_from(Membership).where(Membership.family_id.isnot(None))
        )
        assert joined >= 2


async def test_revocation_mid_view_retires_handles_on_the_next_read(
    pg_race, pg_client, real_store, mail, monkeypatch
):
    from app.models.report import ProfileShareLink

    case = await seed_operation(pg_client, mail, monkeypatch, "report_content")
    ok = await pg_client.post(case.action_path, json={}, headers=case.headers)
    assert ok.status_code == 200, ok.text
    async with pg_race.observer() as session:
        link = await session.get(ProfileShareLink, case.authority_id)
        from datetime import UTC, datetime

        link.revoked_at = datetime.now(UTC)
        await session.commit()
    after = await pg_client.post(case.action_path, json={}, headers=case.headers)
    assert after.status_code == 404
    assert after.json() == {"detail": {"code": "capability_unavailable"}}


async def test_family_work_lease_refuses_a_concurrent_second_build(
    pg_race, pg_client, real_store, mail, monkeypatch
):
    """One family's public decrypt/ZIP build at a time: a second concurrent build of the same
    family is refused immediately (503, Retry-After 1), never queued."""
    from app.services import cost_admission

    case = await seed_operation(pg_client, mail, monkeypatch, "document_content")
    entered, release = asyncio.Event(), asyncio.Event()
    original = cost_admission.capability_work

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def slow(session, *, family_id):  # type: ignore[no-untyped-def]
        async with original(session, family_id=family_id):
            entered.set()
            await release.wait()
            yield

    monkeypatch.setattr("app.api.public.capability_work", slow)
    first = asyncio.create_task(pg_client.post(case.action_path, json={}, headers=case.headers))
    try:
        await asyncio.wait_for(entered.wait(), 10)
        monkeypatch.setattr("app.api.public.capability_work", original)
        # "Refused immediately, never queued": a queued second request fails here, fast.
        second = await asyncio.wait_for(
            pg_client.post(case.action_path, json={}, headers=case.headers), 5
        )
        assert second.status_code == 503 and second.headers["retry-after"] == "1"
    finally:
        # A failed assertion must not leave the holder parked: it would hang teardown.
        release.set()
    assert (await first).status_code == 200


async def test_one_family_holds_at_most_one_work_slot(pg_race, monkeypatch):
    """The family lease is taken BEFORE the process slot: a flood on one family is refused at
    its lease without ever acquiring a slot, so another family's build is still admitted."""
    from fastapi import HTTPException

    from app.services import cost_admission

    class CountingSlots:
        def __init__(self, inner):
            self.inner, self.acquires = inner, 0

        def acquire(self, blocking=True):
            self.acquires += 1
            return self.inner.acquire(blocking=blocking)

        def release(self):
            self.inner.release()

    slots = CountingSlots(cost_admission._CAPABILITY_WORK_SLOTS)
    family, other = uuid.uuid4(), uuid.uuid4()
    monkeypatch.setattr(cost_admission, "_CAPABILITY_WORK_SLOTS", slots)
    async with pg_race.observer() as holder:
        async with cost_admission.capability_work(holder, family_id=family):
            assert slots.acquires == 1

            async def flood():
                async with pg_race.observer() as session:
                    async with cost_admission.capability_work(session, family_id=family):
                        raise AssertionError("a second build of one family ran")

            refused = await asyncio.gather(*(flood() for _ in range(6)), return_exceptions=True)
            assert all(
                isinstance(r, HTTPException)
                and r.status_code == 503
                and r.headers == {"Retry-After": "1"}
                for r in refused
            ), refused
            # None of the refused attempts ever took a process slot.
            assert slots.acquires == 1
            async with pg_race.observer() as session:
                async with cost_admission.capability_work(session, family_id=other):
                    assert slots.acquires == 2


async def test_reset_handle_and_direct_link_consume_once(
    pg_race, pg_client, real_store, mail, monkeypatch
):
    """A handle and the former direct body-token post: in enforce the body token is the
    retired transport (410), so only the handle consumes the link, once."""
    from app.models.password_reset_authority import PasswordResetAuthority

    case = await seed_operation(pg_client, mail, monkeypatch, "reset_confirm")
    handled, direct = await asyncio.gather(
        pg_client.post(case.action_path, json=case.action_body, headers=case.headers),
        pg_client.post(
            "/auth/reset-password",
            json={"token": case.token, "new_password": "another unrelated passphrase"},
        ),
    )
    assert direct.status_code == 410, direct.text
    assert direct.json()["detail"]["code"] == "legacy_link_retired"
    assert handled.status_code == 204, handled.text
    async with pg_race.observer() as session:
        row = await session.get(PasswordResetAuthority, case.authority_id)
        assert row.consumed_at is not None
