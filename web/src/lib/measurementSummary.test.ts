// The pure summary adapter and the server-policy classifiers.
// TWIN: Android ui/MeasurementSummaryTest.kt ↔ iOS MeasurementSummaryTests.swift (same vectors).
import { describe, expect, it } from "vitest";
import vectors from "../../../tests/fixtures/measurement_summary_policy_v1.json";
import { clinicalRows, resolvedBand, scopeFor, summaryCase } from "@/test/measurementSummaryFixtures";
import {
  captureStatus, classifyRange, compareMeasurementSummaries, readingStatus, summaryForDisplay, summaryForScope,
  summaryMethodLabel, SUMMARY_ESTIMATE, SUMMARY_NOT_COMPARABLE, SUMMARY_SHARE_OF_LOGGED_DAYS, SUMMARY_SHARE_OF_READINGS,
  SUMMARY_SPARSE, SUMMARY_TIME_WEIGHTED, SUMMARY_UNAVAILABLE, SUMMARY_UNSUPPORTED, type CaptureDraft, type SummaryState,
} from "./measurementSummary";
import type { SeriesSummary } from "./types";

const ready = (name: string, options?: { histBins?: number; agpSlots?: number }): SummaryState => {
  const s = summaryCase(name);
  return summaryForScope(s, scopeFor(s, options));
};

