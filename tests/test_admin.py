"""Site admin console: admin-realm-gated stats, patient-user management, global audit.

The console authenticates against the separate ``admin_users`` realm (NOT patient
``is_superuser``). Realm isolation and feature flags are covered in
``test_admin_realm.py``; this focuses on the operator surfaces.
"""

from __future__ import annotations

import datetime as dt
import uuid

import pytest
from sqlalchemy import select

import app.db as _appdb
from app.models.admin_user import AdminRole, AdminUser
from app.models.audit import ActorType, AuditAction, AuditLog
from app.models.user import User
from app.security.passwords import hash_password
from app.services.audit_retention import AUDIT_RETENTION_KEY
from app.services.instance_settings import get_setting, set_setting
from tests.account_acceptance import valid_acceptance
from tests.operator_cases import with_step_up


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, email: str) -> str:
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["access_token"]


# nosemgrep: python.lang.security.audit.hardcoded-password-default-argument.hardcoded-password-default-argument -- test fixture password, not shipped.
async def _seed_admin(email="ops@example.com", password="supersecretpw123") -> uuid.UUID:
    async with _appdb.SessionLocal() as s:
        admin = AdminUser(
            email=email,
            password_hash=hash_password(password),
            display_name="ops",
            role=AdminRole.super_admin,
        )
        s.add(admin)
        await s.commit()
        return admin.id


# nosemgrep: python.lang.security.audit.hardcoded-password-default-argument.hardcoded-password-default-argument -- test fixture password, not shipped.
async def _admin_login(client, email="ops@example.com", password="supersecretpw123") -> str:
    # Password + CLI-capability passkey enrollment + UV sign-in, all real.
    from tests.operator_cases import operator_bearer

    return await operator_bearer(client, email=email, password=password)


@pytest.mark.asyncio
async def test_admin_panel_requires_admin_realm(client):
    # A patient login can't reach the console at all (wrong realm → 401).
    token = await _register(client, "plain@example.com")
    assert (await client.get("/admin/stats", headers=_auth(token))).status_code == 401
    # And /me advertises the legacy flag as False (patients aren't operators).
    assert (await client.get("/me", headers=_auth(token))).json()["is_superuser"] is False


@pytest.mark.asyncio
async def test_admin_stats_users_and_audit(client):
    await _seed_admin()
    await _register(client, "boss@example.com")
    await _register(client, "regular@example.com")
    admin = await _admin_login(client)

    async with _appdb.SessionLocal() as session:
        boss = await session.scalar(select(User).where(User.email == "boss@example.com"))
        boss.email_verified_at = dt.datetime.now(dt.UTC)
        await session.commit()

    stats = (await client.get("/admin/stats", headers=_auth(admin))).json()
    assert stats["users"] >= 2
    assert stats["admins"] >= 1
    assert "families" not in stats  # one account == one family; no separate count
    assert stats["members"] >= 2  # each registration makes a "self" person

    users = (await client.get("/admin/users", headers=_auth(admin))).json()
    emails = {u["email"] for u in users}
    assert {"boss@example.com", "regular@example.com"} <= emails
    assert next(u for u in users if u["email"] == "boss@example.com")["email_verified"] is True
    assert next(u for u in users if u["email"] == "regular@example.com")["email_verified"] is False

    async with _appdb.SessionLocal() as session:
        boss = await session.scalar(select(User).where(User.email == "boss@example.com"))
        boss.email_verified_at = None
        await session.commit()
    users = (await client.get("/admin/users", headers=_auth(admin))).json()
    assert all(u["email_verified"] is False for u in users)

    audit = (await client.get("/admin/audit", headers=_auth(admin))).json()
    assert any(e["action"] in {"unit_create", "login", "admin_login"} for e in audit)


@pytest.mark.asyncio
async def test_user_listing_masks_for_support_searches_literally_and_is_audited(client):
    await _register(client, "a_b@example.com")
    await _register(client, "axb@example.com")
    await _seed_admin()
    async with _appdb.SessionLocal() as s:
        s.add(
            AdminUser(
                email="desk@example.com",
                password_hash=hash_password("supersecretpw123"),
                display_name="desk",
                role=AdminRole.support,
            )
        )
        await s.commit()
    admin = await _admin_login(client)
    support = await _admin_login(client, email="desk@example.com")

    # `_` is the search text itself, not LIKE's any-character.
    found = (await client.get("/admin/users?q=a_b", headers=_auth(admin))).json()
    assert [u["email"] for u in found] == ["a_b@example.com"]
    assert (await client.get("/admin/users?q=%25", headers=_auth(admin))).json() == []

    masked = (await client.get("/admin/users", headers=_auth(support))).json()
    assert {u["email"] for u in masked} >= {"a•••@example.com"}
    assert not any("a_b@" in u["email"] or "axb@" in u["email"] for u in masked)

    async with _appdb.SessionLocal() as session:
        rows = (
            await session.scalars(
                select(AuditLog).where(AuditLog.action == AuditAction.admin_user_list)
            )
        ).all()
    assert len(rows) == 3
    assert all("a_b" not in (row.reason or "") + (row.resource or "") for row in rows)


