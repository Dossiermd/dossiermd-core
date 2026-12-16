// Body heat map: two solid schematic figures (front + back — muted body base with
// the muscle zones drawn on top) whose
// zones fill from this week's hard sets vs the weekly volume landmarks
// (muscleSetStatus) — plain silhouette when untrained, 25% teal below MEV, teal scaled
// 60–100% through the MEV→MRV band, ochre over MRV. The REGION SET + colour rules are the
// cross-client twin (Android `ui/MuscleBodyMap.kt`); the silhouette paths themselves need
// not be byte-identical.

import { useMemo, useState } from "react";
import { MUSCLE_LANDMARKS, muscleSetStatus } from "@/lib/workouts";

// Region → the catalog muscle names it aggregates. The FIRST name is the region's primary
// landmark key (its MEV→MRV band drives the colour). Twin: keep this map identical across
// clients.
const REGION_MUSCLES: Record<string, string[]> = {
  chest: ["chest"],
  back: ["back", "lats", "traps"],
  shoulders: ["shoulders"],
  biceps: ["biceps"],
  triceps: ["triceps"],
  forearms: ["forearms"],
  quads: ["quadriceps", "quads"],
  hamstrings: ["hamstrings"],
  glutes: ["glutes"],
  calves: ["calves"],
  core: ["core", "abs"],
};

const REGION_LABELS: Record<string, string> = {
  chest: "Chest",
  back: "Back",
  shoulders: "Shoulders",
  biceps: "Biceps",
  triceps: "Triceps",
  forearms: "Forearms",
  quads: "Quads",
  hamstrings: "Hamstrings",
  glutes: "Glutes",
  calves: "Calves",
  core: "Core",
};

type Shape =
  | { kind: "rect"; x: number; y: number; w: number; h: number; r: number }
  | { kind: "circle"; cx: number; cy: number; r: number }
  | { kind: "ellipse"; cx: number; cy: number; rx: number; ry: number };

// A schematic figure: a SOLID muted
// body silhouette — head, neck, torso, arms, legs — with the muscle zones drawn ON TOP as
// coloured ellipses/rects. One 120×210 figure each for front and back. Purely illustrative —
// the twin contract is the region set + colour rules above, not these coordinates.
const BODY_BASE: Shape[] = [
  { kind: "circle", cx: 60, cy: 20, r: 13 }, // head
  { kind: "rect", x: 52, y: 32, w: 16, h: 8, r: 3 }, // neck
  { kind: "rect", x: 40, y: 40, w: 40, h: 66, r: 14 }, // torso
  { kind: "rect", x: 22, y: 44, w: 15, h: 60, r: 7 }, // arm L
  { kind: "rect", x: 83, y: 44, w: 15, h: 60, r: 7 }, // arm R
  { kind: "rect", x: 44, y: 104, w: 15, h: 82, r: 7 }, // leg L
  { kind: "rect", x: 61, y: 104, w: 15, h: 82, r: 7 }, // leg R
];

// Muscle zones per figure — every region has exactly one home (front OR back), mirroring the
// design: front = shoulders/chest/core/biceps/forearms/quads; back = back/triceps/glutes/
// hamstrings/calves.
const FRONT_SHAPES: Record<string, Shape[]> = {
  shoulders: [
    { kind: "ellipse", cx: 30, cy: 45, rx: 7, ry: 6 },
    { kind: "ellipse", cx: 90, cy: 45, rx: 7, ry: 6 },
  ],
  chest: [
    { kind: "ellipse", cx: 51, cy: 56, rx: 9, ry: 8 },
    { kind: "ellipse", cx: 69, cy: 56, rx: 9, ry: 8 },
  ],
  core: [{ kind: "rect", x: 50, y: 70, w: 20, h: 26, r: 6 }],
  biceps: [
    { kind: "rect", x: 24, y: 56, w: 11, h: 20, r: 5 },
    { kind: "rect", x: 85, y: 56, w: 11, h: 20, r: 5 },
  ],
  forearms: [
    { kind: "rect", x: 24, y: 80, w: 11, h: 18, r: 5 },
    { kind: "rect", x: 85, y: 80, w: 11, h: 18, r: 5 },
  ],
  quads: [
    { kind: "rect", x: 46, y: 112, w: 11, h: 34, r: 5 },
    { kind: "rect", x: 63, y: 112, w: 11, h: 34, r: 5 },
  ],
};

