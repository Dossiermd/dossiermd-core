"""Hubs in the portable archive."""

from __future__ import annotations

import datetime
import io
import json
import uuid
import zipfile

import pytest

import app.db as db
from app.backup.archive import create_backup_archive, restore_backup_archive
from app.models.hub import Hub
from app.schemas.hubs import (
    HubDataOut,
    HubOut,
    ResolvedWindow,
    SeriesData,
    SeriesPayload,
    SeriesPoint,
    SeriesRef,
    TileResult,
)
from app.security.boundary import open_family_cipher
from app.security.principal import Principal
from app.services.hubs.archive import (
    HUB_DATA_KEY,
    VIEWER_WINDOWS,
    build_hub_data,
    cap_points,
    remap_tiles,
)
from app.services.hubs.store import decrypt_payload
from tests.account_acceptance import valid_acceptance
from tests.hub_helpers import add_condition, add_supplement, auth, ctx, enable_flag
from tests.recent_auth_cases import proof_headers
from tests.restore_helpers import replay_restored, restore_in_scope
from tests.test_viewer_emit import shard_payload


def test_remap_tiles_rewrites_every_supplement_reference():
    old, new = str(uuid.uuid4()), uuid.uuid4()
    lost = str(uuid.uuid4())
    tiles = [
        {"id": "a", "kind": "adherence", "supplement_ids": [old, lost]},
        {
            "id": "o",
            "kind": "overlay",
            "series": [{"ref": {"domain": "supplement", "key": old.upper()}}],
        },
        {
            "id": "c",
            "kind": "compare",
            "refs": [{"domain": "supplement", "key": uuid.UUID(old).hex}],
            "mode": "regimen_change",
            "supplement_id": old,
            "edge": "start",
            "days": 7,
        },
        {"id": "s", "kind": "stat", "ref": {"domain": "measurement", "key": "weight"}},
    ]
    out = remap_tiles(tiles, {old: new})
    assert out[0]["supplement_ids"][0] == str(new)
    assert out[0]["supplement_ids"][1] not in (lost, str(new))  # a tombstone, never the source id
    assert out[1]["series"][0]["ref"]["key"] == str(new)
    assert out[2]["refs"][0]["key"] == str(new) and out[2]["supplement_id"] == str(new)
    assert out[3] == tiles[3]
    assert tiles[0]["supplement_ids"] == [old, lost]  # input untouched


@pytest.mark.asyncio
async def test_archive_round_trip_remaps_tile_ids(client):
    token, fid, me = await ctx(client, "arch-src@example.com")
    await enable_flag("hub_builder")
    rec = await add_condition(client, token, fid, me, "Asthma")
    sid = await add_supplement(client, token, fid, me, "Salbutamol", kind="medication")
    hub = (
        await client.post(
            f"/families/{fid}/members/{me}/hubs",
            json={"mode": "blank", "title": "My asthma", "record_id": str(rec)},
            headers=auth(token),
        )
    ).json()
    r = await client.put(
        f"/families/{fid}/hubs/{hub['id']}",
        json={
            "version": 1,
            "title": "My asthma",
            "default_window": {"preset": "90d"},
            "tiles": [
                {"id": "a", "kind": "adherence", "supplement_ids": [str(sid)]},
                {"id": "n", "kind": "note", "text": "Peak flow before bed"},
            ],
        },
        headers=auth(token),
    )
    assert r.status_code == 200, r.text
    archive = (
        await client.get(
            f"/families/{fid}/archive", headers=await proof_headers(client, auth(token), fid)
        )
    ).content
    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        rows = json.loads(z.read("data/hubs.json"))
        assert [h["title"] for h in rows] == [
            "My asthma"
        ]  # real rows only — the virtual hub is re-derived
        assert json.loads(z.read("manifest.json"))["counts"]["hubs"] == 1

    token2, fid2, me2 = await ctx(client, "arch-dst@example.com")
    imp = await client.post(
        f"/families/{fid2}/archive/import",
        files={"file": ("a.zip", archive, "application/zip")},
        headers=auth(token2),
    )
    assert imp.status_code == 200, imp.text
    assert imp.json()["counts"]["hubs"] == 1
    members = (await client.get(f"/families/{fid2}/members", headers=auth(token2))).json()
    imported_me = next(m["id"] for m in members if m["display_name"] == "arch-src")
    listed = (
        await client.get(f"/families/{fid2}/members/{imported_me}/hubs", headers=auth(token2))
    ).json()
    row = next(h for h in listed if not h["is_virtual"])
    full = (await client.get(f"/families/{fid2}/hubs/{row['id']}", headers=auth(token2))).json()
    new_supps = (
        await client.get(
            f"/families/{fid2}/supplements?member_id={imported_me}", headers=auth(token2)
        )
    ).json()
    assert full["tiles"][0]["supplement_ids"] == [new_supps[0]["id"]] != [str(sid)]
    assert full["record_id"] is not None and full["record_id"] != str(rec)
    assert full["tiles"][1]["text"] == "Peak flow before bed"


