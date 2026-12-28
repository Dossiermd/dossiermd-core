"""Source-record privacy and analysis parity regressions from the hub review."""

from __future__ import annotations

import datetime
import json
import re
import uuid
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from pydantic import TypeAdapter
from sqlalchemy import select

import app.db as db
from app.models.document import Document, DocumentType, RecordDocumentLink
from app.models.schedule import CalendarEvent, EventType
from app.schemas.hubs import HubWindow, Tile
from app.services.hubs.resolve import resolve_tiles
from tests.hub_helpers import add_condition, add_reading, auth, ctx, enable_flag, resolve_ctx
from tests.report_review_cases import (  # noqa: F401 — enforced_mode is a fixture
    enforced_mode,
)
from tests.test_hub_share import fetch_shared, make_hub, mint

# Every share mint here carries a real review receipt, which binds an enforced session.
pytestmark = pytest.mark.usefixtures("enforced_mode", "hub_copies")

NOW = datetime.datetime.now(tz=datetime.UTC)
SENTINEL = "SENTINEL-FREE-TEXT"
TILES = TypeAdapter(list[Tile])


def test_screening_catalog_matches_the_web_twin():
    from app.services.hubs.screening import SCREENINGS

    source = (Path(__file__).resolve().parents[1] / "web/src/lib/screening.ts").read_text()
    entries = re.findall(
        r'key: "([^"]+)",\s+label: "([^"]+)".*?aliases: \[([^\]]*)\]', source, re.S
    )
    assert len(entries) == 13
    assert SCREENINGS == {
        key: (label, json.loads(f"[{aliases}]")) for key, label, aliases in entries
    }


@pytest.mark.parametrize(
    "title,key,want",
    [
        ("Annual MAMMOGRAM", "mammogram", True),
        ("Breast screening (mammogram)", "mammogram", True),
        ("Psychiatrist", "mammogram", False),
        ("Mammogram", "dental_check", False),
        ("Mammogram", "unknown", False),
    ],
)
def test_screening_title_match(title, key, want):
    from app.services.hubs.screening import matches

    assert matches(title, key) is want


async def seed_event(c, title, event_type=EventType.appointment, *, record_id=None):
    event = CalendarEvent(
        id=uuid.uuid4(),
        family_id=c.family_id,
        member_id=c.member_id,
        record_id=record_id,
        event_type=event_type,
        scheduled_for=NOW.date() + datetime.timedelta(days=1),
        title_ciphertext=b"",
    )
    event.title_ciphertext = c.cipher.encrypt_str(
        title, context=event.aad_context("title_ciphertext")
    )
    event.notes_ciphertext = c.cipher.encrypt_str(
        SENTINEL, context=event.aad_context("notes_ciphertext")
    )
    event.location_ciphertext = c.cipher.encrypt_str(
        SENTINEL, context=event.aad_context("location_ciphertext")
    )
    c.session.add(event)
    return event


@pytest.mark.asyncio
async def test_screening_payload_only_carries_matching_events(client):
    token, fid, me = await ctx(client, "review-screening@example.com")
    async with resolve_ctx(fid, me) as c:
        await seed_event(c, "Psychiatrist")
        await seed_event(c, "Mammogram")
        await seed_event(c, "Mammogram", EventType.other)
        await seed_event(c, "Dentist", EventType.test)
        await c.session.commit()
    tiles = TILES.validate_python(
        [
            {"id": "s", "kind": "screening", "keys": ["mammogram"]},
            {"id": "empty", "kind": "screening", "keys": []},
        ]
    )
    for mode in ("egress", "archive"):
        async with resolve_ctx(fid, me, mode=mode) as c:
            out = await resolve_tiles(c, tiles, HubWindow(preset="30d"))
        assert [e.title for e in out.tiles[0].events] == [
            "Breast screening (mammogram)" if mode == "egress" else "Mammogram"
        ]
        assert out.tiles[1].events == []
        event = out.tiles[0].events[0]
        assert event.notes == (None if mode == "egress" else SENTINEL)
        assert event.location == (None if mode == "egress" else SENTINEL)


