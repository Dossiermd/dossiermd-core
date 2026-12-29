"""Medication supply wiring: the settings writes on create/update, the batched list read, the
ledger service calls
the stock routes build on, and the supply-alert clearing."""

from __future__ import annotations

import datetime as dt
import json
import uuid

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import event, select

import app.db as _appdb
from app.models.schedule import Notification
from app.models.supplement import Supplement, SupplementIntake, SupplementStockEvent
from app.security.boundary import open_family_cipher
from app.security.principal import Principal
from tests.test_supplements import _auth, _context

TABLETS = {"unit": "tablet", "per_dose": 1, "on_hand": 30}
READER = Principal.worker("supply-test")
COUNT_REQUIRED = {"code": "supply_count_required", "message": "Enter how many you have now."}


async def _create(client, token, unit_id, me, **body):
    return await client.post(
        f"/families/{unit_id}/supplements",
        json={"member_id": me, "kind": "medication", "name": "Metformin", **body},
        headers=_auth(token),
    )


async def _tracked(client, email, **body):
    token, unit_id, me = await _context(client, email)
    created = await _create(client, token, unit_id, me, supply=TABLETS, **body)
    assert created.status_code == 201, created.text
    await _backdate_ledger(created.json()["id"])  # later writes and doses sort after it
    return token, unit_id, me, created.json()["id"]


async def _patch(client, token, unit_id, sid, body):
    return await client.patch(
        f"/families/{unit_id}/supplements/{sid}", json=body, headers=_auth(token)
    )


async def _listed(client, token, unit_id, sid):
    resp = await client.get(
        f"/families/{unit_id}/supplements",
        params={"include_inactive": "true"},
        headers=_auth(token),
    )
    assert resp.status_code == 200, resp.text
    return next(row for row in resp.json() if row["id"] == sid)


async def _events(sid) -> list[tuple[str, float, dt.datetime]]:
    """The ledger in recorded order, decrypted independently of the service under test."""
    return [(kind, stored["quantity"], at) for kind, stored, at in await _stored(sid)]


async def _stored(sid) -> list[tuple[str, dict, dt.datetime]]:
    """Each ledger entry's decrypted payload (``{"quantity", "unit"}``)."""
    async with _appdb.SessionLocal() as session:
        rows = list(
            await session.scalars(
                select(SupplementStockEvent)
                .where(SupplementStockEvent.supplement_id == uuid.UUID(sid))
                .order_by(SupplementStockEvent.recorded_at, SupplementStockEvent.kind)
            )
        )
        if not rows:
            return []
        async with open_family_cipher(
            session, rows[0].family_id, READER, reason="test ledger", for_write=False
        ) as cipher:
            return [
                (
                    e.kind,
                    json.loads(
                        cipher.decrypt_str(
                            e.quantity_ciphertext, context=e.aad_context("quantity_ciphertext")
                        )
                    ),
                    e.recorded_at,
                )
                for e in rows
            ]


async def _row_and_payload(sid) -> tuple[Supplement, dict]:
    async with _appdb.SessionLocal() as session:
        row = await session.get(Supplement, uuid.UUID(sid))
        async with open_family_cipher(
            session, row.family_id, READER, reason="test payload", for_write=False
        ) as cipher:
            payload = json.loads(
                cipher.decrypt_str(
                    row.payload_ciphertext, context=row.aad_context("payload_ciphertext")
                )
            )
        return row, payload


async def _backdate_ledger(sid, minutes=5):
    """Counted a few minutes ago. The database clock stamps both a ledger entry and an intake
    , and SQLite's has one-second resolution: a dose logged, or a later entry
     written, in the same second as the count would otherwise tie with it."""
    async with _appdb.SessionLocal() as session:
        for e in await session.scalars(
            select(SupplementStockEvent).where(SupplementStockEvent.supplement_id == uuid.UUID(sid))
        ):
            e.recorded_at = e.recorded_at - dt.timedelta(minutes=minutes)
        await session.commit()


async def _restamp(session, supplement_id, at):
    """Pin every ledger entry of an item to ``at`` (service tests with fixed instants)."""
    for e in await session.scalars(
        select(SupplementStockEvent).where(SupplementStockEvent.supplement_id == supplement_id)
    ):
        e.recorded_at = at
    await session.flush()


def _as_utc(at):
    return at.replace(tzinfo=dt.UTC) if at.tzinfo is None else at.astimezone(dt.UTC)


# --- create ------------------------------------------------------------------------------


async def test_create_with_supply_writes_settings_count_and_dose_size(client):
    token, unit_id, me = await _context(client, "supply-create@example.com")
    created = await _create(client, token, unit_id, me, supply=TABLETS)
    assert created.status_code == 201, created.text
    sid = created.json()["id"]
    assert created.json()["supply"]["on_hand"] == 30

    supply = (await _listed(client, token, unit_id, sid))["supply"]
    assert supply["on_hand"] == 30
    assert supply["status"] == "ok"
    assert (supply["unit"], supply["per_dose"], supply["pack_size"]) == ("tablet", 1.0, 30.0)
    assert (supply["warn_days"], supply["warn_left"]) == (7, 5.0)
    assert supply["as_needed"] is False
    assert supply["counted_at"] is not None and supply["last_refill_at"] is None

    events = await _events(sid)
    assert sorted((kind, qty) for kind, qty, _ in events) == [("count", 30.0), ("dose_size", 1.0)]
    assert len({at for *_, at in events}) == 1  # one server instant for both
    row, payload = await _row_and_payload(sid)
    assert row.tracks_supply is True
    assert payload["supply"] == {
        "unit": "tablet",
        "per_dose": 1.0,
        "pack_size": 30.0,
        "warn_days": 7,
        "warn_left": 5.0,
    }


async def test_create_supply_without_on_hand_is_422_supply_count_required(client):
    token, unit_id, me = await _context(client, "supply-nocount@example.com")
    resp = await _create(client, token, unit_id, me, supply={"unit": "tablet", "per_dose": 1})
    assert resp.status_code == 422, resp.text
    assert resp.json()["detail"] == COUNT_REQUIRED
    listed = await client.get(f"/families/{unit_id}/supplements", headers=_auth(token))
    assert listed.json() == []


async def test_create_with_a_zero_count_has_no_default_pack_size(client):
    token, unit_id, me = await _context(client, "supply-zero@example.com")
    created = await _create(
        client, token, unit_id, me, supply={"unit": "tablet", "per_dose": 2, "on_hand": 0}
    )
    assert created.status_code == 201, created.text
    supply = created.json()["supply"]
    assert (supply["pack_size"], supply["warn_left"], supply["status"]) == (None, 10.0, "out")


async def test_create_replay_with_supply_writes_no_second_count(client):
    token, unit_id, me = await _context(client, "supply-replay@example.com")
    headers = {**_auth(token), "Idempotency-Key": "supply-create-key"}
    body = {"member_id": me, "kind": "medication", "name": "Metformin", "supply": TABLETS}
    first = await client.post(f"/families/{unit_id}/supplements", json=body, headers=headers)
    assert first.status_code == 201, first.text
    replay = await client.post(f"/families/{unit_id}/supplements", json=body, headers=headers)
    assert replay.status_code == 201, replay.text
    assert replay.json()["id"] == first.json()["id"]
    assert replay.json()["supply"]["on_hand"] == 30
    assert sorted(kind for kind, *_ in await _events(first.json()["id"])) == ["count", "dose_size"]


async def test_a_create_without_supply_snapshots_no_supply_key(db_session):
    """A create without supply stores exactly the plaintext it stored before supply tracking
    existed, so a receipt from before it still replays; one with supply snapshots it."""
    from app.schemas import SupplementCreate, SupplyIn
    from app.services.supplement import (
        RegimenIntentChanged,
        assert_create_replay,
        create_supplement,
        decrypt_payload,
    )
    from tests.crypto_write_cases import DAY, PRINCIPAL, seed_crypto_family

    seed = await seed_crypto_family(db_session)
    plain = SupplementCreate(member_id=seed.member_id, name="Vitamin D")
    tracked = SupplementCreate(
        member_id=seed.member_id, name="Metformin", supply=SupplyIn(**TABLETS)
    )
    rows = [
        await create_supplement(
            db_session, family_id=seed.family_id, req=req, principal=PRINCIPAL, today=DAY
        )
        for req in (plain, tracked)
    ]
    async with open_family_cipher(
        db_session, seed.family_id, PRINCIPAL, reason="t", for_write=False
    ) as cipher:
        plain_payload, tracked_payload = (decrypt_payload(cipher, row) for row in rows)
    await db_session.commit()
    assert "supply" not in plain_payload and "supply" not in plain_payload["_creation_request"]
    assert tracked_payload["_creation_request"]["supply"]["on_hand"] == 30
    await assert_create_replay(db_session, supp=rows[0], req=plain, principal=PRINCIPAL)
    await assert_create_replay(db_session, supp=rows[1], req=tracked, principal=PRINCIPAL)
    with pytest.raises(RegimenIntentChanged):
        await assert_create_replay(
            db_session,
            supp=rows[0],
            req=plain.model_copy(update={"supply": SupplyIn(unit="tablet", per_dose=1, on_hand=3)}),
            principal=PRINCIPAL,
        )


# --- update ------------------------------------------------------------------------------


async def test_update_null_stops_tracking_and_keeps_events(client):
    token, unit_id, _, sid = await _tracked(client, "supply-stop@example.com")
    edited = await _patch(client, token, unit_id, sid, {"supply": None})
    assert edited.status_code == 200, edited.text
    assert edited.json()["supply"] is None
    assert (await _listed(client, token, unit_id, sid))["supply"] is None
    row, payload = await _row_and_payload(sid)
    assert row.tracks_supply is False and "supply" not in payload
    assert len(await _events(sid)) == 2  # the ledger is kept as history
    # Turning it back on needs a count, like the first time.
    restart = await _patch(
        client, token, unit_id, sid, {"supply": {"unit": "tablet", "per_dose": 1}}
    )
    assert restart.status_code == 422 and restart.json()["detail"] == COUNT_REQUIRED


async def test_update_object_while_untracked_starts_tracking_like_create(client):
    token, unit_id, me = await _context(client, "supply-start@example.com")
    sid = (await _create(client, token, unit_id, me)).json()["id"]
    refused = await _patch(client, token, unit_id, sid, {"supply": {"unit": "ml", "per_dose": 5}})
    assert refused.status_code == 422 and refused.json()["detail"] == COUNT_REQUIRED
    assert await _events(sid) == []
    started = await _patch(
        client, token, unit_id, sid, {"supply": {"unit": "ml", "per_dose": 5, "on_hand": 150}}
    )
    assert started.status_code == 200, started.text
    supply = started.json()["supply"]
    assert (supply["unit"], supply["on_hand"], supply["pack_size"]) == ("ml", 150.0, 150.0)
    assert sorted((k, q) for k, q, _ in await _events(sid)) == [
        ("count", 150.0),
        ("dose_size", 5.0),
    ]


