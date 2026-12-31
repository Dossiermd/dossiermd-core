import { measurementDailyForDisplay, measurementForComputation, measurementForDisplay } from "@/lib/units";
import { type Query, useQueries, useQuery, type UseQueryResult } from "@tanstack/react-query";
import { useMemo } from "react";
import { api, ApiError } from "@/lib/api";
import {
  canRenderBuckets,
  BUCKET_MAX_DAYS,
  bucketPlan,
  bucketToPoint,
  edgeBucket,
  fallbackIsRecoverable,
  fallbackNote,
  fallbackReason,
  grainAfterRawRefusal,
  grainForSpan,
  isRawWindowRefusal,
  RAW_ANALYTICS_DAYS,
  RAW_ESCAPE_DAYS,
  RAW_PROMOTE_MAX_READINGS,
  rawRefusedNote,
  shouldPromoteToRaw,
  windowBuckets,
  type BucketPoint,
  type FallbackReason,
  type Grain,
} from "@/lib/rollup";
import { measurementSeriesKey } from "@/lib/schedule";
import { clampMeasurementWindow, measurementContains, type MeasurementWindow, type TimeRangeSel } from "@/lib/timeRange";
import type { MeasurementDaily, MeasurementIndex, MetricType, RollupCoverage, SeriesSummary } from "@/lib/types";

/**
 * The ONE chart-series fetcher for a measurement metric — used by the Measurements page and
 * the person-page MeasurementsCard, so the routing can never drift between them.
 *
 * It routes the visible window to raw readings / hourly buckets / daily buckets (lib/rollup.ts),
 * then honours the rollup coverage envelope: while the aggregate cache is missing or rebuilding
 * — and when a bucket mixed units, which we must never unit-convert — it falls back to RAW over
 * a bounded window and says so through `note`. A usable bucketed window holding only a few
 * readings is re-fetched as those readings (`promoted`). `grain` is what the chart actually got,
 * so the chart labels itself honestly ("daily mean, shaded daily range").
 */
export interface MeasurementSeriesResult {
  points: BucketPoint[];
  units: string[];
  retainedCount: number;
  selectedUnit: string | undefined;
  buckets?: MeasurementDaily[];
  /** The grain the returned points ARE (not the one the window asked for — a coverage
   *  fallback downgrades to "raw"). */
  grain: Grain;
  coverage: RollupCoverage | null;
  /** A one-line caveat to render under the chart, or null when the series is plain. */
  note: string | null;
  /** Which fallback we're in, or null. Lets the caller distinguish "nothing is being
   *  rebuilt, your readings are right there" from "wait for the rebuild". */
  fallback: FallbackReason | null;
  /** True when the fallback CLAMPED the window — i.e. the chart is showing less than was
   *  asked for. The caller must not present a clamped chart as the selected range. */
  clamped: boolean;
  /** How many days the clamp allowed, for the caller's own copy. */
  clampedDays: number;
  /** May the caller offer a "Show anyway" that re-fetches the full window raw? */
  canShowAnyway: boolean;
  /** A sparse bucketed window was re-fetched as raw readings:
   *  set as soon as the bucket count decides it, while the raw fetch may still be in flight. */
  promoted: boolean;
  /** The window the raw query covers, exactly as sent. A promoted page runs its reading-level
   *  analytics over THIS window, so the two land on one cache entry. */
  rawWindow: MeasurementWindow | null;
  /** The window actually fetched, epoch ms — the chart's sparse `domain`. `startMs` is
   *  null for "All". Memoised, so passing it straight through is safe. Pass it only to a
   *  raw-grain chart. */
  domain: { startMs: number | null; endMs: number };
  isLoading: boolean;
  /** A failed read must replace the chart with LoadError, including cached/partial points. */
  error: Error | null;
  refetch: () => void;
}

