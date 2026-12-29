"""Hub sharing: hub-only report links, the egress
planner, the shared hub block, print's egress hub-data."""

from __future__ import annotations

import datetime
import json
import uuid

import pytest
from sqlalchemy import update

import app.db as db
from app.models.record import MedicalRecord
from tests.capability_client import report_content, report_meta
from tests.capability_helpers import link_token
from tests.hub_helpers import (
    add_condition,
    add_reading,
    add_supplement,
    auth,
    ctx,
    enable_flag,
    hub_data,
    stat_tile,
)
from tests.report_review_cases import (  # noqa: F401 — enforced_mode is a fixture
    enforced_mode,
    mint_report_link,
    review_token,
)

NOW = datetime.datetime(2026, 11, 1, 12, tzinfo=datetime.UTC)
pytestmark = pytest.mark.usefixtures("frozen_app_clock", "enforced_mode", "hub_copies")


@pytest.fixture(autouse=True)
def hub_share_clock(frozen_app_clock, monkeypatch):
    from app.api import hubs as hubs_api
    from app.api import measurement
    from app.services import report_share
    from app.services.hubs import egress, resolve, share

    # egress and the hubs API default "today"/"now" to the real clock; unfrozen, the dated
    # fixtures here fell out of their windows the day after NOW.
    for module in (report_share, resolve, share, egress, hubs_api):
        monkeypatch.setattr(module, "datetime", measurement.datetime)


async def make_hub(client, token, fid, me, tiles, *, record_id=None) -> dict:
    base = f"/families/{fid}/members/{me}/hubs"
    body = {"mode": "blank", "title": "Clinic view"}
    if record_id:
        body["record_id"] = str(record_id)
    hub = (await client.post(base, json=body, headers=auth(token))).json()
    r = await client.put(
        f"/families/{fid}/hubs/{hub['id']}",
        json={
            "version": hub["version"],
            "title": "Clinic view",
            "default_window": {"preset": "30d"},
            "tiles": tiles,
        },
        headers=auth(token),
    )
    assert r.status_code == 200, r.text
    return r.json()


async def mint(client, token, fid, me, hub_ref, **extra):
    return await mint_report_link(client, fid, me, {"hub_ref": hub_ref, **extra}, auth(token))


@pytest.mark.asyncio
@pytest.mark.parametrize("alias", ["saved", "virtual", "record"])
async def test_private_then_public_then_delete_never_revives_hub(
    client, monkeypatch, alias, frozen_app_clock
):
    from tests.policy_assertions import no_policy_effects

    token, fid, member = await ctx(client, "a5-hub@example.com")
    await enable_flag("hub_builder")
    record = await add_condition(client, token, fid, member, "Asthma")
    hub = await make_hub(client, token, fid, member, [], record_id=record)
    identifier = {"saved": hub["id"], "virtual": f"r:{record}:0", "record": str(record)}[alias]
    linked = await mint(client, token, fid, member, identifier, password_protect=False)
    assert linked.status_code == 201, linked.text
    handle = linked.json()["token"]
    for private in (True, False):
        changed = await client.patch(
            f"/families/{fid}/records/{record}",
            json={"exclude_from_processing": private},
            headers=auth(token),
        )
        assert changed.status_code == 200, changed.text
    with no_policy_effects(monkeypatch) as effects:
        public = await report_content(client, handle)
        meta = await report_meta(client, handle)
        refused = await mint(client, token, fid, member, hub["id"])
        preview = await client.get(
            f"/families/{fid}/hubs/{hub['id']}/share-preview", headers=auth(token)
        )
        printed = await client.post(
            f"/families/{fid}/members/{member}/hub-data",
            json={"hub_id": hub["id"], "egress": True},
            headers=auth(token),
        )
    effects.assert_zero()
    for response in (public, meta):
        assert response.status_code == 404, response.text
        assert response.json()["detail"] == {"code": "capability_unavailable"}
        assert response.headers["cache-control"] == "no-store"
        assert "Asthma" not in response.text and "Clinic view" not in response.text
    for response in (refused, printed):
        assert response.status_code == 409, response.text
        assert response.json()["detail"]["code"] == "private_source"
    assert preview.status_code == 200
    assert preview.json() == {"blocked": True, "included": [], "tiles": [], "dropped": []}
    removed = await client.delete(f"/families/{fid}/records/{record}", headers=auth(token))
    assert removed.status_code == 204, removed.text
    layout = await client.get(f"/families/{fid}/hubs/{hub['id']}", headers=auth(token))
    assert layout.status_code == 200
    assert layout.json()["record_id"] is None
    assert layout.json()["inherited_private"] is True
    assert (await mint(client, token, fid, member, hub["id"])).status_code == 409
    fork = await client.post(
        f"/families/{fid}/members/{member}/hubs",
        json={"mode": "fork", "from_hub_id": hub["id"]},
        headers=auth(token),
    )
    assert fork.status_code == 201, fork.text
    assert fork.json()["inherited_private"] is True
    blank = await make_hub(client, token, fid, member, [])
    assert blank["inherited_private"] is False
    assert (await mint(client, token, fid, member, blank["id"])).status_code == 201


