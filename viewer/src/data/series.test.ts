/**
 * Grain routing and unit normalisation — the two rules a measurement chart is only honest if
 * it follows. Both are pure, so they are pinned here rather than through a rendered chart.
 */
import { setUserTempUnit, setUserTimeZone } from "@/lib/utils";
import type { MetricType } from "@/lib/types";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import type { MeasurementDailyBucket } from "./datasets";
import clinical from "../../../tests/fixtures/clinical_correctness.json";
import registry from "../../../tests/fixtures/measurement_registry_v1.json";
import displayUnitVectors from "../../../tests/fixtures/measurement_display_unit_v1.json";
import { fixtureBoot, canonicalFixtureBoot, canonicalFixtureMeasurement } from "~/test/archive";
import { bucketPlan } from "@/lib/rollup";
import {
  archiveGrain,
  bucketsInWindow,
  buildSeries as buildArchiveSeries,
  displayUnit,
  edgeBuckets,
  seriesDomain as resolveSeriesDomain,
  seriesExtent,
  seriesWindow as resolveSeriesWindow,
  summariseSeries,
  summaryReading,
} from "./series";

const DAY = 86_400_000;

/** Older chart tests describe canonical cache inputs; legacy cases pass their boot explicitly. */
function buildSeries(input: Parameters<typeof buildArchiveSeries>[0]) {
  return buildArchiveSeries(input.archive ? input : { ...input, archive: canonicalFixtureBoot(),
    readings: input.readings.map(canonicalFixtureMeasurement) });
}

// UTC fixtures place their final observation at noon on the last bucket day.
function seriesWindow(sel: Parameters<typeof resolveSeriesWindow>[0], extent: Parameters<typeof resolveSeriesWindow>[1], observedAt = extent.lastMs - DAY / 2) {
  return resolveSeriesWindow(sel, extent, observedAt);
}
function seriesDomain(sel: Parameters<typeof resolveSeriesDomain>[0], extent: Parameters<typeof resolveSeriesDomain>[1], observedAt = extent.lastMs - DAY / 2) {
  return resolveSeriesDomain(sel, extent, observedAt);
}

function bucket(over: Partial<MeasurementDailyBucket> = {}): MeasurementDailyBucket {
  return {
    member_id: "m1",
    metric_type: "weight",
    custom_metric: null,
    unit: "kg",
    day: "2026-07-01",
    count: 2,
    total: 160,
    min: 79,
    max: 81,
    first: 79,
    last: 81,
    ...over,
  };
}

function reading(at: string, value: number, unit = "kg") {
  return {
    id: `r-${at}`,
    member_id: "m1",
    metric_type: "weight" as const,
    custom_metric: null,
    unit,
    measured_at: at,
    value,
    value2: null,
    notes: null,
    source: "manual" as const,
    source_id: null,
    source_label: null,
  };
}

const WEIGHT = { key: "weight", metric: "weight" as const, customMetric: null };