def test_cap_points_keeps_extremes_and_the_limit():
    t0 = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
    pts = [SeriesPoint(t=t0 + datetime.timedelta(hours=i), v=float(i % 97)) for i in range(5000)]
    pts[2345] = SeriesPoint(t=pts[2345].t, v=999.0)
    pts[3456] = SeriesPoint(t=pts[3456].t, v=0, v2=160)
    pts[4567] = SeriesPoint(t=pts[4567].t, v=0, lo=-120, hi=230)
    win = ResolvedWindow(start=t0, end=t0)
    data = HubDataOut(
        window=win,
        tz="UTC",
        generated_at=t0,
        tiles=[
            TileResult(
                tile_id="c",
                kind="chart",
                status="ok",
                window=win,
                series=SeriesData(
                    series=[
                        SeriesPayload(
                            ref=SeriesRef(domain="measurement", key="weight"),
                            label="Weight",
                            grain="raw",
                            points=pts,
                        )
                    ]
                ),
            )
        ],
    )
    capped = cap_points(data).tiles[0].series.series[0].points
    assert len(capped) <= 500 and 999.0 in [p.v for p in capped]
    assert capped[0].t == pts[0].t and capped[-1].t == pts[-1].t
    assert any(p.v2 == 160 for p in capped)
    assert any(p.lo == -120 and p.hi == 230 for p in capped)


@pytest.mark.asyncio
async def test_archive_ships_hub_data_for_every_visible_hub(client):
    token, fid, me = await ctx(client, "arch-view@example.com")
    assert (
        await client.patch("/me", json={"timezone": "Asia/Tokyo"}, headers=auth(token))
    ).status_code == 200
    rec = await add_condition(client, token, fid, me, "Epilepsy")
    archive = (
        await client.get(
            f"/families/{fid}/archive", headers=await proof_headers(client, auth(token), fid)
        )
    ).content
    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        assert "data/hub_data.json" not in z.namelist()  # derived, never canonical
        boot = shard_payload(z.read("viewer/data/boot.js").decode(), "boot")
        entry = next(d for d in boot["datasets"] if d["key"] == HUB_DATA_KEY)
        rows = []
        for part, name in enumerate(entry["files"]):
            rows.extend(
                shard_payload(z.read(f"viewer/data/{name}").decode(), HUB_DATA_KEY, part)["rows"]
            )
    assert sorted(r["window"] for r in rows) == sorted(VIEWER_WINDOWS)
    assert {r["hub"]["id"] for r in rows} == {f"r:{rec}:0"}
    for r in rows:
        HubOut.model_validate(r["hub"])
        HubDataOut.model_validate(r["data"])
        assert r["data"]["tz"] == "Asia/Tokyo"  # the exporting user's zone
        assert {t["kind"] for t in r["data"]["tiles"]} >= {"medications", "episodes"}
        assert all(
            t["status"] != "client" for t in r["data"]["tiles"]
        )  # archive mode fills rich kinds


