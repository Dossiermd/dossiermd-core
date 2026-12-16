import { afterEach, describe, expect, it } from "vitest";
import {
  autoFitPreset,
  rangeBounds,
  rangeDays,
  rangeFetchBounds,
  showWindowLabel,
  windowPhrase,
} from "@/lib/timeRange";
import { localDaysAgo } from "@/lib/utils";

const DAY = 86_400_000;
const NOW = Date.UTC(2026, 8, 26, 12, 0, 0); // 2026-09-26T12:00Z

// TWIN: Android TwinLogicTest.kt and iOS TwinLogicTests.swift pin the SAME ages → presets, so a
// series opens on the same window on every platform.
describe("autoFitPreset", () => {
  const at = (ageDays: number) => autoFitPreset(NOW - ageDays * DAY, NOW);

  it("keeps the 14D default for a series logged within the fortnight", () => {
    expect(at(0)).toBe("14d");
    expect(at(13)).toBe("14d");
  });

  it("widens to the narrowest preset holding the newest reading", () => {
    expect(at(13.5)).toBe("30d");
    expect(at(29)).toBe("30d");
    // The regression: one mood reading 32 days old opened a 14-day window onto nothing.
    expect(at(32)).toBe("90d");
    expect(at(89)).toBe("90d");
    expect(at(90)).toBe("1y");
    expect(at(364)).toBe("1y");
    expect(at(365)).toBe("all");
    expect(at(4000)).toBe("all");
  });

  it("keeps the default when no reading is known", () => {
    expect(autoFitPreset(null, NOW)).toBe("14d");
  });

  it("never narrows below the 14D default, even for a reading a minute old", () => {
    expect(autoFitPreset(NOW - 60_000, NOW)).toBe("14d");
  });

  // Android and iOS open at 90D: auto-fit starts from THEIR default and only widens it.
  it("starts from the platform's own default window", () => {
    const at90 = (ageDays: number | null) =>
      autoFitPreset(ageDays == null ? null : NOW - ageDays * DAY, NOW, "90d");
    expect(at90(null)).toBe("90d");
    expect(at90(0)).toBe("90d");
    expect(at90(32)).toBe("90d");
    expect(at90(90)).toBe("1y");
    expect(at90(365)).toBe("all");
  });
});

describe("windowPhrase / showWindowLabel", () => {
  it("names the window an empty chart looked in", () => {
    expect(windowPhrase({ preset: "7d" })).toBe("in the last 7 days");
    expect(windowPhrase({ preset: "14d" })).toBe("in the last 14 days");
    expect(windowPhrase({ preset: "1y" })).toBe("in the last year");
    expect(windowPhrase({ preset: "custom", start: "2026-01-01", end: "2026-02-01" })).toBe(
      "in this date range",
    );
    expect(windowPhrase({ preset: "all" })).toBe("on record");
  });

  it("labels the jump to a window holding readings", () => {
    expect(showWindowLabel("30d")).toBe("Show 30 days");
    expect(showWindowLabel("90d")).toBe("Show 90 days");
    expect(showWindowLabel("1y")).toBe("Show 1 year");
    expect(showWindowLabel("all")).toBe("Show all");
  });
});

describe("rangeFetchBounds", () => {
  it("maps a preset to a last-N-days start with no end", () => {
    expect(rangeFetchBounds({ preset: "7d" })).toEqual({ start: localDaysAgo(7) });
    expect(rangeFetchBounds({ preset: "90d" })).toEqual({ start: localDaysAgo(90) });
  });

  it("maps 'all' to the far-past sentinel so the server default doesn't clip it", () => {
    expect(rangeFetchBounds({ preset: "all" })).toEqual({ start: "1900-01-01" });
  });

  it("passes a custom range through (normalised low→high)", () => {
    expect(rangeFetchBounds({ preset: "custom", start: "2026-01-10", end: "2026-02-01" })).toEqual({
      start: "2026-01-10",
      end: "2026-02-01",
    });
    expect(rangeFetchBounds({ preset: "custom", start: "2026-02-01", end: "2026-01-10" })).toEqual({
      start: "2026-01-10",
      end: "2026-02-01",
    });
  });

  it("falls back to all-time for an incomplete custom range", () => {
    expect(rangeFetchBounds({ preset: "custom" })).toEqual({ start: "1900-01-01" });
  });
});