@pytest.mark.asyncio
@pytest.mark.parametrize("verified", [True, False])
async def test_admin_can_deactivate_patient(client, verified):
    await _seed_admin()
    victim_token = await _register(client, "victim@example.com")
    admin = await _admin_login(client)

    users = (await client.get("/admin/users", headers=_auth(admin))).json()
    victim = next(u for u in users if u["email"] == "victim@example.com")
    async with _appdb.SessionLocal() as session:
        user = await session.get(User, uuid.UUID(victim["id"]))
        user.email_verified_at = dt.datetime.now(dt.UTC) if verified else None
        await session.commit()

    # Deactivating a patient works and immediately blocks their access (token_version bump).
    # Changing activation needs a fresh destructive step-up for this user.
    refused = await client.patch(
        f"/admin/users/{victim['id']}", json={"is_active": False}, headers=_auth(admin)
    )
    assert refused.status_code == 403
    deact = await client.patch(
        f"/admin/users/{victim['id']}",
        json={"is_active": False},
        headers=await with_step_up(client, _auth(admin), "destructive", victim["id"]),
    )
    assert deact.status_code == 200 and deact.json()["is_active"] is False
    assert deact.json()["email_verified"] is verified
    assert (await client.get("/me", headers=_auth(victim_token))).status_code == 401


@pytest.mark.asyncio
async def test_admin_run_compaction_gate(client, monkeypatch):
    from app.config import get_settings

    await _seed_admin()
    admin = await _admin_login(client)

    # Gate off → an explicit no-op status, never a silent enqueue.
    monkeypatch.setattr(get_settings(), "measurement_compaction", "off", raising=False)
    resp = await client.post("/admin/measurement-compaction/run", headers=_auth(admin))
    assert resp.status_code == 202, resp.text
    assert resp.json()["status"] == "disabled"

    # Gate on but no worker (redis is None in tests) → "unavailable", still not a silent success.
    monkeypatch.setattr(get_settings(), "measurement_compaction", "on", raising=False)
    resp = await client.post("/admin/measurement-compaction/run", headers=_auth(admin))
    assert resp.json()["status"] == "unavailable"

    # The trigger is audited on every call, regardless of gate/worker state.
    audit = (await client.get("/admin/audit", headers=_auth(admin))).json()
    assert sum(1 for e in audit if e["action"] == "admin_measurement_compaction") >= 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        {"days": 365},
        {"days": 365, "exempt_security": True},
        {"days": 365, "security_days": 0},
        {"days": 365, "security_days": 30},
        {"days": 365, "security_days": None},
        {"days": 365, "routine_days": 0},
    ],
)
async def test_admin_audit_retention_legacy_updates_are_closed(client, payload):
    await _seed_admin()
    admin = await _admin_login(client)
    async with _appdb.SessionLocal() as session:
        await set_setting(session, AUDIT_RETENTION_KEY, {"security_days": 30, "routine_days": 7})
        await session.commit()
    response = await client.put("/admin/audit-retention", json=payload, headers=_auth(admin))
    assert response.status_code == 403
    assert response.json()["detail"] == "operator_step_up_required"
    async with _appdb.SessionLocal() as session:
        assert await get_setting(session, AUDIT_RETENTION_KEY) == {
            "security_days": 30,
            "routine_days": 7,
        }


@pytest.mark.asyncio
async def test_admin_audit_retention_defaults_include_security_window(client):
    await _seed_admin()
    admin = await _admin_login(client)
    current = await client.get("/admin/audit-retention", headers=_auth(admin))
    assert current.status_code == 200
    assert current.json() == {
        "routine_days": 90,
        "days": 365,
        "security_days": 730,
        "exempt_security": False,
    }


