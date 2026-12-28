import { describe, expect, it } from "vitest";
import {
  cycleDayNeedsRead,
  addDaysIso,
  analyzeCycles,
  bleedingDays,
  bbtSeries,
  classifyDay,
  daysBetween,
  detectPeriodStarts,
  patternPhases,
  phaseOfDay,
  symptomPhasePatterns,
} from "./cycle";
import type { CycleLog } from "./types";

// Minimal CycleLog; only logged_on + flow drive prediction.
function log(logged_on: string, flow: CycleLog["flow"] = "medium"): CycleLog {
  return {
    id: logged_on,
    member_id: "m",
    logged_on,
    flow,
    symptoms: [],
    mood: null,
    notes: null,
    bbt: null,
    lh_test: null,
    cervical_mucus: null,
    sexual_activity: null,
    exclude_from_processing: false,
    updated_at: `${logged_on}T08:00:00Z`,
  } as CycleLog;
}

// Extended log with optional extras (symptoms/mood/notes/bbt).
function logX(logged_on: string, extra: Partial<CycleLog>): CycleLog {
  return { ...log(logged_on, null), ...extra } as CycleLog;
}

// A run of consecutive bleeding days starting at `start` (length days).
function period(start: string, length: number, flow: CycleLog["flow"] = "medium"): CycleLog[] {
  return Array.from({ length }, (_, i) => log(addDaysIso(start, i), flow));
}

// TWIN: Android ui/CycleScreen.kt analyzeCycles — keep these cases in sync.
describe("analyzeCycles pregnancy + expected-length options", () => {
  it("an active pregnancy suspends period/fertile predictions", () => {
    const s = analyzeCycles([log("2026-01-01")], "2026-01-10", { pregnant: true });
    expect(s.phase).toBe("pregnancy");
    expect(s.nextPeriod).toBeNull();
    expect(s.nextPeriodRange).toBeNull();
    expect(s.daysUntilNextPeriod).toBeNull();
    expect(s.ovulation).toBeNull();
    expect(s.fertileWindow).toBeNull();
  });

  it("uses the user's expected cycle length before any average is measurable", () => {
    // One period start → no measured average, so the expected length (30) drives prediction.
    const s = analyzeCycles([log("2026-01-01")], "2026-01-10", { expectedCycleLength: 30 });
    expect(s.avgCycleLength).toBeNull();
    expect(s.predictionIsEstimate).toBe(true);
    expect(s.nextPeriod).toBe("2026-01-31"); // 2026-01-01 + 30, not + 28
  });

  it("falls back to the 28-day default when no expected length is given", () => {
    const s = analyzeCycles([log("2026-01-01")], "2026-01-10");
    expect(s.nextPeriod).toBe("2026-01-29"); // 2026-01-01 + 28
  });

  it("prefers the measured average over the expected length once cycles exist", () => {
    // Two starts 27 days apart → measured average 27 wins over an expected 40.
    const s = analyzeCycles([log("2026-01-01"), log("2026-01-28")], "2026-02-01", {
      expectedCycleLength: 40,
    });
    expect(s.avgCycleLength).toBe(27);
    expect(s.nextPeriod).toBe("2026-02-24"); // 2026-01-28 + 27, not + 40
  });
});

// Same vectors: Android CycleOlderDayTest, iOS CycleDayEditorSeedTests.
describe("cycleDayNeedsRead", () => {
  const listed = [{ logged_on: "2026-08-30" }, { logged_on: "2026-08-10" }];
  it.each([
    ["2023-05-04", listed, true],
    ["2026-08-09", listed, true],
    ["2026-08-10", listed, false],
    ["2026-08-20", listed, false],
    ["2026-08-30", [], false],
    ["2026-08-29", [], true],
  ] as const)("%s", (day, rows, expected) => {
    expect(cycleDayNeedsRead(day, rows, "2026-08-30")).toBe(expected);
  });
});

describe("date helpers", () => {
  it("addDaysIso moves forward and backward across month/year boundaries", () => {
    expect(addDaysIso("2026-01-01", 31)).toBe("2026-02-01");
    expect(addDaysIso("2026-01-01", -1)).toBe("2025-12-31");
    expect(addDaysIso("2026-03-01", -1)).toBe("2026-02-28");
  });

  it("daysBetween returns signed whole days", () => {
    expect(daysBetween("2026-01-10", "2026-01-01")).toBe(9);
    expect(daysBetween("2026-01-01", "2026-01-10")).toBe(-9);
    expect(daysBetween("2026-01-01", "2026-01-01")).toBe(0);
  });
});

