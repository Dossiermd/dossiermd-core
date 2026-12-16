import { useMemo } from "react";
import { SectionCard } from "@/components/ui/section";
import type { WorkoutSession } from "@/lib/types";
import {
  addDays,
  countedSetCount,
  kgToDisplay,
  sessionDistanceM,
  sessionDurationMinutes,
  sessionVolume,
  startOfWeek,
  type UnitSystem,
  weightUnitLabel,
} from "@/lib/workouts";
import { today as todayIso } from "@/lib/utils";
import { cn } from "@/lib/utils";

interface Row {
  label: string;
  thisWk: string;
  baseline: string;
  delta: string;
  up: boolean | null; // null = no change
}

/**
 * "This week vs 4-week baseline" — the design's Δ table: each training metric this week
 * against the mean of the previous four full weeks, with a signed delta (percent for
 * continuous metrics, absolute for counts). Client-side over the all-time session set.
 * (Android/iOS twin pending — tracked as an issue.)
 */
export function WeekVsBaselineCard({
  sessions,
  unitSystem,
}: {
  sessions: WorkoutSession[];
  unitSystem: UnitSystem;
}) {
  const rows = useMemo<Row[]>(() => {
    const weekStart = startOfWeek(todayIso());
    const baseStart = addDays(weekStart, -28);
    const cur = sessions.filter((s) => s.performed_on >= weekStart);
    const base = sessions.filter(
      (s) => s.performed_on >= baseStart && s.performed_on < weekStart,
    );
    if (base.length === 0) return [];
    const sum = (list: WorkoutSession[], f: (s: WorkoutSession) => number) =>
      list.reduce((t, s) => t + f(s), 0);

    const unit = weightUnitLabel(unitSystem);
    const pctDelta = (c: number, b: number): { delta: string; up: boolean | null } => {
      if (b <= 0) return { delta: "—", up: null };
      const pct = Math.round(((c - b) / b) * 100);
      return { delta: `${pct > 0 ? "+" : ""}${pct}%`, up: pct === 0 ? null : pct > 0 };
    };
    const absDelta = (c: number, b: number): { delta: string; up: boolean | null } => {
      const d = Math.round(c - b);
      return { delta: `${d > 0 ? "+" : ""}${d}`, up: d === 0 ? null : d > 0 };
    };

    const make = (
      label: string,
      curV: number,
      baseAvg: number,
      fmt: (v: number) => string,
      mode: "pct" | "abs",
    ): Row | null => {
      if (curV <= 0 && baseAvg <= 0) return null;
      const d = mode === "pct" ? pctDelta(curV, baseAvg) : absDelta(curV, baseAvg);
      return { label, thisWk: fmt(curV), baseline: fmt(baseAvg), ...d };
    };

    return [
      make(
        "Active minutes",
        sum(cur, sessionDurationMinutes),
        sum(base, sessionDurationMinutes) / 4,
        (v) => `${Math.round(v)}`,
        "pct",
      ),
      make(
        `Training volume (${unit})`,
        kgToDisplay(sum(cur, sessionVolume), unitSystem),
        kgToDisplay(sum(base, sessionVolume) / 4, unitSystem),
        (v) => Math.round(v).toLocaleString(),
        "pct",
      ),
      make(
        "Working sets",
        sum(cur, countedSetCount),
        sum(base, countedSetCount) / 4,
        (v) => `${Math.round(v)}`,
        "abs",
      ),
      make(
        "Distance (km)",
        sum(cur, sessionDistanceM) / 1000,
        sum(base, sessionDistanceM) / 4000,
        (v) => (Math.round(v * 10) / 10).toString(),
        "pct",
      ),
      make("Sessions", cur.length, base.length / 4, (v) => `${Math.round(v)}`, "abs"),
    ].filter((r): r is Row => !!r);
  }, [sessions, unitSystem]);

  if (rows.length === 0) return null;
  return (
    <SectionCard label="This week vs 4-week baseline">
      <table className="w-full text-[13px]">
        <thead>
          <tr className="text-[10.5px] font-semibold uppercase tracking-[0.1em] text-ink-3">
            <th className="pb-2 text-left font-semibold">Metric</th>
            <th className="pb-2 text-right font-semibold">This wk</th>
            <th className="pb-2 text-right font-semibold">4-wk avg</th>
            <th className="pb-2 text-right font-semibold">Δ</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.label} className="border-t border-border">
              <td className="py-[9px]">{r.label}</td>
              <td className="py-[9px] text-right font-semibold tabular-nums">{r.thisWk}</td>
              <td className="py-[9px] text-right tabular-nums text-muted-foreground">
                {r.baseline}
              </td>
              <td
                className={cn(
                  "py-[9px] text-right font-bold tabular-nums",
                  r.up === true ? "text-sage" : r.up === false ? "text-muted-foreground" : "text-ink-3",
                )}
              >
                {r.delta}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </SectionCard>
  );
}
