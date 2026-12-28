/**
 * One shared time-range model for every chart/analytics window selector — so the
 * glucose chart, sleep, nutrition, exercise, measurements, etc. all offer the SAME
 * presets (7D / 14D / 30D / 90D / 1Y / All) plus a custom date range. Mirrors the
 * presets baked into MeasurementChart. The Android twin is `ui/TimeRange.kt`.
 */
import { effectiveTimeZone, isoDateInZone, localDaysAgo, today, zonedIso } from "@/lib/utils";

export interface TimeRangeSel {
  preset: string; // "7d" | "14d" | "30d" | "90d" | "1y" | "all" | "custom"
  start?: string; // YYYY-MM-DD, only for preset === "custom"
  end?: string;
}

export const TIME_RANGE_PRESETS: { key: string; label: string; days: number | null }[] = [
  { key: "7d", label: "7D", days: 7 },
  { key: "14d", label: "14D", days: 14 },
  { key: "30d", label: "30D", days: 30 },
  { key: "90d", label: "90D", days: 90 },
  { key: "1y", label: "1Y", days: 365 },
  { key: "all", label: "All", days: null },
];

export const DEFAULT_RANGE: TimeRangeSel = { preset: "30d" };

const DAY = 86_400_000;

/** The instant an account day begins. */
export function dayStartMs(day: string): number {
  return Date.parse(zonedIso(day, "00:00", effectiveTimeZone()));
}

/** The last instant of an account day (no next-day string: 9999-12-31 has none). */
export function dayEndMs(day: string): number {
  return Date.parse(zonedIso(day, "23:59", effectiveTimeZone())) + 59_999;
}

/** Resolve a selection to `[start, end]` epoch ms, a custom range as whole account days; `start === null` means all-time. */
export function rangeBounds(sel: TimeRangeSel, now: number = Date.now()): {
  start: number | null;
  end: number;
} {
  if (sel.preset === "custom" && sel.start && sel.end) {
    if (!validMeasurementRange(sel)) return { start: Number.NaN, end: Number.NaN };
    const [first, last] = sel.start <= sel.end ? [sel.start, sel.end] : [sel.end, sel.start];
    return { start: dayStartMs(first), end: dayEndMs(last) };
  }
  const p = TIME_RANGE_PRESETS.find((x) => x.key === sel.preset);
  if (p?.days != null) return { start: now - p.days * DAY, end: now };
  return { start: null, end: now }; // "all"
}

/** Is an instant within the selected range? */
export function inRange(ms: number, sel: TimeRangeSel, now: number = Date.now()): boolean {
  const { start, end } = rangeBounds(sel, now);
  return (start == null || ms >= start) && ms <= end;
}

/** Is a whole day (a night, a collection date) within the selected range? Twins: `inRange` in Android and iOS TimeRange. */
export function dayInRange(day: string, sel: TimeRangeSel): boolean {
  const days = TIME_RANGE_PRESETS.find((x) => x.key === sel.preset)?.days;
  if (days == null) return inRange(dayStartMs(day), sel);
  return day >= localDaysAgo(days) && day <= today();
}

/** The presets a page may auto-fit to, narrowest first. 7D is deliberately absent: auto-fit
 *  only ever WIDENS the 14D default, it never narrows what a person is shown. */
export const AUTO_FIT_PRESETS = ["14d", "30d", "90d", "1y", "all"] as const;

/**
 * The narrowest preset whose window contains the series' newest reading — the window a page
 * opens on, so it never opens on "No readings in this range" over a history that exists (one
 * mood reading 32 days old opened a 14-day window onto nothing). A series logged within the last
 * fortnight keeps the 14D default. `latestMs` null (no readings known) also keeps the default.
 *
 * The boundary is deliberately one day INSIDE the preset (`days - 1`): the fetch floor is a local
 * calendar date the server reads in its own zone, so a reading exactly N days old can land on
 * either side of it — auto-fit must never pick a window whose fetch then misses the reading.
 * Epoch arithmetic only, no time zones, so the twins can't disagree about a boundary.
 *
 * `floor` is the platform's own default window — the narrowest preset auto-fit may return. Web
 * opens at 14D; Android and iOS open at 90D and pass `"90d"`, so auto-fit only ever widens what
 * each platform already shows.
 * TWIN: Android `ui/TimeRange.kt` autoFitPreset, iOS `autoFitPreset`.
 */
