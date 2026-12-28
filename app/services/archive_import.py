"""Archive import — the gate, the quota check, and the duplicate guard for
"seed a unit from an uploaded portable archive".

Two independent switches must both allow it:

* ``DM_ARCHIVE_IMPORT_ENABLED`` — the **instance master switch** (off by default at launch).
  A self-hoster / operator opts the whole deployment in; nothing can turn the feature on for
  an instance that hasn't.
* the ``archive_import`` operator feature flag — live-toggleable and targetable per
  user/family/country from the admin console, so a hosted deployment can roll the feature
  out gradually or switch it off without a redeploy. A missing flag row means enabled (the
  registry convention), so an instance already running the env var keeps the feature.

Everything that gates archive import — the endpoints and ``UsageOut.archive_import_enabled``
(what the clients hide the import UI on) — resolves it here, so the two can't drift.

The rest of the module is what every import path must do *before* it starts writing rows:
check the unit has room for what the archive declares (:func:`ensure_archive_capacity`) and
that this exact archive hasn't already been imported (:func:`check_duplicate_import`).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
import zipfile
from dataclasses import dataclass
from typing import IO, Any

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.deps import CurrentUser
from app.models.archive_import import ArchiveImportRecord
from app.security.locks import acquire_family_crypto_lock
from app.services.feature_flags import PolicyAction, PolicyActor, evaluate_target_policy
from app.services.quota import ensure_member_seat, ensure_storage, get_family

_HASH_CHUNK = 1 << 20  # hash in 1 MiB chunks — an archive is never held whole in RAM


class InvalidPeriodArchive(ValueError):
    """Period-order metadata is malformed, rather than merely uncertain."""

    def __init__(self) -> None:
        super().__init__(
            "The archive's period order is invalid. Export a new archive and try again."
        )


class UnsupportedArchive(ValueError):
    """The archive is readable but not a DossierMD format or schema version this server
    imports. A ``ValueError`` so the synchronous import still answers 422 with it."""


class ArchiveTooLarge(ValueError):
    """The archive is over the decompressed-size limit (``DM_MAX_ARCHIVE_MB``). A
    ``ValueError`` for the same reason as :class:`UnsupportedArchive`."""

    def __init__(self) -> None:
        super().__init__("archive is too large when decompressed")


async def archive_import_enabled_for(
    session: AsyncSession, current: CurrentUser, *, family_id: uuid.UUID
) -> bool:
    """Metadata availability for this destination; execution separately requires admin."""
    if not get_settings().archive_import_enabled:
        return False
    return (
        await evaluate_target_policy(
            session, PolicyActor(current.user_id), family_id, "archive_import", PolicyAction("read")
        )
    ).allowed


def _declared_members(z: zipfile.ZipFile) -> list[Any]:
    """The archive's ``data/members.json``, or [] if it's absent or unreadable (a malformed
    archive is the importer's error to raise, not this check's).

    This reads a member of an untrusted zip *before* ``import_portable_archive``'s zip-bomb
    guard runs, so it enforces the same per-member decompression cap first.
    """
    try:
        info = z.getinfo("data/members.json")
    except KeyError:
        return []
    from app.export.portable import ARCHIVE_COMPRESSION, read_archive_member

    if info.compress_type not in ARCHIVE_COMPRESSION:
        raise HTTPException(422, "archive uses an unsupported compression method")
    if info.file_size > get_settings().max_archive_mb * 1024 * 1024:
        raise HTTPException(422, "archive is too large when decompressed")
    try:
        raw = read_archive_member(z, info)
    except ValueError as exc:  # the bytes actually decoded passed the cap
        raise HTTPException(422, "archive is too large when decompressed") from exc
    except zipfile.BadZipFile:
        return []
    try:
        members = json.loads(raw)
    except ValueError:
        return []
    return members if isinstance(members, list) else []


@dataclass(frozen=True)
class ArchiveCapacity:
    incoming_members: int
    incoming_bytes: int


def prepare_archive_capacity(z: zipfile.ZipFile) -> ArchiveCapacity:
    return ArchiveCapacity(
        len(_declared_members(z)),
        sum(
            info.file_size
            for info in z.infolist()
            if not info.is_dir()
            and info.filename.startswith(("documents/", "photos/", "meal-photos/"))
        ),
    )


async def ensure_archive_capacity(
    session: AsyncSession, family_id: uuid.UUID, prepared: ArchiveCapacity
) -> None:
    """Check prepared figures against fresh quotas after the family lock."""
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    family = await get_family(session, family_id)
    if prepared.incoming_members:
        await ensure_member_seat(session, family, incoming=prepared.incoming_members)
    if prepared.incoming_bytes:
        await ensure_storage(session, family, prepared.incoming_bytes)


_JOURNAL_MEMBERS = ("data/journal_entries.json", "viewer/data/journal_entries-")


async def compute_archive_fingerprint(source: IO[bytes]) -> str:
    """Hex SHA-256 of what the plain ZIP holds, read off the request thread.

    Every member's name, size and CRC, but for the journal's: each device adds the words it can
    open to its own download (TWINS.md, "Journal words"), and those are the same archive. The
    manifest's ``created_at`` tells two archives apart. Bytes that are no ZIP are hashed whole.

    Hashed AFTER any passphrase unwrap: the container is nonced, so wrapping one archive
    twice gives two different files but the same import — which is exactly what the
    duplicate guard must catch. Leaves ``source`` where it found it.
    """

    def _digest() -> str:
        pos = source.tell()
        source.seek(0)
        digest = hashlib.sha256()
        try:
            with zipfile.ZipFile(source) as z:
                members = [
                    [info.filename, info.file_size, info.CRC]
                    for info in z.infolist()
                    if not info.filename.startswith(_JOURNAL_MEMBERS)
                ]
            digest.update(json.dumps(members).encode())
            source.seek(pos)
            return digest.hexdigest()
        except zipfile.BadZipFile:
            source.seek(0)
        while chunk := source.read(_HASH_CHUNK):
            digest.update(chunk)
        source.seek(pos)
        return digest.hexdigest()

    return await asyncio.to_thread(_digest)


async def _find_import(
    session: AsyncSession, family_id: uuid.UUID, fingerprint: str
) -> ArchiveImportRecord | None:
    return (
        await session.execute(
            select(ArchiveImportRecord).where(
                ArchiveImportRecord.family_id == family_id,
                ArchiveImportRecord.fingerprint == fingerprint,
            )
        )
    ).scalar_one_or_none()


async def check_duplicate_import(
    session: AsyncSession, family_id: uuid.UUID, fingerprint: str, *, force: bool
) -> None:
    """Raise 409 if this unit already imported this exact archive, unless ``force``.

    The detail carries a machine-checkable ``archive_already_imported:`` prefix (same shape as
    ``malware_detected:``) so a client can offer "Import anyway" instead of parsing prose.
    """
    if force:
        return
    existing = await _find_import(session, family_id, fingerprint)
    if existing is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"archive_already_imported: first imported {existing.created_at.date().isoformat()}",
        )


async def record_archive_import(
    session: AsyncSession,
    family_id: uuid.UUID,
    fingerprint: str,
    *,
    requested_by: uuid.UUID | None,
    filename: str | None,
) -> None:
    """Remember that this archive landed in this unit (get-or-create). Called in the SAME
    transaction as the import, so a rolled-back import leaves no fingerprint behind.

    Concurrency note: two simultaneous imports of the same archive can both pass
    ``check_duplicate_import`` before either commits. On the **async/worker path**
    (``export_jobs.run_export_job``) that race is benign — this is get-or-create, so the
    worst case is one extra copy. On the **sync HTTP path** (``api/data.py``'s
    ``POST .../archive/import``) it isn't as forgiving: the loser's INSERT here hits
    ``uq_archive_import_fingerprint`` at commit and the whole request fails, rolling back
    everything ``import_portable_archive`` just wrote for it — safe (no duplicate data
    lands), but not "one extra copy"; the loser has to retry.
    """
    existing = await _find_import(session, family_id, fingerprint)
    if existing is not None:
        return
    session.add(
        ArchiveImportRecord(
            family_id=family_id,
            fingerprint=fingerprint,
            filename=filename[:255] if filename else None,
            requested_by=requested_by,
        )
    )