@pytest.mark.asyncio
async def test_hub_viewer_rows_and_favourites_follow_visibility_and_member_scope(client):
    from app.export.portable import build_portable_archive
    from tests.test_hub_share import make_hub

    token, fid, me = await ctx(client, "arch-hub-favs@example.com")
    user_id = (await client.get("/me", headers=auth(token))).json()["id"]
    await enable_flag("hub_builder")
    record = await add_condition(client, token, fid, me, "Asthma", private=True)
    virtual = f"r:{record}:0"
    private = await add_supplement(client, token, fid, me, "Private medicine", private=True)
    custom = await make_hub(
        client,
        token,
        fid,
        me,
        [
            {"id": "a", "kind": "adherence", "supplement_ids": [str(private)]},
        ],
    )
    hidden = await make_hub(client, token, fid, me, [{"id": "n", "kind": "note", "text": "hidden"}])
    assert (
        await client.post(f"/families/{fid}/hubs/{hidden['id']}/hide", headers=auth(token))
    ).status_code == 200
    other = (
        await client.post(
            f"/families/{fid}/members", json={"display_name": "Other"}, headers=auth(token)
        )
    ).json()
    other_hub = await make_hub(
        client, token, fid, other["id"], [{"id": "n", "kind": "note", "text": "other"}]
    )
    stale = str(uuid.uuid4())
    favorites = [custom["id"], virtual, hidden["id"], other_hub["id"], stale]
    assert (
        await client.patch("/me", json={"favorite_hubs": favorites}, headers=auth(token))
    ).status_code == 200
    # Full archive resolves real + virtual favourites, including complete private data.
    full = await client.get(
        f"/families/{fid}/archive", headers=await proof_headers(client, auth(token), fid)
    )
    assert full.status_code == 200, full.text
    with zipfile.ZipFile(io.BytesIO(full.content)) as z:
        boot = shard_payload(z.read("viewer/data/boot.js").decode(), "boot")
    assert set(boot["favorite_hub_titles"]) == {custom["id"], virtual, other_hub["id"]}
    async with db.SessionLocal() as s:
        scoped, _ = await build_portable_archive(
            s,
            fid,
            Principal.user(user_id),
            member_ids={me},
            now=datetime.datetime(2026, 10, 1, tzinfo=datetime.UTC),
        )
    with scoped, zipfile.ZipFile(scoped) as z:
        canonical = json.loads(z.read("data/hubs.json"))
        boot = shard_payload(z.read("viewer/data/boot.js").decode(), "boot")
        entry = next(d for d in boot["datasets"] if d["key"] == HUB_DATA_KEY)
        rows = [
            row
            for part, name in enumerate(entry["files"])
            for row in shard_payload(z.read(f"viewer/data/{name}").decode(), HUB_DATA_KEY, part)[
                "rows"
            ]
        ]
    assert {h["id"] for h in canonical} == {custom["id"], hidden["id"]}
    assert {row["hub"]["id"] for row in rows} == {custom["id"], virtual}
    assert {row["data"]["generated_at"] for row in rows} == {"2026-10-01T00:00:00Z"}
    for row in rows:
        if row["hub"]["id"] == custom["id"]:
            assert row["data"]["tiles"][0]["supplements"][0]["name"] == "Private medicine"


