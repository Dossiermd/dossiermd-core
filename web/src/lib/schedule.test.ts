import { describe, expect, it } from "vitest";
import {
  bpBandStatus,
  glucoseDefaultUnit,
  computeBmi,
  computeBri,
  computeWhr,
  computeWhtr,
  customMetricLabel,
  drawableBand,
  effectiveRange,
  eventStatusBadge,
  eventTypeLabel,
  findRangeOverride,
  formatBand,
  formatReading,
  formatReadingValue,
  isCumulativeMetric,
  isMetricFavorite,
  isOverdue,
  isReminderEvent,
  measurementSeriesKey,
  measurementSourceLabel,
  metricDefaultUnit,
  metricGoodDirection,
  metricIsPaired,
  metricLabel,
  metricNormalRange,
  metricNormalRange2,
  metricUnit,
  metricUnitOptions,
  normaliseCm,
  normaliseKg,
  occurrencesInRange,
  recurrenceLabel,
  relativeDay,
  promotedMetricFor,
  seriesLabel,
  trendTone,
  readingWhen,
} from "./schedule";
import { formatDate, formatDateTime, setUserTimeZone } from "./utils";
import type { Measurement, MetricRange } from "./types";
import { resolvedBand } from "@/test/measurementSummaryFixtures";
import readingFormatVectors from "../../../tests/fixtures/measurement_reading_format_v1.json";
import bandFormatVectors from "../../../tests/fixtures/measurement_band_format_v1.json";

// Regression: recurring self-log nudges must be recognised as reminders so they're kept
// out of the medical-history timeline (they used to leak in as "appointments" — e.g. a
// supplement reminder "Take Vitamin C") and are collected by the Reminders tab. This set
// must mirror the backend `SELF_LOG_REMINDER_TYPES`; it went stale before (missing
// assessment/checkin), which is how the timeline leak happened.
describe("isReminderEvent (self-log reminder classification)", () => {
  it("treats every recurring log-something nudge as a reminder", () => {
    for (const t of ["measurement", "supplement", "sleep", "cycle", "assessment", "checkin"]) {
      expect(isReminderEvent({ event_type: t })).toBe(true);
    }
  });

  it("does not treat clinical calendar events as reminders", () => {
    for (const t of ["appointment", "test", "screening", "vaccination", "treatment", "review"]) {
      expect(isReminderEvent({ event_type: t })).toBe(false);
    }
  });
});

describe("metric metadata lookups", () => {
  it("metricLabel returns the mapped label, else the raw type", () => {
    expect(metricLabel("weight")).toBe("Weight");
    expect(metricLabel("blood_pressure")).toBe("Blood pressure");
    expect(metricLabel("nonsense" as never)).toBe("nonsense");
  });

  it("metricUnit returns the mapped unit, else empty string", () => {
    expect(metricUnit("weight")).toBe("kg");
    expect(metricUnit("inr")).toBe("");
    expect(metricUnit("nonsense" as never)).toBe("");
  });

  it("metricIsPaired is true only for blood pressure", () => {
    expect(metricIsPaired("blood_pressure")).toBe(true);
    expect(metricIsPaired("weight")).toBe(false);
    expect(metricIsPaired("nonsense" as never)).toBe(false);
  });
});

describe("isCumulativeMetric", () => {
  it("steps is always cumulative", () => {
    expect(isCumulativeMetric("steps")).toBe(true);
  });

  it("custom 'other' metrics match by daily-tally name pattern", () => {
    expect(isCumulativeMetric("other", "Calories burned")).toBe(true);
    expect(isCumulativeMetric("other", "Active minutes")).toBe(true);
    expect(isCumulativeMetric("other", "Water intake")).toBe(true);
    expect(isCumulativeMetric("other", "Mood score")).toBe(false);
  });

  // TWIN: the same names are pinned in Android TwinLogicTest.kt and iOS TwinLogicTests.swift.
  it("a self-rated energy level is a score, not a daily tally", () => {
    // Regression: bare "energy" matched, so a 1–5 energy rating was summed into daily bars.
    expect(isCumulativeMetric("other", "energy")).toBe(false);
    expect(isCumulativeMetric("other", "Energy level")).toBe(false);
    expect(isCumulativeMetric("other", "morning energy")).toBe(false);
  });

  it("qualified energy names are still kilocalorie tallies", () => {
    expect(isCumulativeMetric("other", "Active energy")).toBe(true);
    expect(isCumulativeMetric("other", "active_energy")).toBe(true);
    expect(isCumulativeMetric("other", "total-energy")).toBe(true);
    expect(isCumulativeMetric("other", "Basal energy")).toBe(true);
    expect(isCumulativeMetric("other", "Resting energy")).toBe(true);
    expect(isCumulativeMetric("other", "Energy burned")).toBe(true);
    expect(isCumulativeMetric("other", "energy_expended")).toBe(true);
  });

  it("other without a custom name is not cumulative", () => {
    expect(isCumulativeMetric("other")).toBe(false);
    expect(isCumulativeMetric("other", null)).toBe(false);
  });

  it("standard non-steps metrics are never cumulative", () => {
    expect(isCumulativeMetric("weight")).toBe(false);
  });
});

describe("metricNormalRange", () => {
  it("returns fixed bands for band-judged metrics", () => {
    expect(metricNormalRange("blood_pressure")).toEqual({ low: 90, high: 120 });
    expect(metricNormalRange("heart_rate")).toEqual({ low: 60, high: 100 });
    expect(metricNormalRange("oxygen_saturation")).toEqual({ low: 95, high: 100 });
    expect(metricNormalRange("respiratory_rate")).toEqual({ low: 12, high: 20 });
    expect(metricNormalRange("bmi")).toEqual({ low: 18.5, high: 24.9 });
    expect(metricNormalRange("inr")).toEqual({ low: 2.0, high: 3.0 });
  });

  it("switches glucose band on unit", () => {
    expect(metricNormalRange("blood_glucose", "mmol/L")).toEqual({ low: 3.9, high: 7.8 });
    expect(metricNormalRange("blood_glucose", "mg/dL")).toEqual({ low: 70.27098, high: 140.54196 });
  });

  // Twin vectors: Android TwinLogicTest `null_unit_glucose_is_the_mmol_canonical` ↔ iOS
  // TwinLogicTests `testNullUnitGlucoseIsTheMmolCanonical`. A null unit is the backend canonical
  // (mmol/L), so 6.2 must NOT read as "below 70".
  it("reads a null/blank glucose unit as the mmol/L canonical, and an unknown unit as no band", () => {
    expect(metricNormalRange("blood_glucose")).toEqual({ low: 3.9, high: 7.8 });
    expect(metricNormalRange("blood_glucose", null)).toEqual({ low: 3.9, high: 7.8 });
    expect(metricNormalRange("blood_glucose", "  ")).toEqual({ low: 3.9, high: 7.8 });
    expect(metricNormalRange("blood_glucose", "MMOL/L")).toEqual({ low: 3.9, high: 7.8 });
    expect(metricNormalRange("blood_glucose", "mg/dl")).toEqual({ low: 70.27098, high: 140.54196 });
    expect(metricNormalRange("blood_glucose", "furlongs")).toBeNull();
  });

  it("switches temperature band on unit (°F vs °C)", () => {
    expect(metricNormalRange("temperature", "°F")?.low).toBeCloseTo(96.98,12);
    expect(metricNormalRange("temperature", "°F")?.high).toBeCloseTo(98.96,12);
    expect(metricNormalRange("temperature", "°C")).toEqual({ low: 36.1, high: 37.2 });
    expect(metricNormalRange("temperature", null)).toEqual({ low: 36.1, high: 37.2 });
  });

  it("returns null for metrics without a broadly-applicable range", () => {
    expect(metricNormalRange("weight")).toBeNull();
    expect(metricNormalRange("height")).toBeNull();
    expect(metricNormalRange("steps")).toBeNull();
  });
});

