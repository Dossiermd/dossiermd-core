"""Fresh purpose-bound operator step-up, online factor reset and the
super_admin-only directory, over the real routes, cookies and py_webauthn verifiers.

Receipts come only from ``tests.operator_cases.step_up_receipt`` (options -> real UV
assertion -> one-use receipt). No receipt row is ever seeded and no verifier is patched.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.models.admin_security import (
    AdminStepUpReceipt,
    AdminWebauthnChallenge,
    AdminWebauthnCredential,
)
from app.models.admin_user import AdminRole, AdminUser
from app.models.audit import AuditAction, AuditLog
from app.models.auth_session import AuthSession
from app.models.feature_flag import FeatureFlag
from app.models.user import User
from app.security.passwords import hash_password
from tests.edition import hosted_cases
from tests.operator_cases import (
    HOSTED,
    ConsoleBrowser,
    operator_bearer,
    operator_settings,
    step_up_headers,
    step_up_receipt,
)

PASSWORD = "supersecretpw123"  # noqa: S105 - fixture value
ROOT, OTHER, ADMIN, SUPPORT = (
    "root@example.com",
    "root2@example.com",
    "admin@example.com",
    "support@example.com",
)
_HASH: str | None = None


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _seed(email: str, role: AdminRole = AdminRole.super_admin) -> uuid.UUID:
    import app.db as appdb

    global _HASH
    _HASH = _HASH or hash_password(PASSWORD)
    async with appdb.SessionLocal() as session:
        admin = AdminUser(email=email, password_hash=_HASH, display_name="Ops", role=role)
        session.add(admin)
        await session.commit()
        return admin.id


async def _scalar(statement):
    import app.db as appdb

    async with appdb.SessionLocal() as session:
        return await session.scalar(statement)


async def _signed_in(client, email: str, role: AdminRole = AdminRole.super_admin):
    admin_id = await _seed(email, role)
    return admin_id, await operator_bearer(client, email=email, password=PASSWORD)


def _count(model, *where):
    statement = select(func.count()).select_from(model)
    for clause in where:
        statement = statement.where(clause)
    return statement


# --- directory and role minimums ------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("role", [AdminRole.support, AdminRole.admin])
async def test_operator_directory_requires_super_admin(client, role):
    _, token = await _signed_in(client, SUPPORT, role)
    assert (await client.get("/admin/auth/me", headers=_auth(token))).status_code == 200
    denied = await client.get("/admin/admins", headers=_auth(token))
    assert denied.status_code == 403
    assert "email" not in denied.text and "last_login_at" not in denied.text


@pytest.mark.asyncio
async def test_support_cannot_mint_privileged_receipts_and_admin_only_destructive(client):
    _, support = await _signed_in(client, SUPPORT, AdminRole.support)
    for purpose in ("operator_manage", "retention_change", "destructive"):
        with pytest.raises(AssertionError, match="operator_step_up_required"):
            await step_up_receipt(client, support, purpose, "instance")
    _, admin = await _signed_in(client, ADMIN, AdminRole.admin)
    with pytest.raises(AssertionError, match="operator_step_up_required"):
        await step_up_receipt(client, admin, "operator_manage", "instance")
    assert await step_up_receipt(client, admin, "destructive", uuid.uuid4())
    assert await _scalar(_count(AdminStepUpReceipt)) == 1


# --- receipts: purpose, target, one use, expiry, forged -------------------------------------


@pytest.mark.asyncio
async def test_retention_change_needs_its_own_fresh_receipt(client):
    """The CORS preflight never authorizes; only a matching unspent receipt does."""
    _, token = await _signed_in(client, ROOT)
    body = {"days": 400, "routine_days": 120, "exempt_security": False, "security_days": 800}
    before = await _scalar(_count(AuditLog, AuditLog.action == AuditAction.audit_retention_change))
    for extra in (
        {},
        {"X-Operator-Step-Up": "1"},
        {"X-Step-Up-Token": "patient-step-up-token"},
        {"X-Operator-Step-Up": "A" * 43},
    ):
        denied = await client.put(
            "/admin/audit-retention", json=body, headers={**_auth(token), **extra}
        )
        assert denied.status_code == 403
        assert denied.json()["detail"] == "operator_step_up_required"
    wrong = await step_up_headers(client, token, "audit_prune", "instance")
    assert (await client.put("/admin/audit-retention", json=body, headers=wrong)).status_code == 403
    after_refusals = await _scalar(
        _count(AuditLog, AuditLog.action == AuditAction.audit_retention_change)
    )
    assert after_refusals == before
    # The session survives every refusal.
    assert (await client.get("/admin/auth/me", headers=_auth(token))).status_code == 200
    headers = await step_up_headers(client, token, "retention_change", "instance")
    ok = await client.put("/admin/audit-retention", json=body, headers=headers)
    assert ok.status_code == 200, ok.text
    assert ok.json()["days"] == 400
    reused = await client.put("/admin/audit-retention", json=body, headers=headers)
    assert reused.status_code == 403
    assert (
        await _scalar(_count(AuditLog, AuditLog.action == AuditAction.audit_retention_change))
        == before + 1
    )


@pytest.mark.asyncio
async def test_hosted_retention_floors_are_enforced(client):
    from app.config import get_settings

    _, token = await _signed_in(client, ROOT)
    settings = get_settings()
    saved = settings.deployment_kind
    settings.deployment_kind = "hosted"
    try:
        headers = await step_up_headers(client, token, "retention_change", "instance")
        low = await client.put(
            "/admin/audit-retention",
            json={"days": 30, "exempt_security": False},
            headers=headers,
        )
        assert low.status_code == 422
        headers = await step_up_headers(client, token, "retention_change", "instance")
        keep = await client.put(
            "/admin/audit-retention",
            json={"days": 0, "routine_days": 90, "security_days": 730, "exempt_security": False},
            headers=headers,
        )
        assert keep.status_code == 200 and keep.json()["days"] == 0
    finally:
        settings.deployment_kind = saved


@pytest.mark.asyncio
async def test_receipt_target_is_exact_and_expires_after_300_seconds(client):
    _, token = await _signed_in(client, ROOT)
    import app.db as appdb

    async with appdb.SessionLocal() as session:
        flags = [FeatureFlag(key=f"stepup_flag_{n}", description="x") for n in range(2)]
        session.add_all(flags)
        await session.commit()
        first, second = flags[0].id, flags[1].id
    wrong = await step_up_headers(client, token, "destructive", second)
    assert (await client.delete(f"/admin/feature-flags/{first}", headers=wrong)).status_code == 403
    receipt = await _scalar(
        select(AdminStepUpReceipt).where(AdminStepUpReceipt.consumed_at.is_(None))
    )
    assert receipt.expires_at.replace(tzinfo=UTC) - receipt.verified_at.replace(
        tzinfo=UTC
    ) <= timedelta(seconds=300)
    # Expired: a receipt past its expiry (at most 300 s after verification) is refused.
    headers = await step_up_headers(client, token, "destructive", first)
    from sqlalchemy import update

    async with appdb.SessionLocal() as session:
        await session.execute(
            update(AdminStepUpReceipt)
            .where(AdminStepUpReceipt.consumed_at.is_(None))
            .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await session.commit()
    assert (
        await client.delete(f"/admin/feature-flags/{first}", headers=headers)
    ).status_code == 403
    headers = await step_up_headers(client, token, "destructive", first)
    assert (
        await client.delete(f"/admin/feature-flags/{first}", headers=headers)
    ).status_code == 204
    assert await _scalar(_count(FeatureFlag, FeatureFlag.id == first)) == 0


@pytest.mark.asyncio
async def test_another_operators_receipt_is_refused(client):
    _, mine = await _signed_in(client, ROOT)
    _, theirs = await _signed_in(client, OTHER)
    headers = await step_up_headers(client, theirs, "retention_change", "instance")
    stolen = {**_auth(mine), "X-Operator-Step-Up": headers["X-Operator-Step-Up"]}
    response = await client.put(
        "/admin/audit-retention", json={"days": 400, "exempt_security": False}, headers=stolen
    )
    assert response.status_code == 403


# --- every privileged consumer: refused without, allowed with --------------------------------


@pytest.mark.asyncio
async def test_console_operator_passwords_follow_the_password_policy(client):
    """Console-set operator passwords pass the same policy as the CLI
    and patients (not the email or name, not a common password, 12-256 characters), with the
    server's own sentence, and a refusal spends no receipt."""
    _, token = await _signed_in(client, ROOT)
    body = {
        "email": "pinecone-ops@example.com",
        "password": "pinecone pinecone",
        "display_name": "Pinecone Ops",
        "role": "support",
    }
    headers = await step_up_headers(client, token, "operator_manage", "instance")
    refused = await client.post("/admin/admins", json=body, headers=headers)
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"]["field"] == "password"
    assert refused.json()["detail"]["message"].startswith("Choose a less predictable password")
    too_long = await client.post(
        "/admin/admins", json={**body, "password": "x" * 257}, headers=headers
    )
    assert too_long.status_code == 422
    created = await client.post(
        "/admin/admins", json={**body, "password": "a fresh operator password"}, headers=headers
    )
    assert created.status_code == 201, created.text
    new_id = created.json()["id"]
    for password in ("pinecone 2026 pinecone", "x" * 257):
        patched = await client.patch(
            f"/admin/admins/{new_id}",
            json={"password": password},
            headers=await step_up_headers(client, token, "operator_manage", new_id),
        )
        assert patched.status_code == 422, (password, patched.text)


