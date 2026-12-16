import type { ReactNode } from "react";
import { SectionCard } from "@/components/ui/section";

/**
 * Weekly-goal progress card for the Exercise planning rail — active-minutes / sessions / working-sets
 * bars against their targets. Replaces the bare "edit goal" button so the rail shows progress at a
 * glance (the design's planning rail). `action` slot carries the edit-goal dialog trigger.
 */
export function WeeklyGoalCard({
  minutes,
  minutesTarget,
  sessions,
  sessionsTarget,
  sets,
  setsTarget,
  action,
}: {
  minutes: number;
  minutesTarget: number;
  sessions: number;
  sessionsTarget: number;
  sets: number;
  setsTarget: number | null;
  action?: ReactNode;
}) {
  const rows: { label: string; value: number; target: number; unit?: string }[] = [
    { label: "Active minutes", value: minutes, target: minutesTarget, unit: "min" },
    { label: "Sessions", value: sessions, target: sessionsTarget },
    ...(setsTarget && setsTarget > 0
      ? [{ label: "Working sets", value: sets, target: setsTarget }]
      : []),
  ];

  return (
    <SectionCard label="Weekly goal" action={action}>
      <div className="space-y-3.5">
        {rows.map((r) => {
          const pct = r.target > 0 ? Math.min(1, r.value / r.target) : 0;
          return (
            <div key={r.label}>
              <div className="mb-1.5 flex items-baseline justify-between text-[12.5px]">
                <span className="text-muted-foreground">{r.label}</span>
                <span className="font-semibold tabular-nums">
                  {Math.round(r.value)} / {r.target}
                  {r.unit ? ` ${r.unit}` : ""}
                </span>
              </div>
              <div
                className="h-1.5 overflow-hidden rounded-full bg-muted"
                role="img"
                aria-label={`${r.label}: ${Math.round(r.value)} of ${r.target}`}
              >
                <div
                  className="h-full rounded-full bg-primary"
                  style={{ width: `${pct * 100}%` }}
                />
              </div>
            </div>
          );
        })}
      </div>
    </SectionCard>
  );
}
