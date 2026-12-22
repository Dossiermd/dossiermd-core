"""Archive period identity and dated adherence must survive real API writes."""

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
from app.models.supplement import Supplement, SupplementSpan
from app.security.principal import Principal
from app.services.caregiver import (
    _recent_adherence,
    caregiver_overview,
    find_adherence_drops,
    members_needing_attention,
)
from tests.recent_auth_cases import proof_headers
from tests.restore_helpers import restore_in_scope
from tests.test_labs import _auth, _ctx
from tests.test_regimen_history import _clock, _stored_spans, _three_periods


def _old_archive(blob):
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(blob)) as src, zipfile.ZipFile(out, "w") as dst:
        for name in src.namelist():
            data = src.read(name)
            if name == "data/supplements.json":
                rows = json.loads(data)
                for row in rows:
                    for span in row["spans"]:
                        span.pop("ordinal", None)
                        span.pop("creation_group", None)
                data = json.dumps(rows).encode()
            dst.writestr(name, data)
    return out.getvalue()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "paused", [False, True, "implicit"], ids=["finite", "paused", "implicit-paused"]
)
@pytest.mark.parametrize("legacy", [False, True], ids=["ordered", "old-array-order"])
@pytest.mark.parametrize(
    "patch",
    [{"ended_on": None}, {"started_on": None}, {"started_on": "2026-10-15"}],
    ids=["end-clear", "start-clear", "start-edit"],
)
async def test_multi_period_archive_edits_target_only_current_period(
    client, monkeypatch, paused, legacy, patch
):
    token, family, _, url, _ = await _three_periods(
        client, monkeypatch, f"archive-{uuid.uuid4()}@example.com"
    )
    start = "2026-10-13" if legacy else "2025-12-01"
    edit = {"started_on": start, "is_course": True, "ended_on": "2026-11-01"}
    if paused == "implicit":
        _clock(monkeypatch, "2026-10-20")
        edit = {"started_on": start, "active": False}
    elif paused:
        edit.update(active=False, ended_on="2026-10-20")
    response = await client.patch(url, headers=_auth(token), json=edit)
    assert response.status_code == 200, response.text
    response = await client.get(
        f"/families/{family}/archive", headers=await proof_headers(client, _auth(token), family)
    )
    assert response.status_code == 200, response.text
    blob = _old_archive(response.content) if legacy else response.content
    if not legacy:
        with zipfile.ZipFile(io.BytesIO(blob)) as zf:
            exported = json.loads(zf.read("data/supplements.json"))[0]["spans"]
        assert sorted(sp["ordinal"] for sp in exported) == [0, 1, 2]
        assert next(sp for sp in exported if sp["started_on"] == start)["ordinal"] == 2
    dest_token, dest_family, _ = await _ctx(client, f"import-{uuid.uuid4()}@example.com")
    response = await client.post(
        f"/families/{dest_family}/archive/import",
        headers=_auth(dest_token),
        files={"file": ("archive.zip", blob, "application/zip")},
    )
    assert response.status_code == 200, response.text
    rows = await client.get(
        f"/families/{dest_family}/supplements",
        headers=_auth(dest_token),
        params={"include_inactive": True},
    )
    sid = rows.json()[0]["id"]
    before = await _stored_spans(sid)
    current = next(key for key, dates in before.items() if dates[0] == start)
    historical = {key: dates for key, dates in before.items() if key != current}
    response = await client.patch(
        f"/families/{dest_family}/supplements/{sid}", headers=_auth(dest_token), json=patch
    )
    assert response.status_code == 200, response.text
    after = await _stored_spans(sid)
    assert {key: after[key] for key in historical} == historical
    if "started_on" in patch and patch["started_on"] is None:
        assert after == historical
    else:
        assert after.keys() == before.keys()
        # Clearing the end does not reopen a stopped item: only reactivating does.
        end = before[current][1] if paused else patch.get("ended_on", before[current][1])
        assert after[current] == (patch.get("started_on", start), end)
    async with db.SessionLocal() as session:
        spans = (
            await session.scalars(
                select(SupplementSpan).where(SupplementSpan.supplement_id == uuid.UUID(sid))
            )
        ).all()
        assert len({span.created_at for span in spans}) == len(spans)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tie", ["matching_end", "latest_start", "no_matching_end", "duplicate_bounds"]
)
async def test_tied_periods_use_summary_end_or_refuse_atomic_date_edit(client, monkeypatch, tie):
    ambiguous = tie in {"no_matching_end", "duplicate_bounds"}
    token, _, sid, url, _ = await _three_periods(
        client, monkeypatch, f"tie-{uuid.uuid4()}@example.com"
    )
    response = await client.patch(
        url, headers=_auth(token), json={"is_course": True, "ended_on": "2026-11-01"}
    )
    assert response.status_code == 200, response.text
    async with db.SessionLocal() as session:
        await session.execute(
            update(SupplementSpan)
            .where(SupplementSpan.supplement_id == uuid.UUID(sid))
            .values(created_at=datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC))
        )
        if tie == "no_matching_end":
            supp = await session.get(Supplement, uuid.UUID(sid))
            supp.ended_on = datetime.date(2026, 12, 1)
        if tie in {"latest_start", "duplicate_bounds"}:
            fields = {"ended_on": datetime.date(2026, 11, 1)}
            if tie == "duplicate_bounds":
                fields["started_on"] = datetime.date(2026, 10, 13)
            await session.execute(
                update(SupplementSpan)
                .where(
                    SupplementSpan.supplement_id == uuid.UUID(sid),
                    SupplementSpan.started_on == datetime.date(2026, 8, 1),
                )
                .values(**fields)
            )
        await session.commit()
    before = await _stored_spans(sid)
    current = next(key for key, dates in before.items() if dates[0] == "2026-10-13")
    response = await client.patch(
        url, headers=_auth(token), json={"started_on": None, "notes": "Synthetic edit"}
    )
    assert response.status_code == (409 if ambiguous else 200), response.text
    if ambiguous:
        assert (
            response.json()["detail"]
            == "We can't identify the current period. Add a new item with the dates you want."
        )
    assert await _stored_spans(sid) == (
        before if ambiguous else {key: dates for key, dates in before.items() if key != current}
    )
    if ambiguous:
        response = await client.get(url.rsplit("/", 1)[0], headers=_auth(token))
        out = response.json()[0]
        assert out["started_on"] == "2026-01-01"
        assert out["notes"] is None


