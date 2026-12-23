"""A reading saved from document review keeps a link to its document.

The link is Tier-0 and points inside one family at one person's document. It goes when the
document goes, a mirror in another family never carries it, and no API key, hub or report shows
which private document a reading came from.
"""

from __future__ import annotations

import datetime
import io
import json
import uuid
import zipfile

import pytest
from sqlalchemy import select, update

import app.db as db
from app.models.document import Document
from app.models.measurement import Measurement, MeasurementChunk
from tests.hub_helpers import enable_flag, hub_data, stat_tile
from tests.quota_cases import legacy_create_unit
from tests.recent_auth_cases import proof_headers
from tests.test_api_v1 import PASSWORD, _auth, _ctx, _mint
from tests.test_measurement_compaction import _compact, _seed_device_days
from tests.test_viewer_emit import shard_payload

pytestmark = pytest.mark.asyncio

AT = datetime.datetime.now(datetime.UTC) - datetime.timedelta(hours=2)


async def _document(client, token, fid, mid, *, private: bool = False) -> str:
    up = await client.post(
        f"/families/{fid}/documents",
        files={"file": ("letter.txt", b"Weight 81.2 kg", "text/plain")},
        data={
            "member_id": mid,
            "document_type": "other",
            "exclude_from_processing": str(private).lower(),
        },
        headers=_auth(token),
    )
    assert up.status_code == 201, up.text
    return up.json()[0]["id"]


def _body(mid: str, document_id: str | None = None, **extra) -> dict:
    return {
        "member_id": mid,
        "metric_type": "weight",
        "value": 81.2,
        "unit": "kg",
        "measured_at": AT.isoformat(),
        "source": "lab_import",
        **({"document_id": document_id} if document_id else {}),
        **extra,
    }


async def _log(client, token, fid, body: dict, status: int = 201) -> dict:
    r = await client.post(f"/families/{fid}/measurements", json=body, headers=_auth(token))
    assert r.status_code == status, r.text
    return r.json()


async def _listed(client, token, fid) -> list[dict]:
    r = await client.get(f"/families/{fid}/measurements", headers=_auth(token))
    assert r.status_code == 200, r.text
    return r.json()


async def test_the_link_is_stored_and_listed_and_a_manual_reading_has_none(client):
    token, fid, mid = await _ctx(client, "reading-doc@example.com")
    did = await _document(client, token, fid, mid)
    linked = await _log(client, token, fid, _body(mid, did))
    assert linked["document_id"] == did
    manual = await _log(
        client, token, fid, {"member_id": mid, "metric_type": "weight", "value": 80, "unit": "kg"}
    )
    assert manual["document_id"] is None
    assert {r["id"]: r["document_id"] for r in await _listed(client, token, fid)} == {
        linked["id"]: did,
        manual["id"]: None,
    }


async def test_another_persons_or_familys_document_is_never_linked(client):
    token, fid, mid = await _ctx(client, "reading-doc-scope@example.com")
    other_token, other_fid, other_mid = await _ctx(client, "reading-doc-other@example.com")
    relative = await client.post(
        f"/families/{fid}/members", json={"display_name": "Relative"}, headers=_auth(token)
    )
    assert relative.status_code == 201, relative.text
    for did in (
        await _document(client, other_token, other_fid, other_mid),
        str(uuid.uuid4()),
    ):
        # Not in this family: the reading is kept and has no link.
        assert (await _log(client, token, fid, _body(mid, did)))["document_id"] is None
    relatives = await _document(client, token, fid, relative.json()["id"])
    refused = await _log(client, token, fid, _body(mid, relatives), status=404)
    assert refused["detail"] == "linked document not found"
    assert [r["document_id"] for r in await _listed(client, token, fid)] == [None, None]


