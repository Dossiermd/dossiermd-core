"""Rich-panel adapters: data only in egress/archive mode."""

from __future__ import annotations

import datetime
import uuid

import pytest
from pydantic import TypeAdapter

from app.schemas.hubs import HubWindow, Tile
from app.services.hubs.resolve import resolve_tiles
from tests.hub_helpers import add_reading, add_supplement, auth, ctx, hub_data, resolve_ctx

_TILES = TypeAdapter(list[Tile])
NOW = datetime.datetime.now(tz=datetime.UTC)


def ago(n: int) -> datetime.date:
    return (NOW - datetime.timedelta(days=n)).date()


@pytest.mark.asyncio
async def test_rich_kinds_resolve_in_archive_mode(client):
    token, fid, me = await ctx(client, "adp@example.com")
    h = auth(token)
    for n, v in ((5, 5.5), (4, 12.1), (3, 5.5), (2, 12.1), (1, 3.4)):
        await add_reading(
            client,
            token,
            fid,
            me,
            "blood_glucose",
            v,
            NOW - datetime.timedelta(days=n),
            unit="mmol/L",
        )
    r = await client.post(
        f"/families/{fid}/doses",
        json={
            "member_id": str(me),
            "name": "Novorapid",
            "amount": 6,
            "unit": "U",
            "kind": "insulin",
            "taken_at": (NOW - datetime.timedelta(hours=5)).isoformat(),
        },
        headers=h,
    )
    assert r.status_code == 201
    for carbs in (30, 45):
        r = await client.post(
            f"/families/{fid}/food-entries",
            json={
                "member_id": str(me),
                "logged_on": ago(1).isoformat(),
                "meal": "lunch",
                "name": "Rice",
                "quantity": 1,
                "serving_unit": "bowl",
                "nutrients": {"carbs_g": carbs},
            },
            headers=h,
        )
        assert r.status_code == 201
    r = await client.post(
        f"/families/{fid}/episodes",
        json={
            "member_id": str(me),
            "started_at": (NOW - datetime.timedelta(days=2)).isoformat(),
            "kind": "hypo",
        },
        headers=h,
    )
    assert r.status_code == 201
    await add_supplement(client, token, fid, me, "Metformin", kind="medication")
    await add_supplement(client, token, fid, me, "Pill", kind="medication", private=True)
    tiles = _TILES.validate_python(
        [
            {"id": "g", "kind": "glucose"},
            {"id": "i", "kind": "insulin"},
            {"id": "c", "kind": "carbs"},
            {"id": "e", "kind": "episodes", "kinds": ["hypo"]},
            {"id": "st", "kind": "stand_test"},
            {"id": "d", "kind": "documents"},
            {"id": "m", "kind": "medications"},
            {"id": "t", "kind": "triggers", "pack": "migraine"},
        ]
    )
    async with resolve_ctx(fid, me, mode="archive") as c:
        out = {t.tile_id: t for t in (await resolve_tiles(c, tiles, HubWindow(preset="90d"))).tiles}
    assert out["g"].glucose_summary.n == 5
    assert [band.count for band in out["g"].glucose_summary.bands] == [0, 1, 2, 2, 0]
    assert [d.amount for d in out["i"].doses] == [6]
    assert [(c.day, c.carbs_g) for c in out["c"].carb_days] == [(ago(1), 75.0)]
    assert [e.kind for e in out["e"].episodes] == ["hypo"]
    assert out["st"].orthostatic.count == 0
    assert out["d"].status == "empty" and out["d"].documents == []
    assert sorted(s.name for s in out["m"].supplements) == [
        "Metformin",
        "Pill",
    ]  # archive keeps private
    assert out["t"].trigger_analysis is not None

    async with resolve_ctx(fid, me, mode="egress") as c:
        eg = {t.tile_id: t for t in (await resolve_tiles(c, tiles, HubWindow(preset="90d"))).tiles}
    assert [s.name for s in eg["m"].supplements] == ["Metformin"]  # egress drops private


