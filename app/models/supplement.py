"""Supplements — a per-person regimen ("stack") plus an intake log.

Mirrors the tiering used by nutrition/measurements: the *schedule* (frequency,
active, dates) is Tier-0 so "what's due today" and adherence can be computed
without a key, while the **name + dose** are Tier-1 (encrypted under the family
DEK) because, like a medication, they're revealing.

- ``Supplement`` — one item in the regimen (Vitamin D3 1000 IU daily).
- ``SupplementIntake`` — one logged dose (a day you took it), Tier-0 + a ref to
  the supplement (the sensitive name lives on the supplement, already encrypted).
- ``SupplementCatalogItem`` — Tier-0 reference data (common supplements + a
  family's own), for quick-add; ``family_id IS NULL`` = a seeded global item.

Reminders reuse the calendar: a supplement reminder is a ``CalendarEvent`` with
``event_type=supplement`` + ``supplement_id`` (see ``app/models/schedule.py``).
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any

from sqlalchemy import (
    JSON,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey
from app.security.field_aad import field_aad

# The legacy "how often" values a write WITHOUT a schedule may carry (intake answers are
# filtered against this). The `frequency` column is a plain string (Tier-0), since the
# dose-schedule change DERIVED from `schedule` (dose_schedule.derived_frequency), so it can
# also hold "custom" (anything richer). "custom" is deliberately NOT listed here: it says
# nothing about when to dose, so a schedule-less "custom" is a 422 (SupplementCreate).
# Adherence and "due" read the schedule, never this.
FREQUENCIES = ("daily", "twice_daily", "thrice_daily", "weekly", "as_needed")


class Supplement(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "supplements"

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )
    # "supplement" | "medication" — the same regimen/intake/adherence machinery powers
    # both; the Medications page is this filtered to kind="medication". Tier-0 (a string
    # so new kinds never need a migration). The revealing name/dose stay encrypted.
    kind: Mapped[str] = mapped_column(
        String(20), default="supplement", server_default="supplement", index=True
    )
    # --- Tier 0: schedule (so "due today" + adherence work without a key) ---
    active: Mapped[bool] = mapped_column(default=True, index=True)
    frequency: Mapped[str] = mapped_column(String(20), default="daily")
    # Tier-0 dose schedule (DoseSchedule JSON) — the source of truth;
    # `frequency` is derived from it. Null only on rows written before an earlier migration
    # (readers go through dose_schedule.effective_schedule, which derives one).
    schedule: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)
    # A finite *course* (e.g. a 7-day antibiotic) vs an ongoing/long-term regimen (e.g. blood
    # pressure). For a course, `ended_on` is the planned last day (set at creation) and its
    # reminders stop then; ongoing meds have no end. Tier-0.
    is_course: Mapped[bool] = mapped_column(default=False, server_default="false")
    started_on: Mapped[datetime.date | None] = mapped_column(Date, default=None)
    ended_on: Mapped[datetime.date | None] = mapped_column(Date, default=None)
    # The first day the current `schedule` set the doses: the day after its last change (the day
    # of the change is part old, part new). Null = since `started_on`. Adherence never scores an
    # earlier day, whose doses an older schedule set. Tier-0.
    schedule_from: Mapped[datetime.date | None] = mapped_column(Date, default=None)
    # {"schedule", "schedule_from"} as they stood before that change, read only while it is still
    # the same day, so undoing a mistaken edit gives the scored days back. Tier-0.
    previous_schedule: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)
    # Coded-substance system: 'unii' when a UNII is set, else null. Tier-0 like
    # MedicalRecord.code_system (reveals nothing alone); the code+display are as revealing as
    # the name, so they ride in the encrypted payload (unii_code/unii_display), not here.
    code_system: Mapped[str | None] = mapped_column(String(20), default=None, index=True)
    # "Keep private" (Tier-0). When true this regimen item is EXCLUDED from every automated /
    # egress path the way MedicalRecord.exclude_from_processing is — physician reports, the
    # caregiver digest, and the assistant's structured context. The default matters for
    # sexual/reproductive-health meds (birth control, HRT, PrEP): a unit can default new entries
    # private (Family.default_private) or the user flips it per item. The flag reveals nothing on
    # its own, so it stays plaintext; the revealing name/dose remain encrypted in the payload.
    exclude_from_processing: Mapped[bool] = mapped_column(default=False, server_default="false")
    # "Supply tracking is on" (Tier-0). Says nothing about the quantity, which
    # is Tier-1 (the payload's `supply` settings + the SupplementStockEvent ledger); the refill
    # worker uses it to find candidates without decrypting. Clients read `supply`, never this.
    tracks_supply: Mapped[bool] = mapped_column(default=False, server_default="false")
    # --- Tier 1: encrypted {name, brand, dose, …, supplement_class, unii_code, unii_display,
    # supply}. The class is here, not in a column: a medication class (SSRI, insulin) is as
    # revealing as a diagnosis. ---
    payload_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)

    def aad_context(self, column: str) -> bytes:
        return field_aad("supplement", self.id, column)


# A dose the person decided not to take is `skipped`: it answers its reminder like a taken one, and
# counts as not taken everywhere else.
INTAKE_STATUSES = ("taken", "skipped")


class SupplementIntake(UUIDPrimaryKey, Timestamps, Base):
    """One logged dose, taken or skipped. Tier-0 only — the revealing name/dose are on the
    supplement. A reader that counts doses taken filters on ``status``."""

    __tablename__ = "supplement_intakes"
    __table_args__ = (
        Index(
            "uq_supplement_intakes_reminder_occurrence",
            "family_id",
            "reminder_event_id",
            "reminder_on",
            unique=True,
        ),
        CheckConstraint(
            "status IN (" + ", ".join(f"'{s}'" for s in INTAKE_STATUSES) + ")",
            name="ck_supplement_intakes_status",
        ),
    )

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    supplement_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("supplements.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )
    status: Mapped[str] = mapped_column(String(10), default="taken", server_default="taken")
    # For a skipped dose, the day it was due and the moment it was skipped.
    taken_on: Mapped[datetime.date] = mapped_column(Date, index=True)
    taken_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    source: Mapped[str] = mapped_column(String(20), default="manual")
    # Tier-1: the actual dose taken when it differed from the regimen (e.g. "500 IU"
    # instead of the usual 1000). Encrypted like the supplement's dose; null = as
    # prescribed. AAD-bound to this intake.
    dose_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    # The reminder occurrence this dose resolved, so repeating that resolve logs nothing more.
    # Not a foreign key: a schedule edit replaces its reminder rows, and the dose must stay.
    reminder_event_id: Mapped[uuid.UUID | None] = mapped_column(default=None)
    reminder_on: Mapped[datetime.date | None] = mapped_column(Date, default=None)
    # That reminder's clock time, "HH:MM". It outlives the row, so reminders turned off and on
    # again find their dose.
    reminder_time: Mapped[str | None] = mapped_column(String(5), default=None)

    def aad_context(self, column: str) -> bytes:
        return field_aad("supplement_intake", self.id, column)


# The ledger's event kinds: `count` and `refill` are entered by the
# person, `dose_size` is written by the server whenever `per_dose` is set or changed, and
# `rebase` only by archive import.
STOCK_EVENT_KINDS = ("count", "refill", "dose_size", "rebase")


class SupplementStockEvent(UUIDPrimaryKey, Timestamps, Base):
    """One entry in a regimen item's supply ledger.

    Tier-0: the kind and ``recorded_at``, the SERVER instant the event was recorded. It is an
    explicit column, kept by archive import and backup restore, unlike ``created_at``, which an
    import resets; ledger order is (``recorded_at``, ``id``) only. Tier-1: the quantity,
    AAD-bound to ``supplement_stock_event:<id>``. The derivation is ``app/services/supply.py``.
    """

    __tablename__ = "supplement_stock_events"
    __table_args__ = (
        CheckConstraint(
            "kind IN (" + ", ".join(f"'{k}'" for k in STOCK_EVENT_KINDS) + ")",
            name="ck_supplement_stock_events_kind",
        ),
        Index(
            "ix_supplement_stock_events_supplement_id_recorded_at", "supplement_id", "recorded_at"
        ),
    )

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    supplement_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("supplements.id", ondelete="CASCADE")
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(10))
    recorded_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True))
    quantity_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)

    def aad_context(self, column: str) -> bytes:
        return field_aad("supplement_stock_event", self.id, column)


class SupplementSpan(UUIDPrimaryKey, Timestamps, Base):
    """One contiguous period during which a regimen item was actually being taken.

    ``Supplement.started_on``/``ended_on`` describe only the CURRENT span — reactivating
    clears ``ended_on`` by design (``app/services/supplement.py``), which destroys the
    previous period. These rows are the history that makes "was I on this drug in March?"
    answerable, and they back the measurement-chart regimen overlay: without them a drug
    taken Jan-Mar and again Aug-now draws as one unbroken band from January, overstating
    exposure exactly where a before/after read of a chart depends on it.

    Tier-0: a date range plus a foreign key reveals nothing the ``Supplement`` row does not
    already expose in plaintext, so there is no ciphertext and no rotation-registry entry.

    Invariant: spans for one supplement are disjoint and ordered; at most one has a NULL
    ``ended_on``, and it exists iff the supplement is ``active``.
    """

    __tablename__ = "supplement_spans"

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    supplement_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("supplements.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )
    started_on: Mapped[datetime.date] = mapped_column(Date, index=True)
    # NULL = still open (the supplement is active).
    ended_on: Mapped[datetime.date | None] = mapped_column(Date, default=None)


class SupplementCatalogItem(UUIDPrimaryKey, Timestamps, Base):
    """A common supplement for quick-add. Tier-0 reference data; ``family_id IS
    NULL`` = a seeded global item, set = that unit's custom entry."""

    __tablename__ = "supplement_catalog_items"
    # Bounded short-query suggestions walk curated rows in (name, id) order.
    __table_args__ = (
        Index(
            "ix_supplement_catalog_items_seed_suggest",
            "name",
            "id",
            sqlite_where=text("source = 'seed'"),
            postgresql_where=text("source = 'seed'"),
        ),
    )

    family_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), default=None, index=True
    )
    kind: Mapped[str] = mapped_column(
        String(20), default="supplement", server_default="supplement", index=True
    )
    name: Mapped[str] = mapped_column(String(160), index=True)
    default_dose: Mapped[float | None] = mapped_column(Float, default=None)
    default_unit: Mapped[str | None] = mapped_column(
        String(20), default=None
    )  # IU, mg, mcg, capsule…
    form: Mapped[str | None] = mapped_column(String(30), default=None)  # capsule, tablet, softgel…
    category: Mapped[str | None] = mapped_column(
        String(30), default=None
    )  # ingredient class — same vocabulary as SUPPLEMENT_CLASSES (vitamin/mineral/botanical/…)
    # --- Provenance + coded identity (mirrors FoodCatalogItem) ---
    # source: 'seed' (curated) | 'custom' (a family's own) | 'dsld' (bulk NIH DSLD import).
    source: Mapped[str] = mapped_column(
        String(20), default="seed", server_default="seed", index=True
    )
    # DSLD ingredient id (or other external key) — the (source, external_id) upsert key for imports.
    external_id: Mapped[str | None] = mapped_column(String(64), default=None, index=True)
    # FDA UNII substance code (e.g. Nattokinase = H81695M5OP), when known. Tier-0 reference data.
    unii: Mapped[str | None] = mapped_column(String(20), default=None, index=True)


class SupplementSourceStatus(Timestamps, Base):
    """Admin-panel ingestion status for a bulk supplement database (NIH DSLD). One row per
    ``source`` (currently only "dsld"). Mirrors ``FoodSourceStatus``/``CodeSourceStatus`` —
    counts, last import, live progress, errors."""

    __tablename__ = "supplement_source_status"

    source: Mapped[str] = mapped_column(String(20), primary_key=True)  # "dsld"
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
