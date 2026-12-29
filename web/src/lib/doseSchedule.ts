/**
 * Dose schedules — the Tier-0 "when do I take this" model behind supplements & medications.
 *
 * TWIN (five-way): app/services/dose_schedule.py, Android ui/DoseSchedule.kt,
 * iOS UI/DoseSchedule.swift; the offline viewer imports this file. The fixture table is pinned by
 * doseSchedule.test.ts ↔ tests/test_dose_schedule.py ↔ TwinLogicTest.kt ↔ TwinLogicTests.swift
 * — change them together. The editor operations below are ported 1:1 to Android/iOS.
 *
 * PURE. No api, no prefs, no providers, no React — the archive viewer bundles this file by
 * SOURCE and its build fails on a forbidden import. Date maths runs on ISO days via UTC day
 * numbers, never local `Date` parsing, so a DST change can't shift a dose day.
 *
 * The API types are hand-written here (not `Schemas[...]`) on purpose: they narrow the
 * generated shapes to what the editors and the archive rows can rely on. doseSchedule.test.ts
 * fails `tsc` if they stop matching the generated contract's fields and nullability.
 */
import { effectiveTimeZone, formatDate, formatTime } from "@/lib/utils";

export type DosePattern = "daily" | "weekdays" | "interval" | "monthly" | "cycle" | "as_needed";
export type SlotLabel =
  | "wake"
  | "morning"
  | "before_breakfast"
  | "with_breakfast"
  | "after_breakfast"
  | "noon"
  | "before_lunch"
  | "with_lunch"
  | "after_lunch"
  | "afternoon"
  | "evening"
  | "before_dinner"
  | "with_dinner"
  | "after_dinner"
  | "night"
  | "bedtime";

/** One dose time. `time` "HH:MM" 24h, or null = "any time". */
export interface DoseSlot {
  time: string | null;
  label: SlotLabel | null;
}

export interface DoseSchedule {
  pattern: DosePattern;
  // weekdays: every N weeks (1–52) · interval: every N days (2–366) · monthly: every N months
  // (1–12) · 1 otherwise.
  every: number;
  weekdays: number[]; // 0 = Mon … 6 = Sun; non-empty iff pattern = weekdays
  month_day: number | null; // 1–28 iff monthly
  cycle_on: number | null; // 1–90 each iff cycle
  cycle_off: number | null;
  // Phase reference (ISO date). The server always fills it; the editor may leave it null.
  anchor_date: string | null;
  slots: DoseSlot[]; // [] iff as_needed, else 1–12
  remind: boolean;
  tz: string | null; // IANA zone the clock times are in; null = legacy day-granular reminders
}

export type PresetKey = "once" | "twice" | "thrice" | "four" | "meals" | "bedtime";

/** Display text, editor group and the default clock time applied when a label is picked. */
export const SLOT_LABELS: {
  value: SlotLabel;
  label: string;
  group: "routine" | "meals";
  defaultTime: string;
}[] = [
  { value: "wake", label: "On waking", group: "routine", defaultTime: "07:00" },
  { value: "morning", label: "In the morning", group: "routine", defaultTime: "08:00" },
  { value: "before_breakfast", label: "Before breakfast", group: "meals", defaultTime: "07:30" },
  { value: "with_breakfast", label: "With breakfast", group: "meals", defaultTime: "08:00" },
  { value: "after_breakfast", label: "After breakfast", group: "meals", defaultTime: "08:30" },
  { value: "noon", label: "At noon", group: "routine", defaultTime: "12:00" },
  { value: "before_lunch", label: "Before lunch", group: "meals", defaultTime: "12:00" },
  { value: "with_lunch", label: "With lunch", group: "meals", defaultTime: "12:30" },
  { value: "after_lunch", label: "After lunch", group: "meals", defaultTime: "13:00" },
  { value: "afternoon", label: "In the afternoon", group: "routine", defaultTime: "15:00" },
  { value: "evening", label: "In the evening", group: "routine", defaultTime: "18:00" },
  { value: "before_dinner", label: "Before dinner", group: "meals", defaultTime: "18:00" },
  { value: "with_dinner", label: "With dinner", group: "meals", defaultTime: "18:30" },
  { value: "after_dinner", label: "After dinner", group: "meals", defaultTime: "19:00" },
  { value: "night", label: "At night", group: "routine", defaultTime: "21:00" },
  { value: "bedtime", label: "At bedtime", group: "routine", defaultTime: "22:00" },
];

export const MAX_SLOTS = 12;
/** A cycle's reminders are one event per on-day per timed slot — cap the fan-out. */
export const CYCLE_REMINDER_CAP = 400;

/** Editor quick picks — the same on every client. */
export const SCHEDULE_PRESETS: { key: PresetKey; label: string; slots: DoseSlot[] }[] = [
  { key: "once", label: "Once a day", slots: [{ time: "08:00", label: null }] },
  {
    key: "twice",
    label: "Twice a day",
    slots: [
      { time: "08:00", label: null },
      { time: "20:00", label: null },
    ],
  },
  {
    key: "thrice",
    label: "3 times a day",
    slots: [
      { time: "08:00", label: null },
      { time: "14:00", label: null },
      { time: "20:00", label: null },
    ],
  },
  {
    key: "four",
    label: "4 times a day",
    slots: [
      { time: "08:00", label: null },
      { time: "12:00", label: null },
      { time: "16:00", label: null },
      { time: "20:00", label: null },
    ],
  },
  {
    key: "meals",
    label: "With meals",
    slots: [
      { time: "08:00", label: "with_breakfast" },
      { time: "12:30", label: "with_lunch" },
      { time: "18:30", label: "with_dinner" },
    ],
  },
  { key: "bedtime", label: "At bedtime", slots: [{ time: "22:00", label: "bedtime" }] },
];

