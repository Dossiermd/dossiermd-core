"""Refill alerts: a regimen read raises ``supply_low`` / ``supply_out`` for tracked items that may
be processed, once per supply episode (dedup by existence; every stock write and
settings change deletes the item's alerts), visible in civil hours on the item's own day, and
the bell renders them with the regimen's name."""

from __future__ import annotations

import datetime as dt
import logging
import uuid

import pytest
from sqlalchemy import delete, select, update

import app.db as _appdb
from app.api import supplement as supplement_api
from app.models.audit import AuditAction, AuditLog
from app.models.family import FamilyMember, Membership, Role
from app.models.schedule import Notification
from app.models.supplement import Supplement, SupplementIntake
from app.models.user import User
from app.schemas import SupplementCreate
from app.services import supplement as supplement_service
from app.services import supply as supply_service
from app.services.digest import digest_counts
from app.services.supplement import create_supplement
from app.services.supply import alert_due_at, find_supply_alerts
from tests.crypto_write_cases import DAY, PRINCIPAL, seed_crypto_family
from tests.test_supplements import _auth
from tests.test_supply_api import _backdate_ledger, _restamp, _tracked

AUCKLAND_DAILY = {"pattern": "daily", "slots": [{"time": "08:00"}], "tz": "Pacific/Auckland"}
SUPPLY_KINDS = ("supply_low", "supply_out")
# 18:00 UTC: inside civil hours for a family whose people have no zone (UTC).
NOW = dt.datetime(2026, 11, 14, 18, 0, tzinfo=dt.UTC)
# Every test item was counted two days before NOW.
COUNTED = dt.datetime(2026, 11, 12, 9, 0, tzinfo=dt.UTC)


def _utc(at: dt.datetime | None) -> dt.datetime | None:
    if at is None:
        return None
    return at.replace(tzinfo=dt.UTC) if at.tzinfo is None else at.astimezone(dt.UTC)


async def _item(
    session, seed, on_hand, *, member_id=None, tz=None, name="Metformin", warn_days=7, **req
):
    """A tracked daily medication counted at ``COUNTED`` (1 tablet a dose, no doses since)."""
    supp = await create_supplement(
        session,
        family_id=seed.family_id,
        req=SupplementCreate(
            member_id=member_id or seed.member_id,
            kind=req.pop("kind", "medication"),
            name=name,
            supply={"unit": "tablet", "per_dose": 1, "on_hand": on_hand, "warn_days": warn_days},
            **req,
        ),
        principal=PRINCIPAL,
        today=DAY,
    )
    if tz is not None:
        supp.schedule = {**supp.schedule, "tz": tz}
    await _restamp(session, supp.id, COUNTED)
    await session.commit()
    return supp


async def _stored(session, family_id) -> dict[tuple[uuid.UUID, str], Notification]:
    rows = await session.scalars(
        select(Notification)
        .where(Notification.family_id == family_id, Notification.kind.in_(SUPPLY_KINDS))
        .execution_options(populate_existing=True)
    )
    return {(n.source_record_id, n.kind): n for n in rows}


async def _doses(session, supp, n, *, taken_on=dt.date(2026, 11, 13)):
    """``n`` doses recorded after the count (so they count against the supply)."""
    for _ in range(n):
        session.add(
            SupplementIntake(
                family_id=supp.family_id,
                supplement_id=supp.id,
                member_id=supp.member_id,
                taken_on=taken_on,
                created_at=COUNTED + dt.timedelta(hours=1),
            )
        )
    await session.commit()


# --- the check -----------------------------------------------------------------------------


