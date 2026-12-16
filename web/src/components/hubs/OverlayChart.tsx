import { useFormatPreferences } from "@/lib/formatPreferences";
import { useLayoutEffect, useMemo, useRef, useState } from "react";
import { axisLeftPad, formatTick, niceTicks, tickDecimals } from "@/lib/chartAxis";
import { MARKER_LABELS, seriesAxisTitle, seriesCaptions, splitAtGaps } from "@/lib/hubChart";
import { omittedSeriesLine } from "@/lib/hubs";
import type { SeriesData, SeriesPayload } from "@/lib/hubTypes";
import { grainLabel, type Grain } from "@/lib/rollup";
import { cn, formatDate } from "@/lib/utils";

const H = 240;
const PAD_TOP = 12;
const PAD_BOTTOM = 44;
const DAY_MS = 86_400_000;
/** Series tones, in order (the app's tokens — they carry their own dark-mode values). */
const TONES = ["text-primary", "text-ochre", "text-plum", "text-clay"] as const;

type Point = SeriesPayload["points"][number];
interface Axis {
  lo: number;
  hi: number;
  ticks: number[];
  labels: string[];
  title: string;
}

function axisFor(series: SeriesPayload[]): Axis | null {
  const values: number[] = [];
  for (const s of series) {
    for (const p of s.points) {
      for (const v of [p.v, p.lo, p.hi]) if (v != null) values.push(v);
    }
  }
  if (values.length === 0) return null;
  let lo = Math.min(...values);
  let hi = Math.max(...values);
  if (lo === hi) {
    lo -= 1;
    hi += 1;
  }
  const ticks = niceTicks(lo, hi, 4);
  const dec = tickDecimals(ticks);
  return {
    lo: Math.min(lo, ticks[0]),
    hi: Math.max(hi, ticks[ticks.length - 1]),
    ticks,
    labels: ticks.map((t) => formatTick(t, dec)),
    title: seriesAxisTitle(series),
  };
}

/**
 * Up to four series on ONE time axis, each on a titled left or right axis. A
 * bucketed series draws its exact min–max band, BROKEN where buckets are missing (never a
 * ribbon across a period nobody recorded); markers are dashed verticals named in the legend.
 * PURE — the viewer and the share page render it.
 */