describe("metricGoodDirection", () => {
  it("higher-is-better metrics", () => {
    for (const m of ["steps", "oxygen_saturation", "peak_flow"] as const) {
      expect(metricGoodDirection(m)).toBe("higher");
    }
  });

  it("lower-is-better metrics", () => {
    for (const m of ["heart_rate", "blood_pressure", "waist", "hip", "cigarettes", "alcohol_units"] as const) {
      expect(metricGoodDirection(m)).toBe("lower");
    }
  });

  it("neutral band-judged / context metrics", () => {
    for (const m of ["weight", "height", "bmi", "blood_glucose", "temperature", "inr"] as const) {
      expect(metricGoodDirection(m)).toBe("neutral");
    }
  });

  it("custom 'other' metrics resolve by name pattern", () => {
    expect(metricGoodDirection("other", "Sleep hours")).toBe("higher");
    expect(metricGoodDirection("other", "Steps walked")).toBe("higher");
    expect(metricGoodDirection("other", "Resting energy")).toBe("higher"); // 'energy' matches higher first
    expect(metricGoodDirection("other", "Stress level")).toBe("lower");
    expect(metricGoodDirection("other", "Mood")).toBe("neutral");
    expect(metricGoodDirection("other")).toBe("neutral");
    expect(metricGoodDirection("other", null)).toBe("neutral");
  });
});

describe("trendTone", () => {
  it("steady is always neutral", () => {
    expect(trendTone("higher", "steady")).toBe("neutral");
    expect(trendTone("lower", "steady")).toBe("neutral");
  });

  it("neutral direction is always neutral", () => {
    expect(trendTone("neutral", "up")).toBe("neutral");
    expect(trendTone("neutral", "down")).toBe("neutral");
  });

  it("moving in the good direction is 'good'", () => {
    expect(trendTone("higher", "up")).toBe("good");
    expect(trendTone("lower", "down")).toBe("good");
  });

  it("moving against the good direction is 'bad'", () => {
    expect(trendTone("higher", "down")).toBe("bad");
    expect(trendTone("lower", "up")).toBe("bad");
  });
});

const measurement = (over: Partial<Measurement>): Measurement =>
  ({
    id: "m1",
    member_id: "p1",
    metric_type: "weight",
    custom_metric: null,
    measured_at: "2026-01-01T00:00:00Z",
    source: "manual",
    unit: "kg",
    value: 80,
    value2: null,
    notes: null,
    ...over,
  }) as Measurement;

describe("measurementSeriesKey", () => {
  it("keys a custom other metric by its canonical name", () => {
    expect(measurementSeriesKey(measurement({ metric_type: "other", custom_metric: "Mood" }))).toBe(
      "other:Mood",
    );
  });

  it("keys standard metrics by type", () => {
    expect(measurementSeriesKey(measurement({ metric_type: "weight" }))).toBe("weight");
  });

  it("keys an other metric with no custom name by 'other'", () => {
    expect(measurementSeriesKey(measurement({ metric_type: "other", custom_metric: null }))).toBe(
      "other",
    );
  });

  // Regression: HRV/resting HR/VO2max/calories were promoted from custom series to first-class
  // MetricType values. Rows written before the promotion are still `other:<name>`. If the key
  // didn't fold them together, every existing user's history would silently split into two
  // charts — so this must hold whether or not an earlier migration has run.
  it("folds a legacy other:<name> series onto its promoted first-class metric", () => {
    const cases: [string, string][] = [
      ["hrv", "hrv"],
      ["hrv_rmssd", "hrv"],
      ["hrv_sdnn", "hrv_sdnn"],
      ["resting_heart_rate", "resting_heart_rate"],
      ["vo2max", "vo2max"],
      ["vo2_max", "vo2max"],
      ["calories_burned", "calories_burned"],
      ["active_calories", "active_calories"],
    ];
    for (const [custom, expected] of cases) {
      expect(
        measurementSeriesKey(measurement({ metric_type: "other", custom_metric: custom })),
      ).toBe(expected);
    }
  });

  it("matches promoted names case-insensitively and ignores surrounding space", () => {
    expect(measurementSeriesKey(measurement({ metric_type: "other", custom_metric: " HRV " }))).toBe(
      "hrv",
    );
  });

  it("leaves a genuinely custom metric alone", () => {
    expect(
      measurementSeriesKey(measurement({ metric_type: "other", custom_metric: "hydration" })),
    ).toBe("other:hydration");
  });

  it("gives a promoted row the SAME key however it was written", () => {
    const legacy = measurement({ metric_type: "other", custom_metric: "hrv" });
    const modern = measurement({ metric_type: "hrv", custom_metric: null });
    expect(measurementSeriesKey(legacy)).toBe(measurementSeriesKey(modern));
  });
});

describe("promoted wearable metrics", () => {
  it("treats calorie tallies as cumulative (daily totals, like steps)", () => {
    expect(isCumulativeMetric("calories_burned")).toBe(true);
    expect(isCumulativeMetric("active_calories")).toBe(true);
    expect(isCumulativeMetric("hrv")).toBe(false);
  });

  it("has no population band for HRV or VO2max — only a personal baseline is meaningful", () => {
    expect(metricNormalRange("hrv")).toBeNull();
    expect(metricNormalRange("hrv_sdnn")).toBeNull();
    expect(metricNormalRange("vo2max")).toBeNull();
  });

  it("bands resting heart rate wide enough not to flag a trained person as abnormal", () => {
    const band = metricNormalRange("resting_heart_rate");
    expect(band).not.toBeNull();
    expect(band!.low).toBeLessThanOrEqual(50);
    expect(band!.high).toBeGreaterThanOrEqual(90);
  });

  it("scores trend direction semantically", () => {
    expect(metricGoodDirection("hrv")).toBe("higher");
    expect(metricGoodDirection("hrv_sdnn")).toBe("higher");
    expect(metricGoodDirection("vo2max")).toBe("higher");
    expect(metricGoodDirection("resting_heart_rate")).toBe("lower");
    expect(metricGoodDirection("calories_burned")).toBe("higher");
  });

  it("gives every promoted metric a label and unit", () => {
    for (const m of [
      "hrv",
      "hrv_sdnn",
      "resting_heart_rate",
      "vo2max",
      "calories_burned",
      "active_calories",
    ] as const) {
      expect(metricLabel(m)).not.toBe(m); // a real label, not the raw enum value
      expect(metricUnit(m).length).toBeGreaterThan(0);
    }
  });
});

