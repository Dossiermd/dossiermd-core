/**
 * The one pure presentation adapter over the server's complete window summary
 * (`SeriesSummaryOut`). It checks a response belongs to the scope on screen, projects it for
 * display, and classifies single observations against the response's SERVER-RESOLVED range.
 * It never reduces readings into a statistic and never resolves a band locally.
 *
 * No API, provider or query imports: this file is shared by live surfaces, tests and twins.
 * TWIN: Android ui/MeasurementSummary.kt ↔ iOS UI/MeasurementSummary.swift (same copy, same
 * scope rules, same classifier). Python authority: app/services/measurement_policy.py
 * classify_component / classify_range.
 */
import type { MeasurementWindow } from "./timeRange";
import { isCumulativeMetric, type BandVerdict } from "./schedule";
import type { Measurement, MetricType, SeriesSummary } from "./types";
import { isoDateInZone } from "./utils";
import { convertMetricValueChecked, measurementForComputation, metricValueOrNull, normaliseMeasurementUnit, seriesSummaryForDisplay } from "./units";

export const SUMMARY_POLICY_VERSION = 1;
export const SUMMARY_CANONICAL_VERSION = 1;

// Exact copy. TWIN: ui/MeasurementSummary.kt / UI/MeasurementSummary.swift.
export const SUMMARY_UNAVAILABLE = "Measurement summary unavailable.";
export const SUMMARY_UNAVAILABLE_OFFLINE = "Summary unavailable offline for this window";
export const SUMMARY_UNSUPPORTED = "This summary version is not supported.";
export const SUMMARY_SPARSE = "More readings are needed. GMI, variability and range shares appear from 5 readings in this window.";
export const SUMMARY_ESTIMATE = "Estimate from logged readings";
export const SUMMARY_TIME_WEIGHTED = "Time-weighted between readings; each gap contributes at most 30 minutes.";
export const SUMMARY_SHARE_OF_READINGS = "Share of readings";
export const SUMMARY_SHARE_OF_LOGGED_DAYS = "Share of logged days";
export const SUMMARY_CONSENSUS_BANDS = "Consensus bands";
export const SUMMARY_NOT_COMPARABLE = "Not enough data to compare these windows.";
export const SUMMARY_STAGE2_READING = "Reading in the stage 2 range";
export const SUMMARY_BP_TARGET_PROMPT = "Set a personal blood pressure target with your clinician.";

/** `Latest reading · {date/time}` — the caller formats the instant in the account format. */
export function latestReadingLabel(formattedDateTime: string): string {
  return `Latest reading · ${formattedDateTime}`;
}

/** `14-day average · {start}–{end} · per reading` (`per logged day` for daily totals). */
export function windowAverageLabel(formattedStart: string, formattedEnd: string, dailyTotal = false): string {
  return `14-day average · ${formattedStart}–${formattedEnd} · ${dailyTotal ? "per logged day" : "per reading"}`;
}

export interface SummaryScope {
  memberId: string;
  metric: MetricType;
  customMetric: string | null;
  /** Exact custom subseries unit; the canonical unit for known metrics. */
  unit: string | null;
  window: MeasurementWindow;
  histBins: number;
  agpSlots: number;
}

export type SummaryState =
  | { status: "ready"; summary: SeriesSummary }
  /** `pending`: no answer yet, as opposed to a read that failed. */
  | { status: "unavailable" | "unsupported"; message: string; pending?: true };

export type ResolvedRange = NonNullable<SeriesSummary["resolved_range"]>;

const unavailable = (): SummaryState => ({ status: "unavailable", message: SUMMARY_UNAVAILABLE });

/**
 * A response is interpretable only for the exact scope that asked for it: same person,
 * series, unit, both requested instants and zone, known versions and `complete === true`.
 * Observation start/end are facts, not the request — they are never compared here.
 */
export function summaryForScope(summary: SeriesSummary | null | undefined, scope: SummaryScope): SummaryState {
  if (!summary) return unavailable();
  const policy = summary.policy_version ?? null;
  const canonical = summary.canonical_version ?? null;
  if (policy === null || canonical === null) return unavailable();
  if (policy !== SUMMARY_POLICY_VERSION || canonical !== SUMMARY_CANONICAL_VERSION)
    return { status: "unsupported", message: SUMMARY_UNSUPPORTED };
  if (summary.complete !== true) return unavailable();
  if (summary.member_id !== scope.memberId || summary.metric_type !== scope.metric ||
      (summary.custom_metric ?? null) !== scope.customMetric || (summary.unit ?? null) !== scope.unit)
    return unavailable();
  if (!summary.window_start || !summary.window_end_exclusive || summary.tz !== scope.window.tz ||
      Date.parse(summary.window_start) !== scope.window.startMs ||
      Date.parse(summary.window_end_exclusive) !== scope.window.endExclusiveMs)
    return unavailable();
  return { status: "ready", summary };
}

