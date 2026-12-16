/**
 * The live web query adapter over the pure summary contract
 * (`measurementSummary.ts`). One complete, policy-bearing server summary per exact scope; the
 * response series is selected by member/metric/custom name and exact unit, then validated by
 * `summaryForScope`. No `max_points`, no local band resolution, no cross-scope placeholder.
 *
 * TWIN: Android/iOS repository `measurementSummaries(familyId, scope)`.
 */
import { useQueries, useQuery } from "@tanstack/react-query";
import { useCallback, useMemo } from "react";
import { api, sessionEpoch } from "./api";
import { summaryForScope, SUMMARY_UNAVAILABLE, type SummaryScope, type SummaryState } from "./measurementSummary";
import { measurementFetchBounds, type MeasurementWindow } from "./timeRange";
import type { Measurement, MetricType, SeriesSummary } from "./types";
import { metricDefinition } from "./units";
import { effectiveTimeZone, isoDateInZone } from "./utils";
import { readBudgetErrorMessage } from "@/lib/readBudgetMessages";

/** Label-only, capture and non-glucose analytics read hist 12 / AGP 0; glucose analytics adds AGP 48. */
export const SUMMARY_HIST_BINS = 12;
export const SUMMARY_AGP_SLOTS = 48;

/** The canonical unit of a known metric, or the custom subseries' own unit. */
export function summaryUnitFor(metric: MetricType, customUnit: string | null | undefined): string | null {
  return metric === "other" ? (customUnit ?? "") : metricDefinition(metric)?.canonical_unit ?? null;
}

export function summaryScope(
  memberId: string,
  metric: MetricType,
  customMetric: string | null | undefined,
  customUnit: string | null | undefined,
  window: MeasurementWindow,
  options: { histBins?: number; agpSlots?: number } = {},
): SummaryScope {
  return {
    memberId, metric, customMetric: customMetric ?? null, unit: summaryUnitFor(metric, customUnit), window,
    histBins: options.histBins ?? SUMMARY_HIST_BINS, agpSlots: options.agpSlots ?? 0,
  };
}

export function summaryScopeKey(familyId: string | undefined, scope: SummaryScope | null) {
  return ["measurements", familyId, String(sessionEpoch() ?? ""), "summary-scope", scope?.memberId, scope?.metric,
    scope?.customMetric ?? "", scope?.unit ?? "", scope?.window.start, scope?.window.end, scope?.window.tz, 1, 1,
    scope?.histBins, scope?.agpSlots] as const;
}

/** Pick this scope's series out of the endpoint's array (exact unit for a custom series). */
export function selectScopeSummary(rows: SeriesSummary[] | undefined, scope: SummaryScope): SeriesSummary | null {
  return (rows ?? []).find(s => s.member_id === scope.memberId && s.metric_type === scope.metric &&
    (s.custom_metric ?? null) === scope.customMetric && (s.unit ?? null) === scope.unit) ?? null;
}

function fetchScope(familyId: string, scope: SummaryScope) {
  return api.getMeasurementsSummary(familyId, {
    member_id: scope.memberId,
    metric_type: scope.metric,
    custom_metric: scope.customMetric ?? undefined,
    start: scope.window.start,
    end: scope.window.end,
    tz: scope.window.tz,
    hist_bins: scope.histBins,
    agp_slots: scope.agpSlots,
  });
}

export function summaryScopeQuery(familyId: string | undefined, scope: SummaryScope | null) {
  return {
    queryKey: summaryScopeKey(familyId, scope),
    queryFn: () => fetchScope(familyId!, scope!),
    enabled: !!familyId && !!scope,
  };
}

export interface MeasurementSummaryResult {
  state: SummaryState;
  isLoading: boolean;
  isError: boolean;
  /** The exact sentence for a read-budget refusal (e.g. measurement_summary_too_large). */
  budgetMessage: string | null;
  refetch: () => void;
}

export function useMeasurementSummary(familyId: string | undefined, scope: SummaryScope | null): MeasurementSummaryResult {
  const query = useQuery(summaryScopeQuery(familyId, scope));
  const state = useMemo<SummaryState>(
    () => (scope && query.data ? summaryForScope(selectScopeSummary(query.data, scope), scope) : { status: "unavailable", message: SUMMARY_UNAVAILABLE }),
    [query.data, scope],
  );
  return {
    state, isLoading: query.isLoading, isError: query.isError,
    budgetMessage: query.isError ? readBudgetErrorMessage(query.error) : null,
    refetch: () => void query.refetch(),
  };
}

function seriesOf(m: Measurement): string {
  return `${m.member_id}|${m.metric_type}|${m.custom_metric ?? ""}|${m.metric_type === "other" ? m.unit ?? "" : ""}`;
}

/** The visible-span scope for a group of rows of one series: their oldest to newest account dates. */
export function visibleSpanScope(rows: Measurement[], tz: string = effectiveTimeZone()): SummaryScope | null {
  const dates = rows.map(r => isoDateInZone(r.measured_at, tz)).filter((d): d is string => d !== null).sort();
  if (!rows.length || !dates.length) return null;
  const first = rows[0];
  try {
    const window = measurementFetchBounds({ preset: "custom", start: dates[0], end: dates[dates.length - 1] }, tz);
    return summaryScope(first.member_id, first.metric_type, first.custom_metric, first.unit, window);
  } catch {
    return null;
  }
}

/**
 * Per-reading label policy: one deduplicated label-only summary per visible series span. Each
 * row is then judged on its own canonical values (`readingStatus`), never on another row's
 * or the window's latest verdict.
 */
export function useReadingPolicies(familyId: string | undefined, rows: Measurement[]): (row: Measurement) => SummaryState {
  const scopes = useMemo(() => {
    const groups = new Map<string, Measurement[]>();
    for (const r of rows) groups.set(seriesOf(r), [...(groups.get(seriesOf(r)) ?? []), r]);
    return [...groups.entries()].map(([key, group]) => [key, visibleSpanScope(group)] as const);
  }, [rows]);
  const results = useQueries({ queries: scopes.map(([, scope]) => summaryScopeQuery(familyId, scope)) });
  const states = scopes.map(([key, scope], i) => {
    const data = results[i]?.data;
    const state: SummaryState = scope && data
      ? summaryForScope(selectScopeSummary(data, scope), scope)
      : { status: "unavailable", message: SUMMARY_UNAVAILABLE, ...(results[i]?.isLoading ? { pending: true } : {}) };
    return [key, state] as const;
  });
  const signature = states.map(([k, s]) => `${k}:${s.status}:${s.status === "ready" ? s.summary.generated_at : s.pending ?? ""}`).join(",");
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const table = useMemo(() => new Map(states), [signature]);
  return useCallback(
    (row: Measurement) => table.get(seriesOf(row)) ?? { status: "unavailable", message: SUMMARY_UNAVAILABLE },
    [table],
  );
}
