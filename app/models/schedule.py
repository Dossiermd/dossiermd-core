"""Treatment & test calendar: scheduled events and reminder notifications.

A :class:`CalendarEvent` is a scheduled appointment / test / vaccination, etc.
Following the tiering model, the *when* and *what kind* are Tier-0 (plaintext, so
the server can sort, filter, and compute reminders without unwrapping a key)
while the title/notes/location are Tier-1 (AES-GCM under the family DEK).

Recurrence is a simple interval (every N weeks/months/years) — enough for annual
diabetic eye screening, periodic reviews, or vaccine boosters years apart. When
an occurrence is completed, the next one is generated from the interval.

A :class:`Notification` is a generated reminder pointing at an event; it stores
no sensitive text (the client composes the message from the decrypted event), so
the reminder list itself leaks nothing.
"""

from __future__ import annotations

import datetime
import enum
import uuid

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey
from app.models.measurement import MetricType
from app.security.field_aad import field_aad


class EventType(str, enum.Enum):
    appointment = "appointment"
    test = "test"
    screening = "screening"
    vaccination = "vaccination"
    treatment = "treatment"
    review = "review"
    medication = "medication"
    measurement = "measurement"
    supplement = "supplement"  # a "take your supplement" reminder (supplement_id set)
    sleep = "sleep"  # a "log your sleep" reminder (recurring; opens the sleep page)
    cycle = "cycle"  # a "log your cycle" reminder (recurring; opens the cycle page)
    fitness_class = "class"  # a booked fitness class (studio/instructor); attend → a workout
    assessment = "assessment"  # a "re-take this questionnaire" reminder (questionnaire_key set)
    checkin = "checkin"  # a "log your daily check-in" reminder (recurring; record_id → pack)
    journal = "journal"  # a "write your journal" reminder (recurring; opens the journal page)
    other = "other"


class EventStatus(str, enum.Enum):
    scheduled = "scheduled"
    completed = "completed"  # attended / done
    cancelled = "cancelled"  # called off ahead of time
    missed = "missed"  # the date passed without attending (no-show)


class RecurrenceUnit(str, enum.Enum):
    day = "day"
    week = "week"
    month = "month"
    year = "year"


class CalendarEvent(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "calendar_events"

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )
    # Optional link to a condition (e.g. an eye screening for diabetes).
    record_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("medical_records.id", ondelete="SET NULL"), default=None
    )
    # For event_type=supplement: which regimen item this reminder is for. Marking
    # the reminder done logs a SupplementIntake; deleting the supplement clears it.
    supplement_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("supplements.id", ondelete="CASCADE"), default=None, index=True
    )
    # For event_type=treatment: the infusion-day series this reminder IS. One series per
    # cycle (unique below), so re-arming can never fork a second one, and CASCADE means
    # deleting the treatment takes its reminders with it — a patient who stops treatment
    # must stop being told to turn up. Owned by the treatment endpoints, never set from a
    # client-supplied body (see app/api/treatment.py). Resolved occurrences keep this link.
    treatment_cycle_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("treatment_cycles.id", ondelete="CASCADE"), default=None
    )

    # --- Tier 0: scheduling metadata (plaintext, indexable) -----------------
    # Retains private-source policy when document or record deletion clears the source link.
    exclude_from_processing: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
    event_type: Mapped[EventType] = mapped_column(Enum(EventType), index=True)
    # For event_type=other: a reminder the person wrote themselves, not an appointment. The
    # self-logging types are reminders by type (``schedule.is_reminder_event`` reads both).
    is_reminder: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    # For event_type=measurement: which metric this reminder is to record.
    metric_type: Mapped[MetricType | None] = mapped_column(
        Enum(MetricType, native_enum=False, length=40), default=None
    )
    # With metric_type=other: WHICH custom series ("hydration", "INR", …) — so
    # logging one custom metric never satisfies a different custom metric's
    # reminder. NULL on an 'other' reminder = any custom reading counts (legacy).
    custom_metric: Mapped[str | None] = mapped_column(String(60), default=None)
    # For event_type=assessment: which questionnaire this reminder is to re-take (catalog
    # key, e.g. "phq9"). A string so new instruments never need a migration.
    questionnaire_key: Mapped[str | None] = mapped_column(String(40), default=None)
    schedule_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    scheduled_for: Mapped[datetime.date] = mapped_column(Date, index=True)
    scheduled_time: Mapped[str | None] = mapped_column(String(5), default=None)  # "HH:MM"
    # IANA zone `scheduled_time` is in: a schedule's own zone, a forwarded invitation's, or the
    # account zone of whoever typed the time. Null = day-granular delivery. Tier-0.
    timezone: Mapped[str | None] = mapped_column(String(64), default=None)
    status: Mapped[EventStatus] = mapped_column(
        Enum(EventStatus), default=EventStatus.scheduled, index=True
    )
    completed_on: Mapped[datetime.date | None] = mapped_column(Date, default=None)

    # Recurrence: every <interval> <unit>; null = one-off.
    recurrence_interval: Mapped[int | None] = mapped_column(Integer, default=None)
    recurrence_unit: Mapped[RecurrenceUnit | None] = mapped_column(
        Enum(RecurrenceUnit), default=None
    )
    # For weekly recurrence: specific weekdays (CSV of Mon=0..Sun=6, e.g. "0,2,4").
    # Empty/null = the same weekday as scheduled_for. Ignored for non-week units.
    recurrence_weekdays: Mapped[str | None] = mapped_column(String(20), default=None)
    # End conditions (either, both, or neither). count = occurrences remaining
    # *including this one*; decremented as the series rolls forward.
    recurrence_until: Mapped[datetime.date | None] = mapped_column(Date, default=None)
    recurrence_count: Mapped[int | None] = mapped_column(Integer, default=None)

    reminder_days_before: Mapped[int] = mapped_column(Integer, default=7)
    # True once a reminder Notification has been generated for THIS occurrence.
    reminder_generated: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    # Email in: the filed forwarded email this appointment came from ("From this email"), and
    # a SHA-256 of the .ics UID so a later update/cancel invite finds the event. Both Tier-0;
    # the UID itself is never stored.
    document_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("documents.id", ondelete="SET NULL"), default=None, index=True
    )
    external_uid_hash: Mapped[str | None] = mapped_column(String(64), default=None, index=True)

    # --- Tier 1: encrypted content (AES-256-GCM) ----------------------------
    title_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)
    notes_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    location_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)

    __table_args__ = (
        # The calendar/agenda window read: WHERE family_id AND scheduled_for in range —
        # one composite serves the filter + range instead of intersecting two
        # single-column indexes.
        Index("ix_calendar_events_family_scheduled", "family_id", "scheduled_for"),
        # One live infusion series per treatment cycle, enforced in the DB so a double tap
        # or a second device can never fork a duplicate series. Partial, so
        # every non-treatment event stays outside the constraint.
        Index(
            "uq_calendar_events_treatment_cycle",
            "treatment_cycle_id",
            unique=True,
            sqlite_where=text("treatment_cycle_id IS NOT NULL AND status = 'scheduled'"),
            postgresql_where=text("treatment_cycle_id IS NOT NULL AND status = 'scheduled'"),
        ),
    )

    def aad_context(self, column: str) -> bytes:
        return field_aad("event", self.id, column)


