# ruff: noqa: F401, F811 -- pytest discovers the explicitly imported fixtures.
"""Integration: the restore/replay fence over the sign-in rules.

While a restore generation is unfinished, a factor change and a native refresh must answer
the fence's JSON 503 ``restore_replay_pending`` (never a 401/403 or a typed refusal that ends
the session) and change nothing: the factor, the refresh credential and the session stay as
they were, so the same refresh token works once the generation completes.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import async_sessionmaker

from app import db
from app.models.restore_replay import RestoreReplay
from tests.session_cases import request_id
from tests.test_factor_lifecycle import _code, _disable, _enabled_account, _factor_state, clock
from tests.test_session_enforcement_http import _refresh, enforced_mode

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("host_restore_runner")]
REPLAY_DETAIL = {
    "code": "restore_replay_pending",
    "message": "Your records are being restored. Please try again shortly.",
}


def _observer():
    """Test-only unguarded session: the ordinary one refuses while replay is pending."""
    return async_sessionmaker(db.SessionLocal.kw["bind"], expire_on_commit=False)()


async def test_pending_replay_refuses_factor_change_and_refresh_without_ending_the_session(
    client, enforced_mode, clock
):
    email = "fence-factor@example.com"
    pair, secret, _ = await _enabled_account(client, clock, email)
    before = await _factor_state(email)
    target = uuid.uuid4()
    async with _observer() as session:
        session.add(
            RestoreReplay(
                target_family_id=target,
                generation=uuid.uuid4(),
                state="pending",
                checkpoint="restored",
            )
        )
        await session.commit()

    clock.at_step(1)
    refused = await _disable(client, pair, _code(secret, clock))
    assert refused.status_code == 503, refused.text
    assert refused.json() == {"detail": REPLAY_DETAIL}
    assert refused.headers["retry-after"] == "5"
    renewed = await _refresh(client, pair["refresh_token"], request_id(1))
    assert renewed.status_code == 503, renewed.text
    assert renewed.json() == {"detail": REPLAY_DETAIL}

    async with _observer() as session:
        await session.execute(delete(RestoreReplay).where(RestoreReplay.target_family_id == target))
        await session.commit()
    assert await _factor_state(email) == before
    # The refused attempts spent nothing: the same refresh token still rotates.
    after = await _refresh(client, pair["refresh_token"], request_id(2))
    assert after.status_code == 200, after.text
    assert after.json()["session_id"] == pair["session_id"]
