"""Record ↔ document/collection link constraints, the file-availability marker,
closed admission for the combined reverse read, and real-PostgreSQL races.

Metadata tests run anywhere. ``pg_race`` / ``foundation_redis`` tests need the disposable
PostgreSQL + Redis of the strict security lane; a missing store there is a gate failure."""

from __future__ import annotations

import asyncio
import os
from uuid import uuid4

import pytest
from sqlalchemy import text

from tests.test_cost_admission import ScriptClient
from tests.test_documents import _auth, _ctx, _upload_bytes


def test_link_metadata_matches_migrated_constraints():
    from app.models.document import RecordDocumentLink

    table = RecordDocumentLink.__table__
    assert "ck_record_document_links_one_target" in {c.name for c in table.constraints}
    index = next(i for i in table.indexes if i.name == "uq_record_collection")
    assert index.unique
    assert [c.name for c in index.columns] == ["record_id", "collection_id"]
    assert "collection_id IS NOT NULL" in str(index.dialect_options["postgresql"]["where"])
    assert "collection_id IS NOT NULL" in str(index.dialect_options["sqlite"]["where"])
    assert "uq_record_document" in {c.name for c in table.constraints}


def test_create_all_schemas_carry_the_one_target_check():
    """The ORM CHECK reaches every create_all schema (SQLite tests), not only migrated PG."""
    from sqlalchemy.dialects import postgresql, sqlite
    from sqlalchemy.schema import CreateTable

    from app.models.document import RecordDocumentLink

    for dialect in (sqlite.dialect(), postgresql.dialect()):
        ddl = str(CreateTable(RecordDocumentLink.__table__).compile(dialect=dialect))
        assert "CONSTRAINT ck_record_document_links_one_target CHECK" in ddl
        assert "(document_id IS NULL) <> (collection_id IS NULL)" in ddl


# --- Real PostgreSQL: migrated schema ---------------------------------------------------


@pytest.mark.pg_race
@pytest.mark.asyncio
async def test_migrated_public_link_constraints(pg_race):
    async with pg_race.observer() as session:
        check = await session.scalar(
            text(
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conname = 'ck_record_document_links_one_target'"
            )
        )
        # Migration 0018 spells it num_nonnulls(...) = 1; a database built from the live models
        # (revision 0001 creates the schema from metadata) carries the portable XOR instead.
        assert check is not None and (
            "num_nonnulls" in check or "(document_id IS NULL) <> (collection_id IS NULL)" in check
        )
        index = await session.scalar(
            text("SELECT indexdef FROM pg_indexes WHERE indexname = 'uq_record_collection'")
        )
        assert "UNIQUE" in index and "collection_id IS NOT NULL" in index
        direct = await session.scalar(
            text(
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conname = 'uq_record_document'"
            )
        )
        assert direct == "UNIQUE (record_id, document_id)"
        foreign = dict(
            (
                await session.execute(
                    text(
                        "SELECT confrelid::regclass::text, pg_get_constraintdef(oid) "
                        "FROM pg_constraint WHERE contype = 'f' "
                        "AND conrelid = 'record_document_links'::regclass"
                    )
                )
            ).all()
        )
        for target in ("medical_records", "documents", "document_collections", "families"):
            assert "ON DELETE CASCADE" in foreign[target]
        nullable, default = (
            await session.execute(
                text(
                    "SELECT is_nullable, column_default FROM information_schema.columns "
                    "WHERE table_schema = current_schema() AND table_name = 'documents' "
                    "AND column_name = 'file_available'"
                )
            )
        ).one()
        assert nullable == "NO" and "true" in default


