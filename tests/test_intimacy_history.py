"""Intimacy history is readable independently of period tracking, without period details."""

import datetime
import uuid
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.api import cycle
from app.models.cycle import CycleLog
from tests.test_cycle import _auth, _ctx, _day


async def test_history_flag_unit(monkeypatch):
    current = SimpleNamespace(user=SimpleNamespace(id=uuid.uuid4(), country="GB", is_demo=False))

    family_id = uuid.uuid4()

    async def require(session, actor, target, feature, action):
        assert target == family_id
        if feature != "intimacy_log":
            raise HTTPException(404, "feature not available")

    monkeypatch.setattr("app.services.feature_flags.require_target_policy", require)
    assert await cycle._require_history_flag(family_id, True, current, None) is current
    with pytest.raises(HTTPException) as error:
        await cycle._require_history_flag(family_id, False, current, None)
    assert error.value.status_code == 404


async def test_history_projection_unit(monkeypatch):
    family_id, member_id = uuid.uuid4(), uuid.uuid4()
    entry = CycleLog(
        id=uuid.uuid4(),
        family_id=family_id,
        member_id=member_id,
        logged_on=datetime.date(2026, 10, 1),
        exclude_from_processing=True,
        updated_at=datetime.datetime(2026, 10, 1, tzinfo=datetime.UTC),
    )

    async def rows(*args, **kwargs):
        return [
            (
                entry,
                {
                    "flow": "medium",
                    "symptoms": ["cramps"],
                    "notes": "period note",
                    "bbt": 36.6,
                    "lh_test": "positive",
                    "cervical_mucus": "eggwhite",
                    "sexual_activity": "protected",
                },
            ),
            (entry, {"flow": "light"}),
        ]

    monkeypatch.setattr(cycle, "list_cycle_logs", rows)
    current = SimpleNamespace(principal=None)
    result = await cycle.get_cycle(
        family_id,
        member_id=None,
        since=None,
        limit=2000,
        intimacy_only=True,
        current=current,
        _flag=current,
        session=None,
    )
    assert len(result) == 1
    assert result[0].sexual_activity == "protected"
    assert result[0].flow is None and result[0].symptoms == [] and result[0].notes is None
    assert result[0].bbt is None and result[0].lh_test is None and result[0].cervical_mucus is None
    assert result[0].exclude_from_processing is True


async def test_intimacy_history_without_cycle_flag(client, monkeypatch):
    token, unit, me = await _ctx(client, "intimacy-history@example.com")
    headers = _auth(token)
    path = f"/families/{unit}/cycle-logs"
    await client.post(
        path,
        headers=headers,
        json={
            "member_id": me,
            "logged_on": _day(0),
            "flow": "medium",
            "symptoms": ["cramps"],
            "notes": "period note",
            "sexual_activity": "protected",
        },
    )
    await client.post(
        path,
        headers=headers,
        json={
            "member_id": me,
            "logged_on": _day(-1),
            "flow": "light",
        },
    )

    from app import db
    from app.models.feature_flag import FeatureFlag

    async with db.SessionLocal() as session:
        session.add(FeatureFlag(key="cycle", default_enabled=False))
        await session.commit()
    assert (await client.get(path, headers=headers)).status_code == 404
    response = await client.get(
        path,
        headers=headers,
        params={
            "member_id": me,
            "intimacy_only": "true",
        },
    )
    assert response.status_code == 200, response.text
    history = response.json()
    assert len(history) == 1
    assert history[0]["sexual_activity"] == "protected"
    assert history[0]["flow"] is None
    assert history[0]["symptoms"] == []
    assert history[0]["notes"] is None


async def test_intimacy_history_and_quick_log_respect_intimacy_flag(client, monkeypatch):
    token, unit, me = await _ctx(client, "intimacy-off@example.com")
    headers = _auth(token)

    from app import db
    from app.models.feature_flag import FeatureFlag

    async with db.SessionLocal() as session:
        session.add(FeatureFlag(key="intimacy_log", default_enabled=False))
        await session.commit()
    response = await client.get(
        f"/families/{unit}/cycle-logs",
        headers=headers,
        params={"member_id": me, "intimacy_only": "true"},
    )
    assert response.status_code == 404
    response = await client.post(
        f"/families/{unit}/intimacy-log",
        headers=headers,
        json={
            "member_id": me,
            "logged_on": _day(0),
            "sexual_activity": "protected",
        },
    )
    assert response.status_code == 404
