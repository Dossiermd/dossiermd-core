import { useQuery } from "@tanstack/react-query";
import { useMemo } from "react";
import { api } from "@/lib/api";
import {
  TILE_WINDOW_DAYS,
  indexFromLatest,
  tileBucketsKey,
  tileFetchWindow,
  tileLatestKey,
  tileReadSource,
} from "@/lib/tileSeries";
import { listMeasurementIndex } from "@/lib/useMeasurementSeries";
import type { Measurement, MetricType } from "@/lib/types";

const LATEST_RETRY_MS = 60_000;

/**
 * A person's day buckets and, when those can carry the tiles, the newest reading of each series.
 * The tiles and the pages around them share these reads. `source` is null until the buckets land.
 */
export function useTileReads(familyId: string | undefined, memberId: string | undefined) {
  const on = !!familyId && !!memberId;
  const fetchWindow = tileFetchWindow();
  const buckets = useQuery({
    queryKey: tileBucketsKey(familyId ?? "", memberId ?? "", fetchWindow),
    queryFn: () => api.getMeasurementsDaily(familyId!, { member_id: memberId, grain: "day", ...fetchWindow }),
    enabled: on,
  });
  const source = buckets.isError && !buckets.data ? "raw"
    : buckets.data ? tileReadSource({ coverage: buckets.data.coverage, days: buckets.data.days ?? [] }) : null;
  const latest = useQuery({
    queryKey: tileLatestKey(familyId ?? "", memberId ?? ""),
    queryFn: () => api.listLatestMeasurements(familyId!, { member_id: memberId!, active_days: TILE_WINDOW_DAYS }),
    enabled: on && source === "buckets",
    // A refusal has no raw read behind it, so ask again until the figures land.
    refetchInterval: (query) => query.state.status === "error" ? LATEST_RETRY_MS : false,
  });
  return {
    on, source, days: buckets.data?.days, latest,
    settled: !buckets.isFetching && !latest.isFetching,
    // A refetch clears a failed read's error, so a refusal stands until an answer lands.
    latestRefused: source === "buckets" && !latest.data && latest.errorUpdateCount > 0,
  };
}

/** Every reading of the last 90 days, thinned to 1,000 points (or the newest 50 when that is too
 *  much to read): what the tiles and pages share when the buckets cannot answer. */
export function rawIndexQuery(familyId: string | undefined, memberId: string | undefined) {
  return {
    queryKey: ["measurements", familyId, memberId],
    queryFn: () => listMeasurementIndex(familyId!, memberId!),
  };
}

/**
 * The person's measurement INDEX: the rows that name their series, defaults and newest readings.
 * A dense history answers with one reading per series (`newestOnly`), so a page no longer decrypts
 * 90 days of readings to fill its picker. Everything else keeps the raw 90-day read.
 */
export function useMeasurementIndex(familyId: string | undefined, memberId: string | undefined) {
  const { on, source, days, latest, settled, latestRefused } = useTileReads(familyId, memberId);
  const newest = useMemo(
    () => source === "buckets" && latest.data ? indexFromLatest(days ?? [], latest.data) : null,
    [source, days, latest.data],
  );
  // A write refetches both reads and either can land first: compare them once both have.
  const readRaw = source === "raw" || latestRefused || (source === "buckets" && !newest && !!latest.data && settled);
  const raw = useQuery({ ...rawIndexQuery(familyId, memberId), enabled: on && readRaw });
  // Raw rows nobody is reading may be old, and the newest 50 may name fewer series than the newest
  // readings do: either way the newest readings know better.
  const rawKnows = !latest.data?.length || (readRaw && !isNewestOnlyFallback(raw.data));
  const answered = newest ?? (rawKnows ? raw.data : undefined);
  const failed = readRaw && raw.isError;
  // Until raw rows answer, the newest readings stay on screen, marked as only that. A
  // failed one is said, never covered by them.
  const held = !answered && !failed && latest.data?.length ? latest.data : undefined;
  const data: Measurement[] | undefined = answered ?? held;
  return {
    data,
    newestOnly: !!newest || !!held,
    isError: !newest && failed,
    isSuccess: !!newest || (!failed && (answered !== undefined || (readRaw && !!raw.data))),
    error: !newest && failed ? raw.error : null,
    refetch: () => raw.refetch(),
    /** When the newest readings were read: a later read of one series knows better which exist. */
    newestAt: latest.dataUpdatedAt,
  };
}

/** The recent-readings probe's row limit. A probe that returns fewer holds the series' whole
 *  history, which is what makes its count an exact all-time total. */
export const RECENT_LIMIT = 50;

/** Whether raw index rows may be the newest-50 fallback, which is not the whole window. */
export const isNewestOnlyFallback = (rows: Measurement[] | undefined) => rows?.length === RECENT_LIMIT;

/** One series' newest readings, all-time: the rows a page lists, edits and deletes. */
export function useRecentReadings(
  familyId: string | undefined,
  memberId: string | undefined,
  metricType: MetricType,
  customMetric: string | null,
  enabled = true,
) {
  return useQuery({
    queryKey: ["measurements", familyId, memberId, "recent", metricType, customMetric ?? ""],
    queryFn: () =>
      api.listMeasurements(familyId!, {
        member_id: memberId,
        metric_type: metricType,
        // Narrowed to this custom series: a denser sibling under "other" (water, logged several
        // times a day) would otherwise fill the 50 and push this series' readings out.
        custom_metric: customMetric ?? undefined,
        limit: RECENT_LIMIT,
      }),
    enabled: enabled && !!familyId && !!memberId,
  });
}
