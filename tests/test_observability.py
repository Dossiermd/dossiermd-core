"""Operator observability endpoint — the live snapshot exposes HTTP/assistant/job metrics, DB
health, and the new Redis/queue gauges (admin realm; operational data only, no PHI)."""

from __future__ import annotations

import pytest

from app.models.admin_user import AdminRole, AdminUser
from app.security.passwords import hash_password
from app.services.observability import _point, redis_health
from tests.account_acceptance import valid_acceptance


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _admin_login(client) -> str:
    import app.db as _appdb

    async with _appdb.SessionLocal() as session:
        session.add(
            AdminUser(
                email="ops@example.com",
                password_hash=hash_password("supersecretpw123"),
                display_name="ops",
                role=AdminRole.super_admin,
            )
        )
        await session.commit()
    from tests.operator_cases import operator_bearer

    return await operator_bearer(client, email="ops@example.com", password="supersecretpw123")


@pytest.mark.asyncio
async def test_live_observability_shape_includes_redis_and_jobs(client):
    admin = await _admin_login(client)
    r = await client.get("/admin/observability", headers=_auth(admin))
    assert r.status_code == 200, r.text
    body = r.json()
    # The new Redis/queue block is present (Redis is None in tests → unreachable, depth 0).
    assert "redis" in body
    assert body["redis"]["reachable"] is False
    assert body["redis"]["queue_depth"] == 0
    # Per-job failure breakdown is exposed alongside runs/durations.
    assert "failed_by_name" in body["jobs"]
    # DB health + HTTP metrics still present.
    assert "db" in body and "http" in body
    # No Redis: the recent errors are unknown, which is not the same as none.
    assert body["recent_errors"] is None
    assert body["version"]


@pytest.mark.asyncio
async def test_observability_requires_admin(client):
    # A patient bearer token can't reach the admin-realm observability endpoint.
    reg = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": "p@example.com",
            "password": "correct horse battery staple",
            "display_name": "p",
            "family_name": "U",
            "country": "GB",
        },
    )
    patient = reg.json()["access_token"]
    r = await client.get("/admin/observability", headers=_auth(patient))
    assert r.status_code in (401, 403)


@pytest.mark.asyncio
async def test_redis_health_is_empty_without_redis():
    assert await redis_health(None) == {}


def test_point_flattens_queue_depth():
    """The history flattener surfaces queue_depth from the snapshot's redis block."""
    from app.models.metric_snapshot import MetricSnapshot

    snap = MetricSnapshot(
        role="worker",
        payload={"metrics": {"counters": {}, "histograms": {}}, "redis": {"queue_depth": 7}},
    )
    import datetime

    snap.captured_at = datetime.datetime.now(tz=datetime.UTC)
    assert _point(snap)["queue_depth"] == 7


@pytest.mark.asyncio
async def test_locked_jobs_are_counted_per_kind_across_the_api_and_the_worker(client, monkeypatch):
    import app.db as _appdb
    from app.models.metric_snapshot import MetricSnapshot
    from app.observability.metrics import METRICS

    monkeypatch.setattr(METRICS, "counters", {"job_locked|parse_document": 1.0})
    async with _appdb.SessionLocal() as session:
        counters = {"job_locked|parse_document": 2.0, "job_locked|scan": 3.0}
        payload = {"role": "worker", "metrics": {"counters": counters}}
        session.add(MetricSnapshot(role="worker", payload=payload))
        await session.commit()
    admin = await _admin_login(client)
    r = await client.get("/admin/observability", headers=_auth(admin))
    assert r.json()["jobs"]["locked_by_kind"] == {"parse_document": 3.0, "scan": 3.0}
