import { useQuery } from "@tanstack/react-query";
import { UtensilsCrossed } from "lucide-react";
import { useMemo } from "react";
import { Link } from "react-router-dom";
import { MacroBar } from "@/components/MacroBar";
import { PollReadError } from "@/components/PollReadError";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { api } from "@/lib/api";
import { historyWindow } from "@/lib/historyPage";
import { HistoryTotalsUnavailable } from "@/components/HistoryContinuation";
import { estimatedShare, estimatedShareLine, sumNutrients } from "@/lib/nutrition";
import { readState, sectionReadError } from "@/lib/readState";
import type { Member } from "@/lib/types";
import { cn, formatDate, today as todayIso } from "@/lib/utils";
import { useFormatPreferences } from "@/lib/formatPreferences";

const SPARK_DAYS = 7; // 7-day calorie sparkline window

function addDays(iso: string, n: number): string {
  const d = new Date(`${iso}T00:00:00`);
  d.setDate(d.getDate() + n);
  const pad = (x: number) => String(x).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

/** Compact per-person nutrition summary mirroring the other profile cards: today's
 *  calories vs goal + macros + a 7-day calorie sparkline. Links to the Nutrition
 *  page (preselecting this member). Reuses lib/nutrition helpers + the shared MacroBar. */
export function NutritionCard({ familyId, member }: { familyId: string; member: Member }) {
  useFormatPreferences();
  const today = todayIso();
  const windowStart = addDays(today, -(SPARK_DAYS - 1));

  const entries = useQuery({
    queryKey: ["nutrition", familyId, member.id, windowStart, today],
    queryFn: ({ signal }) => historyWindow((page) => api.listFoodEntries(familyId, member.id, windowStart, today, page), signal),
    enabled: !!familyId && !!member.id,
  });
  const goal = useQuery({
    queryKey: ["nutrition-goal", familyId, member.id],
    queryFn: () => api.getNutritionGoal(familyId, member.id),
    enabled: !!familyId && !!member.id,
  });
  const usage = useQuery({
    queryKey: ["usage", familyId],
    queryFn: () => api.unitUsage(familyId),
    enabled: !!familyId,
  });
  const units = usage.data?.nutrition_units ?? "metric";

  const dayEntries = useMemo(
    () => (entries.data?.items ?? []).filter((e) => e.logged_on === today),
    [entries.data, today],
  );
  const dayTotal = useMemo(() => sumNutrients(dayEntries.map((e) => e.nutrients)), [dayEntries]);

  // Calories summed per day across the 7-day window. Days with no diary entries are
  // zero-filled (value 0) — never carried/defaulted — so an unlogged day reads as 0.
  const trend = useMemo(() => {
    const byDay = new Map<string, number>();
    for (const e of entries.data?.items ?? [])
      byDay.set(e.logged_on, (byDay.get(e.logged_on) ?? 0) + (e.nutrients.calories ?? 0));
    return Array.from({ length: SPARK_DAYS }, (_, i) => {
      const d = addDays(today, -(SPARK_DAYS - 1 - i));
      return { date: d, value: Math.round(byDay.get(d) ?? 0) };
    });
  }, [entries.data, today]);

  const g = goal.data;
  const calTarget = g?.calorie_target ?? 2000;
  const consumed = Math.round(dayTotal.calories);
  const remaining = calTarget - consumed;
  const max = Math.max(calTarget, ...trend.map((t) => t.value), 1);
  // "No food logged." only from a read that landed; today's kcal and the zero-filled
  // sparkline render only in the known branch, so a failed read never reads as "0 kcal".
  const read = readState(entries);
  const subject = "this person's food log";

  const nutritionHref = `/nutrition?member=${member.id}`;

  return (
    <Card>
      <CardHeader className="flex-row flex-wrap items-center justify-between gap-2 space-y-0">
        <CardTitle className="flex items-center gap-2">
          <UtensilsCrossed className="size-4 text-muted-foreground" /> Nutrition
        </CardTitle>
        <Link to={nutritionHref} className="text-sm text-primary hover:underline">
          Open
        </Link>
      </CardHeader>
      <CardContent className="space-y-4">
        {read.state === "pending" ? (
          <p className="py-4 text-center text-sm text-muted-foreground">Checking {subject}…</p>
        ) : read.state === "unavailable" ? (
          <PollReadError
            message={sectionReadError(subject)}
            onRetry={() => void entries.refetch()}
            checking={false}
          />
        ) : !read.value.complete ? (
          <HistoryTotalsUnavailable className="py-4 text-center text-sm text-muted-foreground" />
        ) : read.value.items.length === 0 ? (
          <p className="py-4 text-center text-sm text-muted-foreground">
            No food logged. Open the diary to start tracking.
          </p>
        ) : (
          <>
            <div className="flex items-baseline justify-between text-sm">
              <span className="text-muted-foreground">Today</span>
              <span className="font-semibold tabular-nums">
                {consumed} / {calTarget} kcal
                <span className={cn("ml-2 text-xs font-normal", remaining < 0 ? "text-destructive" : "text-muted-foreground")}>
                  {Math.abs(remaining)} {remaining < 0 ? "over" : "left"}
                </span>
              </span>
            </div>

            <div className="space-y-2">
              <MacroBar label="Protein" value={dayTotal.protein_g} target={g?.protein_g ?? 0} color="bg-sky-500" system={units} />
              <MacroBar label="Carbs" value={dayTotal.carbs_g} target={g?.carbs_g ?? 0} color="bg-amber-500" system={units} />
              <MacroBar label="Fat" value={dayTotal.fat_g} target={g?.fat_g ?? 0} color="bg-rose-500" system={units} />
            </div>

            {estimatedShareLine(estimatedShare(dayEntries)) && (
              // The same caveat the diary carries: a summary card is exactly where a rough
              // number gets mistaken for a measured one.
              <p className="text-[11px] text-muted-foreground">
                {estimatedShareLine(estimatedShare(dayEntries))}
              </p>
            )}

            <div>
              {/* Bars live in a definite-height plot area (percent heights collapse to zero
                  inside auto-height flex columns); the date labels sit in a mirrored flex row
                  below so the goal line maps to the same plot area as the bars. Twin structure:
                  NutritionPage NutrientTrend. */}
              <div className="relative flex h-16 gap-1.5">
                <div
                  className="pointer-events-none absolute inset-x-0 border-t border-dashed border-primary/60"
                  style={{ bottom: `${(calTarget / max) * 100}%` }}
                  aria-hidden
                />
                {trend.map((t) => (
                  <div key={t.date} className="relative min-w-0 flex-1" title={`${formatDate(t.date)}: ${t.value} kcal`}>
                    <div
                      className={cn(
                        "absolute inset-x-0 bottom-0 rounded-t transition-all",
                        // A 0 (unlogged) day shows a faint 1px baseline, not an empty gap,
                        // so it's unmistakably "nothing logged" rather than missing.
                        t.value === 0
                          ? "min-h-px bg-border"
                          : t.value > calTarget
                            ? "bg-rose-400"
                            : "bg-primary/70",
                      )}
                      style={{ height: `${(t.value / max) * 100}%` }}
                    />
                  </div>
                ))}
              </div>
              <div className="mt-1 flex gap-1.5" aria-hidden>
                {trend.map((t) => (
                  <span key={t.date} className="min-w-0 flex-1 text-center text-[10px] text-muted-foreground">
                    {formatDate(t.date, { day: "numeric" })}
                  </span>
                ))}
              </div>
              <p className="mt-1 text-center text-xs text-muted-foreground">
                Calories per day · dashed line = {calTarget} kcal goal
              </p>
            </div>
          </>
        )}
      </CardContent>
    </Card>
  );
}
