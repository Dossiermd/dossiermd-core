import { ChevronDown } from "lucide-react";
import { useMemo } from "react";
import { MeasurementChart, type DayBars } from "@/components/MeasurementChart";
import { SearchableSelect } from "@/components/ui/searchable-select";
import { SectionCard } from "@/components/ui/section";
import { useFormatPreferences } from "@/lib/formatPreferences";
import {
  consistency,
  type DayTotal,
  dayWithinTarget,
  emptyNutrients,
  nutrientAmount,
  nutrientDisplayUnit,
  nutrientToDisplay,
  nutritionChartData,
  NUTRIENT_LABELS,
  TRACKED_NUTRIENT_KEYS,
  TREND_MACROS,
  trendTargetLabel,
  UNLISTED_NUTRIENT,
} from "@/lib/nutrition";
import type { Measurement, NutritionUnits, Nutrients } from "@/lib/types";
import { cn } from "@/lib/utils";

type Key = keyof Nutrients;
const OTHER_OPTIONS = TRACKED_NUTRIENT_KEYS.map((key) => ({ value: key, label: NUTRIENT_LABELS[key] }));

/** The nutrient whose chart is open, if any, and the one picked from "Other nutrients", which then
 * has a row of its own. The page holds it, so it survives the reload a new period causes. */
export interface ShownNutrients { open: Key | null; picked: Key | null }
export const FIRST_SHOWN: ShownNutrients = { open: "calories", picked: null };

/** One day's amount against its target, in whatever unit both are in. No target: nothing to miss. */
function onTarget(key: Key, value: number, target: number | null): boolean {
  return target == null || dayWithinTarget({ ...emptyNutrients(), [key]: value }, { [key]: target }, key);
}

/**
 * One row per nutrient over a period that has food logged: its target, a small bar per day, its
 * average, and its chart when opened; then how many days were logged and met the calorie target.
 * Shared by the Nutrition trends page and the offline viewer, so it stays free of requests.
 * Twin: Android `ui/NutritionTrendsScreen.kt`, iOS `Screens/NutritionTrendsScreen.swift`.
 */
export function NutrientTrends({ days, targets, units, memberId, calorieNote, shown, onShown }: {
  days: DayTotal[];
  targets: Partial<Record<Key, number>>;
  units: NutritionUnits;
  memberId: string;
  /** A line under the calorie chart, e.g. how much of the calories is estimated. */
  calorieNote?: string;
  shown: ShownNutrients;
  onShown: (next: ShownNutrients) => void;
}) {
  const { open, picked } = shown;
  const logged = useMemo(() => days.filter((d) => d.logged), [days]);
  const cons = useMemo(() => consistency(days, targets, "calories"), [days, targets]);
  // Mean over LOGGED days only: a day with nothing logged is a gap in the diary, not a
  // zero-calorie day, and averaging over it would invent under-eating.
  const average = (key: Key) => logged.reduce((sum, d) => sum + (d.nutrients[key] ?? 0), 0) / logged.length;
  // No logged food names it: an average of zero would claim none was eaten.
  const unlisted = (key: Key) => TRACKED_NUTRIENT_KEYS.includes(key) && !logged.some((d) => (d.nutrients[key] ?? 0) > 0);
  const keys = [...TREND_MACROS.map((m) => m.key), ...(picked ? [picked] : [])];

  return (
    <div className="space-y-5">
      <SectionCard>
        <div className="divide-y divide-border">
          {keys.map((key) => {
            const target = targets[key] && targets[key] > 0 ? targets[key] : null;
            const isOpen = open === key;
            return (
              <div key={key} className="py-3 first:pt-0">
                <button
                  type="button"
                  aria-expanded={isOpen}
                  onClick={() => onShown({ open: isOpen ? null : key, picked })}
                  className="flex min-h-11 w-full items-center gap-4 rounded-md text-left"
                >
                  <span className="min-w-0 flex-1">
                    <span className="block text-sm font-medium">{NUTRIENT_LABELS[key]}</span>
                    {target != null && <span className="block text-xs text-muted-foreground">{trendTargetLabel(key, target, units)}</span>}
                  </span>
                  {!isOpen && !unlisted(key) && <MiniDayBars days={days} nutrient={key} target={target} />}
                  {unlisted(key) ? (
                    <span className="text-sm text-muted-foreground">Not listed</span>
                  ) : (
                    <span className="min-w-20 text-right">
                      <span className="block text-base font-semibold tabular-nums">{nutrientAmount(key, average(key), units)}</span>
                      <span className="block text-xs text-muted-foreground">average</span>
                    </span>
                  )}
                  <ChevronDown aria-hidden="true" className={cn("size-4 shrink-0 text-muted-foreground", isOpen && "rotate-180")} />
                </button>
                {isOpen && (
                  <div className="mt-3">
                    {unlisted(key) ? (
                      <p className="text-sm text-muted-foreground">{UNLISTED_NUTRIENT}</p>
                    ) : (
                      <NutrientChart nutrient={key} days={days} target={target} units={units} memberId={memberId} />
                    )}
                    {key === "calories" && calorieNote && <p className="mt-2 text-xs text-muted-foreground">{calorieNote}</p>}
                  </div>
                )}
              </div>
            );
          })}
          <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 pt-3">
            <span className="text-sm font-medium">Other nutrients</span>
            <SearchableSelect
              aria-label="Other nutrients"
              className="w-full sm:w-72"
              placeholder="Fiber, iron…"
              value={picked ?? ""}
              options={OTHER_OPTIONS.map((o) => ({
                ...o,
                hint: unlisted(o.value) ? "Not listed" : `${nutrientAmount(o.value, average(o.value), units)} average`,
              }))}
              onChange={(value) => onShown({ open: value as Key, picked: value as Key })}
            />
          </div>
        </div>
      </SectionCard>

      {/* TWO figures, never collapsed into one ratio: a day you forgot to log is not a day you
          blew your target, and hiding it would let one logged day read as a perfect streak. */}
      <SectionCard>
        <div className="grid grid-cols-2 gap-4">
          <CountStat count={cons.loggedDays} of={cons.totalDays} label="days logged" />
          <CountStat count={cons.withinTarget} of={cons.loggedDays} label="within calorie target" />
        </div>
      </SectionCard>
    </div>
  );
}