async def test_update_unit_change_without_count_is_422(client):
    token, unit_id, _, sid = await _tracked(client, "supply-unit@example.com")
    refused = await _patch(client, token, unit_id, sid, {"supply": {"unit": "ml", "per_dose": 5}})
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"] == COUNT_REQUIRED
    assert len(await _events(sid)) == 2
    assert (await _row_and_payload(sid))[1]["supply"]["unit"] == "tablet"

    counted = await _patch(
        client, token, unit_id, sid, {"supply": {"unit": "ml", "per_dose": 5, "on_hand": 100}}
    )
    assert counted.status_code == 200, counted.text
    assert (counted.json()["supply"]["unit"], counted.json()["supply"]["on_hand"]) == ("ml", 100.0)
    kinds = [(k, q) for k, q, _ in await _events(sid)]
    assert kinds.count(("count", 100.0)) == 1 and kinds.count(("dose_size", 5.0)) == 1


async def test_update_per_dose_writes_dose_size_event(client):
    token, unit_id, _, sid = await _tracked(client, "supply-dose@example.com")
    edited = await _patch(
        client, token, unit_id, sid, {"supply": {"unit": "tablet", "per_dose": 2}}
    )
    assert edited.status_code == 200, edited.text
    supply = edited.json()["supply"]
    assert (supply["per_dose"], supply["warn_left"], supply["on_hand"]) == (2.0, 10.0, 30.0)
    events = await _events(sid)
    assert [(k, q) for k, q, _ in events if k == "dose_size"] == [
        ("dose_size", 1.0),
        ("dose_size", 2.0),
    ]
    assert [k for k, *_ in events].count("count") == 1  # no count without on_hand
    # The edit dialog re-sends unchanged settings on every save: nothing is written.
    echo = await _patch(client, token, unit_id, sid, {"supply": {"unit": "tablet", "per_dose": 2}})
    assert echo.status_code == 200 and len(await _events(sid)) == len(events)


async def test_a_tracked_update_replaces_every_setting(client):
    """An omitted pack size becomes none and the thresholds take their defaults."""
    token, unit_id, me = await _context(client, "supply-pack@example.com")
    created = await _create(
        client,
        token,
        unit_id,
        me,
        supply={**TABLETS, "pack_size": 60, "warn_days": 10, "warn_left": 3},
    )
    sid = created.json()["id"]
    supply = created.json()["supply"]
    assert (supply["pack_size"], supply["warn_days"], supply["warn_left"]) == (60.0, 10, 3.0)
    edited = await _patch(
        client, token, unit_id, sid, {"supply": {"unit": "tablet", "per_dose": 2}}
    )
    assert edited.status_code == 200, edited.text
    supply = edited.json()["supply"]
    assert (supply["pack_size"], supply["warn_days"], supply["warn_left"]) == (None, 7, 10.0)
    assert (await _row_and_payload(sid))[1]["supply"] == {
        "unit": "tablet",
        "per_dose": 2.0,
        "pack_size": None,
        "warn_days": 7,
        "warn_left": 10.0,
    }


async def test_starting_without_a_count_is_refused_before_any_other_change(db_session):
    """An untracked item's settings without a count are refused up front, before the rest of
    the edit (here a deactivation and a note) touches the row."""
    from app.schemas import SupplementCreate
    from app.services.supplement import create_supplement, update_supplement
    from tests.crypto_write_cases import DAY, PRINCIPAL, seed_crypto_family

    seed = await seed_crypto_family(db_session)
    supp = await create_supplement(
        db_session,
        family_id=seed.family_id,
        req=SupplementCreate(member_id=seed.member_id, name="Metformin"),
        principal=PRINCIPAL,
        today=DAY,
    )
    await db_session.commit()
    with pytest.raises(HTTPException) as refused:
        await update_supplement(
            db_session,
            supp=supp,
            fields={"active": False, "notes": "x", "supply": {"unit": "tablet", "per_dose": 1}},
            principal=PRINCIPAL,
            today=DAY,
        )
    assert (refused.value.status_code, refused.value.detail) == (422, COUNT_REQUIRED)
    assert supp.active is True and supp.tracks_supply is False


async def test_update_with_on_hand_records_a_count(client):
    token, unit_id, _, sid = await _tracked(client, "supply-recount@example.com")
    edited = await _patch(client, token, unit_id, sid, {"supply": {**TABLETS, "on_hand": 12.5}})
    assert edited.status_code == 200, edited.text
    assert edited.json()["supply"]["on_hand"] == 12.5
    assert [q for k, q, _ in await _events(sid) if k == "count"] == [30.0, 12.5]


async def test_supply_in_and_stock_event_in_validate_quantities():
    from app.schemas import StockEventIn, SupplyIn

    with pytest.raises(ValidationError):
        StockEventIn(kind="refill", quantity=0)
    with pytest.raises(ValidationError):
        StockEventIn(kind="refill", quantity=0.0004)  # rounds to nothing
    assert StockEventIn(kind="count", quantity=0).quantity == 0
    with pytest.raises(ValidationError):
        SupplyIn(unit="tablet", per_dose=0.0004)
    with pytest.raises(ValidationError):
        SupplyIn(unit="bottle", per_dose=1)


# --- the list read -----------------------------------------------------------------------


async def test_list_untracked_row_has_null_supply(client):
    token, unit_id, me = await _context(client, "supply-untracked@example.com")
    sid = (await _create(client, token, unit_id, me)).json()["id"]
    assert (await _listed(client, token, unit_id, sid))["supply"] is None


async def test_list_supply_counts_logged_doses(client):
    token, unit_id, _, sid = await _tracked(client, "supply-doses@example.com")
    for _ in range(2):
        logged = await client.post(
            f"/families/{unit_id}/supplements/{sid}/log", json={}, headers=_auth(token)
        )
        assert logged.status_code == 201, logged.text
    row = await _listed(client, token, unit_id, sid)
    assert row["doses_today"] == 2
    assert row["supply"]["on_hand"] == 28


async def test_list_supply_reads_a_recorded_amount_and_skips_a_backfill(client):
    token, unit_id, _, sid = await _tracked(client, "supply-amount@example.com")
    log = f"/families/{unit_id}/supplements/{sid}/log"
    assert (
        await client.post(log, json={"dose": "2 tablets"}, headers=_auth(token))
    ).status_code == 201
    # Dated before the count's day: the count already saw that pill gone.
    old = (dt.datetime.now(dt.UTC).date() - dt.timedelta(days=2)).isoformat()
    assert (await client.post(log, json={"taken_on": old}, headers=_auth(token))).status_code == 201
    assert (await _listed(client, token, unit_id, sid))["supply"]["on_hand"] == 28


@pytest.mark.parametrize("stored", ["500", True], ids=["string", "boolean"])
async def test_a_stored_dose_that_is_not_a_number_counts_one_usual_dose(client, stored):
    """A regimen dose that is not a number (a hand-edited archive's ``"500"`` or ``true``) must
    neither turn the family's list into a 500 (``"500" > 0``) nor scale a recorded amount by
    it (``true`` would make "250 mg" use 250 tablets): it counts as one usual dose."""
    token, unit_id, _, sid = await _tracked(
        client, "supply-bad-dose@example.com", dose=500, dose_unit="mg"
    )
    log = f"/families/{unit_id}/supplements/{sid}/log"
    assert (
        await client.post(log, json={"dose": "250 mg"}, headers=_auth(token))
    ).status_code == 201
    assert (await _listed(client, token, unit_id, sid))["supply"]["on_hand"] == 29.5
    async with _appdb.SessionLocal() as session:
        row = await session.get(Supplement, uuid.UUID(sid))
        async with open_family_cipher(session, row.family_id, READER, reason="t") as cipher:
            payload = json.loads(
                cipher.decrypt_str(
                    row.payload_ciphertext, context=row.aad_context("payload_ciphertext")
                )
            )
            payload["dose"] = stored
            row.payload_ciphertext = cipher.encrypt_str(
                json.dumps(payload), context=row.aad_context("payload_ciphertext")
            )
        await session.commit()
    assert (await _listed(client, token, unit_id, sid))["supply"]["on_hand"] == 29


async def test_count_day_follows_the_given_zone(db_session):
    """A dose dated on the count's UTC day, but the day BEFORE the count's day in Tokyo, is
    subtracted only when the item's day basis is UTC."""
    from app.schemas import SupplementCreate
    from app.services.dose_schedule import effective_schedule
    from app.services.supplement import create_supplement, decrypt_payload
    from app.services.supply import supply_by_supplement
    from tests.crypto_write_cases import DAY, PRINCIPAL, seed_crypto_family

    seed = await seed_crypto_family(db_session)
    counted = dt.datetime(2026, 1, 15, 23, 30, tzinfo=dt.UTC)  # 16 Jan 08:30 in Tokyo
    supp = await create_supplement(
        db_session,
        family_id=seed.family_id,
        req=SupplementCreate(member_id=seed.member_id, name="Metformin", supply=TABLETS),
        principal=PRINCIPAL,
        today=DAY,
    )
    await _restamp(db_session, supp.id, counted)
    db_session.add(
        SupplementIntake(
            family_id=seed.family_id,
            supplement_id=supp.id,
            member_id=seed.member_id,
            taken_on=DAY,
            source="manual",
            created_at=counted + dt.timedelta(minutes=40),
        )
    )
    await db_session.commit()
    async with open_family_cipher(
        db_session, seed.family_id, PRINCIPAL, reason="t", for_write=False
    ) as cipher:
        payload = decrypt_payload(cipher, supp)
        results = {}
        for zone in ("Asia/Tokyo", None):
            out = await supply_by_supplement(
                db_session,
                cipher,
                [(supp, payload)],
                schedules={supp.id: effective_schedule(supp)},
                days={supp.id: dt.date(2026, 1, 16)},
                count_days_zone={supp.id: zone},
                doses_today={supp.id: 0},
                course_complete={supp.id: False},
            )
            results[zone] = out[supp.id].on_hand
    assert results == {"Asia/Tokyo": 30.0, None: 29.0}


def test_count_day_zone_prefers_the_schedule_then_a_valid_account_zone():
    from app.schemas import DoseSchedule
    from app.services.supply import count_day_zone

    slots = [{"time": "08:00", "label": None}]
    zoned = DoseSchedule(pattern="daily", slots=slots, tz="America/New_York")
    legacy = DoseSchedule(pattern="daily", slots=slots)
    assert count_day_zone(zoned, "Europe/London") == "America/New_York"
    assert count_day_zone(legacy, "Europe/London") == "Europe/London"
    assert count_day_zone(legacy, None) is None
    assert count_day_zone(legacy, "Not/AZone") is None


