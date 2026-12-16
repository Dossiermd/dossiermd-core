"""Final invitation authority on migrated scratch PostgreSQL and real Redis.

Removing the final family/target/proof recheck must break these cases. SQLite,
skips and simultaneous tasks without a witnessed lock edge are not evidence.
"""

from __future__ import annotations

import asyncio
import ipaddress
import os
import uuid
from collections.abc import AsyncIterator
from typing import Any, Literal

import pytest
import pytest_asyncio
from redis.asyncio import Redis

from app.deps import get_redis
from app.main import app
from app.models.family import InvitationStatus
from app.models.user import User
from app.services.units import claim_self_member
from tests.invitation_helpers import (
    _PG_PASSWORD,
    invitation_committed_state,
    run_invite_admission_race,
    run_invite_guess_race,
    run_invite_race,
    seed_pg_invitation_case,
)
from tests.pg_races import PgRaceHarness, validate_database_url, validate_redis_url

pytestmark = [pytest.mark.pg, pytest.mark.pg_race, pytest.mark.asyncio]


@pytest.fixture(autouse=True)
def explicit_scratch_stores() -> None:
    # Ordinary runs skip absent opt-in stores; strict mode validates both URLs
    # before fixtures and rejects any skip. Never inherit DM_DATABASE_URL.
    if not os.environ.get("DM_TEST_DATABASE_URL") or not os.environ.get("DM_TEST_REDIS_URL"):
        pytest.skip("Explicit scratch PostgreSQL and Redis URLs required for invitation races")
    try:
        validate_database_url(os.environ.get("DM_TEST_DATABASE_URL"))
        validate_redis_url(os.environ.get("DM_TEST_REDIS_URL"))
    except ValueError as exc:
        pytest.fail(str(exc), pytrace=False)


@pytest_asyncio.fixture
async def pg_invitation_case(
    explicit_scratch_stores: None,
    pg_race: PgRaceHarness,
    pg_client: Any,
    mail: Any,
    request: pytest.FixtureRequest,
) -> AsyncIterator[dict[str, Any]]:
    redis = Redis.from_url(validate_redis_url(os.environ.get("DM_TEST_REDIS_URL")))
    previous = app.dependency_overrides.get(get_redis)
    app.dependency_overrides[get_redis] = lambda: redis
    # Give each synthetic client its own actual ASGI socket peer, so earlier
    # tests cannot exhaust this case's network bucket. Do not bypass the limiter.
    transport = pg_client._transport
    peer = transport.client
    transport.client = (str(ipaddress.IPv6Address(uuid.uuid4().int)), 12345)
    try:
        try:
            async with asyncio.timeout(5):
                await redis.ping()
        except Exception:
            pytest.fail("Explicit scratch Redis is unavailable", pytrace=False)
        case = await seed_pg_invitation_case(
            pg_client, mail, redis, pg_race, kind=getattr(request, "param", "join")
        )
        yield case
    finally:
        try:
            await mail.flush()
        finally:
            transport.client = peer
            if previous is None:
                app.dependency_overrides.pop(get_redis, None)
            else:
                app.dependency_overrides[get_redis] = previous
            await redis.aclose()