export const PATTERN_OPTIONS: { value: DosePattern; label: string }[] = [
  { value: "daily", label: "Every day" },
  { value: "weekdays", label: "Specific days" },
  { value: "interval", label: "Every few days" },
  { value: "monthly", label: "Monthly" },
  { value: "cycle", label: "On/off cycle" },
  { value: "as_needed", label: "As needed" },
];

const WEEKDAY_SHORT = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const LEGACY_SLOTS = new Map<string, number>([
  ["daily", 1],
  ["twice_daily", 2],
  ["thrice_daily", 3],
]);
const EVERY_DAY = "0,1,2,3,4,5,6";

// --- ISO-day arithmetic (never local Date parsing) -------------------------

const DAY_MS = 86_400_000;
/** Always non-negative for a positive divisor — JS `%` is not, and days before the anchor
 *  are negative offsets. */
const floorMod = (a: number, b: number) => ((a % b) + b) % b;
function dayNumber(iso: string): number {
  const [y, m, d] = iso.slice(0, 10).split("-").map(Number);
  return Math.floor(Date.UTC(y, m - 1, d) / DAY_MS);
}
const weekdayOf = (dn: number) => floorMod(dn + 3, 7); // 1970-01-01 was a Thursday; Mon = 0
const mondayOf = (dn: number) => dn - weekdayOf(dn);
function monthIndex(iso: string): number {
  const [y, m] = iso.slice(0, 7).split("-").map(Number);
  return y * 12 + m;
}

function minutes(hhmm: string): number {
  const [h, m] = hhmm.split(":");
  return Number(h) * 60 + Number(m);
}
const hhmm = (mins: number) =>
  `${String(Math.floor(mins / 60)).padStart(2, "0")}:${String(mins % 60).padStart(2, "0")}`;

/** Whether `t` can be a dose slot's time: "HH:MM" 24h, ASCII digits only (the server's
 *  `DoseSlot` pattern). The old API stored reminder times unvalidated ("9:00"). */
const isClockTime = (t: string) => /^([01][0-9]|2[0-3]):[0-5][0-9]$/.test(t);

/** `now`'s calendar date (ISO) in `tz`. A zone this browser doesn't know reads as UTC, like
 *  the server's `local_today` — a stored zone must never break the page. Twins: Android
 *  `todayIn` (ui/DoseSchedule.kt), iOS `todayIn` (UI/DoseSchedule.swift). */
export function todayIn(tz: string, now: Date = new Date()): string {
  let zone = "UTC";
  try {
    new Intl.DateTimeFormat("en-US", { timeZone: tz });
    zone = tz;
  } catch {
    // unknown zone → UTC
  }
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone: zone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).formatToParts(now);
  const part = (type: string) => parts.find((p) => p.type === type)?.value ?? "";
  return `${part("year")}-${part("month")}-${part("day")}`;
}

// --- the twin functions -----------------------------------------

export function isDoseDay(s: DoseSchedule, dayIso: string): boolean {
  const day = dayNumber(dayIso);
  const a = s.anchor_date ? dayNumber(s.anchor_date) : day;
  switch (s.pattern) {
    case "as_needed":
      return false;
    case "daily":
      return true;
    case "weekdays":
      return (
        s.weekdays.includes(weekdayOf(day)) &&
        floorMod((mondayOf(day) - mondayOf(a)) / 7, s.every) === 0
      );
    case "interval":
      return floorMod(day - a, s.every) === 0;
    case "monthly":
      return (
        Number(dayIso.slice(8, 10)) === s.month_day &&
        floorMod(monthIndex(dayIso) - monthIndex(s.anchor_date ?? dayIso), s.every) === 0
      );
    case "cycle": {
      const on = s.cycle_on ?? 1;
      return floorMod(day - a, on + (s.cycle_off ?? 0)) < on;
    }
  }
}

/** Doses expected on `dayIso`: null for as-needed (nothing to be adherent to), else the slot
 *  count on a dose day and 0 otherwise. Active spans/course bounds are the caller's concern. */
export function expectedDoses(s: DoseSchedule, dayIso: string): number | null {
  if (s.pattern === "as_needed") return null;
  return isDoseDay(s, dayIso) ? s.slots.length : 0;
}

/** Timed slots ascending, untimed after them in their given order — the server's order. */
function orderSlots(slots: DoseSlot[]): DoseSlot[] {
  const timed = slots
    .filter((x) => x.time)
    .sort((a, b) => (a.time! < b.time! ? -1 : a.time! > b.time! ? 1 : 0));
  return [...timed, ...slots.filter((x) => !x.time)];
}

function blank(pattern: DosePattern, anchorDate: string | null): DoseSchedule {
  return {
    pattern,
    every: 1,
    weekdays: [],
    month_day: null,
    cycle_on: null,
    cycle_off: null,
    anchor_date: anchorDate,
    slots: [],
    remind: false,
    tz: null,
  };
}