@pytest.mark.asyncio
async def test_admin_audit_retention_null_security_window_uses_env_default(client, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "audit_retention_days_security", 900)
    await _seed_admin()
    admin = await _admin_login(client)
    async with _appdb.SessionLocal() as session:
        await set_setting(session, AUDIT_RETENTION_KEY, {"security_days": None})
        await session.commit()
    current = await client.get("/admin/audit-retention", headers=_auth(admin))
    assert current.status_code == 200
    assert current.json()["security_days"] == 900


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["days", "routine_days", "security_days"])
@pytest.mark.parametrize("days", [-1, 3651])
async def test_admin_audit_retention_security_window_rejects_invalid_days(client, field, days):
    await _seed_admin()
    admin = await _admin_login(client)
    response = await client.put(
        "/admin/audit-retention", json={"days": 365, field: days}, headers=_auth(admin)
    )
    assert response.status_code == 422


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_support_audit_masks_legacy_text_and_patient_actor_name(client, caplog, monkeypatch):
    admin_id = await _seed_admin()
    patient_token = await _register(client, "legacy-patient@example.com")
    async with _appdb.SessionLocal() as session:
        operator = await session.get(AdminUser, admin_id)
        operator.role = AdminRole.support
        operator.display_name = "OPERATOR_NAME_SENTINEL"
        patient = await session.scalar(
            select(User).where(User.email == "legacy-patient@example.com")
        )
        patient.display_name = "PATIENT_NAME_SENTINEL"
        row = AuditLog(
            actor_type=ActorType.user,
            actor_id=str(patient.id),
            action=AuditAction.document_create,
            resource="PATIENT_NAME_SENTINEL thyroid.pdf",
            reason="CLINICAL_SENTINEL biopsy follow-up",
        )
        session.add(row)
        for actor_type, actor_id in (
            (ActorType.admin, str(admin_id)),
            (ActorType.user, str(uuid.UUID(int=3))),
            (ActorType.user, "deleted"),
            (ActorType.worker, "WORKER_NAME_SENTINEL"),
            (ActorType.system, "SYSTEM_NAME_SENTINEL"),
        ):
            session.add(
                AuditLog(
                    actor_type=actor_type,
                    actor_id=actor_id,
                    action=AuditAction.document_read,
                    resource="RESOURCE_SENTINEL",
                    reason="CLINICAL_SENTINEL",
                    format_version=1,
                )
            )
        await session.commit()
        row_id = str(row.id)
    token = await _admin_login(client)
    path = "/admin/audit"
    assert (await client.get(path)).status_code == 401
    assert (await client.get(path, headers=_auth(patient_token))).status_code == 401
    for role in (AdminRole.support, AdminRole.admin, AdminRole.super_admin):
        async with _appdb.SessionLocal() as session:
            operator = await session.get(AdminUser, admin_id)
            operator.role = role
            await session.commit()
        response = await client.get(path, headers=_auth(token))
        assert response.status_code == 200
        assert "SENTINEL" not in response.text
        assert "thyroid" not in response.text
        shown = next(value for value in response.json() if value["id"] == row_id)
        assert shown["actor_label"] == "Patient account"
        assert shown["resource"] is None
        assert shown["reason"] == "Legacy audit detail removed."
        labels = {
            "user": "Patient account",
            "admin": "Operator",
            "worker": "Worker",
            "system": "System",
        }
        assert all(value["actor_label"] == labels[value["actor_type"]] for value in response.json())
        # This endpoint has no text-search contract. Unknown q values must never
        # become a legacy-text oracle, for support or either administrator role.
        for offset in (0, 1):
            searches = [
                await client.get(
                    path,
                    headers=_auth(token),
                    params={"q": query, "limit": 2, "offset": offset},
                )
                for query in ("CLINICAL_SENTINEL", "PATIENT_NAME_SENTINEL", "unrelated-query")
            ]
            assert all(result.status_code == 200 for result in searches)
            pages = [result.json() for result in searches]
            assert len(pages[0]) == len(pages[1]) == len(pages[2]) == 2
            assert pages[0] == pages[1] == pages[2]
    from app.api import admin as admin_api

    def projection_failure(_row):
        raise RuntimeError("audit_projection_failed")

    monkeypatch.setattr(admin_api, "audit_entry_fields", projection_failure)
    failed = await client.get(path, headers=_auth(token))
    assert failed.status_code == 500
    assert "SENTINEL" not in failed.text
    assert "SENTINEL" not in caplog.text


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_audit_retention_read_projects_effective_policy_and_realm(client, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "deployment_kind", "hosted")
    operator_id = await _seed_admin()
    patient = await _register(client, "retention-patient@example.com")
    for raw, expected in [
        (
            {"routine_days": 1, "days": 2, "security_days": 3, "exempt_security": False},
            {"routine_days": 90, "days": 365, "security_days": 730, "exempt_security": False},
        ),
        (
            {"routine_days": 0, "days": 0, "security_days": 0, "exempt_security": True},
            {"routine_days": 0, "days": 0, "security_days": 0, "exempt_security": True},
        ),
    ]:
        for role in (AdminRole.support, AdminRole.admin, AdminRole.super_admin):
            async with _appdb.SessionLocal() as session:
                (await session.get(AdminUser, operator_id)).role = role
                await set_setting(session, AUDIT_RETENTION_KEY, raw)
                await session.commit()
            token = await _admin_login(client)
            response = await client.get("/admin/audit-retention", headers=_auth(token))
            assert response.status_code == 200
            assert response.json() == expected
            async with _appdb.SessionLocal() as session:
                assert await get_setting(session, AUDIT_RETENTION_KEY) == raw
    assert (await client.get("/admin/audit-retention")).status_code == 401
    assert (await client.get("/admin/audit-retention", headers=_auth(patient))).status_code == 401


