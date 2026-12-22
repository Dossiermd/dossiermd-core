"""On real PostgreSQL: while a family's keys change, its requests are refused, never queued."""

from __future__ import annotations

import asyncio

import pytest

from app import db
from app.security.locks import acquire_family_crypto_lock, backup_capture_lock
from app.services import key_change
from tests.key_change_helpers import ChangedDevice, new_keys
from tests.report_review_cases import enforced_mode  # noqa: F401
from tests.test_family_key_change import _body, _flag_on, _owner, _path, _row  # noqa: F401
from tests.test_tno_outward_reports import TITLE

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.pg,
    pytest.mark.pg_race,
    pytest.mark.usefixtures("enforced_mode"),
]


@pytest.fixture
def client(pg_client):
    """The shared helpers' client, on PostgreSQL."""
    return pg_client


async def test_requests_are_refused_at_once_while_the_job_holds_the_family(
    client, pg_race, monkeypatch
):
    dev = await _owner(client)
    records = f"/families/{dev.fid}/records"
    fresh, args = new_keys(dev.reg)
    rotate = key_change.rotate_tno_family_keys
    during = []

    async def rotate_with_visitors(session, *rest, **kwargs):  # type: ignore[no-untyped-def]
        # The job's own transaction holds the family lock here. Waiting on it would never end,
        # because the job waits for these answers.
        async with asyncio.timeout(5):
            during.append(await dev.get(records))
        await rotate(session, *rest, **kwargs)

    monkeypatch.setattr(key_change, "rotate_tno_family_keys", rotate_with_visitors)
    response = await dev.post(_path(dev), await _body(dev, args))

    assert response.status_code == 202, response.text
    assert response.json()["attempt"]["status"] == "done"
    [refused] = during
    assert refused.status_code == 503, refused.text
    assert refused.json()["detail"]["code"] == "family_key_change_running"
    assert refused.headers["retry-after"] == "30"
    after = await ChangedDevice(client, fresh, dev.access).get(records)
    assert [r["title"] for r in after.json()] == [TITLE]
    assert (await _row(dev)).status == "done"
    async with pg_race.participant("writer") as writer:
        assert await acquire_family_crypto_lock(writer.session, dev.fid, blocking=True)


async def test_two_families_can_change_at_once_but_not_during_a_backup(pg_client):
    engine = db.SessionLocal.kw["bind"]
    async with backup_capture_lock(engine, shared=True) as one:
        async with backup_capture_lock(engine, shared=True) as two:
            assert one and two
            async with backup_capture_lock(engine) as capture:
                assert not capture
    async with backup_capture_lock(engine) as capture:
        assert capture
        async with backup_capture_lock(engine, shared=True) as change:
            assert not change
