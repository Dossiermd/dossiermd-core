import { measurementFetchBounds, measurementRequestBounds } from "@/lib/timeRange";
import { useFeatureQuery } from "@/lib/useFeatureQuery";
import { useQuery } from "@tanstack/react-query";
import { useMemo } from "react";
import { api } from "@/lib/api";
import { historyWindow } from "@/lib/historyPage";
import { useFeatureFlagState } from "@/lib/featureFlags";
import { allKnown, readState } from "@/lib/readState";
import {
  MEASUREMENT_WINDOW_DAYS,
  signalCoverage,
  sweepSignals,
  type Signal,
  type SignalCoverage,
  type SignalInput,
} from "@/lib/signals";
import type {
  CalendarEvent,
  DocumentMeta,
  LabPanel,
  Measurement,
  Member,
  SeriesSummary,
  Supplement,
} from "@/lib/types";
import { addDaysIso, effectiveTimeZone, today } from "@/lib/utils";

/**
 * Fetches everything the signal sweep needs and runs it. ONE hook, shared by the home briefing
 * and the weekly digest, so both surfaces can never disagree about what matters.
 *
 * Deliberately FAMILY-WIDE, not per-person: "is anything wrong?" doesn't respect the me/family
 * boundary — for a caregiver the most important signal of the day is often about their parent,
 * not themselves. Signals carry the member name so the UI can attribute them; for a solo unit
 * that degrades to a single unnamed person with no extra chrome.
 *
 * Cost note: this fetches a bounded 90-day measurement window across all members, which is the
 * same decrypt cost the Measurements page already pays for one person's chart. `max_points`
 * downsamples per series server-side after decryption. If this becomes hot on large families,
 * the scale path is the daily-rollup endpoint (getMeasurementsDaily, Tier-0 aggregates) for the
 * trend detectors (tracked as an issue).
 */

/** Start of a window `days` back from today (account timezone). Exported so stories and tests
 *  can seed the exact measurement query key: `windowStart(MEASUREMENT_WINDOW_DAYS)`. */
export function windowStart(days: number): string {
  return addDaysIso(today(), -days);
}

/** What each sweep query holds, in plain words and in query order — shown when a read fails,
 *  so an outage is never mistaken for "nothing needs you" (fixed copy; never the server's). */
const FAILED_LABELS = [
  "people",
  "appointments",
  "readings",
  "reading summaries",
  "medications and supplements",
  "lab results",
  "documents",
  "earlier reading summaries",
] as const;

/** The current and preceding disjoint fourteen ACCOUNT days, as windows. */
export function signalSummaryWindows(todayIso: string, tz: string) {
  const current = measurementFetchBounds(
    { preset: "custom", start: addDaysIso(todayIso, -(MEASUREMENT_WINDOW_DAYS - 1)), end: todayIso }, tz);
  const previous = measurementFetchBounds(
    { preset: "custom", start: addDaysIso(todayIso, -(2 * MEASUREMENT_WINDOW_DAYS - 1)), end: addDaysIso(todayIso, -MEASUREMENT_WINDOW_DAYS) }, tz);
  return { current, previous };
}

const NO_COVERAGE: SignalCoverage = { sources: [], byMember: {} };

export interface UseSignalInputResult {
  /** The assembled sweep input, or undefined until members have loaded. Exposed raw so the
   *  digest can re-run the sweep as-of an earlier date (diffSignals) rather than only seeing
   *  the finished list. A read that has not landed contributes nothing, so every finding swept
   *  from this is backed by reads that answered and may be shown even while `failed` is not
   *  empty; only a VERDICT (the all-clear, a person marked "clear") waits for `isReady`. */
  input: SignalInput | undefined;
  isLoading: boolean;
  /** True once EVERY read the sweep needs has landed — the gate for a VERDICT. Not "settled":
   *  queries do not retry, so a rejected read is not loading either, and gating on `!isLoading`
   *  let a failed read through as `[]` — "Nothing needs you today" over reads that never answered.
   */
  isReady: boolean;
  /** True once nothing more is coming: every read landed, or one FAILED. A failure outranks a
   *  read still pending — the sweep can no longer complete, so "Checking" would be a promise. The
   *  gate for ending a "Checking…" state, never for a verdict: that also needs `failed` empty. */
  settled: boolean;
  /** Plain-language names (query order) of the reads that failed with nothing to show. A failed
   *  read is left out of `input`, so non-empty means no verdict can be given — never "all clear" —
   *  but the findings of the reads that DID land are still said: withholding an overdue
   *  appointment because the documents read failed hides the one thing the briefing exists to
   *  tell you. A failed background re-read over data already held is not listed: that data is
   *  still known (lib/readState.ts). */
  failed: string[];
  /** Re-issues only the failed reads. There is no "retrying" flag to go with it: a re-read of a
   *  query with nothing cached goes back to pending, so it leaves `failed` the moment it starts. */
  retry: () => void;
  members: Member[];
}

export interface UseSignalsResult {
  signals: Signal[];
  isLoading: boolean;
  isReady: boolean;
  settled: boolean;
  failed: string[];
  retry: () => void;
  members: Member[];
  /** What the sweep could actually check (empty while there's no input). */
  coverage: SignalCoverage;
}