@pytest.mark.asyncio
async def test_operator_directory_mutations_need_fresh_manage_receipts(client):
    root_id, token = await _signed_in(client, ROOT)
    body = {
        "email": "new-ops@example.com",
        "password": "a fresh operator password",
        "display_name": "New",
        "role": "support",
    }
    assert (await client.post("/admin/admins", json=body, headers=_auth(token))).status_code == 403
    created = await client.post(
        "/admin/admins",
        json=body,
        headers=await step_up_headers(client, token, "operator_manage", "instance"),
    )
    assert created.status_code == 201, created.text
    new_id = created.json()["id"]
    assert "enrollment" not in created.text and "capability" not in created.text
    patch = {"display_name": "Renamed"}
    assert (
        await client.patch(f"/admin/admins/{new_id}", json=patch, headers=_auth(token))
    ).status_code == 403
    wrong_target = await step_up_headers(client, token, "operator_manage", root_id)
    assert (
        await client.patch(f"/admin/admins/{new_id}", json=patch, headers=wrong_target)
    ).status_code == 403
    renamed = await client.patch(
        f"/admin/admins/{new_id}",
        json=patch,
        headers=await step_up_headers(client, token, "operator_manage", new_id),
    )
    assert renamed.status_code == 200 and renamed.json()["display_name"] == "Renamed"
    assert (await client.delete(f"/admin/admins/{new_id}", headers=_auth(token))).status_code == 403
    deleted = await client.delete(
        f"/admin/admins/{new_id}",
        headers=await step_up_headers(client, token, "operator_manage", new_id),
    )
    assert deleted.status_code == 204


