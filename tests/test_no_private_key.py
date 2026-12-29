"""What a device without the private key gets: every list, less its private entries.

After a 72-hour recovery the owner's device holds the family's standard key only. It says so in
its grant (``no_private_key``), and a read then leaves private entries out and says that it did,
where a grant that merely omits the key is asked for it (428). These run on real grants.
"""

from __future__ import annotations

import datetime
import uuid

import pytest
from sqlalchemy import select

import app.db as db
from app.models import Base
from app.models.cycle import CycleLog
from app.models.hub import Hub
from app.security.boundary import open_family_cipher
from app.security.envelope import SLOT_PRIVATE, SLOT_STANDARD
from app.security.principal import Principal
from tests.device_transport import DeviceTransport
from tests.hub_helpers import (
    add_condition,
    add_supplement,
    auth,
    ctx,
    enable_flag,
    hub_data,
)
from tests.recent_auth_cases import proof_headers
from tests.test_damaged_days import FLIP_HEADER, _damage

TODAY = datetime.datetime.now(datetime.UTC).date()
OMITTED = "x-vault-private-omitted"


def _day(offset: int) -> str:
    return (TODAY + datetime.timedelta(days=offset)).isoformat()


@pytest.fixture
def keys(monkeypatch):
    """Sets what this test's devices send: "all", "standard" (the private key held back) or
    "none" (the device says it holds no private key)."""
    sends = {"now": "all"}
    grant = DeviceTransport._grant

    def sealed(request, device, family_id):
        held = device.bundle

        def bundle(family):
            keys = held(family)
            if sends["now"] != "all":
                keys.dk_private = keys.priv_vault_private_seed = None
                keys.no_private_key = sends["now"] == "none"
            return keys

        with monkeypatch.context() as patch:
            patch.setattr(device, "bundle", bundle)
            return grant(request, device, family_id)

    monkeypatch.setattr(DeviceTransport, "_grant", staticmethod(sealed))
    return lambda mode: sends.update(now=mode)


async def _seed(client, email: str):
    """One open and one private entry of every kind that has them."""
    token, fid, me = await ctx(client, email)
    for flag in ("hub_builder", "cycle", "pregnancy", "treatments", "genetics"):
        await enable_flag(flag)
    base = f"/families/{fid}"
    ids: dict[str, dict[bool, str]] = {}

    async def make(kind: str, private: bool, path: str, body: dict) -> None:
        r = await client.post(
            f"{base}/{path}",
            json={"member_id": str(me), "exclude_from_processing": private, **body},
            headers=auth(token),
        )
        assert r.status_code == 201, (kind, r.text)
        ids.setdefault(kind, {})[private] = r.json()["id"]

    for private in (False, True):
        word = "Hidden" if private else "Open"
        ids.setdefault("record", {})[private] = str(
            await add_condition(
                client, token, fid, me, "Endometriosis" if private else "Asthma", private=private
            )
        )
        ids.setdefault("supplement", {})[private] = str(
            await add_supplement(client, token, fid, me, f"{word} tablet", private=private)
        )
        panel = {
            "panel_type": "custom",
            "panel_name": f"{word} bloods",
            "collected_on": _day(-2),
            "results": [{"analyte": "hba1c", "value": 6 if private else 5, "unit": "%"}]
            + ([{"analyte": "secret", "value": 7, "unit": "%"}] if private else []),
        }
        await make("panel", private, "lab-panels", panel)
        await make(
            "cycle", private, "cycle-logs", {"logged_on": _day(-1 - private), "flow": "medium"}
        )
        await make(
            "treatment",
            private,
            "treatment-cycles",
            {"started_on": _day(-3), "cycle_length_days": 14, "regimen": f"{word} regimen"},
        )
        await make("variant", private, "genetic-variants", {"gene": "HFE" if private else "MTHFR"})
        await make(
            "event",
            private,
            "events",
            {
                "event_type": "appointment",
                "scheduled_for": _day(3),
                "title": f"{word} visit",
                "record_id": ids["record"][private],
            },
        )
        if private:  # an edit seals it as its private condition is
            edited = await client.patch(
                f"{base}/events/{ids['event'][True]}",
                json={"title": "Hidden visit"},
                headers=auth(token),
            )
            assert edited.status_code == 200, edited.text
        await make(
            "pregnancy", private, "pregnancies", {"last_period_date": _day(-30), "notes": word}
        )
        ended = await client.patch(
            f"{base}/pregnancies/{ids['pregnancy'][private]}",
            json={"active": False, "ended_on": _day(0)},
            headers=auth(token),
        )
        assert ended.status_code == 200, ended.text
        r = await client.post(
            f"{base}/documents",
            data={"member_id": str(me), "exclude_from_processing": str(private).lower()},
            files={"file": (f"{word}.txt", word.encode(), "text/plain")},
            headers=auth(token),
        )
        assert r.status_code == 201, r.text
        made = r.json()
        ids.setdefault("document", {})[private] = (made[0] if isinstance(made, list) else made)[
            "id"
        ]
    return token, fid, me, ids


