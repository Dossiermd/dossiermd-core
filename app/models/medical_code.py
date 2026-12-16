"""Bulk medical-code catalogs (ICD-10-CM, SNOMED CT) for the coded-condition picker.

Tier-0 reference data, like the food catalog: public/operator-provided code sets
imported into one searchable table so the picker can offer the *full* vocabulary
(tens/hundreds of thousands of terms) without bundling them or calling an external
API at request time. The curated in-memory set (`condition_catalog.py`) still works
when nothing is imported; imported rows extend it. Search is by `display` substring
(pg_trgm GIN index). One row per (`system`, `code`); re-imports upsert.
"""

from __future__ import annotations

import datetime

from sqlalchemy import DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey


class MedicalCode(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "medical_codes"

    system: Mapped[str] = mapped_column(String(20), index=True)  # "icd10" | "snomed"
    code: Mapped[str] = mapped_column(String(32), index=True)
    display: Mapped[str] = mapped_column(String(400))
    # Best-effort grouping ("Condition"/"Allergy"/None); full imports don't classify.
    category: Mapped[str | None] = mapped_column(String(40), default=None)


class CodeSourceStatus(Timestamps, Base):
    """Admin-panel ingestion status for a code system. One row per ``source``
    (= the ``system``: "icd10" | "snomed"). Mirrors FoodSourceStatus."""

    __tablename__ = "code_source_status"

    source: Mapped[str] = mapped_column(String(20), primary_key=True)
    status: Mapped[str] = mapped_column(String(20), default="idle")  # idle|running|ok|error
    schedule: Mapped[str | None] = mapped_column(String(120), default=None)
    running_progress: Mapped[int] = mapped_column(Integer, default=0)
    last_import_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    last_import_seen: Mapped[int] = mapped_column(Integer, default=0)
    last_import_imported: Mapped[int] = mapped_column(Integer, default=0)
    last_import_skipped: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(String(500), default=None)
    # Release tracking (app/services/catalog_releases.py): which release the
    # last import loaded, and the newest one the daily check found published.
    imported_release: Mapped[str | None] = mapped_column(String(40), default=None)
    latest_release: Mapped[str | None] = mapped_column(String(40), default=None)
    latest_release_url: Mapped[str | None] = mapped_column(String(1000), default=None)
    release_checked_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    release_check_error: Mapped[str | None] = mapped_column(String(500), default=None)
