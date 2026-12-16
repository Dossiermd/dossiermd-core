// Treatment-cycle math — the "C3D8 of FOLFOX" computation. TWIN: Android
// `ui/TreatmentScreen.kt` + iOS `Screens/TreatmentScreen.swift` (cycleStatus, cycleStartDate,
// nextInfusion, cycleSchedule, courseProgress + STATUSES). The schedule is Tier-0, so all of
// this is pure client math over plaintext dates/lengths; the regimen name is Tier-1 and only
// ever shown from the decrypted record, never in a reminder's notification text.
//
// `nextInfusion` is deliberately a MIRROR of the server's `app/services/treatment.py`
// `next_infusion`, not the definition: the server owns when a reminder actually fires (so
// three clients can't drift on the rule that tells a chemo patient when to turn up), and this
// copy exists so the UI — and the offline archive viewer — can SHOW the next treatment day
// without a round trip. Keep the two in step; `tests/test_treatment.py` and
// `treatment.test.ts` pin the same worked example.

export interface TreatmentCycleItem {
  id: string;
  member_id: string;
  started_on: string; // YYYY-MM-DD
  cycle_length_days: number;
  cycles_planned: number | null;
  status: string; // active | completed | paused | stopped
  regimen: string;
  notes: string | null;
  /** Tier-2 "Keep private" — kept out of reports and any future agent path. */
  exclude_from_processing?: boolean;
  /** The armed infusion-reminder series, if any. Server-owned; drives the bell toggle. */
  reminders_event_id?: string | null;
}

export const STATUSES = ["active", "completed", "paused", "stopped"] as const;

export const STATUS_LABEL: Record<string, string> = {
  active: "Active",
  completed: "Completed",
  paused: "Paused",
  stopped: "Stopped",
};

/** Statuses that mean the course is over — grouped together and collapsed in the UI. */
export const FINISHED_STATUSES = ["completed", "stopped"] as const;

/** How many cycles a schedule lists for a regimen with no planned count. */
export const OPEN_ENDED_CYCLES = 12;

/**
 * Defensive ceiling on a displayed cycle number. The API now bounds `started_on`, but a row
 * stored before that could hold 0001-01-01, which rendered as "C739853D1" — a nonsense label
 * that also broke the row layout. Clamping here keeps old data legible.
 */
export const MAX_CYCLE_NUMBER = 999;

/** Whole days from `startIso` to `todayIso` (both local YYYY-MM-DD), by UTC-noon anchoring
 *  so DST never shifts the count. Negative if today is before the start. */
export function daysBetween(startIso: string, todayIso: string): number {
  const a = Date.parse(`${startIso}T12:00:00Z`);
  const b = Date.parse(`${todayIso}T12:00:00Z`);
  return Math.round((b - a) / 86_400_000);
}

export interface CycleStatus {
  cycle: number; // 1-based
  day: number; // 1-based within the cycle
  label: string; // "C3D8"
  complete: boolean; // past the planned number of cycles
  notStarted: boolean; // today is before started_on
}

type Schedule = Pick<TreatmentCycleItem, "started_on" | "cycle_length_days" | "cycles_planned">;

/** Cycle length, guarded — a 0 or NaN here would divide by zero or loop forever. */
function lengthOf(item: Schedule): number {
  const len = Math.floor(item.cycle_length_days);
  return Number.isFinite(len) && len >= 1 ? len : 1;
}

/**
 * Current cycle + day for a treatment, given today's local date. Cycle 1 Day 1 is the start
 * date. Clamps to `cycles_planned` when set — once complete, reports the final day of the last
 * cycle and `complete=true`.
 */
export function cycleStatus(item: Schedule, todayIso: string): CycleStatus {
  const len = lengthOf(item);
  const dayIndex = daysBetween(item.started_on, todayIso); // 0 on the start date
  if (!Number.isFinite(dayIndex) || dayIndex < 0) {
    return { cycle: 1, day: 1, label: "C1D1", complete: false, notStarted: true };
  }
  let cycle = Math.floor(dayIndex / len) + 1;
  let day = (dayIndex % len) + 1;
  let complete = false;
  if (item.cycles_planned != null && cycle > item.cycles_planned) {
    cycle = item.cycles_planned;
    day = len;
    complete = true;
  }
  cycle = Math.min(cycle, MAX_CYCLE_NUMBER);
  return { cycle, day, label: `C${cycle}D${day}`, complete, notStarted: false };
}