describe("summaryForScope / summaryForDisplay", () => {
  it("rejects another window and keeps primary policy under a display switch", () => {
    const s = summaryCase("complete");
    const scope = scopeFor(s);
    expect(summaryForScope(s, scope).status).toBe("ready");
    expect(summaryForScope({ ...s, complete: false }, scope).status).toBe("unavailable");
    expect(summaryForScope({ ...s, member_id: "another-person" }, scope).status).toBe("unavailable");
    expect(summaryForScope({ ...s, policy_version: 99 }, scope).status).toBe("unsupported");
    expect(summaryForScope({ ...s, window_end_exclusive: "2026-10-16T22:00:00Z" }, scope).status).toBe("unavailable");
    const shown = summaryForDisplay(s, "mg/dL")!;
    expect(shown.mean).toBeCloseTo(136.577956, 8);
    expect(shown.percentages?.within).toBe(75);
    expect(shown.glucose_estimates?.gmi_percent).toBeCloseTo(6.57694470752, 10);
    expect(s.mean).toBe(7.58);
  });

  it("fails closed on missing versions, another zone, unit or custom name, and null input", () => {
    const s = summaryCase("complete");
    const scope = scopeFor(s);
    expect(summaryForScope(null, scope)).toEqual({ status: "unavailable", message: SUMMARY_UNAVAILABLE });
    expect(summaryForScope({ ...s, policy_version: null }, scope).status).toBe("unavailable");
    expect(summaryForScope({ ...s, canonical_version: 2 }, scope)).toEqual({ status: "unsupported", message: SUMMARY_UNSUPPORTED });
    expect(summaryForScope({ ...s, tz: "UTC" }, scope).status).toBe("unavailable");
    expect(summaryForScope({ ...s, unit: "mg/dL" }, scope).status).toBe("unavailable");
    const custom = summaryCase("cumulative_uneven");
    expect(summaryForScope(custom, scopeFor(custom)).status).toBe("ready");
    expect(summaryForScope(custom, { ...scopeFor(custom), customMetric: "Coffee" }).status).toBe("unavailable");
    // Observation start/end are facts, never the requested bounds.
    expect(summaryForScope({ ...s, start: "2026-10-03T00:00:00Z" }, scope).status).toBe("ready");
  });

  it("projects the delivered range, latest and trend once, and never mutates the canonical input", () => {
    const s = summaryCase("complete");
    const before = JSON.stringify(s);
    const shown = summaryForDisplay(s, "mg/dL")!;
    expect(shown.resolved_range?.low).toBeCloseTo(70.27098, 5);
    expect(shown.resolved_range?.high).toBeCloseTo(180.182, 6);
    expect(shown.resolved_range?.states).toEqual(s.resolved_range?.states);
    expect(shown.latest?.value).toBeCloseTo(216.2184, 6);
    expect(shown.trend?.delta).toBeCloseTo(s.trend!.delta * 18.0182, 6);
    expect((shown.profile ?? []).map(p => p.p50)).toEqual((s.profile ?? []).map(p => expect.closeTo((p.p50 ?? NaN) * 18.0182, 6)));
    expect(shown.consensus_distributions).toEqual(s.consensus_distributions);
    expect(shown.glucose_estimates).toEqual(s.glucose_estimates);
    expect(JSON.stringify(s)).toBe(before);
    expect(summaryForDisplay(s, "mmol/L")).toBe(s);
    expect(summaryForDisplay(s, "cups")).toBe(s);
  });

  it("projects band edges, urgency and daily-total histogram and weekday means into the display unit", () => {
    const s = summaryCase("complete");
    const shown = summaryForDisplay(s, "mg/dL")!;
    expect(shown.bands?.map(b => [b.key, b.unit, b.lo, b.hi, b.count, b.seconds, b.lo_inclusive, b.hi_inclusive])).toEqual([
      ["below", "mg/dL", null, expect.closeTo(70.27098, 5), 0, 0, false, false],
      ["within", "mg/dL", expect.closeTo(70.27098, 5), expect.closeTo(180.182, 5), 4, 2700, true, true],
      ["above", "mg/dL", expect.closeTo(180.182, 5), null, 1, 900, false, false],
    ]);
    const urgent = summaryForDisplay(summaryCase("sparse_urgent"), "mg/dL")!;
    expect(urgent.urgency?.value).toBeCloseTo(2.999 * 18.0182, 6);
    expect(urgent.urgency?.trigger).toBe("glucose_very_low");
    const totals = { ...s, daily_totals: summaryCase("cumulative_uneven").daily_totals } as SeriesSummary;
    const projected = summaryForDisplay(totals, "mg/dL")!.daily_totals!;
    expect(projected.histogram?.[0]).toEqual({ lo: expect.closeTo(90.091, 6), hi: expect.closeTo(180.182, 6), count: 1 });
    expect(projected.by_weekday?.[3]).toEqual({ weekday: 3, n: 1, mean: expect.closeTo(540.546, 6) });
    expect(s.bands?.[1].lo).toBe(3.9);
  });

  it("names the share method from the response, never from a local boundary test", () => {
    expect(summaryMethodLabel("time_weighted_linear_gap_capped_30m")).toBe(SUMMARY_TIME_WEIGHTED);
    expect(summaryMethodLabel("per_reading")).toBe(SUMMARY_SHARE_OF_READINGS);
    expect(summaryMethodLabel("per_account_day")).toBe(SUMMARY_SHARE_OF_LOGGED_DAYS);
    expect(summaryMethodLabel("unavailable")).toBeNull();
    expect(summaryMethodLabel(undefined)).toBeNull();
    expect([SUMMARY_TIME_WEIGHTED, SUMMARY_SHARE_OF_READINGS, SUMMARY_SHARE_OF_LOGGED_DAYS, SUMMARY_SPARSE, SUMMARY_ESTIMATE])
      .toEqual([vectors.copy.time_weighted, vectors.copy.per_reading, vectors.copy.per_account_day, vectors.copy.sparse, vectors.copy.estimate]);
  });
});