// Twin of Android ui/Metrics.kt customMetricLabel (and iOS Metrics.swift) — keep the cases
// in sync. Regression: connectors/importers write MACHINE keys into `custom_metric`
// ("resting_heart_rate", "hrv", "hydration") and the tiles/charts rendered them verbatim.
describe("customMetricLabel", () => {
  it("humanises machine-generated snake/kebab keys", () => {
    expect(customMetricLabel("resting_heart_rate")).toBe("Resting heart rate");
    expect(customMetricLabel("active_calories")).toBe("Active calories");
    expect(customMetricLabel("body-fat")).toBe("Body fat");
    expect(customMetricLabel("hydration")).toBe("Hydration");
  });

  it("keeps well-known acronyms uppercase", () => {
    expect(customMetricLabel("hrv")).toBe("HRV");
    expect(customMetricLabel("hrv_sdnn")).toBe("HRV SDNN");
    expect(customMetricLabel("spo2")).toBe("SpO2");
    expect(customMetricLabel("vo2max")).toBe("VO2 max");
    expect(customMetricLabel("bmr")).toBe("BMR");
    expect(customMetricLabel("morning_bp")).toBe("Morning BP");
  });

  it("leaves a name the user typed alone", () => {
    expect(customMetricLabel("Morning mood")).toBe("Morning mood");
    expect(customMetricLabel("BBT")).toBe("BBT");
    expect(customMetricLabel("Orthostatic ΔHR")).toBe("Orthostatic ΔHR");
    expect(customMetricLabel("Insulin")).toBe("Insulin");
  });

  it("collapses stray whitespace in a machine-ish name and tolerates empties", () => {
    expect(customMetricLabel("  peak   flow_am  ")).toBe("Peak flow am");
    expect(customMetricLabel("")).toBe("");
  });
});

describe("seriesLabel", () => {
  it("strips the other: prefix for custom series", () => {
    expect(seriesLabel("other:Mood")).toBe("Mood");
  });

  it("humanises a machine-keyed custom series", () => {
    expect(seriesLabel("other:resting_heart_rate")).toBe("Resting heart rate");
    expect(seriesLabel("other:hrv")).toBe("HRV");
  });

  it("labels standard series via metricLabel", () => {
    expect(seriesLabel("blood_pressure")).toBe("Blood pressure");
  });
});

const range = (over: Partial<MetricRange>): MetricRange =>
  ({
    id: "r1",
    member_id: "p1",
    metric_type: "weight",
    custom_metric: null,
    low: null,
    high: null,
    target: null,
    unit: "kg",
    favorite: false,
    ...over,
  }) as MetricRange;

describe("findRangeOverride", () => {
  it("returns undefined for empty/undefined overrides", () => {
    expect(findRangeOverride(undefined, "weight")).toBeUndefined();
    expect(findRangeOverride([], "weight")).toBeUndefined();
  });

  it("matches a standard metric by type", () => {
    const r = range({ metric_type: "weight", low: 70 });
    expect(findRangeOverride([r], "weight")).toBe(r);
    expect(findRangeOverride([r], "height")).toBeUndefined();
  });

  it("matches an other metric on custom name too", () => {
    const r = range({ metric_type: "other", custom_metric: "Mood" });
    expect(findRangeOverride([r], "other", "Mood")).toBe(r);
    expect(findRangeOverride([r], "other", "Energy")).toBeUndefined();
  });
});

describe("isMetricFavorite", () => {
  it("false when no override or favorite not set", () => {
    expect(isMetricFavorite(undefined, "weight")).toBe(false);
    expect(isMetricFavorite([range({ metric_type: "weight", favorite: false })], "weight")).toBe(
      false,
    );
  });

  it("true when the matching override is starred", () => {
    expect(isMetricFavorite([range({ metric_type: "weight", favorite: true })], "weight")).toBe(
      true,
    );
  });
});

describe("effectiveRange (display projection of the server-resolved range)", () => {
  // TWIN: Android/iOS TwinLogicTest(s). Resolution (personal → condition → general, per
  // component) is server-only now (app/services/measurement_policy.py, tests/test_measurement_policy*.py);
  // the client only projects what the summary delivered into the display unit.
  const glucose = resolvedBand("mmol/L", { low: 3.9, high: 10 }, "Condition-based target");

  it("is null without a delivered range and returns the range itself in its own unit", () => {
    expect(effectiveRange(null, "blood_glucose", "mg/dL")).toBeNull();
    expect(effectiveRange(undefined, "blood_glucose", "mg/dL")).toBeNull();
    expect(effectiveRange(glucose, "blood_glucose", "mmol/L")).toBe(glucose);
    expect(effectiveRange(glucose, "blood_glucose", null)).toBe(glucose);
    const custom = resolvedBand("cups", { low: 1, high: 3 });
    expect(effectiveRange(custom, "other", "L")).toBe(custom);
  });

  it("converts every edge once and keeps states, sources, label and inclusivity", () => {
    const shown = effectiveRange(glucose, "blood_glucose", "mg/dL")!;
    expect(shown.unit).toBe("mg/dL");
    expect(shown.low).toBeCloseTo(70.27098, 5);
    expect(shown.high).toBeCloseTo(180.182, 5);
    expect(shown.target).toBeNull();
    expect(shown.states).toEqual(glucose.states);
    expect(shown.sources).toEqual(glucose.sources);
    expect(shown.label).toBe("Condition-based target");
    expect([shown.lo_inclusive, shown.hi_inclusive]).toEqual([true, true]);
    expect(glucose.low).toBe(3.9);
  });

  it("is null when a supplied edge cannot be shown in the display unit", () => {
    expect(effectiveRange(glucose, "blood_glucose", "cups")).toBeNull();
  });

  it("draws only available edges, never an unavailable or absent one", () => {
    const bp = resolvedBand("mmHg", { low: 90, high: 120, value2_low: 60, value2_high: 80 });
    expect(drawableBand(bp)).toEqual({ low: 90, high: 120, target: undefined, value2Low: 60, value2High: 80 });
    const broken = { ...bp, states: { ...bp.states, high: "unavailable" as const } };
    expect(drawableBand(broken).high).toBeUndefined();
    expect(drawableBand(null)).toEqual({});
  });
});

