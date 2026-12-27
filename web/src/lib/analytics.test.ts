import { describe, expect, it } from "vitest";
import {
  alignByDay,
  analyticsTier,
  analyticsTierCount,
  analyzeSeries,
  sparseStatsHint,
  ADULT_BMI_MIN_AGE,
  BMI_CHILD_NOTE,
  bmiCategory,
  bpBelowStage1Pct,
  bpCategory,
  bpFigures,
  bpMeanSufficient,
  bpRangeCaption,
  bpRangeDistribution,
  briCategory,
  isKnownMinor,
  diastolicSeries,
  correlationLabel,
  dailySeriesMap,
  dayOfWeekAverages,
  extremeAverageNote,
  extremeReadings,
  fencesFromQuartiles,
  hasBespokeInsight,
  histogram,
  histogramFromSummary,
  offAxisCaption,
  partOfDayFromSummary,
  weekdayFromSummary,
  partOfDayAverages,
  pctInRange,
  pearson,
  rangeDistribution,
  rosendaalTTR,
  seriesValues,
  whrCategory,
  whtrCategory,
} from "./analytics";
import { ageInYears } from "./age";
import type { Measurement } from "./types";

// Twin of Android ui/Analytics.kt rosendaalTTR — keep the cases in sync.

const DAY = 86_400_000;
const t0 = new Date("2026-01-01T00:00:00").getTime();

function inr(daysFromStart: number, value: number): Measurement {
  return {
    id: `m${daysFromStart}`,
    member_id: "p1",
    metric_type: "inr",
    unit: null,
    measured_at: new Date(t0 + daysFromStart * DAY).toISOString(),
    value,
    value2: null,
    notes: null,
    source: "home_test",
    source_id: null,
    source_label: null,
    custom_metric: null,
  };
}

// TWIN: Android TwinLogicTest.kt / iOS TwinLogicTests.swift pin the same tier boundaries.
describe("analyticsTier", () => {
  it("hides the panel below two readings, trims it below five, shows it all from five", () => {
    expect(analyticsTier(0)).toBe("hidden");
    expect(analyticsTier(1)).toBe("hidden");
    expect(analyticsTier(2)).toBe("sparse");
    expect(analyticsTier(4)).toBe("sparse");
    expect(analyticsTier(5)).toBe("full");
  });

  it("counts readings — preferring the server's count over a possibly-decimated payload", () => {
    const three = analyzeSeries([inr(0, 2.5), inr(1, 2.6), inr(2, 2.7)], false);
    expect(analyticsTierCount(three)).toBe(3);
    expect(analyticsTierCount(three, 40)).toBe(40);
    expect(analyticsTierCount(null)).toBe(0);
  });

  it("counts DAYS for a cumulative metric — five water readings on one day are one day", () => {
    const sameDay = [0, 1, 2, 3, 4].map((h) => ({
      ...inr(0, 250),
      id: `w${h}`,
      metric_type: "other" as const,
      custom_metric: "water",
      measured_at: new Date(t0 + h * 3_600_000).toISOString(),
    }));
    const stats = analyzeSeries(sameDay, true);
    expect(analyticsTierCount(stats, 5)).toBe(1);
    expect(analyticsTier(analyticsTierCount(stats, 5))).toBe("hidden");
  });

  it("says what unlocks the rest, in the unit the tier counts", () => {
    expect(sparseStatsHint(false)).toBe(
      "Median, spread and patterns appear once there are 5 readings in this window.",
    );
    expect(sparseStatsHint(true)).toBe(
      "Spread and patterns appear once there are 5 days in this window.",
    );
  });
});

describe("rosendaalTTR (time in therapeutic range, linear interpolation)", () => {
  it("returns null with fewer than 2 points", () => {
    expect(rosendaalTTR([], 2, 3)).toBeNull();
    expect(rosendaalTTR([inr(0, 2.5)], 2, 3)).toBeNull();
  });

  it("is 100% when every value sits inside the band", () => {
    const r = rosendaalTTR([inr(0, 2.2), inr(7, 2.8), inr(14, 2.4)], 2, 3);
    expect(r).toEqual({ pct: 100, days: 14 });
  });

  it("is 0% when the whole series sits outside the band", () => {
    const r = rosendaalTTR([inr(0, 1.2), inr(10, 1.5)], 2, 3);
    expect(r).toEqual({ pct: 0, days: 10 });
  });

  it("interpolates a band crossing linearly", () => {
    // 1.0 → 3.0 over 10 days: in [2,3] from day 5 to day 10 → 50%.
    const r = rosendaalTTR([inr(0, 1.0), inr(10, 3.0)], 2, 3);
    expect(r).toEqual({ pct: 50, days: 10 });
  });

  it("handles a segment passing straight through the band", () => {
    // 1.0 → 4.0 over 12 days crosses 2 at day 4 and 3 at day 8 → 4/12 ≈ 33%.
    const r = rosendaalTTR([inr(0, 1.0), inr(12, 4.0)], 2, 3);
    expect(r).toEqual({ pct: 33, days: 12 });
  });

  it("excludes segments with a gap beyond the interpolation cap", () => {
    // The 100-day out-of-range gap is dropped entirely; only the two 7-day
    // in-range segments count.
    const r = rosendaalTTR([inr(0, 2.5), inr(7, 2.5), inr(107, 1.0), inr(114, 2.5)], 2, 3);
    expect(r?.days).toBe(14);
    // First segment fully in range; the last (1.0 → 2.5 over 7 days) is partial.
    expect(r!.pct).toBeGreaterThan(50);
    expect(r!.pct).toBeLessThan(100);
  });

  it("returns null when every segment exceeds the gap cap", () => {
    expect(rosendaalTTR([inr(0, 2.5), inr(100, 2.5)], 2, 3)).toBeNull();
  });

  it("skips null-valued points and out-of-order times, and equal-value in-band segments count", () => {
    // Equal consecutive values inside the band → full segment in range.
    const r = rosendaalTTR([inr(0, 2.5), inr(4, 2.5)], 2, 3);
    expect(r).toEqual({ pct: 100, days: 4 });
  });

  it("equal consecutive values outside the band contribute zero in-range time", () => {
    const r = rosendaalTTR([inr(0, 1.5), inr(4, 1.5)], 2, 3);
    expect(r).toEqual({ pct: 0, days: 4 });
  });
});

