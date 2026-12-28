/**
 * Fetches the four regimen sources for one member and folds them into chart lanes.
 *
 * Deliberately SEPARATE from lib/regimenOverlay.ts: this file imports `api` and TanStack
 * Query, and the archive viewer's build hard-fails on either (viewer/build/plugins.ts).
 * Keep all I/O here and all math there.
 *
 * Both `/doses` and `/episodes` decrypt their whole window and then write an audit row and
 * COMMIT on every GET, so these queries are keyed on the member + resolved window and never
 * on the chart's live zoom — a pan must not cost a re-decrypt and an audit row.
 */
import { useQueries } from "@tanstack/react-query";
import { useCallback, useMemo, useState } from "react";
import { api } from "@/lib/api";
import { historyWindow } from "@/lib/historyPage";
import { useFeatureFlags } from "@/lib/featureFlags";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { getRegimenOverlay, setRegimenOverlay } from "@/lib/prefs";
import {
  buildRegimenLanes,
  DEFAULT_LANE_CAP,
  type RegimenLane,
} from "@/lib/regimenOverlay";
import { dayStartMs, rangeFetchBounds, type TimeRangeSel, validMeasurementRange } from "@/lib/timeRange";
import { addDaysIso } from "@/lib/utils";

/** Hard ceiling on ad-hoc dose rows. Passing `limit` disables the endpoint's own 366-day
 *  default window, which is why `start` below is always sent too. */
const DOSE_LIMIT = 5000;

/** Never ask for the literal "1900-01-01" that the "All" preset resolves to — that would
 *  decrypt and audit a decade of history to draw a handful of bars. */
const MAX_LOOKBACK_DAYS = 1100;

export function useRegimenOverlay({
  familyId,
  memberId,
  range,
  includePrivate = false,
  enabled = true,
}: {
  familyId: string | undefined;
  memberId: string | undefined;
  range: TimeRangeSel;
  /** Only ever true when the charted member IS the caller (`is_self`) — never for a
   *  family-unit owner viewing someone else. Fail closed. */
  includePrivate?: boolean;
  enabled?: boolean;
}): { lanes: RegimenLane[]; isLoading: boolean } {
  const formatContext = useFormatPreferences();
  const win = rangeFetchBounds(range);
  const validRange = validMeasurementRange(range); // false while a custom date is being typed
  const floor = new Date(Date.now() - MAX_LOOKBACK_DAYS * 86_400_000).toISOString().slice(0, 10);
  const start = win.start > floor ? win.start : floor;
  const end = win.end;

  const on = enabled && !!familyId && !!memberId;

  const results = useQueries({
    queries: [
      {
        queryKey: ["regimen-supplements", familyId, memberId],
        queryFn: () =>
          api.listSupplements(familyId as string, {
            member_id: memberId,
            include_inactive: true,
          }),
        enabled: on,
      },
      {
        queryKey: ["regimen-intakes", familyId, memberId, start, end ?? ""],
        queryFn: () =>
          api.listSupplementIntakes(familyId as string, { member_id: memberId, start, end }),
        enabled: on,
      },
      {
        queryKey: ["regimen-doses", familyId, memberId, start, end ?? ""],
        queryFn: () =>
          api.listDoses(familyId as string, {
            member_id: memberId,
            start,
            end,
            limit: DOSE_LIMIT,
          }),
        enabled: on,
      },
      {
        queryKey: ["regimen-episodes", familyId, memberId, start, end ?? ""],
        queryFn: ({ signal }) =>
          historyWindow((page) => api.listEpisodes(familyId as string, { member_id: memberId, start, end }, page), signal)
            .then((history) => history.items),
        enabled: on,
      },
    ],
  });

  const [supps, intakes, doses, episodes] = results;
  const isLoading = on && results.some((r) => r.isLoading);

  const suppData = supps.data;
  const intakeData = intakes.data;
  const doseData = doses.data;
  const episodeData = episodes.data;

  const lanes = useMemo(() => {
    if (!validRange) return [];
    if (!suppData && !doseData && !episodeData) return [];
    return buildRegimenLanes(
      {
        supplements: suppData ?? [],
        intakes: intakeData ?? [],
        doses: doseData ?? [],
        episodes: episodeData ?? [],
      },
      {
        startMs: dayStartMs(start),
        endMs: end ? dayStartMs(addDaysIso(end, 1)) - 1 : Date.now(),
      },
      { includePrivate, cap: DEFAULT_LANE_CAP },
    );
  }, [suppData, intakeData, doseData, episodeData, validRange, start, end, includePrivate, formatContext]);

  return { lanes, isLoading };
}

/**
 * Everything a charting surface needs to host the overlay, in one call: the stored
 * selection, the fetch (disabled until the user opts in), the feature-flag filter, and the
 * lanes actually to draw.
 *
 * One hook rather than four copies of this wiring — the same reason there is one
 * RegimenOverlayChips. Used by MeasurementsPage, SleepPage, MeasurementsCard and
 * LabResultsCard.
 */
export function useRegimenOverlayControl({
  familyId,
  memberId,
  range,
  isSelf,
  surface,
  metricKey,
}: {
  familyId: string | undefined;
  memberId: string | undefined;
  range: TimeRangeSel;
  /** True ONLY when the charted member is the caller's own record. Never pass a
   *  family-unit owner check here — that would expose another person's private lanes. */
  isSelf: boolean;
  surface: string;
  metricKey: string;
}): {
  lanes: RegimenLane[];
  shownLanes: RegimenLane[];
  selected: string[] | null;
  setSelected: (ids: string[] | null) => void;
} {
  // Scoped per surface + person + metric, so blood pressure remembers your BP meds and
  // glucose remembers insulin. Keyed BY SCOPE rather than reset in an effect: memberId and
  // metricKey settle after the first render, and an effect keyed on the scope string can
  // fire straight after a click and silently undo it.
  const scope = `${surface}:${memberId ?? ""}:${metricKey}`;
  const [byScope, setByScope] = useState<Record<string, string[] | null>>({});
  const selected = scope in byScope ? byScope[scope] : getRegimenOverlay(scope);
  const setSelected = useCallback(
    (ids: string[] | null) => {
      setByScope((prev) => ({ ...prev, [scope]: ids }));
      setRegimenOverlay(scope, ids);
    },
    [scope],
  );

  const { lanes } = useRegimenOverlay({
    familyId,
    memberId,
    range,
    includePrivate: isSelf,
    // The four queries decrypt server-side and write an audit row, so a user who never
    // turns the overlay on must never trigger them.
    enabled: selected !== null,
  });

  // A lane kind whose page the operator or the user has hidden must not leak onto a chart.
  const flag = useFeatureFlags();
  const visible = lanes.filter((l) =>
    l.kind === "medication"
      ? flag("medications")
      : l.kind === "supplement"
        ? flag("supplements")
        : l.kind === "dose_change"
          ? flag("episodes")
          : true,
  );

  // null = off; [] = on with every lane (the toggle flips before the queries resolve, so it
  // cannot enumerate ids yet); a list = exactly those lanes.
  const shownLanes =
    selected === null ? [] : selected.length === 0 ? visible : visible.filter((l) => selected.includes(l.id));

  return { lanes: visible, shownLanes, selected, setSelected };
}
