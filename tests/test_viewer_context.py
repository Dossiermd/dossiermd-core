"""The archive viewer-context snapshot (app/services/viewer_context.py) — the
feature-toggle + rendering-prefs snapshot carried on async archive export jobs
(``ExportJob.viewer_context``, captured at enqueue) and on the portable archive's
``manifest.json`` (``build_portable_archive(..., viewer_context=)``), for a later
offline-viewer task to gate rendering with.
"""

from __future__ import annotations

import io
import json
import uuid
import zipfile

import pytest

from tests.account_acceptance import valid_acceptance
from tests.recent_auth_cases import proof_headers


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


async def _ctx(client, email: str):
    token = await _register(client, email)
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    return token, unit_id


# --- 1. Snapshot correctness --------------------------------------------------------


@pytest.mark.asyncio
async def test_snapshot_correctness(client):
    from app.models.feature_flag import FeatureFlag
    from app.models.user import User
    from app.services.viewer_context import VIEWER_CONTEXT_VERSION, effective_viewer_context

    token, unit_id = await _ctx(client, "viewer@example.com")
    me = (await client.get("/me", headers=_auth(token))).json()

    import app.db as _appdb

    async with _appdb.SessionLocal() as session:
        session.add(FeatureFlag(key="journal", description="", default_enabled=False, rules={}))
        await session.commit()

    resp = await client.patch("/me", json={"hidden_features": ["cycle"]}, headers=_auth(token))
    assert resp.status_code == 200, resp.text

    async with _appdb.SessionLocal() as session:
        user = await session.get(User, uuid.UUID(me["id"]))
        assert user is not None
        ctx = await effective_viewer_context(session, user, uuid.UUID(unit_id))

    assert ctx["version"] == VIEWER_CONTEXT_VERSION == 2
    assert "captured_at" in ctx
    assert ctx["flags"]["journal"] is False  # the FeatureFlag row forced it off
    assert ctx["hidden_features"] == ["cycle"]
    assert ctx["favorite_hubs"] == []
    assert ctx["user"]["display_name"] == me["display_name"]
    assert ctx["user"]["role"] == "owner"  # the registering user's Membership.role
    assert ctx["user"]["unit_system"] == me["unit_system"]
    assert ctx["user"]["timezone"] == me["timezone"]
    assert ctx["user"]["temperature_unit"] == me["temperature_unit"]
    assert ctx["user"]["country"] == me["country"]
    assert ctx["user"]["date_style"] == me["date_style"]
    assert ctx["user"]["time_style"] == me["time_style"]
    # get_usage's four seat/used numbers — a fresh self-hosted unit: one member, one
    # login, unlimited seats.
    assert ctx["usage"] == {
        "members_used": 1,
        "member_seats": None,
        "users_used": 1,
        "user_seats": None,
    }
    assert ctx["family_settings"] == {
        "nutrition_units": "metric",
        "preferred_taxonomy": "icd10",
        "hide_past_reminders": True,
    }


# --- 3. Enqueue-time semantics (the key test) ----------------------------------------


class _PendingDispatcher:
    """A no-op stand-in for the InlineDispatcher: leaves the job pending instead of
    running it inline, so the test can flip DB state between enqueue and run — exactly
    what the real ARQ worker's deferred-enqueue gap does in production."""

    async def run_export(self, session, job_id) -> None:
        return None


