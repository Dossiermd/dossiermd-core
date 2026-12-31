import { suggestionBandText } from "@/lib/ranges";
import { measurementForComputation, measurementForDisplay } from "@/lib/units";
import { LeaveFormDialog } from "@/components/LeaveFormDialog";
import { FormWriteError } from "@/components/FormWriteError";
import { useFormWrite } from "@/lib/useFormWrite";
import { isCalendarDate, MEASUREMENT_DATE_INVALID } from "@/lib/measurementBackEntry";
import { LOCAL_PHI_CLEARED_EVENT, sessionEpoch } from "@/lib/api";
import { readBudgetErrorMessage } from "@/lib/readBudgetMessages";
import { historyWindow } from "@/lib/historyPage";

import { useId, useRef, useEffect } from "react";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Activity, Table, Trash2 } from "lucide-react";
import { useCallback, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { toast } from "sonner";
import { AddMeasurementDialog } from "@/components/AddMeasurementDialog";
import { BodyComposition } from "@/components/BodyComposition";
import { EditMeasurementDialog } from "@/components/EditMeasurementDialog";
import { ChooseRangeButton } from "@/components/ChooseRangeButton";
import { EditRangeDialog } from "@/components/EditRangeDialog";
import { FavoriteMetricButton } from "@/components/FavoriteMetricButton";
import { ActivityBreakdownCard } from "@/components/ActivityBreakdownCard";
import { GlucoseAnalyticsCard } from "@/components/GlucoseAnalyticsCard";
import { MeasurementChart } from "@/components/MeasurementChart";
import { MetricAnalyticsPanel } from "@/components/MetricAnalyticsPanel";
import { WeightGoalCard } from "@/components/WeightGoalCard";
import { MeasurementSparklines } from "@/components/MeasurementSparklines";
import { PageHeader } from "@/components/PageHeader";
import { PageSetup } from "@/components/PageSetup";
import { RecentReadingRow, ViewAllReadingsLink } from "@/components/RecentReadingRow";
import { WriteGate } from "@/components/WriteGate";
import { Badge } from "@/components/ui/badge";
import { Button, buttonVariants } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { MedicalDisclaimer } from "@/components/ui/disclaimer";
import { Disclosure } from "@/components/ui/disclosure";
import { BlurredPreview, LoadError, LoadingScreen } from "@/components/ui/feedback";
import { Input, Select } from "@/components/ui/input";
import { SectionCard, Segmented } from "@/components/ui/section";
import { Switch } from "@/components/ui/switch";
import { TimeRangeChips } from "@/components/TimeRangeChips";
import {
  autoFitPreset,
  rangeFetchBounds,
  measurementFetchBounds,
  validMeasurementRange,
  showWindowLabel,
  windowPhrase,
  type TimeRangeSel,
} from "@/lib/timeRange";
import { SPARSE_READINGS, sparseNudge } from "@/lib/rollup";
import { measurementIndexQuery, useMeasurementSeries } from "@/lib/useMeasurementSeries";
import { summaryForDisplay } from "@/lib/measurementSummary";
import { SUMMARY_AGP_SLOTS, summaryScope, useMeasurementSummary, useReadingPolicies } from "@/lib/useMeasurementSummary";
import { RegimenOverlayChips } from "@/components/RegimenOverlayChips";
import { useRegimenOverlayControl } from "@/lib/useRegimenOverlay";
import { api } from "@/lib/api";
import { useMemberRoute } from "@/lib/memberRoute";
import { deleteFailure } from "@/lib/deleteFailure";
import { useFeatureFlags } from "@/lib/featureFlags";
import { IMPORT_UNAVAILABLE, measurementImportPath } from "@/lib/measurementBackEntry";
import { useShouldShowSetup } from "@/lib/onboarding";
import { awaitOwnRefresh, ownWrite } from "@/lib/realtime";
import {
  drawableBand,
  effectiveRange,
  isCumulativeMetric,
  findRangeOverride,
  formatReading,
  formatReadingValue,
  measurementSeriesKey as seriesKey,
  METRICS,
  metricUnit,
  seriesLabel,
  accountDisplayUnit,
  dayTotalCaption,
  readingWhen,
} from "@/lib/schedule";
import { ageInYears } from "@/lib/age";
import { isKnownMinor } from "@/lib/analytics";
import type { Measurement, MeasurementAnnotation, Member, MetricType } from "@/lib/types";
import { effectiveTimeZone, formatDate, formatDateTime, isoDateInZone, today, zonedHhmm, zonedIso } from "@/lib/utils";
import { useAuth } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";

/** The recent-readings probe's row limit. A probe that returns fewer holds the series' whole
 *  history, which is what makes its count an exact all-time total. */
const RECENT_LIMIT = 50;

/**
 * Dedicated Measurements page: pick a person + metric, chart the series with its
 * reference band (the person's own range; none until they set or accept one), edit that range inline, and
 * see/delete recent readings. Person + metric are segmented controls; the time window is
 * a page-level Segmented driving the shared MeasurementChart. Person-page cards
 * (MeasurementsCard) are compact summaries that deep-link here. One concept, one
 * component — the chart, range editor, and series helpers are all shared with the card.
 */
/** Person's age in whole years (lib/age: a deceased person's is their age at death, none
 *  without a date of death). Feeds the population-percentile block. */
function memberAge(member?: Member): number | null {
  return member ? (ageInYears(member, today())?.years ?? null) : null;
}

/** Whether the weight goal applies (exported for tests): adults only — children get growth
 *  percentiles, and the server refuses a known child. An UNKNOWN age is never read as "adult"
 *  for a relative (the owner's decision): they get the "Age unknown" note instead. A login's own
 *  birth-less row keeps the goal, as before. A deceased person with no computable age (no
 *  date of death) gets neither: the note would ask for a birth that may already be recorded. */
export function weightGoalGate(
  member: Pick<
    Member,
    "birth_date" | "birth_year" | "is_deceased" | "deceased_on" | "deceased_on_approximate" | "user_id"
  >,
  todayIso: string,
): "show" | "hide" | "age-unknown" {
  const age = ageInYears(member, todayIso);
  if (age) return age.years >= 18 ? "show" : "hide";
  if (member.is_deceased) return "hide";
  return member.user_id ? "show" : "age-unknown";
}

export function MeasurementsPage() {
  useFormatPreferences();
  const { activeUnit } = useUnit();
  const { user } = useAuth();
  const qc = useQueryClient();
  const flag = useFeatureFlags();
  const familyId = activeUnit?.id;
  const [params, setParams] = useSearchParams();
  const metricParam = params.get("metric") ?? "";
  const [metric, setMetricState] = useState("");
  const [customUnit, setCustomUnit] = useState<string | undefined>(()=>params.get("unit") ?? undefined);
  // Keep the chosen metric in `?metric=` so a chart deep link is fully shareable
  // (person rides the path segment; member + metric compose, e.g. /measurements/<id>?metric=glucose).
  const setMetric = useCallback(
    (m: string, unitOverride?: string) => {
      setMetricState(m);
      setCustomUnit(unitOverride);
      const next = new URLSearchParams(params);
      if (m) next.set("metric", m);
      else next.delete("metric");
      if (unitOverride !== undefined) next.set("unit", unitOverride);
      else next.delete("unit");
      setParams(next, { replace: true });
    },
    [params, setParams],
  );
  const [showTrend, setShowTrend] = useState(false);
  const [editing, setEditing] = useState<Measurement | null>(null);
  // The user asked to see the full window raw despite the coverage fallback.
  const [showRawAnyway, setShowRawAnyway] = useState(false);
  // Page-owned time window (the shared TimeRangeChips selector; drives the chart via its
  // controlled `range` prop, so presets AND a custom from/to range apply).
  const [range, setRange] = useState<TimeRangeSel>({ preset: "14d" });
  // A window the user chose sticks for the rest of the visit, across metric and person changes;
  // auto-fit (below) only fills in while nobody has picked one.
  const [rangePicked, setRangePicked] = useState(false);
  const pickRange = useCallback((r: TimeRangeSel) => {
    setRangePicked(true);
    setRange(r);
  }, []);

  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId!),
    enabled: !!familyId,
  });
  const selfId =
    members.data?.find((m) => m.user_id === user?.id)?.id ?? members.data?.[0]?.id ?? "";
  // Person comes from the global header switcher (via useMemberRoute); no per-page picker.
  const { activeMember } = useMemberRoute({ basePath: "/measurements", selfId });
  const member = members.data?.find((m) => m.id === activeMember);
  const prevMemberRef = useRef(activeMember);
  useEffect(() => {
    const previous = prevMemberRef.current;
    prevMemberRef.current = activeMember;
    // From nobody to someone is the page finding out who to show, not a switch.
    if (previous && previous !== activeMember) {
      setCustomUnit(undefined);
      // The address names the last person's unit too; a reload would bring it back.
      if (params.has("unit")) setParams((p) => { p.delete("unit"); return p; }, { replace: true });
    }
  }, [activeMember, params, setParams]);

  // Index fetch (recent window, server default): drives the metric selector, the default
  // metric, the sparklines snapshot and the "latest" headline — NOT the chart. Kept bounded
  // so the selector's options are stable regardless of the chart's chosen window.
  const measurements = useQuery({
    ...measurementIndexQuery(familyId!, activeMember!),
    enabled: !!familyId && !!activeMember,
  });
  const ranges = useQuery({
    queryKey: ["metric-ranges", familyId, activeMember],
    queryFn: () => api.listMetricRanges(familyId!, activeMember),
    enabled: !!familyId && !!activeMember,
  });
  const annotations = useQuery({
    queryKey: ["measurement-annotations", familyId, activeMember],
    queryFn: () => api.listAnnotations(familyId!, { member_id: activeMember }),
    enabled: !!familyId && !!activeMember,
  });

  // Put a deleted reading back exactly — same value, unit, timestamp, notes and provenance —
  // so Undo restores the record rather than approximating it. (A new id is minted; that is the
  // same trade the Sleep page's Undo makes.)
  // Every measurement write goes through ownWrite: it refreshes every measurement view once and
  // absorbs the server's SSE echo of the same change (one refetch per write, not two).
  const [restores, setRestores] = useState<Measurement[]>([]);
  const restoreOwner = String(sessionEpoch()) + "|" + useAuth().user?.id + "|" + familyId;
  const currentRestoreOwner = useRef(restoreOwner); currentRestoreOwner.current = restoreOwner;
  useEffect(() => { setRestores([]); }, [restoreOwner]);
  const restore = (m: Measurement) => {
    if (currentRestoreOwner.current === restoreOwner) setRestores((rows) => rows.some((r) => r.id === m.id) ? rows : [...rows, m]);
  };

  const del = useMutation({
    // Latch the series being edited BEFORE anything refetches (ownWrite refreshes as soon as the
    // response lands, ahead of onSuccess): deleting the newest reading would otherwise let the
    // implicit "newest series" pick move the page to a different metric, so the next delete
    // lands on the wrong series.
    onMutate: (m: Measurement) => setMetric(seriesKey(m), customUnit),
    mutationFn: (m: Measurement) =>
      ownWrite(qc, familyId!, "measurements", () => api.deleteMeasurement(familyId!, m.id)),
    // A health reading is a record, and the control is a small icon: deleting one on a single
    // click with no way back is the wrong trade. Undo rather
    // than a confirm dialog, so the common case (a real delete) still costs one click.
    onSuccess: (_res, m) => {
      toast.success("Reading removed — you can undo this", {
        // A health reading is a record; the default ~4 s isn't long enough to react to a
        // mis-tap before Undo disappears (WCAG 2.2.1).
        duration: 12000,
        action: { label: "Undo", onClick: () => restore(m) },
      });
    },
    onError: () => toast.error("Could not remove measurement."),
  });
  const [confirmNote, setConfirmNote] = useState<string | null>(null);
  const delNote = useMutation({
    mutationFn: (id: string) =>
      ownWrite(qc, familyId!, "measurement-annotations", () => api.deleteAnnotation(familyId!, id)),
    onSuccess: () => {
      setConfirmNote(null);
      return awaitOwnRefresh(qc, ["measurement-annotations", familyId, activeMember]);
    },
  });

  const all = useMemo(() => measurements.data?.readings ?? [], [measurements.data]);

  // Series present in this person's data (each custom metric is its own series).
  const present = useMemo(() => {
    const keys: string[] = [];
    for (const m of all) {
      const k = seriesKey(m);
      if (!keys.includes(k)) keys.push(k);
    }
    return keys.map((k) => ({ value: k, label: seriesLabel(k) }));
  }, [all]);
  const knownCustom = useMemo(
    () => [...new Set(all.filter((m) => m.custom_metric).map((m) => m.custom_metric as string))],
    [all],
  );

  // Metrics the person actually HAS come first; the rest sit behind "All metrics".
  //
  // Every standard metric still has to be reachable (a reference range can be set before the
  // first reading), but leading with all 25 meant a new account with eight tracked metrics
  // showed seventeen empty tabs, clipped at the right edge with no scroll affordance
  //. The Data table's filters and the person-page card already
  // list only metrics with data — this is the same rule, with an escape hatch rather than a
  // hard filter.
  const [showAllMetrics, setShowAllMetrics] = useState(false);
  const { withData, withoutData } = useMemo(() => {
    const has = new Set(present.map((p) => p.value));
    const standard = METRICS.filter((m) => m.value !== "other").map((m) => ({
      value: m.value as string,
      label: m.label,
    }));
    const customs = present.filter((p) => p.value.startsWith("other:"));
    return {
      withData: [...standard.filter((m) => has.has(m.value)), ...customs],
      withoutData: standard.filter((m) => !has.has(m.value)),
    };
  }, [present]);
  // Every selectable metric — what `activeKey` resolves against, so a deep link to an
  // untracked metric still selects (the DISPLAYED subset is computed after it, below).
  const metricOptions = useMemo(() => [...withData, ...withoutData], [withData, withoutData]);

  // Default: the ?metric= param, else the series with the latest reading, else weight.
  const latestSeriesKey = useMemo(() => {
    let bestKey: string | null = null;
    let bestT = -Infinity;
    for (const m of all) {
      const t = new Date(m.measured_at).getTime();
      if (t > bestT) {
        bestT = t;
        bestKey = seriesKey(m);
      }
    }
    return bestKey;
  }, [all]);
  // The URL wins over the last tab clicked: `setMetric` writes both, so they differ only when
  // something navigated here (a toast's "View" link, Back) without remounting the page.
  const activeKey =
    (metricParam && metricOptions.some((m) => m.value === metricParam) && metricParam) ||
    (metric && metricOptions.some((m) => m.value === metric) && metric) ||
    latestSeriesKey ||
    "weight";

  // Changing metric or window returns to the bounded view — the escape is per-view, not sticky.
  useEffect(() => setShowRawAnyway(false), [activeKey, range]);

  const isOther = activeKey.startsWith("other:");
  const activeMetric = (isOther ? "other" : activeKey) as MetricType;
  const activeCustom = isOther ? activeKey.slice(6) : null;
  // The account's unit for this metric: every figure below is a checked value shown in it,
  // converted once. A custom series keeps its own scale (null).
  const displayUnit = accountDisplayUnit(activeMetric, user);
  const shown = (m: Measurement) =>
    displayUnit === null ? measurementForComputation(m) : measurementForDisplay(m, displayUnit);

  // What the tab strip actually shows: tracked metrics, plus the rest behind "All metrics",
  // plus always the active one (a deep link to an untracked metric must not render a tablist
  // with nothing selected).
  const shownMetricOptions = useMemo(() => {
    const shown = showAllMetrics ? metricOptions : withData;
    if (shown.some((m) => m.value === activeKey)) return shown;
    const extra = metricOptions.find((m) => m.value === activeKey);
    return extra ? [...shown, extra] : shown;
  }, [showAllMetrics, metricOptions, withData, activeKey]);

  // Three fetches, three purposes — deliberately NOT one dataset shared by all three surfaces:
  //  • the CHART fetches the exact visible window, grain-routed (raw ≤14d, hourly ≤90d, daily
  //    beyond) so a decade-wide view is ~one point per pixel instead of a million decrypts;
  //  • the RECENT-READINGS list is always raw and always short (the newest 50 — it exists to
  //    edit/delete individual readings, which a bucket has no identity for). All-time, so it is
  //    also where the series' newest reading and — when it isn't full — its exact total come from;
  //  • the ANALYTICS panel is always raw over a BOUNDED window (30 days), because every
  //    statistic in it counts readings — or over the chart's whole window when the chart promoted
  //    a sparse window to raw, since that window is already small enough to read in full.
  const zone = effectiveTimeZone();
  const accountDate = today();
  const win = useMemo(() => validMeasurementRange(range) ? measurementFetchBounds(range, zone) : null, [range, zone, accountDate]);
  const cumulative = isCumulativeMetric(activeMetric, activeCustom);
  const chart = useMeasurementSeries({
    familyId,
    memberId: activeMember,
    metricType: activeMetric,
    customMetric: activeCustom,
    customUnit,
    displayUnit,
    seriesKey: activeKey,
    range,
    window: win,
    cumulative,
    showRawAnyway,
  });
  const series = chart.points;

  const recentQuery = useQuery({
    queryKey: ["measurements", familyId, activeMember, "recent", activeMetric, activeCustom ?? ""],
    queryFn: () =>
      api.listMeasurements(familyId!, {
        member_id: activeMember,
        metric_type: activeMetric,
        // Narrowed to this custom series: a denser sibling under "other" (water, logged several
        // times a day) would otherwise fill the 50 and push this series' readings out.
        custom_metric: activeCustom ?? undefined,
        limit: RECENT_LIMIT,
      }),
    enabled: !!familyId && !!activeMember,
  });
  // An empty bounded window cannot establish history when the all-time probe failed.
  // TWIN: Android/iOS MeasurementsScreen probe failure guards.
  // Until the index lands, only the series that was asked for is certain: "weight" is a fallback.
  const seriesKnown = !!measurements.data || activeKey === (metricParam || metric);
  // Counted, because the next try clears the error and an unread history must not look empty.
  const indexMissing = !measurements.data && measurements.errorUpdateCount > 0;
  // It hides nothing the asked-for series has read for itself.
  const indexFailed = indexMissing && (!seriesKnown || (series.length === 0 && !recentQuery.data?.length));
  const historyFailed = indexFailed || recentQuery.isError || !!chart.error;
  const historyBudget = readBudgetErrorMessage(chart.error) ?? readBudgetErrorMessage(indexFailed ? measurements.error : null)
    ?? readBudgetErrorMessage(recentQuery.error);
  const recent = (recentQuery.data ?? [])
    .filter((m) => seriesKey(m) === activeKey)
    .sort((a, b) => new Date(b.measured_at).getTime() - new Date(a.measured_at).getTime());
  // The series' all-time total, only when it is EXACT — the probe came back short of its limit,
  // so it holds every reading. "3 readings so far" over a longer history would be a lie.
  const recentTotal =
    recentQuery.isSuccess && recentQuery.data.length < RECENT_LIMIT ? recent.length : null;
  const nudge = sparseNudge(recentTotal);
  // Only 12 rows render, for layout.
  const recentShown = recent.slice(0, 12);
  // Each recent row's dot is its own canonical values against a covering server policy.
  const policyFor = useReadingPolicies(familyId ?? undefined, recentShown);

  // ONE complete server summary for the EXACT selected window (no 30-day analytic cap
  // standing in for it): every statistic, share and the band's policy. Glucose adds AGP 48 and
  // shares this scope (and request) with the glucose card. Chart points are drawing only.
  const pageScope = useMemo(
    () => activeMember && win
      ? summaryScope(activeMember, activeMetric, activeCustom, chart.selectedUnit, win,
          { agpSlots: activeMetric === "blood_glucose" ? SUMMARY_AGP_SLOTS : 0 })
      : null,
    [activeMember, activeMetric, activeCustom, chart.selectedUnit, win],
  );
  const pageSummary = useMeasurementSummary(familyId ?? undefined, pageScope);
  const activeSummary = pageSummary.state.status === "ready" ? pageSummary.state.summary : null;
  // The panel tiers itself from the response; a hidden tier with no urgent fact takes its
  // whole column (and disclaimer) with it.
  const analyticsHidden = activeSummary?.analytics_tier === "hidden" && !activeSummary.urgency;
  // The "Latest" headline reads the newest reading from the (bounded) index, so it stays shown
  // even when the chosen chart window has no readings in it.
  const latest = useMemo(() => {
    let best: Measurement | null = null;
    for (const m of all)
      if (seriesKey(m) === activeKey && (activeMetric !== "other" || chart.selectedUnit === undefined || (m.unit ?? "") === chart.selectedUnit) && (!best || m.measured_at > best.measured_at)) best = m;
    return best;
  }, [all, activeKey, activeMetric, chart.selectedUnit]);
  // ...or from the all-time probe when the 90-day index lacks it (a series last logged longer
  // ago), whichever is later.
  const recentNewest = recent.find(m => activeMetric !== "other" || chart.selectedUnit === undefined || (m.unit ?? "") === chart.selectedUnit) ?? null;
  const newestOriginal =
    latest && (!recentNewest || Date.parse(latest.measured_at) >= Date.parse(recentNewest.measured_at))
      ? latest : recentNewest;
  const newest = newestOriginal ? shown(newestOriginal) : null;
  // A day's metric leads with its latest day's total: the server's own sum, for the readings here may
  // be a few of that day's. Without that sum the newest reading stands, named as one.
  // Twin: Android MeasurementsScreen `dayTotal`.
  const daySummary = cumulative && activeSummary ? (displayUnit ? summaryForDisplay(activeSummary, displayUnit) : activeSummary) : null;
  const latestDay = daySummary?.daily_totals && daySummary.latest
    ? { total: daySummary.daily_totals.last, day: isoDateInZone(daySummary.latest.measured_at, zone) ?? "" }
    : null;
  const newestMs = newestOriginal ? Date.parse(newestOriginal.measured_at) : null;

  // Auto-fit: on arrival and on each metric/person change, open on the narrowest window
  // holding the series' newest reading, rather than on "No readings in this range" over a history
  // that exists. Once per series, and only once the series is known and the all-time probe has
  // answered: a reading logged while the page is open must not snap the window back to 14D.
  const fittedFor = useRef<string | null>(null);
  const fitScope = `${activeMember}|${activeKey}`;
  const fitReady = seriesKnown && recentQuery.isSuccess && !historyFailed;
  useEffect(() => {
    if (rangePicked || !fitReady || fittedFor.current === fitScope) return;
    fittedFor.current = fitScope;
    const preset = autoFitPreset(newestMs);
    // Same object when nothing changes: effects keyed on the range (the Show-anyway reset, the
    // overlay fetch) must not re-run for a fit that lands where the window already is.
    setRange((r) => (r.preset === preset ? r : { preset }));
  }, [rangePicked, fitReady, fitScope, newestMs]);

  // Rule 1b: the window is empty because the newest reading predates it. Gated on the CHOSEN
  // window's own fetch floor — never on a fallback-clamped fetch, where the reading may well be
  // inside the chosen window and "no readings in the last year" would be false.
  const emptyWindow =
    !historyFailed &&
    newestMs != null &&
    series.length === 0 &&
    !chart.isLoading &&
    !!win && newestMs < win.startMs;
  // ...and the window that holds it, which the empty-window button jumps to.
  const newestPreset = autoFitPreset(newestMs);
  // Below SPARSE_READINGS readings a moving average or a newer-vs-older trend is noise — and the
  // panel below says patterns start at five, so the chart must not show one at four. READINGS, not
  // points: a bucket stands for its own count, and four day buckets of CGM are 1,152 readings, not
  // a sparse series (the Android/iOS `windowReadings` twin).
  const windowReadings =
    chart.grain === "raw" ? series.length : series.reduce((n, p) => n + (p.bucketCount ?? 0), 0);
  const sparseChart = windowReadings < SPARSE_READINGS;

  // For heart rate, shade workout periods on the chart (active vs sedentary context) — windowed
  // to the same visible range so we don't pull every workout ever (no server default here).
  const workoutWin = rangeFetchBounds(range);
  const workouts = useQuery({
    queryKey: ["workouts", activeUnit?.id, activeMember, "hr-activity", workoutWin.start, workoutWin.end ?? ""],
    queryFn: ({ signal }) =>
      historyWindow((page) => api.listWorkouts(activeUnit!.id, activeMember, workoutWin.start, workoutWin.end, page), signal)
        .then((history) => history.items),
    enabled: !!activeUnit && !!activeMember && activeMetric === "heart_rate" && !!win,
  });
  const activityRanges =
    activeMetric === "heart_rate"
      ? (workouts.data ?? [])
          .filter((w) => w.started_at && w.ended_at)
          .map((w) => ({
            start: new Date(w.started_at as string).getTime(),
            end: new Date(w.ended_at as string).getTime(),
          }))
      : undefined;
  const seriesUnit = series[0]?.unit ?? (activeMetric === "other" ? chart.selectedUnit ?? newest?.unit ?? null : displayUnit ?? metricUnit(activeMetric));
  const override = findRangeOverride(ranges.data, activeMetric, activeCustom);
  // The band is the summary's SERVER-RESOLVED policy, projected into the shown unit.
  const resolved = effectiveRange(activeSummary?.resolved_range ?? null, activeMetric, seriesUnit);
  // The unit the chart shows, handed to every editor launched from it: a custom series
  // without one is unitless, a known metric without one keeps the remembered default.
  const chartUnit = seriesUnit ?? (activeMetric === "other" ? "" : null);
  // The file importer for this person, with the series as context only.
  const importHref = member && flag("integration_file_import") ? measurementImportPath(member.id, activeKey) : null;
  // A known child's BMI points to their Growth centiles instead of an adult category.
  const growthHref = member && flag("growth") ? `/growth/${member.id}` : null;
  const eff = { ...drawableBand(resolved), isOverride: resolved?.label === "Personal target" };
  // The product's suggestion for this series; undefined = no summary delivered (editor falls back).
  const suggestedRange = activeSummary ? activeSummary.suggested_range : undefined;

  // Regimen overlay. PRIVACY: `is_self`, NOT useUnitRole().isOwner — owner is a family-unit
  // rank, so using it would show a teenager's "Keep private" lane to the unit owner.
  const {
    lanes: overlayLanes,
    shownLanes,
    selected: overlaySel,
    setSelected: setOverlaySel,
  } = useRegimenOverlayControl({
    familyId,
    memberId: activeMember,
    range,
    isSelf: !!member?.is_self,
    surface: "measurements",
    metricKey: activeKey,
  });

  // Annotations for the active series (markers on the chart).
  const seriesAnnotations = (annotations.data ?? []).filter(
    (a) =>
      a.metric_type === activeMetric &&
      (activeMetric !== "other" || (a.custom_metric ?? null) === (activeCustom ?? null)),
  );
  const notesUntil = chart.domain.endMs - 1;
  // The window's TRUE reading count (server summary), only where it describes this chart's
  // payload: a raw chart over exactly the summary's window. A cumulative chart's points are day
  // totals, and the "Show anyway" escape fetches up to a year raw while the summary still covers
  // the 30-day analytics window.
  const readingCount =
    chart.grain === "raw" &&
    !cumulative &&
    win?.start === chart.rawWindow?.start &&
    (win?.end ?? "") === (chart.rawWindow?.end ?? "")
      ? (activeSummary?.n ?? undefined)
      : undefined;

  // First-run setup: the person has no readings at all yet.
  const measEmpty =
    !historyFailed && measurements.isSuccess && all.length === 0 &&
    recentQuery.isSuccess && recent.length === 0;
  const measFirstRun = useShouldShowSetup("measurements", measEmpty);
  const weightGoal = member ? weightGoalGate(member, today()) : "hide";

  if (!activeUnit) return <LoadingScreen />;

  // Back-entry beside the chart, for an empty or sparse history too. Writers only;
  // the importer link is offered only where the file importer is switched on. A day's metric
  // mostly syncs by itself, so there it stands below the chart.
  const backEntry = member && seriesKnown && (
    <WriteGate>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2 text-sm">
        <AddMeasurementDialog
          key={`day-${activeKey}`}
          familyId={activeUnit.id}
          member={member}
          defaultMetric={activeMetric}
          defaultCustom={activeCustom ?? ""}
          knownCustom={knownCustom}
          initialMode="day"
          initialUnit={chartUnit}
          importHref={importHref}
          trigger={<Button variant="outline" size="sm">Enter several readings</Button>}
        />
        {importHref
          ? <Link to={importHref} className={buttonVariants({ variant: "link", size: "sm" })}>Import readings from a file</Link>
          : <span className="text-muted-foreground">{IMPORT_UNAVAILABLE}</span>}
      </div>
    </WriteGate>
  );

  return (
    <div className="">
      {restores.map((row) => <MeasurementRestore key={row.id} familyId={familyId!} m={row} onSaved={() => setRestores((rows) => rows.filter((r) => r.id !== row.id))} />)}
      <PageHeader
        title="Measurements"
        // Name whose readings these are — the page follows the header person switcher, so without
        // this it's ambiguous which family member is shown.
        description={member ? `Readings for ${member.display_name}` : undefined}
        actions={
          <>
            <Link
              to={`/measurements/table?member=${activeMember}`}
              className={buttonVariants({ variant: "outline", size: "sm" })}
            >
              <Table className="size-4" /> Data table
            </Link>
            {member && (
              <WriteGate>
                <AddMeasurementDialog
                  familyId={activeUnit.id}
                  member={member}
                  defaultMetric={activeMetric}
                  defaultCustom={activeCustom ?? ""}
                  knownCustom={knownCustom}
                  initialUnit={chartUnit}
                />
              </WriteGate>
            )}
          </>
        }
      />

      {member && (
        <PageSetup
          pageKey="measurements"
          icon={<Activity />}
          title="Track your first measurement"
          description="Weight, blood pressure, glucose and more — log a reading to start a trend, with charts and insights like the preview behind this."
          sample="chart"
          empty={measEmpty}
          action={
            <AddMeasurementDialog
              familyId={activeUnit.id}
              member={member}
              defaultMetric={activeMetric}
              defaultCustom={activeCustom ?? ""}
              knownCustom={knownCustom}
              initialUnit={chartUnit}
              trigger={<Button>Track your first measurement</Button>}
            />
          }
        />
      )}

      {!measFirstRun && (
      <>
      {/* Person is chosen from the global header switcher (ActiveMemberProvider drives every
          member-scoped page via useMemberRoute), so no per-page people picker here. */}

      {activeMetric === "other" && chart.units.length > 0 && (
        <div className="mb-3 flex items-center gap-2">
          <label htmlFor="mp-unit-scale" className="text-xs font-medium text-muted-foreground">
            Unit scale
          </label>
          <Select
            id="mp-unit-scale"
            aria-label="Unit scale"
            className="w-auto"
            value={chart.selectedUnit ?? ""}
            onChange={(e) => setCustomUnit(e.target.value)}
          >
            {chart.units.map((u) => (
              <option key={u} value={u}>
                {u || "No unit"}
              </option>
            ))}
          </Select>
        </div>
      )}

      {/* Metric selector (segmented). Scrolls horizontally on narrow screens when needed. */}
      <div className="mb-5 flex flex-wrap items-center gap-2">
        <div className="min-w-0 flex-1">
          <div className="-mx-1 overflow-x-auto px-1 [scrollbar-width:thin]">
            <Segmented
              size="sm"
              label="Metric"
              panelId="metric-panel"
              options={shownMetricOptions}
              value={activeKey}
              onChange={(v) => setMetric(v)}
            />
          </div>
        </div>
        {withoutData.length > 0 && (
          <Button
            variant="ghost"
            size="sm"
            onClick={() => setShowAllMetrics((v) => !v)}
            aria-expanded={showAllMetrics}
          >
            {showAllMetrics ? "Show tracked only" : `All metrics (${withoutData.length} more)`}
          </Button>
        )}
      </div>

      {member && (
        <MeasurementSparklines
          familyId={activeUnit.id}
          memberId={activeMember}
          onPick={(key, unit) => setMetric(key, unit)}
          className="mb-4"
        />
      )}

      {/* The region the metric tablist controls — without it `aria-selected` refers to
          nothing a screen reader can follow. */}
      <div
        id="metric-panel"
        role="tabpanel"
        aria-label={`${seriesLabel(activeKey)} details`}
        className="grid gap-4 [grid-template-columns:repeat(auto-fit,minmax(min(100%,320px),1fr))]"
      >
        {/* Chart card */}
        <SectionCard className="p-5" bodyClassName="space-y-4">
          <div className="flex items-start justify-between gap-3">
            <div className="min-w-0">
              <p className="text-base font-semibold">{seriesLabel(activeKey)}</p>
              {/* Only shown when there IS a band — "none set" is already stated (and is
                  actionable) on the reference-range row next to "Edit range" below. */}
              {suggestionBandText(eff) && (
                <p className="mt-0.5 text-[12px] font-medium text-ink-3">
                  {`Your range ${suggestionBandText(eff)}${seriesUnit ? ` ${seriesUnit}` : ""}`}
                </p>
              )}
            </div>
          </div>

          {newest && !(cumulative && pageSummary.isLoading) && (
            <div>
              <p className="font-serif text-[34px] font-semibold leading-none tabular-nums">
                {formatReading(latestDay ? { ...newest, value: latestDay.total } : newest)}
              </p>
              <p className="mt-1.5 text-[12px] font-medium text-ink-3">
                {latestDay ? dayTotalCaption(latestDay.day) : `Latest · ${readingWhen(newest)}`}
              </p>
            </div>
          )}

          {newestOriginal && !newest && <p>Latest unavailable — Unit needs review — excluded from calculations</p>}

          {/* Reference-range summary + inline editor */}
          <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
            <span className="text-muted-foreground">
              {cumulative ? "Target range" : "Reference range"}:{" "}
              <span className="font-medium text-foreground">
                {suggestionBandText(eff)
                  ? `${suggestionBandText(eff)}${seriesUnit ? ` ${seriesUnit}` : ""}`
                  : pageSummary.state.status === "ready" ? "none set" : "unavailable"}
              </span>
              {eff.target != null && (
                <>
                  {" "}
                  · target{" "}
                  <span className="font-medium text-foreground">
                    {formatReadingValue(eff.target)}
                    {seriesUnit ? ` ${seriesUnit}` : ""}
                  </span>
                </>
              )}{" "}
              {/* A band is only ever the person's own now: tag it "your range"; no silent-fallback badges. */}
              {eff.low != null && eff.high != null && eff.isOverride && (
                <Badge variant="default" className="ml-1">
                  your range
                </Badge>
              )}
              {!(eff.low != null && eff.high != null) && member && seriesKnown && pageSummary.state.status === "ready" && (
                <ChooseRangeButton
                  familyId={activeUnit.id}
                  member={member}
                  metric={activeMetric}
                  customMetric={activeCustom}
                  unit={seriesUnit}
                  override={override}
                  suggested={suggestedRange}
                  className="ml-1"
                />
              )}
            </span>
            {member && seriesKnown && (
              <WriteGate block>
                <div className="flex items-center gap-1">
                  <FavoriteMetricButton
                    familyId={activeUnit.id}
                    memberId={member.id}
                    metricType={activeMetric}
                    customMetric={activeCustom}
                    favorite={override?.favorite ?? false}
                  />
                  <EditRangeDialog
                    familyId={activeUnit.id}
                    member={member}
                    metric={activeMetric}
                    customMetric={activeCustom}
                    unit={seriesUnit}
                    override={override}
                    suggested={suggestedRange}
                  />
                </div>
              </WriteGate>
            )}
          </div>
          {!cumulative && backEntry}

          {member && ["weight", "height", "bmi", "waist", "hip"].includes(activeMetric) && (
            <BodyComposition measurements={all} member={member} growthHref={growthHref} />
          )}

          {indexMissing && !historyFailed && (
            <LoadError
              variant="inline"
              title="Other measurements could not be loaded."
              onRetry={() => void measurements.refetch()}
              retrying={measurements.isFetching}
            />
          )}
          {historyFailed && historyBudget ? (
            // A read-budget refusal is an answer for this window: say what to change, and keep
            // the window — a retry of the same window would only be refused again.
            <p role="status" className="rounded-lg border border-dashed px-3 py-6 text-center text-sm text-muted-foreground">
              {historyBudget}
            </p>
          ) : historyFailed ? (
            <LoadError
              title="Could not load measurement history"
              onRetry={() => {
                if (measurements.isError) void measurements.refetch();
                if (recentQuery.isError) void recentQuery.refetch();
                if (chart.error) chart.refetch();
              }}
            />
          ) : series.length === 0 && !newestOriginal ? (
            <BlurredPreview
              icon={<Activity />}
              title="No readings for this metric"
              description="Log a reading to start charting — your trend, reference band and insights appear like the preview behind this."
              sample="chart"
            />
          ) : (
            <>
              {!cumulative && !sparseChart && (
                <label className="flex items-center justify-end gap-2 text-xs text-muted-foreground">
                  Show 7-day moving average
                  <Switch checked={showTrend} onCheckedChange={setShowTrend} />
                </label>
              )}
              {/* Deliberately OUTSIDE any WriteGate — overlaying is a read affordance, and a
                  viewer-role co-member can already see both the readings and the regimen. */}
              <RegimenOverlayChips
                className="justify-end"
                lanes={overlayLanes}
                selected={overlaySel}
                onChange={setOverlaySel}
              />
              {!win ? <p role="alert">Choose valid measurement dates.</p> : series.length === 0 && chart.retainedCount > 0 ? <p>Measurement calculations unavailable — retained readings need review.</p> : emptyWindow && newest ? (
                <div className="py-10 text-center text-sm text-muted-foreground">
                  <p>
                    {`No ${seriesLabel(activeKey)} readings ${windowPhrase(range)} · latest ${formatReading(newest)} on ${formatDate(newest.measured_at)}`}
                  </p>
                  <Button
                    variant="outline"
                    size="sm"
                    className="mt-3"
                    onClick={() => pickRange({ preset: newestPreset })}
                  >
                    {showWindowLabel(newestPreset)}
                  </Button>
                </div>
              ) : (
                <MeasurementChart
                  // Remount when the metric/member changes so the chart resets (zoom, etc.);
                  // the time window is controlled via `range` (no remount needed on change).
                  key={activeKey}
                  data={series}
                  range={range}
                  measurementWindow={chart.rawWindow ?? undefined}
                  // The window actually fetched: below SPARSE_READINGS points the chart spans it
                  // instead of shrinking to a ±12-hour void around one reading. A raw
                  // chart only — a few buckets are thousands of readings, not sparse.
                  domain={chart.grain === "raw" ? chart.domain : undefined}
                  showControls={false}
                  // A unitless custom series had no Y-axis title at all (binding axis-label rule).
                  yLabel={`${seriesLabel(activeKey)}${seriesUnit ? ` (${seriesUnit})` : ""}`}
                  refLow={eff.low}
                  refHigh={eff.high}
                  ref2Low={eff.value2Low}
                  ref2High={eff.value2High}
                  target={eff.target}
                  refLabel="your range"
                  annotations={seriesAnnotations.map((a) => ({ id: a.id, at: a.at, note: a.note }))}
                  annotationsUntil={notesUntil}
                  activityRanges={activityRanges}
                  // undefined, not [], so an unselected overlay leaves output byte-identical.
                  regimenLanes={shownLanes.length > 0 ? shownLanes : undefined}
                  cumulative={cumulative}
                  // So a raw chart whose max_points=1000 payload is a decimated sample of a denser
                  // window reports the real count, not "n = 1000".
                  readingCount={readingCount}
                  // Gated here too: a switch left "on" for a denser series would otherwise
                  // still draw an average through three points.
                  trendLine={showTrend && !sparseChart}
                  grain={chart.grain}
                />
              )}
              {(chart.buckets?.reduce((n, b) => n + (b.excluded_unconvertible ?? 0), 0) ?? 0) > 0 && <p className="text-xs text-muted-foreground">{chart.buckets?.reduce((n, b) => n + (b.excluded_unconvertible ?? 0), 0)} excluded from calculations — Unit needs review.</p>}
              {chart.buckets?.some(b => b.unavailable_reason) && <p className="text-xs text-muted-foreground">Measurement summary unavailable.</p>}
              {/* Coverage caveats: the aggregate cache is rebuilding (we're showing a bounded
                  raw window instead), the oldest buckets were dropped, or the series mixed
                  units. Never imply a truncated history is complete. */}
              {chart.note && (
                <p className="flex flex-wrap items-center gap-x-2 text-[12px] text-ink-3">
                  {chart.note}
                  {/* The escape hatch. A user must never be unable to reach readings that
                      exist — the fallback narrows the window for cost, not because the data
                      is gone. */}
                  {chart.canShowAnyway && (
                    <button
                      type="button"
                      className="inline-flex min-h-11 items-center px-2 font-semibold text-primary underline underline-offset-2"
                      onClick={() => setShowRawAnyway(true)}
                    >
                      Show anyway
                    </button>
                  )}
                </p>
              )}
              {/* The sparse nudge, wholly write-gated: "log another" is not something a
                  viewer can do. The dialog's fields are initial-only state, so it remounts
                  per series; it gets the RAW custom name — the humanised label would start a
                  second series. */}
              {member && nudge && (
                <WriteGate>
                  <div className="flex flex-wrap items-center gap-x-3 gap-y-2 text-[12px] text-ink-3">
                    {nudge}
                    <AddMeasurementDialog
                      key={activeKey}
                      familyId={activeUnit.id}
                      member={member}
                      defaultMetric={activeMetric}
                      defaultCustom={activeCustom ?? undefined}
                      knownCustom={knownCustom}
                      initialUnit={chartUnit}
                      trigger={
                        <Button variant="outline" size="sm">
                          + Log {seriesLabel(activeKey)}
                        </Button>
                      }
                    />
                  </div>
                </WriteGate>
              )}
              <div className="flex justify-end">
                <TimeRangeChips value={range} onChange={pickRange} />
              </div>
            </>
          )}
          {cumulative && backEntry}
        </SectionCard>

        {/* Analytics card (each renders its own surface). It reads RAW readings over a bounded
            window — every statistic in it counts readings. Only when that window holds nothing
            does it fall back to the chart's buckets, and then `grain` gates it so no reading-level
            statistic is ever computed over bucket means. */}
        {!historyFailed && pageSummary.budgetMessage ? (
          <p role="status" className="text-sm text-muted-foreground">{pageSummary.budgetMessage}</p>
        ) : !historyFailed && pageSummary.isError ? (
          <LoadError title="Could not load measurement statistics" onRetry={pageSummary.refetch} />
        ) : !historyFailed && (series.length > 0 || (activeSummary?.n_total ?? 0) > 0) &&
          (activeMetric === "blood_glucose" && member ? (
            <GlucoseAnalyticsCard
              familyId={familyId!}
              member={member}
              measurementWindow={win}
              range={range}
              onRangeChange={pickRange}
            />
          ) : analyticsHidden ? null : (
            <div className="flex flex-col gap-4">
              <MetricAnalyticsPanel
                summaryState={pageSummary.state}
                displayUnit={displayUnit}
                metric={activeMetric}
                unit={seriesUnit ?? ""}
                cumulative={cumulative}
                sex={member?.sex === "male" || member?.sex === "female" ? member.sex : null}
                ageYears={memberAge(member)}
                adultBmiBands={!member || !isKnownMinor(member, today())}
                growthHref={growthHref}
              />
              {/* Only beside figures: an unavailable summary has no categories to qualify, nor has a day's total. */}
              {!cumulative && pageSummary.state.status === "ready" && (
                <MedicalDisclaimer>
                  Categories and reference ranges (e.g. blood-pressure or BMI classifications) are
                  general guidance, not a diagnosis. Talk to a healthcare professional about any
                  reading.
                </MedicalDisclaimer>
              )}
            </div>
          ))}
      </div>

      {/* Weight goal — adults only (children get growth percentiles; the server
          enforces the same gate). A relative whose age is unknown is told why instead. */}
      {activeMetric === "weight" && member && weightGoal === "show" && (
        <div className="mt-4">
          <WeightGoalCard
            familyId={familyId!}
            member={member}
            // The goal reads the single newest READING (never a bucket mean), so it takes the
            // recent-readings fetch rather than the grain-routed chart series.
            series={recent}
            seriesUnit={seriesUnit ?? "kg"}
          />
        </div>
      )}
      {activeMetric === "weight" && weightGoal === "age-unknown" && (
        <p role="note" className="mt-4 text-[13px] text-muted-foreground">
          Age unknown — add a date of birth or birth year to set a weight goal.
        </p>
      )}

      {activeMember && (
        <div className="mt-4">
          <ActivityBreakdownCard familyId={familyId!} memberId={activeMember} />
        </div>
      )}

      {seriesKnown && (
        <div className="mt-4">
          <ChartNotes
            annotations={seriesAnnotations}
            familyId={familyId!} memberId={activeMember} metric={activeMetric} customMetric={activeCustom}
            onDelete={setConfirmNote}
          />
        </div>
      )}

      {recent.length > 0 && (
        <div className="mt-4">
          {/* The label counts the rows it shows; the rest are one click away in the data
              table, opened on this series. */}
          <Disclosure label={`Recent readings (${recentShown.length})`}>
          <div className="grid gap-x-6 [grid-template-columns:repeat(auto-fit,minmax(220px,1fr))]">
            {recentShown.map((m) => (
              <RecentReadingRow
                key={m.id}
                reading={m}
                policy={policyFor(m)}
                // Edit lived only in the Data table, so the page where you actually spot a typo
                // could only delete and re-enter — losing the reading's notes and original
                // timestamp. Same dialog both places now.
                onEdit={() => {
                  // Latch the series first, as delete does: an edit that moves the newest
                  // reading behind another series' newest must not switch the page.
                  setMetric(activeKey, customUnit);
                  setEditing(m);
                }}
                onDelete={() => del.mutate(m)}
                deleting={del.isPending && del.variables?.id === m.id}
              />
            ))}
          </div>
          {recent.length > recentShown.length && (
            <ViewAllReadingsLink memberId={activeMember} seriesKey={activeKey} total={recentTotal} />
          )}
          </Disclosure>
        </div>
      )}
      </>
      )}
      <ConfirmDialog
        open={!!confirmNote}
        onOpenChange={(o) => { if (!o) { setConfirmNote(null); delNote.reset(); } }}
        error={deleteFailure(delNote.error, "Could not delete chart note. Try again.")}
        destructive
        title="Delete chart note?"
        description="This removes the note from the chart. This can't be undone."
        confirmLabel="Delete"
        loading={delNote.isPending}
        onConfirm={() => { if (confirmNote) delNote.mutate(confirmNote); }}
      />
      {editing && (
        <EditMeasurementDialog
          familyId={familyId!}
          measurement={editing}
          member={member}
          onClose={() => setEditing(null)}
          // The dialog's own write refreshes the readings (ownWrite).
          onSaved={() => setEditing(null)}
        />
      )}
    </div>
  );
}

