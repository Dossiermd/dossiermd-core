import { cn } from "@/lib/utils";

/**
 * THE sparkline — a bare trend shape with no axes, for use inline beside a number or a claim.
 *
 * Extracted from MeasurementSparklines (where it was a private helper) so the digest and any
 * future surface draw the same shape rather than each rolling their own — one concept, one
 * component. Purely decorative by contract: it always sits next to text that states the same
 * fact, so it's `aria-hidden` and never the only carrier of information.
 */
/**
 * Bucket-average down to `n` points, spread across the WHOLE series.
 *
 * Taking the trailing N instead (what this did first) is actively misleading on dense data: for
 * a CGM logging every few minutes, the last 24 readings are ~2 hours of noise drawn as if it
 * were the trend the sentence beside it is describing. Averaging within evenly-spaced buckets
 * keeps the shape of the window and damps the jitter.
 */
function downsample(values: number[], n: number): number[] {
  if (values.length <= n) return values;
  const size = values.length / n;
  const out: number[] = [];
  for (let i = 0; i < n; i++) {
    const start = Math.floor(i * size);
    const end = Math.max(start + 1, Math.floor((i + 1) * size));
    const slice = values.slice(start, end);
    out.push(slice.reduce((s, v) => s + v, 0) / slice.length);
  }
  return out;
}

export function Sparkline({
  values,
  tone = "primary",
  band,
  className,
  points = 24,
  area: withArea = true,
}: {
  values: number[];
  /** Colour intent — matches the signal severity so a bad trend doesn't draw in "brand teal". */
  tone?: "primary" | "ochre" | "destructive" | "sage" | "steel";
  /** Optional reference band, shaded behind the line, so "out of range" is visible not just said. */
  band?: { low?: number; high?: number };
  className?: string;
  /** How many trailing points to draw. */
  points?: number;
  /** Shade under the line (default) — off for a bare line on a filled tile. */
  area?: boolean;
}) {
  const pts = downsample(values, points);
  if (pts.length < 2) return <div className={cn("h-8", className)} />;

  const W = 120;
  const H = 32;
  const pad = 6;

  // The drawn extent has to include the band, or an out-of-range line sits off-canvas.
  const lo = Math.min(...pts, band?.low ?? Infinity);
  const hi = Math.max(...pts, band?.high ?? -Infinity);
  const range = hi - lo || 1;

  const y = (v: number) => pad + (1 - (v - lo) / range) * (H - 2 * pad);
  const x = (i: number) => (i / (pts.length - 1)) * W;
  const pt = (v: number, i: number) => `${x(i)} ${y(v)}`;

  const line = pts.map((v, i) => `${i === 0 ? "M" : "L"} ${pt(v, i)}`).join(" ");
  const area = `M ${pt(pts[0], 0)} ${pts.map((v, i) => `L ${pt(v, i)}`).join(" ")} L ${W} ${H} L 0 ${H} Z`;

  const stroke: Record<string, string> = {
    primary: "stroke-primary/70",
    ochre: "stroke-ochre",
    destructive: "stroke-destructive",
    sage: "stroke-sage",
    steel: "stroke-steel",
  };
  const fill: Record<string, string> = {
    primary: "fill-primary/[0.07]",
    ochre: "fill-ochre/[0.10]",
    destructive: "fill-destructive/[0.08]",
    sage: "fill-sage/[0.10]",
    steel: "fill-steel/[0.08]",
  };

  const bandTop = band?.high != null ? y(band.high) : null;
  const bandBottom = band?.low != null ? y(band.low) : null;

  return (
    <svg
      viewBox={`0 0 ${W} ${H}`}
      preserveAspectRatio="none"
      className={cn("h-8 w-full", className)}
      aria-hidden="true"
    >
      {bandTop != null && bandBottom != null && (
        <rect
          x={0}
          y={bandTop}
          width={W}
          height={Math.max(1, bandBottom - bandTop)}
          className="fill-muted-foreground/[0.10]"
        />
      )}
      {withArea && <path d={area} className={cn("stroke-none", fill[tone])} />}
      <path
        d={line}
        className={cn("fill-none", stroke[tone])}
        strokeWidth={withArea ? 1.25 : 1.75}
        strokeLinejoin="round"
        vectorEffect="non-scaling-stroke"
      />
      <circle cx={x(pts.length - 1)} cy={y(pts[pts.length - 1])} r={2} className={cn(fill[tone], stroke[tone])} />
    </svg>
  );
}
