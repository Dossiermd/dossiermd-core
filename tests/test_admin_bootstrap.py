"""The one-shot operator bootstrap marker (direct core).

The CLI dispatch and lifespan/env regressions land with the issuer activation, which removes
the env bootstrap caller; until then the existing startup/CLI behaviour is unchanged.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select

from app.models.admin_user import AdminRole, AdminUser
from app.models.audit import ActorType, AuditAction, AuditLog
from app.models.instance_setting import InstanceSetting
from app.services.admin_bootstrap import BOOTSTRAP_KEY, provision_admin_locked

NOW = datetime(2026, 10, 26, 12, tzinfo=UTC)
FIRST = dict(
    email="ops@example.test",
    password_hash="fixture-hash",
    display_name="Operator",
    role=AdminRole.super_admin,
    now=NOW,
    require_first=True,
)


async def _operators(session) -> int:
    return await session.scalar(select(func.count()).select_from(AdminUser))


@pytest.mark.asyncio
async def test_consumed_bootstrap_core_refuses_after_operator_deleted(db_session):
    admin = await provision_admin_locked(db_session, **FIRST)
    await db_session.commit()
    await db_session.delete(admin)
    await db_session.commit()
    with pytest.raises(ValueError, match="^bootstrap_consumed$"):
        await provision_admin_locked(db_session, **FIRST)
    await db_session.rollback()
    marker = await db_session.get(InstanceSetting, BOOTSTRAP_KEY)
    assert marker.value == {"consumed": True}
    assert await _operators(db_session) == 0


@pytest.mark.asyncio
async def test_first_create_rollback_leaves_no_operator_and_no_consumed_marker(db_session):
    await provision_admin_locked(db_session, **FIRST)
    await db_session.rollback()
    assert await _operators(db_session) == 0
    assert await db_session.get(InstanceSetting, BOOTSTRAP_KEY) is None
    # The rolled-back attempt poisoned nothing: a later first creation still wins.
    await provision_admin_locked(db_session, **FIRST)
    await db_session.commit()
    assert await _operators(db_session) == 1
    assert (await db_session.get(InstanceSetting, BOOTSTRAP_KEY)).value == {"consumed": True}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "value",
    [{}, {"consumed": "yes"}, {"consumed": 1}, {"consumed": True, "extra": 1}, ["consumed"]],
    ids=["empty", "string", "integer", "extra-key", "list"],
)
async def test_malformed_marker_refuses_and_is_never_treated_as_absent(db_session, value):
    db_session.add(InstanceSetting(key=BOOTSTRAP_KEY, value=value))
    await db_session.commit()
    for require_first in (True, False):
        with pytest.raises(ValueError, match="^bootstrap_marker_invalid$"):
            await provision_admin_locked(db_session, **{**FIRST, "require_first": require_first})
        await db_session.rollback()
    assert await _operators(db_session) == 0
    assert (await db_session.get(InstanceSetting, BOOTSTRAP_KEY)).value == value


@pytest.mark.asyncio
@pytest.mark.parametrize("role", [AdminRole.support, AdminRole.admin])
async def test_any_legacy_operator_spends_first_creation(db_session, role):
    # A pre-marker installation with only an inactive support/admin operator.
    db_session.add(
        AdminUser(
            email="legacy@example.test",
            password_hash="fixture-hash",
            display_name="Legacy",
            role=role,
            is_active=False,
        )
    )
    await db_session.commit()
    with pytest.raises(ValueError, match="^bootstrap_consumed$"):
        await provision_admin_locked(db_session, **FIRST)
    await db_session.rollback()
    assert await _operators(db_session) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("role", [AdminRole.support, AdminRole.admin])
async def test_first_operator_must_be_super_admin(db_session, role):
    with pytest.raises(ValueError, match="^first_operator_role$"):
        await provision_admin_locked(db_session, **{**FIRST, "role": role})
    await db_session.rollback()
    assert await _operators(db_session) == 0
    assert await db_session.get(InstanceSetting, BOOTSTRAP_KEY) is None


@pytest.mark.asyncio
async def test_offline_recovery_keeps_marker_consumed_with_fixed_evidence(db_session, caplog):
    caplog.set_level(logging.DEBUG, logger="app")
    first = await provision_admin_locked(db_session, **FIRST)
    await db_session.commit()
    await db_session.delete(first)
    await db_session.commit()
    recovered = await provision_admin_locked(
        db_session,
        **{**FIRST, "email": " Recovered@Example.test ", "require_first": False},
    )
    await db_session.commit()
    recovered_id = recovered.id
    assert recovered.email == "recovered@example.test"
    assert (await db_session.get(InstanceSetting, BOOTSTRAP_KEY)).value == {"consumed": True}
    with pytest.raises(ValueError, match="^operator_exists$"):
        await provision_admin_locked(
            db_session, **{**FIRST, "email": "recovered@example.test", "require_first": False}
        )
    await db_session.rollback()
    rows = (
        await db_session.scalars(
            select(AuditLog)
            .where(AuditLog.action == AuditAction.admin_account_create)
            .order_by(AuditLog.created_at)
        )
    ).all()
    assert [(row.reason, row.actor_type, row.actor_id) for row in rows] == [
        ("first_operator_bootstrap", ActorType.system, "operator-cli"),
        ("offline_operator_recovery", ActorType.system, "operator-cli"),
    ]
    assert rows[1].resource == str(recovered_id)
    assert {row.retention_class for row in rows} == {"security"}
    for row in rows:
        assert "fixture-hash" not in f"{row.reason}{row.resource}"
        assert "example.test" not in f"{row.reason}{row.resource}"
    assert "fixture-hash" not in caplog.text and "example.test" not in caplog.text