export function autoFitPreset(
  latestMs: number | null,
  now: number = Date.now(),
  floor: string = "14d",
): string {
  const from = Math.max(0, AUTO_FIT_PRESETS.indexOf(floor as (typeof AUTO_FIT_PRESETS)[number]));
  if (latestMs == null) return AUTO_FIT_PRESETS[from];
  for (const key of AUTO_FIT_PRESETS.slice(from)) {
    const days = TIME_RANGE_PRESETS.find((p) => p.key === key)?.days;
    if (days == null) return key; // "all" always contains it
    if (latestMs >= now - (days - 1) * DAY) return key;
  }
  return "all";
}

/** "in the last 30 days" / "in the last year" / "in this date range" — how an empty-window
 *  message names the window it looked in. TWIN: Android/iOS `windowPhrase`. */
export function windowPhrase(sel: TimeRangeSel): string {
  if (sel.preset === "custom") return "in this date range";
  if (sel.preset === "1y") return "in the last year";
  const days = TIME_RANGE_PRESETS.find((p) => p.key === sel.preset)?.days;
  return days == null ? "on record" : `in the last ${days} days`;
}

/** The button that jumps an empty window to one holding readings: "Show 90 days", "Show 1 year",
 *  "Show all". TWIN: Android/iOS `showWindowLabel`. */
export function showWindowLabel(preset: string): string {
  if (preset === "1y") return "Show 1 year";
  if (preset === "all") return "Show all";
  const days = TIME_RANGE_PRESETS.find((p) => p.key === preset)?.days;
  return days == null ? "Show all" : `Show ${days} days`;
}

/** Number of days the range covers (for "last N days" fetches); null for all/custom. */
export function rangeDays(sel: TimeRangeSel): number | null {
  if (sel.preset === "custom") return null;
  return TIME_RANGE_PRESETS.find((x) => x.key === sel.preset)?.days ?? null;
}

/**
 * Resolve a selection to server fetch bounds (YYYY-MM-DD) for the windowed list endpoints
 * (measurements/events/sleep/workouts). A preset fetches the last N days; a custom range
 * passes its start/end; "All" fetches from a far-past sentinel (1900-01-01) so the backend's
 * default recent-window doesn't clip it. Passing `start` alone (presets/all) disables the
 * server's default window and fetches [start, latest]. This is what lets 7D/30D/1Y/All show
 * that window's DENSE data instead of one downsampled all-time pull. Android twin: `ui/TimeRange.kt`.
 */
export function rangeFetchBounds(sel: TimeRangeSel): { start: string; end?: string } {
  if (sel.preset === "custom" && sel.start && sel.end) {
    const [start, end] = sel.start <= sel.end ? [sel.start, sel.end] : [sel.end, sel.start];
    return { start, end };
  }
  const days = TIME_RANGE_PRESETS.find((x) => x.key === sel.preset)?.days;
  if (days != null) return { start: localDaysAgo(days) };
  return { start: "1900-01-01" }; // "all"
}

/** Measurement-only half-open UTC interval. TWIN: Android ui/TimeRange.kt ↔ iOS UI/TimeRange.swift. */
export interface MeasurementWindow {
  start: string;
  end: string;
  tz: string;
  startDate: string;
  endDate: string;
  startMs: number;
  endExclusiveMs: number;
  calendarDays: number | null;
}

function civilMs(iso: string): number {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(iso)) throw new RangeError("Choose valid measurement dates.");
  const [year, month, day] = iso.split("-").map(Number);
  const d = new Date(0);
  d.setUTCFullYear(year, month - 1, day);
  d.setUTCHours(0, 0, 0, 0);
  if (year < 1 || d.toISOString().slice(0, 10) !== iso) throw new RangeError("Choose valid measurement dates.");
  return d.getTime();
}

