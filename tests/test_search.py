"""Global search across people, documents, and decrypted record titles."""

from __future__ import annotations

import asyncio
import json
from collections import OrderedDict

import pytest
from sqlalchemy import update

from app import db
from app.deps import get_redis
from app.main import app
from app.models.document import Document
from app.realtime import RealtimeSubscriber
from app.services import search_index
from tests.account_acceptance import valid_acceptance
from tests.test_auth_step_up import MemoryRedis
from tests.test_realtime_pump import FakePubSub, FakeRedis, _msg


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _ctx(client, email: str):
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    token = resp.json()["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


@pytest.mark.asyncio
async def test_search_finds_member_and_record(client):
    token, unit_id, self_id = await _ctx(client, "search@example.com")
    # A record whose title is encrypted — search must decrypt to match.
    await client.post(
        f"/families/{unit_id}/records",
        json={
            "member_id": self_id,
            "record_type": "condition",
            "title": "Hypertension",
            "occurred_on": "2024-01-01",
        },
        headers=_auth(token),
    )

    # Match the decrypted record title.
    res = (await client.get(f"/families/{unit_id}/search?q=hyperten", headers=_auth(token))).json()
    kinds = {h["kind"] for h in res["hits"]}
    assert "record" in kinds
    assert any(h["title"] == "Hypertension" for h in res["hits"])

    # Match the person by name (self display name = "search").
    res2 = (await client.get(f"/families/{unit_id}/search?q=search", headers=_auth(token))).json()
    assert any(h["kind"] == "member" for h in res2["hits"])


@pytest.mark.asyncio
async def test_search_finds_supplement_by_name(client):
    token, unit_id, self_id = await _ctx(client, "supp@example.com")
    # The supplement name is Tier-1 (encrypted) — search must decrypt to match.
    r = await client.post(
        f"/families/{unit_id}/supplements",
        json={"member_id": self_id, "name": "Apple Cider Vinegar", "frequency": "daily"},
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text

    res = (await client.get(f"/families/{unit_id}/search?q=apple", headers=_auth(token))).json()
    assert any(
        h["kind"] == "supplement" and h["title"] == "Apple Cider Vinegar" for h in res["hits"]
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind,label,regimen_kind",
    [
        ("medication", "Medication", "medication"),
        ("supplement", "Supplement", "supplement"),
        ("custom", "Supplement", None),
        ("", "Supplement", None),
        ("Medication", "Supplement", None),
    ],
)
async def test_regimen_search_keeps_subtype_and_identity(client, kind, label, regimen_kind):
    token, family, member = await _ctx(client, f"search-{kind}@example.com")
    response = await client.post(
        f"/families/{family}/supplements",
        headers=_auth(token),
        json={
            "member_id": member,
            "kind": kind,
            "name": "Search fixture",
            "frequency": "daily",
            "exclude_from_processing": False,
        },
    )
    assert response.status_code == 201, response.text
    item = response.json()
    assert item["kind"] == kind
    # Exercise both the cold corpus adapter and the cached result assembly.
    for _ in range(2):
        result = await client.get(
            f"/families/{family}/search", params={"q": "Search fixture"}, headers=_auth(token)
        )
        assert result.status_code == 200, result.text
        hit = next(h for h in result.json()["hits"] if h["id"] == item["id"])
        assert (hit["kind"], hit["regimen_kind"], hit["member_id"]) == (
            "supplement",
            regimen_kind,
            member,
        )
        assert hit["subtitle"] == f"{label} · search-{kind}"
        assert result.json()["truncated"] is False


@pytest.mark.parametrize("kind", ["record", "supplement"])
@pytest.mark.parametrize("extra", [{}, {"regimen_kind": None}])
def test_regimen_search_hit_defaults_to_no_subtype(kind, extra):
    from app.schemas import SearchHit

    hit = SearchHit.model_validate(
        {"kind": kind, "id": "11111111-1111-1111-1111-111111111111", "title": "Fixture", **extra}
    )
    assert hit.regimen_kind is None
    assert hit.model_dump(mode="json")["regimen_kind"] is None


def test_regimen_search_entry_keeps_six_field_positional_compatibility():
    from app.services.search_index import SearchEntry

    entry = SearchEntry("record", "r1", None, "Fixture", "Record", "fixture")
    assert entry.regimen_kind is None
    assert entry.haystack == "fixture"


@pytest.mark.parametrize(
    "kind,label,regimen_kind",
    [
        ("medication", "Medication", "medication"),
        ("supplement", "Supplement", "supplement"),
        ("custom", "Supplement", None),
        ("", "Supplement", None),
        ("Medication", "Supplement", None),
    ],
)
def test_regimen_search_unnamed_item_uses_its_stored_kind(monkeypatch, kind, label, regimen_kind):
    from types import SimpleNamespace

    from app.config import get_settings
    from app.services import search_index

    # Legacy payloads can lack a name. Only decryption is replaced; the corpus and
    # matching adapters must still preserve the real kind and searchable brand.
    monkeypatch.setattr(search_index, "decrypt_payload", lambda cipher, row: {"brand": "Fixture"})
    entries, truncated = search_index._entries(
        cipher=None,
        # Now ``raw_names``: a plain name, or (redacted name, sealed name) for a client-key family.
        raw_names={"m1": "Sam Rivera"},
        records=[],
        supps=[SimpleNamespace(id="s1", member_id="m1", kind=kind)],
        providers=[],
        foods=[],
        sessions_=[],
        ex_rows=[],
        events=[],
        lab_panels=[],
        docs=[],
        doc_texts={},
        series=([], []),
        settings=get_settings(),
    )
    hit = search_index.FamilySearchIndex(entries, built=0.0, truncated=truncated).search(
        "fixture", 10
    )[0]
    assert hit.title == label
    assert hit.subtitle == f"{label} · Sam Rivera"
    assert (hit.kind, hit.regimen_kind, hit.member_id) == ("supplement", regimen_kind, "m1")


@pytest.mark.asyncio
async def test_search_finds_scan_collection_by_name(client):
    token, unit_id, self_id = await _ctx(client, "scan@example.com")
    # A scan study is a DocumentCollection (Tier-0 name) — the reported "limb" case.
    r = await client.post(
        f"/families/{unit_id}/collections",
        data={"member_id": self_id, "name": "Lower limb venous scan"},
        files=[("files", ("s1.dcm", b"DICM" + b"\x00" * 16, "application/dicom"))],
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    res = (await client.get(f"/families/{unit_id}/search?q=limb", headers=_auth(token))).json()
    assert any(
        h["kind"] == "collection" and h["title"] == "Lower limb venous scan" for h in res["hits"]
    )


@pytest.mark.asyncio
async def test_search_finds_food_entry_by_name(client):
    token, unit_id, self_id = await _ctx(client, "food@example.com")
    # Food name is Tier-1 (encrypted payload) — search must decrypt to match.
    r = await client.post(
        f"/families/{unit_id}/food-entries",
        json={
            "member_id": self_id,
            "logged_on": "2024-03-01",
            "meal": "breakfast",
            "name": "Greek Yogurt",
            "nutrients": {"calories": 120, "protein_g": 10, "carbs_g": 8, "fat_g": 4},
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    res = (await client.get(f"/families/{unit_id}/search?q=yogurt", headers=_auth(token))).json()
    assert any(h["kind"] == "food" and h["title"] == "Greek Yogurt" for h in res["hits"])


@pytest.mark.asyncio
async def test_search_excludes_tier2_records(client):
    token, unit_id, self_id = await _ctx(client, "private@example.com")
    await client.post(
        f"/families/{unit_id}/records",
        json={
            "member_id": self_id,
            "record_type": "condition",
            "title": "SecretCondition",
            "occurred_on": "2024-01-01",
            "exclude_from_processing": True,
        },
        headers=_auth(token),
    )
    res = (
        await client.get(f"/families/{unit_id}/search?q=secretcondition", headers=_auth(token))
    ).json()
    assert all(h["title"] != "SecretCondition" for h in res["hits"])


async def _hits(client, token: str, family: str, query: str) -> list[tuple[str, str, str]]:
    found = await client.get(
        f"/families/{family}/search", params={"q": query}, headers=_auth(token)
    )
    assert found.status_code == 200, found.text
    return [(h["kind"], h["title"], h["subtitle"]) for h in found.json()["hits"]]


async def test_search_finds_a_file_by_either_name(client):
    """A family with its own keys stores a file under a stand-in name, so only the sealed one can
    match. A scan image has no text to index, and it must be found too."""
    token, family, member = await _ctx(client, "file-names@example.com")
    for name, private in (("knee_4471.txt", "false"), ("hidden_4471.txt", "true")):
        added = await client.post(
            f"/families/{family}/documents",
            files={"file": (name, b"Haemoglobin 135 g/L", "text/plain")},
            data={
                "member_id": member,
                "document_type": "other",
                "exclude_from_processing": private,
            },
            headers=_auth(token),
        )
        assert added.status_code == 201, added.text
        renamed = await client.patch(
            f"/families/{family}/documents/{added.json()[0]['id']}",
            json={"display_name": "Knee X-ray"},
            headers=_auth(token),
        )
        assert renamed.status_code == 200, renamed.text
    async with db.SessionLocal() as session:
        await session.execute(update(Document).values(text_ciphertext=None))
        await session.commit()

    named = [("document", "Knee X-ray", "Document · file-names")]
    assert await _hits(client, token, family, "knee x") == named
    assert await _hits(client, token, family, "4471") == named
    assert await _hits(client, token, family, "redacted") == []


async def test_a_file_that_matches_by_name_and_text_is_one_hit(client):
    from tests.test_documents import _upload_bytes

    token, family, member = await _ctx(client, "file-text@example.com")
    added = await _upload_bytes(
        client, token, family, member, "ferritin.txt", b"Ferritin 80 ug/L", "text/plain"
    )
    assert added.status_code == 201, added.text
    by_name = [("document", "ferritin.txt", "Document · file-text")]
    assert await _hits(client, token, family, "ferritin") == by_name
    by_text = [("document", "ferritin.txt", "Document · matched text · file-text")]
    assert await _hits(client, token, family, "80 ug") == by_text


def test_files_keep_their_place_beside_many_other_matches():
    from app.services.search_index import FamilySearchIndex, SearchEntry

    events = [
        SearchEntry("event", f"e{n}", None, f"Blood test {n}", "Event", f"blood test {n}")
        for n in range(6)
    ]
    file = SearchEntry("document", "d1", None, "blood test.pdf", "Document", "blood test.pdf")
    found = FamilySearchIndex([*events, file], built=0.0, truncated=False).search("blood", 5)
    assert [e.id for e in found] == ["e0", "e1", "e2", "e3", "e4", "d1"]


@pytest.mark.parametrize("in_a_scan", [False, True])
async def test_only_files_of_their_own_left_out_are_reported(client, monkeypatch, in_a_scan):
    from app.config import get_settings
    from app.services import search_index

    token, family, member = await _ctx(client, f"cut-{in_a_scan}@example.com")
    path, data, field = (
        ("collections", {"member_id": member, "name": "Knee MRI"}, "files")
        if in_a_scan
        else ("documents", {"member_id": member, "document_type": "other"}, "file")
    )
    files = [(field, (f"s{n}.dcm", b"DICM" + b"\x00" * 16, "application/dicom")) for n in (1, 2)]
    for batch in [files] if in_a_scan else [[file] for file in files]:
        added = await client.post(
            f"/families/{family}/{path}", data=data, files=batch, headers=_auth(token)
        )
        assert added.status_code == 201, added.text
    monkeypatch.setattr(get_settings(), "search_cache_per_type_limit", 2)
    search_index.clear_all()
    result = await client.get(f"/families/{family}/search?q=nothing", headers=_auth(token))
    assert result.json()["truncated"] is not in_a_scan


async def test_search_finds_a_custom_series_by_name(client):
    token, family, member = await _ctx(client, "series@example.com")
    readings = []
    for name, value in (("Grip strength", 41), ("Grip strength", 42), ("Peak flow", 480)):
        added = await client.post(
            f"/families/{family}/measurements",
            json={
                "member_id": member,
                "metric_type": "other",
                "custom_metric": name,
                "value": value,
                "unit": "kg",
                "measured_at": f"2026-03-{value % 28 + 1:02d}T09:00:00Z",
            },
            headers=_auth(token),
        )
        assert added.status_code == 201, added.text
        readings.append(added.json()["id"])

        # A search in between keeps an index: the next one must still find the new series.
        found = [("measurement", name, "Custom metric · series")]
        assert await _hits(client, token, family, name[:4].lower()) == found

    # The names come from the cached index, the readings from the database.
    for reading in readings[:2]:
        gone = await client.delete(
            f"/families/{family}/measurements/{reading}", headers=_auth(token)
        )
        assert gone.status_code == 204, gone.text
    assert await _hits(client, token, family, "grip") == []


# --- transient in-process index (encrypted search, first phase) ----------------------


@pytest.mark.asyncio
async def test_search_reflects_a_second_record_after_caching(client):
    """A record added AFTER a search (which warms the cache) is still findable — the mutation
    invalidates the cached index (publish_change → search_index.invalidate)."""
    from app.services import search_index

    search_index.clear_all()
    token, unit_id, self_id = await _ctx(client, "fresh@example.com")

    async def add(title: str):
        r = await client.post(
            f"/families/{unit_id}/records",
            json={
                "member_id": self_id,
                "record_type": "condition",
                "title": title,
                "occurred_on": "2024-01-01",
            },
            headers=_auth(token),
        )
        assert r.status_code == 201, r.text

    await add("Asthma")
    # First search warms the index (contains Asthma only).
    res1 = (await client.get(f"/families/{unit_id}/search?q=asthma", headers=_auth(token))).json()
    assert any(h["title"] == "Asthma" for h in res1["hits"])
    # Add a second record, then search — it must appear (cache invalidated by the write).
    await add("Eczema")
    res2 = (await client.get(f"/families/{unit_id}/search?q=eczema", headers=_auth(token))).json()
    assert any(h["title"] == "Eczema" for h in res2["hits"])


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["record", "lab panel", "new series", "new series in a batch"])
async def test_search_in_another_process_hears_of_a_change(client, monkeypatch, change):
    """The process that didn't handle a change drops its cached index when Redis carries the
    event, and the event holds nothing but the family and what changed."""
    token, unit_id, self_id = await _ctx(client, "two-processes@example.com")
    base = f"/families/{unit_id}"
    reading = {
        "member_id": self_id,
        "metric_type": "other",
        "custom_metric": "Zebra score",
        "value": 4,
        "unit": "points",
        "measured_at": "2024-01-01T08:00:00Z",
    }
    path, body = {
        "record": (
            "records",
            {"member_id": self_id, "record_type": "condition", "title": "Zebra syndrome"},
        ),
        "lab panel": (
            "lab-panels",
            {
                "member_id": self_id,
                "panel_type": "custom",
                "panel_name": "Zebra panel",
                "collected_on": "2024-01-01",
            },
        ),
        "new series": ("measurements", reading),
        "new series in a batch": ("measurements/batch", {"measurements": [reading]}),
    }[change]

    async def found() -> bool:
        res = await client.get(f"{base}/search?q=zebra", headers=_auth(token))
        assert res.status_code == 200, res.text
        return len(res.json()["hits"]) == 1  # once, though both lookups can match a panel

    pubsub = FakePubSub()
    other_process = RealtimeSubscriber(FakeRedis([pubsub]))
    await other_process.ready()
    published: list[tuple[str, str]] = []

    class Redis(MemoryRedis):
        async def publish(self, channel, payload):
            published.append((channel, payload))

    try:
        assert not await found()  # both processes hold an index without it
        theirs = OrderedDict(search_index._cache)  # noqa: SLF001
        assert theirs
        monkeypatch.setitem(app.dependency_overrides, get_redis, Redis)
        made = await client.post(f"{base}/{path}", json=body, headers=_auth(token))
        assert made.status_code == 201, made.text

        monkeypatch.setattr(search_index, "_cache", theirs)  # from here on: the other process
        assert not await found()
        for _channel, payload in published:
            assert set(json.loads(payload)) == {"resource", "family_id"}
            assert json.loads(payload)["family_id"] == unit_id
        pubsub.script.extend(_msg(channel, payload) for channel, payload in published)
        async with asyncio.timeout(1):
            while theirs:
                await asyncio.sleep(0.005)
        assert await found()
    finally:
        await other_process.aclose()


@pytest.mark.asyncio
async def test_search_fuzzy_typo(client):
    from app.services import search_index

    search_index.clear_all()
    token, unit_id, self_id = await _ctx(client, "fuzzy@example.com")
    await client.post(
        f"/families/{unit_id}/records",
        json={
            "member_id": self_id,
            "record_type": "condition",
            "title": "Metformin",
            "occurred_on": "2024-01-01",
        },
        headers=_auth(token),
    )
    # A one-character typo still finds it (fuzzy fallback over title tokens).
    res = (await client.get(f"/families/{unit_id}/search?q=metfomin", headers=_auth(token))).json()
    assert any(h["title"] == "Metformin" for h in res["hits"])


@pytest.mark.asyncio
async def test_search_covers_beyond_old_800_cap_and_truncates_at_limit(client, monkeypatch):
    """The warm index has no 800-row-per-type cap (older content stays findable); a family that
    exceeds the configured max_rows is reported truncated + falls back to the most-recent rows."""
    from app.config import get_settings
    from app.services import search_index

    search_index.clear_all()
    monkeypatch.setattr(get_settings(), "search_cache_max_rows", 2, raising=False)
    token, unit_id, self_id = await _ctx(client, "cap@example.com")
    for title in ("ZebraOne", "ZebraTwo", "ZebraThree"):  # created oldest→newest
        r = await client.post(
            f"/families/{unit_id}/records",
            json={
                "member_id": self_id,
                "record_type": "condition",
                "title": title,
                "occurred_on": "2024-01-01",
            },
            headers=_auth(token),
        )
        assert r.status_code == 201, r.text
    search_index.clear_all()  # force a rebuild under the small cap
    res = (await client.get(f"/families/{unit_id}/search?q=zebra", headers=_auth(token))).json()
    zebra = [h for h in res["hits"] if h["title"].startswith("Zebra")]
    # cap=2 → at most the 2 most-recent are indexed, and the response says so.
    assert len(zebra) <= 2
    assert res["truncated"] is True


@pytest.mark.asyncio
async def test_search_serve_time_tier2_recheck_on_stale_cache(client):
    """Even when the cached index is STALE (a row privatized out-of-band — e.g. on another
    worker that didn't invalidate THIS worker's cache), the serve-time exclude_from_processing
    re-check drops it, so a just-privatized row never leaks via a warm cache."""
    import uuid as _uuid

    from sqlalchemy import update

    import app.db as _appdb
    from app.models.record import MedicalRecord
    from app.services import search_index

    search_index.clear_all()
    token, unit_id, self_id = await _ctx(client, "recheck@example.com")
    r = await client.post(
        f"/families/{unit_id}/records",
        json={
            "member_id": self_id,
            "record_type": "condition",
            "title": "Glaucoma",
            "occurred_on": "2024-01-01",
        },
        headers=_auth(token),
    )
    rec_id = r.json()["id"]

    # Warm the cache with the (non-private) record.
    res1 = (await client.get(f"/families/{unit_id}/search?q=glaucoma", headers=_auth(token))).json()
    assert any(h["title"] == "Glaucoma" for h in res1["hits"])

    # Privatize it DIRECTLY in the DB — bypasses the API, so this worker's cache is NOT invalidated
    # and stays warm with the now-private row.
    async with _appdb.SessionLocal() as s:
        await s.execute(
            update(MedicalRecord)
            .where(MedicalRecord.id == _uuid.UUID(rec_id))
            .values(exclude_from_processing=True)
        )
        await s.commit()

    # The stale cache still contains it, but the serve-time re-check drops it.
    res2 = (await client.get(f"/families/{unit_id}/search?q=glaucoma", headers=_auth(token))).json()
    assert not any(h["title"] == "Glaucoma" for h in res2["hits"])


# --- pure matcher unit tests (no DB) -----------------------------------------------------


def test_within_edit1():
    from app.services.search_index import _within_edit1

    assert _within_edit1("metformin", "metformin")
    assert _within_edit1("metfomin", "metformin")  # one insertion
    assert _within_edit1("metforman", "metformin")  # one substitution
    assert _within_edit1("etformin", "metformin")  # one deletion
    assert not _within_edit1("mtfrmn", "metformin")  # too different
    assert not _within_edit1("aspirin", "ibuprofen")


def test_invalidate_write_only_family_does_not_leak_gen():
    """A family that mutates but is never searched (no cached index, no in-flight build) must not
    accumulate a _gen entry — otherwise the generation dict leaks one entry per such family."""
    from app.services import search_index

    search_index.clear_all()
    fam = "11111111-1111-1111-1111-111111111111"
    for _ in range(5):
        search_index.invalidate(fam)
    assert fam not in search_index._gen
    assert fam not in search_index._cache


def test_index_search_ranking_and_dedup():
    from app.services.search_index import FamilySearchIndex, SearchEntry

    def entry(kind, id, title, haystack=None):
        return SearchEntry(kind, id, None, title, "sub", (haystack or title).lower())

    idx = FamilySearchIndex(
        entries=[
            entry("record", "1", "Vitamin D deficiency"),  # word-start match on "vitamin"
            entry("supplement", "2", "Vitamin D3", haystack="vitamin d3 nature made"),
            entry("record", "3", "Multivitamin"),  # substring, not word-start
            entry("food", "4", "Chicken"),  # no match
        ],
        built=0.0,
        truncated=False,
    )
    hits = idx.search("vitamin", limit=10)
    titles = [e.title for e in hits]
    assert "Chicken" not in titles
    # Word-start matches (Vitamin D…) rank above the mid-word "Multivitamin".
    assert titles.index("Multivitamin") == len(titles) - 1
    assert set(titles) == {"Vitamin D deficiency", "Vitamin D3", "Multivitamin"}


# Private augmentation is a request-local human read, never an index entry.
@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["medication", "supplement"])
@pytest.mark.parametrize("role", ["owner", "admin", "member", "viewer"])
async def test_own_private_search_is_person_linked_not_role_linked(client, role, kind):
    from tests.regimen_search_cases import make_private_search_case

    case = await make_private_search_case(client, role=role, kind=kind)
    ordinary = await case.search(client)
    assert ordinary.status_code == 200
    assert {h["id"] for h in ordinary.json()["hits"]} == {case.public_id}
    opted = await case.search(client, include=True)
    assert opted.status_code == 200, opted.text
    assert {h["id"] for h in opted.json()["hits"]} == {case.public_id, case.own_id}
    own = next(h for h in opted.json()["hits"] if h["id"] == case.own_id)
    assert (own["kind"], own["regimen_kind"], own["member_id"]) == ("supplement", kind, case.member)
    assert own["subtitle"].startswith(f"{kind.title()} · ")
    assert "Zinnia sentinel other" not in opted.text
    assert "no-store" in opted.headers["cache-control"]


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["owner", "admin", "member", "viewer"])
async def test_search_without_self_does_not_open_private_boundary(client, monkeypatch, role):
    from contextlib import asynccontextmanager

    import app.security.boundary as boundary
    from tests.regimen_search_cases import make_private_search_case

    case = await make_private_search_case(client, role=role, self_link=False)
    # Warm the public index before observing the separate private boundary.
    assert (await case.search(client)).status_code == 200
    original = boundary.open_family_cipher
    opens = []

    @asynccontextmanager
    async def observed(*args, **kwargs):
        opens.append(kwargs)
        async with original(*args, **kwargs) as cipher:
            yield cipher

    # Instrument both the canonical function and a future module-local alias.
    import app.api.search as search_api

    monkeypatch.setattr(boundary, "open_family_cipher", observed)
    monkeypatch.setattr(search_api, "open_family_cipher", observed, raising=False)
    result = await case.search(client, include=True)
    assert result.status_code == 200
    assert {h["id"] for h in result.json()["hits"]} == {case.public_id}
    assert opens == []


@pytest.mark.asyncio
@pytest.mark.parametrize("other_first", [False, True])
async def test_private_hits_never_enter_family_index_or_other_user_result(client, other_first):
    import uuid

    import app.db as db
    from app.security.principal import Principal
    from app.services.search_index import get_family_index
    from tests.regimen_search_cases import make_private_search_case

    case = await make_private_search_case(client)
    accounts = [(case.token, case.own_id), (case.other_token, case.other_id)]
    if other_first:
        accounts.reverse()
    for token, own_id in accounts * 2:
        response = await case.search(client, token=token, include=True)
        assert response.status_code == 200
        keys = [(h["kind"], h["id"]) for h in response.json()["hits"]]
        assert set(keys) == {("supplement", case.public_id), ("supplement", own_id)}
        assert len(keys) == len(set(keys))
    async with db.SessionLocal() as session:
        index = await get_family_index(
            session, uuid.UUID(case.family), Principal.user(str(case.user_id))
        )
        for entry in index.entries:
            assert entry.id not in {case.own_id, case.other_id}
            assert "Zinnia sentinel self" not in entry.title
            assert "s05 sentinel self" not in entry.haystack
            assert "Zinnia sentinel other" not in entry.title
            assert "s05 sentinel other" not in entry.haystack


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "count,matching,expected,truncated",
    [
        (501, True, 50, True),
        (501, False, 0, True),
        (49, True, 49, False),
        (50, True, 50, False),
        (51, True, 50, True),
        (500, False, 0, False),
    ],
)
async def test_private_search_bounds_scanned_rows_and_merged_hits(
    client, monkeypatch, count, matching, expected, truncated
):
    import datetime
    import json
    import uuid

    from sqlalchemy import delete

    import app.api.search as search_api
    import app.db as db
    from app.models.supplement import Supplement
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal
    from app.services.supplement import decrypt_payload
    from tests.regimen_search_cases import make_private_search_case

    case = await make_private_search_case(client)
    # Fixed newest-first rows; equal timestamps exercise the id keyset tiebreaker.
    async with db.SessionLocal() as session:
        async with open_family_cipher(
            session,
            uuid.UUID(case.family),
            Principal.user(str(case.user_id)),
            reason="fixture",
            for_write=True,
        ) as cipher:
            await session.execute(delete(Supplement).where(Supplement.id == uuid.UUID(case.own_id)))
            for i in range(count):
                row = Supplement(
                    id=uuid.UUID(int=10_000 + i),
                    family_id=uuid.UUID(case.family),
                    member_id=uuid.UUID(case.member),
                    kind="medication",
                    active=False,
                    exclude_from_processing=True,
                    started_on=datetime.date(2026, 9, 7),
                    created_at=datetime.datetime(2026, 9, 7, tzinfo=datetime.UTC),
                )
                name = (
                    "Zinnia sentinel batch"
                    if matching or (count == 501 and i == 0)
                    else "Unrelated fixture"
                )
                row.payload_ciphertext = cipher.encrypt_str(
                    json.dumps({"name": name}), context=row.aad_context("payload_ciphertext")
                )
                session.add(row)
            await session.flush()
        await session.commit()
    scanned = []

    def observed(cipher, row):
        scanned.append(str(row.id))
        return decrypt_payload(cipher, row)

    monkeypatch.setattr(search_api, "decrypt_payload", observed, raising=False)
    response = await case.search(client, include=True)
    assert response.status_code == 200, response.text
    private = [h for h in response.json()["hits"] if h["id"] != case.public_id]
    assert len(private) == expected
    assert len(scanned) == min(count, 500)
    assert len(set(scanned)) == len(scanned)
    assert response.json()["truncated"] is truncated
    assert case.public_id in {h["id"] for h in response.json()["hits"]}
    assert [h["id"] for h in private] == [
        str(uuid.UUID(int=10_000 + i)) for i in range(count - 1, count - 1 - expected, -1)
    ]
    if count == 501:
        assert str(uuid.UUID(int=10_000)) not in scanned


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["open", "decrypt"])
async def test_private_search_failure_is_unavailable_not_empty(client, monkeypatch, failure):
    from contextlib import asynccontextmanager

    import app.api.search as search_api
    from tests.regimen_search_cases import make_private_search_case

    case = await make_private_search_case(client)
    assert (await case.search(client)).status_code == 200

    @asynccontextmanager
    async def broken_open(*args, **kwargs):
        raise RuntimeError("Zinnia sentinel exception")
        yield  # pragma: no cover

    def broken_decrypt(*args):
        raise RuntimeError("Zinnia sentinel exception")

    monkeypatch.setattr(
        search_api,
        "open_family_cipher" if failure == "open" else "decrypt_payload",
        broken_open if failure == "open" else broken_decrypt,
        raising=False,
    )
    response = await case.search(client, include=True)
    assert response.status_code == 503
    assert response.json() == {"detail": "Private regimen search is unavailable. Try again."}
    assert "Zinnia sentinel" not in response.text
    assert "no-store" in response.headers["cache-control"]
    assert (await case.search(client)).status_code == 200