@pytest.mark.asyncio
async def test_screening_preview_only_names_matching_private_events(client):
    token, fid, me = await ctx(client, "review-screening-preview@example.com")
    await enable_flag("hub_builder")
    private = await add_condition(client, token, fid, me, "Private condition", private=True)
    async with resolve_ctx(fid, me) as c:
        for title, typ in [
            ("Psychiatrist", EventType.appointment),
            ("Mammogram", EventType.test),
            ("Mammogram reminder", EventType.other),
            ("Dentist", EventType.screening),
        ]:
            await seed_event(c, title, typ, record_id=private)
        await c.session.commit()
    hub = await make_hub(
        client,
        token,
        fid,
        me,
        [
            {"id": "s", "kind": "screening", "keys": ["mammogram"]},
            {"id": "empty", "kind": "screening", "keys": []},
        ],
    )
    preview = await client.get(
        f"/families/{fid}/hubs/{hub['id']}/share-preview", headers=auth(token)
    )
    assert preview.status_code == 200, preview.text
    assert [(d["tile_id"], d["series_label"]) for d in preview.json()["dropped"]] == [
        ("s", "Mammogram")
    ]


@pytest.mark.asyncio
async def test_source_free_text_never_leaves_in_hub_data_or_share(client):
    from app.models.annotation import MeasurementAnnotation
    from app.models.measurement import MetricType
    from app.models.sleep import SleepEntry

    token, fid, me = await ctx(client, "review-notes@example.com")
    await enable_flag("hub_builder")
    record = await add_condition(client, token, fid, me, "Asthma")
    at = NOW - datetime.timedelta(days=1)
    await add_reading(client, token, fid, me, "weight", 80, at)
    await add_reading(client, token, fid, me, "blood_glucose", 5, at, unit="mmol/L")
    base = f"/families/{fid}"
    for path, body in [
        (
            "doses",
            {
                "name": "Insulin",
                "kind": "insulin",
                "amount": 2,
                "unit": "U",
                "taken_at": at.isoformat(),
                "notes": SENTINEL,
            },
        ),
        (
            "episodes",
            {
                "kind": "migraine",
                "started_at": at.isoformat(),
                "severity": 4,
                "notes": SENTINEL,
                "fields": {"aura": "yes", "trigger": SENTINEL, SENTINEL: "yes"},
            },
        ),
        (
            "assessments",
            {
                "questionnaire_key": "mrc",
                "taken_on": at.date().isoformat(),
                "answers": {"q1": 2},
                "notes": SENTINEL,
            },
        ),
        (
            "supplements",
            {
                "name": "Medicine",
                "kind": "medication",
                "notes": SENTINEL,
                "storage": SENTINEL,
                "timing": SENTINEL,
                "source_url": f"https://example.com/{SENTINEL}",
                "unii_display": SENTINEL,
                "nutrients": {"vitamin_d_iu": 1000, SENTINEL: 1000},
            },
        ),
    ]:
        response = await client.post(
            f"{base}/{path}", json={"member_id": str(me), **body}, headers=auth(token)
        )
        assert response.status_code == 201, response.text
    response = await client.post(
        f"{base}/episodes",
        json={
            "member_id": str(me),
            "kind": "dose_change",
            "started_at": (at - datetime.timedelta(hours=1)).isoformat(),
            "notes": SENTINEL,
        },
        headers=auth(token),
    )
    assert response.status_code == 201, response.text
    async with resolve_ctx(fid, me) as c:
        from app.models.assessment import Assessment

        # Archive import preserves answer maps without the create endpoint's validation.
        assessment = (
            await c.session.execute(
                select(Assessment).where(Assessment.family_id == fid, Assessment.member_id == me)
            )
        ).scalar_one()
        payload = json.loads(
            c.cipher.decrypt_str(
                assessment.payload_ciphertext, context=assessment.aad_context("payload_ciphertext")
            )
        )
        payload["answers"][SENTINEL] = 2
        assessment.payload_ciphertext = c.cipher.encrypt_str(
            json.dumps(payload), context=assessment.aad_context("payload_ciphertext")
        )
        await seed_event(c, "Mammogram")
        sleep = SleepEntry(
            id=uuid.uuid4(), family_id=fid, member_id=me, night_of=at.date(), payload_ciphertext=b""
        )
        sleep.payload_ciphertext = c.cipher.encrypt_str(
            json.dumps(
                {
                    "duration_min": 480,
                    "journal": SENTINEL,
                    "stages": [
                        {
                            "stage": "deep",
                            "start": at.isoformat(),
                            "end": (at + datetime.timedelta(minutes=30)).isoformat(),
                        },
                        {
                            "stage": SENTINEL,
                            "start": (at + datetime.timedelta(minutes=30)).isoformat(),
                            "end": (at + datetime.timedelta(minutes=60)).isoformat(),
                        },
                    ],
                }
            ),
            context=sleep.aad_context("payload_ciphertext"),
        )
        annotation = MeasurementAnnotation(
            id=uuid.uuid4(),
            family_id=fid,
            member_id=me,
            metric_type=MetricType.weight,
            at=at,
            note_ciphertext=b"",
        )
        annotation.note_ciphertext = c.cipher.encrypt_str(
            SENTINEL, context=annotation.aad_context("note_ciphertext")
        )
        doc = Document(
            id=uuid.uuid4(),
            family_id=fid,
            member_id=me,
            filename="public.pdf",
            content_type="application/pdf",
            size_bytes=1,
            document_type=DocumentType.other,
            content_ciphertext=b"opaque",
            tags=[SENTINEL],
        )
        c.session.add_all([sleep, annotation, doc])
        await c.session.flush()
        c.session.add(RecordDocumentLink(family_id=fid, record_id=record, document_id=doc.id))
        await c.session.commit()
    tiles = [
        {"id": "stat", "kind": "stat", "ref": {"domain": "measurement", "key": "weight"}},
        {
            "id": "chart",
            "kind": "chart",
            "ref": {"domain": "measurement", "key": "weight"},
            "regimen": True,
        },
        {"id": "adherence", "kind": "adherence"},
        {"id": "lab", "kind": "lab_trend", "analyte": "hba1c"},
        *(
            {"id": k, "kind": k}
            for k in [
                "sleep",
                "mood",
                "appointments",
                "glucose",
                "insulin",
                "carbs",
                "stand_test",
                "episodes",
                "documents",
                "medications",
            ]
        ),
        {"id": "note", "kind": "note", "text": "Owner-authored context"},
        {"id": "triggers", "kind": "triggers", "pack": "migraine"},
        {"id": "changes", "kind": "triggers", "pack": "med_change"},
        {"id": "assessment", "kind": "assessment", "questionnaire_key": "mrc"},
        {"id": "screening", "kind": "screening", "keys": ["mammogram"]},
    ]
    # An empty lab series still needs an existing analyte to pass write validation.
    from tests.test_hub_analysis import seed_labs

    await seed_labs(fid, me, "hba1c", [(1, 5, "%")])
    hub = await make_hub(client, token, fid, me, tiles, record_id=record)
    printed = await client.post(
        f"{base}/members/{me}/hub-data",
        json={"hub_id": hub["id"], "egress": True},
        headers=auth(token),
    )
    assert printed.status_code == 200, printed.text
    assert SENTINEL not in printed.text
    results = {t["tile_id"]: t for t in printed.json()["tiles"]}
    assert all(t["reason"] != "internal_error" for t in results.values())
    assert results["episodes"]["episodes"][0]["fields"] is None
    assert results["assessment"]["assessments"][0]["answers"] == {"q1": 2}
    assert [s["stage"] for s in results["sleep"]["sleep_entries"][0]["stages"]] == ["deep"]
    assert results["medications"]["supplements"][0]["nutrients"] == {"vitamin_d_iu": 1000}
    for key, field in [
        ("insulin", "doses"),
        ("episodes", "episodes"),
        ("assessment", "assessments"),
        ("adherence", "supplements"),
        ("chart", "supplements"),
        ("medications", "supplements"),
        ("appointments", "events"),
        ("screening", "events"),
        ("documents", "documents"),
        ("sleep", "sleep_entries"),
    ]:
        assert results[key][field], key
    link = (await mint(client, token, fid, me, hub["id"], password_protect=False)).json()
    shared = await fetch_shared(client, link["token"], None)
    assert shared.status_code == 200, shared.text
    assert SENTINEL not in shared.text
    assert (
        next(t for t in shared.json()["hub"]["tiles"] if t["id"] == "note")["text"]
        == "Owner-authored context"
    )
    async with resolve_ctx(fid, me, mode="archive") as c:
        c.record_id = record
        archived = await resolve_tiles(c, TILES.validate_python(tiles), HubWindow(preset="30d"))
    archive = {t.tile_id: t for t in archived.tiles}
    assert archive["insulin"].doses[0].notes == SENTINEL
    assert archive["episodes"].episodes[0].fields["trigger"] == SENTINEL
    assert archive["episodes"].episodes[0].fields[SENTINEL] == "yes"
    assert archive["medications"].supplements[0].nutrients[SENTINEL] == 1000
    assert archive["assessment"].assessments[0].notes == SENTINEL
    assert archive["assessment"].assessments[0].answers[SENTINEL] == 2
    assert [s.stage for s in archive["sleep"].sleep_entries[0].stages] == ["deep", SENTINEL]
    assert archive["documents"].documents[0].tags == [SENTINEL]
    assert archive["medications"].supplements[0].storage == SENTINEL
    assert archive["changes"].trigger_analysis.change_label == SENTINEL


