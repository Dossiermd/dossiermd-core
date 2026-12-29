/**
 * The dose-schedule twin. FIXTURES is the shared table
 * and is pinned
 * identically in tests/test_dose_schedule.py, android/app/src/test/java/com/dossiermd/TwinLogicTest.kt
 * and ios/DossierMDTests/TwinLogicTests.swift — change all four together. The editor-op cases
 * O1–O7 are pinned in the two mobile suites too.
 */
import { afterEach, describe, expect, it } from "vitest";
import {
  addSlot,
  nextDue,
  nextDueLabel,
  regimenNextDueLabel,
  doseDueAt,
  applyPreset,
  CYCLE_REMINDER_CAP,
  defaultSchedule,
  derivedFrequency,
  describeSchedule,
  type DosePattern,
  type DoseSchedule,
  type DoseSlot,
  evenlySpacedTimes,
  expectedDoses,
  isDoseDay,
  isDueToday,
  legacySchedule,
  MAX_SLOTS,
  normalizeForSave,
  PATTERN_OPTIONS,
  quickDoseDay,
  removeSlot,
  resolvedTimeZone,
  SCHEDULE_PRESETS,
  scheduleOf,
  scheduleProblem,
  setPattern,
  setRemind,
  setSlotLabel,
  setSlotTime,
  setZone,
  SLOT_LABELS,
  type SlotLabel,
  slotLabelText,
  slotsCarryWhen,
  todayIn,
  toggleWeekday,
  labelTimeAnnouncement,
  refusalSlotIndex,
  scheduleTimingRefusal,
  TIMING_KEEP_LABEL_TIME,
  TIMING_USE_TIME_ONLY,
  timingConflicts,
  timingKeepTimeChoice,
  timingUseDefaultChoice,
  timingUseLabelTime,
  timingUseTimeOnly,
  adherenceAvailability,
  historyWindow,
  plannedDoses,
  type ScheduledSpanRow,
} from "./doseSchedule";
import nutrientVectors from "../../../tests/fixtures/nutrient_interpretation.json";
import type { Schemas } from "./schema";
import { formatDate, formatTime, setUserTimeZone } from "./utils";

const A = "2026-09-07"; // a Monday

function S(over: Partial<DoseSchedule> & Pick<DoseSchedule, "pattern">): DoseSchedule {
  return {
    every: 1,
    weekdays: [],
    month_day: null,
    cycle_on: null,
    cycle_off: null,
    anchor_date: A,
    slots: [],
    remind: false,
    tz: null,
    ...over,
  };
}

function slot(time: string | null = null, label: DoseSlot["label"] = null): DoseSlot {
  return { time, label };
}

const times = (s: DoseSchedule) => s.slots.map((x) => x.time);

type Fixture = [
  id: string,
  sched: DoseSchedule,
  days: [iso: string, doseDay: boolean, expected: number | null][],
  desc: string,
  freq: string,
];

const FIXTURES: Fixture[] = [
  ["F1", S({ pattern: "daily", slots: [slot("08:00"), slot("20:00")] }),
    [["2026-09-07", true, 2], ["2026-09-10", true, 2]],
    "Every day · twice a day · 08:00 and 20:00", "twice_daily"],
  ["F2", S({ pattern: "weekdays", weekdays: [0, 2, 4], slots: [slot("08:00")] }),
    [["2026-09-07", true, 1], ["2026-09-08", false, 0], ["2026-09-09", true, 1], ["2026-09-13", false, 0]],
    "Mon, Wed, Fri · 08:00", "custom"],
  ["F3", S({ pattern: "weekdays", weekdays: [0], every: 2, slots: [slot("08:00", "with_breakfast")] }),
    [["2026-09-07", true, 1], ["2026-09-14", false, 0], ["2026-09-21", true, 1], ["2026-08-31", false, 0], ["2026-08-24", true, 1]],
    "Every 2 weeks on Mon · with breakfast (08:00)", "custom"],
  ["F4", S({ pattern: "interval", every: 3, slots: [slot()] }),
    [["2026-09-07", true, 1], ["2026-09-08", false, 0], ["2026-09-10", true, 1], ["2026-09-04", true, 1], ["2026-09-05", false, 0]],
    "Every 3 days · once a day", "custom"],
  ["F5", S({ pattern: "interval", every: 2, slots: [slot("22:00", "bedtime")] }),
    [["2026-09-08", false, 0], ["2026-09-09", true, 1]],
    "Every other day · at bedtime (22:00)", "custom"],
  ["F6", S({ pattern: "monthly", month_day: 15, every: 2, slots: [slot("09:00")] }),
    [["2026-09-15", true, 1], ["2026-10-15", false, 0], ["2026-11-15", true, 1], ["2026-11-14", false, 0], ["2026-07-15", true, 1], ["2026-08-15", false, 0]],
    "Every 2 months on day 15 · 09:00", "custom"],
  ["F7", S({ pattern: "monthly", month_day: 1, slots: [slot("09:00")] }),
    [["2026-10-01", true, 1], ["2026-10-02", false, 0]],
    "Monthly on day 1 · 09:00", "custom"],
  ["F8", S({ pattern: "cycle", cycle_on: 21, cycle_off: 7, slots: [slot("20:00")] }),
    [["2026-09-07", true, 1], ["2026-09-27", true, 1], ["2026-09-28", false, 0], ["2026-10-04", false, 0], ["2026-10-05", true, 1], ["2026-09-06", false, 0], ["2026-08-17", true, 1]],
    "21 days on, 7 off · 20:00", "custom"],
  ["F9", S({ pattern: "as_needed" }), [["2026-09-07", false, null]], "As needed", "as_needed"],
  ["F10", S({ pattern: "weekdays", weekdays: [0, 1, 2, 3, 4], slots: [slot("07:30", "before_breakfast"), slot("13:00"), slot(null, "bedtime")] }),
    [["2026-09-11", true, 3], ["2026-09-12", false, 0]],
    "Weekdays · 3 times a day · before breakfast (07:30), 13:00 and at bedtime", "custom"],
  ["F11", S({ pattern: "weekdays", weekdays: [0, 1, 2, 3, 4, 5, 6], slots: [slot("08:00")] }),
    [["2026-09-12", true, 1]], "Every day · 08:00", "daily"],
  ["F12", S({ pattern: "weekdays", weekdays: [5, 6], slots: [slot("10:00")] }),
    [["2026-09-12", true, 1], ["2026-09-11", false, 0]], "Weekends · 10:00", "custom"],
  ["F13", S({ pattern: "daily", slots: [slot("08:00", "with_breakfast"), slot("12:30", "with_lunch"), slot("18:30", "with_dinner")] }),
    [["2026-09-07", true, 3]],
    "Every day · 3 times a day · with breakfast (08:00), with lunch (12:30) and with dinner (18:30)", "thrice_daily"],
  ["F14", S({ pattern: "daily", slots: [slot()] }), [["2026-09-07", true, 1]], "Every day · once a day", "daily"],
  ["F15", S({ pattern: "weekdays", weekdays: [3], slots: [slot("09:00")] }),
    [["2026-09-10", true, 1], ["2026-09-11", false, 0]], "Thu · 09:00", "weekly"],
];

