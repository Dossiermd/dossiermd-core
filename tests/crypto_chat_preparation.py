"""Park real ASGI chat adapters at embedding/model seams on independent PG sessions."""

import asyncio
from dataclasses import dataclass

from sqlalchemy import delete, func, select, update

from app.api import assistant
from app.models.assistant import AssistantMessage, AssistantThread
from app.models.audit import AuditAction, AuditLog
from app.models.embedding import RecordChunk
from app.models.family import FamilyMember, Membership
from app.models.family_key import FamilyKey
from app.models.record import MedicalRecord
from app.models.user import User
from app.rag.embeddings import StubEmbedder
from app.rag.indexer import refresh_records
from app.security.boundary import open_family_cipher
from app.security.locks import acquire_family_crypto_lock
from tests.crypto_write_cases import PRINCIPAL
from tests.key_change_helpers import change_family_keys
from tests.test_lifecycle_crypto_preparation_pg import _account

CHAT_EMBEDDING_CASES = tuple(
    (endpoint, existing, change)
    for endpoint in ("/chat", "/chat/stream")
    for existing in (False, True)
    for change in (
        "rotation",
        "source_private",
        "source_deleted",
        "thread_deleted",
        "membership_revoked",
    )
    if existing or change != "thread_deleted"
)
CHAT_MODEL_CASES = tuple(
    (endpoint, existing, change)
    for endpoint in ("/chat", "/chat/stream")
    for existing in (False, True)
    for change in ("rotation", "thread_deleted", "member_deleted", "membership_revoked")
    if existing or change != "thread_deleted"
)


@dataclass
class ChatHarness:
    pg: object
    client: object
    monkeypatch: object


@dataclass(frozen=True)
class ChatPreparationResult:
    crypto_lock_available: bool
    target_row_available: bool
    context_unwraps_while_embedder_parked: int
    thread_writes_while_parked: int
    message_writes_while_parked: int
    change_committed_while_parked: bool
    query_embed_calls: int
    private_or_deleted_citations: int
    stale_authority_writes: int
    committed_messages_are_readable: bool


async def run_parked_chat_embedding(harness, *, endpoint, existing_thread, change):
    return await _run_parked_chat(
        harness,
        endpoint=endpoint,
        existing_thread=existing_thread,
        change=change,
        phase="embedding",
    )


async def run_parked_chat_model(harness, *, endpoint, existing_thread, change):
    return await _run_parked_chat(
        harness, endpoint=endpoint, existing_thread=existing_thread, change=change, phase="model"
    )