@pytest.mark.asyncio
@pytest.mark.parametrize("preset", ["30d", "1y"])
async def test_trigger_analysis_always_uses_the_in_app_180_days(client, preset):
    token, fid, me = await ctx(client, f"review-trigger-{preset}@example.com")
    now = NOW.replace(hour=23)  # the next day in Tokyo, whatever time the test runs
    for days in [10, 60, 179, 181]:
        response = await client.post(
            f"/families/{fid}/episodes",
            json={
                "member_id": str(me),
                "kind": "migraine",
                "started_at": (now - datetime.timedelta(days=days)).isoformat(),
            },
            headers=auth(token),
        )
        assert response.status_code == 201, response.text
    async with resolve_ctx(fid, me, mode="egress", tz="Asia/Tokyo") as c:
        c.now = now
        today = c.today
        assert today == c.now.date() + datetime.timedelta(days=1)
        out = (
            await resolve_tiles(
                c,
                TILES.validate_python([{"id": "t", "kind": "triggers", "pack": "migraine"}]),
                HubWindow(preset=preset),
            )
        ).tiles[0]
    assert out.status == "ok"
    assert out.trigger_analysis.attacks_logged == 3
    assert out.trigger_analysis.window_days == 180
    tokyo = ZoneInfo("Asia/Tokyo")
    assert out.window.start == datetime.datetime.combine(
        today - datetime.timedelta(days=179), datetime.time.min, tzinfo=tokyo
    )
    assert out.window.end == datetime.datetime.combine(today, datetime.time.max, tzinfo=tokyo)