@pytest.mark.asyncio
async def test_role_change_revokes_the_target_sessions(client):
    _, root = await _signed_in(client, ROOT)
    target_id, target = await _signed_in(client, ADMIN, AdminRole.admin)
    assert (await client.get("/admin/auth/me", headers=_auth(target))).status_code == 200
    changed = await client.patch(
        f"/admin/admins/{target_id}",
        json={"role": "support"},
        headers=await step_up_headers(client, root, "operator_manage", target_id),
    )
    assert changed.status_code == 200
    assert (await client.get("/admin/auth/me", headers=_auth(target))).status_code == 401
    live = await _scalar(
        _count(
            AuthSession, AuthSession.admin_user_id == target_id, AuthSession.revoked_at.is_(None)
        )
    )
    assert live == 0


@pytest.mark.asyncio
async def test_last_active_super_admin_cannot_be_demoted_or_deleted(client):
    root_id, root = await _signed_in(client, ROOT)
    other_id, _ = await _signed_in(client, OTHER)
    deactivated = await client.patch(
        f"/admin/admins/{other_id}",
        json={"is_active": False},
        headers=await step_up_headers(client, root, "operator_manage", other_id),
    )
    assert deactivated.status_code == 200
    self_demote = await client.patch(
        f"/admin/admins/{root_id}",
        json={"role": "admin"},
        headers=await step_up_headers(client, root, "operator_manage", root_id),
    )
    assert self_demote.status_code == 400
    assert (
        await _scalar(
            _count(
                AdminUser, AdminUser.role == AdminRole.super_admin, AdminUser.is_active.is_(True)
            )
        )
        == 1
    )


