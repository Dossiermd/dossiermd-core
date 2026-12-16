"""Admin console realm (admin_users) + feature flags.

Covers the separate-credential-store guarantees (realm isolation), admin role
gating, the pure flag-evaluation logic, and the patient-facing resolve + gate.
"""

from __future__ import annotations

import uuid

import pytest

from app.models.admin_user import AdminRole, AdminUser
from app.models.feature_flag import FeatureFlag
from app.security.passwords import hash_password
from app.services.feature_flags import evaluate_flag
from tests.account_acceptance import valid_acceptance
from tests.operator_cases import (
    HOSTED,
    ConsoleBrowser,
    operator_bearer,
    operator_settings,
    step_up_headers,
)


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# nosemgrep: python.lang.security.audit.hardcoded-password-default-argument.hardcoded-password-default-argument -- test fixture password, not shipped.
async def _seed_admin(
    email: str = "ops@example.com",
    password: str = "supersecretpw123",
    role: AdminRole = AdminRole.super_admin,
) -> uuid.UUID:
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


# nosemgrep: python.lang.security.audit.hardcoded-password-default-argument.hardcoded-password-default-argument -- test fixture password, not shipped.
async def _admin_login(client, email="ops@example.com", password="supersecretpw123") -> str:
    # Password + CLI-capability passkey enrollment + UV sign-in, all real.
    return await operator_bearer(client, email=email, password=password)


async def _register(client, email: str) -> dict:
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": "Records",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


# --- pure flag evaluation (no DB) ------------------------------------------------


def _flag(**kw) -> FeatureFlag:
    return FeatureFlag(
        key=kw.get("key", "x"),
        description="",
        default_enabled=kw.get("default_enabled", False),
        rules=kw.get("rules", {}),
    )


def test_evaluate_default_only():
    on = _flag(default_enabled=True)
    off = _flag(default_enabled=False)
    assert evaluate_flag(on, user_id=None, family_ids=[], country=None) is True
    assert evaluate_flag(off, user_id=None, family_ids=[], country=None) is False


def test_evaluate_allowlist_restricts():
    uid = uuid.uuid4()
    f = _flag(default_enabled=True, rules={"allow": {"users": [str(uid)]}})
    # An allow side restricts to matching subjects, even if default_enabled is True.
    assert evaluate_flag(f, user_id=uid, family_ids=[], country=None) is True
    assert evaluate_flag(f, user_id=uuid.uuid4(), family_ids=[], country=None) is False


def test_evaluate_country_allow():
    f = _flag(default_enabled=False, rules={"allow": {"countries": ["DE", "FR"]}})
    assert evaluate_flag(f, user_id=None, family_ids=[], country="de") is True
    assert evaluate_flag(f, user_id=None, family_ids=[], country="US") is False


def test_evaluate_family_allow():
    fam = uuid.uuid4()
    f = _flag(default_enabled=False, rules={"allow": {"families": [str(fam)]}})
    assert evaluate_flag(f, user_id=None, family_ids=[fam], country=None) is True
    assert evaluate_flag(f, user_id=None, family_ids=[uuid.uuid4()], country=None) is False


def test_evaluate_deny_wins():
    uid = uuid.uuid4()
    f = _flag(
        default_enabled=True,
        rules={"allow": {"users": [str(uid)]}, "deny": {"users": [str(uid)]}},
    )
    assert evaluate_flag(f, user_id=uid, family_ids=[], country=None) is False


# --- realm isolation -------------------------------------------------------------


@pytest.mark.asyncio
async def test_admin_login_and_me(client):
    await _seed_admin()
    token = await _admin_login(client)
    me = await client.get("/admin/auth/me", headers=_auth(token))
    assert me.status_code == 200, me.text
    assert me.json()["role"] == "super_admin"


@pytest.mark.asyncio
async def test_patient_token_rejected_on_admin_endpoint(client):
    await _seed_admin()
    patient = (await _register(client, "alice@example.com"))["access_token"]
    resp = await client.get("/admin/feature-flags", headers=_auth(patient))
    assert resp.status_code == 401  # wrong realm


@pytest.mark.asyncio
async def test_admin_token_rejected_on_patient_endpoint(client):
    await _seed_admin()
    admin = await _admin_login(client)
    resp = await client.get("/me", headers=_auth(admin))
    assert resp.status_code == 401  # admin realm can't reach patient endpoints


@pytest.mark.asyncio
async def test_admin_login_bad_password(client):
    await _seed_admin()
    with operator_settings():
        async with ConsoleBrowser(client, HOSTED[1]) as browser:
            await browser.begin_signin()
            resp = await browser.post(
                "/admin/auth/login", {"email": "ops@example.com", "password": "wrong-password-x"}
            )
    assert resp.status_code == 401
    assert "access_token" not in resp.text and not resp.headers.get_list("set-cookie")


