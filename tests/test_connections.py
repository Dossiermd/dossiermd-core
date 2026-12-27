"""End-to-end tests for unit connections (health-tree edges)."""

from __future__ import annotations

import pytest
import pytest_asyncio

from tests.account_acceptance import valid_acceptance


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, email: str) -> dict:
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": f"{email.split('@')[0]}'s unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _unit_id(client, token: str) -> str:
    me = (await client.get("/me", headers=_auth(token))).json()
    return me["units"][0]["id"]


@pytest_asyncio.fixture
async def connection_budget_store(request):
    if request.config.getoption("--require-security-foundation"):
        import os

        from redis.asyncio import Redis

        from tests.pg_races import validate_redis_url

        async with Redis.from_url(validate_redis_url(os.environ.get("DM_TEST_REDIS_URL"))) as store:
            yield store
    else:
        from tests.recording_bus import RecordingBus

        yield RecordingBus()


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_connection_request_accept_flow(
    client, monkeypatch, request, connection_budget_store
):
    a = await _register(client, "ann@example.com")
    b = await _register(client, "ben@example.com")
    a_unit = await _unit_id(client, a["access_token"])
    b_unit = await _unit_id(client, b["access_token"])

    from app.deps import get_redis
    from app.main import app
    from scripts.route_policy import OperationKey
    from tests.route_policy_evidence import AdmissionEvidence

    # Strict mode retains its global observer and uses explicit disposable Redis.
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: connection_budget_store)
    evidence = None
    if not request.config.getoption("--require-security-foundation"):
        evidence = AdmissionEvidence()
        evidence.install(monkeypatch)

    req = await client.post(
        f"/units/{a_unit}/connections",
        json={"target_family_id": b_unit, "relationship_label": "My sibling"},
        headers=_auth(a["access_token"]),
    )
    assert req.status_code == 201, req.text
    conn = req.json()
    assert conn["status"] == "pending"
    assert conn["direction"] == "outgoing"
    assert conn["other_family_id"] == b_unit

    # Ben sees it as incoming.
    b_list = (
        await client.get(f"/units/{b_unit}/connections", headers=_auth(b["access_token"]))
    ).json()
    assert len(b_list) == 1
    assert b_list[0]["direction"] == "incoming"

    # The addressee gets a live pairing notification (e.g. after a QR scan).
    notifs = (
        await client.get(f"/families/{b_unit}/notifications", headers=_auth(b["access_token"]))
    ).json()
    pair = [n for n in notifs if n["kind"] == "connection_request"]
    assert len(pair) == 1, notifs
    assert pair[0]["connection_id"] == conn["id"]  # deep-links to the connection

    accepted = await client.post(
        f"/connections/{conn['id']}/accept", headers=_auth(b["access_token"])
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "accepted"
    if evidence is not None:
        assert not evidence.violations
        operation = OperationKey("POST", "/units/{family_id}/connections")
        assert {
            ("api", "connections.resolve.user", operation),
            ("api", "connections.resolve.source", operation),
            ("api", "connections.notify.target", operation),
        } <= evidence.observations[request.node.nodeid]


@pytest.mark.asyncio
async def test_requester_lists_own_outgoing_connection(client):
    """Regression: the requester's own /units/{id}/connections must include the
    connection right after creating it (the connections tab reads this list)."""
    a = await _register(client, "req-out-a@example.com")
    b = await _register(client, "req-out-b@example.com")
    a_unit = await _unit_id(client, a["access_token"])
    b_unit = await _unit_id(client, b["access_token"])

    await client.post(
        f"/units/{a_unit}/connections",
        json={"target_family_id": b_unit},
        headers=_auth(a["access_token"]),
    )
    a_list = (
        await client.get(f"/units/{a_unit}/connections", headers=_auth(a["access_token"]))
    ).json()
    assert len(a_list) == 1
    assert a_list[0]["direction"] == "outgoing"
    assert a_list[0]["status"] == "pending"
    assert a_list[0]["other_family_id"] == b_unit


@pytest.mark.asyncio
async def test_both_sides_see_accepted_status(client):
    a = await _register(client, "acc-a@example.com")
    b = await _register(client, "acc-b@example.com")
    a_unit = await _unit_id(client, a["access_token"])
    b_unit = await _unit_id(client, b["access_token"])
    conn = (
        await client.post(
            f"/units/{a_unit}/connections",
            json={"target_family_id": b_unit},
            headers=_auth(a["access_token"]),
        )
    ).json()
    await client.post(f"/connections/{conn['id']}/accept", headers=_auth(b["access_token"]))

    for unit, token in ((a_unit, a["access_token"]), (b_unit, b["access_token"])):
        lst = (await client.get(f"/units/{unit}/connections", headers=_auth(token))).json()
        assert len(lst) == 1 and lst[0]["status"] == "accepted"


@pytest.mark.asyncio
async def test_reject_then_new_request_allowed(client):
    a = await _register(client, "rej-a@example.com")
    b = await _register(client, "rej-b@example.com")
    a_unit = await _unit_id(client, a["access_token"])
    b_unit = await _unit_id(client, b["access_token"])
    conn = (
        await client.post(
            f"/units/{a_unit}/connections",
            json={"target_family_id": b_unit},
            headers=_auth(a["access_token"]),
        )
    ).json()
    rejected = await client.post(
        f"/connections/{conn['id']}/reject", headers=_auth(b["access_token"])
    )
    assert rejected.status_code == 200 and rejected.json()["status"] == "rejected"
    # A rejected connection no longer blocks a fresh request.
    again = await client.post(
        f"/units/{a_unit}/connections",
        json={"target_family_id": b_unit},
        headers=_auth(a["access_token"]),
    )
    assert again.status_code == 201


@pytest.mark.asyncio
async def test_non_member_cannot_list_connections(client):
    a = await _register(client, "list-a@example.com")
    b = await _register(client, "list-b@example.com")
    a_unit = await _unit_id(client, a["access_token"])
    # Ben is not a member of Ann's unit.
    resp = await client.get(f"/units/{a_unit}/connections", headers=_auth(b["access_token"]))
    assert resp.status_code == 403


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_only_addressee_can_accept(client):
    a = await _register(client, "carl@example.com")
    b = await _register(client, "dot@example.com")
    a_unit = await _unit_id(client, a["access_token"])
    b_unit = await _unit_id(client, b["access_token"])
    conn = (
        await client.post(
            f"/units/{a_unit}/connections",
            json={"target_family_id": b_unit},
            headers=_auth(a["access_token"]),
        )
    ).json()

    # The requester cannot accept their own request.
    resp = await client.post(f"/connections/{conn['id']}/accept", headers=_auth(a["access_token"]))
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_duplicate_connection_rejected_either_direction(client):
    a = await _register(client, "eve@example.com")
    b = await _register(client, "fox@example.com")
    a_unit = await _unit_id(client, a["access_token"])
    b_unit = await _unit_id(client, b["access_token"])

    first = await client.post(
        f"/units/{a_unit}/connections",
        json={"target_family_id": b_unit},
        headers=_auth(a["access_token"]),
    )
    assert first.status_code == 201

    # Reverse direction should also be blocked while one is active.
    reverse = await client.post(
        f"/units/{b_unit}/connections",
        json={"target_family_id": a_unit},
        headers=_auth(b["access_token"]),
    )
    assert reverse.status_code == 409


@pytest.mark.asyncio
async def test_cannot_connect_to_self(client):
    a = await _register(client, "gus@example.com")
    a_unit = await _unit_id(client, a["access_token"])
    resp = await client.post(
        f"/units/{a_unit}/connections",
        json={"target_family_id": a_unit},
        headers=_auth(a["access_token"]),
    )
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_non_admin_cannot_request_connection(client):
    a = await _register(client, "han@example.com")
    b = await _register(client, "ivy@example.com")
    a_unit = await _unit_id(client, a["access_token"])
    b_unit = await _unit_id(client, b["access_token"])

    # Ivy is not a member of Han's unit.
    resp = await client.post(
        f"/units/{a_unit}/connections",
        json={"target_family_id": b_unit},
        headers=_auth(b["access_token"]),
    )
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_revoke_by_either_side(client):
    a = await _register(client, "jo@example.com")
    b = await _register(client, "kim@example.com")
    a_unit = await _unit_id(client, a["access_token"])
    b_unit = await _unit_id(client, b["access_token"])
    conn = (
        await client.post(
            f"/units/{a_unit}/connections",
            json={"target_family_id": b_unit},
            headers=_auth(a["access_token"]),
        )
    ).json()
    await client.post(f"/connections/{conn['id']}/accept", headers=_auth(b["access_token"]))

    # Requester side revokes.
    revoked = await client.post(
        f"/connections/{conn['id']}/revoke?family_id={a_unit}", headers=_auth(a["access_token"])
    )
    assert revoked.status_code == 200
    assert revoked.json()["status"] == "revoked"

    # After revoke a new request is allowed again.
    again = await client.post(
        f"/units/{a_unit}/connections",
        json={"target_family_id": b_unit},
        headers=_auth(a["access_token"]),
    )
    assert again.status_code == 201


@pytest.mark.asyncio
async def test_connection_request_lock_timeout_is_a_local_conflict(client, monkeypatch):
    from sqlalchemy import select
    from sqlalchemy.exc import DBAPIError

    from app import db
    from app.models.connection import UnitConnection
    from app.security import locks
    from app.services import connection_authority

    a = await _register(client, "busy-request-a@example.com")
    b = await _register(client, "busy-request-b@example.com")
    af = await _unit_id(client, a["access_token"])
    bf = await _unit_id(client, b["access_token"])

    class LockTimeout(Exception):
        sqlstate = "55P03"

    async def busy(*args, **kwargs):
        raise DBAPIError("family lock", {}, LockTimeout())

    monkeypatch.setattr(locks, "acquire_family_crypto_lock", busy)
    monkeypatch.setattr(connection_authority, "acquire_family_crypto_lock", busy)
    response = await client.post(
        f"/units/{af}/connections", headers=_auth(a["access_token"]), json={"target_family_id": bf}
    )
    assert response.status_code == 409, response.text
    async with db.SessionLocal() as session:
        assert not list(await session.scalars(select(UnitConnection)))
    assert (await client.get("/me", headers=_auth(a["access_token"]))).status_code == 200
