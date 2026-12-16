"""Real claim authority races; missing explicit scratch stores never select another database."""

import os

import pytest

from tests.claim_helpers import ClaimRaceCase, run_claim_authority_race
from tests.pg_races import validate_database_url, validate_redis_url

pytestmark = [pytest.mark.pg, pytest.mark.pg_race, pytest.mark.asyncio]


@pytest.fixture(autouse=True)
def explicit_claim_scratch_stores():
    value = os.environ.get("DM_TEST_DATABASE_URL")
    if not value:
        pytest.skip("Disposable PostgreSQL not supplied (DM_TEST_DATABASE_URL)")
    try:
        validate_database_url(value)
        validate_redis_url(os.environ.get("DM_TEST_REDIS_URL"))
    except ValueError as exc:
        pytest.fail(str(exc), pytrace=False)


@pytest.fixture
async def claim_race_case(explicit_claim_scratch_stores, pg_race, pg_client, mail, request):
    async with ClaimRaceCase.seed(
        pg_race, pg_client, mail, kind=getattr(request, "param", "join")
    ) as case:
        yield case


@pytest.mark.parametrize("first", ["claim", "other"])
@pytest.mark.parametrize("competitor", ["claim", "accept", "graduate", "revoke", "delete"])
async def test_claim_authority_serializes(pg_race, claim_race_case, first, competitor):
    result = await run_claim_authority_race(
        pg_race, claim_race_case, competitor=competitor, first=first
    )
    assert result.blocking_edge_verified
    assert result.partial_rows == 0
    if competitor == "claim":
        assert sorted(result.statuses.values()) == [200, 409]
        assert result.consumed_grants == result.claim_audits == 1
        assert result.target_user_id == result.winner_user_id
        assert result.journal_author_user_id in (None, result.winner_user_id)
        assert result.loser_profile_unchanged
    elif competitor in ("accept", "graduate"):
        assert result.identity_winners == 1
        assert result.consumed_grants == (first == "claim")
        assert result.statuses["claim"] == (200 if first == "claim" else 409)
        assert result.statuses["other"] == (201 if first == "other" else 400)
        assert result.new_users == result.new_memberships == (first == "other")
        assert result.new_families == result.new_keys == result.phrases_returned
        assert result.new_families == (competitor == "graduate" and first == "other")
        assert result.invitation_proof_consumed == (first == "other")
    elif competitor == "revoke":
        assert result.statuses["other"] == 204
        assert result.statuses["claim"] == (200 if first == "claim" else 409)
        assert result.consumed_grants == (first == "claim")
    else:
        assert result.statuses["claim"] == (200 if first == "claim" else 404)
        assert result.statuses["other"] == (409 if first == "claim" else 202)
        assert result.erasure_requests == (first == "other")


@pytest.mark.parametrize("first", ["claim", "other"])
@pytest.mark.parametrize(
    "claim_race_case", ["graduation-connected", "graduation-unconnected"], indirect=True
)
async def test_full_copy_graduation_retires_direct_authority(pg_race, claim_race_case, first):
    result = await run_claim_authority_race(
        pg_race, claim_race_case, competitor="graduate", first=first
    )
    assert result.blocking_edge_verified and result.partial_rows == 0
    assert result.statuses["claim"] == (200 if first == "claim" else 409)
    assert result.statuses["other"] == (400 if first == "claim" else 201)
    assert result.revoked_grants >= 1
    assert (
        result.new_users
        == result.new_memberships
        == result.new_families
        == result.new_keys
        == result.phrases_returned
        == (first == "other")
    )
    assert result.invitation_proof_consumed == (first == "other")


@pytest.mark.parametrize("first", ["claim", "other"])
@pytest.mark.parametrize("competitor", ["replay", "demote", "age"])
async def test_claim_revalidation_and_replay(pg_race, claim_race_case, first, competitor):
    result = await run_claim_authority_race(
        pg_race, claim_race_case, competitor=competitor, first=first
    )
    assert result.blocking_edge_verified and result.partial_rows == 0
    if competitor == "replay":
        assert sorted(result.statuses.values()) == [200, 409]
        assert result.consumed_grants == result.claim_audits == 1
    else:
        assert result.statuses["other"] == 200
        assert result.statuses["claim"] == (200 if first == "claim" else 409)
        assert result.consumed_grants == (first == "claim")


