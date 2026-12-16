"""Critical paths: operations & the operator console.

One happy path per feature (deep edge cases live in the per-feature test_*.py):

  1. Admin auth (operator realm)  — seed AdminUser → /admin/auth/login → /admin/auth/me
  2. Admin surface               — instance stats + patient directory + feature-flag list
  3. Feature flags               — operator creates a flag → it resolves for a patient
  4. Audit log                   — a patient's action lands in /families/{id}/audit
  5. Observability               — /admin/observability returns the live-metrics shape
  6. Billing                     — the core has none: every billing route 404s
  7. Demo session                — the availability gate: disabled/unseeded → 404 (the seeded
                                    read-only path is covered by the demo's own suite)

The operator realm (admin_users) is a SEPARATE credential store from patient User; these
tests seed an AdminUser directly (the test_admin_realm pattern).
"""

from __future__ import annotations

import uuid

import pytest

from app.models.admin_user import AdminRole, AdminUser
from app.security.passwords import hash_password
from tests.integration.helpers import auth, register

ADMIN_EMAIL = "ops@example.com"
ADMIN_PASSWORD = "supersecretpw123"  # noqa: S105 — test fixture, not shipped


async def seed_admin(
    email: str = ADMIN_EMAIL,
    password: str = ADMIN_PASSWORD,
    role: AdminRole = AdminRole.super_admin,
) -> uuid.UUID:
    """Insert an operator directly into the admin realm (the test_admin_realm pattern).

    Called after the ``client`` fixture is active so ``app.db.SessionLocal`` is bound to the
    in-memory test DB.
    """
    import app.db as _appdb

    async with _appdb.SessionLocal() as session:
        admin = AdminUser(
            email=email,
            password_hash=hash_password(password),
            display_name=email.split("@")[0],
            role=role,
        )
        session.add(admin)
        await session.commit()
        return admin.id


async def admin_login(client, email: str = ADMIN_EMAIL, password: str = ADMIN_PASSWORD) -> str:
    # Password + CLI-capability passkey enrollment + UV sign-in, all real.
    from tests.operator_cases import operator_bearer

    return await operator_bearer(client, email=email, password=password)


# 1. Admin auth (operator realm) -----------------------------------------------------


@pytest.mark.asyncio
async def test_admin_auth_login_and_me(client):
    """admin_auth.py: an operator authenticates against the admin realm and reads /me."""
    await seed_admin()
    token = await admin_login(client)
    me = await client.get("/admin/auth/me", headers=auth(token))
    assert me.status_code == 200, me.text
    assert me.json()["role"] == "super_admin"
    assert me.json()["email"] == ADMIN_EMAIL


# 2. Admin surface -------------------------------------------------------------------


@pytest.mark.asyncio
async def test_admin_surface_stats_users_and_flags(client):
    """admin.py: the operator console reads instance stats, the patient directory, and flags."""
    await register(client, "admin-surface@example.com")
    await seed_admin()
    token = await admin_login(client)

    stats = await client.get("/admin/stats", headers=auth(token))
    assert stats.status_code == 200, stats.text
    assert stats.json()["users"] >= 1 and stats.json()["admins"] >= 1

    users = await client.get("/admin/users", headers=auth(token))
    assert users.status_code == 200
    assert "admin-surface@example.com" in {u["email"] for u in users.json()}

    flags = await client.get("/admin/feature-flags", headers=auth(token))
    assert flags.status_code == 200
    # KNOWN_FLAGS is ensured to exist on list.
    assert {"exercise", "nutrition", "supplements"} <= {f["key"] for f in flags.json()}


# 3. Feature flags -------------------------------------------------------------------


@pytest.mark.asyncio
async def test_feature_flag_created_resolves_for_patient(client):
    """feature_flags: an operator creates a globally-off flag → it resolves False for a patient
    (a feature is enabled until an operator creates a row that gates it). The patient map holds
    only registered keys, resolved for one selected family (target flags)."""
    patient = await register(client, "flag-patient@example.com")
    await seed_admin()
    admin = await admin_login(client)
    url = f"/feature-flags?family_id={patient.family_id}"
    assert (await client.get(url, headers=patient.h)).json()["nutrition"] is True

    from tests.operator_cases import step_up_headers

    created = await client.post(
        "/admin/feature-flags",
        headers={
            **auth(admin),
            **(await step_up_headers(client, admin, "destructive", "instance")),
        },
        json={"key": "nutrition", "description": "x", "default_enabled": False},
    )
    assert created.status_code == 201, created.text

    flags = await client.get(url, headers=patient.h)
    assert flags.status_code == 200
    assert flags.json()["nutrition"] is False


# 4. Audit log -----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_audit_log_records_patient_action(client):
    """audit.py: an auditable action (create a record) is recorded, incl. the crypto boundary."""
    ctx = await register(client)
    rec = await client.post(
        f"/families/{ctx.family_id}/records",
        json={"member_id": ctx.self_member_id, "record_type": "condition", "title": "Asthma"},
        headers=ctx.h,
    )
    assert rec.status_code in (200, 201), rec.text

    log = await client.get(f"/families/{ctx.family_id}/audit", headers=ctx.h)
    assert log.status_code == 200, log.text
    actions = {e["action"] for e in log.json()}
    assert {"unit_create", "record_create"} <= actions
    assert "key_unwrap" in actions  # the crypto-boundary open is audited


# 5. Observability -------------------------------------------------------------------


@pytest.mark.asyncio
async def test_observability_live_snapshot_shape(client):
    """observability.py: the admin live snapshot exposes HTTP/jobs/DB + the Redis/queue block
    (Redis is None in tests → unreachable, depth 0)."""
    await seed_admin()
    admin = await admin_login(client)
    r = await client.get("/admin/observability", headers=auth(admin))
    assert r.status_code == 200, r.text
    body = r.json()
    assert {"http", "jobs", "db", "redis"} <= body.keys()
    assert body["redis"]["reachable"] is False
    assert body["redis"]["queue_depth"] == 0


# 6. Billing -------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_billing_disabled_is_inert(client):
    """The core has no billing routes: every billing path 404s and usage advertises billing
    off with no plan."""
    ctx = await register(client)
    assert (
        await client.get(f"/families/{ctx.family_id}/billing", headers=ctx.h)
    ).status_code == 404
    assert (
        await client.post(f"/families/{ctx.family_id}/billing/checkout", json={}, headers=ctx.h)
    ).status_code == 404
    assert (
        await client.post(f"/families/{ctx.family_id}/billing/portal", headers=ctx.h)
    ).status_code == 404

    usage = (await client.get(f"/families/{ctx.family_id}/usage", headers=ctx.h)).json()
    assert usage["billing_enabled"] is False
    assert usage["plan"] is None


# 7. Demo session --------------------------------------------------------------------


@pytest.mark.asyncio
async def test_demo_session_availability_gate(client):
    """The availability gate, disabled (the default and the only state of the core):
    /instance-info is exactly {"demo_enabled": False} and /auth/demo-session 404s. The enabled
    but unseeded case and the seeded read-only mint are covered by the demo's own suites."""
    info = await client.get("/instance-info")
    assert info.status_code == 200
    assert info.json() == {"demo_enabled": False}
    assert info.headers["cache-control"] == "no-store"
    assert (await client.post("/auth/demo-session")).status_code == 404