/**
 * An egress summary (hub tile, report, archive snapshot) whose scope the server resolver owns:
 * only its versions, completeness and finite headline figures are checked here. Unknown
 * versions are unsupported; absent `complete` is false; a nonfinite figure is unavailable.
 */
export function egressSummaryState(summary: SeriesSummary | null | undefined): SummaryState {
  if (!summary || summary.policy_version == null || summary.canonical_version == null) return unavailable();
  if (summary.policy_version !== SUMMARY_POLICY_VERSION || summary.canonical_version !== SUMMARY_CANONICAL_VERSION)
    return { status: "unsupported", message: SUMMARY_UNSUPPORTED };
  const figures = [summary.n, summary.mean, summary.min, summary.max];
  if (figures.some((v) => typeof v === "number" && !Number.isFinite(v))) return unavailable();
  return summary.complete === true ? { status: "ready", summary } : unavailable();
}

/**
 * Display-only projection: absolute values, range edges, profile and histogram convert once;
 * spreads and deltas scale without an offset; percentages, GMI, CV, counts, timestamps and
 * codes stay. Never stored as a canonical DTO; the input is not mutated. Null when any
 * supplied number cannot be shown in `displayUnit`. Consensus tables stay per unit (select
 * by unit; they are never converted from the other table).
 */
export function summaryForDisplay(summary: SeriesSummary, displayUnit: string): SeriesSummary | null {
  const base = seriesSummaryForDisplay(summary, displayUnit);
  if (base === null) return null;
  if (base === summary) return summary;
  const metric = summary.metric_type;
  const to = base.unit ?? displayUnit;
  let failed = false;
  const conv = <T extends number | null | undefined>(v: T, kind: "value" | "spread" = "value"): T => {
    if (v == null) return v;
    const out = metricValueOrNull(metric, v, summary.unit, to, kind);
    if (out === null) failed = true;
    return (out ?? v) as T;
  };
  const range = summary.resolved_range;
  const projectedRange: SeriesSummary["resolved_range"] = range
    ? (() => {
        const from = range.unit ?? summary.unit;
        const edge = (v: number | null | undefined) => {
          if (v == null) return v ?? null;
          const out = metricValueOrNull(metric, v, from, to, "value");
          if (out === null) failed = true;
          return out;
        };
        return { ...range, unit: normaliseMeasurementUnit(metric, to) ?? to, low: edge(range.low), high: edge(range.high),
          target: edge(range.target), value2_low: edge(range.value2_low), value2_high: edge(range.value2_high) };
      })()
    : range;
  const trend = (t: SeriesSummary["trend"]) => (t ? { ...t, delta: conv(t.delta, "spread") } : t);
  const shownUnit = normaliseMeasurementUnit(metric, to) ?? to;
  const bandEdge = (v: number | null | undefined, from: string | null | undefined) => {
    if (v == null) return v ?? null;
    const out = metricValueOrNull(metric, v, from ?? summary.unit, to, "value");
    if (out === null) failed = true;
    return out;
  };
  const out: SeriesSummary = {
    ...base,
    resolved_range: projectedRange,
    latest: summary.latest ? { ...summary.latest, value: conv(summary.latest.value), value2: conv(summary.latest.value2) } : summary.latest,
    trend: trend(summary.trend),
    value2: base.value2 && summary.value2 ? { ...base.value2, trend: trend(summary.value2.trend) } : base.value2,
    verdicts: (summary.verdicts ?? []).map(v => ({ ...v, value: conv(v.value), value2: conv(v.value2) })),
    urgency: summary.urgency ? { ...summary.urgency, value: conv(summary.urgency.value), value2: conv(summary.urgency.value2) } : summary.urgency,
    daily_totals: summary.daily_totals
      ? { ...summary.daily_totals, mean: conv(summary.daily_totals.mean), min: conv(summary.daily_totals.min),
          max: conv(summary.daily_totals.max), first: conv(summary.daily_totals.first), last: conv(summary.daily_totals.last),
          median: conv(summary.daily_totals.median), p25: conv(summary.daily_totals.p25), p75: conv(summary.daily_totals.p75),
          // Cumulative metrics have no affine offset, so totals and spreads scale only.
          total: conv(summary.daily_totals.total, "spread"), sd: conv(summary.daily_totals.sd, "spread"),
          sd_population: conv(summary.daily_totals.sd_population, "spread"),
          histogram: summary.daily_totals.histogram?.map(b => ({ ...b, lo: conv(b.lo), hi: conv(b.hi) })),
          by_weekday: summary.daily_totals.by_weekday?.map(w => ({ ...w, mean: conv(w.mean) })) }
      : summary.daily_totals,
    // Band edges follow the display unit; counts, seconds and inclusivity are facts and stay.
    bands: (summary.bands ?? []).map(b => ({ ...b, unit: shownUnit, lo: bandEdge(b.lo, b.unit), hi: bandEdge(b.hi, b.unit) })),
    consensus_distributions: summary.consensus_distributions ?? {},
  };
  return failed ? null : out;
}

