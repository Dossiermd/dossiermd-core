import { cn } from "@/lib/utils";

/**
 * A small circular adherence gauge (the design's per-regimen ring). `value` is 0–1; the arc
 * fills proportionally and is toned teal ≥80%, ochre ≥50%, clay below. Shows the rounded
 * percentage in the centre. Used on Medications/Supplements rows and the person-page cards.
 */
export function AdherenceRing({
  value,
  size = 52,
  className,
  label,
}: {
  value: number;
  size?: number;
  className?: string;
  label?: string;
}) {
  const pct = Math.max(0, Math.min(1, value));
  const stroke = 6;
  const r = (size - stroke) / 2;
  const c = 2 * Math.PI * r;
  const tone = pct >= 0.8 ? "text-primary" : pct >= 0.5 ? "text-ochre" : "text-clay";
  return (
    <div
      className={cn("relative shrink-0", className)}
      style={{ width: size, height: size }}
      role="img"
      aria-label={label ?? `Adherence ${Math.round(pct * 100)}%`}
    >
      <svg width={size} height={size} className="block -rotate-90">
        <circle
          cx={size / 2}
          cy={size / 2}
          r={r}
          fill="none"
          strokeWidth={stroke}
          className="stroke-muted"
        />
        <circle
          cx={size / 2}
          cy={size / 2}
          r={r}
          fill="none"
          strokeWidth={stroke}
          strokeLinecap="round"
          strokeDasharray={c}
          strokeDashoffset={c * (1 - pct)}
          className={cn("transition-[stroke-dashoffset]", tone)}
          stroke="currentColor"
        />
      </svg>
      <span
        className={cn(
          "absolute inset-0 flex items-center justify-center font-serif font-semibold leading-none tabular-nums",
          tone,
        )}
      >
        {/* Number + % on ONE baseline-aligned line, centred both axes in the ring. */}
        <span className="inline-flex items-baseline" style={{ fontSize: size * 0.26 }}>
          {Math.round(pct * 100)}
          <span className="ml-px" style={{ fontSize: size * 0.15 }}>
            %
          </span>
        </span>
      </span>
    </div>
  );
}