async def test_low_and_out_alerts_created_once_per_epoch(db_session):
    seed = await seed_crypto_family(db_session)
    low_a = await _item(db_session, seed, 5, name="Low A")  # 5 days left ≤ 7 → low
    low_b = await _item(db_session, seed, 5, name="Low B")
    out = await _item(db_session, seed, 0, name="Out")  # less than one dose → out
    await _item(db_session, seed, 30, name="Plenty")  # 30 days left → ok

    created = await find_supply_alerts(db_session, seed.family_id, NOW, PRINCIPAL)
    await db_session.commit()
    assert sorted((n.source_record_id, n.kind) for n in created) == sorted(
        [(low_a.id, "supply_low"), (low_b.id, "supply_low"), (out.id, "supply_out")]
    )
    for n in created:
        # Family-shared (no user), tied to the item and its person, no text stored.
        assert (n.family_id, n.member_id, n.user_id, n.event_id) == (
            seed.family_id,
            seed.member_id,
            None,
            None,
        )
        assert n.due_on == NOW.date() and _utc(n.due_at) == NOW and n.read_at is None

    # Dedup by existence: another run raises nothing, and neither does one after an
    # alert was read, a day later.
    assert await find_supply_alerts(db_session, seed.family_id, NOW, PRINCIPAL) == []
    await db_session.execute(
        update(Notification)
        .where(Notification.source_record_id == low_b.id)
        .values(read_at=NOW + dt.timedelta(minutes=5))
    )
    await db_session.commit()
    later = NOW + dt.timedelta(days=1)
    assert await find_supply_alerts(db_session, seed.family_id, later, PRINCIPAL) == []

    # Both low items run out through doses logged after the count (no stock write, so no
    # clearing): each gets a supply_out, and only the UNREAD supply_low is removed.
    await _doses(db_session, low_a, 5)
    await _doses(db_session, low_b, 5)
    created = await find_supply_alerts(db_session, seed.family_id, later, PRINCIPAL)
    await db_session.commit()
    assert sorted((n.source_record_id, n.kind) for n in created) == sorted(
        [(low_a.id, "supply_out"), (low_b.id, "supply_out")]
    )
    assert set(await _stored(db_session, seed.family_id)) == {
        (low_a.id, "supply_out"),
        (low_b.id, "supply_low"),  # read: kept, it ages out of the bell on its own
        (low_b.id, "supply_out"),
        (out.id, "supply_out"),
    }
    assert await find_supply_alerts(db_session, seed.family_id, later, PRINCIPAL) == []


async def test_an_out_alert_blocks_a_later_low_in_the_same_episode(db_session):
    """Deleting a dose can lift an item from out back to low without a stock write; the
    episode already alerted ``supply_out``, so it does not alert ``supply_low`` as well."""
    seed = await seed_crypto_family(db_session)
    item = await _item(db_session, seed, 5)
    await _doses(db_session, item, 5)
    [out] = await find_supply_alerts(db_session, seed.family_id, NOW, PRINCIPAL)
    assert out.kind == "supply_out"
    await db_session.commit()
    await db_session.execute(
        delete(SupplementIntake).where(
            SupplementIntake.id.in_(
                select(SupplementIntake.id)
                .where(SupplementIntake.supplement_id == item.id)
                .limit(2)
                .scalar_subquery()
            )
        )
    )
    await db_session.commit()
    assert await find_supply_alerts(db_session, seed.family_id, NOW, PRINCIPAL) == []


async def test_refill_starts_new_epoch_and_clears_alerts(client):
    token, unit_id, _, sid = await _tracked(client, "supply-epoch@example.com")
    fid = uuid.UUID(unit_id)

    async def scan(now):
        async with _appdb.SessionLocal() as session:
            created = await find_supply_alerts(session, fid, now, PRINCIPAL)
            await session.commit()
            return [(str(n.source_record_id), n.kind) for n in created]

    async def stored():
        async with _appdb.SessionLocal() as session:
            return sorted((str(s), k) for s, k in await _stored(session, fid))

    async def stock(kind, quantity):
        resp = await client.post(
            f"/families/{unit_id}/supplements/{sid}/stock",
            json={"kind": kind, "quantity": quantity},
            headers=_auth(token),
        )
        assert resp.status_code == 200, resp.text
        await _backdate_ledger(sid)  # later entries sort after it on SQLite's 1 s clock
        return resp.json()["supply"]["status"]

    now = dt.datetime.now(dt.UTC)
    assert await stock("count", 0) == "out"
    assert await scan(now) == [(sid, "supply_out")]
    assert await scan(now) == []  # one alert per kind per episode

    # A refill starts a new episode: it deletes the alert, and the next low alerts again.
    assert await stock("refill", 3) == "low"
    assert await stored() == []
    assert await scan(now) == [(sid, "supply_low")]
    assert await scan(now) == []
    assert await stored() == [(sid, "supply_low")]


async def test_no_alert_for_private_inactive_deceased_or_completed_course(db_session):
    seed = await seed_crypto_family(db_session)
    control = await _item(db_session, seed, 0, name="Control")
    # Made private last: a live private item would hold every later create for review.
    private = await _item(db_session, seed, 0, name="Private")
    inactive = await _item(db_session, seed, 0, name="Paused")
    inactive.active = False
    late = FamilyMember(family_id=seed.family_id, display_name="Grandpa")
    db_session.add(late)
    await db_session.flush()
    await _item(db_session, seed, 0, member_id=late.id, name="Deceased")
    late.is_deceased = True
    # A course whose last day was yesterday on the item's day (UTC here).
    await _item(
        db_session,
        seed,
        0,
        name="Course",
        is_course=True,
        started_on=dt.date(2026, 11, 1),
        ended_on=dt.date(2026, 11, 13),
    )
    private.exclude_from_processing = True
    await db_session.commit()

    created = await find_supply_alerts(db_session, seed.family_id, NOW, PRINCIPAL)
    assert [(n.source_record_id, n.kind) for n in created] == [(control.id, "supply_out")]


