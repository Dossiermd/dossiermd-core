/**
 * The small display helpers more than one section needs — the shared home the
 * canonical-components rule requires for logic that isn't a component.
 *
 * Anything here must be about how an ARCHIVE ROW is written out. Formatting that the app
 * already owns (dates, units, labels, medical vocabulary) belongs in `web/src/lib` and is
 * imported through `@`; this file is only for the handful of shapes the viewer's own pages
 * share and web has no counterpart for.
 */
import { recordDateRangeLabel, type RecordDateFields } from "@/lib/records";

/** The window a record covers, e.g. "~12 Apr 2016 – 1 Jun 2023", "Around 2015" or "Date unknown"
 *  — the app's own canonical range label (`recordDateRangeLabel`), so a year is never shown as a
 *  day. Shared by the medical-history, person and allergies pages, which list the same records. */
export function recordDates(record: RecordDateFields): string {
  return recordDateRangeLabel(record);
}

/**
 * The month an ISO date falls in, as `MonthGrid`'s controlled `{y, m}`.
 *
 * `null` (or an empty string) means the caller found no date to anchor on — an archive with no
 * events, no logged cycle days — and only then does the grid fall back to the reader's own
 * month. Every calendar in the viewer opens on ITS DATA rather than on today, so both the
 * cycle calendar and the schedule calendar go through this.
 */
export function monthOf(iso: string | null | undefined): { y: number; m: number } {
  if (!iso) {
    const now = new Date();
    return { y: now.getFullYear(), m: now.getMonth() };
  }
  const [year, month] = iso.split("-").map(Number);
  return { y: year, m: (month ?? 1) - 1 };
}
