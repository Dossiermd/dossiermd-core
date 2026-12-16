"""Exercise / workout tracking — a searchable exercise catalog, a per-person workout
diary (session → exercise → set), and weekly goals.

Mirrors the nutrition feature's tiering. The **catalog** is Tier-0 reference data
(seeded common exercises + a family's own custom ones), searchable like the food
catalog. The **diary** is health data: a ``WorkoutSession`` keeps the *when/which*
(member, date, ordering, set type, the catalog exercise + measurement type) as Tier-0
so a day/week can be assembled and analytics filtered without a key, while the actual
**performance numbers** (weight, reps, distance, duration, RPE, session title/notes)
are **Tier-1**, encrypted under the family DEK and decrypted only through the audited
boundary. Volume / estimated-1RM / personal-records / calories are computed *client-side*
over the decrypted data (never stored as authoritative columns) — exactly like nutrition
totals a day client-side, so the three clients can't drift.

A single ``measurement_type`` discriminator on the catalog item unifies strength and
cardio: it decides which set fields are meaningful (weight+reps vs distance+duration)
and how volume / e1RM / pace are computed.
"""

from __future__ import annotations

import datetime
import uuid

from sqlalchemy import (
    JSON,
    Boolean,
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
from sqlalchemy.orm import Mapped, deferred, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey
from app.security.field_aad import field_aad

# How a logged set is measured — THE discriminator. Stored as a plain string
# (never an Enum) so new types never need a migration, like MetricType.
#   weight_reps         strength: weight + reps (volume = w*r; supports e1RM)
#   bodyweight_reps     reps only (e.g. push-up, plank uses duration instead)
#   weighted_bodyweight added weight + reps (e.g. weighted pull-up)
#   assisted_bodyweight assistance weight + reps (e.g. assisted dip)
#   duration            time only (e.g. plank, HIIT, yoga; PR = longest time)
#   distance_duration   cardio: distance + time (derive pace)
#   reps_only           reps with no weight
MEASUREMENT_TYPES = (
    "weight_reps",
    "bodyweight_reps",
    "weighted_bodyweight",
    "assisted_bodyweight",
    "duration",
    "distance_duration",
    "reps_only",
)

# Coarse session activity type (analytics breakdown + future Health Connect/HealthKit
# import mapping). Stored as a plain string.
ACTIVITY_TYPES = (
    "strength_training",
    "running",
    "walking",
    "cycling",
    "swimming",
    "rowing",
    "hiit",
    "cardio",
    "yoga",
    "pilates",
    "stretching",
    "sport",
    "other",
)

# A logged set's role. warmup + incomplete sets are excluded from volume/PR/e1RM by
# default (a per-unit toggle can include warm-ups). Stored as a plain string.
SET_TYPES = ("warmup", "working", "drop", "failure", "amrap")


class ExerciseCatalogItem(UUIDPrimaryKey, Timestamps, Base):
    """An exercise in the searchable library. ``family_id IS NULL`` = a seeded global
    exercise; set = a family's own custom exercise. Tier-0 reference data."""

    __tablename__ = "exercise_catalog_items"
    # Bounded short-query suggestions walk curated rows in (name, id) order.
    __table_args__ = (
        Index(
            "ix_exercise_catalog_items_seed_suggest",
            "name",
            "id",
            sqlite_where=text("source = 'seed'"),
            postgresql_where=text("source = 'seed'"),
        ),
    )

    family_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), default=None, index=True
    )
    name: Mapped[str] = mapped_column(String(160), index=True)
    # The set-measurement discriminator (see MEASUREMENT_TYPES).
    measurement_type: Mapped[str] = mapped_column(String(32), default="weight_reps")
    # Coarse grouping: strength | cardio | flexibility | balance | sport | powerlifting | ...
    category: Mapped[str] = mapped_column(String(40), default="strength", index=True)
    # Muscle vocab (free-exercise-db's 17-muscle set) — for muscle-volume analytics.
    primary_muscles: Mapped[list] = mapped_column(JSON, default=list)
    secondary_muscles: Mapped[list] = mapped_column(JSON, default=list)
    equipment: Mapped[str | None] = mapped_column(String(32), default=None)
    mechanic: Mapped[str | None] = mapped_column(String(20), default=None)  # compound | isolation
    force: Mapped[str | None] = mapped_column(String(20), default=None)  # push | pull | static
    # Default MET for MET-based calorie estimation (mainly cardio/conditioning).
    met: Mapped[float] = mapped_column(Float, default=3.5)
    default_unit: Mapped[str | None] = mapped_column(String(12), default=None)  # km/mi/m
    is_distance_based: Mapped[bool] = mapped_column(Boolean, default=False)
    instructions: Mapped[list] = mapped_column(JSON, default=list)
    # "seed" | "custom" | "free_exercise_db" — where this row came from.
    source: Mapped[str] = mapped_column(String(20), default="custom", server_default="custom")
    external_id: Mapped[str | None] = mapped_column(String(64), default=None)
    verified: Mapped[bool] = mapped_column(Boolean, default=False)