@pytest.mark.asyncio
async def test_private_hub_denies_before_cipher(client, monkeypatch, frozen_app_clock):
    from tests.policy_assertions import no_policy_effects

    token, fid, member = await ctx(client, "a5-private-hub@example.com")
    record = await add_condition(client, token, fid, member, "Asthma", private=True)
    with no_policy_effects(monkeypatch) as effects:
        response = await mint(client, token, fid, member, f"r:{record}:0")
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "private_source"
    effects.assert_zero()


@pytest.mark.asyncio
async def test_hub_link_is_hub_only(client):
    token, fid, me = await ctx(client, "share-mint@example.com")
    await enable_flag("hub_builder")
    rec = await add_condition(client, token, fid, me, "Asthma")
    hub = await make_hub(client, token, fid, me, [{"id": "n", "kind": "note", "text": "hi"}])
    # Report-review decision ("Hub-only input with a nonempty ordinary `sections` list
    # answers 422 `report_sections_hub_only`"): ordinary sections are refused, not ignored
    # (this replaces the former silent ignore); condition_ids with `[]` is still ignored.
    refused = await mint(
        client, token, fid, me, hub["id"], sections=["records", "labs"], condition_ids=[str(rec)]
    )
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"][0]["type"] == "report_sections_hub_only"
    r = await mint(client, token, fid, me, hub["id"], sections=[], condition_ids=[str(rec)])
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["hub_ref"] == hub["id"] and body["sections"] == []
    assert body["password"]  # password default-on, returned once
    listed = (
        await client.get(f"/families/{fid}/members/{me}/report-links", headers=auth(token))
    ).json()
    assert listed[0]["hub_ref"] == hub["id"] and listed[0]["sections"] == []


@pytest.mark.asyncio
async def test_private_condition_hub_cannot_be_shared(client):
    token, fid, me = await ctx(client, "share-private@example.com")
    rec = await add_condition(client, token, fid, me, "Asthma", private=True)
    r = await mint(client, token, fid, me, f"r:{rec}:0")
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "private_source"


@pytest.mark.asyncio
async def test_hub_of_another_person_or_family_is_404(client):
    token, fid, me = await ctx(client, "share-idor@example.com")
    o_token, o_fid, o_me = await ctx(client, "share-idor-b@example.com")
    rec = await add_condition(client, o_token, o_fid, o_me, "Asthma")
    assert (await mint(client, token, fid, me, f"r:{rec}:0")).status_code == 404
    assert (await mint(client, token, fid, me, str(uuid.uuid4()))).status_code == 404


async def private_mix(client, token, fid, me):
    """A hub exercising the drop rules; returns (hub, private_supplement_id)."""
    private = await add_supplement(
        client, token, fid, me, "Birth control", kind="medication", private=True
    )
    public = await add_supplement(client, token, fid, me, "Metformin", kind="medication")
    tiles = [
        {"id": "note", "kind": "note", "text": "Bring the meter"},
        {"id": "moodtile", "kind": "mood", "title": "How I feel"},
        stat_tile("w", "weight"),
        {
            "id": "ovl",
            "kind": "overlay",
            "series": [
                {"ref": {"domain": "measurement", "key": "weight"}},
                {"ref": {"domain": "mood", "key": "journal"}, "axis": "right"},
            ],
        },
        {"id": "adh", "kind": "adherence", "supplement_ids": [str(private), str(public)]},
        {"id": "solo", "kind": "adherence", "supplement_ids": [str(private)]},
        {"id": "meds", "kind": "medications"},
    ]
    return await make_hub(client, token, fid, me, tiles), private