@pytest.mark.parametrize("first", ["claim", "other"])
async def test_two_admins_mint_under_the_same_family_lock(pg_race, claim_race_case, first):
    import uuid
    from dataclasses import replace

    from sqlalchemy import select

    from app.models.claim_grant import ClaimGrant
    from tests.pg_races import PgRaceHarness

    result = await run_claim_authority_race(
        pg_race, claim_race_case, competitor="mint", first=first
    )
    assert result.blocking_edge_verified and result.partial_rows == 0
    assert result.statuses == {"claim": 201, "other": 201}
    assert result.consumed_grants == result.claim_audits == 0
    assert len(result.minted_grants) == 2

    # Race consumption of the two freshly minted codes using new checkpoints.
    # Both mints remain valid until one claimant commits; it retires every sibling.
    claimed = await run_claim_authority_race(
        PgRaceHarness(pg_race.engine, watchdog_seconds=pg_race.watchdog_seconds),
        replace(claim_race_case, grants=result.minted_grants),
        competitor="claim",
        first=first,
    )
    assert claimed.blocking_edge_verified and claimed.partial_rows == 0
    assert claimed.statuses == (
        {"claim": 200, "other": 409} if first == "claim" else {"claim": 409, "other": 200}
    )
    assert claimed.consumed_grants == claimed.claim_audits == claimed.identity_winners == 1
    assert claimed.revoked_grants == 1
    assert claimed.target_user_id == claimed.winner_user_id
    assert claimed.winner_user_id == claim_race_case.claimant_ids[0 if first == "claim" else 1]
    assert claimed.journal_author_user_id in (None, claimed.winner_user_id)
    assert claimed.loser_profile_unchanged
    async with pg_race.observer() as observer:
        grants = list(
            await observer.scalars(
                select(ClaimGrant).where(
                    ClaimGrant.id.in_(
                        [
                            uuid.UUID(g["id"])
                            for g in (*claim_race_case.grants, *result.minted_grants)
                        ]
                    )
                )
            )
        )
        assert len(grants) == 4
        assert sum(g.consumed_at is not None for g in grants) == 1
        assert sum(g.revoked_at is not None for g in grants) == 3


@pytest.mark.parametrize("operation", ["mint", "revoke"])
async def test_grant_admission_uses_real_store(pg_race, pg_client, mail, monkeypatch, operation):
    import ipaddress
    import uuid

    from redis.asyncio import Redis

    from tests.test_claim_grants import _check_grant_budget

    transport = pg_client._transport
    peer = transport.client
    transport.client = (str(ipaddress.IPv6Address(uuid.uuid4().int)), 12345)
    try:
        async with Redis.from_url(validate_redis_url(os.environ.get("DM_TEST_REDIS_URL"))) as store:
            await _check_grant_budget(pg_client, mail, operation, monkeypatch, store)
    finally:
        transport.client = peer


@pytest.mark.parametrize("resource", ["process", "family"])
async def test_mint_kdf_contention_precedes_domain_locks(
    pg_race, claim_race_case, monkeypatch, resource
):
    import asyncio
    import threading
    from unittest.mock import AsyncMock

    from app.api import units
    from app.services import cost_admission
    from tests.claim_helpers import PASSWORD, person_url
    from tests.erasure_helpers import _auth

    case = claim_race_case
    release = threading.Event()
    loop = asyncio.get_running_loop()
    starts = [asyncio.Event() for _ in range(2 if resource == "process" else 1)]

    def held(index):
        loop.call_soon_threadsafe(starts[index].set)
        assert release.wait(5), "KDF test gate was not released"
        return True

    tasks = []
    lock = AsyncMock(side_effect=AssertionError("refused KDF reached a domain lock"))
    try:
        for index in range(len(starts)):
            kwargs = (
                {"family_id": case.data["family_id"], "family_engine": pg_race.engine}
                if resource == "family"
                else {}
            )
            tasks.append(
                asyncio.create_task(cost_admission.run_kdf(lambda i=index: held(i), **kwargs))
            )
            async with asyncio.timeout(5):
                await starts[index].wait()
        monkeypatch.setattr(units, "acquire_family_crypto_lock", lock)
        response = await case.data["client"].post(
            person_url(case.data["base"]) + "/claim-grants",
            headers=_auth(case.data["base"]["owner"]),
            json={"claimant_user_id": str(case.claimant_ids[0]), "current_password": PASSWORD},
        )
        assert response.status_code == 503, response.text
        assert response.headers["retry-after"] == "1"
        lock.assert_not_awaited()
    finally:
        release.set()
        await asyncio.gather(*tasks)