/** Timeline notes for the active chart — add a dated marker (e.g. "started insulin")
 *  and remove existing ones. Markers render as vertical lines on the chart above. */
function ChartNotes({
  annotations,
  familyId, memberId, metric, customMetric,
  onDelete,
}: {
  annotations: MeasurementAnnotation[];
  familyId: string; memberId: string; metric: MetricType; customMetric: string | null;
  onDelete: (id: string) => void;
}) {
  useFormatPreferences();
  const [open, setOpen] = useState(false);
  // Split date + time so both route through the shared account-formatted Input (a bare
  // datetime-local renders in the browser locale).
  const [atDate, setAtDate] = useState(() => today());
  const [atTime, setAtTime] = useState(() => zonedHhmm(new Date().toISOString()));
  const [note, setNote] = useState("");
  const [dateError, setDateError] = useState<string | null>(null);
  // Scale: search + incremental reveal so hundreds of notes stay fast & readable.
  const [query, setQuery] = useState("");
  const [visible, setVisible] = useState(25);

  const sorted = useMemo(
    () =>
      [...annotations].sort((a, b) => new Date(b.at).getTime() - new Date(a.at).getTime()),
    [annotations],
  );
  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return q ? sorted.filter((a) => a.note.toLowerCase().includes(q)) : sorted;
  }, [sorted, query]);

  const qc = useQueryClient();
  const { user } = useAuth();
  const errorId = useId();
  const [confirmLeave, setConfirmLeave] = useState(false);
  const write = useFormWrite<Parameters<typeof api.createAnnotation>[1], Awaited<ReturnType<typeof api.createAnnotation>>>({
    owner: { epoch: sessionEpoch(), userId: user?.id ?? "", familyId, subjectId: memberId, endpoint: `measurement-annotations/${metric}/${customMetric}` },
    send: async (snapshot) => ({ outcome: "confirmed", result: await ownWrite(qc, snapshot.owner.familyId, "measurement-annotations", () =>
      api.createAnnotation(snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key })) }),
    onAcknowledged: () => { toast.success("Note added"); setNote(""); setDateError(null); setOpen(false); },
  });
  useEffect(() => { setNote(""); setDateError(null); setOpen(false); }, [familyId, memberId, metric, customMetric, user?.id]);
  useEffect(() => {
    const clear = () => { setNote(""); setDateError(null); setOpen(false); };
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
  }, []);
  const submit = () => {
    if (!note.trim()) return;
    if (!isCalendarDate(atDate)) {
      setDateError(MEASUREMENT_DATE_INVALID);
      return;
    }
    setDateError(null);
    const body = { member_id: memberId, metric_type: metric, custom_metric: metric === "other" ? customMetric : null,
      at: zonedIso(atDate, atTime || "00:00"), note: note.trim() };
    write.correct(body); void write.submit(body);
  };

  return (
    <div className="rounded-lg border p-3">
      <div className="flex items-center justify-between gap-2">
        <p className="text-sm font-medium">Chart notes ({annotations.length})</p>
        <WriteGate>
          <Button
            variant="outline"
            size="sm"
            onClick={() => {
              if (write.busy) return;
              if (open && write.unconfirmed) { setConfirmLeave(true); return; }
              if (!write.snapshot) setAtDate(today());
              if (!write.snapshot) setAtTime(zonedHhmm(new Date().toISOString()));
              setDateError(null);
              setOpen((o) => !o);
            }}
          >
            {open ? "Cancel" : "Add note"}
          </Button>
        </WriteGate>
      </div>
      {open && (
        <fieldset disabled={write.editsLocked} aria-describedby={errorId} className="mt-3 flex min-w-0 flex-col gap-2 sm:flex-row sm:items-end">
          <Input
            type="date"
            value={atDate}
            max={today()}
            onChange={(e) => { setAtDate(e.target.value); setDateError(null); }}
            className="sm:w-40"
            aria-label="Note date"
            aria-invalid={!!dateError || undefined}
          />
          <Input
            type="time"
            value={atTime}
            onChange={(e) => setAtTime(e.target.value)}
            className="sm:w-32"
            aria-label="Note time"
          />
          <Input
            placeholder="e.g. started insulin"
            value={note}
            onChange={(e) => setNote(e.target.value)}
            className="flex-1"
            aria-label="Note text"
          />
          <Button onClick={submit} disabled={write.editsLocked || !note.trim()}>
            Add
          </Button>
        </fieldset>
      )}
      {dateError && <p role="alert" className="mt-2 text-xs text-destructive">{dateError}</p>}
      <FormWriteError id={errorId} write={write} onRetry={write.retry} onStartNewAfterReview={write.startNewAfterReview} />
    <LeaveFormDialog open={confirmLeave} onOpenChange={setConfirmLeave} onLeave={() => setOpen(false)} />
      {annotations.length > 8 && (
        <Input
          placeholder="Search notes…"
          value={query}
          onChange={(e) => {
            setQuery(e.target.value);
            setVisible(25);
          }}
          className="mt-3"
          aria-label="Search notes"
        />
      )}
      {filtered.length > 0 ? (
        <>
          <ul className="mt-3 space-y-1">
            {filtered.slice(0, visible).map((a) => (
              <li key={a.id} className="flex items-center justify-between gap-3 text-sm">
                <span className="min-w-0 truncate">
                  <span className="text-muted-foreground">{formatDateTime(a.at)}</span> — {a.note}
                </span>
                <WriteGate>
                  <Button
                    variant="ghost"
                    size="icon"
                    aria-label="Delete note"
                    onClick={() => onDelete(a.id)}
                  >
                    <Trash2 />
                  </Button>
                </WriteGate>
              </li>
            ))}
          </ul>
          {filtered.length > visible && (
            <Button
              variant="ghost"
              size="sm"
              className="mt-1 w-full"
              onClick={() => setVisible((v) => v + 50)}
            >
              Show {Math.min(50, filtered.length - visible)} more ({filtered.length - visible} hidden)
            </Button>
          )}
        </>
      ) : (
        query && <p className="mt-3 text-sm text-muted-foreground">No notes match "{query}".</p>
      )}
    </div>
  );
}