@pytest.mark.asyncio
async def test_password_only_admin_login_never_issues_a_token(client):
    """No native, prepare or password-only operator issuer exists any more."""
    await _seed_admin()
    body = {"email": "ops@example.com", "password": "supersecretpw123"}
    native = await client.post("/admin/auth/login", json=body)  # prepare, native
    assert native.status_code == 400
    assert native.json()["detail"]["code"] == "browser_transport_required"
    with operator_settings():
        native = await client.post("/admin/auth/login", json=body)  # enforce, native
        assert native.status_code == 400
        async with ConsoleBrowser(client, HOSTED[1]) as browser:
            await browser.begin_signin()
            step = await browser.post("/admin/auth/login", body)
    assert step.status_code == 200
    assert step.json()["next"] == "enrollment"
    assert "access_token" not in step.json() and "refresh_token" not in step.json()
    assert not step.headers.get_list("set-cookie")


# --- feature flags: admin CRUD + patient resolve + gating ------------------------


@pytest.mark.asyncio
async def test_known_flags_seeded_on_list(client):
    await _seed_admin()
    admin = await _admin_login(client)
    flags = await client.get("/admin/feature-flags", headers=_auth(admin))
    assert flags.status_code == 200, flags.text
    keys = {f["key"] for f in flags.json()}
    assert {"exercise", "nutrition", "supplements"} <= keys


@pytest.mark.asyncio
async def test_patient_resolve_and_disable(client):
    await _seed_admin()
    admin = await _admin_login(client)
    patient = (await _register(client, "bob@example.com"))["access_token"]

    # Create a flag that's globally off.
    created = await client.post(
        "/admin/feature-flags",
        headers={
            **_auth(admin),
            **(await step_up_headers(client, admin, "destructive", "instance")),
        },
        json={"key": "beta_thing", "description": "x", "default_enabled": False},
    )
    assert created.status_code == 201, created.text

    flags = (await client.get("/feature-flags", headers=_auth(patient))).json()
    assert "beta_thing" not in flags  # Editable ad-hoc rows do not create runtime keys.


@pytest.mark.asyncio
async def test_update_feature_flag_full_rules(client):
    """Reproduce the admin console's flag SAVE: PATCH with the full rules object
    (allow/deny × users/families/countries) — the shape the FeatureFlags page sends."""
    await _seed_admin()
    admin = await _admin_login(client)

    created = await client.post(
        "/admin/feature-flags",
        headers={
            **_auth(admin),
            **(await step_up_headers(client, admin, "destructive", "instance")),
        },
        json={"key": "upd_thing", "description": "x", "default_enabled": False},
    )
    assert created.status_code == 201, created.text
    fid = created.json()["id"]

    resp = await client.patch(
        f"/admin/feature-flags/{fid}",
        headers={**_auth(admin), **(await step_up_headers(client, admin, "destructive", fid))},
        json={
            "description": "updated",
            "default_enabled": True,
            "rules": {
                "allow": {
                    "users": [str(uuid.uuid4())],
                    "families": [str(uuid.uuid4())],
                    "countries": ["fr"],
                },
                "deny": {"users": [], "families": [], "countries": []},
            },
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["default_enabled"] is True
    assert body["rules"]["allow"]["countries"] == ["FR"]  # validator upper-cases


@pytest.mark.asyncio
async def test_country_targeting_via_declared_country(client):
    await _seed_admin()
    admin = await _admin_login(client)
    patient = (await _register(client, "carol@example.com"))["access_token"]

    created = await client.post(
        "/admin/feature-flags",
        headers={
            **_auth(admin),
            **(await step_up_headers(client, admin, "destructive", "instance")),
        },
        json={
            "key": "voice",
            "default_enabled": False,
            "rules": {"allow": {"countries": ["DE"]}},
        },
    )
    assert created.status_code == 201, created.text

    # No country yet → off.
    flags = (await client.get("/feature-flags", headers=_auth(patient))).json()
    assert flags["voice"] is False

    # Declare DE → on.
    patched = await client.patch("/me", headers=_auth(patient), json={"country": "de"})
    assert patched.status_code == 200, patched.text
    assert patched.json()["country"] == "DE"
    flags = (await client.get("/feature-flags", headers=_auth(patient))).json()
    assert flags["voice"] is True


@pytest.mark.asyncio
async def test_support_role_cannot_mutate_flags(client):
    await _seed_admin(role=AdminRole.support)
    admin = await _admin_login(client)
    # Reads OK.
    assert (await client.get("/admin/feature-flags", headers=_auth(admin))).status_code == 200
    # Writes forbidden.
    resp = await client.post(
        "/admin/feature-flags",
        headers=_auth(admin),
        json={"key": "nope", "default_enabled": True},
    )
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_only_super_admin_manages_admins(client):
    await _seed_admin(email="boss@example.com", role=AdminRole.super_admin)
    await _seed_admin(email="mid@example.com", role=AdminRole.admin)
    mid = await _admin_login(client, email="mid@example.com")
    # The directory is super_admin-only; a plain admin can neither list nor
    # create operators.
    assert (await client.get("/admin/admins", headers=_auth(mid))).status_code == 403
    resp = await client.post(
        "/admin/admins",
        headers=_auth(mid),
        json={
            "email": "new@example.com",
            "password": "anotherlongpw123",
            "display_name": "New",
            "role": "admin",
        },
    )
    assert resp.status_code == 403