@pytest.mark.asyncio
async def test_patient_destructive_consumers_need_fresh_receipts(client):
    """Patient activation, flag delete, erasure retry, referral reject and gift void."""
    from tests.integration.helpers import register

    _, token = await _signed_in(client, ROOT)
    await register(client, "stepup-patient@example.com")
    user_id = await _scalar(select(User.id).where(User.email == "stepup-patient@example.com"))
    deactivate = {"is_active": False}
    assert (
        await client.patch(f"/admin/users/{user_id}", json=deactivate, headers=_auth(token))
    ).status_code == 403
    assert await _scalar(select(User.is_active).where(User.id == user_id))
    done = await client.patch(
        f"/admin/users/{user_id}",
        json=deactivate,
        headers=await step_up_headers(client, token, "destructive", user_id),
    )
    assert done.status_code == 200 and done.json()["is_active"] is False
    # Non-existent targets still need a receipt first, so the refusal reveals nothing.
    consumers = [
        ("POST", f"/admin/erasure-requests/{uuid.uuid4()}/retry"),
        ("DELETE", f"/admin/feature-flags/{uuid.uuid4()}"),
    ]
    console = hosted_cases("console_cases")
    if console is not None:  # an extension's operator consumers
        consumers += console.destructive_step_up_consumers()
    for method, path in consumers:
        refused = await client.request(method, path, headers=_auth(token))
        assert refused.status_code == 403, path
        target = path.split("/")[3]
        allowed = await client.request(
            method, path, headers=await step_up_headers(client, token, "destructive", target)
        )
        assert allowed.status_code == 404, (path, allowed.text)


@pytest.mark.asyncio
async def test_patient_erasure_needs_its_own_patient_erase_receipt(client):
    """A ``destructive`` receipt minted to (de)activate a login is
    refused by erase, unspent; only a ``patient_erase`` receipt for that login erases it."""
    from tests.integration.helpers import register

    _, token = await _signed_in(client, ROOT)
    await register(client, "stepup-erase@example.com")
    patient_id = await _scalar(select(User.id).where(User.email == "stepup-erase@example.com"))
    body = {"reason": "Operator erasure on request"}
    refused = await client.post(f"/admin/users/{patient_id}/erase", json=body, headers=_auth(token))
    assert refused.status_code == 403
    deactivation = await step_up_headers(client, token, "destructive", patient_id)
    swapped = await client.post(f"/admin/users/{patient_id}/erase", json=body, headers=deactivation)
    assert swapped.status_code == 403, swapped.text
    assert await _scalar(select(User.id).where(User.id == patient_id)) is not None
    # The deactivation receipt was not spent by the refused erase: it still deactivates.
    done = await client.patch(
        f"/admin/users/{patient_id}", json={"is_active": False}, headers=deactivation
    )
    assert done.status_code == 200, done.text
    accepted = await client.post(
        f"/admin/users/{patient_id}/erase",
        json=body,
        headers=await step_up_headers(client, token, "patient_erase", patient_id),
    )
    assert accepted.status_code == 202, accepted.text


@pytest.mark.asyncio
async def test_patient_erase_receipt_needs_super_admin(client):
    _, token = await _signed_in(client, ADMIN, AdminRole.admin)
    with pytest.raises(AssertionError, match="operator_step_up_required"):
        await step_up_receipt(client, token, "patient_erase", uuid.uuid4())


@pytest.mark.asyncio
async def test_flag_and_integration_targeting_changes_need_a_fresh_receipt(client):
    """Create, PATCH (default_enabled / rules) and integration PUT
    switch a feature for everyone, like a delete, so they take the same step-up."""
    _, token = await _signed_in(client, ROOT)
    body = {"key": "stepup_new_flag", "default_enabled": True}
    assert (
        await client.post("/admin/feature-flags", json=body, headers=_auth(token))
    ).status_code == 403
    created = await client.post(
        "/admin/feature-flags",
        json=body,
        headers=await step_up_headers(client, token, "destructive", "instance"),
    )
    assert created.status_code == 201, created.text
    flag_id = created.json()["id"]
    for change in ({"default_enabled": False}, {"rules": {"deny": {"countries": ["GB"]}}}):
        path = f"/admin/feature-flags/{flag_id}"
        assert (await client.patch(path, json=change, headers=_auth(token))).status_code == 403
        allowed = await client.patch(
            path, json=change, headers=await step_up_headers(client, token, "destructive", flag_id)
        )
        assert allowed.status_code == 200, allowed.text
    flag = await _scalar(select(FeatureFlag).where(FeatureFlag.key == "stepup_new_flag"))
    assert flag.default_enabled is False and flag.rules["deny"]["countries"] == ["GB"]
    # A description-only edit changes nobody's access and needs no receipt.
    described = await client.patch(
        f"/admin/feature-flags/{flag_id}", json={"description": "x"}, headers=_auth(token)
    )
    assert described.status_code == 200, described.text
    put = {"default_enabled": True}
    assert (
        await client.put("/admin/integrations/polar", json=put, headers=_auth(token))
    ).status_code == 403
    listed = (await client.get("/admin/integrations", headers=_auth(token))).json()
    assert next(row for row in listed if row["key"] == "polar")["default_enabled"] is False
    enabled = await client.put(
        "/admin/integrations/polar",
        json=put,
        headers=await step_up_headers(client, token, "destructive", "instance"),
    )
    assert enabled.status_code == 200, enabled.text
    assert enabled.json()["default_enabled"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "body", "action"),
    [
        ("/admin/food-sources/usda/import", {}, AuditAction.admin_food_import),
        (
            "/admin/code-sources/snomed/import",
            {"ref": "https://example.com/sct2_Description.txt"},
            AuditAction.admin_code_import,
        ),
        (
            "/admin/supplement-sources/dsld/import",
            {"ref": "https://example.com/dsld.zip"},
            AuditAction.admin_supplement_import,
        ),
    ],
)
async def test_catalog_imports_need_a_fresh_receipt(client, path, body, action):
    """A bulk import replaces what every patient picks from, from an address the operator
    names, so it takes the same instance-wide step-up as switching a feature for everyone."""
    _, token = await _signed_in(client, ADMIN, AdminRole.admin)
    refused = await client.post(path, json=body, headers=_auth(token))
    assert refused.status_code == 403
    assert await _scalar(_count(AuditLog, AuditLog.action == action)) == 0
    accepted = await client.post(
        path, json=body, headers=await step_up_headers(client, token, "destructive", "instance")
    )
    assert accepted.status_code == 202, accepted.text
    assert await _scalar(_count(AuditLog, AuditLog.action == action)) == 1


