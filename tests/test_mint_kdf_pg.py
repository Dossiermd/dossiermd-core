"""PG mint domain races (skipped without PG).

A protected mint prepares its password hash BEFORE any family/target domain lock. With the
real KDF parked in its worker thread, another participant must be able to lock and retire
the mint's target; after release the mint re-checks authority under fresh locks and creates
nothing. The reverse order (the mint holding its final locks while a retirement waits on a
witnessed ``pg_blocking_pids`` edge) is owed and tracked as an issue.
"""

from __future__ import annotations

import asyncio
import os
import sys
import threading
import uuid

import pytest
from sqlalchemy import func, select

from tests import foreground_cases as cases
from tests.pg_races import validate_database_url, validate_redis_url
from tests.report_review_cases import enforced_mode  # noqa: F401 — fixture

pytestmark = [
    pytest.mark.pg,
    pytest.mark.pg_race,
    pytest.mark.asyncio,
    pytest.mark.usefixtures("enforced_mode"),
]


@pytest.fixture(autouse=True)
def explicit_scratch_stores():
    value = os.environ.get("DM_TEST_DATABASE_URL")
    if not value:
        pytest.skip("Disposable PostgreSQL not supplied (DM_TEST_DATABASE_URL)")
    try:
        validate_database_url(value)
        validate_redis_url(os.environ.get("DM_TEST_REDIS_URL"))
    except ValueError as exc:
        pytest.fail(str(exc), pytrace=False)


async def _intake_links(pg_race, family_id: uuid.UUID) -> int:
    from app.models.intake import IntakeLink

    async with pg_race.observer() as session:
        return int(
            await session.scalar(
                select(func.count())
                .select_from(IntakeLink)
                .where(IntakeLink.family_id == family_id)
            )
        )


def _alias(monkeypatch, original, replacement) -> None:
    """Patch every app-module binding of ``original`` (share_link imports it renamed)."""
    for name, module in tuple(sys.modules.items()):
        if name.startswith("app.") and module is not None:
            for key, value in tuple(vars(module).items()):
                if value is original:
                    monkeypatch.setattr(module, key, replacement)


async def test_a_parked_mint_holds_no_domain_lock_and_mints_nothing_after_retirement(
    pg_race, pg_client, monkeypatch
):
    from app.security import passwords

    token, family_id, _ = await cases._ctx(pg_client, "mint-pg-intake@example.com")
    headers = cases._auth(token)
    created = await pg_client.post(
        f"/families/{family_id}/members",
        json={"display_name": "Synthetic relative"},
        headers=headers,
    )
    assert created.status_code == 201, created.text
    member_id = created.json()["id"]
    family = uuid.UUID(family_id)

    parked, release = threading.Event(), threading.Event()
    real_hash = passwords.hash_password

    def parked_hash(*args, **kwargs):
        parked.set()
        release.wait(30)
        return real_hash(*args, **kwargs)

    _alias(monkeypatch, real_hash, parked_hash)

    async def interleave():
        minting = asyncio.create_task(
            cases._intake_link(pg_client, token, family_id, member_id, None)
        )
        try:
            assert await asyncio.to_thread(parked.wait, 5)
            # The KDF is parked off-loop with no family/target lock held: the retirement
            # locks the same rows and commits while the mint waits on its hash.
            retired = await pg_client.request(
                "DELETE",
                f"/families/{family_id}/members/{member_id}",
                json={"password": "correct horse battery staple"},
                headers=headers,
            )
            assert retired.status_code in (200, 202, 204), retired.text
        finally:
            release.set()
        return await minting

    (response,) = await pg_race.run(interleave)
    # Fresh locks after preparation see the committed retirement: nothing is minted.
    assert response.status_code in (404, 409, 410), response.text
    assert await _intake_links(pg_race, family) == 0