@pytest.mark.asyncio
async def test_hub_data_respects_archive_journal_rules(client):
    token, fid, me = await ctx(client, "arch-journal@example.com")
    await enable_flag("hub_builder")
    r = await client.put(
        f"/families/{fid}/journal-entries",
        json={
            "member_id": str(me),
            "entry_date": datetime.date.today().isoformat(),
            "mood": 3,
            "text": "private",
        },
        headers=auth(token),
    )
    assert r.status_code == 200
    hub = (
        await client.post(
            f"/families/{fid}/members/{me}/hubs",
            json={"mode": "blank", "title": "Mood"},
            headers=auth(token),
        )
    ).json()
    await client.put(
        f"/families/{fid}/hubs/{hub['id']}",
        json={
            "version": 1,
            "title": "Mood",
            "default_window": {"preset": "30d"},
            "tiles": [{"id": "m", "kind": "mood"}],
        },
        headers=auth(token),
    )
    async with db.SessionLocal() as s:
        async with open_family_cipher(s, fid, Principal.worker("export"), reason="test") as cipher:
            worker_rows = await build_hub_data(s, cipher, fid, [me], Principal.worker("export"))
            cli_rows = await build_hub_data(s, cipher, fid, [me], Principal.worker("cli"))
    worker_mood = worker_rows[0]["data"]["tiles"][0]
    assert (worker_mood["status"], worker_mood["reason"]) == ("forbidden", "journal_private")
    assert worker_mood["mood_points"] is None
    assert cli_rows[0]["data"]["tiles"][0]["mood_points"][0]["mood"] == 3


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "old,omit_source", [(False, False), (True, False), (False, True), (True, True)]
)
async def test_backup_restores_hubs_with_ids_preserved(
    client, db_session, monkeypatch, old, omit_source
):
    reg = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": "bk-hub@example.com",
            "password": "correct horse battery staple",
            "display_name": "bk",
            "family_name": "Unit",
            "country": "GB",
        },
    )
    body = reg.json()
    token, recovery = body["access_token"], body["recovery_code"]
    fid = uuid.UUID((await client.get("/me", headers=auth(token))).json()["units"][0]["id"])
    me = next(
        m["id"]
        for m in (await client.get(f"/families/{fid}/members", headers=auth(token))).json()
        if m["is_self"]
    )
    await enable_flag("hub_builder")
    hub = (
        await client.post(
            f"/families/{fid}/members/{me}/hubs",
            json={"mode": "blank", "title": "Backed up"},
            headers=auth(token),
        )
    ).json()
    source = await add_condition(client, token, fid, uuid.UUID(me), "Asthma", private=True)
    linked = (
        await client.post(
            f"/families/{fid}/members/{me}/hubs",
            json={"mode": "blank", "title": "Clinic view", "record_id": str(source)},
            headers=auth(token),
        )
    ).json()
    async with db.SessionLocal() as s:
        original = await s.get(Hub, uuid.UUID(linked["id"]))
        ciphertext = original.payload_ciphertext
        spool, _name = await create_backup_archive(s, fid, Principal.worker("backup"))
        await s.commit()
    blob = spool.read()
    spool.close()
    assert b"Backed up" not in blob  # ciphertext only
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert (
            next(r for r in manifest["tables"]["hubs"] if r["id"] == linked["id"])[
                "inherited_private"
            ]
            is True
        )
        if old:
            for item in manifest["tables"]["hubs"]:
                item.pop("inherited_private", None)
        if omit_source:
            manifest["tables"]["medical_records"] = []
            manifest["counts"]["medical_records"] = 0
        changed = io.BytesIO()
        with zipfile.ZipFile(changed, "w") as out:
            for name in archive.namelist():
                out.writestr(
                    name,
                    json.dumps(manifest).encode()
                    if name == "manifest.json"
                    else archive.read(name),
                )
    from app.security.kms import LocalKMS

    destination_kms = LocalKMS(b"\x07" * 32)
    monkeypatch.setattr("app.security.boundary.get_kms", lambda: destination_kms)
    restored = await restore_in_scope(
        restore_backup_archive,
        db_session,
        changed.getvalue(),
        recovery,
        Principal.worker("restore"),
    )
    await db_session.commit()
    assert restored == fid
    # The restored family stays fenced until the real replay verifies it.
    assert await replay_restored(db_session) == 1
    row = await db_session.get(Hub, uuid.UUID(hub["id"]))
    assert row is not None and row.created_by_user_id is None
    async with open_family_cipher(
        db_session, fid, Principal.worker("verify"), reason="verify"
    ) as cipher:
        assert decrypt_payload(cipher, row).title == "Backed up"
        assert row.inherited_private is old
        inherited = await db_session.get(Hub, uuid.UUID(linked["id"]))
        assert inherited.payload_ciphertext == ciphertext
        assert inherited.inherited_private is True
        assert (inherited.record_id is None) is omit_source
        assert decrypt_payload(cipher, inherited).title == "Clinic view"
    from app.services.hubs.egress import hub_blocked

    assert await hub_blocked(db_session, family_id=fid, hub_id=linked["id"])
    assert await hub_blocked(db_session, family_id=fid, hub_id=hub["id"]) is old
    await db_session.commit()
    # Restore grants no login authority. A separately provisioned destination owner
    # still cannot mint from the inherited layout through the actual mint service.
    from fastapi import HTTPException
    from sqlalchemy import func, select

    from app.models.family import Membership, Role
    from app.models.user import User
    from app.services.report_share import create_report_link

    assert await db_session.scalar(select(func.count()).select_from(Membership)) == 0
    owner = User(
        email="destination-owner@example.com", display_name="Owner", password_hash="unused"
    )
    db_session.add(owner)
    await db_session.flush()
    db_session.add(Membership(user_id=owner.id, family_id=fid, role=Role.owner))
    await db_session.commit()
    with pytest.raises(HTTPException) as refused:
        await create_report_link(
            db_session,
            family_id=fid,
            member_id=uuid.UUID(me),
            sections=[],
            expires_in_days=14,
            created_by_user_id=owner.id,
            principal=Principal.user(str(owner.id)),
            hub_ref=linked["id"],
        )
    assert refused.value.status_code == 409
    assert refused.value.detail["code"] == "private_source"


