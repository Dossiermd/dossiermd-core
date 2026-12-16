import type { WorkoutSession } from "@/lib/types";
import {
  exerciseNames,
  exercisePRs,
  kgToDisplay,
  type UnitSystem,
  weightUnitLabel,
} from "@/lib/workouts";
import { SectionCard } from "@/components/ui/section";

/**
 * "1RM board" — best estimated one-rep-max per lift, top few. Pairs with the per-exercise
 * progression card in the design's Overview two-up. Client-side over the all-time PR set.
 */
export function OneRepMaxBoard({
  sessions,
  unitSystem,
}: {
  sessions: WorkoutSession[];
  unitSystem: UnitSystem;
}) {
  const rows = exerciseNames(sessions)
    .map((name) => ({ name, e1rm: exercisePRs(sessions, name).bestE1RM }))
    .filter((r) => r.e1rm > 0)
    .sort((a, b) => b.e1rm - a.e1rm)
    .slice(0, 5);
  if (rows.length === 0) return null;
  const unit = weightUnitLabel(unitSystem);

  return (
    <SectionCard label="1RM board">
      <div className="divide-y divide-border">
        {rows.map((r) => (
          <div key={r.name} className="flex items-center justify-between gap-3 py-[11px] text-[13px]">
            <span className="min-w-0 truncate font-medium">{r.name}</span>
            <span className="shrink-0 font-bold tabular-nums">
              {Math.round(kgToDisplay(r.e1rm, unitSystem)).toLocaleString()} {unit}
            </span>
          </div>
        ))}
      </div>
    </SectionCard>
  );
}
