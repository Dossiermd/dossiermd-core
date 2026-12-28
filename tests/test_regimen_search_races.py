"""Final search authority on independently committed PostgreSQL connections."""

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import delete, update

import app.api.search as search_api
from app.db import get_session
from app.main import app
from app.models.family import FamilyMember, Membership
from app.models.supplement import Supplement
from tests.device_transport import DeviceTransport
from tests.regimen_search_cases import add_search_reminder_controls, make_private_search_case


@dataclass
class PausedSearchCase:
    finish_after_committed_mutation: Callable[[], Awaitable[Response]]
    target_id: uuid.UUID
    reminder_id: str | None = None
    control_event_id: str | None = None
    #: Re-run the same search once the race is over.
    search_again: Callable[[], Awaitable[Response]] | None = None
    #: ``first_hits``: the ids the request had already found when it parked (the recheck must
    #: drop them if the change is honoured).
    state: dict | None = None


@asynccontextmanager
async def make_paused_search_case(
    pg_race,
    pg_client,
    monkeypatch,
    *,
    mutation,
    queues_behind_search=True,
    public_cache=False,
    include=True,
):
    """Park a search after its candidates are read, commit ``mutation`` from another connection.

    ``queues_behind_search`` states the lock edge the mutation really has: True when the
    request's row locks hold it back (proved on the server before the request is released, so
    the answer is consistent with the earlier state), False when it commits while the request
    is parked (proved by waiting for that commit, so the request's own recheck must drop it).
    A wrong premise fails; it is never papered over with a timeout.
    """
    seeded = await make_private_search_case(pg_client)
    reminder_id = control_event_id = None
    if public_cache:
        reminder_id, control_event_id = await add_search_reminder_controls(pg_client, seeded)
        warm = await seeded.search(pg_client)
        assert warm.status_code == 200
        assert {seeded.public_id, reminder_id, control_event_id} <= {
            hit["id"] for hit in warm.json()["hits"]
        }
    target = uuid.UUID(seeded.public_id if public_cache else seeded.own_id)
    checkpoint = pg_race.checkpoint("cached" if public_cache else "private")
    checkpoint.start.set()
    mutated = asyncio.Event()
    state: dict = {}
    previous = app.dependency_overrides[get_session]
    pids = {}

    async def request_session():
        async with pg_race.participant("search") as participant:
            pids["search"] = participant.pid
            try:
                yield participant.session
                await participant.session.commit()
            except BaseException:
                await participant.session.rollback()
                raise

    async def mutate():
        await checkpoint.arrived.wait()
        async with pg_race.participant("mutator") as participant:
            pids["mutator"] = participant.pid
            assert pids["search"] != pids["mutator"]
            if mutation == "delete":
                statement = delete(Supplement).where(Supplement.id == target)
            elif mutation in {"make_public", "make_private"}:
                statement = (
                    update(Supplement)
                    .where(Supplement.id == target)
                    .values(exclude_from_processing=mutation == "make_private")
                )
            elif mutation == "unlink_self":
                statement = (
                    update(FamilyMember)
                    .where(FamilyMember.id == uuid.UUID(seeded.member))
                    .values(user_id=None)
                )
            elif mutation == "remove_membership":
                statement = delete(Membership).where(
                    Membership.family_id == uuid.UUID(seeded.family),
                    Membership.user_id == seeded.user_id,
                )
            else:
                raise AssertionError(mutation)
            await participant.session.execute(statement)
            await participant.session.commit()
        mutated.set()

    async def release_when_settled():
        await checkpoint.arrived.wait()
        if queues_behind_search:
            # The request holds row locks on the rows it has read: prove the blocking
            # edge on the server. (A timeout cannot tell "blocked" from "slow", and would let a
            # lost lock pass.)
            async with asyncio.timeout(10):
                while "mutator" not in pids:
                    await asyncio.sleep(0)
            await pg_race.assert_blocked(pids["mutator"], pids["search"])
        else:
            # Nothing holds this change back: it must COMMIT while the request is parked, and
            # only then is the request released to its final recheck.
            try:
                await asyncio.wait_for(mutated.wait(), 5)
            except TimeoutError:
                raise AssertionError(
                    f"{mutation} did not commit while the search was parked: it is blocked"
                ) from None
        checkpoint.release.set()

    with monkeypatch.context() as patch:
        if public_cache:
            original = search_api._revalidate_regimen_hits

            async def paused(session, family_id, current, public_hits, private_hits):
                if state.get("parked"):  # only the raced request parks; a re-run passes through
                    return await original(session, family_id, current, public_hits, private_hits)
                state["parked"] = True
                # The early cache guard and optional private scan have BOTH finished.
                assert {seeded.public_id, reminder_id, control_event_id} <= {
                    str(hit.id) for hit in public_hits
                }
                state["first_hits"] = {str(hit.id) for hit in public_hits}
                assert {str(hit.id) for hit in private_hits} == (
                    {seeded.other_id} if include else set()
                )
                await checkpoint.pause()
                return await original(session, family_id, current, public_hits, private_hits)

            patch.setattr(search_api, "_revalidate_regimen_hits", paused)
        else:
            original = search_api._own_private_regimen_hits

            async def paused(*args, **kwargs):
                result = await original(*args, **kwargs)
                if not state.get("parked"):  # only the raced request parks
                    state["parked"] = True
                    state["first_hits"] = {str(hit.id) for hit in result[0]}
                    await checkpoint.pause()
                return result

            patch.setattr(search_api, "_own_private_regimen_hits", paused)
        app.dependency_overrides[get_session] = request_session
        try:
            transport = DeviceTransport(app=app, raise_app_exceptions=False)
            transport.logins = pg_client._transport.logins
            async with AsyncClient(transport=transport, base_url="http://test") as asgi:

                async def request():
                    return await seeded.search(
                        asgi,
                        token=seeded.other_token if public_cache else seeded.token,
                        include=include,
                        q="Zinnia sentinel",
                    )

                async def finish():
                    response, _, _ = await pg_race.run(request, mutate, release_when_settled)
                    return response

                async def again():
                    app.dependency_overrides[get_session] = previous
                    return await request()

                yield PausedSearchCase(finish, target, reminder_id, control_event_id, again, state)
        finally:
            checkpoint.release.set()
            app.dependency_overrides[get_session] = previous