@pytest.mark.pg
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "paused", [False, True, "implicit"], ids=["finite", "paused", "implicit-paused"]
)
@pytest.mark.parametrize("legacy", [False, True], ids=["ordered", "old-array-order"])
@pytest.mark.parametrize(
    "patch",
    [{"ended_on": None}, {"started_on": None}, {"started_on": "2026-10-15"}],
    ids=["end-clear", "start-clear", "start-edit"],
)
async def test_multi_period_import_edit_identity_on_postgres(
    pg_client, monkeypatch, paused, legacy, patch
):
    await test_multi_period_archive_edits_target_only_current_period(
        pg_client, monkeypatch, paused, legacy, patch
    )


@pytest.mark.asyncio
async def test_pre_span_summary_end_edit_materializes_the_matching_period(client, monkeypatch):
    from sqlalchemy import delete

    token, _, sid, url, _ = await _three_periods(client, monkeypatch, "no-span@example.com")
    async with db.SessionLocal() as session:
        await session.execute(
            delete(SupplementSpan).where(SupplementSpan.supplement_id == uuid.UUID(sid))
        )
        supp = await session.get(Supplement, uuid.UUID(sid))
        supp.ended_on = datetime.date(2026, 11, 1)
        await session.commit()
    response = await client.patch(url, headers=_auth(token), json={"ended_on": None})
    assert response.status_code == 200, response.text
    assert list((await _stored_spans(sid)).values()) == [("2026-01-01", None)]


@pytest.mark.asyncio
async def test_ambiguous_history_stays_exportable_but_import_cannot_invent_identity(
    client, monkeypatch
):
    token, family, sid, url, _ = await _three_periods(
        client, monkeypatch, "ambiguous-export@example.com"
    )
    response = await client.patch(
        url, headers=_auth(token), json={"is_course": True, "ended_on": "2026-11-01"}
    )
    assert response.status_code == 200, response.text
    async with db.SessionLocal() as session:
        await session.execute(
            update(SupplementSpan)
            .where(SupplementSpan.supplement_id == uuid.UUID(sid))
            .values(
                started_on=datetime.date(2026, 10, 13),
                ended_on=datetime.date(2026, 11, 1),
                created_at=datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC),
            )
        )
        await session.commit()
    archive = await client.get(
        f"/families/{family}/archive", headers=await proof_headers(client, _auth(token), family)
    )
    assert archive.status_code == 200, archive.text
    with zipfile.ZipFile(io.BytesIO(archive.content)) as zf:
        exported = json.loads(zf.read("data/supplements.json"))[0]
    assert exported["period_order_ambiguous"] is True
    assert len(exported["spans"]) == 3
    dest_token, dest_family, _ = await _ctx(client, "ambiguous-dest@example.com")
    response = await client.post(
        f"/families/{dest_family}/archive/import",
        headers=_auth(dest_token),
        files={"file": ("archive.zip", archive.content, "application/zip")},
    )
    assert response.status_code == 200, response.text
    rows = await client.get(f"/families/{dest_family}/supplements", headers=_auth(dest_token))
    copied = rows.json()[0]
    assert len(copied["spans"]) == 3
    before = await _stored_spans(copied["id"])
    response = await client.patch(
        f"/families/{dest_family}/supplements/{copied['id']}",
        headers=_auth(dest_token),
        json={"started_on": None},
    )
    assert response.status_code == 409, response.text
    assert await _stored_spans(copied["id"]) == before


