// TWIN vectors: Android MeasurementBackEntryLogicTest.kt ↔ iOS
// MeasurementBackEntryLogicTests.swift — copy every literal below unchanged.
import { describe, expect, it } from "vitest";
import {
  IMPORT_UNAVAILABLE,
  MAX_DAY_READINGS,
  MEASUREMENT_FUTURE_TIME,
  MEASUREMENT_OFFSET_REQUIRED,
  MEASUREMENT_TIME_GAP,
  READING_SAVED_NEXT,
  READING_SAVED_ON_DEVICE,
  importForPersonBanner,
  isCalendarDate,
  lastReadingDay,
  measurementDaySummary,
  measurementImportPath,
  measurementTimeOptions,
  nextMeasurementTime,
  utcOffsetLabel,
} from "./measurementBackEntry";

const at = (iso: string) => Date.parse(iso);
const LATER = at("2026-10-26T12:00:00Z");

describe("nextMeasurementTime", () => {
  it("advances an instant through midnight and clamps to now", () => {
    const next = nextMeasurementTime(at("2026-10-15T22:59:00Z"), at("2026-10-16T12:00:00Z"), "Europe/London");
    expect(next).toEqual({ instantMs: at("2026-10-15T23:00:00Z"), date: "2026-10-16", time: "00:00", offsetMinutes: 60 });
    expect(nextMeasurementTime(at("2026-10-16T11:59:45Z"), at("2026-10-16T12:00:00Z"), "Europe/London").instantMs)
      .toBe(at("2026-10-16T12:00:00Z"));
  });
  it.each([
    ["Europe/London", "2026-03-29T00:59:00Z", "2026-03-29T01:00:00Z", "2026-03-29", "02:00", 60],
    ["Europe/London", "2026-10-25T00:59:00Z", "2026-10-25T01:00:00Z", "2026-10-25", "01:00", 0],
    ["Asia/Kathmandu", "2026-10-15T18:14:00Z", "2026-10-15T18:15:00Z", "2026-10-16", "00:00", 345],
    ["America/Los_Angeles", "2026-10-16T06:59:00Z", "2026-10-16T07:00:00Z", "2026-10-16", "00:00", -420],
    ["UTC", "2026-10-15T08:15:00Z", "2026-10-15T08:16:00Z", "2026-10-15", "08:16", 0],
  ])("%s: %s → %s", (zone, saved, instant, date, time, offset) => {
    expect(nextMeasurementTime(at(saved), LATER, zone)).toEqual({ instantMs: at(instant), date, time, offsetMinutes: offset });
  });
  it("keeps the exact instant when now is the cap, seconds included", () => {
    const now = at("2026-10-16T12:00:30Z");
    expect(nextMeasurementTime(now, now, "Europe/London")).toEqual({ instantMs: now, date: "2026-10-16", time: "13:00", offsetMinutes: 60 });
  });
  it("is independent of the device zone: the account zone decides the day", () => {
    // Device UTC (the test runner) while the account is in Kathmandu or Los Angeles.
    expect(nextMeasurementTime(at("2026-10-16T06:59:00Z"), LATER, "Asia/Kathmandu").time).toBe("12:45");
    expect(nextMeasurementTime(at("2026-10-16T06:59:00Z"), LATER, "America/Los_Angeles").date).toBe("2026-10-16");
  });
});

describe("measurementTimeOptions", () => {
  it("rejects a gap and represents both repeated-hour choices", () => {
    expect(measurementTimeOptions("2026-03-29", "01:30", "Europe/London")).toEqual([]);
    expect(measurementTimeOptions("2026-10-25", "01:30", "Europe/London").map((t) => [t.instantMs, t.offsetMinutes]))
      .toEqual([[at("2026-10-25T00:30:00Z"), 60], [at("2026-10-25T01:30:00Z"), 0]]);
    expect(measurementTimeOptions("2026-02-30", "12:00", "Europe/London")).toEqual([]);
  });
  it("names one instant for an ordinary time", () => {
    expect(measurementTimeOptions("2026-10-15", "08:15", "Europe/London"))
      .toEqual([{ instantMs: at("2026-10-15T07:15:00Z"), date: "2026-10-15", time: "08:15", offsetMinutes: 60 }]);
    expect(measurementTimeOptions("2026-10-16", "00:00", "Asia/Kathmandu"))
      .toEqual([{ instantMs: at("2026-10-15T18:15:00Z"), date: "2026-10-16", time: "00:00", offsetMinutes: 345 }]);
  });
  it.each([["2026-10-15", "24:00"], ["2026-10-15", "8:15"], ["2026-13-01", "08:00"], ["", "08:00"], ["2026-10-15", ""], ["2026-10-15", "08:60"]])(
    "invalid %s %s yields no candidate",
    (date, time) => expect(measurementTimeOptions(date, time, "Europe/London")).toEqual([]),
  );
});

