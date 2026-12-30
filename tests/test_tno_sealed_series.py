"""Custom series names and the chart cache of a family whose names are stored sealed.

Typed names fold onto the stored spelling as on every other family, two series that differ only in
case stay apart, and a chart read with the family's keys rebuilds a stale cache."""

from __future__ import annotations

import datetime
import io
import json
import time
import uuid
import zipfile
from collections import Counter

import pytest
import pytest_asyncio
from sqlalchemy import select, update

import app.db as _db
from app.export.portable import build_portable_archive, import_portable_archive
from app.models.clinical_data_repair import ClinicalDataRepairState
from app.models.family import FamilyMember, Membership, Role
from app.models.measurement import (
    Measurement,
    MeasurementChunk,
    MeasurementDailyRollup,
    MeasurementRollupState,
    MetricType,
)
from app.models.schedule import CalendarEvent, EventStatus
from app.security.boundary import _fold_vault_batches_with_cipher, open_family_cipher
from app.security.grant_context import EPOCH_STORE, with_vault_bundle
from app.security.principal import Principal
from app.security.vault_grant import VaultKeyBundle, seal_vault_grant
from app.services import measurement as svc
from app.services.hubs.series import count_raw, read_buckets
from app.services.measurement import ROLLUP_PAYLOAD_VERSION, mark_rollups_stale
from app.services.schedule import (
    _encrypt_into,
    decrypt_event,
    generate_due_reminders,
)
from app.tasks import InlineDispatcher
from tests.compaction_helpers import compact_family
from tests.hub_helpers import resolve_ctx
from tests.session_cases import issue_access
from tests.test_tno_grants_and_lazy_batches import _seed_tno_family
from tests.test_tno_one_way_measurements import MARKER, _second_tno_family
from tests.test_tno_read_fold_roles import _add_login

AT = "2026-06-01T10:00:00Z"


class Fam:
    @classmethod
    async def seed(cls, client, email: str) -> Fam:
        seeded = await _seed_tno_family(email=email)
        return cls(client, seeded, await issue_access(seeded[0]))

    def __init__(self, client, seeded, token):
        self.client = client
        self.uid, self.fid, self.mid, _, self.dk, self.dk_private, self.vault, _ = seeded
        self.token = token

    @property
    def bundle(self) -> VaultKeyBundle:
        return self.keys()

    def keys(self, *, seed=True, private=False) -> VaultKeyBundle:
        return VaultKeyBundle(
            family_id=self.fid,
            key_epoch=1,
            dk_standard=bytearray(self.dk),
            dk_private=bytearray(self.dk_private) if private else None,
            priv_vault_seed=bytearray(self.vault.seed) if seed else None,
        )

    async def send(
        self, method: str, path: str, *, token=None, keyed=True, bundle=None, asks=None, **kw
    ):
        """``asks``: the code of the 428 this request must be answered with."""
        token = token or self.token
        path = f"/families/{self.fid}/{path}"
        headers = {"Authorization": f"Bearer {token}"}
        if keyed:
            headers["X-Vault-Grant"] = seal_vault_grant(
                epoch=EPOCH_STORE.current_epoch(),
                bundle=bundle or self.bundle,
                bearer_token=token,
                method=method,
                path=path,
                timestamp=int(time.time()),
            )
        else:
            headers |= MARKER
        r = await self.client.request(method, path, headers=headers, **kw)
        if asks:
            assert (r.status_code, r.json()["detail"]["code"]) == (428, asks), r.text
            return None
        assert r.status_code in (200, 201), r.text
        return r.json()

    def reading(self, name, value=1.0, at=AT, **extra) -> dict:
        return {
            "member_id": str(self.mid),
            "metric_type": "other",
            "custom_metric": name,
            "unit": "mmol/L",
            "value": value,
            "measured_at": at,
        } | extra

    async def bell(self) -> list[str]:
        """The series names of the reminders the bell shows."""
        async with _db.SessionLocal() as s:
            today = datetime.datetime.now(tz=datetime.UTC).date()
            await generate_due_reminders(s, self.fid, today, Principal.worker("test"))
            await s.commit()
        shown = await self.send("GET", "notifications")
        return [n["custom_metric"] for n in shown if n["kind"] == "reminder"]

    async def log(self, name, value=1.0, at=AT, **extra):
        return await self.send("POST", "measurements", json=self.reading(name, value, at, **extra))

    async def remind(self, name, bundle=None, **extra):
        today = datetime.datetime.now(tz=datetime.UTC).date()
        return await self.send(
            "POST",
            "events",
            json={
                "member_id": str(self.mid),
                "event_type": "measurement",
                "title": "Measure",
                "scheduled_for": today.isoformat(),
                "metric_type": "other",
                "custom_metric": name,
            }
            | extra,
            bundle=bundle,
        )

    async def batch(self, *readings, keyed=True, source="manual"):
        return await self.send(
            "POST",
            "measurements/batch",
            json={"source": source, "measurements": list(readings)},
            keyed=keyed,
        )

    async def stored(self) -> list[tuple[str, float]]:
        rows = await self.send("GET", "measurements", params={"start": "2020-01-01"})
        return sorted((r["custom_metric"], r["value"]) for r in rows)

    async def daily(self, name=None, **kw):
        params = {"start": "2020-01-01", "end": "2026-12-01"}
        if name:
            params |= {"metric_type": "other", "custom_metric": name}
        return await self.send("GET", "measurements/daily", params=params, **kw)

    async def state(self) -> MeasurementRollupState:
        async with _db.SessionLocal() as s:
            return await s.scalar(
                select(MeasurementRollupState).where(MeasurementRollupState.family_id == self.fid)
            )

    async def stale(self, since=None):
        async with _db.SessionLocal() as s:
            await mark_rollups_stale(s, self.fid, since=since)
            await s.commit()


