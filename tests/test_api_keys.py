"""Personal access token control plane: mint/list/revoke,
scope umbrellas, the viewer-role/read-only downscope, the mint cap, and
revoke-all wired into password change/reset/recovery, both email-change paths,
account closure and explicit bulk revoke. Sign out everywhere keeps PATs.
"""

from __future__ import annotations

import pytest

from app.config import get_settings
from tests.account_acceptance import valid_acceptance
from tests.invitation_helpers import complete_invite_signup

PASSWORD = "correct horse battery staple"


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, email: str) -> str:
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": PASSWORD,
            "display_name": email.split("@")[0],
            "family_name": f"{email.split('@')[0]} unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["access_token"]


async def _ctx(client, email: str):
    token = await _register(client, email)
    me = (await client.get("/me", headers=_auth(token))).json()
    unit_id = me["units"][0]["id"]
    return token, unit_id


async def _add_co_member(client, owner_token, unit_id, email, role, *, mail) -> str:
    inv = await client.post(
        f"/units/{unit_id}/invitations",
        json={"email": email, "role": role},
        headers=_auth(owner_token),
    )
    assert inv.status_code == 201, inv.text
    resp = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-accept",
        body={
            "acceptance": valid_acceptance(),
            "token": inv.json()["token"],
            "password": PASSWORD,
            "display_name": email.split("@")[0],
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["access_token"]


@pytest.mark.asyncio
async def test_mint_list_revoke_round_trip(client):
    token, unit_id = await _ctx(client, "owner1@example.com")

    created = await client.post(
        "/me/api-tokens",
        json={"name": "My integration", "scopes": ["read"], "current_password": PASSWORD},
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["token"].startswith("dmk_")
    assert body["family_id"] == unit_id
    assert body["last_four"] == body["token"][-4:]
    assert set(body["scopes"]) == {
        "profile:read",
        "measurements:read",
        "records:read",
        "documents:read",
        "labs:read",
        "supplements:read",
        "events:read",
    }
    key_id = body["id"]

    # List never re-exposes the raw token.
    listed = await client.get("/me/api-tokens", headers=_auth(token))
    assert listed.status_code == 200
    assert listed.json()[0]["token"] is None
    assert listed.json()[0]["id"] == key_id

    # The token works against the data plane.
    who = await client.get("/api/v1/whoami", headers=_auth(body["token"]))
    assert who.status_code == 200, who.text
    assert who.json()["family_id"] == unit_id

    # Revoke kills it immediately.
    revoked = await client.delete(f"/me/api-tokens/{key_id}", headers=_auth(token))
    assert revoked.status_code == 204
    dead = await client.get("/api/v1/whoami", headers=_auth(body["token"]))
    assert dead.status_code == 401


@pytest.mark.asyncio
async def test_write_umbrella_includes_read(client):
    token, _ = await _ctx(client, "owner2@example.com")
    created = await client.post(
        "/me/api-tokens",
        json={"name": "writer", "scopes": ["write"], "current_password": PASSWORD},
        headers=_auth(token),
    )
    scopes = set(created.json()["scopes"])
    assert "measurements:write" in scopes
    assert "measurements:read" in scopes  # write implies read


@pytest.mark.asyncio
async def test_read_only_toggle_forces_read_scopes(client):
    token, _ = await _ctx(client, "owner3@example.com")
    created = await client.post(
        "/me/api-tokens",
        json={"name": "ro", "scopes": ["write"], "read_only": True, "current_password": PASSWORD},
        headers=_auth(token),
    )
    scopes = created.json()["scopes"]
    assert all(s.endswith(":read") for s in scopes)
    assert created.json()["read_only"] is True


@pytest.mark.asyncio
async def test_unknown_scope_string_is_silently_dropped(client):
    token, _ = await _ctx(client, "owner_unknown_scope@example.com")
    created = await client.post(
        "/me/api-tokens",
        # typo'd
        json={"name": "typo", "scopes": ["mesurements:read"], "current_password": PASSWORD},
        headers=_auth(token),
    )
    assert created.status_code == 201
    assert created.json()["scopes"] == []


@pytest.mark.asyncio
async def test_viewer_role_can_only_ever_mint_read_scopes(client, *, mail):
    owner_token, unit_id = await _ctx(client, "owner4@example.com")
    viewer_token = await _add_co_member(
        client, owner_token, unit_id, "viewer4@example.com", "viewer", mail=mail
    )
    created = await client.post(
        "/me/api-tokens",
        json={"name": "viewer key", "scopes": ["write"], "current_password": PASSWORD},
        headers=_auth(viewer_token),
    )
    assert created.status_code == 201
    body = created.json()
    assert body["read_only"] is True
    assert all(s.endswith(":read") for s in body["scopes"])


@pytest.mark.asyncio
async def test_role_downgrade_after_mint_downscopes_at_call_time(client, *, mail):
    """A token minted while the owner could write is re-checked on EVERY call
    — demoting the member to viewer must immediately
    strip write access, not just at the next mint."""
    owner_token, unit_id = await _ctx(client, "owner5@example.com")
    member_token = await _add_co_member(
        client, owner_token, unit_id, "member5@example.com", "member", mail=mail
    )
    created = await client.post(
        "/me/api-tokens",
        json={"name": "member key", "scopes": ["write"], "current_password": PASSWORD},
        headers=_auth(member_token),
    )
    raw = created.json()["token"]
    assert "measurements:write" in created.json()["scopes"]

    # Find the member's own membership and demote to viewer.
    memberships = (
        await client.get(f"/families/{unit_id}/memberships", headers=_auth(owner_token))
    ).json()
    target = next(m for m in memberships if m["email"] == "member5@example.com")
    demote = await client.patch(
        f"/families/{unit_id}/memberships/{target['user_id']}",
        json={"role": "viewer"},
        headers=_auth(owner_token),
    )
    assert demote.status_code == 200, demote.text

    who = await client.get("/api/v1/whoami", headers=_auth(raw))
    assert who.status_code == 200
    assert who.json()["scopes"] == sorted(s for s in who.json()["scopes"] if s.endswith(":read"))


@pytest.mark.asyncio
async def test_mint_cap_returns_409(client, memory_auth_policy):
    token, _ = await _ctx(client, "capped@example.com")
    settings = get_settings()
    for i in range(settings.api_token_max_per_user):
        r = await client.post(
            "/me/api-tokens",
            json={"name": f"key{i}", "current_password": PASSWORD},
            headers=_auth(token),
        )
        assert r.status_code == 201, r.text
        # Inventory is independent of pat_mint's 10/session/minute admission.
        memory_auth_policy.advance(60)
    over = await client.post(
        "/me/api-tokens",
        json={"name": "one too many", "current_password": PASSWORD},
        headers=_auth(token),
    )
    assert over.status_code == 409
    assert len((await client.get("/me/api-tokens", headers=_auth(token))).json()) == (
        settings.api_token_max_per_user
    )


@pytest.mark.asyncio
async def test_mint_burst_past_ten_per_session_returns_429(client, memory_auth_policy):
    token, _ = await _ctx(client, "mint-burst@example.com")
    for i in range(10):
        created = await client.post(
            "/me/api-tokens",
            json={"name": f"burst{i}", "current_password": PASSWORD},
            headers=_auth(token),
        )
        assert created.status_code == 201, created.text
    refused = await client.post(
        "/me/api-tokens",
        json={"name": "too soon", "current_password": PASSWORD},
        headers=_auth(token),
    )
    assert refused.status_code == 429, refused.text
    assert refused.headers["retry-after"] == "60"
    assert len((await client.get("/me/api-tokens", headers=_auth(token))).json()) == 10
    memory_auth_policy.advance(60)
    reopened = await client.post(
        "/me/api-tokens",
        json={"name": "after wait", "current_password": PASSWORD},
        headers=_auth(token),
    )
    assert reopened.status_code == 201, reopened.text


@pytest.mark.asyncio
async def test_password_change_revokes_all_tokens(client):
    token, _ = await _ctx(client, "pwchange@example.com")
    created = await client.post(
        "/me/api-tokens", json={"name": "k", "current_password": PASSWORD}, headers=_auth(token)
    )
    raw = created.json()["token"]
    assert (await client.get("/api/v1/whoami", headers=_auth(raw))).status_code == 200

    changed = await client.post(
        "/auth/change-password",
        json={
            "current_password": "correct horse battery staple",
            "new_password": "a whole new passphrase here",
        },
        headers=_auth(token),
    )
    assert changed.status_code == 200, changed.text
    assert "access_token" in changed.json()
    assert (await client.get("/api/v1/whoami", headers=_auth(raw))).status_code == 401


@pytest.mark.asyncio
async def test_close_account_revokes_all_tokens(client):
    token, _ = await _ctx(client, "closer@example.com")
    created = await client.post(
        "/me/api-tokens", json={"name": "k", "current_password": PASSWORD}, headers=_auth(token)
    )
    raw = created.json()["token"]

    closed = await client.post(
        "/auth/close-account",
        json={
            "confirm": True,
            "shared_data": "keep",
            "password": "correct horse battery staple",
        },
        headers=_auth(token),
    )
    assert closed.status_code == 202, closed.text
    assert (await client.get("/api/v1/whoami", headers=_auth(raw))).status_code == 401


@pytest.mark.asyncio
async def test_usage_endpoint_returns_empty_series_with_no_traffic(client):
    token, _ = await _ctx(client, "usage@example.com")
    created = await client.post(
        "/me/api-tokens", json={"name": "k", "current_password": PASSWORD}, headers=_auth(token)
    )
    key_id = created.json()["id"]
    usage = await client.get(f"/me/api-tokens/{key_id}/usage", headers=_auth(token))
    assert usage.status_code == 200
    assert usage.json()["key_id"] == key_id
    assert usage.json()["points"] == []


@pytest.mark.asyncio
async def test_cannot_revoke_or_view_usage_of_someone_elses_token(client):
    token_a, _ = await _ctx(client, "usera@example.com")
    token_b, _ = await _ctx(client, "userb@example.com")
    created = await client.post(
        "/me/api-tokens",
        json={"name": "a's key", "current_password": PASSWORD},
        headers=_auth(token_a),
    )
    key_id = created.json()["id"]

    assert (
        await client.delete(f"/me/api-tokens/{key_id}", headers=_auth(token_b))
    ).status_code == 404
    assert (
        await client.get(f"/me/api-tokens/{key_id}/usage", headers=_auth(token_b))
    ).status_code == 404


@pytest.mark.asyncio
async def test_mint_defaults_to_the_callers_only_family(client):
    token, unit_id = await _ctx(client, "defaultfam@example.com")
    created = await client.post(
        "/me/api-tokens",
        json={"name": "default", "current_password": PASSWORD},
        headers=_auth(token),
    )
    assert created.json()["family_id"] == unit_id


@pytest.mark.asyncio
async def test_mint_rejects_a_family_the_caller_is_not_in(client):
    token, _ = await _ctx(client, "notmine@example.com")
    _, other_family_id = await _ctx(client, "other-family@example.com")
    created = await client.post(
        "/me/api-tokens",
        json={"name": "sneaky", "family_id": other_family_id, "current_password": PASSWORD},
        headers=_auth(token),
    )
    assert created.status_code == 404
    assert created.json()["detail"] == "feature not available"
    assert (await client.get("/me/api-tokens", headers=_auth(token))).json() == []
    assert (await client.get("/me", headers=_auth(token))).status_code == 200


@pytest.mark.asyncio
async def test_token_name_is_product_data_never_audit_context(client):
    import uuid

    from sqlalchemy import select

    from app import db
    from app.models.audit import AuditLog

    token, family = await _ctx(client, "token-audit@example.com")
    created = await client.post(
        "/me/api-tokens",
        headers=_auth(token),
        json={"name": "CLINICAL_TOKEN_SENTINEL", "scopes": ["read"], "current_password": PASSWORD},
    )
    assert created.status_code == 201
    assert created.json()["name"] == "CLINICAL_TOKEN_SENTINEL"
    key = created.json()["id"]
    assert (await client.delete("/me/api-tokens/" + key, headers=_auth(token))).status_code == 204
    async with db.SessionLocal() as session:
        rows = (
            (await session.execute(select(AuditLog).where(AuditLog.resource == key)))
            .scalars()
            .all()
        )
        assert len(rows) == 2
        assert all(
            row.family_id == uuid.UUID(family) and row.reason == "Action recorded." for row in rows
        )
