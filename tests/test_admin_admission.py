"""Exact-route operator ceremony admission on REAL Redis.

Each case invokes the actual method/path, first admits valid bounded work, then saturates
its own closed ceremony budget and requires a 429 before any context/account/KDF/verifier
work, and a fixed 503 when the store is missing. The decisions are recorded through
``admission_observer`` by the strict evidence plugin, never manufactured here.

Needs PostgreSQL and Redis: the strict lane (``--require-security-foundation``).
"""

from __future__ import annotations

import uuid

import pytest

from tests.browser_session_cases import (  # noqa: F401 -- pytest fixtures
    browser_case,
    browser_redis,
)

EMAIL = "strict-operator@example.com"
CASES = {
    "login": (
        "/login",
        "adminlogin",
        lambda: ({"email": EMAIL, "password": "x" * 16}, f"email:{EMAIL}"),
    ),
    "factor": (
        "/factor/complete",
        "adminfactor",
        lambda: (lambda cid: ({"challenge_id": cid, "credential": {}}, f"challenge:{cid}"))(
            str(uuid.uuid4())
        ),
    ),
    "enroll-options": (
        "/enrollment/options",
        "adminenroll",
        lambda: (
            {"email": EMAIL, "password": "x" * 16, "enrollment_capability": "A" * 43},
            f"email:{EMAIL}",
        ),
    ),
    "enroll-complete": (
        "/enrollment/complete",
        "adminenroll",
        lambda: (lambda cid: ({"challenge_id": cid, "credential": {}}, f"challenge:{cid}"))(
            str(uuid.uuid4())
        ),
    ),
    "phone-options": (
        "/phone/options",
        "adminphone",
        lambda: ({"credential_id": "A" * 43}, "credential:" + "A" * 43),
    ),
    "phone-pair-options": (
        "/phone/pair/options",
        "adminphonepair",
        lambda: ({"email": EMAIL, "password": "x" * 16, "code": "A" * 43}, f"email:{EMAIL}"),
    ),
    "phone-pair-complete": (
        "/phone/pair/complete",
        "adminphonepair",
        lambda: (
            lambda cid: (
                {"challenge_id": cid, "credential": {}, "label": "Phone"},
                f"challenge:{cid}",
            )
        )(str(uuid.uuid4())),
    ),
}


@pytest.mark.pg
@pytest.mark.security_foundation
@pytest.mark.foundation_redis
@pytest.mark.parametrize("case", sorted(CASES))
async def test_operator_route_admission(pg_race, monkeypatch, browser_redis, case):  # noqa: F811
    import app.api.admin_auth as admin_auth_api
    from app.services import admin_factors
    from app.services.ratelimit import auth_key

    suffix, purpose, make = CASES[case]
    async with browser_case(pg_race, realm="admin") as c:
        c.settings.admin_console_origin = c.origin
        body, account = make()
        # 1. Admitted: bounded work runs and answers (an unknown account / challenge).
        admitted = await c.post(suffix, body)
        assert admitted.status_code not in (429, 503), admitted.text
        # 2. Saturate THIS route's closed account budget, then require a refusal before
        #    any lookup, KDF or verifier.
        key = f"rl:admin-ceremony:{purpose}:account:" + auth_key(f"operator-{purpose}", account)
        clock = await browser_redis.time()
        await browser_redis.hset(
            key, mapping={"started": clock[0] * 1000 + clock[1] // 1000, "count": 1000}
        )
        await browser_redis.pexpire(key, 300_000)

        async def forbidden(*args, **kwargs):
            raise AssertionError("lookup preceded admission")

        monkeypatch.setattr(admin_auth_api, "_binding", forbidden)
        for name in ("prove_operator_password", "verify_operator_factor"):
            monkeypatch.setattr(admin_factors, name, forbidden)
        try:
            denied = await c.post(suffix, body)
            assert denied.status_code == 429 and denied.headers["Retry-After"] == "300"
            assert not denied.headers.get_list("set-cookie")
        finally:
            await browser_redis.delete(key)
        # 3. Outage: a fixed, nonterminal 503 before lookup.
        from app.deps import get_redis

        c.app.dependency_overrides[get_redis] = lambda: None
        unavailable = await c.post(suffix, body)
        assert unavailable.status_code == 503 and unavailable.headers["Retry-After"] == "5"