@pytest_asyncio.fixture
async def fam(client):
    async with _db.SessionLocal() as s:
        conn = await s.connection()
        for table in (
            MeasurementDailyRollup,
            MeasurementRollupState,
            MeasurementChunk,
            ClinicalDataRepairState,
        ):
            await conn.run_sync(lambda c, t=table: t.__table__.create(c, checkfirst=True))
        await s.commit()
    return await Fam.seed(client, "sealed-series@example.com")


# --- typed names (single, batch, overwrite) ----------------------------------------------------


@pytest.mark.asyncio
async def test_a_typed_variant_joins_the_stored_series(fam):
    await fam.log("Blood Ketones", 1.0)
    out = await fam.log("  blood   KETONES ", 2.0, "2026-06-02T10:00:00Z")
    assert out["custom_metric"] == "Blood Ketones"
    await fam.batch(
        fam.reading("blood ketones", 3.0, "2026-06-03T10:00:00Z"),
        fam.reading("Water", 4.0, "2026-06-03T10:00:00Z"),
        fam.reading("water", 5.0, "2026-06-04T10:00:00Z"),
    )
    assert await fam.stored() == [
        ("Blood Ketones", 1.0),
        ("Blood Ketones", 2.0),
        ("Blood Ketones", 3.0),
        ("Water", 4.0),
        ("Water", 5.0),
    ]
    assert [d["mean"] for d in (await fam.daily("Blood Ketones"))["days"]] == [1.0, 2.0, 3.0]


@pytest.mark.asyncio
@pytest.mark.parametrize("batch", [False, True])
async def test_an_overwrite_under_a_variant_replaces_the_reading(fam, batch):
    await fam.log("Ketones", 1.0)
    if batch:
        await fam.batch(fam.reading("ketones", 2.0, overwrite=True))
    else:
        await fam.log("ketones", 2.0, overwrite=True)
    assert await fam.stored() == [("Ketones", 2.0)]


@pytest.mark.asyncio
async def test_a_reading_edited_where_it_is_keeps_its_name_sealed(fam):
    """Its copy is in a family this person may only read now, so the overwrite keeps the row."""
    other, _ = await _second_tno_family(fam.uid)
    [first] = await fam.batch(fam.reading("Ketones", 1.0, overwrite=True))
    async with _db.SessionLocal() as s:
        before = {m.family_id: m for m in await s.scalars(select(Measurement))}
        await s.execute(
            update(Membership).where(Membership.family_id == other).values(role=Role.viewer)
        )
        await s.commit()
    [out] = await fam.batch(fam.reading("ketones", 2.0, overwrite=True))
    assert (out["id"], out["custom_metric"]) == (first["id"], "Ketones")
    assert await fam.stored() == [("Ketones", 2.0)]
    assert [d["mean"] for d in (await fam.daily("Ketones"))["days"]] == [2.0]
    async with _db.SessionLocal() as s:
        after = {m.family_id: m for m in await s.scalars(select(Measurement))}
    assert after[fam.fid].custom_metric == before[fam.fid].custom_metric != "Ketones"
    assert after[other].value_ciphertext == before[other].value_ciphertext