@pytest.mark.asyncio
async def test_operator_prune_consumes_its_receipt_with_the_request(client):
    _, token = await _signed_in(client, ROOT)
    assert (
        await client.post("/admin/audit-retention/prune", headers=_auth(token))
    ).status_code == 403
    before = await _scalar(_count(AuditLog, AuditLog.action == AuditAction.audit_prune_request))
    headers = await step_up_headers(client, token, "audit_prune", "instance")
    pruned = await client.post("/admin/audit-retention/prune", headers=headers)
    assert pruned.status_code == 200, pruned.text
    assert pruned.json()["enqueued"] is False and pruned.json()["deleted"] >= 0
    assert (
        await _scalar(_count(AuditLog, AuditLog.action == AuditAction.audit_prune_request))
        == before + 1
    )
    assert (await client.post("/admin/audit-retention/prune", headers=headers)).status_code == 403


# --- online factor reset --------------------------------------------------------------------


@pytest.mark.asyncio
async def test_factor_reset_needs_another_fresh_super_admin(client):
    actor_id, actor = await _signed_in(client, ROOT)
    target_id, target = await _signed_in(client, OTHER)
    path = f"/admin/admins/{target_id}/factor-reset"
    # Self-reset is never possible, even with a real receipt for exactly that.
    own = await step_up_headers(client, target, "operator_factor_reset", target_id)
    assert (await client.post(path, headers=own)).status_code == 403
    assert (await client.get("/admin/auth/me", headers=_auth(target))).status_code == 200
    assert (await client.post(path, headers=_auth(actor))).status_code == 403
    assert (
        await _scalar(
            _count(AdminWebauthnCredential, AdminWebauthnCredential.admin_user_id == target_id)
        )
        == 1
    )
    wrong = await step_up_headers(client, actor, "operator_manage", target_id)
    assert (await client.post(path, headers=wrong)).status_code == 403
    headers = await step_up_headers(client, actor, "operator_factor_reset", target_id)
    assert (await client.post(path, headers=headers)).status_code == 204
    assert (await client.get("/admin/auth/me", headers=_auth(target))).status_code == 401
    assert (
        await _scalar(
            _count(AdminWebauthnCredential, AdminWebauthnCredential.admin_user_id == target_id)
        )
        == 0
    )
    assert (await client.get("/admin/auth/me", headers=_auth(actor))).status_code == 200
    with operator_settings():
        async with ConsoleBrowser(client, HOSTED[1]) as browser:
            await browser.begin_signin()
            step = await browser.post("/admin/auth/login", {"email": OTHER, "password": PASSWORD})
    assert step.json()["next"] == "enrollment"
    reasons = await _scalar(
        _count(
            AuditLog, AuditLog.reason == "online_factor_reset", AuditLog.actor_id == str(actor_id)
        )
    )
    assert reasons == 1


