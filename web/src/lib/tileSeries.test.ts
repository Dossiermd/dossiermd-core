import { describe, expect, it } from "vitest";
import { bucketTileLine, tileFetchWindow, tileReadSource, tileSeriesKey } from "./tileSeries";
import type { Measurement, MeasurementDaily, RollupCoverage } from "./types";

const covered: RollupCoverage = { version: 3, complete: true, rebuilding: false, built_through: "2026-11-05",
  built_at: "2026-11-05T00:00:00Z", truncated: false };

function bucket(day: string, over: Partial<MeasurementDaily> = {}): MeasurementDaily {
  return { member_id: "m", metric_type: "blood_glucose", custom_metric: null, day, grain: "day", hour: -1,
    count: 288, n_total: 288, excluded_unconvertible: 0, mean: 6, min: 4, max: 9, total: 1728, unit: "mmol/L",
    mixed_units: false, unavailable_reason: null, ...over } as MeasurementDaily;
}

const latest = { id: "r", member_id: "m", metric_type: "blood_glucose", custom_metric: null, unit: "mmol/L",
  measured_at: "2026-11-05T08:00:00Z", value: 6.2 } as Measurement;

describe("tileReadSource", () => {
  const dense = [bucket("2026-11-04"), bucket("2026-11-05", { count: 800, n_total: 800 })];

  it("reads a dense, fully covered window from the buckets", () => {
    expect(tileReadSource({ coverage: covered, days: dense })).toBe("buckets");
  });

  it.each([
    ["never built", { ...covered, complete: false }],
    ["rebuilding", { ...covered, rebuilding: true }],
    ["truncated, so the window was not fully counted", { ...covered, truncated: true }],
  ])("asks the index when the cache is %s", (_why, coverage) => {
    expect(tileReadSource({ coverage, days: dense })).toBe("index");
  });

  it("takes the index when any series mixed units, which a bucket must not convert", () => {
    const mixed = [...dense, bucket("2026-11-03", { mixed_units: true })];
    expect(tileReadSource({ coverage: covered, days: mixed })).toBe("index");
  });

  it("takes the index when a custom series holds two scales under one name", () => {
    // /measurements/daily splits such a day into one ordinary row per scale, and /latest holds
    // only the newest scale, so buckets would lose the other scale's tile.
    const scale = (unit: string) => bucket("2026-11-03", { metric_type: "other", custom_metric: "water", unit });
    expect(tileReadSource({ coverage: covered, days: [...dense, scale("ml"), scale("l")] })).toBe("index");
  });

  it("keeps buckets for a custom series on one scale", () => {
    const water = (day: string) => bucket(day, { metric_type: "other", custom_metric: "water", unit: "ml" });
    expect(tileReadSource({ coverage: covered, days: [...dense, water("2026-11-03"), water("2026-11-04")] })).toBe("buckets");
  });

  it("takes a sparse window from the index, so a small series keeps every reading on its line", () => {
    const sparse = [bucket("2026-11-05", { count: 1000, n_total: 1000 })];
    expect(tileReadSource({ coverage: covered, days: sparse })).toBe("index");
  });

  it("makes no second read for a covered window holding nothing", () => {
    expect(tileReadSource({ coverage: covered, days: [] })).toBe("buckets");
  });
});

describe("tileFetchWindow", () => {
  it("spans the raw read's 90 days and names an explicit UTC end", () => {
    expect(tileFetchWindow(new Date("2026-11-05T23:30:00-05:00"))).toEqual({ start: "2026-08-08", end: "2026-11-06" });
  });
});

