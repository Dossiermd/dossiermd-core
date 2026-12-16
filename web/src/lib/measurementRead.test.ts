import { describe, expect, it } from "vitest";
import { measurementDailyForDisplay, measurementForComputation, measurementForDisplay, measurementReviewLabel, MEASUREMENT_REGISTRY_V1, metricValueOrNull, seriesSummaryForDisplay } from "./units";
import { accountDisplayUnit, measurementDisplayUnit } from "./schedule";
import { setUserMeasurementPrefs } from "./utils";
import type { Measurement, MeasurementDaily, SeriesSummary } from "./types";
import displayUnitVectors from "../../../tests/fixtures/measurement_display_unit_v1.json";
export const reading = (overrides: Partial<Measurement> = {}): Measurement => ({
  id: "r", member_id: "p", metric_type: "blood_glucose", measured_at: "2026-10-16T08:15:00Z",
  value: 90.091, value2: null, unit: "mg/dL", notes: null, source: "manual", custom_metric: null,
  canonical_value: 5, canonical_value2: null, canonical_unit: "mmol/L", canonical_status: "ready", canonical_version: 1,
  ...overrides,
});
describe("checked measurement reads", () => {
  it("keeps canonical values when an older payload omits source", () => {
    const m: Measurement = JSON.parse('{"id":"r","member_id":"p","metric_type":"blood_glucose","measured_at":"2026-10-16T08:15:00Z","value":90.091,"unit":"mg/dL","canonical_value":5,"canonical_unit":"mmol/L","canonical_status":"ready","canonical_version":1}');
    expect(measurementForComputation(m)?.value).toBe(5);
    expect(measurementForDisplay(m, "mg/dL")?.value).toBeCloseTo(90.091, 10);
    expect(m.value).toBe(90.091);
    expect(m.source).toBeUndefined();
    const custom: Measurement = JSON.parse('{"id":"c","member_id":"p","metric_type":"other","custom_metric":"hydration","measured_at":"2026-10-16T08:15:00Z","value":500,"unit":"ml","canonical_status":"custom","canonical_version":1}');
    expect(measurementForComputation(custom)?.value).toBe(500);
    expect(measurementForDisplay(custom, "ml")?.unit).toBe("ml");
  });
  it("uses canonical fields once and preserves the entered observation", () => {
    const m = reading();
    expect(measurementForComputation(m)?.value).toBe(5);
    expect(measurementForDisplay(m, "mg/dL")?.value).toBeCloseTo(90.091, 10);
    expect(m.value).toBe(90.091);
    expect(measurementForComputation(m)).not.toBe(m);
  });
  it.each([
    {canonical_status: "unconvertible"}, {canonical_version:99}, {canonical_status:null},
    {canonical_status:"future"}, {canonical_value:null}, {canonical_value:Infinity}, {canonical_unit:"mg/dL"},
  ])("fails closed on absent or unsupported metadata %j", patch => {
    expect(measurementForComputation(reading(patch))).toBeNull();
  });
  it("retains old vault originals and null receipts without computing them", () => {
    expect(measurementForComputation(reading({canonical_status:undefined, canonical_version:undefined}))).toBeNull();
    expect(measurementForComputation(reading({canonical_value:null, canonical_unit:null}))).toBeNull();
    expect(measurementReviewLabel("unconvertible")).toBe("Unit needs review — excluded from calculations");
  });
  it("checks paired pressure, dimensionless INR and custom blank scales", () => {
    const bp = reading({metric_type:"blood_pressure",value:16,value2:10,unit:"kPa",canonical_value:120.00992,canonical_value2:75.0062,canonical_unit:"mmHg"});
    expect(measurementForComputation(bp)?.value2).toBe(75.0062);
    expect(measurementForComputation({...bp,canonical_value2:null})).toBeNull();
    expect(measurementForComputation(reading({metric_type:"inr",canonical_unit:"",canonical_value:2}))?.unit).toBe("");
    const custom = reading({metric_type:"other",custom_metric:"water",unit:null,value:500,canonical_status:"custom",canonical_value:null,canonical_unit:null});
    expect(measurementForComputation(custom)?.value).toBe(500);
    expect(measurementForDisplay(custom,"ml")).toBeNull();
    expect(measurementForDisplay(custom,"")?.unit).toBe("");
  });
  it("uses snapshot coefficients and affine totals without display rounding", () => {
    const registry = {...MEASUREMENT_REGISTRY_V1, blood_glucose:{...MEASUREMENT_REGISTRY_V1.blood_glucose,scale_offset:{...MEASUREMENT_REGISTRY_V1.blood_glucose.scale_offset,"mg/dL":{scale:0.05,offset:0}}}};
    expect(measurementForDisplay(reading(),"mg/dL",registry)?.value).toBe(100);
    expect(metricValueOrNull("temperature",73,"°C","°F","total",2)).toBeCloseTo(195.4,10);
    expect(measurementForDisplay(reading({metric_type:"temperature",canonical_unit:"°C",canonical_value:36.123456789}),"°F")?.value).toBeCloseTo(97.0222222202,9);
  });
});