async def test_deleting_the_document_keeps_the_reading_and_a_replay_still_answers(client):
    token, fid, mid = await _ctx(client, "reading-doc-delete@example.com")
    did = await _document(client, token, fid, mid)
    headers = {**_auth(token), "Idempotency-Key": uuid.uuid4().hex}
    url = f"/families/{fid}/measurements"
    first = await client.post(url, json=_body(mid, did), headers=headers)
    assert first.status_code == 201, first.text
    gone = await client.delete(f"/families/{fid}/documents/{did}", headers=_auth(token))
    assert gone.status_code == 204, gone.text
    [row] = await _listed(client, token, fid)
    assert (row["id"], row["value"], row["document_id"]) == (first.json()["id"], 81.2, None)
    replay = await client.post(url, json=_body(mid, did), headers=headers)
    assert replay.status_code == 201, replay.text
    assert replay.json()["id"] == row["id"]
    # A phone that was offline sends its reading only now: it is kept, without the link.
    late = {**_auth(token), "Idempotency-Key": uuid.uuid4().hex}
    queued = await client.post(url, json=_body(mid, did, value=79), headers=late)
    assert queued.status_code == 201, queued.text
    assert queued.json()["document_id"] is None


async def test_saving_the_same_reading_again_from_a_document_links_the_stored_one(client):
    token, fid, mid = await _ctx(client, "reading-doc-again@example.com")
    did = await _document(client, token, fid, mid)
    first = await _log(client, token, fid, _body(mid, overwrite=True))
    assert first["document_id"] is None
    await _log(client, token, fid, _body(mid, did, overwrite=True))
    [row] = await _listed(client, token, fid)
    assert row["document_id"] == did
    # A reading that replaces it says where it came from itself.
    await _log(client, token, fid, _body(mid, overwrite=True))
    [row] = await _listed(client, token, fid)
    assert row["document_id"] is None


async def test_an_edit_keeps_the_link_and_a_batch_ignores_it(client):
    token, fid, mid = await _ctx(client, "reading-doc-batch@example.com")
    did = await _document(client, token, fid, mid)
    linked = await _log(client, token, fid, _body(mid, did))
    edited = await client.patch(
        f"/families/{fid}/measurements/{linked['id']}", json={"value": 82}, headers=_auth(token)
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["document_id"] == did
    batch = await client.post(
        f"/families/{fid}/measurements/batch",
        json={"measurements": [_body(mid, did, metric_type="height", unit="cm", value=180)]},
        headers=_auth(token),
    )
    assert batch.status_code == 201, batch.text
    async with db.SessionLocal() as s:
        links = (await s.execute(select(Measurement.metric_type, Measurement.document_id))).all()
    assert {m.value: d for m, d in links} == {"weight": uuid.UUID(did), "height": None}


async def _second_family(client, token) -> tuple[str, str]:
    """(family id, the same person's member id there)"""
    second = await legacy_create_unit(
        client, "/units", json={"name": "Second", "password": PASSWORD}, headers=_auth(token)
    )
    assert second.status_code == 201, second.text
    fid = second.json()["id"]
    members = (await client.get(f"/families/{fid}/members", headers=_auth(token))).json()
    return fid, next(m["id"] for m in members if m["is_self"])


async def test_a_mirror_in_another_family_has_no_link(client):
    token, fid, mid = await _ctx(client, "reading-doc-mirror@example.com")
    second, _ = await _second_family(client, token)
    did = await _document(client, token, fid, mid)
    await _log(client, token, fid, _body(mid, did))
    [mirror] = await _listed(client, token, second)
    assert mirror["value"] == 81.2 and mirror["document_id"] is None


async def test_an_api_key_never_learns_of_a_private_document(client):
    token, fid, mid = await _ctx(client, "reading-doc-pat@example.com")
    pat = await _mint(client, token, ["measurements:read", "measurements:write"])
    # Logged in the other family first: a second save here then keeps the copy and links it.
    second, second_mid = await _second_family(client, token)
    await _log(client, token, second, _body(second_mid))
    did = await _document(client, token, fid, mid)
    kept = await _log(client, token, fid, _body(mid, did, overwrite=True))
    assert kept["document_id"] == did

    async def seen() -> set[str | None]:
        out = set()
        for path in ("measurements", "measurements/latest"):
            r = await client.get(f"/api/v1/{path}", headers=_auth(pat))
            assert r.status_code == 200, r.text
            [row] = r.json()
            assert row["value"] == 81.2  # the reading itself is not private
            out.add(row["document_id"])
        # A kept copy is answered with the link it has.
        again = await client.post(
            "/api/v1/measurements", json=_body(mid, overwrite=True), headers=_auth(pat)
        )
        assert again.status_code == 201, again.text
        out.add(again.json()["document_id"])
        batch = await client.post(
            "/api/v1/measurements/batch",
            json={"measurements": [_body(mid, overwrite=True)]},
            headers=_auth(pat),
        )
        assert batch.status_code == 201, batch.text
        out.update(row["document_id"] for row in batch.json())
        return out

    assert await seen() == {did}
    async with db.SessionLocal() as s:
        await s.execute(
            update(Document)
            .where(Document.id == uuid.UUID(did))
            .values(exclude_from_processing=True)
        )
        await s.commit()
    assert await seen() == {None}
    # Nor may it link a reading to one: the answer is the one for a document that isn't there.
    unlinked = await client.post(
        "/api/v1/measurements", json=_body(mid, did, value=70), headers=_auth(pat)
    )
    assert unlinked.status_code == 201, unlinked.text
    # Its owner still sees the first link, and that the second was not made.
    links = {r["value"]: r["document_id"] for r in await _listed(client, token, fid)}
    assert links == {81.2: did, 70: None}


async def test_hub_and_report_never_name_the_document(client):
    token, fid, mid = await _ctx(client, "reading-doc-report@example.com")
    await enable_flag("hub_builder")
    did = await _document(client, token, fid, mid, private=True)
    await _log(client, token, fid, _body(mid, did))
    tile = await hub_data(client, token, fid, mid, [stat_tile("w", "weight")])
    report = await client.get(
        f"/families/{fid}/members/{mid}/report",
        params={"sections": "measurements"},
        headers=_auth(token),
    )
    assert report.status_code == 200, report.text
    for text in (json.dumps(tile), report.text):
        assert "81.2" in text  # the reading is there
        assert did not in text


@pytest.mark.parametrize(("source", "linked"), [("lab_import", False), ("device", True)])
async def test_a_scanned_or_linked_reading_is_never_packed(client, source, linked):
    """Packed readings have no column for the link, so ``lab_import`` must stay out, and so must
    a linked reading of any other source."""
    token, fid, mid = await _ctx(client, "reading-doc-pack@example.com")
    did = await _document(client, token, fid, mid)
    day = datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=100)
    seeded = await _seed_device_days(client, token, fid, mid, days=[day.date()])
    async with db.SessionLocal() as s:
        await s.execute(
            update(Measurement).values(
                source=source, document_id=uuid.UUID(did) if linked else None
            )
        )
        await s.commit()
    await _compact(fid)
    async with db.SessionLocal() as s:
        assert (await s.scalars(select(MeasurementChunk))).all() == []
        assert len((await s.scalars(select(Measurement.id))).all()) == seeded