async def test_list_supply_is_batched_not_per_row(db_session):
    """the supply read costs the same number of statements for one tracked item as
    for three."""
    from app.schemas import SupplementCreate
    from app.services.supplement import create_supplement, list_supplements
    from tests.crypto_write_cases import DAY, PRINCIPAL, seed_crypto_family

    async def statements(n):
        seed = await seed_crypto_family(db_session)
        earlier = dt.datetime.now(dt.UTC) - dt.timedelta(hours=1)
        for i in range(n):
            supp = await create_supplement(
                db_session,
                family_id=seed.family_id,
                req=SupplementCreate(member_id=seed.member_id, name=f"Item {i}", supply=TABLETS),
                principal=PRINCIPAL,
                today=DAY,
            )
            await _restamp(db_session, supp.id, earlier)  # counted before the dose below
            db_session.add(
                SupplementIntake(
                    family_id=seed.family_id,
                    supplement_id=supp.id,
                    member_id=seed.member_id,
                    taken_on=dt.datetime.now(dt.UTC).date(),
                    source="manual",
                )
            )
        await db_session.commit()
        seen: list[str] = []

        def count(_conn, _cursor, statement, *_args):
            seen.append(statement)

        engine = db_session.bind.sync_engine
        event.listen(engine, "before_cursor_execute", count)
        try:
            rows = await list_supplements(db_session, seed.family_id, None, False, PRINCIPAL, DAY)
        finally:
            event.remove(engine, "before_cursor_execute", count)
        assert len(rows) == n
        assert all(row.supply is not None and row.supply.on_hand == 29 for row in rows)
        await db_session.commit()  # end the transaction: each family's locks are its own
        return len(seen)

    assert await statements(1) == await statements(3)


async def test_supply_read_cost_never_grows_with_doses_taken_as_prescribed(db_session):
    """only a count resets the doses after it (a refill does not), so a list read
    must not load or decrypt each one. Doses with no recorded dose are COUNTED in SQL, per
    dose size in force; only the few with a recorded dose are read and decrypted, and none
    outside D (a backfill before the count's day, a dose before the count). Statements, rows
    read, entities loaded and decrypts are the same for 2 doses as for 40, and on hand is
    exactly what listing every dose gives."""
    from sqlalchemy import literal_column
    from sqlalchemy import update as sql_update

    import app.services.supply as supply_service
    from app.schemas import SupplementCreate
    from app.services.dose_schedule import effective_schedule
    from app.services.supplement import create_supplement, decrypt_payload
    from tests.crypto_write_cases import DAY, PRINCIPAL, seed_crypto_family

    counted = dt.datetime(2026, 1, 15, 9, tzinfo=dt.UTC)
    resized = dt.datetime(2026, 1, 15, 11, tzinfo=dt.UTC)  # each dose uses 2 from here

    class Counting:
        """The cipher, counting decrypts."""

        def __init__(self, inner):
            self.inner, self.decrypts = inner, 0

        def decrypt(self, *args, **kwargs):
            self.decrypts += 1
            return self.inner.decrypt(*args, **kwargs)

        def decrypt_str(self, *args, **kwargs):
            self.decrypts += 1
            return self.inner.decrypt_str(*args, **kwargs)

    async def measure(n):
        seed = await seed_crypto_family(db_session)
        supp = await create_supplement(
            db_session,
            family_id=seed.family_id,
            req=SupplementCreate(
                member_id=seed.member_id, name="Metformin", supply={**TABLETS, "on_hand": 500}
            ),
            principal=PRINCIPAL,
            today=DAY,
        )
        await _restamp(db_session, supp.id, counted)
        async with open_family_cipher(db_session, seed.family_id, PRINCIPAL, reason="t") as cipher:
            await supply_service._write_event(
                db_session, supp, "dose_size", 2, cipher, resized, unit="tablet"
            )

            async def dose(created_at, *, taken_on=dt.date(2026, 1, 15), text=None):
                intake = SupplementIntake(
                    family_id=seed.family_id,
                    supplement_id=supp.id,
                    member_id=seed.member_id,
                    taken_on=taken_on,
                    source="manual",
                    created_at=created_at,
                )
                db_session.add(intake)
                await db_session.flush()
                if text is not None:
                    intake.dose_ciphertext = cipher.encrypt(
                        text.encode(), context=intake.aad_context("dose_ciphertext")
                    )
                return intake

            minute = dt.timedelta(minutes=1)
            for i in range(n):
                await dose(counted + (i + 1) * minute)  # 1 each, before the new size
                await dose(resized + (i + 1) * minute)  # 2 each
            await dose(resized)  # recorded at the new size's instant: 2
            tie = await dose(resized + dt.timedelta(hours=5))
            await dose(counted + 30 * minute, text="half dose")  # unreadable: one usual dose, 1
            await dose(resized + 30 * minute, text="2 tablets")  # 2, in the supply unit
            await dose(resized, taken_on=dt.date(2026, 1, 14), text="5 tablets")  # backfill
            await dose(counted - minute, text="5 tablets")  # before the count
            payload = decrypt_payload(cipher, supp)
        # The tie again, as SQLite's own clock default writes it: whole seconds, no fraction.
        await db_session.execute(
            sql_update(SupplementIntake)
            .where(SupplementIntake.id == tie.id)
            .values(created_at=literal_column("'2026-01-15 11:00:00'"))
        )
        await db_session.commit()

        seen: list[str] = []
        loaded: list[object] = []
        built: list[object] = []
        real_intake = supply_service.Intake

        def statement(_conn, _cursor, sql, *_args):
            seen.append(sql)

        def intake(*args, **kwargs):
            built.append(args)
            return real_intake(*args, **kwargs)

        def load(target, _context):
            loaded.append(target)

        engine = db_session.bind.sync_engine
        async with open_family_cipher(
            db_session, seed.family_id, PRINCIPAL, reason="t", for_write=False
        ) as cipher:
            counting = Counting(cipher)
            event.listen(engine, "before_cursor_execute", statement)
            event.listen(SupplementIntake, "load", load)
            supply_service.Intake = intake
            try:
                out = await supply_service.supply_by_supplement(
                    db_session,
                    counting,
                    [(supp, payload)],
                    schedules={supp.id: effective_schedule(supp)},
                    days={supp.id: dt.date(2026, 1, 16)},
                    count_days_zone={supp.id: None},
                    doses_today={supp.id: 0},
                    course_complete={supp.id: False},
                )
            finally:
                supply_service.Intake = real_intake
                event.remove(SupplementIntake, "load", load)
                event.remove(engine, "before_cursor_execute", statement)
        await db_session.commit()
        # n at 1 and n at 2, the two ties at 2, "half dose" 1 and "2 tablets" 2
        assert out[supp.id].on_hand == 500 - 3 * n - 7
        return len(seen), counting.decrypts, len(loaded), len(built)

    small, large = await measure(2), await measure(40)
    assert small == large
    statements, decrypts, entities, intakes = large
    # The count and the two dose sizes, then the two recorded doses in D; nothing else.
    assert (decrypts, entities, intakes) == (5, 2, 2)


async def test_a_count_is_stamped_by_the_database_clock_not_the_app_clock(db_session):
    """The database clock stamps an intake's created_at, so it must stamp a count
    too: with the app clock an hour ahead, a count stamped by it would hide every dose logged
    in that hour, and the refill alert would come late."""
    from sqlalchemy import func

    from app.schemas import SupplementCreate
    from app.services.supplement import create_supplement, list_supplements
    from tests.crypto_write_cases import DAY, PRINCIPAL, seed_crypto_family

    seed = await seed_crypto_family(db_session)
    app_clock = dt.datetime.now(dt.UTC) + dt.timedelta(hours=1)
    supp = await create_supplement(
        db_session,
        family_id=seed.family_id,
        req=SupplementCreate(member_id=seed.member_id, name="Metformin", supply=TABLETS),
        principal=PRINCIPAL,
        today=DAY,
        now=app_clock,
    )
    db_clock = _as_utc((await db_session.execute(select(func.now()))).scalar_one())
    stamped = {
        _as_utc(at)
        for at in await db_session.scalars(
            select(SupplementStockEvent.recorded_at).where(
                SupplementStockEvent.supplement_id == supp.id
            )
        )
    }
    assert len(stamped) == 1  # the count and the dose size share one instant
    (counted_at,) = stamped
    assert abs(counted_at - db_clock) < dt.timedelta(minutes=5)
    # A dose the database records a second after the count counts against the supply.
    db_session.add(
        SupplementIntake(
            family_id=seed.family_id,
            supplement_id=supp.id,
            member_id=seed.member_id,
            taken_on=counted_at.date(),
            source="manual",
            created_at=counted_at + dt.timedelta(seconds=1),
        )
    )
    await db_session.commit()
    (row,) = await list_supplements(db_session, seed.family_id, None, False, PRINCIPAL, DAY)
    assert row.supply.on_hand == 29


# --- the ledger service calls the stock routes build on ----------------------------------


async def _tracked_row(db_session, *, supply=TABLETS):
    from app.schemas import SupplementCreate
    from app.services.supplement import create_supplement
    from tests.crypto_write_cases import DAY, PRINCIPAL, seed_crypto_family

    seed = await seed_crypto_family(db_session)
    supp = await create_supplement(
        db_session,
        family_id=seed.family_id,
        req=SupplementCreate(member_id=seed.member_id, name="Metformin", supply=supply),
        principal=PRINCIPAL,
        today=DAY,
    )
    await _restamp(db_session, supp.id, dt.datetime(2026, 1, 15, 9, tzinfo=dt.UTC))
    await db_session.commit()
    return seed, supp


async def test_record_stock_event_requires_tracking(db_session):
    from app.services.supply import record_stock_event
    from tests.crypto_write_cases import PRINCIPAL

    seed, supp = await _tracked_row(db_session, supply=None)
    async with open_family_cipher(db_session, seed.family_id, PRINCIPAL, reason="t") as cipher:
        with pytest.raises(HTTPException) as refused:
            await record_stock_event(
                db_session,
                supp=supp,
                kind="refill",
                quantity=30,
                principal=PRINCIPAL,
                cipher=cipher,
            )
    assert refused.value.status_code == 409
    assert refused.value.detail == {
        "code": "supply_not_tracked",
        "message": "Supply tracking is off for this item.",
    }


async def test_clearing_supply_alerts_stays_in_the_items_family(db_session):
    """``source_record_id`` has no foreign key: clearing an item's alerts deletes only its own
    family's rows, never another family's row naming the same id."""
    from app.services.supply import clear_supply_alerts
    from tests.crypto_write_cases import seed_crypto_family

    seed, supp = await _tracked_row(db_session)
    other = await seed_crypto_family(db_session)
    for family_id, member_id in (
        (seed.family_id, seed.member_id),
        (other.family_id, other.member_id),
    ):
        db_session.add(
            Notification(
                family_id=family_id,
                member_id=member_id,
                kind="supply_low",
                source_record_id=supp.id,
                due_on=dt.date(2026, 1, 15),
            )
        )
    await db_session.flush()
    assert await clear_supply_alerts(db_session, seed.family_id, supp.id) == 1
    left = await db_session.scalars(
        select(Notification.family_id).where(Notification.source_record_id == supp.id)
    )
    assert list(left) == [other.family_id]


