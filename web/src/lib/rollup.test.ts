import { describe, expect, it } from "vitest";
import {
  BUCKET_MAX_DAYS,
  bucketFetchWindow,
  bucketToPoint,
  bucketWeightedMean,
  canRenderBuckets,
  clampWindow,
  fallbackIsRecoverable,
  fallbackNote,
  fallbackReason,
  grainAdjective,
  grainAfterRawRefusal,
  isRawWindowRefusal,
  rawRefusedNote,
  grainForRange,
  grainForSpan,
  grainLabel,
  grainNoun,
  HOUR_MAX_DAYS,
  RAW_MAX_DAYS,
  RAW_PROMOTE_MAX_READINGS,
  bucketReadingCount,
  shouldPromoteToRaw,
  sparseNudge,
  SPARSE_READINGS,
  bucketPlan,
  bucketWithin,
  edgeBucket,
  windowBuckets,
} from "./rollup";
import { clampMeasurementWindow, measurementFetchBounds, type TimeRangeSel } from "./timeRange";
import bucketPlanVectors from "../../../tests/fixtures/measurement_bucket_plans_v1.json";

function numericBucketPoint(...args: Parameters<typeof bucketToPoint>): BucketPoint {
  const point = bucketToPoint(...args);
  if (point === null) throw new Error("Numeric bucket fixture must be drawable");
  return point;
}
import type { BucketPoint } from "./rollup";
import type { MeasurementDaily, RollupCoverage, SeriesSummary } from "./types";

// TWIN: mirror these cases in Android ui/Rollup.kt and iOS UI/Rollup.swift — the thresholds
// and the coverage gate must be identical across clients or the same window would be charted
// at a different resolution (and a different honesty story) per platform.

describe("grainForSpan", () => {
  it("plots raw readings up to a fortnight", () => {
    expect(grainForSpan(0)).toBe("raw");
    expect(grainForSpan(7)).toBe("raw");
    expect(grainForSpan(RAW_MAX_DAYS)).toBe("raw");
  });

  it("switches to hour buckets just past the raw threshold, up to 90 days", () => {
    expect(grainForSpan(RAW_MAX_DAYS + 1)).toBe("hour");
    expect(grainForSpan(30)).toBe("hour");
    expect(grainForSpan(HOUR_MAX_DAYS)).toBe("hour");
  });

  it("switches to day buckets beyond 90 days", () => {
    expect(grainForSpan(HOUR_MAX_DAYS + 1)).toBe("day");
    expect(grainForSpan(365)).toBe("day");
    expect(grainForSpan(10_000)).toBe("day");
  });
});

describe("grainForRange", () => {
  const now = Date.parse("2026-08-12T12:00:00Z");

  it("routes the shared presets", () => {
    expect(grainForRange({ preset: "7d" }, now)).toBe("raw");
    expect(grainForRange({ preset: "14d" }, now)).toBe("raw");
    expect(grainForRange({ preset: "30d" }, now)).toBe("hour");
    expect(grainForRange({ preset: "90d" }, now)).toBe("hour");
    expect(grainForRange({ preset: "1y" }, now)).toBe("day");
  });

  it("routes an unbounded 'All' window to daily buckets", () => {
    expect(grainForRange({ preset: "all" }, now)).toBe("day");
  });

  it("routes a custom range by its own span, not by being custom", () => {
    expect(grainForRange({ preset: "custom", start: "2026-08-01", end: "2026-08-10" }, now)).toBe(
      "raw",
    );
    expect(grainForRange({ preset: "custom", start: "2026-06-01", end: "2026-08-10" }, now)).toBe(
      "hour",
    );
    expect(grainForRange({ preset: "custom", start: "2020-01-01", end: "2026-08-10" }, now)).toBe(
      "day",
    );
  });
});

describe("grain labels", () => {
  it("says a bucketed chart is a mean with a shaded exact range", () => {
    expect(grainLabel("day")).toBe("daily mean, shaded daily range");
    expect(grainLabel("hour")).toBe("hourly mean, shaded hourly range");
    expect(grainLabel("raw")).toBe("");
  });

  it("names the bucket for counts and relabelled figures", () => {
    expect(grainNoun("day")).toBe("day");
    expect(grainNoun("hour")).toBe("hour");
    expect(grainAdjective("day")).toBe("daily");
    expect(grainAdjective("hour")).toBe("hourly");
    expect(grainAdjective("raw")).toBe("");
  });
});