@pytest.mark.parametrize("first", ["proof", "other"])
@pytest.mark.parametrize("competitor", ["consume", "revoke"])
@pytest.mark.parametrize("pg_invitation_case", ["join", "graduation"], indirect=True)
async def test_invite_authority_races(
    pg_race: PgRaceHarness,
    pg_invitation_case: dict[str, Any],
    first: Literal["proof", "other"],
    competitor: Literal["consume", "revoke"],
) -> None:
    result = await run_invite_race(pg_race, pg_invitation_case, competitor=competitor, first=first)
    assert result["pids"]["proof"] != result["pids"]["other"]
    assert result["observer_pid"] not in result["pids"].values()
    assert result["blocking_edge_verified"] is True
    for key in ("new_users", "new_families", "new_memberships", "phrases_returned"):
        assert result[key] <= 1
    assert result["partial_rows"] == 0
    completed = competitor == "consume" or first == "proof"
    graduated = completed and pg_invitation_case["kind"] == "graduation"
    assert result["new_families"] == result["phrases_returned"] == graduated
    if completed and not graduated:
        assert result["target_user_id"] in result["new_user_ids"]
    else:
        assert result["target_user_id"] is None
    if competitor == "consume":
        assert result["statuses"][first] == 201
        assert result["statuses"]["other" if first == "proof" else "proof"] == 400
        assert sorted(result["statuses"].values()) == [201, 400]
        assert result["challenge_consumed"] is True
        assert result["invite_status"] == InvitationStatus.accepted
        assert result["new_users"] == result["new_memberships"] == 1
    else:
        assert result["statuses"]["other"] == 200
        assert result["source_holder"] is None
        if first == "other":
            assert result["statuses"]["proof"] == 400
            assert result["new_users"] == result["new_families"] == 0
            assert result["phrases_returned"] == 0
            assert result["challenge_consumed"] is False
            assert result["invite_status"] == InvitationStatus.revoked
        else:
            assert result["statuses"]["proof"] == 201
            assert result["challenge_consumed"] is True
            assert result["invite_status"] == InvitationStatus.accepted


@pytest.mark.parametrize("first", ["proof", "other"])
async def test_join_claim_versus_genuine_graduation(
    pg_race: PgRaceHarness,
    pg_invitation_case: dict[str, Any],
    first: Literal["proof", "other"],
) -> None:
    result = await run_invite_race(pg_race, pg_invitation_case, competitor="graduate", first=first)
    assert result["pids"]["proof"] != result["pids"]["other"]
    assert result["blocking_edge_verified"] is True
    assert result["statuses"][first] == 201
    assert result["statuses"]["other" if first == "proof" else "proof"] == 400
    assert result["new_users"] == result["new_memberships"] == 1
    assert result["new_families"] == result["phrases_returned"] == (first == "other")
    assert result["partial_rows"] == 0
    assert result["target_has_two_logins"] is False
    assert result["claimed_and_graduated"] is False
    assert result["invite_status"] == (
        InvitationStatus.accepted if first == "proof" else InvitationStatus.revoked
    )
    assert result["challenge_consumed"] is (first == "proof")
    assert result["other_invite_status"] == (
        InvitationStatus.pending if first == "proof" else InvitationStatus.accepted
    )
    assert result["other_challenge_consumed"] is (first == "other")
    if first == "proof":
        assert result["target_user_id"] in result["new_user_ids"]
    else:
        assert result["target_user_id"] is None


@pytest.mark.parametrize("action", ["cancel", "remove"])
@pytest.mark.parametrize("pg_invitation_case", ["join", "graduation"], indirect=True)
async def test_http_current_offer_and_target_rechecked(
    pg_race: PgRaceHarness,
    pg_invitation_case: dict[str, Any],
    action: str,
) -> None:
    case = pg_invitation_case
    if action == "cancel":
        response = await case["client"].delete(
            f"/units/{case['family_id']}/invitations/{case['invite_id']}",
            headers=case["headers"],
        )
        assert response.status_code == 204, response.text
    else:
        response = await case["client"].request(
            "DELETE",
            f"/families/{case['family_id']}/members/{case['member_id']}",
            json={"password": _PG_PASSWORD},
            headers=case["headers"],
        )
        assert response.status_code == 202, response.text
    response = await case["client"].post(
        "/auth/invitations/verify",
        json=case["proof"].model_dump(mode="json", exclude_unset=True),
        headers=case["proof"].headers(),
    )
    assert response.status_code == 400, response.text
    assert "access_token" not in response.text and "recovery_code" not in response.text
    result = await invitation_committed_state(pg_race, case)
    assert result["new_users"] == result["new_families"] == result["new_memberships"] == 0
    assert result["partial_rows"] == 0
    assert result["challenge_consumed"] is False
    if action == "cancel":
        assert result["invite_status"] == InvitationStatus.revoked
    else:
        # The person erasure sweeps an invitation naming that person; revoked or gone, it is spent.
        assert result["invite_status"] in (InvitationStatus.revoked, None)


