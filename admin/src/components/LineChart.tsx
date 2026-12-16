export interface LineChartProps {
  values: number[];
  labels?: string[];
  unit?: string;
  height?: number;
  xLabel: string;
  yLabel: string;
  summary?: string;
}

const tick = (n: number) => n.toLocaleString(undefined, { maximumFractionDigits: 1 });

/** Dependency-free SVG line chart with titled axes (so it stays legible + accessible). */
export function LineChart({ values, labels, unit = "", height = 132, xLabel, yLabel, summary }: LineChartProps) {
  const w = 520;
  const h = height;
  const pad = { l: 56, r: 8, t: 10, b: 30 };
  if (values.length < 2) {
    return <div className="py-8 text-center text-sm text-muted-foreground">Not enough data yet.</div>;
  }
  const max = Math.max(...values, 0);
  const min = Math.min(...values, 0);
  const span = max - min || 1;
  const x = (i: number) => pad.l + (i / (values.length - 1)) * (w - pad.l - pad.r);
  const y = (v: number) => pad.t + (1 - (v - min) / span) * (h - pad.t - pad.b);
  const pts = values.map((v, i) => `${x(i)},${y(v)}`).join(" ");
  const last = values[values.length - 1];
  const plotMidY = (pad.t + h - pad.b) / 2;
  return (
    <svg
      viewBox={`0 0 ${w} ${h}`}
      className="w-full"
      role="img"
      aria-label={summary ?? `Line chart of ${yLabel} by ${xLabel}, latest ${tick(last)}${unit && ` ${unit}`}`}
    >
      <line x1={pad.l} y1={pad.t} x2={pad.l} y2={h - pad.b} className="stroke-border" />
      <line x1={pad.l} y1={h - pad.b} x2={w - pad.r} y2={h - pad.b} className="stroke-border" />
      <text x={pad.l - 6} y={pad.t + 8} textAnchor="end" className="fill-muted-foreground text-[9px]">
        {tick(max)}
      </text>
      <text x={pad.l - 6} y={h - pad.b} textAnchor="end" className="fill-muted-foreground text-[9px]">
        {tick(min)}
      </text>
      <polyline points={pts} fill="none" className="stroke-primary" strokeWidth={1.5} />
      <circle cx={x(values.length - 1)} cy={y(last)} r={2.5} className="fill-primary" />
      {labels && labels.length === values.length && (
        <>
          <text x={pad.l} y={h - 19} className="fill-muted-foreground text-[9px]">
            {labels[0]}
          </text>
          <text x={w - pad.r} y={h - 19} textAnchor="end" className="fill-muted-foreground text-[9px]">
            {labels[labels.length - 1]}
          </text>
        </>
      )}
      <text
        x={(pad.l + w - pad.r) / 2}
        y={h - 4}
        textAnchor="middle"
        className="fill-muted-foreground text-[9px] font-medium"
      >
        {xLabel}
      </text>
      <text
        x={8}
        y={plotMidY}
        transform={`rotate(-90 8 ${plotMidY})`}
        textAnchor="middle"
        className="fill-muted-foreground text-[9px] font-medium"
      >
        {yLabel}
      </text>
    </svg>
  );
}