describe("canRenderBuckets", () => {
  const coverage = (over: Partial<RollupCoverage> = {}): RollupCoverage => ({
    version: 2,
    complete: true,
    rebuilding: false,
    built_through: "2026-08-11",
    built_at: "2026-08-12T02:00:00Z",
    truncated: false,
    ...over,
  });

  it("draws buckets only when the cache is complete and settled", () => {
    expect(canRenderBuckets(coverage())).toBe(true);
  });

  it("refuses an incomplete cache (restored/imported family — would chart an empty history)", () => {
    expect(canRenderBuckets(coverage({ complete: false }))).toBe(false);
  });

  it("refuses while rebuilding", () => {
    expect(canRenderBuckets(coverage({ rebuilding: true }))).toBe(false);
  });

  it("refuses when there is no envelope at all", () => {
    expect(canRenderBuckets(null)).toBe(false);
    expect(canRenderBuckets(undefined)).toBe(false);
  });

  it("still draws a TRUNCATED cache — it's real data, the caller just has to say so", () => {
    expect(canRenderBuckets(coverage({ truncated: true }))).toBe(true);
  });
});

// The chart used to describe EVERY fallback as "Rebuilding
// history … while the summary is prepared", including the overwhelmingly common case where
// nothing was rebuilding and nothing ever would — `rollup_backfill` shipped off, so
// `complete` never became true and every 90D/1Y/All window was silently clamped to 30 days
// behind a message promising a rebuild that was never scheduled.
describe("fallbackReason", () => {
  const coverage = (over: Partial<RollupCoverage> = {}): RollupCoverage => ({
    version: 2,
    complete: true,
    rebuilding: false,
    built_through: "2026-08-11",
    built_at: "2026-08-12T02:00:00Z",
    truncated: false,
    ...over,
  });

  it("is null when the buckets are usable", () => {
    expect(fallbackReason({ coverage: coverage(), isError: false, mixedUnits: false })).toBeNull();
  });

  it("reports a rebuild ONLY when one is actually running", () => {
    expect(
      fallbackReason({ coverage: coverage({ complete: false, rebuilding: true }), isError: false, mixedUnits: false }),
    ).toBe("rebuilding");
  });

  it("distinguishes a cache that was never built from one being rebuilt", () => {
    expect(
      fallbackReason({ coverage: coverage({ complete: false, rebuilding: false }), isError: false, mixedUnits: false }),
    ).toBe("not-built");
    expect(fallbackReason({ coverage: null, isError: false, mixedUnits: false })).toBe("not-built");
  });

  it("puts a failed fetch ahead of everything — it's the actionable one", () => {
    expect(
      fallbackReason({ coverage: coverage({ complete: false }), isError: true, mixedUnits: false }),
    ).toBe("error");
  });

  it("reports mixed units even when the cache is otherwise fine", () => {
    expect(fallbackReason({ coverage: coverage(), isError: false, mixedUnits: true })).toBe(
      "mixed-units",
    );
  });
});

describe("fallbackNote", () => {
  it("never claims a rebuild is under way unless one is", () => {
    expect(fallbackNote("not-built", 30)).not.toMatch(/rebuild/i);
    expect(fallbackNote("rebuilding", 30)).toMatch(/rebuild/i);
  });

  it("says how much is shown, so a clamped window is never silent", () => {
    for (const reason of ["not-built", "rebuilding", "error", "mixed-units"] as const) {
      expect(fallbackNote(reason, 30)).toContain("30");
    }
  });

  it("explains mixed units in terms the user can act on", () => {
    expect(fallbackNote("mixed-units", 30)).toMatch(/unit/i);
  });
});

