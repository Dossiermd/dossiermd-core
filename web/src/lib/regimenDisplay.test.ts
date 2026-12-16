import { describe, expect, it } from "vitest";
import { aggregateRegimenVisible, regimenEventDisplay, REGIMEN_PRIVACY_COPY } from "./regimenDisplay";
import type { CalendarEvent, Supplement } from "./types";

// TWIN: Android ui/RegimenDisplayTest.kt / iOS RegimenDisplayTests.swift.
const item: Supplement = Object.freeze({
  id: "m1", member_id: "self", kind: "medication", name: "Zinnia private name",
  exclude_from_processing: true, dose: 7.5, dose_unit: "mg", active: false,
  frequency: "daily", is_course: false, course_complete: false, taken_today: false,
  doses_today: 0, reminder_times: [], nutrients: {}, days_remaining: null,
  started_on: "2026-09-01", ended_on: "2026-09-07", brand: null, form: null,
  timing: null, intake_timing: null, route: null, prescriber: null, source_url: null,
  notes: null, storage: null, supplement_class: null, code_system: null,
  unii_code: null, unii_display: null, target_per_day: 1, adherence_30d: null, reminder_event_id: "e1",
});
const event: CalendarEvent = Object.freeze({
  id: "e1", member_id: "self", supplement_id: "m1", event_type: "supplement",
  scheduled_for: "2026-09-07", status: "scheduled", title: "Medication reminder",
  reminder_days_before: 0, exclude_from_processing: false, record_id: null,
  scheduled_time: null, completed_on: null, recurrence_interval: null, recurrence_unit: null,
  recurrence_weekdays: null, recurrence_until: null, recurrence_count: null,
  notes: null, location: null, metric_type: null, custom_metric: null,
  questionnaire_key: null, created_at: "2026-09-01T00:00:00Z",
});

describe.each(["medication", "supplement"])("%s private display", kind => {
  const neutral = kind === "medication" ? "Medication reminder" : "Supplement reminder";
  const row = Object.freeze({ ...item, kind });
  const linked = Object.freeze({ ...event, title: neutral });
  it.each([
    ["self", true, false, true],
    ["other", true, false, false],
    [null, true, false, false],
    [undefined, true, false, false],
    ["self", false, false, false],
    ["self", true, true, false],
  ] as const)("self=%s unlocked=%s countsOnly=%s", (self, unlocked, countsOnly, visible) => {
    const before = JSON.stringify({ linked, row });
    expect(aggregateRegimenVisible(row, self, unlocked, countsOnly)).toBe(visible);
    expect(regimenEventDisplay(linked, row, self, unlocked, countsOnly)).toEqual({
      title: visible ? "Take Zinnia private name" : neutral, keptPrivate: visible,
    });
    expect(JSON.stringify({ linked, row })).toBe(before);
  });

  it.each(["owner", "admin", "member", "viewer"])("%s gets no other-person aggregate exception", () => {
    const other = Object.freeze({ ...row, member_id: "other" });
    expect(aggregateRegimenVisible(other, "self", true, false)).toBe(false);
    expect(regimenEventDisplay({ ...linked, member_id: "other" }, other, "self", true, false))
      .toEqual({ title: neutral, keptPrivate: false });
  });

  it.each([null, undefined, { ...row, id: "wrong" }, { ...row, member_id: "wrong" }])(
    "never enriches from a missing or mismatched item %s", candidate => {
      expect(regimenEventDisplay(linked, candidate, "self", true, false))
        .toEqual({ title: neutral, keptPrivate: false });
    },
  );

  it("retains public titles, with neutral linked details under lock/counts-only", () => {
    const publicRow = Object.freeze({ ...row, exclude_from_processing: false });
    const publicEvent = Object.freeze({ ...linked, title: "Take public item" });
    expect(aggregateRegimenVisible(publicRow, null, false, true)).toBe(true);
    expect(regimenEventDisplay(publicEvent, publicRow, null, true, false))
      .toEqual({ title: "Take public item", keptPrivate: false });
    for (const [unlocked, countsOnly] of [[false, false], [true, true]]) {
      expect(regimenEventDisplay(publicEvent, publicRow, "self", unlocked, countsOnly))
        .toEqual({ title: neutral, keptPrivate: false });
    }
  });
});

it("does not reinterpret an unlinked appointment", () => {
  expect(regimenEventDisplay({ ...event, supplement_id: null, title: "Public appointment" }, item, "self", true, false))
    .toEqual({ title: "Public appointment", keptPrivate: false });
});

it("states the exact privacy scope without promising co-member secrecy", () => {
  expect(REGIMEN_PRIVACY_COPY).toBe("Kept private: you can see this in your own app. Reminders and widgets use a neutral title. It is excluded from the assistant, reports and sharing. People who already have access to this family record may still see it. Your own downloads and Emergency Medical Card can include it.");
});