LISTS = {
    "record": "records",
    "supplement": "supplements?member_id={me}",
    "panel": "lab-panels?member_id={me}",
    "cycle": "cycle-logs?member_id={me}",
    "treatment": "treatment-cycles?member_id={me}",
    "variant": "genetic-variants?member_id={me}",
    "event": "events?member_id={me}",
    "pregnancy": "pregnancies?member_id={me}",
    "document": "documents?member_id={me}",
}


async def test_every_list_leaves_private_entries_out_and_says_so(client, keys):
    token, fid, me, ids = await _seed(client, "no-private-lists@example.com")
    for kind, path in LISTS.items():
        url = f"/families/{fid}/{path.format(me=me)}"
        both = {ids[kind][False], ids[kind][True]}
        keys("all")
        whole = await client.get(url, headers=auth(token))
        assert whole.status_code == 200, (kind, whole.text)
        assert both <= {row["id"] for row in whole.json()}, kind
        assert OMITTED not in whole.headers, kind
        keys("standard")
        asked = await client.get(url, headers=auth(token))
        assert asked.status_code == 428, (kind, asked.text)
        assert asked.json()["detail"]["code"] == "vault_private_key_required"
        assert OMITTED not in asked.headers, kind
        keys("none")
        less = await client.get(url, headers=auth(token))
        assert less.status_code == 200, (kind, less.text)
        assert both & {row["id"] for row in less.json()} == {ids[kind][False]}, kind
        assert less.headers[OMITTED] == "1", kind
    # Nothing private here, so nothing to say.
    plain = await client.get(f"/families/{fid}/measurements/daily", headers=auth(token))
    assert OMITTED not in plain.headers


async def test_one_private_entry_still_asks_for_the_key(client, keys):
    token, fid, _me, ids = await _seed(client, "no-private-one@example.com")
    keys("none")
    file = f"documents/{ids['document'][True]}"
    for method, path in (
        ("GET", f"records/{ids['record'][True]}"),
        ("GET", file),
        ("GET", f"{file}/content"),
        ("PATCH", file),
    ):
        body = {"json": {"tags": ["x"]}} if method == "PATCH" else {}
        r = await client.request(method, f"/families/{fid}/{path}", headers=auth(token), **body)
        assert r.status_code == 428, (path, r.text)
        assert r.json()["detail"]["code"] == "vault_private_key_required"
        assert OMITTED not in r.headers


def _tiles(ids) -> list[dict]:
    supplement = {
        str(private): {
            "domain": "supplement",
            "key": ids["supplement"][private],
            "field": "intakes",
        }
        for private in (False, True)
    }
    lab = {"domain": "lab", "key": "hba1c"}
    return [
        {"id": "trend", "kind": "lab_trend", "analyte": "hba1c"},
        {"id": "visits", "kind": "appointments"},
        {"id": "taken", "kind": "adherence", "supplement_ids": []},
        {
            "id": "both",
            "kind": "overlay",
            "series": [{"ref": lab}, {"ref": supplement["True"]}],
            "markers": ["regimen_changes"],
        },
        {"id": "note", "kind": "note", "text": "Hello"},
    ]


