"""Scaling regressions for documents/search/RAG.

Guards: (1) the encrypted document blob is deferred — list/metadata queries never load
it, while download/parse/share paths fetch it explicitly; (2) collection zips build one
slice at a time into a spooled file and stream out; (3) global search reports truncation
for EVERY capped per-type scan and bounds decrypted document-text bytes; (4) the RAG
reindex is incremental (pg lane — SQLite has no vector table, see conftest).
"""

from __future__ import annotations

import asyncio
import io
import uuid
import zipfile
from contextlib import asynccontextmanager

import pytest
from sqlalchemy import inspect as sa_inspect
from sqlalchemy import select

from app import db
from app.models.document import Document
from tests.account_acceptance import valid_acceptance
from tests.capability_client import document_content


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


async def _upload(client, token, unit_id, self_id, *, name, data, content_type="application/pdf"):
    r = await client.post(
        f"/families/{unit_id}/documents",
        files={"file": (name, data, content_type)},
        data={"member_id": self_id, "document_type": "other"},
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    return r.json()[0]


# --- (a) deferred blob: metadata queries never load the ciphertext --------------


@pytest.mark.asyncio
async def test_document_queries_do_not_load_blob(client):
    token, unit_id, self_id = await _ctx(client, "defer@example.com")
    await _upload(client, token, unit_id, self_id, name="big.pdf", data=b"%PDF-1.4 " + b"x" * 5000)

    # The list endpoint still works over Tier-0 metadata.
    docs = (await client.get(f"/families/{unit_id}/documents", headers=_auth(token))).json()
    assert len(docs) == 1 and docs[0]["size_bytes"] == 5009

    # A plain ORM load of a Document leaves content_ciphertext UNLOADED (deferred).
    async with db.SessionLocal() as s:
        doc = (await s.execute(select(Document))).scalars().first()
        assert doc is not None
        assert "content_ciphertext" in sa_inspect(doc).unloaded, (
            "content_ciphertext must be deferred so list/metadata queries never drag the blob"
        )


# --- (b) download still returns the exact bytes ---------------------------------


@pytest.mark.asyncio
async def test_download_returns_exact_bytes_with_deferred_blob(client):
    token, unit_id, self_id = await _ctx(client, "dl@example.com")
    payload = b"%PDF-1.4 confidential" + bytes(range(256))
    doc = await _upload(client, token, unit_id, self_id, name="r.pdf", data=payload)
    got = await client.get(
        f"/families/{unit_id}/documents/{doc['id']}/content", headers=_auth(token)
    )
    assert got.status_code == 200
    assert got.content == payload


@pytest.mark.asyncio
async def test_collection_zip_download_streams_correct_bytes(client):
    token, unit_id, self_id = await _ctx(client, "zipdl@example.com")
    files = {"a.bin": b"A" * 1000, "b.bin": b"B" * 2000}
    r = await client.post(
        f"/families/{unit_id}/collections",
        files=[("files", (n, d, "application/octet-stream")) for n, d in files.items()],
        data={"member_id": self_id, "name": "Study"},
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    col_id = r.json()["id"]
    ids = {d["filename"]: d["id"] for d in r.json()["documents"]}

    z = await client.get(f"/families/{unit_id}/collections/{col_id}/download", headers=_auth(token))
    assert z.status_code == 200
    assert z.headers["content-type"].startswith("application/zip")
    # Members are server-named "<document id>.<safe suffix>".
    with zipfile.ZipFile(io.BytesIO(z.content)) as zf:
        assert sorted(zf.namelist()) == sorted(f"{ids[name]}.bin" for name in files)
        for name, data in files.items():
            assert zf.read(f"{ids[name]}.bin") == data


@pytest.mark.asyncio
async def test_public_share_link_still_serves_document_and_collection(client):
    token, unit_id, self_id = await _ctx(client, "pub@example.com")
    payload = b"%PDF-1.4 shared with a physician"
    doc = await _upload(client, token, unit_id, self_id, name="labs.pdf", data=payload)
    link = (
        await client.post(
            f"/families/{unit_id}/documents/{doc['id']}/share-links",
            json={"expires_in_days": 7, "password_protect": False},
            headers=_auth(token),
        )
    ).json()
    view = await document_content(client, link["token"])
    assert view.status_code == 200
    assert view.content == payload

    # Collection link → a sealed copy of each slice.
    r = await client.post(
        f"/families/{unit_id}/collections",
        files=[("files", ("s1.bin", b"slice-1", "application/octet-stream"))],
        data={"member_id": self_id, "name": "MRI"},
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    col_link = (
        await client.post(
            f"/families/{unit_id}/collections/{r.json()['id']}/share-links",
            json={"expires_in_days": 7, "password_protect": False},
            headers=_auth(token),
        )
    ).json()
    got = await document_content(client, col_link["token"])
    assert got.status_code == 200
    assert got.content == b"slice-1"


# --- (c) parse pipeline (inline dispatcher) end-to-end ---------------------------


@pytest.mark.asyncio
async def test_parse_and_extract_review_still_work(client):
    token, unit_id, self_id = await _ctx(client, "parse@example.com")
    text = b"Clinic letter 27/05/2025\nWeight 82.5 kg at visit\n"
    doc = await _upload(
        client, token, unit_id, self_id, name="visit.txt", data=text, content_type="text/plain"
    )
    # InlineDispatcher parses during the upload request.
    fresh = (
        await client.get(f"/families/{unit_id}/documents/{doc['id']}", headers=_auth(token))
    ).json()
    assert fresh["parse_status"] == "parsed"
    assert fresh["extracted_count"] >= 1

    review = await client.post(
        f"/families/{unit_id}/documents/{doc['id']}/extract", headers=_auth(token)
    )
    assert review.status_code == 200, review.text
    body = review.json()
    assert "82.5" in body["text_preview"]
    assert any(c["metric_type"] == "weight" and c["value"] == 82.5 for c in body["candidates"])


# --- (d) search truncation + doc-text budget --------------------------------------


@pytest.mark.asyncio
async def test_search_truncated_when_corpus_exceeds_row_cap(client, monkeypatch):
    # Encrypted search, first phase: the transient index covers the whole corpus up to
    # search_cache_max_rows; beyond it the family is reported truncated (not silently dropped).
    from app.config import get_settings
    from app.services import search_index

    token, unit_id, self_id = await _ctx(client, "trunc@example.com")

    # Control: nothing near any cap → not truncated.
    r0 = (await client.get(f"/families/{unit_id}/search?q=cardio", headers=_auth(token))).json()
    assert r0["truncated"] is False

    for i in range(3):
        ev = await client.post(
            f"/families/{unit_id}/events",
            json={
                "member_id": self_id,
                "event_type": "appointment",
                "title": f"Cardio check {i}",
                "scheduled_for": "2030-01-0" + str(i + 1),
            },
            headers=_auth(token),
        )
        assert ev.status_code == 201, ev.text

    # 3 events but the index is capped to 2 rows → the EVENTS still surface, and the response
    # says truncated=true rather than silently dropping the oldest.
    monkeypatch.setattr(get_settings(), "search_cache_max_rows", 2, raising=False)
    search_index.clear_all()
    res = (await client.get(f"/families/{unit_id}/search?q=cardio", headers=_auth(token))).json()
    assert res["truncated"] is True
    assert any(h["kind"] == "event" for h in res["hits"])


@pytest.mark.asyncio
async def test_search_without_a_text_budget_reads_document_names_only(client, monkeypatch):
    from app.config import get_settings

    token, unit_id, self_id = await _ctx(client, "budget@example.com")
    await _upload(
        client,
        token,
        unit_id,
        self_id,
        name="letter.txt",
        data=b"the zebra result was normal",
        content_type="text/plain",
    )

    # By default document texts are read → a body word matches.
    res = (await client.get(f"/families/{unit_id}/search?q=zebra", headers=_auth(token))).json()
    assert any(h["kind"] == "document" for h in res["hits"])
    assert res["truncated"] is False

    # A budget of 0 leaves them out; a body-only word no longer matches.
    monkeypatch.setattr(get_settings(), "search_doc_scan_bytes", 0)
    capped = (await client.get(f"/families/{unit_id}/search?q=zebra", headers=_auth(token))).json()
    assert not any(h["kind"] == "document" for h in capped["hits"])
    assert capped["truncated"] is False


async def _documents_with_texts(
    client, texts: list[str], *, private: int | None = None, events: tuple[str, ...] = ()
):
    """One document per text, newest first, all in one family."""
    import datetime

    from app import db
    from app.models.document import DocumentType
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal

    token, unit_id, self_id = await _ctx(client, "texts@example.com")
    now = datetime.datetime.now(datetime.UTC)
    async with db.SessionLocal() as session:
        async with open_family_cipher(
            session, uuid.UUID(unit_id), Principal.user("test"), reason="test"
        ) as cipher:
            for i, text in enumerate(texts):
                doc = Document(
                    id=uuid.uuid4(),
                    family_id=uuid.UUID(unit_id),
                    member_id=uuid.UUID(self_id),
                    filename=f"report-{i}.txt",
                    content_type="text/plain",
                    size_bytes=len(text),
                    document_type=DocumentType.other,
                    exclude_from_processing=i == private,
                    created_at=now - datetime.timedelta(minutes=i),
                )
                doc.content_ciphertext = b"unused"
                doc.text_ciphertext = cipher.encrypt_str(
                    text, context=doc.aad_context("text_ciphertext")
                )
                session.add(doc)
        await session.commit()

    for title in events:
        res = await client.post(
            f"/families/{unit_id}/events",
            headers=_auth(token),
            json={
                "member_id": self_id,
                "title": title,
                "event_type": "appointment",
                "scheduled_for": "2026-12-01",
            },
        )
        assert res.status_code == 201, res.text

    async def search(q: str) -> tuple[list[str], bool]:
        res = await client.get(f"/families/{unit_id}/search?q={q}", headers=_auth(token))
        assert res.status_code == 200, res.text
        body = res.json()
        assert len(body["hits"]) >= len(events)
        files = [h["title"] for h in body["hits"] if h["kind"] == "document"]
        return files, body["truncated"]

    return search


@pytest.mark.asyncio
async def test_search_reads_the_whole_text_of_every_document(client):
    texts = ["nothing here"] * 330
    texts[0] = "x " * 5_000 + "Zebra finding"  # past byte 10,000
    texts[310] = "an old zebra"
    search = await _documents_with_texts(client, texts)
    assert await search("zebra") == (["report-0.txt", "report-310.txt"], False)


@pytest.mark.asyncio
async def test_search_never_matches_the_text_of_a_private_document(client):
    search = await _documents_with_texts(client, ["zebra one", "zebra two"], private=0)
    assert await search("zebra") == (["report-1.txt"], False)


@pytest.mark.asyncio
async def test_search_holds_one_small_batch_of_document_texts_at_a_time(client, monkeypatch):
    from app.services import search_index

    monkeypatch.setattr(search_index, "_DOC_BATCH_BYTES", 50_000)
    batches: list[int] = []
    match = search_index._match_texts  # noqa: SLF001

    def measured(cipher, rows, needle):
        batches.append(sum(len(row.text_ciphertext) for row in rows))
        return match(cipher, rows, needle)

    monkeypatch.setattr(search_index, "_match_texts", measured)
    search = await _documents_with_texts(client, ["y" * 20_000] * 20 + ["zebra"])
    assert await search("zebra") == (["report-20.txt"], False)
    assert max(batches) <= 50_000
    assert len(batches) == 10


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "limit",
    [
        ("search_doc_scan_bytes", 60_000, ["report-0.txt"]),
        ("search_doc_scan_seconds", 0.0, []),
    ],
)
async def test_search_says_when_it_did_not_read_every_document(client, monkeypatch, limit):
    from app.config import get_settings
    from app.services import search_index

    setting, value, found = limit
    monkeypatch.setattr(search_index, "_DOC_BATCH_BYTES", 50_000)
    monkeypatch.setattr(get_settings(), setting, value)
    search = await _documents_with_texts(client, ["zebra " + "y" * 30_000] * 3)
    assert await search("zebra") == (found, True)


@pytest.mark.asyncio
async def test_a_small_text_budget_still_reads_the_newest_documents(client, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "search_doc_scan_bytes", 70_000)  # under one batch
    search = await _documents_with_texts(client, ["zebra " + "y" * 30_000] * 3)
    assert await search("zebra") == (["report-0.txt", "report-1.txt"], True)


@pytest.mark.asyncio
async def test_a_text_over_the_budget_does_not_hide_the_smaller_ones(client, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "search_doc_scan_bytes", 10_000)
    search = await _documents_with_texts(client, ["zebra " + "y" * 30_000, "zebra"])
    assert await search("zebra") == (["report-1.txt"], True)


@pytest.mark.asyncio
async def test_a_search_goes_on_when_another_sign_in_searches_too(client, monkeypatch):
    from app.services import search_index

    monkeypatch.setattr(search_index, "_DOC_BATCH_BYTES", 50_000)
    search = await _documents_with_texts(client, ["zebra", *["y" * 30_000] * 4])
    match, others = search_index._match_texts, []  # noqa: SLF001

    def beside(cipher, rows, needle):
        (family_id, session_id) = next(iter(search_index._scan_turns))  # noqa: SLF001
        assert session_id is not None
        others.append(search_index._Turn())  # noqa: SLF001
        search_index._scan_turns[family_id, uuid.uuid4()] = others[-1]  # noqa: SLF001
        return match(cipher, rows, needle)

    monkeypatch.setattr(search_index, "_match_texts", beside)
    assert await search("zebra") == (["report-0.txt"], False)
    assert len(others) > 1


@pytest.mark.asyncio
async def test_a_newer_search_of_the_same_sign_in_stops_the_older_one(client, monkeypatch):
    from app.services import search_index

    monkeypatch.setattr(search_index, "_DOC_BATCH_BYTES", 50_000)
    search = await _documents_with_texts(client, ["y" * 30_000] * 5 + ["zebra"])
    await search("nothing")
    match = search_index._match_texts  # noqa: SLF001
    loop, newer, read = asyncio.get_running_loop(), [], []

    def typed_on(cipher, rows, needle):
        read.append(needle)
        if not newer:  # while the first text of "zeb" is read, the person types on

            async def start() -> None:
                newer.append(asyncio.create_task(search("zebra")))
                while len(search_index._scan_turns) == 0 or turn is current():  # noqa: SLF001
                    await asyncio.sleep(0.005)

            turn = current()
            asyncio.run_coroutine_threadsafe(start(), loop).result(10)
        return match(cipher, rows, needle)

    def current():
        return next(iter(search_index._scan_turns.values()), None)  # noqa: SLF001

    monkeypatch.setattr(search_index, "_match_texts", typed_on)
    assert await search("zeb") == ([], True)
    assert read.count("zeb") == 1
    assert await newer[0] == (["report-5.txt"], False)


@pytest.mark.asyncio
async def test_search_answers_without_texts_when_every_scan_slot_is_taken(client, monkeypatch):
    from app.config import get_settings
    from app.services import search_index

    search = await _documents_with_texts(client, ["zebra"])
    assert await search("zebra") == (["report-0.txt"], False)
    monkeypatch.setattr(get_settings(), "search_doc_scan_seconds", 0.05)
    monkeypatch.setattr(search_index, "_scan_sem", asyncio.Semaphore(0))
    assert await search("zebra") == ([], True)
    # Nothing is left to read: the answer is whole, and doesn't wait.
    assert await search("report") == (["report-0.txt"], False)


@pytest.mark.asyncio
async def test_search_stops_reading_documents_when_the_list_is_full(client):
    search = await _documents_with_texts(client, ["zebra"] * 60)
    titles, truncated = await search("zebra")
    assert len(titles) == 50
    assert truncated


# --- (e) incremental reindex ------------------------------------------------------


def test_is_current_version_and_timestamp_logic():
    """Pure skip logic (SQLite lane): chunks are current only if built from the same
    content_version, by the active embedder, AND no earlier than the parent's last update.
    (State tuple is (min_version, max_version, built_at, all_built_by_active_embedder).)"""
    import datetime

    from app.rag.indexer import _is_current

    t1 = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
    t2 = datetime.datetime(2026, 1, 2, tzinfo=datetime.UTC)
    assert _is_current(None, 1, t1) is False  # no chunks yet
    assert _is_current((1, 1, t2, True), 1, t1) is True  # same version, built after update
    assert _is_current((1, 1, t1, True), 1, t2) is False  # edited after the chunks were built
    assert _is_current((1, 2, t2, True), 2, t1) is False  # mixed-version chunks → rebuild
    assert _is_current((1, 1, t2, True), 2, t1) is False  # version moved on
    assert _is_current((1, 1, t2, False), 1, t1) is False  # different embedder → rebuild
    # Naive (SQLite) and aware timestamps compare as UTC.
    assert _is_current((1, 1, t2.replace(tzinfo=None), True), 1, t1) is True


@pytest.mark.pg
@pytest.mark.asyncio
async def test_reindex_skips_unchanged_and_rebuilds_changed(pg_client):
    """Second reindex must be a no-op (same chunk rows); editing a record must rebuild
    only its chunks. Needs Postgres, so it runs in the pg lane."""
    from app.models.embedding import RecordChunk
    from app.rag.indexer import reindex_family

    email = f"reidx-{uuid.uuid4().hex[:10]}@example.com"
    token, unit_id, self_id = await _ctx(pg_client, email)
    family_id = uuid.UUID(unit_id)

    rec = await pg_client.post(
        f"/families/{unit_id}/records",
        json={
            "member_id": self_id,
            "record_type": "note",
            "title": "Endocrinology consult",
            "body": "Thyroid function stable.",
        },
        headers=_auth(token),
    )
    assert rec.status_code == 201, rec.text

    async with db.SessionLocal() as s:
        first = await reindex_family(s, family_id)
        await s.commit()
    assert first >= 1

    async def _chunk_ids() -> set[uuid.UUID]:
        async with db.SessionLocal() as s:
            return set(
                (
                    await s.execute(
                        select(RecordChunk.id).where(RecordChunk.family_id == family_id)
                    )
                ).scalars()
            )

    ids_after_first = await _chunk_ids()

    # Unchanged content → the second pass skips everything: no new chunk rows,
    # the existing rows (ids/nonces) untouched.
    async with db.SessionLocal() as s:
        second = await reindex_family(s, family_id)
        await s.commit()
    assert second == 0, "unchanged content must not be re-embedded/re-encrypted"
    assert await _chunk_ids() == ids_after_first

    # Edit the record → its chunks (and only its) are rebuilt.
    record_id = rec.json()["id"]
    patched = await pg_client.patch(
        f"/families/{unit_id}/records/{record_id}",
        json={"title": "Endocrinology consult (amended)"},
        headers=_auth(token),
    )
    assert patched.status_code == 200, patched.text
    async with db.SessionLocal() as s:
        third = await reindex_family(s, family_id)
        await s.commit()
    assert third >= 1, "an edited record must be re-chunked"
    ids_after_third = await _chunk_ids()
    assert ids_after_third != ids_after_first

    # full=True forces a rebuild even with nothing changed (the escape hatch).
    async with db.SessionLocal() as s:
        forced = await reindex_family(s, family_id, full=True)
        await s.commit()
    assert forced >= 1
    assert await _chunk_ids() != ids_after_third


@pytest.mark.asyncio
async def test_other_matches_never_crowd_out_a_document_text(client, monkeypatch):
    from app.api import search as search_api

    monkeypatch.setattr(search_api, "_TIER1_LIMIT", 2)
    search = await _documents_with_texts(client, ["a zebra"], events=("Zebra one", "Zebra two"))
    assert await search("zebra") == (["report-0.txt"], False)


@pytest.mark.asyncio
async def test_file_names_a_typo_away_come_after_a_document_text(client, monkeypatch):
    from app.api import search as search_api

    monkeypatch.setattr(search_api, "_TIER1_LIMIT", 2)
    # Every file is named "report-<n>.txt", one letter away from the search.
    search = await _documents_with_texts(client, ["-", "-", "-", "see the repart-0.txt file"])
    titles, _ = await search("repart-0.txt")
    assert titles == ["report-3.txt", "report-0.txt"]


@pytest.mark.asyncio
async def test_a_search_opens_documents_only_while_its_reader_has_access(client, monkeypatch):
    """Each batch asks again: a person removed during a long search gets no further texts."""
    from fastapi import HTTPException

    from app.api import search as search_api
    from app.services import search_index

    monkeypatch.setattr(search_index, "_DOC_BATCH_BYTES", 50_000)
    search = await _documents_with_texts(client, ["zebra " + "y" * 30_000] * 3)
    await search("zebra")  # the index is built, so only the text scan asks from here on
    opened: list[int] = []
    match, allowed = search_index._match_texts, search_api.require_family_access  # noqa: SLF001

    def count(cipher, rows, needle):
        opened.append(len(rows))
        return match(cipher, rows, needle)

    async def once_opened_refuse(*args, **kwargs):
        if opened:
            raise HTTPException(403, "removed")
        return await allowed(*args, **kwargs)

    monkeypatch.setattr(search_index, "_match_texts", count)
    monkeypatch.setattr(search_api, "require_family_access", once_opened_refuse)
    with pytest.raises(AssertionError, match="removed"):
        await search("zebra")
    assert len(opened) == 1


@pytest.mark.asyncio
async def test_a_search_that_waited_for_another_still_reads_the_texts(client, monkeypatch):
    from app.config import get_settings
    from app.services import search_index

    search = await _documents_with_texts(client, ["zebra"])
    await search("zebra")
    now, wait = [1000.0], search_index._scan_slot  # noqa: SLF001

    @asynccontextmanager
    async def slow(*args):
        async with wait(*args) as admitted:
            now[0] += get_settings().search_doc_scan_seconds
            yield admitted

    monkeypatch.setattr(search_index, "_scan_slot", slow)
    monkeypatch.setattr(search_index.time, "monotonic", lambda: now[0])
    search_index.clear_all()
    assert await search("zebra") == (["report-0.txt"], False)
