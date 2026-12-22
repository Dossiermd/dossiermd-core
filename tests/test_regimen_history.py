"""Current-period edits must never select or rewrite a closed historical period."""

import datetime
import io
import json
import os
import uuid
import zipfile
from pathlib import Path

import pytest
from sqlalchemy import select, update

from app import db
from app.api import supplement as api
from app.models.supplement import Supplement, SupplementSpan
from app.services.supplement import compute_adherence, spans_for
from tests.recent_auth_cases import proof_headers
from tests.test_labs import _auth, _ctx


async def _stored_spans(sid):
    async with db.SessionLocal() as session:
        spans = (
            await session.scalars(
                select(SupplementSpan).where(SupplementSpan.supplement_id == uuid.UUID(sid))
            )
        ).all()
        return {
            s.id: (s.started_on.isoformat(), s.ended_on.isoformat() if s.ended_on else None)
            for s in spans
        }


def _clock(monkeypatch, day):
    date = datetime.date.fromisoformat(day)
    monkeypatch.setattr(api, "_today", lambda: date)
    monkeypatch.setattr(
        api, "_now", lambda: datetime.datetime.combine(date, datetime.time(12), tzinfo=datetime.UTC)
    )


async def _three_periods(client, monkeypatch, email):
    token, family, member = await _ctx(client, email)
    _clock(monkeypatch, "2026-01-01")
    created = await client.post(
        f"/families/{family}/supplements",
        headers=_auth(token),
        json={"member_id": member, "name": "Synthetic regimen", "started_on": "2026-01-01"},
    )
    assert created.status_code == 201, created.text
    sid = created.json()["id"]
    url = f"/families/{family}/supplements/{sid}"
    for day, patch in (
        ("2026-03-01", {"active": False}),
        ("2026-08-01", {"active": True}),
        ("2026-09-01", {"active": False}),
        ("2026-10-13", {"active": True}),
    ):
        _clock(monkeypatch, day)
        edited = await client.patch(url, headers=_auth(token), json=patch)
        assert edited.status_code == 200, edited.text
    assert edited.json()["spans"] == [
        {"started_on": "2026-01-01", "ended_on": "2026-03-01"},
        {"started_on": "2026-08-01", "ended_on": "2026-09-01"},
        {"started_on": "2026-10-13", "ended_on": None},
    ]
    return token, family, sid, url, edited.json()


@pytest.mark.asyncio
async def test_end_only_clear_after_reactivation_does_not_move_current_start(client, monkeypatch):
    token, _, sid, url, original = await _three_periods(
        client, monkeypatch, "end-clear-period@example.com"
    )
    edited = await client.patch(url, headers=_auth(token), json={"ended_on": None})
    assert edited.status_code == 200, edited.text
    assert edited.json()["spans"] == original["spans"]
    before = await _stored_spans(sid)
    historical = {key: value for key, value in before.items() if value[1] is not None}
    cleared = await client.patch(url, headers=_auth(token), json={"started_on": None})
    assert cleared.status_code == 200, cleared.text
    assert await _stored_spans(sid) == historical