describe("bucketTileLine", () => {
  const options = { cutoffMs: 0, unit: null };

  it("draws one point per day from this series only, oldest first", () => {
    const line = bucketTileLine([
      bucket("2026-11-05", { mean: 7 }),
      bucket("2026-11-05", { metric_type: "weight", mean: 70, unit: "kg" }),
      bucket("2026-11-04", { mean: 6 }),
    ], latest, options);
    expect(line.values).toEqual([6, 7]);
  });

  it("plots a cumulative series' daily totals, not its means", () => {
    const steps = { ...latest, metric_type: "steps", unit: "steps" } as Measurement;
    const days = [bucket("2026-11-04", { metric_type: "steps", mean: 100, total: 8000, unit: "steps" }),
      bucket("2026-11-05", { metric_type: "steps", mean: 120, total: 9000, unit: "steps" })];
    expect(bucketTileLine(days, steps, options).values).toEqual([8000, 9000]);
  });

  it("keeps a bucket that overlaps the sparkline cutoff and drops an older one", () => {
    const line = bucketTileLine([bucket("2026-10-05", { mean: 5 }), bucket("2026-10-06", { mean: 6 })], latest,
      { cutoffMs: Date.parse("2026-10-06T15:00:00Z"), unit: null });
    expect(line.values).toEqual([6]);
  });

  it("converts each point into the account's unit once", () => {
    const line = bucketTileLine([bucket("2026-11-04", { mean: 10, min: 10, max: 10, total: 2880 })], latest,
      { cutoffMs: 0, unit: "mg/dL" });
    expect(line.values[0]).toBeCloseTo(180.16, 1);
  });

  it("counts the whole 90 days whatever the sparkline cutoff, like the raw tile", () => {
    const line = bucketTileLine([bucket("2026-08-20", { n_total: 10, excluded_unconvertible: 2 }),
      bucket("2026-11-05", { n_total: 5 })], latest, { cutoffMs: Date.parse("2026-11-01T00:00:00Z"), unit: null });
    expect(line).toMatchObject({ count: 15, excluded: 2, values: [6] });
  });

  it("gives an exclusion-only day no point instead of a false zero", () => {
    const line = bucketTileLine([bucket("2026-11-04", { count: 0, n_total: 3, excluded_unconvertible: 3, mean: null,
      min: null, max: null, total: null, unit: null, unavailable_reason: "no_convertible_values" }),
      bucket("2026-11-05", { mean: 7 })], latest, options);
    expect(line).toMatchObject({ values: [7], excluded: 3 });
  });

  it("keeps a legacy custom spelling apart from its promoted series", () => {
    const legacy = { ...latest, metric_type: "other", custom_metric: "hrv", unit: "ms" } as Measurement;
    const line = bucketTileLine([bucket("2026-11-04", { metric_type: "other", custom_metric: "hrv", mean: 40, unit: "ms" }),
      bucket("2026-11-05", { metric_type: "hrv", mean: 44, unit: "ms" })], legacy, options);
    expect(line.values).toEqual([40]);
  });

  it("keeps two custom scales apart", () => {
    const mood = { ...latest, metric_type: "other", custom_metric: "mood", unit: "/10" } as Measurement;
    const line = bucketTileLine([bucket("2026-11-04", { metric_type: "other", custom_metric: "mood", mean: 7, unit: "/10" }),
      bucket("2026-11-05", { metric_type: "other", custom_metric: "mood", mean: 70, unit: "%" })], mood, options);
    expect(line.values).toEqual([7]);
  });
});

describe("tileSeriesKey", () => {
  it("separates custom units and folds nothing else by unit", () => {
    expect(tileSeriesKey({ metric_type: "other", custom_metric: "mood", unit: "/10" })).toBe("other:mood|/10");
    expect(tileSeriesKey({ metric_type: "weight", custom_metric: null, unit: "kg" })).toBe("weight");
    expect(tileSeriesKey({ metric_type: "other", custom_metric: null, unit: "/10" })).toBe("other|/10");
  });

  it("never folds a legacy custom row into its promoted series, whose unit it may not share", () => {
    expect(tileSeriesKey({ metric_type: "other", custom_metric: "hrv", unit: "" })).toBe("hrv|");
    expect(tileSeriesKey({ metric_type: "hrv", custom_metric: null, unit: "ms" })).toBe("hrv");
  });
});