@pytest.mark.asyncio
async def test_share_preview_lists_what_is_left_out(client):
    token, fid, me = await ctx(client, "share-preview@example.com")
    await enable_flag("hub_builder")
    hub, _private = await private_mix(client, token, fid, me)
    r = await client.get(f"/families/{fid}/hubs/{hub['id']}/share-preview", headers=auth(token))
    assert r.status_code == 200, r.text
    p = r.json()
    assert p["blocked"] is False
    assert p["included"] == ["note", "w", "ovl", "adh", "meds"]
    planned = {t["id"]: t for t in p["tiles"]}
    assert list(planned) == p["included"]
    assert [s["ref"]["domain"] for s in planned["ovl"]["series"]] == ["measurement"]
    assert len(planned["adh"]["supplement_ids"]) == 1
    assert str(_private) not in json.dumps(p["tiles"])
    dropped = {
        (d["tile_id"], d["tile_title"], d["series_label"], d["reason"]) for d in p["dropped"]
    }
    assert dropped == {
        ("moodtile", "How I feel", None, "journal"),
        ("ovl", None, "Mood", "journal"),
        ("adh", None, "Birth control", "private_item"),
        ("solo", None, "Birth control", "private_item"),
        ("solo", None, None, "private_item"),
        ("meds", None, "Birth control", "private_item"),
    }


@pytest.mark.asyncio
async def test_hub_data_egress_is_what_a_share_would_carry(client):
    """Web print = POST hub-data {hub_id, egress: true}."""
    token, fid, me = await ctx(client, "share-print@example.com")
    await enable_flag("hub_builder")
    await add_reading(client, token, fid, me, "weight", 80, NOW - datetime.timedelta(days=1))
    hub, _private = await private_mix(client, token, fid, me)
    r = await client.post(
        f"/families/{fid}/members/{me}/hub-data",
        json={"hub_id": hub["id"], "egress": True, "tz": "UTC"},
        headers=auth(token),
    )
    assert r.status_code == 200, r.text
    assert "Birth control" not in r.text
    tiles = {t["tile_id"]: t for t in r.json()["tiles"]}
    assert set(tiles) == {"note", "w", "ovl", "adh", "meds"}  # journal + all-private tiles gone
    assert [s["ref"]["domain"] for s in tiles["ovl"]["series"]["series"]] == ["measurement"]
    assert tiles["ovl"]["series"]["omitted"] == []  # egress never lists what was left out
    assert [s["name"] for s in tiles["adh"]["supplements"]] == ["Metformin"]
    # The same hub in-app still shows everything to its owner.
    in_app = await hub_data(client, token, fid, me, hub_id=hub["id"])
    assert "moodtile" in in_app and "solo" in in_app


@pytest.mark.asyncio
async def test_egress_hub_data_of_a_private_condition_hub_is_409(client):
    token, fid, me = await ctx(client, "share-print-private@example.com")
    rec = await add_condition(client, token, fid, me, "Asthma", private=True)
    r = await client.post(
        f"/families/{fid}/members/{me}/hub-data",
        json={"hub_id": f"r:{rec}:0", "egress": True},
        headers=auth(token),
    )
    assert r.status_code == 409 and r.json()["detail"]["code"] == "private_source"


async def fetch_shared(client, token: str, password: str | None):
    return await report_content(client, token, password=password or None)


@pytest.mark.asyncio
async def test_shared_report_is_header_plus_live_hub(client):
    token, fid, me = await ctx(client, "share-live@example.com")
    await enable_flag("hub_builder")
    assert (
        await client.patch("/me", json={"timezone": "Europe/London"}, headers=auth(token))
    ).status_code == 200
    for n, v in ((3, 80), (1, 81)):
        await add_reading(client, token, fid, me, "weight", v, NOW - datetime.timedelta(days=n))
    r = await client.put(
        f"/families/{fid}/journal-entries",
        json={
            "member_id": str(me),
            "entry_date": NOW.date().isoformat(),
            "text": "TOPSECRET",
            "mood": 1,
        },
        headers=auth(token),
    )
    assert r.status_code == 200
    hub = await make_hub(
        client,
        token,
        fid,
        me,
        [
            {"id": "n", "kind": "note", "text": "Bring the meter"},
            {"id": "m", "kind": "mood"},
            {"id": "c", "kind": "chart", "ref": {"domain": "measurement", "key": "weight"}},
        ],
    )
    link = (await mint(client, token, fid, me, hub["id"], window_days=30)).json()
    assert (await fetch_shared(client, link["token"], None)).status_code == 401
    resp = await fetch_shared(client, link["token"], link["password"])
    assert resp.status_code == 200, resp.text
    assert resp.headers["cache-control"] == "no-store"
    assert "TOPSECRET" not in resp.text
    body = resp.json()
    assert body["sections"] == [] and body["records"] == [] and body["profile"] is None
    block = body["hub"]
    assert "dropped" not in block
    assert block["title"] == "Clinic view" and block["unavailable"] is False
    assert [t["id"] for t in block["tiles"]] == ["n", "c"]
    assert block["data"]["tz"] == "Europe/London"  # the link creator's zone
    results = {t["tile_id"]: t for t in block["data"]["tiles"]}
    assert set(results) == {"n", "c"}
    assert [p["v"] for p in results["c"]["series"]["series"][0]["points"]] == [80, 81]