async def test_removing_a_stock_entry_deletes_by_family_item_and_id(db_session):
    """The final DELETE names the item's family and the item as well as the entry id, so it
    could never reach another item's ledger whatever the lookups before it decided."""
    from app.services.supply import delete_stock_event, record_stock_event
    from tests.crypto_write_cases import PRINCIPAL

    seed, supp = await _tracked_row(db_session)
    async with open_family_cipher(db_session, seed.family_id, PRINCIPAL, reason="t") as cipher:
        refill = await record_stock_event(
            db_session, supp=supp, kind="refill", quantity=5, principal=PRINCIPAL, cipher=cipher
        )
    seen: list[str] = []

    def capture(_conn, _cursor, statement, *_args):
        if statement.lstrip().upper().startswith("DELETE FROM SUPPLEMENT_STOCK_EVENTS"):
            seen.append(statement)

    engine = db_session.bind.sync_engine
    event.listen(engine, "before_cursor_execute", capture)
    try:
        await delete_stock_event(db_session, supp=supp, event_id=refill.id, principal=PRINCIPAL)
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    (statement,) = seen
    where = statement.split("WHERE", 1)[1]
    for column in ("family_id", "supplement_id", "id"):
        assert f"supplement_stock_events.{column} =" in where, statement


async def test_stock_events_list_newest_first_and_only_removable_ones_delete(db_session):
    from app.services.supply import delete_stock_event, list_stock_events, record_stock_event
    from tests.crypto_write_cases import PRINCIPAL

    seed, supp = await _tracked_row(db_session)
    _, other = await _tracked_row(db_session)
    at = dt.datetime(2026, 1, 16, 9, tzinfo=dt.UTC)
    async with open_family_cipher(db_session, seed.family_id, PRINCIPAL, reason="t") as cipher:
        recorded = []
        for hours, kind, quantity in ((0, "refill", 30), (1, "count", 50.1234), (2, "refill", 28)):
            entry = await record_stock_event(
                db_session,
                supp=supp,
                kind=kind,
                quantity=quantity,
                principal=PRINCIPAL,
                cipher=cipher,
            )
            # One transaction reads one database instant: pin each entry an hour apart.
            entry.recorded_at = at + dt.timedelta(hours=hours)
            recorded.append(entry)
        early, recount, late = recorded
    await db_session.commit()
    async with open_family_cipher(
        db_session, seed.family_id, PRINCIPAL, reason="t", for_write=False
    ) as cipher:
        listed = await list_stock_events(db_session, supp=supp, cipher=cipher, principal=PRINCIPAL)
    await db_session.commit()  # a read lease's shared lock never upgrades to a write
    got = [(e.kind, e.quantity, e.removable) for e in listed]
    assert got[:3] == [
        ("refill", 28.0, True),
        ("count", 50.123, True),
        ("refill", 30.0, False),  # superseded by the later count
    ]
    # The setup's count and dose size share one instant.
    assert sorted(got[3:]) == [("count", 30.0, False), ("dose_size", 1.0, False)]
    assert [e.recorded_at for e in listed] == sorted((e.recorded_at for e in listed), reverse=True)
    dose_size = next(e for e in listed if e.kind == "dose_size")
    other_event = await db_session.scalar(
        select(SupplementStockEvent.id).where(SupplementStockEvent.supplement_id == other.id)
    )

    async def remove(event_id):
        await delete_stock_event(db_session, supp=supp, event_id=event_id, principal=PRINCIPAL)

    for locked in (early.id, dose_size.id):
        with pytest.raises(HTTPException) as refused:
            await remove(locked)
        assert refused.value.status_code == 409
        assert refused.value.detail == {
            "code": "supply_event_locked",
            "message": "That entry can't be removed. Count what you have instead.",
        }
    for unknown in (uuid.uuid4(), other_event):
        with pytest.raises(HTTPException) as missing:
            await remove(unknown)
        assert missing.value.status_code == 404
    await remove(late.id)
    await remove(recount.id)
    await db_session.commit()
    remaining = set(
        await db_session.scalars(
            select(SupplementStockEvent.id).where(SupplementStockEvent.supplement_id == supp.id)
        )
    )
    assert remaining.isdisjoint({late.id, recount.id}) and early.id in remaining


# --- alert clearing ----------------------------------------------------------


async def _seed_alerts(unit_id, me, alerts: list[tuple[str, str]]) -> None:
    async with _appdb.SessionLocal() as session:
        for kind, sid in alerts:
            session.add(
                Notification(
                    family_id=uuid.UUID(unit_id),
                    member_id=uuid.UUID(me),
                    kind=kind,
                    source_record_id=uuid.UUID(sid),
                    due_on=dt.date.today(),
                )
            )
        await session.commit()


async def _alerts(unit_id) -> set[tuple[str, str]]:
    async with _appdb.SessionLocal() as session:
        rows = await session.execute(
            select(Notification.kind, Notification.source_record_id).where(
                Notification.family_id == uuid.UUID(unit_id)
            )
        )
        return {(kind, str(source)) for kind, source in rows}


async def test_private_flip_and_deactivate_clear_supply_alerts(client):
    token, unit_id, me = await _context(client, "supply-alerts@example.com")
    a, b, c, d = [
        (await _create(client, token, unit_id, me, name=name, supply=TABLETS)).json()["id"]
        for name in ("Alpha", "Beta", "Gamma", "Delta")
    ]
    await _seed_alerts(
        unit_id,
        me,
        [
            ("supply_low", a),
            ("adherence_drop", a),  # not a supply alert: kept
            ("supply_out", b),
            ("supply_low", c),
            ("supply_low", d),
        ],
    )
    assert (
        await _patch(client, token, unit_id, a, {"exclude_from_processing": True})
    ).status_code == 200
    assert (await _patch(client, token, unit_id, b, {"active": False})).status_code == 200
    assert (
        await client.delete(f"/families/{unit_id}/supplements/{c}", headers=_auth(token))
    ).status_code == 204
    assert await _alerts(unit_id) == {("adherence_drop", a), ("supply_low", d)}


async def test_supply_settings_change_clears_alerts_but_an_echo_does_not(client):
    token, unit_id, me = await _context(client, "supply-alerts-settings@example.com")
    sid = (await _create(client, token, unit_id, me, supply=TABLETS)).json()["id"]
    await _seed_alerts(unit_id, me, [("supply_low", sid)])
    # What the edit dialog re-sends on a save: every setting, unchanged (it replaces them).
    settings = {"unit": "tablet", "per_dose": 1, "pack_size": 30, "warn_days": 7, "warn_left": 5}
    assert (await _patch(client, token, unit_id, sid, {"supply": settings})).status_code == 200
    assert (await _patch(client, token, unit_id, sid, {"notes": "with food"})).status_code == 200
    assert await _alerts(unit_id) == {("supply_low", sid)}
    changed = {**settings, "warn_days": 14}
    assert (await _patch(client, token, unit_id, sid, {"supply": changed})).status_code == 200
    assert await _alerts(unit_id) == set()
    await _seed_alerts(unit_id, me, [("supply_out", sid)])
    assert (await _patch(client, token, unit_id, sid, {"supply": None})).status_code == 200
    assert await _alerts(unit_id) == set()


async def test_a_tracked_items_alert_clearing_edits_refresh_the_bell(client, monkeypatch):
    import app.api.supplement as supplement_api

    published: list[str] = []

    async def capture(_redis, _family_id, resource):
        published.append(resource)

    monkeypatch.setattr(supplement_api, "publish_change", capture)
    token, unit_id, _, sid = await _tracked(client, "supply-publish@example.com")
    for body in (
        {"supply": {"unit": "tablet", "per_dose": 2}},
        {"active": False},
        {"supply": None},
    ):
        published.clear()
        assert (await _patch(client, token, unit_id, sid, body)).status_code == 200
        assert "notifications" in published, body
    published.clear()
    assert (
        await client.delete(f"/families/{unit_id}/supplements/{sid}", headers=_auth(token))
    ).status_code == 204
    assert "notifications" not in published  # tracking is off: no alert left to clear


def test_notification_out_carries_a_regimen_kind():
    from app.schemas import NotificationOut

    assert NotificationOut.model_fields["regimen_kind"].default is None


# --- the stock routes --------------------------------------------------

NOT_TRACKED = {"code": "supply_not_tracked", "message": "Supply tracking is off for this item."}
LOCKED = {
    "code": "supply_event_locked",
    "message": "That entry can't be removed. Count what you have instead.",
}
SUPPLY_STOCK_KEY = "rl:supply-stock:family:{}"


def _stock_url(unit_id, sid, event_id=None):
    url = f"/families/{unit_id}/supplements/{sid}/stock"
    return url if event_id is None else f"{url}/{event_id}"


async def _stock(client, token, unit_id, sid, kind, quantity, *, key=None):
    headers = {**_auth(token), **({"Idempotency-Key": key} if key else {})}
    return await client.post(
        _stock_url(unit_id, sid), json={"kind": kind, "quantity": quantity}, headers=headers
    )


async def _ledger(client, token, unit_id, sid):
    resp = await client.get(_stock_url(unit_id, sid), headers=_auth(token))
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _unstock(client, token, unit_id, sid, event_id):
    return await client.delete(_stock_url(unit_id, sid, event_id), headers=_auth(token))


async def test_refill_adds_and_count_resets(client):
    token, unit_id, _, sid = await _tracked(client, "stock-refill@example.com")
    refill = await _stock(client, token, unit_id, sid, "refill", 30)
    assert refill.status_code == 200, refill.text
    assert refill.json()["id"] == sid
    assert refill.json()["supply"]["on_hand"] == 60
    assert refill.json()["supply"]["last_refill_at"] is not None
    await _backdate_ledger(sid)  # the next entry sorts after this one (SQLite's 1 s clock)
    count = await _stock(client, token, unit_id, sid, "count", 12.5)
    assert count.status_code == 200, count.text
    assert count.json()["supply"]["on_hand"] == 12.5
    ledger = await _ledger(client, token, unit_id, sid)
    assert [(e["kind"], e["quantity"]) for e in ledger[:2]] == [("count", 12.5), ("refill", 30)]
    # The creation's count and dose size share one instant, so their order is the id's.
    assert sorted((e["kind"], e["quantity"]) for e in ledger[2:]) == [
        ("count", 30),
        ("dose_size", 1),
    ]
    # A refill must add something (StockEventIn); a count of 0 is a real count.
    assert (await _stock(client, token, unit_id, sid, "refill", 0)).status_code == 422
    await _backdate_ledger(sid)
    empty = await _stock(client, token, unit_id, sid, "count", 0)
    assert empty.status_code == 200, empty.text
    assert empty.json()["supply"]["status"] == "out"


