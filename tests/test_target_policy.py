import uuid

import pytest
from sqlalchemy import delete

from app import db
from app.models.feature_flag import FeatureFlag
from app.services.feature_flags import (
    PolicyAction,
    PolicyActor,
    evaluate_target_policy,
    registered_flag_defaults,
    resolve_target_flags,
)
from tests.policy_assertions import no_policy_effects
from tests.target_policy_helpers import PLAN_OFF, make_policy_case, restore_billing  # noqa: F401
from tests.test_measurements import _auth


@pytest.mark.asyncio
async def test_defaults_work_without_admin_seeding(client, monkeypatch):
    case = await make_policy_case(client)
    async with db.SessionLocal() as session:
        await session.execute(delete(FeatureFlag))
        await session.commit()
        with no_policy_effects(monkeypatch) as effects:
            flags = await resolve_target_flags(
                session, user_id=case.user_id, family_id=case.allowed_family_id
            )
        effects.assert_zero()
    assert set(flags) == set(registered_flag_defaults())
    assert flags["public_api"] is True
    assert flags["measurements"] is True
    assert flags["intimacy_log"] is True
    for key, default in registered_flag_defaults().items():
        if not default:
            assert flags[key] is False, key
    response = await client.get(
        f"/feature-flags?family_id={case.allowed_family_id}", headers=_auth(case.token)
    )
    assert response.status_code == 200
    assert response.json() == flags


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["flag_off", PLAN_OFF, "erasing_family", "departed_actor"])
async def test_only_target_family_authorizes(client, monkeypatch, reason):
    case = await make_policy_case(client)
    await case.set_denial(reason)
    with no_policy_effects(monkeypatch) as effects:
        for fid, expected in [
            (case.allowed_family_id, True),
            (case.denied_family_id, False),
            (case.allowed_family_id, True),
        ]:
            async with db.SessionLocal() as session:
                result = await evaluate_target_policy(
                    session,
                    PolicyActor(case.user_id),
                    fid,
                    "public_api",
                    PolicyAction("mint", "token"),
                )
                assert result.allowed is expected
            response = await client.get(
                f"/feature-flags?family_id={fid}", headers=_auth(case.token)
            )
            if not expected and reason in ("departed_actor", "erasing_family"):
                assert response.status_code == 404
            else:
                assert response.status_code == 200
                assert response.json()["public_api"] is expected
    effects.assert_zero()
    no_family = await client.get("/feature-flags", headers=_auth(case.token))
    assert no_family.status_code == 200
    assert no_family.json()["public_api"] is False
    assert no_family.json()["measurements"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "feature,action,dataset",
    [
        ("unregistered_policy_key", "use", "family"),
        ("public_api", "unknown", "token"),
        ("public_api", "read", "unknown"),
        (None, "read", "token"),
    ],
)
async def test_unknown_policy_input_denies(client, feature, action, dataset):
    case = await make_policy_case(client)
    async with db.SessionLocal() as session:
        result = await evaluate_target_policy(
            session,
            PolicyActor(case.user_id),
            case.allowed_family_id,
            feature,
            PolicyAction(action, dataset),
        )
        assert result.allowed is False


@pytest.mark.asyncio
async def test_foreign_family_refuses_and_viewer_can_read_and_mint(client):
    case = await make_policy_case(client)
    await case.set_denial("viewer")
    async with db.SessionLocal() as session:
        for action, allowed in [("read", True), ("mint", True), ("write", False)]:
            decision = await evaluate_target_policy(
                session,
                PolicyActor(case.user_id),
                case.denied_family_id,
                "public_api",
                PolicyAction(action, "token"),
            )
            assert decision.allowed is allowed
    response = await client.get(
        f"/feature-flags?family_id={uuid.uuid4()}", headers=_auth(case.token)
    )
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_targeting_precedence_and_ad_hoc_key(client):
    case = await make_policy_case(client)
    async with db.SessionLocal() as session:
        session.add_all(
            [
                FeatureFlag(
                    key="public_api",
                    default_enabled=False,
                    rules={
                        "allow": {"families": [str(case.allowed_family_id)]},
                        "deny": {"countries": ["GB"]},
                    },
                ),
                FeatureFlag(key="ad_hoc", default_enabled=True),
            ]
        )
        await session.commit()
        flags = await resolve_target_flags(
            session, user_id=case.user_id, family_id=case.allowed_family_id
        )
        assert flags["public_api"] is False
        assert "ad_hoc" not in flags


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "key", [key for key, default in registered_flag_defaults().items() if not default]
)
async def test_deleted_default_off_key_stays_off(client, key):
    case = await make_policy_case(client)
    case.prepared_feature = key
    await case.set_denial("missing_off_row")
    response = await client.get(
        f"/feature-flags?family_id={case.denied_family_id}", headers=_auth(case.token)
    )
    assert response.status_code == 200
    assert response.json()[key] is False