@pytest.mark.asyncio
async def test_glucose_resolves_in_app_while_other_rich_kinds_stay_client(client):
    token, fid, me = await ctx(client, "adp-app@example.com")
    out = await hub_data(
        client,
        token,
        fid,
        me,
        [
            {"id": "g", "kind": "glucose"},
            {"id": "i", "kind": "insulin"},
            {"id": "c", "kind": "carbs"},
        ],
    )
    assert out["g"]["status"] == "empty" and out["g"]["glucose_summary"] is None
    assert out["i"]["status"] == out["c"]["status"] == "client"


@pytest.mark.asyncio
async def test_assessment_and_screening_adapters_filter_private_events_before_the_cap(client):
    import uuid

    from app.models.schedule import CalendarEvent, EventType
    from app.security.envelope import FamilyCipher
    from app.services.schedule import EventContent, _encrypt_into, effective_private
    from tests.hub_helpers import add_condition

    token, fid, me = await ctx(client, "adp-screening@example.com")
    record = await add_condition(client, token, fid, me, "Private condition", private=True)
    r = await client.post(
        f"/families/{fid}/assessments",
        json={
            "member_id": str(me),
            "questionnaire_key": "mrc",
            "taken_on": ago(1).isoformat(),
            "answers": {"q1": 2},
        },
        headers=auth(token),
    )
    assert r.status_code == 201, r.text
    private_blobs = set()
    async with resolve_ctx(fid, me) as c:
        for i in range(201):
            event = CalendarEvent(
                id=uuid.uuid4(),
                family_id=fid,
                member_id=me,
                event_type=EventType.screening,
                scheduled_for=ago(i),
                record_id=record if i < 200 else None,
                title_ciphertext=b"",
            )
            title = "Private retinopathy visit" if i < 200 else "Public retinopathy visit"
            _encrypt_into(
                c.cipher,
                event,
                EventContent(title, None, None, "diabetic_eye_screening"),
                private=await effective_private(c.session, event),
            )
            if i < 200:
                private_blobs.add(event.title_ciphertext)
            c.session.add(event)
        await c.session.commit()
    decrypt = FamilyCipher.decrypt

    def guard(self, blob, **kwargs):
        assert blob not in private_blobs, "private screening visit decrypted on egress"
        return decrypt(self, blob, **kwargs)

    from unittest.mock import patch

    tiles = _TILES.validate_python(
        [
            {"id": "a", "kind": "assessment", "questionnaire_key": "mrc"},
            {"id": "s", "kind": "screening", "keys": ["diabetic_eye_screening"]},
        ]
    )
    async with resolve_ctx(fid, me, mode="archive") as c:
        archived = (await resolve_tiles(c, tiles, HubWindow(preset="90d"))).tiles
    assert archived[0].assessments[0].score == 2 and len(archived[1].events) == 200
    with patch.object(FamilyCipher, "decrypt", guard):
        async with resolve_ctx(fid, me, mode="egress") as c:
            out = (await resolve_tiles(c, tiles, HubWindow(preset="90d"))).tiles
    assert out[0].assessments[0].score == 2
    assert [e.title for e in out[1].events] == ["Diabetic eye screening (retinopathy)"]


@pytest.mark.asyncio
async def test_glucose_adapter_bands_in_the_canonical_unit(client):
    token, fid, me = await ctx(client, "adp-mgdl@example.com")
    for i, value in enumerate([60, 90, 210, 90, 210]):
        await add_reading(
            client,
            token,
            fid,
            me,
            "blood_glucose",
            value,
            NOW - datetime.timedelta(days=5 - i),
            unit="mg/dL",
        )
    async with resolve_ctx(fid, me, mode="egress") as c:
        out = (
            await resolve_tiles(
                c, _TILES.validate_python([{"id": "g", "kind": "glucose"}]), HubWindow(preset="90d")
            )
        ).tiles[0]
    assert out.status == "ok" and out.glucose_summary.unit == "mmol/L"
    assert [b.count for b in out.glucose_summary.bands] == [0, 1, 2, 2, 0]
    async with resolve_ctx(fid, me, mode="egress") as c:
        wide = (
            await resolve_tiles(
                c, _TILES.validate_python([{"id": "g", "kind": "glucose"}]), HubWindow(preset="1y")
            )
        ).tiles[0]
    assert (wide.status, wide.reason) == ("unavailable", "window_too_long")
    assert wide.glucose_summary is None  # Never silently clamp a requested year.