describe("checked archive measurement lanes", () => {
  const archive = () => {
    const boot = fixtureBoot();
    return { ...boot, manifest: { ...boot.manifest, schema_version: 4, measurement_units: registry } };
  };
  const originals = clinical.readings.map((r, i) => ({
    ...reading(r.measured_at, r.value, r.unit), id: `canonical-${i}`,
    metric_type: "blood_glucose" as const, canonical_value: r.expected_canonical_value,
    canonical_value2: null, canonical_unit: "mmol/L", canonical_status: "ready" as const, canonical_version: 1,
  }));
  const input = () => ({
    id: { key: "blood_glucose", metric: "blood_glucose" as const, customMetric: null },
    readings: [...originals, { ...originals[0], id: "excluded", value: 999, unit: "cups", canonical_value: null, canonical_status: "unconvertible" as const }],
    buckets: [], window: { startMs: Date.parse("2026-10-02T23:00:00Z"), endMs: Date.parse("2026-10-16T23:00:00Z"), spanDays: 14 },
    grain: "raw" as const, unit: "mmol/L", archive: archive(), complete: true,
  });
  it("measurement_chart_uses_canonical_axis_and_preserves_originals", () => {
    const view = buildSeries(input());
    expect(view.points.map(p => p.value)).toEqual([3.9, 5, 7, 10, 12]);
    expect(view.unit).toBe("mmol/L");
    expect(view.excludedUnconvertible).toBe(1);
    expect(originals[1].value).toBe(90.091);
    expect(originals[1].unit).toBe("mg/dL");
  });
  it("withholds unsupported registries, missing schema4 lanes and partial shards", () => {
    const future = archive();
    future.manifest.measurement_units = { ...registry, registry_version: 99 };
    expect(buildSeries({ ...input(), archive: future }).status).toBe("unsupported");
    expect(buildSeries({ ...input(), archive: future }).points).toEqual([]);
    expect(buildSeries({ ...input(), readings: [{ ...originals[1], canonical_value: null }] }).points).toEqual([]);
    expect(buildSeries({ ...input(), complete: false }).status).toBe("loading");
    expect(buildSeries({ ...input(), complete: false }).points).toEqual([]);
  });
  it("uses the exported v1 coefficients for checked legacy conversion, never original_unit", () => {
    const legacy = archive();
    legacy.manifest.schema_version = 3;
    legacy.manifest.measurement_units = structuredClone(registry);
    legacy.manifest.measurement_units.metrics.blood_glucose.scale_offset["mg/dL"].scale = 0.1;
    const row = { ...originals[1], canonical_value: null, original_unit: "cups" };
    expect(buildSeries({ ...input(), readings: [row], archive: legacy }).points[0].value).toBeCloseTo(9.0091, 12);
    const { measurement_units: _snapshot, ...manifest } = legacy.manifest;
    const recomputed = buildSeries({ ...input(), readings: [row], archive: { ...legacy, manifest } });
    expect(recomputed.points[0].value).toBe(5);
    expect(recomputed.status).toBe("recomputed");
  });
  it("keeps reconstructed legacy day points inside the selected series", () => {
    const legacy = archive();
    legacy.manifest.schema_version = 3;
    const view = buildSeries({ ...input(), archive: legacy, grain: "day",
      window: { startMs: Date.parse("2026-10-16T00:00:00Z"), endMs: Date.parse("2026-10-17T00:00:00Z"), spanDays: 1 }, readings: [
      originals[1], { ...originals[1], id: "other-metric", metric_type: "other", custom_metric: "unrelated-scale", value: 70, unit: "mmol/L" },
    ] });
    expect(view.points).toHaveLength(1);
    expect(view.points[0].metric_type).toBe("blood_glucose");
    expect(view.points[0].value).toBe(5);
  });
  it("filters the selected member before reconstructing legacy daily buckets", () => {
    const legacy = archive();
    legacy.manifest.schema_version = 3;
    const view = buildSeries({ ...input(), archive: legacy, grain: "day", memberId: "m1",
      window: { startMs: Date.parse("2026-10-16T00:00:00Z"), endMs: Date.parse("2026-10-17T00:00:00Z"), spanDays: 1 }, readings: [
      originals[1], { ...originals[2], id: "another-person", member_id: "m2" },
    ] });
    expect(view.points.map(p => p.value)).toEqual([5]);
  });
  it("rejects schema4 caches with entered units and legacy caches without complete originals", () => {
    const cached = bucket({ metric_type: "blood_glucose", unit: "mg/dL", count: 1, total: 90.091, min: 90.091, max: 90.091, first: 90.091, last: 90.091, day: "2026-10-16" });
    expect(buildSeries({ ...input(), grain: "day", readings: [], buckets: [cached] }).points).toEqual([]);
    const legacy = archive();
    legacy.manifest.schema_version = 3;
    expect(buildSeries({ ...input(), archive: legacy, grain: "day", readings: [], buckets: [cached] }).points).toEqual([]);
  });
  it("refuses malformed v1 coefficients instead of an identity fallback", () => {
    const broken = archive();
    const descriptor = structuredClone(registry);
    delete (descriptor.metrics.blood_glucose.scale_offset as Record<string,unknown>)["mg/dL"];
    broken.manifest.measurement_units = descriptor;
    expect(buildSeries({ ...input(), archive: broken }).status).toBe("unsupported");
    const aliases = structuredClone(registry);
    aliases.metrics.blood_glucose.aliases["mg/dl"] = "not-a-unit";
    broken.manifest.measurement_units = aliases;
    expect(buildSeries({ ...input(), archive: broken }).status).toBe("unsupported");
  });
});

beforeEach(() => setUserTimeZone("UTC"));
afterEach(() => { setUserTempUnit("c"); setUserTimeZone(undefined); });

describe("the grain an archive can serve", () => {
  it("plots readings up to the raw window and buckets beyond it", () => {
    expect(archiveGrain(14, "weight")).toBe("raw");
    expect(archiveGrain(15, "weight")).toBe("day");
    expect(archiveGrain(3650, "weight")).toBe("day");
  });

  it("folds the app's hour grain down to days — an archive carries no hourly buckets", () => {
    // 15–90 days is the app's HOUR window; saying "hourly" over day buckets would be a lie.
    expect(archiveGrain(60, "weight")).toBe("day");
  });

  it("never buckets a paired metric — the buckets carry no diastolic", () => {
    expect(archiveGrain(3650, "blood_pressure")).toBe("raw");
  });

  it("promotes a wide window holding few readings to raw", () => {
    // One mood reading at 1Y drew as "daily mean · shaded daily range · n = 1 day". Archive
    // buckets are exact and keyed per unit, so Σ count IS the window's reading count.
    expect(archiveGrain(60, "weight", [{ count: 3 }])).toBe("raw");
    expect(archiveGrain(3650, "weight", [{ count: 600 }, { count: 400 }])).toBe("raw");
  });

  it("keeps a dense wide window bucketed, and an empty one where it was", () => {
    expect(archiveGrain(3650, "weight", [{ count: 600 }, { count: 401 }])).toBe("day");
    expect(archiveGrain(60, "weight", [])).toBe("day");
  });
});