describe("twin fixture table", () => {
  it.each(FIXTURES)("%s", (id, sched, days, desc, freq) => {
    for (const [iso, doseDay, expected] of days) {
      expect(isDoseDay(sched, iso), `${id} ${iso}`).toBe(doseDay);
      expect(expectedDoses(sched, iso), `${id} ${iso}`).toBe(expected);
    }
    expect(describeSchedule(sched)).toBe(desc);
    expect(derivedFrequency(sched)).toBe(freq);
  });

  it("pins all fifteen rows", () => {
    expect(FIXTURES.map((f) => f[0])).toEqual(Array.from({ length: 15 }, (_, i) => `F${i + 1}`));
  });

  it("F13 is the `meals` preset verbatim", () => {
    expect(SCHEDULE_PRESETS.find((p) => p.key === "meals")?.slots).toEqual(FIXTURES[12][1].slots);
  });
});

describe("describeSchedule", () => {
  it("routes every clock time through the platform formatter", () => {
    const s = S({ pattern: "daily", slots: [slot("08:00"), slot("20:00", "bedtime")] });
    expect(describeSchedule(s, (t) => `<${t}>`)).toBe(
      "Every day · twice a day · <08:00> and at bedtime (<20:00>)",
    );
  });
});

describe("legacySchedule (rows written before schedules existed)", () => {
  it("twice-daily with two reminder times → daily, both timed, reminding", () => {
    const s = legacySchedule("twice_daily", A, ["09:00", "21:00"]);
    expect([s.pattern, times(s), s.remind, s.tz]).toEqual(["daily", ["09:00", "21:00"], true, null]);
  });

  it("weekly anchors to the anchor date's weekday, one untimed slot", () => {
    const s = legacySchedule("weekly", "2026-09-10", []);
    expect([s.pattern, s.weekdays, s.every, times(s), s.remind]).toEqual([
      "weekdays", [3], 1, [null], false,
    ]);
  });

  it("thrice-daily with no reminders → three untimed slots", () => {
    const s = legacySchedule("thrice_daily", A, []);
    expect([s.pattern, s.slots.length, s.remind]).toEqual(["daily", 3, false]);
  });

  it("as_needed and anything unknown → as_needed", () => {
    for (const f of ["as_needed", "bogus", "constructor"]) {
      const s = legacySchedule(f, A, []);
      expect([s.pattern, s.slots, s.remind, s.tz]).toEqual(["as_needed", [], false, null]);
    }
  });

  it("twice-daily with ONE reminder time keeps two doses and reminds at the one time", () => {
    const s = legacySchedule("twice_daily", A, ["09:00"]);
    expect(times(s)).toEqual(["09:00", null]);
    expect(s.remind).toBe(true);
  });

  it("never drops a reminder time: max(n, unique times), timed slots ascending", () => {
    const s = legacySchedule("daily", A, ["21:00", "09:00", "21:00"]);
    expect(times(s)).toEqual(["09:00", "21:00"]);
  });

  // More reminder times than the frequency's doses keeps every time. Pinned
  // identically in TwinLogicTest.kt and TwinLogicTests.swift.
  it("a daily item with two reminder times reads as twice a day", () => {
    const s = legacySchedule("daily", "2026-09-07", ["08:00", "20:00"]);
    expect([s.pattern, times(s), s.remind, derivedFrequency(s)]).toEqual([
      "daily", ["08:00", "20:00"], true, "twice_daily",
    ]);
  });

  it("a weekly item with two reminder times keeps both on its weekday", () => {
    const s = legacySchedule("weekly", "2026-09-10", ["09:00", "21:00"]);
    expect([s.pattern, s.weekdays, times(s), s.remind, derivedFrequency(s)]).toEqual([
      "weekdays", [3], ["09:00", "21:00"], true, "custom",
    ]);
  });

  // The old API stored reminder times unvalidated ("9:00" fits the column). A time that can't
  // be a dose slot's ("HH:MM", ASCII digits) is skipped, exactly like the server's
  // `legacy_schedule` (tests/test_dose_schedule.py test_legacy_schedule_skips_malformed_times,
  // same rows) — kept, it would be a slot the editor and the server both reject.
  it("skips a stored reminder time that can't be a dose time, like the server", () => {
    let s = legacySchedule("twice_daily", A, ["9:00", "21:00"]);
    expect([times(s), s.remind]).toEqual([["21:00", null], true]);
    s = legacySchedule("daily", A, ["9am", "0٨:0٠", "25:00"]);
    expect([times(s), s.remind]).toEqual([[null], false]);
    s = legacySchedule("weekly", "2026-09-10", ["9:00"]);
    expect([s.weekdays, times(s), s.remind]).toEqual([[3], [null], false]);
  });
});

describe("evenlySpacedTimes", () => {
  it("steps from start while <= end, same day, at most 12", () => {
    expect(evenlySpacedTimes("06:00", 8, "23:59")).toEqual(["06:00", "14:00", "22:00"]);
    expect(evenlySpacedTimes("08:00", 4, "20:00")).toEqual(["08:00", "12:00", "16:00", "20:00"]);
    expect(evenlySpacedTimes("08:00", 1, "23:59")).toEqual(
      Array.from({ length: 12 }, (_, i) => `${String(8 + i).padStart(2, "0")}:00`),
    );
  });
});

describe("constants (verbatim)", () => {
  it("SLOT_LABELS carries the label, group and default time of all sixteen labels", () => {
    expect(SLOT_LABELS.map((l) => [l.value, l.label, l.group, l.defaultTime])).toEqual([
      ["wake", "On waking", "routine", "07:00"],
      ["morning", "In the morning", "routine", "08:00"],
      ["before_breakfast", "Before breakfast", "meals", "07:30"],
      ["with_breakfast", "With breakfast", "meals", "08:00"],
      ["after_breakfast", "After breakfast", "meals", "08:30"],
      ["noon", "At noon", "routine", "12:00"],
      ["before_lunch", "Before lunch", "meals", "12:00"],
      ["with_lunch", "With lunch", "meals", "12:30"],
      ["after_lunch", "After lunch", "meals", "13:00"],
      ["afternoon", "In the afternoon", "routine", "15:00"],
      ["evening", "In the evening", "routine", "18:00"],
      ["before_dinner", "Before dinner", "meals", "18:00"],
      ["with_dinner", "With dinner", "meals", "18:30"],
      ["after_dinner", "After dinner", "meals", "19:00"],
      ["night", "At night", "routine", "21:00"],
      ["bedtime", "At bedtime", "routine", "22:00"],
    ]);
    expect(slotLabelText("with_lunch")).toBe("With lunch");
  });

  it("SCHEDULE_PRESETS are the same quick picks on every client", () => {
    expect(SCHEDULE_PRESETS.map((p) => [p.key, p.label, p.slots])).toEqual([
      ["once", "Once a day", [slot("08:00")]],
      ["twice", "Twice a day", [slot("08:00"), slot("20:00")]],
      ["thrice", "3 times a day", [slot("08:00"), slot("14:00"), slot("20:00")]],
      ["four", "4 times a day", [slot("08:00"), slot("12:00"), slot("16:00"), slot("20:00")]],
      ["meals", "With meals", [slot("08:00", "with_breakfast"), slot("12:30", "with_lunch"), slot("18:30", "with_dinner")]],
      ["bedtime", "At bedtime", [slot("22:00", "bedtime")]],
    ]);
  });

  it("PATTERN_OPTIONS lists the six patterns in editor order", () => {
    expect(PATTERN_OPTIONS).toEqual([
      { value: "daily", label: "Every day" },
      { value: "weekdays", label: "Specific days" },
      { value: "interval", label: "Every few days" },
      { value: "monthly", label: "Monthly" },
      { value: "cycle", label: "On/off cycle" },
      { value: "as_needed", label: "As needed" },
    ]);
    expect([MAX_SLOTS, CYCLE_REMINDER_CAP]).toEqual([12, 400]);
  });

  it("defaultSchedule is every day at 08:00, reminders off, in the given zone", () => {
    expect(defaultSchedule("Europe/London")).toEqual({
      pattern: "daily",
      every: 1,
      weekdays: [],
      month_day: null,
      cycle_on: null,
      cycle_off: null,
      anchor_date: null,
      slots: [slot("08:00")],
      remind: false,
      tz: "Europe/London",
    });
  });
});

