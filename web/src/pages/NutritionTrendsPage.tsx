import { useFormatPreferences } from "@/lib/formatPreferences";
import { useQuery } from "@tanstack/react-query";
import { UtensilsCrossed } from "lucide-react";
import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { DayBarsChart, FIRST_SHOWN, NutrientTrends } from "@/components/NutrientTrends";
import { TargetsReadError } from "@/components/NutritionGoalDialog";
import { PageHeader } from "@/components/PageHeader";
import { TimeRangeChips } from "@/components/TimeRangeChips";
import { buttonVariants } from "@/components/ui/button";
import { EmptyState, LoadError, LoadingScreen, PageSkeleton } from "@/components/ui/feedback";
import { SectionCard } from "@/components/ui/section";
import { api } from "@/lib/api";
import { historyWindow } from "@/lib/historyPage";
import { HistoryContinuation, HistoryTotalsUnavailable } from "@/components/HistoryContinuation";
import { effectiveTargets } from "@/lib/dri";
import { useMemberRoute } from "@/lib/memberRoute";
import {
  dailyTotals,
  estimatedShare,
  estimatedShareLine,
  formatWaterSummary,
  waterUnit,
  hydrationDailyMl,
  hydrationMl,
  isHydration,
  ML_PER_FLOZ,
  NO_FOOD_TRENDS,
  noFoodTitle,
  trendPeriodLabel,
} from "@/lib/nutrition";
import { useUnitRole } from "@/lib/roles";
import { measurementFetchBounds, measurementContains, validMeasurementRange, type TimeRangeSel } from "@/lib/timeRange";
import type { NutritionUnits } from "@/lib/types";
import { civilNoonIso, effectiveTimeZone, isoDateInZone, today as todayIso } from "@/lib/utils";
import { nutritionTrendWindow } from "./nutritionTrendWindow";
import { useAuth } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";

/**
 * /nutrition/trends — every multi-day nutrition analysis over one period: a row per nutrient
 * that opens its chart, a two-figure consistency read, and water per day. NutritionPage itself stays strictly single-day (see `lib/nutrition.ts`
 * `dailyTotals`/`nutritionChartData`/`consistency`, which `NutrientTrends` consumes).
 */
export function NutritionTrendsPage() {
  useFormatPreferences();
  const { canEdit } = useUnitRole();
  const { activeUnit } = useUnit();
  const { user } = useAuth();
  const familyId = activeUnit?.id;
  const [range, setRange] = useState<TimeRangeSel>({ preset: "7d" });
  const [shown, setShown] = useState(FIRST_SHOWN);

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
  const hasFood = days.some((d) => d.logged);
  const calorieNote = useMemo(() => estimatedShareLine(estimatedShare(entries.data?.items ?? [])), [entries.data]);

  const hydration = useMemo(() => (readings.data ?? []).filter(isHydration).filter(m => !!waterWindow && measurementContains(Date.parse(m.measured_at), waterWindow)), [readings.data, waterWindow]);
  const dailyMl = useMemo(
    () =>
      days.map((d) => {
        const rows = hydration.filter((m) => isoDateInZone(Date.parse(m.measured_at), waterWindow?.tz ?? effectiveTimeZone()) === d.day);
        return { date: d.day, ml: rows.length > 0 ? hydrationDailyMl(rows) : 0 };
      }),
    [days, hydration, waterWindow?.tz],
  );
  const loggedMl = dailyMl.flatMap((d) => d.ml != null && d.ml > 0 ? [d.ml] : []);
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
        <p className="text-sm text-muted-foreground">{trendPeriodLabel(windowStart, day, days.length, range.preset === "custom")}</p>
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
          {hasFood ? (
            <>
              <TargetsReadError query={goal} />
              <NutrientTrends days={days} targets={targets} units={units} memberId={activeMember} calorieNote={calorieNote} shown={shown} onShown={setShown} />
            </>
          ) : entries.isError ? (
            // A failed read is not an empty diary.
            <LoadError
              title="Couldn’t load your nutrition history"
              description="Nothing you logged is lost — it just couldn’t be read right now."
              onRetry={() => void entries.refetch()}
              retrying={entries.isFetching}
            />
          ) : (
            <EmptyState
              icon={<UtensilsCrossed />}
              title={noFoodTitle(days.length, range.preset === "custom")}
              description={NO_FOOD_TRENDS}
              action={canEdit && <Link className={buttonVariants()} to={`/nutrition?member=${activeMember}`}>Log food</Link>}
            />
          )}

          {/* Water over the same period. */}
          {readings.isError && !readings.data && (
            <LoadError variant="inline" title="Couldn’t load your water." onRetry={() => void readings.refetch()} retrying={readings.isFetching} />
          )}
          {hydration.length > 0 && (
            <SectionCard
              label="Water per day"
              action={loggedMl.length > 0 && (
                <span className="text-xs text-muted-foreground">
                  {formatWaterSummary(loggedMl.reduce((sum, ml) => sum + ml, 0) / loggedMl.length, units)} on average
                </span>
              )}
            >
              {loggedMl.length > 0
                ? <WaterDayBars dailyMl={dailyMl} targetMl={targetMl} units={units} memberId={activeMember} />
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

/** Water logged per day. A day with none, or none in the ml scale, is a gap. Twin: Android `WaterDayBars`, iOS. */
function WaterDayBars({ dailyMl, targetMl, units, memberId }: {
  dailyMl: { date: string; ml: number | null }[];
  targetMl: number;
  units: NutritionUnits;
  memberId: string;
}) {
  const shown = (ml: number) => units === "imperial" ? ml / ML_PER_FLOZ : ml;
  const target = targetMl > 0 ? shown(targetMl) : null;
  const unit = waterUnit(units);
  return (
    <DayBarsChart
      data={dailyMl.flatMap(({ date, ml }) => ml != null && ml > 0 ? [{
        id: `water_${date}`, member_id: memberId, metric_type: "other" as const, custom_metric: "hydration",
        unit, measured_at: civilNoonIso(date), value: shown(ml), value2: null, notes: null,
        source: "manual" as const, source_id: null, source_label: null,
      }] : [])}
      tone="steel"
      onTarget={(value) => target == null || value >= target}
      start={dailyMl[0].date}
      end={dailyMl[dailyMl.length - 1].date}
      target={target}
      targetText={target == null ? null : `Target ${formatWaterSummary(targetMl, units)}`}
      label="Water"
      unit={unit}
      met="Target reached"
      missed="Below target"
    />
  );
}