async def _record(client, token, family, member, title="Asthma"):
    response = await client.post(
        f"/families/{family}/records",
        json={"member_id": member, "record_type": "condition", "title": title},
        headers=_auth(token),
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def _study(client, token, family, member, name="Synthetic study"):
    response = await client.post(
        f"/families/{family}/collections",
        data={"member_id": member, "name": name},
        files=[("files", ("slice.txt", b"Synthetic slice", "text/plain"))],
        headers=_auth(token),
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


@pytest.mark.pg_race
@pytest.mark.asyncio
async def test_link_target_cascades_and_collection_ungroup_preserves_files(pg_client, pg_race):
    token, family, member = await _ctx(pg_client, f"p07-cascade-{uuid4().hex}@example.com")
    headers = _auth(token)
    base = f"/families/{family}"
    rid = await _record(pg_client, token, family, member)
    cid = await _study(pg_client, token, family, member)
    detail = await pg_client.get(f"{base}/collections/{cid}", headers=headers)
    slice_id = detail.json()["documents"][0]["id"]
    uploaded = await _upload_bytes(
        pg_client, token, family, member, "loose.txt", b"Loose", "text/plain"
    )
    loose = uploaded.json()[0]["id"]
    for target in (f"collections/{cid}", f"documents/{slice_id}", f"documents/{loose}"):
        linked = await pg_client.post(
            f"{base}/{target}/links", json={"record_id": rid}, headers=headers
        )
        assert linked.status_code == 201
    ungroup = await pg_client.delete(
        f"{base}/collections/{cid}", params={"delete_documents": "false"}, headers=headers
    )
    assert ungroup.status_code == 204
    async with pg_race.observer() as session:
        links = (
            await session.execute(
                text(
                    "SELECT document_id, collection_id FROM record_document_links "
                    "WHERE record_id = :r"
                ),
                {"r": rid},
            )
        ).all()
        assert {str(d) for d, _ in links} == {slice_id, loose}
        assert all(c is None for _, c in links)
        assert (
            await session.scalar(
                text("SELECT collection_id FROM documents WHERE id = :d"), {"d": slice_id}
            )
        ) is None
    assert (await pg_client.delete(f"{base}/documents/{loose}", headers=headers)).status_code == 204
    async with pg_race.observer() as session:
        remaining = await session.execute(
            text("SELECT document_id FROM record_document_links WHERE record_id = :r"), {"r": rid}
        )
        assert [str(d) for d in remaining.scalars()] == [slice_id]
    assert (await pg_client.delete(f"{base}/records/{rid}", headers=headers)).status_code == 204
    async with pg_race.observer() as session:
        assert (
            await session.scalar(
                text("SELECT count(*) FROM record_document_links WHERE record_id = :r"), {"r": rid}
            )
        ) == 0


# --- Deterministic link races on the real handlers -----------------------------------------


async def _paused_lock(monkeypatch, pg_race, name: str):
    """Pause the FIRST handler right after its real family lock; later callers pass through.
    Returns the checkpoint and each caller's own backend pid, in call order."""
    import app.api.documents as document_api

    original = document_api.lock_source_egress_families
    checkpoint = pg_race.checkpoint(name)
    pids: list[int] = []

    async def lock_then_pause(session, **kwargs):
        pids.append(await session.scalar(text("SELECT pg_backend_pid()")))
        result = await original(session, **kwargs)
        if len(pids) == 1:
            await checkpoint.pause()
        return result

    monkeypatch.setattr(document_api, "lock_source_egress_families", lock_then_pause)
    return checkpoint, pids


@pytest.mark.pg_race
@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["document", "collection"])
async def test_duplicate_document_and_collection_link_race(pg_client, pg_race, monkeypatch, target):
    import app.api.documents as document_api

    token, family, member = await _ctx(pg_client, f"p07-race-{uuid4().hex}@example.com")
    headers = _auth(token)
    rid = await _record(pg_client, token, family, member)
    if target == "document":
        uploaded = await _upload_bytes(
            pg_client, token, family, member, "letter.txt", b"Letter", "text/plain"
        )
        target_path = f"documents/{uploaded.json()[0]['id']}"
        column = "document_id"
    else:
        target_path = f"collections/{await _study(pg_client, token, family, member)}"
        column = "collection_id"
    published = []

    async def observe(redis, family_id, topic):
        async with pg_race.observer() as session:
            published.append(
                await session.scalar(
                    text("SELECT count(*) FROM record_document_links WHERE record_id = :r"),
                    {"r": rid},
                )
            )

    monkeypatch.setattr(document_api, "publish_change", observe)
    checkpoint, pids = await _paused_lock(monkeypatch, pg_race, f"link-{target}")
    path = f"/families/{family}/{target_path}/links"

    async def first():
        return await pg_client.post(path, json={"record_id": rid}, headers=headers)

    async def second():
        await checkpoint.arrived.wait()
        task = asyncio.create_task(pg_client.post(path, json={"record_id": rid}, headers=headers))
        await _wait_for_waiter(pg_race, pids)
        checkpoint.release.set()
        return await task

    checkpoint.start.set()
    responses = await pg_race.run(first, second)
    assert [r.status_code for r in responses] == [201, 201]
    assert all(r.json()["linked_record_ids"] == [rid] for r in responses)
    async with pg_race.observer() as session:
        assert (
            await session.scalar(
                text(
                    "SELECT count(*) FROM record_document_links "  # noqa: S608 fixed column
                    f"WHERE record_id = :r AND {column} IS NOT NULL"
                ),
                {"r": rid},
            )
        ) == 1
    assert published == [1, 1]


async def _wait_for_waiter(pg_race, pids: list[int]) -> None:
    """Prove THE second request's own backend waits on the paused holder's backend."""
    async with asyncio.timeout(pg_race.watchdog_seconds):
        while len(pids) < 2:
            await asyncio.sleep(0)
    await pg_race.assert_blocked(pids[1], pids[0])


@pytest.mark.pg_race
@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["document", "collection"])
async def test_unlink_waits_for_inflight_link(pg_client, pg_race, monkeypatch, target):
    import app.api.documents as document_api

    token, family, member = await _ctx(pg_client, f"p07-unlink-{uuid4().hex}@example.com")
    headers = _auth(token)
    rid = await _record(pg_client, token, family, member)
    if target == "document":
        uploaded = await _upload_bytes(
            pg_client, token, family, member, "letter.txt", b"Letter", "text/plain"
        )
        target_path = f"documents/{uploaded.json()[0]['id']}"
    else:
        target_path = f"collections/{await _study(pg_client, token, family, member)}"
    published = []

    async def observe(redis, family_id, topic):
        async with pg_race.observer() as session:
            published.append(
                await session.scalar(
                    text("SELECT count(*) FROM record_document_links WHERE record_id = :r"),
                    {"r": rid},
                )
            )

    monkeypatch.setattr(document_api, "publish_change", observe)
    checkpoint, pids = await _paused_lock(monkeypatch, pg_race, f"unlink-{target}")
    base = f"/families/{family}/{target_path}/links"

    async def link():
        return await pg_client.post(base, json={"record_id": rid}, headers=headers)

    async def unlink():
        await checkpoint.arrived.wait()
        task = asyncio.create_task(pg_client.delete(f"{base}/{rid}", headers=headers))
        await _wait_for_waiter(pg_race, pids)
        checkpoint.release.set()
        return await task

    checkpoint.start.set()
    linked, unlinked = await pg_race.run(link, unlink)
    assert (linked.status_code, unlinked.status_code) == (201, 204)
    async with pg_race.observer() as session:
        assert (
            await session.scalar(
                text("SELECT count(*) FROM record_document_links WHERE record_id = :r"),
                {"r": rid},
            )
        ) == 0
    assert published == [1, 0]


