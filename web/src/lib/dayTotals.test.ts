import { describe, expect, it } from "vitest";
import fixture from "../../../tests/fixtures/day_total_sources_v1.json";
import { analyzeSeries, dailySeriesMap, dailyTotals, dayOfWeekAverages, seriesValues } from "./analytics";
import { CLOUD_LABELS, countedInDayTotal, TYPED_SOURCES } from "./dayTotals";
import type { Measurement } from "./types";

const day = (r: { at: string }) => r.at.slice(0, 10);

const measurements = (readings: (typeof fixture.cases)[number]["readings"]) =>
  readings.map((r) => ({
    id: r.id, member_id: "m", metric_type: "steps", custom_metric: null, unit: "steps", value: r.value, value2: null,
    canonical_value: r.value, canonical_value2: null, canonical_unit: "steps", canonical_status: "ready", canonical_version: 1,
    measured_at: r.at, notes: null, source: r.source, source_app: r.source_app,
  }) as unknown as Measurement);

describe("one source per day (twin: day_total_sources.py, DayTotals.kt, DayTotals.swift)", () => {
  it("knows the same labels and typed sources as the server", () => {
    expect(CLOUD_LABELS).toEqual(fixture.cloud_labels);
    expect(TYPED_SOURCES).toEqual(fixture.typed_sources);
  });

  it.each(fixture.cases)("$id", ({ readings, counted, totals }) => {
    expect(countedInDayTotal(readings, day).map((r) => r.id)).toEqual(counted);
    const series = measurements(readings);
    const expected = Object.entries(totals).map(([date, total]) => ({ date, total }));
    expect(dailyTotals(series)).toEqual(expected);
    expect(seriesValues(series, true)).toEqual(expected.map((d) => d.total));
    expect(Object.fromEntries(dailySeriesMap(series, true))).toEqual(totals);
    expect(analyzeSeries(series, true)?.latest).toBe(expected[expected.length - 1].total);
    const byWeekday = dayOfWeekAverages(series, true).filter((b) => b.count);
    expect(byWeekday.reduce((n, b) => n + b.mean, 0)).toBe(expected.reduce((n, d) => n + d.total, 0));
  });
});