describe("metricDefaultUnit", () => {
  it("returns the imperial default when in imperial and one exists", () => {
    expect(metricDefaultUnit("weight", "imperial")).toBe("lb");
    // Blood glucose is deliberately excluded: its unit follows the account country, not the
    // imperial toggle — see the glucoseDefaultUnit tests.
    expect(metricDefaultUnit("blood_glucose", "imperial")).toBe("mmol/L");
  });

  it("returns the canonical unit in metric or when no imperial default", () => {
    expect(metricDefaultUnit("weight", "metric")).toBe("kg");
    expect(metricDefaultUnit("heart_rate", "imperial")).toBe("bpm");
  });
});

describe("metricUnitOptions", () => {
  it("returns [] for metrics with no unit options", () => {
    expect(metricUnitOptions("heart_rate")).toEqual(["bpm"]);
  });

  it("returns the configured options in metric order", () => {
    expect(metricUnitOptions("weight")).toEqual(["kg", "lb", "st", "g"]);
    expect(metricUnitOptions("weight", "metric")).toEqual(["kg", "lb", "st", "g"]);
  });

  it("hoists the imperial preferred unit to the front (deduped)", () => {
    expect(metricUnitOptions("weight", "imperial")).toEqual(["lb", "kg", "st", "g"]);
    expect(metricUnitOptions("height", "imperial")).toEqual(["in", "cm", "m", "mm", "ft"]);
  });

  it("with imperial system but no preferred unit, keeps base options", () => {
    // temperature has options but no IMPERIAL_DEFAULT_UNIT entry
    expect(metricUnitOptions("temperature", "imperial")).toEqual(["°C", "°F"]);
  });
});

describe("normaliseKg", () => {
  it("defaults blank units to kg and withholds unknown units", () => {
    expect(normaliseKg(80, null)).toBe(80);
    expect(normaliseKg(80, "kg")).toBe(80);
    expect(normaliseKg(80, "banana")).toBeNull();
  });

  it("converts pounds and stones", () => {
    expect(normaliseKg(100, "lb")).toBeCloseTo(45.359237, 4);
    expect(normaliseKg(100, "lbs")).toBeCloseTo(45.359237, 4);
    expect(normaliseKg(10, "st")).toBeCloseTo(63.5029318, 4);
  });
});

describe("normaliseCm", () => {
  it("defaults blank units to cm and withholds unknown units", () => {
    expect(normaliseCm(170, null)).toBe(170);
    expect(normaliseCm(170, "cm")).toBe(170);
    expect(normaliseCm(170, "banana")).toBeNull();
  });

  it("converts m, ft, in", () => {
    expect(normaliseCm(1.7, "m")).toBeCloseTo(170, 5);
    expect(normaliseCm(6, "ft")).toBeCloseTo(182.88, 2);
    expect(normaliseCm(72, "in")).toBeCloseTo(182.88, 2);
  });
});

describe("measurementSourceLabel", () => {
  it("leaves missing or blank provenance unknown, even with provider metadata", () => {
    for (const source of [undefined, null, "", " "]) {
      const payload = JSON.parse(JSON.stringify({ source, source_label: "Meter", source_app: "Companion" }));
      expect(measurementSourceLabel(payload)).toBe("");
    }
  });

  it("prefers an explicit source_label", () => {
    expect(
      measurementSourceLabel({ source: "manual", source_label: "My device", source_app: null }),
    ).toBe("My device");
  });

  it("falls back to the coarse SOURCE_LABEL map", () => {
    expect(
      measurementSourceLabel({ source: "health_app", source_label: null, source_app: null }),
    ).toBe("Health app");
  });

  it("falls back to the raw source when unmapped", () => {
    expect(
      measurementSourceLabel({
        source: "quantum" as never,
        source_label: null,
        source_app: null,
      }),
    ).toBe("quantum");
  });

  it("appends the sub-provider app when present", () => {
    expect(
      measurementSourceLabel({ source: "health_app", source_label: null, source_app: "Fitbit" }),
    ).toBe("Health app · Fitbit");
  });

  // 2026-11-12 AI assistants: a reading an assistant logged names it, never "assistant".
  it("labels an AI-assistant entry with the assistant that wrote it", () => {
    expect(
      measurementSourceLabel({ source: "assistant", source_label: null, source_app: "Claude (claude.ai)" }),
    ).toBe("Assistant · Claude (claude.ai)");
  });
});

describe("formatReading", () => {
  it("formats a simple integer value with its unit", () => {
    expect(formatReading({ metric_type: "steps", value: 8000, value2: null, unit: "steps" })).toBe(
      "8,000 steps",
    );
  });

  it("uses one decimal for non-integers", () => {
    expect(formatReading({ metric_type: "weight", value: 79.6, value2: null, unit: "kg" })).toBe(
      "79.6 kg",
    );
  });

  it("formats paired blood pressure as systolic/diastolic", () => {
    expect(
      formatReading({ metric_type: "blood_pressure", value: 120, value2: 80, unit: "mmHg" }),
    ).toBe("120/80 mmHg");
  });

  it("drops value2 for a paired metric when it is missing", () => {
    expect(
      formatReading({ metric_type: "blood_pressure", value: 120, value2: null, unit: "mmHg" }),
    ).toBe("120 mmHg");
  });

  it("falls back to the metric's default unit when none given", () => {
    expect(formatReading({ metric_type: "weight", value: 80, value2: null, unit: null })).toBe(
      "80 kg",
    );
  });

  it("omits the unit entirely for unit-less metrics", () => {
    expect(formatReading({ metric_type: "inr", value: 2.5, value2: null, unit: "" })).toBe("2.5");
  });

  // The shared vectors Android `MeasurementOut.display()` and iOS
  // `MeasurementOut.display()` must print identically (a converted 70 kg is "154.3 lb", never
  // 154.3235835294143). TWIN: Android MeasurementDisplayFormatTest ↔ iOS MeasurementDisplayFormatTests.
  it("prints the shared reading-format vectors", () => {
    expect(readingFormatVectors.length).toBeGreaterThan(20);
    for (const v of readingFormatVectors) {
      expect(formatReading(v as Pick<Measurement, "metric_type" | "value" | "value2" | "unit">), JSON.stringify(v)).toBe(v.text);
    }
  });

  // A reference band or target prints through the reading formatter, so a
  // converted US glucose band reads "70.3–140.5", never 70.27098–140.54196, and canonical bands
  // read as before. TWIN: Android MeasurementDisplayFormatTest ↔ iOS MeasurementDisplayFormatTests.
  it("prints the shared band-format vectors", () => {
    expect(bandFormatVectors.length).toBeGreaterThan(10);
    for (const v of bandFormatVectors) {
      // The band as the server would deliver it (an override's own unit, missing components from
      // the general reference), then the client's display projection and drawable edges.
      const metric = v.metric_type as Measurement["metric_type"];
      const o = v.override as unknown as MetricRange | null;
      const unit = o?.unit ?? v.unit;
      const general = metricNormalRange(metric, unit);
      const general2 = metricNormalRange2(metric, unit);
      const delivered = resolvedBand(unit, {
        low: o?.low ?? general?.low, high: o?.high ?? general?.high, target: o?.target,
        value2_low: o?.value2_low ?? general2?.low, value2_high: o?.value2_high ?? general2?.high,
      });
      const eff = drawableBand(effectiveRange(delivered, metric, v.unit));
      const band = eff.low != null && eff.high != null ? formatBand(eff.low, eff.high, eff.value2Low, eff.value2High) : null;
      expect(band, v.case).toBe(v.band);
      expect(eff.target != null ? formatReadingValue(eff.target) : null, v.case).toBe(v.target);
    }
  });
});

