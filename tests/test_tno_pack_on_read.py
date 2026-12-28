"""Old device readings of a family whose keys live on its devices.

No job holds such a family's key, so a chart read packs them with the keys it carries."""

from __future__ import annotations

import asyncio
import datetime
import uuid

import pytest
from sqlalchemy import func, select, update

import app.db as _db
from app.api import measurement as api
from app.config import get_settings
from app.models.audit import AuditAction, AuditLog
from app.models.family import Role
from app.models.measurement import Measurement, MeasurementChunk
from app.services import measurement_compaction as compaction
from tests.session_cases import issue_access
from tests.test_tno_read_fold_roles import _add_login
from tests.test_tno_sealed_series import fam  # noqa: F401 -- the fixture

DAYS = (1, 2, 3)


@pytest.fixture(autouse=True)
def packing(monkeypatch):
    monkeypatch.setattr(get_settings(), "measurement_compaction", "on")
    monkeypatch.setattr(compaction, "_ON_READ_NEXT", {})


@pytest.fixture
def changes(monkeypatch):
    seen = []

    async def publish(redis, family_id, resource):
        seen.append(resource)

    monkeypatch.setattr(api, "publish_change", publish)
    return seen


async def _seed(fam, *, per_day=24):  # noqa: F811
    for day in DAYS:
        await fam.batch(
            *(
                fam.reading("Ketones", float(day), f"2026-06-0{day}T{hour:02}:00:00Z")
                for hour in range(per_day)
            ),
            source="device",
        )
    await fam.daily()  # completes the chart cache, which comes before packing
    compaction._ON_READ_NEXT.clear()
    async with _db.SessionLocal() as s:
        # Stored long enough ago that no import is still writing the same day.
        await s.execute(
            update(Measurement).values(
                created_at=datetime.datetime.now(tz=datetime.UTC) - datetime.timedelta(days=2)
            )
        )
        await s.commit()


async def _stored():
    """Readings still stored one by one, and the packed days."""
    async with _db.SessionLocal() as s:
        rows = await s.scalar(select(func.count()).select_from(Measurement))
        days = await s.scalars(select(MeasurementChunk.day).order_by(MeasurementChunk.day))
        return rows, [day.day for day in days]


@pytest.mark.asyncio
async def test_a_chart_read_packs_the_old_days_and_changes_no_reading(fam, changes):  # noqa: F811
    await _seed(fam)
    readings = await fam.stored()
    changes.clear()
    chart = await fam.daily("Ketones")
    assert await _stored() == (0, [1, 2, 3])
    assert chart["coverage"]["complete"] is True
    assert [(d["mean"], d["count"]) for d in chart["days"]] == [(1.0, 24), (2.0, 24), (3.0, 24)]
    assert changes == ["measurements"]
    assert await fam.stored() == readings
    assert (await fam.daily("Ketones"))["days"] == chart["days"]
    async with _db.SessionLocal() as s:
        runs = list(
            await s.scalars(
                select(AuditLog).where(AuditLog.action == AuditAction.measurement_compact)
            )
        )
        assert [run.actor_id for run in runs] == ["measurement-compaction"]


@pytest.mark.asyncio
async def test_nothing_is_packed_unless_packing_is_on(fam, changes, monkeypatch):  # noqa: F811
    await _seed(fam)
    changes.clear()
    monkeypatch.setattr(get_settings(), "measurement_compaction", "off")
    await fam.daily()
    assert (await _stored(), changes) == ((72, []), [])


@pytest.mark.asyncio
async def test_only_a_login_that_may_write_packs(fam):  # noqa: F811
    await _seed(fam)
    vid, _ = await _add_login(fam.fid, "pack-viewer@example.com", Role.viewer)
    await fam.daily(token=await issue_access(vid))
    assert await _stored() == (72, [])
    await fam.daily()
    assert await _stored() == (0, [1, 2, 3])


@pytest.mark.asyncio
@pytest.mark.parametrize("window", [1, 20_000])
async def test_a_long_history_is_packed_over_several_reads(fam, changes, monkeypatch, window):  # noqa: F811
    await _seed(fam)
    changes.clear()
    monkeypatch.setattr(compaction, "_ON_READ_SECONDS", 0)
    monkeypatch.setattr(compaction, "_ON_READ_WINDOW", window)
    await fam.daily()
    assert await _stored() == (48, [1])
    # The refresh that the packing itself sets off doesn't start the next slice.
    await fam.daily()
    assert await _stored() == (48, [1])
    for packed in ([1, 2], [1, 2, 3]):
        _, since = compaction._ON_READ_NEXT[fam.fid]
        compaction._ON_READ_NEXT[fam.fid] = (datetime.datetime.now(tz=datetime.UTC), since)
        await fam.daily()
        assert (await _stored())[1] == packed
    assert len(changes) == 3