/** Fetches everything and returns the raw sweep INPUT (for callers that need to diff). */
export function useSignalInput(familyId: string | undefined): UseSignalInputResult {
  const enabled = !!familyId;
  const flags = useFeatureFlagState();
  const extractionAvailable = flags.flag("lab_extraction");
  const zone = effectiveTimeZone();
  const accountDate = today();
  const start = useMemo(() => windowStart(MEASUREMENT_WINDOW_DAYS), [accountDate]);
  const measurementBounds = useMemo(() => measurementRequestBounds({start, tz: zone}), [start, zone]);
  const summaryWindows = useMemo(() => signalSummaryWindows(accountDate, zone), [accountDate, zone]);
  // One family-wide, label/analytics summary per window: every person and series, complete
  // inputs, the server's policy. No max_points on a summary.
  const summaryQuery = (w: typeof summaryWindows.current, which: string) => ({
    queryKey: ["measurements", familyId, "signals-summary", which, w.start, w.end, w.tz, 1, 1, 12, 0],
    queryFn: () => api.getMeasurementsSummary(familyId!, { start: w.start, end: w.end, tz: w.tz, hist_bins: 12, agp_slots: 0 }),
    enabled,
  });

  const results = [
      useQuery({
        queryKey: ["members", familyId],
        queryFn: () => api.listMembers(familyId!),
        enabled,
      }),
      useQuery({
        // NOT filtered to status=scheduled: the detectors ignore resolved events themselves,
        // and the digest needs completed ones so `diffSignals` can reconstruct "this was still
        // open a week ago" from completed_on and credit you for clearing it.
        queryKey: ["events", familyId, "signals"],
        queryFn: () => api.listEvents(familyId!),
        enabled,
      }),
      useQuery({
        queryKey: ["measurements", familyId, "signals", measurementBounds.start, measurementBounds.tz],
        queryFn: () => api.listMeasurements(familyId!, { ...measurementBounds, max_points: 200 }),
        enabled,
      }),
      useQuery(summaryQuery(summaryWindows.current, "current")),
      useQuery({
        queryKey: ["supplements", familyId, "signals"],
        queryFn: () => api.listSupplements(familyId!, {}),
        enabled,
      }),
      useFeatureQuery(["labs"], {
        queryKey: ["lab-panels", familyId, "signals"],
        queryFn: ({ signal }) =>
          historyWindow((page) => api.listLabPanels(familyId!, undefined, page), signal).then((history) => history.items),
        enabled,
      }),
      useFeatureQuery(["documents"], {
        queryKey: ["documents", familyId, "signals"],
        queryFn: ({ signal }) => api.listDocuments(familyId!, undefined, signal),
        enabled,
      }),
      useQuery(summaryQuery(summaryWindows.previous, "previous")),
  ] as const;

  const [membersQ, eventsQ, measurementsQ, summariesQ, supplementsQ, labsQ, docsQ, previousQ] = results;

  const members = (membersQ.data as Member[] | undefined) ?? [];
  // Measurement findings come only from landed complete summaries; readings are
  // drawing input. Every other detector reads only its own list.
  const summariesKnown = readState(summariesQ).state === "known";

  const input = useMemo<SignalInput | undefined>(() => {
    if (members.length === 0) return undefined;
    return {
      members,
      events: (eventsQ.data as CalendarEvent[] | undefined) ?? [],
      measurements: (measurementsQ.data as Measurement[] | undefined) ?? [],
      measurementSummaries: summariesKnown ? ((summariesQ.data as SeriesSummary[] | undefined) ?? []) : [],
      previousMeasurementSummaries: (previousQ.data as SeriesSummary[] | undefined) ?? [],
      supplements: (supplementsQ.data as Supplement[] | undefined) ?? [],
      labPanels: (labsQ.data as LabPanel[] | undefined) ?? [],
      documents: (docsQ.data as DocumentMeta[] | undefined) ?? [],
      extractionAvailable,
    };
  }, [
    members,
    eventsQ.data,
    measurementsQ.data,
    summariesKnown,
    summariesQ.data,
    previousQ.data,
    supplementsQ.data,
    labsQ.data,
    docsQ.data,
    extractionAvailable,
  ]);

  const included = (index: number) => index !== 5 && index !== 6 || flags.flag(index === 5 ? "labs" : "documents");
  const reads = results.map((r) => readState<unknown>(r));
  const failedAt = reads.flatMap((r, i) => (included(i) && r.state === "unavailable" ? [i] : []));
  const all = allKnown(...reads.filter((_, i) => included(i))).state;
  return {
    input,
    isLoading: flags.status === "pending" || results.some((r, i) => included(i) && r.isLoading),
    isReady: flags.status === "resolved" && all === "known",
    settled: flags.status === "error" || flags.status === "resolved" && all !== "pending",
    failed: flags.status === "error" ? ["feature availability", ...failedAt.map(i => FAILED_LABELS[i])] : failedAt.map(i => FAILED_LABELS[i]),
    retry: () => {
      if (flags.status !== "resolved") { void flags.retry(); return; }
      for (const i of failedAt) void results[i].refetch().catch(() => {});
    },
    members,
  };
}

/** The finished, ranked list — what the home briefing wants. */
export function useSignals(familyId: string | undefined): UseSignalsResult {
  const { input, isLoading, isReady, settled, members, failed, retry } = useSignalInput(familyId);
  const signals = useMemo(() => (input ? sweepSignals(input) : []), [input]);
  const coverage = useMemo(() => (input ? signalCoverage(input, today()) : NO_COVERAGE), [input]);
  return { signals, isLoading, isReady, settled, members, coverage, failed, retry };
}