describe("computeBmi", () => {
  it("returns null when weight or height is missing/zero", () => {
    expect(computeBmi(0, 170)).toBeNull();
    expect(computeBmi(70, 0)).toBeNull();
  });

  it("computes BMI rounded to 1dp", () => {
    // 70 / (1.75^2) = 22.857 -> 22.9
    expect(computeBmi(70, 175)).toBe(22.9);
  });
});

describe("computeWhtr", () => {
  it("returns null for missing inputs", () => {
    expect(computeWhtr(0, 170)).toBeNull();
    expect(computeWhtr(80, 0)).toBeNull();
  });

  it("computes waist/height rounded to 2dp", () => {
    // 80/170 = 0.4706 -> 0.47
    expect(computeWhtr(80, 170)).toBe(0.47);
  });
});

describe("computeWhr", () => {
  it("returns null for missing inputs", () => {
    expect(computeWhr(0, 100)).toBeNull();
    expect(computeWhr(80, 0)).toBeNull();
  });

  it("computes waist/hip rounded to 2dp", () => {
    // 80/100 = 0.8
    expect(computeWhr(80, 100)).toBe(0.8);
  });
});

describe("computeBri", () => {
  it("returns null for missing inputs", () => {
    expect(computeBri(0, 170)).toBeNull();
    expect(computeBri(80, 0)).toBeNull();
  });

  it("returns null for impossible geometry (waist >> height)", () => {
    // waist so large the sqrt argument goes non-positive
    expect(computeBri(2000, 170)).toBeNull();
  });

  it("computes a plausible positive index for a normal body", () => {
    const bri = computeBri(80, 170) as number;
    expect(bri).not.toBeNull();
    expect(bri).toBeGreaterThan(0);
    expect(bri).toBeLessThan(20);
    // rounded to 1dp
    expect(Math.round(bri * 10) / 10).toBe(bri);
  });
});

describe("eventTypeLabel", () => {
  it("labels picker types", () => {
    expect(eventTypeLabel("appointment")).toBe("Appointment");
    expect(eventTypeLabel("measurement")).toBe("Measurement reminder");
  });

  it("labels programmatic reminder types", () => {
    expect(eventTypeLabel("supplement" as never)).toBe("Supplement reminder");
    expect(eventTypeLabel("checkin" as never)).toBe("Daily check-in reminder");
  });

  it("falls back to the raw type when unknown", () => {
    expect(eventTypeLabel("mystery" as never)).toBe("mystery");
  });
});

describe("eventStatusBadge", () => {
  it("badges resolved outcomes", () => {
    expect(eventStatusBadge("completed")).toEqual({ label: "Done", variant: "success" });
    expect(eventStatusBadge("cancelled")).toEqual({ label: "Cancelled", variant: "secondary" });
    expect(eventStatusBadge("missed")).toEqual({ label: "Missed", variant: "warning" });
  });

  it("returns null for a still-scheduled event", () => {
    expect(eventStatusBadge("scheduled" as never)).toBeNull();
  });
});

describe("recurrenceLabel", () => {
  it("returns null when interval or unit missing", () => {
    expect(recurrenceLabel(null, "day")).toBeNull();
    expect(recurrenceLabel(2, null)).toBeNull();
    expect(recurrenceLabel(0, "day")).toBeNull();
  });

  it("singular for interval of 1", () => {
    expect(recurrenceLabel(1, "week")).toBe("Every week");
  });

  it("plural for larger intervals", () => {
    expect(recurrenceLabel(3, "day")).toBe("Every 3 days");
  });
});

describe("relativeDay", () => {
  const iso = (offsetDays: number): string => {
    const d = new Date();
    d.setHours(0, 0, 0, 0);
    d.setDate(d.getDate() + offsetDays);
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(
      d.getDate(),
    ).padStart(2, "0")}`;
  };

  it("names today / tomorrow / yesterday", () => {
    expect(relativeDay(iso(0))).toBe("Today");
    expect(relativeDay(iso(1))).toBe("Tomorrow");
    expect(relativeDay(iso(-1))).toBe("Yesterday");
  });

  it("uses 'in N days' for further future", () => {
    expect(relativeDay(iso(5))).toBe("in 5 days");
  });

  it("uses 'N days ago' for further past", () => {
    expect(relativeDay(iso(-4))).toBe("4 days ago");
  });
});

describe("isOverdue", () => {
  const iso = (offsetDays: number): string => {
    const d = new Date();
    d.setHours(0, 0, 0, 0);
    d.setDate(d.getDate() + offsetDays);
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(
      d.getDate(),
    ).padStart(2, "0")}`;
  };

  it("is true for a past date, false for today and future", () => {
    expect(isOverdue(iso(-1))).toBe(true);
    expect(isOverdue(iso(0))).toBe(false);
    expect(isOverdue(iso(3))).toBe(false);
  });
});

const oneOff = (over: Partial<Parameters<typeof occurrencesInRange>[0]>) =>
  ({
    scheduled_for: "2026-01-10",
    recurrence_interval: null,
    recurrence_unit: null,
    recurrence_weekdays: null,
    recurrence_until: null,
    recurrence_count: null,
    ...over,
  }) as Parameters<typeof occurrencesInRange>[0];