// ---- helpers for the generic-series tests --------------------------------------

function meas(measuredAt: string, value: number | null): Measurement {
  return {
    id: `x-${measuredAt}-${value}`,
    member_id: "p1",
    metric_type: "weight",
    unit: null,
    measured_at: measuredAt,
    value, canonical_value:value,canonical_value2:null,canonical_unit:"kg",canonical_status:"ready",canonical_version:1,
    value2: null,
    notes: null,
    source: "manual",
    source_id: null,
    source_label: null,
    custom_metric: null,
  } as Measurement;
}

describe("analyzeSeries (raw)", () => {
  it("returns null for an empty series", () => {
    expect(analyzeSeries([], false)).toBeNull();
  });

  it("computes stats and sorts by time (unsorted input)", () => {
    const s = analyzeSeries(
      [
        meas("2026-01-03T10:00:00Z", 3),
        meas("2026-01-01T10:00:00Z", 1),
        meas("2026-01-02T10:00:00Z", 2),
      ],
      false,
    );
    expect(s).not.toBeNull();
    expect(s!.count).toBe(3);
    expect(s!.min).toBe(1);
    expect(s!.max).toBe(3);
    expect(s!.mean).toBeCloseTo(2, 10);
    expect(s!.median).toBeCloseTo(2, 10);
    expect(s!.latest).toBe(3);
    expect(s!.latestAt).toBe("2026-01-03T10:00:00Z");
    expect(s!.firstAt).toBe("2026-01-01T10:00:00Z");
    expect(s!.lastAt).toBe("2026-01-03T10:00:00Z");
    expect(s!.cumulative).toBe(false);
    // < 4 points → trend null.
    expect(s!.trend).toBeNull();
    // single-observation stdDev uses n-1; with 3 points cv is defined.
    expect(s!.cv).not.toBeNull();
  });

  it("trend is positive when the newer half is higher", () => {
    const s = analyzeSeries(
      [
        meas("2026-01-01T00:00:00Z", 1),
        meas("2026-01-02T00:00:00Z", 1),
        meas("2026-01-03T00:00:00Z", 5),
        meas("2026-01-04T00:00:00Z", 5),
      ],
      false,
    );
    expect(s!.trend).toBeGreaterThan(0);
    expect(s!.trend).toBeCloseTo(4, 10);
  });

  it("single reading: stdDev 0, cv 0, latest set", () => {
    const s = analyzeSeries([meas("2026-01-01T00:00:00Z", 7)], false)!;
    expect(s.count).toBe(1);
    expect(s.stdDev).toBe(0);
    expect(s.mean).toBe(7);
    expect(s.cv).toBe(0);
    expect(s.latest).toBe(7);
  });

  it("cv is null when mean is zero", () => {
    const s = analyzeSeries(
      [meas("2026-01-01T00:00:00Z", -1), meas("2026-01-02T00:00:00Z", 1)],
      false,
    )!;
    expect(s.mean).toBe(0);
    expect(s.cv).toBeNull();
  });

  it("drops null values from raw stats but keeps latest as null when latest reading is null", () => {
    const s = analyzeSeries(
      [meas("2026-01-01T00:00:00Z", 2), meas("2026-01-02T00:00:00Z", null)],
      false,
    )!;
    expect(s.count).toBe(1);
    expect(s.latest).toBeNull();
  });
});

describe("analyzeSeries (cumulative)", () => {
  it("collapses to daily totals and reports best day", () => {
    const s = analyzeSeries(
      [
        meas("2026-01-01T08:00:00", 1000),
        meas("2026-01-01T20:00:00", 500),
        meas("2026-01-02T08:00:00", 3000),
      ],
      true,
    )!;
    expect(s.cumulative).toBe(true);
    expect(s.count).toBe(2);
    expect(s.total).toBe(4500);
    expect(s.latest).toBe(3000);
    expect(s.bestDay!.total).toBe(3000);
    expect(s.daysLogged).toBe(2);
    expect(s.dailyMean).toBeCloseTo(2250, 10);
    expect(s.min).toBe(1500);
    expect(s.max).toBe(3000);
  });

  it("cv null when the cumulative mean is zero", () => {
    const s = analyzeSeries(
      [meas("2026-01-01T08:00:00", 0), meas("2026-01-02T08:00:00", 0)],
      true,
    )!;
    expect(s.total).toBe(0);
    expect(s.cv).toBeNull();
  });
});