async def _run_parked_chat(harness, *, endpoint, existing_thread, change, phase):
    pg, client, patch = harness.pg, harness.client, harness.monkeypatch
    account = await _account(client, pg)
    seed = account.seed
    source_id = account.cells[0].row_id
    dependency_id = source_id
    if phase == "model":
        # The seeded condition is reachable only through vector retrieval. An allergy is read by
        # the structured snapshot, so the in-flight reservation has a real source dependency to
        # commit before inference.
        from app.models.record import RecordType
        from app.services.records import create_record
        from tests.crypto_write_cases import DAY

        async with pg.observer() as session:
            allergy = await create_record(
                session,
                family_id=seed.family_id,
                member_id=seed.member_id,
                record_type=RecordType.allergy,
                title="Synthetic allergy",
                body="Synthetic allergy body",
                occurred_on=DAY,
                principal=PRINCIPAL,
            )
            dependency_id = allergy.id
            await session.commit()
    thread_id = None
    if existing_thread:
        response = await client.post(
            f"/families/{seed.family_id}/assistant/threads",
            headers=account.headers,
            json={"title": "Synthetic prior conversation", "member_id": str(seed.member_id)},
        )
        assert response.status_code == 201, response.text
        from uuid import UUID

        thread_id = UUID(response.json()["id"])
    entered, release = asyncio.Event(), asyncio.Event()
    embed_calls = []
    model_sources = []
    original_embed = StubEmbedder.aembed

    async def embed(self, text):
        embed_calls.append(text)
        if phase == "embedding":
            entered.set()
            await release.wait()
        return await original_embed(self, text)

    async def model(*args, **kwargs):
        session = kwargs["session"]
        assert not session.in_transaction()
        assert not session.info.get("family_crypto_locks")
        assert not session.info.get("family_crypto_leases")
        model_sources.extend(chunk.source_id for chunk in args[1])
        if phase == "model":
            entered.set()
            await release.wait()
        return "Synthetic parked answer"

    async def stream(*args, **kwargs):
        yield await model(*args, **kwargs)

    patch.setattr(StubEmbedder, "aembed", embed)
    patch.setattr(assistant, "_ai_chat", model)
    patch.setattr(assistant, "_stream_answer", stream)

    async def counts(session):
        unwraps = await session.scalar(
            select(func.count())
            .select_from(AuditLog)
            .where(AuditLog.family_id == seed.family_id, AuditLog.action == AuditAction.key_unwrap)
        )
        threads = await session.scalar(
            select(func.count())
            .select_from(AssistantThread)
            .where(AssistantThread.family_id == seed.family_id)
        )
        messages = await session.scalar(
            select(func.count())
            .select_from(AssistantMessage)
            .where(
                AssistantMessage.thread_id.in_(
                    select(AssistantThread.id).where(AssistantThread.family_id == seed.family_id)
                )
            )
        )
        return unwraps, threads, messages

    # The question also indexes records changed since the last one, in its own transactions
    # before the parked phase. Do that work here, so the counts show the parked phase alone.
    async with pg.observer() as indexing:
        await refresh_records(indexing, seed.family_id)
        assert await indexing.scalar(
            select(func.count()).select_from(RecordChunk).where(RecordChunk.record_id == source_id)
        )
        await indexing.commit()
    async with pg.observer() as before:
        before_counts = await counts(before)
        old_epoch = await before.scalar(
            select(FamilyKey.key_epoch).where(FamilyKey.family_id == seed.family_id)
        )
    body = {"question": "Synthetic parked question", "member_id": str(seed.member_id)}
    if thread_id:
        body["thread_id"] = str(thread_id)
    task = asyncio.create_task(
        client.post(
            f"/families/{seed.family_id}/assistant{endpoint}", headers=account.headers, json=body
        )
    )
    try:
        async with asyncio.timeout(15):
            await entered.wait()
        async with pg.observer() as probe:
            lock_available = await acquire_family_crypto_lock(probe, seed.family_id, blocking=False)
            assert lock_available
            for model_cls, row_id in (
                (User, account.user_id),
                (FamilyMember, seed.member_id),
                (MedicalRecord, source_id),
                (AssistantThread, thread_id),
            ):
                if row_id is not None:
                    assert (
                        await probe.scalar(
                            select(model_cls.id)
                            .where(model_cls.id == row_id)
                            .with_for_update(nowait=True)
                        )
                        == row_id
                    )
            target_available = True
            during_counts = await counts(probe)
            if phase == "model":
                # The chat commits an empty reservation and durable dependencies
                # before inference, so erasure can find an in-flight conversation.
                threads = list(
                    await probe.scalars(
                        select(AssistantThread).where(AssistantThread.family_id == seed.family_id)
                    )
                )
                assert len(threads) == 1
                reserved = threads[0]
                assert reserved.created_by == account.user_id and reserved.provenance_complete
                from app.services.assistant_threads import thread_dependencies

                subjects, sources = await thread_dependencies(probe, reserved)
                assert seed.member_id in subjects
                assert dependency_id in {source.source_id for source in sources}
                if not existing_thread:
                    assert reserved.title_ciphertext == b""
                assert during_counts[2] == before_counts[2] == 0
            await probe.rollback()
        async with pg.observer() as change_session:
            if change == "source_private":
                await change_session.execute(
                    update(MedicalRecord)
                    .where(MedicalRecord.id == source_id)
                    .values(exclude_from_processing=True)
                )
            elif change == "source_deleted":
                await change_session.execute(
                    delete(MedicalRecord).where(MedicalRecord.id == source_id)
                )
            elif change == "thread_deleted":
                await change_session.execute(
                    delete(AssistantThread).where(AssistantThread.id == thread_id)
                )
            elif change == "member_deleted":
                await change_session.execute(
                    delete(FamilyMember).where(FamilyMember.id == seed.member_id)
                )
            elif change == "membership_revoked":
                await change_session.execute(
                    delete(Membership).where(
                        Membership.family_id == seed.family_id,
                        Membership.user_id == account.user_id,
                    )
                )
            await change_session.commit()
        if change == "rotation":
            async with pg.observer() as rotation:
                await change_family_keys(rotation, seed.family_id)
                await rotation.commit()
        async with pg.observer() as observe:
            current_epoch = await observe.scalar(
                select(FamilyKey.key_epoch).where(FamilyKey.family_id == seed.family_id)
            )
            assert current_epoch == old_epoch + (change == "rotation")
        changed_while_parked = entered.is_set() and not release.is_set()
        release.set()
        response = await asyncio.wait_for(task, 15)
    finally:
        release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    # A question carries the keys its device had: once the family changes them, the answer can't be
    # saved and the person asks again.
    refused = change in {"rotation", "thread_deleted", "member_deleted", "membership_revoked"}
    if refused:
        if endpoint == "/chat" or (phase == "embedding" and change == "rotation"):
            assert response.status_code in ({428} if change == "rotation" else {403, 404})
        else:  # the stream's headers are out, or it reports a lost conversation itself
            assert '"type": "error"' in response.text
    else:
        assert response.status_code == 200 and "Synthetic parked answer" in response.text
    async with pg.observer() as observe:
        messages = list(
            await observe.scalars(
                select(AssistantMessage)
                .where(
                    AssistantMessage.thread_id.in_(
                        select(AssistantThread.id).where(
                            AssistantThread.family_id == seed.family_id
                        )
                    )
                )
                .order_by(AssistantMessage.position)
            )
        )
        if refused:
            assert not messages
            readable = True  # zero committed messages, also verify the absence above
        else:
            assert len(messages) == 2
            async with open_family_cipher(
                observe, seed.family_id, PRINCIPAL, reason="verify parked chat", for_write=False
            ) as cipher:
                plaintexts = [
                    cipher.decrypt_str(
                        row.content_ciphertext, context=row.aad_context("content_ciphertext")
                    )
                    for row in messages
                ]
            readable = plaintexts == ["Synthetic parked question", "Synthetic parked answer"]
    private_citations = int(
        change in {"source_private", "source_deleted"} and source_id in model_sources
    )
    return ChatPreparationResult(
        lock_available,
        target_available,
        during_counts[0] - before_counts[0] if phase == "embedding" else 0,
        during_counts[1] - before_counts[1],
        during_counts[2] - before_counts[2],
        changed_while_parked,
        len(embed_calls),
        private_citations,
        len(messages) if refused else 0,
        readable,
    )