async def test_refill_replay_with_same_key_writes_once(client):
    token, unit_id, _, sid = await _tracked(client, "stock-replay@example.com")
    first = await _stock(client, token, unit_id, sid, "refill", 30, key="stock-refill-key-1")
    assert first.status_code == 200, first.text
    again = await _stock(client, token, unit_id, sid, "refill", 30, key="stock-refill-key-1")
    assert again.status_code == 200, again.text
    assert again.json()["id"] == sid and again.json()["supply"]["on_hand"] == 60
    ledger = await _ledger(client, token, unit_id, sid)
    assert [e["kind"] for e in ledger].count("refill") == 1


async def test_a_reused_stock_key_writes_nothing_and_never_answers_for_another_item(client):
    """Form-write receipts are body-free: a key replayed with another body answers the item as
    it stands and writes nothing; a key replayed on ANOTHER item is a 409, as an event resolve's
    is, because the receipt names the item it answered for."""
    token, unit_id, me, sid = await _tracked(client, "stock-rekey@example.com")
    other = (await _create(client, token, unit_id, me, name="Lisinopril", supply=TABLETS)).json()
    first = await _stock(client, token, unit_id, sid, "refill", 30, key="stock-rekey-key-1")
    assert first.status_code == 200, first.text
    changed = await _stock(client, token, unit_id, sid, "count", 3, key="stock-rekey-key-1")
    assert changed.status_code == 200, changed.text
    assert changed.json()["supply"]["on_hand"] == 60  # the first answer's state, not 3
    elsewhere = await _stock(
        client, token, unit_id, other["id"], "refill", 30, key="stock-rekey-key-1"
    )
    assert elsewhere.status_code == 409, elsewhere.text
    assert sorted(kind for kind, *_ in await _events(sid)) == ["count", "dose_size", "refill"]
    assert sorted(kind for kind, *_ in await _events(other["id"])) == ["count", "dose_size"]


async def _edit(client, token, unit_id, sid, body, *, key=None):
    headers = {**_auth(token), **({"Idempotency-Key": key} if key else {})}
    return await client.patch(f"/families/{unit_id}/supplements/{sid}", json=body, headers=headers)


def _counts(ledger):
    return [e["quantity"] for e in ledger if e["kind"] == "count"]


async def test_an_edit_replayed_under_its_key_after_a_dose_does_not_recount(client):
    """The edit dialog's on-hand number is a COUNT. A save whose reply was lost, re-sent
    after a dose was logged, must answer the item as it stands, not record a second count at the
    same number (which would silently cancel that dose and delay the refill alert)."""
    token, unit_id, _, sid = await _tracked(client, "edit-replay@example.com")
    body = {"notes": "with food", "supply": {"unit": "tablet", "per_dose": 1, "on_hand": 20}}
    first = await _edit(client, token, unit_id, sid, body, key="edit-replay-key-1")
    assert first.status_code == 200, first.text
    assert first.json()["supply"]["on_hand"] == 20
    await _backdate_ledger(sid)  # the dose below sorts after this count
    log = f"/families/{unit_id}/supplements/{sid}/log"
    assert (await client.post(log, json={}, headers=_auth(token))).status_code == 201
    assert (await _listed(client, token, unit_id, sid))["supply"]["on_hand"] == 19
    again = await _edit(client, token, unit_id, sid, body, key="edit-replay-key-1")
    assert again.status_code == 200, again.text
    assert again.json()["id"] == sid and again.json()["supply"]["on_hand"] == 19
    assert _counts(await _ledger(client, token, unit_id, sid)) == [20, 30]  # one from the edit
    assert (await _listed(client, token, unit_id, sid))["supply"]["on_hand"] == 19


async def test_a_reused_edit_key_applies_nothing_and_never_answers_for_another_item(client):
    token, unit_id, me, sid = await _tracked(client, "edit-rekey@example.com")
    other = (await _create(client, token, unit_id, me, name="Lisinopril", supply=TABLETS)).json()
    await _backdate_ledger(other["id"])
    first = await _edit(client, token, unit_id, sid, {"notes": "first"}, key="edit-rekey-key-1")
    assert first.status_code == 200, first.text
    elsewhere = await _edit(
        client,
        token,
        unit_id,
        other["id"],
        {"notes": "second", "supply": {"unit": "tablet", "per_dose": 1, "on_hand": 7}},
        key="edit-rekey-key-1",
    )
    assert elsewhere.status_code == 409, elsewhere.text
    assert elsewhere.json()["detail"] == "Idempotency-Key reused for another item"
    assert (await _listed(client, token, unit_id, other["id"]))["notes"] is None
    assert sorted(kind for kind, *_ in await _events(other["id"])) == ["count", "dose_size"]
    assert (await _listed(client, token, unit_id, sid))["notes"] == "first"
    assert sorted(kind for kind, *_ in await _events(sid)) == ["count", "dose_size"]


async def test_an_unkeyed_edit_behaves_as_before(client):
    token, unit_id, _, sid = await _tracked(client, "edit-nokey@example.com")
    body = {"supply": {"unit": "tablet", "per_dose": 1, "on_hand": 20}}
    assert (await _edit(client, token, unit_id, sid, body)).status_code == 200
    await _backdate_ledger(sid)
    # Two unkeyed saves are two counts, exactly as before the header existed.
    assert (await _edit(client, token, unit_id, sid, body)).status_code == 200
    assert _counts(await _ledger(client, token, unit_id, sid)) == [20, 20, 30]
    # An invalid key is ignored exactly as elsewhere.
    await _backdate_ledger(sid)
    assert (await _edit(client, token, unit_id, sid, body, key="short")).status_code == 200
    assert _counts(await _ledger(client, token, unit_id, sid)) == [20, 20, 20, 30]


async def test_a_refused_edit_keeps_no_receipt_so_the_corrected_edit_under_its_key_applies(client):
    token, unit_id, _, sid = await _tracked(client, "edit-refused@example.com")
    bad = {"supply": {"unit": "tablet", "per_dose": 0, "on_hand": 20}}
    assert (
        await _edit(client, token, unit_id, sid, bad, key="edit-refused-key")
    ).status_code == 422
    # A 409/422 raised inside the service (after the reservation) rolls the receipt back too.
    unit_change = {"supply": {"unit": "ml", "per_dose": 1}}
    refused = await _edit(client, token, unit_id, sid, unit_change, key="edit-refused-key")
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"] == COUNT_REQUIRED
    good = {"supply": {"unit": "tablet", "per_dose": 1, "on_hand": 20}}
    fixed = await _edit(client, token, unit_id, sid, good, key="edit-refused-key")
    assert fixed.status_code == 200, fixed.text
    assert fixed.json()["supply"]["on_hand"] == 20
    assert _counts(await _ledger(client, token, unit_id, sid)) == [20, 30]


async def test_an_edit_replay_tells_nobody_and_a_real_edit_does(client, monkeypatch):
    import app.api.supplement as supplement_api

    published: list[str] = []

    async def capture(_redis, _family_id, resource):
        published.append(resource)

    monkeypatch.setattr(supplement_api, "publish_change", capture)
    token, unit_id, _, sid = await _tracked(client, "edit-publish@example.com")
    body = {"supply": {"unit": "tablet", "per_dose": 1, "on_hand": 20}}
    assert (
        await _edit(client, token, unit_id, sid, body, key="edit-publish-key")
    ).status_code == 200
    assert "supplements" in published and "notifications" in published
    published.clear()
    assert (
        await _edit(client, token, unit_id, sid, body, key="edit-publish-key")
    ).status_code == 200
    assert published == []


async def test_stock_on_untracked_item_is_409_supply_not_tracked(client):
    token, unit_id, me = await _context(client, "stock-untracked@example.com")
    sid = (await _create(client, token, unit_id, me)).json()["id"]
    for kind in ("refill", "count"):
        refused = await _stock(client, token, unit_id, sid, kind, 5, key=f"stock-untracked-{kind}")
        assert refused.status_code == 409, refused.text
        assert refused.json()["detail"] == NOT_TRACKED
    assert await _events(sid) == []
    # A refused write keeps no receipt: once tracking starts, the same key writes.
    started = await _patch(client, token, unit_id, sid, {"supply": TABLETS})
    assert started.status_code == 200, started.text
    await _backdate_ledger(sid)
    retried = await _stock(client, token, unit_id, sid, "refill", 5, key="stock-untracked-refill")
    assert retried.status_code == 200, retried.text
    assert retried.json()["supply"]["on_hand"] == 35


async def test_stock_typed_in_a_unit_that_has_changed_is_refused(client):
    token, unit_id, _, sid = await _tracked(client, "stock-unit@example.com")
    url, headers = _stock_url(unit_id, sid), {**_auth(token), "Idempotency-Key": "stock-unit-key-1"}
    changed = await _patch(
        client, token, unit_id, sid, {"supply": {**TABLETS, "unit": "ml", "on_hand": 200}}
    )
    assert changed.status_code == 200, changed.text
    before = await _ledger(client, token, unit_id, sid)
    for kind in ("refill", "count"):
        body = {"kind": kind, "quantity": 30, "expected_unit": "tablet"}
        refused = await client.post(url, json=body, headers=headers)
        assert refused.status_code == 409, refused.text
        assert refused.json()["detail"] == {
            "code": "supply_unit_changed",
            "message": "This item is now counted in another unit. Check the amount, then save again.",
            "unit": "ml",
        }
    assert await _ledger(client, token, unit_id, sid) == before
    # Nothing was stored, so the same key saves the checked amount. The answer it lost replays,
    # though the unit has changed once more by then.
    await _backdate_ledger(sid)
    body = {"kind": "refill", "quantity": 50, "expected_unit": "ml"}
    saved = await client.post(url, json=body, headers=headers)
    assert saved.status_code == 200, saved.text
    assert saved.json()["supply"]["on_hand"] == 250
    back = await _patch(client, token, unit_id, sid, {"supply": TABLETS})
    assert back.status_code == 200, back.text
    replayed = await client.post(url, json=body, headers=headers)
    assert replayed.status_code == 200, replayed.text
    assert replayed.json()["supply"]["on_hand"] == TABLETS["on_hand"]


async def test_stopping_tracking_keeps_the_ledger_readable(client):
    token, unit_id, _, sid = await _tracked(client, "stock-stopped@example.com")
    assert (await _stock(client, token, unit_id, sid, "refill", 10)).status_code == 200
    stopped = await _patch(client, token, unit_id, sid, {"supply": None})
    assert stopped.status_code == 200 and stopped.json()["supply"] is None
    ledger = await _ledger(client, token, unit_id, sid)
    assert sorted(e["kind"] for e in ledger) == ["count", "dose_size", "refill"]
    refused = await _stock(client, token, unit_id, sid, "refill", 10)
    assert refused.status_code == 409 and refused.json()["detail"] == NOT_TRACKED


