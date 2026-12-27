"""What the main pages' reads cost, as counts that come out the same on every machine.

A clock on a shared CI runner is too noisy to hold a limit, so this counts the work a read does:

* ``queries``  — SQL statements sent;
* ``decrypts`` — encrypted fields opened;
* ``lines``    — lines of ``app/`` code run, which grows with every extra check or calculation
  per row.

The same data is read each time, so a count moves only when the code does. Each read must stay
within ``ROOM`` of its line in ``COST``. When extra work is wanted, put the new counts there and
say in the pull request what it buys. A read that got much cheaper fails too, so the saving is
written down and a later change cannot quietly spend it.
"""

from __future__ import annotations

import contextlib
import datetime
import sys
from pathlib import Path

import pytest
from sqlalchemy import event
from sqlalchemy.engine import Engine

import app
from app.security import envelope
from tests.test_measurement_summary import _auth, _cgm_series, _ctx, _seed
from tests.test_measurement_summary import rclient as rclient

DAYS = 14
ROWS = 20

ROOM = 0.2
# Always allowed, so a small read may gain a check: about a millisecond in all.
SLACK = {"queries": 2, "decrypts": 10, "lines": 2000}

# read: (queries, decrypts, lines)
COST = {
    "me": (10, 0, 999),
    "members": (12, 6, 2055),
    "events": (14, 20, 4639),
    "supplements": (16, 20, 33450),
    "lab panels": (16, 80, 8541),
    "audit log": (10, 0, 1729),
    "latest readings": (34, 4, 3986),
    "daily readings": (24, 266, 43654),
    "this fortnight's summary": (28, 1596, 396865),
    "last fortnight's summary": (28, 1596, 396972),
    "one person's index": (21, 58, 13978),
    "one person's readings": (20, 1344, 269785),
}

APP = str(Path(app.__file__).parent)


@contextlib.contextmanager
def _counting(monkeypatch):
    counts = {"queries": 0, "decrypts": 0, "lines": 0}
    real = envelope.AESGCM

    class CountingAESGCM:
        def __init__(self, key):
            self._real = real(key)
            self.encrypt = self._real.encrypt

        def decrypt(self, *args):
            counts["decrypts"] += 1
            return self._real.decrypt(*args)

    def on_query(*_args):
        counts["queries"] += 1

    def on_line(code, _line):
        if not code.co_filename.startswith(APP):
            return sys.monitoring.DISABLE
        counts["lines"] += 1

    # Not coverage's tool id (1): both can watch the same run.
    tool = 4
    sys.monitoring.use_tool_id(tool, "read-cost")
    event.listen(Engine, "before_cursor_execute", on_query)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(envelope, "AESGCM", CountingAESGCM)
            sys.monitoring.register_callback(tool, sys.monitoring.events.LINE, on_line)
            sys.monitoring.set_events(tool, sys.monitoring.events.LINE)
            yield counts
    finally:
        sys.monitoring.set_events(tool, 0)
        sys.monitoring.free_tool_id(tool)
        event.remove(Engine, "before_cursor_execute", on_query)