async def _assert_retention_mutation_denied(client, monkeypatch, *, method: str, path: str):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from app.deps import get_redis
    from app.main import app

    operator_id = await _seed_admin()
    patient = await _register(client, "mutation-patient@example.com")
    raw = {"routine_days": 1, "days": 2, "security_days": 3, "exempt_security": False}
    old_id = uuid.uuid4()
    async with _appdb.SessionLocal() as session:
        await set_setting(session, AUDIT_RETENTION_KEY, raw)
        session.add(
            AuditLog(
                id=old_id,
                actor_type=ActorType.system,
                actor_id="seed",
                action=AuditAction.record_read,
                created_at=dt.datetime(2020, 1, 1, tzinfo=dt.UTC),
            )
        )
        await session.commit()
    setting_writer, inline_prune, service_prune = AsyncMock(), AsyncMock(), AsyncMock()
    monkeypatch.setattr("app.api.admin.set_setting", setting_writer)
    import app.api.admin as admin_api

    monkeypatch.setattr(admin_api, "prune_audit_log", inline_prune, raising=False)
    monkeypatch.setattr("app.services.audit_retention.prune_audit_log", service_prune)
    queue = SimpleNamespace(enqueue_job=AsyncMock())
    previous_override = app.dependency_overrides.get(get_redis)
    try:
        for role in (AdminRole.support, AdminRole.admin, AdminRole.super_admin):
            async with _appdb.SessionLocal() as session:
                (await session.get(AdminUser, operator_id)).role = role
                await session.commit()
            # The real UV sign-in needs the test's admitted store, not the stubs below.
            if previous_override is None:
                app.dependency_overrides.pop(get_redis, None)
            else:
                app.dependency_overrides[get_redis] = previous_override
            token = await _admin_login(client)
            for redis in (None, queue):
                app.dependency_overrides[get_redis] = lambda redis=redis: redis
                response = await client.request(
                    method,
                    path,
                    json={"days": 1},
                    headers={**_auth(token), "X-Operator-MFA": "true"},
                )
                assert response.status_code == 403
                if role == AdminRole.super_admin:
                    assert response.json()["detail"] == "operator_step_up_required"
                if method == "PUT":
                    forged = await client.request(
                        method,
                        path,
                        json={"days": 1, "mfa_verified": True, "step_up": True},
                        headers=_auth(token),
                    )
                    assert forged.status_code in (403, 422)
                async with _appdb.SessionLocal() as session:
                    assert await get_setting(session, AUDIT_RETENTION_KEY) == raw
                    assert await session.get(AuditLog, old_id) is not None
                setting_writer.assert_not_awaited()
                inline_prune.assert_not_awaited()
                service_prune.assert_not_awaited()
                queue.enqueue_job.assert_not_awaited()
        for headers in ({}, _auth(patient), _auth(token + "tampered")):
            assert (
                await client.request(method, path, json={"days": 1}, headers=headers)
            ).status_code == 401
    finally:
        if previous_override is None:
            app.dependency_overrides.pop(get_redis, None)
        else:
            app.dependency_overrides[get_redis] = previous_override


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_audit_retention_put_requires_verified_operator(client, monkeypatch):
    await _assert_retention_mutation_denied(
        client, monkeypatch, method="PUT", path="/admin/audit-retention"
    )


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_audit_retention_prune_requires_verified_operator(client, monkeypatch):
    await _assert_retention_mutation_denied(
        client, monkeypatch, method="POST", path="/admin/audit-retention/prune"
    )
