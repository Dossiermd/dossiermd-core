"""Two first reads of a new person arrive together: both answer, and one row is stored."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import delete, func, select

from app.api.cycle import _get_or_create_pref
from app.models.cycle_preference import CyclePreference
from app.models.exercise import WorkoutGoal
from app.models.nutrition import NutritionGoal
from app.models.policy import SharingPolicy
from app.services import exercise, nutrition, propagation
from tests.test_idempotency import _ctx

pytestmark = [pytest.mark.pg_race, pytest.mark.asyncio]


@pytest.mark.parametrize(
    ("model", "read"),
    [
        (NutritionGoal, nutrition.get_or_create_goal),
        (WorkoutGoal, exercise.get_or_create_goal),
        (CyclePreference, _get_or_create_pref),
        (
            SharingPolicy,
            lambda session, family, _member: propagation.get_or_create_policy(session, family),
        ),
    ],
)
async def test_two_first_reads_share_one_row(pg_race, pg_client, model, read):
    _, family_id, member_id = await _ctx(pg_client, f"first-read-{uuid.uuid4().hex}@example.com")
    family, member = uuid.UUID(family_id), uuid.UUID(member_id)
    async with pg_race.observer() as session:
        await session.execute(delete(model).where(model.family_id == family))
        await session.commit()

    async with pg_race.participant("first") as first, pg_race.participant("second") as second:
        made = await read(first.session, family, member)  # stored, not yet committed

        async def commit_once_second_waits():
            await pg_race.assert_blocked(second.pid, first.pid)
            await first.session.commit()

        found, _ = await pg_race.run(
            lambda: read(second.session, family, member), commit_once_second_waits
        )
        await second.session.commit()
        assert found.id == made.id

    async with pg_race.observer() as session:
        stored = select(func.count()).select_from(model).where(model.family_id == family)
        assert await session.scalar(stored) == 1
