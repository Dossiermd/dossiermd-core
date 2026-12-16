"""Hub layout CRUD + virtual template hubs."""

from __future__ import annotations

import datetime
import uuid

import pytest
from sqlalchemy import func, select

import app.db as db
from app.models.family import Role
from app.models.hub import Hub
from app.models.idempotency import IdempotencyKey
from app.services import questionnaire_catalog as qcatalog
from tests.hub_helpers import (
    add_condition,
    add_login,
    add_supplement,
    auth,
    ctx,
    enable_flag,
    hub_data,
    stat_tile,
)
from tests.quota_cases import legacy_create_unit


@pytest.mark.asyncio
async def test_matched_condition_lists_a_virtual_hub(client):
    token, fid, me = await ctx(client, "hub-list@example.com")
    rec = await add_condition(client, token, fid, me, "Type 2 diabetes", "E11.9")
    await add_condition(client, token, fid, me, "Broken toe")
    r = await client.get(f"/families/{fid}/members/{me}/hubs", headers=auth(token))
    assert r.status_code == 200, r.text
    hubs = r.json()
    assert len(hubs) == 1
    h = hubs[0]
    assert h["id"] == f"r:{rec}:0"
    assert h["is_virtual"] is True and h["customized"] is False and h["hidden"] is False
    assert h["record_id"] == str(rec)
    assert h["title"] == "Diabetes — Type 2 diabetes"
    # 14 tiles, plus one per catalog instrument tied to the diabetes template.
    expected = 14 + sum("diabetes" in q.hub_templates for q in qcatalog.CATALOG.values())
    assert h["tile_count"] == expected and h["template_key"] == "diabetes"


@pytest.mark.asyncio
async def test_ended_condition_has_no_virtual_hub(client):
    token, fid, me = await ctx(client, "hub-ended@example.com")
    await add_condition(client, token, fid, me, "Asthma", ended_on="2024-01-01")
    r = await client.get(f"/families/{fid}/members/{me}/hubs", headers=auth(token))
    assert r.json() == []


@pytest.mark.asyncio
async def test_open_virtual_hub_expands_the_template(client):
    token, fid, me = await ctx(client, "hub-open@example.com")
    rec = await add_condition(client, token, fid, me, "Asthma")
    r = await client.get(f"/families/{fid}/hubs/r:{rec}:0", headers=auth(token))
    assert r.status_code == 200, r.text
    hub = r.json()
    assert hub["template_key"] == "asthma"
    assert hub["version"] == 0
    assert hub["default_window"] == {"preset": "90d", "start": None, "end": None}
    assert [t["kind"] for t in hub["tiles"]][:2] == ["chart", "medications"]


@pytest.mark.asyncio
async def test_bare_record_id_resolves_to_its_virtual_hub(client):
    token, fid, me = await ctx(client, "hub-legacy@example.com")
    rec = await add_condition(client, token, fid, me, "Epilepsy")
    r = await client.get(f"/families/{fid}/hubs/{rec}", headers=auth(token))
    assert r.status_code == 200
    assert r.json()["id"] == f"r:{rec}:0"


@pytest.mark.asyncio
async def test_unknown_or_foreign_hub_ids_404(client):
    token, fid, me = await ctx(client, "hub-404@example.com")
    other_token, other_fid, other_me = await ctx(client, "hub-404b@example.com")
    foreign = await add_condition(client, other_token, other_fid, other_me, "Asthma")
    for hub_id in (f"r:{foreign}:0", str(uuid.uuid4()), "r:not-a-uuid:0", f"r:{foreign}:7"):
        r = await client.get(f"/families/{fid}/hubs/{hub_id}", headers=auth(token))
        assert r.status_code == 404, hub_id


async def _builder(client, email: str):
    token, fid, me = await ctx(client, email)
    await enable_flag("hub_builder")
    return token, fid, me