async def test_a_condition_page_shows_what_it_can(client, keys):
    token, fid, me, ids = await _seed(client, "no-private-hub@example.com")
    keys("none")
    base = f"/families/{fid}"
    shown = await hub_data(client, token, fid, me, _tiles(ids))
    points = shown["trend"]["series"]["series"][0]["points"]
    assert [p["v"] for p in points] == [5]
    assert [e["title"] for e in shown["visits"]["events"]] == ["Open visit"]
    assert shown["both"]["status"] == "ok", shown["both"]
    assert [o["reason"] for o in shown["both"]["series"]["omitted"]] == ["private_item"]
    assert "Hidden" not in str(shown)

    picker = await client.get(f"{base}/members/{me}/hub-series", headers=auth(token))
    assert picker.status_code == 200, picker.text
    assert picker.headers[OMITTED] == "1"
    assert ids["supplement"][False] in picker.text
    assert ids["supplement"][True] not in picker.text

    hubs = await client.get(f"{base}/members/{me}/hubs", headers=auth(token))
    assert hubs.status_code == 200, hubs.text
    assert "Endometriosis" not in hubs.text

    keys("all")
    made = await client.post(
        f"{base}/members/{me}/hubs",
        json={"mode": "blank", "title": "Mine", "record_id": str(ids["record"][False])},
        headers=auth(token),
    )
    assert made.status_code == 201, made.text
    keys("none")
    preview = await client.get(
        f"{base}/hubs/{made.json()['id']}/share-preview", headers=auth(token)
    )
    assert preview.status_code == 200, preview.text
    assert "Hidden" not in preview.text


async def test_a_hub_of_a_private_condition_is_not_offered_for_deletion(client, keys):
    token, fid, me, ids = await _seed(client, "no-private-revert@example.com")
    base, headers = f"/families/{fid}", auth(token)
    made = await client.post(
        f"{base}/members/{me}/hubs",
        json={"mode": "template", "template_key": "asthma", "record_id": ids["record"][True]},
        headers=headers,
    )
    assert made.status_code == 201, made.text
    hub = f"{base}/hubs/{made.json()['id']}"
    # The hub opens and its condition doesn't: marked private where no private key was at hand.
    async with db.SessionLocal() as session:
        row = await session.get(Hub, uuid.UUID(made.json()["id"]))
        async with open_family_cipher(
            session, fid, Principal.worker("test"), reason="test"
        ) as cipher:
            context = row.aad_context("payload_ciphertext")
            opened = cipher.decrypt(row.payload_ciphertext, context=context)
            row.payload_ciphertext = cipher.encrypt(opened, context=context)
        await session.commit()
    keys("none")
    listed = await client.get(f"{base}/members/{me}/hubs", headers=headers)
    row = next(h for h in listed.json() if h["id"] == made.json()["id"])
    # "Not restorable" is what offers a permanent Delete.
    assert row["template_restorable"] is True
    assert (await client.get(hub, headers=headers)).json()["template_restorable"] is True
    for query in ("", "?revert=true"):
        refused = await client.delete(hub + query, headers=headers)
        assert refused.status_code == 428, refused.text
        assert refused.json()["detail"]["code"] == "vault_private_key_required"
    assert (await client.get(hub, headers=headers)).status_code == 200


async def test_an_archive_asks_for_the_private_key_for_a_damaged_private_day(client, keys):
    """Damage in the header hides which key the day is under, so it reads like no private day."""
    keys("all")
    token, fid, me = await ctx(client, "no-private-damaged@example.com")
    await enable_flag("cycle")
    headers = auth(token)
    day = {
        "member_id": str(me),
        "logged_on": _day(-1),
        "flow": "heavy",
        "exclude_from_processing": True,
    }
    saved = await client.post(f"/families/{fid}/cycle-logs", json=day, headers=headers)
    assert saved.status_code == 201, saved.text
    await _damage(CycleLog, saved.json()["id"], FLIP_HEADER)
    for mode in ("standard", "none"):
        keys("all")
        proof = await proof_headers(client, headers, fid)
        keys(mode)
        asked = await client.get(f"/families/{fid}/archive", headers=proof)
        assert asked.status_code == 428, (mode, asked.text)
        assert asked.json()["detail"]["code"] == "vault_private_key_required"
    keys("all")
    proof = await proof_headers(client, headers, fid)
    whole = await client.get(f"/families/{fid}/archive", headers=proof)
    assert whole.status_code == 200, whole.text
    assert whole.headers["x-archive-unreadable-days"] == "1"


async def _hub_slot(hub: str) -> int:
    async with db.SessionLocal() as session:
        row = await session.get(Hub, uuid.UUID(hub))
        return row.payload_ciphertext[1]