describe("scheduleOf / isDueToday (read through these — archives predate `schedule`)", () => {
  const TODAY = "2026-09-10"; // a Thursday

  it("prefers the stored schedule", () => {
    const stored = S({ pattern: "weekdays", weekdays: [2], slots: [slot("08:00")] });
    const s = scheduleOf({ schedule: stored, frequency: "daily", started_on: A }, TODAY);
    expect(s).toEqual(stored);
  });

  it("fills a stored schedule's missing anchor from started_on", () => {
    const stored = S({ pattern: "interval", every: 2, anchor_date: null, slots: [slot("08:00")] });
    const s = scheduleOf({ schedule: stored, frequency: "custom", started_on: "2026-09-01" }, TODAY);
    expect(s.anchor_date).toBe("2026-09-01");
  });

  it("falls back to legacySchedule when `schedule` is missing", () => {
    const row = { frequency: "twice_daily", started_on: A, reminder_times: ["09:00", "21:00"] };
    expect(scheduleOf(row, TODAY)).toEqual(legacySchedule("twice_daily", A, ["09:00", "21:00"]));
    expect(scheduleOf({ ...row, schedule: null }, TODAY).pattern).toBe("daily");
  });

  it("anchors a legacy row with no start date on today", () => {
    const s = scheduleOf({ frequency: "weekly", started_on: null }, TODAY);
    expect([s.anchor_date, s.weekdays]).toEqual([TODAY, [3]]);
  });

  it("isDueToday computes a zoneless schedule on the given day", () => {
    const monOnly = S({ pattern: "weekdays", weekdays: [0], slots: [slot("08:00")] });
    expect(isDueToday({ schedule: monOnly, frequency: "weekly", started_on: A }, TODAY)).toBe(false);
    expect(isDueToday({ schedule: monOnly, frequency: "weekly", started_on: A }, "2026-09-14")).toBe(true);
    expect(isDueToday({ frequency: "as_needed", started_on: A }, TODAY)).toBe(false);
  });

  // One day basis, the schedule's own. The server's `due_today` was its process
  // (UTC) date, and an offline snapshot's is the day it was cached — both disagree with the
  // reminder, which fires on the schedule's local day. Pinned identically in TwinLogicTest.kt
  // and TwinLogicTests.swift.
  it("isDueToday reads a zoned schedule on ITS local day, never the server's due_today", () => {
    const monInAuckland = S({
      pattern: "weekdays",
      weekdays: [0],
      slots: [slot("08:00")],
      tz: "Pacific/Auckland",
    });
    // Sunday 20:00 UTC is already Monday 09:00 in Auckland: due, whatever the viewer's day
    // (Sunday in London) or a stale `due_today: false` says.
    const sundayUtc = new Date("2026-09-27T20:00:00Z");
    const row = { schedule: monInAuckland, due_today: false, frequency: "weekly", started_on: A };
    expect(isDueToday(row, "2026-09-27", sundayUtc)).toBe(true);
    // Monday 12:00 UTC is Tuesday 01:00 in Auckland: not due, though the viewer's day is Monday.
    const mondayUtc = new Date("2026-09-28T12:00:00Z");
    const stale = { ...row, due_today: true };
    expect(isDueToday(stale, "2026-09-28", mondayUtc)).toBe(false);
  });
});

// TWIN: Android QuickDoseRowsTest.kt, iOS QuickDoseRowsTests.swift.
describe("quickDoseDay", () => {
  const row = (tz: string | null) => ({ frequency: "daily", started_on: null, schedule: defaultSchedule(tz) });
  it("files a dose on its schedule's own day", () => {
    // 23:30 in London on the 9th is already the 10th in Auckland.
    expect(quickDoseDay(row("Pacific/Auckland"), "2026-09-09T22:30:00Z", "2026-09-09")).toBe("2026-09-10");
    expect(quickDoseDay(row("Australia/Sydney"), "2026-09-09T23:30:00Z", "2026-09-09")).toBe("2026-09-10");
    expect(quickDoseDay(row(null), "2026-09-09T23:30:00Z", "2026-09-09")).toBe("2026-09-09");
    expect(quickDoseDay(row("Australia/Sydney"), "not-an-instant", "2026-09-09")).toBe("2026-09-09");
  });
});

describe("todayIn", () => {
  it("is the calendar day in the zone, not the viewer's", () => {
    const at = new Date("2026-09-27T20:00:00Z");
    expect(todayIn("Pacific/Auckland", at)).toBe("2026-09-28");
    expect(todayIn("UTC", at)).toBe("2026-09-27");
    expect(todayIn("America/Los_Angeles", new Date("2026-09-27T04:05:00Z"))).toBe("2026-09-26");
  });

  it("reads a zone this browser doesn't know as UTC, like the server's local_today", () => {
    expect(todayIn("Not/AZone", new Date("2026-09-27T20:00:00Z"))).toBe("2026-09-27");
  });
});