@pytest.mark.asyncio
async def test_private_search_browser_fixture_keeps_stopped_and_active_namesakes(client):
    """Twin: web/e2e/tests/regimen-search-private.spec.ts; use the real write contract."""
    import datetime
    import uuid

    from sqlalchemy import update

    import app.db as db
    from app.models.supplement import Supplement

    token, family, member = await _ctx(client, "search-browser-fixture@example.com")
    base = f"/families/{family}"
    headers = _auth(token)
    data = {
        "member_id": member,
        "kind": "medication",
        "name": "Zinnia fixture medicine",
        "exclude_from_processing": True,
        "frequency": "daily",
        "started_on": "2026-09-01",
    }
    created = await client.post(f"{base}/supplements", headers=headers, json=data)
    assert created.status_code == 201, created.text
    assert created.json()["active"] is True
    target = created.json()["id"]
    stopped = await client.patch(
        f"{base}/supplements/{target}",
        headers=headers,
        json={"active": False, "ended_on": "2026-09-06"},
    )
    assert stopped.status_code == 200, stopped.text
    assert stopped.json()["id"] == target
    assert stopped.json()["active"] is False
    assert stopped.json()["ended_on"] == "2026-09-06"
    active = await client.post(f"{base}/supplements", headers=headers, json=data)
    assert active.status_code == 201, active.text
    assert active.json()["active"] is True
    assert target != active.json()["id"]
    # Match make_private_search_case: SQLite's seconds-only server default otherwise
    # compares differently from SQLAlchemy's fractional-second keyset cursor binds.
    async with db.SessionLocal() as session:
        await session.execute(
            update(Supplement)
            .where(Supplement.id.in_([uuid.UUID(target), uuid.UUID(active.json()["id"])]))
            .values(created_at=datetime.datetime(2026, 9, 7, tzinfo=datetime.UTC))
        )
        await session.commit()
    result = await client.get(
        f"{base}/search",
        headers=headers,
        params={"q": data["name"], "include_own_private_regimen": True},
    )
    assert result.status_code == 200, result.text
    hits = [hit for hit in result.json()["hits"] if hit["kind"] == "supplement"]
    assert {hit["id"] for hit in hits} == {target, active.json()["id"]}
    assert all(hit["member_id"] == member and hit["regimen_kind"] == "medication" for hit in hits)
    assert result.json()["truncated"] is False
    # A further active namesake must still require review; fixture setup never bypasses it.
    duplicate = await client.post(f"{base}/supplements", headers=headers, json=data)
    assert duplicate.status_code == 409, duplicate.text
    assert duplicate.json()["detail"]["code"] == "regimen_duplicate_review_required"


