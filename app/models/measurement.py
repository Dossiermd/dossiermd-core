"""Health measurements tracked over time (weight, height, BP, glucose, …).

Each row is one reading for a person. The *when* and *what kind* are Tier-0
(plaintext, so the series can be ordered and filtered without unwrapping a key);
the **values are Tier-1** — encrypted under the family DEK — so a weight or
glucose reading never sits in the database in the clear. Charting decrypts the
series through the audited boundary, client-side.

``metric_type`` is stored as a string (``native_enum=False``) so new metric kinds
never require an enum migration. Blood pressure uses both ``value`` and a second
value (systolic/diastolic), encrypted together as JSON in ``value_ciphertext``.
"""

from __future__ import annotations

import datetime
import enum
import uuid

from sqlalchemy import (
    Boolean,
    ColumnElement,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    UniqueConstraint,
    or_,
    text,
)
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import Mapped, deferred, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey
from app.security.field_aad import field_aad
from parser_runner.clinical_types import MetricType as MetricType

# Rollup bucket resolutions. Kept here (not in the service) so the model, the service
# and the migration all read one definition.
GRAIN_DAY = "day"
GRAIN_HOUR = "hour"
ROLLUP_GRAINS = (GRAIN_DAY, GRAIN_HOUR)
# ``hour`` sentinel for a whole-day bucket — see MeasurementDailyRollup.hour.
DAY_BUCKET_HOUR = -1


class ObservationSource(str, enum.Enum):
    """Where a reading/result came from. The seam for future device/wearable/
    health-platform sync (CGM, step counters, Apple Health, Google Health): an
    ingest just stamps the right source. Stored ``native_enum=False`` so new
    sources never need a migration."""

    manual = "manual"  # typed in by a person
    home_test = "home_test"  # at-home kit/meter (e.g. finger-prick glucose)
    device = "device"  # a connected device / wearable
    lab_import = "lab_import"  # imported from a lab/clinic report
    health_app = "health_app"  # synced from Apple Health / Google Health / Health Connect
    voice = "voice"  # spoken quick-entry via the voice assistant (app/api/voice.py)
    assistant = "assistant"  # logged through an AI assistant connector (app/mcp_patient)


class SourceKind(str, enum.Enum):
    """A registered place readings come from — for attribution + a "connected
    sources" view, and the target a mobile companion app registers itself as.
    Stored ``native_enum=False`` so new kinds never need a migration."""

    google_health = "google_health"  # Google Health Connect, via the on-device companion app
    apple_health = "apple_health"  # Apple HealthKit, via the on-device companion app
    device = "device"  # a generic connected device / wearable
    file_import = "file_import"  # a file the user uploaded (CSV / platform export)
    other = "other"


# How each registered source kind stamps the readings it ingests.
SOURCE_KIND_OBSERVATION = {
    SourceKind.google_health: "health_app",
    SourceKind.apple_health: "health_app",
    SourceKind.device: "device",
    SourceKind.file_import: "health_app",
    SourceKind.other: "device",
}


#: Legacy custom-metric names that are now first-class ``MetricType`` values. Anything that
#: REFERS to a series by name (condition-pack features, hub pins, saved config) may still carry
#: the old ``other:<name>`` spelling and must be folded through this, or it silently matches
#: nothing after an earlier migration relabels the rows.
#: Twins: web ``lib/schedule.ts PROMOTED_CUSTOM_METRICS`` ↔ Android/iOS ``PROMOTED_CUSTOM_METRICS``
#: ↔ an earlier migration's own ``PROMOTED`` (kept separate so the migration stays
#: self-contained).
PROMOTED_CUSTOM_METRICS: dict[str, MetricType] = {
    "hrv": MetricType.hrv,
    "hrv_rmssd": MetricType.hrv,
    "hrv_sdnn": MetricType.hrv_sdnn,
    "resting_heart_rate": MetricType.resting_heart_rate,
    "vo2max": MetricType.vo2max,
    "vo2_max": MetricType.vo2max,
    "calories_burned": MetricType.calories_burned,
    "active_calories": MetricType.active_calories,
}


def promoted_metric_for(custom_metric: str | None) -> MetricType | None:
    """The first-class metric a legacy ``other:<name>`` series now belongs to, else None."""
    if not custom_metric:
        return None
    return PROMOTED_CUSTOM_METRICS.get(custom_metric.strip().lower())


