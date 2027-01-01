import { useNewestInView } from "@/lib/newestInView";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useQuery } from "@tanstack/react-query";
import { UtensilsCrossed } from "lucide-react";
import { useMemo, useState } from "react";
import { MeasurementChart } from "@/components/MeasurementChart";
import { PageHeader } from "@/components/PageHeader";
import { TimeRangeChips } from "@/components/TimeRangeChips";
import { BlurredPreview, LoadingScreen, PageSkeleton } from "@/components/ui/feedback";
import { Select } from "@/components/ui/input";
import { SectionCard, SectionLabel, Segmented } from "@/components/ui/section";
import { api } from "@/lib/api";
import { historyWindow } from "@/lib/historyPage";
import { HistoryContinuation, HistoryTotalsUnavailable } from "@/components/HistoryContinuation";
import { effectiveTargets } from "@/lib/dri";
import { useMemberRoute } from "@/lib/memberRoute";
import {
  consistency,
  dailyTotals,
  formatMass,
  formatWater,
  waterUnit,
  waterToDisplay,
  hydrationDailyMl,
  hydrationMl,
  isHydration,
  NUTRIENT_LABELS,
  NUTRIENT_UNITS,
  nutritionChartData,
  TRACKED_NUTRIENT_KEYS,
  TREND_MACROS,
} from "@/lib/nutrition";
import { measurementFetchBounds, measurementContains, validMeasurementRange, type TimeRangeSel } from "@/lib/timeRange";
import type { NutritionUnits, Nutrients } from "@/lib/types";
import { cn, effectiveTimeZone, formatDate, isoDateInZone, today as todayIso } from "@/lib/utils";
import { nutritionTrendWindow } from "./nutritionTrendWindow";
import { useAuth } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";

/**
 * /nutrition/trends — every multi-day nutrition analysis: a metric-switchable trend chart,
 * window averages, a two-figure consistency read, and hydration history over the selected
 * window. NutritionPage itself stays strictly single-day (see `lib/nutrition.ts`
 * `dailyTotals`/`nutritionChartData`/`consistency`, which this page consumes).
 */