class Notification(UUIDPrimaryKey, Timestamps, Base):
    """A generated notification — the client composes the message from ``kind``
    (+ the decrypted event, for reminders); no sensitive text is stored.

    Kinds: ``reminder`` (upcoming calendar event; ``event_id`` set),
    ``family_history`` (a first-degree relative logged a hereditary condition — a
    gentle "consider discussing with your doctor" nudge; ``source_record_id``
    references the triggering record, an opaque id used for de-duplication, no
    content), and ``security`` (a new-device sign-in on YOUR login — user-scoped via
    ``user_id``; ``source_record_id`` is the device row, app/services/security_alerts.py).
    """

    __tablename__ = "notifications"

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(20), default="reminder", index=True)
    event_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("calendar_events.id", ondelete="CASCADE"), index=True, default=None
    )
    source_record_id: Mapped[uuid.UUID | None] = mapped_column(default=None, index=True)
    # When set, the row is USER-scoped (e.g. kind=support — "an operator replied to YOUR
    # ticket"): the bell shows it only to this login, never to co-members of the family
    # (the bell is otherwise family-shared state).
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), default=None, index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE")
    )
    due_on: Mapped[datetime.date] = mapped_column(Date)
    read_at: Mapped[datetime.datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    # When set and in the future, the notification is hidden from the bell until then
    # (a snoozed reminder re-surfaces at this time). Tier-0.
    snoozed_until: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    # Instant a timed self-log reminder becomes visible; null = visible from its day. Tier-0.
    due_at: Mapped[datetime.datetime | None] = mapped_column(DateTime(timezone=True), default=None)

    __table_args__ = (
        # The bell read path: WHERE family_id (+ read/snooze filters) ORDER BY due_on —
        # the composite provides the ordering within a family in one index scan.
        Index("ix_notifications_family_due", "family_id", "due_on"),
        # The "next due" read (earliest due_at > now) and the due-since-last-tick scan.
        Index("ix_notifications_due_at", "due_at"),
        # One unread "a link you shared was opened" per link per creator, whatever the race
        # between two opens (the baseline migration builds it and repeats the predicate).
        Index(
            "uq_notifications_share_used_unread",
            "user_id",
            "source_record_id",
            unique=True,
            postgresql_where=text("kind = 'share_used' AND read_at IS NULL"),
            sqlite_where=text("kind = 'share_used' AND read_at IS NULL"),
        ),
    )


class ReminderWorkCursor(Base):
    """Installation-local scan progress for the reminder tick: one row per family and
    phase (``roll`` | ``generate``). ``last_event_id`` is the highest event id the previous
    batch inspected (no event FK: an event deleted behind the cursor must not block it);
    NULL starts the next pass from the beginning, so every pass wraps and nothing behind the
    cursor is ever dropped. No PHI and no ciphertext: excluded from backup and archive, and a
    restore starts from NULL."""

    __tablename__ = "reminder_work_cursors"
    __table_args__ = (
        CheckConstraint("phase IN ('roll', 'generate')", name="ck_reminder_work_cursors_phase"),
    )

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), primary_key=True
    )
    phase: Mapped[str] = mapped_column(String(10), primary_key=True)
    last_event_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, default=None)
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