describe("readingStatus", () => {
  it("keeps each reading label against the delivered condition target", () => {
    const s = summaryCase("complete");
    const state = summaryForScope(s, scopeFor(s));
    expect(clinicalRows().map(row => readingStatus(row, state))).toEqual([
      "normal", "normal", "normal", "normal", "high",
    ]);
    expect(s.resolved_range!.low).toBe(3.9);
    expect(s.resolved_range!.high).toBe(10);
    expect(s.resolved_range!.lo_inclusive).toBe(true);
    expect(s.resolved_range!.hi_inclusive).toBe(true);
  });

  it("follows a delivered personal target and the one-day label scope", () => {
    expect(clinicalRows().map(row => readingStatus(row, ready("reading_policy_personal")))).toEqual([
      "low", "normal", "normal", "high", "high",
    ]);
    const day = ready("reading_policy_day", { histBins: 12, agpSlots: 0 });
    expect(clinicalRows().map(row => readingStatus(row, day))).toEqual(["normal", "normal", "normal", "normal", "high"]);
    // A row outside the response window borrows nothing.
    const older = { ...clinicalRows()[0], measured_at: "2026-10-15T08:00:00.000Z" };
    expect(readingStatus(older, day)).toBeNull();
  });

  it("is unavailable for a cumulative series, whose band is a per-day total", () => {
    const water = summaryCase("cumulative_uneven");
    const row = { ...clinicalRows(water.member_id!)[0], metric_type: "other" as const, custom_metric: "Water intake",
      unit: "L", value: 15, value2: null, canonical_value: 15, canonical_value2: null, canonical_unit: "L",
      measured_at: "2026-10-10T12:00:00.000Z" };
    expect(readingStatus(row, ready("cumulative_uneven"))).toBeNull();
    // daily_totals alone also means the band is per day.
    const complete = summaryCase("complete");
    const perDay = summaryForScope({ ...complete, daily_totals: water.daily_totals } as SeriesSummary, scopeFor(complete));
    expect(readingStatus(clinicalRows()[0], perDay)).toBeNull();
  });

  it("is unavailable for an excluded row, another person, unusable policy or an unavailable edge", () => {
    const state = ready("complete");
    const [row] = clinicalRows();
    expect(readingStatus({ ...row, canonical_status: "unconvertible", canonical_value: null }, state)).toBeNull();
    expect(readingStatus({ ...row, member_id: "someone-else" }, state)).toBeNull();
    expect(readingStatus(row, { status: "unavailable", message: SUMMARY_UNAVAILABLE })).toBeNull();
    expect(readingStatus(row, { status: "unsupported", message: SUMMARY_UNSUPPORTED })).toBeNull();
    const edge = summaryCase("unavailable_personal_edge");
    const rows = clinicalRows(edge.member_id!).map(r => ({ ...r, measured_at: "2026-10-16T12:00:00.000Z" }));
    expect(rows.map(r => readingStatus(r, summaryForScope(edge, scopeFor(edge))))).toEqual([null, null, null, null, null]);
  });
});

describe("classifyRange (port of measurement_policy.classify_range)", () => {
  const bp = summaryCase("bp_components").resolved_range!;
  it("judges BP pairs: high wins a split and a missing partner is never Normal", () => {
    expect(classifyRange(110, 95, bp)).toBe("high");
    expect(classifyRange(85, 95, bp)).toBe("high");
    expect(classifyRange(85, 70, bp)).toBe("low");
    expect(classifyRange(110, 70, bp)).toBe("normal");
    expect(classifyRange(110, null, bp)).toBeNull();
    expect(classifyRange(130, null, bp)).toBe("high");
    expect(classifyRange(90, 80, bp)).toBe("normal"); // available edges are included
  });
  it("treats absent edges as open and unavailable or inverted edges as no classification", () => {
    const base = summaryCase("complete").resolved_range!;
    // No false "within": a one-sided range reports only the outside direction.
    expect(classifyRange(99, null, { ...base, high: null, states: { ...base.states, high: "absent" } })).toBeNull();
    expect(classifyRange(1, null, { ...base, high: null, states: { ...base.states, high: "absent" } })).toBe("low");
    expect(classifyRange(5, null, { ...base, low: null, states: { ...base.states, low: "unavailable" } })).toBeNull();
    expect(classifyRange(5, null, { ...base, low: 8, high: 6 })).toBeNull();
    expect(classifyRange(5, null, { ...base, low: null, high: null, states: { ...base.states, low: "absent", high: "absent" } })).toBeNull();
  });
});