@pytest.mark.asyncio
async def test_private_search_ranks_names_brands_typos_and_inactive_rows(client):
    from tests.regimen_search_cases import make_private_search_case

    case = await make_private_search_case(client)
    response = await client.patch(
        f"/families/{case.family}/supplements/{case.own_id}",
        headers=_auth(case.token),
        json={"active": False, "brand": "FixtureBrand"},
    )
    assert response.status_code == 200
    for query in ["  ZINNIA SENTINEL SELF  ", "fixturebrand", "sentinell"]:
        response = await case.search(client, include=True, q=query)
        assert response.status_code == 200
        assert case.own_id in {h["id"] for h in response.json()["hits"]}
    response = await case.search(client, include=True, q="not a match")
    assert response.status_code == 200
    assert response.json()["hits"] == []
    assert response.json()["truncated"] is False


@pytest.mark.asyncio
async def test_private_search_drops_unknown_stored_kind_without_invalid_discriminator(client):
    from tests.regimen_search_cases import make_private_search_case

    case = await make_private_search_case(client, kind="custom")
    response = await case.search(client, include=True)
    assert response.status_code == 200
    assert {h["id"] for h in response.json()["hits"]} == {case.public_id}
    assert response.json()["hits"][0]["regimen_kind"] is None


@pytest.mark.asyncio
async def test_search_sentinels_absent_from_audit_and_logs(client, monkeypatch, caplog):
    import uuid
    from contextlib import asynccontextmanager

    from sqlalchemy import select

    import app.api.search as search_api
    import app.db as db
    from app.audit.log import AUDIT_FIXED_REASON
    from app.models.audit import AuditAction, AuditLog
    from app.security.boundary import open_family_cipher
    from tests.regimen_search_cases import make_private_search_case

    case = await make_private_search_case(client)
    assert (await case.search(client)).status_code == 200
    async with db.SessionLocal() as session:
        before = set((await session.scalars(select(AuditLog.id))).all())
    opens = []

    @asynccontextmanager
    async def observed(*args, **kwargs):
        opens.append(kwargs)
        async with open_family_cipher(*args, **kwargs) as cipher:
            yield cipher

    monkeypatch.setattr(search_api, "open_family_cipher", observed, raising=False)
    response = await case.search(client, include=True)
    assert response.status_code == 200
    assert case.own_id in {h["id"] for h in response.json()["hits"]}
    assert opens == [{"reason": "own private regimen search", "for_write": False}]
    async with db.SessionLocal() as session:
        rows = (await session.scalars(select(AuditLog).where(AuditLog.id.not_in(before)))).all()
        assert {r.action for r in rows} == {AuditAction.key_unwrap, AuditAction.record_read}
        assert all(
            r.actor_id == str(case.user_id) and r.family_id == uuid.UUID(case.family) for r in rows
        )
        # The people's names, the private search, and the names again under its lock.
        assert {r.reason for r in rows} == {"3 key unwraps", AUDIT_FIXED_REASON}
        assert all("Zinnia" not in str((r.reason, r.resource)) for r in rows)
    assert "Zinnia sentinel" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("private", [False, True])