@pytest.mark.asyncio
@pytest.mark.parametrize("batch", [False, True])
async def test_a_separate_series_that_differs_in_case_is_never_replaced(fam, batch):
    """A device's name is kept as sent, so its series can differ from a typed one only in case."""
    await fam.log("Ketones", 1.0)
    await fam.batch(fam.reading("ketones", 9.0), source="device")
    assert await fam.stored() == [("Ketones", 1.0), ("ketones", 9.0)]

    async def overwrite(name, value):
        if batch:
            await fam.batch(fam.reading(name, value, overwrite=True))
        else:
            await fam.log(name, value, overwrite=True)

    await overwrite("Ketones", 2.0)
    assert await fam.stored() == [("Ketones", 2.0), ("ketones", 9.0)]
    await overwrite("KETONES", 3.0)
    assert await fam.stored() == [("Ketones", 3.0), ("ketones", 9.0)]


@pytest.mark.asyncio
async def test_series_that_differ_in_case_have_their_own_charts_and_packed_days(fam):
    await fam.log("Ketones", 1.0)
    hours = [f"2026-06-01T{hour:02}:00:00Z" for hour in range(24)]  # a day too small never packs
    for name, value in (("ketones", 9.0), ("KETONES", 5.0)):
        await fam.batch(*(fam.reading(name, value, at) for at in hours), source="device")

    async def charts():
        return [
            [(d["custom_metric"], d["mean"], d["count"]) for d in (await fam.daily(n))["days"]]
            for n in ("Ketones", "ketones", "KETONES")
        ]

    apart = [[("Ketones", 1.0, 1)], [("ketones", 9.0, 24)], [("KETONES", 5.0, 24)]]
    assert await charts() == apart
    settled = datetime.datetime.now(tz=datetime.UTC) + datetime.timedelta(days=2)
    async with _db.SessionLocal() as s:
        with with_vault_bundle(fam.bundle):
            await compact_family(s, fam.fid, now=settled)
        assert len(list(await s.scalars(select(MeasurementChunk)))) == 2
    assert Counter(await fam.stored()) == {
        ("Ketones", 1.0): 1,
        ("ketones", 9.0): 24,
        ("KETONES", 5.0): 24,
    }
    assert await charts() == apart
    # A packed series still gives its spelling to a typed name.
    assert (await fam.log("KETONES", 6.0, "2026-06-02T10:00:00Z"))["custom_metric"] == "KETONES"


@pytest.mark.asyncio
async def test_a_typed_name_folds_onto_a_reading_that_was_stored_without_keys(fam):
    await fam.batch(fam.reading("Ketones", 1.0), keyed=False, source="device")
    assert (await fam.log("ketones", 2.0, "2026-06-02T10:00:00Z"))["custom_metric"] == "Ketones"
    await fam.batch(fam.reading("Water", 1.0), keyed=False, source="device")
    await fam.batch(fam.reading("water", 2.0, "2026-06-02T10:00:00Z"))
    assert {name for name, _ in await fam.stored()} == {"Ketones", "Water"}


@pytest.mark.asyncio
async def test_a_typed_name_asks_for_the_seed_while_a_reading_has_no_name(fam):
    """An ordinary request leaves the seed out, so the app is asked for it and sends it again."""
    await fam.batch(fam.reading("Ketones", 1.0), keyed=False, source="device")
    typed = fam.reading("ketones", 2.0, "2026-06-02T10:00:00Z")
    lean = {"bundle": fam.keys(seed=False)}
    await fam.send("POST", "measurements", json=typed, asks="vault_pending_batches", **lean)
    assert (await fam.send("POST", "measurements", json=typed))["custom_metric"] == "Ketones"
    # Named by that write, so the next one isn't asked.
    typed = fam.reading("KETONES", 3.0, "2026-06-03T10:00:00Z")
    out = await fam.send("POST", "measurements", json=typed, **lean)
    assert out["custom_metric"] == "Ketones"


@pytest.mark.asyncio
async def test_a_name_that_cannot_be_read_is_never_folded_onto(fam):
    await fam.log("Ketones", 1.0)
    async with _db.SessionLocal() as s:
        await s.execute(update(Measurement).values(value_ciphertext=b"damaged"))
        await s.commit()
    assert (await fam.log("ketones", 2.0, "2026-06-02T10:00:00Z"))["custom_metric"] == "ketones"