const BACK_SHAPES: Record<string, Shape[]> = {
  back: [{ kind: "rect", x: 45, y: 48, w: 30, h: 30, r: 8 }],
  triceps: [
    { kind: "rect", x: 25, y: 58, w: 11, h: 18, r: 5 },
    { kind: "rect", x: 84, y: 58, w: 11, h: 18, r: 5 },
  ],
  glutes: [{ kind: "rect", x: 48, y: 82, w: 24, h: 18, r: 6 }],
  hamstrings: [
    { kind: "rect", x: 46, y: 112, w: 11, h: 30, r: 5 },
    { kind: "rect", x: 63, y: 112, w: 11, h: 30, r: 5 },
  ],
  calves: [
    { kind: "rect", x: 46, y: 156, w: 11, h: 24, r: 5 },
    { kind: "rect", x: 63, y: 156, w: 11, h: 24, r: 5 },
  ],
};

const STATUS_WORD: Record<string, string> = {
  low: "below MEV",
  optimal: "optimal",
  high: "over MRV",
  unknown: "",
};

/** Colour rule (the twin contract): no sets → outline only; below MEV → 25% teal;
 *  MEV..MRV → 60–100% teal scaled by position in the band; over MRV → ochre. */
function regionFill(primaryMuscle: string, sets: number): string {
  if (sets <= 0) return "transparent";
  const status = muscleSetStatus(primaryMuscle, sets);
  if (status === "high") return "hsl(var(--ochre))";
  if (status === "low") return "hsl(var(--primary) / 0.25)";
  if (status === "optimal") {
    const lm = MUSCLE_LANDMARKS[primaryMuscle.toLowerCase()];
    const span = lm ? Math.max(1, lm.mrv - lm.mev) : 1;
    const pos = lm ? Math.min(1, Math.max(0, (sets - lm.mev) / span)) : 0.5;
    return `hsl(var(--primary) / ${(0.6 + 0.4 * pos).toFixed(2)})`;
  }
  return "hsl(var(--primary) / 0.45)"; // trained but no landmark
}

interface RegionState {
  key: string;
  label: string;
  sets: number;
  word: string;
  fill: string;
}

function ShapeEl({ s, fill, stroke }: { s: Shape; fill: string; stroke?: string }) {
  const strokeProps = stroke ? { stroke, strokeWidth: 1.5 } : {};
  if (s.kind === "circle") {
    return <circle cx={s.cx} cy={s.cy} r={s.r} fill={fill} {...strokeProps} />;
  }
  if (s.kind === "ellipse") {
    return <ellipse cx={s.cx} cy={s.cy} rx={s.rx} ry={s.ry} fill={fill} {...strokeProps} />;
  }
  return <rect x={s.x} y={s.y} width={s.w} height={s.h} rx={s.r} fill={fill} {...strokeProps} />;
}

/**
 * Front + back body silhouettes coloured by weekly hard sets per muscle region. `sets` is
 * the output of `setsByMuscle` (this week's window). Tap/hover a region for its detail line;
 * the SVG itself carries a full text alternative (role="img").
 */