describe("a series' extent", () => {
  it("covers WHOLE UTC days, so the first and last days' readings are inside it", () => {
    // Stamped at midday, a window clamped to the extent dropped every reading before noon on
    // the first day and after noon on the last — the fixture's glucose plotted 18 of 20.
    const extent = seriesExtent([
      bucket({ day: "2026-07-01" }),
      bucket({ day: "2026-07-20" }),
      bucket({ day: "2026-07-10" }),
    ]);
    expect(extent).toEqual({
      firstMs: Date.parse("2026-07-01T00:00:00.000Z"),
      lastMs: Date.parse("2026-07-21T00:00:00.000Z"),
    });
  });

  it("gives a one-reading series a window that holds its reading", () => {
    // Midday-stamped, a single bucket was a zero-width window that only a reading stamped at
    // exactly 12:00:00.000Z could fall into — the chart said "No readings in this range"
    // while the tile said "1 reading".
    const only = [bucket({ day: "2026-07-20", count: 1, total: 80, min: 80, max: 80 })];
    const win = seriesWindow({ preset: "30d" }, seriesExtent(only)!);
    const view = buildSeries({
      id: WEIGHT,
      readings: [reading("2026-07-20T07:12:00Z", 80)],
      buckets: [],
      window: win,
      unit: "kg",
      grain: archiveGrain(win.spanDays, "weight", bucketsInWindow(only, win)),
    });
    expect(view.points.map((p) => p.value)).toEqual([80]);
  });

  it("is null for a series with no buckets", () => {
    expect(seriesExtent([])).toBeNull();
  });
});

describe("the window a sparse chart spans", () => {
  const extent = {
    firstMs: Date.parse("2026-07-01T00:00:00.000Z"),
    lastMs: Date.parse("2026-07-21T00:00:00.000Z"),
  };

  it("is the whole preset, anchored on the last reading — never clamped to the data", () => {
    // Loading and drawing retain the same requested interval; neither shrinks to a late
    // first observation and changes the selected period.
    const domain = seriesDomain({ preset: "1y" }, extent);
    expect(domain).toEqual({ startMs: Date.parse("2025-07-21T00:00:00Z"), endMs: extent.lastMs });
    expect(seriesWindow({ preset: "1y" }, extent).startMs).toBe(domain.startMs);
  });

  it("is the series' whole extent for the all-time preset", () => {
    expect(seriesDomain({ preset: "all" }, extent)).toEqual({
      startMs: extent.firstMs,
      endMs: extent.lastMs,
    });
  });

  it("is the chosen dates for a custom range", () => {
    expect(
      seriesDomain({ preset: "custom", start: "2026-06-01", end: "2026-06-30" }, extent),
    ).toEqual({
      startMs: Date.parse("2026-06-01T00:00:00Z"),
      endMs: Date.parse("2026-07-01T00:00:00Z"),
    });
  });
});

describe("the buckets a window holds", () => {
  it("are only days wholly contained in the window", () => {
    const inside = bucketsInWindow(
      [bucket({ day: "2026-07-01" }), bucket({ day: "2026-07-10" }), bucket({ day: "2026-07-20" })],
      seriesWindow({ preset: "14d" }, {
        firstMs: Date.parse("2026-07-01T00:00:00.000Z"),
        lastMs: Date.parse("2026-07-21T00:00:00.000Z"),
      }),
    );
    expect(inside.map((b) => b.day)).toEqual(["2026-07-10", "2026-07-20"]);
  });
});

describe("the visible window", () => {
  const extent = { firstMs: Date.parse("2026-01-01T00:00:00Z"), lastMs: Date.parse("2026-07-21T00:00:00Z") };

  it("is anchored on the last reading, not on today", () => {
    const win = seriesWindow({ preset: "7d" }, extent);
    expect(win.endMs).toBe(extent.lastMs);
    expect(win.startMs).toBe(extent.lastMs - 7 * DAY);
    expect(Math.round(win.spanDays)).toBe(7);
  });

  it("retains a requested start before the data", () => {
    const win = seriesWindow({ preset: "1y" }, extent);
    expect(win.startMs).toBe(Date.parse("2025-07-21T00:00:00Z"));
  });

  it("spans everything for the all-time preset", () => {
    const win = seriesWindow({ preset: "all" }, extent);
    expect(win.startMs).toBe(extent.firstMs);
    expect(win.endMs).toBe(extent.lastMs);
  });
});

/** A window wide enough to route to buckets (over `RAW_MAX_DAYS`). */
const WIDE = seriesWindow(
  { preset: "all" },
  { firstMs: Date.parse("2026-07-01T00:00:00Z"), lastMs: Date.parse("2026-08-01T00:00:00Z") },
);