@pytest.mark.asyncio
async def test_tied_closed_current_reactivation_uses_identity_before_summary_changes(
    client, monkeypatch
):
    token, _, sid, url, _ = await _three_periods(client, monkeypatch, "tied-reactivate@example.com")
    response = await client.patch(
        url, headers=_auth(token), json={"active": False, "ended_on": "2026-10-20"}
    )
    assert response.status_code == 200, response.text
    async with db.SessionLocal() as session:
        await session.execute(
            update(SupplementSpan)
            .where(SupplementSpan.supplement_id == uuid.UUID(sid))
            .values(created_at=datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC))
        )
        await session.commit()
    before = await _stored_spans(sid)
    _clock(monkeypatch, "2026-10-21")
    response = await client.patch(url, headers=_auth(token), json={"active": True})
    assert response.status_code == 200, response.text
    after = await _stored_spans(sid)
    assert {key: after[key] for key in before} == before
    assert len(after) == 4
    assert ("2026-10-21", None) in after.values()


@pytest.mark.asyncio
@pytest.mark.parametrize("ordinal", [None, "2", 0, -1])
async def test_invalid_archive_period_order_is_refused_before_import_writes(
    client, monkeypatch, ordinal
):
    token, family, _, _, _ = await _three_periods(
        client, monkeypatch, f"invalid-order-{uuid.uuid4()}@example.com"
    )
    archive = await client.get(
        f"/families/{family}/archive", headers=await proof_headers(client, _auth(token), family)
    )
    assert archive.status_code == 200, archive.text
    blob = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(archive.content)) as src, zipfile.ZipFile(blob, "w") as dst:
        for name in src.namelist():
            data = src.read(name)
            if name == "data/supplements.json":
                rows = json.loads(data)
                rows[0]["spans"][-1]["ordinal"] = ordinal
                data = json.dumps(rows).encode()
            dst.writestr(name, data)
    dest_token, dest_family, _ = await _ctx(
        client, f"invalid-order-dest-{uuid.uuid4()}@example.com"
    )
    response = await client.post(
        f"/families/{dest_family}/archive/import",
        headers=_auth(dest_token),
        files={"file": ("archive.zip", blob.getvalue(), "application/zip")},
    )
    assert response.status_code == 409, response.text
    rows = await client.get(f"/families/{dest_family}/members", headers=_auth(dest_token))
    assert len(rows.json()) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("paused", [False, True])
