import { afterEach, beforeEach, describe, expect, it } from "vitest";
import {
  canRescheduleEvent, eventTimeLabel, eventTimezone, eventZoneNote, rescheduledEventCreate,
} from "./eventActions";
import type { CalendarEvent } from "./types";
import { clearUserFormatPreferences, setUserFormatPreferences } from "./utils";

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
    expect(rescheduledEventCreate({ ...event, remind: false }, "2026-12-01").remind).toBe(false);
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

// Same vectors as Android CalendarEventActionsTest ↔ iOS CalendarChronologyTests.
describe("an event's clock time and its zone", () => {
  beforeEach(() => setUserFormatPreferences({
    country: "GB", date_style: null, time_style: "h24", timezone: "Europe/London",
  }));
  afterEach(() => clearUserFormatPreferences());

  it("names the zone only when it is not the account's, and never converts the time", () => {
    expect(eventTimeLabel({ scheduled_time: "09:00", timezone: "Asia/Tokyo" })).toBe("09:00 · Tokyo time");
    expect(eventTimeLabel({ scheduled_time: "09:00", timezone: "America/New_York" })).toBe("09:00 · New York time");
    expect(eventTimeLabel({ scheduled_time: "09:00", timezone: "Europe/London" })).toBe("09:00");
    expect(eventTimeLabel({ scheduled_time: "09:00", timezone: null })).toBe("09:00");
    expect(eventTimeLabel({ scheduled_time: null, timezone: "Asia/Tokyo" })).toBeNull();
    expect(eventZoneNote({ scheduled_time: null, timezone: "Asia/Tokyo" })).toBeNull();
  });

  it("sends the zone an event has, else the account's once it has a time", () => {
    expect(eventTimezone("09:00")).toBe("Europe/London");
    expect(eventTimezone("09:00", { scheduled_time: null, timezone: "Asia/Tokyo" })).toBe("Asia/Tokyo");
    expect(eventTimezone("", { scheduled_time: null, timezone: "Asia/Tokyo" })).toBe("Asia/Tokyo");
    expect(eventTimezone("09:00", { scheduled_time: "09:00", timezone: null })).toBeNull();
    expect(eventTimezone("10:00", { scheduled_time: "09:00", timezone: null })).toBe("Europe/London");
    expect(eventTimezone("09:00", { scheduled_time: "09:00", timezone: null }, true)).toBe("Europe/London");
    expect(eventTimezone("09:00", { scheduled_time: "09:00", timezone: "Asia/Tokyo" }, true)).toBe("Asia/Tokyo");
    expect(eventTimezone("", { scheduled_time: "09:00", timezone: null }, true)).toBeNull();
    expect(eventTimezone("")).toBeNull();
    expect(eventTimezone(null)).toBeNull();
  });

  it("reschedules in the event's own zone", () => {
    expect(rescheduledEventCreate({ ...event, timezone: "Asia/Tokyo" }, "2026-12-01"))
      .toMatchObject({ scheduled_time: "09:30", timezone: "Asia/Tokyo" });
  });
});