describe("a window whose first and last UTC days are partial", () => {
  // Kathmandu, 2026-07-01..2026-07-03: [2026-06-30T18:15Z, 2026-07-03T18:15Z).
  const win = { startMs: Date.parse("2026-06-30T18:15:00Z"), endMs: Date.parse("2026-07-03T18:15:00Z"), spanDays: 3 };
  const plan = bucketPlan({ startMs: win.startMs, endExclusiveMs: win.endMs }, "day");
  const rows = [
    reading("2026-06-30T12:00:00Z", 99), // same UTC day, before the account window
    reading("2026-06-30T20:00:00Z", 70),
    reading("2026-07-03T09:00:00Z", 74),
    reading("2026-07-03T19:00:00Z", 99), // same UTC day, after the account window
  ];

  it("reduces only the edge slices' own readings", () => {
    const edges = edgeBuckets({ id: WEIGHT, readings: rows.map(canonicalFixtureMeasurement), edges: plan.edges, unit: "kg", archive: canonicalFixtureBoot() });
    expect(edges.map((b) => [b.day, b.count, b.mean, b.min, b.max, b.total])).toEqual([
      ["2026-06-30", 1, 70, 70, 70, 70],
      ["2026-07-03", 1, 74, 74, 74, 74],
    ]);
  });

  it("draws whole days from buckets, drops the partial cached days and stamps edges inside", () => {
    const edges = edgeBuckets({ id: WEIGHT, readings: rows.map(canonicalFixtureMeasurement), edges: plan.edges, unit: "kg", archive: canonicalFixtureBoot() });
    const view = buildSeries({
      id: WEIGHT, readings: [], window: win, grain: "day", unit: "kg", edges,
      // The edge days' cached aggregates include the 99 kg readings outside the window.
      buckets: [bucket({ day: "2026-06-30", count: 2, total: 169, min: 70, max: 99, first: 99, last: 70 }),
        bucket({ day: "2026-07-01" }), bucket({ day: "2026-07-02" }),
        bucket({ day: "2026-07-03", count: 2, total: 173, min: 74, max: 99, first: 74, last: 99 })],
    });
    expect(view.points.map((p) => [p.measured_at, p.value])).toEqual([
      ["2026-06-30T18:15:00.000Z", 70],
      ["2026-07-01T12:00:00.000Z", 80],
      ["2026-07-02T12:00:00.000Z", 80],
      ["2026-07-03T12:00:00.000Z", 74],
    ]);
  });
});

describe("building the points a chart draws", () => {
  it("draws each bucket's exact min–max band, stamped at midday UTC", () => {
    const view = buildSeries({
      id: WEIGHT,
      readings: [],
      buckets: [bucket(), bucket({ day: "2026-07-03", min: 78, max: 82, total: 160 })],
      window: WIDE,
      grain: "day",
      unit: "kg",
    });
    expect(view.grain).toBe("day");
    expect(view.points.map((p) => p.measured_at)).toEqual([
      "2026-07-01T12:00:00.000Z",
      "2026-07-03T12:00:00.000Z",
    ]);
    expect(view.points.map((p) => [p.bucketMin, p.bucketMax])).toEqual([
      [79, 81],
      [78, 82],
    ]);
    // The mean the line plots is the bucket's own mean, never an invented number.
    expect(view.points[0].value).toBe(80);
  });

  it("keeps readings raw, and clips them to the window", () => {
    const view = buildSeries({
      id: WEIGHT,
      readings: [
        reading("2026-06-30T08:00:00Z", 82),
        reading("2026-07-02T08:00:00Z", 80),
        reading("2026-07-04T08:00:00Z", 79),
      ],
      buckets: [],
      window: seriesWindow(
        { preset: "all" },
        { firstMs: Date.parse("2026-07-01T00:00:00Z"), lastMs: Date.parse("2026-07-03T00:00:00Z") },
      ),
      grain: "raw",
      unit: "kg",
    });
    expect(view.grain).toBe("raw");
    expect(view.points.map((p) => p.value)).toEqual([80]);
    expect(view.points[0].bucketMin).toBeUndefined();
  });

  it("draws the grain it is TOLD — a promoted wide window plots its readings", () => {
    // The grain is decided once, by the page (it needs the answer to know whether to load the
    // readings at all). Re-deciding it here from the span sent a promoted window down the
    // bucket branch — over the empty bucket list the raw page hands in: an empty chart.
    const view = buildSeries({
      id: WEIGHT,
      readings: [reading("2026-07-02T08:00:00Z", 80), reading("2026-07-20T08:00:00Z", 79)],
      buckets: [],
      window: WIDE,
      grain: "raw",
      unit: "kg",
    });
    expect(view.grain).toBe("raw");
    expect(view.points.map((p) => p.value)).toEqual([80, 79]);
  });

  it("plots a custom 'energy' rating as a mean, not a summed daily total", () => {
    // `energy` is a 0–10 check-in score, not burned energy; summed, two 7s read as 14.
    const view = buildSeries({
      id: { key: "other:energy", metric: "other", customMetric: "energy" },
      readings: [],
      buckets: [
        bucket({ metric_type: "other", custom_metric: "energy", unit: null, total: 14, min: 7, max: 7 }),
      ],
      window: WIDE,
      grain: "day",
      unit: "",
    });
    expect(view.points[0].value).toBe(7);
  });
});

