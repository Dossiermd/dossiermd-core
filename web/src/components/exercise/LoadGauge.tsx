import { cn } from "@/lib/utils";

/**
 * Acute:chronic training-load gauge — the clinical "should I push today?" readout.
 *
 * Renders the load ratio on a track with the **0.8–1.3 optimal reference band** shaded and a
 * marker at the current value, plus a plain-language status word (Easy / Productive / Ramping /
 * Spike). Data comes from `workouts.acwr()` (`{ ratio, building }`); the status breakpoints match
 * `acwrLabel`. Presentational only — the ONE gauge component reused across every Exercise view
 * (`tone="dark"` for the ink hero band).
 *
 * Android twin: mirror this in `ui/ExerciseScreen.kt` when the redesign lands there (tracked
 * as an issue).
 */
export function LoadGauge({
  ratio,
  building,
  tone = "light",
  className,
}: {
  ratio: number | null;
  building: boolean;
  tone?: "light" | "dark";
  className?: string;
}) {
  const dark = tone === "dark";
  // A known ratio only exists once the 4-week baseline is established.
  const r = building || ratio == null ? null : ratio;
  // Map the ratio onto a 0.5–1.8 domain → 0..100%, clamped so the marker stays on the track.
  const pct = r == null ? 30.8 : Math.min(98, Math.max(2, ((r - 0.5) / 1.3) * 100));
  const status =
    r == null
      ? "Baseline"
      : r < 0.8
        ? "Easy"
        : r <= 1.3
          ? "Productive"
          : r <= 1.5
            ? "Ramping"
            : "Spike";
  const tint =
    r == null || (r >= 0.8 && r <= 1.3) ? "text-sage" : r > 1.5 ? "text-clay" : "text-ochre";

  return (
    <div
      className={cn("min-w-[220px]", className)}
      role="img"
      aria-label={
        r != null
          ? `This week's training load is ${r.toFixed(2)} times your 4-week average — ${status}. Optimal band 0.8 to 1.3.`
          : "Training load: building your baseline"
      }
    >
      <div className="mb-2 flex items-baseline justify-between gap-3">
        <span
          className={cn(
            "text-[11px] font-bold uppercase tracking-[0.08em]",
            dark ? "text-white/60" : "text-muted-foreground",
          )}
        >
          Load vs 4-week average
        </span>
        <span
          className={cn("text-[13px] font-semibold tabular-nums", dark && "text-white")}
        >
          {r != null ? (
            <>
              {r.toFixed(2)} · <span className={tint}>{status}</span>
            </>
          ) : (
            <span className={tint}>Building baseline</span>
          )}
        </span>
      </div>
      <div className={cn("relative h-2.5 rounded-full", dark ? "bg-white/10" : "bg-muted")}>
        <div
          aria-hidden
          className={cn(
            "absolute inset-y-0 rounded-full",
            dark ? "bg-[hsl(var(--sage)/0.3)]" : "bg-sage-tint",
          )}
          style={{ left: "23%", right: "38.5%" }}
        />
        <div
          aria-hidden
          className={cn(
            "absolute top-1/2 size-3.5 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 shadow",
            dark
              ? "border-[hsl(38_22%_11%)]"
              : "border-card",
            "bg-current",
            tint,
          )}
          style={{ left: `${pct}%` }}
        />
      </div>
      <div
        aria-hidden
        className={cn(
          "relative mt-1.5 h-3.5 text-[10px] tabular-nums",
          dark ? "text-white/45" : "text-muted-foreground",
        )}
      >
        <span className="absolute -translate-x-1/2" style={{ left: "23%" }}>
          0.8
        </span>
        <span className="absolute -translate-x-1/2" style={{ left: "61.5%" }}>
          1.3
        </span>
      </div>
    </div>
  );
}