async def test_an_item_private_by_the_payload_reload_is_never_decrypted(db_session, monkeypatch):
    """Defence in depth: the payload reload inside the cipher re-applies the privacy predicate,
    so an item that turned private after the candidate read is neither decrypted nor alerted,
    whatever lock its change took."""
    from app.services import supplement as supplement_service

    seed = await seed_crypto_family(db_session)
    control = await _item(db_session, seed, 0, name="Control")
    flipped = await _item(db_session, seed, 0, name="Flipped")
    real_schedules = supplement_service.regimen_schedules
    real_decrypt = supplement_service.decrypt_payload
    decrypted: list[uuid.UUID] = []

    async def flip_after_candidates(session, supps, today):
        # Runs between the candidate read and the reload: the flip lands in that window.
        assert {s.id for s in supps} == {control.id, flipped.id}
        await session.execute(
            update(Supplement)
            .where(Supplement.id == flipped.id)
            .values(exclude_from_processing=True)
        )
        return await real_schedules(session, supps, today)

    def spy(cipher, supp):
        decrypted.append(supp.id)
        return real_decrypt(cipher, supp)

    monkeypatch.setattr(supplement_service, "regimen_schedules", flip_after_candidates)
    monkeypatch.setattr(supplement_service, "decrypt_payload", spy)
    created = await find_supply_alerts(db_session, seed.family_id, NOW, PRINCIPAL)
    assert decrypted == [control.id]
    assert [(n.source_record_id, n.kind) for n in created] == [(control.id, "supply_out")]


async def test_family_without_candidates_opens_no_cipher(db_session, monkeypatch):
    seed = await seed_crypto_family(db_session)
    private = await _item(db_session, seed, 0, name="Private")
    paused = await _item(db_session, seed, 0, name="Paused")
    paused.active = False
    await _item(
        db_session,
        seed,
        0,
        name="Course",
        is_course=True,
        started_on=dt.date(2026, 11, 1),
        ended_on=dt.date(2026, 11, 13),
    )
    await create_supplement(  # untracked
        db_session,
        family_id=seed.family_id,
        req=SupplementCreate(member_id=seed.member_id, name="Vitamin D"),
        principal=PRINCIPAL,
        today=DAY,
    )
    private.exclude_from_processing = True
    await db_session.commit()
    empty = await seed_crypto_family(db_session)
    await db_session.commit()

    def refuse(*args, **kwargs):
        raise AssertionError("a family without candidates must open no cipher")

    async def refuse_unwrap(*args, **kwargs):
        raise AssertionError("a family without candidates must not reach the KMS")

    monkeypatch.setattr("app.services.supply.open_family_cipher", refuse)
    monkeypatch.setattr("app.security.boundary.open_family_cipher", refuse)
    monkeypatch.setattr("app.security.boundary._unwrap_dek", refuse_unwrap)
    for family_id in (seed.family_id, empty.family_id):
        assert await find_supply_alerts(db_session, family_id, NOW, PRINCIPAL) == []
        await db_session.commit()


@pytest.mark.parametrize(
    ("now", "due_on", "visible"),
    [
        # 21:40 the evening before in Los Angeles (PST): wait for 09:00 there.
        (
            dt.datetime(2026, 11, 14, 5, 40, tzinfo=dt.UTC),
            dt.date(2026, 11, 13),
            dt.datetime(2026, 11, 14, 17, 0, tzinfo=dt.UTC),
        ),
        # 10:00 in Los Angeles: visible at once.
        (dt.datetime(2026, 11, 14, 18, 0, tzinfo=dt.UTC), dt.date(2026, 11, 14), None),
        # 22:30 in Los Angeles: the next morning at 09:00.
        (
            dt.datetime(2026, 11, 15, 6, 30, tzinfo=dt.UTC),
            dt.date(2026, 11, 14),
            dt.datetime(2026, 11, 15, 17, 0, tzinfo=dt.UTC),
        ),
        # 06:00 in Los Angeles: 09:00 that morning.
        (
            dt.datetime(2026, 11, 14, 14, 0, tzinfo=dt.UTC),
            dt.date(2026, 11, 14),
            dt.datetime(2026, 11, 14, 17, 0, tzinfo=dt.UTC),
        ),
    ],
)
async def test_due_at_civil_hours(db_session, now, due_on, visible):
    seed = await seed_crypto_family(db_session)
    await _item(db_session, seed, 0, tz="America/Los_Angeles")
    [alert] = await find_supply_alerts(db_session, seed.family_id, now, PRINCIPAL)
    assert alert.due_on == due_on
    assert _utc(alert.due_at) == (now if visible is None else visible)


