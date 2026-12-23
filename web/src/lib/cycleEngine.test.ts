import { describe, expect, it } from "vitest";
import { addDaysIso, analyzeCycles, cycleOptionsFor, detectPeriodStarts } from "./cycle";
import type { CycleLog } from "./types";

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

function logX(logged_on: string, extra: Partial<CycleLog>): CycleLog {
  return { ...log(logged_on, null), ...extra } as CycleLog;
}

function period(start: string, length = 5, flow: CycleLog["flow"] = "medium"): CycleLog[] {
  return Array.from({ length }, (_, i) => log(addDaysIso(start, i), flow));
}

// TWIN: Android ui/CycleScreen.kt + iOS Screens/CycleScreen.swift — keep these cases in sync.

describe("spotting is not a period start", () => {
  it("ignores an isolated mid-cycle spotting day", () => {
    const logs = [
      ...period("2026-01-01"),
      log("2026-01-15", "spotting"), // ovulation spotting
      ...period("2026-01-29"),
    ];
    expect(detectPeriodStarts(logs)).toEqual(["2026-01-01", "2026-01-29"]);
  });

  it("still starts the period on a spotting day that opens a real flow", () => {
    const logs = [log("2026-01-01", "spotting"), ...period("2026-01-02", 4)];
    expect(detectPeriodStarts(logs)).toEqual(["2026-01-01"]);
  });

  it("keeps the average honest when spotting occurs mid-cycle", () => {
    const logs = [
      ...period("2026-01-01"),
      log("2026-01-14", "spotting"),
      ...period("2026-01-29"),
      log("2026-02-11", "spotting"),
      ...period("2026-02-26"),
    ];
    const s = analyzeCycles(logs, "2026-03-01");
    expect(s.completedCycles).toBe(2);
    expect(s.avgCycleLength).toBe(28);
    expect(s.regularity).toBe("regular");
  });
});

describe("a late period is named, not rolled forward", () => {
  it("reports the late phase and how many days late", () => {
    // 28-day cycles, last period 2026-03-01 → next expected 2026-03-29.
    const logs = [...period("2026-01-04"), ...period("2026-02-01"), ...period("2026-03-01")];
    const s = analyzeCycles(logs, "2026-04-05");
    expect(s.phase).toBe("late");
    expect(s.daysLate).toBe(7);
    // The prediction stays put instead of silently advancing a whole cycle.
    expect(s.nextPeriod).toBe("2026-03-29");
  });

  it("stays in luteal while still inside the confidence window", () => {
    const logs = [...period("2026-01-04"), ...period("2026-02-01"), ...period("2026-03-01")];
    const s = analyzeCycles(logs, "2026-03-30");
    expect(s.phase).not.toBe("late");
    expect(s.daysLate).toBeNull();
  });
});

describe("ovulation is confirmed from what was observed, not only predicted", () => {
  // A textbook biphasic chart: ~36.3 through the follicular phase, stepping to ~36.7.
  const biphasic = (start: string, shiftOn: number): CycleLog[] =>
    Array.from({ length: 20 }, (_, i) =>
      logX(addDaysIso(start, i), { bbt: i >= shiftOn ? 36.72 : 36.31 }),
    );

  it("confirms ovulation the day before a sustained temperature rise", () => {
    const logs = [...period("2026-01-01"), ...biphasic("2026-01-06", 9)];
    const s = analyzeCycles(logs, "2026-01-26");
    // The shift shows on 2026-01-15; ovulation is the day before it.
    expect(s.ovulationConfirmed).toBe("2026-01-14");
    expect(s.ovulationSource).toBe("bbt");
  });

  it("confirms from a positive LH test when temperatures are absent", () => {
    const logs = [...period("2026-01-01"), logX("2026-01-13", { lh_test: "positive" })];
    const s = analyzeCycles(logs, "2026-01-20");
    expect(s.ovulationConfirmed).toBe("2026-01-14");
    expect(s.ovulationSource).toBe("lh");
  });

  it("reports no confirmation when neither signal is present", () => {
    const s = analyzeCycles([...period("2026-01-01")], "2026-01-20");
    expect(s.ovulationConfirmed).toBeNull();
    expect(s.ovulationSource).toBeNull();
  });

  it("does not confirm from noise inside one phase", () => {
    const flat = Array.from({ length: 18 }, (_, i) =>
      logX(addDaysIso("2026-01-06", i), { bbt: 36.3 + (i % 2) * 0.05 }),
    );
    const s = analyzeCycles([...period("2026-01-01"), ...flat], "2026-01-26");
    expect(s.ovulationConfirmed).toBeNull();
  });
});