@pytest.mark.asyncio
async def test_a_reminder_and_its_readings_share_one_spelling(fam):
    remind = fam.remind
    # The reminder first: the reading takes its spelling.
    assert (await remind("Ketones"))["custom_metric"] == "Ketones"
    assert (await fam.log("ketones", 1.0))["custom_metric"] == "Ketones"
    # The reading first: the reminder takes the reading's, on create and on edit.
    await fam.log("Water", 1.0)
    event = await remind("water")
    assert event["custom_metric"] == "Water"
    out = await fam.send("PATCH", f"events/{event['id']}", json={"custom_metric": "KETONES"})
    assert out["custom_metric"] == "Ketones"
    # The old spelling, its own or another reminder's, doesn't hold a correction back.
    event = await remind("mood")
    assert (await remind("MOOD"))["custom_metric"] == "mood"
    out = await fam.send("PATCH", f"events/{event['id']}", json={"custom_metric": "Mood"})
    assert out["custom_metric"] == "Mood"


@pytest.mark.asyncio
async def test_only_an_open_reminder_gives_its_spelling_and_a_reading_comes_first(fam):
    event = await fam.remind("ketones")
    async with _db.SessionLocal() as s:
        await s.execute(update(CalendarEvent).values(status=EventStatus.cancelled))
        await s.commit()
    assert (await fam.log("Ketones", 1.0))["custom_metric"] == "Ketones"
    async with _db.SessionLocal() as s:
        await s.execute(update(CalendarEvent).values(status=EventStatus.scheduled))
        await s.commit()
    assert event["custom_metric"] == "ketones"
    # The open reminder still says "ketones"; the readings say "Ketones".
    out = await fam.log("ketones", 2.0, "2026-06-02T10:00:00Z")
    assert out["custom_metric"] == "Ketones"


@pytest.mark.asyncio
async def test_a_private_reminder_neither_blocks_a_typed_name_nor_lends_it_its_own(fam):
    await fam.remind("ketones")
    async with _db.SessionLocal() as s:
        with with_vault_bundle(fam.keys(private=True)):
            async with open_family_cipher(s, fam.fid, Principal.worker("t"), reason="t") as cipher:
                event = await s.scalar(select(CalendarEvent))
                content = decrypt_event(cipher, event)
                event.exclude_from_processing = True
                _encrypt_into(cipher, event, content, private=True, raw_custom_metric="ketones")
        await s.commit()
    assert (await fam.log("Ketones", 1.0))["custom_metric"] == "Ketones"


@pytest.mark.asyncio
async def test_a_reminder_linked_to_a_private_record_does_not_block_a_typed_name(fam):
    full = {"bundle": fam.keys(private=True)}
    record = await fam.send(
        "POST",
        "records",
        json={
            "member_id": str(fam.mid),
            "record_type": "condition",
            "title": "Private",
            "exclude_from_processing": True,
        },
        **full,
    )
    event = await fam.remind("ketones", record_id=record["id"], bundle=full["bundle"])
    await fam.send("PATCH", f"events/{event['id']}", json={"title": "Measure it"}, **full)
    assert (await fam.log("Water", 1.0))["custom_metric"] == "Water"


@pytest.mark.asyncio
async def test_a_typed_reading_meets_a_reminder_whose_series_a_device_spelled_otherwise(fam):
    now = datetime.datetime.now(tz=datetime.UTC)
    event = await fam.remind("ketones")
    earlier = (now - datetime.timedelta(days=3)).isoformat()
    await fam.batch(fam.reading("Ketones", 1.0, earlier), source="device")
    assert (await fam.log("ketones", 2.0, now.isoformat()))["custom_metric"] == "Ketones"
    async with _db.SessionLocal() as s:
        # What the bell compares: the reminder's index and the readings', without any key.
        series = await s.scalar(select(CalendarEvent.custom_metric))
        due = {(fam.mid, MetricType.other, series, now.date())}
        assert await svc.satisfied_measurement_days(s, due, fam.fid) == due
    [shown] = await fam.send("GET", "events")
    assert (shown["custom_metric"], shown["title"]) == ("Ketones", event["title"])


@pytest.mark.asyncio
@pytest.mark.parametrize("keyed", [True, False])
async def test_a_device_reading_in_other_letters_clears_a_reminder(fam, keyed):
    now = datetime.datetime.now(tz=datetime.UTC).isoformat()
    event = await fam.remind("ketones")
    await fam.remind("Water")
    assert sorted(await fam.bell()) == ["Water", "ketones"]
    await fam.batch(fam.reading("Ketones", 1.0, now), source="device", keyed=keyed)
    if not keyed:
        await fam.stored()  # a read with the family's keys names the reading
    assert await fam.bell() == ["Water"]
    shown = {e["id"]: e for e in await fam.send("GET", "events")}
    assert shown[event["id"]]["custom_metric"] == "Ketones"
    assert shown[event["id"]]["title"] == event["title"]