@pytest.mark.asyncio
async def test_screening_egress_uses_one_canonical_label_per_matching_key(client):
    from app.models.schedule import EventStatus
    from app.services.hubs.screening import SCREENINGS

    token, fid, me = await ctx(client, "screening-egress-labels@example.com")
    await enable_flag("hub_builder")
    titles = ["Cervical spine MRI", "Mental health check — depression", "Cervical health check"]
    async with resolve_ctx(fid, me) as c:
        events = [await seed_event(c, title) for title in titles]
        events[0].status = EventStatus.completed
        events[0].completed_on = NOW.date()
        await c.session.flush()
        expected = [
            (
                str(e.id),
                e.status.value,
                e.scheduled_for.isoformat(),
                e.completed_on.isoformat() if e.completed_on else None,
            )
            for e in events
        ]
        await c.session.commit()
    hub = await make_hub(
        client,
        token,
        fid,
        me,
        [{"id": "s", "kind": "screening", "keys": ["cervical_smear", "bp_check"]}],
    )
    printed = await client.post(
        f"/families/{fid}/members/{me}/hub-data",
        json={"hub_id": hub["id"], "egress": True},
        headers=auth(token),
    )
    assert printed.status_code == 200, printed.text
    link = (await mint(client, token, fid, me, hub["id"], password_protect=False)).json()
    shared = await fetch_shared(client, link["token"], None)
    assert shared.status_code == 200, shared.text
    for response, data in [(printed, printed.json()), (shared, shared.json()["hub"]["data"])]:
        assert all(title not in response.text for title in titles)
        out = data["tiles"][0]["events"]
        assert len(out) == 4
        for i, keys in enumerate(
            [["cervical_smear"], ["bp_check"], ["cervical_smear", "bp_check"]]
        ):
            matching = [e for e in out if e["id"] == expected[i][0]]
            assert {e["title"] for e in matching} == {SCREENINGS[k][0] for k in keys}
            for e in matching:
                assert (e["id"], e["status"], e["scheduled_for"], e["completed_on"]) == expected[i]
                assert e["event_type"] == "appointment"
                assert e["notes"] is None and e["location"] is None
    async with resolve_ctx(fid, me, mode="archive") as c:
        out = await resolve_tiles(c, TILES.validate_python(hub["tiles"]), HubWindow(preset="30d"))
    assert sorted(e.title for e in out.tiles[0].events) == sorted(titles)