@pytest.mark.parametrize(
    ("zone", "now", "visible"),
    [
        # 09:00 sharp is inside civil hours; 21:00 sharp is not.
        ("Europe/London", dt.datetime(2026, 11, 14, 9, 0, tzinfo=dt.UTC), None),
        (
            "Europe/London",
            dt.datetime(2026, 11, 14, 21, 0, tzinfo=dt.UTC),
            dt.datetime(2026, 11, 15, 9, 0, tzinfo=dt.UTC),
        ),
        # The US spring-forward day: 09:00 PDT is 16:00 UTC, not 17:00.
        (
            "America/Los_Angeles",
            dt.datetime(2026, 3, 8, 8, 30, tzinfo=dt.UTC),
            dt.datetime(2026, 3, 8, 16, 0, tzinfo=dt.UTC),
        ),
        # No zone reads UTC.
        (
            None,
            dt.datetime(2026, 11, 14, 3, 0, tzinfo=dt.UTC),
            dt.datetime(2026, 11, 14, 9, 0, tzinfo=dt.UTC),
        ),
    ],
)
def test_alert_due_at_is_dst_safe_and_bounded_by_civil_hours(zone, now, visible):
    assert alert_due_at(zone, now) == (now if visible is None else visible)


async def test_zoneless_schedule_uses_login_then_owner_then_utc(db_session):
    seed = await seed_crypto_family(db_session)
    owner = User(
        email="supply-owner@example.test",
        password_hash="x",
        display_name="Owner",
        timezone="America/New_York",
    )
    login = User(
        email="supply-login@example.test",
        password_hash="x",
        display_name="Login",
        timezone="Pacific/Auckland",
    )
    db_session.add_all([owner, login])
    await db_session.flush()
    db_session.add(Membership(user_id=owner.id, family_id=seed.family_id, role=Role.owner))
    claimed = FamilyMember(family_id=seed.family_id, display_name="Claimed", user_id=login.id)
    db_session.add(claimed)
    await db_session.flush()
    own_login = await _item(db_session, seed, 0, member_id=claimed.id, name="A")
    managed = await _item(db_session, seed, 0, name="B")  # the seed person has no login
    pinned = await _item(
        db_session, seed, 0, member_id=claimed.id, name="C", tz="America/Los_Angeles"
    )

    at = dt.datetime(2026, 11, 14, 3, 0, tzinfo=dt.UTC)
    morning_ny = dt.datetime(2026, 11, 14, 14, 0, tzinfo=dt.UTC)  # 09:00 EST
    morning_utc = dt.datetime(2026, 11, 14, 9, 0, tzinfo=dt.UTC)

    async def visible():
        created = await find_supply_alerts(db_session, seed.family_id, at, PRINCIPAL)
        out = {n.source_record_id: (n.due_on, _utc(n.due_at)) for n in created}
        await db_session.execute(delete(Notification).where(Notification.kind.in_(SUPPLY_KINDS)))
        await db_session.commit()
        return out

    # Auckland 16:00 → at once; New York 22:00 the evening before → 09:00 there; the schedule's
    # own zone wins over the login's (Los Angeles 19:00 the evening before → at once).
    assert await visible() == {
        own_login.id: (dt.date(2026, 11, 14), at),
        managed.id: (dt.date(2026, 11, 13), morning_ny),
        pinned.id: (dt.date(2026, 11, 13), at),
    }
    # A login without a usable zone falls back to the family owner's.
    login.timezone = "Not/A_Zone"
    await db_session.commit()
    assert (await visible())[own_login.id] == (dt.date(2026, 11, 13), morning_ny)
    # No owner zone either: UTC (03:00 → 09:00 UTC).
    owner.timezone = None
    await db_session.commit()
    got = await visible()
    assert (got[own_login.id], got[managed.id]) == ((dt.date(2026, 11, 14), morning_utc),) * 2
    assert got[pinned.id] == (dt.date(2026, 11, 13), at)


async def test_doses_taken_today_count_on_the_items_own_day(db_session):
    """Today's need is what is left of today's doses, on the item's OWN day. At 05:00 UTC
    on the 15th it is still the 14th in Los Angeles, so a dose dated the 14th is today's there."""
    seed = await seed_crypto_family(db_session)
    at = dt.datetime(2026, 11, 15, 5, 0, tzinfo=dt.UTC)
    taken = await _item(db_session, seed, 4, name="Taken", tz="America/Los_Angeles", warn_days=3)
    await _doses(db_session, taken, 1, taken_on=dt.date(2026, 11, 14))
    pending = await _item(db_session, seed, 3, name="Pending", warn_days=3)
    created = await find_supply_alerts(db_session, seed.family_id, at, PRINCIPAL)
    # Taken: 3 left and today's dose done → runs out in 4 days (> 3) → ok. Read on the UTC
    # day (the 15th) that dose would not be today's: it would run out in 3 → low.
    # Pending (UTC, the 15th): 3 left, today's dose still to take → runs out in 3 → low.
    assert [(n.source_record_id, n.kind) for n in created] == [(pending.id, "supply_low")]