describe("one series, one unit", () => {
  it("chooses the declared display preference even when canonical buckets agree", () => {
    expect(displayUnit("weight", ["kg"], "imperial")).toBe("lb");
  });

  it("normalises a mixed-unit series onto the exporting user's system", () => {
    expect(displayUnit("weight", ["lb", "kg"], "metric")).toBe("kg");
    expect(displayUnit("weight", ["lb", "kg"], "imperial")).toBe("lb");
  });

  it("follows the account's own °C/°F setting for temperature", () => {
    setUserTempUnit("f");
    expect(displayUnit("temperature", ["°C", "°F"], "metric")).toBe("°F");
  });

  it("charts mixed-unit glucose in the unit the account's COUNTRY reads, not the unit toggle", () => {
    // mg/dL vs mmol/L is a regional clinical convention: a US archive reads mg/dL
    // whichever system it chose, a UK one mmol/L even on imperial.
    expect(displayUnit("blood_glucose", ["mmol/L", "mg/dL"], "imperial", "US")).toBe("mg/dL");
    expect(displayUnit("blood_glucose", ["mmol/L", "mg/dL"], "metric", "US")).toBe("mg/dL");
    expect(displayUnit("blood_glucose", ["mg/dL", "mmol/L"], "imperial", "GB")).toBe("mmol/L");
    expect(displayUnit("blood_glucose", ["mmol/l", "mmol/L"], "imperial", "US")).toBe("mg/dL");
    expect(displayUnit("blood_glucose", ["mmol/L"], "imperial", "US")).toBe("mg/dL");
  });

  it("never guesses a glucose unit when the archive names no country or system", () => {
    expect(displayUnit("blood_glucose", ["mg/dL", "mmol/L"], null, null)).toBe("mmol/L");
  });

  // The viewer and the live clients read one rule (shared vectors).
  it.each(displayUnitVectors.filter((v) => v.unit !== null))("uses the live clients' display unit %j", (v) => {
    setUserTempUnit(v.temperature_unit as "c" | "f" | null);
    try {
      expect(displayUnit(v.metric as MetricType, [], v.system as "metric" | "imperial" | null, v.country)).toBe(v.unit);
    } finally {
      setUserTempUnit(null);
    }
  });

  it("converts a bucket point-wise and keeps its weighted mean exact", () => {
    const view = buildSeries({
      id: WEIGHT,
      readings: [],
      buckets: [bucket({ unit: "kg", total: 352 * 0.45359237, count: 2, min: 175 * 0.45359237, max: 177 * 0.45359237 })],
      window: WIDE,
      grain: "day",
      unit: "lb",
    });
    const [point] = view.points;
    expect(point.unit).toBe("lb");
    expect(point.value).toBeCloseTo(176, 12);
    expect(point.bucketMin).toBeCloseTo(175, 12);
    // `bucketTotal / bucketCount` must equal the plotted mean, or a weighted mean over
    // buckets would silently report the pre-conversion number.
    expect((point.bucketTotal as number) / (point.bucketCount as number)).toBeCloseTo(
      point.value,
      6,
    );
  });

  it("converts an AFFINE unit through the mean, not the sum", () => {
    const view = buildSeries({
      id: { key: "temperature", metric: "temperature", customMetric: null },
      readings: [],
      buckets: [
        bucket({ metric_type: "temperature", unit: "°C", total: 74, count: 2, min: 36.8, max: 37.2 }),
      ],
      window: WIDE,
      grain: "day",
      unit: "°F",
    });
    // 37 °C is 98.6 °F. Converting the SUM (74) would have produced 165.2.
    expect(view.points[0].value).toBeCloseTo(98.6, 1);
  });
});