@pytest.mark.asyncio
async def test_a_reminder_follows_the_newest_reading_of_its_series(fam):
    now = datetime.datetime.now(tz=datetime.UTC)
    await fam.remind("ketones")

    async def send(name, days_ago):
        at = (now - datetime.timedelta(days=days_ago)).isoformat()
        await fam.batch(fam.reading(name, 1.0, at), source="device")
        [shown] = await fam.send("GET", "events")
        return shown["custom_metric"]

    assert await send("Ketones", 3) == "Ketones"
    assert await send("KETONES", 900) == "Ketones"  # old history doesn't take the reminder along
    assert await send("KETONES", 2) == "KETONES"
    assert await fam.bell() == ["KETONES"]
    assert await send("Ketones", 0) == "Ketones"
    assert await fam.bell() == []


@pytest.mark.asyncio
async def test_old_history_does_not_outrank_packed_readings(fam):
    await fam.remind("Ketones")
    hours = [f"2026-06-01T{hour:02}:00:00Z" for hour in range(24)]
    await fam.batch(*(fam.reading("Ketones", 1.0, at) for at in hours), source="device")
    settled = datetime.datetime.now(tz=datetime.UTC) + datetime.timedelta(days=2)
    async with _db.SessionLocal() as s:
        with with_vault_bundle(fam.bundle):
            await compact_family(s, fam.fid, now=settled)
        assert list(await s.scalars(select(Measurement))) == []
    await fam.batch(fam.reading("KETONES", 1.0, "2024-01-01T10:00:00Z"), source="device")
    [shown] = await fam.send("GET", "events")
    assert shown["custom_metric"] == "Ketones"


@pytest.mark.asyncio
async def test_a_respelled_reminder_keeps_an_edit_saved_meanwhile(fam):
    """A read loads its events, waits for the family's lock, and only then opens the readings
    that were stored without keys."""
    event = await fam.remind("ketones")
    await fam.batch(fam.reading("Ketones", 1.0), keyed=False, source="device")
    async with _db.SessionLocal() as s:
        stale = await s.scalar(select(CalendarEvent))
        await s.commit()  # sessions keep what they loaded
        await fam.send(
            "PATCH",
            f"events/{event['id']}",
            json={"title": "Edited"},
            bundle=fam.keys(seed=False),
        )
        with with_vault_bundle(fam.bundle):
            async with open_family_cipher(s, fam.fid, Principal.worker("t"), reason="t") as cipher:
                await _fold_vault_batches_with_cipher(s, fam.fid, cipher)
        await s.commit()
        assert stale.id == uuid.UUID(event["id"])
    [shown] = await fam.send("GET", "events")
    assert (shown["custom_metric"], shown["title"]) == ("Ketones", "Edited")


@pytest.mark.asyncio
async def test_open_screens_hear_of_a_respelled_reminder(fam, monkeypatch):
    heard = []

    async def publish(_redis, _family_id, resource):
        heard.append(resource)

    monkeypatch.setattr("app.api.measurement.publish_change", publish)
    monkeypatch.setattr("app.realtime.publish_change", publish)
    await fam.remind("ketones")
    await fam.batch(fam.reading("Water", 1.0), source="device")
    assert heard == ["measurements"]
    await fam.batch(fam.reading("Ketones", 1.0), source="device")
    assert heard[1:] == ["measurements", "events", "notifications"]


@pytest.mark.asyncio
async def test_a_device_reading_leaves_a_private_reminder_alone(fam):
    await fam.remind("ketones")
    async with _db.SessionLocal() as s:
        with with_vault_bundle(fam.keys(private=True)):
            async with open_family_cipher(s, fam.fid, Principal.worker("t"), reason="t") as cipher:
                event = await s.scalar(select(CalendarEvent))
                content = decrypt_event(cipher, event)
                event.exclude_from_processing = True
                _encrypt_into(cipher, event, content, private=True, raw_custom_metric="ketones")
        await s.commit()
        before = event.title_ciphertext
    await fam.batch(fam.reading("Ketones", 1.0), source="device")
    async with _db.SessionLocal() as s:
        assert await s.scalar(select(CalendarEvent.title_ciphertext)) == before