/** The share-method caption for a response's `range_method`; null when unavailable. */
export function summaryMethodLabel(method: SeriesSummary["range_method"] | null | undefined): string | null {
  switch (method) {
    case "time_weighted_linear_gap_capped_30m": return SUMMARY_TIME_WEIGHTED;
    case "per_reading": return SUMMARY_SHARE_OF_READINGS;
    case "per_account_day": return SUMMARY_SHARE_OF_LOGGED_DAYS;
    default: return null;
  }
}

type Field = "value" | "value2";

/** Python `component_reference_reason`: why a component cannot be classified, or null. */
export function componentReferenceReason(range: ResolvedRange, field: Field): "no_reference" | "reference_unavailable" | null {
  const [lowKey, highKey] = field === "value" ? (["low", "high"] as const) : (["value2_low", "value2_high"] as const);
  const states = [range.states?.[lowKey] ?? "unavailable", range.states?.[highKey] ?? "unavailable"];
  if (states.includes("unavailable")) return "reference_unavailable";
  const low = range[lowKey] ?? null;
  const high = range[highKey] ?? null;
  // A partial override can cross the remaining fallback edge: never classify an inverted band.
  if (low !== null && high !== null && low > high) return "reference_unavailable";
  return states.includes("available") ? null : "no_reference";
}

/** Python `component_band_complete`: the person's own band has BOTH edges and can be judged. */
export function componentBandComplete(range: ResolvedRange, field: Field): boolean {
  const [low, high] = field === "value" ? [range.low, range.high] : [range.value2_low, range.value2_high];
  return componentReferenceReason(range, field) === null && low != null && high != null;
}

/** Python `classify_component`: an available edge is included, an absent edge is open. */
export function classifyComponent(value: number, range: ResolvedRange, field: Field): BandVerdict {
  if (!Number.isFinite(value) || componentReferenceReason(range, field) !== null) return null;
  const low = (field === "value" ? range.low : range.value2_low) ?? null;
  const high = (field === "value" ? range.high : range.value2_high) ?? null;
  if (high !== null && value > high) return "high";
  if (low !== null && value < low) return "low";
  // No false "within": it needs BOTH edges; a one-sided range only reports the outside direction.
  return low !== null && high !== null ? "normal" : null;
}

/**
 * Python `classify_range`: high wins a split; within needs BOTH edges of the person's own band
 * (B3, user-owned ranges). `paired` forces a two-value metric (blood pressure): within then needs
 * BOTH pairs, while a high/low on either pair still reports. Left undefined it is inferred from
 * the range (a diastolic edge present), as the server does.
 */
export function classifyRange(value: number, value2: number | null | undefined, range: ResolvedRange, paired?: boolean): BandVerdict {
  const isPaired = paired ?? ((range.states?.value2_low ?? "unavailable") !== "absent" || (range.states?.value2_high ?? "unavailable") !== "absent");
  if (!isPaired) return classifyComponent(value, range, "value");
  // A failed conversion / inverted band on either pair is never judged.
  if (componentReferenceReason(range, "value") === "reference_unavailable" ||
      componentReferenceReason(range, "value2") === "reference_unavailable") return null;
  const primary = classifyComponent(value, range, "value");
  const secondary = value2 != null ? classifyComponent(value2, range, "value2") : null;
  if (primary === "high" || secondary === "high") return "high";
  if (primary === "low" || secondary === "low") return "low";
  return primary === "normal" && secondary === "normal" ? "normal" : null;
}

function inWindow(iso: string, s: SeriesSummary): boolean {
  const t = Date.parse(iso);
  return !!s.window_start && !!s.window_end_exclusive && Number.isFinite(t) &&
    t >= Date.parse(s.window_start) && t < Date.parse(s.window_end_exclusive);
}

function sameSeries(memberId: string, metric: string, custom: string | null | undefined, s: SeriesSummary): boolean {
  return memberId === s.member_id && metric === s.metric_type && (custom ?? null) === (s.custom_metric ?? null);
}

/**
 * One saved observation against the delivered canonical policy (never a display-projected
 * summary). Null means the label is unavailable: wrong person/series/unit, outside the
 * response window, excluded/unconvertible row, or no classifiable reference. A cumulative
 * series is null too: its band is a per-DAY total (server basis "daily_total"), and one
 * logged amount is not a day's total.
 */
