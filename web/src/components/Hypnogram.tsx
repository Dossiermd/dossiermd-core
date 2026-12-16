import { useFormatPreferences } from "@/lib/formatPreferences";
import { useMemo } from "react";
import { fmtDuration } from "@/lib/sleep";
import { formatTime } from "@/lib/utils";

export interface SleepStageSeg {
  stage: string;
  start: string;
  end: string;
}

// Top→bottom order in the per-stage totals list, Deep first and Awake last,
// rather than the physiological Awake→REM→Light→Deep guess.
const LANES = ["Deep", "Light", "REM", "Awake"] as const;
type Lane = (typeof LANES)[number];

// Stage colour, as a Tailwind fill class resolving the SAME design tokens as Android's
// toneColor/toneTint (index.css --plum/--primary/--steel/--muted), so both clients move
// together with dark mode and high contrast instead of four hard-coded hexes. Awake uses the
// lighter surface tint (--muted), not the darker --muted-foreground a filled block would
// otherwise read as heavy.
const LANE_FILL: Record<Lane, string> = {
  Deep: "fill-plum",
  Light: "fill-primary",
  REM: "fill-steel",
  Awake: "fill-muted",
};

// Relative bar height per stage, as a fraction of the plot height — decorative "shape of the
// night" depth, NOT a time-based encoding (the per-stage totals list below carries the real
// minutes/percentages). Deep draws tallest, Awake barely a nub
const LANE_HEIGHT: Record<Lane, number> = { Deep: 1.0, Light: 0.62, REM: 0.3, Awake: 0.14 };

function laneOf(stage: string): Lane | null {
  const s = stage.toLowerCase();
  if (s.includes("deep")) return "Deep";
  if (s.includes("rem")) return "REM";
  if (s.includes("light")) return "Light";
  if (s.includes("awake") || s.includes("out_of_bed") || s === "wake") return "Awake";
  return null;
}

/**
 * Hypnogram — sleep stages across the night as coloured stage BLOCKS (a bar per segment, height
 * tiered by stage depth) with per-stage time totals. Fed by Health-Connect-imported stage
 * segments; renders nothing when an entry has no stage data. Twin: Android `ui/Hypnogram.kt` /
 * iOS `UI/Hypnogram.swift`.
 */
export function Hypnogram({ stages }: { stages: SleepStageSeg[] }) {
  useFormatPreferences();
  const segs = useMemo(
    () =>
      stages
        .map((s) => ({ lane: laneOf(s.stage), t0: new Date(s.start).getTime(), t1: new Date(s.end).getTime() }))
        .filter((s): s is { lane: Lane; t0: number; t1: number } => s.lane != null && s.t1 > s.t0)
        .sort((a, b) => a.t0 - b.t0),
    [stages],
  );
  if (segs.length < 2) return null;

  const W = 640;
  const H = 96;
  const t0 = segs[0].t0;
  const t1 = segs[segs.length - 1].t1;
  const span = t1 - t0 || 1;
  const x = (t: number) => ((t - t0) / span) * W;
  const GAP = 3;

  // Per-lane totals (minutes).
  const totals = new Map<Lane, number>();
  for (const s of segs) totals.set(s.lane, (totals.get(s.lane) ?? 0) + (s.t1 - s.t0) / 60000);
  const totalMin = [...totals.values()].reduce((a, b) => a + b, 0) || 1;

  return (
    <div className="space-y-2">
      <svg
        viewBox={`0 0 ${W} ${H}`}
        className="w-full"
        role="img"
        aria-label={`Sleep stages hypnogram, ${formatTime(t0)} to ${formatTime(t1)}; per-stage totals below`}
      >
        {segs.map((s, i) => {
          const x0 = x(s.t0);
          const x1 = x(s.t1);
          const gap = x1 - x0 > GAP * 2 ? GAP / 2 : 0;
          const h = LANE_HEIGHT[s.lane] * H;
          return (
            <rect
              key={i}
              x={x0 + gap}
              y={H - h}
              width={Math.max(x1 - x0 - gap * 2, 1)}
              height={h}
              rx={3}
              className={LANE_FILL[s.lane]}
            />
          );
        })}
      </svg>
      <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
        {LANES.filter((l) => totals.has(l)).map((l) => (
          <span key={l} className="inline-flex items-center gap-1.5">
            <span className={`inline-block size-2 rounded-full ${LANE_FILL[l]}`} />
            {l} {fmtDuration(totals.get(l) ?? 0)} ({Math.round(((totals.get(l) ?? 0) / totalMin) * 100)}%)
          </span>
        ))}
      </div>
    </div>
  );
}