@pytest.mark.asyncio
async def test_history_copied_to_another_family_keeps_its_series_names(fam):
    await fam.log("Ketones", 1.0)
    await fam.batch(fam.reading("Water", 2.0), source="device")
    other = await Fam.seed(fam.client, "other-family@example.com")
    async with _db.SessionLocal() as s:
        s.add(Membership(user_id=fam.uid, family_id=other.fid, role=Role.owner))
        await s.execute(
            update(FamilyMember).where(FamilyMember.id == other.mid).values(user_id=fam.uid)
        )
        await s.commit()
    assert (await fam.send("POST", "profile-sync"))["mirrored"] == 2
    async with _db.SessionLocal() as s:
        copies = select(Measurement.custom_metric).where(Measurement.family_id == other.fid)
        assert set(await s.scalars(copies)) == {"h1:v3blind"}  # the name is only in the sealed text
    assert await other.stored() == [("Ketones", 1.0), ("Water", 2.0)]


@pytest.mark.asyncio
async def test_an_edit_that_keeps_the_series_name_does_not_ask_for_the_seed(fam):
    event = await fam.remind("ketones")
    await fam.batch(fam.reading("Water", 1.0), keyed=False, source="device")
    out = await fam.send(
        "PATCH",
        f"events/{event['id']}",
        json={"title": "Measure it", "custom_metric": "ketones"},
        bundle=fam.keys(seed=False),
    )
    assert (out["title"], out["custom_metric"]) == ("Measure it", "ketones")


@pytest.mark.asyncio
async def test_a_reminder_name_reaches_only_a_save_that_folds_a_typed_name(fam):
    """The voice parser is given the series names of readings, never of reminders."""
    await fam.log("Ketones", 1.0)
    await fam.remind("Secret")

    async def names(**kw):
        async with _db.SessionLocal() as s:
            with with_vault_bundle(fam.bundle):
                return await svc.custom_metric_names(
                    s, fam.fid, fam.mid, Principal.worker("test"), **kw
                )

    assert await names() == ["Ketones"]
    assert await names(reminders=True) == ["Ketones", "Secret"]


@pytest.mark.asyncio
async def test_a_hub_reads_the_packed_buckets_of_a_sealed_series(fam):
    now = datetime.datetime.now(tz=datetime.UTC)
    ages = (40, 30, 2)
    for days in ages:
        await fam.log("Ketones", 1.0, (now - datetime.timedelta(days=days)).isoformat())
    window = (now - datetime.timedelta(days=60), now)
    with with_vault_bundle(fam.bundle):
        async with resolve_ctx(fam.fid, fam.mid) as ctx:
            assert await count_raw(ctx, MetricType.other, "Ketones", *window) == 3
            buckets, _ = await read_buckets(
                ctx, MetricType.other, "Ketones", "day", *(at.date() for at in window)
            )
    assert [b.count for b in buckets] == [1, 1, 1]


@pytest.mark.asyncio
async def test_an_archive_import_gives_a_reminder_the_spelling_of_its_readings(fam):
    await fam.remind("ketones")
    async with _db.SessionLocal() as s:  # not open while the reading arrives, or it is respelled
        await s.execute(update(CalendarEvent).values(status=EventStatus.cancelled))
        await s.commit()
    await fam.batch(fam.reading("Ketones", 1.0), source="device")
    async with _db.SessionLocal() as s:
        await s.execute(update(CalendarEvent).values(status=EventStatus.scheduled))
        await s.commit()
    principal = Principal.user(str(fam.uid))
    async with _db.SessionLocal() as s:
        with with_vault_bundle(fam.bundle):
            spool, _name = await build_portable_archive(s, fam.fid, principal)
    with spool:
        archive = spool.read()
    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        manifest = json.loads(z.read("manifest.json"))
        archived = json.loads(z.read("data/measurements.json"))
    # The viewer finds a series' policy by the name its readings carry.
    policies = manifest["resolved_measurement_ranges"]["app"]
    assert {p["custom_metric"] for p in policies} == {r["custom_metric"] for r in archived}
    async with _db.SessionLocal() as s:
        with with_vault_bundle(fam.bundle):
            await import_portable_archive(
                s, fam.fid, archive, principal, dispatcher=InlineDispatcher()
            )
            await s.commit()
    assert await fam.stored() == [("Ketones", 1.0)] * 2  # the archive holds the name, not its hash
    async with _db.SessionLocal() as s:
        reading = await s.scalar(select(Measurement.custom_metric).limit(1))
        reminders = list(await s.scalars(select(CalendarEvent.custom_metric)))
    assert len(reminders) == 2 and reminders.count(reading) == 1


