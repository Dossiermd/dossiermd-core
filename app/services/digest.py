"""Weekly digest counts — the outbound half of the in-app `/digest` page.

`/digest` could only ever be seen by someone who had already decided to open the app, so it
could not bring anyone back. This supplies the nudge.

**Everything here is Tier-0 on purpose.** The rich interpretation lives client-side in
`web/src/lib/signals.ts`, which reads DECRYPTED measurements — the server cannot run it
without opening the crypto boundary for every family, every week, to build an email. So the
digest counts only what is legible without a key: overdue reminders, appointments landing
soon, and unread notifications. Those are exactly the "you have something waiting" signals,
and none of them reveals a diagnosis, a reading or a medication.

The email itself carries **counts and a link, nothing else** — same rule as the caregiver
digest and the support-reply pointer.
"""

from __future__ import annotations

import dataclasses
import datetime
import uuid

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.models.schedule import CalendarEvent, EventStatus, EventType, Notification
from app.services.private_egress import source_predicate
from app.services.schedule import lapsing_reminder_sql

#: How far ahead "coming up" looks. A week matches the cadence, so a fortnightly appointment
#: is mentioned once rather than in every digest until it happens.
UPCOMING_DAYS = 7

# Scheduled care visits; medication/logging nudges and fitness classes do not establish that the
# person has an appointment. See ``appointment_sql`` for a custom one.
APPOINTMENT_TYPES = (
    EventType.appointment,
    EventType.test,
    EventType.screening,
    EventType.vaccination,
    EventType.treatment,
    EventType.review,
)


@dataclasses.dataclass(frozen=True)
class DigestCounts:
    overdue: int
    upcoming: int
    unread: int

    @property
    def total(self) -> int:
        return self.overdue + self.upcoming + self.unread

    def summary_lines(self) -> list[str]:
        """Plain-language count lines for the email body. No PHI — counts only."""
        out: list[str] = []
        if self.overdue:
            noun = "reminder is" if self.overdue == 1 else "reminders are"
            out.append(f"{self.overdue} {noun} overdue")
        if self.upcoming:
            noun = "appointment" if self.upcoming == 1 else "appointments"
            out.append(f"{self.upcoming} {noun} coming up in the next {UPCOMING_DAYS} days")
        if self.unread:
            noun = "notification" if self.unread == 1 else "notifications"
            out.append(f"{self.unread} unread {noun}")
        return out


def overdue_events(today: datetime.date) -> ColumnElement[bool]:
    return and_(
        CalendarEvent.status == EventStatus.scheduled,
        CalendarEvent.scheduled_for < today,
        CalendarEvent.schedule_active.is_(True),
        # Living reminders use per-day missed semantics, not an overdue backlog.
        ~lapsing_reminder_sql(),
    )


def appointment_sql() -> ColumnElement[bool]:
    """A care visit: one of the types above, or an "other" event the person did not make as a
    reminder. TWIN: web/src/lib/signals.ts ``isAppointment``."""
    return or_(
        CalendarEvent.event_type.in_(APPOINTMENT_TYPES),
        and_(
            CalendarEvent.event_type == EventType.other,
            CalendarEvent.is_reminder.is_(False),
        ),
    )


def overdue_appointments(today: datetime.date) -> ColumnElement[bool]:
    """The one definition of an overdue appointment: the caregiver overview, its weekly email
    and the web Home signals all use it."""
    return and_(
        CalendarEvent.status == EventStatus.scheduled,
        CalendarEvent.scheduled_for < today,
        appointment_sql(),
    )


def upcoming_events(today: datetime.date) -> ColumnElement[bool]:
    return and_(
        CalendarEvent.status == EventStatus.scheduled,
        CalendarEvent.scheduled_for >= today,
        CalendarEvent.scheduled_for <= today + datetime.timedelta(days=UPCOMING_DAYS),
        appointment_sql(),
    )


async def digest_counts(
    session: AsyncSession, family_id: uuid.UUID, today: datetime.date
) -> DigestCounts:
    """Tier-0 counts for one family. Never opens the crypto boundary.

    The window is the module constant, not a parameter: `summary_lines` writes it into the
    email copy ("in the next 7 days"), so a per-call override would silently make the text
    lie about the number it just reported.
    """
    overdue = (
        await session.execute(
            select(func.count())
            .select_from(CalendarEvent)
            .where(
                CalendarEvent.family_id == family_id,
                source_predicate("calendar_events", family_id=family_id),
                overdue_events(today),
            )
        )
    ).scalar_one()

    upcoming = (
        await session.execute(
            select(func.count())
            .select_from(CalendarEvent)
            .where(
                CalendarEvent.family_id == family_id,
                source_predicate("calendar_events", family_id=family_id),
                upcoming_events(today),
            )
        )
    ).scalar_one()

    unread = (
        await session.execute(
            select(func.count())
            .select_from(Notification)
            .where(
                Notification.family_id == family_id,
                Notification.read_at.is_(None),
                source_predicate("notifications", family_id=family_id),
            )
        )
    ).scalar_one()

    return DigestCounts(overdue=int(overdue), upcoming=int(upcoming), unread=int(unread))


def digest_email_text(counts: DigestCounts, family_name: str, link: str) -> str:
    """The email body. Counts and a link only — never a title, name, reading or diagnosis."""
    lines = counts.summary_lines()
    bullets = "\n".join(f"  · {line}" for line in lines)
    return (
        f"Here's what's waiting in {family_name}:\n\n"
        f"{bullets}\n\n"
        f"See what changed:\n{link}\n\n"
        "(You can turn these emails off in Settings.)"
    )