/** The schedule a pre-schedule row means (`frequency` + reminder clock-times). A stored time
 *  that can't be a slot's ("9:00") is skipped, like the server's `legacy_schedule`. */
export function legacySchedule(
  frequency: string,
  anchorDate: string,
  reminderTimes: string[] = [],
): DoseSchedule {
  const anchor = anchorDate.slice(0, 10);
  const uniq = [...new Set(reminderTimes.filter(isClockTime))];
  if (LEGACY_SLOTS.has(frequency) || frequency === "weekly") {
    const n = Math.max(LEGACY_SLOTS.get(frequency) ?? 1, uniq.length);
    const slots = orderSlots(
      Array.from({ length: n }, (_, i) => ({ time: uniq[i] ?? null, label: null })),
    );
    const base = { ...blank("daily", anchor), slots, remind: uniq.length > 0 };
    if (frequency === "weekly") {
      return { ...base, pattern: "weekdays", weekdays: [weekdayOf(dayNumber(anchor))] };
    }
    return base;
  }
  return blank("as_needed", anchor);
}

/** The coarse legacy `frequency` a schedule reports to old clients and the public API. */
export function derivedFrequency(s: DoseSchedule): string {
  const n = s.slots.length;
  if (s.pattern === "as_needed") return "as_needed";
  const everyDay =
    s.pattern === "daily" ||
    (s.pattern === "weekdays" && s.every === 1 && s.weekdays.join(",") === EVERY_DAY);
  if (everyDay && n >= 1 && n <= 3) return ["daily", "twice_daily", "thrice_daily"][n - 1];
  if (s.pattern === "weekdays" && s.every === 1 && s.weekdays.length === 1 && n === 1) {
    return "weekly";
  }
  return "custom";
}

function joinAnd(items: string[]): string {
  if (items.length <= 1) return items.join("");
  return `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}`;
}

function cadence(s: DoseSchedule): string {
  if (s.pattern === "weekdays") {
    const names = s.weekdays.map((d) => WEEKDAY_SHORT[d]).join(", ");
    if (s.every === 1) {
      const days = s.weekdays.join(",");
      if (days === EVERY_DAY) return "Every day";
      if (days === "0,1,2,3,4") return "Weekdays";
      if (days === "5,6") return "Weekends";
      return names;
    }
    return `Every ${s.every} weeks on ${names}`;
  }
  if (s.pattern === "interval") return s.every === 2 ? "Every other day" : `Every ${s.every} days`;
  if (s.pattern === "monthly") {
    if (s.every === 1) return `Monthly on day ${s.month_day}`;
    return `Every ${s.every} months on day ${s.month_day}`;
  }
  if (s.pattern === "cycle") return `${s.cycle_on} days on, ${s.cycle_off} off`;
  return "Every day";
}

/** Human text for a slot label ("With breakfast"). */
export function slotLabelText(label: SlotLabel): string {
  return SLOT_LABELS.find((l) => l.value === label)?.label ?? label;
}

function labelDefault(label: SlotLabel): string {
  return SLOT_LABELS.find((l) => l.value === label)?.defaultTime ?? "08:00";
}

/** One plain-language line, e.g. "Mon, Wed, Fri · 08:00". Pass the platform
 *  clock formatter as `fmtTime` so the times read in the user's format. */
export function describeSchedule(
  s: DoseSchedule,
  fmtTime: (hhmm: string) => string = (t) => t,
): string {
  if (s.pattern === "as_needed") return "As needed";
  const items: string[] = [];
  for (const slot of s.slots) {
    if (slot.label) {
      const full = slotLabelText(slot.label);
      const text = full[0].toLowerCase() + full.slice(1);
      items.push(slot.time ? `${text} (${fmtTime(slot.time)})` : text);
    } else if (slot.time) {
      items.push(fmtTime(slot.time));
    }
  }
  const n = s.slots.length;
  const count = n === 1 ? "once a day" : n === 2 ? "twice a day" : `${n} times a day`;
  let out = cadence(s);
  if (n > 1 || items.length === 0) out += ` · ${count}`;
  if (items.length > 0) out += ` · ${joinAnd(items)}`;
  return out;
}

/** Clock times from `start` every `everyHours` while <= `end` (same day, no wrap), at most 12. */
export function evenlySpacedTimes(start: string, everyHours: number, end: string): string[] {
  // `|| 0`: a cleared number input hands us NaN.
  const step = Math.max(1, Math.trunc(everyHours) || 0) * 60;
  const out: string[] = [];
  const stop = minutes(end);
  for (let t = minutes(start); t <= stop && t < 24 * 60 && out.length < MAX_SLOTS; t += step) {
    out.push(hhmm(t));
  }
  return out;
}

type ScheduledRow = {
  schedule?: DoseSchedule | null;
  frequency: string;
  started_on: string | null;
  reminder_times?: string[];
};

/** The schedule a row means: the server's (always present on a live `SupplementOut`), else the
 *  legacy derivation — archives and cached snapshots predate the field. A missing anchor falls
 *  back to the start date, else `todayIso`. Always read through this, never `s.schedule`. */
export function scheduleOf(s: ScheduledRow, todayIso: string): DoseSchedule {
  const anchor = s.started_on ?? todayIso;
  if (s.schedule) {
    return s.schedule.anchor_date ? s.schedule : { ...s.schedule, anchor_date: anchor };
  }
  return legacySchedule(s.frequency, anchor, s.reminder_times ?? []);
}