function NutrientChart({ nutrient, days, target, units, memberId }: {
  nutrient: Key;
  days: DayTotal[];
  target: number | null;
  units: NutritionUnits;
  memberId: string;
}) {
  const formatContext = useFormatPreferences();
  const data = useMemo(() => nutritionChartData(days, nutrient, memberId, units), [days, nutrient, memberId, units, formatContext]);
  const shownTarget = target == null ? null : nutrientToDisplay(nutrient, target, units);
  return (
    <DayBarsChart
      data={data}
      tone="primary"
      onTarget={(value) => onTarget(nutrient, value, shownTarget)}
      start={days[0].day}
      end={days[days.length - 1].day}
      target={shownTarget}
      targetText={target == null ? null : trendTargetLabel(nutrient, target, units)}
      label={NUTRIENT_LABELS[nutrient]}
      unit={nutrientDisplayUnit(nutrient, units)}
      met="Within target"
      missed="Outside"
    />
  );
}

/** The page's one chart: a bar per day against a dashed target, with its key. */
export function DayBarsChart({ data, tone, onTarget: judge, start, end, target, targetText, label, unit, met, missed }: {
  data: Measurement[];
  tone: DayBars["tone"];
  onTarget: DayBars["onTarget"];
  start: string;
  end: string;
  target: number | null;
  targetText: string | null;
  label: string;
  unit: string;
  met: string;
  missed: string;
}) {
  const range = useMemo(() => ({ preset: "custom", start, end }), [start, end]);
  return (
    <div>
      <MeasurementChart
        spokenTrend
        data={data}
        showControls={false}
        range={range}
        cumulative
        dayBars={{ tone, onTarget: judge }}
        seriesLabel={label}
        yLabel={`${label} (${unit})`}
        xLabel="Date"
        target={target}
      />
      {targetText && (
        <div className="mt-1.5 flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
          <span className="flex items-center gap-1.5">
            <span aria-hidden="true" className={cn("size-3 rounded-[3px]", tone === "steel" ? "bg-steel" : "bg-primary")} /> {met}
          </span>
          <span className="flex items-center gap-1.5">
            <span aria-hidden="true" className={cn("size-3 rounded-[3px]", tone === "steel" ? "bg-steel/45" : "bg-primary/45")} /> {missed}
          </span>
          <span className="flex items-center gap-1.5">
            <span aria-hidden="true" className="w-4 border-t-2 border-dashed border-ochre" /> {targetText}
          </span>
        </div>
      )}
    </div>
  );
}

/** A row's own small bars. Decorative: the average beside them and the chart behind the row say it. */
function MiniDayBars({ days, nutrient, target }: { days: DayTotal[]; nutrient: Key; target: number | null }) {
  const max = days.reduce((top, d) => Math.max(top, d.nutrients[nutrient] ?? 0), 0);
  if (max <= 0) return null;
  const slot = 100 / days.length;
  const width = Math.min(slot * 0.7, 9);
  return (
    <svg aria-hidden="true" viewBox="0 0 100 32" className="h-8 w-20 shrink-0 sm:w-28">
      {days.map((d, i) => {
        if (!d.logged) return null;
        const value = d.nutrients[nutrient] ?? 0;
        const height = (value / max) * 32;
        return (
          <rect key={d.day} x={slot * i + (slot - width) / 2} y={32 - height} width={width} height={height} rx={width / 4}
            className={onTarget(nutrient, value, target) ? "fill-primary" : "fill-primary/45"} />
        );
      })}
    </svg>
  );
}

function CountStat({ count, of, label }: { count: number; of: number; label: string }) {
  return (
    <p>
      <span className="block text-xl font-semibold tabular-nums">{count} of {of}</span>{" "}
      <span className="block text-xs text-muted-foreground">{label}</span>
    </p>
  );
}