describe("occurrencesInRange", () => {
  it("a one-off in range yields just its own date", () => {
    expect(occurrencesInRange(oneOff({}), "2026-01-01", "2026-01-31")).toEqual(["2026-01-10"]);
  });

  it("a one-off outside the range yields nothing", () => {
    expect(occurrencesInRange(oneOff({}), "2026-02-01", "2026-02-28")).toEqual([]);
  });

  it("a daily reminder fills every day of the window from its start", () => {
    const daily = oneOff({
      scheduled_for: "2026-01-01",
      recurrence_interval: 1,
      recurrence_unit: "day",
    });
    const out = occurrencesInRange(daily, "2026-01-01", "2026-01-05");
    expect(out).toEqual(["2026-01-01", "2026-01-02", "2026-01-03", "2026-01-04", "2026-01-05"]);
  });

  it("an every-2-days reminder steps by the interval", () => {
    const ev = oneOff({
      scheduled_for: "2026-01-01",
      recurrence_interval: 2,
      recurrence_unit: "day",
    });
    expect(occurrencesInRange(ev, "2026-01-01", "2026-01-07")).toEqual([
      "2026-01-01",
      "2026-01-03",
      "2026-01-05",
      "2026-01-07",
    ]);
  });

  it("honours recurrence_count for a daily series", () => {
    const ev = oneOff({
      scheduled_for: "2026-01-01",
      recurrence_interval: 1,
      recurrence_unit: "day",
      recurrence_count: 3,
    });
    expect(occurrencesInRange(ev, "2026-01-01", "2026-01-31")).toEqual([
      "2026-01-01",
      "2026-01-02",
      "2026-01-03",
    ]);
  });

  it("honours recurrence_until", () => {
    const ev = oneOff({
      scheduled_for: "2026-01-01",
      recurrence_interval: 1,
      recurrence_unit: "day",
      recurrence_until: "2026-01-03",
    });
    expect(occurrencesInRange(ev, "2026-01-01", "2026-01-31")).toEqual([
      "2026-01-01",
      "2026-01-02",
      "2026-01-03",
    ]);
  });

  it("only emits occurrences that fall inside the window", () => {
    const ev = oneOff({
      scheduled_for: "2026-01-01",
      recurrence_interval: 1,
      recurrence_unit: "day",
    });
    expect(occurrencesInRange(ev, "2026-01-03", "2026-01-05")).toEqual([
      "2026-01-03",
      "2026-01-04",
      "2026-01-05",
    ]);
  });

  it("steps monthly", () => {
    const ev = oneOff({
      scheduled_for: "2026-01-15",
      recurrence_interval: 1,
      recurrence_unit: "month",
    });
    expect(occurrencesInRange(ev, "2026-01-01", "2026-04-30")).toEqual([
      "2026-01-15",
      "2026-02-15",
      "2026-03-15",
      "2026-04-15",
    ]);
  });

  it("steps yearly", () => {
    const ev = oneOff({
      scheduled_for: "2026-03-01",
      recurrence_interval: 1,
      recurrence_unit: "year",
    });
    expect(occurrencesInRange(ev, "2026-01-01", "2028-12-31")).toEqual([
      "2026-03-01",
      "2027-03-01",
      "2028-03-01",
    ]);
  });

  it("steps weekly (no specific weekdays)", () => {
    const ev = oneOff({
      scheduled_for: "2026-01-01",
      recurrence_interval: 1,
      recurrence_unit: "week",
    });
    expect(occurrencesInRange(ev, "2026-01-01", "2026-01-22")).toEqual([
      "2026-01-01",
      "2026-01-08",
      "2026-01-15",
      "2026-01-22",
    ]);
  });

  it("weekly on specific weekdays picks the chosen days", () => {
    // 2026-01-05 is a Monday. Mon=0, Wed=2, Fri=4 in the code's numbering.
    const ev = oneOff({
      scheduled_for: "2026-01-05",
      recurrence_interval: 1,
      recurrence_unit: "week",
      recurrence_weekdays: "0,2,4", // Mon, Wed, Fri
    });
    const out = occurrencesInRange(ev, "2026-01-05", "2026-01-11");
    expect(out).toEqual(["2026-01-05", "2026-01-07", "2026-01-09"]);
  });

  it("weekly-on-weekdays honours a fortnightly interval (every other week)", () => {
    const ev = oneOff({
      scheduled_for: "2026-01-05", // Monday
      recurrence_interval: 2,
      recurrence_unit: "week",
      recurrence_weekdays: "0", // Mondays only
    });
    const out = occurrencesInRange(ev, "2026-01-05", "2026-02-15");
    // Every other Monday starting 2026-01-05: 01-05, 01-19, 02-02
    expect(out).toEqual(["2026-01-05", "2026-01-19", "2026-02-02"]);
  });

  it("weekly-on-weekdays honours recurrence_count", () => {
    const ev = oneOff({
      scheduled_for: "2026-01-05",
      recurrence_interval: 1,
      recurrence_unit: "week",
      recurrence_weekdays: "0,2,4",
      recurrence_count: 2,
    });
    const out = occurrencesInRange(ev, "2026-01-05", "2026-01-31");
    expect(out).toEqual(["2026-01-05", "2026-01-07"]);
  });

  it("emits only the first date then stops for an unknown recurrence unit", () => {
    // The generic loop pushes the in-range start, then hits the else-branch `break`
    // because it cannot advance the cursor for an unknown unit.
    const ev = oneOff({
      scheduled_for: "2026-01-01",
      recurrence_interval: 1,
      recurrence_unit: "fortnight" as never,
    });
    expect(occurrencesInRange(ev, "2026-01-01", "2026-01-31")).toEqual(["2026-01-01"]);
  });
});

describe("bpBandStatus (blood pressure status considers BOTH systolic and diastolic)", () => {
  const band = resolvedBand("mmHg", { low: 90, high: 120, value2_low: 60, value2_high: 80 });
  it("flags high when only diastolic is above its band (118/95)", () => {
    expect(bpBandStatus(118, 95, band)).toBe("high");
  });
  it("flags high when only systolic is above its band (130/78)", () => {
    expect(bpBandStatus(130, 78, band)).toBe("high");
  });
  it("is normal only when both values sit inside their bands, edges included", () => {
    expect(bpBandStatus(118, 76, band)).toBe("normal");
    expect(bpBandStatus(90, 80, band)).toBe("normal");
  });
  it("flags low when either value is below its band", () => {
    expect(bpBandStatus(85, 70, band)).toBe("low");
    expect(bpBandStatus(110, 55, band)).toBe("low");
  });
  it("prefers high over low when one value is high and the other low", () => {
    expect(bpBandStatus(130, 55, band)).toBe("high");
  });
  it("is unavailable without a delivered policy, never a general fallback", () => {
    expect(bpBandStatus(120, 80, null)).toBeNull();
    expect(bpBandStatus(120, 80, undefined)).toBeNull();
  });
  it("never calls a reading with a missing partner Normal", () => {
    expect(bpBandStatus(130, null, band)).toBe("high");
    expect(bpBandStatus(110, undefined, band)).toBeNull();
    // Paired, so a single-pair band is not enough to call a pressure within range.
    expect(bpBandStatus(110, undefined, resolvedBand("bpm", { low: 90, high: 120 }))).toBeNull();
    expect(bpBandStatus(110, 70, resolvedBand("bpm", { low: 90, high: 120 }))).toBeNull();
  });
  it("follows a delivered personal diastolic band", () => {
    const personal = resolvedBand("mmHg", { low: 100, high: 130, value2_low: 65, value2_high: 85 }, "Personal target");
    // The general 60–80 band would call 83 high; the person's own 65–85 does not.
    expect(bpBandStatus(120, 83, personal)).toBe("normal");
    expect(bpBandStatus(120, 62, personal)).toBe("low");
  });
});