describe("pctInRange", () => {
  const series = [
    meas("2026-01-01T00:00:00Z", 1),
    meas("2026-01-02T00:00:00Z", 5),
    meas("2026-01-03T00:00:00Z", 10),
    meas("2026-01-04T00:00:00Z", null),
  ];

  it("returns null when no band given", () => {
    expect(pctInRange(series, null, null)).toBeNull();
    expect(pctInRange(series, undefined, undefined)).toBeNull();
  });

  it("returns null when no numeric values", () => {
    expect(pctInRange([meas("2026-01-01T00:00:00Z", null)], 0, 10)).toBeNull();
  });

  it("low-only band counts values >= low", () => {
    expect(pctInRange(series, 5, null)).toBe(67); // 5 and 10 of 3 numeric
  });

  it("high-only band counts values <= high", () => {
    expect(pctInRange(series, null, 5)).toBe(67); // 1 and 5 of 3
  });

  it("both bounds inclusive at boundaries", () => {
    expect(pctInRange(series, 1, 10)).toBe(100);
    expect(pctInRange(series, 2, 9)).toBe(33);
  });
});

describe("seriesValues", () => {
  it("raw returns non-null values only", () => {
    expect(
      seriesValues(
        [meas("2026-01-01T00:00:00Z", 3), meas("2026-01-02T00:00:00Z", null)],
        false,
      ),
    ).toEqual([3]);
  });

  it("cumulative sums per calendar day", () => {
    const out = seriesValues(
      [
        meas("2026-01-01T08:00:00", 100),
        meas("2026-01-01T18:00:00", 200),
        meas("2026-01-02T08:00:00", 50),
      ],
      true,
    );
    expect(out.sort((a, b) => a - b)).toEqual([50, 300]);
  });
});

describe("histogram", () => {
  it("returns [] for fewer than 3 values", () => {
    expect(histogram([1, 2])).toEqual([]);
  });

  it("single bucket when all values identical", () => {
    expect(histogram([5, 5, 5])).toEqual([{ x0: 5, x1: 5, count: 3 }]);
  });

  it("distributes values across buckets, max goes to last bin", () => {
    const h = histogram([0, 5, 10], 10);
    expect(h.length).toBe(10);
    const total = h.reduce((s, b) => s + b.count, 0);
    expect(total).toBe(3);
    expect(h[0].x0).toBe(0);
    expect(h[h.length - 1].x1).toBe(10);
    expect(h[h.length - 1].count).toBe(1); // the max (10) clamped into last bin
    expect(h[0].count).toBe(1); // the min (0)
  });
});

describe("rangeDistribution", () => {
  it("null with no band or no values", () => {
    expect(rangeDistribution([1, 2, 3], null, null)).toBeNull();
    expect(rangeDistribution([], 1, 2)).toBeNull();
  });

  it("splits below/within/above (both bounds)", () => {
    const d = rangeDistribution([1, 2, 3, 4, 5], 2, 4)!;
    expect(d.below).toBe(20); // 1
    expect(d.within).toBe(60); // 2,3,4
    expect(d.above).toBe(20); // 5
  });

  it("low-only: nothing above", () => {
    const d = rangeDistribution([1, 2, 3], 2, null)!;
    expect(d.below).toBe(33);
    expect(d.above).toBe(0);
    expect(d.within).toBe(67);
  });

  it("high-only: nothing below", () => {
    const d = rangeDistribution([1, 2, 3], null, 2)!;
    expect(d.below).toBe(0);
    expect(d.above).toBe(33);
    expect(d.within).toBe(67);
  });
});

describe("partOfDayAverages", () => {
  it("buckets by 6-hour part of day and skips nulls", () => {
    const b = partOfDayAverages([
      meas("2026-01-01T02:00:00", 10), // Night
      meas("2026-01-01T08:00:00", 20), // Morning
      meas("2026-01-01T14:00:00", 30), // Afternoon
      meas("2026-01-01T20:00:00", 40), // Evening
      meas("2026-01-01T21:00:00", null), // skipped
    ]);
    expect(b.map((x) => x.label)).toEqual(["Night", "Morning", "Afternoon", "Evening"]);
    expect(b[0].mean).toBe(10);
    expect(b[3].mean).toBe(40);
    expect(b[3].count).toBe(1);
  });

  it("empty buckets report mean 0", () => {
    const b = partOfDayAverages([meas("2026-01-01T08:00:00", 20)]);
    expect(b[0].mean).toBe(0);
    expect(b[0].count).toBe(0);
    expect(b[1].mean).toBe(20);
  });
});

describe("dayOfWeekAverages", () => {
  it("raw averages each day's mean by weekday", () => {
    // 2026-01-05 is a Monday.
    const b = dayOfWeekAverages(
      [
        meas("2026-01-05T08:00:00", 10),
        meas("2026-01-05T20:00:00", 20), // Monday mean = 15
        meas("2026-01-06T08:00:00", 100), // Tuesday
      ],
      false,
    );
    expect(b[0].label).toBe("Mon");
    expect(b[0].mean).toBe(15);
    expect(b[1].mean).toBe(100);
    expect(b[2].count).toBe(0); // Wed empty
  });

  it("cumulative sums the day's total per weekday and skips nulls", () => {
    const b = dayOfWeekAverages(
      [
        meas("2026-01-05T08:00:00", 10),
        meas("2026-01-05T20:00:00", 20), // Monday total = 30
        meas("2026-01-05T22:00:00", null), // skipped
      ],
      true,
    );
    expect(b[0].mean).toBe(30);
  });
});