/** Whether today is a dose day, on the schedule's OWN day: a zoned schedule is
 *  read on `todayIn(tz, now)` — the day its reminders fire on — and only a zoneless (legacy)
 *  one on `todayIso`, the viewer's day. Never the server's `due_today`: that was the server
 *  process's date, and an offline snapshot's is the day it was cached. Twins: Android/iOS
 *  `isDueToday`. */
export function isDueToday(s: ScheduledRow, todayIso: string, now: Date = new Date()): boolean {
  const day = s.schedule?.tz ? todayIn(s.schedule.tz, now) : todayIso;
  return isDoseDay(scheduleOf(s, day), day);
}

/** The day a dose taken at `takenAtIso` is filed under (its `taken_on`): a zoned schedule's own
 *  date at that instant, the day its reminders fire on and its doses are counted on, else
 *  `localDate`, the day picked. Twins: Android `quickDoseDay` (ui/QuickDoseSheet.kt), iOS
 *  `quickDoseDay` (Screens/QuickDoseSheet.swift). */
export function quickDoseDay(s: ScheduledRow, takenAtIso: string, localDate: string): string {
  const at = new Date(takenAtIso);
  return s.schedule?.tz && !Number.isNaN(at.getTime()) ? todayIn(s.schedule.tz, at) : localDate;
}

/** Whether any dose says when — a clock time or a label. A legacy `timing` ("morning") then
 *  adds nothing, or contradicts it, so summaries show that only while this is false.
 *  Twin: Android `slotsCarryWhen` (ui/SupplementsScreen.kt), iOS `slotsCarryWhen`
 *  (Screens/SupplementsScreen.swift). */
export function slotsCarryWhen(s: DoseSchedule): boolean {
  return s.slots.some((x) => !!x.time || !!x.label);
}

/** A new item's schedule: every day, one 08:00 dose, reminders off. */
export function defaultSchedule(tz: string | null): DoseSchedule {
  return { ...blank("daily", null), slots: [{ time: "08:00", label: null }], tz };
}

/** The zone new schedules are written in: the account's, else the device's. */
export function resolvedTimeZone(): string {
  return effectiveTimeZone() ?? "UTC";
}

// --- editor operations (pure; ported 1:1 to Android/iOS) --------------------

const usedTimes = (slots: DoseSlot[]) =>
  new Set(slots.map((x) => x.time).filter((t): t is string => !!t));

/** The first whole hour from `fromHour` (wrapping past 23:00 to 00:00) not in `used`. */
function nextFreeHour(fromHour: number, used: Set<string>): string | null {
  for (let i = 0; i < 24; i++) {
    const t = hhmm(floorMod(fromHour + i, 24) * 60);
    if (!used.has(t)) return t;
  }
  return null;
}

/** Switch pattern: seed the new pattern's inputs from today and reset the ones it ignores. */
export function setPattern(s: DoseSchedule, pattern: DosePattern, todayIso: string): DoseSchedule {
  const today = todayIso.slice(0, 10);
  const next: DoseSchedule = {
    ...s,
    pattern,
    every: 1,
    weekdays: [],
    month_day: null,
    cycle_on: null,
    cycle_off: null,
  };
  switch (pattern) {
    case "weekdays":
      next.weekdays = [weekdayOf(dayNumber(today))];
      break;
    case "interval":
      next.every = 2;
      next.anchor_date = today;
      break;
    case "monthly":
      next.month_day = Math.min(Number(today.slice(8, 10)), 28);
      next.anchor_date = today;
      break;
    case "cycle":
      next.cycle_on = 21;
      next.cycle_off = 7;
      next.anchor_date = today;
      break;
    case "as_needed":
      next.slots = [];
      next.remind = false;
      break;
    case "daily":
      break;
  }
  if (pattern !== "as_needed" && next.slots.length === 0) {
    next.slots = [{ time: "08:00", label: null }];
  }
  return next;
}

export function applyPreset(s: DoseSchedule, key: PresetKey): DoseSchedule {
  const preset = SCHEDULE_PRESETS.find((p) => p.key === key);
  if (!preset) return s;
  return { ...s, slots: preset.slots.map((x) => ({ ...x })) };
}

/** Add a time: 08:00 when nothing is timed yet, else the first free whole hour after the
 *  latest time (wrapping to 00:00). No-op at MAX_SLOTS. */
export function addSlot(s: DoseSchedule): DoseSchedule {
  if (s.slots.length >= MAX_SLOTS) return s;
  const used = usedTimes(s.slots);
  let time: string | null;
  if (used.size === 0) {
    time = "08:00";
  } else {
    const latest = Math.max(...[...used].map(minutes));
    time = nextFreeHour(Math.floor(latest / 60) + 1, used);
  }
  if (time == null) return s;
  return { ...s, slots: [...s.slots, { time, label: null }] };
}

/** Remove a time — never the last one of a scheduled item. */
export function removeSlot(s: DoseSchedule, index: number): DoseSchedule {
  if (s.pattern !== "as_needed" && s.slots.length <= 1) return s;
  return { ...s, slots: s.slots.filter((_, i) => i !== index) };
}

/** Set one slot's clock time; an emptied time input ("") means "any time". The label stays:
 *  a labelled slot typed to another time is a transient `timingConflicts` entry the editor
 *  asks about ("Use time only" / "Keep label time") — never silently cleared. */