@pytest.mark.pg
@pytest.mark.pg_race
# (mutation, queues behind the search). Observed on PostgreSQL: the self-link update queues
# behind the parked request; the supplement delete/flip and the membership delete commit while
# it is parked, so its own final recheck must drop the target. A wrong entry fails (see
# ``make_paused_search_case``); it is never absorbed by a timeout.
@pytest.mark.parametrize(
    "mutation,queues_behind_search",
    [
        ("delete", False),
        ("make_public", False),
        ("unlink_self", True),
        ("remove_membership", False),
    ],
)
@pytest.mark.asyncio
async def test_private_search_rechecks_after_concurrent_change(
    pg_race, pg_client, monkeypatch, mutation, queues_behind_search
):
    async with make_paused_search_case(
        pg_race,
        pg_client,
        monkeypatch,
        mutation=mutation,
        queues_behind_search=queues_behind_search,
    ) as case:
        response = await case.finish_after_committed_mutation()
        # The request had really found the private regimen before it parked.
        assert str(case.target_id) in case.state["first_hits"]
        expected_status = 403 if mutation == "remove_membership" else 200
        if not queues_behind_search:
            # Committed while parked: the very answer in flight must already honour it.
            assert response.status_code == expected_status
            assert str(case.target_id) not in response.text
            assert "Zinnia sentinel self" not in response.text
        # Either way the committed change is honoured by the very next search.
        later = await case.search_again()
        assert str(case.target_id) not in later.text
        assert "Zinnia sentinel self" not in later.text
        assert later.status_code == expected_status


@pytest.mark.asyncio
@pytest.mark.pg
@pytest.mark.pg_race
@pytest.mark.parametrize("mutation", ["delete", "make_private"])
@pytest.mark.parametrize("include", [False, True])
async def test_cached_public_regimen_and_reminder_rechecked_after_candidates(
    pg_race, pg_client, monkeypatch, mutation, include
):
    async with make_paused_search_case(
        pg_race, pg_client, monkeypatch, mutation=mutation, public_cache=True, include=include
    ) as case:
        await case.finish_after_committed_mutation()
        # Proved blocked behind the request (its cache guard locked the rows): the change
        # lands right after, and the next search must no longer show the regimen or its
        # reminder, while the unrelated control event stays.
        response = await case.search_again()
        assert str(case.target_id) not in response.text
        assert case.reminder_id is not None and case.reminder_id not in response.text
        assert case.control_event_id in {hit["id"] for hit in response.json()["hits"]}
    assert response.status_code == 200
    assert "Zinnia sentinel public" not in response.text
