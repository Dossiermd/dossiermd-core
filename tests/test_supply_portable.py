"""Medication supply rides the portable archive and the encrypted backup.

The archive carries each tracked item's settings and its as-of-export ``supply`` snapshot,
plus the ledger nested as ``stock_events``. Import keeps every entry's ``recorded_at`` and
then writes ONE ``rebase`` at the snapshot's quantity: the re-created doses are stamped with
the import's own instant, so without it they would all count as taken after the last count.
A backup restore copies rows as they are, so the derivation holds with no rebase."""

from __future__ import annotations

import datetime as dt
import io
import json
import uuid
import zipfile

import pytest
from sqlalchemy import select, update

import app.db as _appdb
from app.models.supplement import Supplement, SupplementIntake, SupplementStockEvent
from app.schemas import SupplementOut
from app.security.principal import Principal
from tests.account_acceptance import valid_acceptance
from tests.recent_auth_cases import proof_headers
from tests.test_supply_api import TABLETS, _backdate_ledger, _create, _events
from tests.test_viewer_emit import shard_payload


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, email: str) -> tuple[str, str, str, str]:
    """(token, unit id, self member id, recovery code)."""
    reg = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert reg.status_code == 201, reg.text
    token, recovery = reg.json()["access_token"], reg.json()["recovery_code"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    me = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, me, recovery


async def _tracked_item(client, token, unit_id, me, name, **body) -> str:
    created = await _create(client, token, unit_id, me, name=name, supply=TABLETS, **body)
    assert created.status_code == 201, created.text
    sid = created.json()["id"]
    await _backdate_ledger(sid)  # the doses and the refill below sort after the count
    return sid


async def _log_doses(client, token, unit_id, sid, n: int) -> None:
    for _ in range(n):
        resp = await client.post(
            f"/families/{unit_id}/supplements/{sid}/log",
            json={"taken_on": dt.date.today().isoformat()},
            headers=_auth(token),
        )
        assert resp.status_code == 201, resp.text


async def _refill(client, token, unit_id, sid, quantity: float) -> None:
    resp = await client.post(
        f"/families/{unit_id}/supplements/{sid}/stock",
        json={"kind": "refill", "quantity": quantity},
        headers=_auth(token),
    )
    assert resp.status_code == 200, resp.text


async def _by_name(client, token, unit_id) -> dict[str, dict]:
    resp = await client.get(
        f"/families/{unit_id}/supplements",
        params={"include_inactive": "true"},
        headers=_auth(token),
    )
    assert resp.status_code == 200, resp.text
    return {row["name"]: row for row in resp.json()}


async def _archive(client, token, unit_id) -> bytes:
    resp = await client.get(
        f"/families/{unit_id}/archive",
        headers=await proof_headers(client, _auth(token), unit_id),
    )
    assert resp.status_code == 200, resp.text
    return resp.content


async def _import(client, token, unit_id, archive: bytes):
    return await client.post(
        f"/families/{unit_id}/archive/import",
        files={"file": ("archive.zip", archive, "application/zip")},
        headers=_auth(token),
    )


def _rewrite_supplements(archive: bytes, edit) -> bytes:
    """The archive with ``edit`` applied to every row of ``data/supplements.json``."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(archive)) as src, zipfile.ZipFile(out, "w") as dst:
        for name in src.namelist():
            body = src.read(name)
            if name == "data/supplements.json":
                rows = json.loads(body)
                for row in rows:
                    edit(row)
                body = json.dumps(rows).encode()
            dst.writestr(name, body)
    return out.getvalue()


def _utc(at: dt.datetime) -> dt.datetime:
    return at.replace(tzinfo=dt.UTC) if at.tzinfo is None else at.astimezone(dt.UTC)


def _ledger_key(entries) -> list[tuple[str, float, dt.datetime]]:
    return sorted((kind, float(q), _utc(at)) for kind, q, at in entries)


def _entry(row: dict, kind: str) -> dict:
    """The row's first archived ledger entry of ``kind``."""
    return next(e for e in row["stock_events"] if e["kind"] == kind)


async def _dose_after(client, token, unit_id, sid, at: dt.datetime) -> None:
    """Log one dose, stamped a second after ``at``: SQLite's clock has one-second resolution,
    so a dose logged now could otherwise tie with an import's rebase."""
    await _log_doses(client, token, unit_id, sid, 1)
    async with _appdb.SessionLocal() as session:
        newest = max(
            await session.scalars(
                select(SupplementIntake).where(SupplementIntake.supplement_id == uuid.UUID(sid))
            ),
            key=lambda i: (_utc(i.created_at), str(i.id)),
        )
        await session.execute(
            update(SupplementIntake)
            .where(SupplementIntake.id == newest.id)
            .values(created_at=at + dt.timedelta(seconds=1))
        )
        await session.commit()


def _rebase_at(history) -> dt.datetime:
    (at,) = [_utc(at) for kind, _, at in history if kind == "rebase"]
    return at


@pytest.mark.asyncio
async def test_archive_round_trip_preserves_on_hand_via_rebase(client):
    token, unit_id, me, _ = await _register(client, "supply-archive-src@example.com")
    sid = await _tracked_item(client, token, unit_id, me, "Metformin")
    await _refill(client, token, unit_id, sid, 5)
    # Recorded a minute ago, not in the second the import may run in (SQLite's clock has
    # one-second resolution, and an entry later than the import is clamped below it).
    await _backdate_ledger(sid, minutes=1)
    await _log_doses(client, token, unit_id, sid, 12)
    # The archive is a copy of record: a "Keep private" item rides it with its supply too.
    await _tracked_item(client, token, unit_id, me, "Private pill", exclude_from_processing=True)
    source = await _by_name(client, token, unit_id)
    assert source["Metformin"]["supply"]["on_hand"] == 23  # 30 + 5 - 12
    assert source["Private pill"]["supply"]["on_hand"] == 30
    source_ledger = _ledger_key(await _events(sid))
    assert [kind for kind, _, _ in source_ledger] == ["count", "dose_size", "refill"]

    archive = await _archive(client, token, unit_id)
    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        rows = {row["name"]: row for row in json.loads(z.read("data/supplements.json"))}
    row = rows["Metformin"]
    assert row["supply"] == source["Metformin"]["supply"]  # the snapshot the list showed
    assert (
        _ledger_key(
            (e["kind"], e["quantity"], dt.datetime.fromisoformat(e["recorded_at"]))
            for e in row["stock_events"]
        )
        == source_ledger
    )
    assert all(set(e) == {"kind", "quantity", "unit", "recorded_at"} for e in row["stock_events"])
    assert rows["Private pill"]["exclude_from_processing"] is True
    assert rows["Private pill"]["supply"]["on_hand"] == 30

    token2, unit2, _, _ = await _register(client, "supply-archive-dst@example.com")
    imported = await _import(client, token2, unit2, archive)
    assert imported.status_code == 200, imported.text
    # Three entries kept for Metformin and two for the private item, plus one rebase each.
    assert imported.json()["counts"]["supplement_stock_events"] == 7

    target = await _by_name(client, token2, unit2)
    moved = target["Metformin"]["supply"]
    assert moved["on_hand"] == 23
    assert moved["status"] == source["Metformin"]["supply"]["status"]
    for key in ("unit", "per_dose", "pack_size", "warn_days", "warn_left", "as_needed"):
        assert moved[key] == source["Metformin"]["supply"][key], key
    assert target["Private pill"]["supply"]["on_hand"] == 30
    assert target["Private pill"]["exclude_from_processing"] is True
    new_sid = target["Metformin"]["id"]

    history = _ledger_key(await _events(new_sid))
    rebases = [entry for entry in history if entry[0] == "rebase"]
    assert len(rebases) == 1 and rebases[0][1] == 23
    assert [entry for entry in history if entry[0] != "rebase"] == source_ledger
    async with _appdb.SessionLocal() as session:
        intakes = list(
            await session.scalars(
                select(SupplementIntake).where(SupplementIntake.supplement_id == uuid.UUID(new_sid))
            )
        )
        assert len(intakes) == 12
        # The re-created doses tie with (or precede) the rebase, so none is subtracted again.
        assert all(_utc(i.created_at) <= rebases[0][2] for i in intakes)
        assert (await session.get(Supplement, uuid.UUID(new_sid))).tracks_supply is True

    # A dose logged in the new family after the import counts against the rebased supply.
    await _dose_after(client, token2, unit2, new_sid, rebases[0][2])
    assert (await _by_name(client, token2, unit2))["Metformin"]["supply"]["on_hand"] == 22


@pytest.mark.asyncio
async def test_round_trip_keeps_the_dose_size_history(client):
    """A dose-size change (1 -> 2) before export rides the ledger: after import, a new dose
    uses the size in force, 2."""
    token, unit_id, me, _ = await _register(client, "supply-size-src@example.com")
    sid = await _tracked_item(client, token, unit_id, me, "Metformin")
    changed = await client.patch(
        f"/families/{unit_id}/supplements/{sid}",
        json={"supply": {"unit": "tablet", "per_dose": 2}},
        headers=_auth(token),
    )
    assert changed.status_code == 200, changed.text
    await _backdate_ledger(sid, minutes=1)  # not in the second the import may run in
    assert (await _by_name(client, token, unit_id))["Metformin"]["supply"]["per_dose"] == 2

    token2, unit2, _, _ = await _register(client, "supply-size-dst@example.com")
    imported = await _import(client, token2, unit2, await _archive(client, token, unit_id))
    assert imported.status_code == 200, imported.text
    moved = (await _by_name(client, token2, unit2))["Metformin"]
    assert (moved["supply"]["per_dose"], moved["supply"]["on_hand"]) == (2, 30)
    history = await _events(moved["id"])
    assert sorted(q for kind, q, _ in history if kind == "dose_size") == [1.0, 2.0]

    await _dose_after(client, token2, unit2, moved["id"], _rebase_at(history))
    assert (await _by_name(client, token2, unit2))["Metformin"]["supply"]["on_hand"] == 28


@pytest.mark.asyncio
async def test_a_supply_above_100000_survives_a_second_round_trip(client):
    """A count and a refill can each reach 100000, so on hand can exceed it. The first import
    writes that on hand as a rebase; re-exporting the imported family and importing it again
    must accept that rebase, which the server wrote, not refuse it as over the count cap."""
    token, unit_id, me, _ = await _register(client, "supply-big-src@example.com")
    big = {**TABLETS, "on_hand": 100000}
    sid = (await _create(client, token, unit_id, me, name="Metformin", supply=big)).json()["id"]
    await _backdate_ledger(sid)
    await _refill(client, token, unit_id, sid, 50000)
    await _backdate_ledger(sid, minutes=1)  # not in the second the import may run in
    assert (await _by_name(client, token, unit_id))["Metformin"]["supply"]["on_hand"] == 150000

    token2, unit2, _, _ = await _register(client, "supply-big-mid@example.com")
    first = await _import(client, token2, unit2, await _archive(client, token, unit_id))
    assert first.status_code == 200, first.text
    moved = (await _by_name(client, token2, unit2))["Metformin"]
    assert moved["supply"]["on_hand"] == 150000
    await _backdate_ledger(moved["id"], minutes=1)

    token3, unit3, _, _ = await _register(client, "supply-big-dst@example.com")
    second = await _import(client, token3, unit3, await _archive(client, token2, unit2))
    assert second.status_code == 200, second.text
    again = (await _by_name(client, token3, unit3))["Metformin"]
    assert again["supply"]["on_hand"] == 150000
    assert sorted(q for kind, q, _ in await _events(again["id"]) if kind == "rebase") == [
        150000.0,
        150000.0,
    ]


@pytest.mark.asyncio
async def test_archive_without_a_count_imports_tracked_and_needs_one(client):
    """A tracked item whose counts were all removed exports ``on_hand`` null: it imports
    tracked, with no rebase, and still needs a count."""
    token, unit_id, me, _ = await _register(client, "supply-nocount-src@example.com")
    sid = await _tracked_item(client, token, unit_id, me, "Metformin")
    entries = (
        await client.get(f"/families/{unit_id}/supplements/{sid}/stock", headers=_auth(token))
    ).json()
    (count,) = [e for e in entries if e["kind"] == "count"]
    removed = await client.delete(
        f"/families/{unit_id}/supplements/{sid}/stock/{count['id']}", headers=_auth(token)
    )
    assert removed.status_code == 200, removed.text
    archive = await _archive(client, token, unit_id)
    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        (row,) = json.loads(z.read("data/supplements.json"))
    assert (row["supply"]["on_hand"], row["supply"]["status"]) == (None, "needs_count")

    token2, unit2, _, _ = await _register(client, "supply-nocount-dst@example.com")
    imported = await _import(client, token2, unit2, archive)
    assert imported.status_code == 200, imported.text
    assert imported.json()["counts"]["supplement_stock_events"] == 1  # the dose size alone
    moved = (await _by_name(client, token2, unit2))["Metformin"]
    assert moved["supply"]["status"] == "needs_count"
    assert moved["supply"]["on_hand"] is None
    assert [kind for kind, _, _ in await _events(moved["id"])] == ["dose_size"]
    async with _appdb.SessionLocal() as session:
        assert (await session.get(Supplement, uuid.UUID(moved["id"]))).tracks_supply is True


@pytest.mark.asyncio
async def test_imported_entries_after_the_import_are_clamped_below_the_rebase(client):
    """A source clock running ahead can leave a kept count later than the import.
    It is clamped to just before the import's rebase, so the rebase stays the latest count and
    the supply is the snapshot's, not the stale count's. Past entries keep their exact instant."""
    token, unit_id, me, _ = await _register(client, "supply-skew-src@example.com")
    sid = await _tracked_item(client, token, unit_id, me, "Metformin")
    await _log_doses(client, token, unit_id, sid, 7)
    source_ledger = {kind: at for kind, _, at in _ledger_key(await _events(sid))}
    ahead = dt.datetime.now(dt.UTC) + dt.timedelta(hours=1)

    def count_from_the_future(row):
        assert row["supply"]["on_hand"] == 23  # 30 - 7
        for entry in row["stock_events"]:
            if entry["kind"] == "count":
                entry["recorded_at"] = ahead.isoformat()

    archive = _rewrite_supplements(await _archive(client, token, unit_id), count_from_the_future)
    token2, unit2, _, _ = await _register(client, "supply-skew-dst@example.com")
    imported = await _import(client, token2, unit2, archive)
    assert imported.status_code == 200, imported.text

    moved = (await _by_name(client, token2, unit2))["Metformin"]
    assert moved["supply"]["on_hand"] == 23
    history = {kind: at for kind, _, at in _ledger_key(await _events(moved["id"]))}
    assert set(history) == {"count", "dose_size", "rebase"}
    assert history["count"] == history["rebase"] - dt.timedelta(microseconds=1)
    assert history["count"] < ahead
    assert history["dose_size"] == source_ledger["dose_size"]  # in the past: kept exactly


@pytest.mark.asyncio
async def test_clamped_entries_keep_their_order_below_the_rebase(client):
    """Several entries ahead of the import get distinct instants just below the rebase, in
    archive order: two future dose sizes, 1 then 2 (the same instant, so archive position
    decides), stay in that order, and a dose after the import uses 2."""
    token, unit_id, me, _ = await _register(client, "supply-order-src@example.com")
    await _tracked_item(client, token, unit_id, me, "Metformin")
    ahead = (dt.datetime.now(dt.UTC) + dt.timedelta(hours=1)).isoformat()

    def two_future_sizes(row):
        row["supply"]["per_dose"] = 2.0
        _entry(row, "dose_size")["recorded_at"] = ahead  # size 1, first in the archive
        row["stock_events"].append({"kind": "dose_size", "quantity": 2.0, "recorded_at": ahead})

    archive = _rewrite_supplements(await _archive(client, token, unit_id), two_future_sizes)
    token2, unit2, _, _ = await _register(client, "supply-order-dst@example.com")
    imported = await _import(client, token2, unit2, archive)
    assert imported.status_code == 200, imported.text

    moved = (await _by_name(client, token2, unit2))["Metformin"]
    assert moved["supply"]["on_hand"] == 30
    history = await _events(moved["id"])
    rebase_at = _rebase_at(history)
    sizes = sorted((_utc(at), q) for kind, q, at in history if kind == "dose_size")
    assert [q for _, q in sizes] == [1.0, 2.0]
    assert sizes[0][0] == rebase_at - dt.timedelta(microseconds=2)
    assert sizes[1][0] == rebase_at - dt.timedelta(microseconds=1)

    await _dose_after(client, token2, unit2, moved["id"], rebase_at)
    assert (await _by_name(client, token2, unit2))["Metformin"]["supply"]["on_hand"] == 28


async def _stock_rows(client, token, unit_id, sid) -> list[tuple[str, float, str]]:
    resp = await client.get(f"/families/{unit_id}/supplements/{sid}/stock", headers=_auth(token))
    assert resp.status_code == 200, resp.text
    return sorted((e["kind"], e["quantity"], e["unit"]) for e in resp.json())


@pytest.mark.asyncio
async def test_round_trip_keeps_each_entrys_unit(client):
    """Every archived entry carries the unit it was recorded in, and import keeps
    it. The rebase is written in the item's unit."""
    token, unit_id, me, _ = await _register(client, "supply-units-src@example.com")
    sid = await _tracked_item(client, token, unit_id, me, "Metformin")
    await _refill(client, token, unit_id, sid, 5)
    await _backdate_ledger(sid, minutes=2)
    changed = await client.patch(
        f"/families/{unit_id}/supplements/{sid}",
        json={"supply": {"unit": "ml", "per_dose": 1, "on_hand": 200}},
        headers=_auth(token),
    )
    assert changed.status_code == 200, changed.text
    await _backdate_ledger(sid, minutes=1)  # not in the second the import may run in
    archive = await _archive(client, token, unit_id)
    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        (row,) = json.loads(z.read("data/supplements.json"))
    assert sorted((e["kind"], e["unit"]) for e in row["stock_events"]) == [
        ("count", "ml"),
        ("count", "tablet"),
        ("dose_size", "tablet"),
        ("refill", "tablet"),
    ]

    token2, unit2, _, _ = await _register(client, "supply-units-dst@example.com")
    imported = await _import(client, token2, unit2, archive)
    assert imported.status_code == 200, imported.text
    moved = (await _by_name(client, token2, unit2))["Metformin"]
    assert (moved["supply"]["unit"], moved["supply"]["on_hand"]) == ("ml", 200)
    assert await _stock_rows(client, token2, unit2, moved["id"]) == [
        ("count", 30, "tablet"),
        ("count", 200, "ml"),
        ("dose_size", 1, "tablet"),
        ("rebase", 200, "ml"),
        ("refill", 5, "tablet"),
    ]


@pytest.mark.asyncio
async def test_an_entry_without_a_unit_imports_in_the_items_unit(client):
    """An archive written before entries stored their unit has no entry units: each entry reads as the item's
    archived unit."""
    token, unit_id, me, _ = await _register(client, "supply-nounit-src@example.com")
    sid = await _tracked_item(client, token, unit_id, me, "Metformin")
    await _refill(client, token, unit_id, sid, 5)
    await _backdate_ledger(sid, minutes=1)

    def no_units(row):
        for entry in row["stock_events"]:
            del entry["unit"]

    archive = _rewrite_supplements(await _archive(client, token, unit_id), no_units)
    token2, unit2, _, _ = await _register(client, "supply-nounit-dst@example.com")
    imported = await _import(client, token2, unit2, archive)
    assert imported.status_code == 200, imported.text
    moved = (await _by_name(client, token2, unit2))["Metformin"]
    assert {unit for _, _, unit in await _stock_rows(client, token2, unit2, moved["id"])} == {
        "tablet"
    }


def test_ledger_bounds_cover_every_kind():
    from app.export.portable import _LEDGER_BOUNDS
    from app.models.supplement import STOCK_EVENT_KINDS

    assert set(_LEDGER_BOUNDS) == set(STOCK_EVENT_KINDS)


@pytest.mark.asyncio
async def test_archive_without_supply_imports_untracked(client):
    """An archive written before supply tracking has neither key: the item imports untracked
    and no ledger entry is written."""
    token, unit_id, me, _ = await _register(client, "supply-old-src@example.com")
    await _tracked_item(client, token, unit_id, me, "Metformin")
    archive = _rewrite_supplements(
        await _archive(client, token, unit_id),
        lambda row: (row.pop("supply", None), row.pop("stock_events", None)),
    )

    token2, unit2, _, _ = await _register(client, "supply-old-dst@example.com")
    imported = await _import(client, token2, unit2, archive)
    assert imported.status_code == 200, imported.text
    assert imported.json()["counts"]["supplement_stock_events"] == 0
    row = (await _by_name(client, token2, unit2))["Metformin"]
    assert row["supply"] is None
    async with _appdb.SessionLocal() as session:
        supp = await session.get(Supplement, uuid.UUID(row["id"]))
        assert supp.tracks_supply is False
        assert not list(
            await session.scalars(
                select(SupplementStockEvent).where(SupplementStockEvent.family_id == supp.family_id)
            )
        )


@pytest.mark.asyncio
async def test_untracked_item_keeps_its_ledger_as_history(client):
    """Tracking turned off keeps the ledger as history; the archive carries it, and the
    item imports untracked with that history and no rebase."""
    token, unit_id, me, _ = await _register(client, "supply-off-src@example.com")
    sid = await _tracked_item(client, token, unit_id, me, "Metformin")
    off = await client.patch(
        f"/families/{unit_id}/supplements/{sid}", json={"supply": None}, headers=_auth(token)
    )
    assert off.status_code == 200, off.text
    archive = await _archive(client, token, unit_id)
    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        (row,) = json.loads(z.read("data/supplements.json"))
    assert row["supply"] is None
    assert sorted(e["kind"] for e in row["stock_events"]) == ["count", "dose_size"]

    token2, unit2, _, _ = await _register(client, "supply-off-dst@example.com")
    imported = await _import(client, token2, unit2, archive)
    assert imported.status_code == 200, imported.text
    assert imported.json()["counts"]["supplement_stock_events"] == 2
    moved = (await _by_name(client, token2, unit2))["Metformin"]
    assert moved["supply"] is None
    assert sorted(kind for kind, _, _ in await _events(moved["id"])) == ["count", "dose_size"]
    # Each entry kept the unit it was recorded in, though the item has no unit now.
    assert await _stock_rows(client, token2, unit2, moved["id"]) == [
        ("count", 30, "tablet"),
        ("dose_size", 1, "tablet"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "edit",
    [
        lambda row: row["supply"].update(per_dose=0),
        lambda row: row["supply"].update(unit="bucket"),
        lambda row: row["supply"].update(on_hand=-1),
        lambda row: row["supply"].update(on_hand=True),
        lambda row: row.update(supply="30 tablets"),
        lambda row: row["stock_events"][0].update(kind="theft"),
        lambda row: row["stock_events"][0].update(quantity="NaN"),
        lambda row: row["stock_events"][0].update(quantity=float("inf")),
        lambda row: row["stock_events"][0].update(recorded_at="yesterday"),
        lambda row: row.update(stock_events={"kind": "count"}),
        # Per-kind bounds, judged after rounding to the stored 3 decimals.
        lambda row: _entry(row, "dose_size").update(quantity=0),
        lambda row: _entry(row, "dose_size").update(quantity=0.0004),
        lambda row: row["stock_events"].append(
            {"kind": "refill", "quantity": 0, "recorded_at": _entry(row, "count")["recorded_at"]}
        ),
        lambda row: _entry(row, "count").update(quantity=100001),
        # Parses, but its UTC instant falls outside the representable range.
        lambda row: _entry(row, "count").update(recorded_at="0001-01-01T00:00:00+01:00"),
        lambda row: _entry(row, "count").update(recorded_at="9999-12-31T23:59:59-01:00"),
        # An entry's unit, when present, is one of the supply units.
        lambda row: _entry(row, "count").update(unit="bucket"),
        lambda row: _entry(row, "dose_size").update(unit=1),
        lambda row: _entry(row, "count").update(unit=None),  # only an absent key means "item's"
        lambda row: _entry(row, "count").update(unit=""),
        lambda row: _entry(row, "count").update(unit=["tablet"]),
        lambda row: _entry(row, "count").update(unit={"unit": "tablet"}),
        lambda row: _entry(row, "count").update(unit=True),
        # An unhashable kind must be a refusal, never a TypeError (a 500).
        lambda row: _entry(row, "count").update(kind=["count"]),
        lambda row: _entry(row, "count").update(kind={"kind": "count"}),
        lambda row: _entry(row, "count").update(kind=1),
    ],
    ids=[
        "zero-dose",
        "unknown-unit",
        "negative-on-hand",
        "boolean-on-hand",
        "supply-not-object",
        "unknown-kind",
        "string-quantity",
        "infinite-quantity",
        "bad-instant",
        "events-not-list",
        "zero-dose-size",
        "dose-size-rounds-to-zero",
        "zero-refill",
        "count-over-cap",
        "instant-before-utc-range",
        "instant-after-utc-range",
        "unknown-entry-unit",
        "non-string-entry-unit",
        "null-entry-unit",
        "empty-entry-unit",
        "list-entry-unit",
        "object-entry-unit",
        "boolean-entry-unit",
        "list-kind",
        "object-kind",
        "number-kind",
    ],
)
async def test_malformed_supply_is_refused_before_anything_lands(client, edit):
    token, unit_id, me, _ = await _register(client, "supply-bad-src@example.com")
    await _tracked_item(client, token, unit_id, me, "Metformin")
    archive = _rewrite_supplements(await _archive(client, token, unit_id), edit)

    token2, unit2, _, _ = await _register(client, "supply-bad-dst@example.com")
    imported = await _import(client, token2, unit2, archive)
    assert imported.status_code == 422, imported.text
    assert "supply" in imported.json()["detail"]
    assert await _by_name(client, token2, unit2) == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "edit",
    [
        lambda row: row.update(dose="500", dose_unit="mg"),
        lambda row: row.update(dose=True, dose_unit="mg"),
        lambda row: row.update(dose=[500], dose_unit="mg"),
        lambda row: row.update(dose=float("inf"), dose_unit="mg"),
        lambda row: row.update(dose=500, dose_unit=5),
    ],
    ids=["string-dose", "boolean-dose", "list-dose", "infinite-dose", "number-unit"],
)
async def test_an_archived_dose_that_is_not_a_number_is_refused(client, edit):
    """No build ever wrote these: a hand-edited archive. Imported, a ``"500"`` dose made every
    later regimen read of the family fail (and the refill-alert scan skip it daily)."""
    token, unit_id, me, _ = await _register(client, "supply-bad-dose-src@example.com")
    await _tracked_item(client, token, unit_id, me, "Metformin", dose=500, dose_unit="mg")
    archive = _rewrite_supplements(await _archive(client, token, unit_id), edit)

    token2, unit2, _, _ = await _register(client, "supply-bad-dose-dst@example.com")
    imported = await _import(client, token2, unit2, archive)
    assert imported.status_code == 422, imported.text
    assert "dose" in imported.json()["detail"]
    assert await _by_name(client, token2, unit2) == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("dose", "dose_unit"),
    [(0, "mg"), (500, None), (None, "mg")],
    ids=["zero", "no-unit", "no-dose"],
)
async def test_a_legacy_dose_pair_still_imports(client, dose, dose_unit):
    """Rows written before doses were validated (2026-10) can hold a zero dose or half a pair,
    and the live app still reads them; an archive of them must still import, as it was."""
    token, unit_id, me, _ = await _register(client, "supply-old-dose-src@example.com")
    await _tracked_item(client, token, unit_id, me, "Metformin")
    archive = _rewrite_supplements(
        await _archive(client, token, unit_id),
        lambda row: row.update(dose=dose, dose_unit=dose_unit),
    )

    token2, unit2, _, _ = await _register(client, "supply-old-dose-dst@example.com")
    imported = await _import(client, token2, unit2, archive)
    assert imported.status_code == 200, imported.text
    moved = (await _by_name(client, token2, unit2))["Metformin"]
    assert (moved["dose"], moved["dose_unit"]) == (dose, dose_unit)
    assert moved["supply"]["on_hand"] == 30