async def test_backup_restore_preserves_period_creation_order_and_edit_identity(
    client, db_session, monkeypatch, paused
):
    from app.backup.archive import create_backup_archive, restore_backup_archive
    from app.services.supplement import update_supplement
    from tests.test_scaling_backup import _ctx as backup_ctx

    token, family, member, recovery = await backup_ctx(
        client, f"backup-period-{uuid.uuid4()}@example.com"
    )
    _clock(monkeypatch, "2026-01-01")
    response = await client.post(
        f"/families/{family}/supplements",
        headers=_auth(token),
        json={"member_id": member, "name": "Synthetic regimen", "started_on": "2026-01-01"},
    )
    assert response.status_code == 201, response.text
    sid = response.json()["id"]
    url = f"/families/{family}/supplements/{sid}"
    for day, patch in [
        ("2026-03-01", {"active": False}),
        ("2026-08-01", {"active": True}),
        ("2026-09-01", {"active": False}),
        ("2026-10-13", {"active": True}),
        (
            "2026-10-20",
            {
                "started_on": "2025-12-01",
                "is_course": True,
                "ended_on": "2026-11-01",
                "active": not paused,
            },
        ),
    ]:
        _clock(monkeypatch, day)
        response = await client.patch(url, headers=_auth(token), json=patch)
        assert response.status_code == 200, response.text
    async with db.SessionLocal() as session:
        spans = (
            await session.scalars(
                select(SupplementSpan).where(SupplementSpan.supplement_id == uuid.UUID(sid))
            )
        ).all()
        before = {sp.id: (sp.created_at, sp.started_on, sp.ended_on) for sp in spans}
        current = max(spans, key=lambda sp: sp.created_at).id
        spool, _ = await create_backup_archive(
            session, uuid.UUID(family), Principal.worker("backup")
        )
        blob = spool.read()
        spool.close()
        await session.commit()
    await restore_in_scope(
        restore_backup_archive, db_session, blob, recovery, Principal.worker("restore")
    )
    await db_session.commit()
    spans = (
        await db_session.scalars(
            select(SupplementSpan).where(SupplementSpan.supplement_id == uuid.UUID(sid))
        )
    ).all()
    assert {sp.id: (sp.created_at, sp.started_on, sp.ended_on) for sp in spans} == before
    supp = await db_session.get(Supplement, uuid.UUID(sid))
    await update_supplement(
        db_session,
        supp=supp,
        fields={"started_on": None},
        principal=Principal.worker("test"),
        today=datetime.date(2026, 10, 20),
    )
    await db_session.commit()
    spans = (
        await db_session.scalars(
            select(SupplementSpan).where(SupplementSpan.supplement_id == uuid.UUID(sid))
        )
    ).all()
    assert {sp.id: (sp.created_at, sp.started_on, sp.ended_on) for sp in spans} == {
        key: value for key, value in before.items() if key != current
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("good_dose", [False, True])
async def test_api_and_caregiver_bound_intakes_to_effective_course_dates(
    client, monkeypatch, good_dose
):
    token, family, member = await _ctx(client, f"numerator-{uuid.uuid4()}@example.com")
    _clock(monkeypatch, "2026-10-14")
    response = await client.post(
        f"/families/{family}/supplements",
        headers=_auth(token),
        json={
            "member_id": member,
            "name": "Synthetic course",
            "started_on": "2026-10-10",
            "ended_on": "2026-10-12",
            "is_course": True,
        },
    )
    assert response.status_code == 201, response.text
    sid = response.json()["id"]
    taken = ["2026-10-09", "2026-10-13", "2026-10-15"] + (["2026-10-10"] if good_dose else [])
    for day in taken:
        response = await client.post(
            f"/families/{family}/supplements/{sid}/log",
            headers=_auth(token),
            json={"taken_on": day},
        )
        assert response.status_code == 201, response.text
    response = await client.get(f"/families/{family}/supplements", headers=_auth(token))
    want = 1 / 3 if good_dose else 0
    assert response.json()[0]["adherence_30d"] == pytest.approx(want)
    today = datetime.date(2026, 10, 14)
    async with db.SessionLocal() as session:
        supp = await session.get(Supplement, uuid.UUID(sid))
        recent = await _recent_adherence(session, [supp], today, None, 14)
        assert recent[supp.id][1] == pytest.approx(want)
        # Historical adherence stays scored, but a finished course is outside caregiver coverage.
        assert await members_needing_attention(session, uuid.UUID(family), today) == 0
        overview = await caregiver_overview(
            session, uuid.UUID(family), Principal.worker("test"), today=today
        )
        assert overview.adherence_window_days == 14
        row = next(row for row in overview.members if row.member_id == uuid.UUID(member))
        assert (
            row.supplements_tracked,
            row.supplements_assessed,
            row.supplements_behind,
            row.supplements_unassessed,
        ) == (0, 0, 0, 0)
        assert row.supplement_adherence is None
    archive = await client.get(
        f"/families/{family}/archive", headers=await proof_headers(client, _auth(token), family)
    )
    assert archive.status_code == 200, archive.text
    with zipfile.ZipFile(io.BytesIO(archive.content)) as zf:
        row = json.loads(zf.read("data/supplements.json"))[0]
    if target := os.environ.get("DM_Q3B_VIEWER_VECTORS"):
        with Path(target).open("a") as file:
            file.write(
                json.dumps(
                    {
                        "sequence": "numerator",
                        "row": row,
                        "taken": taken,
                        "today": today.isoformat(),
                        "window_start": "2026-09-15",
                        "server_ratio": want,
                        "exported_on": today.isoformat(),
                        "archive_ratio": want,
                    }
                )
                + "\n"
            )


@pytest.mark.asyncio
async def test_caregiver_drop_does_not_count_after_end_or_future_doses(client, monkeypatch):
    token, family, member = await _ctx(client, "drop-numerator@example.com")
    _clock(monkeypatch, "2026-10-14")
    response = await client.post(
        f"/families/{family}/supplements",
        headers=_auth(token),
        json={
            "member_id": member,
            "name": "Synthetic course",
            "started_on": "2026-10-01",
            "ended_on": "2026-10-12",
            "is_course": True,
        },
    )
    assert response.status_code == 201, response.text
    sid = response.json()["id"]
    for _ in range(7):
        for day in ("2026-10-13", "2026-10-15"):
            response = await client.post(
                f"/families/{family}/supplements/{sid}/log",
                headers=_auth(token),
                json={"taken_on": day},
            )
            assert response.status_code == 201, response.text
    async with db.SessionLocal() as session:
        notes = await find_adherence_drops(
            session, uuid.UUID(family), datetime.date(2026, 10, 14), Principal.worker("test")
        )
        assert len(notes) == 1
        assert str(notes[0].source_record_id) == sid


pytestmark = pytest.mark.usefixtures("host_restore_runner")