describe("editor operations (twin: ported 1:1 to Android/iOS)", () => {
  const daily = S({ pattern: "daily", anchor_date: null, slots: [slot("08:00")] });

  it("Specific days starts on today's weekday, every week", () => {
    const s = setPattern(FIXTURES[13][1], "weekdays", "2026-09-10");
    expect([s.pattern, s.weekdays, s.every]).toEqual(["weekdays", [3], 1]);
  });

  it("Monthly clamps the day to 28 and anchors on today", () => {
    const s = setPattern(daily, "monthly", "2026-09-30");
    expect([s.pattern, s.month_day, s.every, s.anchor_date]).toEqual(["monthly", 28, 1, "2026-09-30"]);
  });

  it("On/off cycle defaults to 21 on, 7 off from today", () => {
    const s = setPattern(daily, "cycle", "2026-09-10");
    expect([s.cycle_on, s.cycle_off, s.anchor_date, s.every]).toEqual([21, 7, "2026-09-10", 1]);
  });

  it("As needed clears the times; going back to a schedule restores one 08:00 slot", () => {
    const prn = setPattern({ ...daily, remind: true }, "as_needed", "2026-09-10");
    expect([prn.slots, prn.remind]).toEqual([[], false]);
    expect(setPattern(prn, "daily", "2026-09-10").slots).toEqual([slot("08:00")]);
  });

  it("Every few days starts every 2 days from today", () => {
    const s = setPattern(daily, "interval", "2026-09-10");
    expect([s.every, s.anchor_date]).toEqual([2, "2026-09-10"]);
  });

  it("resets the fields the new pattern does not use", () => {
    const cyc = setPattern(daily, "cycle", "2026-09-10");
    const back = setPattern(setPattern(cyc, "monthly", "2026-09-10"), "weekdays", "2026-09-10");
    expect([back.month_day, back.cycle_on, back.cycle_off, back.every]).toEqual([null, null, null, 1]);
    expect(setPattern(back, "daily", "2026-09-10").weekdays).toEqual([]);
    expect(setPattern(back, "daily", "2026-09-10").slots).toEqual(back.slots);
  });

  it("Add a time picks the next free whole hour", () => {
    expect(times(addSlot(S({ pattern: "daily", slots: [slot("08:00"), slot("20:00")] })))).toEqual([
      "08:00", "20:00", "21:00",
    ]);
    expect(times(addSlot(S({ pattern: "daily", slots: [slot("23:00")] })))).toEqual(["23:00", "00:00"]);
    expect(times(addSlot(S({ pattern: "daily", slots: [slot()] })))).toEqual([null, "08:00"]);
    expect(times(addSlot(S({ pattern: "daily", slots: [slot("20:30"), slot("21:00")] })))).toEqual([
      "20:30", "21:00", "22:00",
    ]);
    expect(addSlot(S({ pattern: "daily", slots: [slot("08:00")] })).slots[1].label).toBeNull();
  });

  it("Add a time is a no-op at 12", () => {
    const full = S({ pattern: "daily", slots: evenlySpacedTimes("08:00", 1, "23:59").map((t) => slot(t)) });
    expect(addSlot(full).slots).toHaveLength(MAX_SLOTS);
  });

  // This replaces the old rule "a customised time is kept": choosing a
  // label always brings its default time, so a new label can never contradict its time.
  it("a label always brings its default time; clearing it keeps the time", () => {
    const untimed = S({ pattern: "daily", slots: [slot()] });
    expect(setSlotLabel(untimed, 0, "with_dinner").slots[0]).toEqual(slot("18:30", "with_dinner"));
    const breakfast = S({ pattern: "daily", slots: [slot("08:00", "with_breakfast")] });
    expect(setSlotLabel(breakfast, 0, "with_lunch").slots[0]).toEqual(slot("12:30", "with_lunch"));
    const custom = S({ pattern: "daily", slots: [slot("09:15", "with_breakfast")] });
    expect(setSlotLabel(custom, 0, "with_lunch").slots[0]).toEqual(slot("12:30", "with_lunch"));
    expect(setSlotLabel(breakfast, 0, null).slots[0]).toEqual(slot("08:00"));
    const plain = S({ pattern: "daily", slots: [slot("08:00")] });
    expect(setSlotLabel(plain, 0, "bedtime").slots[0]).toEqual(slot("22:00", "bedtime"));
    expect(setSlotLabel(defaultSchedule("Europe/London"), 0, "night").slots).toEqual([slot("21:00", "night")]);
  });

  it("a typed time keeps the label as a visible conflict; save normalisation never repairs it", () => {
    const changed = setSlotTime(S({ pattern: "daily", slots: [slot("21:00", "night")] }), 0, "08:00");
    expect(timingConflicts(changed)).toEqual([
      { slot_index: 0, label: "night", time: "08:00", default_time: "21:00" },
    ]);
    expect(scheduleProblem(changed)).toBe("Check timing: ‘At night’ is saved with 08:00.");
    expect(normalizeForSave(changed, "Europe/London").slots).toEqual(changed.slots);
    // A label-only untimed slot stays readable: not a conflict.
    expect(timingConflicts(S({ pattern: "daily", slots: [slot(null, "bedtime")] }))).toEqual([]);
  });

  it("timing choice copy is exact", () => {
    expect([TIMING_USE_TIME_ONLY, TIMING_KEEP_LABEL_TIME]).toEqual(["Use time only", "Keep label time"]);
    expect(timingUseDefaultChoice("21:00")).toBe("Use 21:00");
    expect(timingKeepTimeChoice("08:00")).toBe("Keep 08:00 without a label");
    expect(labelTimeAnnouncement("night")).toBe("Time set to 21:00 for ‘At night’.");
  });

  it("decodes only the typed timing refusal", () => {
    const wire = JSON.parse(TIMING_REFUSAL_WIRE);
    expect(scheduleTimingRefusal(wire.detail)).toEqual(wire.detail);
    expect(scheduleTimingRefusal({ ...wire.detail, code: "regimen_class_invalid" })).toBeNull();
    expect(scheduleTimingRefusal({ ...wire.detail, slot_index: "0" })).toBeNull();
    expect(scheduleTimingRefusal({ ...wire.detail, label: "dawn" })).toBeNull();
    expect(scheduleTimingRefusal({ ...wire.detail, time: "8:00" })).toBeNull();
    expect(scheduleTimingRefusal("Check timing")).toBeNull();
    expect(scheduleTimingRefusal(null)).toBeNull();
  });

  it("removeSlot removes, but refuses to leave a scheduled item with no time", () => {
    const two = S({ pattern: "daily", slots: [slot("08:00"), slot("20:00")] });
    expect(times(removeSlot(two, 0))).toEqual(["20:00"]);
    const one = S({ pattern: "daily", slots: [slot("08:00")] });
    expect(removeSlot(one, 0)).toEqual(one);
  });

  it("setSlotTime sets one slot's time; an emptied input means any time", () => {
    const two = S({ pattern: "daily", slots: [slot("08:00"), slot("20:00", "bedtime")] });
    expect(setSlotTime(two, 1, "21:30").slots[1]).toEqual(slot("21:30", "bedtime"));
    expect(setSlotTime(two, 0, "").slots[0]).toEqual(slot());
    expect(setSlotTime(two, 0, null).slots[0]).toEqual(slot());
  });

  it("applyPreset copies the preset's slots and leaves reminders alone", () => {
    const s = applyPreset({ ...daily, remind: true }, "twice");
    expect([times(s), s.remind]).toEqual([["08:00", "20:00"], true]);
    s.slots[0].time = "07:00";
    expect(SCHEDULE_PRESETS[1].slots[0].time).toBe("08:00"); // a copy, never the shared table
  });

  it("toggleWeekday adds and removes a day, keeping the list sorted", () => {
    const s = S({ pattern: "weekdays", weekdays: [3], slots: [slot("08:00")] });
    expect(toggleWeekday(toggleWeekday(s, 0), 4).weekdays).toEqual([0, 3, 4]);
    expect(toggleWeekday(s, 3).weekdays).toEqual([]);
  });

  // The same vector: TwinLogicTest.kt, TwinLogicTests.swift and tests/test_supplement_schedule.py.
  it("setZone moves only the zone, and saving keeps it", () => {
    const sydney = { ...S({ pattern: "daily", slots: [slot("18:00")] }), remind: true, tz: "Australia/Sydney" };
    const moved = setZone(sydney, "Europe/London");
    expect(moved).toEqual({ ...sydney, tz: "Europe/London" });
    expect(normalizeForSave(moved, moved.tz)).toEqual(moved);
  });

  it("setRemind(true) gives every untimed slot a time: its label's default, else the next free hour", () => {
    const s = setRemind(
      S({ pattern: "daily", slots: [slot("08:00"), slot(null, "with_dinner"), slot()] }),
      true,
    );
    expect(s.remind).toBe(true);
    expect(times(s)).toEqual(["08:00", "18:30", "09:00"]);
    const off = setRemind(s, false);
    expect([off.remind, times(off)]).toEqual([false, ["08:00", "18:30", "09:00"]]);
  });

  // The silent collision shift is gone (Kotlin/Swift carry the same rule): a
  // label's default that another dose already uses stays the default, and the duplicate is
  // the visible "Each time can only be used once." — a substitute 09:00 would contradict
  // "With breakfast".
  it("setRemind(true) keeps a taken label default as a visible duplicate", () => {
    const fill = (...slots: DoseSlot[]) => times(setRemind(S({ pattern: "daily", slots }), true));
    expect(fill(slot("08:00"), slot(null, "with_breakfast"))).toEqual(["08:00", "08:00"]);
    expect(fill(slot(null, "bedtime"), slot(null, "bedtime"))).toEqual(["22:00", "22:00"]);
    // A default nobody uses is the default; an unlabelled slot still takes a free hour.
    expect(fill(slot("08:00"), slot(null, "with_lunch"))).toEqual(["08:00", "12:30"]);
    expect(fill(slot(null, "with_breakfast"), slot())).toEqual(["08:00", "09:00"]);
    const filled = setRemind(
      S({ pattern: "daily", slots: [slot("08:00"), slot(null, "with_breakfast")] }),
      true,
    );
    expect(scheduleProblem(filled)).toBe("Each time can only be used once.");
    expect(filled.slots[1]).toEqual(slot("08:00", "with_breakfast"));
  });

  it("scheduleProblem names each problem exactly", () => {
    const cases: [DoseSchedule, string][] = [
      [S({ pattern: "weekdays", weekdays: [], slots: [slot("08:00")] }), "Pick at least one day."],
      [S({ pattern: "daily", slots: [slot("08:00"), slot("08:00")] }), "Each time can only be used once."],
      [S({ pattern: "daily", slots: [slot("08:00"), slot()], remind: true }), "Add a time to every dose to get reminders."],
      [S({ pattern: "interval", every: 1, slots: [slot("08:00")] }), "Repeat every 2 to 366 days."],
      [S({ pattern: "interval", every: 367, slots: [slot("08:00")] }), "Repeat every 2 to 366 days."],
      [S({ pattern: "weekdays", weekdays: [0], every: 53, slots: [slot("08:00")] }), "Repeat every 1 to 52 weeks."],
      [S({ pattern: "weekdays", weekdays: [0], every: 0, slots: [slot("08:00")] }), "Repeat every 1 to 52 weeks."],
      [S({ pattern: "monthly", month_day: 29, slots: [slot("08:00")] }), "Pick a day from 1 to 28."],
      [S({ pattern: "monthly", month_day: null, slots: [slot("08:00")] }), "Pick a day from 1 to 28."],
      [S({ pattern: "monthly", month_day: 1, every: 13, slots: [slot("08:00")] }), "Repeat every 1 to 12 months."],
      [S({ pattern: "cycle", cycle_on: 21, cycle_off: null, slots: [slot("08:00")] }), "Use 1 to 90 days on and off."],
      [S({ pattern: "cycle", cycle_on: 91, cycle_off: 7, slots: [slot("08:00")] }), "Use 1 to 90 days on and off."],
      [
        S({ pattern: "cycle", cycle_on: 90, cycle_off: 7, remind: true, slots: evenlySpacedTimes("08:00", 1, "12:00").map((t) => slot(t)) }),
        "Too many reminders for this cycle — use fewer times or turn reminders off.",
      ],
      [S({ pattern: "daily", slots: [] }), "Add at least one time."],
    ];
    for (const [s, message] of cases) expect(scheduleProblem(s)).toBe(message);
  });

  it("scheduleProblem is null for a sound schedule, a cycle at the cap, and as needed", () => {
    expect(scheduleProblem(S({ pattern: "daily", slots: [slot("08:00"), slot()] }))).toBeNull();
    const atCap = S({ pattern: "cycle", cycle_on: 80, cycle_off: 7, remind: true, slots: evenlySpacedTimes("08:00", 1, "12:00").map((t) => slot(t)) });
    expect(scheduleProblem(atCap)).toBeNull(); // 80 × 5 = 400
    expect(scheduleProblem(S({ pattern: "as_needed" }))).toBeNull();
  });

  it("normalizeForSave orders slots, tidies days, resets unused fields and stamps the zone", () => {
    const s = normalizeForSave(
      S({
        pattern: "weekdays",
        weekdays: [4, 0, 4],
        slots: [slot(null, "bedtime"), slot("20:00"), slot("08:00")],
        remind: true,
        month_day: 3,
        cycle_on: 2,
        cycle_off: 2,
      }),
      "Europe/London",
    );
    expect(s.weekdays).toEqual([0, 4]);
    expect(times(s)).toEqual(["08:00", "20:00", null]);
    expect([s.month_day, s.cycle_on, s.cycle_off, s.tz, s.remind]).toEqual([null, null, null, "Europe/London", true]);
    const d = normalizeForSave(S({ pattern: "daily", every: 5, weekdays: [1], slots: [slot("08:00")] }), null);
    expect([d.every, d.weekdays, d.tz]).toEqual([1, [], null]);
    const prn = normalizeForSave(S({ pattern: "as_needed", slots: [slot("08:00")], remind: true }), "UTC");
    expect([prn.slots, prn.remind]).toEqual([[], false]);
  });
});

