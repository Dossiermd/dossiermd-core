import { suggestionBandText } from "@/lib/ranges";
import { measurementForComputation, measurementForDisplay } from "@/lib/units";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Activity } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { toast } from "sonner";
import { AddMeasurementDialog } from "@/components/AddMeasurementDialog";
import { BodyComposition } from "@/components/BodyComposition";
import { ChooseRangeButton } from "@/components/ChooseRangeButton";
import { EditRangeDialog } from "@/components/EditRangeDialog";
import { FavoriteMetricButton } from "@/components/FavoriteMetricButton";
import { MeasurementChart } from "@/components/MeasurementChart";
import { PollReadError } from "@/components/PollReadError";
import { RecentReadingRow, ViewAllReadingsLink } from "@/components/RecentReadingRow";
import { RegimenOverlayChips } from "@/components/RegimenOverlayChips";
import { useRegimenOverlayControl } from "@/lib/useRegimenOverlay";
import { TimeRangeChips } from "@/components/TimeRangeChips";
import { autoFitPreset, measurementFetchBounds, validMeasurementRange, type TimeRangeSel } from "@/lib/timeRange";
import { useMeasurementIndex, useRecentReadings } from "@/lib/useMeasurementIndex";
import { useMeasurementSeries } from "@/lib/useMeasurementSeries";
import { summaryScope, useMeasurementSummary, useReadingPolicies } from "@/lib/useMeasurementSummary";
import { WriteGate } from "@/components/WriteGate";
import { Button, buttonVariants } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Disclosure } from "@/components/ui/disclosure";
import { LoadError } from "@/components/ui/feedback";
import { Select } from "@/components/ui/input";
import { api } from "@/lib/api";
import { ownWrite } from "@/lib/realtime";
import {
  drawableBand,
  effectiveRange,
  isCumulativeMetric,
  findRangeOverride,
  formatReading,
  measurementSeriesKey as seriesKey,
  seriesLabel,
  accountDisplayUnit,
} from "@/lib/schedule";
import { readState, sectionReadError } from "@/lib/readState";
import { tileFetchWindow } from "@/lib/tileSeries";
import { useAuth } from "@/providers/AuthProvider";
import { useFeatureFlags } from "@/lib/featureFlags";
import { measurementImportPath } from "@/lib/measurementBackEntry";
import type { Measurement, Member, MetricType } from "@/lib/types";
import { cn, effectiveTimeZone, today } from "@/lib/utils";