/**
 * The ONE raw-readings query descriptor for a metric series over a window. Shared so a caller
 * that needs raw over the same window (the analytics panel once the window is narrow enough)
 * lands on the same cache entry instead of firing a duplicate request. Keyed and filtered on the
 * custom series too: every custom series shares metric_type "other", so without it a promoted
 * mood window decrypted every custom reading the person ever logged.
 */
export function rawSeriesQuery(
  familyId: string | undefined,
  memberId: string | undefined,
  metricType: MetricType,
  customMetric: string | null,
  win: Pick<MeasurementWindow, "start" | "end" | "tz"> | null,
) {
  return {
    queryKey: [
      "measurements",
      familyId,
      memberId,
      "series",
      metricType,
      customMetric ?? "",
      win?.start ?? "",
      win?.end ?? "",
      win?.tz ?? "",
    ],
    queryFn: () =>
      api.listMeasurements(familyId!, {
        member_id: memberId,
        metric_type: metricType,
        custom_metric: customMetric ?? undefined,
        start: win?.start,
        end: win?.end,
        tz: win?.tz,
        // The same number as the promotion cap, so a promoted window is never decimated and
        // reading-level statistics over it stay exact.
        max_points: RAW_PROMOTE_MAX_READINGS,
      }),
  };
}

/** The rate-limit store is down. The raw reads do not need it. */
export function isStoreUnavailable(error: unknown): boolean {
  return error instanceof ApiError && error.status === 503
    && (error.detail as { code?: string } | undefined)?.code === "security_store_unavailable";
}

/** A missing rate-limit store also answers 503, but the index has a read that does not need it. */
export const isBusy = (error: unknown): error is ApiError => error instanceof ApiError
  && (error.status === 429 || (error.status === 503 && !isStoreUnavailable(error)));

/** When to ask a busy server again: when it says, from five seconds to an hour, else in a minute. */
export const busyRetryMs = (error: ApiError) => {
  const seconds = error.foregroundRetry?.wait.retryAfterSeconds ?? error.retryAfterSeconds ?? 60;
  return Math.min(Math.max(seconds, 5), 3600) * 1000;
};

/** `newestOnly`: the window was too large to read, so a series that reports less often may be missing. */
export type HeldMeasurementIndex = MeasurementIndex & { newestOnly?: true };

/**
 * The person's measurement INDEX: the readings behind the metric picker, the defaults, the latest
 * figure and the card's recent list. Shared by the Measurements page, the person-page card and the
 * tiles (one query key, so one reader). The server opens a few readings of a dense series instead
 * of 90 days of them, so nothing here may draw a line from an index that is not `complete`.
 *
 * While the rate-limit store is down, the decimated window read answers instead. A window too large
 * to read at all is answered by the newest readings, which name the series that still report.
 */
export async function listMeasurementIndex(familyId: string, memberId: string): Promise<HeldMeasurementIndex> {
  try {
    return await api.getMeasurementIndex(familyId, memberId);
  } catch (e) {
    if (isStoreUnavailable(e)) {
      try {
        return { complete: true, readings: await api.listMeasurements(familyId, { member_id: memberId, max_points: 1000 }) };
      } catch (raw) {
        if (!isRawWindowRefusal(raw)) throw raw;
      }
    } else if (!isRawWindowRefusal(e)) throw e;
    return { complete: false, newestOnly: true, readings: await api.listMeasurements(familyId, { member_id: memberId, limit: 50 }) };
  }
}

export function measurementIndexQuery(familyId: string, memberId: string) {
  return {
    queryKey: ["measurements", familyId, memberId] as const,
    queryFn: () => listMeasurementIndex(familyId, memberId),
    // A busy server's refusal asks again by itself, also behind older readings: a deleted one
    // must not stay on screen.
    refetchInterval: ({ state }: Query<HeldMeasurementIndex>) => isBusy(state.error) ? busyRetryMs(state.error) : false,
  };
}

