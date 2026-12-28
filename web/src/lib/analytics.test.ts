import { describe, expect, it } from "vitest";
import {
  alignByDay,
  ADULT_BMI_MIN_AGE,
  BMI_CHILD_NOTE,
  bmiCategory,
  bpCategory,
  bpRangeCaption,
  briCategory,
  isKnownMinor,
  correlationLabel,
  dailySeriesMap,
  extremeReadings,
  fencesFromQuartiles,
  histogramFromSummary,
  offAxisCaption,
  partOfDayFromSummary,
  weekdayFromSummary,
  pearson,
  whrCategory,
  whtrCategory,
} from "./analytics";
import { ageInYears } from "./age";
import type { Measurement } from "./types";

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

// TWIN: Android TwinLogicTest.kt / iOS TwinLogicTests.swift pin the same captions.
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
    expect(bmiCategory(16, true)).toBeNull();
    expect(bmiCategory(16)?.label).toBe("Underweight");
    expect(bmiCategory(31, true)).toBeNull();
    expect(bmiCategory(31, false)?.label).toBe("Obese");
  });

  // A deceased child is measured at death (`ageInYears`), so the note stays — never today's
  // age and an adult category. Same vectors as Android/iOS `memberAgeYears` in TwinLogicTest(s).
  it("gates a deceased child's BMI on their age at death", () => {
    const today = "2026-12-01";
    const child = ageInYears({ birth_date: "1995-06-01", is_deceased: true, deceased_on: "2000-05-01" }, today)?.years;
    expect(child).toBe(4);
    expect(isKnownMinor({ birth_date: "1995-06-01", is_deceased: true, deceased_on: "2000-05-01" }, today)).toBe(true);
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
  it("gives a known child none, and keeps the adult category for everyone else", () => {
    expect(whtrCategory(0.55, true)).toBeNull();
    expect(whrCategory(0.95, "female", true)).toBeNull();
    expect(briCategory(3, true)).toBeNull();
    expect(whtrCategory(0.55)?.label).toBe("Increased risk");
    expect(whrCategory(0.95, "female")?.label).toBe("High risk");
    expect(briCategory(3)?.label).toBe("Very lean");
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