@pytest.mark.asyncio
async def test_trigger_adapter_drops_private_cycle_inputs_before_decryption(client, monkeypatch):
    import json
    import uuid

    from app.models.cycle import CycleLog
    from app.security.envelope import FamilyCipher

    token, fid, me = await ctx(client, "adp-cycle@example.com")
    async with resolve_ctx(fid, me) as c:
        row = CycleLog(
            id=uuid.uuid4(),
            family_id=fid,
            member_id=me,
            logged_on=ago(2),
            exclude_from_processing=True,
            payload_ciphertext=b"",
        )
        row.payload_ciphertext = c.cipher.encrypt_str(
            json.dumps({"flow": "heavy"}), context=row.aad_context("payload_ciphertext")
        )
        c.session.add(row)
        await c.session.commit()
        private = row.payload_ciphertext
    tile = _TILES.validate_python([{"id": "t", "kind": "triggers", "pack": "migraine"}])
    async with resolve_ctx(fid, me, mode="archive") as c:
        archived = (await resolve_tiles(c, tile, HubWindow(preset="90d"))).tiles[0]
    assert archived.status == "ok"
    decrypt = FamilyCipher.decrypt

    def guard(self, blob, **kwargs):
        assert blob != private, "private cycle input decrypted on egress"
        return decrypt(self, blob, **kwargs)

    monkeypatch.setattr(FamilyCipher, "decrypt", guard)
    async with resolve_ctx(fid, me, mode="egress") as c:
        out = (await resolve_tiles(c, tile, HubWindow(preset="90d"))).tiles[0]
    assert out.status == "ok" and out.trigger_analysis is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["glucose", "triggers"])
async def test_analytics_adapters_charge_the_budget_before_decrypting(client, monkeypatch, kind):
    from app.security.envelope import FamilyCipher

    token, fid, me = await ctx(client, f"adp-budget-{kind}@example.com")
    await add_reading(
        client,
        token,
        fid,
        me,
        "blood_glucose" if kind == "glucose" else "heart_rate",
        6 if kind == "glucose" else 80,
        NOW - datetime.timedelta(days=1),
    )
    tile = {"id": "data", "kind": kind}
    if kind == "triggers":
        tile["pack"] = "migraine"
        r = await client.post(
            f"/families/{fid}/episodes",
            json={
                "member_id": str(me),
                "kind": "migraine",
                "started_at": (NOW - datetime.timedelta(days=1)).isoformat(),
            },
            headers=auth(token),
        )
        assert r.status_code == 201, r.text
    async with resolve_ctx(fid, me, mode="egress", budget=0) as c:

        def guard(*args, **kwargs):
            raise AssertionError("decrypt exceeded the request budget")

        monkeypatch.setattr(FamilyCipher, "decrypt", guard)
        out = (
            await resolve_tiles(c, _TILES.validate_python([tile]), HubWindow(preset="90d"))
        ).tiles[0]
    assert (out.status, out.reason) == ("unavailable", "too_much_data")


@pytest.mark.asyncio
async def test_document_adapter_scopes_and_filters_metadata_and_links(client):
    import uuid

    from app.models.document import Document, DocumentType, RecordDocumentLink
    from tests.hub_helpers import add_condition

    token, fid, me = await ctx(client, "adp-docs@example.com")
    record = await add_condition(client, token, fid, me, "Diabetes")
    private_record = await add_condition(client, token, fid, me, "Private condition", private=True)
    async with resolve_ctx(fid, me) as c:
        # name, own flag, linked records: a file linked to a private record is private too,
        # as in the physician report.
        for name, private, links in [
            ("public.pdf", False, [record]),
            ("private.pdf", True, [record]),
            ("inherits.pdf", False, [record, private_record]),
        ]:
            d = Document(
                id=uuid.uuid4(),
                family_id=fid,
                member_id=me,
                filename=name,
                content_type="application/pdf",
                size_bytes=1,
                document_type=DocumentType.other,
                content_ciphertext=b"opaque",
                exclude_from_processing=private,
            )
            c.session.add(d)
            await c.session.flush()
            for rid in links:
                c.session.add(RecordDocumentLink(family_id=fid, record_id=rid, document_id=d.id))
        await c.session.commit()
    tiles = _TILES.validate_python([{"id": "d", "kind": "documents"}])
    for mode, names in [
        ("archive", ["inherits.pdf", "private.pdf", "public.pdf"]),
        ("egress", ["public.pdf"]),
    ]:
        async with resolve_ctx(fid, me, mode=mode) as c:
            c.record_id = record
            out = (await resolve_tiles(c, tiles, HubWindow(preset="90d"))).tiles[0]
        assert out.status == "ok" and sorted(d.filename for d in out.documents) == names
        if mode == "egress":
            assert out.documents[0].linked_record_ids == [record]
    async with resolve_ctx(fid, me, mode="egress") as c:
        c.record_id = private_record
        out = (await resolve_tiles(c, tiles, HubWindow(preset="90d"))).tiles[0]
    assert (out.status, out.reason) == ("forbidden", "private_item")