class Measurement(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "measurements"

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    # member_id and metric_type have no index of their own: see __table_args__.
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE")
    )

    # --- Tier 0: series metadata (plaintext, indexable) ---------------------
    metric_type: Mapped[MetricType] = mapped_column(Enum(MetricType, native_enum=False, length=40))
    # When metric_type == other, the user's canonical name for this custom metric
    # (Tier-0 so the series can be grouped/trended without a key). Reusing the same
    # name later groups into one series — giving custom metrics a stable identity.
    custom_metric: Mapped[str | None] = mapped_column(String(60), default=None, index=True)
    unit: Mapped[str | None] = mapped_column(String(20), default=None)
    # Trimmed submitted spelling; unit keeps its legacy normalized/indexable form.
    original_unit: Mapped[str | None] = mapped_column(String(256), default=None)
    measured_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True), index=True)
    source: Mapped[ObservationSource] = mapped_column(
        Enum(ObservationSource, native_enum=False, length=20), default=ObservationSource.manual
    )
    # The registered HealthDataSource this reading came through, if any (NULL for
    # manual entry). Gives each row precise provenance — "Android · Health Connect",
    # an uploaded CSV's name, etc. — finer than the coarse ObservationSource above.
    # ON DELETE SET NULL: removing a source de-attributes its readings, never deletes.
    source_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("health_data_sources.id", ondelete="SET NULL"), default=None, index=True
    )
    # The originating app UNDER the integration — e.g. which Health Connect writer
    # (Fitbit / Samsung Health / Google Fit) actually recorded this reading, as a
    # friendly label. Tier-0 (same sensitivity class as source_label — an app name,
    # not a value). NULL for manual entry, CGM, and aggregated daily totals (which
    # Health Connect merges across apps, so they have no single origin). This is the
    # sub-provider half of the source display; source_id/source_label is the integration.
    source_app: Mapped[str | None] = mapped_column(String(120), default=None)
    # The document of this family the reading was read from, when it was saved from document
    # review. Profile sync never copies it: the other family doesn't have the document.
    document_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("documents.id", ondelete="SET NULL"), default=None, index=True
    )

    # The calendar day a phone's running total (steps, water, …) counts, in the phone's own zone;
    # or of a cloud connection's whole-day figure stored ahead of its ``day_stamp``, until the
    # worker moves it there; NULL for every other reading. It only says which stored reading a
    # later sync means, so the day keeps one row: readers place it by ``measured_at`` like any
    # other.
    total_day: Mapped[datetime.date | None] = mapped_column(Date, default=None)

    # Profile mirror: when set, this row is a *copy* of a reading the same person
    # logged in another unit they belong to (re-encrypted under THIS family's DEK).
    # NULL = a primary. Self-FK with CASCADE so deleting the primary drops its
    # mirrors. Only primaries are mirrored (loop guard). See services/profile_sync.py.
    origin_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("measurements.id", ondelete="CASCADE"), default=None, index=True
    )
    # This was a copy until then, when its original was deleted by someone who may not write to
    # this family, so it stays as the family's own reading (``leave_copies``). It is never mirrored
    # out: that would bring the deleted reading back. ``left_from`` is the original's family, which
    # may be erased since: ``listed_once`` still ranks the copy by it.
    left_at: Mapped[datetime.datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    left_from: Mapped[uuid.UUID | None] = mapped_column(default=None)

    @hybrid_property
    def copied(self) -> bool:
        """From another unit, whether its original is still there or not."""
        return self.origin_id is not None or self.left_at is not None

    @copied.inplace.expression
    @classmethod
    def _copied(cls) -> ColumnElement[bool]:
        return or_(cls.origin_id.is_not(None), cls.left_at.is_not(None))

    # The login that created this primary, or that re-sent this mirror's reading with keys (NULL
    # for workers, connectors, other mirrors and rows written before an earlier migration).
    # Tier-0 and server-stamped from the authenticated principal, never from the request body:
    # a keyless ``overwrite`` acknowledges only a reading this same login wrote
    # (``find_keyless_duplicate``), so a caller cannot probe for another writer's readings or
    # learn their ids. Never restored from a backup.
    written_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None, index=True
    )

    # --- Tier 1: encrypted readings -----------------------------------------
    value_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)  # JSON {value, value2}
    notes_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)

    __table_args__ = (
        # The series read path: WHERE member_id AND metric_type ORDER BY measured_at —
        # one composite serves filter + ordering, and its first column every read (and the
        # delete cascade) by person alone.
        Index("ix_measurements_member_metric_time", "member_id", "metric_type", "measured_at"),
        Index(
            "ix_measurements_member_metric_total_day",
            "member_id",
            "metric_type",
            "total_day",
            postgresql_where=text("total_day IS NOT NULL"),
            sqlite_where=text("total_day IS NOT NULL"),
        ),
    )

    def aad_context(self, column: str) -> bytes:
        return field_aad("measurement", self.id, column)


