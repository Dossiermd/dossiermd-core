import { describe, expect, it } from "vitest";
import { customMetricNames, latestReadingHints, measurementOptions, recentTypedSeries, shortcutSeries } from "./measurementPicker";
import { METRICS } from "./schedule";
import type { Measurement } from "./types";

const reading = (metric_type: string, measured_at: string, over: Partial<Measurement> = {}) =>
  ({ id: `${metric_type}-${measured_at}`, member_id: "m1", metric_type, unit: "kg", value: 1, canonical_unit: "kg", canonical_value: over.value ?? 1, canonical_status: "ready", canonical_version: 1, source: "manual", measured_at, ...over }) as Measurement;

// TWIN: Android MeasurementPickerTest, iOS MeasurementPickerTests.
describe("measurement picker", () => {
  it("recent is what the person typed, newest first, never a sync", () => {
    expect(recentTypedSeries([
      reading("steps", "2026-12-30T09:00:00Z", { source: "health_app" }),
      reading("weight", "2026-12-28T09:00:00Z"),
      reading("other", "2026-12-29T09:00:00Z", { custom_metric: "Ketones" }),
      reading("heart_rate", "2026-12-27T09:00:00Z", { source: "home_test" }),
      reading("other", "2026-12-30T10:00:00Z"),
    ])).toEqual(["other:Ketones", "weight", "heart_rate"]);
  });

  it("the opened series leads and the usual three fill the rest", () => {
    expect(shortcutSeries("blood_pressure", "blood_pressure", [])).toEqual(["blood_pressure", "weight", "blood_glucose"]);
    expect(shortcutSeries("steps", "steps", ["inr"])).toEqual(["steps", "inr", "blood_pressure"]);
    expect(shortcutSeries("weight", "weight", ["inr", "weight", "hrv", "height"])).toEqual(["weight", "inr", "hrv"]);
  });

  it("choosing a tile moves nothing; choosing from the list takes the last tile", () => {
    expect(shortcutSeries("blood_pressure", "inr", ["weight", "inr"])).toEqual(["blood_pressure", "weight", "inr"]);
    expect(shortcutSeries("blood_pressure", "hrv", ["weight", "inr"])).toEqual(["blood_pressure", "weight", "hrv"]);
  });

  it("the list holds every metric once and the person's own series", () => {
    const options = measurementOptions(["weight"], ["Ketones"]);
    expect(options[0]).toMatchObject({ value: "weight", group: "Recent" });
    const listed = options.slice(1).map((o) => o.value);
    expect([...listed].sort()).toEqual([...METRICS.map((m) => m.value), "other:Ketones"].sort());
  });

  it("lists each own series once, without the names now tracked as a metric", () => {
    const own = (name: string, day: string) => reading("other", `2026-12-${day}T09:00:00Z`, { custom_metric: name });
    expect(customMetricNames([own("Mood", "30"), own("mood ", "29"), own("Ketones", "28"), own("resting_heart_rate", "27")])).toEqual(["Ketones", "Mood"]);
  });

  it("shows the newest reading and its day, but no single reading for a daily total", () => {
    const hints = latestReadingHints([
      reading("weight", "2026-12-28T09:00:00Z", { value: 70 }),
      reading("weight", "2026-12-30T09:00:00Z", { value: 71.4 }),
      reading("steps", "2026-12-30T09:00:00Z", { unit: "steps", value: 900 }),
    ], { unit_system: "metric" }, "2026-12-31");
    expect(hints).toEqual({ weight: "71.4 kg · Yesterday" });
  });

  it("an old reading shows its year", () => {
    const hints = latestReadingHints([reading("weight", "2024-01-08T09:00:00Z")], { unit_system: "metric" }, "2026-12-31");
    expect(hints.weight).toContain("2024");
  });
});