@pytest.mark.asyncio
async def test_hub_link_without_window_days_uses_the_hub_window(client):
    token, fid, me = await ctx(client, "share-window@example.com")
    await enable_flag("hub_builder")
    hub = await make_hub(client, token, fid, me, [{"id": "n", "kind": "note", "text": "x"}])
    link = (await mint(client, token, fid, me, hub["id"], password_protect=False)).json()
    data = (await fetch_shared(client, link["token"], None)).json()["hub"]["data"]
    assert data["window"]["preset"] == "30d"  # make_hub's default_window


@pytest.mark.asyncio
async def test_deleted_hub_serves_an_unavailable_block(client):
    token, fid, me = await ctx(client, "share-deleted@example.com")
    await enable_flag("hub_builder")
    hub = await make_hub(client, token, fid, me, [{"id": "n", "kind": "note", "text": "x"}])
    link = (await mint(client, token, fid, me, hub["id"], password_protect=False)).json()
    assert (
        await client.delete(f"/families/{fid}/hubs/{hub['id']}", headers=auth(token))
    ).status_code == 204
    response = await fetch_shared(client, link["token"], None)
    assert response.status_code == 404
    assert response.json()["detail"] == {"code": "capability_unavailable"}
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.asyncio
async def test_condition_made_private_after_minting_hides_the_hub(client):
    token, fid, me = await ctx(client, "share-late@example.com")
    rec = await add_condition(client, token, fid, me, "Asthma")
    link = (await mint(client, token, fid, me, f"r:{rec}:0", password_protect=False)).json()
    async with db.SessionLocal() as s:
        await s.execute(
            update(MedicalRecord)
            .where(MedicalRecord.id == rec)
            .values(exclude_from_processing=True)
        )
        await s.commit()
    response = await fetch_shared(client, link["token"], None)
    assert response.status_code == 404
    assert "Asthma" not in response.text
    assert response.headers["cache-control"] == "no-store"


async def _link_count(fid) -> int:
    from sqlalchemy import func, select

    from app.models.report import ProfileShareLink

    async with db.SessionLocal() as s:
        return await s.scalar(
            select(func.count())
            .select_from(ProfileShareLink)
            .where(ProfileShareLink.family_id == uuid.UUID(str(fid)))
        )


