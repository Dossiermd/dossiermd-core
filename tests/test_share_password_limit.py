"""A password-protected share link fails CLOSED when its guess counter is unavailable.

The general ``rate_limit`` lets every request through while Redis errors, which is right for
throttles but wrong for a guessable secret: during an outage a share link's password could
be guessed without limit. The gate uses a fail-closed ``FailureLimit`` instead, charged only
by a wrong guess.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi import HTTPException

from app.api import public
from app.services.share_link import hash_password
from tests.capability_helpers import HandleStore


class BrokenRedis:
    async def get(self, key):  # noqa: ANN001
        raise ConnectionError("redis is down")

    async def ttl(self, key):  # noqa: ANN001
        raise ConnectionError("redis is down")

    async def eval(self, *args):  # noqa: ANN002
        raise ConnectionError("redis is down")


@pytest.fixture
def no_kdf(monkeypatch):
    calls = []

    async def kdf(fn, **kwargs):  # noqa: ANN001, ANN003
        calls.append(fn)
        return fn()

    monkeypatch.setattr(public, "run_kdf", kdf)
    monkeypatch.setattr(public, "family_kdf_engine", lambda session: None)
    return calls


async def _gate(redis, presented: str, password_hash: str) -> None:
    await public._share_password_gate(
        None,  # type: ignore[arg-type]
        redis,
        link_id=uuid.uuid4(),
        family_id=uuid.uuid4(),
        password_hash=password_hash,
        presented=presented,
    )


@pytest.mark.asyncio
async def test_an_unreachable_counter_refuses_before_any_guess_is_checked(no_kdf):
    with pytest.raises(HTTPException) as refused:
        await _gate(BrokenRedis(), "AAA-BBB-CCC", hash_password("XYZ-123-456"))
    assert refused.value.status_code == 503
    assert refused.value.detail == "password_check_unavailable"
    assert no_kdf == [], "the password was checked with no limit in place"


@pytest.mark.asyncio
async def test_wrong_guesses_are_limited_and_a_right_one_is_not_charged(no_kdf):
    store = HandleStore()
    link = uuid.uuid4()
    stored = hash_password("XYZ-123-456")

    async def gate(presented: str) -> None:
        await public._share_password_gate(
            None,  # type: ignore[arg-type]
            store,
            link_id=link,
            family_id=uuid.uuid4(),
            password_hash=stored,
            presented=presented,
        )

    for _ in range(5):
        await gate("XYZ-123-456")  # the right password never counts
    for _ in range(12):
        with pytest.raises(HTTPException) as wrong:
            await gate("AAA-BBB-CCC")
        assert wrong.value.status_code == 401
    with pytest.raises(HTTPException) as limited:
        await gate("XYZ-123-456")
    assert limited.value.status_code == 429