describe("bpCategory", () => {
  it("classifies each band and boundary", () => {
    expect(bpCategory(185, 70).label).toBe("Hypertensive crisis");
    expect(bpCategory(100, 125).label).toBe("Hypertensive crisis");
    expect(bpCategory(145, 70).label).toBe("Stage 2 hypertension");
    expect(bpCategory(100, 95).label).toBe("Stage 2 hypertension");
    expect(bpCategory(135, 70).label).toBe("Stage 1 hypertension");
    expect(bpCategory(100, 85).label).toBe("Stage 1 hypertension");
    expect(bpCategory(125, 70).label).toBe("Elevated");
    expect(bpCategory(110, 70).label).toBe("Normal");
    expect(bpCategory(110, 70).tone).toBe("text-success");
  });
});

// ---- Blood pressure as a paired series ------------------------------------------
// TWIN: Android TwinLogicTest.kt / iOS TwinLogicTests.swift pin the same vectors.

/** One BP reading `day` days after t0 — oldest first when `day` rises. */
function bpAt(day: number, sys: number, dia: number | null): Measurement {
  return {
    ...inr(day, sys),
    id: `bp${day}`,
    metric_type: "blood_pressure",
    unit: "mmHg",
    value2: dia,
    source: "manual",
  };
}
const bpSeries = (pairs: [number, number | null][]) => pairs.map(([s, d], i) => bpAt(i, s, d));

const VEC_V1 = bpSeries([
  [118, 72],
  [132, 88],
  [121, 79],
  [128, 84],
  [120, 80],
]);
const BANDS = { low: 90, high: 120, value2Low: 60, value2High: 80 };

describe("diastolicSeries", () => {
  it("turns the diastolic half into its own single-value series and drops readings without one", () => {
    const out = diastolicSeries(bpSeries([[118, 72], [125, null], [131, 84]]));
    expect(out.map((m) => m.value)).toEqual([72, 84]);
    expect(out.every((m) => m.value2 === null)).toBe(true);
    // Everything else rides along — the time is what the pattern breakdowns bucket on.
    expect(out.map((m) => m.id)).toEqual(["bp0", "bp2"]);
    expect(out[1].measured_at).toBe(bpAt(2, 0, null).measured_at);
  });
});

describe("bpFigures", () => {
  it("the newest pair, whole-mmHg means and per-component extremes", () => {
    expect(bpFigures(VEC_V1)).toEqual({
      latestSys: 120,
      latestDia: 80,
      meanSys: 124, // 123.8
      meanDia: 81, // 80.6
      minSys: 118,
      maxSys: 132,
      minDia: 72,
      maxDia: 88,
    });
  });

  it("finds the newest reading by time, not by position", () => {
    const f = bpFigures([VEC_V1[4], VEC_V1[0], VEC_V1[2], VEC_V1[1], VEC_V1[3]])!;
    expect([f.latestSys, f.latestDia]).toEqual([120, 80]);
  });

  it("averages each component over the readings that have it", () => {
    const f = bpFigures(bpSeries([[118, 76], [125, null], [131, 84]]))!;
    expect([f.latestSys, f.latestDia]).toEqual([131, 84]);
    expect([f.meanSys, f.meanDia]).toEqual([125, 80]); // 124.67, 80
    expect([f.minSys, f.minDia, f.maxSys, f.maxDia]).toEqual([118, 76, 131, 84]);
  });

  it("never pairs the newest systolic with an older diastolic", () => {
    const f = bpFigures(bpSeries([[118, 76], [131, 84], [125, null]]))!;
    expect(f.latestSys).toBe(125);
    expect(f.latestDia).toBeNull();
  });

  it("keeps input order between readings taken at the same moment", () => {
    const same = [bpAt(0, 120, 80), { ...bpAt(0, 125, 85), id: "later" }];
    expect(bpFigures(same)!.latestSys).toBe(125);
  });

  it("rounds half up, never truncates", () => {
    expect(bpFigures(bpSeries([[119, 79], [120, 79]]))!.meanSys).toBe(120); // 119.5
  });

  it("is null without a single diastolic, or without readings", () => {
    expect(bpFigures(bpSeries([[118, null], [125, null]]))).toBeNull();
    expect(bpFigures([])).toBeNull();
  });
});

describe("bpBelowStage1Pct", () => {
  it("pairs each reading's own values — a missing diastolic no longer shifts the pairing", () => {
    // 118/76 and 124/79 are below; 131/84 and 126/82 are not; 120/— has no pair and doesn't
    // count at all. The old index-paired filter read 126 against an absent diastolic (as 0) and
    // 120 against 82, and reported 60.
    const s = bpSeries([[118, 76], [124, 79], [131, 84], [120, null], [126, 82]]);
    expect(bpBelowStage1Pct(s)).toBe(50);
  });

  it("rounding: 2 of 5, and 2 of 3 rounds to 67", () => {
    expect(bpBelowStage1Pct(VEC_V1)).toBe(40);
    expect(bpBelowStage1Pct(bpSeries([[118, 76], [124, 79], [131, 84]]))).toBe(67);
  });

  it("uses strict cut-offs: 129/79 is below, 130/79 and 129/80 are not", () => {
    expect(bpBelowStage1Pct([bpAt(0, 129, 79)])).toBe(100);
    expect(bpBelowStage1Pct([bpAt(0, 130, 79)])).toBe(0);
    expect(bpBelowStage1Pct([bpAt(0, 129, 80)])).toBe(0);
  });

  it("counts exactly the readings bpCategory calls Normal or Elevated", () => {
    for (const sys of [100, 119, 120, 129, 130, 139, 140, 179, 180]) {
      for (const dia of [60, 79, 80, 89, 90, 119, 120]) {
        const below = ["Normal", "Elevated"].includes(bpCategory(sys, dia).label);
        expect(bpBelowStage1Pct([bpAt(0, sys, dia)])).toBe(below ? 100 : 0);
      }
    }
  });

  it("is null when no reading has both values", () => {
    expect(bpBelowStage1Pct(bpSeries([[118, null], [125, null]]))).toBeNull();
    expect(bpBelowStage1Pct([])).toBeNull();
  });
});