class MeasurementDailyRollup(UUIDPrimaryKey, Timestamps, Base):
    """A per-day aggregate of one person's metric series — the durable answer to
    "a CGM over decades makes an all-time chart decrypt millions of raw rows."

    One row per ``(member, metric_type, custom_metric, day)``. The Tier-0 identity
    (who / which series / which day) is plaintext so the aggregate can be windowed
    and ordered without a key; the **aggregate itself is Tier-1** — encrypted under
    the family DEK in ``payload_ciphertext`` as JSON
    ``{count, sum, min, max, first, last, sum2 (Σx²), value2:{…}}`` — enough to draw
    one chart point per day and compute mean/min/max/SD without touching raw rows.
    ``value2`` mirrors the same aggregate for the second value (BP diastolic).

    Derived/cache: rebuilt incrementally on every write (re-aggregating an affected
    day from its raw rows inside the write's own crypto boundary), and fully
    rebuildable via ``backfill_rollups``. AAD binds to ``measurement_rollup:<id>``
    so a blob can't be moved between rows.
    """

    __tablename__ = "measurement_daily_rollups"
    __table_args__ = (
        UniqueConstraint(
            "member_id",
            "metric_type",
            "custom_metric",
            "day",
            "grain",
            "hour",
            name="uq_measurement_rollup_member_metric_bucket",
        ),
    )

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )

    # --- Tier 0: which series + which day (plaintext, indexable) -------------
    metric_type: Mapped[MetricType] = mapped_column(
        Enum(MetricType, native_enum=False, length=40), index=True
    )
    custom_metric: Mapped[str | None] = mapped_column(String(60), default=None)
    day: Mapped[datetime.date] = mapped_column(Date, index=True)
    # Bucket resolution. "day" = the whole UTC day (``hour`` = DAY_BUCKET_HOUR); "hour"
    # = one UTC hour of that day (``hour`` 0-23). Both grains are maintained together by
    # ``_refresh_rollups`` so a chart can pick the resolution its window needs without
    # ever sampling: a 90-day view reads ~2160 hourly buckets, each carrying the EXACT
    # min/max of its hour, where a raw read would decrypt ~26k readings and a daily read
    # would hide the intra-day shape. Aggregates compose exactly (count/sum/m2/min/max
    # are additive), so hour buckets roll up into day/week/month with no error — which
    # is why the finest grain is the one worth storing.
    grain: Mapped[str] = mapped_column(String(8), default=GRAIN_DAY, index=True)
    # NOT NULL with a sentinel rather than nullable: SQL treats NULLs as distinct, so a
    # nullable column inside the uniqueness key would stop deduplicating day rows.
    hour: Mapped[int] = mapped_column(Integer, default=DAY_BUCKET_HOUR)

    # --- Tier 1: the encrypted aggregate ------------------------------------
    payload_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)

    def aad_context(self, column: str) -> bytes:
        return field_aad("measurement_rollup", self.id, column)


class MeasurementRollupState(UUIDPrimaryKey, Timestamps, Base):
    """Per-family bookkeeping for the rollup cache — Tier-0, holds no values.

    A chart served from aggregates must never render an INCOMPLETE cache: a family
    restored from backup, imported from an archive, or predating a payload-version bump
    has raw readings whose rollups don't exist yet, and "no rollup row" is otherwise
    indistinguishable from "no data" — a silently empty chart. This row is what lets
    ``GET /measurements/daily`` answer ``coverage.complete`` honestly and the clients
    fall back to raw instead of drawing a lie.

    ``version`` is the payload schema the cache was built at (``ROLLUP_PAYLOAD_VERSION``), or
    that version negated while the cache is stale but right up to ``built_through``;
    ``built_through`` is the newest day known to be aggregated; ``rebuilding`` is set for
    the duration of a backfill. No row at all ⇒ incomplete, which is the correct default
    for every family that predates this table.
    """

    __tablename__ = "measurement_rollup_state"
    __table_args__ = (UniqueConstraint("family_id", name="uq_measurement_rollup_state_family"),)

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    version: Mapped[int] = mapped_column(Integer, default=0)
    built_through: Mapped[datetime.date | None] = mapped_column(Date, default=None)
    built_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    rebuilding: Mapped[bool] = mapped_column(Boolean, default=False)


