import { classifyBlob, generatedFileSafety, safeFileName } from "./fileSafety";
import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";
import { COUNTRY_FORMATS } from "./countryFormats";

/** Merge conditional class names, resolving Tailwind conflicts. */
export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

/** snake_case / lower → readable ("record_create" → "Record create"). */
export function titleCase(s: string): string {
  return s.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase());
}

// Twin: Android ui/PersonScreen.kt ↔ iOS UI/MeasurementChart.swift.
export const DECIMAL_HINT = "Use a dot or comma for decimals. Don't use thousands separators.";

/** Decimal entry only: one dot or comma, no grouping or exponents. Keep editing text intact. */
export function parseNumber(input: string): number | null {
  const text = input.trim();
  if (!/^[+-]?(?:[0-9]+(?:[.,][0-9]*)?|[.,][0-9]+)$/.test(text)) return null;
  const value = Number(text.replace(",", "."));
  return Number.isFinite(value) ? value : null;
}

/** Lossless, locale-independent edit text. Twin: Android PersonScreen.kt ↔ iOS MeasurementChart.swift. */
export function formatDecimalInput(value: number, keepDecimalZero = false): string {
  if (!Number.isFinite(value)) return "";
  const sign = value < 0 || Object.is(value, -0) ? "-" : "";
  const [coefficient, exponent = "0"] = String(Math.abs(value)).split("e");
  const digits = coefficient.replace(".", "");
  const point = (coefficient.includes(".") ? coefficient.indexOf(".") : coefficient.length) + Number(exponent);
  let text = point <= 0 ? `0.${"0".repeat(-point)}${digits}`
    : point >= digits.length ? digits + "0".repeat(point - digits.length)
    : `${digits.slice(0, point)}.${digits.slice(point)}`;
  if (keepDecimalZero && !text.includes(".")) text += ".0";
  return sign + text;
}

