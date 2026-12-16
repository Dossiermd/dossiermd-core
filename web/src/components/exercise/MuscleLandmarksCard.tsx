import type { ExerciseCatalogItem, WorkoutSession } from "@/lib/types";
import { MUSCLE_LANDMARKS, muscleSetStatus, setsByMuscle } from "@/lib/workouts";
import { SectionCard } from "@/components/ui/section";
import { cn } from "@/lib/utils";

const muscleLabel = (m: string) => m.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());

const MEV_TITLE = "MEV = minimum effective volume — the fewest weekly hard sets that still drive growth for this muscle.";
const MRV_TITLE = "MRV = maximum recoverable volume — the most weekly hard sets you can do and still recover.";
const STATUS: Record<string, { label: string; badge: string; title: string }> = {
  optimal: {
    label: "Productive",
    badge: "bg-sage-tint text-sage",
    title: "In the productive range between MEV and MRV.",
  },
  low: { label: "Below MEV", badge: "bg-ochre-tint text-ochre", title: MEV_TITLE },
  high: { label: "Near MRV", badge: "bg-clay-tint text-clay", title: MRV_TITLE },
  unknown: { label: "", badge: "", title: "" },
};

/**
 * Weekly hard sets vs volume landmarks — the design's clean landmark card: one row per
 * muscle with a shaded productive band (MEV → MRV) and a marker at your sets, plus a status
 * badge. The plain-rows counterpart to the body-map `MuscleSetsCard` (which stays in the
 * Muscles tab); this leads the Overview.
 */
export function MuscleLandmarksCard({
  sessions,
  catalog,
  weekStart,
}: {
  sessions: WorkoutSession[];
  catalog: ExerciseCatalogItem[];
  weekStart: string;
}) {
  const rows = setsByMuscle(
    sessions.filter((s) => s.performed_on >= weekStart),
    catalog,
  );
  if (rows.length === 0) return null;
  const scaleMax = Math.max(
    ...rows.map((r) => Math.max(r.sets, MUSCLE_LANDMARKS[r.muscle.toLowerCase()]?.mrv ?? r.sets)),
    12,
  );
  const belowMev = rows.filter((r) => muscleSetStatus(r.muscle, r.sets) === "low").length;

  return (
    <SectionCard
      label="Weekly hard sets vs landmarks"
      action={
        belowMev > 0 ? (
          <span
            className="inline-flex h-[22px] items-center rounded-full bg-ochre-tint px-2.5 text-[11px] font-bold text-ochre"
            title={MEV_TITLE}
          >
            {belowMev} below MEV
          </span>
        ) : undefined
      }
    >
      <p className="mb-4 text-xs text-muted-foreground">
        Shaded band = productive range (
        <span className="cursor-help underline decoration-dotted" title={MEV_TITLE}>MEV</span>
        {" → "}
        <span className="cursor-help underline decoration-dotted" title={MRV_TITLE}>MRV</span>
        ) · marker = your sets this week
      </p>
      <div className="space-y-3">
        {rows.map((r) => {
          const lm = MUSCLE_LANDMARKS[r.muscle.toLowerCase()];
          const st = muscleSetStatus(r.muscle, r.sets);
          const s = STATUS[st] ?? STATUS.unknown;
          const optLeft = lm ? (lm.mev / scaleMax) * 100 : 0;
          const optRight = lm ? 100 - (lm.mrv / scaleMax) * 100 : 0;
          const mk = Math.min(100, Math.max(0, (r.sets / scaleMax) * 100));
          return (
            <div
              key={r.muscle}
              className="grid grid-cols-[72px_1fr_96px] items-center gap-3"
            >
              <span className="text-[13px]">{muscleLabel(r.muscle)}</span>
              <div
                className="relative h-5 overflow-hidden rounded-md bg-muted"
                role="img"
                aria-label={`${muscleLabel(r.muscle)}: ${r.sets} sets this week${
                  lm ? ` (productive range ${lm.mev}–${lm.mrv})` : ""
                }${s.label ? ` — ${s.label}` : ""}`}
              >
                {lm && (
                  <div
                    className="absolute inset-y-0 bg-sage-tint"
                    style={{ left: `${optLeft}%`, right: `${optRight}%` }}
                  />
                )}
                <div
                  className={cn(
                    "absolute inset-y-0 w-[3px] rounded",
                    st === "low" ? "bg-ochre" : st === "high" ? "bg-clay" : "bg-primary",
                  )}
                  style={{ left: `calc(${mk}% - 1.5px)` }}
                />
              </div>
              <div className="flex items-center justify-end gap-2 text-right">
                <span className="text-[11.5px] font-semibold tabular-nums text-muted-foreground">
                  {r.sets}
                </span>
                {s.label && (
                  <span
                    className={cn(
                      "inline-flex h-[22px] items-center rounded-full px-2 text-[11px] font-bold",
                      s.badge,
                    )}
                    title={s.title}
                  >
                    {s.label}
                  </span>
                )}
              </div>
            </div>
          );
        })}
      </div>
    </SectionCard>
  );
}