@pytest.mark.parametrize("mode", ["blank", "template", "fork"])
@pytest.mark.asyncio
async def test_create_replay_returns_the_full_original_hub_and_adds_none(client, mode):
    token, fid, me = await _builder(client, f"hub-idem-{mode}@example.com")
    url = f"/families/{fid}/members/{me}/hubs"
    key = f"hub-create-{mode}-0001"
    headers = {**auth(token), "Idempotency-Key": key}
    body = {"mode": mode, "title": "My breathing"}
    if mode == "template":
        body["template_key"] = "asthma"
    elif mode == "fork":
        record_id = await add_condition(client, token, fid, me, "Asthma")
        body["from_hub_id"] = f"r:{record_id}:0"

    first = await client.post(url, json=body, headers=headers)
    assert first.status_code == 201, first.text
    replay = await client.post(url, json=body, headers=headers)
    assert replay.status_code == 201, replay.text
    assert replay.json() == first.json()
    assert replay.json()["title"] == "My breathing"
    async with db.SessionLocal() as s:
        assert (
            await s.execute(select(func.count()).select_from(Hub).where(Hub.family_id == fid))
        ).scalar_one() == 1
        receipt = (
            await s.execute(select(IdempotencyKey).where(IdempotencyKey.key == key))
        ).scalar_one()
        assert receipt.endpoint == f"hub:{fid.hex}"
        assert receipt.resource_id == uuid.UUID(first.json()["id"])


@pytest.mark.asyncio
async def test_create_replay_answers_at_the_hub_limit(client, monkeypatch):
    import app.services.hubs.validate as validation

    monkeypatch.setattr(validation, "MAX_HUBS_PER_MEMBER", 1)
    token, fid, me = await _builder(client, "hub-idem-quota@example.com")
    url = f"/families/{fid}/members/{me}/hubs"
    body = {"mode": "blank", "title": "My energy"}
    headers = {**auth(token), "Idempotency-Key": "hub-quota-key-0001"}
    first = await client.post(url, json=body, headers=headers)
    assert first.status_code == 201, first.text
    replay = await client.post(url, json=body, headers=headers)
    assert replay.status_code == 201, replay.text
    assert replay.json() == first.json()
    fresh = await client.post(
        url, json=body, headers={**auth(token), "Idempotency-Key": "hub-quota-key-0002"}
    )
    assert fresh.status_code == 422 and fresh.json()["detail"]["code"] == "hub_limit"


@pytest.mark.asyncio
async def test_refused_create_does_not_consume_the_hub_key(client):
    token, fid, me = await _builder(client, "hub-idem-refused@example.com")
    url = f"/families/{fid}/members/{me}/hubs"
    headers = {**auth(token), "Idempotency-Key": "hub-refused-key-0001"}
    refused = await client.post(
        url, json={"mode": "template", "template_key": "unknown-template"}, headers=headers
    )
    assert refused.status_code == 422, refused.text
    async with db.SessionLocal() as s:
        assert (
            await s.execute(
                select(func.count())
                .select_from(IdempotencyKey)
                .where(IdempotencyKey.key == "hub-refused-key-0001")
            )
        ).scalar_one() == 0
    accepted = await client.post(url, json={"mode": "blank", "title": "My energy"}, headers=headers)
    assert accepted.status_code == 201, accepted.text


@pytest.mark.asyncio
async def test_hub_key_reuse_in_another_family_conflicts(client):
    token, fid, me = await _builder(client, "hub-idem-family@example.com")
    headers = {**auth(token), "Idempotency-Key": "hub-family-key-0001"}
    body = {"mode": "blank", "title": "My energy"}
    first = await client.post(f"/families/{fid}/members/{me}/hubs", json=body, headers=headers)
    assert first.status_code == 201, first.text
    second_family = await legacy_create_unit(
        client,
        "/units",
        json={"name": "Second", "password": "correct horse battery staple"},
        headers=auth(token),
    )
    assert second_family.status_code == 201, second_family.text
    other_fid = second_family.json()["id"]
    member = await client.post(
        f"/families/{other_fid}/members",
        json={"display_name": "Second person"},
        headers=auth(token),
    )
    assert member.status_code == 201, member.text
    cross_family = await client.post(
        f"/families/{other_fid}/members/{member.json()['id']}/hubs", json=body, headers=headers
    )
    assert cross_family.status_code == 409, cross_family.text
    async with db.SessionLocal() as s:
        assert (
            await s.execute(
                select(func.count()).select_from(Hub).where(Hub.family_id == uuid.UUID(other_fid))
            )
        ).scalar_one() == 0