describe("detectPeriodStarts", () => {
  it("returns empty when nothing bled", () => {
    expect(detectPeriodStarts([log("2026-01-01", null)])).toEqual([]);
  });

  it("collapses a consecutive run into one start", () => {
    expect(detectPeriodStarts(period("2026-01-01", 4))).toEqual(["2026-01-01"]);
  });

  it("detects a fresh start after a gap", () => {
    const logs = [...period("2026-01-01", 3), ...period("2026-01-29", 3)];
    expect(detectPeriodStarts(logs)).toEqual(["2026-01-01", "2026-01-29"]);
  });
});

describe("analyzeCycles regularity + variability", () => {
  it("is unknown with fewer than two completed cycles", () => {
    const s = analyzeCycles(period("2026-01-01", 3), "2026-01-05");
    expect(s.regularity).toBe("unknown");
    expect(s.cycleVariability).toBeNull();
    expect(s.insight).toBeNull();
  });

  it("is regular when the spread is within 7 days", () => {
    // Starts 28, 30 apart → spread 2 ≤ 7 → regular.
    const logs = [log("2026-01-01"), log("2026-01-29"), log("2026-02-28")];
    const s = analyzeCycles(logs, "2026-03-01");
    expect(s.completedCycles).toBe(2);
    expect(s.regularity).toBe("regular");
    expect(s.insight).toBeNull();
    expect(s.cycleLengthRange).not.toBeNull();
  });

  it("is irregular with a wide spread and surfaces an insight", () => {
    // Starts 28 then 45 apart → spread 17 > 7 → irregular.
    const logs = [log("2026-01-01"), log("2026-01-29"), log("2026-03-15")];
    const s = analyzeCycles(logs, "2026-03-20");
    expect(s.regularity).toBe("irregular");
    expect(s.cycleVariability).toBe(17);
    expect(s.insight).toContain("17 days");
  });
});

describe("analyzeCycles phases", () => {
  it("is menstrual while still bleeding today", () => {
    const logs = period("2026-01-01", 4);
    const s = analyzeCycles(logs, "2026-01-03");
    expect(s.phase).toBe("menstrual");
    expect(s.currentCycleDay).toBe(3);
  });

  it("is menstrual on the last day of a multi-day period", () => {
    // A 5-day period → measured avgPeriodLength 5; day 5 ≤ 5 → menstrual.
    const s = analyzeCycles(period("2026-01-01", 5), "2026-01-05");
    expect(s.avgPeriodLength).toBe(5);
    expect(s.phase).toBe("menstrual");
  });

  it("is follicular between the period and the fertile window", () => {
    // 28-day cycle: ovulation ~ day 14, fertile opens ~ day 9. Day 7 → follicular.
    const s = analyzeCycles([log("2026-01-01")], "2026-01-07");
    expect(s.phase).toBe("follicular");
  });

  it("is fertile inside the fertile window", () => {
    // Ovulation = nextPeriod - 14 = 2026-01-15. The window opens 5 days before it (sperm
    // survival) and closes 1 day after (the egg stays viable ~24h) → [01-10, 01-16].
    const s = analyzeCycles([log("2026-01-01")], "2026-01-12");
    expect(s.phase).toBe("fertile");
    expect(s.fertileWindow).toEqual(["2026-01-10", "2026-01-16"]);
    expect(s.ovulation).toBe("2026-01-15");
  });

  it("is luteal after ovulation and before the next period", () => {
    const s = analyzeCycles([log("2026-01-01")], "2026-01-20");
    expect(s.phase).toBe("luteal");
  });

  it("names an overdue period as late instead of rolling the prediction forward", () => {
    // 28-day cycle from Jan 1 → nextPeriod Jan 29. Today is Mar 1, so the period is 31 days
    // late. Silently advancing to the next cycle hid exactly the event worth surfacing.
    const s = analyzeCycles([log("2026-01-01")], "2026-03-01");
    expect(s.nextPeriod).toBe("2026-01-29");
    expect(s.phase).toBe("late");
    expect(s.daysLate).toBe(31);
  });

  it("widens the next-period range with cycle variability", () => {
    // Irregular cycles → margin > default 2 → wider band.
    const logs = [log("2026-01-01"), log("2026-01-29"), log("2026-03-15")];
    const s = analyzeCycles(logs, "2026-03-20");
    const [lo, hi] = s.nextPeriodRange!;
    expect(daysBetween(hi, lo)).toBeGreaterThan(4);
  });

  it("has no phase/predictions with no logged periods", () => {
    const s = analyzeCycles([], "2026-01-01");
    expect(s.phase).toBe("unknown");
    expect(s.nextPeriod).toBeNull();
    expect(s.currentCycleDay).toBeNull();
    expect(s.lastPeriodStart).toBeNull();
  });

  it("leaves the menstrual window once past the measured period length", () => {
    // A single bleeding day → measured avgPeriodLength 1; day 4 > 1 → no longer menstrual.
    const s = analyzeCycles([log("2026-01-01")], "2026-01-04", { expectedPeriodLength: 3 });
    expect(s.avgPeriodLength).toBe(1);
    expect(s.phase).not.toBe("menstrual");
  });
});