// Twins: Android ui/DateFormat.kt ↔ iOS UI/DateFormat.swift.
// Conformance: tests/fixtures/account_format_v1.json. No device preference storage here.
export type DateStyle = "auto" | "dmy" | "mdy" | "ymd" | "long";
export type TimeStyle = "auto" | "h12" | "h24";
export type DateOrder = "dmy" | "mdy" | "ymd";
export type HourCycle = "h12" | "h24";
export interface AccountFormatPreferences {
  country?: string | null;
  date_style?: DateStyle | null;
  time_style?: TimeStyle | null;
  timezone?: string | null;
}
export interface DisplayRuntime { locale: string; timezone: string }
export interface FormatContext {
  country: string | null;
  dateStyle: DateStyle;
  timeStyle: TimeStyle;
  dateOrder: DateOrder;
  hourCycle: HourCycle;
  timezone: string;
}
export function validZone(zone: string | null | undefined): string | undefined {
  if (!zone) return undefined;
  try { new Intl.DateTimeFormat("en-GB", { timeZone: zone }); return zone; }
  catch { return undefined; }
}
export function deviceTimeZone(): string | null {
  try { return validZone(new Intl.DateTimeFormat().resolvedOptions().timeZone) ?? null; }
  catch { return null; }
}
export function deviceDisplayRuntime(): DisplayRuntime {
  let locale = "en-GB";
  try { locale = new Intl.DateTimeFormat().resolvedOptions().locale; } catch { /* use fallback */ }
  return { locale, timezone: deviceTimeZone() ?? "UTC" };
}
export function resolveFormatContext(prefs: AccountFormatPreferences, runtime: DisplayRuntime): FormatContext {
  let policy: readonly [DateOrder, HourCycle];
  const country = prefs.country || null;
  if (country) policy = Object.prototype.hasOwnProperty.call(COUNTRY_FORMATS, country) ? COUNTRY_FORMATS[country] : COUNTRY_FORMATS.GB;
  else {
    let locale = "en-GB";
    try {
      if (runtime.locale && Intl.DateTimeFormat.supportedLocalesOf([runtime.locale]).length) locale = runtime.locale;
    } catch { /* invalid locale uses en-GB */ }
    const formatter = new Intl.DateTimeFormat(locale, {
      year: "numeric", month: "2-digit", day: "2-digit", calendar: "gregory", numberingSystem: "latn", timeZone: "UTC",
    });
    const order = formatter.formatToParts(new Date("2026-10-19T08:05:00Z"))
      .filter(p => ["year", "month", "day"].includes(p.type)).map(p => p.type[0]).join("");
    const cycle = new Intl.DateTimeFormat(locale, { hour: "numeric", timeZone: "UTC" }).resolvedOptions().hourCycle;
    policy = [["dmy", "mdy", "ymd"].includes(order) ? order as DateOrder : "dmy", cycle === "h11" || cycle === "h12" ? "h12" : "h24"];
  }
  const dateStyle = ["dmy", "mdy", "ymd", "long"].includes(prefs.date_style ?? "") ? prefs.date_style! : "auto";
  const timeStyle = prefs.time_style === "h12" || prefs.time_style === "h24" ? prefs.time_style : "auto";
  return Object.freeze({ country, dateStyle, timeStyle,
    dateOrder: dateStyle === "long" ? "dmy" : dateStyle === "auto" ? policy[0] : dateStyle,
    hourCycle: timeStyle === "auto" ? policy[1] : timeStyle,
    timezone: validZone(prefs.timezone) ?? validZone(runtime.timezone) ?? "UTC" });
}
let preferences: AccountFormatPreferences = {};
let context = resolveFormatContext(preferences, deviceDisplayRuntime());
let _userTz: string | undefined;
const formatListeners = new Set<() => void>();
export function setUserFormatPreferences(prefs: AccountFormatPreferences, runtime: DisplayRuntime = deviceDisplayRuntime()): void {
  preferences = { ...prefs };
  _userTz = validZone(prefs.timezone);
  const next = resolveFormatContext(prefs, runtime);
  if (JSON.stringify(next) === JSON.stringify(context)) return;
  context = next;
  formatListeners.forEach(listener => listener());
}
export function clearUserFormatPreferences(): void { setUserFormatPreferences({}); }
export function getFormatContext(): FormatContext { return context; }
export function subscribeFormatPreferences(listener: () => void): () => void {
  formatListeners.add(listener);
  return () => { formatListeners.delete(listener); };
}
export function getDateStyle(): DateStyle { return context.dateStyle; }
export function getTimeStyle(): TimeStyle { return context.timeStyle; }
// Arithmetic callers need the RAW preference, distinct from the resolved device/UTC zone.
export function setUserTimeZone(tz: string | null | undefined): void {
  setUserFormatPreferences({ ...preferences, timezone: tz });
}
export function getUserTimeZone(): string | undefined { return _userTz; }
export function effectiveTimeZone(): string { return context.timezone; }

// The account's preferred temperature unit (from /me); "c" by default. Set once by
// AuthProvider so basal-body-temperature entry/display + the temperature-metric default
// agree across the app. (Conversion uses convertMetricValue in lib/units.ts.)
let _tempUnit: "c" | "f" = "c";
export function setUserTempUnit(u: "c" | "f" | null | undefined): void {
  _tempUnit = u === "f" ? "f" : "c";
}
export function userTempUnit(): "c" | "f" {
  return _tempUnit;
}
/** The display string for the user's temperature unit, e.g. "°C" / "°F". */
export function tempUnitLabel(): string {
  return _tempUnit === "f" ? "°F" : "°C";
}