@pytest.mark.pg_race
@pytest.mark.asyncio
async def test_erasure_winning_the_lock_refuses_association(pg_client, pg_race, monkeypatch):
    import app.api.documents as document_api

    token, family, member = await _ctx(pg_client, f"p07-erase-{uuid4().hex}@example.com")
    headers = _auth(token)
    person = await pg_client.post(
        f"/families/{family}/members",
        json={"display_name": "Synthetic Child", "relationship_label": "child"},
        headers=headers,
    )
    assert person.status_code == 201, person.text
    child = person.json()["id"]
    rid = await _record(pg_client, token, family, child)
    uploaded = await _upload_bytes(
        pg_client, token, family, child, "letter.txt", b"Letter", "text/plain"
    )
    did = uploaded.json()[0]["id"]
    async with pg_race.observer() as session:
        await session.execute(
            text("UPDATE family_members SET erasure_requested_at = now() WHERE id = :m"),
            {"m": child},
        )
        await session.commit()
    published = []

    async def observe(*args):
        published.append(args)

    monkeypatch.setattr(document_api, "publish_change", observe)
    response = await pg_client.post(
        f"/families/{family}/documents/{did}/links", json={"record_id": rid}, headers=headers
    )
    assert response.status_code == 404
    assert published == []
    async with pg_race.observer() as session:
        assert (
            await session.scalar(
                text("SELECT count(*) FROM record_document_links WHERE record_id = :r"),
                {"r": rid},
            )
        ) == 0


# --- Closed admission for GET /records/{id}/document-links --------------------------------


@pytest.mark.pg_race
@pytest.mark.foundation_redis
@pytest.mark.asyncio
async def test_record_document_links_admission(pg_client, monkeypatch):
    from redis.asyncio import Redis

    import app.api.documents as document_api
    from app.deps import get_redis
    from app.main import app

    token, family, member = await _ctx(pg_client, f"p07-budget-{uuid4().hex}@example.com")
    headers = _auth(token)
    rid = await _record(pg_client, token, family, member)
    path = f"/families/{family}/records/{rid}/document-links"
    key = f"rl:record-document-links:family:{family}"
    previous = app.dependency_overrides.get(get_redis)
    async with Redis.from_url(os.environ["DM_TEST_REDIS_URL"]) as redis:
        app.dependency_overrides[get_redis] = lambda: redis
        try:
            first = await pg_client.get(path, headers=headers)
            assert first.status_code == 200
            assert first.json() == {"documents": [], "collections": []}
            assert await redis.hget(key, "count") == b"1"
            assert 0 < await redis.pttl(key) <= 60_000
            await redis.hset(key, "count", 119)
            assert (await pg_client.get(path, headers=headers)).status_code == 200
            assert await redis.hget(key, "count") == b"120"

            async def forbidden_lookup(*args, **kwargs):
                pytest.fail("source/association work started after admission refusal")

            monkeypatch.setattr(document_api, "get_record_resource", forbidden_lookup)
            refused = await pg_client.get(path, headers=headers)
            assert refused.status_code == 429
            assert refused.headers["Retry-After"] == "60"
            assert await redis.hget(key, "count") == b"120"
        finally:
            await redis.delete(key)
            if previous is None:
                app.dependency_overrides.pop(get_redis, None)
            else:
                app.dependency_overrides[get_redis] = previous