# --- the chart cache ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_keyed_chart_read_completes_a_stale_cache(fam):
    for day in (1, 2, 3):
        await fam.log("Ketones", float(day), f"2026-06-0{day}T10:00:00Z")
    await fam.stale()
    async with _db.SessionLocal() as s:
        await s.execute(MeasurementDailyRollup.__table__.delete())
        await s.commit()
    out = await fam.daily("Ketones")
    assert out["coverage"]["complete"] is True
    assert [d["mean"] for d in out["days"]] == [1.0, 2.0, 3.0]
    assert (await fam.state()).version == ROLLUP_PAYLOAD_VERSION


@pytest.mark.asyncio
async def test_a_keyless_write_costs_only_its_own_days(fam, monkeypatch):
    for day in (1, 2, 3):
        await fam.log("Ketones", float(day), f"2026-06-0{day}T10:00:00Z")
    await fam.daily()
    assert (await fam.state()).version == ROLLUP_PAYLOAD_VERSION
    await fam.batch(
        fam.reading("Ketones", 5.0, "2026-06-03T12:00:00Z"), keyed=False, source="device"
    )
    state = await fam.state()
    assert (state.version, state.built_through) == (
        -ROLLUP_PAYLOAD_VERSION,
        datetime.date(2026, 6, 2),
    )
    built = []
    refresh = svc._refresh_rollups

    async def track(*args, **kw):
        built.append({k[3].day for k in kw["keys"]})
        await refresh(*args, **kw)

    monkeypatch.setattr(svc, "_refresh_rollups", track)
    out = await fam.daily("Ketones")
    assert out["coverage"]["complete"] is True and out["coverage"]["version"] == 4
    assert [d["count"] for d in out["days"]] == [1, 1, 2]
    assert built == [{3}]


@pytest.mark.asyncio
async def test_a_chart_read_asks_for_the_seed_that_keyless_readings_need(fam):
    lean = fam.keys(seed=False)
    await fam.batch(fam.reading("Ketones", 1.0), keyed=False, source="device")
    await fam.daily(bundle=lean, asks="vault_pending_batches")
    vid, _ = await _add_login(fam.fid, "sealed-seed-viewer@example.com", Role.viewer)
    viewer = await issue_access(vid)
    assert (await fam.daily(token=viewer, bundle=lean))["coverage"]["complete"] is False
    assert (await fam.daily())["coverage"]["complete"] is True
    assert (await fam.daily(bundle=lean))["coverage"]["complete"] is True


@pytest.mark.asyncio
async def test_a_keyless_reading_of_the_first_possible_day_is_stored(fam):
    await fam.batch(
        fam.reading("Ketones", 1.0, "0001-01-01T00:00:00Z"), keyed=False, source="device"
    )
    assert (await fam.state()).version == 0


@pytest.mark.asyncio
async def test_an_earlier_write_lowers_the_trusted_days_and_a_later_one_does_not(fam):
    await fam.log("Ketones", 1.0)
    await fam.daily()
    day = datetime.date(2026, 6, 10)
    await fam.stale(day)
    await fam.stale(day + datetime.timedelta(days=5))
    assert (await fam.state()).built_through == datetime.date(2026, 6, 9)
    await fam.stale(datetime.date(2026, 6, 3))
    assert (await fam.state()).built_through == datetime.date(2026, 6, 2)
    # A whole-cache invalidation trusts nothing, and no later write may trust it again.
    await fam.stale()
    await fam.stale(day)
    state = await fam.state()
    assert (state.version, state.built_through) == (0, None)


@pytest.mark.asyncio
async def test_a_checkpoint_of_another_payload_version_is_not_trusted(fam):
    for day in (1, 2):
        await fam.log("Ketones", float(day), f"2026-06-0{day}T10:00:00Z")
    async with _db.SessionLocal() as s:
        await s.execute(MeasurementDailyRollup.__table__.delete())
        await s.execute(
            update(MeasurementRollupState).values(
                version=-(ROLLUP_PAYLOAD_VERSION - 1), built_through=datetime.date(2026, 6, 1)
            )
        )
        await s.commit()
    out = await fam.daily("Ketones")
    assert out["coverage"]["complete"] is True
    assert [d["mean"] for d in out["days"]] == [1.0, 2.0]


