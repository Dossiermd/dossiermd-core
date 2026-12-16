import { describe, expect, it } from "vitest";
import {
  AVAILABILITY_MIN_ACTIVE_DAYS,
  AVAILABILITY_MIN_EXPECTED_DOSES,
  type DoseSchedule,
} from "./doseSchedule";
import {
  ADHERENCE_BUILDING,
  ADHERENCE_MIN_ACTIVE_DAYS,
  ADHERENCE_MIN_EXPECTED_DOSES,
  ADHERENCE_NO_HISTORY,
  regimenHistoryMessage,
} from "./supplements";

// The history sentence is chosen by the schedule-aware
// availability. TWIN: Android/iOS ADHERENCE_NO_HISTORY — the exact strings are pinned in all.
describe("ADHERENCE_NO_HISTORY(availability, archiveWindow?)", () => {
  it("says why there is no figure, with the exact copy", () => {
    expect(ADHERENCE_NO_HISTORY({ status: "waiting", minimum_days: 15, available_on: "2026-09-21" }))
      .toBe("Not enough history yet — adherence appears after 15 days");
    expect(ADHERENCE_NO_HISTORY({ status: "too_sparse" }))
      .toBe("Not enough history yet — fewer than 3 doses are expected in this scoring period.");
    expect(ADHERENCE_NO_HISTORY({ status: "start_unknown" })).toBe("Add a start date to show adherence.");
    expect(ADHERENCE_NO_HISTORY({ status: "available" })).toBeNull();
    expect(ADHERENCE_NO_HISTORY(null)).toBeNull();
    expect(ADHERENCE_BUILDING).toBe("Building history");
  });

  it("a frozen archive states what it covers, never a future promise", () => {
    expect(ADHERENCE_NO_HISTORY({ status: "waiting", minimum_days: 15, available_on: "2026-09-21" }, { days: 8, expected: 2 }))
      .toBe("Not enough history at export — this archive covers 8 days and 2 expected doses.");
    expect(ADHERENCE_NO_HISTORY({ status: "too_sparse" }, { days: 30, expected: 1 }))
      .toBe("Not enough history at export — this archive covers 30 days and 1 expected doses.");
    expect(ADHERENCE_NO_HISTORY({ status: "start_unknown" }, { days: 0, expected: 0 }))
      .toBe("Add a start date to show adherence.");
  });

  it("the availability floors equal the scoring floors", () => {
    expect([AVAILABILITY_MIN_ACTIVE_DAYS, AVAILABILITY_MIN_EXPECTED_DOSES])
      .toEqual([ADHERENCE_MIN_ACTIVE_DAYS, ADHERENCE_MIN_EXPECTED_DOSES]);
  });
});

describe("regimenHistoryMessage (live rows)", () => {
  const weekly: DoseSchedule = {
    pattern: "weekdays", every: 1, weekdays: [0], month_day: null, cycle_on: null, cycle_off: null,
    anchor_date: "2026-09-07", slots: [{ time: "08:00", label: null }], remind: false, tz: "Europe/London",
  };
  const row = { frequency: "weekly", schedule: weekly, started_on: "2026-09-07", ended_on: null, adherence_30d: null };

  it("reads the server's availability when present", () => {
    expect(regimenHistoryMessage({ ...row, adherence_availability: { status: "too_sparse" } }, "2026-09-07"))
      .toBe("Not enough history yet — fewer than 3 doses are expected in this scoring period.");
  });

  it("works it out over the live 30-day window for a response cached before the field", () => {
    expect(regimenHistoryMessage(row, "2026-09-07", new Date("2026-09-07T12:00:00Z"))).toBe("Not enough history yet — adherence appears after 15 days");
    // The schedule's OWN zone day: 23:30Z on 09-08 is already 09-09 in London, the third day of a
    // daily item — available there, though the account's day (09-08) would still be waiting.
    const daily = { ...row, frequency: "daily", schedule: { ...weekly, pattern: "daily" as const, weekdays: [] } };
    expect(regimenHistoryMessage(daily, "2026-09-08", new Date("2026-09-08T23:30:00Z"))).toBeNull();
    expect(regimenHistoryMessage({ ...daily, schedule: { ...daily.schedule, tz: null } }, "2026-09-08", new Date("2026-09-08T23:30:00Z")))
      .toBe("Not enough history yet — adherence appears after 3 days");
  });

  it("is null with a figure, for as needed, and for an available response without a ratio", () => {
    expect(regimenHistoryMessage({ ...row, adherence_30d: 0.5 }, "2026-09-07")).toBeNull();
    expect(regimenHistoryMessage({ ...row, schedule: { ...weekly, pattern: "as_needed", weekdays: [], slots: [] } }, "2026-09-07")).toBeNull();
    expect(regimenHistoryMessage({ ...row, adherence_availability: { status: "available" } }, "2026-09-07")).toBeNull();
  });
});
