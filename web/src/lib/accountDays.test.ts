import { afterEach, describe, expect, it, vi } from "vitest";
import vectors from "../../../tests/fixtures/account_days_v1.json";
import { dailySeriesMap, dailyTotals } from "./analytics";
import { newbornDayKey } from "./newborn";
import { hydrationMeasuredAt, nutritionChartData, type DayTotal } from "./nutrition";
import { bucketToPoint } from "./rollup";
import { relativeDay } from "./schedule";
import type { Measurement, MeasurementDaily } from "./types";
import { inRange } from "./timeRange";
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