@pytest.mark.asyncio
async def test_supplement_shard_carries_supply_and_ledger(client):
    """The viewer reads ``row.supply`` (a SupplyOut, so the row still validates against
    SupplementOut) and ``row.stock_events`` (archive-only, never on the in-app API)."""
    token, unit_id, me, _ = await _register(client, "supply-shard@example.com")
    await _tracked_item(client, token, unit_id, me, "Metformin")
    with zipfile.ZipFile(io.BytesIO(await _archive(client, token, unit_id))) as z:
        boot = shard_payload(z.read("viewer/data/boot.js").decode(), "boot")
        (entry,) = [d for d in boot["datasets"] if d["key"] == "supplements"]
        (row,) = [
            r
            for part, name in enumerate(entry["files"])
            for r in shard_payload(z.read(f"viewer/data/{name}").decode(), "supplements", part)[
                "rows"
            ]
        ]
    out = SupplementOut.model_validate(row)
    assert out.supply is not None and out.supply.on_hand == 30
    assert sorted(e["kind"] for e in row["stock_events"]) == ["count", "dose_size"]
    assert "stock_events" not in SupplementOut.model_fields


@pytest.mark.asyncio
@pytest.mark.usefixtures("host_restore_runner")
async def test_backup_restore_preserves_on_hand(client, db_session):
    from app.backup.archive import create_backup_archive, restore_backup_archive
    from app.services.supplement import account_day, list_supplements
    from tests.restore_helpers import restore_in_scope

    token, unit_id, me, recovery = await _register(client, "supply-backup@example.com")
    sid = await _tracked_item(client, token, unit_id, me, "Metformin")
    await _refill(client, token, unit_id, sid, 5)
    await _log_doses(client, token, unit_id, sid, 4)
    expected = (await _by_name(client, token, unit_id))["Metformin"]["supply"]
    assert expected["on_hand"] == 31  # 30 + 5 - 4

    reminder_id = uuid.uuid4()
    async with _appdb.SessionLocal() as session:
        dose = await session.scalar(
            select(SupplementIntake).where(SupplementIntake.supplement_id == uuid.UUID(sid))
        )
        dose.reminder_event_id, dose.reminder_on = reminder_id, dose.taken_on
        await session.commit()
    async with _appdb.SessionLocal() as session:
        source_events = {
            e.id: _utc(e.recorded_at)
            for e in await session.scalars(
                select(SupplementStockEvent).where(
                    SupplementStockEvent.supplement_id == uuid.UUID(sid)
                )
            )
        }
        source_intakes = {
            i.id: (_utc(i.created_at), i.reminder_event_id, i.reminder_on)
            for i in await session.scalars(
                select(SupplementIntake).where(SupplementIntake.supplement_id == uuid.UUID(sid))
            )
        }
        spool, _ = await create_backup_archive(
            session, uuid.UUID(unit_id), Principal.worker("backup")
        )
        await session.commit()
    blob = spool.read()
    spool.close()

    await restore_in_scope(
        restore_backup_archive, db_session, blob, recovery, Principal.worker("restore")
    )
    await db_session.commit()
    restored_events = {
        e.id: _utc(e.recorded_at)
        for e in await db_session.scalars(
            select(SupplementStockEvent).where(SupplementStockEvent.supplement_id == uuid.UUID(sid))
        )
    }
    restored_intakes = {
        i.id: (_utc(i.created_at), i.reminder_event_id, i.reminder_on)
        for i in await db_session.scalars(
            select(SupplementIntake).where(SupplementIntake.supplement_id == uuid.UUID(sid))
        )
    }
    assert restored_events == source_events
    assert restored_intakes == source_intakes
    assert reminder_id in {origin for _, origin, _ in restored_intakes.values()}
    # The day basis the GET used: the caller's account zone.
    account_tz = (await client.get("/me", headers=_auth(token))).json().get("timezone")
    now = dt.datetime.now(dt.UTC)
    (restored,) = await list_supplements(
        db_session,
        uuid.UUID(unit_id),
        None,
        True,
        Principal.worker("verify"),
        account_day(account_tz, now, now.date()),
        now=now,
        account_tz=account_tz,
    )
    assert restored.supply is not None
    assert restored.supply.model_dump(mode="json") == expected