async def test_digest_counts_a_supply_alert_only_while_its_item_may_be_processed(db_session):
    seed = await seed_crypto_family(db_session)
    item = await _item(db_session, seed, 0)
    await find_supply_alerts(db_session, seed.family_id, NOW, PRINCIPAL)
    await db_session.commit()
    assert (await digest_counts(db_session, seed.family_id, NOW.date())).unread == 1
    item.exclude_from_processing = True
    await db_session.commit()
    assert (await digest_counts(db_session, seed.family_id, NOW.date())).unread == 0


# --- raised on a regimen read ----------------------------------------------------------------


@pytest.fixture
def published(monkeypatch):
    """What the regimen routes publish, in order."""
    sent: list[str] = []

    async def publish(redis, family_id, resource):
        sent.append(resource)

    monkeypatch.setattr(supplement_api, "publish_change", publish)
    return sent


async def _set_stock(client, token, unit_id, sid, quantity):
    resp = await client.post(
        f"/families/{unit_id}/supplements/{sid}/stock",
        json={"kind": "count", "quantity": quantity},
        headers=_auth(token),
    )
    assert resp.status_code == 200, resp.text
    await _backdate_ledger(sid)  # later entries and doses sort after it on SQLite's 1 s clock


async def _read(client, token, unit_id):
    resp = await client.get(f"/families/{unit_id}/supplements", headers=_auth(token))
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _kinds(unit_id) -> list[tuple[str, str]]:
    async with _appdb.SessionLocal() as session:
        return sorted((str(s), k) for s, k in await _stored(session, uuid.UUID(unit_id)))


def _count_checks(monkeypatch) -> list[uuid.UUID]:
    checked: list[uuid.UUID] = []
    real = supply_service.find_supply_alerts

    async def spy(session, family_id, now, principal):
        checked.append(family_id)
        return await real(session, family_id, now, principal)

    monkeypatch.setattr(supply_service, "find_supply_alerts", spy)
    return checked


async def test_reading_the_regimen_raises_the_missing_alert_once(client, published, monkeypatch):
    """No job can open a family whose keys live on its devices, so the read that carries them
    raises the alert."""
    token, unit_id, _, sid = await _tracked(client, "read-raises@example.com")
    checked = _count_checks(monkeypatch)
    await _read(client, token, unit_id)
    assert (checked, await _kinds(unit_id)) == ([], [])  # 30 left: nothing to look for

    await _set_stock(client, token, unit_id, sid, 0)
    published.clear()
    [row] = await _read(client, token, unit_id)
    assert row["supply"]["status"] == "out"
    assert await _kinds(unit_id) == [(sid, "supply_out")]
    assert published == ["notifications"]
    async with _appdb.SessionLocal() as session:
        audit = await session.scalar(
            select(AuditLog).where(AuditLog.action == AuditAction.reminder_create)
        )
        assert audit.actor_id == "supply-alerts"

    await _read(client, token, unit_id)
    assert len(checked) == 1 and published == ["notifications"]

    # A refill that still leaves it low starts a new episode, alerted by the very next read.
    await _set_stock(client, token, unit_id, sid, 3)
    assert await _kinds(unit_id) == []
    await _read(client, token, unit_id)
    assert await _kinds(unit_id) == [(sid, "supply_low")]


async def test_a_dose_logged_without_keys_alerts_at_the_next_read_with_them(client):
    token, unit_id, _, sid = await _tracked(client, "read-keyless@example.com")
    await _set_stock(client, token, unit_id, sid, 1)
    await _read(client, token, unit_id)
    assert await _kinds(unit_id) == [(sid, "supply_low")]
    logged = await client.post(
        f"/families/{unit_id}/supplements/{sid}/log",
        json={},
        headers={**_auth(token), "X-Vault-Grant": ""},
    )
    assert logged.status_code == 201, logged.text
    assert await _kinds(unit_id) == [(sid, "supply_low")]
    await _read(client, token, unit_id)
    assert await _kinds(unit_id) == [(sid, "supply_out")]


