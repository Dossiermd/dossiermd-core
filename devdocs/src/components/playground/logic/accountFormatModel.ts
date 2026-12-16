/**
 * Glue for the dates-and-times widget. Every string it shows is the return value of a
 * web/src/lib/utils.ts formatter; this file only narrows the shared fixture's JSON into the
 * formatters' types and dispatches a row's `kind` to the formatter the web conformance suite
 * (web/src/lib/countryFormats.test.ts) uses for it. accountFormat.test.ts runs every fixture row
 * through it.
 */
import {
  formatClock,
  formatDate,
  formatDateTime,
  formatShortDay,
  resolveFormatContext,
  type AccountFormatPreferences,
  type DateStyle,
  type DisplayRuntime,
  type FormatContext,
  type TimeStyle,
} from "@/lib/utils";
import fixture from "../../../../../tests/fixtures/account_format_v1.json";

// Every member of each union, checked both ways: a style added to or removed from utils.ts
// fails `npm run typecheck` here until the lab offers it.
export const DATE_STYLES = ["auto", "dmy", "mdy", "ymd", "long"] as const satisfies readonly DateStyle[];
export const TIME_STYLES = ["auto", "h12", "h24"] as const satisfies readonly TimeStyle[];
type Exhaustive<All, Listed> = [Exclude<All, Listed>] extends [never] ? true : false;
const allDateStyles: Exhaustive<DateStyle, (typeof DATE_STYLES)[number]> = true;
const allTimeStyles: Exhaustive<TimeStyle, (typeof TIME_STYLES)[number]> = true;
void allDateStyles;
void allTimeStyles;

const isDateStyle = (v: unknown): v is DateStyle => DATE_STYLES.some((s) => s === v);
const isTimeStyle = (v: unknown): v is TimeStyle => TIME_STYLES.some((s) => s === v);

/** The kinds the lab renders. The fixture's `today` kind reads the live clock and is left out. */
export const KINDS = ["dateTime", "date", "clock", "shortDay"] as const;
export type Kind = (typeof KINDS)[number];
const isKind = (v: string): v is Kind => KINDS.some((k) => k === v);

export type FixtureRow = (typeof fixture.rows)[number];

/** A row's preferences in the formatter's own type. Anything the type does not allow stays null. */
export function preferencesOf(row: FixtureRow): AccountFormatPreferences {
  const p = row.preferences;
  return {
    country: p.country,
    date_style: isDateStyle(p.date_style) ? p.date_style : null,
    time_style: isTimeStyle(p.time_style) ? p.time_style : null,
    timezone: p.timezone,
  };
}

export function runtimeOf(row: FixtureRow): DisplayRuntime {
  return { locale: row.runtime.locale, timezone: row.runtime.timezone };
}

export function kindOf(row: FixtureRow): Kind | null {
  return isKind(row.kind) ? row.kind : null;
}

/** The function the app calls for each kind of value. */
export const FORMATTER: Record<Kind, string> = {
  dateTime: "formatDateTime",
  date: "formatDate",
  clock: "formatClock",
  shortDay: "formatShortDay",
};

/** Render a value of one kind with the real formatter. `now` is only read by formatShortDay. */
export function render(kind: Kind, value: string, context: FormatContext, now: string): string {
  switch (kind) {
    case "dateTime":
      return formatDateTime(value, context);
    case "date":
      return formatDate(value, undefined, context);
    case "clock":
      return formatClock(value, context);
    case "shortDay":
      return formatShortDay(value, now, context);
  }
}

/** What a fixture row renders as today, through the real code. A null value is passed as "",
 * as the web conformance suite does. */
export function renderRow(row: FixtureRow): string | null {
  const kind = kindOf(row);
  if (!kind) return null;
  return render(kind, row.value ?? "", resolveFormatContext(preferencesOf(row), runtimeOf(row)), row.now);
}

export const ROWS: FixtureRow[] = fixture.rows;

/**
 * The rows offered as pinned cases: every hand-written vector the lab can render. The 498
 * generated `country-*` rows (one date and one clock per country) are left out of the list; the
 * country picker reaches them.
 */
export const PINNED: FixtureRow[] = ROWS.filter((r) => !r.id.startsWith("country-") && kindOf(r) !== null);

export const row = (id: string): FixtureRow => {
  const found = ROWS.find((r) => r.id === id);
  if (!found) throw new Error(`account_format_v1.json has no row ${id}`);
  return found;
};

/** Every distinct account zone the fixture pins, in the order it first uses them. */
export const FIXTURE_ZONES: string[] = [...new Set(ROWS.map((r) => r.preferences.timezone).filter((z): z is string => z != null))];