@pytest.mark.pg_race
@pytest.mark.foundation_redis
@pytest.mark.asyncio
async def test_record_document_links_concurrent_admission_is_atomic(pg_client, monkeypatch):
    from redis.asyncio import Redis

    import app.api.documents as document_api
    from app.deps import get_redis
    from app.main import app

    token, family, member = await _ctx(pg_client, f"p07-atomic-{uuid4().hex}@example.com")
    other_token, other_family, other_member = await _ctx(
        pg_client, f"p07-atomic-other-{uuid4().hex}@example.com"
    )
    rid = await _record(pg_client, token, family, member)
    other_rid = await _record(pg_client, other_token, other_family, other_member)
    key = f"rl:record-document-links:family:{family}"
    calls = []
    original = document_api.get_record_resource

    async def counted(*args, **kwargs):
        calls.append(args[1])
        return await original(*args, **kwargs)

    monkeypatch.setattr(document_api, "get_record_resource", counted)
    previous = app.dependency_overrides.get(get_redis)
    async with Redis.from_url(os.environ["DM_TEST_REDIS_URL"]) as redis:
        app.dependency_overrides[get_redis] = lambda: redis
        try:
            path = f"/families/{family}/records/{rid}/document-links"
            assert (await pg_client.get(path, headers=_auth(token))).status_code == 200
            await redis.hset(key, "count", 119)
            calls.clear()
            responses = await asyncio.gather(
                pg_client.get(path, headers=_auth(token)),
                pg_client.get(path, headers=_auth(token)),
            )
            assert sorted(r.status_code for r in responses) == [200, 429]
            assert await redis.hget(key, "count") == b"120"
            assert len(calls) == 1
            other = await pg_client.get(
                f"/families/{other_family}/records/{other_rid}/document-links",
                headers=_auth(other_token),
            )
            assert other.status_code == 200
        finally:
            await redis.delete(key, f"rl:record-document-links:family:{other_family}")
            if previous is None:
                app.dependency_overrides.pop(get_redis, None)
            else:
                app.dependency_overrides[get_redis] = previous


@pytest.mark.security_foundation
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "store",
    [
        None,
        ScriptClient(failure=ConnectionError("synthetic secret store detail")),
        ScriptClient(stalled=True),
        ScriptClient(result="invalid"),
    ],
    ids=["absent", "failure", "stalled", "malformed"],
)
async def test_record_document_links_store_failure_stops_before_source(
    client, monkeypatch, caplog, store
):
    import app.api.documents as document_api
    from app.deps import get_redis
    from app.main import app
    from app.services import cost_admission

    token, family, member = await _ctx(client, f"p07-outage-{uuid4().hex}@example.com")
    rid = await _record(client, token, family, member)
    monkeypatch.setattr(cost_admission, "RECORD_DOCUMENT_LINKS_STORE_DEADLINE_SECONDS", 0.01)
    touched = []

    async def forbidden(*args, **kwargs):
        touched.append("work")
        raise AssertionError("source/association work started after admission refusal")

    monkeypatch.setattr(document_api, "get_record_resource", forbidden)
    monkeypatch.setattr(document_api, "_record_document_links", forbidden)
    app.dependency_overrides[get_redis] = lambda: store
    try:
        response = await asyncio.wait_for(
            client.get(f"/families/{family}/records/{rid}/document-links", headers=_auth(token)),
            2.0,  # bounded: a stalled store would otherwise hang (deadline patched to 0.01 s)
        )
    finally:
        app.dependency_overrides.pop(get_redis, None)
    assert response.status_code == 503
    assert response.headers["Retry-After"] == "5"
    assert response.json()["detail"]["code"] == "security_store_unavailable"
    assert touched == []
    assert "synthetic secret store detail" not in response.text
    assert "synthetic secret store detail" not in caplog.text
