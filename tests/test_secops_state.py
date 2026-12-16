"""Secops state rows: typed accessors that never mistake a failed read for an empty one."""

import pytest
from sqlalchemy import select

from app.models.instance_setting import InstanceSetting
from app.services.secops import state


class _BrokenSession:
    async def get(self, *_args, **_kwargs):
        raise RuntimeError("database down")


PAIRS = [
    (state.read_tick, state.write_tick, "secops_tick"),
    (state.read_notify, state.write_notify, "secops_notify"),
    (state.read_deadman, state.write_deadman, "secops_deadman"),
    (state.read_baseline, state.write_baseline, "secops_db_baseline"),
    (state.read_restore, state.write_restore, "secops_restore"),
]


async def _stored(session, key):
    return await session.get(InstanceSetting, key)


@pytest.mark.parametrize(("read", "_write", "_key"), PAIRS)
async def test_read_is_empty_when_absent(db_session, read, _write, _key):
    assert await read(db_session) == {}


async def test_read_feed_is_empty_when_absent(db_session):
    assert await state.read_feed(db_session, "feodo") == {}


@pytest.mark.parametrize(("read", "write", "key"), PAIRS)
async def test_round_trip(db_session, read, write, key):
    await write(db_session, {"field": "one"})
    await db_session.commit()

    assert (await read(db_session))["field"] == "one"
    assert (await _stored(db_session, key)).value == {"version": 1, "field": "one"}


async def test_read_error_propagates():
    with pytest.raises(RuntimeError, match="database down"):
        await state.read_tick(_BrokenSession())
    with pytest.raises(RuntimeError, match="database down"):
        await state.read_feed(_BrokenSession(), "tor")


async def test_each_key_is_independent(db_session):
    for index, (_read, write, _key) in enumerate(PAIRS):
        await write(db_session, {"index": index})
    await db_session.commit()

    for index, (read, _write, _key) in enumerate(PAIRS):
        assert (await read(db_session))["index"] == index


async def test_feed_keys_are_independent(db_session):
    for name in ("feodo", "drop", "tor"):
        await state.write_feed(db_session, name, {"count": len(name)})
    await db_session.commit()

    for name in ("feodo", "drop", "tor"):
        assert (await state.read_feed(db_session, name))["count"] == len(name)
        assert await _stored(db_session, f"secops_feed_{name}") is not None


async def test_updated_by_is_secops(db_session):
    await state.write_tick(db_session, {"last_tick_at": "x"})
    await state.write_feed(db_session, "drop", {"count": 0})
    await db_session.commit()

    rows = (await db_session.execute(select(InstanceSetting))).scalars().all()
    assert {row.updated_by for row in rows} == {"secops"}


async def test_second_write_in_one_transaction_replaces_the_first(db_session):
    await state.write_tick(db_session, {"field": "one", "gone": True})
    await state.write_tick(db_session, {"field": "two"})
    await db_session.commit()

    assert await state.read_tick(db_session) == {"version": 1, "field": "two"}


async def test_an_overwrite_cannot_lower_or_drop_the_version(db_session):
    await state.write_tick(db_session, {"version": 0, "field": "one"})
    await db_session.commit()

    assert (await state.read_tick(db_session))["version"] == 1