@pytest.mark.asyncio
async def test_demo_is_read_only_and_self_hosting_has_no_plan_gate(client):
    from app.models.user import User
    from app.services.instance_settings import set_setting

    case = await make_policy_case(client)
    async with db.SessionLocal() as session:
        await set_setting(session, "billing", {"features_disabled": {"free": ["public_api"]}})
        await session.commit()
        flags = await resolve_target_flags(
            session, user_id=case.user_id, family_id=case.allowed_family_id
        )
        assert (
            flags["public_api"] is True
        )  # Billing disabled, irrespective of persisted plan config.
        user = await session.get(User, case.user_id)
        user.is_demo = True
        await session.commit()
        for action, expected in [("read", True), ("mint", False), ("write", False)]:
            result = await evaluate_target_policy(
                session,
                PolicyActor(case.user_id),
                case.allowed_family_id,
                "public_api",
                PolicyAction(action, "token"),
            )
            assert result.allowed is expected


@pytest.mark.asyncio
@pytest.mark.parametrize("dimension", ["users", "families", "countries"])
async def test_targeted_allow_and_deny_take_precedence(client, dimension):
    case = await make_policy_case(client)
    target = {
        "users": str(case.user_id),
        "families": str(case.denied_family_id),
        "countries": "GB",
    }[dimension]
    async with db.SessionLocal() as session:
        row = FeatureFlag(
            key="treatments", default_enabled=False, rules={"allow": {dimension: [target]}}
        )
        session.add(row)
        await session.commit()
        assert (
            await resolve_target_flags(
                session, user_id=case.user_id, family_id=case.denied_family_id
            )
        )["treatments"] is True
        row.rules = {"allow": {dimension: [target]}, "deny": {dimension: [target]}}
        await session.commit()
        assert (
            await resolve_target_flags(
                session, user_id=case.user_id, family_id=case.denied_family_id
            )
        )["treatments"] is False
    response = await client.get(
        f"/feature-flags?family_id={case.denied_family_id}", headers=_auth(case.token)
    )
    assert response.json()["treatments"] is False


@pytest.mark.asyncio
async def test_admin_listing_preserves_override_and_deletion_restores_default(client):
    from tests.test_admin_integrations import _admin_login, _seed_admin, _stepped

    case = await make_policy_case(client)
    await _seed_admin()
    admin = await _admin_login(client)
    created = await client.post(
        "/admin/feature-flags",
        headers=await _stepped(client, admin),
        json={
            "key": "public_api",
            "default_enabled": False,
            "rules": {"allow": {"families": [str(case.allowed_family_id)]}},
        },
    )
    assert created.status_code == 201, created.text
    listed = await client.get("/admin/feature-flags", headers=_auth(admin))
    row = next(row for row in listed.json() if row["key"] == "public_api")
    assert row["default_enabled"] is False
    assert row["rules"]["allow"]["families"] == [str(case.allowed_family_id)]
    before = await client.get(
        f"/feature-flags?family_id={case.denied_family_id}", headers=_auth(case.token)
    )
    assert before.json()["public_api"] is False
    from tests.operator_cases import with_step_up

    removed = await client.delete(
        f"/admin/feature-flags/{row['id']}",
        headers=await with_step_up(client, _auth(admin), "destructive", row["id"]),
    )
    assert removed.status_code == 204, removed.text
    after = await client.get(
        f"/feature-flags?family_id={case.denied_family_id}", headers=_auth(case.token)
    )
    assert after.json()["public_api"] is True