export function MeasurementsCard({ familyId, member }: { familyId: string; member: Member }) {
  const qc = useQueryClient();
  // The signed-in account's /me: its unit system re-renders the card when Settings changes it.
  const { user } = useAuth();
  const flag = useFeatureFlags();
  // Empty = no explicit choice yet → auto-select the series with the latest reading.
  const [metric, setMetric] = useState<string>("");
  const [customUnit, setCustomUnit] = useState<string | undefined>();
  // Card-owned chart window (drives the windowed chart fetch below).
  const [range, setRange] = useState<TimeRangeSel>({ preset: "14d" });
  // A window the user chose sticks for the rest of the visit, across series and people; auto-fit
  // (below) only fills in while nobody has picked one — the Measurements page's rule.
  const [rangePicked, setRangePicked] = useState(false);
  const pickRange = useCallback((r: TimeRangeSel) => {
    setRangePicked(true);
    setRange(r);
  }, []);

  // Index fetch (recent window, server default): drives the metric picker + defaults + the
  // recent-readings list. Bounded so the picker's options are stable across chart windows.
  const measurements = useMeasurementIndex(familyId, member.id);

  const ranges = useQuery({
    queryKey: ["metric-ranges", familyId, member.id],
    queryFn: () => api.listMetricRanges(familyId, member.id),
    enabled: !!familyId && !!member.id,
  });

  const del = useMutation({
    // ownWrite refreshes every measurement view once and absorbs the server's echo.
    mutationFn: (id: string) =>
      ownWrite(qc, familyId, "measurements", () => api.deleteMeasurement(familyId, id)),
    onSuccess: () => {
      toast.success("Measurement removed");
    },
    onError: () => toast.error("Could not remove measurement."),
  });

  // "No measurements yet." only from a read that landed: `?? []` said it over a failed or
  // pending read too. The derivations below render only in the known branch.
  const read = readState(measurements);
  const subject = "this person's measurements";
  const all = measurements.data ?? [];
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

  // The series with the single most-recent reading — the sensible default to show.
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

  // Honour an explicit pick (when its series still has data); otherwise default to
  // the metric with the latest reading, then any present series.
  const activeKey =
    metric && present.some((m) => m.value === metric)
      ? metric
      : (latestSeriesKey ?? present[0]?.value ?? "weight");
  // The active series' metric identity.
  const isOther = activeKey.startsWith("other:");
  const activeMetric = (isOther ? "other" : activeKey) as MetricType;
  const activeCustom = isOther ? activeKey.slice(6) : null;
  // An index of newest readings names the series but cannot fill its list, so the active one is
  // read by itself, cut to the index's own window. The two reads can land apart, and either may
  // still hold a deleted or corrected reading: the later one decides which reading is newest.
  const recentQuery = useRecentReadings(familyId, member.id, activeMetric, activeCustom, measurements.newestOnly);
  const recentSince = Date.parse(tileFetchWindow().start);
  const recentRows = (measurements.newestOnly && recentQuery.data) || [];
  const indexed = all.filter((m) => seriesKey(m) === activeKey);
  const indexDecides = !measurements.newestOnly || !recentQuery.data || recentQuery.dataUpdatedAt < measurements.dataUpdatedAt;
  const newestIndexed = Math.max(...indexed.map((m) => Date.parse(m.measured_at)));
  const older = recentRows.filter((m) => seriesKey(m) === activeKey && Date.parse(m.measured_at) >= recentSince
    && !(indexDecides && (Date.parse(m.measured_at) > newestIndexed || indexed.some((i) => i.id === m.id))));
  const series = indexDecides ? [...indexed, ...older] : older;
  const recent = [...series].sort(
    (a, b) => new Date(b.measured_at).getTime() - new Date(a.measured_at).getTime(),
  );
  const recentShown = recent.slice(0, 8);
  // The newest reading alone is not the list: no count and no rows until the list is read.
  const recentPending = measurements.newestOnly && !recentQuery.data;

  // Auto-fit: the chart is today-anchored, so a series last logged
  // three weeks ago would open on "Latest X" over "No readings in this range" — the original bug.
  // Open on the narrowest window (floor 14D) holding the newest reading of this card's own 90-day
  // index. Once per (person, series), after the index has answered: a reading logged or deleted
  // while the card is open refetches the index, and must not snap the window back. Scoped
  // on the person too, because PersonPage reuses this card across people.
  const newestMs = recent[0] ? Date.parse(recent[0].measured_at) : null;
  const fittedFor = useRef<string | null>(null);
  const fitScope = `${member.id}|${activeKey}`;
  // After the index has ANSWERED: a failed read is not "no readings", and fitting to it would
  // spend this scope's one fit on a 14D guess the retried read never corrects.
  const fitReady = read.state === "known";
  useEffect(() => {
    if (rangePicked || !fitReady || fittedFor.current === fitScope) return;
    fittedFor.current = fitScope;
    const preset = autoFitPreset(newestMs);
    // Same object when nothing changes: effects keyed on the range must not re-run for nothing.
    setRange((r) => (r.preset === preset ? r : { preset }));
  }, [rangePicked, fitReady, fitScope, newestMs]);

  // Checked values shown in the account's unit (a custom series keeps its own scale).
  const displayUnit = accountDisplayUnit(activeMetric, user);
  const shown = (m: Measurement) =>
    displayUnit === null ? measurementForComputation(m) : measurementForDisplay(m, displayUnit);

  // The chart fetches exactly its visible window for the active metric, grain-routed by the
  // shared helper (raw ≤14d, hourly buckets ≤90d, daily beyond) — so 1Y/All reach past the
  // index window without decrypting a decade of raw rows. Same routing as the Measurements page.
  const zone = effectiveTimeZone();
  const accountDate = today();
  const win = useMemo(() => validMeasurementRange(range) ? measurementFetchBounds(range, zone) : null, [range, zone, accountDate]);
  const [showRawAnyway, setShowRawAnyway] = useState(false);
  useEffect(() => setShowRawAnyway(false), [range, activeKey, member.id, zone]);
  const chart = useMeasurementSeries({
    familyId,
    memberId: member.id,
    metricType: activeMetric,
    customMetric: activeCustom,
    customUnit,
    displayUnit,
    seriesKey: activeKey,
    range,
    window: win,
    showRawAnyway,
    cumulative: isCumulativeMetric(activeMetric, activeCustom),
  });

  const latestOriginal = recent.find(m => m.metric_type !== "other" || chart.selectedUnit === undefined || (m.unit ?? "") === chart.selectedUnit);
  const latestChecked = latestOriginal ? shown(latestOriginal) : null;

  // No plotted-payload trend pill — a sampled half-mean is not a window statistic.
  const activeUnit = displayUnit ?? chart.selectedUnit ?? null;
  const override = findRangeOverride(ranges.data, activeMetric, activeCustom);
  // The chart band is the SERVER-RESOLVED policy of this exact window (label-only request),
  // projected into the shown unit; no local override/default resolution.
  const policy = useMeasurementSummary(
    familyId,
    win ? summaryScope(member.id, activeMetric, activeCustom, chart.selectedUnit, win) : null,
  );
  const resolved = effectiveRange(policy.state.status === "ready" ? policy.state.summary.resolved_range : null, activeMetric, activeUnit);
  const eff = drawableBand(resolved);
  // Any personal edge is shown ("≤ 10"); a one-sided range is a range, not "no range set".
  const bandText = suggestionBandText(eff);
  // The product's suggestion; undefined = no summary delivered (the editor falls back to the built-in band).
  const suggestedRange = policy.state.status === "ready" ? policy.state.summary.suggested_range : undefined;
  const policyFor = useReadingPolicies(familyId, recentPending ? [] : recentShown);

  // Regimen overlay. PRIVACY: is_self, never a family-unit owner check.
  const {
    lanes: overlayLanes,
    shownLanes,
    selected: overlaySel,
    setSelected: setOverlaySel,
  } = useRegimenOverlayControl({
    familyId,
    memberId: member.id,
    range,
    isSelf: !!member.is_self,
    surface: "person-card",
    metricKey: activeKey,
  });
  const chartSeries = chart.points;

  return (
    <Card>
      {/* flex-wrap + min-w-0: title and the two actions have a ~400px min-content together,
          which widened the person page's grid track and made the whole page scroll sideways
          at 390px. Wrapping keeps the card inside the viewport. */}
      <CardHeader className="flex-row flex-wrap items-center justify-between gap-2 space-y-0">
        <CardTitle className="flex min-w-0 items-center gap-2">
          <Activity className="size-4 text-muted-foreground" /> Measurements
        </CardTitle>
        <div className="flex flex-wrap items-center gap-2">
          <Link
            to={`/measurements?member=${member.id}&metric=${encodeURIComponent(activeKey)}`}
            className={cn(buttonVariants({ variant: "ghost", size: "sm" }))}
          >
            Open
          </Link>
          <WriteGate>
            <AddMeasurementDialog
              familyId={familyId}
              member={member}
              defaultMetric={activeKey.startsWith("other:") ? "other" : (activeKey as MetricType)}
              defaultCustom={activeCustom ?? ""}
              knownCustom={knownCustom}
              // The unit this card charts; a custom series without one is unitless, a
              // known metric without data keeps the remembered default.
              initialUnit={activeUnit ?? (isOther ? "" : null)}
              importHref={flag("integration_file_import") ? measurementImportPath(member.id, activeKey) : null}
            />
          </WriteGate>
        </div>
      </CardHeader>
      <CardContent className="space-y-4">
        {read.state === "pending" ? (
          <p className="py-4 text-center text-sm text-muted-foreground">Checking {subject}…</p>
        ) : read.state === "unavailable" ? (
          <PollReadError
            message={sectionReadError(subject)}
            onRetry={() => void measurements.refetch()}
            checking={false}
          />
        ) : read.value.length === 0 ? (
          <p className="py-4 text-center text-sm text-muted-foreground">
            No measurements yet.
            <WriteGate> Use “Log measurement” to start tracking weight, blood pressure, and more.</WriteGate>
          </p>
        ) : (
          <>
            <div className="flex items-center justify-between gap-2">
              <Select
                className="w-auto"
                value={activeKey}
                onChange={(e) => setMetric(e.target.value)}
                aria-label="Metric to chart"
              >
                {present.map((m) => (
                  <option key={m.value} value={m.value}>
                    {m.label}
                  </option>
                ))}
              </Select>
              <div className="flex items-center gap-2">
                {latestOriginal && (
                  <span className="text-sm text-muted-foreground">
                    Latest{" "}
                    <span className="font-medium text-foreground">{latestChecked ? formatReading(latestChecked) : "Unavailable — Unit needs review"}</span>
                  </span>
                )}
              </div>
            </div>

            {activeMetric === "other" && chart.units.length > 0 && <label>Unit scale <select aria-label="Unit scale" value={chart.selectedUnit ?? ""} onChange={e=>setCustomUnit(e.target.value)}>{chart.units.map(u=><option key={u} value={u}>{u || "No unit"}</option>)}</select></label>}
            <BodyComposition measurements={all} member={member}
              growthHref={flag("growth") ? `/growth/${member.id}` : null} />

            {/* Full-width titled chart with its reference band + range editor. */}
            <figure className="w-full">
              <figcaption className="mb-1 flex flex-wrap items-center justify-center gap-x-2 gap-y-1 text-sm">
                <span className="font-medium">{seriesLabel(activeKey)} over time</span>
                <span className="text-xs text-muted-foreground">
                  {bandText
                    ? `range ${bandText}${activeUnit ? ` ${activeUnit}` : ""}`
                    : policy.state.status === "ready" ? "no range set" : null}
                  {bandText && resolved?.label === "Personal target" ? " · your range" : ""}
                </span>
                {!(eff.low != null && eff.high != null) && policy.state.status === "ready" && (
                  <ChooseRangeButton
                    familyId={familyId}
                    member={member}
                    metric={activeMetric}
                    customMetric={activeCustom}
                    unit={activeUnit}
                    override={override}
                    suggested={suggestedRange}
                    className="h-6 px-2 text-xs"
                  />
                )}
                <WriteGate>
                  <FavoriteMetricButton
                    familyId={familyId}
                    memberId={member.id}
                    metricType={activeMetric}
                    customMetric={activeCustom}
                    favorite={override?.favorite ?? false}
                    className="size-6"
                  />
                  <EditRangeDialog
                    familyId={familyId}
                    member={member}
                    metric={activeMetric}
                    customMetric={activeCustom}
                    unit={activeUnit}
                    override={override}
                    suggested={suggestedRange}
                    trigger={
                      <Button variant="ghost" size="sm" className="h-6 px-2 text-xs">
                        Edit range
                      </Button>
                    }
                  />
                </WriteGate>
              </figcaption>
              {!win ? <p role="alert">Choose valid measurement dates.</p> : chart.error ? (
                <LoadError title="Could not load measurement history" onRetry={chart.refetch} />
              ) : chartSeries.length === 0 && chart.retainedCount > 0 ? <p>Measurement calculations unavailable — retained readings need review.</p> : (
                <MeasurementChart
                  data={chartSeries}
                  range={range}
                  measurementWindow={chart.rawWindow ?? undefined}
                  // The window actually fetched, so a few readings sit at their dates in it rather
                  // than a lone dot in a ±12-hour void. A raw chart
                  // only — a few buckets are thousands of readings, not sparse.
                  domain={chart.grain === "raw" ? chart.domain : undefined}
                  showControls={false}
                  // A unitless custom series had no Y-axis title at all (binding axis-label rule).
                  yLabel={`${seriesLabel(activeKey)}${activeUnit ? ` (${activeUnit})` : ""}`}
                  refLow={eff.low}
                  refHigh={eff.high}
                  ref2Low={eff.value2Low}
                  ref2High={eff.value2High}
                  target={eff.target}
                  refLabel="your range"
                  cumulative={isCumulativeMetric(activeMetric, activeCustom)}
                  grain={chart.grain}
                  regimenLanes={shownLanes.length > 0 ? shownLanes : undefined}
                />
              )}
              {chart.note && <p className="mt-1 text-xs text-muted-foreground">{chart.note}</p>}
              {chart.canShowAnyway && <Button variant="outline" size="sm" onClick={() => setShowRawAnyway(true)}>Show anyway</Button>}
              {/* min-w-0 + flex-wrap matter here: this card's min-content width drives the
                  person page's grid track, and a wider header once made the WHOLE page
                  scroll sideways at 390px. Read affordance, so outside WriteGate. */}
              <div className="mt-2 flex min-w-0 flex-wrap items-center justify-end gap-2">
                <RegimenOverlayChips
                  lanes={overlayLanes}
                  selected={overlaySel}
                  onChange={setOverlaySel}
                />
                <TimeRangeChips value={range} onChange={pickRange} />
              </div>
            </figure>

            {/* Detail rows hidden by default — expand to see / delete individual readings. The
                row is the Measurements page's (one concept, one component); the label
                counts the rows shown, and the rest are in the data table, opened on this series. */}
            <Disclosure label={recentPending ? "Recent readings" : `Recent readings (${recentShown.length})`}>
              {recentQuery.isError && measurements.newestOnly && (
                <PollReadError
                  message={sectionReadError("the recent readings")}
                  onRetry={() => void recentQuery.refetch()}
                  checking={recentQuery.isFetching}
                />
              )}
              <div>
                {!recentPending && recentShown.map((m) => (
                  <RecentReadingRow
                    key={m.id}
                    reading={m}
                    policy={policyFor(m)}
                    onDelete={() => del.mutate(m.id)}
                    deleting={del.isPending && del.variables === m.id}
                  />
                ))}
              </div>
              {recent.length > recentShown.length && (
                // The index is a bounded window, so its size is never an exact total.
                <ViewAllReadingsLink memberId={member.id} seriesKey={activeKey} total={null} />
              )}
            </Disclosure>
          </>
        )}
      </CardContent>
    </Card>
  );
}
