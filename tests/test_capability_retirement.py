"""The former capability-link formats have no route and carry no authority."""

from __future__ import annotations

import json
import uuid

import pytest
from sqlalchemy import func, select

from tests.capability_helpers import HandleStore, auth, link_token, open_handle, register
from tests.report_review_cases import (  # noqa: F401 — enforced_mode is a fixture
    enforced_mode,
    mint_report_link,
)

pytestmark = pytest.mark.security_foundation

FORMER_PATHS = (
    ("GET", "/shared/report/{token}"),
    ("GET", "/shared/report/{token}/meta"),
    ("GET", "/shared/{token}"),
    ("GET", "/shared/{token}/meta"),
    ("GET", "/shared/intake/{token}"),
    ("POST", "/shared/intake/{token}"),
    ("GET", "/invitations/lookup?token={token}"),
    ("POST", "/invitations/accept"),
    ("POST", "/auth/email/verify-link"),
    ("POST", "/inbound/confirm-sender"),
)


@pytest.mark.usefixtures("enforced_mode")  # The mint is reviewed
async def test_a_live_token_in_a_former_url_is_not_found_and_left_untouched(client):
    """No former URL answers or redirects (a redirect would copy the token into Location),
    and the link still opens through its fragment."""
    import app.db as db
    from app.deps import get_redis
    from app.main import app
    from app.models.audit import AuditLog

    owner, unit, me = await register(client, f"live-{uuid.uuid4().hex[:8]}@example.com")
    created = await mint_report_link(client, unit, me, {"password_protect": False}, auth(owner))
    assert created.status_code == 201, created.text
    live = link_token(created.json()["url"])
    async with db.SessionLocal() as session:
        audits = await session.scalar(select(func.count()).select_from(AuditLog))
    for method, template in FORMER_PATHS:
        path, sep, query = template.format(token=live).partition("?")
        for suffix in ("", "/", "//"):
            response = await client.request(
                method,
                path + suffix + sep + query,
                json={"token": live} if method == "POST" else None,
                headers=auth(owner),
                follow_redirects=False,
            )
            assert response.status_code == 404, (method, template, suffix)
            assert "location" not in response.headers
            assert live not in response.text
    async with db.SessionLocal() as session:
        assert await session.scalar(select(func.count()).select_from(AuditLog)) == audits
    handles = HandleStore()
    app.dependency_overrides[get_redis] = lambda: handles
    handle = await open_handle(client, "report", live)
    meta = await client.post(
        "/capabilities/report/meta", json={}, headers={"X-Capability-Handle": handle}
    )
    assert meta.status_code == 200, meta.text


async def test_an_offer_opens_and_a_json_token_is_refused_like_any_other(client):
    """The former compound invitation envelope is an ordinary unknown token."""
    from app.deps import get_redis
    from app.main import app

    handles = HandleStore()
    app.dependency_overrides[get_redis] = lambda: handles
    owner, unit, _ = await register(client, f"open-{uuid.uuid4().hex[:8]}@example.com")
    invited = await client.post(
        f"/units/{unit}/invitations",
        json={"email": f"invitee-{uuid.uuid4().hex[:8]}@example.com"},
        headers=auth(owner),
    )
    assert invited.status_code == 201, invited.text
    handle = await open_handle(client, "invite", invited.json()["token"])
    assert handle
    envelope = {
        "invite_token": invited.json()["token"],
        "proof_token": "p" * 43,
        "challenge_id": str(uuid.uuid4()),
    }
    for token in ("{not json", json.dumps(envelope), "{}"):
        response = await client.post(
            "/capabilities/open", json={"purpose": "invite", "token": token}
        )
        assert response.status_code == 404, response.text
        assert response.json() == {"detail": {"code": "capability_unavailable"}}


@pytest.mark.usefixtures("enforced_mode")  # The mint is reviewed
async def test_default_client_honours_denied_capability_admission(client, memory_auth_policy):
    """The functional doubles admit by default; denied, a capability route refuses before
    any lookup, handle allocation or work: the global gate (memory policy) for the open, and
    the handle store's fixed-window counters (``FunctionalHandleStore.deny``) for the content
    route's per-link gate."""
    from fastapi import HTTPException

    from tests.conftest import _functional_stores

    owner, unit, me = await register(client, f"deny-{uuid.uuid4().hex[:8]}@example.com")
    created = await mint_report_link(client, unit, me, {"password_protect": False}, auth(owner))
    assert created.status_code == 201, created.text
    token = link_token(created.json()["url"])
    store = _functional_stores["capability"]
    handle = await open_handle(client, "report", token)
    before = set(store.handle_keys())

    async def busy():
        raise HTTPException(503, {"code": "resource_busy"}, headers={"Retry-After": "1"})

    real_global = memory_auth_policy.admit_global
    memory_auth_policy.admit_global = busy
    try:
        refused = await client.post(
            "/capabilities/open", json={"purpose": "report", "token": token}
        )
        assert refused.status_code in (429, 503), refused.text
        assert set(store.handle_keys()) == before
    finally:
        memory_auth_policy.admit_global = real_global
    store.deny = True
    try:
        content = await client.post(
            "/capabilities/report/content", json={}, headers={"X-Capability-Handle": handle}
        )
        assert content.status_code in (429, 503), content.text
        assert "retry-after" in content.headers
    finally:
        store.deny = False
    content = await client.post(
        "/capabilities/report/content", json={}, headers={"X-Capability-Handle": handle}
    )
    assert content.status_code == 200, content.text