@pytest.mark.parametrize(
    "write", ["blank", "template", "fork", "customise", "edit", "move", "hide", "revert"]
)
async def test_every_saved_hub_of_a_private_condition_needs_the_private_key(client, keys, write):
    token, fid, me, ids = await _seed(client, f"no-private-hub-{write}@example.com")
    base, headers = f"/families/{fid}", auth(token)
    private = str(await add_condition(client, token, fid, me, "Migraine", private=True))
    layout = {"title": "Hidden hub", "default_window": {"preset": "30d"}, "tiles": []}

    async def create(**body) -> dict:
        r = await client.post(f"{base}/members/{me}/hubs", json=body, headers=headers)
        assert r.status_code == 201, r.text
        return r.json()

    async def put(hub: str, version: int, **body) -> dict:
        body = {**layout, "version": version, **body}
        r = await client.put(f"{base}/hubs/{hub}", json=body, headers=headers)
        assert r.status_code == 200, r.text
        return r.json()

    if write in ("blank", "edit"):
        saved = await create(mode="blank", title="Hidden hub", record_id=private)
        if write == "edit":
            saved = await put(saved["id"], saved["version"])
    elif write == "template":
        saved = await create(mode="template", template_key="migraine", record_id=private)
    elif write == "fork":
        saved = await create(mode="fork", from_hub_id=f"r:{private}:0")
    elif write == "move":
        opened = await create(mode="blank", title="Open hub", record_id=ids["record"][False])
        assert await _hub_slot(opened["id"]) == SLOT_STANDARD
        saved = await put(opened["id"], opened["version"], record_id=private)
    elif write == "hide":
        r = await client.post(f"{base}/hubs/r:{private}:0/hide", headers=headers)
        assert r.status_code == 200, r.text
        saved = r.json()
    else:
        saved = await put(f"r:{private}:0", 0)
        if write == "revert":
            r = await client.delete(f"{base}/hubs/{saved['id']}?revert=true", headers=headers)
            assert r.status_code == 204, r.text

    assert await _hub_slot(saved["id"]) == SLOT_PRIVATE
    # With the private key it still opens.
    assert (await client.get(f"{base}/hubs/{saved['id']}", headers=headers)).status_code == 200
    keys("none")
    listed = await client.get(f"{base}/members/{me}/hubs", headers=headers)
    assert listed.status_code == 200, listed.text
    assert listed.headers[OMITTED] == "1"
    assert saved["id"] not in listed.text
    assert (await client.get(f"{base}/hubs/{saved['id']}", headers=headers)).status_code == 428


async def test_a_hub_of_a_private_condition_is_not_saved_without_the_private_key(client, keys):
    token, fid, me, ids = await _seed(client, "no-private-hub-save@example.com")
    base, headers = f"/families/{fid}", auth(token)
    for mode in ("standard", "none"):
        keys(mode)
        refused = await client.post(
            f"{base}/members/{me}/hubs",
            json={"mode": "blank", "title": "Hidden hub", "record_id": ids["record"][True]},
            headers=headers,
        )
        assert refused.status_code == 428, refused.text
        assert refused.json()["detail"]["code"] == "vault_private_key_required"
    async with db.SessionLocal() as session:
        assert await session.scalar(select(Hub.id).where(Hub.family_id == fid)) is None


async def test_an_open_hub_beside_a_private_one_can_be_deleted_not_reverted(client, keys):
    token, fid, me, ids = await _seed(client, "no-private-hub-beside@example.com")
    base, headers = f"/families/{fid}", auth(token)
    private = await add_condition(client, token, fid, me, "Migraine", private=True)
    asthma = ids["record"][False]
    made = [
        await client.post(f"{base}/members/{me}/hubs", json=body, headers=headers)
        for body in (
            {"mode": "fork", "from_hub_id": f"r:{private}:0", "record_id": asthma},
            {"mode": "template", "template_key": "asthma", "record_id": asthma},
        )
    ]
    assert [r.status_code for r in made] == [201, 201]
    copy, own = (r.json()["id"] for r in made)
    assert [await _hub_slot(h) for h in (copy, own)] == [SLOT_PRIVATE, SLOT_STANDARD]
    keys("none")
    listed = await client.get(f"{base}/members/{me}/hubs", headers=headers)
    assert listed.headers[OMITTED] == "1"
    # The private hub may be the condition's customised template hub, so no untouched one is
    # offered beside it.
    assert [(h["id"], h["template_restorable"]) for h in listed.json()] == [(own, False)]
    opened = await client.get(f"{base}/hubs/{own}", headers=headers)
    assert opened.json()["template_restorable"] is False
    refused = await client.delete(f"{base}/hubs/{own}?revert=true", headers=headers)
    assert refused.status_code == 409, refused.text
    gone = await client.delete(f"{base}/hubs/{own}", headers=headers)
    assert gone.status_code == 204, gone.text


