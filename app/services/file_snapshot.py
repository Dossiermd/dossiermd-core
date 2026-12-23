"""Copy one approved file version while its row is locked; never return a live row."""

from __future__ import annotations

import contextlib
import json
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Literal, cast
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

from app.audit.log import record_audit
from app.models.audit import AuditAction
from app.models.document import Document, ScanStatus
from app.models.family import FamilyMember
from app.security.boundary import open_family_cipher
from app.security.envelope import (
    MAX_ENVELOPE_OVERHEAD,
    PrivateSlotUnavailableError,
    decrypt_with_file_dek,
)
from app.security.field_aad import field_aad
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.services.blob_codec import decompress_blob
from app.services.blobstore import blob_store_for
from app.services.cost_admission import thread_work_to_completion
from app.services.file_safety import (
    FILE_SECURITY_HEADERS,
    SIGNATURE_BYTES,
    FileSafety,
    classify_stored_file,
)
from app.services.photo import MAX_PHOTO_BYTES
from app.services.scan_gate import require_servable

FileKind = Literal["document", "member_photo"]


@dataclass(frozen=True)
class FileMetadata:
    family_id: UUID
    file_id: UUID
    kind: FileKind
    scan_status: ScanStatus | None
    filename: str
    content_type: str | None
    size_bytes: int
    updated_at: datetime
    storage_ref: str | None
    has_file: bool
    wrapped_file_dek: bytes | None
    filename_ciphertext: bytes | None


@dataclass(frozen=True)
class EncryptedFileSnapshot(FileMetadata):
    ciphertext: bytes


class UnavailableFileSnapshot(HTTPException):
    def __init__(self, metadata: FileMetadata, refusal: HTTPException):
        super().__init__(
            refusal.status_code,
            refusal.detail,
            headers=FILE_SECURITY_HEADERS,
        )
        self.metadata = FileMetadata(
            **{name: getattr(metadata, name) for name in FileMetadata.__dataclass_fields__}
        )


@dataclass(frozen=True)
class ServedFile:
    data: bytes
    safety: FileSafety
    etag: str
    metadata: EncryptedFileSnapshot


async def capture_servable_file(
    session: AsyncSession, *, family_id: UUID, file_id: UUID, kind: FileKind
) -> EncryptedFileSnapshot:
    return await _capture_file(session, family_id=family_id, file_id=file_id, kind=kind)


async def capture_moveout_file(
    session: AsyncSession, *, family_id: UUID, file_id: UUID, kind: FileKind
) -> EncryptedFileSnapshot:
    """Internal transport only; destination scans afresh. Never a public export adapter."""
    return await _capture_file(
        session, family_id=family_id, file_id=file_id, kind=kind, transport=True
    )


async def _capture_file(
    session: AsyncSession,
    *,
    family_id: UUID,
    file_id: UUID,
    kind: FileKind,
    transport: bool = False,
) -> EncryptedFileSnapshot:
    if session.new or session.dirty or session.deleted:
        raise RuntimeError("flush pending state before capturing a file")
    model = Document if kind == "document" else FamilyMember
    column = Document.content_ciphertext if kind == "document" else FamilyMember.photo_ciphertext
    with session.no_autoflush:
        if (
            await session.scalar(
                select(model.id).where(model.id == file_id, model.family_id == family_id)
            )
            is None
        ):
            raise HTTPException(404, "file not found")
        await acquire_family_crypto_lock(session, family_id, blocking=True)
        # Rollback releases ONLY locks acquired in this read-only savepoint. The outer
        # crypto fence and caller's mutations/audits survive; no writes happen inside it.
        savepoint = await session.begin_nested()
        row = None
        try:
            row = cast(
                Document | FamilyMember | None,
                await session.scalar(
                    select(model)
                    .where(model.id == file_id, model.family_id == family_id)
                    .options(undefer(column))
                    .with_for_update(key_share=True)
                    .execution_options(populate_existing=True)
                ),
            )
            if row is None:
                raise HTTPException(404, "file not found")
            blob: bytes | None
            if isinstance(row, Document):
                metadata = FileMetadata(
                    family_id,
                    file_id,
                    kind,
                    row.scan_status,
                    row.filename,
                    row.content_type,
                    row.size_bytes,
                    row.updated_at,
                    row.storage_ref,
                    bool(row.content_ciphertext or row.storage_ref),
                    row.wrapped_file_dek,
                    row.filename_ciphertext,
                )
                blob = row.content_ciphertext
                backend = row.storage_backend
            else:
                metadata = FileMetadata(
                    family_id,
                    file_id,
                    kind,
                    row.photo_scan_status,
                    "photo." + (row.photo_content_type or "").removeprefix("image/"),
                    row.photo_content_type,
                    row.photo_size_bytes,
                    row.updated_at,
                    row.photo_storage_ref,
                    row.has_photo,
                    None,
                    None,
                )
                blob = row.photo_ciphertext
                backend = row.photo_storage_backend
            try:
                # A metadata-only import never received the original: refuse before the
                # has-file rule and before any transport exception.
                if isinstance(row, Document) and not row.file_available:
                    require_servable(metadata.scan_status, file_available=False)
                if not metadata.has_file and metadata.scan_status != ScanStatus.blocked:
                    raise HTTPException(404, "file not found")
                if not (
                    transport
                    and metadata.scan_status in {ScanStatus.pending, ScanStatus.not_scanned}
                ):
                    require_servable(metadata.scan_status)
                # Compression is opportunistic (never larger than plaintext); AES-GCM
                # adds a version byte, 12-byte nonce and 16-byte tag.
                # An earlier migration left existing photo sizes at zero, without a backfill.
                # Unknown photo sizes still obey the upload ceiling; documents stay exact.
                size_limit = (
                    MAX_PHOTO_BYTES
                    if kind == "member_photo" and metadata.size_bytes <= 0
                    else max(metadata.size_bytes, 0)
                )
                limit = size_limit + MAX_ENVELOPE_OVERHEAD
                if metadata.storage_ref:
                    buffer = bytearray()
                    async for chunk in blob_store_for(backend).iter_chunks(metadata.storage_ref):
                        if len(buffer) + len(chunk) > limit:
                            raise HTTPException(404, "file unavailable")
                        buffer.extend(chunk)
                    blob = bytes(buffer)
                if not blob or len(blob) > limit:
                    raise HTTPException(404, "file unavailable")
                return EncryptedFileSnapshot(**asdict(metadata), ciphertext=blob)
            except HTTPException as exc:
                raise UnavailableFileSnapshot(metadata, exc) from exc
            except FileNotFoundError as exc:
                raise UnavailableFileSnapshot(
                    metadata, HTTPException(404, "file unavailable")
                ) from exc
        finally:
            if row is not None:
                # Archive callers retain metadata rows across slices. Do not let the
                # identity map retain every undeferred blob after copying this one.
                session.expire(row, [column.key])
            await savepoint.rollback()


