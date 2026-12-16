import { massToDisplay, massUnit } from "@/lib/nutrition";
import type { NutritionUnits } from "@/lib/types";
import { cn } from "@/lib/utils";

/** A labelled macro progress bar (value vs target) — shared by the Nutrition page
 *  summary and the person-page Nutrition card. One concept, one component. The amount
 *  respects the food-unit system (g / oz). `target` of 0 hides the "/ target" suffix and
 *  shows an empty track. */
export function MacroBar({
  label,
  value,
  target,
  color,
  system = "metric",
}: {
  label: string;
  value: number;
  target: number;
  color: string;
  system?: NutritionUnits;
}) {
  const v = massToDisplay(value, system);
  const t = massToDisplay(target, system);
  const pct = target > 0 ? Math.min(1, value / target) : 0;
  return (
    <div>
      <div className="mb-1 flex justify-between text-xs">
        <span className="font-medium">{label}</span>
        <span className="tabular-nums text-muted-foreground">
          {v}
          {target > 0 ? ` / ${t}` : ""} {massUnit(system)}
        </span>
      </div>
      <div className="h-2 overflow-hidden rounded-full bg-muted">
        <div className={cn("h-full rounded-full transition-all", color)} style={{ width: `${pct * 100}%` }} />
      </div>
    </div>
  );
}