export function NutritionTrendsPage() {
  const formatContext = useFormatPreferences();
  const { activeUnit } = useUnit();
  const { user } = useAuth();
  const familyId = activeUnit?.id;
  const [range, setRange] = useState<TimeRangeSel>({ preset: "7d" });
  const [metric, setMetric] = useState<keyof Nutrients>("calories");

  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId!),
    enabled: !!familyId,
  });
  const usage = useQuery({
    queryKey: ["usage", familyId],
    queryFn: () => api.unitUsage(familyId!),
    enabled: !!familyId,
  });
  const units: NutritionUnits = usage.data?.nutrition_units ?? "metric";
  const selfId = members.data?.find((m) => m.user_id === user?.id)?.id ?? members.data?.[0]?.id ?? "";
  const { activeMember } = useMemberRoute({ basePath: "/nutrition/trends", selfId });

  const { start: windowStart, end: day } = nutritionTrendWindow(range, todayIso());

  const entriesKey = ["nutrition", familyId, activeMember, windowStart, day];
  const readEntries = (page: Parameters<typeof api.listFoodEntries>[4]) => api.listFoodEntries(familyId!, activeMember, windowStart, day, page);
  const entries = useQuery({
    queryKey: entriesKey,
    queryFn: ({ signal }) => historyWindow(readEntries, signal),
    enabled: !!familyId && !!activeMember,
  });
  const goal = useQuery({
    queryKey: ["nutrition-goal", familyId, activeMember],
    queryFn: () => api.getNutritionGoal(familyId!, activeMember),
    enabled: !!familyId && !!activeMember,
  });
  // NO max_points: the page-wide query LTTB-downsamples, which would undercount a dense series.
  const zone = effectiveTimeZone();
  const waterWindow = useMemo(() => validMeasurementRange(range) ? measurementFetchBounds({preset: "custom", start: windowStart, end: day}, zone) : null, [range, windowStart, day, zone]);
  const readings = useQuery({
    queryKey: ["measurements", familyId, activeMember, "water", waterWindow?.start ?? "", waterWindow?.end ?? "", zone],
    queryFn: () =>
      api.listMeasurements(familyId!, {
        member_id: activeMember,
        metric_type: "other",
        start: waterWindow?.start,
        end: waterWindow?.end,
        tz: waterWindow?.tz,
      }),
    enabled: !!familyId && !!activeMember && !!waterWindow,
  });

  const targets = effectiveTargets(goal.data, user?.country);
  const days = useMemo(
    () => dailyTotals(entries.data?.items ?? [], windowStart, day),
    [entries.data, windowStart, day],
  );
  const chartData = useMemo(
    () => nutritionChartData(days, metric, activeMember),
    [days, metric, activeMember, formatContext],
  );
  const hasChartData = days.some((d) => d.logged);
  // Which control currently owns `metric` — drives which one shows a selection (see the
  // metric-switcher row below: a micro picked via the Select must not leave a macro looking
  // selected on the Segmented, and vice versa).
  const isTrackedMetric = TRACKED_NUTRIENT_KEYS.includes(metric);
  const cons = useMemo(() => consistency(days, targets, "calories"), [days, targets]);

  const loggedDays = useMemo(() => days.filter((d) => d.logged), [days]);
  const windowAvg = (key: keyof Nutrients): number | null =>
    loggedDays.length
      ? Math.round(loggedDays.reduce((s, d) => s + (d.nutrients[key] ?? 0), 0) / loggedDays.length)
      : null;
  const avgCalories = windowAvg("calories");
  const avgProtein = windowAvg("protein_g");
  const avgCarbs = windowAvg("carbs_g");
  const avgFat = windowAvg("fat_g");

  const hydration = useMemo(() => (readings.data ?? []).filter(isHydration).filter(m => !!waterWindow && measurementContains(Date.parse(m.measured_at), waterWindow)), [readings.data, waterWindow]);
  const dailyMl = useMemo(
    () =>
      days.map((d) => {
        const rows = hydration.filter((m) => isoDateInZone(Date.parse(m.measured_at), waterWindow?.tz ?? effectiveTimeZone()) === d.day);
        return { date: d.day, ml: rows.length > 0 ? hydrationDailyMl(rows) : 0 };
      }),
    [days, hydration, waterWindow?.tz],
  );
  const excludedWater = hydration.filter((m) => hydrationMl(m) == null).length;
  const pendingWater = hydration.filter(
    (m) => m.canonical_status == null || m.canonical_status === "pending",
  ).length;
  const targetMl = goal.data?.water_target_ml ?? 2000;

  const isLoading = entries.isLoading || goal.isLoading;

  if (!activeUnit) return <LoadingScreen />;

  return (
    <div className="">
      <PageHeader eyebrow="Nutrition" title="Trends" />

      <div className="mb-5 flex flex-wrap items-center justify-between gap-2">
        <SectionLabel>Window</SectionLabel>
        <TimeRangeChips value={range} onChange={setRange} />
      </div>

      {isLoading ? (
        <PageSkeleton kind="cards" rows={4} />
      ) : entries.data && !entries.data.complete ? (
        <div>
          <HistoryTotalsUnavailable />
          <HistoryContinuation queryKey={entriesKey} history={entries.data} read={readEntries} />
        </div>
      ) : (
        <div className="space-y-5">
          {/* Metric-switchable trend chart — MeasurementChart carries the mandatory axis
              titles + text alternative that the old hand-rolled bar chart lacked. */}
          <SectionCard>
            <div className="mb-3 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
              <SectionLabel>{NUTRIENT_LABELS[metric]} per day</SectionLabel>
              {/* Fast at-a-glance switching for the 4 macros (Segmented); the 15 secondary
                  macros/micronutrients sit behind a labelled Select instead of joining the
                  same control — Segmented has no roving-tabindex/arrow-key handling (plain
                  tab buttons), so 19 flattened options would be 19 Tab stops to get past. */}
              <div className="flex flex-wrap items-center gap-2">
                <div className="max-w-full overflow-x-auto">
                  <Segmented
                    size="sm"
                    options={TREND_MACROS.map((m) => ({ value: m.key, label: m.label }))}
                    value={metric}
                    onChange={setMetric}
                  />
                </div>
                <Select
                  aria-label="Other nutrient"
                  className="w-auto"
                  value={isTrackedMetric ? metric : ""}
                  onChange={(e) => setMetric(e.target.value as keyof Nutrients)}
                >
                  <option value="" disabled>
                    More nutrients…
                  </option>
                  {TRACKED_NUTRIENT_KEYS.map((k) => (
                    <option key={k} value={k}>
                      {NUTRIENT_LABELS[k]}
                    </option>
                  ))}
                </Select>
              </div>
            </div>
            {hasChartData ? (
              <MeasurementChart
        spokenTrend
                data={chartData}
                showControls={false}
                cumulative
                // Line + soft area, not bars (a dashed target line reads
                // against a line): Android's twin passes `cumulativeBars = false` the same way.
                cumulativeBars={false}
                // One point per LOGGED calendar day (`nutritionChartData` omits unlogged
                // ones): the chart's default adaptive gap rule scales its break threshold to
                // whatever gaps are actually present, so a single missing day among
                // mostly-adjacent ones bridges instead of breaking — a day-cadence series needs
                // a fixed threshold. 1.5 days: adjacent logged days (24h apart) never break;
                // even one missing day (48h between its neighbours) always does. Twin: Android
                // `NutritionTrendsScreen`'s `breakGapMs`.
                breakGapMs={1.5 * 24 * 60 * 60 * 1000}
                yLabel={`${NUTRIENT_LABELS[metric]} (${NUTRIENT_UNITS[metric]})`}
                xLabel="Date"
                target={targets[metric] ?? null}
              />
            ) : (
              <BlurredPreview
                icon={<UtensilsCrossed />}
                title="Nothing logged yet"
                description="Log food to see your trend over this window — it fills in like the preview behind this."
                sample="chart"
              />
            )}
          </SectionCard>

          {/* Window averages — mean over LOGGED days only (a day with nothing logged is a
              gap in the diary, not a zero-calorie day, and averaging over it would invent
              under-eating). */}
          <div className="grid gap-3.5 [grid-template-columns:repeat(auto-fit,minmax(150px,1fr))]">
            <Stat label="Avg calories" value={avgCalories != null ? `${avgCalories.toLocaleString()} kcal` : "—"} />
            <Stat label="Avg protein" value={avgProtein != null ? formatMass(avgProtein, units) : "—"} />
            <Stat label="Avg carbs" value={avgCarbs != null ? formatMass(avgCarbs, units) : "—"} />
            <Stat label="Avg fat" value={avgFat != null ? formatMass(avgFat, units) : "—"} />
          </div>

          {/* Consistency — TWO figures, never collapsed into one ratio: a day you forgot to
              log is not a day you blew your target, and hiding it would let one logged day
              read as a perfect streak. */}
          <SectionCard label="Consistency">
            <p className="text-sm font-medium">
              {`Logged ${cons.loggedDays} of ${cons.totalDays} days · ${cons.withinTarget} within calorie target`}
            </p>
          </SectionCard>

          {/* Hydration history over the selected window. */}
          {hydration.length > 0 && (
            <SectionCard label="Water">
              {hydration.some((m) => hydrationMl(m) != null)
                ? <WaterHistoryBars dailyMl={dailyMl} targetMl={targetMl} units={units} custom={range.preset === "custom"} />
                : <p>Water total unavailable for ml.</p>}
              {excludedWater > 0 && <p className="mt-2 text-xs text-muted-foreground">{excludedWater} excluded from calculations for ml — other units or readings need review.</p>}
              {pendingWater > 0 && <p className="text-xs text-muted-foreground">{pendingWater} pending reading{pendingWater === 1 ? "" : "s"} — awaiting refresh.</p>}
            </SectionCard>
          )}
        </div>
      )}
    </div>
  );
}

