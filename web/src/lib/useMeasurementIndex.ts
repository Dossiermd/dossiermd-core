import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo } from "react";
import { api } from "@/lib/api";
import {
  TILE_WINDOW_DAYS,
  indexFromLatest,
  measurementReadsKey,
  tileFetchWindow,
  tileReadSource,
  type MeasurementReads,
} from "@/lib/tileSeries";
import type { Measurement, MetricType } from "@/lib/types";
import { listMeasurementIndex } from "@/lib/useMeasurementSeries";

const LATEST_RETRY_MS = 60_000;

/**
 * A person's day buckets and the newest reading of each series, or the raw 90-day rows when those
 * two cannot answer. They are one read, so nothing on screen mixes the answers of two moments.
 * With `index`, the raw rows also stand in for refused newest readings and for an index the newest
 * readings cannot name; tiles alone keep their lines instead of paying for that read.
 */
async function readMeasurements(familyId: string, memberId: string, index: boolean, held?: MeasurementReads): Promise<MeasurementReads> {
  const daily = await api.getMeasurementsDaily(familyId, { member_id: memberId, grain: "day", ...tileFetchWindow() })
    .catch(() => null);
  const days = daily?.days ?? [];
  if (!daily || tileReadSource({ coverage: daily.coverage, days }) === "raw")
    return { days: [], latest: null, raw: await listMeasurementIndex(familyId, memberId) };
  const latest = await api.listLatestMeasurements(familyId, { member_id: memberId, active_days: TILE_WINDOW_DAYS })
    .catch((error: unknown) => {
      // Figures already on screen outlive a failed refresh.
      if (!index && (held?.latest || held?.raw)) throw error;
      return null;
    });
  if (!index || (latest && indexFromLatest(days, latest))) return { days, latest, raw: null };
  try {
    const raw = await listMeasurementIndex(familyId, memberId);
    // The newest 50 rows alone never replace an index that names every series.
    if (!latest && held?.latest && isNewestOnlyFallback(raw)) throw new Error("newest readings refused");
    return { days, latest, raw };
  } catch (rawError) {
    if (held) throw rawError;
    return { days, latest, raw: null, rawError };
  }
}

/** The reads behind a person's tiles, shared with the page's index when `index` is set. */
export function useMeasurementReads(familyId: string | undefined, memberId: string | undefined, index: boolean) {
  const queryClient = useQueryClient();
  const queryKey = measurementReadsKey(familyId ?? "", memberId ?? "", index);
  return useQuery({
    queryKey,
    queryFn: () => readMeasurements(familyId!, memberId!, index, queryClient.getQueryData<MeasurementReads>(queryKey)),
    enabled: !!familyId && !!memberId,
    // Tiles open on what the person's own page last read, and refresh it.
    initialData: () => index ? undefined
      : queryClient.getQueryData<MeasurementReads>(measurementReadsKey(familyId ?? "", memberId ?? "", true)),
    initialDataUpdatedAt: 0,
    // Refused newest readings have no raw read behind them, so ask again until the figures land.
    refetchInterval: ({ state: { data } }) => data && !data.latest && !data.raw ? LATEST_RETRY_MS : false,
  });
}

/**
 * The person's measurement INDEX: the rows that name their series, defaults and newest readings.
 * A dense history answers with one reading per series (`newestOnly`), so a page no longer decrypts
 * 90 days of readings to fill its picker. Everything else keeps the raw 90-day read.
 */
export function useMeasurementIndex(familyId: string | undefined, memberId: string | undefined) {
  const { data: reads, dataUpdatedAt, refetch, error: readError } = useMeasurementReads(familyId, memberId, true);
  const error = readError ?? reads?.rawError ?? null;
  const data = useMemo(() => {
    if (!reads || reads.rawError) return undefined;
    // The newest 50 rows may name fewer series than the newest readings do.
    if (reads.raw && !(reads.latest?.length && isNewestOnlyFallback(reads.raw))) return reads.raw;
    const latest = reads.latest ?? [];
    return indexFromLatest(reads.days, latest) ?? latest;
  }, [reads]);
  return { data, newestOnly: !!data && data !== reads?.raw, isError: !!error, isSuccess: !!reads && !error, error, dataUpdatedAt, refetch };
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