async def _fill(client, token, unit_id, member_id, today):
    """A family of six: one person with a glucose sensor, and a few of everything for everybody."""

    async def create(path, body):
        r = await client.post(f"/families/{unit_id}/{path}", json=body, headers=_auth(token))
        assert r.status_code == 201, r.text
        return r.json()["id"]

    people = [member_id]
    for i in range(5):
        people.append(await create("members", {"display_name": f"Relative {i}"}))

    await _seed(client, token, unit_id, member_id, _cgm_series(2 * DAYS))
    noon = datetime.datetime.combine(today, datetime.time(12), datetime.UTC)
    for person in people:
        for metric, unit, value in (
            ("weight", "kg", 80),
            ("heart_rate", "bpm", 60),
            ("temperature", "°C", 36.6),
        ):
            series = [(noon - datetime.timedelta(days=d), value) for d in range(1, 2 * DAYS + 1)]
            await _seed(client, token, unit_id, person, series, metric=metric, unit=unit)
    for i in range(ROWS):
        day = (today - datetime.timedelta(days=i)).isoformat()
        person = {"member_id": people[i % len(people)]}
        await create(
            "events",
            {**person, "event_type": "appointment", "scheduled_for": day, "title": f"Check-up {i}"},
        )
        await create(
            "supplements",
            {**person, "name": f"Vitamin {i}", "frequency": "daily", "started_on": day},
        )
        results = [
            {"analyte": "ldl", "value": 2.0, "unit": "mmol/L", "ref_high": 3.0},
            {"analyte": "hdl", "value": 1.5, "unit": "mmol/L", "ref_low": 1.0},
        ]
        await create(
            "lab-panels",
            {
                **person,
                "panel_type": "lipid",
                "panel_name": f"Lipid panel {i}",
                "collected_on": day,
                "results": results,
            },
        )


@pytest.mark.asyncio
async def test_main_page_reads_cost_what_they_did(rclient, monkeypatch):
    token, unit_id, self_id = await _ctx(rclient, "read-cost@example.com")
    today = datetime.datetime.now(datetime.UTC).date()
    await _fill(rclient, token, unit_id, self_id, today)

    def window(ends_days_ago: int) -> dict[str, str]:
        end = datetime.datetime.combine(today, datetime.time(), datetime.UTC)
        end -= datetime.timedelta(days=ends_days_ago)
        start = end - datetime.timedelta(days=DAYS)
        return {"start": start.isoformat(), "end": end.isoformat()}

    summary = {"tz": "UTC", "hist_bins": 12, "agp_slots": 0}
    days = {
        "start": (today - datetime.timedelta(days=DAYS)).isoformat(),
        "end": (today + datetime.timedelta(days=1)).isoformat(),
    }
    # Home's reads that grow with the record, then the Measurements page's.
    reads = {
        "me": ("/me", {}),
        "members": ("members", {}),
        "events": ("events", {}),
        "supplements": ("supplements", {}),
        "lab panels": ("lab-panels", {}),
        "audit log": ("audit", {"view": "recent_changes", "limit": 6}),
        "latest readings": (
            "measurements/latest",
            {"member_id": self_id, "active_days": 90},
        ),
        "daily readings": ("measurements/daily", {"grain": "day", **days}),
        "this fortnight's summary": ("measurements/summary", {**window(0), **summary}),
        "last fortnight's summary": ("measurements/summary", {**window(DAYS), **summary}),
        "one person's index": ("measurements/index", {"member_id": self_id}),
        "one person's readings": (
            "measurements",
            {"member_id": self_id, "metric_type": "blood_glucose", "max_points": 1000, **window(0)},
        ),
    }

    cost = {}
    for name, (path, params) in reads.items():
        url = path if path.startswith("/") else f"/families/{unit_id}/{path}"
        # The first call fills caches, so only the second is counted.
        for _ in range(2):
            with _counting(monkeypatch) as counts:
                r = await rclient.get(url, params=params, headers=_auth(token))
            assert r.status_code == 200, r.text
        cost[name] = tuple(counts.values())

    moved = [
        f"{name}: {kind} {was} -> {now}"
        for name, counts in cost.items()
        for kind, was, now in zip(SLACK, COST.get(name, (0, 0, 0)), counts, strict=True)
        if abs(now - was) > max(was * ROOM, SLACK[kind])
    ]
    table = "\n".join(f'    "{name}": {counts},' for name, counts in cost.items())
    assert not moved, (
        "The main pages' reads cost more (or much less) than before:\n  "
        + "\n  ".join(moved)
        + "\nIf that is intended, replace COST in tests/test_read_cost.py with these counts and say "
        + f"why in the pull request:\n{table}"
    )