// The account's synced metric/imperial system and its country (from /me), installed by
// AuthProvider like the °C/°F setting, so every measurement display reads one account unit
// (`accountDisplayUnit` in lib/schedule.ts). Null until a session is known: the canonical axis.
let _unitSystem: "metric" | "imperial" | null = null;
let _country: string | null = null;
export function setUserMeasurementPrefs(
  system: "metric" | "imperial" | null | undefined,
  country: string | null | undefined,
): void {
  _unitSystem = system === "imperial" ? "imperial" : system === "metric" ? "metric" : null;
  _country = country ?? null;
}
export function userMeasurementPrefs(): { system: "metric" | "imperial" | null; country: string | null } {
  return { system: _unitSystem, country: _country };
}

/** Today as an ISO date (YYYY-MM-DD) in the user's timezone (else device-local). Using UTC
 *  here would roll the date over near midnight in non-UTC zones — a latent off-by-one. */
export function today(): string {
  const day = displayParts(Date.now(), context)!;
  return `${pad(day.year, 4)}-${pad(day.month)}-${pad(day.day)}`;
}

/** The civil ISO date (YYYY-MM-DD) an instant falls on in `tz` — a day KEY for measurement
 *  window arithmetic and grouping, never a display string; null for an unreadable instant. */
export function isoDateInZone(value: string | number, tz: string): string | null {
  const day = displayParts(value, { ...context, timezone: tz }, false);
  return day ? `${pad(day.year, 4)}-${pad(day.month)}-${pad(day.day)}` : null;
}

/** Milliseconds `tz` is ahead of UTC at the given instant. */
function tzOffsetMs(utcMs: number, tz: string): number {
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone: tz,
    hour12: false,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  }).formatToParts(new Date(utcMs));
  const get = (t: string) => Number(parts.find((p) => p.type === t)?.value ?? 0);
  // hour12:false renders midnight as "24" in some ICU versions.
  const asIfUtc = Date.UTC(
    get("year"),
    get("month") - 1,
    get("day"),
    get("hour") % 24,
    get("minute"),
    get("second"),
  );
  return asIfUtc - utcMs;
}

/**
 * A wall-clock date + "HH:mm" in the user's ACCOUNT timezone → the UTC instant, as ISO.
 *
 * The write-side counterpart of `formatDate`/`formatDateTime`. `new Date("2026-08-24T23:15")`
 * parses in the *device* zone, so logging a night while travelling stored an instant that
 * read back hours out at home — and the same form's date field was already account-aware,
 * so the two halves disagreed. Falls back to device-local when no account zone is set.
 */
export function zonedIso(dateIso: string, hhmm: string, tz?: string): string {
  const zone = tz ?? _userTz;
  if (!zone) return new Date(`${dateIso}T${hhmm}:00`).toISOString();
  const wallAsUtc = Date.parse(`${dateIso}T${hhmm}:00Z`);
  // Two passes: the offset depends on the instant, and the instant depends on the offset.
  // The second pass settles DST transitions (an ambiguous repeated hour picks the first).
  let guess = wallAsUtc - tzOffsetMs(wallAsUtc, zone);
  guess = wallAsUtc - tzOffsetMs(guess, zone);
  if (tz && hhmm === "00:00") {
    // Explicit measurement midnights match native atStartOfDay: the first occurrence of
    // a repeated midnight, or the first legal time after a midnight gap. Probe offsets
    // around the civil date; these durations do not construct a calendar window's end.
    const candidates = [-36, 36].map(hours =>
      wallAsUtc - tzOffsetMs(wallAsUtc + hours * 3_600_000, zone));
    const exact = candidates.filter(at => at + tzOffsetMs(at, zone) === wallAsUtc);
    guess = exact.length ? Math.min(...exact) : Math.max(...candidates);
  }
  return new Date(guess).toISOString();
}

/**
 * Noon on a civil day in the zone dates are DISPLAYED in: the instant for a chart point that
 * stands for a whole day, so `formatDate` always names that day. A timestamp without an offset
 * is refused by `formatDate` ("Date unavailable"), and noon UTC is the next day from UTC+12 on.
 */
export function civilNoonIso(day: string): string {
  return zonedIso(day, "12:00", context.timezone);
}