@pytest.mark.parametrize(
    "mutation", ["delete", "privacy", "member", "kind", "unlink", "membership", "session"]
)
async def test_private_search_final_assembly_reads_fresh_columns(
    client, monkeypatch, private, mutation
):
    """A deterministic stale-ORM check, not evidence of PostgreSQL isolation."""
    import uuid

    from sqlalchemy import delete, update

    import app.api.search as search_api
    from app.models.family import FamilyMember, Membership
    from app.models.supplement import Supplement
    from app.models.user import User
    from tests.regimen_search_cases import make_private_search_case

    case = await make_private_search_case(client)
    original = search_api.record_audit
    target = uuid.UUID(case.own_id if private else case.public_id)
    before = await case.search(client, include=private)
    assert str(target) in {h["id"] for h in before.json()["hits"]}

    async def mutate_after_candidates(session, **kwargs):
        await original(session, **kwargs)
        if mutation == "delete":
            statement = delete(Supplement).where(Supplement.id == target)
        elif mutation in {"privacy", "member", "kind"}:
            values = {
                "privacy": {"exclude_from_processing": not private},
                "member": {"member_id": uuid.UUID(case.other_member)},
                "kind": {"kind": "supplement"},
            }[mutation]
            statement = update(Supplement).where(Supplement.id == target).values(**values)
        elif mutation == "unlink":
            statement = (
                update(FamilyMember)
                .where(FamilyMember.id == uuid.UUID(case.member))
                .values(user_id=None)
            )
        elif mutation == "membership":
            statement = delete(Membership).where(
                Membership.family_id == uuid.UUID(case.family), Membership.user_id == case.user_id
            )
        else:
            statement = (
                update(User)
                .where(User.id == case.user_id)
                .values(token_version=User.token_version + 1)
            )
        await session.execute(statement.execution_options(synchronize_session=False))

    monkeypatch.setattr(search_api, "record_audit", mutate_after_candidates)
    response = await case.search(client, include=private)
    assert response.status_code == ({"membership": 403, "session": 401}.get(mutation, 200))
    if not private and mutation == "unlink":
        assert str(target) in response.text  # public records do not require self
    else:
        assert str(target) not in response.text
        assert (
            "Zinnia sentinel self" if private else "Zinnia sentinel public"
        ) not in response.text.replace('"query":"Zinnia sentinel"', "")


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["medication", "supplement"])
@pytest.mark.parametrize("include", [False, True])
async def test_cached_reminder_privacy_rechecked_after_candidates(
    client, monkeypatch, kind, include
):
    """Deterministic final-assembly check, not evidence of PostgreSQL isolation."""
    import uuid

    from sqlalchemy import update

    import app.api.search as search_api
    from app.models.supplement import Supplement
    from tests.regimen_search_cases import add_search_reminder_controls, make_private_search_case

    case = await make_private_search_case(client, kind=kind)
    reminder_id, control_event_id = await add_search_reminder_controls(client, case)
    before = await case.search(client, token=case.other_token, include=include)
    assert before.status_code == 200
    assert {case.public_id, reminder_id, control_event_id} <= {
        hit["id"] for hit in before.json()["hits"]
    }
    original = search_api._revalidate_regimen_hits

    async def privatize_after_candidates(session, family_id, current, public_hits, private_hits):
        # Assert the named reminder survived the first guard and the private scan finished.
        assert any(
            str(hit.id) == reminder_id and hit.title == "Take Zinnia sentinel public"
            for hit in public_hits
        )
        assert {str(hit.id) for hit in private_hits} == ({case.other_id} if include else set())
        await session.execute(
            update(Supplement)
            .where(Supplement.id == uuid.UUID(case.public_id))
            .values(exclude_from_processing=True)
            .execution_options(synchronize_session=False)
        )
        return await original(session, family_id, current, public_hits, private_hits)

    monkeypatch.setattr(search_api, "_revalidate_regimen_hits", privatize_after_candidates)
    response = await case.search(client, token=case.other_token, include=include)
    assert response.status_code == 200
    assert "Zinnia sentinel public" not in response.text
    ids = {hit["id"] for hit in response.json()["hits"]}
    assert not {case.public_id, reminder_id} & ids
    assert ids == {control_event_id} | ({case.other_id} if include else set())


