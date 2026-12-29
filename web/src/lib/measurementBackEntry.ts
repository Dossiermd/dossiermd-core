// Measurement back-entry — the pure time, progress and import-link rules behind
// "Save & add another" and the day sheet ("Enter several readings").
// TWIN: Android ui/MeasurementBackEntry.kt ↔ iOS UI/MeasurementBackEntry.swift — keep the names,
// the literal vectors (measurementBackEntry.test.ts ↔ MeasurementBackEntryLogicTest.kt ↔
// MeasurementBackEntryLogicTests.swift) and every copy string identical. Pure: no API, auth,
// queue or React imports.

/** A reading's time as the person sees it in their account zone, plus the exact instant. */
export type MeasurementEntryTime = { instantMs: number; date: string; time: string; offsetMinutes: number };

/** The most rows one day sheet holds. */
export const MAX_DAY_READINGS = 100;

export const READING_SAVED_NEXT = "Reading saved. Add the next reading.";
export const READING_SAVED_ON_DEVICE = "Saved on this device — waiting to sync.";
export const MEASUREMENT_TIME_GAP = "This time doesn't exist in your timezone. Choose another time.";
export const MEASUREMENT_OFFSET_REQUIRED = "Choose the time offset for this repeated hour.";
export const MEASUREMENT_FUTURE_TIME = "Measurement time can't be in the future.";
export const MEASUREMENT_DATE_INVALID = "Enter a valid date.";
export const MEASUREMENT_DATE_NEEDED = "Enter the date of this reading.";
export const MEASUREMENT_AFTER_DEATH = "This date is after the date of passing.";
export const IMPORT_UNAVAILABLE = "File import isn't available here. You can still enter readings above.";
export function importForPersonBanner(person: string): string {
  return `Importing for ${person}. Check the preview: the file may contain other measurements.`;
}

/** A real calendar day written "YYYY-MM-DD": 2026-02-30 and 20266-01-01 are not. */
export function isCalendarDate(value: string): boolean {
  return measurementTimeOptions(value, "12:00", "UTC").length > 0;
}

/** The last day a reading can be from: today, or a deceased person's date of passing when that is
 *  earlier. An approximate date counts to the end of its year. */
export function lastReadingDay(
  person: { is_deceased?: boolean; deceased_on?: string | null; deceased_on_approximate?: boolean } | undefined,
  today: string,
): string {
  if (!person?.is_deceased || !person.deceased_on) return today;
  const last = person.deceased_on_approximate ? `${person.deceased_on.slice(0, 4)}-12-31` : person.deceased_on;
  return last < today ? last : today;
}

const pad = (n: number, w = 2) => String(n).padStart(w, "0");

// One formatter per zone: building an Intl.DateTimeFormat is costly, and a day sheet re-runs
// measurementTimeOptions (up to six offsets) for every timed row on every edit.
const zoneFormatters: Map<string, Intl.DateTimeFormat> = new Map();
/** Milliseconds `zone` is ahead of UTC at `utcMs` (seconds included, so LMT-style offsets stay exact). */
function zoneOffsetMs(utcMs: number, zone: string): number {
  let formatter = zoneFormatters.get(zone);
  if (!formatter) {
    formatter = new Intl.DateTimeFormat("en-US", {
      timeZone: zone, hourCycle: "h23", year: "numeric", month: "2-digit", day: "2-digit",
      hour: "2-digit", minute: "2-digit", second: "2-digit",
    });
    zoneFormatters.set(zone, formatter);
  }
  const parts = formatter.formatToParts(new Date(utcMs));
  const get = (t: string) => Number(parts.find((p) => p.type === t)?.value ?? 0);
  const whole = Math.floor(utcMs / 1000) * 1000;
  return Date.UTC(get("year"), get("month") - 1, get("day"), get("hour") % 24, get("minute"), get("second")) - whole;
}

function project(instantMs: number, zone: string): MeasurementEntryTime {
  const offset = zoneOffsetMs(instantMs, zone);
  const wall = new Date(instantMs + offset);
  return {
    instantMs,
    date: `${pad(wall.getUTCFullYear(), 4)}-${pad(wall.getUTCMonth() + 1)}-${pad(wall.getUTCDate())}`,
    time: `${pad(wall.getUTCHours())}:${pad(wall.getUTCMinutes())}`,
    offsetMinutes: Math.round(offset / 60_000),
  };
}

/** The next reading's time after a kept-open save: one minute after the saved instant, never
 *  after `nowMs`, projected into the account zone. Elapsed milliseconds advance, never a wall
 *  string, so midnight and DST transitions read correctly. */
export function nextMeasurementTime(savedAtMs: number, nowMs: number, zone: string): MeasurementEntryTime {
  return project(Math.min(savedAtMs + 60_000, nowMs), zone);
}

/** Every instant a wall date + "HH:mm" names in `zone`, earliest first: none in a DST gap or for an
 *  invalid date/time, two in a repeated hour. Never normalises an impossible input. */
export function measurementTimeOptions(date: string, time: string, zone: string): MeasurementEntryTime[] {
  const d = /^(\d{4})-(\d{2})-(\d{2})$/.exec(date);
  const t = /^(\d{2}):(\d{2})$/.exec(time);
  if (!d || !t) return [];
  const [y, mo, da, h, mi] = [d[1], d[2], d[3], t[1], t[2]].map(Number);
  if (h > 23 || mi > 59) return [];
  const wallAsUtc = Date.UTC(y, mo - 1, da, h, mi);
  const check = new Date(wallAsUtc);
  if (check.getUTCFullYear() !== y || check.getUTCMonth() !== mo - 1 || check.getUTCDate() !== da) return [];
  let offsets: number[];
  try {
    offsets = [-86_400_000, 0, 86_400_000].map((delta) => zoneOffsetMs(wallAsUtc + delta, zone));
  } catch {
    return [];
  }
  const instants = new Set<number>();
  for (const offset of offsets) {
    const candidate = wallAsUtc - offset;
    if (zoneOffsetMs(candidate, zone) === offset) instants.add(candidate);
  }
  return [...instants].sort((a, b) => a - b).map((at) => project(at, zone));
}

/** "UTC+01:00" / "UTC-08:00" / "UTC+05:45" — the label of a repeated-hour choice. */
export function utcOffsetLabel(offsetMinutes: number): string {
  const sign = offsetMinutes < 0 ? "-" : "+";
  const abs = Math.abs(offsetMinutes);
  return `UTC${sign}${pad(Math.floor(abs / 60))}:${pad(abs % 60)}`;
}

/** The day sheet's progress line. Callers pass acknowledged counts only, never transport attempts. */
export function measurementDaySummary(total: number, confirmed: number, queued: number, needsReview = 0): string {
  const noun = total === 1 ? "reading" : "readings";
  const parts = [`${confirmed} of ${total} ${noun} ${queued || needsReview ? "confirmed" : "saved"}.`];
  if (queued) parts.push(`${queued} saved on this device — waiting to sync.`);
  if (needsReview) parts.push(`${needsReview} ${needsReview === 1 ? "entry needs" : "entries need"} review.`);
  const remaining = total - confirmed - queued - needsReview;
  if (remaining) parts.push(`Retry the remaining ${remaining}.`);
  return parts.join(" ");
}

/** The file importer, opened for one person with the series as context (never values or notes). */
export function measurementImportPath(memberId: string, seriesKey: string): string {
  return `/import-data?${new URLSearchParams({ member: memberId, metric: seriesKey })}`;
}