describe("bpRangeDistribution", () => {
  it("judges each reading on both bands: above if either is above, below if either is below", () => {
    // 118/95 above (diastolic) · 110/70 within · 125/75 above · 85/70 below · 100/65 within
    const s = bpSeries([[118, 95], [110, 70], [125, 75], [85, 70], [100, 65]]);
    expect(bpRangeDistribution(s, BANDS)).toEqual({ below: 20, within: 40, above: 40 });
    expect(bpRangeDistribution(VEC_V1, BANDS)).toEqual({ below: 0, within: 40, above: 60 });
  });

  it("lets high win a split", () => {
    expect(bpRangeDistribution([bpAt(0, 85, 95)], BANDS)).toEqual({ below: 0, within: 0, above: 100 });
    // 118/95 above · 85/70 below · 130/55 above · 110/55 below · 110/70 within
    const s = bpSeries([[118, 95], [85, 70], [130, 55], [110, 55], [110, 70]]);
    expect(bpRangeDistribution(s, BANDS)).toEqual({ below: 40, within: 20, above: 40 });
  });

  it("withholds a normal paired share without the diastolic partner", () => {
    expect(bpRangeDistribution([bpAt(0, 110, null)], BANDS)).toBeNull();
    expect(bpRangeDistribution([bpAt(0, 125, null)], BANDS)).toBeNull();
  });

  it("uses only complete pairs as the distribution denominator", () => {
    // ↔ Python summary policy / Android TwinLogicTest / iOS TwinLogicTests.
    const paired = Array.from({ length: 100 }, (_, i) => bpAt(i, 110, 70));
    expect(bpRangeDistribution([...paired, bpAt(100, 110, null)], BANDS)).toEqual({ below: 0, within: 100, above: 0 });
    expect(bpRangeDistribution([...paired, bpAt(100, 125, null)], BANDS)).toEqual({ below: 0, within: 100, above: 0 });
  });

  // User-owned ranges (backend B3): a paired verdict needs BOTH pairs of the person's range, so a
  // systolic-only range cannot call 110/95 "within" — there is no distribution to draw.
  it("gives no distribution when there is no diastolic band (never a false 'within')", () => {
    const sysOnly = { low: 90, high: 120, value2Low: null, value2High: null };
    expect(bpRangeDistribution([bpAt(0, 110, 95)], sysOnly)).toBeNull();
  });

  it("is null without a systolic band or without readings", () => {
    expect(bpRangeDistribution(VEC_V1, { low: null, high: null, value2Low: 60, value2High: 80 })).toBeNull();
    expect(bpRangeDistribution([], BANDS)).toBeNull();
  });
});

it("requires five readings of each BP component for a mean verdict", () => {
  // ↔ Python summary policy / Android TwinLogicTest / iOS TwinLogicTests.
  for (const count of [0, 1, 4]) {
    expect(bpMeanSufficient(5, count)).toBe(false);
    expect(bpMeanSufficient(count, 5)).toBe(false);
  }
  expect(bpMeanSufficient(5, 5)).toBe(true);
});

describe("bpRangeCaption", () => {
  it("names both bands and the either-value rule", () => {
    expect(bpRangeCaption(90, 120, 60, 80, "mmHg")).toBe(
      "Systolic 90–120 · diastolic 60–80 mmHg. A reading counts as above or below if either value is.",
    );
  });

  it("drops the parts it has no value for, and keeps one decimal off whole numbers", () => {
    expect(bpRangeCaption(90, 120, null, null, "mmHg")).toBe(
      "Systolic 90–120 mmHg. A reading counts as above or below if either value is.",
    );
    expect(bpRangeCaption(90, 120, 60, 80, "")).toBe(
      "Systolic 90–120 · diastolic 60–80. A reading counts as above or below if either value is.",
    );
    expect(bpRangeCaption(92.5, 120, 60, 85.5, "mmHg")).toBe(
      "Systolic 92.5–120 · diastolic 60–85.5 mmHg. A reading counts as above or below if either value is.",
    );
  });

  it("is null without both systolic limits", () => {
    expect(bpRangeCaption(null, 120, 60, 80, "mmHg")).toBeNull();
    expect(bpRangeCaption(90, null, 60, 80, "mmHg")).toBeNull();
  });
});

