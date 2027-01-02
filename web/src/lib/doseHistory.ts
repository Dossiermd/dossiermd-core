import { doseTarget, doseTargetLabel, isTaken, skippedSuffix, underEarlierSchedule, adherenceDayLevel } from "@/lib/supplements";
import { scheduleOf } from "@/lib/doseSchedule";
import { addDays, startOfWeek } from "@/lib/workouts";
import { formatDate } from "@/lib/utils";

// The dose history. TWIN: Android ui/DoseHistory.kt ↔ iOS UI/DoseHistory.swift.

export const DOSE_HISTORY_RANGES = [
  { value: "5w", label: "5 weeks" },
  { value: "90d", label: "90 days" },
  { value: "1y", label: "1 year" },
  { value: "all", label: "All time" },
] as const;
export type DoseHistoryRange = (typeof DOSE_HISTORY_RANGES)[number]["value"];

/** The first day a range shows: five whole Monday-first weeks ending with this one, or N days
 *  back. Null for "all". */
export function doseHistoryStart(range: DoseHistoryRange, today: string): string | null {
  if (range === "5w") return addDays(startOfWeek(today), -28);
  return range === "all" ? null : addDays(today, range === "90d" ? -90 : -365);
}

/** How one day reads. `off` is never counted: nothing due, before the start, or today unfinished. */
export type DoseDayLook = "all" | "some" | "missed" | "off";
export const DOSE_DAY_LABEL: Record<DoseDayLook, string> = {
  all: "All taken", some: "Some taken", missed: "Missed", off: "Not counted",
};

type Intake = { taken_on: string; status?: string | null };
type Regimen = Parameters<typeof scheduleOf>[0] & Parameters<typeof doseTargetLabel>[0] & { ended_on?: string | null };

/** Whether `date` is outside the regimen. `effStart` is `effectiveStart`, which reads every dose: work it out once, not per day. */
export function outsideRegimen(item: Regimen, effStart: string, date: string): boolean {
  return date < effStart || !!(item.ended_on && date > item.ended_on);
}
/** The first day that counts; with no start date, the day of the first dose taken. */
export function effectiveStart(item: Regimen, intakes: readonly Intake[], fallback: string): string {
  return item.started_on ?? intakes.filter(isTaken).map(i => i.taken_on).sort()[0] ?? fallback;
}

/** The look of any day, from the item's own schedule; a counted day with no dose at all is a miss. */
export function doseDayLooks(item: Regimen, intakes: readonly Intake[], today: string): (day: string) => DoseDayLook {
  const taken = new Map<string, number>();
  for (const i of intakes) if (isTaken(i)) taken.set(i.taken_on, (taken.get(i.taken_on) ?? 0) + 1);
  const schedule = scheduleOf(item, today);
  const asNeeded = schedule.pattern === "as_needed";
  const effStart = effectiveStart(item, intakes, today);
  return day => {
    if (underEarlierSchedule(item, day) && !asNeeded) return "off";
    const count = taken.get(day) ?? 0;
    const level = adherenceDayLevel(day, count, {
      asNeeded, target: doseTarget(item, schedule, day) ?? 0, effStart, endedOn: item.ended_on ?? null, today,
    });
    return level === "full" ? "all" : level === "off" ? "off" : count > 0 ? "some" : "missed";
  };
}

/** Monday-first week columns covering `[start, end]`. */
export function weekColumns(start: string, end: string): string[][] {
  const weeks: string[][] = [];
  for (let monday = startOfWeek(start); monday <= end; monday = addDays(monday, 7)) {
    weeks.push(Array.from({ length: 7 }, (_, i) => addDays(monday, i)));
  }
  return weeks;
}

/**
 * The month name over each week column that starts a month, by column: the week holding its first
 * visible day. A name less than three columns before the next is dropped, because the two would
 * print over each other.
 */
export function gridMonthLabels(weeks: string[][], start: string, end: string): Map<number, string> {
  const starts: [number, string][] = [];
  weeks.forEach((week, i) => {
    const last = week.filter(d => d >= start && d <= end).pop();
    if (last && starts[starts.length - 1]?.[1].slice(0, 7) !== last.slice(0, 7)) starts.push([i, last]);
  });
  return new Map(starts
    .filter(([column], n) => n === starts.length - 1 || starts[n + 1][0] - column >= 3)
    .map(([column, day]) => [column, formatDate(day, { month: "short" })]));
}

/** The leading figure and the line under it, over `days` (oldest first). */
export function doseHistorySummary(days: { day: string; look: DoseDayLook }[], asNeeded: boolean, skipped: number, today: string): [string, string | null] {
  const counted = days.filter(d => d.look !== "off");
  const all = counted.filter(d => d.look === "all").length;
  const extra = skipped > 0 ? `${skipped} ${skipped === 1 ? "dose" : "doses"} skipped` : null;
  if (!counted.length) return [asNeeded ? "No doses in this period" : "No days to count in this period", extra];
  const first = counted[0].day;
  const since = first > addDays(today, -335) ? formatDate(first, { month: "short", day: "numeric" }) : formatDate(first);
  const noun = (n: number) => (n === 1 ? "day" : "days");
  return [
    asNeeded ? `${all} ${noun(all)}` : `${all} of ${counted.length} ${noun(counted.length)}`,
    [`${asNeeded ? "with a dose" : "all doses taken"}, since ${since}`, extra].filter(Boolean).join(" · "),
  ];
}

/** "1 of 2 doses taken", or the count beside why nothing was expected. `today` anchors a schedule with
 *  no start, as it does for the grid. */
export function doseDaySummary(item: Regimen, entries: readonly Intake[], date: string, outside: boolean, today: string): string {
  const schedule = scheduleOf(item, today);
  const due = doseTarget(item, schedule, date) ?? 0;
  const taken = entries.filter(isTaken).length;
  const skipped = skippedSuffix(entries.length - taken);
  if (outside || due === 0 || taken > due) return `${taken} taken${skipped} · ${outside ? "outside active period" : doseTargetLabel(item, schedule, date)}`;
  return `${taken} of ${due} ${due === 1 ? "dose" : "doses"} taken${skipped}`;
}
