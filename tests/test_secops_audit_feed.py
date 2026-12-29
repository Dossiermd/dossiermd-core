"""The global /admin/audit feed keeps the security console's own trail from support.

Every /admin/secops route but /health refuses support, yet the secops audit rows name the
account that was looked up, secured or revealed, and why. Support never
sees a secops_* row, filtered or unfiltered; admin and super_admin see every one.
"""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest

import app.db as appdb
from app.audit.log import _FIXED_REASON_TEMPLATES, record_audit
from app.models.admin_user import AdminRole, AdminUser
from app.models.audit import ActorType, AuditAction
from tests.operator_cases import operator_bearer, password_hash

SECOPS_ACTIONS = [action for action in AuditAction if action.value.startswith("secops_")]


async def _operator(client) -> tuple[dict[str, str], UUID]:
    email = f"feed-{uuid4().hex[:10]}@example.com"
    async with appdb.SessionLocal() as session:
        admin = AdminUser(
            email=email,
            password_hash=password_hash(),
            display_name="ops",
            role=AdminRole.super_admin,
        )
        session.add(admin)
        await session.commit()
        admin_id = admin.id
    token = await operator_bearer(client, email=email)
    return {"Authorization": f"Bearer {token}"}, admin_id


async def _set_role(admin_id: UUID, role: AdminRole) -> None:
    async with appdb.SessionLocal() as session:
        (await session.get(AdminUser, admin_id)).role = role
        await session.commit()


async def _seed(admin_id: UUID) -> tuple[str, dict[AuditAction, tuple[str, str]]]:
    """One control row, then one row per secops action, newest last."""
    subject = uuid4()
    rows: dict[AuditAction, tuple[str, str]] = {}
    async with appdb.SessionLocal() as session:
        control = await record_audit(
            session,
            actor_type=ActorType.admin,
            actor_id=str(admin_id),
            action=AuditAction.feature_flag_update,
            resource=str(uuid4()),
        )
        await session.commit()
        control_id = str(control.id)
    for action in SECOPS_ACTIONS:
        reasons = _FIXED_REASON_TEMPLATES[action]
        reason = "lookup_legal_request" if "lookup_legal_request" in reasons else reasons[0]
        async with appdb.SessionLocal() as session:
            row = await record_audit(
                session,
                actor_type=ActorType.admin,
                actor_id=str(admin_id),
                action=action,
                resource=str(subject),
                reason=reason,
            )
            await session.commit()
            rows[action] = (str(row.id), str(subject))
    return control_id, rows


def test_the_catalog_has_the_actions_the_finding_names():
    named = {
        AuditAction.secops_entity_view,
        AuditAction.secops_account_secured,
        AuditAction.secops_email_reveal,
    }
    assert named <= set(SECOPS_ACTIONS)
    assert len(SECOPS_ACTIONS) >= 10


@pytest.mark.asyncio
async def test_support_never_sees_a_secops_row(client):
    headers, admin_id = await _operator(client)
    control_id, rows = await _seed(admin_id)
    subject = next(iter(rows.values()))[1]
    await _set_role(admin_id, AdminRole.support)

    feed = await client.get("/admin/audit", headers=headers, params={"limit": 500})
    assert feed.status_code == 200
    shown = feed.json()
    assert control_id in {entry["id"] for entry in shown}
    assert not [entry for entry in shown if entry["action"].startswith("secops_")]
    assert subject not in feed.text
    assert "lookup_legal_request" not in feed.text

    # Filtering happens before the page is cut, so the newest page is not empty.
    first = await client.get("/admin/audit", headers=headers, params={"limit": 1})
    assert first.status_code == 200
    assert len(first.json()) == 1
    assert not first.json()[0]["action"].startswith("secops_")

    for action in SECOPS_ACTIONS:
        filtered = await client.get(
            "/admin/audit", headers=headers, params={"action": action.value, "limit": 500}
        )
        assert filtered.status_code == 200, action
        assert filtered.json() == [], action


@pytest.mark.asyncio
@pytest.mark.parametrize("role", [AdminRole.admin, AdminRole.super_admin])
async def test_admin_and_above_still_see_every_secops_row(client, role):
    headers, admin_id = await _operator(client)
    control_id, rows = await _seed(admin_id)
    await _set_role(admin_id, role)

    feed = await client.get("/admin/audit", headers=headers, params={"limit": 500})
    assert feed.status_code == 200
    by_id = {entry["id"]: entry for entry in feed.json()}
    assert control_id in by_id
    for action, (row_id, subject) in rows.items():
        assert by_id[row_id]["action"] == action.value
        assert by_id[row_id]["resource"] == subject

    for action, (row_id, _) in rows.items():
        filtered = await client.get(
            "/admin/audit", headers=headers, params={"action": action.value, "limit": 500}
        )
        assert filtered.status_code == 200, action
        assert [entry["id"] for entry in filtered.json()] == [row_id], action


async def _seed_response_side_rows(admin_id: UUID) -> tuple[set[str], str]:
    """One row per side action as the console and the CLI write them, and one a patient wrote."""
    from app.services.secops.response import RESPONSE_SIDE_ACTIONS

    hidden: set[str] = set()
    async with appdb.SessionLocal() as session:
        for action in RESPONSE_SIDE_ACTIONS:
            for actor_type, actor_id in (
                (ActorType.admin, str(admin_id)),
                (ActorType.worker, "cli"),
            ):
                row = await record_audit(
                    session,
                    actor_type=actor_type,
                    actor_id=actor_id,
                    action=action,
                    resource=str(uuid4()),
                )
                await session.flush()
                hidden.add(str(row.id))
        patient = await record_audit(
            session,
            actor_type=ActorType.user,
            actor_id=str(uuid4()),
            action=AuditAction.share_link_revoke,
            resource=str(uuid4()),
        )
        await session.commit()
        return hidden, str(patient.id)


def test_every_planted_kind_is_a_response_side_action():
    from datetime import UTC, datetime

    from app.services.secops.response import RESPONSE_SIDE_ACTIONS, _planted

    assert {kind.action for kind in _planted(uuid4(), datetime.now(UTC))} <= RESPONSE_SIDE_ACTIONS
    assert AuditAction.break_glass_grant_revoke in RESPONSE_SIDE_ACTIONS
    assert AuditAction.break_glass_veto in RESPONSE_SIDE_ACTIONS
    assert AuditAction.api_token_revoke in RESPONSE_SIDE_ACTIONS


@pytest.mark.asyncio
async def test_support_never_sees_what_a_response_ended(client):
    """A secure's link, grant and token revokes name the secured account."""
    headers, admin_id = await _operator(client)
    hidden, patient_row = await _seed_response_side_rows(admin_id)
    await _set_role(admin_id, AdminRole.support)

    feed = await client.get("/admin/audit", headers=headers, params={"limit": 500})
    assert feed.status_code == 200
    shown = {entry["id"] for entry in feed.json()}
    assert not shown & hidden
    assert patient_row in shown

    await _set_role(admin_id, AdminRole.admin)
    feed = await client.get("/admin/audit", headers=headers, params={"limit": 500})
    assert hidden <= {entry["id"] for entry in feed.json()}