describe("fallbackIsRecoverable", () => {
  it("offers 'show anyway' where raw data would actually answer the question", () => {
    // Nothing is being rebuilt and the readings exist — the user should be able to see them.
    expect(fallbackIsRecoverable("not-built")).toBe(true);
    expect(fallbackIsRecoverable("error")).toBe(true);
  });

  it("does not offer it where a wider raw window would still be wrong or is coming anyway", () => {
    // A mixed-unit series can't be charted as one line at ANY width — widening won't help.
    expect(fallbackIsRecoverable("mixed-units")).toBe(false);
    // A rebuild genuinely is in progress; waiting is the right advice.
    expect(fallbackIsRecoverable("rebuilding")).toBe(false);
  });
});

// A raw window the server refuses (422 raw_window_too_large, > 100,000
// candidate readings) is charted from buckets instead. TWIN vectors: Android TwinLogicTest.kt
// `RawRefusalTwinTest` ↔ iOS TwinLogicTests.swift ↔ tests/test_hub_grain.py.
describe("raw-window refusal", () => {
  const refusal = {
    status: 422,
    detail: {
      code: "raw_window_too_large",
      message: "Choose a shorter date range or use hourly or daily views to show this data.",
      max_readings: 100000,
    },
  };

  it("recognises only the exact 422 raw_window_too_large refusal", () => {
    expect(isRawWindowRefusal(refusal)).toBe(true);
    expect(isRawWindowRefusal({ status: 422, detail: { code: "measurement_summary_too_large" } })).toBe(false);
    expect(isRawWindowRefusal({ status: 503, detail: { code: "raw_window_too_large" } })).toBe(false);
    expect(isRawWindowRefusal({ status: 422, detail: [{ type: "missing" }] })).toBe(false);
    expect(isRawWindowRefusal(new Error("offline"))).toBe(false);
    expect(isRawWindowRefusal(null)).toBe(false);
  });

  it("falls back to hour buckets within HOUR_MAX_DAYS, else day buckets", () => {
    expect(grainAfterRawRefusal(1)).toBe("hour");
    expect(grainAfterRawRefusal(RAW_MAX_DAYS)).toBe("hour");
    expect(grainAfterRawRefusal(HOUR_MAX_DAYS)).toBe("hour");
    expect(grainAfterRawRefusal(HOUR_MAX_DAYS + 1)).toBe("day");
  });

  it("says why the chart is summarised, byte-identically on every client", () => {
    expect(rawRefusedNote("hour")).toBe("Too many readings to chart individually — showing hourly summaries.");
    expect(rawRefusedNote("day")).toBe("Too many readings to chart individually — showing daily summaries.");
    expect(fallbackNote("raw-too-large", 30, "hour")).toBe(rawRefusedNote("hour"));
    expect(fallbackNote("raw-too-large", 30, "day")).toBe(rawRefusedNote("day"));
  });

  it("never offers a Show anyway escape back into the refused raw read", () => {
    expect(fallbackIsRecoverable("raw-too-large")).toBe(false);
  });
});

describe("clampWindow", () => {
  it("leaves a window inside the bound untouched", () => {
    const win = { start: "2026-07-20", end: "2026-08-10" };
    expect(clampWindow(win, 30)).toEqual(win);
  });

  it("clamps a wider window, keeping its END", () => {
    expect(clampWindow({ start: "2020-01-01", end: "2026-08-10" }, 30)).toEqual({
      start: "2026-07-11",
      end: "2026-08-10",
    });
  });

  it("clamps the all-time sentinel to the server's per-request bound", () => {
    const out = clampWindow({ start: "1900-01-01", end: "2026-08-10" }, BUCKET_MAX_DAYS);
    expect(out.start > "1900-01-01").toBe(true);
    expect(out.end).toBe("2026-08-10");
    const spanDays =
      (Date.parse(`${out.end}T00:00:00Z`) - Date.parse(`${out.start}T00:00:00Z`)) / 86_400_000;
    expect(spanDays).toBeLessThanOrEqual(BUCKET_MAX_DAYS);
  });

  it("clamps against today when the window is open-ended", () => {
    const out = clampWindow({ start: "1900-01-01" }, 30);
    expect(out.end).toBeUndefined();
    expect(Date.parse(`${out.start}T00:00:00`)).toBeGreaterThan(Date.now() - 31 * 86_400_000);
  });
});

