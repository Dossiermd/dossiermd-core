import { describe, expect, it } from "vitest";
import inputs from "../../../tests/fixtures/measurement_summary_reducer_inputs_v1.json";
import agp from "../../../tests/fixtures/agp_profile_v1.json";
import wire from "../../../tests/fixtures/measurement_summary_contract_v1.json";
import { measurementFetchBounds } from "@/lib/timeRange";
import type { MetricType } from "@/lib/types";
import type { ArchiveResolvedPolicy } from "./contract";
import {
  archivePolicies, archiveSummaryState, MeasurementSummaryIncomplete, policyFor, pySum, reduceMeasurementSummary,
  reduceSummaryReadings, UnsupportedMeasurementPolicy, type SummarySeriesKey,
} from "./measurementSummary";
import {
  CLINICAL_AS_OF, CLINICAL_MEMBER, clinicalArchiveRows, clinicalPolicyMetadata, clinicalReportPolicy, clinicalUnacceptedPolicy, READY_ARCHIVE,
} from "~/test/clinical";

// The viewer's port of the server's reducer, run on the SAME inputs the server reducer
// was given (`measurement_summary_reducer_inputs_v1.json`, pinned to `contract_cases()` by
// tests/test_measurement_policy_export.py) and compared with what it RETURNED
// (`measurement_summary_contract_v1.json`). No expectation is produced by the TS reducer.

const ISO = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:\d{2})$/;

/** The Python check(): every key the golden case selects, floats to 1e-8, instants by time. */
function check(got: unknown, expected: unknown, path: string): void {
  if (expected !== null && typeof expected === "object" && !Array.isArray(expected)) {
    expect(got, path).toBeTypeOf("object");
    for (const [k, v] of Object.entries(expected)) check((got as Record<string, unknown>)?.[k], v, `${path}.${k}`);
  } else if (Array.isArray(expected)) {
    expect(Array.isArray(got), path).toBe(true);
    expect((got as unknown[]).length, path).toBe(expected.length);
    expected.forEach((v, i) => check((got as unknown[])[i], v, `${path}[${i}]`));
  } else if (typeof expected === "number" && !Number.isInteger(expected)) {
    expect(Math.abs((got as number) - expected), path).toBeLessThanOrEqual(1e-8);
  } else if (typeof expected === "string" && ISO.test(expected) && typeof got === "string" && ISO.test(got)) {
    expect(Date.parse(got), path).toBe(Date.parse(expected));
  } else {
    expect(got ?? null, path).toEqual(expected);
  }
}

type Case = (typeof inputs.cases)[keyof typeof inputs.cases];

function reduceCase(c: Case, complete = c.complete, minor = false) {
  return reduceSummaryReadings(
    c.readings.map((r) => ({ id: r.id, atMs: Date.parse(r.at), value: r.value, value2: r.value2 })),
    {
      key: { memberId: c.key.member_id, metric: c.key.metric_type as MetricType, customMetric: c.key.custom_metric, unit: c.key.unit },
      policy: c.policy as unknown as ArchiveResolvedPolicy,
      window: {
        startMs: c.window.start ? Date.parse(c.window.start) : null,
        endExclusiveMs: c.window.end_exclusive ? Date.parse(c.window.end_exclusive) : null,
        tz: c.window.tz, assumedUtc: c.window.assumed_utc,
      },
      generatedAt: c.generated_at,
      complete,
      histBins: c.hist_bins,
      agpSlots: c.agp_slots,
      minor,
    },
  );
}