/** The date of day 1 of a given (1-based) cycle — used to lay out the schedule. */
export function cycleStartDate(startIso: string, cycleLengthDays: number, cycle: number): string {
  const base = Date.parse(`${startIso}T12:00:00Z`);
  const len = Number.isFinite(cycleLengthDays) && cycleLengthDays >= 1 ? cycleLengthDays : 1;
  const d = new Date(base + (cycle - 1) * len * 86_400_000);
  const m = `${d.getUTCMonth() + 1}`.padStart(2, "0");
  const day = `${d.getUTCDate()}`.padStart(2, "0");
  return `${d.getUTCFullYear()}-${m}-${day}`;
}

export interface NextInfusion {
  on: string; // YYYY-MM-DD
  cycle: number; // which (1-based) cycle begins that day
  remaining: number | null; // cycles left including this one; null = open-ended
  until: string | null; // day 1 of the last planned cycle; null = open-ended
}

/**
 * The next infusion day on or after `todayIso`, or null once the planned course is over.
 *
 * MIRRORS `app/services/treatment.py next_infusion`. Today counts when today IS an infusion
 * day, so opening the app on treatment morning still says "today", not "in 14 days".
 */
export function nextInfusion(item: Schedule, todayIso: string): NextInfusion | null {
  const len = lengthOf(item);
  const elapsed = daysBetween(item.started_on, todayIso);
  let cycle: number;
  if (!Number.isFinite(elapsed) || elapsed < 0) {
    cycle = 1; // the course has not begun; its real first day is still ahead
  } else {
    cycle = Math.floor(elapsed / len) + 1;
    if (elapsed % len !== 0) cycle += 1; // past this cycle's infusion day → the next one
  }
  const planned = item.cycles_planned;
  if (planned != null && cycle > planned) return null;
  return {
    on: cycleStartDate(item.started_on, len, cycle),
    cycle,
    remaining: planned == null ? null : planned - cycle + 1,
    until: planned == null ? null : cycleStartDate(item.started_on, len, planned),
  };
}

export interface ScheduleRow {
  cycle: number;
  firstDay: string;
  lastDay: string;
  state: "done" | "current" | "upcoming";
}

/**
 * The cycle-by-cycle plan — what the offline archive viewer has always shown and the live
 * app never did. An open-ended regimen lists its first `OPEN_ENDED_CYCLES` so the table has
 * an end.
 */
export function cycleSchedule(item: Schedule, todayIso: string): ScheduleRow[] {
  const len = lengthOf(item);
  const count = item.cycles_planned ?? OPEN_ENDED_CYCLES;
  const rows: ScheduleRow[] = [];
  for (let cycle = 1; cycle <= Math.min(count, MAX_CYCLE_NUMBER); cycle++) {
    const firstDay = cycleStartDate(item.started_on, len, cycle);
    const nextFirst = cycleStartDate(item.started_on, len, cycle + 1);
    const lastDay = cycleStartDate(nextFirst, 1, 0); // the day before the next cycle starts
    const state: ScheduleRow["state"] =
      todayIso < firstDay ? "upcoming" : todayIso > lastDay ? "done" : "current";
    rows.push({ cycle, firstDay, lastDay, state });
  }
  return rows;
}

/**
 * How far through the planned course, 0–1. Null for an open-ended regimen — there is no
 * finish line to draw a bar against, and inventing one would be a lie about the treatment.
 */
export function courseProgress(item: Schedule, todayIso: string): number | null {
  if (item.cycles_planned == null) return null;
  const len = lengthOf(item);
  const total = item.cycles_planned * len;
  const elapsed = daysBetween(item.started_on, todayIso);
  if (!Number.isFinite(elapsed) || total <= 0) return null;
  return Math.max(0, Math.min(1, elapsed / total));
}