// A robustness bug, not an attack: a custom metric a user legitimately names
// "Constructor" / "ToString" / "__proto__" collides with a JS object property. A plain-object
// lookup returned the inherited function/prototype instead of null, and seriesLabel then threw
// `key.startsWith is not a function`, blanking the whole Measurements page. The lookups must be
// null-prototype / hasOwn-guarded.
// The blood-glucose unit followed the metric/imperial toggle, so a UK user who chose
// imperial got mg/dL — clinically wrong for the UK. The default is inferred from the account
// country instead.
describe("glucoseDefaultUnit", () => {
  it("gives mg/dL for the US and other mg/dL countries", () => {
    expect(glucoseDefaultUnit("US")).toBe("mg/dL");
    expect(glucoseDefaultUnit("us")).toBe("mg/dL");
    expect(glucoseDefaultUnit("DE")).toBe("mg/dL");
  });
  it("gives mmol/L elsewhere and when the country is unknown", () => {
    expect(glucoseDefaultUnit("GB")).toBe("mmol/L");
    expect(glucoseDefaultUnit(null)).toBe("mmol/L");
    expect(glucoseDefaultUnit(undefined)).toBe("mmol/L");
  });
  it("no longer follows the imperial toggle for glucose", () => {
    // metricDefaultUnit must not force mg/dL just because the unit system is imperial.
    expect(metricDefaultUnit("blood_glucose", "imperial")).toBe("mmol/L");
  });
});

describe("custom series names that collide with Object.prototype", () => {
  for (const name of ["constructor", "Constructor", "toString", "__proto__", "hasOwnProperty"]) {
    it(`promotedMetricFor("${name}") is null, not an inherited property`, () => {
      expect(promotedMetricFor(name)).toBeNull();
    });
    it(`seriesLabel("other:${name}") returns a string without throwing`, () => {
      expect(typeof seriesLabel(`other:${name}`)).toBe("string");
    });
  }
});