describe("reduceSummaryReadings (server parity)", () => {
  const names = Object.keys(wire.cases);
  it("covers every golden case", () => {
    expect(Object.keys(inputs.cases).sort()).toEqual([...names].sort());
    expect(names).toHaveLength(14);
  });
  for (const name of names) {
    it(`reproduces the server's ${name} case`, () => {
      const c = inputs.cases[name as keyof typeof inputs.cases];
      expect(c.legacy_bands).toBe(false);
      check(reduceCase(c), wire.cases[name as keyof typeof wire.cases], name);
    });
  }

  it("cuts the daily glucose pattern like the server, on the person's own clock", () => {
    const key: SummarySeriesKey = { memberId: "m1", metric: "blood_glucose", customMetric: null, unit: "mmol/L" };
    for (const c of agp.cases) {
      const s = reduceSummaryReadings(
        agp.readings.map((r, i) => ({ id: String(i).padStart(2, "0"), atMs: Date.parse(r.at), value: r.value, value2: null })),
        { key, policy: clinicalReportPolicy(), window: { startMs: null, endExclusiveMs: null, tz: c.tz },
          generatedAt: CLINICAL_AS_OF, complete: true, agpSlots: c.slots },
      );
      check(s.profile, c.profile, c.tz);
    }
  });

  it("gives no share for a range with one edge, even when every reading is outside it", () => {
    const base = clinicalReportPolicy();
    const policy = { ...base, resolved_range: { ...base.resolved_range, low: null, high: 5,
      sources: { ...base.resolved_range.sources, low: "none" }, states: { ...base.resolved_range.states, low: "absent" } },
    } as ArchiveResolvedPolicy;
    const s = reduceSummaryReadings(
      [6, 7, 8, 9, 10].map((value, i) => ({ id: String(i), atMs: i * 60_000, value, value2: null })),
      { key: { memberId: "m1", metric: "blood_glucose", customMetric: null, unit: "mmol/L" }, policy,
        window: { startMs: null, endExclusiveMs: null, tz: "UTC" }, generatedAt: CLINICAL_AS_OF, complete: true },
    );
    expect(s.counts).toBeNull();
    expect(s.percentages).toBeNull();
    expect(s.range_method).toBe("unavailable");
  });

  it("never presents a partial window as complete", () => {
    expect(() => reduceCase(inputs.cases.complete, false)).toThrow(MeasurementSummaryIncomplete);
  });

  it("refuses an unknown policy or registry version", () => {
    const c = inputs.cases.complete;
    for (const bad of [{ policy_version: 2 }, { canonical_version: 99 }]) {
      expect(() => reduceCase({ ...c, policy: { ...c.policy, ...bad } } as Case)).toThrow(UnsupportedMeasurementPolicy);
    }
  });

  it("sums floats like CPython (Neumaier-compensated)", () => {
    expect(pySum([0.1, 0.2, 0.3])).toBe(0.6);
    expect(pySum([1e16, 1, -1e16])).toBe(1);
  });
});

// The same vectors as tests/test_measurement_summary_policy.py.
describe("a minor's blood pressure", () => {
  const base = inputs.cases.bp_components;
  const reading = (value: number, value2: number, i = 0) => ({ ...base.readings[0], id: `bp${i}`, value, value2,
    at: new Date(Date.parse(base.readings[0].at) + i * 60_000).toISOString() });
  const five = Array.from({ length: 5 }, (_, i) => reading(132, 84, i));
  const own = base.policy.resolved_range;
  const none = { ...own, low: null, high: null, value2_low: null, value2_high: null, label: "No reference",
    sources: { low: "none", high: "none", target: "none", value2_low: "none", value2_high: "none" },
    states: { low: "absent", high: "absent", target: "absent", value2_low: "absent", value2_high: "absent" } };
  const run = (resolved_range: object, minor: boolean, readings: object[] = five) =>
    reduceCase({ ...base, readings, policy: { ...base.policy, resolved_range } } as unknown as Case, true, minor);
  const code = (s: ReturnType<typeof run>, basis: string) => s.verdicts?.find((v) => v.basis === basis)?.code;

  it("is never staged as an adult's", () => {
    expect(code(run(none, false), "window_mean")).toBe("stage_1_range");
    expect(run(none, false).bp_below_stage1?.percentage).toBe(0);
    const child = run(none, true);
    expect(child.verdicts).toEqual([]);
    expect(child.bp_below_stage1).toBeNull();
    expect([child.mean, child.value2?.mean]).toEqual([132, 84]);
  });

  it("is still judged by their own range, and still urgent when dangerously high", () => {
    const child = run(own, true);
    expect(code(child, "latest_reading")).toBe("high_range");
    expect(code(child, "window_mean")).toBe("high_range");
    expect(run(none, true, [reading(185, 84)]).urgency?.trigger).toBe("bp_very_high");
  });
});