describe("the fertile window covers the egg's lifespan", () => {
  it("extends one day past ovulation", () => {
    const s = analyzeCycles([...period("2026-01-01")], "2026-01-05");
    // 28-day default → next period 2026-01-29, ovulation 2026-01-15.
    expect(s.ovulation).toBe("2026-01-15");
    expect(s.fertileWindow).toEqual(["2026-01-10", "2026-01-16"]);
  });
});

describe("postpartum suspends predictions until the first period back", () => {
  it("does not roll a stale pre-pregnancy period forward", () => {
    const logs = [...period("2026-01-01")];
    const s = analyzeCycles(logs, "2026-11-20", { postpartum: true });
    expect(s.phase).toBe("postpartum");
    expect(s.nextPeriod).toBeNull();
    expect(s.fertileWindow).toBeNull();
    expect(s.currentCycleDay).toBeNull();
  });

  it("resumes once a period is logged after the birth", () => {
    const logs = [...period("2026-01-01"), ...period("2026-11-01")];
    const s = analyzeCycles(logs, "2026-11-20", { postpartum: true, postpartumSince: "2026-10-01" });
    expect(s.phase).not.toBe("postpartum");
    expect(s.lastPeriodStart).toBe("2026-11-01");
  });
});

describe("ovulation-suppressing contraception hides the fertile window", () => {
  it("keeps period tracking but drops fertility predictions", () => {
    const logs = [...period("2026-01-01"), ...period("2026-01-29")];
    const s = analyzeCycles(logs, "2026-02-05", { suppressesOvulation: true });
    expect(s.ovulation).toBeNull();
    expect(s.fertileWindow).toBeNull();
    // Periods are still predicted — the pill has a withdrawal bleed worth expecting.
    expect(s.nextPeriod).toBe("2026-02-26");
    expect(s.phase).not.toBe("fertile");
  });
});

// TWIN: TwinLogicTest.kt / TwinLogicTests.swift, same cases.
describe("cycleOptionsFor reads the pause and the contraception from the person's data", () => {
  const ended = { active: false, ended_on: "2026-10-01" };

  it("suppresses the fertile window for ovulation-suppressing contraception", () => {
    const opts = cycleOptionsFor([], {
      suppresses_ovulation: true,
      expected_cycle_length: 30,
      expected_period_length: 4,
    });
    expect(opts).toEqual({
      pregnant: false,
      postpartum: false,
      postpartumSince: null,
      suppressesOvulation: true,
      expectedCycleLength: 30,
      expectedPeriodLength: 4,
    });
    expect(analyzeCycles(period("2026-01-01"), "2026-01-12", opts).fertileWindow).toBeNull();
  });

  it("pauses after a birth, from the most recent one, until a period follows it", () => {
    const opts = cycleOptionsFor([{ active: false, ended_on: "2023-02-01" }, ended], null);
    expect(opts.postpartum).toBe(true);
    expect(opts.postpartumSince).toBe("2026-10-01");
    const before = period("2026-01-01");
    expect(analyzeCycles(before, "2026-11-20", opts).phase).toBe("postpartum");
    const after = [...before, ...period("2026-11-01")];
    expect(analyzeCycles(after, "2026-11-20", opts).lastPeriodStart).toBe("2026-11-01");
    expect(analyzeCycles(after, "2026-11-20", opts).phase).not.toBe("postpartum");
  });

  it("puts an active pregnancy ahead of an earlier birth", () => {
    const opts = cycleOptionsFor([ended, { active: true, ended_on: null }], null);
    expect(opts.pregnant).toBe(true);
    expect(opts.postpartum).toBe(false);
  });
});