describe("bucketFetchWindow", () => {
  /** The span `GET /measurements/daily` measures against `rollup_max_days`: `(end ?? its own
   *  UTC today) - start`, in whole days (app/api/measurement.py). */
  const serverSpan = (req: { start: string; end?: string }, serverUtcToday: string): number =>
    (Date.parse(`${req.end ?? serverUtcToday}T00:00:00Z`) - Date.parse(`${req.start}T00:00:00Z`)) /
    86_400_000;
  /** `n` days before a YYYY-MM-DD, in UTC — the clamp's arithmetic, spelled out here so the cases
   *  below CONSTRUCT the local/UTC skew instead of inheriting the test runner's zone. */
  const daysBefore = (day: string, n: number): string =>
    new Date(Date.parse(`${day}T00:00:00Z`) - n * 86_400_000).toISOString().slice(0, 10);

  // The skew, constructed rather than inherited: a device west of UTC late in the evening is
  // still on 2026-08-11 while the server is already on 2026-08-12.
  const localToday = "2026-08-11";
  const serverUtcToday = "2026-08-12";

  it("REGRESSION: an end-less 'All' request 422s when the local date lags the UTC one", () => {
    // What the old code sent: a floor derived from the LOCAL today, and no end — so the server
    // paired it with ITS today and saw one day more than it will serve.
    const endless = { start: daysBefore(localToday, BUCKET_MAX_DAYS) };
    expect(serverSpan(endless, serverUtcToday)).toBe(BUCKET_MAX_DAYS + 1);
    expect(serverSpan(endless, serverUtcToday)).toBeGreaterThan(BUCKET_MAX_DAYS);
  });

  it("sends an explicit end, so the span is the bound whatever the server's clock says", () => {
    const win = bucketFetchWindow({ start: "1900-01-01" }, new Date(`${serverUtcToday}T03:00:00Z`));
    expect(win.end).toBe(serverUtcToday);
    // Every day the server could call "today" — including the lagging local one — now yields
    // the same in-bounds span, because the end no longer comes from the server.
    for (const today of [localToday, serverUtcToday, "2026-08-13"]) {
      expect(serverSpan(win, today)).toBe(BUCKET_MAX_DAYS);
      expect(serverSpan(win, today)).toBeLessThanOrEqual(BUCKET_MAX_DAYS);
    }
  });

  it("ends on the UTC day, not the local one (a bucket is keyed by UTC day)", () => {
    // 03:00 UTC is the previous evening west of UTC; ending on the local day would drop the
    // current UTC day's buckets — the newest readings — off the chart.
    expect(bucketFetchWindow({ start: "1900-01-01" }, new Date("2026-08-12T03:00:00Z")).end).toBe(
      "2026-08-12",
    );
  });

  it("keeps a custom range's own end and leaves an in-bounds window's start alone", () => {
    expect(bucketFetchWindow({ start: "2026-06-01", end: "2026-08-10" })).toEqual({
      start: "2026-06-01",
      end: "2026-08-10",
    });
  });
});