@pytest.mark.asyncio
async def test_shared_visit_rows_carry_only_allowlisted_event_fields(client):
    # A user can set custom_metric / questionnaire_key on any event; a shared visit row must
    # carry only its schedule and title, never those keys (adversarial review, 2026-10-11).
    from app.models.measurement import MetricType

    token, fid, me = await ctx(client, "review-event-keys@example.com")
    await enable_flag("hub_builder")
    async with resolve_ctx(fid, me) as c:
        event = await seed_event(c, "Mammogram")
        event.metric_type = MetricType.other
        event.custom_metric = SENTINEL
        event.questionnaire_key = SENTINEL
        await c.session.commit()
    tiles = [
        {"id": "s", "kind": "screening", "keys": ["mammogram"]},
        {"id": "a", "kind": "appointments", "days_ahead": 30},
    ]
    async with resolve_ctx(fid, me, mode="egress") as c:
        out = await resolve_tiles(c, TILES.validate_python(tiles), HubWindow(preset="30d"))
    assert [len(t.events) for t in out.tiles] == [1, 1]
    assert SENTINEL not in out.model_dump_json()
    async with resolve_ctx(fid, me, mode="archive") as c:
        archived = await resolve_tiles(c, TILES.validate_python(tiles), HubWindow(preset="30d"))
    assert archived.tiles[0].events[0].custom_metric == SENTINEL  # the user's own copy keeps it
    hub = await make_hub(client, token, fid, me, tiles)
    link = (await mint(client, token, fid, me, hub["id"], password_protect=False)).json()
    shared = await fetch_shared(client, link["token"], None)
    assert shared.status_code == 200, shared.text
    assert SENTINEL not in json.dumps(shared.json()["hub"])


async def _lab_on_document(fid, me, *, document: str | None, result: dict) -> None:
    """One HbA1c panel whose own privacy column is OFF, optionally on a private or blocked file
    (a direct API call or an archive import can store that)."""
    from app import db
    from app.models.document import ScanStatus
    from app.models.lab import LabPanel, LabResult
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal

    async with db.SessionLocal() as s:
        async with open_family_cipher(s, fid, Principal.worker("test"), reason="seed") as cipher:
            doc_id = None
            if document is not None:
                doc = Document(
                    id=uuid.uuid4(),
                    family_id=fid,
                    member_id=me,
                    filename="viral-load.pdf",
                    content_type="application/pdf",
                    size_bytes=1,
                    document_type=DocumentType.lab_report,
                    content_ciphertext=b"opaque",
                    exclude_from_processing=document == "private",
                    scan_status=ScanStatus.blocked if document == "blocked" else ScanStatus.clean,
                )
                s.add(doc)
                await s.flush()
                doc_id = doc.id
            panel = LabPanel(
                id=uuid.uuid4(),
                family_id=fid,
                member_id=me,
                document_id=doc_id,
                panel_type="other",
                collected_on=NOW.date() - datetime.timedelta(days=2),
                exclude_from_processing=False,
                panel_name_ciphertext=b"",
            )
            panel.panel_name_ciphertext = cipher.encrypt_str(
                "Bloods", context=panel.aad_context("panel_name_ciphertext")
            )
            row = LabResult(
                id=uuid.uuid4(),
                panel_id=panel.id,
                family_id=fid,
                member_id=me,
                analyte="hba1c",
                collected_on=panel.collected_on,
                data_ciphertext=b"",
            )
            row.data_ciphertext = cipher.encrypt_str(
                json.dumps(result), context=row.aad_context("data_ciphertext")
            )
            s.add_all([panel, row])
        await s.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("document", ["private", "blocked"])