@pytest.mark.asyncio
async def test_hub_mint_needs_a_current_hub_review_and_creates_nothing_otherwise(client):
    """A hub-only mint consumes a real report-preview receipt too."""
    token, fid, me = await ctx(client, "share-hub-review@example.com")
    await enable_flag("hub_builder")
    rec = await add_condition(client, token, fid, me, "Asthma")
    hub = await make_hub(client, token, fid, me, [{"id": "note", "kind": "note", "text": "One"}])
    url = f"/families/{fid}/members/{me}/report-links"
    body = {"hub_ref": hub["id"], "password_protect": False, "window_days": 30}
    missing = await client.post(url, json=body, headers=auth(token))
    assert (
        missing.status_code == 409 and missing.json()["detail"]["code"] == "report_review_required"
    )
    receipt = await review_token(client, fid, me, body, auth(token))
    edited = await client.put(
        f"/families/{fid}/hubs/{hub['id']}",
        json={
            "version": hub["version"],
            "title": hub["title"],
            "default_window": {"preset": "30d"},
            "tiles": [{"id": "note", "kind": "note", "text": "Two"}],
        },
        headers=auth(token),
    )
    assert edited.status_code == 200, edited.text
    changed = await client.post(url, json={**body, "review_token": receipt}, headers=auth(token))
    assert changed.status_code == 409 and changed.json()["detail"]["code"] == "report_changed"
    # A receipt for a hub that became private is refused by the hub's own privacy check.
    private_hub = f"r:{rec}:0"
    private_receipt = await review_token(
        client, fid, me, {"hub_ref": private_hub, "password_protect": False}, auth(token)
    )
    async with db.SessionLocal() as s:
        await s.execute(
            update(MedicalRecord)
            .where(MedicalRecord.id == rec)
            .values(exclude_from_processing=True)
        )
        await s.commit()
    blocked = await client.post(
        url,
        json={"hub_ref": private_hub, "password_protect": False, "review_token": private_receipt},
        headers=auth(token),
    )
    assert blocked.status_code == 409 and blocked.json()["detail"]["code"] == "private_source"
    assert await _link_count(fid) == 0
    fresh = await review_token(client, fid, me, body, auth(token))
    minted = await client.post(url, json={**body, "review_token": fresh}, headers=auth(token))
    assert minted.status_code == 201, minted.text
    link = minted.json()
    assert (link["sections"], link["hub_ref"], link["selection_policy_version"]) == (
        [],
        hub["id"],
        "doctor-v1",
    )
    assert await _link_count(fid) == 1


