"""Authority remains compatible with bundle session and audit boundaries."""

from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

import app.db as db
from app.models.family import Membership, Role
from app.models.integration import Integration
from app.services import libreview, oauth_health
from tests.test_measurements import _auth
from tests.test_oauth_sync import _make_integration
from tests.test_profile_sync_permissions import measurement_count, mirror_case


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["oura", "libreview"])
async def test_sync_admin_demotion_after_vendor_preserves_session(
    client, monkeypatch, frozen_app_clock, provider
):
    token, fid, mid, dst, uid = await mirror_case(client)
    bundle = (
        {"access_token": "synthetic"}
        if provider == "oura"
        else {"email": "synthetic@example.com", "password": "synthetic"}
    )
    iid = await _make_integration(
        str(fid), str(mid), bundle, provider=provider, connected_by_user_id=uid
    )
    monkeypatch.setattr(oauth_health, "ensure_fresh", AsyncMock(side_effect=lambda c, p, b: b))

    async def fetch(*args, **kwargs):
        async with db.SessionLocal() as session:
            membership = await session.scalar(
                select(Membership).where(Membership.family_id == fid, Membership.user_id == uid)
            )
            membership.role = Role.member
            await session.commit()
        return oauth_health.FetchResult([], []) if provider == "oura" else ([], "EU", "pat-1")

    monkeypatch.setattr(oauth_health, "fetch_readings", fetch)
    monkeypatch.setattr(libreview, "fetch_glucose", fetch)
    response = await client.post(f"/families/{fid}/integrations/{iid}/sync", headers=_auth(token))
    assert response.status_code == 404, response.text
    assert response.json() == {"detail": "feature not available"}
    assert (await client.get("/me", headers=_auth(token))).status_code == 200
    async with db.SessionLocal() as session:
        row = await session.get(Integration, iid)
        assert row.connected_by_user_id == uid and row.status == "active"
        assert row.last_attempt_at is None
    assert await measurement_count(fid) == await measurement_count(dst) == 0