describe("bbtSeries", () => {
  it("keeps only numeric bbt points, sorted oldest→newest", () => {
    const logs = [
      logX("2026-01-03", { bbt: 36.7 }),
      logX("2026-01-01", { bbt: 36.4 }),
      logX("2026-01-02", { bbt: null }),
    ];
    const series = bbtSeries(logs);
    expect(series).toEqual([
      { date: "2026-01-01", value: 36.4 },
      { date: "2026-01-03", value: 36.7 },
    ]);
  });

  it("returns empty when no bbt is recorded", () => {
    expect(bbtSeries([log("2026-01-01")])).toEqual([]);
  });
});

describe("phaseOfDay", () => {
  const stats = analyzeCycles([log("2026-01-01"), log("2026-01-29")], "2026-02-01");

  it("is unknown when there are no period starts", () => {
    const empty = analyzeCycles([], "2026-01-01");
    expect(phaseOfDay("2026-01-01", empty)).toBe("unknown");
  });

  it("is unknown for a date before the first known start", () => {
    expect(phaseOfDay("2025-12-01", stats)).toBe("unknown");
  });

  it("classifies each in-cycle phase relative to the start", () => {
    // avgCycleLength 28, ovDay 14, fertile [9..14], periodLen default 5.
    expect(phaseOfDay("2026-01-01", stats)).toBe("menstrual"); // day 1
    expect(phaseOfDay("2026-01-07", stats)).toBe("follicular"); // day 7
    expect(phaseOfDay("2026-01-11", stats)).toBe("fertile"); // day 11
    expect(phaseOfDay("2026-01-20", stats)).toBe("luteal"); // day 20 (> ovDay)
  });
});

describe("symptomPhasePatterns", () => {
  const stats = analyzeCycles([log("2026-01-01")], "2026-01-15");

  it("skips logs without symptoms and unknown-phase days", () => {
    const logs = [
      logX("2026-01-20", { symptoms: ["cramps"] }), // day 20 luteal
      logX("2026-01-21", { symptoms: [] }), // no symptoms → skipped
      logX("2025-12-01", { symptoms: ["cramps"] }), // before start → unknown → skipped
    ];
    // Only 1 luteal cramps occurrence → below the 2-occurrence floor → dropped.
    expect(symptomPhasePatterns(logs, stats)).toEqual([]);
  });

  it("reports a pattern once a symptom occurs at least twice and picks the top phase", () => {
    const logs = [
      logX("2026-01-19", { symptoms: ["headache"] }), // luteal
      logX("2026-01-20", { symptoms: ["headache"] }), // luteal
      logX("2026-01-07", { symptoms: ["headache"] }), // follicular
    ];
    const patterns = symptomPhasePatterns(logs, stats);
    const headache = patterns.find((p) => p.symptom === "headache")!;
    expect(headache.total).toBe(3);
    expect(headache.topPhase).toBe("luteal");
    expect(headache.byPhase.luteal).toBe(2);
  });

  it("sorts patterns by total descending", () => {
    const logs = [
      logX("2026-01-19", { symptoms: ["cramps", "acne"] }),
      logX("2026-01-20", { symptoms: ["cramps", "acne"] }),
      logX("2026-01-21", { symptoms: ["cramps"] }),
    ];
    const patterns = symptomPhasePatterns(logs, stats);
    expect(patterns[0].symptom).toBe("cramps");
    expect(patterns[0].total).toBeGreaterThanOrEqual(patterns[1].total);
  });
});

// TWIN: TwinLogicTest.kt / TwinLogicTests.swift, same case.
describe("symptom patterns over contraception that stops ovulation", () => {
  const days = ["2026-01-10", "2026-01-12", "2026-01-14"];
  const logs = [
    log("2026-01-01"),
    log("2026-01-29"),
    ...days.map((d) => logX(d, { symptoms: ["headache"] })),
  ];

  it("names no fertile phase, and halves the cycle as today's phase does", () => {
    const s = analyzeCycles(logs, "2026-02-01", { suppressesOvulation: true });
    expect(phaseOfDay("2026-01-01", s)).toBe("menstrual");
    expect(phaseOfDay("2026-01-14", s)).toBe("follicular"); // day 14 of 28
    expect(phaseOfDay("2026-01-15", s)).toBe("luteal");
    expect(patternPhases(s)).toEqual(["menstrual", "follicular", "luteal"]);
    const [headache] = symptomPhasePatterns(logs, s);
    expect(headache.topPhase).toBe("follicular");
    expect(headache.byPhase.fertile).toBe(0);
    expect(headache.byPhase.follicular).toBe(3);
  });

  it("agrees with today's phase on every day of a long cycle", () => {
    const long = [log("2026-01-01"), log("2026-02-05")]; // 35 days
    for (let day = 6; day <= 35; day++) {
      const iso = new Date(Date.UTC(2026, 1, 4 + day)).toISOString().slice(0, 10);
      const s = analyzeCycles(long, iso, { suppressesOvulation: true });
      expect([iso, phaseOfDay(iso, s)]).toEqual([iso, s.phase]);
      // One period only: the declared length counts until one is measured.
      const first = analyzeCycles(long.slice(1), iso, { suppressesOvulation: true, expectedCycleLength: 35 });
      expect([iso, phaseOfDay(iso, first)]).toEqual([iso, first.phase]);
    }
  });

  it("still names it without that contraception", () => {
    const s = analyzeCycles(logs, "2026-02-01");
    expect(patternPhases(s)).toContain("fertile");
    expect(symptomPhasePatterns(logs, s)[0].topPhase).toBe("fertile");
  });
});