@pytest.mark.asyncio
async def test_share_preview_matches_the_shared_payload(client, monkeypatch):
    """Property: nothing the preview lists as dropped reaches ANY field of the shared hub
    block (tiles, data, labels, names, omitted lists); everything it lists as included does."""
    token, fid, me = await ctx(client, "share-prop@example.com")
    await enable_flag("hub_builder")
    private = await add_supplement(
        client, token, fid, me, "Birth control", kind="medication", private=True
    )
    public = await add_supplement(client, token, fid, me, "Metformin", kind="medication")
    await add_reading(client, token, fid, me, "weight", 80, NOW - datetime.timedelta(days=1))
    from app.models.document import Document, DocumentType, RecordDocumentLink
    from app.models.schedule import CalendarEvent, EventType
    from app.models.supplement import Supplement
    from app.security.envelope import FamilyCipher
    from app.services.schedule import EventContent, _encrypt_into, effective_private
    from tests.hub_helpers import resolve_ctx
    from tests.test_hub_analysis import seed_labs

    record = await add_condition(client, token, fid, me, "Asthma")
    private_record = await add_condition(client, token, fid, me, "Private diagnosis", private=True)
    await seed_labs(fid, me, "ldl", [(1, 99999, "mmol/L")], private=True)
    await seed_labs(fid, me, "ldl", [(1, 3, "mmol/L")])
    async with resolve_ctx(fid, me) as c:
        doc = Document(
            id=uuid.uuid4(),
            family_id=fid,
            member_id=me,
            filename="private-history.pdf",
            content_type="application/pdf",
            size_bytes=1,
            document_type=DocumentType.other,
            content_ciphertext=b"opaque",
            exclude_from_processing=True,
        )
        c.session.add(doc)
        await c.session.flush()
        c.session.add(RecordDocumentLink(family_id=fid, record_id=record, document_id=doc.id))
        event = CalendarEvent(
            id=uuid.uuid4(),
            family_id=fid,
            member_id=me,
            event_type=EventType.screening,
            scheduled_for=NOW.date(),
            record_id=private_record,
            title_ciphertext=b"",
        )
        title = "Private retinopathy visit"
        _encrypt_into(
            c.cipher,
            event,
            EventContent(title, None, None, "diabetic_eye_screening"),
            private=await effective_private(c.session, event),
        )
        c.session.add(event)
        private_supp = await c.session.get(Supplement, private)
        private_blobs = {private_supp.payload_ciphertext, event.title_ciphertext}
        await c.session.commit()
    tiles = [
        {"id": "keep-note", "kind": "note", "text": "x"},
        {"id": "gone-mood", "kind": "mood"},
        stat_tile("keep-w", "weight"),
        {
            "id": "gone-sj",
            "kind": "stat",
            "ref": {"domain": "mood", "key": "journal"},
            "stat": "mean",
        },
        {
            "id": "keep-ovl",
            "kind": "overlay",
            "series": [
                {"ref": {"domain": "measurement", "key": "weight"}},
                {"ref": {"domain": "mood", "key": "journal"}},
                {"ref": {"domain": "supplement", "key": str(private)}},
            ],
        },
        {
            "id": "gone-cor",
            "kind": "correlation",
            "x": {"domain": "measurement", "key": "weight"},
            "y": {"domain": "mood", "key": "journal"},
        },
        {
            "id": "keep-cmp",
            "kind": "compare",
            "refs": [
                {"domain": "measurement", "key": "weight"},
                {"domain": "supplement", "key": str(private)},
            ],
        },
        {
            "id": "gone-rc",
            "kind": "compare",
            "refs": [{"domain": "measurement", "key": "weight"}],
            "mode": "regimen_change",
            "supplement_id": str(private),
            "edge": "start",
            "days": 7,
        },
        {"id": "keep-adh", "kind": "adherence", "supplement_ids": [str(private), str(public)]},
        {"id": "keep-all", "kind": "adherence"},
        {"id": "keep-meds", "kind": "medications"},
        {"id": "keep-docs", "kind": "documents"},
        {
            "id": "keep-lanes",
            "kind": "chart",
            "ref": {"domain": "measurement", "key": "weight"},
            "regimen": True,
        },
        {
            "id": "keep-markers",
            "kind": "overlay",
            "series": [{"ref": {"domain": "measurement", "key": "weight"}}],
            "markers": ["regimen_changes"],
        },
        {"id": "keep-lab", "kind": "lab_trend", "analyte": "ldl"},
        {
            "id": "keep-labstat",
            "kind": "stat",
            "ref": {"domain": "lab", "key": "ldl"},
            "stat": "latest",
        },
        {
            "id": "keep-labovl",
            "kind": "overlay",
            "series": [{"ref": {"domain": "lab", "key": "ldl"}}],
        },
        {
            "id": "keep-labcor",
            "kind": "correlation",
            "x": {"domain": "lab", "key": "ldl"},
            "y": {"domain": "measurement", "key": "weight"},
        },
        {"id": "keep-labcmp", "kind": "compare", "refs": [{"domain": "lab", "key": "ldl"}]},
        {"id": "keep-visits", "kind": "appointments"},
        {"id": "keep-screening", "kind": "screening", "keys": ["diabetic_eye_screening"]},
    ]
    hub = await make_hub(client, token, fid, me, tiles, record_id=record)
    preview = (
        await client.get(f"/families/{fid}/hubs/{hub['id']}/share-preview", headers=auth(token))
    ).json()
    expected_notices = {
        ("keep-lanes", "Birth control"),
        ("keep-markers", "Birth control"),
        ("keep-docs", "private-history.pdf"),
        ("keep-visits", "Private retinopathy visit"),
        ("keep-screening", "Private retinopathy visit"),
        *(
            (tile, "LDL cholesterol — private results")
            for tile in ["keep-lab", "keep-labstat", "keep-labovl", "keep-labcor", "keep-labcmp"]
        ),
    }
    assert expected_notices <= {(d["tile_id"], d["series_label"]) for d in preview["dropped"]}
    attempted_private_decrypts = []
    decrypt = FamilyCipher.decrypt

    def guard(self, blob, **kwargs):
        if blob in private_blobs:
            attempted_private_decrypts.append(blob)
        return decrypt(self, blob, **kwargs)

    monkeypatch.setattr(FamilyCipher, "decrypt", guard)
    link = (await mint(client, token, fid, me, hub["id"], password_protect=False)).json()
    block = (await fetch_shared(client, link["token"], None)).json()["hub"]
    text = json.dumps(block)
    by_id = {t["tile_id"]: t for t in block["data"]["tiles"]}

    assert set(preview["included"]) == set(by_id) == {t["id"] for t in block["tiles"]}
    assert all(i.startswith("keep-") for i in preview["included"])
    for d in preview["dropped"]:
        if d["series_label"] is None:
            assert d["tile_id"] not in text, d  # a dropped tile leaves no trace at all
        else:
            assert d["series_label"] not in text, d  # "Mood" / "Birth control" never appear
    assert "Birth control" not in text and str(private) not in text
    assert (
        ": 99999" not in text
        and "private-history.pdf" not in text
        and "Private retinopathy visit" not in text
    )
    assert attempted_private_decrypts == []
    for t in by_id.values():
        assert not ((t.get("series") or {}).get("omitted") or [])
        assert not ((t.get("compare") or {}).get("omitted") or [])