@pytest.mark.asyncio
async def test_create_requires_hub_builder(client):
    token, fid, me = await ctx(client, "hub-noflag@example.com")
    r = await client.post(
        f"/families/{fid}/members/{me}/hubs",
        json={"mode": "blank", "title": "My energy"},
        headers=auth(token),
    )
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_create_blank_template_and_fork(client):
    token, fid, me = await _builder(client, "hub-create@example.com")
    base = f"/families/{fid}/members/{me}/hubs"
    blank = await client.post(
        base, json={"mode": "blank", "title": "My energy"}, headers=auth(token)
    )
    assert blank.status_code == 201, blank.text
    assert blank.json()["tiles"] == [] and blank.json()["customized"] is True
    assert blank.json()["version"] == 1

    rec = await add_condition(client, token, fid, me, "Asthma")
    tpl = await client.post(
        base,
        json={"mode": "template", "template_key": "asthma", "record_id": str(rec)},
        headers=auth(token),
    )
    assert tpl.status_code == 201, tpl.text
    assert tpl.json()["customized"] is False and tpl.json()["template_key"] == "asthma"
    listed = (await client.get(base, headers=auth(token))).json()
    # The template row SHADOWS the virtual hub for the same (record, template).
    assert [h["is_virtual"] for h in listed] == [False, False]

    fork = await client.post(
        base, json={"mode": "fork", "from_hub_id": tpl.json()["id"]}, headers=auth(token)
    )
    assert fork.status_code == 201
    assert fork.json()["title"].endswith("(copy)") and fork.json()["customized"] is True
    assert len(fork.json()["tiles"]) == len(tpl.json()["tiles"])


@pytest.mark.asyncio
async def test_create_rejects_foreign_references(client):
    token, fid, me = await _builder(client, "hub-idor@example.com")
    other_token, other_fid, other_me = await ctx(client, "hub-idor-b@example.com")
    foreign = await add_supplement(client, other_token, other_fid, other_me, "Iron")
    tile = {
        "id": "a",
        "kind": "adherence",
        "supplement_ids": [str(foreign)],
    }
    rec = await add_condition(client, token, fid, me, "Asthma")
    hub = (
        await client.post(
            f"/families/{fid}/members/{me}/hubs",
            json={"mode": "template", "template_key": "asthma", "record_id": str(rec)},
            headers=auth(token),
        )
    ).json()
    r = await client.put(
        f"/families/{fid}/hubs/{hub['id']}",
        json={
            "version": hub["version"],
            "title": "x",
            "default_window": {"preset": "30d"},
            "tiles": [
                tile,
                {"id": "c", "kind": "chart", "ref": {"domain": "sleep", "key": "night"}},
            ],
        },
        headers=auth(token),
    )
    assert r.status_code == 422
    detail = r.json()["detail"]
    assert detail["code"] == "hub_invalid_reference"
    assert set(detail["tiles"]) == {"a", "c"}


@pytest.mark.asyncio
async def test_hub_quota_and_payload_size(client, monkeypatch):
    import app.services.hubs.validate as v

    token, fid, me = await _builder(client, "hub-limits@example.com")
    base = f"/families/{fid}/members/{me}/hubs"
    monkeypatch.setattr(v, "MAX_HUBS_PER_MEMBER", 2)
    for i in range(2):
        r = await client.post(base, json={"mode": "blank", "title": f"H{i}"}, headers=auth(token))
        assert r.status_code == 201
    r = await client.post(base, json={"mode": "blank", "title": "H3"}, headers=auth(token))
    assert r.status_code == 422 and r.json()["detail"]["code"] == "hub_limit"

    monkeypatch.setattr(v, "MAX_HUBS_PER_MEMBER", 50)
    monkeypatch.setattr(v, "MAX_PAYLOAD_BYTES", 300)
    hub = (await client.get(base, headers=auth(token))).json()[0]
    r = await client.put(
        f"/families/{fid}/hubs/{hub['id']}",
        json={
            "version": 1,
            "title": "Big",
            "default_window": {"preset": "90d"},
            "tiles": [{"id": "n", "kind": "note", "text": "x" * 400}],
        },
        headers=auth(token),
    )
    assert r.status_code == 422 and r.json()["detail"]["code"] == "hub_payload_too_large"


@pytest.mark.asyncio
async def test_every_template_layout_passes_write_validation(client):
    import app.db as db
    from app.services.hubs.templates import CONDITION_HUBS, default_tiles
    from app.services.hubs.validate import tile_ref_errors

    _token, fid, me = await ctx(client, "hub-tplvalid@example.com")
    async with db.SessionLocal() as s:
        for t in CONDITION_HUBS:
            assert await tile_ref_errors(s, fid, me, default_tiles(t)) == {}, t.key


