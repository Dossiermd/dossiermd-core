"""Measurement reads are byte-identical before and after the decode-CPU work (perf, 2026-11-12).

Seeds a fixed, mixed corpus (unit aliases, BP pairs, custom series in two units, notes, a
compacted device glucose day), then pins the list, summary (bands + AGP) and daily answers
against ``tests/fixtures/measurement_read_golden_v1.json``. The fixture was written by the
code BEFORE the per-row caching/decrypt changes; any drift in a value, unit, status or
order fails here. Regenerate only for a deliberate output change:
``DM_UPDATE_MEASUREMENT_GOLDEN=1 pytest tests/test_measurement_read_golden.py``.
"""

from __future__ import annotations

import datetime
import json
import os
import uuid
from pathlib import Path

import pytest

from tests.hub_helpers import auth, ctx

GOLDEN = Path(__file__).parent / "fixtures" / "measurement_read_golden_v1.json"
DAY0 = datetime.date(2026, 1, 5)
# Server-minted, per-run or clock-derived fields; everything else must match exactly.
VOLATILE = {
    "id",
    "member_id",
    "source_id",
    "generated_at",
    "created_at",
    "updated_at",
    "built_at",
    "observation_id",
}


def _at(day: int, hour: int, minute: int = 0) -> str:
    return f"{(DAY0 + datetime.timedelta(days=day)).isoformat()}T{hour:02d}:{minute:02d}:00Z"


def _scrub(value):
    if isinstance(value, dict):
        return {k: _scrub(v) for k, v in sorted(value.items()) if k not in VOLATILE}
    if isinstance(value, list):
        return [_scrub(v) for v in value]
    return value


async def _seed(client, token, fid, mid) -> None:
    rows = [
        ("weight", 70.25, None, "kg", None, 0, 7, "after breakfast"),
        ("weight", 155.4, None, "lb", None, 1, 7, None),
        ("weight", 11.1, None, "st", None, 2, 7, None),
        ("blood_pressure", 128, 82, "mmHg", None, 0, 8, None),
        ("blood_pressure", 141, 91, "mmHg", None, 2, 8, "felt dizzy"),
        ("blood_glucose", 104, None, "mg/dL", None, 1, 9, None),
        ("blood_glucose", 6.4, None, "mmol/L", None, 2, 9, None),
        ("temperature", 99.1, None, "°F", None, 1, 10, None),
        ("heart_rate", 64, None, "bpm", None, 0, 11, None),
        ("heart_rate", 71, None, "bpm", None, 1, 11, None),
        ("steps", 8123, None, "steps", None, 1, 23, None),
        ("other", 500, None, "ml", "Water", 0, 12, None),
        ("other", 0.75, None, "l", "Water", 0, 15, None),
        ("other", 3, None, None, "Energy", 1, 12, None),
    ]
    for metric, value, value2, unit, custom, day, hour, notes in rows:
        body: dict = {
            "member_id": str(mid),
            "metric_type": metric,
            "value": value,
            "measured_at": _at(day, hour),
        }
        for key, field in (("value2", value2), ("unit", unit), ("custom_metric", custom)):
            if field is not None:
                body[key] = field
        if notes:
            body["notes"] = notes
        r = await client.post(f"/families/{fid}/measurements", json=body, headers=auth(token))
        assert r.status_code == 201, r.text
    device = [
        {
            "member_id": str(mid),
            "metric_type": "blood_glucose",
            "unit": "mmol/L",
            "value": round(4.6 + (i % 9) * 0.35, 2),
            "measured_at": _at(3 + i // 40, 6 + (i % 40) // 4, (i * 15) % 60),
        }
        for i in range(80)
    ] + [
        # Provider spellings only ingest accepts (the original_unit provenance path).
        {
            "member_id": str(mid),
            "metric_type": "heart_rate",
            "unit": "count/min",
            "value": 58 + i,
            "measured_at": _at(1, 13, i * 5),
        }
        for i in range(6)
    ]
    r = await client.post(
        f"/families/{fid}/measurements/batch",
        json={"source": "device", "measurements": device},
        headers=auth(token),
    )
    assert r.status_code == 201, r.text
    import app.db as _db
    from app.services.measurement_compaction import compact_family

    async with _db.SessionLocal() as session:
        stats = await compact_family(
            # Past the 24 h settle window, as the compaction suite does.
            session,
            fid,
            mode="on",
            now=datetime.datetime.now(datetime.UTC) + datetime.timedelta(hours=25),
        )
    assert stats.chunks_written >= 1


async def _reads(client, token, fid, mid) -> dict:
    start, end = _at(0, 0), _at(6, 0)
    calls = {
        "list": f"/families/{fid}/measurements?start={start}&end={end}",
        "list_member_mp": (
            f"/families/{fid}/measurements?member_id={mid}&start={start}&end={end}&max_points=10"
        ),
        "list_limit": f"/families/{fid}/measurements?start={start}&end={end}&limit=7&offset=2",
        "summary": f"/families/{fid}/measurements/summary?start={start}&end={end}",
        "summary_glucose_bands_agp": (
            f"/families/{fid}/measurements/summary?metric_type=blood_glucose&start={start}"
            f"&end={end}&bands=3.9,10.0&threshold_unit=mmol/L&agp_slots=24&tz=Europe/London"
        ),
        "summary_custom": (
            f"/families/{fid}/measurements/summary?metric_type=other&custom_metric=Water"
            f"&start={start}&end={end}"
        ),
        "daily": (
            f"/families/{fid}/measurements/daily?start={DAY0.isoformat()}"
            f"&end={(DAY0 + datetime.timedelta(days=6)).isoformat()}"
        ),
        "hourly_glucose": (
            f"/families/{fid}/measurements/daily?metric_type=blood_glucose&grain=hour"
            f"&start={DAY0.isoformat()}&end={(DAY0 + datetime.timedelta(days=6)).isoformat()}"
        ),
    }
    out = {}
    for name, path in calls.items():
        r = await client.get(path, headers=auth(token))
        assert r.status_code == 200, (name, r.text)
        out[name] = _scrub(r.json())
    return out


@pytest.mark.asyncio
async def test_measurement_reads_match_the_golden_answers(client):
    token, fid, mid = await ctx(client, f"golden-{uuid.uuid4().hex[:8]}@example.com")
    await _seed(client, token, fid, mid)
    got = await _reads(client, token, fid, mid)
    if os.environ.get("DM_UPDATE_MEASUREMENT_GOLDEN") == "1":
        GOLDEN.write_text(json.dumps(got, indent=1, sort_keys=True) + "\n")
    expected = json.loads(GOLDEN.read_text())
    for name in expected:
        assert got[name] == expected[name], name
    assert set(got) == set(expected)