describe("bucketToPoint", () => {
  const bucket = (over: Partial<MeasurementDaily> = {}): MeasurementDaily => ({
    member_id: "m1",
    metric_type: "blood_glucose",
    custom_metric: null,
    day: "2026-08-10",
    grain: "day",
    hour: -1,
    count: 96,
    mean: 6.5,
    min: 3.9,
    max: 12.4,
    first: 5.1,
    last: 6.0,
    total: 624,
    sd: 1.8,
    sd_sample: 1.81,
    min_at: "2026-08-10T03:10:00Z",
    max_at: "2026-08-10T21:40:00Z",
    unit: "mmol/L",
    mixed_units: false,
    sources: ["device"],
    value2_mean: null,
    ...over,
  });

  it("carries the bucket's exact extremes so the chart can shade the range", () => {
    const p = numericBucketPoint(bucket());
    expect(p.value).toBe(6.5);
    expect(p.bucketMin).toBe(3.9);
    expect(p.bucketMax).toBe(12.4);
    expect(p.bucketCount).toBe(96);
  });

  it("carries the bucket's own n and Σ, so the window's true mean stays computable", () => {
    const p = numericBucketPoint(bucket());
    expect(p.bucketCount).toBe(96);
    expect(p.bucketTotal).toBe(624);
  });

  it("carries the bucket's unit (a null unit would silently re-read as the metric default)", () => {
    expect(numericBucketPoint(bucket()).unit).toBe("mmol/L");
  });

  it("stamps a day bucket at midday and an hour bucket at its own hour", () => {
    expect(numericBucketPoint(bucket()).measured_at).toBe("2026-08-10T12:00:00.000Z");
    expect(numericBucketPoint(bucket({ grain: "hour", hour: 7 })).measured_at).toBe(
      "2026-08-10T07:00:00.000Z",
    );
    expect(numericBucketPoint(bucket({ grain: "hour", hour: 0 })).measured_at).toBe(
      "2026-08-10T00:00:00.000Z",
    );
  });

  it("gives each bucket its own id (a day AND its hours can be in flight)", () => {
    expect(numericBucketPoint(bucket()).id).not.toBe(
      numericBucketPoint(bucket({ grain: "hour", hour: 7 })).id,
    );
  });

  it("plots a cumulative metric's exact SUM, with no range band (a total has no spread)", () => {
    const p = numericBucketPoint(bucket({ metric_type: "steps", mean: 420, total: 10_500 }), true);
    expect(p.value).toBe(10_500);
    expect(p.bucketMin).toBeUndefined();
    expect(p.bucketMax).toBeUndefined();
  });

  it("pairs a blood-pressure bucket with the diastolic MEAN of the same bucket", () => {
    const p = numericBucketPoint(bucket({ metric_type: "blood_pressure", value2_mean: 78 }));
    expect(p.value2).toBe(78);
  });
});

describe("bucketWeightedMean", () => {
  const bucket = (count: number, mean: number, day: string): MeasurementDaily => ({
    member_id: "m1",
    metric_type: "blood_glucose",
    custom_metric: null,
    day,
    grain: "day",
    hour: -1,
    count,
    mean,
    min: mean,
    max: mean,
    first: mean,
    last: mean,
    total: count * mean,
    unit: "mmol/L",
    mixed_units: false,
    sources: ["device"],
  });

  it("is the mean of the READINGS, not of the bucket means", () => {
    // One CGM day (288 readings at 5.0) and one fingerprick day (2 readings at 12.0). The mean
    // of the two daily MEANS is 8.5 — a number no reading-weighted average could produce.
    const points = [bucket(288, 5, "2026-08-09"), bucket(2, 12, "2026-08-10")].map((b) =>
      numericBucketPoint(b),
    );
    expect(bucketWeightedMean(points)).toBeCloseTo((288 * 5 + 2 * 12) / 290, 10);
    const meanOfMeans = points.reduce((s, p) => s + p.value, 0) / points.length;
    expect(meanOfMeans).toBe(8.5);
  });

  it("equals the plain mean when every bucket holds the same number of readings", () => {
    const points = [bucket(96, 5, "2026-08-09"), bucket(96, 7, "2026-08-10")].map((b) =>
      numericBucketPoint(b),
    );
    expect(bucketWeightedMean(points)).toBeCloseTo(6, 10);
  });

  it("returns null when there is nothing to weight by (raw readings / empty)", () => {
    expect(bucketWeightedMean([])).toBeNull();
    expect(bucketToPoint(bucket(0, 0, "2026-08-10"))).toBeNull();
    expect(bucketWeightedMean([])).toBeNull();
    const raw = { ...numericBucketPoint(bucket(96, 5, "2026-08-10")) };
    delete raw.bucketCount;
    delete raw.bucketTotal;
    expect(bucketWeightedMean([raw])).toBeNull();
  });
});