export function readingStatus(reading: Measurement, policyState: SummaryState): BandVerdict {
  if (policyState.status !== "ready") return null;
  const s = policyState.summary;
  if (isCumulativeMetric(reading.metric_type, reading.custom_metric) || s.daily_totals) return null;
  const range = s.resolved_range;
  if (!range || !sameSeries(reading.member_id, reading.metric_type, reading.custom_metric, s) || !inWindow(reading.measured_at, s)) return null;
  const c = measurementForComputation(reading);
  if (!c) return null;
  if (s.metric_type === "other" ? (c.unit ?? "") !== (s.unit ?? "") : c.unit !== range.unit) return null;
  return classifyRange(c.value, c.value2, range, s.metric_type === "blood_pressure");
}

export interface CaptureDraft {
  memberId: string;
  metric: MetricType;
  customMetric: string | null;
  unit: string | null;
  measuredAt: string;
  value: number;
  value2: number | null;
}

/**
 * An unsaved draft against the same validated canonical policy. Only the draft's own entered
 * values are converted (checked) into the policy unit; it never joins saved rows or a summary.
 * Null for a cumulative series, whose band is a per-day total (see `readingStatus`).
 */
export function captureStatus(draft: CaptureDraft, policyState: SummaryState): BandVerdict {
  if (policyState.status !== "ready") return null;
  const s = policyState.summary;
  if (isCumulativeMetric(draft.metric, draft.customMetric) || s.daily_totals) return null;
  const range = s.resolved_range;
  if (!range || !sameSeries(draft.memberId, draft.metric, draft.customMetric, s) || !inWindow(draft.measuredAt, s)) return null;
  if (draft.metric === "other" && (draft.unit ?? "") !== (s.unit ?? "")) return null;
  const to = range.unit ?? s.unit;
  const convert = (v: number) => {
    const r = convertMetricValueChecked(draft.metric, v, draft.unit, to);
    return r.status === "ok" ? r.value : null;
  };
  const value = convert(draft.value);
  if (value === null) return null;
  let value2: number | null = null;
  if (draft.value2 != null) {
    value2 = convert(draft.value2);
    if (value2 === null) return null;
  }
  return classifyRange(value, value2, range, draft.metric === "blood_pressure");
}

function civilDay(iso: string, tz: string): number | null {
  const day = isoDateInZone(iso, tz);
  const ms = day === null ? NaN : Date.parse(`${day}T00:00:00Z`);
  return Number.isFinite(ms) ? ms / 86_400_000 : null;
}

function accountDays(s: SeriesSummary): number | null {
  if (!s.window_start || !s.window_end_exclusive) return null;
  const a = civilDay(s.window_start, s.tz);
  const b = civilDay(s.window_end_exclusive, s.tz);
  return a === null || b === null ? null : b - a;
}

export type SummaryComparison = { status: "ready"; current: number; previous: number; delta: number } | { status: "insufficient" };

/**
 * Two adjacent, equally sized account-calendar windows of one series under one policy.
 * Delta is `current - previous` (never a relative change); anything else is insufficient.
 */
export function compareMeasurementSummaries(
  current: SeriesSummary | null | undefined,
  previous: SeriesSummary | null | undefined,
  basis: "window_mean" | "window_range_share",
): SummaryComparison {
  const insufficient: SummaryComparison = { status: "insufficient" };
  if (!current || !previous) return insufficient;
  for (const s of [current, previous])
    if (s.complete !== true || s.policy_version !== SUMMARY_POLICY_VERSION || s.canonical_version !== SUMMARY_CANONICAL_VERSION ||
        s.analytics_tier !== "full") return insufficient;
  if (current.member_id !== previous.member_id || current.metric_type !== previous.metric_type ||
      (current.custom_metric ?? null) !== (previous.custom_metric ?? null) || current.unit !== previous.unit ||
      current.tz !== previous.tz || !current.window_start || previous.window_end_exclusive == null ||
      Date.parse(previous.window_end_exclusive) !== Date.parse(current.window_start)) return insufficient;
  const days = accountDays(current);
  if (days === null || days !== accountDays(previous)) return insufficient;
  let a: number | null | undefined;
  let b: number | null | undefined;
  if (basis === "window_mean") {
    a = current.daily_totals ? current.daily_totals.mean : current.mean;
    b = previous.daily_totals ? previous.daily_totals.mean : previous.mean;
  } else {
    if (current.range_method !== previous.range_method || current.percentages?.denominator_unit !== previous.percentages?.denominator_unit ||
        JSON.stringify(current.resolved_range) !== JSON.stringify(previous.resolved_range)) return insufficient;
    a = current.percentages?.within;
    b = previous.percentages?.within;
  }
  if (a == null || b == null || !Number.isFinite(a) || !Number.isFinite(b)) return insufficient;
  return { status: "ready", current: a, previous: b, delta: a - b };
}
