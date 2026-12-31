import type { Schemas } from "./schema";
import type { CalendarEvent } from "./types";
import { effectiveTimeZone, formatClock } from "./utils";
import { proposalZoneNote } from "./zoneNote";

type Clocked = Pick<CalendarEvent, "scheduled_time" | "timezone">;

/** "Tokyo time" when the event's clock time is in a zone other than the account's; the time
 *  itself is never converted. TWIN: Android ui/CalendarScreen.kt ↔ iOS Screens/CalendarScreen.swift. */
export function eventZoneNote(event: Clocked): string | null {
  return event.scheduled_time ? proposalZoneNote(event.timezone ?? null, effectiveTimeZone()) : null;
}

/** An event's clock time with its zone note, null when it has none.
 *  TWIN: Android ui/CalendarScreen.kt ↔ iOS Screens/CalendarScreen.swift. */
export function eventTimeLabel(event: Clocked): string | null {
  if (!event.scheduled_time) return null;
  return [formatClock(event.scheduled_time), eventZoneNote(event)].filter(Boolean).join(" · ");
}

/** The zone to send with an event: the one it has, else the account's for a time just entered.
 *  A stored time without a zone stays without one, unless the person adopts the account's: the
 *  editor's own zone would be a guess.
 *  TWIN: Android ui/CalendarScreen.kt ↔ iOS Screens/CalendarScreen.swift. */
export function eventTimezone(time: string | null | undefined, existing?: Clocked | null, adopt = false): string | null {
  return existing?.timezone ?? (time && (adopt || time !== existing?.scheduled_time) ? effectiveTimeZone() : null);
}

// TWIN: Android ui/CalendarScreen.kt ↔ iOS Screens/CalendarScreen.swift.
export function rescheduledEventCreate(event: CalendarEvent, date: string): Schemas["EventCreate"] {
  // Leave recurrence on the original: copying it would start a second series.
  return {
    member_id: event.member_id,
    event_type: event.event_type,
    is_reminder: event.is_reminder || undefined,
    remind: event.remind === false ? false : undefined,
    title: event.title,
    notes: event.notes ?? undefined,
    location: event.location ?? undefined,
    scheduled_for: date,
    scheduled_time: event.scheduled_time ?? undefined,
    timezone: event.timezone ?? undefined,
    reminder_days_before: event.reminder_days_before,
    record_id: event.record_id ?? undefined,
    metric_type: event.metric_type ?? undefined,
    custom_metric: event.custom_metric ?? undefined,
    questionnaire_key: event.questionnaire_key ?? undefined,
    screening_key: event.screening_key ?? undefined,
  };
}

// TWIN: Android ui/CalendarScreen.kt ↔ iOS Screens/CalendarScreen.swift.
export function canRescheduleEvent(event: CalendarEvent): boolean {
  // EventCreate cannot preserve source links or retained private-document policy.
  return event.event_type !== "supplement" && event.supplement_id == null
    && event.document_id == null && event.treatment_cycle_id == null
    && event.exclude_from_processing !== true;
}