describe("summarising a person's series", () => {
  it("withholds a latest headline when exclusions could hide the newest original", () => {
    const [summary] = summariseSeries([bucket({ count: 1, n_total: 2, last: 80, excluded_unconvertible: 1 })]);
    expect(summary.latestValue).toBeNull();
    expect(summaryReading(summary)).toBe("Unavailable");
  });
  it("groups DAY BUCKETS by series, newest first, without reading a single reading", () => {
    const summaries = summariseSeries([
      bucket({ day: "2026-07-01", count: 3, total: 240, last: 80 }),
      bucket({ day: "2026-07-05", unit: "lb", count: 1, total: 176, last: 176 }),
      bucket({ day: "2026-07-09", metric_type: "blood_glucose", unit: "mmol/L", count: 6, last: 5.4 }),
    ]);
    expect(summaries.map((s) => s.key)).toEqual(["blood_glucose", "weight"]);
    const weight = summaries.find((s) => s.key === "weight");
    // Counts come from the buckets' own exact `count`, so the tile is exact.
    expect(weight?.count).toBe(4);
    expect(weight?.days).toBe(2);
    expect(weight?.units).toEqual(["lb", "kg"]);
    expect(weight?.latestValue).toBe(176);
    expect(weight?.latestDay).toBe("2026-07-05");
    expect(weight?.paired).toBe(false);
  });

  it("flags a paired metric, whose buckets hold the primary value only", () => {
    const [bp] = summariseSeries([
      bucket({ metric_type: "blood_pressure", unit: "mmHg", last: 118 }),
    ]);
    expect(bp.paired).toBe(true);
    expect(summaryReading(bp)).toBe("118 mmHg");
  });
});

describe("a bucket already in the display unit", () => {
  it("is not rounded — a 10,000-step day plots 10,000", () => {
    const view = buildSeries({
      id: { key: "steps", metric: "steps", customMetric: null },
      readings: [],
      buckets: [bucket({ metric_type: "steps", unit: "steps", count: 3, total: 10000, min: 1000, max: 6000 })],
      window: WIDE,
      grain: "day",
      unit: "steps",
    });
    // Cumulative metric → the point plots the day's TOTAL, which must be exact.
    expect(view.points[0].value).toBe(10000);
    expect(view.points[0].bucketTotal).toBe(10000);
  });
});

import { bucketAsDaily, convertReading } from "./series";
it("converts aggregates affinely without rounding or inventing empty/unsupported points",()=>{
  const result=bucketAsDaily(bucket({metric_type:"temperature",unit:"°C",count:2,total:50,min:20,max:30,first:20,last:30}),"°F");
  expect(result?.mean).toBeCloseTo(77,12);
  expect(result?.total).toBeCloseTo(154,12);
  expect(result?.min).toBeCloseTo(68,12);
  expect(result?.max).toBeCloseTo(86,12);
  expect(bucketAsDaily(bucket({unit:"zzz"}),"kg")).toBeNull();
  expect(bucketAsDaily(bucket({count:0}),"kg")).toBeNull();
  const m={...reading("2026-10-16T09:00:00Z",100,"mg/dL"),metric_type:"blood_glucose" as const};
  expect(convertReading(m,"mmol/L")?.value).toBeCloseTo(5.54994394556615,12);
  expect(convertReading({...m,unit:"zzz"},"zzz")).toBeNull();
  expect(convertReading({...m,unit:"",value:6.2},"mmol/L")?.value).toBe(6.2);
  expect(convertReading({...m,metric_type:"other",unit:"cups"},"mL")).toBeNull();
  const bp={...m,metric_type:"blood_pressure" as const,unit:"kPa",value:16,value2:10};
  expect(convertReading(bp,"mmHg")?.value2).toBeCloseTo(75.0062,12);
  const rows=[[3.9,"mmol/L"],[90.091,"mg/dL"],[7,"mmol/L"],[180.182,"mg/dL"],[12,"mmol/L"]] as const;
  const values=rows.map(([value,unit])=>convertReading({...m,value,unit},"mmol/L")!.value);
  expect(values).toEqual([3.9,5,7,10,12]);
  expect(values.reduce((a,b)=>a+b,0)/5).toBeCloseTo(7.58,12);
});
it("summarises custom units independently rather than counting incompatible scales together",()=>{
  const summaries=summariseSeries([bucket({metric_type:"other",custom_metric:"hydration",unit:"cups",last:2}),bucket({metric_type:"other",custom_metric:"hydration",unit:"mL",last:500})]);
  expect(summaries).toHaveLength(2);
  expect(summaries.map(s=>[s.unit,s.count,s.latestValue])).toEqual([["cups",2,2],["mL",2,500]]);
  expect(displayUnit("other",["cups","mL"],"metric")).toBe("cups");
});

it.each(["raw", "day"] as const)("opens promoted legacy identities at %s grain", (grain) => {
  const originals = [
    { ...reading("2026-07-02T08:00:00Z", 50, "ms"), metric_type: "other" as const, custom_metric: "hrv" },
    { ...reading("2026-07-03T08:00:00Z", 60, "ms"), metric_type: "hrv" as const },
    { ...reading("2026-07-03T09:00:00Z", 999, "cups"), metric_type: "other" as const, custom_metric: "hrv" },
    { ...reading("2026-07-03T08:00:00Z", 99, "ms"), metric_type: "other" as const, custom_metric: "unrelated" },
    { ...reading("2026-07-03T08:00:00Z", 99, "ms"), member_id: "someone-else", metric_type: "other" as const, custom_metric: "hrv" },
  ];
  const view = buildArchiveSeries({
    id: { key: "hrv", metric: "hrv", customMetric: null }, readings: originals,
    buckets: [], window: WIDE, unit: "ms", grain, archive: fixtureBoot(), memberId: "m1",
  });
  expect(view.points.map(p => p.value)).toEqual([50, 60]);
  expect(view.excludedUnconvertible).toBe(1);
  expect(view.status).toBe("recomputed");
  expect(originals[0].metric_type).toBe("other");
  expect(originals[2].value).toBe(999);
});