// Literal dates generated by app/services/schedule.py add_interval/next_occurrence_date.
// Same vectors: test_calendar_recurrence_vectors.py ↔ CalendarRecurrenceTest.kt ↔ CalendarRecurrenceTests.swift.
describe("occurrencesInRange server vectors", () => {
  const vectors = [
    {
      name: "anchorAfterUntil",
      scheduled_for: "2026-12-02",
      start: "2026-12-01", end: "2026-12-31",
      recurrence_interval: 1, recurrence_unit: "week",
      recurrence_weekdays: null, recurrence_until: "2026-11-30", recurrence_count: null,
      expected: ["2026-12-02"],
    },
    {
      name: "monthly31NonLeap",
      scheduled_for: "2023-01-31",
      start: "2023-01-31", end: "2023-04-30",
      recurrence_interval: 1, recurrence_unit: "month",
      recurrence_weekdays: null, recurrence_until: null, recurrence_count: null,
      expected: ["2023-01-31", "2023-02-28", "2023-03-28", "2023-04-28"],
    },
    {
      name: "monthly31Leap",
      scheduled_for: "2024-01-31",
      start: "2024-01-31", end: "2024-04-30",
      recurrence_interval: 1, recurrence_unit: "month",
      recurrence_weekdays: null, recurrence_until: null, recurrence_count: null,
      expected: ["2024-01-31", "2024-02-29", "2024-03-29", "2024-04-29"],
    },
    {
      name: "monthly30",
      scheduled_for: "2023-01-30",
      start: "2023-01-30", end: "2023-04-30",
      recurrence_interval: 1, recurrence_unit: "month",
      recurrence_weekdays: null, recurrence_until: null, recurrence_count: null,
      expected: ["2023-01-30", "2023-02-28", "2023-03-28", "2023-04-28"],
    },
    {
      name: "monthlyEveryTwo",
      scheduled_for: "2023-08-31",
      start: "2023-08-31", end: "2024-06-30",
      recurrence_interval: 2, recurrence_unit: "month",
      recurrence_weekdays: null, recurrence_until: null, recurrence_count: null,
      expected: ["2023-08-31", "2023-10-31", "2023-12-31", "2024-02-29", "2024-04-29", "2024-06-29"],
    },
    {
      name: "yearlyLeapDay",
      scheduled_for: "2024-02-29",
      start: "2024-02-29", end: "2028-03-01",
      recurrence_interval: 1, recurrence_unit: "year",
      recurrence_weekdays: null, recurrence_until: null, recurrence_count: null,
      expected: ["2024-02-29", "2025-02-28", "2026-02-28", "2027-02-28", "2028-02-28"],
    },
    {
      name: "yearlyEveryFour",
      scheduled_for: "2024-02-29",
      start: "2024-02-29", end: "2032-03-01",
      recurrence_interval: 4, recurrence_unit: "year",
      recurrence_weekdays: null, recurrence_until: null, recurrence_count: null,
      expected: ["2024-02-29", "2028-02-29", "2032-02-29"],
    },
    {
      name: "weeklyWeekdays",
      scheduled_for: "2026-01-05",
      start: "2026-01-05", end: "2026-01-18",
      recurrence_interval: 1, recurrence_unit: "week",
      recurrence_weekdays: "0,2,4", recurrence_until: null, recurrence_count: null,
      expected: ["2026-01-05", "2026-01-07", "2026-01-09", "2026-01-12", "2026-01-14", "2026-01-16"],
    },
    {
      name: "weeklyEveryTwo",
      scheduled_for: "2026-01-05",
      start: "2026-01-05", end: "2026-02-02",
      recurrence_interval: 2, recurrence_unit: "week",
      recurrence_weekdays: "4,0,2,4", recurrence_until: null, recurrence_count: null,
      expected: ["2026-01-05", "2026-01-07", "2026-01-09", "2026-01-19", "2026-01-21", "2026-01-23", "2026-02-02"],
    },
    {
      name: "weeklyUnselectedAnchor",
      scheduled_for: "2026-01-06",
      start: "2026-01-06", end: "2026-01-26",
      recurrence_interval: 2, recurrence_unit: "week",
      recurrence_weekdays: "0,4", recurrence_until: null, recurrence_count: null,
      expected: ["2026-01-06", "2026-01-09", "2026-01-19", "2026-01-23"],
    },
    {
      name: "weeklyEmptyWeekdays",
      scheduled_for: "2026-01-06",
      start: "2026-01-06", end: "2026-01-27",
      recurrence_interval: 1, recurrence_unit: "week",
      recurrence_weekdays: ", ,", recurrence_until: null, recurrence_count: null,
      expected: ["2026-01-06", "2026-01-13", "2026-01-20", "2026-01-27"],
    },
    {
      name: "untilBetweenOccurrences",
      scheduled_for: "2023-01-31",
      start: "2023-01-31", end: "2023-06-30",
      recurrence_interval: 1, recurrence_unit: "month",
      recurrence_weekdays: null, recurrence_until: "2023-03-15", recurrence_count: null,
      expected: ["2023-01-31", "2023-02-28"],
    },
    {
      name: "untilInclusive",
      scheduled_for: "2024-01-31",
      start: "2024-01-31", end: "2024-05-31",
      recurrence_interval: 1, recurrence_unit: "month",
      recurrence_weekdays: null, recurrence_until: "2024-03-29", recurrence_count: null,
      expected: ["2024-01-31", "2024-02-29", "2024-03-29"],
    },
    {
      name: "countThree",
      scheduled_for: "2023-01-31",
      start: "2023-01-31", end: "2023-06-30",
      recurrence_interval: 1, recurrence_unit: "month",
      recurrence_weekdays: null, recurrence_until: null, recurrence_count: 3,
      expected: ["2023-01-31", "2023-02-28", "2023-03-28"],
    },
    {
      name: "remainingCountInLaterWindow",
      scheduled_for: "2024-02-29",
      start: "2024-04-01", end: "2024-06-30",
      recurrence_interval: 1, recurrence_unit: "month",
      recurrence_weekdays: null, recurrence_until: null, recurrence_count: 3,
      expected: ["2024-04-29"],
    },
    {
      name: "weeklyCountThree",
      scheduled_for: "2026-01-06",
      start: "2026-01-06", end: "2026-02-28",
      recurrence_interval: 2, recurrence_unit: "week",
      recurrence_weekdays: "0,4", recurrence_until: null, recurrence_count: 3,
      expected: ["2026-01-06", "2026-01-09", "2026-01-19"],
    },
    {
      name: "weeklyFinalOccurrence",
      scheduled_for: "2026-01-06",
      start: "2026-01-06", end: "2026-02-28",
      recurrence_interval: 1, recurrence_unit: "week",
      recurrence_weekdays: "0,4", recurrence_until: null, recurrence_count: 1,
      expected: ["2026-01-06"],
    },
    {
      name: "weeklyUntilInclusive",
      scheduled_for: "2026-01-05",
      start: "2026-01-05", end: "2026-02-28",
      recurrence_interval: 2, recurrence_unit: "week",
      recurrence_weekdays: "0,2,4", recurrence_until: "2026-01-21", recurrence_count: null,
      expected: ["2026-01-05", "2026-01-07", "2026-01-09", "2026-01-19", "2026-01-21"],
    },
    {
      name: "dailyEveryTwo",
      scheduled_for: "2026-01-01",
      start: "2026-01-01", end: "2026-01-07",
      recurrence_interval: 2, recurrence_unit: "day",
      recurrence_weekdays: null, recurrence_until: null, recurrence_count: null,
      expected: ["2026-01-01", "2026-01-03", "2026-01-05", "2026-01-07"],
    },
    {
      name: "weeklyPlainEveryTwo",
      scheduled_for: "2026-01-01",
      start: "2026-01-01", end: "2026-02-01",
      recurrence_interval: 2, recurrence_unit: "week",
      recurrence_weekdays: null, recurrence_until: null, recurrence_count: null,
      expected: ["2026-01-01", "2026-01-15", "2026-01-29"],
    },
    {
      name: "monthlySkippedMidnightUntil",
      scheduled_for: "2023-08-31",
      start: "2023-08-31", end: "2023-11-30",
      recurrence_interval: 2, recurrence_unit: "month",
      recurrence_weekdays: null, recurrence_until: "2023-10-31", recurrence_count: null,
      expected: ["2023-08-31", "2023-10-31"],
    },
    {
      name: "monthlySkippedMidnightWindow",
      scheduled_for: "2023-08-31",
      start: "2023-10-31", end: "2023-10-31",
      recurrence_interval: 2, recurrence_unit: "month",
      recurrence_weekdays: null, recurrence_until: null, recurrence_count: null,
      expected: ["2023-10-31"],
    },
    {
      name: "monthlyHavanaUntil",
      scheduled_for: "2001-02-28",
      start: "2001-02-28", end: "2001-05-31",
      recurrence_interval: 2, recurrence_unit: "month",
      recurrence_weekdays: null, recurrence_until: "2001-04-28", recurrence_count: null,
      expected: ["2001-02-28", "2001-04-28"],
    },
    {
      name: "monthlyHavanaWindow",
      scheduled_for: "2001-02-28",
      start: "2001-04-28", end: "2001-04-28",
      recurrence_interval: 2, recurrence_unit: "month",
      recurrence_weekdays: null, recurrence_until: null, recurrence_count: null,
      expected: ["2001-04-28"],
    },
    {
      name: "yearlySkippedMidnightUntil",
      scheduled_for: "2022-10-31",
      start: "2022-10-31", end: "2023-11-30",
      recurrence_interval: 1, recurrence_unit: "year",
      recurrence_weekdays: null, recurrence_until: "2023-10-31", recurrence_count: null,
      expected: ["2022-10-31", "2023-10-31"],
    },
    {
      name: "yearlySkippedMidnightWindow",
      scheduled_for: "2022-10-31",
      start: "2023-10-31", end: "2023-10-31",
      recurrence_interval: 1, recurrence_unit: "year",
      recurrence_weekdays: null, recurrence_until: null, recurrence_count: null,
      expected: ["2023-10-31"],
    },
  ] as const;

  it.each(vectors)("$name", ({ start, end, expected, ...event }) => {
    expect(occurrencesInRange(event, start, end)).toEqual(expected);
  });
});

// A synced day's total is stamped at noon, which is no time of day.
describe("readingWhen", () => {
  const at = "2026-08-29T12:00:00Z";
  it.each([
    ["steps", "health_app", formatDate(at)],
    ["steps", "manual", formatDateTime(at)],
    ["weight", "health_app", formatDateTime(at)],
  ] as const)("of %s from %s", (metric_type, source, expected) => {
    setUserTimeZone("UTC");
    expect(readingWhen({ metric_type, custom_metric: null, source, measured_at: at })).toBe(expected);
    setUserTimeZone(undefined);
  });

  it("knows a connector's stamp, and keeps the time of an imported sample", () => {
    setUserTimeZone("Asia/Tokyo");
    const of = (measured_at: string) => readingWhen({ metric_type: "steps", custom_metric: null, source: "health_app", measured_at });
    expect(of("2026-08-29T10:00:00Z")).toBe(formatDate("2026-08-29T10:00:00Z"));
    expect(of("2026-08-29T08:10:00Z")).toBe(formatDateTime("2026-08-29T08:10:00Z"));
    setUserTimeZone(undefined);
  });
});
