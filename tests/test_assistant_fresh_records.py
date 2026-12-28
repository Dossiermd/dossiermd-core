"""The assistant answers from records as they are now, on a family whose keys its devices hold.

Only a request or a ticketed job can index such a family, so the question itself brings the
records' search chunks up to date before it is answered.
"""

from __future__ import annotations

import asyncio
import datetime
import uuid
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select, update

from app import db
from app.api import assistant as assistant_api
from app.deps import get_redis
from app.main import app
from app.models.embedding import RecordChunk
from app.models.record import MedicalRecord
from app.rag import indexer
from app.rag.embeddings import EmbeddingUnavailable, StubEmbedder
from app.security.worker_ticket import open_vault_ticket
from tests.test_assistant import _auth, _ctx

pytestmark = pytest.mark.asyncio


async def _record(client, token: str, unit: str, member: str, **fields) -> str:
    response = await client.post(
        f"/families/{unit}/records",
        headers=_auth(token),
        json={"member_id": member, "record_type": "condition", **fields},
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


@pytest.fixture
def grounding(monkeypatch) -> list[str]:
    """The text of every source handed to the model by the latest question."""
    seen: list[str] = []

    async def model(_question, chunks, *_args, **_kwargs):
        seen[:] = [chunk.text for chunk in chunks]
        return "Synthetic answer"

    async def stream(_question, chunks, *_args, **_kwargs):
        seen[:] = [chunk.text for chunk in chunks]
        yield "Synthetic answer"

    monkeypatch.setattr(assistant_api, "_ai_chat", model)
    monkeypatch.setattr(assistant_api, "_stream_answer", stream)
    return seen


async def _ask(client, token: str, unit: str, endpoint: str = "chat") -> str:
    response = await client.post(
        f"/families/{unit}/assistant/{endpoint}",
        headers=_auth(token),
        json={"question": "What conditions do we have?"},
    )
    assert response.status_code == 200, response.text
    assert "Synthetic answer" in response.text
    return response.text


@pytest.mark.parametrize("endpoint", ["chat", "chat/stream"])
@pytest.mark.parametrize("record_type", ["condition", "procedure", "note"])
async def test_a_hand_entered_record_and_its_edit_reach_the_next_answer(
    client, grounding, endpoint, record_type
):
    token, unit, member = await _ctx(client, "fresh-records@example.com")
    record = await _record(
        client, token, unit, member, record_type=record_type, title="Synthetic first wording"
    )

    answer = await _ask(client, token, unit, endpoint)
    assert record in answer  # cited as a source
    assert any("Synthetic first wording" in text for text in grounding)

    edited = await client.patch(
        f"/families/{unit}/records/{record}",
        headers=_auth(token),
        json={"title": "Synthetic second wording"},
    )
    assert edited.status_code == 200, edited.text
    assert record in await _ask(client, token, unit, endpoint)
    assert any("Synthetic second wording" in text for text in grounding)
    assert not any("Synthetic first wording" in text for text in grounding)


async def _chunk_ids(unit: str) -> set[uuid.UUID]:
    async with db.SessionLocal() as session:
        return set(
            await session.scalars(
                select(RecordChunk.id).where(RecordChunk.family_id == uuid.UUID(unit))
            )
        )


async def test_an_unchanged_record_is_indexed_once_and_a_private_one_never(client, grounding):
    token, unit, member = await _ctx(client, "fresh-once@example.com")
    await _record(client, token, unit, member, title="Synthetic condition")
    await _record(
        client, token, unit, member, title="Synthetic secret", exclude_from_processing=True
    )

    await _ask(client, token, unit)
    indexed = await _chunk_ids(unit)
    assert len(indexed) == 1
    assert not any("Synthetic secret" in text for text in grounding)

    await _ask(client, token, unit)
    assert await _chunk_ids(unit) == indexed  # nothing changed, so nothing is built again


async def test_more_records_than_one_question_indexes_go_to_a_job_with_the_standard_key(
    client, grounding, monkeypatch
):
    monkeypatch.setattr(indexer, "REFRESH_LIMIT", 2)
    queued = []

    async def queue(_redis, family_id, ticket):
        _, _, bundle = open_vault_ticket(
            ticket, expected_purpose="reindex", expected_family_id=family_id
        )
        queued.append(bundle)

    monkeypatch.setattr(assistant_api, "queue_reindex", queue)
    token, unit, member = await _ctx(client, "fresh-many@example.com")
    for number in range(3):
        await _record(client, token, unit, member, title=f"Synthetic condition {number}")
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: AsyncMock())
    monkeypatch.setattr(assistant_api, "ai_rate_limit", AsyncMock())

    await _ask(client, token, unit)
    assert len(await _chunk_ids(unit)) == 2
    assert len(queued) == 1 and queued[0].dk_standard and not queued[0].dk_private

    await _ask(client, token, unit)
    assert len(await _chunk_ids(unit)) == 3
    assert len(queued) == 1  # nothing was left over, so no second job

    embed = StubEmbedder.aembed_many

    async def slow(self, pieces):
        if any("older" in piece for piece in pieces):
            await asyncio.sleep(60)
        return await embed(self, pieces)

    monkeypatch.setattr(indexer, "REFRESH_SECONDS", 2.0)
    monkeypatch.setattr(StubEmbedder, "aembed_many", slow)
    older = await _record(client, token, unit, member, title="Synthetic older condition")
    async with db.SessionLocal() as session:
        await session.execute(
            update(MedicalRecord)
            .where(MedicalRecord.id == uuid.UUID(older))
            .values(updated_at=datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC))
        )
        await session.commit()
    await _record(client, token, unit, member, title="Synthetic newest condition")
    await _ask(client, token, unit)
    assert any("Synthetic newest condition" in text for text in grounding)
    assert not any("older" in text for text in grounding)
    assert len(queued) == 2  # out of time for this question, so the job indexes it