/** A retained Undo attempt, independent of the removed history row. */
function MeasurementRestore({ familyId, m, onSaved }: { familyId: string; m: Measurement; onSaved: () => void }) {
  const qc = useQueryClient(); const errorId = useId();
    const writeOwner = { epoch: sessionEpoch(), userId: useAuth().user?.id ?? "", familyId, subjectId: m.member_id, endpoint: "measurements" };
  const currentWriteOwner = useRef(writeOwner); currentWriteOwner.current = writeOwner;
  const writeMounted = useRef(true);
  useEffect(() => { writeMounted.current = true; return () => { writeMounted.current = false; }; }, []);
  const isCurrent = (submitted: typeof writeOwner) => {
    const current = currentWriteOwner.current;
    return writeMounted.current && submitted.epoch === sessionEpoch() && submitted.epoch === current.epoch
      && submitted.userId === current.userId && submitted.familyId === current.familyId && submitted.subjectId === current.subjectId;
  };
const write = useFormWrite<Parameters<typeof api.createMeasurement>[1], Awaited<ReturnType<typeof api.createMeasurement>>>({
    owner: writeOwner,
    send: async ({owner,body,key}) => ({ outcome: "confirmed", result: await ownWrite(qc, owner.familyId, "measurements", () => api.createMeasurement(owner.familyId, body, { idempotencyKey: key }), (created) => !("idempotent_replay" in created && created.idempotent_replay === true), () => isCurrent(owner)) }),
    onAcknowledged: () => { toast.success("Reading restored"); onSaved(); },
  });
  const submit = () => void write.submit({
        member_id: m.member_id,
        metric_type: m.metric_type,
        custom_metric: m.custom_metric ?? undefined,
        unit: m.unit ?? undefined,
        value: m.value,
        value2: m.value2 ?? undefined,
        measured_at: m.measured_at,
        notes: m.notes ?? undefined,
        source: m.source,
        source_app: m.source_app ?? undefined,
      });
  const latestSubmit = useRef(submit); latestSubmit.current = submit;
  useEffect(() => { let current = true; queueMicrotask(() => { if (current) latestSubmit.current(); }); return () => { current = false; }; }, []);
  return <div aria-describedby={errorId}>
    <FormWriteError id={errorId} nothingToCorrect write={write} onRetry={write.retry} onStartNewAfterReview={write.startNewAfterReview} />
    {write.phase === "editing" && <WriteGate><Button onClick={submit}>Restore reading</Button></WriteGate>}
  </div>;
}