pytestmark = pytest.mark.usefixtures("host_restore_runner", "enforced_mode")  # reviewed mints
from tests.report_review_cases import enforced_mode  # noqa: E402, F401 — a fixture


@pytest.mark.asyncio
@pytest.mark.parametrize("old", [False, True])
@pytest.mark.parametrize("omit_source", [False, True])
async def test_hub_ancestry_survives_portable_round_trip(
    client, old, omit_source, frozen_app_clock
):
    from tests.test_hub_share import make_hub, mint

    token, fid, me = await ctx(client, "private-archive-source@example.com")
    await enable_flag("hub_builder")
    record = await add_condition(client, token, fid, me, "Asthma", private=True)
    await make_hub(
        client,
        token,
        fid,
        me,
        [{"id": "n", "kind": "note", "text": "Preserved note"}],
        record_id=record,
    )
    response = await client.get(
        f"/families/{fid}/archive", headers=await proof_headers(client, auth(token), fid)
    )
    assert response.status_code == 200, response.text
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(response.content)) as source, zipfile.ZipFile(out, "w") as dest:
        emitted = json.loads(source.read("data/hubs.json"))[0]
        assert emitted["inherited_private"] is True

        for name in source.namelist():
            content = source.read(name)
            if name == "data/hubs.json":
                rows = json.loads(content)
                for row in rows:
                    if old:
                        row.pop("inherited_private", None)
                    else:
                        # A supplied false cannot overrule a private or missing parent.
                        row["inherited_private"] = False
                content = json.dumps(rows).encode()
            if name == "manifest.json":
                manifest = json.loads(content)
                assert manifest["schema_version"] == 6
                if old:
                    manifest["schema_version"] = 3
                content = json.dumps(manifest).encode()
            if name == "data/records.json" and omit_source:
                content = b"[]"
            dest.writestr(name, content)
    other_token, other_fid, _ = await ctx(client, "private-archive-dest@example.com")
    response = await client.post(
        f"/families/{other_fid}/archive/import",
        files={"file": ("a.zip", out.getvalue(), "application/zip")},
        headers=auth(other_token),
    )
    assert response.status_code == 200, response.text
    async with db.SessionLocal() as session:
        from sqlalchemy import select

        row = await session.scalar(select(Hub).where(Hub.family_id == other_fid))
        assert row is not None
        identifier, member_id = row.id, row.member_id
    layout = await client.get(f"/families/{other_fid}/hubs/{identifier}", headers=auth(other_token))
    assert layout.status_code == 200, layout.text
    assert layout.json()["inherited_private"] is True
    assert layout.json()["title"] == "Clinic view"
    assert layout.json()["tiles"][0]["text"] == "Preserved note"
    response = await mint(client, other_token, other_fid, member_id, str(identifier))
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "private_source"


@pytest.mark.parametrize("value", [None, "false", 0, True, False])
def test_old_viewer_ancestry_is_conservative(value):
    from app.export.viewer import _adapt_hubs

    assert _adapt_hubs({"inherited_private": value})["inherited_private"] is (value is not False)
    assert _adapt_hubs({})["inherited_private"] is True
