/**
 * Smoke test for the logic lab. Each web function the lab calls is imported through the same
 * `@/lib` alias the page uses and checked against a vector from the web's own tests, so a rename
 * or a changed rule in web/src/lib fails here as well as there. The lab's own presets are run
 * through the real functions too, so the page can never state an expected value the code no
 * longer returns.
 */
import { existsSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { DATE_GRID_KEYS, dateGridFallback, dateGridMove } from "@/lib/dateGrid";
import {
  MAX_SLOTS,
  PATTERN_OPTIONS,
  SCHEDULE_PRESETS,
  addSlot,
  applyPreset,
  derivedFrequency,
  describeSchedule,
  expectedDoses,
  isDoseDay,
  removeSlot,
  scheduleProblem,
  setPattern,
  setSlotTime,
  slotLabelText,
  toggleWeekday,
  type DoseSchedule,
} from "@/lib/doseSchedule";
import {
  FLAG_LABEL,
  REPORT_FLAG_NOT_MARKED,
  REPORT_FLAG_OPTIONS,
  canonicalUnit,
  convertLabValue,
  formatLabValue,
  labTrendSeries,
  rowFlag,
  unitNote,
} from "@/lib/labs";
import { bpBandStatus, metricNormalRange, metricNormalRange2, occurrencesInRange } from "@/lib/schedule";
import { parseNumber } from "@/lib/utils";
import fixture from "../../../../../tests/fixtures/lab_reference_ranges_v1.json";
import { addDays, bpBand, clockFormatter, daysBetween, floorMod, lastOfMonth, longDay, mondayOf, monthTitle, monthWeeks, shiftMonth, weeksFrom } from "./model";
import { ANALYTES } from "./analytes";
import { BP_CASES } from "./bpCases";
import { RECURRENCE_PRESETS } from "./recurrencePresets";
import { ALL_SOURCES } from "./sources";

const REPO_ROOT = path.resolve(__dirname, "../../../../..");

const cycle: DoseSchedule = {
  pattern: "cycle",
  every: 1,
  weekdays: [],
  month_day: null,
  cycle_on: 21,
  cycle_off: 7,
  anchor_date: "2026-09-07",
  slots: [{ time: "20:00", label: null }],
  remind: false,
  tz: null,
};

describe("dose schedule (doseSchedule.ts, the 21-on/7-off cycle fixture)", () => {
  it("matches the twin fixture, including the day before the anchor", () => {
    expect(isDoseDay(cycle, "2026-09-07")).toBe(true);
    expect(isDoseDay(cycle, "2026-09-27")).toBe(true);
    expect(isDoseDay(cycle, "2026-09-28")).toBe(false);
    expect(isDoseDay(cycle, "2026-09-06")).toBe(false);
    expect(isDoseDay(cycle, "2026-08-17")).toBe(true);
    expect(expectedDoses(cycle, "2026-09-06")).toBe(0);
    expect(describeSchedule(cycle)).toBe("21 days on, 7 off · 20:00");
    expect(derivedFrequency(cycle)).toBe("custom");
  });

  it("is what the lab's modulo note says: floor-mod is right, a plain % is wrong", () => {
    const offset = daysBetween("2026-09-07", "2026-09-06");
    expect(offset).toBe(-1);
    expect(floorMod(offset, 28)).toBe(27);
    expect(offset % 28).toBe(-1);
    expect(floorMod(offset, 28) < 21).toBe(isDoseDay(cycle, "2026-09-06"));
  });

  it("formats times through the real clock formatter", () => {
    expect(describeSchedule(cycle, clockFormatter("h12"))).toBe("21 days on, 7 off · 8:00 PM");
    expect(describeSchedule(cycle, clockFormatter("h24"))).toBe("21 days on, 7 off · 20:00");
  });

  it("exposes the editor operations the controls call", () => {
    expect(PATTERN_OPTIONS.map((o) => o.value)).toEqual(["daily", "weekdays", "interval", "monthly", "cycle", "as_needed"]);
    expect(SCHEDULE_PRESETS.length).toBeGreaterThan(0);
    expect(MAX_SLOTS).toBe(12);
    const weekly = setPattern(cycle, "weekdays", "2026-09-07");
    expect(weekly.weekdays).toEqual([0]);
    expect(toggleWeekday(weekly, 2).weekdays).toEqual([0, 2]);
    expect(applyPreset(cycle, "twice").slots.map((x) => x.time)).toEqual(["08:00", "20:00"]);
    expect(addSlot(cycle).slots.map((x) => x.time)).toEqual(["20:00", "21:00"]);
    expect(removeSlot(cycle, 0)).toBe(cycle); // never the last dose of a scheduled item
    expect(setSlotTime(cycle, 0, "").slots[0].time).toBeNull();
    expect(slotLabelText("with_breakfast")).toBe("With breakfast");
    expect(scheduleProblem(cycle)).toBeNull();
    expect(scheduleProblem({ ...cycle, cycle_on: Number.NaN })).toBe("Use 1 to 90 days on and off.");
  });
});

describe("lab units and flags (labs.ts)", () => {
  it("converts the HbA1c case the trend fix was for", () => {
    expect(canonicalUnit("hba1c", ["%", "mmol/mol"])).toBe("%");
    expect(convertLabValue("hba1c", 42, "mmol/mol", "%")).toBeCloseTo(6.0, 1);
    expect(convertLabValue("hba1c", 6.2, "%", "%")).toBe(6.2);
    expect(convertLabValue("hba1c", 5, "bananas", "%")).toBeNull();
    expect(formatLabValue("hba1c", 7.8229801445694935, "%", "en-GB")).toBe("7.8");
  });

  it("puts the default trend on one axis and says so", () => {
    const plot = labTrendSeries("hba1c", [
      { collected_on: "2026-03-02", panel_id: "panel-1", value: 6.2, unit: "%" },
      { collected_on: "2026-06-01", panel_id: "panel-2", value: 42, unit: "mmol/mol" },
    ]);
    expect(plot.unit).toBe("%");
    expect(plot.converted).toBe(1);
    expect(plot.excluded).toBe(0);
    expect(unitNote(plot.converted, plot.excluded, plot.unit)).toBe("1 result converted to %.");
    // The web suite's vector.
    expect(unitNote(0, 2, "%")).toBe("2 results in another unit are not shown.");
  });

  it("converts every analyte the lab offers, and only those with a table", () => {
    for (const a of ANALYTES) {
      const [value, unit] = a.other;
      const n = parseNumber(value);
      expect(n, a.key).not.toBeNull();
      if (a.key === "vitamin_d") {
        expect(canonicalUnit(a.key, [])).toBeNull();
        expect(convertLabValue(a.key, n as number, unit, a.canonical[1])).toBeNull();
      } else {
        expect(canonicalUnit(a.key, []), a.key).toBe(a.canonical[1]);
        expect(convertLabValue(a.key, n as number, unit, a.canonical[1]), a.key).not.toBeNull();
      }
    }
  });

  it("agrees with every row_flag case in the shared fixture", () => {
    for (const c of fixture.row_flag) {
      expect(rowFlag(c.report_flag as never, c.value, c.ref_low, c.ref_high, c.value_text, c.ref_text), c.name).toBe(c.expected);
    }
    expect(fixture.row_flag.some((c) => c.name === "on the edge is inside")).toBe(true);
    expect(REPORT_FLAG_NOT_MARKED).toBe(fixture.copy.report_flag_not_marked);
    expect(REPORT_FLAG_OPTIONS).toEqual(fixture.report_flag_options);
    expect(FLAG_LABEL.high).toBe("High");
  });
});

describe("calendar recurrence (schedule.ts occurrencesInRange)", () => {
  it("runs every preset to the server-generated vector", () => {
    const byKey = Object.fromEntries(RECURRENCE_PRESETS.map((p) => [p.key, p.event]));
    expect(occurrencesInRange(byKey.monthly31, "2023-01-31", "2023-04-30")).toEqual(["2023-01-31", "2023-02-28", "2023-03-28", "2023-04-28"]);
    expect(occurrencesInRange(byKey.monthly31Leap, "2024-01-31", "2024-04-30")).toEqual(["2024-01-31", "2024-02-29", "2024-03-29", "2024-04-29"]);
    expect(occurrencesInRange(byKey.weeklyWeekdays, "2026-01-05", "2026-01-18")).toEqual(["2026-01-05", "2026-01-07", "2026-01-09", "2026-01-12", "2026-01-14", "2026-01-16"]);
    expect(occurrencesInRange(byKey.weeklyUnselectedAnchor, "2026-01-06", "2026-01-26")).toEqual(["2026-01-06", "2026-01-09", "2026-01-19", "2026-01-23"]);
    // The default month view: March 2023 holds the 28th, not the 31st.
    expect(occurrencesInRange(byKey.monthly31, "2023-03-01", lastOfMonth("2023-03"))).toEqual(["2023-03-28"]);
  });
});

describe("blood-pressure verdict (schedule.ts bpBandStatus, utils.ts parseNumber)", () => {
  it("starts from the general band the page names", () => {
    expect(metricNormalRange("blood_pressure", "mmHg")).toEqual({ low: 90, high: 120 });
    expect(metricNormalRange2("blood_pressure", "mmHg")).toEqual({ low: 60, high: 80 });
  });

  it("returns the web suite's verdict for every pinned case", () => {
    expect(BP_CASES.length).toBeGreaterThan(0);
    for (const c of BP_CASES) {
      const n = (s: string) => parseNumber(s);
      const band = bpBand({ low: n(c.inputs.low), high: n(c.inputs.high), value2_low: n(c.inputs.low2), value2_high: n(c.inputs.high2) });
      expect(bpBandStatus(n(c.inputs.sys) as number, n(c.inputs.dia), band), c.label).toBe(c.expected);
    }
    // Direct vectors from schedule.test.ts.
    const general = bpBand({ low: 90, high: 120, value2_low: 60, value2_high: 80 });
    expect(bpBandStatus(118, 95, general)).toBe("high");
    expect(bpBandStatus(130, 55, general)).toBe("high");
    expect(bpBandStatus(110, undefined, general)).toBeNull();
    expect(bpBandStatus(120, 80, null)).toBeNull();
  });

  it("parses decimals the strict way", () => {
    expect(parseNumber("120,5")).toBe(120.5);
    expect(parseNumber("1,234")).toBe(1.234);
    expect(parseNumber("1,234.5")).toBeNull();
    expect(parseNumber("1e3")).toBeNull();
    expect(parseNumber(" 7 ")).toBe(7);
  });
});

describe("the lab's own helpers", () => {
  it("lays out civil dates without a time zone", () => {
    expect(mondayOf("2026-09-06")).toBe("2026-08-31");
    expect(addDays("2026-03-28", 2)).toBe("2026-03-30");
    expect(weeksFrom("2026-08-31", 4).flat()).toHaveLength(28);
    expect(monthWeeks("2023-03")[0]).toEqual([null, null, "2023-03-01", "2023-03-02", "2023-03-03", "2023-03-04", "2023-03-05"]);
    expect(monthWeeks("2023-03").flat().filter(Boolean)).toHaveLength(31);
    expect(shiftMonth("2023-12", 1)).toBe("2024-01");
    expect(lastOfMonth("2024-02")).toBe("2024-02-29");
  });

  it("formats with the fixed account through the app's formatter", () => {
    expect(longDay("2026-09-06")).toBe("Sunday, 6 Sep 2026");
    expect(monthTitle("2023-03")).toBe("March 2023");
  });

  it("moves through the grid with the web's keyboard model", () => {
    expect(DATE_GRID_KEYS).toContain("PageDown");
    expect(dateGridMove("2026-09-06", "ArrowRight", "month", "2026-08-31", "2026-09-27", 1)).toBe("2026-09-07");
    expect(dateGridMove("2026-09-06", "Home", "month", "2026-08-31", "2026-09-27", 1)).toBe("2026-08-31");
    expect(dateGridMove("2023-03-28", "PageDown", "month", "2023-03-01", "2023-03-31", 1)).toBe("2023-04-28");
    expect(dateGridFallback("2026-10-01", "2026-08-31", "2026-09-27")).toBe("2026-09-27");
  });

  it("links only to files that exist", () => {
    for (const sources of ALL_SOURCES) {
      for (const p of Object.values(sources).flat()) {
        expect(existsSync(path.join(REPO_ROOT, p)), p).toBe(true);
      }
    }
  });
});
