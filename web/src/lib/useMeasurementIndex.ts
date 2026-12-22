import { useQuery } from "@tanstack/react-query";
import { useMemo } from "react";
import { api } from "@/lib/api";
import { isRawWindowRefusal } from "@/lib/rollup";
import {
  TILE_WINDOW_DAYS,
  indexFromLatest,
  tileBucketsKey,
  tileFetchWindow,
  tileLatestKey,
  tileReadSource,
} from "@/lib/tileSeries";
import type { Measurement, MetricType } from "@/lib/types";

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
  });
  return {
    on, source, days: buckets.data?.days, latest,
    settled: !buckets.isFetching && !latest.isFetching,
    // A refetch clears a failed read's error, so a refusal stands until an answer lands.
    latestRefused: source === "buckets" && !latest.data && latest.errorUpdateCount > 0,
  };
}

/** Every reading of the last 90 days, thinned to 1,000 points: what the tiles and pages share when
 *  the buckets cannot answer. */
export function rawIndexQuery(familyId: string | undefined, memberId: string | undefined) {
  return {
    queryKey: ["measurements", familyId, memberId],
    queryFn: () => api.listMeasurements(familyId!, { member_id: memberId, max_points: 1000 }),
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
  // Over 100,000 readings in 90 days (a 5-second heart-rate device) are refused as one read. The
  // index only names series, so the newest readings answer instead. TWIN: Android
  // MeasurementsRead ↔ iOS MeasurementsScreen (the same fallback read).
  const refused = readRaw && isRawWindowRefusal(raw.error);
  const bounded = useQuery({
    queryKey: ["measurements", familyId, memberId, "newest"],
    queryFn: () => api.listMeasurements(familyId!, { member_id: memberId, limit: 50 }),
    enabled: on && refused,
  });
  const read = refused ? bounded : raw;
  const answered = newest ?? read.data;
  const failed = readRaw && read.isError;
  // While a raw read is on its way the newest readings stay on screen, marked as only that. A
  // failed one is said, never covered by them.
  const held = !answered && !failed && latest.data?.length ? latest.data : undefined;
  const data: Measurement[] | undefined = answered ?? held;
  return {
    data,
    newestOnly: !!newest || !!held,
    isError: !newest && failed,
    isSuccess: answered !== undefined && (!!newest || !failed),
    error: !newest && failed ? read.error : null,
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