async def test_delete_latest_count_and_later_refill_only(client):
    token, unit_id, _, sid = await _tracked(client, "stock-delete@example.com")
    for kind, quantity in (("refill", 10), ("count", 20), ("refill", 5)):
        assert (await _stock(client, token, unit_id, sid, kind, quantity)).status_code == 200
        await _backdate_ledger(sid)
    ledger = await _ledger(client, token, unit_id, sid)
    late_refill, recount, early_refill = ledger[:3]
    assert [(e["kind"], e["quantity"]) for e in ledger[:3]] == [
        ("refill", 5),
        ("count", 20),
        ("refill", 10),
    ]
    assert [e["removable"] for e in ledger[:3]] == [True, True, False]
    assert not any(e["removable"] for e in ledger[3:])
    first_count = next(e for e in ledger[3:] if e["kind"] == "count")
    dose_size = next(e for e in ledger if e["kind"] == "dose_size")
    for locked in (early_refill, first_count, dose_size):  # superseded, superseded, server's
        refused = await _unstock(client, token, unit_id, sid, locked["id"])
        assert refused.status_code == 409, refused.text
        assert refused.json()["detail"] == LOCKED
    gone = await _unstock(client, token, unit_id, sid, late_refill["id"])
    assert gone.status_code == 200, gone.text
    assert gone.json()["id"] == sid and gone.json()["supply"]["on_hand"] == 20
    gone = await _unstock(client, token, unit_id, sid, recount["id"])
    assert gone.status_code == 200, gone.text
    assert gone.json()["supply"]["on_hand"] == 40  # back to the first count and its refill
    ledger = await _ledger(client, token, unit_id, sid)
    assert {e["id"] for e in ledger if e["removable"]} == {early_refill["id"], first_count["id"]}
    missing = await _unstock(client, token, unit_id, sid, recount["id"])
    assert missing.status_code == 404, missing.text


ML = {"unit": "ml", "per_dose": 5, "on_hand": 200}


async def test_a_count_that_changed_the_unit_is_locked(client):
    """Removing the count that came with a unit change would make the tablet
    count before it current, read as millilitres. It is refused like any settled entry, and
    the supply is unchanged; a refill after it stays removable."""
    token, unit_id, _, sid = await _tracked(client, "stock-unit-lock@example.com")
    assert (await _stock(client, token, unit_id, sid, "refill", 10)).status_code == 200
    await _backdate_ledger(sid)
    changed = await _patch(client, token, unit_id, sid, {"supply": ML})
    assert changed.status_code == 200, changed.text
    await _backdate_ledger(sid)
    ledger = await _ledger(client, token, unit_id, sid)
    (count,) = [e for e in ledger if e["kind"] == "count" and e["unit"] == "ml"]
    assert not any(e["removable"] for e in ledger)
    refused = await _unstock(client, token, unit_id, sid, count["id"])
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"] == LOCKED
    assert (await _listed(client, token, unit_id, sid))["supply"]["on_hand"] == 200

    refill = await _stock(client, token, unit_id, sid, "refill", 50)
    assert refill.status_code == 200 and refill.json()["supply"]["on_hand"] == 250
    ledger = await _ledger(client, token, unit_id, sid)
    assert [(e["kind"], e["unit"], e["removable"]) for e in ledger[:1]] == [("refill", "ml", True)]
    gone = await _unstock(client, token, unit_id, sid, ledger[0]["id"])
    assert gone.status_code == 200, gone.text
    assert gone.json()["supply"]["on_hand"] == 200


async def test_resuming_tracking_in_another_unit_is_locked_too(client):
    token, unit_id, _, sid = await _tracked(client, "stock-unit-resume@example.com")
    assert (await _patch(client, token, unit_id, sid, {"supply": None})).status_code == 200
    resumed = await _patch(client, token, unit_id, sid, {"supply": ML})
    assert resumed.status_code == 200, resumed.text
    ledger = await _ledger(client, token, unit_id, sid)
    (count,) = [e for e in ledger if e["kind"] == "count" and e["unit"] == "ml"]
    assert count["removable"] is False
    refused = await _unstock(client, token, unit_id, sid, count["id"])
    assert refused.status_code == 409 and refused.json()["detail"] == LOCKED


async def test_stock_rows_keep_the_unit_they_were_recorded_in(client):
    """The old refill still says tablets after the unit became millilitres, and each entry's
    unit is stored inside its own ciphertext."""
    token, unit_id, _, sid = await _tracked(client, "stock-unit-rows@example.com")
    assert (await _stock(client, token, unit_id, sid, "refill", 30)).status_code == 200
    await _backdate_ledger(sid)
    changed = await _patch(client, token, unit_id, sid, {"supply": {**ML, "per_dose": 1}})
    assert changed.status_code == 200, changed.text
    ledger = await _ledger(client, token, unit_id, sid)
    assert [(e["kind"], e["quantity"], e["unit"]) for e in ledger[:2]] == [
        ("count", 200, "ml"),
        ("refill", 30, "tablet"),
    ]
    assert sorted((e["kind"], e["unit"]) for e in ledger[2:]) == [
        ("count", "tablet"),
        ("dose_size", "tablet"),
    ]
    stored = [(kind, payload) for kind, payload, _ in await _stored(sid)]
    assert sorted(stored, key=lambda e: (e[0], e[1]["quantity"])) == [
        ("count", {"quantity": 30.0, "unit": "tablet"}),
        ("count", {"quantity": 200.0, "unit": "ml"}),
        ("dose_size", {"quantity": 1.0, "unit": "tablet"}),
        ("refill", {"quantity": 30.0, "unit": "tablet"}),
    ]


async def _direct_entry(sid, kind, quantity, at, unit=None) -> str:
    """Write one ledger row straight to the database: in ``unit``, or, with none, as a row written
    before entries stored their unit (a bare JSON number)."""
    async with _appdb.SessionLocal() as session:
        supp = await session.get(Supplement, uuid.UUID(sid))
        row = SupplementStockEvent(
            family_id=supp.family_id,
            supplement_id=supp.id,
            member_id=supp.member_id,
            kind=kind,
            recorded_at=at,
            quantity_ciphertext=b"",
        )
        session.add(row)
        await session.flush()
        stored = quantity if unit is None else {"quantity": quantity, "unit": unit}
        async with open_family_cipher(session, supp.family_id, READER, reason="t") as cipher:
            row.quantity_ciphertext = cipher.encrypt_str(
                json.dumps(stored), context=row.aad_context("quantity_ciphertext")
            )
        await session.commit()
        return str(row.id)


async def test_a_ledger_row_stored_before_units_reads_as_the_current_unit(client):
    """A row written before entries stored their unit holds a bare number (dev and demo databases, and backups
    taken then): it reads as the item's current unit, and still counts."""
    token, unit_id, _, sid = await _tracked(client, "stock-unit-legacy@example.com")
    legacy_id = await _direct_entry(sid, "refill", 12.5, dt.datetime.now(dt.UTC))
    ledger = await _ledger(client, token, unit_id, sid)
    (row,) = [e for e in ledger if e["id"] == legacy_id]
    assert (row["kind"], row["quantity"], row["unit"], row["removable"]) == (
        "refill",
        12.5,
        "tablet",
        True,
    )
    assert (await _listed(client, token, unit_id, sid))["supply"]["on_hand"] == 42.5
    gone = await _unstock(client, token, unit_id, sid, legacy_id)
    assert gone.status_code == 200 and gone.json()["supply"]["on_hand"] == 30


async def test_a_unitless_earlier_count_reads_as_the_current_unit_never_as_any_unit(client):
    """Rule: a count stored before entries carried their unit reads as the item's current unit, and
    is never a wildcard that matches whatever unit the count after it has. A later count in the
    current unit stays removable, and removing it brings the old count back in that unit. A
    later count in another unit (only a race can write one) is locked against it."""
    token, unit_id, _, sid = await _tracked(client, "stock-unit-legacy-count@example.com")
    now = dt.datetime.now(dt.UTC)
    legacy_id = await _direct_entry(sid, "count", 12.5, now - dt.timedelta(minutes=2))
    recount = await _stock(client, token, unit_id, sid, "count", 20)
    assert recount.status_code == 200, recount.text
    ledger = await _ledger(client, token, unit_id, sid)
    assert [(e["kind"], e["quantity"], e["unit"], e["removable"]) for e in ledger[:2]] == [
        ("count", 20, "tablet", True),
        ("count", 12.5, "tablet", False),
    ]
    gone = await _unstock(client, token, unit_id, sid, ledger[0]["id"])
    assert gone.status_code == 200 and gone.json()["supply"]["on_hand"] == 12.5

    capsules = await _direct_entry(sid, "count", 9, now + dt.timedelta(minutes=1), "capsule")
    ledger = await _ledger(client, token, unit_id, sid)
    assert [(e["id"], e["unit"], e["removable"]) for e in ledger[:2]] == [
        (capsules, "capsule", False),
        (legacy_id, "tablet", False),
    ]
    refused = await _unstock(client, token, unit_id, sid, capsules)
    assert refused.status_code == 409 and refused.json()["detail"] == LOCKED


async def test_stock_writes_clear_supply_alerts_and_refresh_the_bell(client, monkeypatch):
    """Both writes clear only the item's supply alerts and publish supplements + notifications
    AFTER their commit: when a device hears the event, a fresh read already finds the alert
    gone. A refused write clears and publishes nothing."""
    import app.api.supplement as supplement_api

    token, unit_id, me, sid = await _tracked(client, "stock-alerts@example.com")
    untracked = (await _create(client, token, unit_id, me, name="Lisinopril")).json()["id"]
    writer: dict[str, object] = {}
    published: list[tuple[str, bool, set[tuple[str, str]]]] = []
    clear = supplement_api.clear_supply_alerts

    async def clearing(session, family_id, supplement_id):
        writer["session"] = session
        return await clear(session, family_id, supplement_id)

    async def capture(_redis, _family_id, resource):
        # As the event goes out: is the write still uncommitted, and what does a FRESH read see?
        published.append((resource, writer["session"].in_transaction(), await _alerts(unit_id)))

    monkeypatch.setattr(supplement_api, "clear_supply_alerts", clearing)
    monkeypatch.setattr(supplement_api, "publish_change", capture)
    after = {("adherence_drop", sid)}
    await _seed_alerts(unit_id, me, [("supply_low", sid), ("adherence_drop", sid)])
    assert (await _stock(client, token, unit_id, sid, "refill", 30)).status_code == 200
    assert published == [("supplements", False, after), ("notifications", False, after)]
    await _backdate_ledger(sid)
    ledger = await _ledger(client, token, unit_id, sid)
    refill = next(e for e in ledger if e["kind"] == "refill")
    dose_size = next(e for e in ledger if e["kind"] == "dose_size")
    await _seed_alerts(unit_id, me, [("supply_out", sid)])
    published.clear()
    assert (await _unstock(client, token, unit_id, sid, refill["id"])).status_code == 200
    assert published == [("supplements", False, after), ("notifications", False, after)]
    # A refused write changes nothing and tells nobody.
    await _seed_alerts(unit_id, me, [("supply_low", sid)])
    published.clear()
    assert (await _unstock(client, token, unit_id, sid, dose_size["id"])).status_code == 409
    refused = await _stock(client, token, unit_id, untracked, "refill", 30)
    assert refused.status_code == 409 and refused.json()["detail"] == NOT_TRACKED
    assert ("supply_low", sid) in await _alerts(unit_id)
    assert published == []


