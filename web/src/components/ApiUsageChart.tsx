import { useId } from "react";
import { axisLeftPad, niceTicks } from "@/lib/chartAxis";
import { apiUsageSummary } from "@/lib/apiUsage";
import type { Schemas } from "@/lib/schema";
import { formatDate } from "@/lib/utils";

export function ApiUsageChart({ points }: { points: Schemas["ApiUsageOut"]["points"] }) {
  const id = useId();
  const requests = points.reduce((n, p) => n + p.requests, 0);
  const errors = points.reduce((n, p) => n + p.errors, 0);
  const max = Math.max(1, ...points.map((p) => p.requests));
  const ticks = niceTicks(0, max, 4, true);
  const left = axisLeftPad(ticks.map(String), true);
  const width = 560, height = 240, top = 16, bottom = 64;
  const plotWidth = width - left - 16, plotHeight = height - top - bottom;
  const domain = Math.max(max, ...ticks);
  const y = (n: number) => top + plotHeight * (1 - n / domain);
  const slot = plotWidth / Math.max(1, points.length);
  return <div className="min-w-0 space-y-3">
    <p className="text-sm">{apiUsageSummary(requests, errors)}</p>
    {requests > 0 && <svg viewBox={`0 0 ${width} ${height}`} className="w-full text-muted-foreground" role="img" aria-label="Requests per day" aria-describedby={`${id}-description`}>
      <title>Requests per day</title>
      <desc id={`${id}-description`}>Daily request counts. Exact request and error totals are in the Daily API usage table.</desc>
      {ticks.map((tick) => <g key={tick}>
        <line x1={left} x2={width - 16} y1={y(tick)} y2={y(tick)} stroke="currentColor" opacity="0.2" />
        <text data-y-tick={tick} x={left - 6} y={y(tick) + 3} textAnchor="end" fontSize="10" fill="currentColor">{tick}</text>
      </g>)}
      {points.map((p, i) => <g key={p.day}>
        <rect data-requests={p.requests} x={left + slot * i + slot * 0.2} y={y(p.requests)} width={slot * 0.6} height={y(0) - y(p.requests)} fill="hsl(var(--primary))" />
        {(points.length <= 4 || i === 0 || i === points.length - 1) && <text x={left + slot * (i + 0.5)} y={height - bottom + 18} textAnchor="middle" fontSize="10" fill="currentColor">{formatDate(p.day)}</text>}
      </g>)}
      <text x="12" y={top + plotHeight / 2} transform={`rotate(-90 12 ${top + plotHeight / 2})`} textAnchor="middle" fontSize="11" fill="currentColor">Requests per day</text>
      <text x={left + plotWidth / 2} y={height - 8} textAnchor="middle" fontSize="11" fill="currentColor">Date</text>
    </svg>}
    <div className="overflow-x-auto">
      <table aria-label="Daily API usage" className="w-full text-left text-xs tabular-nums">
        <thead><tr><th scope="col">Date</th><th scope="col">Requests</th><th scope="col">Errors</th></tr></thead>
        <tbody>{points.map((p) => <tr key={p.day}><td>{formatDate(p.day)}</td><td>{p.requests}</td><td>{p.errors}</td></tr>)}</tbody>
      </table>
    </div>
  </div>;
}
