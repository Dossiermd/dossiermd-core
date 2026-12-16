import { describe, expect, it } from "vitest";

import {
  courseProgress,
  cycleSchedule,
  cycleStartDate,
  cycleStatus,
  daysBetween,
  MAX_CYCLE_NUMBER,
  nextInfusion,
  OPEN_ENDED_CYCLES,
} from "./treatment";

describe("daysBetween", () => {
  it("counts whole days, DST-safe", () => {
    expect(daysBetween("2026-01-01", "2026-01-01")).toBe(0);
    expect(daysBetween("2026-01-01", "2026-01-15")).toBe(14);
    // Across a spring-forward boundary (US DST 2026-03-08) — still exact days.
    expect(daysBetween("2026-03-01", "2026-03-15")).toBe(14);
  });
});

describe("cycleStatus", () => {
  const item = { started_on: "2026-01-01", cycle_length_days: 14, cycles_planned: 6 };

  it("reports C1D1 on the start date", () => {
    expect(cycleStatus(item, "2026-01-01").label).toBe("C1D1");
  });

  it("computes CxDy mid-treatment (FOLFOX C3D8)", () => {
    // Cycle 3 day 8 = 2*14 + 7 = 35 days after start.
    expect(cycleStatus(item, "2026-02-05").label).toBe("C3D8");
  });

  it("rolls to the next cycle on the day after cycle length", () => {
    expect(cycleStatus(item, "2026-01-14").label).toBe("C1D14");
    expect(cycleStatus(item, "2026-01-15").label).toBe("C2D1");
  });

  it("clamps to the planned number of cycles and flags complete", () => {
    // 6 cycles × 14 days = 84 days; day 84 is C6D14 (last day). Beyond → complete.
    const s = cycleStatus(item, "2026-05-01");
    expect(s.complete).toBe(true);
    expect(s.cycle).toBe(6);
    expect(s.day).toBe(14);
  });

  it("marks a future start as not started", () => {
    const s = cycleStatus(item, "2025-12-01");
    expect(s.notStarted).toBe(true);
    expect(s.label).toBe("C1D1");
  });

  it("open-ended (no plan) keeps counting", () => {
    const open = { started_on: "2026-01-01", cycle_length_days: 21, cycles_planned: null };
    expect(cycleStatus(open, "2026-06-01").complete).toBe(false);
  });
});

describe("cycleStartDate", () => {
  it("returns day 1 of a given cycle", () => {
    expect(cycleStartDate("2026-01-01", 14, 1)).toBe("2026-01-01");
    expect(cycleStartDate("2026-01-01", 14, 3)).toBe("2026-01-29");
  });
});

describe("nextInfusion", () => {
  // The audit's exact reproduction: 116 days into 14-day cycles, 12 planned.
  const midCourse = { started_on: "2026-05-01", cycle_length_days: 14, cycles_planned: 12 };

  it("returns the NEXT infusion, never the one from four months ago", () => {
    const next = nextInfusion(midCourse, "2026-08-25");
    expect(next).not.toBeNull();
    // 116 days in = C9D5, so cycle 10 starts at day 9*14 = 126.
    expect(next?.on).toBe("2026-09-04");
    expect(next?.cycle).toBe(10);
  });

  it("counts today when today IS an infusion day", () => {
    // Day 1 of cycle 9 = 2026-05-01 + 8*14 = 2026-08-21.
    const next = nextInfusion(midCourse, "2026-08-21");
    expect(next?.on).toBe("2026-08-21");
    expect(next?.cycle).toBe(9);
  });

  it("keeps a not-yet-started regimen on its real first day", () => {
    expect(nextInfusion(midCourse, "2026-04-01")?.on).toBe("2026-05-01");
  });

  it("reports what is left of the planned course", () => {
    const next = nextInfusion(midCourse, "2026-08-25");
    expect(next?.remaining).toBe(3); // cycles 10, 11, 12
    expect(next?.until).toBe(cycleStartDate("2026-05-01", 14, 12));
  });

  it("is null once the planned course is finished", () => {
    expect(nextInfusion(midCourse, "2027-06-01")).toBeNull();
  });

  it("leaves an open-ended regimen open-ended", () => {
    const open = { started_on: "2026-05-01", cycle_length_days: 14, cycles_planned: null };
    const next = nextInfusion(open, "2026-08-25");
    expect(next?.remaining).toBeNull();
    expect(next?.until).toBeNull();
  });
});

describe("cycleSchedule", () => {
  const item = { started_on: "2026-01-01", cycle_length_days: 14, cycles_planned: 4 };

  it("lists every planned cycle with its first and last day", () => {
    const rows = cycleSchedule(item, "2026-01-20");
    expect(rows).toHaveLength(4);
    expect(rows[0]).toMatchObject({ cycle: 1, firstDay: "2026-01-01", lastDay: "2026-01-14" });
    expect(rows[1]).toMatchObject({ cycle: 2, firstDay: "2026-01-15", lastDay: "2026-01-28" });
  });

  it("marks where the person is now", () => {
    const rows = cycleSchedule(item, "2026-01-20");
    expect(rows.map((r) => r.state)).toEqual(["done", "current", "upcoming", "upcoming"]);
  });

  it("caps an open-ended regimen instead of listing forever", () => {
    const open = { started_on: "2026-01-01", cycle_length_days: 7, cycles_planned: null };
    expect(cycleSchedule(open, "2026-01-20")).toHaveLength(OPEN_ENDED_CYCLES);
  });
});

describe("cycleStatus hardening", () => {
  it("clamps an absurd start date instead of rendering C739853D1", () => {
    // The audit stored started_on=0001-01-01 through the API; existing rows may hold one.
    const ancient = { started_on: "0001-01-01", cycle_length_days: 1, cycles_planned: null };
    const s = cycleStatus(ancient, "2026-08-25");
    expect(s.cycle).toBeLessThanOrEqual(MAX_CYCLE_NUMBER);
    expect(s.label.length).toBeLessThan(12);
  });

  it("survives a zero cycle length", () => {
    const broken = { started_on: "2026-01-01", cycle_length_days: 0, cycles_planned: null };
    expect(() => cycleStatus(broken, "2026-08-25")).not.toThrow();
  });
});

describe("courseProgress", () => {
  it("reports fraction complete for a planned course", () => {
    const item = { started_on: "2026-01-01", cycle_length_days: 14, cycles_planned: 4 };
    expect(courseProgress(item, "2026-01-01")).toBeCloseTo(0);
    expect(courseProgress(item, "2026-02-26")).toBeCloseTo(1, 1);
  });

  it("is null for an open-ended regimen — there is no finish line", () => {
    const open = { started_on: "2026-01-01", cycle_length_days: 14, cycles_planned: null };
    expect(courseProgress(open, "2026-02-01")).toBeNull();
  });
});
