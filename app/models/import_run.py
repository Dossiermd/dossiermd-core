"""One file-import run: what a health export was parsed into, and what it wrote.

Importing a health export used to be one irreversible POST — the user picked a file and a
format, and the first thing they learned about the outcome WAS the outcome. This row splits
that into two phases. A **preview** parses, dedups and STAGES the samples on a row in
``pending``; a **commit** writes them and flips the row to ``completed``. The same row is
then the import history the Import data page lists.

Tier-0 (plaintext, indexable) is: which unit/person, which parser, the filename, the status,
the counts, the provenance FK, the reap deadline. That is deliberate — the history list must
be renderable WITHOUT opening the family crypto boundary (``GET /families/{id}/import-runs``
never unwraps a DEK), the same way ``export_jobs`` and ``archive_imports`` are listable.

``filename`` is Tier-0 by the same ruling as ``documents.filename`` and
``archive_imports.filename``: a filename can leak a hint ("hba1c_clinic.csv"), but every
existing sibling keeps it in the clear so the row is identifiable without a key, and a
one-off divergence here would only hide the leak rather than close it. The residual is
tracked as an issue rather than left silent.

The five count columns carry the ONLY count vocabulary this feature has, and every consumer
reads these names verbatim:

* ``rows``           readings the parser RECOGNISED and this run considered
* ``skipped``        rows the parser COULD NOT READ (see ``count_failed_rows``)
* ``duplicates``     of ``rows``, already present for this member
* ``truncated``      recognised NEW readings dropped by the per-commit row cap
* ``rejected_count`` of ``rows``, refused as physiologically implausible, or because stored data
  that can't be read may already hold them

plus ``created`` — what was ACTUALLY WRITTEN (never "would be written"; that figure is
``staged`` and lives only on the preview DTO). The invariant a completed run must hold is
``rows == created + duplicates + rejected_count``.

**NEVER add a min/max/avg/sum of the imported values here.** Values are PHI even in
aggregate — the same rule ``MeasurementChunk`` states in ``app/models/measurement.py``. The
per-series ranges the preview shows are computed from the decrypted staged payload in memory
and are never persisted in the clear.

Two columns are Tier 1, encrypted under the family DEK and AAD-bound to ``import_run:<id>``:

* ``staged_ciphertext`` — the parsed samples awaiting commit. Readings are PHI by
  definition. Cleared to ``b""`` on commit so the readings are not kept twice at rest.
* ``errors_ciphertext`` — the warnings, row errors and rejections. **Non-negotiable:** the
  parsers interpolate RAW CELL VALUES into their messages (``unrecognised date/time '…'``,
  ``malformed blood pressure '…'``), so the message list is PHI too.

Both are ``deferred()`` so a Tier-0 history scan never detoasts them.

``expires_at`` is indexed because an abandoned ``pending`` row is reaped by a daily cron
rather than by a discard endpoint — closing the tab IS the discard.
"""

from __future__ import annotations

import datetime
import uuid

from sqlalchemy import DateTime, ForeignKey, Integer, LargeBinary, String
from sqlalchemy.orm import Mapped, deferred, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey
from app.security.field_aad import field_aad


class ImportRun(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "import_runs"

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    # Whose readings this run targets. Authoritative and IMMUTABLE once staged: every
    # figure the preview shows was computed by deduping against THIS member's history,
    # so re-targeting a staged run would leave all of them false. Changing the person
    # re-runs the preview instead.
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )

    # --- Tier 0: what ran ---------------------------------------------------
    format: Mapped[str] = mapped_column(String(30))  # an IMPORTERS key
    filename: Mapped[str] = mapped_column(String(255))
    # pending | completed | failed. A plain varchar, never a SQLAlchemy Enum: a new
    # status must never need an ALTER TYPE migration (same reasoning as AuditAction).
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)

    # --- Tier 0: how it went (see the module docstring for the vocabulary) ---
    rows: Mapped[int] = mapped_column(Integer, default=0)
    created: Mapped[int] = mapped_column(Integer, default=0)
    duplicates: Mapped[int] = mapped_column(Integer, default=0)
    skipped: Mapped[int] = mapped_column(Integer, default=0)
    truncated: Mapped[int] = mapped_column(Integer, default=0)
    rejected_count: Mapped[int] = mapped_column(Integer, default=0)

    # The auto-created file-import HealthDataSource every written row is stamped with.
    # SET NULL mirrors Measurement.source_id semantics: losing the source registry entry
    # must not delete the history of the import.
    source_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("health_data_sources.id", ondelete="SET NULL"), default=None
    )
    # Who asked for it. Tier-0 but NOT on the DTO; SET NULL so closing an account keeps
    # the history readable (same shape as ExportJob.requested_by).
    requested_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    # Stamped at preview time. Past this, a commit answers 410 and the daily cron
    # deletes the still-pending row.
    expires_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True), index=True)
    completed_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )

    # --- Tier 1: the staged payload and the raw-value-bearing messages ------
    staged_ciphertext: Mapped[bytes] = deferred(mapped_column(LargeBinary, default=b""))
    errors_ciphertext: Mapped[bytes] = deferred(mapped_column(LargeBinary, default=b""))

    def aad_context(self, column: str) -> bytes:
        return field_aad("import_run", self.id, column)