it.each(["raw", "day"] as const)("keeps stored custom units separate at %s grain", (grain) => {
  const originals = [
    { ...reading("2026-07-02T08:00:00Z", 500, "ml"), metric_type: "other" as const, custom_metric: "hydration" },
    { ...reading("2026-07-03T08:00:00Z", 0.5, "l"), metric_type: "other" as const, custom_metric: "hydration" },
  ];
  for (const [unit, value] of [["ml", 500], ["l", 0.5]] as const) {
    const view = buildArchiveSeries({
      id: { key: "other:hydration", metric: "other", customMetric: "hydration" },
      readings: originals, buckets: [], window: WIDE, unit, grain, archive: fixtureBoot(), memberId: "m1",
    });
    expect(view.points.map(p => p.value)).toEqual([value]);
    expect(view.unit).toBe(unit);
  }
});

it("schema4_excluded_bucket_retains_series_but_has_no_growth_point", () => {
  const excluded: MeasurementDailyBucket = bucket({
    count: 0, n_total: 1, excluded_unconvertible: 1,
    total: null, min: null, max: null, first: null, last: null,
    unavailable_reason: "no_convertible_values",
  });
  expect(bucketAsDaily(excluded)).toBeNull();
  const summaries = summariseSeries([excluded]);
  expect(summaries).toHaveLength(1);
  expect(summaries[0].latestValue).toBeNull();
  expect(summaries[0].excludedUnconvertible).toBe(1);
  expect(summaryReading(summaries[0])).toBe("Unavailable");
});

it.each(["total", "min", "max", "first", "last"] as const)("rejects a nullable %s before bucket arithmetic", (key) => {
  expect(bucketAsDaily(bucket({ [key]: null }))).toBeNull();
});