export function OverlayChart({
  data,
  windowStartMs,
  windowEndMs,
  description,
}: {
  data: SeriesData;
  windowStartMs: number;
  windowEndMs: number;
  description: string;
}) {
  useFormatPreferences();
  const wrap = useRef<HTMLDivElement>(null);
  const [W, setW] = useState(600);
  useLayoutEffect(() => {
    const el = wrap.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(([entry]) => {
      if (entry && entry.contentRect.width > 0) setW(Math.round(entry.contentRect.width));
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const series = data.series.slice(0, 4);
  const markers = data.markers ?? [];
  const left = useMemo(() => axisFor(series.filter((s) => s.axis !== "right")), [series]);
  const right = useMemo(() => axisFor(series.filter((s) => s.axis === "right")), [series]);
  const padL = left ? axisLeftPad(left.labels, true) : 16;
  const padR = right ? axisLeftPad(right.labels, true) : 16;
  const x0 = windowStartMs;
  const x1 = Math.max(windowEndMs, windowStartMs + 1);
  const x = (ms: number) => padL + ((ms - x0) / (x1 - x0)) * (W - padL - padR);
  const y = (v: number, axis: Axis) => PAD_TOP + (1 - (v - axis.lo) / (axis.hi - axis.lo)) * (H - PAD_TOP - PAD_BOTTOM);
  const xTicks = [0, 1 / 3, 2 / 3, 1].map((f) => x0 + f * (x1 - x0));
  const windowDays = Math.max(1, Math.round((x1 - x0) / DAY_MS));
  const markerKinds = [...new Set(markers.map((m) => m.kind))];

  return (
    <div ref={wrap} className="w-full">
      <svg width={W} height={H} role="img" aria-label={description} className="block overflow-visible text-[10px]">
        {/* Y axes: ticks + rotated titles. */}
        {left && (
          <g className="fill-muted-foreground">
            {left.ticks.map((t, i) => (
              <text key={`l${t}`} x={padL - 6} y={y(t, left)} textAnchor="end" dominantBaseline="middle">
                {left.labels[i]}
              </text>
            ))}
            <text transform={`translate(10 ${(H - PAD_BOTTOM) / 2}) rotate(-90)`} textAnchor="middle">
              {left.title}
            </text>
          </g>
        )}
        {right && (
          <g className="fill-muted-foreground">
            {right.ticks.map((t, i) => (
              <text key={`r${t}`} x={W - padR + 6} y={y(t, right)} dominantBaseline="middle">
                {right.labels[i]}
              </text>
            ))}
            <text transform={`translate(${W - 6} ${(H - PAD_BOTTOM) / 2}) rotate(90)`} textAnchor="middle">
              {right.title}
            </text>
          </g>
        )}
        {/* X axis: dates + title. */}
        <line x1={padL} x2={W - padR} y1={H - PAD_BOTTOM} y2={H - PAD_BOTTOM} className="stroke-border" />
        {xTicks.map((ms, i) => (
          <text
            key={ms}
            x={x(ms)}
            y={H - PAD_BOTTOM + 14}
            textAnchor={i === 0 ? "start" : i === xTicks.length - 1 ? "end" : "middle"}
            className="fill-muted-foreground"
          >
            {formatDate(ms, { month: "short", day: "numeric" })}
          </text>
        ))}
        <text x={(padL + W - padR) / 2} y={H - 6} textAnchor="middle" className="fill-muted-foreground">
          Date
        </text>
        {/* Markers. */}
        {markers.map((m, i) => {
          const at = Date.parse(m.at);
          if (at < x0 || at > x1) return null;
          return (
            <line
              key={`m${i}`}
              x1={x(at)}
              x2={x(at)}
              y1={PAD_TOP}
              y2={H - PAD_BOTTOM}
              strokeDasharray="3 3"
              className="stroke-muted-foreground"
            >
              <title>{m.label ?? MARKER_LABELS[m.kind] ?? m.kind}</title>
            </line>
          );
        })}
        {/* Series: band per run, line per run, dots when sparse. */}
        {series.map((s, si) => {
          const axis = s.axis === "right" ? right : left;
          if (!axis) return null;
          const pts = s.points.filter((p): p is Point & { v: number } => p.v != null);
          const runs = splitAtGaps(pts, s.grain);
          const banded = s.grain !== "raw" && !s.cumulative;
          return (
            <g key={si} className={TONES[si]}>
              {banded &&
                runs.map((run, ri) => {
                  const withBand = run.filter((p) => p.lo != null && p.hi != null);
                  if (withBand.length === 0) return null;
                  if (withBand.length === 1) {
                    const p = withBand[0];
                    return <line key={`b${ri}`} data-band={si} x1={x(Date.parse(p.t))} x2={x(Date.parse(p.t))} y1={y(p.lo as number, axis)} y2={y(p.hi as number, axis)} stroke="currentColor" strokeWidth={2} strokeOpacity={0.4} />;
                  }
                  const top = withBand.map((p) => `${x(Date.parse(p.t))},${y(p.hi as number, axis)}`);
                  const bottom = [...withBand].reverse().map((p) => `${x(Date.parse(p.t))},${y(p.lo as number, axis)}`);
                  return (
                    <polygon
                      key={`b${ri}`}
                      data-band={si}
                      points={[...top, ...bottom].join(" ")}
                      fill="currentColor"
                      fillOpacity={0.15}
                    />
                  );
                })}
              {runs.map((run, ri) => (
                <path
                  key={`l${ri}`}
                  d={run.map((p, i) => `${i ? "L" : "M"}${x(Date.parse(p.t))},${y(p.v, axis)}`).join(" ")}
                  fill="none"
                  stroke="currentColor"
                  strokeWidth={1.75}
                />
              ))}
              {(pts.length <= 60 ? pts : runs.filter((run) => run.length === 1).flat()).map((p, i) => (
                <circle key={i} cx={x(Date.parse(p.t))} cy={y(p.v, axis)} r={2.5} fill="currentColor" />
              ))}
            </g>
          );
        })}
      </svg>
      <ul className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
        {series.map((s, si) => (
          <li key={si} className="flex items-center gap-1.5">
            <span className={cn("inline-block size-2.5 rounded-full bg-current", TONES[si])} aria-hidden />
            <span className="font-medium text-foreground">{s.label}</span>
            {s.unit ? ` (${s.unit})` : ""}
            {" · "}
            {s.grain === "raw" ? "readings" : grainLabel(s.grain as Grain)}
            {s.axis === "right" ? " · right axis" : ""}
          </li>
        ))}
        {markerKinds.map((k) => (
          <li key={k} className="flex items-center gap-1.5">
            <span className="inline-block h-3 border-l border-dashed border-muted-foreground" aria-hidden />
            {MARKER_LABELS[k] ?? k}
          </li>
        ))}
      </ul>
      {seriesCaptions(series, windowDays).map((c) => (
        <p key={c} className="mt-1 text-xs text-muted-foreground">
          {c}
        </p>
      ))}
      {/* a series left out in-app (e.g. a journal you can't read) says so — never a
          silently missing line. Empty in egress mode by contract. */}
      {(data.omitted ?? []).map((o) => (
        <p key={o.label} className="mt-1 text-xs text-muted-foreground">
          {omittedSeriesLine(o)}
        </p>
      ))}
    </div>
  );
}