async def test_viewer_role_and_demo_cannot_write_stock(client):
    from app.models.family import Role
    from app.models.user import User
    from tests.hub_helpers import add_login

    token, unit_id, _, sid = await _tracked(client, "stock-owner@example.com")
    viewer = await add_login(client, uuid.UUID(unit_id), "stock-viewer@example.com", Role.viewer)
    ledger = await _ledger(client, viewer, unit_id, sid)  # a viewer may read the history
    count = next(e for e in ledger if e["kind"] == "count")
    assert (await _stock(client, viewer, unit_id, sid, "refill", 30)).status_code == 403
    assert (await _unstock(client, viewer, unit_id, sid, count["id"])).status_code == 403
    # The public demo login is refused every write, whatever its role.
    me = (await client.get("/me", headers=_auth(token))).json()["id"]
    async with _appdb.SessionLocal() as session:
        (await session.get(User, uuid.UUID(me))).is_demo = True
        await session.commit()
    assert (await _stock(client, token, unit_id, sid, "refill", 30)).status_code == 403
    assert (await _unstock(client, token, unit_id, sid, count["id"])).status_code == 403
    assert len(await _events(sid)) == 2


async def test_other_family_supplement_or_event_is_404(client):
    token, unit_id, me, sid = await _tracked(client, "stock-idor-a@example.com")
    other = (await _create(client, token, unit_id, me, name="Lisinopril", supply=TABLETS)).json()
    theirs_token, theirs_unit, _, theirs = await _tracked(client, "stock-idor-b@example.com")
    their_ledger = await _ledger(client, theirs_token, theirs_unit, theirs)
    their_count = next(e for e in their_ledger if e["kind"] == "count")
    sibling_ledger = await _ledger(client, token, unit_id, other["id"])
    sibling_count = next(e for e in sibling_ledger if e["kind"] == "count")
    # Another family's item addressed through my family's path.
    listed = await client.get(_stock_url(unit_id, theirs), headers=_auth(token))
    assert listed.status_code == 404, listed.text
    assert (await _stock(client, token, unit_id, theirs, "refill", 5)).status_code == 404
    assert (await _unstock(client, token, unit_id, theirs, their_count["id"])).status_code == 404
    # Another family's entry, and my other item's entry, addressed through my item.
    for event_id in (their_count["id"], sibling_count["id"]):
        missing = await _unstock(client, token, unit_id, sid, event_id)
        assert missing.status_code == 404, missing.text
    # Their family's path is not mine to use at all.
    foreign = await client.get(_stock_url(theirs_unit, theirs), headers=_auth(token))
    assert foreign.status_code == 403, foreign.text
    assert sorted(kind for kind, *_ in await _events(theirs)) == ["count", "dose_size"]
    assert sorted(kind for kind, *_ in await _events(other["id"])) == ["count", "dose_size"]


async def test_stock_history_reads_the_newest_100_and_only_a_count_removal_decrypts(
    client, monkeypatch
):
    """GET reads and decrypts only the newest 100 entries, yet marks exactly what DELETE
    accepts, whether the latest count is among them or not. Tier-0 decides every removal but
    the latest count's, from two reads with no key unwrapped. Removing the latest count also
    reads the entry before it and the count before it (a count that changed the
    unit is locked) and decrypts just those three, never the ledger."""
    import app.services.supply as supply_service

    token, unit_id, _, sid = await _tracked(client, "stock-bounded@example.com")
    t0 = dt.datetime(2026, 1, 15, 9, tzinfo=dt.UTC)

    async def write(entries):
        async with _appdb.SessionLocal() as session:
            supp = await session.get(Supplement, uuid.UUID(sid))
            async with open_family_cipher(session, supp.family_id, READER, reason="t") as cipher:
                ids = [
                    (
                        await supply_service._write_event(
                            session, supp, kind, q, cipher, at, unit="tablet"
                        )
                    ).id
                    for kind, q, at in entries
                ]
            await session.commit()
            return [str(i) for i in ids]

    async with _appdb.SessionLocal() as session:
        await _restamp(session, uuid.UUID(sid), t0)  # the creation's count of 30 and dose size
        created = {
            e.kind: str(e.id)
            for e in await session.scalars(
                select(SupplementStockEvent).where(
                    SupplementStockEvent.supplement_id == uuid.UUID(sid)
                )
            )
        }
        await session.commit()
    hour = dt.timedelta(hours=1)
    old = await write([("refill", 1, t0 + hour + dt.timedelta(minutes=i)) for i in range(60)])
    [recount] = await write([("count", 20, t0 + dt.timedelta(days=1))])
    day1 = t0 + dt.timedelta(days=1) + hour
    new = await write([("refill", 2, day1 + dt.timedelta(minutes=i)) for i in range(50)])
    decrypted: list[uuid.UUID] = []
    read_entry = supply_service._read_entry

    def counting(cipher, row):
        decrypted.append(row.id)
        return read_entry(cipher, row)

    monkeypatch.setattr(supply_service, "_read_entry", counting)
    seen: list[str] = []

    def statements(_conn, _cursor, statement, *_args):
        seen.append(statement)

    async with _appdb.SessionLocal() as session:
        engine = session.bind.sync_engine
    event.listen(engine, "before_cursor_execute", statements)
    try:
        ledger = await _ledger(client, token, unit_id, sid)  # 113 entries; the recount is shown
    finally:
        event.remove(engine, "before_cursor_execute", statements)
    reads = [s for s in seen if "FROM supplement_stock_events" in s]
    # The shown entries, the latest count, and (it is shown) the entry before it and the count
    # before it. Only that earlier count, the creation's, is not shown: one more decrypt.
    assert len(reads) == 4 and all("LIMIT" in s.upper() for s in reads)
    assert len(decrypted) == 101 and decrypted.count(uuid.UUID(created["count"])) == 1
    assert [e["id"] for e in ledger] == [*reversed(new), recount, *reversed(old)][:100]
    assert [e["removable"] for e in ledger] == [True] * 51 + [False] * 49
    # 60 more refills: now the latest count is older than every shown entry.
    day2 = t0 + dt.timedelta(days=2)
    newer = await write([("refill", 2, day2 + dt.timedelta(minutes=i)) for i in range(60)])
    ledger = await _ledger(client, token, unit_id, sid)
    assert [e["id"] for e in ledger] == [*reversed(newer), *reversed(new)][:100]
    assert all(e["removable"] for e in ledger)

    seen.clear()
    unwrapped: list[str] = []
    real_open = supply_service.open_family_cipher

    def opening(*args, **kwargs):
        unwrapped.append(kwargs["reason"])
        return real_open(*args, **kwargs)

    monkeypatch.setattr(supply_service, "open_family_cipher", opening)
    async with _appdb.SessionLocal() as session:
        supp = await session.get(Supplement, uuid.UUID(sid))

        async def remove(event_id):
            await supply_service.delete_stock_event(
                session, supp=supp, event_id=uuid.UUID(event_id), principal=READER
            )

        decrypted.clear()
        event.listen(engine, "before_cursor_execute", statements)
        try:
            for locked in (old[0], created["count"], created["dose_size"]):
                with pytest.raises(HTTPException) as refused:
                    await remove(locked)
                assert refused.value.detail == LOCKED
            with pytest.raises(HTTPException) as missing:
                await remove(str(uuid.uuid4()))
            assert missing.value.status_code == 404
            assert unwrapped == [] and decrypted == []  # Tier-0 decided all of those
            # The latest count is not among the newest 100, yet it is still the one to remove.
            await remove(recount)
        finally:
            event.remove(engine, "before_cursor_execute", statements)
        await session.commit()
    reads = [s for s in seen if "supplement_stock_events" in s and "SELECT" in s.upper()]
    # Two per Tier-0 removal (the entry, the latest count), one for the missing entry, and four
    # for the recount: the entry, the latest count, the entry before it and the count before it.
    assert len(reads) == 3 * 2 + 1 + 4
    assert unwrapped == ["remove supply entry"]
    assert sorted(decrypted) == sorted(map(uuid.UUID, (recount, old[-1], created["count"])))
    # With the recount gone, the refills after the creation's count are removable again.
    gone = await _unstock(client, token, unit_id, sid, old[0])
    assert gone.status_code == 200, gone.text
    assert gone.json()["supply"]["on_hand"] == 30 + 59 * 1 + 50 * 2 + 60 * 2


async def test_removable_is_the_whole_ledger_answer_at_the_window_edge(db_session):
    """A refill stamped at the latest count's own instant is not after it (``on_hand`` ignores
    it), so it is not removable, even when it sorts into the shown window and the count, by id,
    just out of it."""
    from app.services.supply import _write_event, list_stock_events
    from tests.crypto_write_cases import PRINCIPAL

    seed, supp = await _tracked_row(db_session)
    at = dt.datetime(2026, 1, 16, 9, tzinfo=dt.UTC)
    async with open_family_cipher(db_session, seed.family_id, PRINCIPAL, reason="t") as cipher:
        pair = [
            await _write_event(db_session, supp, "refill", 5, cipher, at, unit="tablet")
            for _ in range(2)
        ]
        later = await _write_event(
            db_session, supp, "refill", 5, cipher, at + dt.timedelta(hours=1), unit="tablet"
        )
    count, tied = sorted(pair, key=lambda e: e.id)
    count.kind = "count"  # the lower id: the tied refill sorts after it in ledger order
    await db_session.commit()
    async with open_family_cipher(
        db_session, seed.family_id, PRINCIPAL, reason="t", for_write=False
    ) as cipher:
        shown = await list_stock_events(
            db_session, supp=supp, cipher=cipher, principal=PRINCIPAL, limit=2
        )
    assert [(e.id, e.removable) for e in shown] == [(later.id, True), (tied.id, False)]


def test_stock_writes_declare_their_error_schemas():
    from app.schemas import SupplyErrorDetail
    from app.services.supply import SUPPLY_EVENT_LOCKED, SUPPLY_NOT_TRACKED, SUPPLY_UNIT_CHANGED
    from scripts.export_openapi import build_contract

    spec = build_contract()
    stock = "/families/{family_id}/supplements/{supplement_id}/stock"
    for path, method in ((stock, "post"), (stock + "/{event_id}", "delete")):
        responses = spec["paths"][path][method]["responses"]
        assert responses["409"]["content"]["application/json"]["schema"] == {
            "$ref": "#/components/schemas/SupplyConflictResponse"
        }
        assert responses["422"]["content"]["application/json"]["schema"] == {
            "$ref": "#/components/schemas/ValidationErrorResponse"
        }
    codes = spec["components"]["schemas"]["SupplyErrorDetail"]["properties"]["code"]["enum"]
    assert codes == ["supply_not_tracked", "supply_event_locked", "supply_unit_changed"]
    for detail in (
        SUPPLY_NOT_TRACKED,
        SUPPLY_EVENT_LOCKED,
        SUPPLY_UNIT_CHANGED,
    ):  # what the routes actually raise
        assert SupplyErrorDetail.model_validate(detail).model_dump(exclude_none=True) == detail


