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
import type { Measurement, MetricType } from "@/lib/types";
import { listMeasurementIndex } from "@/lib/useMeasurementSeries";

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
  const source = buckets.isError ? "raw"
    : buckets.data ? tileReadSource({ coverage: buckets.data.coverage, days: buckets.data.days ?? [] }) : null;
  const latest = useQuery({
    queryKey: tileLatestKey(familyId ?? "", memberId ?? ""),
    queryFn: () => api.listLatestMeasurements(familyId!, { member_id: memberId!, active_days: TILE_WINDOW_DAYS }),
    enabled: on && source === "buckets",
  });
  return {
    on, source, days: buckets.data?.days, latest,
    settled: !buckets.isFetching && !latest.isFetching,
    // A refetch clears a failed read's error, so a refusal stands until an answer lands.
    latestRefused: source === "buckets" && !latest.data && latest.errorUpdateCount > 0,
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
  const raw = useQuery({
    queryKey: ["measurements", familyId, memberId],
    queryFn: () => listMeasurementIndex(familyId!, memberId!),
    enabled: on && readRaw,
  });
  const read = readRaw ? raw : latest;
  const answered = newest ?? raw.data;
  // Between a write's two answers the newest readings stay on screen, but never in place of a raw
  // read that is still loading or has failed.
  const data: Measurement[] | undefined = answered ?? (readRaw ? undefined : latest.data);
  return {
    data,
    newestOnly: data !== undefined && data !== raw.data,
    isError: read.isError,
    isSuccess: answered !== undefined && !read.isError,
    error: read.error,
    refetch: () => read.refetch(),
  };
}

/** The recent-readings probe's row limit. A probe that returns fewer holds the series' whole
 *  history, which is what makes its count an exact all-time total. */
export const RECENT_LIMIT = 50;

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
