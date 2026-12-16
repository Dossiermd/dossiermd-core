/**
 * The logic lab's own helpers: calendar layout, the inputs it hands to the web functions, and
 * how it prints a call and its result. Nothing here decides a product rule. Every verdict the
 * lab shows comes from web/src/lib, imported by source.
 */
import type { ResolvedRange } from "@/lib/measurementSummary";
import { formatClock, formatDate, resolveFormatContext, type FormatContext, type TimeStyle } from "@/lib/utils";

export const REPO = "https://github.com/Dossiermd/dossiermd-core/blob/main/";
export const sourceUrl = (path: string): string => REPO + path;

// --- civil dates -----------------------------------------------------------------------------
// ISO dates are moved at UTC noon, so no time zone or daylight-saving change can shift a day.

const DAY_MS = 86_400_000;
const noon = (iso: string) => Date.parse(`${iso}T12:00:00Z`);

export function addDays(iso: string, n: number): string {
  return new Date(noon(iso) + n * DAY_MS).toISOString().slice(0, 10);
}

/** Whole days from `from` to `to` (negative when `to` is earlier). */
export function daysBetween(from: string, to: string): number {
  return Math.round((noon(to) - noon(from)) / DAY_MS);
}

/** Monday on or before `iso`. */
export function mondayOf(iso: string): string {
  const weekday = (new Date(noon(iso)).getUTCDay() + 6) % 7; // Mon = 0
  return addDays(iso, -weekday);
}

export function isIsoDate(value: string): boolean {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
  const t = Date.parse(`${value}T00:00:00Z`);
  return Number.isFinite(t) && new Date(t).toISOString().slice(0, 10) === value;
}

/** `count` rows of seven dates, Monday first, starting at `monday`. */
export function weeksFrom(monday: string, count: number): string[][] {
  return Array.from({ length: count }, (_, w) => Array.from({ length: 7 }, (_, d) => addDays(monday, w * 7 + d)));
}

/** "2023-03" → the month's rows, Monday first; days outside the month are null. */
export function monthWeeks(month: string): (string | null)[][] {
  const first = `${month}-01`;
  const last = lastOfMonth(month);
  const rows: (string | null)[][] = [];
  for (let monday = mondayOf(first); monday <= last; monday = addDays(monday, 7)) {
    rows.push(Array.from({ length: 7 }, (_, d) => {
      const iso = addDays(monday, d);
      return iso >= first && iso <= last ? iso : null;
    }));
  }
  return rows;
}

export function lastOfMonth(month: string): string {
  const [y, m] = month.split("-").map(Number);
  return new Date(Date.UTC(y, m, 0, 12)).toISOString().slice(0, 10);
}

export function shiftMonth(month: string, n: number): string {
  const [y, m] = month.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1 + n, 1, 12)).toISOString().slice(0, 7);
}

// --- display ---------------------------------------------------------------------------------
// The lab formats dates and times with the app's own formatters and a fixed account, so every
// reader sees the same text: country United Kingdom (day-month-year), time zone UTC. Only the
// clock style is the reader's choice.

export function labFormat(timeStyle: TimeStyle = "h24"): FormatContext {
  return resolveFormatContext(
    { country: "GB", date_style: null, time_style: timeStyle, timezone: "UTC" },
    { locale: "en-GB", timezone: "UTC" },
  );
}

const FIXED = labFormat();

/** "Sunday, 6 Sep 2026", for a cell's accessible name. */
export function longDay(iso: string): string {
  return formatDate(iso, { weekday: "long", day: "numeric", month: "short", year: "numeric" }, FIXED);
}

/** "6 Sep 2026". */
export function shortDay(iso: string): string {
  return formatDate(iso, { day: "numeric", month: "short", year: "numeric" }, FIXED);
}

/** "March 2023". */
export function monthTitle(month: string): string {
  return formatDate(`${month}-01`, { month: "long", year: "numeric" }, FIXED);
}

export function clockFormatter(timeStyle: TimeStyle): (hhmm: string) => string {
  const context = labFormat(timeStyle);
  return (hhmm) => formatClock(hhmm, context);
}

/** A value as it would print in source: strings quoted, `null` and numbers as is. */
export function literal(value: unknown): string {
  if (value === undefined) return "undefined";
  if (typeof value === "number") return String(value);
  return JSON.stringify(value);
}

/** An object as compact, readable source: one key per line. */
export function objectLiteral(value: Record<string, unknown>): string {
  const lines = Object.entries(value).map(([k, v]) => `  ${k}: ${literal(v)},`);
  return `{\n${lines.join("\n")}\n}`;
}

// --- blood-pressure band ---------------------------------------------------------------------

export type BandEdges = {
  low: number | null;
  high: number | null;
  value2_low: number | null;
  value2_high: number | null;
};

/**
 * The server-shaped range `bpBandStatus` expects: a supplied edge is available and included, a
 * blank edge is absent. The same shape web/src/test/measurementSummaryFixtures.ts builds for the
 * web's own tests.
 */
export function bpBand(edges: BandEdges): ResolvedRange {
  const state = (v: number | null) => (v == null ? "absent" : "available") as "absent" | "available";
  const source = (v: number | null) => (v == null ? "none" : "general") as "none" | "general";
  const all = { ...edges, target: null };
  const keys = ["low", "high", "target", "value2_low", "value2_high"] as const;
  return {
    unit: "mmHg",
    low: edges.low,
    high: edges.high,
    target: null,
    value2_low: edges.value2_low,
    value2_high: edges.value2_high,
    states: Object.fromEntries(keys.map((k) => [k, state(all[k])])) as ResolvedRange["states"],
    sources: Object.fromEntries(keys.map((k) => [k, source(all[k])])) as ResolvedRange["sources"],
    lo_inclusive: true,
    hi_inclusive: true,
    lo2_inclusive: true,
    hi2_inclusive: true,
    label: "General reference",
  };
}

// --- modulo, for the dose-schedule explanation -----------------------------------------------

/** The floor-modulo the twins use (always 0..b-1 for a positive b). */
export const floorMod = (a: number, b: number): number => ((a % b) + b) % b;