export function useMeasurementSeries({
  familyId,
  memberId,
  metricType,
  customMetric,
  customUnit,
  displayUnit,
  seriesKey,
  window: win,
  cumulative,
  enabled = true,
  showRawAnyway = false,
}: {
  familyId: string | undefined;
  memberId: string | undefined;
  metricType: MetricType;
  customMetric: string | null;
  customUnit?: string;
  /** The account's display unit for a known metric (`measurementDisplayUnit`): points and
   *  buckets are converted into it once, here. Omitted, they stay on the canonical axis. A
   *  custom series ignores it — its own unit is its scale. */
  displayUnit?: string | null;
  /** The active series key — keeps the raw rows for exactly this series. */
  seriesKey: string;
  range: TimeRangeSel;
  /** Null while custom fields are incomplete: no reads and no stale points. */
  window: MeasurementWindow | null;
  cumulative: boolean;
  enabled?: boolean;
  /** The user took the "Show anyway" escape: fetch the FULL selected window raw instead of
   *  the bounded fallback. Costs a wider decrypt, which is why it's opt-in rather than the
   *  default — but a user must never be unable to reach readings that exist. */
  showRawAnyway?: boolean;
}): MeasurementSeriesResult {
  const spanDays = win?.calendarDays ?? Infinity;
  const spanGrain = grainForSpan(spanDays);
  const on = !!familyId && !!memberId && enabled && !!win;
  // The raw-grain window's own read, FIRST: the server refuses a window holding more than 100,000
  // candidate readings (422 raw_window_too_large), and that window is then charted from buckets
  // (lib/rollup.ts `grainAfterRawRefusal`). The same cache entry as `raw` below, so an accepted
  // window is one request. A refused one is never asked raw again — no Show anyway, no fallback
  // or promotion read, and `refetch` re-reads the buckets only.
  // TWIN: Android MeasurementsRead `rawRefused` ↔ iOS MeasurementsScreen `rawRefusedTask`.
  const rawProbe = useQuery({
    ...rawSeriesQuery(familyId, memberId, metricType, customMetric, win),
    enabled: on && spanGrain === "raw",
  });
  const rawRefused = on && spanGrain === "raw" && isRawWindowRefusal(rawProbe.error);
  const grain: Grain = rawRefused ? grainAfterRawRefusal(spanDays) : spanGrain;
  const bucketWindow = useMemo(() => win ? clampMeasurementWindow(win, BUCKET_MAX_DAYS) : null, [win]);
  // The cache is keyed by UTC day/hour. An account window's partial first and last buckets are
  // read exactly over their own slices instead (lib/rollup.ts bucketPlan), so every zone gets the
  // whole window at bucket resolution with exact membership at both edges.
  const bucketGrain = grain === "hour" ? "hour" : "day";
  const plan = useMemo(() => bucketWindow && grain !== "raw" ? bucketPlan(bucketWindow, bucketGrain) : null,
    [bucketWindow, grain, bucketGrain]);
  const buckets = useQuery({
    queryKey: ["measurements", familyId, memberId, "buckets", metricType, customMetric ?? "", grain,
      plan?.start ?? "", plan?.end ?? ""],
    queryFn: () => api.getMeasurementsDaily(familyId!, {
      member_id: memberId, metric_type: metricType, custom_metric: customMetric ?? undefined,
      grain: bucketGrain, start: plan!.start, end: plan!.end,
    }),
    enabled: on && !!plan,
    // Each read takes the server further with a history it is preparing.
    refetchInterval: (query) => query.state.data?.coverage?.rebuilding ? 3_000 : false,
  });
  const edges = useQueries({
    queries: (plan?.edges ?? []).map((edge) => ({
      queryKey: ["measurements", familyId, memberId, "bucket-edge", metricType, customMetric ?? "", grain,
        edge.startMs, edge.endMs, bucketWindow?.tz ?? ""],
      queryFn: () => api.getMeasurementsSummary(familyId!, {
        member_id: memberId, metric_type: metricType, custom_metric: customMetric ?? undefined,
        start: new Date(edge.startMs).toISOString(), end: new Date(edge.endMs).toISOString(),
        tz: bucketWindow!.tz,
      }),
      enabled: on,
    })),
    combine: combineEdges,
  });
  // The window's buckets are the /daily answer AND its edge slices: neither alone is the window.
  const bucketsError = buckets.error ?? edges.error;
  const coverage = buckets.data?.coverage ?? null;
  const bucketsSettled = !!bucketsError || (buckets.isSuccess && (edges.ready || !canRenderBuckets(coverage)));
  const days = useMemo(() => {
    if (!buckets.data || !plan || !bucketWindow || !edges.ready) return [];
    const edgeDays = plan.edges.flatMap((edge, i) => (edges.data[i] ?? [])
      .filter(s => s.metric_type === metricType && (!customMetric || s.custom_metric === customMetric))
      .map(s => edgeBucket(s, edge, bucketGrain)));
    return windowBuckets(buckets.data.days ?? [], bucketWindow, edgeDays);
  }, [buckets.data, plan, bucketWindow, edges.ready, edges.data, metricType, customMetric, bucketGrain]);
  const seriesDays = useMemo(() => days.filter(d => customMetric ? d.custom_metric === customMetric : true), [days, customMetric]);
  const mixedUnits = days.some(d => d.mixed_units);
  const bucketReadFailed = bucketsError instanceof ApiError && bucketsError.status === 409;
  const usable = grain !== "raw" && buckets.isSuccess && edges.ready && !bucketReadFailed && canRenderBuckets(coverage) && !mixedUnits;
  const fellBack = grain !== "raw" && !bucketReadFailed && bucketsSettled && !usable;
  // Only complete, untruncated buckets can prove the full raw window is small enough.
  const promoted = usable && !rawRefused && !coverage?.truncated && shouldPromoteToRaw(seriesDays);
  const rawWin = useMemo(() => win ? fellBack
    ? clampMeasurementWindow(win, showRawAnyway ? RAW_ESCAPE_DAYS : RAW_ANALYTICS_DAYS)
    : promoted ? bucketWindow : win : null, [win, fellBack, showRawAnyway, promoted, bucketWindow]);
  const clamped = !!win && !!rawWin && fellBack && rawWin.start !== win.start;
  const readRaw = on && !rawRefused && (grain === "raw" || fellBack || promoted);
  const raw = useQuery({
    ...rawSeriesQuery(familyId, memberId, metricType, customMetric, rawWin),
    enabled: readRaw,
  });
  const error = !on ? null
    : bucketReadFailed && grain !== "raw" ? bucketsError
    // Refused raw AND no usable buckets to stand in: the refusal is the answer (the bounded raw
    // fallback is no narrower than the refused window), never an empty chart.
    : rawRefused ? (fellBack ? rawProbe.error : null)
    : readRaw ? raw.error : null;
  const originalRows = useMemo(
    () => (raw.data ?? []).filter(m => on && measurementSeriesKey(m) === seriesKey && !!rawWin && measurementContains(Date.parse(m.measured_at), rawWin)),
    [on, raw.data, seriesKey, rawWin],
  );
  // A mixed-scale bucket is not a "No unit" scale: an older server sent such a day as one
  // unitless row (the current one sends a row per scale). TWIN: Android/iOS measurementCustomUnits.
  const units = [...new Set([
    ...originalRows.map(m => m.unit ?? ""),
    ...seriesDays.flatMap(d => d.mixed_units ? [] : [d.unit ?? ""]),
  ])].sort();
  const selectedUnit = metricType === "other" ? (customUnit !== undefined && (units.length === 0 || units.includes(customUnit)) ? customUnit : units[0]) : undefined;
  const selectedRows = useMemo(
    () => originalRows.filter(m => selectedUnit === undefined || (m.unit ?? "") === selectedUnit),
    [originalRows, selectedUnit],
  );
  // Canonical buckets shown in the account's unit, converted exactly once.
  const shownUnit = metricType === "other" ? null : displayUnit ?? null;
  const selectedDays = useMemo(
    () => seriesDays
      .filter(d => selectedUnit === undefined || (!d.mixed_units && (d.unit ?? "") === selectedUnit))
      .flatMap(d => shownUnit === null ? [d] : measurementDailyForDisplay(d, shownUnit) ?? []),
    [seriesDays, selectedUnit, shownUnit],
  );
  // Keep the counted buckets on screen while a sparse promotion is loading.
  const showBuckets = on && usable && !(promoted && raw.data);
  const points = useMemo<BucketPoint[]>(() => {
    if (!on || error) return [];
    if (showBuckets) return selectedDays.map(d => bucketToPoint(d, cumulative, bucketWindow ?? undefined)).filter((p): p is BucketPoint => p !== null);
    return selectedRows.flatMap(m => (shownUnit === null ? measurementForComputation(m) : measurementForDisplay(m, shownUnit)) ?? []);
  }, [on, error, showBuckets, selectedDays, selectedRows, cumulative, bucketWindow, shownUnit]);
  const fetchedWindow = showBuckets ? bucketWindow : rawWin;
  const domain = useMemo(() => ({
    startMs: win?.calendarDays == null ? null : fetchedWindow?.startMs ?? null,
    endMs: fetchedWindow?.endExclusiveMs ?? 0,
  }), [win?.calendarDays, fetchedWindow?.startMs, fetchedWindow?.endExclusiveMs]);
  const reason: FallbackReason | null = rawRefused ? "raw-too-large"
    : fellBack ? fallbackReason({coverage, isError: !!bucketsError, mixedUnits}) : null;
  const routingNote = rawRefused
    ? (showBuckets ? rawRefusedNote(grain === "day" ? "day" : "hour") : null)
    : !fellBack
    ? usable && coverage?.truncated ? "This chart doesn't reach the very start of your history." : null
    : showRawAnyway
      ? clamped ? `Showing every reading from the last ${RAW_ESCAPE_DAYS} days.` : "Showing every reading in this window."
      : !reason ? null
        : clamped || reason === "mixed-units" ? fallbackNote(reason, RAW_ANALYTICS_DAYS)
        // Every day of the window, but thinned by the server.
        : (raw.data?.length ?? 0) >= RAW_PROMOTE_MAX_READINGS ? fallbackNote(reason, null) : null;
  const excluded = selectedRows.filter(m => !measurementForComputation(m)).length;
  const note = [routingNote, excluded ? `${excluded} excluded from calculations — Unit needs review.` : null].filter(Boolean).join(" ") || null;
  return {
    error,
    refetch: () => {
      if (bucketReadFailed || !readRaw) { void buckets.refetch(); edges.refetch(); } else void raw.refetch();
    },
    points, grain: showBuckets ? grain : "raw", coverage, note, fallback: reason,
    units, selectedUnit,
    retainedCount: showBuckets ? selectedDays.reduce((n, d) => n + (d.n_total ?? d.count), 0) : selectedRows.length,
    buckets: showBuckets ? selectedDays : [],
    clamped, clampedDays: showRawAnyway ? RAW_ESCAPE_DAYS : RAW_ANALYTICS_DAYS,
    canShowAnyway: !showRawAnyway && clamped && !!reason && fallbackIsRecoverable(reason),
    promoted, rawWindow: rawWin, domain,
    isLoading: on && (grain === "raw" ? raw.isLoading
      : buckets.isLoading || (edges.loading && !fellBack) || ((fellBack || promoted) && raw.isLoading)),
  };
}

/** One stable combine for the edge-slice summaries (module scope, so TanStack re-runs it only
 *  when a result changes): their data in plan order, the first error, and whether all landed. */
function combineEdges(results: UseQueryResult<SeriesSummary[], Error>[]) {
  return {
    data: results.map(r => r.data),
    error: results.find(r => r.error)?.error ?? null,
    ready: results.every(r => r.isSuccess),
    loading: results.some(r => r.isLoading),
    refetch: () => { for (const r of results) void r.refetch(); },
  };
}
