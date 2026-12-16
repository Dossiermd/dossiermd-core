import { useId, useLayoutEffect, useRef, useState } from "react";
import { axisLeftPad, formatTick, niceTicks, tickDecimals } from "@/lib/chartAxis";
import { CORRELATION_CAPTION, correlationStrengthLabel, HubCopy, lagSentence, roundHalfAway } from "@/lib/hubs";
import type { CorrelationData } from "@/lib/hubTypes";

const H = 260;
const PAD_TOP = 12;
const PAD_RIGHT = 16;
const PAD_BOTTOM = 44;

function scale(values: number[]) {
  let lo = Math.min(...values);
  let hi = Math.max(...values);
  if (lo === hi) {
    lo -= 1;
    hi += 1;
  }
  const ticks = niceTicks(lo, hi, 4);
  const dec = tickDecimals(ticks);
  return { lo: Math.min(lo, ticks[0]), hi: Math.max(hi, ticks[ticks.length - 1]), ticks, labels: ticks.map((t) => formatTick(t, dec)) };
}

/**
 * A correlation tile: one dot per PAIRED day, the fitted line when the server sent
 * one, and — always — r, its 95% CI, n, the day basis and the fixed caption. Wording comes from
 * `correlationStrengthLabel`, never a causal phrase. PURE.
 */
export function ScatterChart({ data, description }: { data: CorrelationData; description: string }) {
  const wrap = useRef<HTMLDivElement>(null);
  // Several scatter tiles can share a page: the clip id must be unique per instance.
  const clipId = useId();
  const [W, setW] = useState(520);
  useLayoutEffect(() => {
    const el = wrap.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(([entry]) => {
      if (entry && entry.contentRect.width > 0) setW(Math.round(entry.contentRect.width));
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const pts = data.points;
  const xs = scale(pts.length ? pts.map((p) => p.x) : [0, 1]);
  const ys = scale(pts.length ? pts.map((p) => p.y) : [0, 1]);
  const padL = axisLeftPad(ys.labels, true);
  const px = (v: number) => padL + ((v - xs.lo) / (xs.hi - xs.lo)) * (W - padL - PAD_RIGHT);
  const py = (v: number) => PAD_TOP + (1 - (v - ys.lo) / (ys.hi - ys.lo)) * (H - PAD_TOP - PAD_BOTTOM);
  const xTitle = data.x_unit ? `${data.x_label} (${data.x_unit})` : data.x_label;
  const yName = data.lag_days === 1 ? `Next day's ${data.y_label}` : data.y_label;
  const yTitle = data.y_unit ? `${yName} (${data.y_unit})` : yName;
  const fit =
    data.slope != null && data.intercept != null
      ? { x1: xs.lo, y1: data.intercept + data.slope * xs.lo, x2: xs.hi, y2: data.intercept + data.slope * xs.hi }
      : null;
  const two = (v: number) => roundHalfAway(v, 2).toFixed(2); // T5 rounding, same as the aria-label
  const ci = data.ci_low != null && data.ci_high != null ? ` (95% CI ${two(data.ci_low)} to ${two(data.ci_high)})` : "";

  return (
    <div ref={wrap} className="w-full">
      <svg width={W} height={H} role="img" aria-label={description} className="block text-[10px]">
        <defs>
          <clipPath id={clipId}>
            <rect x={padL} y={PAD_TOP} width={W - padL - PAD_RIGHT} height={H - PAD_TOP - PAD_BOTTOM} />
          </clipPath>
        </defs>
        <g className="fill-muted-foreground">
          {ys.ticks.map((t, i) => (
            <text key={`y${t}`} x={padL - 6} y={py(t)} textAnchor="end" dominantBaseline="middle">
              {ys.labels[i]}
            </text>
          ))}
          {xs.ticks.map((t, i) => (
            <text key={`x${t}`} x={px(t)} y={H - PAD_BOTTOM + 14} textAnchor="middle">
              {xs.labels[i]}
            </text>
          ))}
          <text transform={`translate(10 ${(H - PAD_BOTTOM) / 2}) rotate(-90)`} textAnchor="middle">
            {yTitle}
          </text>
          <text x={(padL + W - PAD_RIGHT) / 2} y={H - 6} textAnchor="middle">
            {xTitle}
          </text>
        </g>
        <line x1={padL} x2={W - PAD_RIGHT} y1={H - PAD_BOTTOM} y2={H - PAD_BOTTOM} className="stroke-border" />
        <line x1={padL} x2={padL} y1={PAD_TOP} y2={H - PAD_BOTTOM} className="stroke-border" />
        <g className="text-primary">
          {pts.map((p) => (
            <circle key={p.day} cx={px(p.x)} cy={py(p.y)} r={3} fill="currentColor" fillOpacity={0.6} />
          ))}
          {fit && (
            <line
              data-fit
              clipPath={`url(#${clipId})`}
              x1={px(fit.x1)}
              y1={py(fit.y1)}
              x2={px(fit.x2)}
              y2={py(fit.y2)}
              stroke="currentColor"
              strokeWidth={1.5}
            />
          )}
        </g>
      </svg>
      <p className="mt-2 text-sm font-medium">
        {correlationStrengthLabel(data.strength, data.direction, data.likely_chance)}
      </p>
      <p className="text-xs text-muted-foreground">
        {data.r != null ? `r = ${roundHalfAway(data.r, 2).toFixed(2)}${ci} · ` : ""}
        {data.n} paired {data.n === 1 ? "day" : "days"}
      </p>
      <p className="text-xs text-muted-foreground">
        {data.day_basis === "local" ? HubCopy.dayBasisLocal : HubCopy.dayBasisUtc}
        {data.lag_days === 1 ? ` ${lagSentence(data.y_label.toLowerCase())}` : ""}
      </p>
      <p className="mt-1 text-xs text-muted-foreground">{CORRELATION_CAPTION}</p>
    </div>
  );
}