@pytest.mark.asyncio
async def test_a_long_history_is_built_over_several_reads(fam, monkeypatch):
    for day in (1, 2, 3):
        await fam.log("Ketones", float(day), f"2026-06-0{day}T10:00:00Z")
    await fam.stale()
    monkeypatch.setattr(svc, "_SEALED_WINDOW_READINGS", 1)
    window = svc._rebuild_sealed_window

    async def one_window(*args):
        await window(*args)
        return False

    monkeypatch.setattr(svc, "_rebuild_sealed_window", one_window)
    assert (await fam.daily())["coverage"]["complete"] is False
    assert (await fam.state()).built_through == datetime.date(2026, 6, 2)
    monkeypatch.setattr(svc, "_rebuild_sealed_window", window)
    assert (await fam.daily())["coverage"]["complete"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["time ran out", "a write holds the family"])
async def test_an_unfinished_rebuild_asks_for_another_read(fam, monkeypatch, why):
    for day in (1, 2, 3):
        await fam.log("Ketones", float(day), f"2026-06-0{day}T10:00:00Z")
    await fam.stale()
    with monkeypatch.context() as m:
        if why == "time ran out":
            m.setattr(svc, "_SEALED_REBUILD_SECONDS", 0.0)
        else:

            async def busy(*args, **options):
                return False

            m.setattr(svc, "acquire_family_crypto_lock", busy)
        coverage = (await fam.daily())["coverage"]
        assert coverage["complete"] is False and coverage["rebuilding"] is True
    coverage = (await fam.daily())["coverage"]
    assert coverage["complete"] is True and coverage["rebuilding"] is False


@pytest.mark.asyncio
async def test_only_a_login_that_may_write_rebuilds(fam):
    await fam.log("Ketones", 1.0)
    await fam.stale()
    vid, _ = await _add_login(fam.fid, "sealed-series-viewer@example.com", Role.viewer)
    viewer = await issue_access(vid)
    coverage = (await fam.daily(token=viewer))["coverage"]
    # Their next read gets no further, so nothing asks for it.
    assert coverage["complete"] is False and coverage["rebuilding"] is False
    assert (await fam.state()).version == 0
    assert (await fam.daily())["coverage"]["complete"] is True


@pytest.mark.asyncio
async def test_an_unreadable_reading_pauses_the_rebuild_for_a_week(fam, monkeypatch):
    await fam.log("Ketones", 1.0)
    async with _db.SessionLocal() as s:
        [row] = list(await s.scalars(select(Measurement)))
        good = row.value_ciphertext
        row.value_ciphertext = b"damaged"
        await s.commit()
    await fam.stale()
    assert (await fam.daily())["coverage"]["complete"] is False
    async with _db.SessionLocal() as s:
        assert (await s.scalar(select(ClinicalDataRepairState))).phase == "paused"
        await s.execute(update(Measurement).values(value_ciphertext=good))
        await s.commit()
    assert (await fam.daily())["coverage"]["complete"] is False
    monkeypatch.setattr(svc, "ROLLUP_PAUSE", datetime.timedelta(0))
    assert (await fam.daily())["coverage"]["complete"] is True
    async with _db.SessionLocal() as s:
        assert await s.scalar(select(ClinicalDataRepairState)) is None


@pytest.mark.asyncio
async def test_days_with_a_reading_in_no_named_series_are_not_certified(fam, monkeypatch):
    await fam.log("Ketones", 1.0)
    await fam.batch(
        fam.reading("Ketones", 2.0, "2026-06-05T10:00:00Z"), keyed=False, source="device"
    )

    async def no_fold(*args, **options):
        return 0

    monkeypatch.setattr("app.security.boundary._fold_vault_batches_with_cipher", no_fold)
    assert (await fam.daily())["coverage"]["complete"] is False
    assert (await fam.state()).version != ROLLUP_PAYLOAD_VERSION
    # The seed didn't help, so the next reads neither try again nor ask for it.
    async with _db.SessionLocal() as s:
        assert (await s.scalar(select(ClinicalDataRepairState))).phase == "paused"
    assert (await fam.daily(bundle=fam.keys(seed=False)))["coverage"]["complete"] is False


@pytest.mark.asyncio
async def test_a_failed_rebuild_never_fails_the_read(fam, monkeypatch):
    await fam.log("Ketones", 1.0)
    await fam.stale()

    async def boom(*args):
        raise RuntimeError("no")

    monkeypatch.setattr(svc, "_rebuild_sealed_window", boom)
    out = await fam.daily()
    assert out["coverage"]["complete"] is False and len(out["days"]) == 1
