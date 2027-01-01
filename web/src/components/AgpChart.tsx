import { useMemo } from "react";
import { AGP_NOT_ENOUGH, agpPattern } from "@/lib/agp";
import type { AgpSlot } from "@/lib/types";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { formatClockMinutes } from "@/lib/utils";

/**
 * The ambulatory-glucose-profile (AGP) day overlay.
 *
 * A CGM's chronological line is unreadable at any real width — 988 points over a fortnight is
 * spaghetti, and far worse on a phone. The daily *pattern* is
 * the thing that matters clinically ("my mornings run high", "I go low after the gym"), and a
 * time-ordered line is precisely the view that hides it.
 *
 * So: collapse every day in the window onto ONE 24-hour axis and draw the percentile envelope —
 * the median line inside a 25–75 band inside a 5–95 band. This is the standard clinical
 * presentation (Battelino 2019), the same one LibreView and Clarity print.
 *
 * Honesty rules, and they are the whole reason this is trustworthy:
 *  - A slot with too few readings or days is a GAP in the bands, never interpolated across. Missing
 *    data is information (the sensor was off; they were asleep), and a smooth line over it is a lie.
 *  - Readings that cover too little of the day draw no pattern at all (`agpPattern`).
 *  - The envelope comes from the server's summary, computed over EVERY reading in the window —
 *    never from the decimated series the line chart is drawn from.
 *  - Slots are cut in the person's own timezone; "time of day" means nothing otherwise.
 */
/** The Y-axis title. TWIN: Android ui/AgpChart.kt ↔ iOS UI/AgpChart.swift `agpYAxisTitle`. */
export function agpYAxisTitle(unit: string | null | undefined): string {
  const u = unit?.trim();
  return u ? `Glucose (${u})` : "Glucose";
}

/**
 * Where a run's outline is drawn: each slot at its MIDPOINT, because the value describes the whole
 * slot, not its edge. A slot with no neighbour spans its own width instead: one point draws nothing,
 * and someone testing at fixed times of day would see an empty chart.
 * TWIN: Android ui/AgpChart.kt ↔ iOS UI/AgpChart.swift `agpRunPoints`.
 */
export function agpRunPoints(run: AgpSlot[]): { slot: AgpSlot; minute: number }[] {
  if (run.length === 1) {
    const [slot] = run;
    return [{ slot, minute: slot.from_minute }, { slot, minute: slot.to_minute }];
  }
  return run.map((slot) => ({ slot, minute: (slot.from_minute + slot.to_minute) / 2 }));
}

const W = 600;
const H = 190;
const PAD = { top: 12, right: 12, bottom: 30, left: 44 };