async def test_a_private_item_a_viewer_and_the_demo_raise_nothing(client, monkeypatch):
    token, unit_id, _, sid = await _tracked(client, "read-refused@example.com")
    await _set_stock(client, token, unit_id, sid, 0)
    checked = _count_checks(monkeypatch)

    async def change(statement):
        async with _appdb.SessionLocal() as session:
            await session.execute(statement)
            await session.commit()

    item = update(Supplement).where(Supplement.id == uuid.UUID(sid))
    member = update(Membership).where(Membership.family_id == uuid.UUID(unit_id))
    login = update(User).where(User.email == "read-refused@example.com")
    for refuse, allow in (
        (item.values(exclude_from_processing=True), item.values(exclude_from_processing=False)),
        (member.values(role=Role.viewer), member.values(role=Role.owner)),
        (login.values(is_demo=True), login.values(is_demo=False)),
    ):
        await change(refuse)
        [row] = await _read(client, token, unit_id)
        assert row["supply"]["status"] == "out"
        assert (checked, await _kinds(unit_id)) == ([], [])
        await change(allow)
    await _read(client, token, unit_id)
    assert await _kinds(unit_id) == [(sid, "supply_out")]


async def test_a_failed_check_never_fails_the_read(client, monkeypatch, caplog):
    token, unit_id, _, sid = await _tracked(client, "read-fails@example.com")
    await _set_stock(client, token, unit_id, sid, 0)
    real = supply_service.find_supply_alerts

    async def fail(session, family_id, now, principal):
        raise RuntimeError("PHI SQL parameters secret")

    monkeypatch.setattr(supply_service, "find_supply_alerts", fail)
    with caplog.at_level(logging.WARNING, logger="mm.supply"):
        [row] = await _read(client, token, unit_id)
    assert row["supply"]["status"] == "out"
    assert unit_id in caplog.text and "RuntimeError" in caplog.text
    assert "PHI SQL parameters secret" not in caplog.text
    monkeypatch.setattr(supply_service, "find_supply_alerts", real)
    await _read(client, token, unit_id)
    assert await _kinds(unit_id) == [(sid, "supply_out")]


async def test_an_item_only_the_readers_day_calls_low_is_checked_once_in_a_while(
    client, monkeypatch
):
    """The alert is judged on the item's own day. An item the reader's list calls low but that day
    does not is not checked again by every read, only after the pause."""
    token, unit_id, me, sid = await _tracked(client, "read-zones@example.com")
    await _set_stock(client, token, unit_id, sid, 0)
    async with _appdb.SessionLocal() as session:  # listed, but its person gets no alerts
        await session.execute(
            update(FamilyMember).where(FamilyMember.id == uuid.UUID(me)).values(is_deceased=True)
        )
        await session.commit()
    checked = _count_checks(monkeypatch)
    now = dt.datetime.now(dt.UTC)
    for seconds, checks in ((0, 1), (30, 1), (90, 2)):
        at = now + dt.timedelta(seconds=seconds)
        monkeypatch.setattr(supplement_api, "_now", lambda at=at: at)
        await _read(client, token, unit_id)
        assert (len(checked), await _kinds(unit_id)) == (checks, [])


async def test_a_supply_alert_falling_due_refreshes_open_clients(db_session):
    """An alert held for civil hours (``due_at``) puts its family in the tick's publish set
    once it falls due, so an open bell shows it at 09:00 rather than at its next poll."""
    from app.services.schedule import families_with_newly_due_reminders

    tick = dt.datetime(2026, 11, 14, 17, 2, tzinfo=dt.UTC)  # just after 09:00 in Los Angeles
    seeds = []
    for _ in range(3):  # one family per transaction: family locks are taken in sorted order
        seeds.append(await seed_crypto_family(db_session))
        await db_session.commit()
    low, out, waiting = seeds
    for seed, kind, due_at in (
        (low, "supply_low", tick - dt.timedelta(minutes=2)),
        (out, "supply_out", tick - dt.timedelta(minutes=3)),
        (waiting, "supply_low", tick + dt.timedelta(hours=2)),
    ):
        db_session.add(
            Notification(
                family_id=seed.family_id,
                member_id=seed.member_id,
                kind=kind,
                source_record_id=uuid.uuid4(),
                due_on=tick.date(),
                due_at=due_at,
            )
        )
    await db_session.commit()

    families = await families_with_newly_due_reminders(
        db_session, since=tick - dt.timedelta(minutes=6), now=tick
    )
    assert {low.family_id, out.family_id} <= families
    assert waiting.family_id not in families


# --- the bell ------------------------------------------------------------------------------


async def _alert(family_id, member_id, source_id, kind="supply_low", **values):
    async with _appdb.SessionLocal() as session:
        row = Notification(
            family_id=family_id,
            member_id=member_id,
            kind=kind,
            source_record_id=source_id,
            due_on=dt.datetime.now(dt.UTC).date(),
            **values,
        )
        session.add(row)
        await session.commit()
        return row.id


async def _bell(client, token, unit_id):
    resp = await client.get(f"/families/{unit_id}/notifications", headers=_auth(token))
    assert resp.status_code == 200, resp.text
    return [n for n in resp.json() if n["kind"] in SUPPLY_KINDS]


