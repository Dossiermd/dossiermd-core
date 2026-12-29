import { afterEach, describe, expect, it, vi } from "vitest";
import vectors from "../../../tests/fixtures/account_days_v1.json";
import { dailySeriesMap, dailyTotals } from "./analytics";
import { newbornDayKey } from "./newborn";
import { hydrationMeasuredAt, nutritionChartData, type DayTotal } from "./nutrition";
import { bucketToPoint } from "./rollup";
import { relativeDay } from "./schedule";
import type { Measurement, MeasurementDaily } from "./types";
import { dayCell, isoDay } from "./regimenOverlay";
import { dayInRange, inRange, rangeBounds } from "./timeRange";
import { civilNoonIso, clearUserFormatPreferences, formatDate, localDaysAgo, setUserTimeZone } from "./utils";

/**
 * A day is the account's day, whatever zone the browser is in. Shared vectors with Android
 * `AccountDaysTest.kt` and iOS `AccountDaysTests.swift`.
 */
afterEach(() => {
  vi.useRealTimers();
  clearUserFormatPreferences();
});

const steps = (at: string) => ({
  id: at, member_id: "m", metric_type: "steps", custom_metric: null, unit: "steps", measured_at: at, value: 5, value2: null,
  notes: null, source: "manual", canonical_value: 5, canonical_unit: "steps", canonical_status: "ready", canonical_version: 1,
}) as unknown as Measurement;

describe("account days", () => {
  it.each(vectors.logged_water)("stamps water inside the chosen day: $case", ({ zone, day, now, at }) => {
    setUserTimeZone(zone);
    const stamp = hydrationMeasuredAt(day, Date.parse(now));
    expect(Date.parse(stamp)).toBe(Date.parse(at));
    expect(newbornDayKey(stamp)).toBe(day);
  });

  it.each(vectors.readings)("counts $at on $day in $zone", ({ zone, at, day }) => {
    setUserTimeZone(zone);
    expect(newbornDayKey(at)).toBe(day);
    expect(dailyTotals([steps(at)])).toEqual([{ date: day, total: 5 }]);
    expect([...dailySeriesMap([steps(at)], true)]).toEqual([[day, 5]]);
  });

  it.each(vectors.day_buckets)("labels the $day bucket with its own day in $zone", ({ zone, day, at }) => {
    setUserTimeZone(zone);
    const point = bucketToPoint({
      member_id: "m", metric_type: "heart_rate", custom_metric: null, unit: "bpm", day, hour: -1, grain: "day",
      count: 2, total: 120, mean: 60, min: 55, max: 65,
    } as unknown as MeasurementDaily)!;
    expect(Date.parse(point.measured_at)).toBe(Date.parse(at));
    expect(formatDate(point.measured_at)).toBe(formatDate(day));
    // The medication lane under the chart draws the same day at the same place.
    expect(dayCell(day)).toBe(Date.parse(at));
    expect(isoDay(dayCell(day))).toBe(day);
  });

  it.each(vectors.day_totals)("draws the $bucket total on $day in $zone", ({ zone, start, end, bucket, day }) => {
    setUserTimeZone(zone);
    const point = bucketToPoint({
      member_id: "m", metric_type: "steps", custom_metric: null, unit: "steps", day: bucket, hour: -1, grain: "day", count: 2, total: 120,
    } as unknown as MeasurementDaily, true, { startMs: Date.parse(start), endExclusiveMs: Date.parse(end) })!;
    expect(newbornDayKey(point.measured_at)).toBe(day);
  });

  it("keeps the first and last whole day of a range, and today before noon", () => {
    vi.useFakeTimers({ now: Date.parse("2026-07-20T05:00:00Z") });
    setUserTimeZone("Europe/London");
    const range = { preset: "custom", start: "2026-07-01", end: "2026-07-07" };
    expect(["2026-06-30", "2026-07-01", "2026-07-07", "2026-07-08"].filter((day) => dayInRange(day, range)))
      .toEqual(["2026-07-01", "2026-07-07"]);
    expect(["2026-07-12", "2026-07-13", "2026-07-20", "2026-07-21"].filter((day) => dayInRange(day, { preset: "7d" })))
      .toEqual(["2026-07-20"]);
    expect(dayInRange("2026-07-14", { preset: "7d" })).toBe(true);
  });

  it("bounds a range whose year is still being typed", () => {
    setUserTimeZone("America/Los_Angeles");
    const { start } = rangeBounds({ preset: "custom", start: "0020-07-01", end: "2026-07-07" });
    expect(new Date(start!).toISOString()).toMatch(/^0020-07-01T/);
  });

  it("matches nothing while a typed range is not a date", () => {
    expect(dayInRange("2026-07-01", { preset: "custom", start: "2026-07-01", end: "20266-07-07" })).toBe(false);
    expect(dayInRange("2026-07-08", { preset: "custom", start: "2026-07-07", end: "9999-12-31" })).toBe(true);
  });

  it("places a nutrition point on its own day", () => {
    setUserTimeZone("Pacific/Auckland");
    const [point] = nutritionChartData([{ day: "2026-01-10", logged: true, nutrients: { calories: 1 } } as unknown as DayTotal], "calories", "m");
    expect(formatDate(point.measured_at)).toBe(formatDate("2026-01-10"));
  });

  it("takes today from the account zone", () => {
    vi.useFakeTimers({ now: Date.parse("2026-01-10T11:30:00Z") });
    setUserTimeZone("Pacific/Auckland");
    expect(localDaysAgo(1)).toBe("2026-01-10");
    expect(relativeDay("2026-01-11")).toBe("Today");
    setUserTimeZone("Pacific/Pago_Pago");
    expect(relativeDay("2026-01-10")).toBe("Today");
  });

  it("reads a custom range as whole account days", () => {
    setUserTimeZone("Pacific/Auckland");
    const custom = { preset: "custom", start: "2026-01-10", end: "2026-01-12" };
    expect(inRange(Date.parse(civilNoonIso("2026-01-10")), custom)).toBe(true);
    expect(inRange(Date.parse(civilNoonIso("2026-01-13")), custom)).toBe(false);
  });
});
