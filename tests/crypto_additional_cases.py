"""Real document, archive, RAG and assistant writer scenarios."""

import io
import json
from functools import partial
from uuid import uuid4

from sqlalchemy import select

from app.security.field_aad import field_aad
from tests.archive_helpers import archive_manifest


async def document_store(session, seed):
    from app.models.document import DocumentType, ScanStatus
    from app.services.blob_codec import compress_blob
    from app.services.documents import UploadedFile, store_documents
    from tests.crypto_write_cases import DAY, PRINCIPAL, EncryptedCell

    rows = await store_documents(
        session,
        family_id=seed.family_id,
        member_id=seed.member_id,
        files=[UploadedFile("synthetic.txt", "text/plain", b"Synthetic document")],
        document_type=DocumentType.letter,
        document_date=DAY,
        exclude_from_processing=False,
        principal=PRINCIPAL,
        scan_status=ScanStatus.clean,
    )
    row = rows[0]
    return [
        EncryptedCell(
            type(row),
            row.id,
            "content_ciphertext",
            row.aad_context("content_ciphertext"),
            compress_blob(b"Synthetic document"),
        )
    ]


async def prepare_document(session, seed):
    seed.controls.extend(await document_store(session, seed))
    seed.rows["document"] = seed.controls[-1].row_id


async def document_parse(session, seed):
    from app.models.document import Document
    from app.services import documents
    from app.services.sandbox import ExtractionCoverage
    from tests.crypto_write_cases import PRINCIPAL, _cell

    snapshot = await documents._read_document_parse(session, seed.rows["document"], PRINCIPAL)
    # This scenario exercises the actual apply core. Parser phase probes separately
    # drive the extractor/OCR/second-reader seams with real source revision fences.
    result = documents.ParsedDocumentResult(
        "Synthetic extracted text",
        ExtractionCoverage(),
        0,
        None,
        None,
    )
    await documents.apply_document_parse(session, snapshot.revision, result, PRINCIPAL)
    row = await session.get(Document, seed.rows["document"])
    return [_cell(row, "Synthetic extracted text", "text_ciphertext", raw=True)]


async def prepare_rag(session, seed):
    from tests.crypto_write_cases import write_record

    seed.controls.extend(await write_record(session, seed))


async def prepare_rotation(session, seed):
    from tests.crypto_measurement_cases import prepare_share, write_share

    await prepare_share(session, seed)
    seed.controls.extend(await write_share(session, seed))


async def rotate_writer(session, seed):
    from tests.crypto_write_cases import PRINCIPAL
    from tests.key_change_helpers import change_family_keys

    await change_family_keys(session, seed.family_id, PRINCIPAL)
    return list(seed.controls)


async def rag_index(session, seed):
    from app.models.embedding import RecordChunk, vector_context
    from app.models.record import MedicalRecord
    from app.rag.embeddings import get_embedder
    from app.rag.indexer import reindex_family
    from app.rag.vecmath import pack_vector
    from tests.crypto_write_cases import EncryptedCell, assert_cells_current

    record_ids = set(
        await session.scalars(
            select(MedicalRecord.id).where(MedicalRecord.family_id == seed.family_id)
        )
    )
    # The PG runner also retains a real control record;
    # verify every synthetic source/chunk rather than assuming a one-record family.
    assert await reindex_family(session, seed.family_id) == len(record_ids)
    rows = list(
        await session.scalars(select(RecordChunk).where(RecordChunk.family_id == seed.family_id))
    )
    assert len(rows) == len(record_ids) and {row.record_id for row in rows} == record_ids
    text = "condition: Synthetic condition\nSynthetic record body\nnote: Synthetic details"
    cells = [
        cell
        for row in rows
        for cell in (
            EncryptedCell(
                type(row),
                row.id,
                "chunk_ciphertext",
                field_aad("record", row.record_id, "chunk_ciphertext"),
                text.encode(),
            ),
            EncryptedCell(
                type(row),
                row.id,
                "embedding_ciphertext",
                vector_context(row.record_id, 0),
                pack_vector(get_embedder().embed(text)),
            ),
        )
    ]
    # The current-key proof precedes any later DEK rotation, which deliberately
    # drops these derived rows (rotation.py's RecordChunk/DocumentChunk exclusion).
    await assert_cells_current(session, seed.family_id, cells)
    return cells