/** Minutes the account zone is ahead of UTC at that wall time (stored with a night so its
 *  clock times can be re-rendered as they were entered). Null when no account zone is set. */
export function zonedOffsetMinutes(dateIso: string, hhmm: string): number | null {
  if (!_userTz) return null;
  return Math.round(tzOffsetMs(Date.parse(zonedIso(dateIso, hhmm)), _userTz) / 60000);
}

/**
 * Minutes-after-midnight → a clock string in the user's 12/24-hour preference.
 *
 * The twin helpers (`fmtClock` in `lib/sleep.ts` and its Kotlin/Swift counterparts) stay
 * byte-identical and always produce 24-hour "HH:mm"; localising happens here, at the display
 * layer. Without it a page could show "23:15" on one card and "10:00 PM" on the next.
 */
export function formatClockMinutes(minutes: number, context: FormatContext = getFormatContext()): string {
  if (!Number.isFinite(minutes)) return "Time unavailable";
  const m = ((Math.round(minutes) % 1440) + 1440) % 1440;
  return formatClock(`${String(Math.floor(m / 60)).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`, context);
}

/** The 24-hour "HH:mm" an instant reads as in the account zone — the inverse of `zonedIso`,
 *  for prefilling a time input from a stored timestamp. Empty string when unparseable. */
export function zonedHhmm(iso: string | null | undefined): string {
  if (!iso) return "";
  const t = Date.parse(iso);
  if (Number.isNaN(t)) return "";
  return new Intl.DateTimeFormat("en-GB", {
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
    ...(_userTz ? { timeZone: _userTz } : {}),
  }).format(new Date(t));
}

/** A local calendar date `n` days before today as YYYY-MM-DD, computed from the *device*
 *  calendar (never UTC — `toISOString` would roll over near midnight in non-UTC zones).
 *  Matches Android's `LocalDate.now().minusDays(n)` byte-for-byte so date-window twins
 *  (year-in-review, caregiver falls) agree across clients on the same device. */
export function localDaysAgo(days: number): string {
  const d = new Date();
  d.setDate(d.getDate() - days);
  return _localYmd(d);
}

/** A local calendar date `n` months before today as YYYY-MM-DD (calendar-month arithmetic,
 *  matching Android's `LocalDate.now().minusMonths(n)`). */
export function localMonthsAgo(months: number): string {
  const d = new Date();
  d.setMonth(d.getMonth() - months);
  return _localYmd(d);
}

/** Add `n` calendar days to a YYYY-MM-DD date, returning YYYY-MM-DD. TIMEZONE-SAFE: it parses
 *  and formats in the SAME (device-local) calendar. Do NOT hand-roll `new Date(iso+"T00:00:00")`
 *  + `toISOString()` — that mixes local parsing with UTC formatting, so under a positive-offset
 *  timezone it returns the wrong day (or, in a `for (d=…; d<=end; d=…)` loop, never advances →
 *  infinite loop). Use this for any date-string arithmetic. */
export function addDaysIso(iso: string, n: number): string {
  const d = new Date(`${iso}T00:00:00`);
  d.setDate(d.getDate() + n);
  return _localYmd(d);
}