function shiftCivil(iso: string, days: number): string {
  const d = new Date(civilMs(iso));
  d.setUTCDate(d.getUTCDate() + days);
  const result = d.toISOString().slice(0, 10);
  civilMs(result);
  return result;
}

/** Custom forms must disable reads while either date is incomplete/invalid. */
export function validMeasurementRange(sel: TimeRangeSel): boolean {
  if (sel.preset !== "custom") return true;
  try { civilMs(sel.start ?? ""); civilMs(sel.end ?? ""); return true; }
  catch { return false; }
}

function measurementDates(startDate: string, endDate: string, tz: string, all = false): MeasurementWindow {
  const start = zonedIso(startDate, "00:00", tz);
  const end = zonedIso(shiftCivil(endDate, 1), "00:00", tz);
  return { start, end, tz, startDate, endDate, startMs: Date.parse(start), endExclusiveMs: Date.parse(end),
    calendarDays: all ? null : (civilMs(endDate) - civilMs(startDate)) / DAY + 1 };
}

export function measurementFetchBounds(sel: TimeRangeSel, tz?: string, now = Date.now()): MeasurementWindow {
  const zone = tz || effectiveTimeZone() || "UTC";
  const endDate = isoDateInZone(now, zone);
  if (endDate == null) throw new RangeError("Choose valid measurement dates.");
  if (sel.preset === "custom") {
    if (!validMeasurementRange(sel)) throw new RangeError("Choose valid measurement dates.");
    const [start, end] = [sel.start!, sel.end!].sort();
    return measurementDates(start, end, zone);
  }
  const days = TIME_RANGE_PRESETS.find(p => p.key === sel.preset)?.days;
  return measurementDates(days == null ? "1900-01-01" : shiftCivil(endDate, -(days - 1)), endDate, zone, days == null);
}

/** No-bound/limit-only probes retain server defaults; aware exact spans are never expanded. */
export function measurementRequestBounds(bounds: {start?: string; end?: string; tz?: string} = {}): {start?: string; end?: string; tz: string} {
  const tz = bounds.tz || effectiveTimeZone() || "UTC";
  // Validate even for a no-bound request.
  isoDateInZone(0, tz); // throws RangeError for an unknown zone
  const resolve = (value: string | undefined, end: boolean) => {
    if (value === undefined) return undefined;
    if (/^\d{4}-\d{2}-\d{2}$/.test(value)) {
      civilMs(value);
      return zonedIso(end ? shiftCivil(value, 1) : value, "00:00", tz);
    }
    if (!/T.*(?:Z|[+-]\d{2}:\d{2})$/i.test(value) || !Number.isFinite(Date.parse(value))) {
      throw new RangeError("Choose measurement timestamps with a time zone.");
    }
    return value;
  };
  return { ...(bounds.start === undefined ? {} : {start: resolve(bounds.start, false)}),
    ...(bounds.end === undefined ? {} : {end: resolve(bounds.end, true)}), tz };
}

export function clampMeasurementWindow(win: MeasurementWindow, maxDays: number): MeasurementWindow {
  const start = shiftCivil(win.endDate, -(maxDays - 1));
  return win.startDate >= start ? win : measurementDates(start, win.endDate, win.tz);
}

export function measurementContains(atMs: number, win: MeasurementWindow): boolean {
  return atMs >= win.startMs && atMs < win.endExclusiveMs;
}

/** /daily remains inclusive UTC dates; partial boundary days must be read raw. */
export function measurementBucketBounds(win: MeasurementWindow): {start: string; end: string} | null {
  if (win.startMs % DAY !== 0 || win.endExclusiveMs % DAY !== 0) return null;
  return {start: win.start.slice(0, 10), end: shiftCivil(win.end.slice(0, 10), -1)};
}