describe("bmiCategory", () => {
  // The labels are byte-identical on all three clients. Same vectors as Android
  // TwinLogicTest `bmi_category_labels_match_web` / iOS TwinLogicTests `testBmiCategoryLabelsMatchWeb`.
  it("classifies each band and boundary", () => {
    expect(bmiCategory(18)?.label).toBe("Underweight");
    expect(bmiCategory(18.5)?.label).toBe("Healthy weight");
    expect(bmiCategory(24.9)?.label).toBe("Healthy weight");
    expect(bmiCategory(25)?.label).toBe("Overweight");
    expect(bmiCategory(29.9)?.label).toBe("Overweight");
    expect(bmiCategory(30)?.label).toBe("Obese");
  });

  // Adult cut-points only for adults. Same vectors as Android TwinLogicTest /
  // iOS TwinLogicTests (`bmiCategory`).
  it("gives no adult category to a known child, and keeps it for an adult or unknown age", () => {
    expect(ADULT_BMI_MIN_AGE).toBe(18);
    expect(BMI_CHILD_NOTE).toBe("Adult BMI bands don't apply under 18 — see Growth for centiles");
    expect(bmiCategory(16, 4)).toBeNull();
    expect(bmiCategory(16, 40)?.label).toBe("Underweight");
    expect(bmiCategory(16)?.label).toBe("Underweight");
    expect(bmiCategory(16, null)?.label).toBe("Underweight");
    expect(bmiCategory(16, 17)).toBeNull();
    expect(bmiCategory(16, 18)?.label).toBe("Underweight");
    expect(bmiCategory(31, 0)).toBeNull();
    expect(bmiCategory(31, 18)?.label).toBe("Obese");
  });

  // A deceased child is measured at death (`ageInYears`), so the note stays — never today's
  // age and an adult category. Same vectors as Android/iOS `memberAgeYears` in TwinLogicTest(s).
  it("gates a deceased child's BMI on their age at death", () => {
    const today = "2026-12-01";
    const child = ageInYears({ birth_date: "1995-06-01", is_deceased: true, deceased_on: "2000-05-01" }, today)?.years;
    expect(child).toBe(4);
    expect(bmiCategory(16, child)).toBeNull();
    expect(ageInYears({ birth_year: 1938, is_deceased: true, deceased_on: "2020-05-01" }, today)?.years).toBe(82);
    expect(ageInYears({ birth_date: "1938-06-10", is_deceased: true, deceased_on: "2020-05-01" }, today)?.years).toBe(81);
    expect(ageInYears({ birth_year: 1938, is_deceased: true, deceased_on: null }, today)).toBeNull();
    // A death recorded before the birth is no age, never a negative one (the native twins too).
    expect(ageInYears({ birth_date: "2000-06-10", is_deceased: true, deceased_on: "2000-05-01" }, today)).toBeNull();
    expect(ageInYears({ birth_year: 2001, is_deceased: true, deceased_on: "2000-05-01" }, today)).toBeNull();
  });
});

describe("whtrCategory", () => {
  it("classifies each band", () => {
    expect(whtrCategory(0.39)?.label).toBe("Lean");
    expect(whtrCategory(0.4)?.label).toBe("Healthy");
    expect(whtrCategory(0.5)?.label).toBe("Increased risk");
    expect(whtrCategory(0.6)?.label).toBe("High risk");
  });
});

describe("whrCategory", () => {
  it("uses female cutoff", () => {
    expect(whrCategory(0.84, "female")?.label).toBe("Healthy");
    expect(whrCategory(0.85, "female")?.label).toBe("Abdominal obesity");
    expect(whrCategory(0.94, "female")?.label).toBe("Abdominal obesity");
    expect(whrCategory(0.95, "female")?.label).toBe("High risk");
  });

  it("uses male/default cutoff for non-female and null sex", () => {
    expect(whrCategory(0.89, "male")?.label).toBe("Healthy");
    expect(whrCategory(0.9, "male")?.label).toBe("Abdominal obesity");
    expect(whrCategory(1.01, null)?.label).toBe("High risk");
    expect(whrCategory(0.89, undefined)?.label).toBe("Healthy");
  });
});

// Same vectors as iOS TwinLogicTests `testAKnownMinorIsUnder18ByEitherBirthField`.
describe("isKnownMinor", () => {
  const day = "2026-07-01";
  it.each([
    [{ birth_date: "2008-07-01", birth_year: 2008 }, false],
    [{ birth_date: "2008-07-02", birth_year: 2008 }, true],
    [{ birth_year: 2009 }, true],
    [{ birth_year: 2008 }, false],
    [{ birth_date: "1988-07-02", birth_year: 2016 }, true],
    [{}, false],
    [{ birth_date: "1980-01-01", birth_year: 1980, is_deceased: true, deceased_on: "1990-01-01" }, true],
    [{ birth_date: "2016-01-01", birth_year: 2016, is_deceased: true }, true],
  ])("%o is %s", (person, minor) => expect(isKnownMinor(person, day)).toBe(minor));
});

// Same vectors as Android/iOS TwinLogicTest "body shape categories are adult only".
describe("body-shape categories", () => {
  it.each([0, 4, 17])("gives a known child of %i none", (age) => {
    expect(whtrCategory(0.55, age)).toBeNull();
    expect(whrCategory(0.95, "female", age)).toBeNull();
    expect(briCategory(3, age)).toBeNull();
  });
  it.each([18, 40, null])("keeps the adult category at age %s", (age) => {
    expect(whtrCategory(0.55, age)?.label).toBe("Increased risk");
    expect(whrCategory(0.95, "female", age)?.label).toBe("High risk");
    expect(briCategory(3, age)?.label).toBe("Very lean");
  });
});

describe("briCategory", () => {
  it("classifies each band", () => {
    expect(briCategory(3)?.label).toBe("Very lean");
    expect(briCategory(3.41)?.label).toBe("Healthy");
    expect(briCategory(5.46)?.label).toBe("Elevated");
    expect(briCategory(6.91)?.label).toBe("High");
  });
});