describe("rangeBounds / rangeDays (unchanged helpers)", () => {
  it("resolves 'all' to a null start", () => {
    expect(rangeBounds({ preset: "all" }).start).toBeNull();
  });
  it("returns the preset day count", () => {
    expect(rangeDays({ preset: "30d" })).toBe(30);
    expect(rangeDays({ preset: "all" })).toBeNull();
  });
});

// TWIN: TwinLogicTest.kt ↔ TwinLogicTests.swift; expectations are literal, never resolver-derived.
import vectors from "../../../tests/fixtures/measurement_windows_v1.json";
import { clampMeasurementWindow, measurementBucketBounds, measurementContains,
  measurementFetchBounds, measurementRequestBounds } from "./timeRange";
import { setUserTimeZone } from "./utils";

describe("measurement windows", () => {
  const deviceZone = process.env.TZ;
  afterEach(() => { setUserTimeZone(undefined); process.env.TZ = deviceZone; });
  it.each(vectors)("resolves the complete $date in $tz", v => {
    const w = measurementFetchBounds({preset: "custom", start: v.date, end: v.date}, v.tz);
    expect(w.startMs).toBe(Date.parse(v.start));
    expect(w.endExclusiveMs).toBe(Date.parse(v.end));
    expect(w.endExclusiveMs - w.startMs).toBe(v.hours * 3_600_000);
    expect(w.calendarDays).toBe(1);
    expect(measurementContains(w.startMs - 1, w)).toBe(false);
    expect(measurementContains(w.startMs, w)).toBe(true);
    expect(measurementContains(w.endExclusiveMs - 1, w)).toBe(true);
    expect(measurementContains(w.endExclusiveMs, w)).toBe(false);
  });
  it("anchors today in Auckland when UTC still names yesterday", () => {
    const w = measurementFetchBounds({preset: "14d"}, "Pacific/Auckland", Date.parse("2026-10-15T12:00:00Z"));
    expect([w.startDate, w.endDate]).toEqual(["2026-10-03", "2026-10-16"]);
    expect([w.start, w.end]).toEqual(["2026-10-02T11:00:00.000Z", "2026-10-16T11:00:00.000Z"]);
    expect(measurementBucketBounds(w)).toBeNull();
  });
  it.each([
    ["7d", "2026-03-23", "2026-03-23T00:00:00Z", "2026-03-29T23:00:00Z", "2026-03-29T12:00:00Z", 7],
    ["14d", "2026-03-16", "2026-03-16T00:00:00Z", "2026-03-29T23:00:00Z", "2026-03-29T12:00:00Z", 14],
    ["30d", "2026-02-28", "2026-02-28T00:00:00Z", "2026-03-29T23:00:00Z", "2026-03-29T12:00:00Z", 30],
    ["7d", "2026-10-19", "2026-10-18T23:00:00Z", "2026-10-26T00:00:00Z", "2026-10-25T12:00:00Z", 7],
    ["14d", "2026-10-12", "2026-10-11T23:00:00Z", "2026-10-26T00:00:00Z", "2026-10-25T12:00:00Z", 14],
    ["30d", "2026-09-26", "2026-09-25T23:00:00Z", "2026-10-26T00:00:00Z", "2026-10-25T12:00:00Z", 30],
  ] as const)("counts %s account days from %s", (preset, date, start, end, now, days) => {
    const w = measurementFetchBounds({preset}, "Europe/London", Date.parse(now));
    expect(w.startDate).toBe(date);
    expect([w.startMs, w.endExclusiveMs, w.calendarDays]).toEqual([Date.parse(start), Date.parse(end), days]);
  });
  it("sorts future custom dates and clamps by civil dates across DST", () => {
    const w = measurementFetchBounds({preset: "custom", start: "2026-10-25", end: "2026-10-01"}, "Europe/London", NOW);
    expect([w.startDate, w.endDate, w.calendarDays]).toEqual(["2026-10-01", "2026-10-25", 25]);
    const c = clampMeasurementWindow(w, 7);
    expect([c.start, c.end, c.calendarDays]).toEqual(["2026-10-18T23:00:00.000Z", "2026-10-26T00:00:00.000Z", 7]);
    expect(clampMeasurementWindow(c, 30)).toBe(c);
    expect(measurementContains(Date.parse("2026-10-25T01:30:00+01:00"), c)).toBe(true);
    expect(measurementContains(Date.parse("2026-10-25T01:30:00Z"), c)).toBe(true);
  });
  it("resolves a blank account zone to non-UTC device instants", () => {
    process.env.TZ = "Asia/Kathmandu";
    setUserTimeZone("");
    const w = measurementFetchBounds({preset: "custom", start: "2026-10-16", end: "2026-10-16"});
    expect([w.start, w.end, w.tz]).toEqual(["2026-10-15T18:15:00.000Z", "2026-10-16T18:15:00.000Z", "Asia/Katmandu"]);
  });
  it("uses All's sentinel and only wholly aligned UTC buckets", () => {
    const w = measurementFetchBounds({preset: "all"}, "UTC", Date.parse("2026-10-16T12:00:00Z"));
    expect([w.start, w.end, w.calendarDays]).toEqual(["1900-01-01T00:00:00.000Z", "2026-10-17T00:00:00.000Z", null]);
    expect(measurementBucketBounds(w)).toEqual({start: "1900-01-01", end: "2026-10-16"});
    expect(measurementBucketBounds(measurementFetchBounds({preset: "custom", start: "2026-10-25", end: "2026-10-25"}, "Europe/London"))).toBeNull();
  });
  it("keeps absent bounds absent, converts dates once and preserves exact spans", () => {
    setUserTimeZone("Asia/Kathmandu");
    expect(measurementRequestBounds()).toEqual({tz: "Asia/Kathmandu"});
    expect(measurementRequestBounds({start: "2026-10-16", end: "2026-10-16"})).toEqual({start: "2026-10-15T18:15:00.000Z", end: "2026-10-16T18:15:00.000Z", tz: "Asia/Kathmandu"});
    const span = {start: "2026-10-16T01:00:00+05:45", end: "2026-10-16T02:00:00.123456+05:45", tz: "Asia/Kathmandu"};
    expect(measurementRequestBounds(span)).toEqual(span);
    expect(() => measurementRequestBounds({end: "2026-10-16T23:59:59"})).toThrow();
    expect(() => measurementFetchBounds({preset: "custom", start: "2026-10-16"})).toThrow();
  });
});

it.each([
  ["2012-09-21", "Asia/Gaza", "2012-09-20T21:00:00Z", "2012-09-21T22:00:00Z"],
  ["2018-11-03", "America/Sao_Paulo", "2018-11-03T03:00:00Z", "2018-11-04T03:00:00Z"],
  ["2018-11-04", "America/Sao_Paulo", "2018-11-04T03:00:00Z", "2018-11-05T02:00:00Z"],
])("resolves midnight DST gaps without taking the previous day's hour (%s)", (date, tz, start, end) => {
  const w = measurementFetchBounds({preset: "custom", start: date, end: date}, tz);
  expect(w.startMs).toBe(Date.parse(start));
  expect(w.endExclusiveMs).toBe(Date.parse(end));
  expect(measurementRequestBounds({start: date, end: date, tz})).toEqual({start: new Date(start).toISOString(), end: new Date(end).toISOString(), tz});
});