@pytest.mark.asyncio
async def test_document_adapter_leaves_malware_blocked_files_out_of_egress(client):
    # A blocked file is a tombstone, not a document: a share omits it as the report does.
    import uuid

    from app.models.document import Document, DocumentType, RecordDocumentLink, ScanStatus
    from tests.hub_helpers import add_condition

    token, fid, me = await ctx(client, "adp-docs-blocked@example.com")
    record = await add_condition(client, token, fid, me, "Diabetes")
    async with resolve_ctx(fid, me) as c:
        for name, scan in [
            ("blocked.pdf", ScanStatus.blocked),
            ("pending.pdf", ScanStatus.pending),
            ("clean.pdf", ScanStatus.clean),
        ]:
            d = Document(
                id=uuid.uuid4(),
                family_id=fid,
                member_id=me,
                filename=name,
                content_type="application/pdf",
                size_bytes=1,
                document_type=DocumentType.other,
                content_ciphertext=b"opaque",
                scan_status=scan,
            )
            c.session.add(d)
            await c.session.flush()
            c.session.add(RecordDocumentLink(family_id=fid, record_id=record, document_id=d.id))
        await c.session.commit()
    tiles = _TILES.validate_python([{"id": "d", "kind": "documents"}])
    async with resolve_ctx(fid, me, mode="egress") as c:
        c.record_id = record
        out = (await resolve_tiles(c, tiles, HubWindow(preset="90d"))).tiles[0]
    assert sorted(d.filename for d in out.documents) == ["clean.pdf", "pending.pdf"]


async def assert_adapter_sql_failure_is_isolated(client, monkeypatch):
    import uuid

    from sqlalchemy import func, select, text

    import app.services.hubs.resolve as resolve_mod
    from app.models.audit import AuditAction, AuditLog

    token, fid, me = await ctx(client, f"adp-sql-{uuid.uuid4().hex}@example.com")

    async def fail(c, tile, win):
        await c.session.execute(text("SELECT absent_hub_adapter_column FROM doses"))

    monkeypatch.setitem(resolve_mod.ADAPTERS, "insulin", fail)
    async with resolve_ctx(fid, me, mode="egress") as c:
        before = int(
            (
                await c.session.execute(
                    select(func.count())
                    .select_from(AuditLog)
                    .where(AuditLog.family_id == fid, AuditLog.action == AuditAction.key_unwrap)
                )
            ).scalar_one()
        )
        out = await resolve_tiles(
            c,
            _TILES.validate_python(
                [
                    {"id": "i", "kind": "insulin"},
                    {"id": "n", "kind": "note", "text": "Still readable"},
                ]
            ),
            HubWindow(preset="90d"),
        )
        assert (out.tiles[0].status, out.tiles[0].reason) == ("unavailable", "internal_error")
        assert out.tiles[1].status == "ok"
        after = int(
            (
                await c.session.execute(
                    select(func.count())
                    .select_from(AuditLog)
                    .where(AuditLog.family_id == fid, AuditLog.action == AuditAction.key_unwrap)
                )
            ).scalar_one()
        )
        assert after == before


@pytest.mark.asyncio
async def test_adapter_sql_failure_preserves_later_tiles_and_audit(client, monkeypatch):
    await assert_adapter_sql_failure_is_isolated(client, monkeypatch)