async def test_an_export_is_never_silently_incomplete(client, keys):
    token, fid, _me, _ids = await _seed(client, "no-private-export@example.com")
    for mode in ("standard", "none"):
        for path in ("export", "archive"):
            keys("all")
            proof = await proof_headers(client, auth(token), fid)
            keys(mode)
            r = await client.get(f"/families/{fid}/{path}", headers=proof)
            assert r.status_code == 428, (mode, path, r.text)
            assert r.json()["detail"]["code"] == "vault_private_key_required"
    keys("all")
    proof = await proof_headers(client, auth(token), fid)
    whole = await client.get(f"/families/{fid}/export", headers=proof)
    assert whole.status_code == 200, whole.text


async def _private_rows() -> dict[tuple[str, uuid.UUID, str], bytes]:
    """Every stored value sealed with a private key, by table, row and column."""
    found = {}
    async with db.SessionLocal() as session:
        for table in Base.metadata.sorted_tables:
            columns = [c for c in table.columns if c.type.python_type is bytes and "id" in table.c]
            if not columns:
                continue
            for row in await session.execute(select(table.c.id, *columns)):
                for column, value in zip(columns, row[1:], strict=True):
                    if value and len(value) > 1 and value[0] == 0x21 and value[1] == SLOT_PRIVATE:
                        found[table.name, row[0], column.name] = value
    return found


async def test_saving_without_the_key_never_touches_a_private_entry(client, keys):
    token, fid, me, ids = await _seed(client, "no-private-writes@example.com")
    before = await _private_rows()
    assert before
    keys("none")
    base = f"/families/{fid}"

    async def send(method: str, path: str, **body) -> int:
        r = await client.request(method, f"{base}/{path}", json=body, headers=auth(token))
        assert r.status_code < 500, (path, r.text)
        return r.status_code

    # New entries beside private ones, the same day or name included.
    assert await send(
        "POST", "records", member_id=str(me), record_type="condition", title="Endometriosis"
    ) in (201, 409)
    assert await send("POST", "supplements", member_id=str(me), name="Hidden tablet") in (201, 409)
    # Edits of a private entry need the key.
    for kind, path, change in (
        ("record", "records", {"title": "Changed"}),
        ("supplement", "supplements", {"name": "Changed"}),
        ("treatment", "treatment-cycles", {"regimen": "Changed"}),
        ("variant", "genetic-variants", {"gene": "Changed"}),
        ("event", "events", {"title": "Changed"}),
        ("panel", "lab-panels", {"panel_name": "Changed"}),
        ("panel", "lab-panels", {"collected_on": _day(-4)}),
        ("panel", "lab-panels", {"exclude_from_processing": False}),
        # The whole form, as an editor opened before the key was gone would send it.
        (
            "panel",
            "lab-panels",
            {
                "panel_type": "custom",
                "panel_name": "Changed",
                "lab_name": None,
                "notes": None,
                "results": [{"analyte": "hba1c", "value": 1, "unit": "%"}],
                "exclude_from_processing": False,
            },
        ),
        ("pregnancy", "pregnancies", {"notes": "Changed"}),
        ("pregnancy", "pregnancies", {"notes": "Changed", "exclude_from_processing": False}),
    ):
        assert await send("PATCH", f"{path}/{ids[kind][True]}", **change) == 428, kind
    # A new private entry can't be sealed, and is never stored open instead.
    assert (
        await send(
            "POST",
            "records",
            member_id=str(me),
            record_type="condition",
            title="Gout",
            exclude_from_processing=True,
        )
        == 428
    )
    assert await _private_rows() == before


