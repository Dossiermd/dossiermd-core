"""Real synthetic identities and committed policy metadata for the target-policy tests."""

import datetime
import uuid
from dataclasses import dataclass

import pytest
from sqlalchemy import delete, select

from app import db
from app.models.family import Family, Membership, Role
from app.models.feature_flag import FeatureFlag
from app.models.user import User
from tests.edition import hosted_cases, requires_hosted
from tests.test_measurements import _auth, _ctx

# The plan denial needs the hosted billing extension: use this in a parametrize list.
PLAN_OFF = pytest.param("plan_off", marks=requires_hosted)


@pytest.fixture(autouse=True)
def restore_billing(monkeypatch):
    """A plan denial turns hosted billing on: start each test with it off and put it back.
    Import this fixture into a test module that uses the plan denial."""
    hosted = hosted_cases("policy_helpers")
    if hosted is not None:
        hosted.billing_off(monkeypatch)


def hosted_billing_on(monkeypatch) -> None:
    """Billing on in the full edition (the core has no billing: nothing to do)."""
    hosted = hosted_cases("policy_helpers")
    if hosted is not None:
        hosted.billing_on(monkeypatch)


POLICY_NOW = datetime.datetime(2026, 11, 1, 12, tzinfo=datetime.UTC)


@dataclass
class PolicyCase:
    token: str
    user_id: uuid.UUID
    allowed_family_id: uuid.UUID
    denied_family_id: uuid.UUID
    allowed_member_id: uuid.UUID
    denied_member_id: uuid.UUID
    provider: str = "polar"
    prepared_feature: str = "public_api"

    async def set_denial(self, reason):
        async with db.SessionLocal() as session:
            if reason == "flag_off":
                row = await session.scalar(
                    select(FeatureFlag).where(FeatureFlag.key == self.prepared_feature)
                )
                if row is None:
                    row = FeatureFlag(key=self.prepared_feature, default_enabled=True)
                    session.add(row)
                row.rules = {"deny": {"families": [str(self.denied_family_id)]}}
            elif reason == "plan_off":
                # Plans are the hosted extension's: its helper turns billing on and puts
                # the allowed family on a plan that disables the feature.
                await hosted_cases("policy_helpers").deny_by_plan(session, self)
            elif reason == "missing_off_row":
                from app.services.feature_flags import registered_flag_defaults

                assert registered_flag_defaults()[self.prepared_feature] is False
                await session.execute(
                    delete(FeatureFlag).where(FeatureFlag.key == self.prepared_feature)
                )
            elif reason in ("departed_actor", "viewer"):
                member = await session.scalar(
                    select(Membership).where(
                        Membership.user_id == self.user_id,
                        Membership.family_id == self.denied_family_id,
                    )
                )
                if reason == "departed_actor":
                    await session.delete(member)
                else:
                    member.role = Role.viewer
            elif reason == "inactive_actor":
                (await session.get(User, self.user_id)).is_active = False
            elif reason == "erasing_family":
                (await session.get(Family, self.denied_family_id)).erasure_requested_at = POLICY_NOW
            else:
                raise AssertionError(f"unprepared denial: {reason}")
            await session.commit()


async def make_policy_case(client, *, provider="polar"):
    suffix = uuid.uuid4().hex
    token, family_a, member_a = await _ctx(client, f"policy-a-{suffix}@example.com")
    _, family_b, member_b = await _ctx(client, f"policy-b-{suffix}@example.com")
    user_id = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    async with db.SessionLocal() as session:
        session.add(Membership(user_id=user_id, family_id=uuid.UUID(family_b), role=Role.member))
        await session.commit()
    return PolicyCase(
        token,
        user_id,
        uuid.UUID(family_a),
        uuid.UUID(family_b),
        uuid.UUID(member_a),
        uuid.UUID(member_b),
        provider,
    )