class WorkoutSession(UUIDPrimaryKey, Timestamps, Base):
    """One logged workout on a day for a person. Tier-0 scaffolding + a Tier-1 payload
    (title + notes). Its exercises/sets are child rows."""

    __tablename__ = "workout_sessions"
    __table_args__ = (
        # Quota meters logical bytes; a size can never be credit.
        CheckConstraint("route_size_bytes >= 0", name="ck_workout_sessions_route_size_nonnegative"),
        Index("ix_workout_sessions_history", "family_id", "performed_on", "id"),
        Index(
            "uq_workout_sessions_member_source_external",
            "member_id",
            "source",
            "external_id",
            unique=True,
            sqlite_where=text("external_id IS NOT NULL"),
            postgresql_where=text("external_id IS NOT NULL"),
        ),
    )

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )
    performed_on: Mapped[datetime.date] = mapped_column(Date, index=True)
    started_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    ended_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    status: Mapped[str] = mapped_column(String(20), default="completed")  # in_progress | completed
    activity_type: Mapped[str] = mapped_column(String(32), default="strength_training")
    # Where it came from: manual | device | health_app (matches ObservationSource).
    source: Mapped[str] = mapped_column(String(20), default="manual")
    source_app: Mapped[str | None] = mapped_column(String(120), default=None)
    external_id: Mapped[str | None] = mapped_column(String(120), default=None)
    position: Mapped[int] = mapped_column(Integer, default=0)  # order multiple sessions in a day
    # Self-FK for future profile mirroring across co-owned units (column now, wiring later).
    origin_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("workout_sessions.id", ondelete="SET NULL"), default=None, index=True
    )
    # JSON {title, notes} — Tier-1.
    payload_ciphertext: Mapped[bytes] = mapped_column(LargeBinary, default=b"")

    # --- GPS route (cardio: running/cycling/walking) ---
    # Tier-0 SUMMARY of a recorded route — safe to store in the clear (non-identifying
    # aggregates) so the session list/filters/charts work without a key. NEVER store lat/lng,
    # bounding box, or start/end points here — a bounding box alone re-identifies home/gym
    # (the Strava-heatmap lesson); the extent is derived client-side from the decrypted track.
    has_route: Mapped[bool] = mapped_column(Boolean, default=False)
    total_distance_m: Mapped[float | None] = mapped_column(Float, default=None)
    elevation_gain_m: Mapped[float | None] = mapped_column(Float, default=None)
    elevation_loss_m: Mapped[float | None] = mapped_column(Float, default=None)
    moving_seconds: Mapped[int | None] = mapped_column(Integer, default=None)
    break_count: Mapped[int | None] = mapped_column(Integer, default=None)
    # Tier-1 encrypted track: JSON {points:[{lat,lng,ele?,t?,hr?,cad?}], laps?:[...]} — the
    # actual coordinates. AAD-bound to `workout_route:<id>` (distinct from the session payload
    # AAD so the two blobs can't be swapped). `deferred` so it never loads on the session list.
    route_ciphertext: Mapped[bytes | None] = deferred(mapped_column(LargeBinary, default=None))
    # Pluggable blob storage (app/services/blobstore.py): on the "fs" backend the encrypted
    # track lives in a file (route_storage_ref) and route_ciphertext stays NULL; "db" (default)
    # keeps it in the column above. route_size_bytes is the plaintext track byte count, stored so
    # the route counts toward the storage quota regardless of backend. All Tier-0.
    route_storage_backend: Mapped[str] = mapped_column(
        String(20), default="db", server_default="db"
    )
    route_storage_ref: Mapped[str | None] = mapped_column(String(200), default=None)
    route_size_bytes: Mapped[int] = mapped_column(Integer, default=0, server_default="0")

    def aad_context(self, column: str) -> bytes:
        return field_aad("workout_session", self.id, column)

    def route_aad_context(self, column: str) -> bytes:
        return field_aad("workout_route", self.id, column)