/** A stat tile — serif number over a small label, in a paper card. Mirrors the per-page
 *  `Stat` helper in SleepPage/ExercisePage. */
function Stat({ label, value }: { label: string; value: string }) {
  return (
    <SectionCard>
      <p className="font-serif text-[24px] font-semibold leading-none tabular-nums">{value}</p>
      <p className="mt-1.5 text-[11.5px] font-medium text-muted-foreground">{label}</p>
    </SectionCard>
  );
}

/**
 * Water logged per day across the selected window, as a dashed-target bar strip with a text
 * alternative — generalises `WaterWeekBars` (NutritionPage's fixed 7-day version) to any
 * window length. Beyond a month of days the bars switch to a fixed width inside a scrollable
 * strip so a 90D/1Y/All window doesn't shrink every bar to invisibility.
 */
function WaterHistoryBars({
  dailyMl,
  targetMl,
  units,
  custom,
}: {
  dailyMl: { date: string; ml: number | null }[];
  targetMl: number;
  units: NutritionUnits;
  custom: boolean;
}) {
  useFormatPreferences();
  const max = Math.max(targetMl, ...dailyMl.map((d) => d.ml ?? 0), 1);
  const logged = dailyMl.filter((d): d is { date: string; ml: number } => d.ml != null && d.ml > 0);
  const avg = logged.length ? logged.reduce((s, d) => s + d.ml, 0) / logged.length : 0;
  const targetPct = targetMl > 0 ? Math.min(100, (targetMl / max) * 100) : null;
  const todayKey = dailyMl[dailyMl.length - 1]?.date;
  const n = dailyMl.length;
  const compact = n > 31;
  const scroller = useNewestInView<HTMLDivElement>(`${dailyMl[0].date}/${todayKey}`);
  const shortDate = (d: string) => formatDate(d, { month: "short", day: "numeric" });
  const period = custom ? `${formatDate(dailyMl[0].date)} – ${formatDate(dailyMl[n - 1].date)}` : `Last ${n} day${n === 1 ? "" : "s"}`;

  return (
    <div>
      <div className={`mb-2 flex ${custom ? "flex-col gap-1" : "items-baseline justify-between"}`}>
        <p className="text-[11px] font-medium text-muted-foreground">
          {period}
        </p>
        {avg > 0 && <p className="text-[11px] text-muted-foreground">avg {formatWater(avg, units)}</p>}
      </div>
      <p className="mb-1 text-[11px] text-muted-foreground">Water volume ({waterUnit(units)}) · 0–{waterToDisplay(max, units).toLocaleString()}</p>
      <div ref={scroller} className={compact ? "overflow-x-auto" : undefined}>
        <div
          className={cn("relative flex h-24 items-end gap-1", compact ? "min-w-fit" : "w-full")}
          role="img"
          aria-label={`Water logged · ${period}${targetMl > 0 ? `, target ${formatWater(targetMl, units)}` : ""}`}
        >
          {targetPct != null && (
            <div
              className="pointer-events-none absolute inset-x-0 z-10 border-t border-dashed border-sky-500/40"
              style={{ bottom: `${targetPct}%` }}
              aria-hidden
            />
          )}
          {dailyMl.map((d) => {
            const hit = targetMl > 0 && d.ml != null && d.ml >= targetMl;
            return (
              <div
                key={d.date}
                className={cn(
                  "flex h-full flex-col items-end justify-end overflow-hidden rounded-md bg-sky-500/10",
                  compact ? "w-3 flex-none" : "min-w-0 flex-1",
                )}
                title={`${formatDate(d.date)} · ${d.ml == null ? "Water total unavailable for ml." : formatWater(d.ml, units)}`}
              >
                <div
                  className={cn(
                    "w-full rounded-md transition-all",
                    hit ? "bg-sky-500" : "bg-sky-400/60",
                  )}
                  style={{ height: `${d.ml != null && d.ml > 0 ? Math.max(6, (d.ml / max) * 100) : 0}%` }}
                />
              </div>
            );
          })}
        </div>
      </div>
      <div className="mt-1 flex justify-between text-[11px] text-muted-foreground">
        <span>{shortDate(dailyMl[0].date)}</span>
        <span>{compact ? "Date · scroll sideways for earlier days" : "Date"}</span>
        <span>{shortDate(todayKey)}</span>
      </div>
      {targetMl > 0 && <div className="mt-1.5 flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-muted-foreground">
        <span className="flex items-center gap-1.5"><span aria-hidden="true" className="size-3 rounded-[3px] bg-sky-500" /> Target reached</span>
        <span className="flex items-center gap-1.5"><span aria-hidden="true" className="size-3 rounded-[3px] bg-sky-400/60" /> Below target</span>
        <span className="flex items-center gap-1.5"><span aria-hidden="true" className="w-4 border-t border-dashed border-sky-500" /> Target {formatWater(targetMl, units)}</span>
      </div>}
    </div>
  );
}