describe("reduceMeasurementSummary over archive rows", () => {
  const window = measurementFetchBounds({ preset: "custom", start: "2026-10-03", end: "2026-10-16" }, "Europe/London");
  const key: SummarySeriesKey = { memberId: CLINICAL_MEMBER, metric: "blood_glucose", customMetric: null, unit: "mmol/L" };
  const scope = { key, window: { startMs: window.startMs, endExclusiveMs: window.endExclusiveMs, tz: window.tz }, agpSlots: 48 };

  it("reduces the five originals before any plotting", () => {
    const s = reduceMeasurementSummary(clinicalArchiveRows(), {
      scope, policy: clinicalReportPolicy(), generatedAt: CLINICAL_AS_OF, complete: true, archive: READY_ARCHIVE, minor: false,
    });
    expect(s.mean).toBeCloseTo(7.58, 12);
    expect(s.percentages?.within).toBe(75);
    expect(s.counts?.within).toBe(4);
    expect(s.covered_seconds).toBe(3600);
    expect(s.profile?.map((p) => p.slot)).toEqual([18, 19, 20]);
    expect(s.glucose_estimates?.gmi_percent).toBeCloseTo(6.6, 1);
    expect(s.glucose_estimates?.cv_population_percent).toBeCloseTo(40, 0);
    expect(s.latest?.value).toBe(12);
    // The report scope's provenance is neutral: a condition never shows.
    expect(s.resolved_range?.label).toBe("Shared target");
    expect(() => reduceMeasurementSummary(clinicalArchiveRows(), {
      scope, policy: clinicalReportPolicy(), generatedAt: CLINICAL_AS_OF, complete: false, archive: READY_ARCHIVE, minor: false,
    })).toThrow(MeasurementSummaryIncomplete);
  });

  it("judges nothing for a person with no range of their own (unaccepted archive policy)", () => {
    for (const which of ["app", "report"] as const) {
      const policy = clinicalUnacceptedPolicy(which);
      expect(policy.resolved_range.label).toBe("No reference");
      expect(policy.suggested_range ?? null).toBeNull();
      const s = reduceMeasurementSummary(clinicalArchiveRows(), { scope, policy, generatedAt: CLINICAL_AS_OF, complete: true, archive: READY_ARCHIVE, minor: false });
      expect(s.n).toBe(5);
      expect(s.mean).toBeCloseTo(7.58, 12);
      expect(s.counts ?? null, which).toBeNull();
      expect(s.percentages ?? null, which).toBeNull();
      expect(s.suggested_range ?? null, which).toBeNull();
      expect((s.verdicts ?? []).filter((v) => v.basis === "latest_reading" || v.basis === "window_mean"), which).toEqual([]);
    }
  });

  it("keeps an excluded original as identity, never a value, and another person's rows out", () => {
    const rows = clinicalArchiveRows();
    rows.push({ ...rows[0], id: "x", canonical_status: "unconvertible", canonical_value: null, measured_at: "2026-10-16T09:30:00Z" } as typeof rows[0]);
    rows.push({ ...rows[0], id: "y", member_id: "someone-else", canonical_value: 30, measured_at: "2026-10-16T09:20:00Z" } as typeof rows[0]);
    const s = reduceMeasurementSummary(rows, {
      scope, policy: clinicalReportPolicy(), generatedAt: CLINICAL_AS_OF, complete: true, archive: READY_ARCHIVE, minor: false,
    });
    expect([s.n, s.n_total, s.excluded_unconvertible]).toEqual([5, 6, 1]);
    expect(s.latest_observation_excluded).toBe(true);
    expect(s.latest).toBeNull();
  });

  it("is unsupported for an unsupported registry and unavailable when incomplete", () => {
    const run = (complete: boolean, archive = READY_ARCHIVE) => archiveSummaryState(() => reduceMeasurementSummary(clinicalArchiveRows(),
      { scope, policy: clinicalReportPolicy(), generatedAt: CLINICAL_AS_OF, complete, archive, minor: false }));
    expect(run(true).status).toBe("ready");
    expect(run(false).status).toBe("unavailable");
    expect(run(true, { ...READY_ARCHIVE, status: "unsupported" }).status).toBe("unsupported");
  });
});

describe("archivePolicies", () => {
  it("reads the exported metadata and selects a series' policy by its exact scope", () => {
    const meta = clinicalPolicyMetadata("m1");
    const p = archivePolicies(meta);
    expect(p.status).toBe("ready");
    if (p.status !== "ready") return;
    const key: SummarySeriesKey = { memberId: "m1", metric: "blood_glucose", customMetric: null, unit: "mmol/L" };
    expect(policyFor(p.report, key)?.resolved_range.label).toBe("Shared target");
    // Only the person's own range is archived: the condition-based proposal is a live-app suggestion.
    expect(policyFor(p.app, key)?.resolved_range.label).toBe("Personal target");
    expect(policyFor(p.app, key)?.suggested_range ?? null).toBeNull();
    expect(policyFor(p.app, { ...key, memberId: "m2" })).toBeNull();
    expect(policyFor(p.app, { ...key, metric: "heart_rate", unit: "bpm" })).toBeNull();
  });

  it("matches a custom series by its trimmed unit, no unit as empty", () => {
    const policy = clinicalReportPolicy();
    const custom = (unit: string | null) => ({ member_id: "m1", metric_type: "other", custom_metric: "Water", unit, policy });
    const key: SummarySeriesKey = { memberId: "m1", metric: "other", customMetric: "Water", unit: "cups" };
    expect(policyFor([custom(" cups ")], key)).toBe(policy);
    expect(policyFor([custom(null)], { ...key, unit: "" })).toBe(policy);
    expect(policyFor([custom("L")], key)).toBeNull();
  });

  it("is absent on an older archive and unsupported for a future version", () => {
    expect(archivePolicies({ manifest: {} }).status).toBe("absent");
    expect(archivePolicies(null).status).toBe("absent");
    expect(archivePolicies({ measurement_policy_version: 99, resolved_measurement_ranges: { version: 99 } }).status).toBe("unsupported");
    const meta = clinicalPolicyMetadata();
    expect(archivePolicies({ ...meta, resolved_measurement_ranges: { ...meta.resolved_measurement_ranges, policy_version: 2 } }).status).toBe("unsupported");
  });
});