describe("slotsCarryWhen (twin: Android/iOS `slotsCarryWhen`)", () => {
  it("is true once any dose has a clock time or a label", () => {
    expect(slotsCarryWhen(S({ pattern: "daily", slots: [slot(), slot("08:00")] }))).toBe(true);
    expect(slotsCarryWhen(S({ pattern: "daily", slots: [slot(null, "bedtime")] }))).toBe(true);
  });

  it("is false for untimed, unlabelled doses and for as needed", () => {
    expect(slotsCarryWhen(S({ pattern: "daily", slots: [slot(), slot()] }))).toBe(false);
    expect(slotsCarryWhen(S({ pattern: "as_needed" }))).toBe(false);
  });
});

// The API types above are hand-written narrowings of the generated contract (every field
// present — a response always carries them all). These fail `tsc`, not vitest, when the
// contract gains, drops, renames or re-nulls a field; the runtime assertion only keeps the
// test from being empty.
type Gen = Schemas["DoseSchedule"];
type GenSlot = Schemas["DoseSlot"];
/** Every field present, `undefined` removed — what a server response holds. */
type Present<T> = { [K in keyof T]-?: Exclude<T[K], undefined> };
type Same<A, B> = [A] extends [B] ? ([B] extends [A] ? true : false) : false;

