/**
 * Y-axis ticks for the shared measurement chart.
 *
 * The chart used to draw exactly three ticks at 0, 0.5 and 1 of the data range, rounded to
 * one decimal. Two things fell out of that:
 *
 * * **Fractional counts.** A step chart's ticks read "14304.4 steps" — a fraction of a
 *   discrete thing. The tick values were `max`, `max/2`, `min`, which are almost never round
 *   numbers.
 * * **A collision.** Labels are right-anchored six pixels inside a FIXED 48px left pad, so a
 *   five-digit label (steps, calories, screen time) spans back past the rotated axis title
 *   and overlaps it — measured at x≈4–42 against a title at x≈1–14.
 *
 * So: generate ticks on 1/2/5×10ⁿ steps, respect the metric's precision, and let the caller
 * size its left pad from the widest label it will actually render.
 *
 * TWIN: Android `MeasurementChart`, iOS `UI/MeasurementChart.swift`.
 */

import { addDaysIso, isoDateInZone, zonedIso } from "@/lib/utils";

/** Each day of a window of at most eight days as its noon and "S 27"; empty for a longer one.
 *  TWIN: Android `weekOfDayNames` (ui/PersonScreen.kt), iOS `weekOfDayNames`. */
export function weekOfDayNames(fromMs: number, toMs: number, zone: string): { noon: number; name: string }[] {
  const last = isoDateInZone(toMs, zone);
  let day = isoDateInZone(fromMs, zone);
  const out: { noon: number; name: string }[] = [];
  while (day && last && day <= last) {
    if (out.length === 8) return [];
    const weekday = "SMTWTFS"[new Date(`${day}T00:00:00Z`).getUTCDay()];
    out.push({ noon: Date.parse(zonedIso(day, "12:00", zone)), name: `${weekday} ${day.slice(8).replace(/^0/, "")}` });
    day = addDaysIso(day, 1);
  }
  // A zoomed window can start or end part-way through a day.
  return out.filter((d) => d.noon >= fromMs && d.noon <= toMs);
}

/** The "nice" step at or above `raw`, on the 1/2/5×10ⁿ ladder. */
function niceStep(raw: number): number {
  if (!(raw > 0) || !Number.isFinite(raw)) return 1;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const norm = raw / mag;
  const step = norm <= 1 ? 1 : norm <= 2 ? 2 : norm <= 5 ? 5 : 10;
  return step * mag;
}

/**
 * Tick values spanning [min, max] on round numbers.
 *
 * `integer` forces a whole-number step, so a count metric never gets a fractional tick.
 * Returns at least two ticks; a flat series (min === max) gets a single tick at its value,
 * which the caller renders as a centred line rather than a degenerate axis.
 */
export function niceTicks(
  min: number,
  max: number,
  target = 4,
  integer = false,
): number[] {
  if (!Number.isFinite(min) || !Number.isFinite(max)) return [];
  if (min === max) return [min];
  if (min > max) [min, max] = [max, min];

  let step = niceStep((max - min) / Math.max(1, target - 1));
  if (integer) step = Math.max(1, Math.round(step));
  const first = Math.ceil(min / step) * step;
  const out: number[] = [];
  // Guard the loop independently of floating-point accumulation.
  for (let i = 0, v = first; v <= max + step * 1e-9 && i < 64; i++, v = first + step * i) {
    // Re-derive from `first + step*i` rather than accumulating, so 0.1 steps don't drift.
    out.push(Math.abs(v) < step * 1e-9 ? 0 : v);
  }
  // A range narrower than one step can produce 0 or 1 ticks — fall back to the extremes so
  // the axis is still readable.
  if (out.length < 2) return [min, max];
  return out;
}

/** Decimal places a tick set needs so no two labels render identically. */
export function tickDecimals(ticks: number[]): number {
  if (ticks.length < 2) return ticks.some((t) => !Number.isInteger(t)) ? 1 : 0;
  const step = Math.abs(ticks[1] - ticks[0]);
  if (step === 0) return 0;
  if (Number.isInteger(step) && ticks.every((t) => Number.isInteger(t))) return 0;
  // enough places to distinguish one step
  return Math.min(4, Math.max(0, Math.ceil(-Math.log10(step)) + 1));
}

/** Format a tick with thousands separators and the right precision. */
export function formatTick(value: number, decimals: number): string {
  return value.toLocaleString(undefined, {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  });
}

/**
 * The left padding an axis needs so its widest tick label clears the rotated axis title.
 *
 * Approximates text width at the chart's 10px font (~0.62em per character for tabular
 * digits), then adds the title's own column and the 6px gap the labels sit off the axis.
 * Approximate is fine and deliberate: too wide costs a few pixels of plot, too narrow
 * overlaps — so it rounds up.
 */
export function axisLeftPad(labels: string[], hasTitle: boolean, min = 32): number {
  const widest = labels.reduce((w, l) => Math.max(w, l.length), 0);
  const text = Math.ceil(widest * 6.2);
  return Math.max(min, text + 8 + (hasTitle ? 14 : 0));
}