describe("pearson", () => {
  it("null with fewer than 3 pairs", () => {
    expect(pearson([1, 2], [1, 2])).toBeNull();
  });

  it("null on zero variance in either side", () => {
    expect(pearson([1, 1, 1], [1, 2, 3])).toBeNull();
    expect(pearson([1, 2, 3], [5, 5, 5])).toBeNull();
  });

  it("perfect positive correlation is 1", () => {
    expect(pearson([1, 2, 3], [2, 4, 6])).toBeCloseTo(1, 10);
  });

  it("perfect negative correlation is -1", () => {
    expect(pearson([1, 2, 3], [6, 4, 2])).toBeCloseTo(-1, 10);
  });

  it("truncates to the shorter length", () => {
    // Only first 3 pairs used; extra element ignored.
    const r = pearson([1, 2, 3, 100], [2, 4, 6]);
    expect(r).toBeCloseTo(1, 10);
  });
});

describe("dailySeriesMap", () => {
  it("raw: mean per day; skips nulls", () => {
    const m = dailySeriesMap([
      meas("2026-01-01T08:00:00Z", 10),
      meas("2026-01-01T20:00:00Z", 30),
      meas("2026-01-01T21:00:00Z", null),
      meas("2026-01-02T08:00:00Z", 5),
    ]);
    expect(m.get("2026-01-01")).toBe(20);
    expect(m.get("2026-01-02")).toBe(5);
  });

  it("cumulative: sum per day", () => {
    const m = dailySeriesMap(
      [meas("2026-01-01T08:00:00Z", 10), meas("2026-01-01T20:00:00Z", 30)],
      true,
    );
    expect(m.get("2026-01-01")).toBe(40);
  });
});

describe("alignByDay", () => {
  it("pairs only shared days", () => {
    const a = new Map([
      ["d1", 1],
      ["d2", 2],
      ["d3", 3],
    ]);
    const b = new Map([
      ["d2", 20],
      ["d3", 30],
      ["d4", 40],
    ]);
    const { xs, ys, n } = alignByDay(a, b);
    expect(n).toBe(2);
    expect(xs).toEqual([2, 3]);
    expect(ys).toEqual([20, 30]);
  });

  it("empty when no overlap", () => {
    expect(alignByDay(new Map([["a", 1]]), new Map([["b", 2]]))).toEqual({
      xs: [],
      ys: [],
      n: 0,
    });
  });
});

describe("correlationLabel", () => {
  it("labels by absolute strength", () => {
    expect(correlationLabel(0.8)).toBe("strong");
    expect(correlationLabel(-0.7)).toBe("strong");
    expect(correlationLabel(0.5)).toBe("moderate");
    expect(correlationLabel(-0.4)).toBe("moderate");
    expect(correlationLabel(0.2)).toBe("weak");
    expect(correlationLabel(0.1)).toBe("very weak");
  });
});

describe("hasBespokeInsight", () => {
  it("true for known bespoke metrics", () => {
    expect(hasBespokeInsight("blood_pressure")).toBe(true);
    expect(hasBespokeInsight("inr")).toBe(true);
  });
  it("false for others", () => {
    expect(hasBespokeInsight("steps")).toBe(false);
  });
});

// The panel's reading-level blocks now render server summaries
// computed over EVERY reading, instead of reducing the decimated points the chart was handed.
describe("summary adapters", () => {
  it("weights part-of-day by each hour's reading count, not by hour", () => {
    // 06:00 holds 100 readings averaging 10; 07:00 holds 1 reading of 100. The morning mean
    // must be ~10.9, not the 55 an unweighted mean-of-means would give.
    const buckets = partOfDayFromSummary([
      { hour: 6, n: 100, mean: 10 },
      { hour: 7, n: 1, mean: 100 },
    ]);
    const morning = buckets.find((b) => b.label === "Morning")!;
    expect(morning.count).toBe(101);
    expect(morning.mean).toBeCloseTo((100 * 10 + 100) / 101, 6);
  });

  it("maps hours onto the four parts of day", () => {
    const buckets = partOfDayFromSummary([
      { hour: 2, n: 1, mean: 1 },
      { hour: 9, n: 1, mean: 2 },
      { hour: 14, n: 1, mean: 3 },
      { hour: 21, n: 1, mean: 4 },
    ]);
    expect(buckets.map((b) => b.mean)).toEqual([1, 2, 3, 4]);
  });

  it("reports an absent bucket as empty rather than dropping the slot", () => {
    const buckets = partOfDayFromSummary([{ hour: 9, n: 3, mean: 5 }]);
    expect(buckets).toHaveLength(4);
    expect(buckets.filter((b) => b.count === 0)).toHaveLength(3);
  });

  it("orders weekdays Monday-first to match the labels", () => {
    const buckets = weekdayFromSummary([
      { weekday: 0, n: 2, mean: 11 },
      { weekday: 6, n: 5, mean: 77 },
    ]);
    expect(buckets[0]).toEqual({ label: "Mon", mean: 11, count: 2 });
    expect(buckets[6]).toEqual({ label: "Sun", mean: 77, count: 5 });
    expect(buckets[3].count).toBe(0);
  });

  it("passes the server histogram through in the shape the chart draws", () => {
    expect(
      histogramFromSummary([
        { lo: 1, hi: 2, count: 4 },
        { lo: 2, hi: 3, count: 9 },
      ]),
    ).toEqual([
      { x0: 1, x1: 2, count: 4 },
      { x0: 2, x1: 3, count: 9 },
    ]);
  });
});