describe("classifyRange B3 vectors (tests/test_measurement_policy.py: within needs BOTH edges / BOTH pairs)", () => {
  const edges = (e: { low?: number; high?: number; low2?: number; high2?: number }) =>
    resolvedBand("mmHg", { low: e.low, high: e.high, value2_low: e.low2, value2_high: e.high2 }, "Personal target");
  it("one personal edge: only the outside direction is reported", () => {
    const highOnly = edges({ high: 130 });
    expect(classifyRange(131, 50, highOnly)).toBe("high");
    expect(classifyRange(110, 70, highOnly)).toBeNull();
    expect(classifyRange(110, 70, highOnly, true)).toBeNull();
    expect(classifyRange(131, null, highOnly, true)).toBe("high");
  });
  it("blood pressure needs BOTH pairs for a paired within; high/low on either pair still reports", () => {
    const sysOnly = edges({ low: 90, high: 120 });
    expect(classifyRange(125, 100, sysOnly, true)).toBe("high");
    expect(classifyRange(110, 70, sysOnly, true)).toBeNull();
    const both = edges({ low: 90, high: 120, low2: 60, high2: 80 });
    expect(classifyRange(110, 70, both, true)).toBe("normal");
    expect(classifyRange(110, null, both, true)).toBeNull();
    expect(classifyRange(110, 90, both, true)).toBe("high");
    const diaOnly = edges({ low2: 60, high2: 80 });
    expect(classifyRange(110, 90, diaOnly, true)).toBe("high");
    expect(classifyRange(110, 70, diaOnly, true)).toBeNull();
  });
  it("readingStatus and captureStatus force the paired rule for blood pressure", () => {
    // A systolic-only personal band must not call 110/70 'within' (the diastolic is not the person's).
    const bp = summaryCase("bp_components");
    const sysOnly = { ...bp, resolved_range: { ...bp.resolved_range!, ...edges({ low: 90, high: 120 }), unit: bp.resolved_range!.unit } };
    const state = summaryForScope(sysOnly, scopeFor(sysOnly));
    const pair = (value: number, value2: number | null): CaptureDraft => ({ memberId: bp.member_id!, metric: "blood_pressure",
      customMetric: null, unit: "mmHg", measuredAt: "2026-10-10T12:00:00Z", value, value2 });
    expect(captureStatus(pair(110, 70), state)).toBeNull();
    expect(captureStatus(pair(125, 70), state)).toBe("high");
  });
});

describe("captureStatus", () => {
  const draft = (over: Partial<CaptureDraft> = {}, name = "complete"): CaptureDraft => {
    const s = summaryCase(name);
    return { memberId: s.member_id!, metric: "blood_glucose", customMetric: null, unit: "mmol/L",
      measuredAt: "2026-10-16T12:00:00Z", value: 9, value2: null, ...over };
  };
  it("compares the draft's own converted value with the delivered target, before rounding", () => {
    const condition = ready("complete");
    const personal = ready("reading_policy_personal");
    expect(captureStatus(draft(), condition)).toBe("normal");
    expect(captureStatus(draft(), personal)).toBe("high");
    expect(captureStatus(draft({ unit: "mg/dL", value: 162.1638 }), condition)).toBe("normal");
    expect(captureStatus(draft({ unit: "mg/dL", value: 162.1638 }), personal)).toBe("high");
    expect([3.9, 10].map(value => captureStatus(draft({ value }), condition))).toEqual(["normal", "normal"]);
    expect([3.8999999, 10.0000001].map(value => captureStatus(draft({ value }), condition))).toEqual(["low", "high"]);
    expect([5, 8].map(value => captureStatus(draft({ value }), personal))).toEqual(["normal", "normal"]);
    expect([4.9999999, 8.0000001].map(value => captureStatus(draft({ value }), personal))).toEqual(["low", "high"]);
    // Exact 180.182 mg/dL is 10 mmol/L: inside the condition target.
    expect(captureStatus(draft({ unit: "mg/dL", value: 180.182 }), condition)).toBe("normal");
  });
  it("uses the person's accepted range, however the server first proposed it", () => {
    const general = summaryCase("accepted:general");
    const state = summaryForScope(general, scopeFor(general));
    expect(captureStatus(draft({ measuredAt: "2026-10-16T12:00:00Z" }, "accepted:general"), state)).toBe("high");
  });
  it("never judges a draft against a range nobody accepted (suggested-only, one-sided)", () => {
    // The general/condition band is only a suggestion until the person stores it.
    const general = summaryCase("condition:general");
    const state = summaryForScope(general, scopeFor(general));
    expect(captureStatus(draft({ measuredAt: "2026-10-16T12:00:00Z" }, "condition:general"), state)).toBeNull();
    const only = summaryCase("glucose_suggested_only");
    expect(captureStatus(draft({ measuredAt: "2026-10-16T12:00:00Z" }, "glucose_suggested_only"), summaryForScope(only, scopeFor(only)))).toBeNull();
    // A high-only personal range reports "above" but never "within".
    const one = summaryCase("glucose_high_only");
    const oneState = summaryForScope(one, scopeFor(one));
    const at = (value: number) => captureStatus(draft({ measuredAt: "2026-10-16T12:00:00Z", value }, "glucose_high_only"), oneState);
    expect(at(12)).toBe("high");
    expect(at(5)).toBeNull();
  });
  it("judges BP drafts and refuses mismatched or unusable inputs without a fallback", () => {
    const bp = ready("bp_components");
    const s = summaryCase("bp_components");
    const pair = (value: number, value2: number | null): CaptureDraft => ({ memberId: s.member_id!, metric: "blood_pressure",
      customMetric: null, unit: "mmHg", measuredAt: "2026-10-10T12:00:00Z", value, value2 });
    expect(captureStatus(pair(110, 95), bp)).toBe("high");
    expect(captureStatus(pair(85, 95), bp)).toBe("high");
    expect(captureStatus(pair(110, null), bp)).toBeNull();
    const water = summaryCase("cumulative_uneven");
    const custom: CaptureDraft = { memberId: water.member_id!, metric: "other", customMetric: "Water intake", unit: "mL",
      measuredAt: "2026-10-10T12:00:00Z", value: 15, value2: null };
    expect(captureStatus(custom, ready("cumulative_uneven"))).toBeNull();
    // A per-day total band never judges one logged amount, in any unit.
    expect(captureStatus({ ...custom, unit: "L" }, ready("cumulative_uneven"))).toBeNull();
    const condition = ready("complete");
    expect(captureStatus(draft({ value: Number.NaN }), condition)).toBeNull();
    expect(captureStatus(draft({ unit: "cups" }), condition)).toBeNull();
    expect(captureStatus(draft({ memberId: "someone-else" }), condition)).toBeNull();
    expect(captureStatus(draft({ measuredAt: "2026-10-17T12:00:00Z" }), condition)).toBeNull();
    expect(captureStatus(draft(), { status: "unavailable", message: SUMMARY_UNAVAILABLE })).toBeNull();
    expect(captureStatus(draft({}, "unavailable_personal_edge"), ready("unavailable_personal_edge"))).toBeNull();
  });
});

