# ruff: noqa: F811 -- pytest discovers the explicitly imported `enforced_mode` fixture.
"""The reset capability handle over the single-use reset transaction.

Real routes and the real reset seam on SQLite (host feedback). The two-handle and
handle-vs-direct races are proven on PostgreSQL in tests/test_capability_pg.py and
tests/test_reset_enforcement_pg.py; nothing here stands in for them.
"""

from __future__ import annotations

import hashlib
import json

import jwt as pyjwt
import pytest
from fastapi import HTTPException
from sqlalchemy import select, update

from app import db
from app.models import User
from app.services import capabilities as caps
from app.services import ratelimit
from tests.account_takeover_support import add_passkey
from tests.capability_helpers import HandleStore
from tests.test_reset_enforcement import (
    _account,
    _forge,
    _model,
    _request_reset,
    _snapshot,
)
from tests.test_session_enforcement_http import NEW_PASSWORD, enforced_mode  # noqa: F401

UNAVAILABLE = {"detail": {"code": "capability_unavailable"}}


@pytest.fixture
def store():
    from app.deps import get_redis
    from app.main import app

    handles = HandleStore()
    app.dependency_overrides[get_redis] = lambda: handles
    return handles


async def _open(client, token: str):
    return await client.post("/capabilities/open", json={"purpose": "reset", "token": token})


async def _confirm(client, handle: str, password: str = NEW_PASSWORD):
    return await client.post(
        "/capabilities/reset/confirm",
        json={"new_password": password},
        headers={"X-Capability-Handle": handle},
    )


async def test_open_consumes_nothing_and_two_handles_reset_once(client, mail, store, enforced_mode):
    email = "cap-reset@example.com"
    await _account(client, mail, email, "cap-reset-a")
    token = await _request_reset(client, mail, email)
    before = await _snapshot(email)
    first, second = await _open(client, token), await _open(client, token)
    assert first.status_code == second.status_code == 200, first.text
    assert first.json()["handle"] != second.json()["handle"]
    assert await _snapshot(email) == before  # exchange is not consumption
    handle = first.json()["handle"]
    key = caps._HANDLE_PREFIX + hashlib.sha256(handle.encode()).hexdigest()
    stored = await store.get(key)
    assert token.encode() not in stored and handle.encode() not in stored
    model = _model()
    async with db.SessionLocal() as s:
        row = (await s.scalars(select(model))).one()
    record = json.loads(stored)
    assert (record["purpose"], record["kind"], record["record_id"]) == (
        "reset",
        "reset",
        str(row.id),
    )
    assert record["authority_hash"] == hashlib.sha256(token.encode()).hexdigest()
    assert 0 < await store.pttl(key) <= 600_000

    done = await _confirm(client, handle)
    assert done.status_code == 204, done.text
    assert done.content == b"" and "set-cookie" not in done.headers
    assert await _snapshot(email) != before
    async with db.SessionLocal() as s:
        assert (await s.get(model, row.id)).consumed_at is not None
    # The second handle names the same, now consumed, authority.
    again = await _confirm(client, second.json()["handle"])
    assert (again.status_code, again.json()) == (404, UNAVAILABLE)
    assert (await _open(client, token)).status_code == 404


async def test_a_held_reset_answers_202_through_the_handle(client, mail, store, enforced_mode):
    """A passkey and no TOTP: the handle adapter holds the reset like the direct route does."""
    email = "cap-held@example.com"
    await _account(client, mail, email, "cap-held-a")
    await add_passkey(email, age_hours=48)
    token = await _request_reset(client, mail, email)
    before = await _snapshot(email)
    handle = (await _open(client, token)).json()["handle"]
    done = await _confirm(client, handle)
    assert done.status_code == 202, done.text
    assert done.json()["held"] is True and done.json()["release_at"]
    assert "no-store" in done.headers["cache-control"]
    assert (await _snapshot(email))[:9] == before[:9]  # all but the spent reset row
    assert (await _open(client, token)).status_code == 404  # the link is spent


async def test_unindexed_forged_and_malformed_reset_tokens_open_like_random_ones(
    client, mail, store, enforced_mode
):
    email = "cap-reset-forge@example.com"
    await _account(client, mail, email, "cap-reset-forge-a")
    token = await _request_reset(client, mail, email)
    claims = pyjwt.decode(token, options={"verify_signature": False})
    shapes = set()
    for bad in (
        "R" + "x" * 60,
        "not-a-jwt",
        token + "x",
        "é" * 10,
        _forge(claims, jti="0" * 32),  # validly signed, never indexed
        _forge(claims, tv=claims["tv"] + 1),
    ):
        response = await _open(client, bad)
        shapes.add((response.status_code, response.content, response.headers["cache-control"]))
    assert shapes == {(404, b'{"detail":{"code":"capability_unavailable"}}', "no-store")}
    assert not store.handle_keys()