describe("classifyDay", () => {
  const stats = analyzeCycles([log("2026-01-01")], "2026-01-12");
  const byDay = (logs: CycleLog[]) => new Map(logs.map((l) => [l.logged_on, l]));

  it("marks a bleeding day as period", () => {
    const logs = [log("2026-01-01")];
    expect(classifyDay("2026-01-01", byDay(logs), stats)).toBe("period");
  });

  it("marks the ovulation day", () => {
    expect(classifyDay(stats.ovulation!, new Map(), stats)).toBe("ovulation");
  });

  it("marks days inside the fertile window", () => {
    expect(classifyDay("2026-01-11", new Map(), stats)).toBe("fertile");
  });

  it("marks the predicted-period band", () => {
    // nextPeriod day itself falls in the predicted band (default length 5).
    expect(classifyDay(stats.nextPeriod!, new Map(), stats)).toBe("predicted-period");
  });

  it("marks a logged day with notes/mood/symptoms but no flow", () => {
    const logged = logX("2026-01-08", { notes: "tired" });
    expect(classifyDay("2026-01-08", byDay([logged]), stats)).toBe("logged");
  });

  it("marks a fertility-only day (bbt only) as logged", () => {
    const logged = logX("2026-01-08", { bbt: 36.5 });
    expect(classifyDay("2026-01-08", byDay([logged]), stats)).toBe("logged");
  });

  it("marks a fertility-only day (lh_test only) as logged", () => {
    const logged = logX("2026-01-08", { lh_test: "positive" });
    expect(classifyDay("2026-01-08", byDay([logged]), stats)).toBe("logged");
  });

  it("returns null for an unremarkable empty day", () => {
    expect(classifyDay("2026-01-08", new Map(), stats)).toBeNull();
  });
});

// TWIN: server `bleeding_days` (tests/test_damaged_days.py), Android and iOS `bleedingDays`.
describe("damaged days", () => {
  const day = (logged_on: string, flow: string | null, unreadable: string | null = null) =>
    ({ id: logged_on, member_id: "m", logged_on, flow, symptoms: [], exclude_from_processing: false, updated_at: null, unreadable }) as never;

  it("does not split a period at a damaged day, and counts none at its edge", () => {
    const logs = [day("2026-05-01", "heavy"), day("2026-05-02", null, "damaged"), day("2026-05-03", "light"), day("2026-05-04", null, "damaged"), day("2026-05-29", "heavy")];
    expect([...bleedingDays(logs)].sort()).toEqual(["2026-05-01", "2026-05-02", "2026-05-03", "2026-05-29"]);
    const s = analyzeCycles(logs, "2026-05-30");
    expect(s.periodStarts).toEqual(["2026-05-01", "2026-05-29"]);
    expect(s.avgCycleLength).toBe(28);
  });

  it("finds the start of a period that opens with spotting before a damaged day", () => {
    const days = (third: string) => [day("2026-05-01", "spotting"), day("2026-05-02", null, "damaged"), day("2026-05-03", third)];
    expect(detectPeriodStarts(days("heavy"))).toEqual(["2026-05-01"]);
    expect(detectPeriodStarts(days("spotting"))).toEqual([]);
  });

  it("does not join two periods across three damaged days", () => {
    const logs = [day("2026-05-01", "spotting"), ...["02", "03", "04"].map((d) => day(`2026-05-${d}`, null, "locked")), day("2026-05-05", "heavy")];
    expect([...bleedingDays(logs)].sort()).toEqual(["2026-05-01", "2026-05-05"]);
    expect(detectPeriodStarts(logs)).toEqual(["2026-05-05"]);
  });

  it("marks a damaged day as logged, never as a day without an entry", () => {
    const log = day("2026-05-02", null, "damaged");
    const s = analyzeCycles([log], "2026-05-30");
    expect(classifyDay("2026-05-02", new Map([["2026-05-02", log]]), s)).toBe("logged");
  });
});