async def test_a_day_with_a_private_entry_says_why_it_cannot_be_saved(client, keys):
    """Not "changed on another device": that sends the person to review a day never shown."""
    token, fid, me, _ids = await _seed(client, "no-private-day@example.com")
    before = await _private_rows()
    keys("none")
    day = {"member_id": str(me), "logged_on": _day(-2)}
    for method, path, body in (
        ("POST", "cycle-logs", {**day, "flow": "heavy"}),
        ("POST", "cycle-logs", {**day, "flow": "heavy", "exclude_from_processing": False}),
        ("PATCH", "cycle-logs", {**day, "mood": "good"}),
        ("POST", "intimacy-log", {**day, "sexual_activity": "protected"}),
    ):
        r = await client.request(method, f"/families/{fid}/{path}", json=body, headers=auth(token))
        assert r.status_code == 409, (path, r.text)
        assert r.json()["detail"]["code"] == "cycle_day_private"
    assert await _private_rows() == before
    keys("all")
    stale = await client.post(
        f"/families/{fid}/cycle-logs", json={**day, "flow": "heavy"}, headers=auth(token)
    )
    assert stale.json()["detail"]["code"] == "cycle_day_conflict"


async def test_a_hub_sealed_with_its_condition_does_not_fail_the_list(client, keys):
    token, fid, me, ids = await _seed(client, "no-private-hub-row@example.com")
    base, headers = f"/families/{fid}", auth(token)
    made = await client.post(
        f"{base}/members/{me}/hubs",
        json={"mode": "template", "template_key": "asthma", "record_id": ids["record"][False]},
        headers=headers,
    )
    assert made.status_code == 201, made.text
    hub = made.json()["id"]
    sealed = await client.patch(
        f"{base}/records/{ids['record'][False]}",
        json={"exclude_from_processing": True},
        headers=headers,
    )
    assert sealed.status_code == 200, sealed.text
    keys("none")
    listed = await client.get(f"{base}/members/{me}/hubs", headers=headers)
    assert listed.status_code == 200, listed.text
    assert listed.headers[OMITTED] == "1"
    assert hub not in listed.text
    assert (await client.get(f"{base}/hubs/{hub}", headers=headers)).status_code == 428


async def test_search_of_ones_own_medicines_leaves_private_ones_out(client, keys):
    token, fid, _me, ids = await _seed(client, "no-private-search@example.com")
    keys("none")
    found = await client.get(
        f"/families/{fid}/search",
        params={"q": "tablet", "include_own_private_regimen": "true"},
        headers=auth(token),
    )
    assert found.status_code == 200, found.text
    assert ids["supplement"][False] in found.text
    assert ids["supplement"][True] not in found.text


async def test_a_file_under_an_older_private_key_can_still_be_deleted(client):
    from app.models.document import Document

    token, fid, _me, ids = await _seed(client, "locked-epoch-file@example.com")
    file = ids["document"][True]
    async with db.SessionLocal() as session:
        row = await session.get(Document, uuid.UUID(file))
        for attr in ("filename_ciphertext", "wrapped_file_dek"):
            sealed = getattr(row, attr)
            setattr(row, attr, sealed[:2] + bytes([0, 9]) + sealed[4:])
        await session.commit()
    listed = await client.get(f"/families/{fid}/documents", headers=auth(token))
    assert file in listed.text
    gone = await client.delete(f"/families/{fid}/documents/{file}", headers=auth(token))
    assert gone.status_code == 204, gone.text


async def test_a_picker_names_a_test_by_a_result_it_can_read(client):
    """The first result of a test may be sealed to an older private key."""
    from app.models.lab import LabResult

    token, fid, me = await ctx(client, "locked-epoch-picker@example.com")
    await enable_flag("hub_builder")
    for value in (5, 6):
        r = await client.post(
            f"/families/{fid}/lab-panels",
            json={
                "member_id": str(me),
                "panel_type": "custom",
                "panel_name": "Bloods",
                "collected_on": _day(-2),
                "results": [{"analyte": "hba1c", "value": value, "unit": "%"}],
            },
            headers=auth(token),
        )
        assert r.status_code == 201, r.text
    async with db.SessionLocal() as session:
        first = await session.scalar(
            select(LabResult).where(LabResult.family_id == fid).order_by(LabResult.id).limit(1)
        )
        sealed = first.data_ciphertext
        first.data_ciphertext = sealed[:1] + bytes([SLOT_PRIVATE, 0, 9]) + sealed[4:]
        await session.commit()
    picker = await client.get(f"/families/{fid}/members/{me}/hub-series", headers=auth(token))
    assert picker.status_code == 200, picker.text
    assert "hba1c" in picker.text