class MeasurementChunk(UUIDPrimaryKey, Timestamps, Base):
    """One immutable UTC day of one device series' readings, packed and encrypted —
    the storage form high-rate wearable data (CGM, minute HR) compacts into once it
    ages past the watermark.

    Tier-0 = identity + window + count: a strict subset of what per-row Tier-0
    already exposes (per-reading timestamps actually move INTO the ciphertext).
    NEVER add min/max/avg/sum here — values are PHI even in aggregate (the GPS-bbox
    lesson). Tier-1 ``payload_ciphertext`` is the zstd-compressed columnar sample
    document (app/services/measurement_codec.py), AAD-bound to
    ``measurement_chunk:<id>``; ``deferred`` so Tier-0 scans never detoast it.

    Chunk rows are IMMUTABLE: any rewrite (coalesce, per-reading edit/delete) mints
    a new row id — so stale synthetic reading-ids fail safe as 404s and the AAD/HKDF
    subkey is fresh by construction. Sibling chunks for one key+day are a legal
    transient state (late rows compacted before coalesce); no unique constraint.
    Chunks are PRIMARY data (the raw rows are deleted after packing) — they ride the
    encrypted backup, the DEK-rotation registry, and explode into the portable
    archive; never treat them as a derived cache like the rollup above.
    """

    __tablename__ = "measurement_chunks"

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE")
    )

    # --- Tier 0: which series, which day, how many (plaintext, indexable) ----
    metric_type: Mapped[MetricType] = mapped_column(Enum(MetricType, native_enum=False, length=40))
    custom_metric: Mapped[str | None] = mapped_column(String(60), default=None)
    unit: Mapped[str | None] = mapped_column(String(20), default=None)
    # Uniform spelling only; mixed provenance lives per sample in the encrypted payload.
    original_unit: Mapped[str | None] = mapped_column(String(256), default=None)
    source: Mapped[ObservationSource] = mapped_column(
        Enum(ObservationSource, native_enum=False, length=20)
    )
    # Per-row provenance FK, part of the chunk key so exploded readings keep their
    # source_label. SET NULL mirrors Measurement.source_id semantics.
    source_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("health_data_sources.id", ondelete="SET NULL"), default=None
    )
    # Originating app (sub-provider) — part of the chunk key too, so packing a day that
    # mixes origin apps splits into one chunk per origin and exploded readings keep their
    # source_app. Mirrors Measurement.source_app.
    source_app: Mapped[str | None] = mapped_column(String(120), default=None)
    day: Mapped[datetime.date] = mapped_column(Date)  # UTC day (services._rollup_day)
    start_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True))  # first, incl.
    end_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True))  # last, incl.
    count: Mapped[int] = mapped_column(Integer)

    # --- Tier 1: the packed samples ------------------------------------------
    payload_ciphertext: Mapped[bytes] = deferred(mapped_column(LargeBinary))

    __table_args__ = (
        # The read path: WHERE member_id AND metric_type AND day-range. Deliberately
        # minimal (plus the family_id FK index) — chunk rows are ~500x rarer than the
        # measurement rows they replace.
        Index("ix_measurement_chunks_member_metric_day", "member_id", "metric_type", "day"),
    )

    def aad_context(self, column: str) -> bytes:
        return field_aad("measurement_chunk", self.id, column)


class HealthDataSource(UUIDPrimaryKey, Timestamps, Base):
    """A registered source of readings for one person — e.g. a phone's Google
    Health Connect (via the companion app), an Apple Health export, or a CSV
    import. Tier-0 metadata only; the readings themselves are ordinary encrypted
    ``Measurement`` rows stamped with the matching ``ObservationSource``. This is
    the manageable, attributable seam the mobile companion registers against and
    POSTs batches for."""

    __tablename__ = "health_data_sources"

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[SourceKind] = mapped_column(
        Enum(SourceKind, native_enum=False, length=20), default=SourceKind.other
    )
    label: Mapped[str] = mapped_column(String(120))
    # An id from the source itself (device id / account handle), if any.
    external_id: Mapped[str | None] = mapped_column(String(200), default=None)
    last_synced_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    reading_count: Mapped[int] = mapped_column(Integer, default=0)