// TWIN: Android TwinLogicTest.kt and iOS TwinLogicTests.swift pin the same boundaries and copy.
describe("sparse series", () => {
  it("pins the shared thresholds", () => {
    expect(SPARSE_READINGS).toBe(5);
    expect(RAW_PROMOTE_MAX_READINGS).toBe(1000);
  });

  it("counts readings across buckets, not buckets", () => {
    expect(bucketReadingCount([])).toBe(0);
    expect(bucketReadingCount([{ count: 1 }, { count: 288 }, { count: 3 }])).toBe(292);
  });

  it("promotes a bucketed window to raw only when it holds 1…1000 readings", () => {
    // Regression: one mood reading at 90D charted as "hourly mean · n = 1 hour".
    expect(shouldPromoteToRaw([{ count: 1 }])).toBe(true);
    expect(shouldPromoteToRaw([{ count: 600 }, { count: 400 }])).toBe(true);
    expect(shouldPromoteToRaw([{ count: 600 }, { count: 401 }])).toBe(false);
    // An empty window is empty either way — no second request.
    expect(shouldPromoteToRaw([])).toBe(false);
    expect(shouldPromoteToRaw([{ count: 0 }])).toBe(false);
  });

  it("nudges only while the known all-time total is below the sparse threshold", () => {
    expect(sparseNudge(null)).toBeNull();
    expect(sparseNudge(0)).toBeNull();
    expect(sparseNudge(1)).toBe("1 reading so far · log another to start a trend");
    expect(sparseNudge(3)).toBe("3 readings so far · statistics and patterns appear at 5");
    expect(sparseNudge(4)).toBe("4 readings so far · statistics and patterns appear at 5");
    expect(sparseNudge(5)).toBeNull();
  });
});

describe("nullable_bucket_is_a_gap_and_never_a_zero", () => {
  const missing: MeasurementDaily = {
    member_id: "m", metric_type: "blood_glucose", day: "2026-10-25", grain: "day", hour: -1,
    mixed_units: false, count: 0, n_total: 1, excluded_unconvertible: 1, unavailable_reason: "no_convertible_values",
    mean: null, min: null, max: null, first: null, last: null, total: null,
  };
  it("omits exclusion-only and mixed-custom numeric points", () => {
    expect(bucketToPoint(missing)).toBeNull();
    expect(bucketToPoint({...missing, count: 2, unavailable_reason: "mixed_custom_units"}, true)).toBeNull();
  });
  it("validates every emitted operand", () => {
    const good = {...missing, count: 2, unavailable_reason: null, mean: 5, min: 4, max: 6, total: 10};
    for (const key of ["mean", "min", "max", "total"] as const) {
      expect(bucketToPoint({...good, [key]: null})).toBeNull();
      expect(bucketToPoint({...good, [key]: NaN})).toBeNull();
    }
  });
  it("refuses an incomplete positive-count weighted total", () => {
    expect(bucketWeightedMean([{bucketCount: 2, bucketTotal: undefined} as BucketPoint])).toBeNull();
  });
});

// Interior UTC buckets plus exact edge slices.
// The same literal vectors run in Android TwinLogicTest.kt and iOS TwinLogicTests.swift.
describe("bucketPlan — the shared measurement_bucket_plans_v1 vectors", () => {
  const plans = bucketPlanVectors as {
    name: string; tz: string; sel: TimeRangeSel; now: string; grain: "day" | "hour";
    window: { startDate: string; endDate: string; start: string; end: string };
    plan: {
      start: string; end: string;
      edges: { day: string; hour: number; start: string; end: string }[];
      interior: { count: number; first: string; last: string };
    };
  }[];
  it.each(plans)("$name", (v) => {
    const win = clampMeasurementWindow(measurementFetchBounds(v.sel, v.tz, Date.parse(v.now)), BUCKET_MAX_DAYS);
    expect([win.startDate, win.endDate, win.startMs, win.endExclusiveMs]).toEqual([
      v.window.startDate, v.window.endDate, Date.parse(v.window.start), Date.parse(v.window.end),
    ]);
    expect(grainForSpan(win.calendarDays ?? Infinity)).toBe(v.grain);
    const plan = bucketPlan(win, v.grain);
    expect([plan.start, plan.end]).toEqual([v.plan.start, v.plan.end]);
    expect(plan.edges).toEqual(v.plan.edges.map((e) => ({
      day: e.day, hour: e.hour, startMs: Date.parse(e.start), endMs: Date.parse(e.end),
    })));
    // Every bucket the bucket plan's dates can return: only the ones the window holds whole survive.
    const step = v.grain === "hour" ? 3_600_000 : 86_400_000;
    const candidates: MeasurementDaily[] = [];
    for (let t = Date.parse(`${plan.start}T00:00:00Z`); t < Date.parse(`${plan.end}T00:00:00Z`) + 86_400_000; t += step) {
      const day = new Date(t).toISOString().slice(0, 10);
      candidates.push({ member_id: "m", metric_type: "heart_rate", day, grain: v.grain,
        hour: v.grain === "hour" ? new Date(t).getUTCHours() : -1, count: 1, mixed_units: false });
    }
    const interior = candidates.filter((d) => bucketWithin(d, win));
    const startOf = (d: MeasurementDaily) => Date.parse(`${d.day}T${String(Math.max(d.hour, 0)).padStart(2, "0")}:00:00Z`);
    expect(interior).toHaveLength(v.plan.interior.count);
    expect(startOf(interior[0])).toBe(Date.parse(v.plan.interior.first));
    expect(startOf(interior[interior.length - 1])).toBe(Date.parse(v.plan.interior.last));
    // Interior + edges tile the window exactly: no instant is counted twice or dropped.
    const covered = interior.length * step + plan.edges.reduce((n, e) => n + e.endMs - e.startMs, 0);
    expect(covered).toBe(win.endExclusiveMs - win.startMs);
  });
});