describe("the hand-written types match the generated contract", () => {
  it("has the same fields with the same types and nullability", () => {
    const agree: [
      Same<keyof DoseSchedule, keyof Gen>,
      Same<keyof DoseSlot, keyof GenSlot>,
      Same<Omit<DoseSchedule, "slots">, Omit<Present<Gen>, "slots">>,
      Same<DoseSlot, Present<GenSlot>>,
      Same<DosePattern, Gen["pattern"]>,
      Same<SlotLabel, NonNullable<GenSlot["label"]>>,
      // So an editor's schedule is always a valid request body.
      DoseSchedule extends Gen ? true : false,
    ] = [true, true, true, true, true, true, true];
    expect(agree.every(Boolean)).toBe(true);
  });
});

describe("resolvedTimeZone", () => {
  afterEach(() => setUserTimeZone(null));

  it("uses the account's zone when set, else the device's", () => {
    setUserTimeZone("Australia/Sydney");
    expect(resolvedTimeZone()).toBe("Australia/Sydney");
    setUserTimeZone(null);
    expect(resolvedTimeZone()).toBe(Intl.DateTimeFormat().resolvedOptions().timeZone);
  });
});


// Byte-identical NEXT_DUE_VECTORS in tests/test_dose_schedule.py, TwinLogicTest.kt, TwinLogicTests.swift.
const NEXT_DUE_VECTORS = `[
{"id":"N1","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-07T08:00:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-09-14","time":"08:00"},"handled_on":"2026-09-07"},
{"id":"N1-end","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":"2026-09-13","at":"2026-09-07T08:00:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"finished"},"handled_on":"2026-09-07"},
{"id":"N2","schedule":{"pattern":"weekdays","every":1,"weekdays":[0,2,4],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-08T06:00:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-09-09","time":"08:00"},"handled_on":"2026-09-08"},
{"id":"N3","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":null,"label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-07T12:00:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-09-07","time":null},"handled_on":"2026-09-07"},
{"id":"N3-handled","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":null,"label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-07T12:00:00Z","handled_today":1,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-09-14","time":null},"handled_on":"2026-09-07"},
{"id":"weekday-anchor-1","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"20:00","label":null},{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-07T06:00:00Z","handled_today":1,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-09-07","time":"20:00"},"handled_on":"2026-09-07"},
{"id":"weekday-anchor-2","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"20:00","label":null},{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-07T06:00:00Z","handled_today":2,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-09-14","time":"08:00"},"handled_on":"2026-09-07"},
{"id":"N5","schedule":{"pattern":"interval","every":366,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":"2027-09-08","at":"2026-09-08T12:00:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2027-09-08","time":"08:00"},"handled_on":"2026-09-08"},
{"id":"Z1-spring","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"01:30","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-01-01","ended_on":null,"at":"2026-03-29T01:15:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-03-29","time":"01:30"},"due_at":"2026-03-29T01:30:00Z","handled_on":"2026-03-29"},
{"id":"Z1-fold-first","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"01:30","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-01-01","ended_on":null,"at":"2026-10-25T00:15:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-10-25","time":"01:30"},"due_at":"2026-10-25T00:30:00Z","handled_on":"2026-10-25"},
{"id":"Z1-fold-second","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"01:30","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-01-01","ended_on":null,"at":"2026-10-25T01:15:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-10-26","time":"01:30"},"due_at":"2026-10-26T01:30:00Z","handled_on":"2026-10-25"},
{"id":"Z2","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Asia/Kathmandu"},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-06T18:30:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-09-07","time":"08:00"},"due_at":"2026-09-07T02:15:00Z","handled_on":"2026-09-07"},
{"id":"Z2-unknown","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Unknown/Zone"},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-07T07:15:00Z","handled_today":0,"legacy_zone":"Asia/Kathmandu","expected":{"state":"scheduled","on":"2026-09-07","time":"08:00"},"due_at":"2026-09-07T08:00:00Z","handled_on":"2026-09-07"},
{"id":"equality","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-07T07:00:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-09-07","time":"08:00"},"handled_on":"2026-09-07"},
{"id":"legacy-zone","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":null},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-06T18:30:00Z","handled_today":0,"legacy_zone":"Asia/Kathmandu","expected":{"state":"scheduled","on":"2026-09-07","time":"08:00"},"handled_on":"2026-09-07"},
{"id":"future-start","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-15","ended_on":null,"at":"2026-09-07T06:00:00Z","handled_today":2,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-09-21","time":"08:00"},"handled_on":"2026-09-07"},
{"id":"ended","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":"2026-09-07","at":"2026-09-08T06:00:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"finished"},"handled_on":"2026-09-08"},
{"id":"PRN","schedule":{"pattern":"as_needed","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-08T06:00:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"as_needed"},"handled_on":"2026-09-08"},
{"id":"future-course","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2028-01-01","ended_on":null,"at":"2026-09-08T06:00:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2028-01-03","time":"08:00"},"handled_on":"2026-09-08"},
{"id":"Z1-spring-instant-order","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"01:30","label":null},{"time":"02:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-01-01","ended_on":null,"at":"2026-03-29T00:30:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-03-29","time":"02:00"},"due_at":"2026-03-29T01:00:00Z","handled_on":"2026-03-29"},
{"id":"Z1-spring-capacity-order","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"01:30","label":null},{"time":"02:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-01-01","ended_on":null,"at":"2026-03-29T00:30:00Z","handled_today":1,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-03-29","time":"02:00"},"due_at":"2026-03-29T01:00:00Z","handled_on":"2026-03-29"},
{"id":"Z1-fold-equality","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"01:30","label":null},{"time":"02:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-01-01","ended_on":null,"at":"2026-10-25T00:30:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-10-25","time":"01:30"},"due_at":"2026-10-25T00:30:00Z","handled_on":"2026-10-25"},
{"id":"Z1-fold-after-first","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"01:30","label":null},{"time":"02:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-01-01","ended_on":null,"at":"2026-10-25T00:45:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-10-25","time":"02:00"},"due_at":"2026-10-25T02:00:00Z","handled_on":"2026-10-25"},
{"id":"legacy-server-next-day","schedule":{"pattern":"weekdays","every":1,"weekdays":[6],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-06","slots":[{"time":null,"label":null}],"remind":false,"tz":null},"started_on":"2026-09-01","ended_on":null,"at":"2026-09-07T00:30:00Z","handled_today":0,"legacy_zone":"America/Los_Angeles","handled_on":"2026-09-07","expected":{"state":"none"}},
{"id":"legacy-unknown-count-day","schedule":{"pattern":"weekdays","every":1,"weekdays":[6],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-06","slots":[{"time":null,"label":null}],"remind":false,"tz":null},"started_on":"2026-09-01","ended_on":null,"at":"2026-09-07T00:30:00Z","handled_today":0,"legacy_zone":"America/Los_Angeles","handled_on":null,"expected":{"state":"none"}},
{"id":"legacy-exact-count-day","schedule":{"pattern":"weekdays","every":1,"weekdays":[6],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-06","slots":[{"time":null,"label":null}],"remind":false,"tz":null},"started_on":"2026-09-01","ended_on":null,"at":"2026-09-07T00:30:00Z","handled_today":1,"legacy_zone":"America/Los_Angeles","handled_on":"2026-09-06","expected":{"state":"scheduled","on":"2026-09-13","time":null}},
{"id":"zoned-exact-count-day","schedule":{"pattern":"weekdays","every":1,"weekdays":[6],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-06","slots":[{"time":null,"label":null}],"remind":false,"tz":"America/Los_Angeles"},"started_on":"2026-09-01","ended_on":null,"at":"2026-09-07T00:30:00Z","handled_today":1,"legacy_zone":"America/Los_Angeles","handled_on":"2026-09-06","expected":{"state":"scheduled","on":"2026-09-13","time":null}},
{"id":"zoned-wrong-count-day","schedule":{"pattern":"weekdays","every":1,"weekdays":[6],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-06","slots":[{"time":null,"label":null}],"remind":false,"tz":"America/Los_Angeles"},"started_on":"2026-09-01","ended_on":null,"at":"2026-09-07T00:30:00Z","handled_today":0,"legacy_zone":"America/Los_Angeles","handled_on":"2026-09-07","expected":{"state":"none"}}
]`;

