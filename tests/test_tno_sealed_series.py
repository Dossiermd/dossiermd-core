"""Custom series names and the chart cache of a family whose names are stored sealed.

Typed names fold onto the stored spelling as on every other family, two series that differ only in
case stay apart, and a chart read with the family's keys rebuilds a stale cache."""

from __future__ import annotations

import datetime
import time
from collections import Counter

import pytest
import pytest_asyncio
from sqlalchemy import select, update

import app.db as _db
from app.export.portable import build_portable_archive, import_portable_archive
from app.models.clinical_data_repair import ClinicalDataRepairState
from app.models.family import Role
from app.models.measurement import (
    Measurement,
    MeasurementChunk,
    MeasurementDailyRollup,
    MeasurementRollupState,
    MetricType,
)
from app.models.schedule import CalendarEvent
from app.security.grant_context import EPOCH_STORE, with_vault_bundle
from app.security.principal import Principal
from app.security.tokens import create_token
from app.security.vault_grant import VaultKeyBundle, seal_vault_grant
from app.services import measurement as svc
from app.services.hubs.series import count_raw, read_buckets
from app.services.measurement import ROLLUP_PAYLOAD_VERSION, mark_rollups_stale
from app.services.measurement_compaction import compact_family
from app.tasks import InlineDispatcher
from tests.hub_helpers import resolve_ctx
from tests.test_tno_grants_and_lazy_batches import _seed_tno_family
from tests.test_tno_one_way_measurements import MARKER
from tests.test_tno_read_fold_roles import _add_login

AT = "2026-06-01T10:00:00Z"


class Fam:
    def __init__(self, client, seeded):
        self.client = client
        self.uid, self.fid, self.mid, tv, self.dk, _, self.vault, _ = seeded
        self.token = create_token(str(self.uid), "access", token_version=tv)

    @property
    def bundle(self) -> VaultKeyBundle:
        return VaultKeyBundle(
            family_id=self.fid,
            key_epoch=1,
            dk_standard=bytearray(self.dk),
            priv_vault_seed=bytearray(self.vault.seed),
        )

    async def send(self, method: str, path: str, *, token=None, keyed=True, **kw):
        token = token or self.token
        path = f"/families/{self.fid}/{path}"
        headers = {"Authorization": f"Bearer {token}"}
        if keyed:
            headers["X-Vault-Grant"] = seal_vault_grant(
                epoch=EPOCH_STORE.current_epoch(),
                bundle=self.bundle,
                bearer_token=token,
                method=method,
                path=path,
                timestamp=int(time.time()),
            )
        else:
            headers |= MARKER
        r = await self.client.request(method, path, headers=headers, **kw)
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

    async def log(self, name, value=1.0, at=AT, **extra):
        return await self.send("POST", "measurements", json=self.reading(name, value, at, **extra))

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
    return Fam(client, await _seed_tno_family(email="sealed-series@example.com"))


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
            await compact_family(s, fam.fid, mode="on", now=settled)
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


@pytest.mark.asyncio
async def test_a_name_that_cannot_be_read_is_never_folded_onto(fam):
    await fam.log("Ketones", 1.0)
    async with _db.SessionLocal() as s:
        await s.execute(update(Measurement).values(value_ciphertext=b"damaged"))
        await s.commit()
    assert (await fam.log("ketones", 2.0, "2026-06-02T10:00:00Z"))["custom_metric"] == "ketones"


@pytest.mark.asyncio
async def test_a_reminder_and_its_readings_share_one_spelling(fam):
    today = datetime.datetime.now(tz=datetime.UTC).date()

    async def remind(name):
        return await fam.send(
            "POST",
            "events",
            json={
                "member_id": str(fam.mid),
                "event_type": "measurement",
                "title": "Measure",
                "scheduled_for": today.isoformat(),
                "metric_type": "other",
                "custom_metric": name,
            },
        )

    # The reminder first: the reading takes its spelling.
    assert (await remind("Ketones"))["custom_metric"] == "Ketones"
    assert (await fam.log("ketones", 1.0))["custom_metric"] == "Ketones"
    # The reading first: the reminder takes the reading's, on create and on edit.
    await fam.log("Water", 1.0)
    event = await remind("water")
    assert event["custom_metric"] == "Water"
    out = await fam.send("PATCH", f"events/{event['id']}", json={"custom_metric": "KETONES"})
    assert out["custom_metric"] == "Ketones"
    # Its own old spelling doesn't hold an edit back.
    event = await remind("mood")
    out = await fam.send("PATCH", f"events/{event['id']}", json={"custom_metric": "Mood"})
    assert out["custom_metric"] == "Mood"


@pytest.mark.asyncio
async def test_a_reminder_name_reaches_only_a_save_that_folds_a_typed_name(fam):
    """The voice parser is given the series names of readings, never of (private) reminders."""
    await fam.log("Ketones", 1.0)
    await fam.send(
        "POST",
        "events",
        json={
            "member_id": str(fam.mid),
            "event_type": "measurement",
            "title": "Measure",
            "scheduled_for": "2026-06-01",
            "metric_type": "other",
            "custom_metric": "Secret",
        },
    )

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
    today = datetime.datetime.now(tz=datetime.UTC).date()
    await fam.send(
        "POST",
        "events",
        json={
            "member_id": str(fam.mid),
            "event_type": "measurement",
            "title": "Measure",
            "scheduled_for": today.isoformat(),
            "metric_type": "other",
            "custom_metric": "ketones",
        },
    )
    await fam.batch(fam.reading("Ketones", 1.0), source="device")
    principal = Principal.user(str(fam.uid))
    async with _db.SessionLocal() as s:
        with with_vault_bundle(fam.bundle):
            spool, _name = await build_portable_archive(s, fam.fid, principal)
    with spool:
        archive = spool.read()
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
async def test_only_a_login_that_may_write_rebuilds(fam):
    await fam.log("Ketones", 1.0)
    await fam.stale()
    vid, vtv = await _add_login(fam.fid, "sealed-series-viewer@example.com", Role.viewer)
    viewer = create_token(str(vid), "access", token_version=vtv)
    assert (await fam.daily(token=viewer))["coverage"]["complete"] is False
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

    async def no_fold(*args):
        return 0

    monkeypatch.setattr("app.security.boundary._fold_vault_batches_with_cipher", no_fold)
    assert (await fam.daily())["coverage"]["complete"] is False
    assert (await fam.state()).version != ROLLUP_PAYLOAD_VERSION


@pytest.mark.asyncio
async def test_a_failed_rebuild_never_fails_the_read(fam, monkeypatch):
    await fam.log("Ketones", 1.0)
    await fam.stale()

    async def boom(*args):
        raise RuntimeError("no")

    monkeypatch.setattr(svc, "_rebuild_sealed_window", boom)
    out = await fam.daily()
    assert out["coverage"]["complete"] is False and len(out["days"]) == 1