@pytest.mark.asyncio
async def test_after_the_last_day_the_next_look_is_tomorrow(fam):  # noqa: F811
    await _seed(fam, per_day=5)  # too few a day to pack
    await fam.daily()
    assert await _stored() == (15, [])
    look_at, since = compaction._ON_READ_NEXT[fam.fid]
    now = datetime.datetime.now(tz=datetime.UTC)
    assert (look_at.time(), since) == (datetime.time.min, datetime.date.min)
    assert now < look_at <= now + datetime.timedelta(days=1)


@pytest.mark.asyncio
async def test_a_failure_never_fails_the_read(fam, changes, monkeypatch):  # noqa: F811
    await _seed(fam)
    changes.clear()

    async def boom(*args, **kwargs):
        raise RuntimeError("no")

    monkeypatch.setattr(compaction, "_compact_group", boom)
    assert len((await fam.daily("Ketones"))["days"]) == 3
    assert (await _stored(), changes) == ((72, []), [])
    # What failed may pass (a grant that has just expired), so it isn't put off until tomorrow.
    look_at, _ = compaction._ON_READ_NEXT[fam.fid]
    assert look_at <= datetime.datetime.now(tz=datetime.UTC) + compaction._ON_READ_PAUSE


@pytest.mark.asyncio
async def test_a_run_that_cannot_be_recorded_never_fails_the_read(fam, changes, monkeypatch):  # noqa: F811
    await _seed(fam)
    changes.clear()

    async def boom(*args):
        raise RuntimeError("no")

    monkeypatch.setattr(compaction, "_record_run", boom)
    assert len((await fam.daily("Ketones"))["days"]) == 3
    assert (await _stored(), changes) == ((0, [1, 2, 3]), ["measurements"])


@pytest.mark.asyncio
async def test_a_family_busy_for_a_moment_is_tried_again(fam, monkeypatch):  # noqa: F811
    await _seed(fam)
    real, tries = compaction._compact_group, []

    async def busy_every_other_time(*args, **kwargs):
        tries.append(1)
        if len(tries) % 2:
            raise compaction.FamilyBusy
        return await real(*args, **kwargs)

    monkeypatch.setattr(compaction, "_ON_READ_SECONDS", 30)
    monkeypatch.setattr(compaction, "_compact_group", busy_every_other_time)
    await fam.daily()
    assert await _stored() == (0, [1, 2, 3])


@pytest.mark.asyncio
async def test_a_day_that_cannot_be_packed_holds_no_other_day_back(fam, monkeypatch):  # noqa: F811
    await fam.batch(
        *(fam.reading("Lactate", 1.0, f"2026-06-01T{hour:02}:00:00Z") for hour in range(24)),
        source="device",
    )
    await _seed(fam)
    real, damaged = compaction._compact_group, []

    async def compact(*args, group, **kwargs):
        damaged.append(group)
        if group == damaged[0]:
            raise compaction.MeasurementDataUnreadable
        return await real(*args, group=group, **kwargs)

    monkeypatch.setattr(compaction, "_ON_READ_SECONDS", 0)
    monkeypatch.setattr(compaction, "_compact_group", compact)
    await fam.daily()
    assert await _stored() == (72, [1])
    assert compaction._ON_READ_NEXT[fam.fid][1] == datetime.date(2026, 6, 2)


@pytest.mark.asyncio
async def test_reads_that_arrive_together_start_packing_once(monkeypatch):
    together, started = asyncio.Barrier(3), []

    async def yes(*args):
        return True

    async def none_yet(*args):
        await together.wait()  # every read is past the first check
        return set()

    async def start(own, family_id, *args):
        started.append(family_id)
        raise compaction.FamilyBusy

    monkeypatch.setattr(compaction, "may_write_on_read", yes)
    monkeypatch.setattr(compaction, "chunks_available", yes)
    monkeypatch.setattr(compaction, "demo_family_ids", none_yet)
    monkeypatch.setattr(compaction, "_on_read_window_end", start)

    async def read(family_id):
        async with _db.SessionLocal() as session:
            return await compaction.pack_on_read(session, family_id, None)

    family_id = uuid.uuid4()
    async with asyncio.timeout(10):
        await asyncio.gather(*(read(family_id) for _ in range(3)))
    assert started == [family_id]
