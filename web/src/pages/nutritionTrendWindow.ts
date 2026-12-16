import { rangeDays, type TimeRangeSel } from "@/lib/timeRange";
import { addDays } from "@/lib/workouts";

/** Exact custom dates; preset counts remain unchanged. Twin: Android ui/NutritionTrendWindow.kt. */
export function nutritionTrendWindow(range: TimeRangeSel, currentDay: string) {
  const valid = (value?: string): value is string => !!value && /^\d{4}-\d{2}-\d{2}$/.test(value)
    && Number.isFinite(Date.parse(value)) && new Date(value).toISOString().slice(0, 10) === value;
  if (range.preset === "custom" && valid(range.start) && valid(range.end)) {
    return { start: range.start < range.end ? range.start : range.end,
      end: range.start < range.end ? range.end : range.start };
  }
  return { start: addDays(currentDay, -((rangeDays(range) ?? 365) - 1)), end: currentDay };
}