SEQUENCES = [
    (
        "active_echo",
        [
            ("2026-10-13", {"is_course": True, "ended_on": "2026-11-01"}),
            ("2026-10-13", {"active": True}),
            ("2026-10-13", {"started_on": None}),
        ],
    ),
    ("end_then_start", [("2026-10-13", {"ended_on": None}), ("2026-10-13", {"started_on": None})]),
    (
        "backdated_open",
        [("2026-10-13", {"started_on": "2025-12-01"}), ("2026-10-13", {"started_on": None})],
    ),
    (
        "finite",
        [
            ("2026-10-13", {"is_course": True, "ended_on": "2026-11-01"}),
            ("2026-10-13", {"started_on": None}),
        ],
    ),
    (
        "backdated_finite",
        [
            (
                "2026-10-13",
                {"is_course": True, "ended_on": "2026-11-01", "started_on": "2025-12-01"},
            ),
            ("2026-10-13", {"ended_on": None}),
            ("2026-10-13", {"started_on": None}),
        ],
    ),
    (
        "backdated_closed",
        [
            ("2026-10-20", {"active": False, "ended_on": "2026-10-20"}),
            ("2026-10-20", {"started_on": "2025-12-01"}),
            ("2026-10-20", {"started_on": None}),
        ],
    ),
    (
        "closed_end_clear",
        [
            ("2026-10-20", {"active": False, "ended_on": "2026-10-20"}),
            ("2026-10-20", {"ended_on": None}),
            ("2026-10-20", {"started_on": None}),
        ],
    ),
    (
        "clear_then_new",
        [
            ("2026-10-13", {"started_on": None}),
            ("2026-10-13", {"ended_on": None}),
            ("2026-10-13", {"is_course": False}),
            ("2026-10-14", {"started_on": "2026-10-14"}),
        ],
    ),
    (
        "clear_then_restart",
        [
            ("2026-10-13", {"started_on": None}),
            ("2026-10-20", {"active": False}),
            ("2026-10-21", {"active": True}),
            ("2026-10-21", {"ended_on": None}),
            ("2026-10-21", {"started_on": None}),
        ],
    ),
    (
        "paused_save",
        [
            ("2026-10-14", {"active": False}),
            ("2026-10-20", {"active": False}),
            ("2026-10-20", {"started_on": None}),
        ],
    ),
    (
        "finite_pause",
        [
            ("2026-10-13", {"is_course": True, "ended_on": "2026-11-01"}),
            ("2026-10-14", {"active": False}),
            ("2026-10-20", {"started_on": None}),
        ],
    ),
    (
        "restart_echoed_flags",
        [
            ("2026-10-14", {"active": False}),
            ("2026-10-20", {"active": True, "is_course": False}),
            ("2026-10-20", {"started_on": None}),
        ],
    ),
    (
        "paused_echoed_course",
        [
            ("2026-10-14", {"active": False}),
            ("2026-10-20", {"active": False, "is_course": False}),
            ("2026-10-20", {"started_on": None}),
        ],
    ),
    (
        "early_backdated_stop",
        [
            (
                "2026-10-13",
                {"is_course": True, "ended_on": "2026-11-01", "started_on": "2025-12-01"},
            ),
            ("2026-10-14", {"active": False, "ended_on": "2026-06-01"}),
            ("2026-10-20", {"started_on": None}),
        ],
    ),
    (
        "planned_end_matches_history",
        [
            (
                "2026-10-13",
                {"is_course": True, "ended_on": "2026-09-01", "started_on": "2025-12-01"},
            ),
            ("2026-10-14", {"active": False}),
            ("2026-10-20", {"started_on": None}),
        ],
    ),
]


def _daily_ratio(start, end, spans, taken, today, window):
    if start is None:
        return None
    first = max(datetime.date.fromisoformat(start), today - datetime.timedelta(days=window - 1))
    last = min(datetime.date.fromisoformat(end), today) if end else today
    days = {
        day
        for day in (
            (first + datetime.timedelta(days=i)).isoformat() for i in range((last - first).days + 1)
        )
        if not spans or any(s["started_on"] <= day and day <= (s["ended_on"] or day) for s in spans)
    }
    # Today's dose is not missed until the day is over.
    expected = len(days) - (today.isoformat() in days and today.isoformat() not in taken)
    if expected < 3:
        return None
    return sum(day in days for day in taken) / expected


async def _check_snapshot(client, token, family, sid, out, today, sequence):
    taken = ["2026-10-11", "2026-10-12", "2026-10-13"]
    want = _daily_ratio(out["started_on"], out["ended_on"], out["spans"], taken, today, 30)
    assert (
        out["adherence_30d"] == pytest.approx(want)
        if want is not None
        else out["adherence_30d"] is None
    )
    async with db.SessionLocal() as session:
        supp = await session.get(Supplement, uuid.UUID(sid))
        spans = await spans_for(session, supp)
        counts = {datetime.date.fromisoformat(day): 1 for day in taken}
        assert compute_adherence(supp, counts, today, spans=spans) == out["adherence_30d"]
    archive = await client.get(
        f"/families/{family}/archive", headers=await proof_headers(client, _auth(token), family)
    )
    assert archive.status_code == 200, archive.text
    with zipfile.ZipFile(io.BytesIO(archive.content)) as zf:
        rows = json.loads(zf.read("data/supplements.json"))
        exported = next(row for row in rows if row["id"] == sid)
        manifest = json.loads(zf.read("manifest.json"))
    assert [{k: sp[k] for k in ("started_on", "ended_on")} for sp in exported["spans"]] == out[
        "spans"
    ]
    assert exported["started_on"] == out["started_on"]
    assert exported["ended_on"] == out["ended_on"]
    exported_on = datetime.date.fromisoformat(manifest["created_at"][:10])
    days = (
        (exported_on - datetime.date.fromisoformat(out["started_on"])).days + 1
        if out["started_on"]
        else 30
    )
    archive_ratio = _daily_ratio(
        out["started_on"], out["ended_on"], out["spans"], taken, exported_on, max(days, 1)
    )
    async with db.SessionLocal() as session:
        supp = await session.get(Supplement, uuid.UUID(sid))
        assert (
            compute_adherence(
                supp,
                counts,
                exported_on,
                spans=spans,
                window=max(days, 1),
            )
            == archive_ratio
        )
    # Optional vectors let the read-only host probe execute the actual viewer helpers too.
    target = os.environ.get("DM_Q3B_VIEWER_VECTORS")
    if target:
        with Path(target).open("a") as file:
            file.write(
                json.dumps(
                    {
                        "sequence": sequence,
                        "row": exported,
                        "taken": taken,
                        "today": today.isoformat(),
                        "window_start": (today - datetime.timedelta(days=29)).isoformat(),
                        "server_ratio": want,
                        "exported_on": exported_on.isoformat(),
                        "archive_ratio": archive_ratio,
                    }
                )
                + "\n"
            )