export function AgpChart({
  profile,
  unit,
  low,
  high,
  label = "Daily pattern",
}: {
  profile: AgpSlot[];
  unit?: string | null;
  /** The target band, shaded behind the envelope for context. */
  low?: number | null;
  high?: number | null;
  label?: string;
}) {
  const formatContext = useFormatPreferences();
  const chart = useMemo(() => {
    const slots = agpPattern(profile);
    if (!slots) return null;

    const vals = slots.flatMap((p) => [p.p5, p.p95].filter((v): v is number => v != null));
    let min = Math.min(...vals, low ?? Infinity);
    let max = Math.max(...vals, high ?? -Infinity);
    if (!Number.isFinite(min) || !Number.isFinite(max) || min === max) {
      min = Math.min(...vals);
      max = Math.max(...vals);
      if (min === max) {
        min -= 1;
        max += 1;
      }
    }
    const pad = (max - min) * 0.08;
    min -= pad;
    max += pad;

    const plotW = W - PAD.left - PAD.right;
    const plotH = H - PAD.top - PAD.bottom;
    const x = (minute: number) => PAD.left + (minute / 1440) * plotW;
    const y = (v: number) => PAD.top + (1 - (v - min) / (max - min)) * plotH;

    // Break the envelope wherever a slot is missing, so a gap reads as a gap.
    const runs: AgpSlot[][] = [];
    let run: AgpSlot[] = [];
    let prev: number | null = null;
    for (const p of slots) {
      if (prev != null && p.slot !== prev + 1) {
        if (run.length) runs.push(run);
        run = [];
      }
      run.push(p);
      prev = p.slot;
    }
    if (run.length) runs.push(run);

    const bandPath = (r: AgpSlot[], lo: keyof AgpSlot, hi: keyof AgpSlot): string => {
      const points = agpRunPoints(r);
      const top = points.map((p) => `${x(p.minute)} ${y(p.slot[hi] as number)}`);
      const bottom = [...points].reverse().map((p) => `${x(p.minute)} ${y(p.slot[lo] as number)}`);
      return `M ${top.join(" L ")} L ${bottom.join(" L ")} Z`;
    };
    const line = (r: AgpSlot[]): string =>
      agpRunPoints(r).map((p, i) => `${i === 0 ? "M" : "L"} ${x(p.minute)} ${y(p.slot.p50 as number)}`).join(" ");

    return { slots, runs, x, y, min, max, plotW, plotH, bandPath, line };
  }, [profile, low, high]);

  if (!chart) {
    return (
      <p className="py-3 text-center text-sm text-muted-foreground">
        {AGP_NOT_ENOUGH}
      </p>
    );
  }

  const u = unit ? ` ${unit}` : "";
  const fmt = (v: number) => (Number.isInteger(v) ? String(v) : v.toFixed(1));
  const med = chart.slots.map((p) => p.p50 as number);
  const peak = chart.slots[med.indexOf(Math.max(...med))];
  const hourOf = (p: AgpSlot) => formatClockMinutes(p.from_minute, formatContext);

  return (
    <div className="space-y-1.5">
      <p className="text-xs font-medium text-muted-foreground">{label}</p>
      <svg
        viewBox={`0 0 ${W} ${H}`}
        className="w-full"
        role="img"
        aria-label={`${label}: every day in this window overlaid on one 24-hour clock. Median ${fmt(
          Math.min(...med),
        )}${u} to ${fmt(Math.max(...med))}${u}, highest around ${hourOf(peak)}.`}
      >
        {/* target band, behind everything */}
        {low != null && high != null && (
          <rect
            x={PAD.left}
            width={chart.plotW}
            y={chart.y(high)}
            height={Math.max(0, chart.y(low) - chart.y(high))}
            className="fill-success/10"
          />
        )}
        {chart.runs.map((r, i) => (
          <g key={i}>
            <path d={chart.bandPath(r, "p5", "p95")} className="fill-primary/10" />
            <path d={chart.bandPath(r, "p25", "p75")} className="fill-primary/25" />
            <path d={chart.line(r)} className="stroke-primary" strokeWidth={2} fill="none" />
          </g>
        ))}
        {/* Y ticks: just the extremes and the middle — the bands carry the detail. */}
        {[chart.max, (chart.min + chart.max) / 2, chart.min].map((v) => (
          <text
            key={v}
            x={PAD.left - 6}
            y={chart.y(v) + 3}
            textAnchor="end"
            className="fill-muted-foreground text-[10px] tabular-nums"
          >
            {fmt(v)}
          </text>
        ))}
        {/* X axis: a clock, every six hours. */}
        {[0, 6, 12, 18, 24].map((h) => (
          <text
            key={h}
            x={PAD.left + (h / 24) * chart.plotW}
            y={H - PAD.bottom + 14}
            textAnchor={h === 0 ? "start" : h === 24 ? "end" : "middle"}
            className="fill-muted-foreground text-[10px]"
          >
            {formatClockMinutes(h * 60, formatContext)}
          </text>
        ))}
        <text
          x={PAD.left + chart.plotW / 2}
          y={H - 4}
          textAnchor="middle"
          className="fill-muted-foreground text-[10px] font-medium"
        >
          Time of day
        </text>
        <text
          x={11}
          y={PAD.top + chart.plotH / 2}
          textAnchor="middle"
          transform={`rotate(-90 11 ${PAD.top + chart.plotH / 2})`}
          className="fill-muted-foreground text-[10px] font-medium"
        >
          {agpYAxisTitle(unit)}
        </text>
      </svg>
      <ul aria-label="Colour key" className="flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-muted-foreground">
        <li className="flex items-center gap-1.5"><span aria-hidden="true" className="w-4 border-t-2 border-primary" />Median</li>
        <li className="flex items-center gap-1.5"><span aria-hidden="true" className="size-3 rounded-[3px] bg-primary/30" />Middle 50%</li>
        <li className="flex items-center gap-1.5"><span aria-hidden="true" className="size-3 rounded-[3px] bg-primary/10" />5–95% of readings</li>
        {low != null && high != null && <li className="flex items-center gap-1.5"><span aria-hidden="true" className="size-3 rounded-[3px] bg-success/10 ring-1 ring-inset ring-success/30" />Target range</li>}
      </ul>
      <p className="text-[10px] text-muted-foreground">
        Every day in this window on one clock. Gaps are times with too few readings.
      </p>
    </div>
  );
}