async def decrypt_file_snapshot(
    session: AsyncSession,
    snapshot: EncryptedFileSnapshot,
    principal: Principal,
    *,
    max_output_bytes: int | None = None,
) -> ServedFile:
    """``max_output_bytes`` bounds the actual decompressed plaintext (BlobTooLargeError)."""
    photo = snapshot.kind == "member_photo"
    context = (
        field_aad("member-photo", snapshot.file_id, "photo_ciphertext")
        if photo
        else field_aad("document", snapshot.file_id, "content_ciphertext")
    )
    async with open_family_cipher(
        session,
        snapshot.family_id,
        principal,
        reason="read member photo" if photo else "download document",
        for_write=False,
    ) as cipher:
        filename = snapshot.filename
        if snapshot.filename_ciphertext:
            # The row holds only a placeholder name, which would classify every file as binary.
            with contextlib.suppress(PrivateSlotUnavailableError):
                sealed = cipher.decrypt_str(
                    snapshot.filename_ciphertext,
                    context=field_aad("document", snapshot.file_id, "filename_ciphertext"),
                )
                filename = str(json.loads(sealed).get("filename") or filename)
        # A cancelled request waits for its decrypt thread before leaving, so a held
        # capability_work slot or lease is released only once the work has stopped.
        if not photo and snapshot.wrapped_file_dek is not None:
            file_dek = cipher.unwrap_file_dek(snapshot.wrapped_file_dek, doc_id=snapshot.file_id)
            data = await thread_work_to_completion(
                lambda: decompress_blob(
                    decrypt_with_file_dek(
                        file_dek,
                        snapshot.ciphertext,
                        family_id=str(snapshot.family_id),
                        doc_id=snapshot.file_id,
                    ),
                    max_output_bytes=max_output_bytes,
                )
            )
        else:
            data = await thread_work_to_completion(
                lambda: decompress_blob(
                    cipher.decrypt(snapshot.ciphertext, context=context),
                    max_output_bytes=max_output_bytes,
                )
            )
    safety = classify_stored_file(filename, snapshot.content_type, data[:SIGNATURE_BYTES])
    unknown_photo_size = photo and snapshot.size_bytes <= 0
    if (unknown_photo_size and len(data) > MAX_PHOTO_BYTES) or (
        not unknown_photo_size and len(data) != snapshot.size_bytes
    ):
        raise UnavailableFileSnapshot(snapshot, HTTPException(404, "file unavailable"))
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.member_photo_read if photo else AuditAction.document_read,
        family_id=snapshot.family_id,
        resource=str(snapshot.file_id),
    )
    version = snapshot.updated_at
    if version.tzinfo is None:
        version = version.replace(tzinfo=UTC)
    return ServedFile(data, safety, f'"{version.timestamp()}"', snapshot)