describe("account-calendar measurement membership", () => {
  it.each([
    ["Europe/London", "2026-03-29", "2026-03-29T00:00:00Z", "2026-03-29T23:00:00Z"],
    ["Europe/London", "2026-10-25", "2026-10-24T23:00:00Z", "2026-10-26T00:00:00Z"],
    ["Asia/Kathmandu", "2026-10-16", "2026-10-15T18:15:00Z", "2026-10-16T18:15:00Z"],
  ])("canonical_window_preserves_mixed_units_and_fractional_final_second in %s on %s", (zone, date, start, end) => {
    setUserTimeZone(zone);
    const win = seriesWindow({ preset: "custom", start: date, end: date },
      { firstMs: Date.parse(start), lastMs: Date.parse(end) }, Date.parse(end) - 1);
    const inside = [start,
      ...(date === "2026-10-25" ? ["2026-10-25T01:30:00+01:00", "2026-10-25T01:30:00+00:00"] : []),
      new Date(Date.parse(end) - 1).toISOString()];
    const readings = [new Date(Date.parse(start) - 1).toISOString(), ...inside, end].map((at, i, all) => {
      const canonical = i === 0 || i === all.length - 1 ? 25 : 5;
      const mg = i % 2 === 1;
      return { ...reading(at, mg ? (canonical === 5 ? 90.091 : 450.455) : canonical, mg ? "mg/dL" : "mmol/L"),
        metric_type: "blood_glucose" as const, canonical_value: canonical, canonical_value2: null,
        canonical_unit: "mmol/L", canonical_status: "ready" as const, canonical_version: 1 };
    });
    const view = buildArchiveSeries({
      id: { key: "blood_glucose", metric: "blood_glucose", customMetric: null },
      readings, buckets: [], window: win, unit: "mmol/L", grain: "raw", archive: canonicalFixtureBoot(),
    });
    expect(view.points.map(p => Date.parse(p.measured_at)).sort()).toEqual(inside.map(Date.parse).sort());
    expect(view.points.map(p => p.value)).toEqual(inside.map(() => 5));
    expect(view.excludedUnconvertible).toBe(0);
    expect(readings[1]).toMatchObject({ value: 90.091, unit: "mg/dL" });
  });

  it.each([
    ["Europe/London", "2026-03-29", "2026-03-29T00:00:00Z", "2026-03-29T23:00:00Z"],
    ["Europe/London", "2026-10-25", "2026-10-24T23:00:00Z", "2026-10-26T00:00:00Z"],
    ["Asia/Kathmandu", "2026-10-16", "2026-10-15T18:15:00Z", "2026-10-16T18:15:00Z"],
    ["Pacific/Kiritimati", "2026-10-16", "2026-10-15T10:00:00Z", "2026-10-16T10:00:00Z"],
  ])("uses the entire selected %s day %s", (zone, date, start, end) => {
    setUserTimeZone(zone);
    const extent = { firstMs: Date.parse("2026-01-01T00:00:00Z"), lastMs: Date.parse("2026-11-01T00:00:00Z") };
    const selection = { preset: "custom", start: date, end: date };
    const win = seriesWindow(selection, extent);
    expect(win).toEqual({ startMs: Date.parse(start), endMs: Date.parse(end), spanDays: 1 });
    expect(seriesDomain(selection, extent)).toEqual({ startMs: Date.parse(start), endMs: Date.parse(end) });
    const points = buildSeries({ id: WEIGHT, unit: "kg", grain: "raw", buckets: [], window: win,
      readings: [reading(new Date(Date.parse(start) - 1).toISOString(), 99), reading(start, 80),
        reading(end, 100), reading(new Date(Date.parse(end) - 1).toISOString(), 81)] }).points;
    expect(points.map(p => p.value)).toEqual([80, 81]);
  });

  it("includes a final fractional second and excludes the next Kathmandu midnight", () => {
    setUserTimeZone("Asia/Kathmandu");
    const win = seriesWindow({ preset: "custom", start: "2026-10-16", end: "2026-10-16" },
      { firstMs: Date.parse("2026-10-15T00:00:00Z"), lastMs: Date.parse("2026-10-18T00:00:00Z") });
    const view = buildSeries({ id: WEIGHT, unit: "kg", grain: "raw", buckets: [], window: win,
      readings: [reading("2026-10-16T18:14:59.999999Z", 80), reading("2026-10-16T18:15:00Z", 81)] });
    expect(view.points.map(p => p.value)).toEqual([80]);
  });

  it("anchors seven Kiritimati dates on the final observation rather than its UTC bucket end", () => {
    setUserTimeZone("Pacific/Kiritimati");
    const readings = [reading("2026-10-09T20:00:00Z", 80), reading("2026-10-16T00:00:00Z", 81)];
    const extent = seriesExtent([bucket({ day: "2026-10-09" }), bucket({ day: "2026-10-16" })])!;
    const win = seriesWindow({ preset: "7d" }, extent, Date.parse(readings[1].measured_at));
    expect(win).toEqual({ startMs: Date.parse("2026-10-09T10:00:00Z"), endMs: Date.parse("2026-10-16T10:00:00Z"), spanDays: 7 });
    expect(seriesDomain({ preset: "7d" }, extent, Date.parse(readings[1].measured_at))).toEqual({ startMs: win.startMs, endMs: win.endMs });
    expect(buildSeries({ id: WEIGHT, readings, buckets: [], window: win, unit: "kg", grain: "raw" }).points.map(p => p.value)).toEqual([80, 81]);
  });

  it("retains an empty future selection without clamping its start past its end", () => {
    const extent = seriesExtent([bucket()])!;
    const selection = { preset: "custom", start: "2030-01-01", end: "2030-01-02" };
    const win = seriesWindow(selection, extent);
    expect(win).toEqual({ startMs: Date.parse("2030-01-01T00:00:00Z"), endMs: Date.parse("2030-01-03T00:00:00Z"), spanDays: 2 });
    expect(seriesDomain(selection, extent)).toEqual({ startMs: win.startMs, endMs: win.endMs });
    expect(buildSeries({ id: WEIGHT, readings: [reading("2026-07-01T12:00:00Z", 80)], buckets: [], window: win, unit: "kg", grain: "raw" }).points).toEqual([]);
  });

  it("does not admit partial UTC buckets just because midday lies in the selection", () => {
    const win = { startMs: Date.parse("2026-10-15T18:15:00Z"), endMs: Date.parse("2026-10-17T18:15:00Z"), spanDays: 2 };
    expect(bucketsInWindow([15, 16, 17].map(d => bucket({ day: `2026-10-${d}` })), win).map(b => b.day)).toEqual(["2026-10-16"]);
  });
});

import { archiveMeasurementPolicy } from "./measurement";
// Portable schemas 4 and 5 were first written without
// canonical measurements (dataset omissions, hub privacy); 6 carries them with the registry.
describe("archive measurement policy across the merged schema numbers", () => {
  it.each([4, 5])("reads a snapshot-less schema-%i archive with the recomputed legacy layout", (schema_version) => {
    const boot = fixtureBoot();
    const policy = archiveMeasurementPolicy({ ...boot, manifest: { ...boot.manifest, schema_version } });
    expect([policy.schema, policy.status]).toEqual([3, "recomputed"]);
  });
  it("reads schema 6 with its registry snapshot as canonical and refuses a later schema", () => {
    const boot = fixtureBoot();
    const at = (schema_version: number) =>
      archiveMeasurementPolicy({ ...boot, manifest: { ...boot.manifest, schema_version, measurement_units: registry } });
    expect([at(6).schema, at(6).status]).toEqual([6, "ready"]);
    expect(at(7).status).toBe("unsupported");
  });
});