@pytest.mark.asyncio
@pytest.mark.parametrize("spelling", ["upper", "hex", "braces"])
async def test_private_refs_and_inactive_compare_anchors_never_egress(client, spelling):
    token, fid, me = await ctx(client, f"share-spelling-{spelling}@example.com")
    await enable_flag("hub_builder")
    private = await add_supplement(client, token, fid, me, "Private medicine", private=True)
    key = {"upper": str(private).upper(), "hex": private.hex, "braces": "{" + str(private) + "}"}[
        spelling
    ]
    hub = await make_hub(
        client,
        token,
        fid,
        me,
        [
            {
                "id": "gone",
                "kind": "stat",
                "ref": {"domain": "supplement", "key": key},
                "stat": "mean",
            },
            {
                "id": "keep",
                "kind": "compare",
                "mode": "previous_period",
                "refs": [{"domain": "measurement", "key": "weight"}],
                "supplement_id": str(private),
                "edge": "start",
                "days": 7,
            },
        ],
    )
    preview = (
        await client.get(f"/families/{fid}/hubs/{hub['id']}/share-preview", headers=auth(token))
    ).json()
    assert preview["included"] == ["keep"]
    assert preview["tiles"][0]["supplement_id"] is None
    link = (await mint(client, token, fid, me, hub["id"], password_protect=False)).json()
    shared = await fetch_shared(client, link["token"], None)
    assert shared.status_code == 200
    block = shared.json()["hub"]
    assert [t["id"] for t in block["tiles"]] == ["keep"]
    assert block["tiles"][0]["supplement_id"] is None
    printed = await client.post(
        f"/families/{fid}/members/{me}/hub-data",
        json={"hub_id": hub["id"], "egress": True},
        headers=auth(token),
    )
    assert printed.status_code == 200
    assert [t["tile_id"] for t in printed.json()["tiles"]] == ["keep"]
    assert key not in shared.text + printed.text
    assert str(private) not in shared.text + printed.text


@pytest.mark.asyncio
async def test_private_hub_unlink_relink_and_revert_preserve_ancestry(client):
    token, fid, mid = await ctx(client, "a5-rebind@example.com")
    await enable_flag("hub_builder")
    record = await add_condition(client, token, fid, mid, "Asthma")
    hub = await make_hub(client, token, fid, mid, [], record_id=record)
    response = await client.patch(
        f"/families/{fid}/records/{record}",
        json={"exclude_from_processing": True},
        headers=auth(token),
    )
    assert response.status_code == 200, response.text
    response = await client.patch(
        f"/families/{fid}/records/{record}",
        json={"exclude_from_processing": False},
        headers=auth(token),
    )
    assert response.status_code == 200, response.text
    for source in (None, str(record)):
        response = await client.put(
            f"/families/{fid}/hubs/{hub['id']}",
            json={
                "version": hub["version"],
                "title": hub["title"],
                "tiles": [],
                "default_window": hub["default_window"],
                "record_id": source,
            },
            headers=auth(token),
        )
        assert response.status_code == 200, response.text
        hub = response.json()
        assert hub["inherited_private"] is True
        assert (await mint(client, token, fid, mid, hub["id"])).status_code == 409