class WorkoutExercise(UUIDPrimaryKey, Timestamps, Base):
    """An exercise instance within a session (groups its sets, holds ordering /
    superset / rest-target). Tier-0 scaffolding + a Tier-1 payload (name + note)."""

    __tablename__ = "workout_exercises"

    session_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workout_sessions.id", ondelete="CASCADE"), index=True
    )
    # The library exercise (nullable for ad-hoc); SET NULL so deleting a custom exercise
    # never destroys logged history (the name lives in the encrypted payload).
    catalog_item_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("exercise_catalog_items.id", ondelete="SET NULL"), default=None
    )
    measurement_type: Mapped[str] = mapped_column(String(32), default="weight_reps")
    position: Mapped[int] = mapped_column(Integer, default=0)
    superset_group: Mapped[int | None] = mapped_column(Integer, default=None)
    rest_seconds: Mapped[int | None] = mapped_column(Integer, default=None)
    # JSON {name, note} — Tier-1 (the exercise name reveals health info).
    payload_ciphertext: Mapped[bytes] = mapped_column(LargeBinary, default=b"")

    def aad_context(self, column: str) -> bytes:
        return field_aad("workout_exercise", self.id, column)


class WorkoutSet(UUIDPrimaryKey, Timestamps, Base):
    """One logged set — the atom. Tier-0 scaffolding + a Tier-1 payload with the actual
    performance numbers (only the fields relevant to the measurement_type populated)."""

    __tablename__ = "workout_sets"

    exercise_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workout_exercises.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int] = mapped_column(Integer, default=0)
    set_type: Mapped[str] = mapped_column(String(20), default="working")
    completed: Mapped[bool] = mapped_column(Boolean, default=True)
    # JSON {weight, reps, distance_m, duration_seconds, rpe, rir, note} — Tier-1.
    payload_ciphertext: Mapped[bytes] = mapped_column(LargeBinary, default=b"")

    def aad_context(self, column: str) -> bytes:
        return field_aad("workout_set", self.id, column)


class WorkoutRoutine(UUIDPrimaryKey, Timestamps, Base):
    """A reusable workout template — "build it once, start it again". Tier-0 like a custom
    catalog item / MealPreset (it's a *plan*, not a logged record): the planned exercises +
    target sets ride a JSON blob. Starting one creates a normal encrypted ``WorkoutSession``
    pre-stubbed from these targets. Family-scoped; ``member_id`` notes the creator."""

    __tablename__ = "workout_routines"

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("family_members.id", ondelete="SET NULL"), default=None, index=True
    )
    name: Mapped[str] = mapped_column(String(160))
    activity_type: Mapped[str] = mapped_column(String(32), default="strength_training")
    notes: Mapped[str | None] = mapped_column(String(1000), default=None)
    # Ordered planned exercises: each {catalog_item_id, name, measurement_type,
    # superset_group, rest_seconds, sets:[{set_type, weight, reps, distance_m, duration_seconds}]}
    # — the set numbers here are *targets*. Tier-0 template data.
    exercises: Mapped[list] = mapped_column(JSON, default=list)
    # Opt-in: when true, accepted-connection units can see + copy this routine. Default off.
    shared: Mapped[bool] = mapped_column(default=False)


class WorkoutPlan(UUIDPrimaryKey, Timestamps, Base):
    """A multi-day training program (e.g. Push/Pull/Legs, Upper/Lower) — a named set of
    *days*, each pointing at a reusable ``WorkoutRoutine``. Tier-0 template like a routine:
    the days ride a JSON blob. Starting a day pre-fills a session from its routine.
    Family-scoped; ``member_id`` notes the creator."""

    __tablename__ = "workout_plans"

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("family_members.id", ondelete="SET NULL"), default=None, index=True
    )
    name: Mapped[str] = mapped_column(String(160))
    notes: Mapped[str | None] = mapped_column(String(1000), default=None)
    # Ordered days: each {label: str, routine_id: str|null}. routine_id refers to a
    # WorkoutRoutine in the same family (a rest/optional day may have none). Tier-0.
    days: Mapped[list] = mapped_column(JSON, default=list)


class WorkoutGoal(UUIDPrimaryKey, Timestamps, Base):
    """A person's WEEKLY training targets (WHO: 150 active minutes). Tier-0
    (low-sensitivity targets). One per member, lazily created."""

    __tablename__ = "workout_goals"

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), unique=True, index=True
    )
    weekly_sessions_target: Mapped[int] = mapped_column(Integer, default=3)
    # WHO 150 min/week; vigorous minutes count double (moderate + 2*vigorous).
    weekly_active_minutes_target: Mapped[int] = mapped_column(Integer, default=150)
    weekly_sets_target: Mapped[int | None] = mapped_column(Integer, default=None)
    weekly_distance_m_target: Mapped[int | None] = mapped_column(Integer, default=None)
    max_hr_override: Mapped[int | None] = mapped_column(Integer, default=None)
    resting_hr: Mapped[int | None] = mapped_column(Integer, default=None)