function _localYmd(d: Date): string {
  const m = `${d.getMonth() + 1}`.padStart(2, "0");
  const day = `${d.getDate()}`.padStart(2, "0");
  return `${d.getFullYear()}-${m}-${day}`;
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const MONTH_NAMES = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
const WEEKDAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
const pad = (n: number, width = 2) => String(n).padStart(width, "0");
interface DisplayParts { year: number; month: number; day: number; hour: number; minute: number; weekday: number }
function civilDay(value: string): Date | null {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return null;
  const [year, month, day] = value.split("-").map(Number);
  const date = new Date(0);
  date.setUTCFullYear(year, month - 1, day); date.setUTCHours(0, 0, 0, 0);
  return year > 0 && date.getUTCFullYear() === year && date.getUTCMonth() + 1 === month && date.getUTCDate() === day ? date : null;
}
function instant(value: string | number): number | null {
  if (typeof value === "number") return Number.isFinite(value) && !Number.isNaN(new Date(value).getTime()) ? value : null;
  const match = /^(\d{4}-\d{2}-\d{2})T(\d{2}):(\d{2})(?::(\d{2})(?:\.\d{1,9})?)?(Z|[+-]\d{2}:\d{2})$/.exec(value);
  if (!match || !civilDay(match[1]) || +match[2] > 23 || +match[3] > 59 || +(match[4] ?? 0) > 59) return null;
  if (match[5] !== "Z") {
    const [h, m] = match[5].slice(1).split(":").map(Number);
    if (h > 18 || m > 59 || (h === 18 && m !== 0)) return null;
  }
  const result = Date.parse(value);
  return Number.isNaN(result) ? null : result;
}
// Building an Intl formatter costs far more than using one, and a page formats hundreds of dates.
// One per zone; the zone is the only option that varies, so an entry never goes stale.
const partsFormatters = new Map<string, Intl.DateTimeFormat>();
function partsFormatter(timeZone: string): Intl.DateTimeFormat {
  let formatter = partsFormatters.get(timeZone);
  if (!formatter) {
    formatter = new Intl.DateTimeFormat("en-GB", { timeZone,
      year: "numeric", month: "numeric", day: "numeric", hour: "numeric", minute: "numeric", hourCycle: "h23",
      calendar: "gregory", numberingSystem: "latn" });
    partsFormatters.set(timeZone, formatter);
  }
  return formatter;
}
function displayParts(value: string | number, context: FormatContext, civil = true): DisplayParts | null {
  const dateOnly = civil && typeof value === "string" && /^\d{4}-\d{2}-\d{2}$/.test(value);
  const millis = dateOnly ? civilDay(value as string)?.getTime() ?? null : instant(value);
  if (millis === null) return null;
  const parts = partsFormatter(dateOnly ? "UTC" : context.timezone).formatToParts(millis);
  const get = (key: string) => Number(parts.find(p => p.type === key)?.value);
  const year = get("year"), month = get("month"), day = get("day");
  const weekday = civilDay(`${pad(year, 4)}-${pad(month)}-${pad(day)}`)?.getUTCDay() ?? 0;
  return { year, month, day, hour: get("hour"), minute: get("minute"), weekday };
}
function renderDate(parts: DisplayParts, opts: Intl.DateTimeFormatOptions | undefined, context: FormatContext): string {
  const fields = opts ?? (context.dateStyle === "long"
    ? { year: "numeric", month: "short", day: "numeric" }
    : { year: "numeric", month: "2-digit", day: "2-digit" });
  const values: Record<string, string> = {};
  if (fields.year) values.y = fields.year === "2-digit" ? pad(parts.year % 100) : pad(parts.year, 4);
  if (fields.month) values.m = fields.month === "long" ? MONTH_NAMES[parts.month - 1]
    : fields.month === "short" ? MONTHS[parts.month - 1]
    : fields.month === "narrow" ? MONTH_NAMES[parts.month - 1][0]
    : fields.month === "2-digit" ? pad(parts.month) : String(parts.month);
  if (fields.day) values.d = fields.day === "2-digit" ? pad(parts.day) : String(parts.day);
  const named = fields.month === "short" || fields.month === "long" || fields.month === "narrow";
  const ordered = [...context.dateOrder].filter(key => values[key]);
  let result = ordered.map(key => values[key]).join(named ? " " : context.dateOrder === "ymd" ? "-" : "/");
  if (named && context.dateOrder === "mdy" && values.d && values.y) result = result.replace(` ${values.y}`, `, ${values.y}`);
  if (fields.weekday) {
    const day = WEEKDAYS[parts.weekday];
    const label = fields.weekday === "long" ? day : fields.weekday === "short" ? day.slice(0, 3) : day[0];
    result = result ? `${label}, ${result}` : label;
  }
  return result;
}
/** Civil dates never shift; offset-bearing timestamps convert once to the account zone.
 * Options select fields/widths, never the language, order or zone. */
export function formatDate(value: string | number | null | undefined, opts?: Intl.DateTimeFormatOptions, context: FormatContext = getFormatContext()): string {
  if (value === null || value === undefined || value === "") return "";
  const parts = displayParts(value, context);
  return parts ? renderDate(parts, opts, context) : "Date unavailable";
}
export function formatDateTime(value: string | number | null | undefined, context: FormatContext = getFormatContext()): string {
  if (value === null || value === undefined || value === "") return "";
  const parts = displayParts(value, context, false);
  return parts ? `${renderDate(parts, undefined, context)} ${clock(parts.hour, parts.minute, context)}` : "Date unavailable";
}
function clock(hour: number, minute: number, context: FormatContext): string {
  return context.hourCycle === "h24" ? `${pad(hour)}:${pad(minute)}`
    : `${hour % 12 || 12}:${pad(minute)} ${hour < 12 ? "AM" : "PM"}`;
}
/** A wall clock has no zone; no permissive prefix parsing or raw display fallback. */
export function formatClock(value: string | null | undefined, context: FormatContext = getFormatContext()): string {
  if (value === null || value === undefined || value === "") return "";
  const match = /^(\d{2}):(\d{2})$/.exec(value);
  return match && +match[1] < 24 && +match[2] < 60 ? clock(+match[1], +match[2], context) : "Time unavailable";
}
export function formatTime(value: string | number | null | undefined, context: FormatContext = getFormatContext()): string {
  if (value === null || value === undefined || value === "") return "";
  const parts = displayParts(value, context, false);
  return parts ? clock(parts.hour, parts.minute, context) : "Time unavailable";
}
export function formatShortDay(value: string | number, now: string | number, context: FormatContext = getFormatContext()): string {
  const day = displayParts(value, context);
  const current = displayParts(now, context, false);
  if (!day || !current) return "Date unavailable";
  return renderDate(day, { month: "short", day: "numeric", ...(day.year !== current.year ? { year: "numeric" } : {}) }, context);
}

/** Save a blob to disk via a transient object URL (downloads, exports). */
export function downloadBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

// Moved to the avatar module; re-exported for existing callers.
export { initials } from "@/lib/avatar";

const DEGREE_LABELS: Record<number, string> = {
  0: "You",
  1: "1st degree",
  2: "2nd degree",
  3: "3rd degree",
};

export function degreeLabel(degree: number | null | undefined): string {
  if (degree === null || degree === undefined) return "Relative";
  return DEGREE_LABELS[degree] ?? `${degree}th degree`;
}

/** "a", "a and b", "a, b and c" — a prose list without an Oxford comma; "" for none. */
export function listOf(parts: readonly string[]): string {
  return parts.length <= 1
    ? (parts[0] ?? "")
    : `${parts.slice(0, -1).join(", ")} and ${parts[parts.length - 1]}`;
}

/** Original bytes are unchanged; browser saves get the validated type and opaque name. */
export async function downloadSafeFile(fileId: string, filename: string, declaredType: string | null, blob: Blob, isCurrent: () => boolean = () => true): Promise<void> {
  const safety = await classifyBlob(filename, declaredType, blob);
  if (!isCurrent()) return;
  downloadBlob(blob.slice(0, blob.size, safety.contentType), safeFileName(fileId, safety));
}
export function downloadGeneratedFile(fileId: string, format: "zip" | "enc" | "json" | "csv" | "md" | "pdf", blob: Blob): void {
  const safety = generatedFileSafety(format);
  downloadBlob(blob.slice(0, blob.size, safety.contentType), safeFileName(fileId, safety));
}
