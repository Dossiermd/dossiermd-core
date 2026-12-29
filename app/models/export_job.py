"""Async export/backup/import jobs.

A big archive/backup **build** (and an archive **import**) can run for minutes and buffer a
whole family's data — blocking the HTTP request, pinning a scarce DB connection, and risking a
timeout/OOM. This model tracks that work when it's handed to the ARQ worker
instead: the request returns a job row immediately, the worker builds/imports off-request, and the
client polls / gets a realtime ``exports`` event, then downloads the finished artifact.

**Storage.** A finished EXPORT artifact is a *decrypted,
browsable* portable archive (or a same-version encrypted backup). To let the user download it
later, the worker must persist it — backend-aware like documents: the bytes live in
[artifact_bytes] on the ``db`` backend, else in the blobstore (fs/s3) under [artifact_ref]. Like a
document, **what is stored is ciphertext under the family's key**, bound to this
job by [aad_context], and opened only through the crypto boundary for a download or an import
(``app/services/export_jobs.py`` ``store_artifact`` / ``open_artifact``). Destroying the family's
key (erasure) leaves it unreadable; rotating the key retires it. It is also bounded: a short TTL
([expires_at]), **authenticated-only** download (no public token), explicit deletion, and a
nightly prune. An artifact stored by an earlier release is readable until it is pruned. The
artifact is sealed, stored and opened in pieces (``app/security/artifact_stream.py``), so only a
few MiB of it are in memory, except in the database, where it is one value. It is at most 2 GiB,
or just under 512 MiB in the database. The other columns here are Tier-0 job metadata.
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, LargeBinary, String
from sqlalchemy.orm import Mapped, deferred, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey
from app.security.field_aad import field_aad

# Stored native_enum=False as plain varchars (see AuditAction) so new kinds/states never migrate.
EXPORT_KINDS = ("archive", "backup", "import")
EXPORT_STATUSES = ("pending", "running", "ready", "failed", "expired")


class ExportJob(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "export_jobs"

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    # Who asked for it (for the "your exports" list); SET NULL so closing an account keeps the
    # job's audit trail without a dangling FK.
    requested_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    # Non-portable execution provenance; no raw receipt or bearer is persisted.
    # Nullable for historical jobs and imports; old pending downloads must be re-requested.
    request_session_id: Mapped[str | None] = mapped_column(String(128), default=None)
    request_credential_epoch: Mapped[int | None] = mapped_column(Integer, default=None)
    request_credential_fingerprint: Mapped[str | None] = mapped_column(String(64), default=None)
    recent_auth_audit_id: Mapped[uuid.UUID | None] = mapped_column(default=None)
    request_device_id: Mapped[uuid.UUID | None] = mapped_column(default=None)

    kind: Mapped[str] = mapped_column(String(16))  # archive | backup | import
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)

    filename: Mapped[str | None] = mapped_column(String(255), default=None)
    byte_size: Mapped[int | None] = mapped_column(Integer, default=None)
    # Import result counts, or a fixed failure code (never exception text; see export_jobs).
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)
    error: Mapped[str | None] = mapped_column(String(500), default=None)

    # IMPORT jobs only. The uploaded archive's fingerprint (see app/models/archive_import.py),
    # stamped at request time when the duplicate check runs, so the worker can record the
    # import against it once the rows have actually landed.
    source_fingerprint: Mapped[str | None] = mapped_column(String(64), default=None)
    # What the import created, for the "which of these people is you?" step: every new person
    # in import order, and the one the archive marked as its own "self" (if exactly one).
    suggested_self_member_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("family_members.id", ondelete="SET NULL"), default=None
    )
    created_member_ids: Mapped[list[str] | None] = mapped_column(JSON, default=None)

    # Backend-aware artifact storage (mirrors Document): the bytes live in [artifact_bytes] on the
    # db backend, else in the blobstore under [artifact_ref]. For an IMPORT job this holds the
    # uploaded source until the import finishes, then it's cleared.
    storage_backend: Mapped[str] = mapped_column(String(8), default="db")
    artifact_ref: Mapped[str | None] = mapped_column(String(255), default=None)
    artifact_bytes: Mapped[bytes | None] = deferred(mapped_column(LargeBinary, default=None))

    expires_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )

    # Effective feature toggles + rendering prefs of the REQUESTING user, captured at
    # enqueue (the worker runs user-less). Tier-0. Null for backup/import jobs and
    # legacy rows.
    viewer_context: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)

    def aad_context(self, column: str) -> bytes:
        return field_aad("export_job", self.id, column)
