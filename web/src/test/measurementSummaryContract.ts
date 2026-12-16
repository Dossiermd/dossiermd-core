import { expect } from "vitest";
import wire from "../../../tests/fixtures/measurement_summary_contract_v1.json";
import vectors from "../../../tests/fixtures/measurement_summary_policy_v1.json";
import type { Schemas } from "../lib/schema";
import { isCumulativeMetric, metricNormalRange } from "../lib/schedule";
import { bandThresholdsIn } from "../components/glucoseSummary";

// Test-only shared assertions, also executed by viewer. Condition matching stays server-owned:
// each vector selects its independently expected resolved output, never re-parses a title/code.
// TWIN: Python test_measurement_summary_policy; native MeasurementCanonicalContractTest(s).
export function assertMeasurementSummaryContract() {
  const cases: Record<string, Schemas["SeriesSummaryOut"]> = JSON.parse(JSON.stringify(wire.cases));
  expect(Object.keys(cases)).toHaveLength(14); // +4 user-owned-range cases (suggested-only, one-sided)
  for (const out of Object.values(cases)) {
    expect(out.complete).toBe(true);
    expect(out.policy_version).toBe(1);
    expect(out.canonical_version).toBe(1);
    expect(out.n_total).toBe(out.n + out.excluded_unconvertible);
    expect(out.window_start).not.toBe(out.start);
    expect(out.window_end_exclusive).not.toBe(out.end);
  }
  expect(cases.complete.mean).toBe(7.58);
  expect(cases.complete.percentages).toMatchObject({ within: 75, denominator: 3600, denominator_unit: "seconds" });
  expect(cases.sparse_urgent.percentages).toBeNull();
  expect(cases.sparse_urgent.urgency).toMatchObject({ trigger: "glucose_very_low", guidance_version: 1 });
  expect(cases.excluded_only.latest).toBeNull();
  expect(cases.excluded_only.latest_observation_excluded).toBe(true);
  expect(cases.bp_missing_pair.latest?.value2).toBeNull();
  expect(cases.bp_missing_pair.counts?.denominator).toBe(4);
  expect(cases.bp_missing_pair.percentages).toBeNull();
  // ↔ native contract suites / Python: four diastolics cannot support a mean verdict.
  expect(cases.bp_missing_pair.verdicts?.map(v => v.basis)).toEqual(["latest_reading"]);
  expect(cases.bp_components.percentages?.within).toBe(40);
  expect(cases.bp_components.value2?.percentages?.within).toBe(60);
  expect(cases.bp_components.value2?.trend).toMatchObject({ delta: 5, basis: "per_reading" });
  expect(cases.cumulative_uneven.mean).toBe(8);
  expect(cases.cumulative_uneven.daily_totals).toMatchObject({ mean: 16, days_logged: 5, basis: "daily_total" });
  expect(cases.cumulative_uneven.daily_totals?.by_weekday?.[0]).toEqual({ weekday: 0, n: 2, mean: 10 });
  expect(cases.cumulative_uneven.percentages?.denominator_unit).toBe("account_days");
  // The unconvertible personal edge stays unavailable; the high edge is no longer back-filled from
  // the general band (it is only a suggestion now) — the person has not set it.
  expect(cases.unavailable_personal_edge.resolved_range).toMatchObject({ low: null, high: null, states: { low: "unavailable", high: "absent" }, sources: { low: "personal", high: "none" } });
  expect(cases.unavailable_personal_edge.suggested_range).toMatchObject({ low: null, high: 7.8, states: { low: "absent", high: "available" } });
  expect(cases.unavailable_personal_edge.counts).toBeNull();
  expect(cases.unavailable_personal_edge.verdicts).toEqual([]);

  // User-owned ranges: nothing accepted, the old condition/general band is only a SUGGESTION and
  // judges nothing; once stored as the person's own range it yields the numbers the vector pinned.
  const outputs: Record<string, Schemas["SeriesSummaryOut"]> = JSON.parse(JSON.stringify(wire.condition_summaries));
  const accepted: Record<string, Schemas["SeriesSummaryOut"]> = JSON.parse(JSON.stringify(wire.accepted_condition_summaries));
  expect(Object.keys(outputs).sort()).toEqual(["condition", "general"]);
  expect(Object.keys(accepted).sort()).toEqual(["condition", "general"]);
  expect(vectors.condition_context.cases).toHaveLength(88);
  for (const v of vectors.condition_context.cases) {
    const un = outputs[v.range_source];
    expect(un.resolved_range?.label, v.id).toBe("No reference");
    expect([un.resolved_range?.low, un.resolved_range?.high], v.id).toEqual([null, null]);
    expect([un.suggested_range?.low, un.suggested_range?.high], v.id).toEqual(v.glucose_range);
    expect(un.suggested_range?.sources.high, v.id).toBe(v.range_source);
    expect(un.counts, v.id).toBeNull();
    expect(un.percentages, v.id).toBeNull();
    expect(un.verdicts?.filter(x => x.basis === "latest_reading" || x.basis === "window_mean"), v.id).toEqual([]);
    const out = accepted[v.range_source];
    expect([out.resolved_range?.low, out.resolved_range?.high], v.id).toEqual(v.glucose_range);
    expect(out.resolved_range?.sources.high, v.id).toBe("personal");
    expect(out.counts, v.id).toMatchObject({ within: v.within_count, denominator: 5 });
    expect(out.percentages, v.id).toMatchObject({ within: v.within_percent, denominator: 3600, denominator_unit: "seconds" });
    for (const basis of ["latest_reading", "window_mean"]) {
      expect(out.verdicts?.filter(x => x.basis === basis).map(x => x.code), v.id).toEqual([v.range_verdict]);
    }
    for (const o of [un, out]) {
      expect(o.policy_version, v.id).toBe(1);
      expect(o.complete, v.id).toBe(true);
    }
  }
  // Suggested-only cases never judge; the suggestion fills only what the person has not set.
  for (const name of ["glucose_suggested_only", "glucose_condition_suggested_only", "bp_suggested_only"]) {
    const c = cases[name];
    expect(c.resolved_range?.label, name).toBe("No reference");
    expect(c.suggested_range, name).not.toBeNull();
    expect(c.counts, name).toBeNull();
    expect(c.percentages, name).toBeNull();
    expect(c.bands ?? [], name).toEqual([]);
    // BP staging is a deliberate fixed-limit exemption.
    if (name !== "bp_suggested_only") expect(c.verdicts?.filter(x => x.basis === "latest_reading" || x.basis === "window_mean"), name).toEqual([]);
  }
  expect(cases.glucose_suggested_only.suggested_range?.label).toBe("General reference");
  expect(cases.glucose_condition_suggested_only.suggested_range).toMatchObject({ label: "Condition-based target", low: 3.9, high: 10 });
  const oneSided = cases.glucose_high_only;
  expect([oneSided.resolved_range?.low, oneSided.resolved_range?.high]).toEqual([null, 10]);
  expect(oneSided.counts).toBeNull();
  expect(oneSided.percentages).toBeNull();
  expect(oneSided.bands ?? []).toEqual([]);
  expect(oneSided.verdicts?.some(v => v.code === "normal_range")).toBe(false);
  expect([oneSided.suggested_range?.low, oneSided.suggested_range?.high]).toEqual([3.9, null]);
  // These are reference conversions, independent of the literal consensus tables.
  for (const v of vectors.general_references) {
    const range = metricNormalRange(v.metric as Schemas["MetricType"], v.unit);
    if (v.range === null) expect(range).toBeNull();
    else {
      expect(range?.low).toBeCloseTo(v.range[0], 8);
      expect(range?.high).toBeCloseTo(v.range[1], 8);
    }
  }
  for (const v of vectors.custom_cumulative) expect(isCumulativeMetric("other", v.name)).toBe(v.expected);
  for (const v of vectors.consensus) expect(bandThresholdsIn(v.unit)).toEqual(v.edges);
}
