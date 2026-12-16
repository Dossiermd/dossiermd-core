"""PAT metadata preparation never carries stale authorization into the writer."""

import datetime
from dataclasses import replace

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.api_key import PersonalAccessToken
from app.models.family import Membership, Role
from app.models.measurement import Measurement
from app.models.user import User
from app.security.locks import acquire_family_crypto_lock
from app.services import profile_sync
from tests.crypto_route_cases import PAT_SINGLE_SPEC, _pat_bearer, _prepare_pat, _request
from tests.crypto_write_cases import seed_crypto_family, writer_ordering_observer

pytestmark = pytest.mark.security_foundation


@pytest.mark.parametrize(
    ("change", "expected_status"),
    [
        ("revoked", 401),
        ("expired", 401),
        ("hash", 401),
        ("inactive", 401),
        ("viewer", 404),
        ("read-only", 403),
        ("scopes", 403),
        ("membership", 404),
    ],
)
async def test_pat_rechecks_original_bearer_after_metadata_commit(
    db_session, monkeypatch, change, expected_status
):
    seed = await seed_crypto_family(db_session)
    await _prepare_pat(db_session, seed)
    await db_session.commit()
    real_lock_set = profile_sync.lock_profile_families
    observed = []
    lock_calls = 0

    async def concurrent_cut(session, *, source_family_ids, acting_user_id):
        nonlocal lock_calls
        lock_calls += 1
        assert session is db_session
        # Authentication also freezes the set before metering. Exercise that real
        # lock, then cut authority at the writer's second freeze after its commit.
        if lock_calls == 1:
            return await real_lock_set(
                session, source_family_ids=source_family_ids, acting_user_id=acting_user_id
            )
        # The PAT usage write has finished before metadata discovery / family locking.
        assert not session.in_transaction()
        assert not session.new and not session.dirty and not session.deleted
        async with AsyncSession(db_session.bind, expire_on_commit=False) as competitor:
            await acquire_family_crypto_lock(competitor, seed.family_id, blocking=True)
            token = await competitor.scalar(
                select(PersonalAccessToken).where(PersonalAccessToken.user_id == seed.rows["actor"])
            )
            assert token.last_used_at is not None
            user = await competitor.get(User, seed.rows["actor"])
            membership = await competitor.scalar(
                select(Membership).where(Membership.user_id == user.id)
            )
            if change == "revoked":
                token.revoked_at = datetime.datetime(2026, 1, 16, tzinfo=datetime.UTC)
            elif change == "expired":
                token.expires_at = datetime.datetime(2026, 1, 16, tzinfo=datetime.UTC)
            elif change == "hash":
                token.token_hash = "f" * 64
            elif change == "inactive":
                user.is_active = False
            elif change == "viewer":
                membership.role = Role.viewer
            elif change == "read-only":
                token.read_only = True
            elif change == "scopes":
                token.scopes = []
            else:
                await competitor.delete(membership)
            await competitor.commit()
        observed.append(change)
        return await real_lock_set(
            session, source_family_ids=source_family_ids, acting_user_id=acting_user_id
        )

    monkeypatch.setattr(profile_sync, "lock_profile_families", concurrent_cut)
    body = {
        "member_id": str(seed.member_id),
        "metric_type": "weight",
        "unit": "kg",
        "measured_at": "2026-01-15T12:00:00+00:00",
        "value": 70,
    }
    with writer_ordering_observer(db_session, seed):
        await _request(
            db_session,
            seed,
            replace(PAT_SINGLE_SPEC, success_status=expected_status),
            body,
            path="/api/v1/measurements",
            bearer_token=_pat_bearer(seed),
        )
    assert observed == [change]
    assert lock_calls == 2
    await db_session.rollback()
    assert (
        await db_session.scalar(
            select(func.count())
            .select_from(Measurement)
            .where(Measurement.family_id == seed.family_id)
        )
        == 0
    )