async def test_live_reset_proof_skips_saturated_guessing_and_a_bad_one_spends_it(
    client, mail, store, enforced_mode, monkeypatch
):
    email = "cap-reset-guess@example.com"
    await _account(client, mail, email, "cap-reset-guess-a")
    token = await _request_reset(client, mail, email)
    guesses = []

    async def saturated(redis, *, purpose, identity):
        guesses.append(purpose)
        raise HTTPException(429, {"code": "rate_limited"}, headers={"Retry-After": "30"})

    monkeypatch.setattr(ratelimit, "network_guess_admit", saturated)
    refused = await _open(client, "R" + "y" * 60)
    assert refused.status_code == 429
    assert guesses == ["capability_open"]
    opened = await _open(client, token)
    assert opened.status_code == 200, opened.text
    assert guesses == ["capability_open"]
    assert (await _confirm(client, opened.json()["handle"])).status_code == 204


@pytest.mark.parametrize("failure", ["capacity", "store"])
async def test_confirm_admission_precedes_the_handle_store_and_sql(
    client, mail, store, enforced_mode, monkeypatch, failure
):
    email = f"cap-reset-{failure}@example.com"
    await _account(client, mail, email, f"cap-reset-{failure}-a")
    token = await _request_reset(client, mail, email)
    handle = (await _open(client, token)).json()["handle"]
    before = await _snapshot(email)
    store.gets.clear()

    async def refused(redis):
        if failure == "capacity":
            raise HTTPException(
                503,
                {"code": "resource_busy", "message": "busy"},
                headers={"Retry-After": "1"},
            )
        raise ratelimit.security_store_unavailable()

    monkeypatch.setattr(ratelimit, "_admit_global", refused)
    response = await _confirm(client, handle)
    if failure == "capacity":
        assert (response.status_code, response.headers["retry-after"]) == (429, "1")
    else:
        assert (response.status_code, response.headers["retry-after"]) == (503, "5")
        assert response.json()["detail"] == {
            "code": "security_store_unavailable",
            "message": "Link checks are temporarily unavailable. Try again in 5 seconds.",
        }
    assert store.gets == []
    assert await _snapshot(email) == before


async def test_one_confirm_spends_global_admission_once(
    client, mail, store, enforced_mode, monkeypatch
):
    email = "cap-reset-once@example.com"
    await _account(client, mail, email, "cap-reset-once-a")
    token = await _request_reset(client, mail, email)
    handle = (await _open(client, token)).json()["handle"]
    spent = []
    real = ratelimit._admit_global

    async def counted(redis):
        spent.append(1)
        return await real(redis)

    monkeypatch.setattr(ratelimit, "_admit_global", counted)
    assert (await _confirm(client, handle)).status_code == 204
    assert spent == [1]


async def test_password_policy_refusal_leaves_the_handle_and_link_usable(
    client, mail, store, enforced_mode
):
    email = "cap-reset-policy@example.com"
    await _account(client, mail, email, "cap-reset-policy-a")
    token = await _request_reset(client, mail, email)
    handle = (await _open(client, token)).json()["handle"]
    before = await _snapshot(email)
    weak = await _confirm(client, handle, "short")
    assert weak.status_code == 422, weak.text
    assert weak.json()["detail"]["code"] == "password_length"
    assert await _snapshot(email) == before
    assert (await _confirm(client, handle)).status_code == 204


async def test_a_credential_change_after_open_retires_the_handle(
    client, mail, store, enforced_mode
):
    email = "cap-reset-epoch@example.com"
    await _account(client, mail, email, "cap-reset-epoch-a")
    token = await _request_reset(client, mail, email)
    handle = (await _open(client, token)).json()["handle"]
    async with db.SessionLocal() as s:
        await s.execute(
            update(User).where(User.email == email).values(token_version=User.token_version + 1)
        )
        await s.commit()
    before = await _snapshot(email)
    stale = await _confirm(client, handle)
    assert (stale.status_code, stale.json()) == (404, UNAVAILABLE)
    assert await _snapshot(email) == before


def test_link_checks_copy_is_the_shared_fixture_constant():
    """The server's capability store-loss copy is the twin constant every client renders."""
    from pathlib import Path

    fixture = json.loads((Path(__file__).parent / "fixtures/auth_messages_v1.json").read_text())
    assert (
        caps.capability_store_unavailable().detail["message"]
        == fixture["constants"]["LINK_CHECKS_UNAVAILABLE"]
    )