async def readable_import(session, seed):
    from app.export.importer import EXPORT_FORMAT, import_tree
    from app.models.record import MedicalRecord
    from tests.crypto_write_cases import PRINCIPAL, _cell

    source_id = str(uuid4())
    export = {
        "format": EXPORT_FORMAT,
        "members": [{"id": source_id, "display_name": "Synthetic imported"}],
        "records": [
            {
                "member_id": source_id,
                "record_type": "condition",
                "title": "Synthetic imported title",
                "body": "Synthetic imported body",
            }
        ],
    }
    # The seed family has no login: a fresh trusted initiator (the quota core refuses an unattributed
    # person-creating import; the counter row is FK-free abuse metadata).
    counts = await import_tree(session, seed.family_id, export, PRINCIPAL, actor_user_id=uuid4())
    assert counts["records"] == 1
    row = await session.scalar(
        select(MedicalRecord).where(
            MedicalRecord.family_id == seed.family_id, MedicalRecord.member_id != seed.member_id
        )
    )
    return [
        _cell(row, "Synthetic imported title", "title_ciphertext", raw=True),
        _cell(row, "Synthetic imported body", "body_ciphertext", raw=True),
    ]


async def portable_import(session, seed):
    import zipfile

    from app.export.portable import apply_portable_import, prepare_portable_import
    from app.models.record import MedicalRecord
    from app.services.malware import get_scanner
    from app.tasks import InlineDispatcher
    from tests.crypto_write_cases import PRINCIPAL, _cell

    member_id = str(uuid4())
    source = io.BytesIO()
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr(
            "manifest.json",
            json.dumps(archive_manifest()),
        )
        archive.writestr(
            "data/members.json",
            json.dumps([{"id": member_id, "display_name": "Synthetic imported"}]),
        )
        archive.writestr(
            "data/records.json",
            json.dumps(
                [
                    {
                        "id": str(uuid4()),
                        "member_id": member_id,
                        "record_type": "condition",
                        "title": "Synthetic portable title",
                        "body": "Synthetic portable body",
                    }
                ]
            ),
        )
    with await prepare_portable_import(
        source.getvalue(), get_scanner(), family_id=seed.family_id
    ) as prepared:
        result = await apply_portable_import(
            session,
            seed.family_id,
            prepared,
            PRINCIPAL,
            dispatcher=InlineDispatcher(),
            actor_user_id=uuid4(),  # a fixture family with no login (FK-free counter)
        )
    assert result.counts["records"] == 1
    row = await session.scalar(
        select(MedicalRecord).where(
            MedicalRecord.family_id == seed.family_id, MedicalRecord.member_id != seed.member_id
        )
    )
    return [
        _cell(row, "Synthetic portable title", "title_ciphertext", raw=True),
        _cell(row, "Synthetic portable body", "body_ciphertext", raw=True),
    ]


async def prepare_assistant(session, seed, *, existing=False):
    from app.models.assistant import AssistantThread, AssistantThreadSubject
    from app.models.feature_flag import FeatureFlag
    from app.rag.indexer import refresh_records
    from app.security.boundary import open_family_cipher
    from tests.crypto_route_cases import _actor
    from tests.crypto_write_cases import PRINCIPAL, _cell

    await _actor(session, seed)
    flag = await session.scalar(select(FeatureFlag).where(FeatureFlag.key == "assistant"))
    if flag is not None:
        flag.default_enabled = True
    else:
        session.add(FeatureFlag(key="assistant", default_enabled=True, rules={}))
    # A question first indexes changed records, which freezes the family too. Done here, so the
    # race's phases count the chat's own freezes alone.
    await refresh_records(session, seed.family_id)
    if existing:
        from app.security.locks import acquire_family_crypto_lock

        await acquire_family_crypto_lock(session, seed.family_id, blocking=True)
        row = AssistantThread(
            id=uuid4(),
            family_id=seed.family_id,
            created_by=seed.rows["actor"],
            member_id=seed.member_id,
            provenance_complete=True,
            title_ciphertext=b"",
        )
        session.add(row)
        async with open_family_cipher(
            session, seed.family_id, PRINCIPAL, reason="synthetic assistant"
        ) as cipher:
            row.title_ciphertext = cipher.encrypt_str(
                "Synthetic prior title", context=row.aad_context("title_ciphertext")
            )
        await session.flush()
        session.add(
            AssistantThreadSubject(
                family_id=seed.family_id, thread_id=row.id, member_id=seed.member_id
            )
        )
        await session.flush()
        seed.rows["thread"] = row.id
        seed.controls.append(_cell(row, "Synthetic prior title", "title_ciphertext", raw=True))