@pytest.mark.asyncio
async def test_update_version_conflict_returns_current_layout(client):
    token, fid, me = await _builder(client, "hub-409@example.com")
    hub = (
        await client.post(
            f"/families/{fid}/members/{me}/hubs",
            json={"mode": "blank", "title": "Energy"},
            headers=auth(token),
        )
    ).json()
    url = f"/families/{fid}/hubs/{hub['id']}"
    body = {
        "version": 1,
        "title": "Energy v2",
        "default_window": {"preset": "30d"},
        "tiles": [stat_tile("s1", "weight")],
    }
    ok = await client.put(url, json=body, headers=auth(token))
    assert ok.status_code == 200, ok.text
    assert ok.json()["version"] == 2 and ok.json()["tiles"][0]["id"] == "s1"
    stale = await client.put(url, json=body | {"title": "Mine"}, headers=auth(token))
    assert stale.status_code == 409
    detail = stale.json()["detail"]
    assert set(detail) == {"code", "current"} and detail["code"] == "hub_version_conflict"
    assert detail["current"]["title"] == "Energy v2" and detail["current"]["version"] == 2


@pytest.mark.asyncio
async def test_saving_a_virtual_hub_creates_a_customised_row(client):
    token, fid, me = await _builder(client, "hub-custom@example.com")
    rec = await add_condition(client, token, fid, me, "Asthma")
    vid = f"r:{rec}:0"
    virtual = (await client.get(f"/families/{fid}/hubs/{vid}", headers=auth(token))).json()
    r = await client.put(
        f"/families/{fid}/hubs/{vid}",
        json={
            "version": 0,
            "title": "My asthma",
            "default_window": virtual["default_window"],
            "tiles": virtual["tiles"][:2],
        },
        headers=auth(token),
    )
    assert r.status_code == 200, r.text
    row = r.json()
    assert row["is_virtual"] is False and row["customized"] is True
    assert uuid.UUID(row["id"]) and row["id"] != vid  # the client swaps its route in place
    assert row["record_id"] == str(rec) and row["template_key"] == "asthma"
    # The virtual id now opens the row.
    again = (await client.get(f"/families/{fid}/hubs/{vid}", headers=auth(token))).json()
    assert again["id"] == row["id"]


@pytest.mark.asyncio
async def test_delete_customised_template_reverts_to_virtual(client):
    token, fid, me = await _builder(client, "hub-revert@example.com")
    rec = await add_condition(client, token, fid, me, "Asthma")
    vid = f"r:{rec}:0"
    virtual = (await client.get(f"/families/{fid}/hubs/{vid}", headers=auth(token))).json()
    row = (
        await client.put(
            f"/families/{fid}/hubs/{vid}",
            json={
                "version": 0,
                "title": "Mine",
                "default_window": virtual["default_window"],
                "tiles": [],
            },
            headers=auth(token),
        )
    ).json()
    assert (
        await client.delete(f"/families/{fid}/hubs/{row['id']}", headers=auth(token))
    ).status_code == 204
    listed = (await client.get(f"/families/{fid}/members/{me}/hubs", headers=auth(token))).json()
    assert [h["id"] for h in listed] == [vid]
    r = await client.delete(f"/families/{fid}/hubs/{vid}", headers=auth(token))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "hub_is_virtual"


@pytest.mark.asyncio
async def test_hide_and_unhide_a_template_hub(client):
    token, fid, me = await ctx(client, "hub-hide@example.com")  # no hub_builder needed
    rec = await add_condition(client, token, fid, me, "Epilepsy")
    vid = f"r:{rec}:0"
    hidden = await client.post(f"/families/{fid}/hubs/{vid}/hide", headers=auth(token))
    assert hidden.status_code == 200, hidden.text
    assert hidden.json()["hidden"] is True and hidden.json()["is_virtual"] is False
    listed = (await client.get(f"/families/{fid}/members/{me}/hubs", headers=auth(token))).json()
    assert [(h["hidden"], h["is_virtual"]) for h in listed] == [(True, False)]
    shown = await client.post(
        f"/families/{fid}/hubs/{hidden.json()['id']}/unhide", headers=auth(token)
    )
    assert shown.status_code == 200
    body = shown.json()
    assert (body["id"], body["hidden"], body["is_virtual"]) == (vid, False, True)


@pytest.mark.asyncio
async def test_viewer_cannot_write_hubs(client):
    token, fid, me = await _builder(client, "hub-viewer-owner@example.com")
    viewer = await add_login(client, fid, "hub-viewer@example.com", Role.viewer)
    rec = await add_condition(client, token, fid, me, "Asthma")
    assert (
        await client.get(f"/families/{fid}/members/{me}/hubs", headers=auth(viewer))
    ).status_code == 200
    for method, path, body in (
        ("post", f"/families/{fid}/members/{me}/hubs", {"mode": "blank", "title": "x"}),
        ("post", f"/families/{fid}/hubs/r:{rec}:0/hide", None),
        ("delete", f"/families/{fid}/hubs/r:{rec}:0", None),
    ):
        r = await client.request(method.upper(), path, json=body, headers=auth(viewer))
        assert r.status_code == 404, path  # A4 write authority is anti-enumerating.