@pytest.mark.asyncio
async def test_session_revoked_during_the_step_up_prompt_gets_no_receipt(client):
    import app.db as appdb
    from app.services.admin_sessions import lock_operator, revoke_operator_sessions_locked

    admin_id, token = await _signed_in(client, ROOT)
    from httpx import AsyncClient

    from tests.operator_cases import _SIGNED_IN, browser_headers

    state = _SIGNED_IN[token]
    headers = {**browser_headers(state.origin, state.epoch), "Authorization": f"Bearer {token}"}
    with operator_settings():
        async with AsyncClient(
            transport=client._transport, base_url=state.origin, cookies=state.cookies
        ) as http:
            options = await http.post(
                "/admin/auth/step-up/options",
                json={"purpose": "retention_change", "target": "instance"},
                headers=headers,
            )
            assert options.status_code == 200
            body = options.json()
            async with appdb.SessionLocal() as session:
                admin = await lock_operator(session, admin_id)
                await revoke_operator_sessions_locked(
                    session, admin=admin, now=datetime.now(UTC), reason="test", bump_version=True
                )
                await session.commit()
            done = await http.post(
                "/admin/auth/step-up/complete",
                json={
                    "challenge_id": body["challenge_id"],
                    "credential": state.key.assertion(
                        body["options"], origin=state.origin, count=2
                    ),
                },
                headers=headers,
            )
    assert done.status_code in (400, 401)
    assert "receipt" not in done.text
    assert await _scalar(_count(AdminStepUpReceipt)) == 0
    assert (
        await _scalar(
            _count(
                AdminWebauthnChallenge,
                AdminWebauthnChallenge.purpose == "step_up",
                AdminWebauthnChallenge.consumed_at.is_not(None),
            )
        )
        == 0
    )


# --- closed per-operator budgets (route-policy regression nodes) -----------------------------


async def _with_store(store, call):
    from app.deps import get_redis
    from app.main import app

    previous = app.dependency_overrides.get(get_redis)
    app.dependency_overrides[get_redis] = lambda: store
    try:
        return await call()
    finally:
        if previous is None:
            app.dependency_overrides.pop(get_redis, None)
        else:
            app.dependency_overrides[get_redis] = previous


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_step_up_budget_denies_before_ceremony(client, monkeypatch):
    """An exhausted or missing store refuses step-up before any binding/ceremony work."""
    from httpx import AsyncClient

    import app.api.admin_auth as admin_auth_api
    from app.services import admin_factors
    from tests.operator_cases import _SIGNED_IN, browser_headers
    from tests.test_cost_admission import ScriptClient

    _, token = await _signed_in(client, ROOT)

    async def forbidden(*args, **kwargs):
        raise AssertionError("ceremony work preceded admission")

    state = _SIGNED_IN[token]
    headers = {**browser_headers(state.origin, state.epoch), "Authorization": f"Bearer {token}"}
    for name in ("begin_operator_step_up", "verify_operator_factor", "complete_operator_step_up"):
        monkeypatch.setattr(admin_factors, name, forbidden)
    monkeypatch.setattr(admin_auth_api, "_binding", forbidden)
    calls = (
        ("/admin/auth/step-up/options", {"purpose": "destructive", "target": "instance"}),
        ("/admin/auth/step-up/complete", {"challenge_id": str(uuid.uuid4()), "credential": {}}),
    )
    with operator_settings():
        async with AsyncClient(
            transport=client._transport, base_url=state.origin, cookies=state.cookies
        ) as http:
            for path, body in calls:
                for store, status, retry in ((ScriptClient(result=0), 429, "60"), (None, 503, "5")):

                    async def post(path=path, body=body):
                        return await http.post(path, json=body, headers=headers)

                    reply = await _with_store(store, post)
                    assert reply.status_code == status and reply.headers["Retry-After"] == retry


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_factor_reset_budget_denies_before_effects(client):
    from tests.test_cost_admission import ScriptClient

    _, actor = await _signed_in(client, ROOT)
    target_id, _ = await _signed_in(client, OTHER)
    headers = await step_up_headers(client, actor, "operator_factor_reset", target_id)
    path = f"/admin/admins/{target_id}/factor-reset"

    async def reset():
        return await client.post(path, headers=headers)

    for store, status in ((ScriptClient(result=0), 429), (None, 503)):
        assert (await _with_store(store, reset)).status_code == status
    # Nothing happened: the receipt is still unspent and the passkey is still there.
    credentials = _count(
        AdminWebauthnCredential, AdminWebauthnCredential.admin_user_id == target_id
    )
    assert await _scalar(credentials) == 1
    assert (await reset()).status_code == 204
