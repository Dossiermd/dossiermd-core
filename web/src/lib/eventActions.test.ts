import { describe, expect, it } from "vitest";
import { canRescheduleEvent, rescheduledEventCreate } from "./eventActions";
import type { CalendarEvent } from "./types";

const event: CalendarEvent = {
  id: "event-1", member_id: "person-1", event_type: "assessment",
  scheduled_for: "2026-10-12", scheduled_time: "09:30", status: "scheduled",
  completed_on: null, title: "Retake assessment", notes: "Bring notes", location: "Clinic",
  reminder_days_before: 3, record_id: "record-1", metric_type: "other",
  custom_metric: "Energy", questionnaire_key: "phq9", recurrence_interval: 2,
  recurrence_unit: "week", recurrence_weekdays: "0,2", recurrence_until: "2027-01-01",
  recurrence_count: 5, created_at: "2026-10-01T12:00:00Z",
  document_id: null, external_uid_hash: "opaque-uid",
};

describe("rescheduledEventCreate", () => {
  it("refuses a private-marked event after its document link was cleared", () => {
    expect(canRescheduleEvent({ ...event, document_id: null, exclude_from_processing: true })).toBe(false);
    expect(canRescheduleEvent({ ...event, document_id: null, exclude_from_processing: false })).toBe(true);
    expect(canRescheduleEvent({ ...event, document_id: null })).toBe(true);
  });

  it("leaves supplement dates to their schedule and allows other event types", () => {
    expect(canRescheduleEvent({ ...event, event_type: "supplement" })).toBe(false);
    expect(canRescheduleEvent(event)).toBe(true);
    expect(canRescheduleEvent({ ...event, event_type: "measurement" })).toBe(true);
    expect(canRescheduleEvent({ ...event, event_type: "medication", supplement_id: "regimen-1" })).toBe(false);
    expect(canRescheduleEvent({ ...event, event_type: "medication", supplement_id: null })).toBe(true);
  });

  it.each(["appointment", "medication"] as const)("refuses document and treatment links even with type %s", (event_type) => {
    expect(canRescheduleEvent({ ...event, event_type, document_id: "document-1" })).toBe(false);
    expect(canRescheduleEvent({ ...event, event_type, treatment_cycle_id: "treatment-1" })).toBe(false);
    expect(canRescheduleEvent({ ...event, event_type, treatment_cycle_id: null })).toBe(true);
  });

  it("keeps all writable details and links without starting another series", () => {
    expect(rescheduledEventCreate({
      ...event, supplement_id: "regimen-1", document_id: "document-1", treatment_cycle_id: "treatment-1",
    }, "2026-12-01")).toEqual({
      member_id: "person-1", event_type: "assessment", scheduled_for: "2026-12-01",
      scheduled_time: "09:30", title: "Retake assessment", notes: "Bring notes",
      location: "Clinic", reminder_days_before: 3, record_id: "record-1",
      metric_type: "other", custom_metric: "Energy", questionnaire_key: "phq9",
    });
    expect(event.scheduled_for).toBe("2026-10-12");
    expect(event.recurrence_count).toBe(5);
  });

  it("keeps an ordinary event's absent links absent", () => {
    const body = rescheduledEventCreate({
      ...event, event_type: "appointment", notes: null, location: null,
      scheduled_time: null, record_id: null, metric_type: null,
      custom_metric: null, questionnaire_key: null, reminder_days_before: 0,
    }, "2026-12-01");
    expect(JSON.parse(JSON.stringify(body))).toEqual({
      member_id: "person-1", event_type: "appointment", scheduled_for: "2026-12-01",
      title: "Retake assessment", reminder_days_before: 0,
    });
  });
});