describe("edge buckets", () => {
  const edge = { day: "2025-10-16", hour: -1, startMs: Date.parse("2025-10-16T18:15:00Z"), endMs: Date.parse("2025-10-17T00:00:00Z") };
  const win = { startMs: edge.startMs, endExclusiveMs: Date.parse("2026-10-16T18:15:00Z") };
  const summary = {
    member_id: "m", metric_type: "blood_pressure", custom_metric: null, unit: "mmHg", mixed_units: false,
    n: 4, n_total: 5, excluded_unconvertible: 1, mean: 120, min: 110, max: 130, first: 112, last: 128,
    value2: { n: 4, mean: 80, min: 70, max: 90, first: 72, last: 88 }, start: null, end: null,
  } as unknown as SeriesSummary;

  it("maps a slice summary to the slice's own bucket, exactly", () => {
    const b = edgeBucket(summary, edge, "day");
    expect(b).toMatchObject({ day: "2025-10-16", grain: "day", hour: -1, count: 4, n_total: 5,
      excluded_unconvertible: 1, mean: 120, min: 110, max: 130, total: 480, unit: "mmHg",
      value2_mean: 80, value2_min: 70, value2_max: 90 });
  });

  it("takes a cumulative slice's exact total from daily_totals", () => {
    const steps = { ...summary, metric_type: "steps", mean: 333.3333333333333, n: 3, daily_totals: { total: 1000 } } as unknown as SeriesSummary;
    expect(edgeBucket(steps, edge, "day").total).toBe(1000);
  });

  it("stamps an edge bucket inside its slice, and never moves a whole bucket", () => {
    const point = bucketToPoint(edgeBucket(summary, edge, "day"), false, win);
    expect(point?.measured_at).toBe("2025-10-16T18:15:00.000Z");
    const whole = bucketToPoint({ ...edgeBucket(summary, edge, "day"), day: "2026-01-10" }, false, win);
    expect(whole?.measured_at).toBe("2026-01-10T12:00:00.000Z");
    const last = bucketToPoint({ ...edgeBucket(summary, edge, "day"), day: "2026-10-17" }, false,
      { startMs: win.startMs, endExclusiveMs: Date.parse("2026-10-17T04:00:00Z") });
    expect(last?.measured_at).toBe("2026-10-17T03:59:59.999Z");
  });

  it("windowBuckets drops partial cached buckets and orders the edges in", () => {
    const cached = (day: string) => ({ member_id: "m", metric_type: "heart_rate" as const, day, grain: "day", hour: -1, count: 9, mixed_units: false });
    const days = windowBuckets([cached("2026-10-16"), cached("2026-01-10"), cached("2025-10-16")], win,
      [edgeBucket(summary, edge, "day")]);
    expect(days.map((d) => [d.day, d.count])).toEqual([["2025-10-16", 4], ["2026-01-10", 9]]);
  });
});