export function MuscleBodyMap({ sets }: { sets: { muscle: string; sets: number }[] }) {
  const [selected, setSelected] = useState<string | null>(null);

  const regions = useMemo<RegionState[]>(() => {
    const byMuscle = new Map(sets.map((r) => [r.muscle.toLowerCase(), r.sets]));
    return Object.entries(REGION_MUSCLES).map(([key, muscles]) => {
      const total = Math.round(muscles.reduce((t, m) => t + (byMuscle.get(m) ?? 0), 0) * 10) / 10;
      const word = total > 0 ? STATUS_WORD[muscleSetStatus(muscles[0], total)] : "no sets";
      return {
        key,
        label: REGION_LABELS[key] ?? key,
        sets: total,
        word,
        fill: regionFill(muscles[0], total),
      };
    });
  }, [sets]);

  const trained = regions.filter((r) => r.sets > 0);
  const untrained = regions.filter((r) => r.sets <= 0);
  const summary = [
    "Weekly training by muscle.",
    ...trained.map((r) => `${r.label}: ${r.sets} sets (${r.word || "no landmark"})`),
    untrained.length ? `No sets: ${untrained.map((r) => r.label).join(", ")}.` : "",
  ]
    .filter(Boolean)
    .join(" ");

  const sel = selected ? regions.find((r) => r.key === selected) : null;
  const detail = (r: RegionState) =>
    `${r.label} — ${r.sets} set${r.sets === 1 ? "" : "s"} this week (${r.word || "no landmark"})`;

  // Regions are real keyboard targets (role=button, Enter/Space), so the svg is NOT
  // role="img" (which would hide its focusable children from AT) — the full text
  // alternative lives in the sr-only summary below instead.
  const toggle = (key: string) => setSelected((cur) => (cur === key ? null : key));
  const regionEls = (shapes: Record<string, Shape[]>) =>
    Object.entries(shapes).map(([key, list]) => {
      const r = regions.find((x) => x.key === key)!;
      return (
        <g
          key={key}
          role="button"
          tabIndex={0}
          aria-label={detail(r)}
          aria-pressed={selected === key}
          className="cursor-pointer focus:outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
          onClick={() => toggle(key)}
          onKeyDown={(e) => {
            if (e.key === "Enter" || e.key === " ") {
              e.preventDefault();
              toggle(key);
            }
          }}
        >
          <title>{detail(r)}</title>
          {list.map((s, i) => (
            <ShapeEl
              key={i}
              s={s}
              fill={r.fill}
              stroke={selected === key ? "hsl(var(--ink-1) / 0.6)" : undefined}
            />
          ))}
        </g>
      );
    });

  // One solid figure per view (front / back), design-style: muted body base, zones on top.
  const figure = (shapes: Record<string, Shape[]>, label: string) => (
    <div>
      <svg viewBox="0 0 120 210" className="h-auto w-[104px] sm:w-[120px]">
        <g fill="hsl(var(--muted))">
          {BODY_BASE.map((s, i) => (
            <ShapeEl key={i} s={s} fill="hsl(var(--muted))" />
          ))}
        </g>
        {regionEls(shapes)}
      </svg>
      <p className="mt-1.5 text-center text-[11px] font-semibold text-ink-3">{label}</p>
    </div>
  );

  return (
    <div>
      <p className="sr-only">{summary}</p>
      <div className="flex justify-center gap-5">
        {figure(FRONT_SHAPES, "Front")}
        {figure(BACK_SHAPES, "Back")}
      </div>
      <div className="mt-2 flex items-center justify-center gap-4 text-[10.5px] text-ink-3" aria-hidden>
        <span className="inline-flex items-center gap-1.5">
          <span className="size-2.5 rounded-[3px] bg-[hsl(var(--primary)/0.25)]" /> below MEV
        </span>
        <span className="inline-flex items-center gap-1.5">
          <span className="size-2.5 rounded-[3px] bg-primary" /> productive
        </span>
        <span className="inline-flex items-center gap-1.5">
          <span className="size-2.5 rounded-[3px] bg-ochre" /> over MRV
        </span>
      </div>
      <p className="mt-1 text-center text-[11.5px] text-ink-3" aria-live="polite">
        {sel ? detail(sel) : "Tap a muscle for its weekly sets"}
      </p>
    </div>
  );
}