@pytest.mark.asyncio
async def test_favourites_accept_hub_ids_and_legacy_record_ids(client):
    token, fid, me = await ctx(client, "hub-fav@example.com")
    rec = await add_condition(client, token, fid, me, "Asthma")
    favs = [f"r:{rec}:0", str(rec)]
    r = await client.patch("/me", json={"favorite_hubs": favs}, headers=auth(token))
    assert r.status_code == 200 and r.json()["favorite_hubs"] == favs
    for hub_id in favs:
        got = await client.get(f"/families/{fid}/hubs/{hub_id}", headers=auth(token))
        assert got.status_code == 200 and got.json()["id"] == f"r:{rec}:0"


@pytest.mark.asyncio
async def test_hide_virtual_hub_obeys_hub_quota(client, monkeypatch):
    import app.services.hubs.validate as validation

    token, fid, me = await _builder(client, "hub-hide-quota@example.com")
    await client.post(
        f"/families/{fid}/members/{me}/hubs",
        json={"mode": "blank", "title": "Energy"},
        headers=auth(token),
    )
    rec = await add_condition(client, token, fid, me, "Asthma")
    monkeypatch.setattr(validation, "MAX_HUBS_PER_MEMBER", 1)
    response = await client.post(f"/families/{fid}/hubs/r:{rec}:0/hide", headers=auth(token))
    assert response.status_code == 422 and response.json()["detail"]["code"] == "hub_limit"


@pytest.mark.asyncio
async def test_unhide_retains_layout_when_condition_has_ended(client):
    token, fid, me = await ctx(client, "hub-unhide-ended@example.com")
    rec = await add_condition(client, token, fid, me, "Asthma")
    hidden = await client.post(f"/families/{fid}/hubs/r:{rec}:0/hide", headers=auth(token))
    assert hidden.status_code == 200, hidden.text
    ended = await client.patch(
        f"/families/{fid}/records/{rec}",
        json={"ended_on": "2026-01-01"},
        headers=auth(token),
    )
    assert ended.status_code == 200, ended.text
    shown = await client.post(
        f"/families/{fid}/hubs/{hidden.json()['id']}/unhide",
        headers=auth(token),
    )
    assert shown.status_code == 200, shown.text
    assert shown.json()["id"] == hidden.json()["id"] and shown.json()["hidden"] is False


@pytest.mark.asyncio
async def test_nutrition_stat_and_chart_carry_food_only_metadata(client):
    # A nutrition stat's mean is a goal summary; its metadata keeps the original
    # daily food totals. Non-nutrition payloads keep the field null.
    token, fid, me = await ctx(client, "hub-nutrient-meta@example.com")
    today = datetime.date.today()
    for offset, vitamin_d in ((1, 5000), (2, 0)):
        r = await client.post(
            f"/families/{fid}/food-entries",
            json={
                "member_id": str(me),
                "logged_on": (today - datetime.timedelta(days=offset)).isoformat(),
                "meal": "breakfast",
                "name": "Fortified cereal",
                "nutrients": {"vitamin_d_iu": vitamin_d},
            },
            headers=auth(token),
        )
        assert r.status_code == 201, r.text
    ref = {"domain": "nutrition", "key": "vitamin_d_iu"}
    tiles = await hub_data(
        client,
        token,
        fid,
        me,
        [
            {"id": "s", "kind": "stat", "ref": ref, "stat": "mean"},
            {"id": "c", "kind": "overlay", "series": [{"ref": ref}]},
            {"id": "sleep", "kind": "chart", "ref": {"domain": "sleep", "key": "night"}},
        ],
        window={"preset": "30d"},
    )
    stat = tiles["s"]["stat"]
    assert stat["value"] == 2500
    meta = stat["nutrient_interpretation"]
    assert meta["basis"] == "food_only"
    assert max(d["nutrients"]["vitamin_d_iu"] for d in meta["days"]) == 5000
    assert tiles["c"]["status"] == "ok", tiles["c"]
    chart = tiles["c"]["series"]["series"][0]
    assert chart["nutrient_interpretation"]["days"] == meta["days"]
    for other in (tiles["sleep"].get("series") or {}).get("series", []):
        assert other["nutrient_interpretation"] is None