export function setSlotTime(s: DoseSchedule, index: number, time: string | null): DoseSchedule {
  return {
    ...s,
    slots: s.slots.map((x, i) => (i === index ? { ...x, time: time || null } : x)),
  };
}

/** Set one slot's label. Choosing a label always gives the slot that label's default time;
 * clearing it (null) keeps the time. */
export function setSlotLabel(s: DoseSchedule, index: number, label: SlotLabel | null): DoseSchedule {
  return {
    ...s,
    slots: s.slots.map((x, i) => {
      if (i !== index) return x;
      return { time: label != null ? labelDefault(label) : x.time, label };
    }),
  };
}

// --- timing reconciliation ----------------
// TWIN: app/services/dose_schedule.py `timing_conflicts`/`timing_warning`, Android
// ui/DoseSchedule.kt, iOS UI/DoseSchedule.swift. TIMING_VECTORS are byte-identical in
// doseSchedule.test.ts ↔ tests/test_dose_schedule.py ↔ TwinLogicTest.kt ↔ TwinLogicTests.swift.

/** A labelled slot whose time is not its label's default ("At night" at 08:00). */
export interface TimingConflict {
  slot_index: number;
  label: SlotLabel;
  time: string;
  default_time: string;
}

/** The server's typed 422 `schedule_label_time_conflict` detail. */
export interface ScheduleTimingRefusal extends TimingConflict {
  code: "schedule_label_time_conflict";
  message: string;
}

export const TIMING_USE_TIME_ONLY = "Use time only";
export const TIMING_KEEP_LABEL_TIME = "Keep label time";
/** "Use 21:00" — keep the label, move to its own time. */
export const timingUseDefaultChoice = (defaultTime: string) => `Use ${defaultTime}`;
/** "Keep 08:00 without a label" — keep the time, drop the label. */
export const timingKeepTimeChoice = (time: string) => `Keep ${time} without a label`;

/** Derived, never stored. An untimed labelled slot is not a conflict. */
export function timingConflicts(s: DoseSchedule): TimingConflict[] {
  const out: TimingConflict[] = [];
  s.slots.forEach((x, i) => {
    if (x.label == null || x.time == null) return;
    // An unknown (future) label has no default to disagree with — skipped, like the twins.
    const def = SLOT_LABELS.find((l) => l.value === x.label)?.defaultTime;
    if (def != null && x.time !== def) {
      out.push({ slot_index: i, label: x.label, time: x.time, default_time: def });
    }
  });
  return out;
}

/** "Check timing: ‘At night’ is saved with 08:00." */
export function timingWarning(label: SlotLabel, time: string): string {
  return `Check timing: ‘${slotLabelText(label)}’ is saved with ${time}.`;
}

/** The polite announcement after a label is chosen: "Time set to 21:00 for ‘At night’." */
export function labelTimeAnnouncement(label: SlotLabel): string {
  return `Time set to ${labelDefault(label)} for ‘${slotLabelText(label)}’.`;
}

/** Keep `time` and drop the slot's label ("Use time only" / "Keep 08:00 without a label"). */
export function timingUseTimeOnly(s: DoseSchedule, index: number, time: string): DoseSchedule {
  return { ...s, slots: s.slots.map((x, i) => (i === index ? { time, label: null } : x)) };
}

/** Keep `label` at its own default time ("Keep label time" / "Use 21:00"). */
export function timingUseLabelTime(s: DoseSchedule, index: number, label: SlotLabel): DoseSchedule {
  return {
    ...s,
    slots: s.slots.map((x, i) => (i === index ? { time: labelDefault(label), label } : x)),
  };
}

/** The typed timing refusal in a 422 body's `detail`, or null for anything else (an unknown
 *  code or a malformed detail is a generic failure, never a targeted one). */
export function scheduleTimingRefusal(detail: unknown): ScheduleTimingRefusal | null {
  if (detail == null || typeof detail !== "object") return null;
  const d = detail as Record<string, unknown>;
  const str = (v: unknown) => typeof v === "string";
  if (
    d.code !== "schedule_label_time_conflict" ||
    !str(d.message) ||
    !Number.isInteger(d.slot_index) ||
    !SLOT_LABELS.some((l) => l.value === d.label) ||
    !str(d.time) ||
    !isClockTime(d.time as string) ||
    !str(d.default_time)
  ) {
    return null;
  }
  return {
    code: "schedule_label_time_conflict",
    message: d.message as string,
    slot_index: d.slot_index as number,
    label: d.label as SlotLabel,
    time: d.time as string,
    default_time: d.default_time as string,
  };
}

/** The draft row a refusal names. The server's `slot_index` counts its normalised order
 *  (timed ascending, untimed after), so map it back to this draft — and only when that
 *  slot's time is the refused one; otherwise null (never an arbitrary slot). */
export function refusalSlotIndex(
  slots: DoseSlot[],
  refusal: { slot_index: number; time: string },
): number | null {
  const order = slots
    .map((x, i) => ({ x, i }))
    .filter(({ x }) => x.time)
    .sort((a, b) => (a.x.time! < b.x.time! ? -1 : a.x.time! > b.x.time! ? 1 : 0))
    .concat(slots.map((x, i) => ({ x, i })).filter(({ x }) => !x.time));
  const hit = order[refusal.slot_index];
  return hit && hit.x.time === refusal.time ? hit.i : null;
}