describe("next due (injected instant, schedule zone, bounded civil days)", () => {
  for (const v of JSON.parse(NEXT_DUE_VECTORS)) {
    it(v.id, () => {
      const result = nextDue(v.schedule, v.started_on, v.ended_on, new Date(v.at), v.handled_today, v.legacy_zone,
        v.handled_on);
      expect(result).toEqual(v.expected);
      if (v.due_at && result.state === "scheduled" && result.time) {
        expect(doseDueAt(result.on, result.time, v.schedule.tz ?? v.legacy_zone).toISOString()).toBe(new Date(v.due_at).toISOString());
      }
    });
  }
});

it("formats next due in the account zone, without inventing an untimed clock", () => {
  setUserTimeZone("America/Los_Angeles");
  try {
    const result = {state: "scheduled" as const, on: "2026-09-07", time: "08:00"};
    const instant = "2026-09-07T02:15:00Z";
    expect(nextDueLabel(result, "Asia/Kathmandu")).toBe(`Next due: ${formatDate(instant)} · ${formatTime(instant)}`);
    expect(nextDueLabel({...result, time: null}, "Asia/Kathmandu")).toBe(`Next due: ${formatDate(result.on)}`);
    const row = {frequency: "weekly", schedule: S({pattern: "weekdays", weekdays: [0], slots: [slot("08:00")]}), started_on: A, ended_on: null, active: true};
    expect(regimenNextDueLabel(row, null, new Date("2026-09-07T00:00:00Z"))).toBeNull();
  } finally { setUserTimeZone(null); }
});

// The exact wire body every save-flow test stubs (web, Android, iOS).
const TIMING_REFUSAL_WIRE = `{"detail":{"code":"schedule_label_time_conflict","message":"Check timing: ‘At night’ is saved with 08:00.","slot_index":0,"label":"night","time":"08:00","default_time":"21:00"}}`;

// Byte-identical TIMING_VECTORS in tests/test_dose_schedule.py, TwinLogicTest.kt, TwinLogicTests.swift.
const TIMING_VECTORS = `[
{"id":"T1","slots":[{"time":"08:00","label":null}],"remind":false,"op":"label","index":0,"value":"night","expected":{"slots":[{"time":"21:00","label":"night"}],"remind":false,"conflicts":[],"problem":null,"announcement":"Time set to 21:00 for ‘At night’."}},
{"id":"T2","slots":[{"time":"09:15","label":"with_breakfast"}],"remind":false,"op":"label","index":0,"value":"night","expected":{"slots":[{"time":"21:00","label":"night"}],"remind":false,"conflicts":[],"problem":null,"announcement":"Time set to 21:00 for ‘At night’."}},
{"id":"T3","slots":[{"time":"22:00","label":"bedtime"}],"remind":false,"op":"label","index":0,"value":null,"expected":{"slots":[{"time":"22:00","label":null}],"remind":false,"conflicts":[],"problem":null,"announcement":null}},
{"id":"T4","slots":[{"time":"21:00","label":"night"}],"remind":false,"op":"time","index":0,"value":"08:00","expected":{"slots":[{"time":"08:00","label":"night"}],"remind":false,"conflicts":[{"slot_index":0,"label":"night","time":"08:00","default_time":"21:00"}],"problem":"Check timing: ‘At night’ is saved with 08:00.","announcement":null}},
{"id":"T4-time-only","slots":[{"time":"08:00","label":"night"}],"remind":false,"op":"time_only","index":0,"value":"08:00","expected":{"slots":[{"time":"08:00","label":null}],"remind":false,"conflicts":[],"problem":null,"announcement":null}},
{"id":"T4-label-time","slots":[{"time":"08:00","label":"night"}],"remind":false,"op":"label_time","index":0,"value":"night","expected":{"slots":[{"time":"21:00","label":"night"}],"remind":false,"conflicts":[],"problem":null,"announcement":null}},
{"id":"T5","slots":[{"time":"08:00","label":null},{"time":"21:00","label":null}],"remind":false,"op":"label","index":0,"value":"night","expected":{"slots":[{"time":"21:00","label":"night"},{"time":"21:00","label":null}],"remind":false,"conflicts":[],"problem":"Each time can only be used once.","announcement":"Time set to 21:00 for ‘At night’."}},
{"id":"T5-precedence","slots":[{"time":"08:00","label":"night"},{"time":"09:00","label":null}],"remind":false,"op":"time","index":1,"value":"08:00","expected":{"slots":[{"time":"08:00","label":"night"},{"time":"08:00","label":null}],"remind":false,"conflicts":[{"slot_index":0,"label":"night","time":"08:00","default_time":"21:00"}],"problem":"Each time can only be used once.","announcement":null}},
{"id":"T8","slots":[{"time":null,"label":"with_breakfast"},{"time":null,"label":"with_breakfast"}],"remind":false,"op":"remind","index":0,"value":true,"expected":{"slots":[{"time":"08:00","label":"with_breakfast"},{"time":"08:00","label":"with_breakfast"}],"remind":true,"conflicts":[],"problem":"Each time can only be used once.","announcement":null}},
{"id":"T9-use-default","slots":[{"time":"08:00","label":null},{"time":"12:00","label":null}],"remind":false,"op":"label_time","index":0,"value":"night","expected":{"slots":[{"time":"21:00","label":"night"},{"time":"12:00","label":null}],"remind":false,"conflicts":[],"problem":null,"announcement":null}},
{"id":"T9-keep-time","slots":[{"time":"08:00","label":"night"},{"time":"12:00","label":null}],"remind":false,"op":"time_only","index":0,"value":"08:00","expected":{"slots":[{"time":"08:00","label":null},{"time":"12:00","label":null}],"remind":false,"conflicts":[],"problem":null,"announcement":null}},
{"id":"U1","slots":[{"time":"21:00","label":"dawn"}],"remind":false,"op":"time","index":0,"value":"21:00","expected":{"slots":[{"time":"21:00","label":"dawn"}],"remind":false,"conflicts":[],"problem":null,"announcement":null}},
{"id":"R1","slots":[{"time":"08:00","label":null},{"time":"12:00","label":null}],"remind":false,"op":"target","index":0,"value":"08:00","expected":{"target":0}},
{"id":"R2","slots":[{"time":"12:00","label":null},{"time":"08:00","label":null}],"remind":false,"op":"target","index":0,"value":"08:00","expected":{"target":1}},
{"id":"R3","slots":[{"time":"08:00","label":null},{"time":"12:00","label":null}],"remind":false,"op":"target","index":0,"value":"09:00","expected":{"target":null}},
{"id":"R4","slots":[{"time":"08:00","label":null},{"time":"12:00","label":null}],"remind":false,"op":"target","index":2,"value":"08:00","expected":{"target":null}}
]`;

