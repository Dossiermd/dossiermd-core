import { calendarEventPath } from "@/lib/calendarRoutes";
import { isDueToday, scheduleOf } from "@/lib/doseSchedule";
import { AHEAD_DAYS, type Lookback } from "@/lib/homeTimeline";
import { regimenItemPath } from "@/lib/linkedItem";
import { eventTypeLabel, occurrencesInRange } from "@/lib/schedule";
import { coverageSummary, isAppointment, shiftDate, type CoverageSource } from "@/lib/signals";
import { runningLow, runningLowRowLabel } from "@/lib/supply";
import type { CalendarEvent, Supplement } from "@/lib/types";
import { startOfWeek } from "@/lib/workouts";

/**
 * The home page's own small pieces of logic (pages/HomePage.tsx). Everything it judges comes from
 * the signal sweep; this only phrases, groups and totals it. Web-only by the user's decision —
 * the Android/iOS homes are unchanged.
 */

const WORDS = ["No", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine"];
const countWord = (n: number): string => WORDS[n] ?? String(n);

const WINDOW_PHRASE: Record<Lookback, string> = {
  7: "this week",
  30: "in the last 30 days",
  90: "in the last 90 days",
};

/**
 * The one sentence the home leads with. Only as strong as what was checked: a failed read never
 * says "nothing is urgent", and nothing-logged is "not enough to check", never "all clear".
 */
export function homeAnswer(a: {
  /** Open findings that need someone (urgent + attention). */
  needs: number;
  /** How many of those are new in the look-back window. */
  fresh: number;
  urgent: number;
  /** A sweep read failed, so the picture may be incomplete. */
  failed: boolean;
  sources: readonly CoverageSource[];
  lookback: Lookback;
}): string {
  if (a.needs === 0) {
    if (a.failed) return "We couldn't check everything just now.";
    if (a.sources.length === 0) return "Not enough logged to check yet.";
    return `Nothing needs you right now. Nothing flagged in ${coverageSummary(a.sources)}.`;
  }
  const things = `${countWord(a.needs)} thing${a.needs === 1 ? " needs" : "s need"} you`;
  const window = WINDOW_PHRASE[a.lookback];
  const fresh =
    a.fresh === 0
      ? ""
      : a.fresh === a.needs
        ? a.needs === 1
          ? `, new ${window}`
          : `, ${a.needs === 2 ? "both" : "all"} new ${window}`
        : `, ${countWord(a.fresh).toLowerCase()} of them new ${window}`;
  const tail = a.failed
    ? "Some records couldn't be checked."
    : a.urgent > 0
      ? `${countWord(a.urgent)} ${a.urgent === 1 ? "is" : "are"} urgent.`
      : "Nothing is urgent.";
  return `${things}${fresh}. ${tail}`;
}

export interface ComingUpItem {
  id: string;
  date: string;
  time: string | null;
  title: string;
  memberId: string;
  /** event: an appointment, test, jab or procedure · reminder: a self-log nudge · course: a
   *  course's last day. */
  kind: "event" | "reminder" | "course";
  /** Where an appointment is, when the event says. */
  location: string | null;
  to: string;
}

/** How far ahead "Coming up" looks — the timeline's reach, so the list and the line agree. */
export const COMING_UP_DAYS = AHEAD_DAYS;

/**
 * Today / this week (to Sunday) / later. Appointments (`isAppointment`); a self-log
 * reminder only on the day it's due (it recurs, and listing tomorrow's copy every day would bury
 * the rest); and the last day of a course.
 *
 * A reminder is due today when its recurrence falls today (`occurrencesInRange`, as the Calendar
 * draws it) — a daily one missed yesterday still stands at yesterday's date until it's done, and
 * it's still today's reminder.
 */
export function comingUp(a: {
  events: CalendarEvent[];
  supplements: Supplement[];
  today: string;
}): { today: ComingUpItem[]; week: ComingUpItem[]; later: ComingUpItem[] } {
  const { today } = a;
  const horizon = shiftDate(today, COMING_UP_DAYS);
  const weekEnd = shiftDate(startOfWeek(today), 6);
  const items: ComingUpItem[] = [];

  for (const e of a.events) {
    if (e.status !== "scheduled") continue;
    const appointment = isAppointment(e);
    // A repeating visit whose last occurrence was never resolved still falls today.
    const ahead = appointment && e.scheduled_for >= today && e.scheduled_for <= horizon;
    if (!ahead && occurrencesInRange(e, today, today).length === 0) continue;
    items.push({
      id: `event:${e.id}`,
      date: ahead ? e.scheduled_for : today,
      time: e.scheduled_time,
      title: e.title || eventTypeLabel(e.event_type),
      memberId: e.member_id,
      kind: appointment ? "event" : "reminder",
      location: e.location || null,
      to: calendarEventPath(e.id),
    });
  }
  for (const s of a.supplements) {
    if (!s.active || s.course_complete || !s.ended_on) continue;
    if (s.ended_on < today || s.ended_on > horizon) continue;
    items.push({
      id: `course:${s.id}`,
      date: s.ended_on,
      time: null,
      title: `${s.name} finishes`,
      memberId: s.member_id,
      kind: "course",
      location: null,
      to: regimenItemPath(s),
    });
  }

  items.sort(
    (x, y) =>
      x.date.localeCompare(y.date) ||
      (x.time ?? "99:99").localeCompare(y.time ?? "99:99") ||
      x.title.localeCompare(y.title),
  );
  return {
    today: items.filter((i) => i.date === today),
    week: items.filter((i) => i.date > today && i.date <= weekEnd),
    later: items.filter((i) => i.date > weekEnd),
  };
}

export interface DoseRow {
  item: Supplement;
  /**
   * due = none taken yet · partial = some · done = target met · off = nothing owed today ·
   * skipped = none left to answer, at least one of them skipped ·
   * logged = nothing owed today, but a dose was taken anyway (as-needed, or a skipped day).
   */
  state: "due" | "partial" | "done" | "skipped" | "logged" | "off";
}

const STATE_ORDER: Record<DoseRow["state"], number> = { due: 0, partial: 1, done: 2, skipped: 3, logged: 4, off: 5 };

/**
 * Today's doses for one person: what's owed, what's taken, and the ring's totals. An item not due
 * today, or taken as needed, owes nothing and stays out of the ring — a 0/1 it can't meet would
 * read as a miss. Due-ness is read on the schedule's own day (`isDueToday`), never the server's.
 */
export function todayDoses(
  items: Supplement[],
  today: string,
  now: Date = new Date(),
): { rows: DoseRow[]; done: number; due: number } {
  let done = 0;
  let due = 0;
  const rows: DoseRow[] = [];
  for (const s of items) {
    if (!s.active || s.course_complete) continue;
    const schedule = scheduleOf(s, today);
    if (schedule.pattern === "as_needed" || !isDueToday(s, today, now)) {
      rows.push({ item: s, state: (s.doses_today ?? 0) > 0 ? "logged" : "off" });
      continue;
    }
    const target = s.target_per_day ?? schedule.slots.length;
    const taken = s.doses_today ?? 0;
    due += target;
    done += Math.min(taken, target);
    const answered = taken + (s.skipped_today ?? 0);
    rows.push({ item: s, state: taken >= target ? "done" : answered >= target ? "skipped" : answered > 0 ? "partial" : "due" });
  }
  rows.sort(
    (x, y) => STATE_ORDER[x.state] - STATE_ORDER[y.state] || x.item.name.localeCompare(y.item.name),
  );
  return { rows, done, due };
}

/**
 * The doses card's "Running low" block: the items whose supply is low or out (private ones too,
 * when the page shows them), in `runningLow` order, each labelled `runningLowRowLabel`.
 */
export function runningLowRows(items: Supplement[]): { item: Supplement; label: string }[] {
  return runningLow(items).map((item) => ({ item, label: runningLowRowLabel(item.name, item.supply!) }));
}
