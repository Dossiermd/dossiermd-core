import { expect, expectTypeOf, test } from "vitest";
import { assertMeasurementSummaryContract } from "../test/measurementSummaryContract";
import type { Schemas } from "./schema";
import type { Measurement } from "./types";

// The public alias bridges additive output
// until the locked Python 3.14 regeneration, and keeps status strings forward tolerant.
const older: Schemas["MeasurementOut"] = {
  id: "m", member_id: "p", metric_type: "blood_glucose", custom_metric: null,
  unit: "mg/dL", measured_at: "2026-10-16T08:15:00Z", value: 90.091,
  value2: null, notes: null, source: "manual",
};

test("canonical output is additive and original fields remain available", () => {
  const old: Measurement = older;
  const newer: Measurement = { ...old, canonical_value: 5,
    canonical_value2: null, canonical_unit: "mmol/L", canonical_status: "ready", canonical_version: 1 };
  expect([newer.value, newer.unit, newer.canonical_value]).toEqual([90.091, "mg/dL", 5]);
  expect(old.canonical_value).toBeUndefined();
  expectTypeOf<Measurement["canonical_value"]>().toEqualTypeOf<number | null | undefined>();
  expectTypeOf<Measurement["canonical_status"]>().toEqualTypeOf<string | null | undefined>();
  const future: Measurement = { ...newer, canonical_status: "future_status" };
  expect(future.canonical_status).toBe("future_status");
});

test("request DTOs never declare canonical keys", () => {
  expectTypeOf<Extract<keyof Schemas["MeasurementCreate"], `canonical_${string}`>>().toEqualTypeOf<never>();
  expectTypeOf<Extract<keyof Schemas["MeasurementUpdate"], `canonical_${string}`>>().toEqualTypeOf<never>();
});

// The viewer executes the same contract checks without introducing a condition matcher.
test("complete summary and condition-context vectors retain their numeric contract", assertMeasurementSummaryContract);