/** Toggle a weekday (0 = Mon) in or out; the list stays sorted. */
export function toggleWeekday(s: DoseSchedule, day: number): DoseSchedule {
  const weekdays = s.weekdays.includes(day)
    ? s.weekdays.filter((d) => d !== day)
    : [...s.weekdays, day].sort((a, b) => a - b);
  return { ...s, weekdays };
}

/** Move the clock times to zone `tz`, the times themselves unchanged (18:00 stays 18:00): what
 *  "Use Zurich time" does after a move. Only ever on the person's own click. */
export function setZone(s: DoseSchedule, tz: string): DoseSchedule {
  return { ...s, tz };
}

/** Reminders on/off. Turning them on gives every untimed slot a time — its label's default,
 *  else the next free whole hour from 08:00 — because a reminder needs a clock time. A label
 *  default is never shifted: two doses at one label's time stay visible as the duplicate
 *  error, never a silent substitute time that would contradict the label. */
export function setRemind(s: DoseSchedule, on: boolean): DoseSchedule {
  if (!on) return { ...s, remind: false };
  const used = usedTimes(s.slots);
  const slots = s.slots.map((x) => {
    if (x.time) return x;
    const time: string | null = x.label ? labelDefault(x.label) : nextFreeHour(8, used);
    if (time) used.add(time);
    return { ...x, time };
  });
  return { ...s, slots, remind: true };
}

const inRange = (n: number | null, lo: number, hi: number) =>
  n != null && Number.isInteger(n) && n >= lo && n <= hi;

/** The first reason this schedule can't be saved, in words for the person, or null. */
export function scheduleProblem(s: DoseSchedule): string | null {
  const p = s.pattern;
  if (p === "as_needed") return null;
  const timed = s.slots.map((x) => x.time).filter((t): t is string => !!t);
  if (p === "weekdays" && s.weekdays.length === 0) return "Pick at least one day.";
  if (new Set(timed).size !== timed.length) return "Each time can only be used once.";
  if (s.remind && timed.length < s.slots.length) return "Add a time to every dose to get reminders.";
  if (p === "interval" && !inRange(s.every, 2, 366)) return "Repeat every 2 to 366 days.";
  if (p === "weekdays" && !inRange(s.every, 1, 52)) return "Repeat every 1 to 52 weeks.";
  if (p === "monthly" && !inRange(s.month_day, 1, 28)) return "Pick a day from 1 to 28.";
  if (p === "monthly" && !inRange(s.every, 1, 12)) return "Repeat every 1 to 12 months.";
  if (p === "cycle" && !(inRange(s.cycle_on, 1, 90) && inRange(s.cycle_off, 1, 90))) {
    return "Use 1 to 90 days on and off.";
  }
  if (p === "cycle" && s.remind && (s.cycle_on ?? 0) * timed.length > CYCLE_REMINDER_CAP) {
    return "Too many reminders for this cycle — use fewer times or turn reminders off.";
  }
  if (s.slots.length === 0) return "Add at least one time.";
  // Last, so a duplicate time (and every structural problem) is reported first.
  const conflict = timingConflicts(s)[0];
  if (conflict) return timingWarning(conflict.label, conflict.time);
  return null;
}

/** The body the editors send: the server's normal form, stamped with `tz`. Structure only:
 *  it never repairs a label/time conflict (the person chooses), so a changed schedule with
 *  one is blocked by `scheduleProblem`, and an untouched one is omitted from the PATCH. */
export function normalizeForSave(s: DoseSchedule, tz: string | null): DoseSchedule {
  const p = s.pattern;
  const repeats = p === "weekdays" || p === "interval" || p === "monthly";
  return {
    ...s,
    every: repeats ? s.every : 1,
    weekdays: p === "weekdays" ? [...new Set(s.weekdays)].sort((a, b) => a - b) : [],
    month_day: p === "monthly" ? s.month_day : null,
    cycle_on: p === "cycle" ? s.cycle_on : null,
    cycle_off: p === "cycle" ? s.cycle_off : null,
    slots: p === "as_needed" ? [] : orderSlots(s.slots),
    remind: p === "as_needed" ? false : s.remind,
    tz,
  };
}


// --- schedule-aware history availability ---------------
// TWIN: app/services/dose_schedule.py `adherence_availability`/`history_window`, Android
// ui/DoseSchedule.kt, iOS UI/DoseSchedule.swift. AVAILABILITY_VECTORS are byte-identical in
// doseSchedule.test.ts ↔ tests/test_dose_schedule.py ↔ TwinLogicTest.kt ↔ TwinLogicTests.swift.

/** Whether an adherence figure can exist yet (the server's `SupplementOut.adherence_availability`). */
export type AdherenceAvailability =
  | { status: "available" }
  | { status: "waiting"; minimum_days: number; available_on: string }
  | { status: "start_unknown" }
  | { status: "too_sparse" };

/** The adherence floors (= `ADHERENCE_MIN_*` in lib/supplements.ts and the server's
 *  `_MIN_ACTIVE_DAYS`/`_MIN_EXPECTED_DOSES`), the live 30-day window and the projection bound. */
export const AVAILABILITY_MIN_ACTIVE_DAYS = 3;
export const AVAILABILITY_MIN_EXPECTED_DOSES = 3;
export const AVAILABILITY_WINDOW_DAYS = 30;
export const AVAILABILITY_HORIZON_DAYS = 400;

const isoOfDay = (dn: number) => new Date(dn * DAY_MS).toISOString().slice(0, 10);