describe("timing reconciliation vectors", () => {
  for (const v of JSON.parse(TIMING_VECTORS)) {
    it(v.id, () => {
      const s = S({ pattern: "daily", slots: v.slots, remind: v.remind });
      if (v.op === "target") {
        expect(refusalSlotIndex(s.slots, { slot_index: v.index, time: v.value })).toBe(v.expected.target);
        return;
      }
      const after =
        v.op === "label" ? setSlotLabel(s, v.index, v.value)
        : v.op === "time" ? setSlotTime(s, v.index, v.value)
        : v.op === "remind" ? setRemind(s, v.value)
        : v.op === "time_only" ? timingUseTimeOnly(s, v.index, v.value)
        : timingUseLabelTime(s, v.index, v.value);
      expect(after.slots).toEqual(v.expected.slots);
      expect(after.remind).toBe(v.expected.remind);
      expect(timingConflicts(after)).toEqual(v.expected.conflicts);
      expect(scheduleProblem(after)).toBe(v.expected.problem);
      const announcement = v.op === "label" && v.value ? labelTimeAnnouncement(v.value) : null;
      expect(announcement).toBe(v.expected.announcement);
    });
  }
});

// Byte-identical AVAILABILITY_VECTORS in tests/test_dose_schedule.py, TwinLogicTest.kt, TwinLogicTests.swift.
const AVAILABILITY_VECTORS = `[
{"id":"H1-1","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"waiting","minimum_days":3,"available_on":"2026-09-10"},"window":{"days":1,"expected":1}},
{"id":"H1-2","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null},{"time":"20:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"waiting","minimum_days":3,"available_on":"2026-09-09"},"window":{"days":1,"expected":2}},
{"id":"H1-3","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null},{"time":"14:00","label":null},{"time":"20:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"waiting","minimum_days":3,"available_on":"2026-09-09"},"window":{"days":1,"expected":3}},
{"id":"H2","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"waiting","minimum_days":15,"available_on":"2026-09-22"},"window":{"days":1,"expected":1}},
{"id":"H2-day15","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"as_of":"2026-09-21","window_start":"2026-08-23","expected":{"status":"available"},"window":{"days":15,"expected":3}},
{"id":"H3","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-08","ended_on":null,"as_of":"2026-09-08","window_start":"2026-08-10","expected":{"status":"waiting","minimum_days":21,"available_on":"2026-09-29"},"window":{"days":1,"expected":0}},
{"id":"H4-monthly","schedule":{"pattern":"monthly","every":1,"weekdays":[],"month_day":7,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"too_sparse"},"window":{"days":1,"expected":1}},
{"id":"H4-yearly","schedule":{"pattern":"monthly","every":12,"weekdays":[],"month_day":7,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"too_sparse"},"window":{"days":1,"expected":1}},
{"id":"H5-unknown-start","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":null,"ended_on":null,"as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"start_unknown"},"window":{"days":0,"expected":0}},
{"id":"H5-prn","schedule":{"pattern":"as_needed","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"as_of":"2026-09-07","window_start":"2026-08-09","expected":null,"window":{"days":1,"expected":0}},
{"id":"H5-course","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":"2026-09-08","as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"too_sparse"},"window":{"days":1,"expected":1}},
{"id":"H6-archive","schedule":{"pattern":"monthly","every":1,"weekdays":[],"month_day":7,"cycle_on":null,"cycle_off":null,"anchor_date":"2024-01-01","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2024-01-01","ended_on":null,"as_of":"2026-09-30","window_start":"2024-01-01","expected":{"status":"available"},"window":{"days":1004,"expected":33}},
{"id":"H6-live","schedule":{"pattern":"monthly","every":1,"weekdays":[],"month_day":7,"cycle_on":null,"cycle_off":null,"anchor_date":"2024-01-01","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2024-01-01","ended_on":null,"as_of":"2026-09-30","window_start":"2026-09-01","expected":{"status":"too_sparse"},"window":{"days":30,"expected":1}},
{"id":"H7","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"as_of":"2026-09-14","window_start":"2026-09-07","expected":{"status":"waiting","minimum_days":15,"available_on":"2026-09-22"},"window":{"days":8,"expected":2}},
{"id":"H8-start-after-end","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-20","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-20","ended_on":"2026-09-08","as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"too_sparse"},"window":{"days":0,"expected":0}},
{"id":"H10-window-slides","schedule":{"pattern":"cycle","every":1,"weekdays":[],"month_day":null,"cycle_on":2,"cycle_off":27,"anchor_date":"2026-01-01","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-01-01","ended_on":null,"as_of":"2026-01-10","window_start":"2025-12-12","expected":{"status":"too_sparse"},"window":{"days":10,"expected":2}},
{"id":"H11-course-end","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":"2026-09-09","as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"waiting","minimum_days":3,"available_on":"2026-09-10"},"window":{"days":1,"expected":1}},
{"id":"H9-start-beyond-400","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2028-01-01","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2028-01-01","ended_on":null,"as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"too_sparse"},"window":{"days":0,"expected":0}}
]`;

describe("history availability vectors", () => {
  for (const v of JSON.parse(AVAILABILITY_VECTORS)) {
    it(v.id, () => {
      expect(adherenceAvailability(v.schedule, v.started_on, v.ended_on, v.as_of, v.window_start)).toEqual(v.expected);
      expect(historyWindow(v.schedule, v.started_on, v.ended_on, v.window_start, v.as_of)).toEqual(v.window);
    });
  }
});

// The bounded account-day count. The same planned_cases are run by
// tests/test_dose_schedule.py, NutrientInterpretationTest.kt and NutrientInterpretationTests.swift.
describe("plannedDoses (account-day planned count)", () => {
  const cases = nutrientVectors.planned_cases as unknown as {
    id: string; row: ScheduledSpanRow; day: string; zone: string; expected: number | null;
  }[];
  it.each(cases)("$id", (c) => {
    expect(plannedDoses(c.row, c.day, c.zone)).toBe(c.expected);
  });
});