@pytest.mark.pg
@pytest.mark.asyncio
async def test_postgres_adapter_sql_failure_preserves_later_tiles_and_audit(pg_client, monkeypatch):
    await assert_adapter_sql_failure_is_isolated(pg_client, monkeypatch)


@pytest.mark.asyncio
@pytest.mark.parametrize("unit", ["mg / dl", "arbitrary"])
async def test_glucose_adapter_does_not_guess_bands_for_noncanonical_spellings(client, unit):
    token, fid, me = await ctx(
        client, f"glucose-unit-{unit.replace(' ', '').replace('/', '')}@example.com"
    )
    if unit == "arbitrary":
        # The unit registry now refuses this spelling on write, so seed it the way a row
        # stored before the registry would look: a valid write, then the legacy Tier-0 unit.
        reading = await add_reading(
            client,
            token,
            fid,
            me,
            "blood_glucose",
            90,
            NOW - datetime.timedelta(days=1),
            unit="mg/dL",
        )
        from sqlalchemy import update

        from app import db
        from app.models.measurement import Measurement

        async with db.SessionLocal() as s:
            await s.execute(
                update(Measurement)
                .where(Measurement.id == uuid.UUID(reading["id"]))
                .values(unit="arbitrary")
            )
            await s.commit()
    else:
        # Five readings: the complete-data summary needs them for band shares.
        for days in range(1, 6):
            await add_reading(
                client,
                token,
                fid,
                me,
                "blood_glucose",
                90,
                NOW - datetime.timedelta(days=days),
                unit=unit,
            )
    async with resolve_ctx(fid, me, mode="egress") as c:
        out = (
            await resolve_tiles(
                c, _TILES.validate_python([{"id": "g", "kind": "glucose"}]), HubWindow(preset="14d")
            )
        ).tiles[0]
    if unit == "arbitrary":
        assert out.status == "unavailable" and out.detail.excluded == 1
        assert out.glucose_summary.n == 0
        assert out.glucose_summary.n_total == out.glucose_summary.excluded_unconvertible == 1
        assert out.glucose_summary.bands == [] and out.glucose_summary.percentages is None
    else:
        assert out.status == "ok"
        assert [band.count for band in out.glucose_summary.bands] == [0, 0, 5, 0, 0]


@pytest.mark.asyncio
async def test_screening_adapter_leaves_out_an_event_whose_file_is_private_by_link(client):
    """An event linked to a file that is itself linked to a private record is private on egress,
    as in the physician report, although neither the event nor the file carries the flag."""
    from app.models.document import Document, DocumentType, RecordDocumentLink
    from app.models.schedule import CalendarEvent, EventType
    from app.services.schedule import EventContent, _encrypt_into, effective_private
    from tests.hub_helpers import add_condition

    token, fid, me = await ctx(client, "adp-screening-link@example.com")
    private_record = await add_condition(client, token, fid, me, "Private condition", private=True)
    async with resolve_ctx(fid, me) as c:
        doc = Document(
            id=uuid.uuid4(),
            family_id=fid,
            member_id=me,
            filename="letter.pdf",
            content_type="application/pdf",
            size_bytes=1,
            document_type=DocumentType.other,
            content_ciphertext=b"opaque",
        )
        c.session.add(doc)
        await c.session.flush()
        c.session.add(
            RecordDocumentLink(family_id=fid, record_id=private_record, document_id=doc.id)
        )
        for days, linked in ((1, True), (2, False)):
            event = CalendarEvent(
                id=uuid.uuid4(),
                family_id=fid,
                member_id=me,
                event_type=EventType.screening,
                scheduled_for=ago(days),
                document_id=doc.id if linked else None,
                title_ciphertext=b"",
            )
            title = "Retinopathy visit"
            _encrypt_into(
                c.cipher,
                event,
                EventContent(title, None, None, "diabetic_eye_screening"),
                private=await effective_private(c.session, event),
            )
            c.session.add(event)
        await c.session.commit()
    tiles = _TILES.validate_python(
        [{"id": "s", "kind": "screening", "keys": ["diabetic_eye_screening"]}]
    )
    for mode, count in (("archive", 2), ("egress", 1)):
        async with resolve_ctx(fid, me, mode=mode) as c:
            out = (await resolve_tiles(c, tiles, HubWindow(preset="90d"))).tiles[0]
        assert len(out.events) == count, mode
