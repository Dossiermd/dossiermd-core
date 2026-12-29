"""Shared upload-size guards, and the conditional-response helper for encrypted images.

Reject an oversized multipart body BEFORE buffering it into memory, so no import/upload
endpoint can be used to exhaust the shared process's RAM (a memory-exhaustion DoS). Every
endpoint that reads an ``UploadFile`` should use these instead of a bare ``await file.read()``.
"""

from __future__ import annotations

import datetime
import tempfile
import uuid

from fastapi import HTTPException, Request, Response, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.models.audit import ActorType, AuditAction
from app.services.malware import MalwareFound, MalwareScanner, ScannerUnavailable


async def record_malware_block(
    session: AsyncSession, family_id: uuid.UUID, actor_id: uuid.UUID, exc: MalwareFound
) -> None:
    """Audit a blocked upload in a transaction of its own. The request fails, so whatever else
    it had written is rolled back first and never committed along with the audit row."""
    await session.rollback()
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(actor_id),
        action=AuditAction.document_malware_blocked,
        family_id=family_id,
        resource=str(uuid.uuid4()),
    )
    await session.commit()


async def scan_uploads(
    scanner: MalwareScanner,
    items: list[tuple[str, bytes]],
    session: AsyncSession,
    family_id: uuid.UUID,
    actor_id: uuid.UUID,
) -> None:
    """Malware-scan each ``(filename, bytes)`` BEFORE it is stored/parsed. A signature hit
    rejects the whole request (422, audited so nothing malicious lands in the store); a
    fail-closed scanner outage is a 503. A no-op when scanning is disabled (the default). Used
    by Inbox filing and its preview; stored uploads are scanned after the store instead
    (``app/services/file_scan.py``), and parse-immediately imports use
    :func:`scan_uploads_if_warm`. Handlers scan before they reserve an idempotency key, but a
    block no longer depends on that order: it rolls back what the request wrote."""
    for filename, data in items:
        try:
            await scanner.scan(data, filename)
        except MalwareFound as exc:
            await record_malware_block(session, family_id, actor_id, exc)
            raise HTTPException(422, "malware_detected") from exc
        except ScannerUnavailable as exc:
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE, "malware_scanner_unavailable"
            ) from exc


async def scan_uploads_if_warm(
    scanner: MalwareScanner,
    items: list[tuple[str, bytes]],
    session: AsyncSession,
    family_id: uuid.UUID,
    actor_id: uuid.UUID,
) -> None:
    """Warm-only scan for files parsed on the spot: measurement and route imports,
    meal photos. Same 422 + audit on a hit as :func:`scan_uploads`; never a 503 — a cold or
    unreachable scanner, or a scan limit, lets the file through unscanned."""
    for filename, data in items:
        try:
            await scanner.scan_if_warm(data, filename)
        except MalwareFound as exc:
            await record_malware_block(session, family_id, actor_id, exc)
            raise HTTPException(422, "malware_detected") from exc


def conditional_image_response(
    request: Request, updated_at: datetime.datetime, *, headers: dict[str, str]
) -> Response | None:
    """A 304 when the caller already holds this version, else ``None`` (serve the body).

    Both encrypted-image endpoints (member profile photos, meal photos) set an ETag keyed on
    the row's ``updated_at``. Until now nothing honoured ``If-None-Match``, so every re-render
    unwrapped the family DEK, decrypted, wrote an audit row and committed — a diary day with
    several thumbnails paid that per image, per page load.

    **Call this only AFTER the family-scoped row lookup**, never before: answering from the
    header alone would turn the endpoint into an existence oracle for ids the caller may not
    see.
    """
    if updated_at.tzinfo is None:
        updated_at = updated_at.replace(tzinfo=datetime.UTC)
    etag = f'"{updated_at.timestamp()}"'
    if request.headers.get("if-none-match") == etag:
        return Response(
            status_code=status.HTTP_304_NOT_MODIFIED,
            headers={**headers, "etag": etag},
        )
    return None


async def read_capped(file: UploadFile, max_bytes: int) -> bytes:
    """Read an upload in 1 MB chunks, aborting (413) once it exceeds ``max_bytes`` — so a huge
    upload is rejected without buffering more than the limit."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(1 << 20)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise HTTPException(413, "file exceeds the upload size limit")
        chunks.append(chunk)
    return b"".join(chunks)


async def read_capped_spooled(
    file: UploadFile, max_bytes: int, *, memory_cap: int = 16 << 20
) -> tempfile.SpooledTemporaryFile[bytes]:
    """Stream an upload into a :class:`tempfile.SpooledTemporaryFile` (RAM up to
    ``memory_cap``, then spilled to disk), aborting (413) once it exceeds ``max_bytes``.
    Use this instead of :func:`read_capped` for large uploads (archive import) so the
    body is never held fully in memory. The returned file is positioned at 0; the
    caller owns closing it."""
    spool: tempfile.SpooledTemporaryFile[bytes] = tempfile.SpooledTemporaryFile(max_size=memory_cap)
    total = 0
    try:
        while True:
            chunk = await file.read(1 << 20)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise HTTPException(413, "file exceeds the upload size limit")
            spool.write(chunk)
    except BaseException:
        spool.close()
        raise
    spool.seek(0)
    return spool


def reject_oversized_body(request: Request, max_bytes: int) -> None:
    """In-handler backstop keyed on the Content-Length header (the whole multipart body).
    By the time it runs FastAPI has already parsed the multipart body, so it saves no
    transfer: the pre-read reject is ``PublicBodyCapMiddleware`` in ``app/main.py``
    (``_UPLOAD_CAPS``). The streaming read in :func:`read_capped` is the authoritative cap."""
    clen = request.headers.get("content-length")
    if clen and clen.isdigit() and int(clen) > max_bytes + (1 << 20):
        raise HTTPException(413, "upload exceeds the size limit")
