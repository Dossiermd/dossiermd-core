"""Independent-connection photo policy changes after each committed read boundary.

Flag administration does not take the family lock. This proves current metadata
after a committed change, not a fictitious advisory-lock serialization claim.
"""

import asyncio

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app.audit.log import activate_key_unwrap_aggregation
from app.main import app
from app.models.feature_flag import FeatureFlag
from tests.policy_assertions import key_unwrap_rows, no_photo_policy_effects
from tests.test_target_policy_photo import prepare_photo_policy_case
from tests.test_target_policy_photo import synthetic_model_transport as synthetic_model_transport

pytestmark = [pytest.mark.pg, pytest.mark.pg_race, pytest.mark.asyncio]


@pytest.mark.parametrize(
    "external,boundary",
    [
        (False, "decrypt_commit"),
        (True, "decrypt_commit"),
        (True, "audit_commit"),
    ],
)
async def test_photo_policy_rechecks_after_each_commit(
    pg_client, pg_race, monkeypatch, external, boundary
):
    case = await prepare_photo_policy_case(pg_client, external=external)
    commit = AsyncSession.commit
    checkpoint_rows = None
    commits = 0
    before = None
    async with (
        pg_race.participant("estimate") as request,
        pg_race.participant("operator") as operator,
    ):
        assert request.pid != operator.pid

        async def session_override():
            activate_key_unwrap_aggregation(request.session)  # as request_session does
            try:
                yield request.session
                await request.session.commit()
            except Exception:
                await request.session.rollback()
                raise

        monkeypatch.setitem(app.dependency_overrides, db.get_session, session_override)
        with no_photo_policy_effects(monkeypatch) as effects:

            async def after_commit(session):
                nonlocal commits, checkpoint_rows, before
                await commit(session)
                if session is not request.session:
                    return
                commits += 1
                if commits != (1 if boundary == "decrypt_commit" else 2):
                    return
                row = await operator.session.scalar(
                    select(FeatureFlag).where(FeatureFlag.key == "food_estimate_photo")
                )
                if row is None:
                    row = FeatureFlag(key="food_estimate_photo", default_enabled=True)
                    operator.session.add(row)
                row.rules = {"deny": {"families": [str(case.identity.denied_family_id)]}}
                await commit(operator.session)
                async with pg_race.observer() as observer:
                    checkpoint_rows = await key_unwrap_rows(
                        observer,
                        family_id=case.identity.denied_family_id,
                        actor_id=case.identity.user_id,
                    )
                    assert (
                        await observer.scalar(
                            select(FeatureFlag.rules).where(
                                FeatureFlag.key == "food_estimate_photo"
                            )
                        )
                    ) == row.rules
                before = effects.photo_reads
                effects.photo_reads = effects.effects.boundary_opens = (
                    effects.effects.kms_unwraps
                ) = 0
                effects.effects.vendor_calls = effects.effects.email_sends = 0

            monkeypatch.setattr(AsyncSession, "commit", after_commit)
            async with asyncio.timeout(pg_race.watchdog_seconds):
                response = await case.post_estimate()
        assert response.status_code == 404, response.text
        assert before == 1
        effects.assert_zero()
    async with pg_race.observer() as observer:
        assert len(checkpoint_rows - case.baseline) == 1
        assert (
            await key_unwrap_rows(
                observer, family_id=case.identity.denied_family_id, actor_id=case.identity.user_id
            )
            == checkpoint_rows
        )