// Outlier-robust display. TWIN: Android TwinLogicTest.kt / iOS TwinLogicTests.swift —
// the same vectors on all three.
describe("fencesFromQuartiles", () => {
  it("puts the fences three spreads outside the box", () => {
    expect(fencesFromQuartiles(64, 72, 68)).toEqual({ low: 40, high: 96 });
    expect(fencesFromQuartiles(68, 76, 72)).toEqual({ low: 44, high: 100 });
  });

  it("floors the spread at 5% of the median so a flat box doesn't flag noise", () => {
    const f = fencesFromQuartiles(82, 82, 82)!;
    expect(f.low).toBeCloseTo(69.7, 9);
    expect(f.high).toBeCloseTo(94.3, 9);
  });

  it("has no fences for a series with no spread at all", () => {
    expect(fencesFromQuartiles(0, 0, 0)).toBeNull();
  });
});

describe("extremeReadings", () => {
  it("A: flags a typo far above the rest and averages without it", () => {
    const ex = extremeReadings([82.0, 82.4, 82.6, 83.0, 260])!;
    expect(ex.low).toBeCloseTo(70.01, 9);
    expect(ex.high).toBeCloseTo(95.39, 9);
    expect([ex.below, ex.above]).toEqual([0, 1]);
    expect(ex.fencedMean).toBeCloseTo(82.5, 9);
    expect([ex.typicalMin, ex.typicalMax]).toEqual([82, 83]);
  });

  it("is order-independent", () => {
    expect(extremeReadings([260, 83.0, 82.0, 82.6, 82.4])).toEqual(
      extremeReadings([82.0, 82.4, 82.6, 83.0, 260]),
    );
  });

  it("B: an ordinary series has nothing extreme", () => {
    expect(extremeReadings([82.0, 82.4, 82.6, 83.0, 84.0])).toBeNull();
  });

  it("C: fewer than five readings are never judged", () => {
    expect(extremeReadings([82.5, 260])).toBeNull();
    expect(extremeReadings([82, 82.4, 82.6, 260])).toBeNull();
  });

  it("D: a zero-spread, zero-median series has no fences", () => {
    expect(extremeReadings([0, 0, 0, 0, 7])).toBeNull();
  });

  it("E: a flat series still flags a far-off reading", () => {
    const ex = extremeReadings([82, 82, 82, 82, 260])!;
    expect(ex.low).toBeCloseTo(69.7, 9);
    expect(ex.high).toBeCloseTo(94.3, 9);
    expect(ex.above).toBe(1);
    expect(ex.fencedMean).toBeCloseTo(82, 9);
    expect([ex.typicalMin, ex.typicalMax]).toEqual([82, 82]);
  });

  it("F: flags a reading far BELOW the rest (stones typed as kg)", () => {
    const ex = extremeReadings([82.1, 82.3, 82.5, 82.8, 83.0, 13.0])!;
    expect(ex.low).toBeCloseTo(69.79, 9);
    expect(ex.high).toBeCloseTo(95.085, 9);
    expect([ex.below, ex.above]).toEqual([1, 0]);
    expect(ex.fencedMean).toBeCloseTo(82.54, 9);
    expect([ex.typicalMin, ex.typicalMax]).toEqual([82.1, 83]);
  });

  it("G: counts several extremes", () => {
    const ex = extremeReadings([60, 62, 64, 66, 68, 70, 72, 200, 210])!;
    expect([ex.low, ex.high]).toEqual([40, 96]);
    expect(ex.above).toBe(2);
    expect(ex.fencedMean).toBeCloseTo(66, 9);
    expect([ex.typicalMin, ex.typicalMax]).toEqual([60, 72]);
  });

  it("H: a reading exactly on a fence is an inlier", () => {
    expect(extremeReadings([10, 10, 10, 10, 11.5])).toBeNull();
    const ex = extremeReadings([10, 10, 10, 10, 11.6])!;
    expect(ex.high).toBeCloseTo(11.5, 9);
    expect(ex.above).toBe(1);
    expect(ex.fencedMean).toBeCloseTo(10, 9);
  });

  it("fences each blood-pressure series on its own — pooled, the systolic typo hides", () => {
    const sys = extremeReadings([118, 120, 122, 125, 240])!;
    expect(sys.low).toBeCloseTo(101.7, 9);
    expect(sys.high).toBeCloseTo(143.3, 9);
    expect(sys.above).toBe(1);
    expect(sys.fencedMean).toBeCloseTo(121.25, 9);
    expect(extremeReadings([118, 120, 122, 125, 240, 78, 80, 79, 81, 82])).toBeNull();
  });
});

describe("extremeAverageNote", () => {
  it("says how many readings move the average, which way, and what it is without them", () => {
    expect(extremeAverageNote(0, 1, true, "82.5 kg")).toBe(
      "1 extreme reading pulls this average up. Without it: 82.5 kg.",
    );
    expect(extremeAverageNote(0, 2, true, "66 bpm")).toBe(
      "2 extreme readings pull this average up. Without them: 66 bpm.",
    );
    expect(extremeAverageNote(1, 0, false, "82.5 kg")).toBe(
      "1 extreme reading pulls this average down. Without it: 82.5 kg.",
    );
  });
});

describe("offAxisCaption", () => {
  it("counts what the focused axis leaves off, on each side", () => {
    expect(offAxisCaption(1, 0)).toBe("Focused on usual readings: 1 reading above the axis");
    expect(offAxisCaption(2, 1)).toBe(
      "Focused on usual readings: 2 readings above and 1 below the axis",
    );
    expect(offAxisCaption(0, 1)).toBe("Focused on usual readings: 1 reading below the axis");
    expect(offAxisCaption(3, 0, "point")).toBe("Focused on usual readings: 3 points above the axis");
  });
});