@pytest.mark.parametrize("failure", ["unavailable", "short answer"])
async def test_an_edited_record_is_not_quoted_while_embedding_fails(
    client, grounding, monkeypatch, failure
):
    token, unit, member = await _ctx(client, "fresh-outage@example.com")
    record = await _record(client, token, unit, member, title="Synthetic first wording")
    await _ask(client, token, unit)
    assert any("Synthetic first wording" in text for text in grounding)
    edited = await client.patch(
        f"/families/{unit}/records/{record}",
        headers=_auth(token),
        json={"title": "Synthetic second wording"},
    )
    assert edited.status_code == 200, edited.text

    async def down(_self, _pieces):
        if failure == "short answer":
            return []
        raise EmbeddingUnavailable("synthetic outage")

    monkeypatch.setattr(StubEmbedder, "aembed_many", down)
    assert record not in await _ask(client, token, unit)
    assert not any("wording" in text for text in grounding)


async def test_a_record_the_embedder_refuses_does_not_hold_up_the_others(
    client, grounding, monkeypatch
):
    token, unit, member = await _ctx(client, "fresh-refused@example.com")
    await _record(client, token, unit, member, title="Synthetic accepted")
    refused = await _record(client, token, unit, member, title="Synthetic refused")
    async with db.SessionLocal() as session:
        await session.execute(
            update(MedicalRecord)
            .where(MedicalRecord.id == uuid.UUID(refused))
            .values(updated_at=datetime.datetime(2100, 1, 1, tzinfo=datetime.UTC))
        )
        await session.commit()
    embed = StubEmbedder.aembed_many

    async def picky(self, pieces):
        if any("refused" in piece for piece in pieces):
            raise EmbeddingUnavailable("synthetic refusal")
        return await embed(self, pieces)

    monkeypatch.setattr(StubEmbedder, "aembed_many", picky)
    await _ask(client, token, unit)
    assert any("Synthetic accepted" in text for text in grounding)
    assert not any("Synthetic refused" in text for text in grounding)


@pytest.mark.parametrize("newest_title", ["Synthetic newest", "Synthetic newest refused"])
async def test_a_refused_record_leaves_out_none_of_its_step(
    client, grounding, monkeypatch, newest_title
):
    token, unit, member = await _ctx(client, "fresh-refused-step@example.com")
    for title in ("one", "refused", "two"):
        await _record(client, token, unit, member, title=f"Synthetic {title}")
    newest = await _record(client, token, unit, member, title=newest_title)
    async with db.SessionLocal() as session:  # indexed on its own, before the step of three
        await session.execute(
            update(MedicalRecord)
            .where(MedicalRecord.id == uuid.UUID(newest))
            .values(updated_at=datetime.datetime(2100, 1, 1, tzinfo=datetime.UTC))
        )
        await session.commit()
    embed = StubEmbedder.aembed_many

    async def picky(self, pieces):
        if any("refused" in piece for piece in pieces):
            raise EmbeddingUnavailable("synthetic refusal")
        return await embed(self, pieces)

    monkeypatch.setattr(StubEmbedder, "aembed_many", picky)
    await _ask(client, token, unit)
    titles = {"Synthetic one", "Synthetic two", newest_title} - {"Synthetic newest refused"}
    assert set(grounding) == {f"condition: {title}" for title in titles}


async def test_a_question_gives_up_on_an_embedder_that_is_down(client, grounding, monkeypatch):
    token, unit, member = await _ctx(client, "fresh-down@example.com")
    for number in range(12):
        await _record(client, token, unit, member, title=f"Synthetic condition {number}")
    calls = 0

    async def down(_self, _pieces):
        nonlocal calls
        calls += 1
        raise EmbeddingUnavailable("synthetic outage")

    monkeypatch.setattr(StubEmbedder, "aembed_many", down)
    await _ask(client, token, unit)
    # The newest record and two steps, then single records until the limit (the newest counts).
    assert calls == 3 + indexer.REFRESH_REFUSED - 1


async def test_one_unreadable_record_does_not_hide_the_others(client, grounding):
    token, unit, member = await _ctx(client, "fresh-unreadable@example.com")
    broken = await _record(client, token, unit, member, title="Synthetic broken")
    await _record(client, token, unit, member, title="Synthetic readable")
    async with db.SessionLocal() as session:
        row = await session.get(MedicalRecord, uuid.UUID(broken))
        row.title_ciphertext = row.title_ciphertext[:-1] + bytes([row.title_ciphertext[-1] ^ 1])
        await session.commit()

    await _ask(client, token, unit)
    assert [text for text in grounding if "Synthetic" in text] == ["condition: Synthetic readable"]
