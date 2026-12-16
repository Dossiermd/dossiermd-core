// The shared wire cases and the clinical oracle rows, never a second
// set of expected numbers. TWIN: Android ui/MeasurementSummaryTest.kt / iOS MeasurementSummaryTests.swift.
import wire from "../../../tests/fixtures/measurement_summary_contract_v1.json";
import clinical from "../../../tests/fixtures/clinical_correctness.json";
import type { QueryClient } from "@tanstack/react-query";
import type { ResolvedRange, SummaryScope } from "../lib/measurementSummary";
import { summaryScopeKey, summaryUnitFor, visibleSpanScope } from "../lib/useMeasurementSummary";
import type { MeasurementWindow } from "../lib/timeRange";
import type { Measurement, SeriesSummary } from "../lib/types";

type CaseName =
  | keyof typeof wire.cases
  | `condition:${keyof typeof wire.condition_summaries}`
  | `accepted:${keyof typeof wire.accepted_condition_summaries}`;

/**
 * A structured clone of one shared wire case. `condition:*` reads condition_summaries (nothing
 * accepted: the band is only a suggestion), `accepted:*` reads accepted_condition_summaries (the
 * same band stored as the person's own range).
 */
export function summaryCase(name: CaseName | string): SeriesSummary {
  const [group, key] = name.startsWith("condition:") ? ["condition_summaries", name.slice(10)]
    : name.startsWith("accepted:") ? ["accepted_condition_summaries", name.slice(9)] : ["cases", name];
  const table = (wire as unknown as Record<string, Record<string, unknown>>)[group];
  if (!table || !(key in table)) throw new Error(`Unknown summary case: ${name}`);
  return structuredClone(table[key]) as SeriesSummary;
}

function civil(iso: string, tz: string): string {
  return new Intl.DateTimeFormat("en-CA", { timeZone: tz, year: "numeric", month: "2-digit", day: "2-digit" }).format(new Date(iso));
}

/** The window the response answered, from its own explicit bounds and zone. */
export function windowFor(summary: SeriesSummary): MeasurementWindow {
  const start = summary.window_start!;
  const end = summary.window_end_exclusive!;
  const startDate = civil(start, summary.tz);
  const last = new Date(Date.parse(end) - 1).toISOString();
  const endDate = civil(last, summary.tz);
  return { start, end, tz: summary.tz, startDate, endDate, startMs: Date.parse(start), endExclusiveMs: Date.parse(end),
    calendarDays: (Date.parse(`${endDate}T00:00:00Z`) - Date.parse(`${startDate}T00:00:00Z`)) / 86_400_000 + 1 };
}

/** Request options are explicit: glucose analytics 12/48, everything else (and labels) 12/0. */
export function scopeFor(summary: SeriesSummary, options: { histBins?: number; agpSlots?: number } = {}): SummaryScope {
  return {
    memberId: summary.member_id!,
    metric: summary.metric_type,
    customMetric: summary.custom_metric ?? null,
    unit: summary.unit ?? null,
    window: windowFor(summary),
    histBins: options.histBins ?? 12,
    agpSlots: options.agpSlots ?? (summary.metric_type === "blood_glucose" ? 48 : 0),
  };
}

type Edges = { low?: number | null; high?: number | null; target?: number | null; value2_low?: number | null; value2_high?: number | null };

/**
 * A server-shaped resolved range: every supplied edge is available and included, every missing
 * edge absent. Only for tests that need a band the server would deliver (labels use the wire cases).
 */
export function resolvedBand(unit: string | null, edges: Edges, label: ResolvedRange["label"] = "General reference"): ResolvedRange {
  const state = (v: number | null | undefined) => (v == null ? "absent" : "available") as "absent" | "available";
  const source = (v: number | null | undefined) => (v == null ? "none" : "general") as "none" | "general";
  const keys = ["low", "high", "target", "value2_low", "value2_high"] as const;
  return {
    unit, low: edges.low ?? null, high: edges.high ?? null, target: edges.target ?? null,
    value2_low: edges.value2_low ?? null, value2_high: edges.value2_high ?? null,
    states: Object.fromEntries(keys.map(k => [k, state(edges[k])])) as ResolvedRange["states"],
    sources: Object.fromEntries(keys.map(k => [k, source(edges[k])])) as ResolvedRange["sources"],
    lo_inclusive: true, hi_inclusive: true, lo2_inclusive: true, hi2_inclusive: true, label,
  };
}

/**
 * Seed the complete label summary `useReadingPolicies` asks for over `rows` (one series), carrying
 * `range` as its server-resolved policy — so a component test reads a DELIVERED policy, never a
 * local default. Null `range` seeds a summary with no reference.
 */
export function seedReadingPolicy(qc: QueryClient, familyId: string, rows: Measurement[], range: ResolvedRange | null,
  over: Partial<SeriesSummary> = {}): void {
  const scope = visibleSpanScope(rows);
  if (!scope) throw new Error("rows have no visible span");
  const summary = {
    ...summaryCase("complete"), member_id: scope.memberId, metric_type: scope.metric, custom_metric: scope.customMetric,
    unit: scope.unit, window_start: scope.window.start, window_end_exclusive: scope.window.end, tz: scope.window.tz,
    resolved_range: range, profile: [], daily_totals: null, latest: null, trend: null, verdicts: [], urgency: null, ...over,
  } as SeriesSummary;
  qc.setQueryData(summaryScopeKey(familyId, scope), [summary]);
}

/**
 * A server-shaped answer to one `GET /measurements/summary` request (fetch-mock tests): the
 * requested person/series/window, complete, carrying `ranges[metric]` as the resolved policy.
 */
export function summaryResponseFor(url: URL, ranges: Partial<Record<string, ResolvedRange>>): SeriesSummary[] {
  const q = url.searchParams;
  const metric = (q.get("metric_type") ?? "blood_glucose") as SeriesSummary["metric_type"];
  const custom = q.get("custom_metric");
  return [{
    ...summaryCase("complete"), member_id: q.get("member_id"), metric_type: metric, custom_metric: custom,
    unit: summaryUnitFor(metric, null), window_start: q.get("start"), window_end_exclusive: q.get("end"),
    tz: q.get("tz") ?? "UTC", resolved_range: ranges[metric] ?? null, profile: [], daily_totals: null,
    latest: null, trend: null, verdicts: [], urgency: null,
  } as SeriesSummary];
}

/** The five clinical originals, hydrated with their independently expected canonical lane. */
export function clinicalRows(memberId = summaryCase("complete").member_id!): Measurement[] {
  return clinical.readings.map((r, i) => ({
    id: `clinical-${i + 1}`,
    member_id: memberId,
    metric_type: "blood_glucose",
    custom_metric: null,
    measured_at: new Date(r.measured_at).toISOString(),
    value: r.value,
    value2: null,
    unit: r.unit,
    notes: null,
    source: "manual",
    canonical_value: r.expected_canonical_value,
    canonical_value2: null,
    canonical_unit: "mmol/L",
    canonical_status: "ready",
    canonical_version: 1,
  }) as Measurement);
}
