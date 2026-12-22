import { useMemo } from "react";
import { MeasurementChart } from "@/components/MeasurementChart";
import { useFormatPreferences } from "@/lib/formatPreferences";
import type { FoodEntry, Measurement } from "@/lib/types";
import { civilNoonIso } from "@/lib/utils";

export interface CarbDay {
  day: string;
  carbs_g: number;
}

/** Each day's summed carbohydrate (g), oldest first — the same aggregation the hub resolver's
 *  `carb_days` carries, so the in-app and shared charts agree. */
export function carbDaysFrom(entries: Pick<FoodEntry, "logged_on" | "nutrients">[]): CarbDay[] {
  const byDay = new Map<string, number>();
  for (const e of entries) byDay.set(e.logged_on, (byDay.get(e.logged_on) ?? 0) + (e.nutrients.carbs_g ?? 0));
  return [...byDay.entries()].sort((a, b) => a[0].localeCompare(b[0])).map(([day, carbs_g]) => ({ day, carbs_g }));
}

/** Daily carbohydrate trend (PURE). Nothing below two days. */
export function CarbsTrendChart({ days, memberId, caption, showControls = false }: { days: CarbDay[]; memberId: string; caption: string; showControls?: boolean }) {
  const formatContext = useFormatPreferences();
  const series: Measurement[] = useMemo(
    () =>
      days.map((d) => ({
        id: d.day,
        member_id: memberId,
        metric_type: "other" as const,
        custom_metric: "Carbs",
        unit: "g",
        measured_at: civilNoonIso(d.day),
        value: Math.round(d.carbs_g),
        value2: null,
        notes: null,
        source: "manual" as const,
        source_id: null,
        source_label: null,
      })),
    [days, memberId, formatContext],
  );
  if (series.length < 2) return null;
  return (
    <figure className="w-full">
      <figcaption className="mb-1 text-center text-sm text-muted-foreground">{caption}</figcaption>
      <MeasurementChart spokenTrend showControls={showControls} data={series} refLow={null} refHigh={null} yLabel="Carbs (g)" />
    </figure>
  );
}
