"""Embedder-versioning regression suite (scaling deferral).

An embedding-model swap must not silently corrupt retrieval: vectors from different
models live in incomparable spaces. Every chunk is stamped with the active embedder's
stable ``embedder_id`` (Tier-0); the indexer treats a mismatch as stale (re-embeds), and
retrieval filters to the active embedder's id.

The pure-logic tests run everywhere. The end-to-end reindex/retrieve assertions need the
pgvector ``record_chunks``/``document_chunks`` tables, which SQLite can't model, so they're
gated behind ``@pytest.mark.pg`` like the other RAG lane tests (see ``test_pg_lane.py``).
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select, update

from app import db
from app.models.embedding import RecordChunk
from app.rag.embeddings import (
    STUB_IDENTIFIER,
    RemoteEmbedder,
    StubEmbedder,
    get_embedder,
)
from app.rag.indexer import _is_current, reindex_family
from app.rag.retrieval import retrieve
from app.security.principal import Principal
from tests.account_acceptance import valid_acceptance

# --------------------------------------------------------------------------- pure logic


def test_stub_embedder_identifier_is_stable():
    assert StubEmbedder(384).identifier == STUB_IDENTIFIER == "stub-v1"


def test_remote_embedder_identifier_encodes_model_and_dim():
    assert (
        RemoteEmbedder("http://ai:8001", 768, 30.0, "e5-small").identifier == "remote:e5-small@768"
    )
    # No model configured still yields a distinct, dim-bearing space id.
    assert RemoteEmbedder("http://ai:8001", 384, 30.0).identifier == "remote:default@384"


def test_local_stub_backend_selects_the_stub_embedder(monkeypatch):
    # Environment-independent: force the local-stub backend (the deployment default;
    # the compose api container overrides it to "remote"). get_settings() is cached, so
    # patch the resolved settings object get_embedder reads.
    from app.rag import embeddings as emb

    settings = emb.get_settings()
    monkeypatch.setattr(settings, "embedding_backend", "local-stub", raising=False)
    assert get_embedder().identifier == STUB_IDENTIFIER


def test_is_current_treats_embedder_mismatch_as_stale():
    # state = (min_version, max_version, built_at, all_built_by_active_embedder)
    built = None
    assert _is_current((1, 1, built, True), content_version=1, updated_at=None) is True
    # Same content/version, but chunks were built by a DIFFERENT embedder → must rebuild.
    assert _is_current((1, 1, built, False), content_version=1, updated_at=None) is False


# --------------------------------------------------------------------------- pg lane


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


def _unique_email(stem: str) -> str:
    return f"{stem}-{uuid.uuid4().hex[:10]}@example.com"


async def _make_record(client, unit_id, self_id, token, title, body):
    rec = await client.post(
        f"/families/{unit_id}/records",
        json={"member_id": self_id, "record_type": "note", "title": title, "body": body},
        headers=_auth(token),
    )
    assert rec.status_code == 201, rec.text
    return uuid.UUID(rec.json()["id"])


@pytest.mark.pg
@pytest.mark.asyncio
async def test_indexer_stamps_active_embedder_id(pg_client):
    """(a) Chunks written by the indexer carry the active embedder's id."""
    token, unit_id, self_id = await _ctx(pg_client, _unique_email("emb-stamp"))
    family_id = uuid.UUID(unit_id)
    await _make_record(pg_client, unit_id, self_id, token, "Cardiology", "chest pain on exertion")

    async with db.SessionLocal() as s:
        written = await reindex_family(s, family_id)
        await s.commit()
    assert written >= 1

    active = get_embedder().identifier
    async with db.SessionLocal() as s:
        ids = (
            (
                await s.execute(
                    select(RecordChunk.embedder_id).where(RecordChunk.family_id == family_id)
                )
            )
            .scalars()
            .all()
        )
    assert ids and all(v == active for v in ids), ids


@pytest.mark.pg
@pytest.mark.asyncio
async def test_reindex_reembeds_on_embedder_mismatch(pg_client):
    """(b) A chunk whose stored embedder_id differs from the active one is rebuilt on the
    next incremental reindex EVEN WHEN the source content is unchanged."""
    token, unit_id, self_id = await _ctx(pg_client, _unique_email("emb-swap"))
    family_id = uuid.UUID(unit_id)
    await _make_record(pg_client, unit_id, self_id, token, "Labs", "cholesterol slightly elevated")

    async with db.SessionLocal() as s:
        await reindex_family(s, family_id)
        await s.commit()

    # Simulate a model swap by rewriting the stored id to a stale one (content untouched).
    async with db.SessionLocal() as s:
        await s.execute(
            update(RecordChunk).where(RecordChunk.family_id == family_id).values(embedder_id="old")
        )
        await s.commit()

    # An incremental reindex (full=False) must detect the mismatch and re-embed.
    async with db.SessionLocal() as s:
        written = await reindex_family(s, family_id, full=False)
        await s.commit()
    assert written >= 1, "mismatched-embedder chunks should have been rebuilt, not skipped"

    active = get_embedder().identifier
    async with db.SessionLocal() as s:
        ids = (
            (
                await s.execute(
                    select(RecordChunk.embedder_id).where(RecordChunk.family_id == family_id)
                )
            )
            .scalars()
            .all()
        )
    assert ids and all(v == active for v in ids), ids
    assert "old" not in ids


@pytest.mark.pg
@pytest.mark.asyncio
async def test_retrieval_excludes_foreign_embedder_chunks(pg_client):
    """(c) Retrieval never surfaces chunks stamped with a non-matching embedder_id (a query
    vector from model A is meaningless against model-B vectors). The active embedder here is
    the stub, so a chunk tagged with an unrelated model id is excluded."""
    token, unit_id, self_id = await _ctx(pg_client, _unique_email("emb-ret"))
    family_id = uuid.UUID(unit_id)
    record_id = await _make_record(
        pg_client, unit_id, self_id, token, "Cardiology consult", "intermittent chest pain"
    )
    async with db.SessionLocal() as s:
        await reindex_family(s, family_id)
        await s.commit()

    principal = Principal.worker("emb-test")
    async with db.SessionLocal() as s:
        hits = await retrieve(s, family_id, "chest pain", principal)
        await s.commit()
    assert any(h.source_id == record_id for h in hits), "baseline: stub chunk retrievable"

    # Re-tag the chunk as if produced by a different model → incomparable space.
    async with db.SessionLocal() as s:
        await s.execute(
            update(RecordChunk)
            .where(RecordChunk.family_id == family_id)
            .values(embedder_id="remote:other@768")
        )
        await s.commit()

    async with db.SessionLocal() as s:
        hits_after = await retrieve(s, family_id, "chest pain", principal)
        await s.commit()
    assert all(h.source_id != record_id for h in hits_after), (
        "foreign-embedder chunk leaked through retrieval"
    )