async def test_direct_current_target_claim_invalidates_delivered_proof(
    pg_race: PgRaceHarness,
    pg_invitation_case: dict[str, Any],
) -> None:
    case = pg_invitation_case
    # The direct service still needs an independent, inbox-proven admin's grant.
    from tests.claim_helpers import add_claim_issuer, authorize_claim

    token = case["headers"]["Authorization"].removeprefix("Bearer ")
    issuer = await add_claim_issuer(case["client"], case["mail"], token, str(case["family_id"]))
    # The issuer is setup, not a recipient whose creation this observer measures.
    grant = await authorize_claim(
        case["client"],
        case["mail"],
        token,
        str(case["family_id"]),
        str(case["member_id"]),
        adult_year=1990,
        issuer=issuer,
    )
    async with pg_race.participant("direct-claim") as participant:
        user = await participant.session.get(User, case["inviter_id"])
        assert user is not None
        await claim_self_member(
            participant.session,
            family_id=case["family_id"],
            member_id=case["member_id"],
            user=user,
            grant_token=grant["token"],
        )
        await participant.session.commit()
    response = await case["client"].post(
        "/auth/invitations/verify",
        json=case["proof"].model_dump(mode="json", exclude_unset=True),
        headers=case["proof"].headers(),
    )
    assert response.status_code == 400, response.text
    result = await invitation_committed_state(pg_race, case)
    assert result["new_users"] == result["new_families"] == result["new_memberships"] == 0
    assert result["partial_rows"] == 0
    assert result["target_user_id"] == case["inviter_id"]


@pytest.mark.parametrize("first", ["miss", "correct"])
@pytest.mark.parametrize("authenticated", [False, True])
async def test_existing_account_fifth_miss_versus_correct_code(
    pg_race: PgRaceHarness,
    pg_invitation_case: dict[str, Any],
    first: Literal["miss", "correct"],
    authenticated: bool,
) -> None:
    result = await run_invite_guess_race(
        pg_race, pg_invitation_case, first=first, authenticated=authenticated
    )
    assert result["pids"]["miss"] != result["pids"]["correct"]
    assert result["blocking_edge_verified"] is True
    # After an authenticated acceptance the handle route answers the link's one
    # uniform refusal (404 capability_unavailable) instead of the retired body route's 400.
    assert result["statuses"]["miss"] == (404 if authenticated and first == "correct" else 400)
    assert result["statuses"]["correct"] == (
        400 if first == "miss" else 200 if authenticated else 409
    )
    assert result["attempts"] == (5 if first == "miss" else 4)
    assert result["consumed"] is (first == "correct")


@pytest.mark.parametrize("first", ["proof", "other"])
@pytest.mark.parametrize("resource", ["slot", "kdf"])
async def test_http_admission_contention_then_spent_proof(
    pg_race: PgRaceHarness,
    pg_invitation_case: dict[str, Any],
    first: Literal["proof", "other"],
    resource: Literal["slot", "kdf"],
) -> None:
    result = await run_invite_admission_race(
        pg_race, pg_invitation_case, first=first, resource=resource
    )
    assert result["pids"]["proof"] != result["pids"]["other"]
    assert result["statuses"][first] == 201
    assert result["statuses"]["other" if first == "proof" else "proof"] == 503
    assert result["retry_status"] == 400
    assert result["new_users"] == result["new_memberships"] == 1
    assert result["new_families"] == (resource == "slot")
    assert result["partial_rows"] == 0