@pytest.mark.asyncio
async def test_private_search_empty_match_still_rechecks_membership(client, monkeypatch):
    import uuid

    from sqlalchemy import delete

    import app.api.search as search_api
    from app.models.family import Membership
    from tests.regimen_search_cases import make_private_search_case

    case = await make_private_search_case(client)
    original = search_api.record_audit

    async def remove_membership(session, **kwargs):
        await original(session, **kwargs)
        await session.execute(
            delete(Membership).where(
                Membership.family_id == uuid.UUID(case.family), Membership.user_id == case.user_id
            )
        )

    monkeypatch.setattr(search_api, "record_audit", remove_membership)
    response = await case.search(client, include=True, q="no match")
    assert response.status_code == 403


def test_private_search_contract_is_opt_in_with_explicit_unavailable_response():
    from app.main import app

    spec = app.openapi()
    route = spec["paths"]["/families/{family_id}/search"]["get"]
    params = {p["name"]: p for p in route["parameters"]}
    assert "include_own_private_regimen" in params
    assert params["include_own_private_regimen"]["schema"]["default"] is False
    assert params["include_own_private_regimen"]["required"] is False
    assert (
        route["responses"]["503"]["description"]
        == "Private regimen search is unavailable; retry this request."
    )
    assert not any(
        path.startswith("/api/v1") and path.endswith("/search") for path in spec["paths"]
    )