describe("compareMeasurementSummaries", () => {
  const prior = (s: SeriesSummary, within: number): SeriesSummary => ({
    ...s, window_start: "2026-09-18T23:00:00Z", window_end_exclusive: "2026-10-02T23:00:00Z",
    percentages: { ...s.percentages!, within }, mean: 7,
  });
  it("compares adjacent equal account-day windows and reports a plain difference", () => {
    const s = summaryCase("complete");
    expect(compareMeasurementSummaries(s, prior(s, 60), "window_range_share")).toEqual({ status: "ready", current: 75, previous: 60, delta: 15 });
    expect(compareMeasurementSummaries(s, prior(s, 60), "window_mean")).toMatchObject({ status: "ready", delta: expect.closeTo(0.58, 9) });
    const steps = summaryCase("cumulative_steps");
    const earlier = { ...steps, window_start: "2026-09-18T18:15:00Z", window_end_exclusive: "2026-10-02T18:15:00Z",
      daily_totals: { ...steps.daily_totals!, mean: 10 } };
    expect(compareMeasurementSummaries(steps, earlier, "window_mean")).toEqual({ status: "ready", current: 16, previous: 10, delta: 6 });
  });
  it("is insufficient for an empty, sparse, non-adjacent or differently targeted prior window", () => {
    const s = summaryCase("complete");
    expect(compareMeasurementSummaries(s, null, "window_mean")).toEqual({ status: "insufficient" });
    expect(compareMeasurementSummaries(s, { ...prior(s, 60), analytics_tier: "sparse" }, "window_mean").status).toBe("insufficient");
    expect(compareMeasurementSummaries(s, { ...prior(s, 60), window_end_exclusive: "2026-10-01T23:00:00Z" }, "window_mean").status).toBe("insufficient");
    expect(compareMeasurementSummaries(s, { ...prior(s, 60), window_start: "2026-09-19T23:00:00Z" }, "window_mean").status).toBe("insufficient");
    const other = prior(s, 60);
    other.resolved_range = { ...other.resolved_range!, high: 7.8 };
    expect(compareMeasurementSummaries(s, other, "window_range_share").status).toBe("insufficient");
    expect(SUMMARY_NOT_COMPARABLE).toBe("Not enough data to compare these windows.");
  });
});
