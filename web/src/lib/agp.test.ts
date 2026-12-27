import { describe, expect, it } from "vitest";
import vectors from "../../../tests/fixtures/measurement_summary_policy_v1.json";
import { agpPattern } from "./agp";
import type { AgpSlot } from "./types";

// TWIN: Android ui/AgpSummaryTest.kt ↔ iOS AgpChartTests.swift, on the same vectors.
function profileOf(runs: (number | null)[][], slots: number): AgpSlot[] {
  return runs.flatMap(([first, last, n, days]) =>
    Array.from({ length: last! - first! + 1 }, (_, i) => ({
      slot: first! + i,
      from_minute: ((first! + i) * 1440) / slots,
      to_minute: ((first! + i + 1) * 1440) / slots,
      n: n!,
      // An older saved summary has no count of days at all.
      ...(days == null ? {} : { days_observed: days }),
      p5: 4, p25: 5, p50: 6, p75: 7, p95: 8,
    }) as AgpSlot),
  );
}

describe("agpPattern", () => {
  it.each(vectors.agp.coverage)("$name", ({ slots, runs, drawn }) => {
    expect(agpPattern(profileOf(runs, slots), slots)?.length ?? null).toBe(drawn);
  });

  it("leaves out a slot with a missing percentile and orders the rest", () => {
    const profile = profileOf([[0, 30, 5, 5]], 48).reverse();
    profile[10].p95 = null;
    expect(agpPattern(profile)?.map((p) => p.slot)).toEqual([...Array(31).keys()].filter((s) => s !== 20));
  });
});