it("refuses missing or malformed known snapshot coefficients", () => {
  const registry = {...MEASUREMENT_REGISTRY_V1, blood_glucose:{...MEASUREMENT_REGISTRY_V1.blood_glucose,scale_offset:{"mmol/L":{scale:1,offset:0}}}};
  expect(measurementForDisplay(reading(),"mg/dL",registry)).toBeNull();
});

// One account display unit, the offline viewer's rule, on every client.
// TWIN: Android TwinLogicTest ↔ iOS TwinLogicTests read the same vectors.
it.each(displayUnitVectors as { metric: string; system: "metric" | "imperial" | null; country: string | null;
  temperature_unit: "c" | "f" | null; unit: string | null }[])(
  "measurementDisplayUnit %j", (v) => {
    expect(measurementDisplayUnit(v.metric, v.system, v.country, v.temperature_unit)).toBe(v.unit);
  });

it("reads the account's own /me first, else the preferences AuthProvider installed", () => {
  expect(accountDisplayUnit("weight")).toBe("kg");
  setUserMeasurementPrefs("imperial", "US");
  try {
    expect(accountDisplayUnit("weight")).toBe("lb");
    expect(accountDisplayUnit("blood_glucose")).toBe("mg/dL");
    expect(accountDisplayUnit("weight", { unit_system: "metric", country: "GB", temperature_unit: "f" })).toBe("kg");
    expect(accountDisplayUnit("temperature", { unit_system: null, country: null, temperature_unit: "f" })).toBe("°F");
    expect(accountDisplayUnit("other")).toBeNull();
  } finally {
    setUserMeasurementPrefs(null, null);
  }
});

it("shows a canonical reading in the account unit exactly once, leaving the original", () => {
  const kg = reading({ metric_type: "weight", value: 154.3235835294143, unit: "lb", canonical_value: 70, canonical_unit: "kg" });
  const shown = measurementForDisplay(kg, measurementDisplayUnit("weight", "imperial", "US", "f")!);
  expect(shown?.value).toBeCloseTo(154.3235835294143, 10);
  expect(shown?.unit).toBe("lb");
  expect(measurementForDisplay(kg, measurementDisplayUnit("weight", "metric", "US", "f")!)?.value).toBe(70);
  expect(kg.value).toBe(154.3235835294143);
});

it("converts a canonical bucket affinely, spreads by scale and totals once per reading", () => {
  const day = {
    member_id: "p", metric_type: "temperature", custom_metric: null, day: "2026-10-16", grain: "day", hour: -1,
    count: 2, mean: 37.5, min: 37, max: 38, first: 37, last: 38, total: 75, sd: 0.5, sd_sample: 0.7071067811865476,
    unit: "°C", mixed_units: false, sources: [], n_total: 3, excluded_unconvertible: 1,
  } as MeasurementDaily;
  const f = measurementDailyForDisplay(day, "°F")!;
  expect(f.unit).toBe("°F");
  expect(f.mean).toBeCloseTo(99.5, 10);
  expect(f.min).toBeCloseTo(98.6, 10);
  expect(f.max).toBeCloseTo(100.4, 10);
  expect(f.total).toBeCloseTo(1.8 * 75 + 32 * 2, 10);
  expect(f.sd).toBeCloseTo(0.9, 10);
  expect([f.count, f.n_total, f.excluded_unconvertible]).toEqual([2, 3, 1]);
  expect(day.mean).toBe(37.5);
  const mixed = { ...day, mixed_units: true, unit: null };
  expect(measurementDailyForDisplay(mixed, "°F")).toBe(mixed);
  expect(measurementDailyForDisplay(day, "cups")).toBeNull();
});

it("shows a canonical summary's statistics in the account unit and clears what it does not convert", () => {
  const kgPerLb = 0.45359237;
  const s = {
    metric_type: "weight", custom_metric: null, unit: "kg", n: 2, mean: 70, min: 60, max: 80, first: 60, last: 80,
    median: 70, p25: 65, p75: 75, sd: 14.142135623730951, sd_population: 10,
    histogram: [{ lo: 60, hi: 80, count: 2 }], by_hour: [{ hour: 8, n: 2, mean: 70 }], by_weekday: [{ weekday: 1, n: 2, mean: 70 }],
    latest: { id: "r", measured_at: "2026-10-16T08:00:00Z", value: 80, value2: null }, bands: [], verdicts: [],
  } as unknown as SeriesSummary;
  const lb = seriesSummaryForDisplay(s, "lb")!;
  expect(lb.unit).toBe("lb");
  expect(lb.mean).toBeCloseTo(70 / kgPerLb, 9);
  expect(lb.sd_population).toBeCloseTo(10 / kgPerLb, 9);
  expect(lb.histogram?.[0].lo).toBeCloseTo(60 / kgPerLb, 9);
  expect(lb.histogram?.[0].hi).toBeCloseTo(80 / kgPerLb, 9);
  expect(lb.histogram?.[0].count).toBe(2);
  expect(lb.by_hour?.[0].mean).toBeCloseTo(70 / kgPerLb, 9);
  expect(lb.latest).toBeNull();
  expect(lb.n).toBe(2);
  expect(seriesSummaryForDisplay(s, "kg")).toBe(s);
});