/** Active calendar days and expected doses inside `[windowStart, windowEnd]`, bounded
 *  inclusively by the regimen's own start and end; zero when they don't meet or the start is
 *  unknown. The viewer's frozen-history sentence states exactly these two numbers. */
export function historyWindow(
  s: DoseSchedule,
  startedOn: string | null,
  endedOn: string | null,
  windowStart: string | null,
  windowEnd: string,
): { days: number; expected: number } {
  if (!startedOn) return { days: 0, expected: 0 };
  const lo = windowStart && windowStart > startedOn ? windowStart : startedOn;
  const hi = endedOn && endedOn < windowEnd ? endedOn : windowEnd;
  if (hi < lo) return { days: 0, expected: 0 };
  const first = dayNumber(lo);
  const days = dayNumber(hi) - first + 1;
  let expected = 0;
  for (let i = 0; i < days; i++) expected += expectedDoses(s, isoOfDay(first + i)) ?? 0;
  return { days, expected };
}

/** Whether an adherence figure can exist for this regimen, and if not, when. Null for as
 *  needed; `start_unknown` without a start (never inferred from intakes); `available` when the
 *  supplied window already clears 3 active days and 3 expected doses (checked first, so an old
 *  regimen is never refused for a start beyond the horizon); else rolling 30-day windows are
 *  projected through at most 400 days, capped by the course end — the first day whose
 *  window clears the floors without that day's own doses (they may still be due) gives `waiting`
 *  (N = the days of history it takes, not days remaining), none gives `too_sparse`. */
export function adherenceAvailability(
  s: DoseSchedule,
  startedOn: string | null,
  endedOn: string | null,
  asOf: string,
  windowStart: string | null,
): AdherenceAvailability | null {
  if (s.pattern === "as_needed") return null;
  if (!startedOn) return { status: "start_unknown" };
  const now = historyWindow(s, startedOn, endedOn, windowStart, asOf);
  if (now.days >= AVAILABILITY_MIN_ACTIVE_DAYS && now.expected >= AVAILABILITY_MIN_EXPECTED_DOSES) {
    return { status: "available" };
  }
  const start = dayNumber(startedOn);
  const first = dayNumber(asOf) + 1;
  let last = dayNumber(asOf) + AVAILABILITY_HORIZON_DAYS;
  if (endedOn) last = Math.min(last, dayNumber(endedOn));
  if (last < first) return { status: "too_sparse" };
  const base = Math.max(start, first - (AVAILABILITY_WINDOW_DAYS - 1));
  // A start after the last projectable day (vectors H8/H9): nothing to project.
  if (base > last) return { status: "too_sparse" };
  const prefix = [0];
  for (let dn = base; dn <= last; dn++) prefix.push(prefix[prefix.length - 1] + (expectedDoses(s, isoOfDay(dn)) ?? 0));
  // One day past the last, so the day after a course's final dose can be promised too.
  for (let day = first; day <= last + 1; day++) {
    const lo = Math.max(start, day - (AVAILABILITY_WINDOW_DAYS - 1));
    if (lo > day) continue;
    // The day itself is active, but its own doses may still be due.
    const days = Math.min(day, last) - lo + 1;
    const expected = prefix[day - base] - prefix[lo - base];
    if (days >= AVAILABILITY_MIN_ACTIVE_DAYS && expected >= AVAILABILITY_MIN_EXPECTED_DOSES) {
      const needsDay = day - lo < AVAILABILITY_MIN_ACTIVE_DAYS;
      return { status: "waiting", minimum_days: day - base + (needsDay ? 1 : 0), available_on: isoOfDay(day) };
    }
  }
  return { status: "too_sparse" };
}

export type NextDue = { state: "scheduled"; on: string; time: string | null }
  | { state: "as_needed" | "finished" | "none" };

/** TWIN: app/services/dose_schedule.py, Android ui/DoseSchedule.kt, iOS UI/DoseSchedule.swift.
 * Resolve fold=0 explicitly: first exact instant for folds, pre-transition offset for gaps. */
