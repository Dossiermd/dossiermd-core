/**
 * The one control for the measurement-chart regimen overlay, reused by every web surface
 * that charts a series (Measurements, Sleep, the person card, lab trends). One concept, one
 * component — four copies would drift.
 *
 * A READ affordance: never place it inside a <WriteGate>, or a viewer-role co-member loses
 * the ability to turn the overlay on for data they can already see.
 *
 * Twin controls: Android `ui/RegimenOverlay.kt`, iOS `UI/RegimenOverlay.swift`.
 */
import { Pill } from "lucide-react";
import type { RegimenLane } from "@/lib/regimenOverlay";
import { cn } from "@/lib/utils";

export function RegimenOverlayChips({
  lanes,
  selected,
  onChange,
  className,
}: {
  /** Every lane available in the window. Empty while the overlay is off, because the
   *  caller's queries are disabled until then — that is deliberate, so a user who never
   *  turns this on never triggers a decrypt-and-audit on the server. */
  lanes: RegimenLane[];
  /**
   * null = off. [] = on with EVERY lane (the default — nothing explicitly deselected).
   * A non-empty array = on with exactly those lanes.
   *
   * `[]` cannot mean "on but showing nothing": the toggle is switched on before the lane
   * queries have resolved, so "the ids I know about right now" would be the empty set and
   * the overlay would come up blank. Deselecting the last chip turns the overlay off.
   */
  selected: string[] | null;
  onChange: (ids: string[] | null) => void;
  className?: string;
}) {
  const on = selected !== null;
  // Nothing to offer AND already on ⇒ the window genuinely has no regimen to show.
  if (lanes.length === 0 && on) return null;
  const effective = selected && selected.length > 0 ? selected : lanes.map((l) => l.id);
  const chosen = new Set(effective);

  return (
    <div className={cn("flex min-w-0 flex-wrap items-center gap-1.5", className)}>
      <button
        type="button"
        aria-pressed={on}
        onClick={() => onChange(on ? null : [])}
        className={cn(
          "inline-flex shrink-0 items-center gap-1 rounded-full border px-2 py-0.5 text-xs",
          on
            ? "border-primary bg-primary/10 text-primary"
            : "border-border text-muted-foreground hover:text-foreground",
        )}
      >
        <Pill className="h-3 w-3" aria-hidden />
        Regimen
      </button>
      {on &&
        lanes.map((lane) => {
          const isOn = chosen.has(lane.id);
          return (
            <button
              key={lane.id}
              type="button"
              aria-pressed={isOn}
              onClick={() => {
                const next = isOn
                  ? effective.filter((id) => id !== lane.id)
                  : [...effective, lane.id];
                // Deselecting the last lane means "off", not "on and blank".
                onChange(next.length === 0 ? null : next);
              }}
              title={lane.label}
              className={cn(
                // min-w-0 + truncate are not cosmetic: MeasurementsCard records that a header
                // whose min-content width grew made the WHOLE person page scroll sideways at
                // 390px, because it widened the page's grid track.
                "max-w-[10rem] truncate rounded-full border px-2 py-0.5 text-xs",
                isOn
                  ? "border-primary/60 bg-primary/5 text-foreground"
                  : "border-border text-muted-foreground",
              )}
            >
              {lane.label}
            </button>
          );
        })}
    </div>
  );
}
