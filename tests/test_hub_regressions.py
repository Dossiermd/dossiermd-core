"""Boundary and budget regressions for hubs."""

import datetime
import types

import pytest

from app.schemas.hubs import SeriesRef
from app.services.hubs.glance import compute_stat
from app.services.hubs.windows import Win
from tests.hub_helpers import add_reading, ctx, hub_data, resolve_ctx, stat_tile

NOW = datetime.datetime.now(datetime.UTC)


@pytest.mark.asyncio
async def test_wide_stat_excludes_readings_before_precise_window(client):
    token, fid, me = await ctx(client, "stat-edge@example.com")
    start = (NOW - datetime.timedelta(days=30)).replace(hour=12, minute=0, second=0, microsecond=0)
    await add_reading(client, token, fid, me, "heart_rate", 60, start - datetime.timedelta(hours=1))
    await add_reading(client, token, fid, me, "heart_rate", 90, start + datetime.timedelta(hours=1))
    async with resolve_ctx(fid, me) as c:
        result = await compute_stat(
            c, SeriesRef(domain="measurement", key="heart_rate"), "mean", Win(start, NOW)
        )
    assert (result.value, result.n) == (90.0, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("latest_first", [False, True])
async def test_chart_and_stats_share_one_decrypt_budget_charge(client, monkeypatch, latest_first):
    import app.services.hubs.resolve as resolve

    token, fid, me = await ctx(client, "stat-memo@example.com")
    for d, value in [(1, 80), (2, 82)]:
        await add_reading(client, token, fid, me, "weight", value, NOW - datetime.timedelta(days=d))
    monkeypatch.setattr(
        resolve, "get_settings", lambda: types.SimpleNamespace(hub_decrypt_budget=4)
    )
    tiles = [
        {"id": "chart", "kind": "chart", "ref": {"domain": "measurement", "key": "weight"}},
        stat_tile("mean", "weight", "mean"),
        stat_tile("max", "weight", "max"),
    ]
    if latest_first:
        tiles.insert(0, stat_tile("latest", "weight"))
    from app.security.envelope import FamilyCipher

    decrypt = FamilyCipher.decrypt
    calls = 0

    def count_decrypt(self, blob, **kwargs):
        nonlocal calls
        # The person's own name is sealed too, and the budget doesn't count it.
        calls += not kwargs["context"].startswith(b"member:")
        return decrypt(self, blob, **kwargs)

    monkeypatch.setattr(FamilyCipher, "decrypt", count_decrypt)
    result = await hub_data(client, token, fid, me, tiles, window={"preset": "14d"})
    assert all(r["status"] == "ok" for r in result.values())
    # Two readings = 2 decrypts per read; the chart reads the series once and ALL stat tiles
    # share ONE summary read (a per-tile read would make this 6 and exhaust the budget of 4:
    # two reads of two rows).
    assert calls == 4


@pytest.mark.asyncio
async def test_cumulative_latest_reports_daily_total_and_day_count(client):
    token, fid, me = await ctx(client, "stat-tally-latest@example.com")
    base = (NOW - datetime.timedelta(days=2)).replace(hour=10, minute=0, second=0, microsecond=0)
    for hours, value in [(0, 3000), (1, 2000), (24, 7000)]:
        await add_reading(
            client, token, fid, me, "steps", value, base + datetime.timedelta(hours=hours)
        )
    result = (
        await hub_data(client, token, fid, me, [stat_tile("s", "steps")], window={"preset": "7d"})
    )["s"]
    assert (result["stat"]["value"], result["stat"]["n"]) == (7000, 2)


@pytest.mark.asyncio
async def test_wide_cumulative_stats_count_local_days(client):
    token, fid, me = await ctx(client, "stat-local-days@example.com")
    base = (NOW - datetime.timedelta(days=3)).replace(hour=14, minute=30, second=0, microsecond=0)
    for hours, value in [(0, 3000), (1, 9000)]:
        await add_reading(
            client, token, fid, me, "steps", value, base + datetime.timedelta(hours=hours)
        )
    async with resolve_ctx(fid, me, tz="Asia/Tokyo") as c:
        result = await compute_stat(
            c,
            SeriesRef(domain="measurement", key="steps"),
            "mean",
            Win(NOW - datetime.timedelta(days=30), NOW),
        )
    assert (result.value, result.n) == (6000, 2)


@pytest.mark.asyncio
async def test_named_template_survives_hide_and_unhide(client):
    from tests.hub_helpers import add_condition, auth, enable_flag

    token, fid, me = await ctx(client, "hub-named-template@example.com")
    await enable_flag("hub_builder")
    record = await add_condition(client, token, fid, me, "Asthma")
    r = await client.post(
        f"/families/{fid}/members/{me}/hubs",
        json={
            "mode": "template",
            "template_key": "asthma",
            "record_id": str(record),
            "title": "My breathing",
        },
        headers=auth(token),
    )
    assert r.status_code == 201
    hub = r.json()
    url = f"/families/{fid}/hubs/{hub['id']}"
    assert (await client.post(url + "/hide", headers=auth(token))).status_code == 200
    shown = await client.post(url + "/unhide", headers=auth(token))
    assert (shown.json()["id"], shown.json()["title"]) == (hub["id"], "My breathing")


@pytest.mark.asyncio
async def test_virtual_bookmarks_still_resolve_custom_hub_after_condition_ends(client):
    from tests.hub_helpers import add_condition, auth, enable_flag

    token, fid, me = await ctx(client, "hub-ended-bookmark@example.com")
    await enable_flag("hub_builder")
    record = await add_condition(client, token, fid, me, "Asthma")
    r = await client.put(
        f"/families/{fid}/hubs/r:{record}:0",
        json={
            "version": 0,
            "title": "Breathing",
            "tiles": [],
            "default_window": {"preset": "30d"},
        },
        headers=auth(token),
    )
    hub = r.json()
    r = await client.patch(
        f"/families/{fid}/records/{record}",
        json={"ended_on": NOW.date().isoformat()},
        headers=auth(token),
    )
    assert r.status_code == 200
    for old_id in (str(record), f"r:{record}:0"):
        result = await client.get(f"/families/{fid}/hubs/{old_id}", headers=auth(token))
        assert result.status_code == 200, result.text
        assert result.json()["id"] == hub["id"]


async def _seed_chunk(fid, me):
    import json
    import uuid

    import app.db as db
    from app.models.measurement import Measurement, MeasurementChunk, MetricType, ObservationSource
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal
    from app.services.measurement_codec import ChunkSample, pack_samples

    base = (NOW - datetime.timedelta(days=20)).replace(hour=0, minute=0, second=0, microsecond=0)
    samples = [ChunkSample(base + datetime.timedelta(hours=i), 60.0 + i, None) for i in range(10)]
    async with db.SessionLocal() as session:
        async with open_family_cipher(
            session, fid, Principal.worker("test"), reason="seed"
        ) as cipher:
            chunk = MeasurementChunk(
                id=uuid.uuid4(),
                family_id=fid,
                member_id=me,
                metric_type=MetricType.heart_rate,
                day=base.date(),
                start_at=samples[0].measured_at,
                end_at=samples[-1].measured_at,
                count=10,
                source=ObservationSource.device,
                unit="bpm",
            )
            chunk.payload_ciphertext = cipher.encrypt(
                pack_samples(samples), context=chunk.aad_context("payload_ciphertext")
            )
            # A row/chunk overlap is possible during compaction; canonical reader deduplicates it.
            row = Measurement(
                id=uuid.uuid4(),
                family_id=fid,
                member_id=me,
                metric_type=MetricType.heart_rate,
                measured_at=samples[-1].measured_at,
                source=ObservationSource.device,
                unit="bpm",
            )
            row.value_ciphertext = cipher.encrypt_str(
                json.dumps({"value": 69.0}), context=row.aad_context("value_ciphertext")
            )
            session.add_all([chunk, row])
            await session.commit()
    return Win(base + datetime.timedelta(hours=8, minutes=30), base + datetime.timedelta(hours=10))


@pytest.mark.asyncio
async def test_chunk_latest_count_is_clipped_and_deduplicated(client):
    _, fid, me = await ctx(client, "stat-chunk-count@example.com")
    window = await _seed_chunk(fid, me)
    async with resolve_ctx(fid, me) as c:
        result = await compute_stat(
            c, SeriesRef(domain="measurement", key="heart_rate"), "latest", window
        )
    assert (result.value, result.n) == (69.0, 1)


@pytest.mark.asyncio
async def test_chunk_latest_charges_full_exploded_chunk_before_decrypt(client):
    from app.services.hubs.context import TileError

    _, fid, me = await ctx(client, "stat-chunk-budget@example.com")
    window = await _seed_chunk(fid, me)
    async with resolve_ctx(fid, me, budget=2) as c:
        with pytest.raises(TileError) as failure:
            await compute_stat(
                c, SeriesRef(domain="measurement", key="heart_rate"), "latest", window
            )
    assert failure.value.reason == "too_much_data"


@pytest.mark.asyncio
@pytest.mark.parametrize("address", ["virtual", "uuid", "legacy"])
async def test_egress_refuses_private_parent_before_decrypting_record(client, monkeypatch, address):
    import app.db as db
    from app.models.record import MedicalRecord
    from app.security.envelope import FamilyCipher
    from tests.hub_helpers import add_condition, auth

    token, fid, me = await ctx(client, "hub-private-parent@example.com")
    record_id = await add_condition(client, token, fid, me, "Asthma")
    await client.patch(
        f"/families/{fid}/records/{record_id}",
        json={"exclude_from_processing": True},
        headers=auth(token),
    )
    from tests.hub_helpers import enable_flag

    await enable_flag("hub_builder")
    created = await client.post(
        f"/families/{fid}/members/{me}/hubs",
        json={
            "mode": "blank",
            "title": "Care",
            "record_id": str(record_id),
        },
        headers=auth(token),
    )
    assert created.status_code == 201
    hub_id = (
        created.json()["id"]
        if address == "uuid"
        else str(record_id)
        if address == "legacy"
        else f"r:{record_id}:0"
    )
    async with db.SessionLocal() as session:
        record = await session.get(MedicalRecord, record_id)
        forbidden = record.title_ciphertext
    decrypt = FamilyCipher.decrypt_str

    def guard(self, ciphertext, **kwargs):
        assert ciphertext != forbidden, "private parent was decrypted on egress"
        return decrypt(self, ciphertext, **kwargs)

    monkeypatch.setattr(FamilyCipher, "decrypt_str", guard)
    result = await client.post(
        f"/families/{fid}/members/{me}/hub-data",
        json={
            "hub_id": hub_id,
            "egress": True,
        },
        headers=auth(token),
    )
    assert result.status_code == 409, result.text
    assert result.json()["detail"]["code"] == "private_source"


def test_custom_window_is_bounded_like_all_time():
    from zoneinfo import ZoneInfo

    from app.schemas.hubs import HubWindow
    from app.services.hubs.windows import resolve_window

    window = resolve_window(HubWindow(start="1900-01-01", end=NOW.date()), ZoneInfo("UTC"), NOW)
    assert window.span_days <= 3660


@pytest.mark.parametrize("start,end", [("0001-01-01", "0001-01-02"), ("9999-12-30", "9999-12-31")])
def test_custom_utc_window_supports_datetime_boundaries(start, end):
    from zoneinfo import ZoneInfo

    from app.schemas.hubs import HubWindow
    from app.services.hubs.windows import resolve_window

    window = resolve_window(HubWindow(start=start, end=end), ZoneInfo("UTC"), NOW)
    assert 0 < window.span_days <= 2


def test_unrepresentable_custom_window_timezone_is_422():
    from zoneinfo import ZoneInfo

    from fastapi import HTTPException

    from app.schemas.hubs import HubWindow
    from app.services.hubs.windows import resolve_window

    with pytest.raises(HTTPException) as error:
        resolve_window(
            HubWindow(start="9999-12-30", end="9999-12-31"), ZoneInfo("America/Los_Angeles"), NOW
        )
    assert error.value.status_code == 422


@pytest.mark.asyncio
async def test_chart_private_regimen_is_self_only_even_for_a_unit_owner(client, monkeypatch):
    import app.db as db
    from app.models.family import Role
    from app.models.supplement import Supplement
    from app.security.envelope import FamilyCipher
    from tests.hub_helpers import add_login, add_supplement

    token, fid, me = await ctx(client, "private-regimen@example.com")
    private_id = await add_supplement(client, token, fid, me, "Private medicine", private=True)
    await add_reading(client, token, fid, me, "weight", 80, NOW - datetime.timedelta(days=1))
    tile = {
        "id": "chart",
        "kind": "chart",
        "ref": {"domain": "measurement", "key": "weight"},
        "regimen": True,
    }
    own = (await hub_data(client, token, fid, me, [tile]))["chart"]
    assert any(supplement["id"] == str(private_id) for supplement in own["supplements"])
    other_owner = await add_login(client, fid, "other-regimen-owner@example.com", Role.owner)
    async with db.SessionLocal() as session:
        private = await session.get(Supplement, private_id)
        forbidden = private.payload_ciphertext
    decrypt = FamilyCipher.decrypt

    def guard(self, blob, **kwargs):
        assert blob != forbidden, "non-self private regimen was decrypted"
        return decrypt(self, blob, **kwargs)

    monkeypatch.setattr(FamilyCipher, "decrypt", guard)
    other = (await hub_data(client, other_owner, fid, me, [tile]))["chart"]
    assert other["status"] == "ok"
    assert other["supplements"] == []
    assert other["intakes"] == []


@pytest.mark.asyncio
async def test_chart_private_regimen_is_kept_in_archive_and_dropped_on_egress(client):
    from pydantic import TypeAdapter

    from app.schemas.hubs import Tile
    from app.services.hubs.glance import resolve_chart
    from tests.hub_helpers import add_supplement

    token, fid, me = await ctx(client, "archive-regimen@example.com")
    private_id = await add_supplement(client, token, fid, me, "Private medicine", private=True)
    tile = TypeAdapter(Tile).validate_python(
        {
            "id": "chart",
            "kind": "chart",
            "ref": {"domain": "measurement", "key": "weight"},
            "regimen": True,
        }
    )
    for mode, expected in [("archive", [private_id]), ("egress", [])]:
        async with resolve_ctx(fid, me, mode=mode) as c:
            result = await resolve_chart(c, tile, Win(NOW - datetime.timedelta(days=7), NOW))
        assert [s.id for s in result.supplements] == expected


@pytest.mark.asyncio
async def test_private_appointments_do_not_consume_the_public_event_cap(client, monkeypatch):
    import uuid

    import app.db as db
    from app.models.schedule import CalendarEvent, EventType
    from app.security.boundary import open_family_cipher
    from app.security.envelope import FamilyCipher
    from app.security.principal import Principal
    from tests.hub_helpers import add_condition, auth

    token, fid, me = await ctx(client, "public-appointments@example.com")
    private_record = await add_condition(client, token, fid, me, "Private condition", private=True)
    forbidden = set()
    public_id = uuid.uuid4()
    async with db.SessionLocal() as session:
        async with open_family_cipher(
            session, fid, Principal.worker("test"), reason="seed events"
        ) as cipher:
            for day in range(21):
                row = CalendarEvent(
                    id=public_id if day == 20 else uuid.uuid4(),
                    family_id=fid,
                    member_id=me,
                    record_id=private_record if day < 20 else None,
                    event_type=EventType.appointment,
                    scheduled_for=NOW.date() + datetime.timedelta(days=day + 1),
                    title_ciphertext=b"",
                )
                row.title_ciphertext = cipher.encrypt_str(
                    "Private visit" if day < 20 else "Public visit",
                    context=row.aad_context("title_ciphertext"),
                )
                if day < 20:
                    forbidden.add(row.title_ciphertext)
                session.add(row)
            await session.commit()
    decrypt = FamilyCipher.decrypt

    def guard(self, blob, **kwargs):
        assert blob not in forbidden, "private appointment was decrypted on egress"
        return decrypt(self, blob, **kwargs)

    monkeypatch.setattr(FamilyCipher, "decrypt", guard)
    response = await client.post(
        f"/families/{fid}/members/{me}/hub-data",
        json={"tiles": [{"id": "a", "kind": "appointments"}], "egress": True},
        headers=auth(token),
    )
    assert response.status_code == 200, response.text
    assert [e["id"] for e in response.json()["tiles"][0]["events"]] == [str(public_id)]


@pytest.mark.asyncio
async def test_pending_person_hub_reads_writes_and_resolution_are_404_before_decrypt(
    client, monkeypatch
):
    import app.db as db
    from app.models.family import FamilyMember
    from app.security.envelope import FamilyCipher
    from tests.hub_helpers import add_condition, auth, enable_flag

    token, fid, me = await ctx(client, "pending-hub-person@example.com")
    await enable_flag("hub_builder")
    record = await add_condition(client, token, fid, me, "Asthma")
    created = await client.post(
        f"/families/{fid}/members/{me}/hubs",
        json={"mode": "template", "template_key": "asthma", "record_id": str(record)},
        headers=auth(token),
    )
    assert created.status_code == 201, created.text
    hub_id = created.json()["id"]
    async with db.SessionLocal() as session:
        person = await session.get(FamilyMember, me)
        person.erasure_requested_at = NOW
        await session.commit()

    def forbidden_decrypt(*args, **kwargs):
        raise AssertionError("pending person's hub was decrypted")

    monkeypatch.setattr(FamilyCipher, "decrypt", forbidden_decrypt)
    base = f"/families/{fid}"
    requests = [
        ("GET", f"{base}/members/{me}/hubs", None),
        ("GET", f"{base}/members/{me}/hub-series", None),
        ("POST", f"{base}/members/{me}/hubs", {"mode": "blank", "title": "New"}),
        ("POST", f"{base}/members/{me}/hub-data", {"tiles": [stat_tile("s", "weight")]}),
        ("POST", f"{base}/members/{me}/hub-data", {"hub_id": hub_id}),
    ]
    for address in (hub_id, f"r:{record}:0", str(record)):
        url = f"{base}/hubs/{address}"
        requests.extend(
            [
                ("GET", url, None),
                (
                    "PUT",
                    url,
                    {
                        "version": 1,
                        "title": "Changed",
                        "default_window": {"preset": "30d"},
                        "tiles": [],
                    },
                ),
                ("DELETE", url, None),
                ("POST", url + "/hide", None),
                ("POST", url + "/unhide", None),
            ]
        )
    for method, url, body in requests:
        response = await client.request(method, url, json=body, headers=auth(token))
        assert response.status_code == 404, f"{method} {url}: {response.text}"

    from zoneinfo import ZoneInfo

    from fastapi import HTTPException

    from app.security.principal import Principal
    from app.services.hubs.resolve import resolve_request

    async with db.SessionLocal() as session:
        with pytest.raises(HTTPException) as error:
            await resolve_request(
                session,
                family_id=fid,
                member_id=me,
                principal=Principal.worker("test"),
                reader_user_id=None,
                hub_id=None,
                tiles=[],
                window=None,
                tz=ZoneInfo("UTC"),
                mode="egress",
            )
    assert error.value.status_code == 404