async def _add_regimen(client, token, unit_id, member_id, name, kind):
    resp = await client.post(
        f"/families/{unit_id}/supplements",
        json={
            "member_id": member_id,
            "kind": kind,
            "name": name,
            "supply": {"unit": "tablet", "per_dose": 1, "on_hand": 30},
        },
        headers=_auth(token),
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


async def test_next_due_names_a_held_refill_alert(client):
    """An alert held until 09:00 is what the Android wake is armed for, unless its item no longer
    has a supply to alert on (the bell would not show it either)."""
    token, unit_id, me, sid = await _tracked(client, "supply-next-due@example.com")
    fid, member = uuid.UUID(unit_id), uuid.UUID(me)

    async def next_due():
        resp = await client.get(f"/families/{unit_id}/notifications/next-due", headers=_auth(token))
        assert resp.status_code == 200, resp.text
        raw = resp.json()["next_due_at"]
        return raw and dt.datetime.fromisoformat(raw)

    assert await next_due() is None
    soon = dt.datetime.now(dt.UTC) + dt.timedelta(hours=2)
    # Already visible, or already read: neither is a coming wake.
    await _alert(fid, member, uuid.UUID(sid), due_at=soon - dt.timedelta(hours=3))
    await _alert(fid, member, uuid.UUID(sid), due_at=soon, read_at=soon - dt.timedelta(hours=3))
    assert await next_due() is None
    await _alert(fid, member, uuid.UUID(sid), "supply_out", due_at=soon)
    assert await next_due() == soon

    async with _appdb.SessionLocal() as session:
        item = await session.get(Supplement, uuid.UUID(sid))
        item.exclude_from_processing = True
        await session.commit()
    assert await next_due() is None


async def test_bell_renders_supply_alert_with_name_and_kind(client):
    token, unit_id, me, med = await _tracked(client, "supply-bell@example.com")
    fid, member = uuid.UUID(unit_id), uuid.UUID(me)
    vit = await _add_regimen(client, token, unit_id, me, "Vitamin D", "supplement")
    later = await _add_regimen(client, token, unit_id, me, "Iron", "supplement")
    low_id = await _alert(fid, member, uuid.UUID(med), "supply_low")
    out_id = await _alert(fid, member, uuid.UUID(vit), "supply_out")
    # Raised overnight: hidden until 09:00 local.
    await _alert(
        fid, member, uuid.UUID(later), due_at=dt.datetime.now(dt.UTC) + dt.timedelta(hours=2)
    )

    rows = {n["id"]: n for n in await _bell(client, token, unit_id)}
    assert set(rows) == {str(low_id), str(out_id)}
    name = rows[str(low_id)]["member_name"]
    assert name
    for row_id, kind, sid, title, regimen_kind in (
        (low_id, "supply_low", med, "Metformin", "medication"),
        (out_id, "supply_out", vit, "Vitamin D", "supplement"),
    ):
        row = rows[str(row_id)]
        assert {
            k: row[k]
            for k in (
                "kind",
                "member_id",
                "member_name",
                "read",
                "supplement_id",
                "title",
                "regimen_kind",
                "event_id",
                "event_type",
            )
        } == {
            "kind": kind,
            "member_id": me,
            "member_name": name,
            "read": False,
            "supplement_id": sid,
            "title": title,
            "regimen_kind": regimen_kind,
            "event_id": None,
            "event_type": None,
        }


async def test_bell_drops_supply_alert_when_item_private_inactive_untracked_or_deleted(
    client, monkeypatch
):
    token, unit_id, me, control = await _tracked(client, "supply-bell-drop@example.com")
    fid, member = uuid.UUID(unit_id), uuid.UUID(me)
    late = uuid.uuid4()
    async with _appdb.SessionLocal() as session:
        session.add(FamilyMember(id=late, family_id=fid, display_name="Grandpa"))
        await session.commit()
    items = {
        name: await _add_regimen(client, token, unit_id, me, name, "medication")
        for name in ("Private", "Paused", "Untracked", "Deleted")
    }
    items["Deceased"] = await _add_regimen(
        client, token, unit_id, str(late), "Warfarin", "medication"
    )
    shown = await _alert(fid, member, uuid.UUID(control), "supply_out")
    for name, sid in items.items():
        await _alert(fid, late if name == "Deceased" else member, uuid.UUID(sid))
    await _alert(fid, member, uuid.uuid4())  # an item that never existed
    async with _appdb.SessionLocal() as session:
        for name, values in (
            ("Private", {"exclude_from_processing": True}),
            ("Paused", {"active": False}),
            ("Untracked", {"tracks_supply": False}),
        ):
            await session.execute(
                update(Supplement).where(Supplement.id == uuid.UUID(items[name])).values(**values)
            )
        # Removed underneath its alert (``source_record_id`` has no foreign key).
        await session.execute(
            delete(Supplement).where(Supplement.id == uuid.UUID(items["Deleted"]))
        )
        await session.execute(
            update(FamilyMember).where(FamilyMember.id == late).values(is_deceased=True)
        )
        await session.commit()

    assert [n["id"] for n in await _bell(client, token, unit_id)] == [str(shown)]

    # With only dropped supply alerts (and no reminder), the bell opens no cipher at all.
    async with _appdb.SessionLocal() as session:
        await session.execute(delete(Notification).where(Notification.id == shown))
        await session.commit()

    def refuse(*args, **kwargs):
        raise AssertionError("no surfacing row needs a key")

    monkeypatch.setattr("app.api.schedule.open_family_cipher", refuse)
    assert await _bell(client, token, unit_id) == []


async def test_bell_drops_supply_alert_once_the_course_is_complete(client):
    """A course that ended after its alert fired is paused, never alerted: the bell
    stops showing the alert, on the day basis the regimen list judges the course on."""
    token, unit_id, me, _ = await _tracked(client, "supply-bell-course@example.com")
    fid, member = uuid.UUID(unit_id), uuid.UUID(me)
    today = dt.datetime.now(dt.UTC).date()
    ended = await _add_regimen(client, token, unit_id, me, "Amoxicillin", "medication")
    running = await _add_regimen(client, token, unit_id, me, "Prednisolone", "medication")
    async with _appdb.SessionLocal() as session:
        for sid, ended_on in (
            (ended, today - dt.timedelta(days=3)),
            (running, today + dt.timedelta(days=3)),
        ):
            await session.execute(
                update(Supplement)
                .where(Supplement.id == uuid.UUID(sid))
                .values(is_course=True, started_on=today - dt.timedelta(days=10), ended_on=ended_on)
            )
        await session.commit()
    await _alert(fid, member, uuid.UUID(ended))
    shown = await _alert(fid, member, uuid.UUID(running))

    listed = {
        row["id"]: row
        for row in (
            await client.get(
                f"/families/{unit_id}/supplements",
                params={"include_inactive": "true"},
                headers=_auth(token),
            )
        ).json()
    }
    assert (listed[ended]["course_complete"], listed[ended]["supply"]["status"]) == (True, "paused")
    assert listed[running]["course_complete"] is False
    assert [n["id"] for n in await _bell(client, token, unit_id)] == [str(shown)]


@pytest.mark.parametrize(
    ("now", "ended"),
    [
        # The course's last day, 11-14, is over in Auckland while Los Angeles is still on it...
        (dt.datetime(2026, 11, 14, 18, 0, tzinfo=dt.UTC), True),
        # ...and is still running there late on the 14th, when both are on it.
        (dt.datetime(2026, 11, 14, 10, 30, tzinfo=dt.UTC), False),
    ],
)
@pytest.mark.parametrize("account_tz", ["America/Los_Angeles", "Pacific/Kiritimati"])
async def test_scan_list_and_bell_agree_on_a_courses_last_day(
    client, monkeypatch, now, ended, account_tz
):
    """A course ends on its schedule's own day everywhere, whatever zone the reader is in."""
    token, unit_id, me, sid = await _tracked(
        client, f"supply-last-day-{ended}-{account_tz[:4]}@example.com"
    )
    patched = await client.patch("/me", json={"timezone": account_tz}, headers=_auth(token))
    assert patched.status_code == 200, patched.text
    last_day = dt.date(2026, 11, 14)
    async with _appdb.SessionLocal() as session:
        item = await session.get(Supplement, uuid.UUID(sid))
        assert item is not None
        item.schedule = {**(item.schedule or {}), **AUCKLAND_DAILY}
        item.is_course, item.started_on, item.ended_on = True, dt.date(2026, 11, 1), last_day
        await session.commit()
    await _alert(uuid.UUID(unit_id), uuid.UUID(me), uuid.UUID(sid))
    monkeypatch.setattr("app.api.supplement._now", lambda: now)
    monkeypatch.setattr("app.api.schedule._now", lambda: now)

    listed = await client.get(f"/families/{unit_id}/supplements", headers=_auth(token))
    [row] = [r for r in listed.json() if r["id"] == sid]
    assert row["course_complete"] is ended
    assert row["days_remaining"] == (None if ended else 0)
    assert (row["supply"]["status"] == "paused") is ended
    assert (await _bell(client, token, unit_id) == []) is ended

    scanned: list[uuid.UUID] = []
    real = supplement_service.decrypt_payload
    monkeypatch.setattr(
        supplement_service,
        "decrypt_payload",
        lambda cipher, supp: scanned.append(supp.id) or real(cipher, supp),
    )
    async with _appdb.SessionLocal() as session:
        await find_supply_alerts(session, uuid.UUID(unit_id), now, PRINCIPAL)
    assert (scanned == []) is ended