@pytest.mark.asyncio
@pytest.mark.parametrize(("sequence", "steps"), SEQUENCES, ids=[s[0] for s in SEQUENCES])
async def test_lifecycle_table_preserves_historical_ids_dates_archive_and_adherence(
    client, monkeypatch, sequence, steps
):
    token, family, sid, url, out = await _three_periods(
        client, monkeypatch, f"history-{sequence}@example.com"
    )
    for day in ("2026-10-11", "2026-10-12", "2026-10-13"):
        logged = await client.post(f"{url}/log", headers=_auth(token), json={"taken_on": day})
        assert logged.status_code == 201, logged.text
    current = next(key for key, dates in (await _stored_spans(sid)).items() if dates[1] is None)
    was_active = True
    for day, patch in steps:
        before = await _stored_spans(sid)
        protected = {key: dates for key, dates in before.items() if key != current}
        _clock(monkeypatch, day)
        response = await client.patch(url, headers=_auth(token), json=patch)
        assert response.status_code == 200, response.text
        out = response.json()
        after = await _stored_spans(sid)
        assert {key: after[key] for key in protected} == protected
        removed = before.keys() - after.keys()
        assert removed == (
            {current} if patch.get("started_on", "omitted") is None and current else set()
        )
        added = after.keys() - before.keys()
        if patch.get("active") is True and not was_active:
            if current is not None and before[current][1] is not None:
                assert after[current] == before[current]
            assert len(added) == 1
            current = added.pop()
        elif patch.get("started_on", "omitted") is None:
            current = None
        elif current is None and patch.get("started_on"):
            assert len(added) == 1
            current = added.pop()
        elif current is not None and "started_on" not in patch:
            assert after[current][0] == before[current][0]
            if not was_active and "ended_on" not in patch:
                assert after[current] == before[current]
        was_active = out["active"]
        if patch.get("active") is True and current is not None:
            assert after[current][1] is None
        await _check_snapshot(
            client, token, family, sid, out, datetime.date.fromisoformat(day), sequence
        )


@pytest.mark.asyncio
async def test_ambiguous_legacy_creation_order_preserves_every_closed_period(client, monkeypatch):
    token, _, sid, url, _ = await _three_periods(client, monkeypatch, "legacy-span-tie@example.com")
    async with db.SessionLocal() as session:
        await session.execute(
            update(SupplementSpan)
            .where(SupplementSpan.supplement_id == uuid.UUID(sid))
            .values(created_at=datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC))
        )
        await session.commit()
    response = await client.patch(
        url,
        headers=_auth(token),
        json={
            "started_on": "2025-12-01",
            "is_course": True,
            "ended_on": "2026-11-01",
        },
    )
    assert response.status_code == 200, response.text
    _clock(monkeypatch, "2026-06-01")
    # A summary without an end matches no recorded period.
    response = await client.patch(
        url, headers=_auth(token), json={"active": False, "ended_on": None}
    )
    assert response.status_code == 200, response.text
    before = await _stored_spans(sid)
    response = await client.patch(url, headers=_auth(token), json={"started_on": None})
    assert response.status_code == 409, response.text
    assert await _stored_spans(sid) == before