async def assistant_write(session, seed, *, operation):
    from unittest.mock import patch

    from app import db
    from app.api import assistant
    from app.models.assistant import AssistantMessage, AssistantThread
    from tests.crypto_route_cases import RouteSpec, _request
    from tests.crypto_write_cases import _cell

    if operation in ("create", "rename"):
        spec = RouteSpec(
            "assistant",
            "",
            "assistant/threads",
            AssistantThread,
            "",
            {},
            method="POST" if operation == "create" else "PATCH",
            success_status=201 if operation == "create" else 200,
        )
        path = f"/families/{seed.family_id}/assistant/threads"
        if operation == "rename":
            path += f"/{seed.rows['thread']}"
        if not await _request(
            session, seed, spec, {"title": "Synthetic assistant title"}, path=path
        ):
            return []
        row = await session.scalar(
            select(AssistantThread).where(AssistantThread.family_id == seed.family_id)
        )
        return [_cell(row, "Synthetic assistant title", "title_ciphertext", raw=True)]

    async def model(*args, **kwargs):
        assert not kwargs["session"].in_transaction()
        return "Synthetic assistant answer"

    async def stream(*args, **kwargs):
        yield await model(*args, **kwargs)

    # Streaming owns a fresh Session. Use the real participant session for its
    # transaction owner so PG gates and genuine commit-failure hooks observe it.
    class SessionScope:
        async def __aenter__(self):
            return session

        async def __aexit__(self, *args):
            if args[0] is not None:
                await session.rollback()

    body = {"question": "Synthetic assistant question", "member_id": str(seed.member_id)}
    if "thread" in seed.rows:
        body["thread_id"] = str(seed.rows["thread"])
    spec = RouteSpec(
        "assistant",
        "",
        "",
        AssistantMessage,
        "",
        {},
        method="POST",
        failure_status=200 if operation == "chat/stream" else 500,
    )
    with (
        patch.object(assistant, "_ai_chat", model),
        patch.object(assistant, "_stream_answer", stream),
        patch.object(db, "SessionLocal", SessionScope),
    ):
        if not await _request(
            session, seed, spec, body, path=f"/families/{seed.family_id}/assistant/{operation}"
        ):
            return []
    thread = await session.scalar(
        select(AssistantThread).where(AssistantThread.family_id == seed.family_id)
    )
    messages = list(
        await session.scalars(
            select(AssistantMessage)
            .where(AssistantMessage.thread_id == thread.id)
            .order_by(AssistantMessage.position)
        )
    )
    assert len(messages) == 2
    return [
        _cell(thread, "Synthetic assistant question", "title_ciphertext", raw=True),
        _cell(messages[0], "Synthetic assistant question", "content_ciphertext", raw=True),
        _cell(messages[1], "Synthetic assistant answer", "content_ciphertext", raw=True),
    ]


def additional_write_cases(WriteCase):
    return (
        WriteCase(
            "family-dek-rotation",
            ("app.security.rotation._reencrypt_model", "app.security.rotation._rewrap_shared_ceks"),
            rotate_writer,
            prepare_rotation,
            races_key_change=False,
        ),
        WriteCase("document-store", ("app.services.documents.store_documents",), document_store),
        WriteCase(
            "document-parse",
            ("app.services.documents.apply_document_parse",),
            document_parse,
            prepare_document,
            race_phase=2,
        ),
        # The indexer freezes the family three times: before its source snapshot, per embedding
        # batch, and for the final apply. The race pauses at the final apply (phase 3).
        WriteCase(
            "rag-index", ("app.rag.indexer.reindex_family",), rag_index, prepare_rag, race_phase=3
        ),
        WriteCase("readable-import", ("app.export.importer.import_tree",), readable_import),
        WriteCase(
            "portable-import", ("app.export.portable.apply_portable_import",), portable_import
        ),
        *(
            WriteCase(
                f"assistant-{operation}",
                (f"app.api.assistant.{callable_name}",),
                partial(assistant_write, operation=operation),
                partial(prepare_assistant, existing=existing),
                owns_commit=True,
                race_phase=phase,
            )
            # A chat freezes the family for each check on the way; the race pauses at the save.
            for operation, callable_name, existing, phase in (
                ("create", "create_thread", False, 1),
                ("rename", "rename_thread", True, 1),
                ("chat", "_persist_exchange", False, 4),
                ("chat/stream", "_persist_exchange", False, 5),
            )
        ),
    )