async def test_lab_results_from_a_private_or_blocked_file_never_leave(client, document):
    from tests.hub_helpers import hub_data

    token, fid, me = await ctx(client, f"m01-{document}@example.com")
    await enable_flag("hub_builder")
    # Three digits before the point: an ISO timestamp's seconds ("…:19.991416Z") can't match it.
    await _lab_on_document(fid, me, document=document, result={"value": 123.456, "unit": "%"})
    hub = await make_hub(
        client, token, fid, me, [{"id": "lab", "kind": "lab_trend", "analyte": "hba1c"}]
    )
    in_app = await hub_data(client, token, fid, me, hub_id=hub["id"])
    assert len(in_app["lab"]["lab_results"]) == 1  # the owner still sees it in the app
    printed = await client.post(
        f"/families/{fid}/members/{me}/hub-data",
        json={"hub_id": hub["id"], "egress": True, "tz": "UTC"},
        headers=auth(token),
    )
    assert printed.status_code == 200, printed.text
    assert "123.456" not in printed.text
    link = (await mint(client, token, fid, me, hub["id"], password_protect=False)).json()
    shared = await fetch_shared(client, link["token"], None)
    assert shared.status_code == 200, shared.text
    assert "123.456" not in shared.text
    if document == "private":  # the owner is told; a blocked file is not a privacy choice
        preview = await client.get(
            f"/families/{fid}/hubs/{hub['id']}/share-preview", headers=auth(token)
        )
        assert any(
            d["tile_id"] == "lab" and d["series_label"].endswith("private results")
            for d in preview.json()["dropped"]
        ), preview.text


@pytest.mark.asyncio
async def test_a_shared_lab_trend_drops_result_notes_and_reference_text(client):
    from tests.hub_helpers import hub_data

    token, fid, me = await ctx(client, "m02-lab-notes@example.com")
    await enable_flag("hub_builder")
    await _lab_on_document(
        fid,
        me,
        document=None,
        result={"value": 6.1, "unit": "%", "notes": SENTINEL, "ref_text": SENTINEL},
    )
    hub = await make_hub(
        client, token, fid, me, [{"id": "lab", "kind": "lab_trend", "analyte": "hba1c"}]
    )
    in_app = await hub_data(client, token, fid, me, hub_id=hub["id"])
    assert in_app["lab"]["lab_results"][0]["notes"] == SENTINEL
    printed = await client.post(
        f"/families/{fid}/members/{me}/hub-data",
        json={"hub_id": hub["id"], "egress": True, "tz": "UTC"},
        headers=auth(token),
    )
    assert printed.status_code == 200, printed.text
    assert SENTINEL not in printed.text
    assert printed.json()["tiles"][0]["lab_results"][0]["value"] == 6.1
    link = (await mint(client, token, fid, me, hub["id"], password_protect=False)).json()
    shared = await fetch_shared(client, link["token"], None)
    assert shared.status_code == 200, shared.text
    assert SENTINEL not in shared.text


@pytest.mark.asyncio
async def test_a_shared_trigger_tile_never_carries_a_cycle_finding(client, monkeypatch):
    """Cycle data leaves only by deliberate opt-in,
    as the physician report already enforces; a hub share has no cycle opt-in."""
    from app.services.hubs import adapters

    async def ready(*_args, **_kwargs):
        finding = {"label": "x", "tier": "strong", "direction": "high", "odds_ratio": 3.0}
        return {
            "status": "ready",
            "mode": "case_crossover",
            "attacks_logged": 20,
            "attacks_needed": 8,
            "window_days": 180,
            "findings": [
                {**finding, "feature": "menstruation", "label": "Menstruation"},
                {**finding, "feature": "short_sleep", "label": "Short sleep"},
            ],
        }

    monkeypatch.setattr(adapters, "compute_triggers", ready)
    token, fid, me = await ctx(client, "k02-cycle@example.com")
    async with resolve_ctx(fid, me, mode="egress") as c:
        out = (
            await resolve_tiles(
                c,
                TILES.validate_python([{"id": "t", "kind": "triggers", "pack": "migraine"}]),
                HubWindow(preset="30d"),
            )
        ).tiles[0]
    assert [f.feature for f in out.trigger_analysis.findings] == ["short_sleep"]


