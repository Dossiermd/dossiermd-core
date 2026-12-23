"""Route-policy evidence for the /capabilities adapters (per-adapter checks).

``test_real_redis_capability_route_enforcement`` is the one strict regression every new
limiter binding names (``scripts.limiter_policy.CAPABILITY_NODE``); it needs a disposable
migrated PostgreSQL and a disposable Redis and runs in the strict security lane.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path

import pytest

from tests.capability_helpers import HandleStore
from tests.edition import HOSTED_REVIEW_DIR, hosted_cases

SNAPSHOTS = Path(__file__).parent / "snapshots"

# Exactly the core /capabilities routes. "reset" joins with the single-use reset authority.
CAPABILITY_ROUTES = {
    "/capabilities/open": "open_capability",
    "/capabilities/invite/preview": "invite_preview",
    "/capabilities/invite/accept": "invite_accept",
    "/capabilities/verify_email/confirm": "verify_email_confirm",
    "/capabilities/reset/confirm": "reset_confirm",
    "/capabilities/signin/exchange": "signin_exchange",
    "/capabilities/intake/meta": "intake_meta",
    "/capabilities/intake/catalog": "intake_catalog",
    "/capabilities/intake/submit": "intake_submit",
    "/capabilities/report/meta": "report_meta",
    "/capabilities/report/content": "report_content",
    "/capabilities/document/meta": "document_meta",
    "/capabilities/document/content": "document_content",
    "/capabilities/report/sealed": "report_sealed",
    "/capabilities/document/sealed": "document_sealed",
    "/capabilities/sender_confirmation/confirm": "sender_confirmation",
}
_hosted_routes = hosted_cases("capability_routes")
if _hosted_routes is not None:  # the hosted extension's handlers, by dotted name
    CAPABILITY_ROUTES |= _hosted_routes.CAPABILITY_ROUTES
# Existing operations that gained an X-Capability-Handle alternative (same endpoints).
HANDLE_ALTERNATIVES = {
    "/auth/register-and-accept": "app.api.auth.register_and_accept",
    "/auth/register-and-graduate": "app.api.auth.register_and_graduate",
    "/invitations/accept/start": "app.api.units.start_accept_invitation",
    "/auth/invitations/verify": "app.api.auth.verify_invitation",
}


def _review() -> dict:
    review = json.loads((SNAPSHOTS / "route-policy-review.json").read_text())
    # The hosted extension's /capabilities routes are reviewed in its own file (ADR-0063).
    hosted = SNAPSHOTS.parents[1] / HOSTED_REVIEW_DIR
    if HOSTED_REVIEW_DIR and (hosted / "route-policy-review.json").is_file():
        extra = json.loads((hosted / "route-policy-review.json").read_text())
        review["operations"] = [*review["operations"], *extra["operations"]]
    return review


def test_sealed_inputs_are_unchanged():
    # The core's sealed inputs: the baseline and the debt ledger. A change to either is a
    # reviewed change of the digest here.
    expected = {
        "route-policy-baseline.json": (
            "3e2de80b5624008d2553e90eccc098352539b2615b8b5d14da265b377e66066e"
        ),
        "route-policy-legacy-debt.json": (
            "43b3b9b38ff552d841b30d4e634fb5a72e5ef258c34176c739d641d7c3ec9c4d"
        ),
    }
    for name, digest in expected.items():
        assert hashlib.sha256((SNAPSHOTS / name).read_bytes()).hexdigest() == digest


def test_every_capability_route_has_a_reviewed_row_without_debt():
    rows = {(o["key"]["method"], o["key"]["path"]): o for o in _review()["operations"]}
    debt = {
        (o["key"]["method"], o["key"]["path"])
        for o in json.loads((SNAPSHOTS / "route-policy-legacy-debt.json").read_text())["operations"]
    }
    for path, name in CAPABILITY_ROUTES.items():
        row = rows[("POST", path)]
        # A dotted name is a handler that an extension mounts under /capabilities.
        assert row["endpoint"] == (name if "." in name else f"app.api.capabilities.{name}")
        assert row["legacy_cost_debt"] is None and ("POST", path) not in debt
        assert "anonymous.global" in row["limiter_ids"]
        assert any(b["requirement"] == "body-limit" for b in row["payload_bounds"])
    for path, endpoint in HANDLE_ALTERNATIVES.items():
        assert rows[("POST", path)]["endpoint"] == endpoint


def test_every_capability_operation_is_registered_and_reviewed():
    from app.main import app

    spec = app.openapi()
    registered = {path for path in spec["paths"] if path.startswith("/capabilities/")}
    assert registered == set(CAPABILITY_ROUTES)
    for path in registered:
        assert set(spec["paths"][path]) == {"post"}
        assert "X-Capability-Handle" in json.dumps(spec["paths"][path]) or path.endswith("/open")
        for code, response in spec["paths"][path]["post"]["responses"].items():
            assert response.get("description"), (path, code)
    for path in HANDLE_ALTERNATIVES:
        assert "X-Capability-Handle" in json.dumps(spec["paths"][path])


def test_new_limiters_are_closed_and_bound_to_exact_paths():
    from app.config import Settings
    from scripts.limiter_policy import CAPABILITY_NODE, limiter_registry

    registry = limiter_registry(Settings())
    assert registry["auth.capability_open.network"].ceiling == 30
    assert registry["auth.capability_open.network"].window_seconds == 60
    assert registry["capability.work.process"].maximum_concurrency == 2
    assert registry["capability.work.family"].maximum_concurrency == 1
    for id in ("auth.capability_open.network", "capability.work.process", "capability.work.family"):
        assert registry[id].outage_mode == "closed"
        assert registry[id].enforcement
        assert all(ref.regression_node == CAPABILITY_NODE for ref in registry[id].enforcement)
    bound = {
        ref.call_chain[0]
        for ref in registry["anonymous.global"].enforcement
        if ref.call_chain
        and ref.call_chain[0].startswith(
            (
                "app.api.capabilities.",
                *{
                    name.rpartition(".")[0] + "."
                    for name in CAPABILITY_ROUTES.values()
                    if "." in name
                },
            )
        )
    }
    assert bound == {
        name if "." in name else f"app.api.capabilities.{name}"
        for name in CAPABILITY_ROUTES.values()
    }


@pytest.fixture
def store():
    from app.deps import get_redis
    from app.main import app

    handles = HandleStore()
    app.dependency_overrides[get_redis] = lambda: handles
    return handles


@pytest.mark.security_foundation
@pytest.mark.parametrize("path", sorted(CAPABILITY_ROUTES))
async def test_capability_bodies_are_capped_before_parsing(client, store, path):
    size = 600 * 1024 if path == "/capabilities/intake/submit" else 65 * 1024
    response = await client.post(
        path,
        content=b'{"pad":"' + b"x" * size + b'"}',
        headers={"content-type": "application/json", "X-Capability-Handle": "A" * 43},
    )
    assert response.status_code == 413, response.text
    assert store.gets == [] and not store.values
    # A refusal before routing attaches no evidence; a small request reaches the matched route
    # so the body-cap middleware's observation is attributed to this operation (same pattern as
    # test_all_auth_received_body_caps).
    await client.post(path, json={}, headers={"X-Capability-Handle": "A" * 43})


@pytest.mark.pg
@pytest.mark.foundation_redis
@pytest.mark.security_foundation
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "operation",
    # The collection link runs the same document-content route through its ZIP builder.
    # A hosted adapter is named by its dotted handler; its case is seeded by the short name.
    [
        *sorted(n.rpartition(".")[2] for n in CAPABILITY_ROUTES.values()),
        "document_content_collection",
    ],
)
async def test_real_redis_capability_route_enforcement(
    pg_race, pg_client, mail, monkeypatch, operation
):
    """Each new operation through the real router with real Redis and PostgreSQL: it
    succeeds once, then a saturated global gate refuses it before any SQL/KDF/decrypt."""
    import ipaddress
    import os
    import time

    from redis.asyncio import Redis
    from sqlalchemy.ext.asyncio import AsyncSession

    from app import deps
    from app.deps import get_redis
    from app.main import app
    from app.services import cost_admission
    from tests.capability_pg import seed_operation

    redis_url = os.environ.get("DM_TEST_REDIS_URL")
    if not redis_url:
        pytest.fail("Explicit scratch Redis DM_TEST_REDIS_URL is required")
    redis = Redis.from_url(redis_url)
    global_key = f"capability-test:{uuid.uuid4().hex}:global"
    monkeypatch.setattr(cost_admission, "ANONYMOUS_KEY", global_key)
    previous = app.dependency_overrides.get(get_redis)
    app.dependency_overrides[get_redis] = lambda: redis
    transport = pg_client._transport
    peer = transport.client
    transport.client = (str(ipaddress.IPv6Address(uuid.uuid4().int)), 12345)
    try:
        case = await seed_operation(pg_client, mail, monkeypatch, operation)
        ok = await pg_client.post(case.action_path, json=case.action_body, headers=case.headers)
        assert ok.status_code == case.success_status, ok.text
        if operation == "signin_exchange":
            # A link whose account can no longer sign in is an exchange it cannot satisfy: it
            # spends the ordinary per-network guessing bucket, then the uniform refusal.
            from sqlalchemy import select

            import app.db as db
            from app.models.user import User

            probe = await seed_operation(pg_client, mail, monkeypatch, operation)
            async with db.SessionLocal() as session:
                user = (
                    await session.execute(select(User).where(User.email == probe.extra["email"]))
                ).scalar_one()
                user.is_active = False
                await session.commit()
            unmet = await pg_client.post(
                probe.action_path, json=probe.action_body, headers=probe.headers
            )
            assert unmet.status_code == probe.unavailable_status, unmet.text
        if operation == "reset_confirm":
            # A reference gone stale between the handle's lookup and the preflight spends the
            # ordinary per-network guessing bucket (the one place the reset route does).
            from app.services import password_reset

            probe = await seed_operation(pg_client, mail, monkeypatch, operation)
            real_resolve = password_reset.resolve_reset_reference
            calls = []

            async def stale_after_the_handle(*args, **kwargs):
                calls.append(1)
                return await real_resolve(*args, **kwargs) if len(calls) == 1 else None

            with monkeypatch.context() as stale:
                stale.setattr(password_reset, "resolve_reset_reference", stale_after_the_handle)
                gone = await pg_client.post(
                    probe.action_path, json=probe.action_body, headers=probe.headers
                )
            assert len(calls) == 2
            assert gone.status_code == probe.unavailable_status, gone.text
        await redis.hset(global_key, mapping={"started": int(time.time() * 1000), "count": 120})
        await redis.pexpire(global_key, 1000)

        def no_sql(*args, **kwargs):
            raise AssertionError("SQL ran before the global gate refused")

        validated = deps._validated_session

        async def signed_in_caller(*args, **kwargs):
            # A signed-in operation reads its own session first; nothing else may run.
            with monkeypatch.context() as reading:
                reading.setattr(AsyncSession, "execute", execute)
                return await validated(*args, **kwargs)

        execute = AsyncSession.execute
        monkeypatch.setattr(deps, "_validated_session", signed_in_caller)
        monkeypatch.setattr(AsyncSession, "execute", no_sql)
        monkeypatch.setattr(AsyncSession, "scalar", no_sql)
        refused = await pg_client.post(
            case.action_path, json=case.action_body, headers=case.headers
        )
        assert refused.status_code == 429, refused.text
        assert refused.headers["retry-after"] == "1"
    finally:
        transport.client = peer
        if previous is not None:
            app.dependency_overrides[get_redis] = previous
        await redis.delete(global_key)
        await redis.aclose()