describe("measurementDaySummary", () => {
  it("distinguishes confirmed, queued and review without overstating saves", () => {
    expect(measurementDaySummary(5, 3, 0)).toBe("3 of 5 readings saved. Retry the remaining 2.");
    expect(measurementDaySummary(5, 2, 1)).toBe("2 of 5 readings confirmed. 1 saved on this device — waiting to sync. Retry the remaining 2.");
    expect(measurementDaySummary(5, 2, 2, 1)).toBe("2 of 5 readings confirmed. 2 saved on this device — waiting to sync. 1 entry needs review.");
  });
  it("pins singulars, totals and the all-done lines", () => {
    expect(measurementDaySummary(1, 0, 0)).toBe("0 of 1 reading saved. Retry the remaining 1.");
    expect(measurementDaySummary(1, 1, 0)).toBe("1 of 1 reading saved.");
    expect(measurementDaySummary(0, 0, 0)).toBe("0 of 0 readings saved.");
    expect(measurementDaySummary(100, 100, 0)).toBe("100 of 100 readings saved.");
    expect(measurementDaySummary(5, 0, 5)).toBe("0 of 5 readings confirmed. 5 saved on this device — waiting to sync.");
    expect(measurementDaySummary(5, 3, 0, 2)).toBe("3 of 5 readings confirmed. 2 entries need review.");
  });
});

describe("copy and import link", () => {
  it("pins the shared copy", () => {
    expect(MAX_DAY_READINGS).toBe(100);
    expect(READING_SAVED_NEXT).toBe("Reading saved. Add the next reading.");
    expect(READING_SAVED_ON_DEVICE).toBe("Saved on this device — waiting to sync.");
    expect(MEASUREMENT_TIME_GAP).toBe("This time doesn't exist in your timezone. Choose another time.");
    expect(MEASUREMENT_OFFSET_REQUIRED).toBe("Choose the time offset for this repeated hour.");
    expect(MEASUREMENT_FUTURE_TIME).toBe("Measurement time can't be in the future.");
    expect(IMPORT_UNAVAILABLE).toBe("File import isn't available here. You can still enter readings above.");
    expect(importForPersonBanner("Bob")).toBe("Importing for Bob. Check the preview: the file may contain other measurements.");
  });
  it("labels offsets", () => {
    expect([60, 0, 345, -420, -570].map(utcOffsetLabel)).toEqual(["UTC+01:00", "UTC+00:00", "UTC+05:45", "UTC-07:00", "UTC-09:30"]);
  });
  it("encodes the import context", () => {
    expect(measurementImportPath("m1", "other:Ketones & AM"))
      .toBe("/import-data?member=m1&metric=other%3AKetones+%26+AM");
    expect(measurementImportPath("m2", "blood_pressure")).toBe("/import-data?member=m2&metric=blood_pressure");
  });
});

// The same cases: MeasurementBackEntryLogicTest.kt and MeasurementBackEntryLogicTests.swift.
describe("lastReadingDay", () => {
  const day = (deceased_on: string | null, deceased_on_approximate = false, is_deceased = true) =>
    lastReadingDay({ is_deceased, deceased_on, deceased_on_approximate }, "2026-10-19");
  it("ends at the date of passing, or its year when the date is approximate", () => {
    expect(day("2024-06-15")).toBe("2024-06-15");
    expect(day("2024-01-01", true)).toBe("2024-12-31");
    expect(day("2026-01-01", true)).toBe("2026-10-19");
    expect(day(null)).toBe("2026-10-19");
    expect(day("2024-06-15", false, false)).toBe("2026-10-19");
  });
  it("isCalendarDate refuses days that don't exist", () => {
    expect(["2026-02-28", "2026-02-30", "20266-01-01", ""].map(isCalendarDate)).toEqual([true, false, false, false]);
  });
});