async def test_the_link_survives_the_archive_and_drops_with_its_document(client):
    token, fid, mid = await _ctx(client, "reading-doc-archive@example.com")
    did = await _document(client, token, fid, mid)
    await _log(client, token, fid, _body(mid, did))
    archive = await client.get(
        f"/families/{fid}/archive", headers=await proof_headers(client, _auth(token), fid)
    )
    assert archive.status_code == 200, archive.text
    without = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(archive.content)) as z,
        zipfile.ZipFile(without, "w") as cut,
    ):
        [row] = json.loads(z.read("data/measurements.json"))
        assert row["document_id"] == did
        boot = shard_payload(z.read("viewer/data/boot.js").decode(), "boot")
        [entry] = [d for d in boot["datasets"] if d["key"] == "measurements"]
        shard = shard_payload(z.read(f"viewer/data/{entry['files'][0]}").decode(), "measurements")
        assert [r["document_id"] for r in shard["rows"]] == [did]
        for name in z.namelist():
            cut.writestr(name, b"[]" if name == "data/documents.json" else z.read(name))

    for n, (blob, linked) in enumerate(((archive.content, True), (without.getvalue(), False))):
        target, target_fid, _ = await _ctx(client, f"reading-doc-import-{n}@example.com")
        imported = await client.post(
            f"/families/{target_fid}/archive/import",
            files={"file": ("archive.zip", blob, "application/zip")},
            headers=_auth(target),
        )
        assert imported.status_code == 200, imported.text
        [row] = await _listed(client, target, target_fid)
        documents = (
            await client.get(f"/families/{target_fid}/documents", headers=_auth(target))
        ).json()
        assert [d["id"] for d in documents] == ([row["document_id"]] if linked else [])
        assert row["document_id"] != did