async def test_supply_stock_admission_refuses_over_budget_and_on_a_store_outage():
    from app.services.cost_admission import _ANONYMOUS_ADMIT, admit_supply_stock
    from tests.test_cost_admission import ScriptClient

    family_id = uuid.uuid4()
    store = ScriptClient()
    await admit_supply_stock(store, family_id)
    assert store.calls == [(_ANONYMOUS_ADMIT, 1, (SUPPLY_STOCK_KEY.format(family_id), 120, 60_000))]
    with pytest.raises(HTTPException) as over:
        await admit_supply_stock(ScriptClient(result=0), family_id)
    assert over.value.status_code == 429
    for down in (None, ScriptClient(result="broken"), ScriptClient(failure=ConnectionError())):
        with pytest.raises(HTTPException) as refused:
            await admit_supply_stock(down, family_id)
        assert refused.value.status_code == 503
        assert refused.value.detail == {
            "code": "security_store_unavailable",
            "message": "Supply changes are temporarily unavailable. Try again.",
        }


async def test_a_refused_stock_request_starts_no_lookup_or_decrypt(client, monkeypatch):
    """Each route charges the family's closed budget after authorization and before any
    lookup, lock or decrypt; a stranger is refused without spending it."""
    import app.api.supplement as supplement_api

    token, unit_id, _, sid = await _tracked(client, "stock-refused@example.com")
    count = next(e for e in await _ledger(client, token, unit_id, sid) if e["kind"] == "count")
    stranger, *_ = await _context(client, "stock-stranger@example.com")
    charged: list[uuid.UUID] = []

    async def refuse(_redis, family_id):
        charged.append(family_id)
        raise HTTPException(429, "Too many attempts. Please wait a moment and try again.")

    async def forbidden(*_args, **_kwargs):
        pytest.fail("work started after admission refused")

    monkeypatch.setattr(supplement_api, "admit_supply_stock", refuse)
    for name in (
        "acquire_family_crypto_lock",
        "user_can_write",
        "get_supplement",
        "get_member",
        "reserve",
        "open_family_cipher",
        "list_stock_events",
        "record_stock_event",
        "delete_stock_event",
        "clear_supply_alerts",
    ):
        monkeypatch.setattr(supplement_api, name, forbidden)
    requests = (
        ("GET", _stock_url(unit_id, sid), None),
        ("POST", _stock_url(unit_id, sid), {"kind": "refill", "quantity": 30}),
        ("DELETE", _stock_url(unit_id, sid, count["id"]), None),
    )
    for method, url, body in requests:
        refused = await client.request(method, url, json=body, headers=_auth(token))
        assert refused.status_code == 429, (method, refused.text)
    assert charged == [uuid.UUID(unit_id)] * 3
    charged.clear()
    for method, url, body in requests:
        foreign = await client.request(method, url, json=body, headers=_auth(stranger))
        assert foreign.status_code == 403, (method, foreign.text)
    assert charged == []


@pytest.mark.pg_race
@pytest.mark.foundation_redis
async def test_supply_stock_admission(pg_client, monkeypatch):
    """The reviewed limiter's evidence for all three operations: the real closed script on real
    Redis, through the real routes, one per-family budget, refusing before any lookup."""
    import os

    from redis.asyncio import Redis

    import app.api.supplement as supplement_api
    from app.deps import get_redis
    from app.main import app
    from tests.test_measurements_latest_family_route import _signup

    token, unit_id, me = await _signup(pg_client, f"stock-{uuid.uuid4().hex}@example.com")
    created = await _create(pg_client, token, unit_id, me, supply=TABLETS)
    assert created.status_code == 201, created.text
    sid = created.json()["id"]
    key = SUPPLY_STOCK_KEY.format(unit_id)
    previous = app.dependency_overrides.get(get_redis)
    async with Redis.from_url(os.environ["DM_TEST_REDIS_URL"]) as redis:
        app.dependency_overrides[get_redis] = lambda: redis
        try:
            posted = await _stock(pg_client, token, unit_id, sid, "refill", 10)
            assert posted.status_code == 200, posted.text
            assert await redis.hget(key, "count") == b"1"
            assert 0 < await redis.pttl(key) <= 60_000
            ledger = await _ledger(pg_client, token, unit_id, sid)
            refill = next(e for e in ledger if e["kind"] == "refill")
            deleted = await _unstock(pg_client, token, unit_id, sid, refill["id"])
            assert deleted.status_code == 200, deleted.text
            assert await redis.hget(key, "count") == b"3"  # one budget for all three operations
            await redis.hset(key, "count", 120)

            async def forbidden(*_args, **_kwargs):
                pytest.fail("work started after admission refused")

            for name in ("get_supplement", "open_family_cipher", "acquire_family_crypto_lock"):
                monkeypatch.setattr(supplement_api, name, forbidden)
            for method, url, body in (
                ("GET", _stock_url(unit_id, sid), None),
                ("POST", _stock_url(unit_id, sid), {"kind": "refill", "quantity": 10}),
                ("DELETE", _stock_url(unit_id, sid, refill["id"]), None),
            ):
                refused = await pg_client.request(method, url, json=body, headers=_auth(token))
                assert refused.status_code == 429, (method, refused.text)
                assert refused.headers["Retry-After"] == "60"
            assert await redis.hget(key, "count") == b"120"
        finally:
            await redis.delete(key)
            if previous is None:
                app.dependency_overrides.pop(get_redis, None)
            else:
                app.dependency_overrides[get_redis] = previous


def test_the_stock_routes_are_reviewed_with_their_own_closed_family_budget():
    from pathlib import Path

    from app.config import Settings
    from scripts.limiter_policy import limiter_registry

    review = json.loads(Path("tests/snapshots/route-policy-review.json").read_text())
    stock = "/families/{family_id}/supplements/{supplement_id}/stock"
    handlers = {
        ("GET", stock): "list_supply_stock",
        ("POST", stock): "record_supply_stock",
        ("DELETE", stock + "/{event_id}"): "delete_supply_stock",
    }
    for (method, path), handler in handlers.items():
        key = {"method": method, "path": path}
        row = next(row for row in review["operations"] if row["key"] == key)
        assert (row["endpoint"], row["limiter_ids"], row["legacy_cost_debt"]) == (
            f"app.api.supplement.{handler}",
            ["supply.stock.family"],
            None,
        )
        assert set(row["cost"]) == {"bounded-db", "decrypt"}
    assert "medication-supply" in review["review_notes"]
    budget = limiter_registry(Settings())["supply.stock.family"]
    assert (
        budget.key_source,
        budget.ceiling,
        budget.window_seconds,
        budget.wait_deadline_seconds,
        budget.outage_mode,
    ) == ("family", 120, 60, 1.0, "closed")
    # The strict lane credits a real recorded admission, so this names the real-Redis test.
    assert {(ref.call_chain, ref.regression_node) for ref in budget.enforcement} == {
        (
            (f"app.api.supplement.{handler}", "app.services.cost_admission.admit_supply_stock"),
            "tests/test_supply_api.py::test_supply_stock_admission",
        )
        for handler in handlers.values()
    }


# --- public and hub egress never carry supply -------------------------------


def _never_computed(monkeypatch, surface):
    import app.services.supplement as supplement_service

    async def never(*_args, **_kwargs):
        pytest.fail(f"supply was computed for {surface}")

    monkeypatch.setattr(supplement_service, "supply_by_supplement", never)


async def test_v1_supplements_never_carry_supply(client, monkeypatch):
    from tests.test_api_v1 import _mint

    token, unit_id, _, sid = await _tracked(client, "stock-v1@example.com")
    assert (await _listed(client, token, unit_id, sid))["supply"]["on_hand"] == 30
    _never_computed(monkeypatch, "the public API")
    pat = await _mint(client, token, ["read"])
    listed = await client.get("/api/v1/supplements", headers=_auth(pat))
    assert listed.status_code == 200, listed.text
    assert [row["id"] for row in listed.json()] == [sid]
    # ABSENT, not null: the public contract declares no `supply`.
    assert all("supply" not in row for row in listed.json())


async def test_hub_egress_nulls_supply(client, monkeypatch):
    from pydantic import TypeAdapter

    from app.schemas.hubs import HubWindow, Tile
    from app.services.hubs.resolve import resolve_tiles
    from tests.hub_helpers import resolve_ctx

    _, unit_id, me, sid = await _tracked(client, "stock-hub@example.com")
    _never_computed(monkeypatch, "a hub")
    tiles = TypeAdapter(list[Tile]).validate_python([{"id": "m", "kind": "medications"}])
    async with resolve_ctx(uuid.UUID(unit_id), uuid.UUID(me), mode="egress") as c:
        [tile] = (await resolve_tiles(c, tiles, HubWindow(preset="90d"))).tiles
    assert [(str(s.id), s.supply) for s in tile.supplements] == [(sid, None)]


async def test_voice_regimen_reads_never_compute_supply(client, monkeypatch):
    """All three voice regimen reads: the spoken-name vocabulary, resolving a logged name to an
    item, and the transcription hints."""
    import httpx

    from app.api import voice
    from app.config import get_settings
    from app.deps import CurrentUser
    from app.models.family import FamilyMember
    from app.models.user import User

    token, unit_id, me, sid = await _tracked(client, "stock-voice@example.com")
    _never_computed(monkeypatch, "voice")
    user_id = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    now = dt.datetime.now(dt.UTC)
    async with _appdb.SessionLocal() as session:
        user = await session.get(User, user_id)
        member = await session.get(FamilyMember, uuid.UUID(me))
        current = CurrentUser(user=user, principal=Principal.user(str(user_id)))
        vocab = await voice._supplement_vocab(session, uuid.UUID(unit_id), member.id, current)
        resolved, created = await voice._resolve_or_create_supplement(
            session, uuid.UUID(unit_id), member, "metformin", current, now, now.date()
        )
    assert [str(v.id) for v in vocab] == [sid]
    assert (str(resolved.id), created) == (sid, False)

    forwarded: dict = {}

    class Transcriber:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        async def post(self, url, **kwargs):
            forwarded.update(kwargs)
            return httpx.Response(
                200, json={"text": "took metformin"}, request=httpx.Request("POST", url)
            )

    monkeypatch.setattr(get_settings(), "ai_service_url", "http://127.0.0.1:8001")
    monkeypatch.setattr(voice.httpx, "AsyncClient", lambda **_: Transcriber())
    heard = await client.post(
        f"/voice/transcribe?family_id={unit_id}",
        files={"file": ("clip.webm", b"audio", "audio/webm")},
        data={"hints": "Metformin"},
        headers=_auth(token),
    )
    assert heard.status_code == 200, heard.text
    assert forwarded["data"] == {"prompt": "Metformin"}  # the hint read ran, without supply
