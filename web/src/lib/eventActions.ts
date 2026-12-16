import type { Schemas } from "./schema";
import type { CalendarEvent } from "./types";

// TWIN: Android ui/CalendarScreen.kt ↔ iOS Screens/CalendarScreen.swift.
export function rescheduledEventCreate(event: CalendarEvent, date: string): Schemas["EventCreate"] {
  // Leave recurrence on the original: copying it would start a second series.
  return {
    member_id: event.member_id,
    event_type: event.event_type,
    title: event.title,
    notes: event.notes ?? undefined,
    location: event.location ?? undefined,
    scheduled_for: date,
    scheduled_time: event.scheduled_time ?? undefined,
    reminder_days_before: event.reminder_days_before,
    record_id: event.record_id ?? undefined,
    metric_type: event.metric_type ?? undefined,
    custom_metric: event.custom_metric ?? undefined,
    questionnaire_key: event.questionnaire_key ?? undefined,
  };
}

// TWIN: Android ui/CalendarScreen.kt ↔ iOS Screens/CalendarScreen.swift.
export function canRescheduleEvent(event: CalendarEvent): boolean {
  // EventCreate cannot preserve source links or retained private-document policy.
  return event.event_type !== "supplement" && event.supplement_id == null
    && event.document_id == null && event.treatment_cycle_id == null
    && event.exclude_from_processing !== true;
}