@pytest.mark.asyncio
async def test_allowed_hub_egress_never_opens_a_restricted_sibling(client, monkeypatch):
    from app.models.hub import Hub
    from app.security.envelope import FamilyCipher

    token, fid, mid = await ctx(client, "a5-sibling@example.com")
    await enable_flag("hub_builder")
    record = await add_condition(client, token, fid, mid, "Asthma", private=True)
    restricted = await make_hub(client, token, fid, mid, [], record_id=record)
    assert (
        await client.patch(
            f"/families/{fid}/records/{record}",
            json={"exclude_from_processing": False},
            headers=auth(token),
        )
    ).status_code == 200
    allowed = await make_hub(client, token, fid, mid, [], record_id=record)
    async with db.SessionLocal() as session:
        forbidden = (await session.get(Hub, uuid.UUID(restricted["id"]))).payload_ciphertext
    original = FamilyCipher.decrypt_str

    def guard(self, value, **kwargs):
        assert value != forbidden, "restricted sibling decrypted during permitted egress"
        return original(self, value, **kwargs)

    monkeypatch.setattr(FamilyCipher, "decrypt_str", guard)
    shared = await mint(client, token, fid, mid, allowed["id"], password_protect=False)
    assert shared.status_code == 201, shared.text
    response = await report_content(client, shared.json()["token"])
    assert response.status_code == 200, response.text
    assert response.json()["hub"]["title"] == "Clinic view"
    response = await client.post(
        f"/families/{fid}/members/{mid}/hub-data",
        json={"hub_id": allowed["id"], "egress": True},
        headers=auth(token),
    )
    assert response.status_code == 200, response.text


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_hub_write_lifecycle_preserves_restricted_layout(client):
    token, fid, mid = await ctx(client, "a5-lifecycle@example.com")
    await enable_flag("hub_builder")
    record = await add_condition(client, token, fid, mid, "Asthma", private=True)
    virtual = (await client.get(f"/families/{fid}/hubs/r:{record}:0", headers=auth(token))).json()
    response = await client.put(
        f"/families/{fid}/hubs/{virtual['id']}",
        json={
            "version": virtual["version"],
            "title": "Clinic view",
            "tiles": [],
            "default_window": virtual["default_window"],
        },
        headers=auth(token),
    )
    assert response.status_code == 200, response.text
    saved = response.json()
    for action in ("hide", "unhide"):
        response = await client.post(
            f"/families/{fid}/hubs/{saved['id']}/{action}", headers=auth(token)
        )
        assert response.status_code == 200, response.text
        assert response.json()["inherited_private"] is True
    response = await client.patch(
        f"/families/{fid}/records/{record}",
        json={"exclude_from_processing": False},
        headers=auth(token),
    )
    assert response.status_code == 200, response.text
    response = await client.delete(
        f"/families/{fid}/hubs/{saved['id']}?revert=true", headers=auth(token)
    )
    assert response.status_code == 204, response.text
    restored = (await client.get(f"/families/{fid}/hubs/{saved['id']}", headers=auth(token))).json()
    assert restored["inherited_private"] is True and not restored["customized"]
    headers = {**auth(token), "Idempotency-Key": "a5-private-fork-1234"}
    bodies = []
    for _ in range(2):
        response = await client.post(
            f"/families/{fid}/members/{mid}/hubs",
            json={"mode": "fork", "from_hub_id": saved["id"]},
            headers=headers,
        )
        assert response.status_code == 201, response.text
        bodies.append(response.json())
    assert bodies[0] == bodies[1] and bodies[0]["inherited_private"] is True
    assert (await mint(client, token, fid, mid, bodies[0]["id"])).status_code == 409


async def test_sleep_hub_print_and_shared_link_keep_unknown_asleep_and_drop_notes(client):
    from tests.test_sleep import _night

    token, fid, me = await ctx(client, "sleep-hub-egress@example.com")
    await enable_flag("hub_builder")
    created = await client.post(
        f"/families/{fid}/sleep-entries",
        headers=auth(token),
        # `_night` dates from the real clock; the hub's window ends on the frozen NOW.
        json=_night(
            str(me),
            offset=(NOW.date() - datetime.date.today()).days,
            journal="Private sleep note",
            latency_min=60,
            awakenings=4,
            synced_night_of="2001-02-03",
        ),
    )
    assert created.status_code == 201, created.text
    assert created.json()["synced_night_of"] == "2001-02-03"
    hub = await make_hub(client, token, fid, me, [{"id": "sleep", "kind": "sleep"}])
    printed = await client.post(
        f"/families/{fid}/members/{me}/hub-data",
        headers=auth(token),
        json={"hub_id": hub["id"], "egress": True, "tz": "UTC"},
    )
    assert printed.status_code == 200, printed.text
    row = printed.json()["tiles"][0]["sleep_entries"][0]
    assert (row["duration_basis"], row["duration_min"], row["in_bed_min"]) == ("unknown", None, 480)
    assert row["journal"] is None and "Private sleep note" not in printed.text
    assert "2001-02-03" not in printed.text
    minted = await mint(client, token, fid, me, hub["id"])
    assert minted.status_code == 201, minted.text
    link = minted.json()
    shared = await fetch_shared(client, link_token(link["url"]), link["password"])
    assert shared.status_code == 200, shared.text
    assert "no-store" in shared.headers["cache-control"]
    assert "Private sleep note" not in shared.text and "2001-02-03" not in shared.text
    assert shared.json()["hub"]["data"]["tiles"][0]["sleep_entries"][0]["duration_min"] is None