@pytest.mark.asyncio
async def test_a_private_lab_result_is_opened_only_where_the_page_shows_it(client, monkeypatch):
    """Without the private key a page that shows the test asks for the key, instead of failing the
    tile. A print of a page without it never opens the result, and one sealed to a key that is
    gone is left out everywhere."""
    from sqlalchemy import update

    from app.models.lab import LabResult
    from app.security.envelope import SLOT_PRIVATE, FamilyCipher
    from tests.device_transport import DeviceTransport

    token, fid, me = await ctx(client, "review-private-lab-key@example.com")
    await enable_flag("hub_builder")
    base = f"/families/{fid}"
    for private, analyte, value in ((False, "hba1c", 5), (True, "hba1c", 6), (True, "secret", 7)):
        made = await client.post(
            f"{base}/lab-panels",
            json={
                "member_id": str(me),
                "panel_type": "custom",
                "panel_name": "Bloods",
                "collected_on": (NOW - datetime.timedelta(days=2)).date().isoformat(),
                "exclude_from_processing": private,
                "results": [{"analyte": analyte, "value": value, "unit": "%"}],
            },
            headers=auth(token),
        )
        assert made.status_code == 201, made.text
    record = await add_condition(client, token, fid, me, "Asthma")
    note = {"id": "n", "kind": "note", "text": "Hello"}
    trend = {"id": "t", "kind": "lab_trend", "analyte": "hba1c"}
    noted = await make_hub(client, token, fid, me, [note], record_id=record)

    def read(**body):
        return client.post(f"{base}/members/{me}/hub-data", json=body, headers=auth(token))

    opened = []
    decrypt = FamilyCipher.decrypt

    def observed(cipher, blob, *args, **kwargs):
        opened.append(blob[1])
        return decrypt(cipher, blob, *args, **kwargs)

    grant = DeviceTransport._grant

    def without_private_key(request, device, family_id):
        held = device.bundle

        def standard(family):
            keys = held(family)
            keys.dk_private = keys.priv_vault_private_seed = None
            return keys

        with monkeypatch.context() as patch:
            patch.setattr(device, "bundle", standard)
            return grant(request, device, family_id)

    with monkeypatch.context() as patch:
        patch.setattr(DeviceTransport, "_grant", staticmethod(without_private_key))
        patch.setattr(FamilyCipher, "decrypt", observed)
        printed = await read(hub_id=noted["id"], egress=True)
        assert printed.status_code == 200, printed.text
        assert SLOT_PRIVATE not in opened
        asked = await read(tiles=[trend])
        assert asked.status_code == 428, asked.text
        assert asked.json()["detail"]["code"] == "vault_private_key_required"
    shown = (await read(tiles=[trend])).json()["tiles"][0]
    assert {p["v"] for p in shown["series"]["series"][0]["points"]} == {5, 6}

    async with db.SessionLocal() as session:
        for row in await session.scalars(select(LabResult).where(LabResult.family_id == fid)):
            blob = row.data_ciphertext
            if blob[1] == SLOT_PRIVATE:
                await session.execute(
                    update(LabResult)
                    .where(LabResult.id == row.id)
                    .values(data_ciphertext=blob[:2] + (9).to_bytes(2, "big") + blob[4:])
                )
        await session.commit()
    shown = (await read(tiles=[trend])).json()["tiles"][0]
    assert [p["v"] for p in shown["series"]["series"][0]["points"]] == [5]
    listed = await client.get(f"{base}/members/{me}/hub-series", headers=auth(token))
    assert listed.status_code == 200, listed.text
    assert [s["ref"]["key"] for s in listed.json()] == ["hba1c"]
    preview = await client.get(f"{base}/hubs/{noted['id']}/share-preview", headers=auth(token))
    assert preview.status_code == 200, preview.text