@pytest.mark.asyncio
async def test_enqueue_time_flags_survive_a_later_flip(client):
    """The snapshot is captured when the export is REQUESTED (click time), not when the
    worker gets around to building it — flipping the flag after enqueue must not affect
    the already-built archive's manifest."""
    import app.db as _appdb
    from app.deps import get_dispatcher
    from app.main import app
    from app.models.export_job import ExportJob
    from app.models.feature_flag import FeatureFlag
    from app.services.export_jobs import run_export_job
    from app.tasks import InlineDispatcher

    token, unit_id = await _ctx(client, "enqueue@example.com")

    async with _appdb.SessionLocal() as session:
        flag = FeatureFlag(key="journal", description="", default_enabled=True, rules={})
        session.add(flag)
        await session.commit()
        flag_id = flag.id

    app.dependency_overrides[get_dispatcher] = lambda: _PendingDispatcher()
    try:
        resp = await client.post(
            f"/families/{unit_id}/exports",
            json={"kind": "archive"},
            headers=await proof_headers(client, _auth(token), unit_id),
        )
        assert resp.status_code == 202, resp.text
        job = resp.json()
        assert job["status"] == "pending"  # the pending dispatcher didn't run it
    finally:
        # Restore the client fixture's own override (a bare `del` would leave the
        # dispatcher dependency unoverridden for the rest of this test).
        app.dependency_overrides[get_dispatcher] = lambda: InlineDispatcher()

    # Captured at enqueue: the flag was ON at click time.
    async with _appdb.SessionLocal() as session:
        row = await session.get(ExportJob, uuid.UUID(job["id"]))
        assert row is not None
        assert row.viewer_context is not None
        assert row.viewer_context["flags"]["journal"] is True

        # Flip it off in the DB — simulating an operator change between enqueue and build.
        stored_flag = await session.get(FeatureFlag, flag_id)
        stored_flag.default_enabled = False
        await session.commit()

        # Now actually build it (what the worker does off-request).
        await run_export_job(session, uuid.UUID(job["id"]))

    dl = await client.get(
        f"/families/{unit_id}/exports/{job['id']}/download",
        headers=await proof_headers(client, _auth(token), unit_id),
    )
    assert dl.status_code == 200, dl.text
    with zipfile.ZipFile(io.BytesIO(dl.content)) as z:
        manifest = json.loads(z.read("manifest.json"))
    # Still True — the snapshot from click time, not the flag's current (now False) state.
    assert manifest["viewer_context"]["flags"]["journal"] is True

    # A backup job leaves viewer_context None.
    bkp = await client.post(
        f"/families/{unit_id}/exports",
        json={"kind": "backup"},
        headers=await proof_headers(client, _auth(token), unit_id),
    )
    assert bkp.status_code == 202, bkp.text
    assert bkp.json()["status"] == "ready"  # the default InlineDispatcher is back in effect
    async with _appdb.SessionLocal() as session:
        row = await session.get(ExportJob, uuid.UUID(bkp.json()["id"]))
        assert row is not None
        assert row.viewer_context is None


# --- 4. Legacy/None -------------------------------------------------------------------


@pytest.mark.asyncio
async def test_build_portable_archive_with_no_viewer_context_carries_null(client):
    import app.db as _appdb
    from app.export.portable import build_portable_archive
    from app.security.principal import Principal

    token, unit_id = await _ctx(client, "legacy@example.com")
    user_id = (await client.get("/me", headers=_auth(token))).json()["id"]

    async with _appdb.SessionLocal() as session:
        spool, _filename = await build_portable_archive(
            session, uuid.UUID(unit_id), Principal.user(user_id), viewer_context=None
        )
        try:
            with zipfile.ZipFile(spool) as z:
                manifest = json.loads(z.read("manifest.json"))
        finally:
            spool.close()

    assert manifest["viewer_context"] is None


@pytest.mark.asyncio
async def test_sync_download_archive_carries_the_requesters_snapshot(client):
    token, unit_id = await _ctx(client, "sync@example.com")

    resp = await client.get(
        f"/families/{unit_id}/archive", headers=await proof_headers(client, _auth(token), unit_id)
    )
    assert resp.status_code == 200, resp.text
    with zipfile.ZipFile(io.BytesIO(resp.content)) as z:
        manifest = json.loads(z.read("manifest.json"))

    assert manifest["viewer_context"] is not None
    assert manifest["viewer_context"]["user"]["role"] == "owner"


@pytest.mark.asyncio
async def test_context_carries_the_account_date_and_time_styles(client):
    import app.db as _appdb
    from app.models.user import User
    from app.services.viewer_context import effective_viewer_context

    token, unit_id = await _ctx(client, "chosen-format@example.com")
    response = await client.patch(
        "/me",
        json={"date_style": "mdy", "time_style": "h12", "timezone": "Europe/London"},
        headers=_auth(token),
    )
    assert response.status_code == 200
    async with _appdb.SessionLocal() as session:
        user = await session.get(User, uuid.UUID(response.json()["id"]))
        context = await effective_viewer_context(session, user, uuid.UUID(unit_id))
    assert context["user"]["country"] == "GB"
    assert context["user"]["timezone"] == "Europe/London"
    assert context["user"]["date_style"] == "mdy"
    assert context["user"]["time_style"] == "h12"