export function doseDueAt(on: string, time: string, zone: string): Date {
  let tz = zone;
  try { new Intl.DateTimeFormat("en-US", { timeZone: tz }); } catch { tz = "UTC"; }
  const wall = dayNumber(on) * DAY_MS + minutes(time) * 60_000;
  const formatter = new Intl.DateTimeFormat("en-GB", { timeZone: tz, year: "numeric",
    month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
  const localWall = (instant: number) => {
    const parts = formatter.formatToParts(new Date(instant));
    const n = (key: string) => Number(parts.find(p => p.type === key)!.value);
    return Date.UTC(n("year"), n("month") - 1, n("day"), n("hour"), n("minute"));
  };
  const offsets = new Set([-36, -12, 0, 12, 36].map(h => {
    const instant = wall + h * 3_600_000;
    return localWall(instant) - instant;
  }));
  const candidates = [...offsets].map(offset => wall - offset);
  const exact = candidates.filter(candidate => localWall(candidate) === wall);
  return new Date(exact.length ? Math.min(...exact) : Math.max(...candidates));
}

/** TWIN: app/services/dose_schedule.py, Android ui/DoseSchedule.kt, iOS UI/DoseSchedule.swift.
 * Capacity only: earliest normalized slots are consumed, with no historical attribution.
 * Counts must name this exact civil day. At most 400 candidate dates; equality remains due. */
export function nextDue(s: DoseSchedule, startedOn: string | null, endedOn: string | null,
  at: Date, handledToday: number, legacyZone: string, handledOn: string | null): NextDue {
  if (s.pattern === "as_needed") return { state: "as_needed" };
  const zone = s.tz ?? legacyZone;
  const today = todayIn(zone, at);
  if (handledOn !== today) return { state: "none" };
  const first = startedOn && startedOn > today ? startedOn : today;
  const slots = orderSlots(s.slots);
  for (let i = 0; i < 400; i++) {
    const on = new Date((dayNumber(first) + i) * DAY_MS).toISOString().slice(0, 10);
    if (endedOn && on > endedOn) return { state: "finished" };
    if (startedOn && on < startedOn) continue;
    if (!expectedDoses(s, on)) continue;
    // Consume normalized capacity first, then compare resolved instants (DST can reorder them).
    const remaining = slots.slice(on === today ? Math.max(0, handledToday) : 0)
      .map(slot => ({ slot, due: slot.time ? doseDueAt(on, slot.time, zone).getTime() : Infinity }))
      .sort((a, b) => a.due - b.due);
    for (const { slot, due } of remaining) {
      if (due >= at.getTime()) {
        return { state: "scheduled", on, time: slot.time };
      }
    }
  }
  return { state: "none" };
}

/** Render timed instants in the account zone through the canonical formatters. Untimed
 * civil dates stay dates. The archive supplies its own prefix and never a live clock. */
export function nextDueLabel(result: NextDue, zone: string, prefix = "Next due"): string | null {
  if (result.state === "as_needed") return "As needed";
  if (result.state === "finished") return "Course finished";
  if (result.state !== "scheduled") return null;
  if (!result.time) return `${prefix}: ${formatDate(result.on)}`;
  const instant = doseDueAt(result.on, result.time, zone).toISOString();
  return `${prefix}: ${formatDate(instant)} · ${formatTime(instant)}`;
}


/** TWIN: Android ui/DoseSchedule.kt, iOS UI/DoseSchedule.swift; Python next_due count-day guard.
 * Live zoneless counts have no server-day stamp, so withhold until that exact day is known.
 * Explicit intake readers still pass null until their read succeeds. */
export function regimenNextDueLabel(s: ScheduledRow & { ended_on: string | null; active: boolean },
  handledToday: number | null, at: Date): string | null {
  const zone = effectiveTimeZone() ?? "UTC";
  const schedule = scheduleOf(s, todayIn(zone, at));
  if (!s.active || ["daily", "as_needed"].includes(schedule.pattern) || handledToday == null || schedule.tz == null) return null;
  return nextDueLabel(nextDue(schedule, s.started_on, s.ended_on, at, handledToday, zone,
    todayIn(schedule.tz, at)), schedule.tz);
}

// --- bounded account-day planned count ------------------------------------
// TWIN: app/services/dose_schedule.py `planned_doses`, Android ui/DoseSchedule.kt, iOS
// UI/DoseSchedule.swift. planned_cases in tests/fixtures/nutrient_interpretation.json are run by
// doseSchedule.test.ts ↔ tests/test_dose_schedule.py ↔ NutrientInterpretationTest.kt ↔
// NutrientInterpretationTests.swift.
// Recurrence stays in expectedDoses; this only selects the known bounds and the account day.

export type ScheduledSpanRow = ScheduledRow & {
  active: boolean;
  ended_on: string | null;
  spans?: { started_on: string; ended_on: string | null }[] | null;
};

/** Doses the schedule plans on its own civil `dayIso`: 0 outside the recorded spans or the
 *  legacy start/end, null when the bounds are unknown (an inactive row with an open end). */
function plannedOnScheduleDay(row: ScheduledSpanRow, dayIso: string): number | null {
  const spans = row.spans ?? [];
  if (row.ended_on != null && dayIso > row.ended_on) return 0;
  if (spans.length > 0) {
    const span = spans.find((s) => s.started_on <= dayIso &&
      (s.ended_on == null || dayIso <= s.ended_on));
    if (!span) return 0;
    if (!row.active && span.ended_on == null) return null;
  } else {
    if (row.started_on == null) return null;
    if (dayIso < row.started_on) return 0;
    if (!row.active && row.ended_on == null) return null;
  }
  return expectedDoses(scheduleOf(row, dayIso), dayIso);
}

/** Doses planned on `accountDay` in `accountZone`. Timed slots resolve with `doseDueAt` in the
 *  schedule's zone (else the account zone) and land on their account-zone day; untimed and
 *  legacy slots keep their calendar date. Null for as needed or unknown bounds. */
export function plannedDoses(row: ScheduledSpanRow, accountDay: string, accountZone: string): number | null {
  const schedule = scheduleOf(row, accountDay);
  if (schedule.pattern === "as_needed") return null;
  let count = 0;
  for (let offset = -2; offset <= 2; offset += 1) {
    const on = isoOfDay(dayNumber(accountDay) + offset);
    const expected = plannedOnScheduleDay(row, on);
    if (expected === 0) continue;
    for (const slot of schedule.slots) {
      const day = slot.time == null ? on : todayIn(accountZone,
        doseDueAt(on, slot.time, schedule.tz ?? accountZone));
      if (day !== accountDay) continue;
      if (expected == null) return null;
      count += 1;
    }
  }
  return count;
}
