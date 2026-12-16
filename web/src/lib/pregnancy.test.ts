import { describe, expect, it } from "vitest";
import {
  GESTATION_DAYS,
  TRIMESTER_LABEL,
  WEEKS,
  contractionStats,
  dueDate,
  gestationalAge,
  kickStats,
  lmpDate,
  weekInfo,
} from "./pregnancy";
import type { Pregnancy, PregnancyLog } from "./types";

function preg(p: Partial<Pregnancy>): Pregnancy {
  return {
    id: "pg1",
    member_id: "m1",
    started_on: "2026-01-01",
    active: true,
    due_date: null,
    ended_on: null,
    last_period_date: null,
    notes: null,
    ...p,
  } as Pregnancy;
}

function log(p: Partial<PregnancyLog>): PregnancyLog {
  return {
    id: `l-${Math.random()}`,
    member_id: "m1",
    pregnancy_id: "pg1",
    kind: "kick_session",
    started_at: "2026-01-01T00:00:00Z",
    ended_at: null,
    count: null,
    intensity: null,
    notes: null,
    ...p,
  } as PregnancyLog;
}

describe("dueDate", () => {
  it("prefers explicit due_date", () => {
    expect(dueDate(preg({ due_date: "2026-09-01", last_period_date: "2026-01-01" }))).toBe(
      "2026-09-01",
    );
  });

  it("computes LMP + 280 days when only LMP known", () => {
    expect(dueDate(preg({ last_period_date: "2026-01-01" }))).toBe("2026-10-08");
  });

  it("null when neither known", () => {
    expect(dueDate(preg({}))).toBeNull();
  });
});

describe("lmpDate", () => {
  it("prefers explicit last_period_date", () => {
    expect(lmpDate(preg({ last_period_date: "2026-01-01", due_date: "2026-09-01" }))).toBe(
      "2026-01-01",
    );
  });

  it("back-computes EDD - 280 when only due_date known", () => {
    // 2026-10-08 minus 280 days = 2026-01-01 (round-trip with dueDate).
    expect(lmpDate(preg({ due_date: "2026-10-08" }))).toBe("2026-01-01");
  });

  it("null when neither known", () => {
    expect(lmpDate(preg({}))).toBeNull();
  });
});

describe("gestationalAge", () => {
  it("null without a date anchor", () => {
    expect(gestationalAge(preg({}), "2026-05-01")).toBeNull();
  });

  it("computes weeks/days/trimester and countdown", () => {
    // LMP 2026-01-01, today 2026-01-15 → 14 days = 2 weeks 0 days, trimester 1.
    const g = gestationalAge(preg({ last_period_date: "2026-01-01" }), "2026-01-15")!;
    expect(g.totalDays).toBe(14);
    expect(g.weeks).toBe(2);
    expect(g.days).toBe(0);
    expect(g.trimester).toBe(1);
    // EDD = 2026-10-08; daysUntilDue = days from today to EDD.
    expect(g.daysUntilDue).toBe(266);
    expect(g.progress).toBeCloseTo(14 / 280, 10);
  });

  it("remainder days into the week", () => {
    // LMP 2026-01-01, today 2026-01-11 → 10 days = 1 week 3 days.
    const g = gestationalAge(preg({ last_period_date: "2026-01-01" }), "2026-01-11")!;
    expect(g.weeks).toBe(1);
    expect(g.days).toBe(3);
  });

  it("trimester boundaries: week 14 → 2nd, week 28 → 3rd", () => {
    const lmp = "2026-01-01";
    // 14 weeks = 98 days after LMP.
    const t2 = gestationalAge(preg({ last_period_date: lmp }), "2026-04-09")!;
    expect(t2.weeks).toBe(14);
    expect(t2.trimester).toBe(2);
    // 13w6d → still trimester 1 (97 days).
    const t1 = gestationalAge(preg({ last_period_date: lmp }), "2026-04-08")!;
    expect(t1.weeks).toBe(13);
    expect(t1.trimester).toBe(1);
    // 28 weeks = 196 days → trimester 3.
    const t3 = gestationalAge(preg({ last_period_date: lmp }), "2026-07-16")!;
    expect(t3.weeks).toBe(28);
    expect(t3.trimester).toBe(3);
  });

  it("clamps negative totalDays to 0 when today precedes LMP", () => {
    const g = gestationalAge(preg({ last_period_date: "2026-06-01" }), "2026-01-01")!;
    expect(g.totalDays).toBe(0);
    expect(g.weeks).toBe(0);
    expect(g.progress).toBe(0);
  });

  it("progress clamps to 1 past term", () => {
    // 300 days after LMP > 280.
    const g = gestationalAge(preg({ last_period_date: "2026-01-01" }), "2026-10-28")!;
    expect(g.progress).toBe(1);
  });

  it("uses ended_on as the reference when the pregnancy is inactive", () => {
    // Ended at 14 days regardless of a much later 'today'.
    const g = gestationalAge(
      preg({ last_period_date: "2026-01-01", active: false, ended_on: "2026-01-15" }),
      "2026-12-01",
    )!;
    expect(g.totalDays).toBe(14);
  });

  it("inactive but no ended_on falls back to today", () => {
    const g = gestationalAge(
      preg({ last_period_date: "2026-01-01", active: false, ended_on: null }),
      "2026-01-15",
    )!;
    expect(g.totalDays).toBe(14);
  });

  it("daysUntilDue null when no EDD derivable but LMP present is always derivable — so test countdown sign", () => {
    // Past the due date → negative countdown.
    const g = gestationalAge(preg({ due_date: "2026-01-10" }), "2026-01-20")!;
    expect(g.daysUntilDue).toBe(-10);
  });
});

describe("weekInfo", () => {
  it("null before the first tracked week", () => {
    expect(weekInfo(3)).toBeNull();
  });

  it("returns the matching week", () => {
    const w = weekInfo(20)!;
    expect(w.week).toBe(20);
    expect(w.size).toBe("banana");
    expect(w.weightG).toBe(300);
  });

  it("clamps beyond the last week to week 40", () => {
    const w = weekInfo(45)!;
    expect(w.week).toBe(40);
    expect(w.size).toBe("small pumpkin");
  });

  it("first tracked week (4) returns poppy seed with null weight", () => {
    const w = weekInfo(4)!;
    expect(w.week).toBe(4);
    expect(w.weightG).toBeNull();
  });
});

describe("constants", () => {
  it("GESTATION_DAYS is 280", () => {
    expect(GESTATION_DAYS).toBe(280);
  });

  it("WEEKS spans 4..40", () => {
    expect(WEEKS[0].week).toBe(4);
    expect(WEEKS[WEEKS.length - 1].week).toBe(40);
  });

  it("TRIMESTER_LABEL maps all three", () => {
    expect(TRIMESTER_LABEL[1]).toBe("First trimester");
    expect(TRIMESTER_LABEL[2]).toBe("Second trimester");
    expect(TRIMESTER_LABEL[3]).toBe("Third trimester");
  });
});

describe("kickStats", () => {
  it("zero sessions with no kick logs", () => {
    const s = kickStats([log({ kind: "contraction" })]);
    expect(s.sessions).toBe(0);
    expect(s.lastCount).toBeNull();
    expect(s.lastDurationMin).toBeNull();
  });

  it("uses the newest (first) session for last count and duration", () => {
    const s = kickStats([
      log({
        kind: "kick_session",
        count: 10,
        started_at: "2026-01-02T10:00:00Z",
        ended_at: "2026-01-02T10:30:00Z",
      }),
      log({ kind: "kick_session", count: 5 }),
    ]);
    expect(s.sessions).toBe(2);
    expect(s.lastCount).toBe(10);
    expect(s.lastDurationMin).toBe(30);
  });

  it("duration null when session lacks ended_at", () => {
    const s = kickStats([log({ kind: "kick_session", count: 3, ended_at: null })]);
    expect(s.sessions).toBe(1);
    expect(s.lastCount).toBe(3);
    expect(s.lastDurationMin).toBeNull();
  });
});

describe("contractionStats", () => {
  it("zeros with no contractions", () => {
    const s = contractionStats([log({ kind: "kick_session" })]);
    expect(s).toEqual({ count: 0, avgDurationSec: null, avgIntervalMin: null });
  });

  it("averages duration and interval within the window", () => {
    // Three contractions 5 min apart, each 60s long.
    const logs = [
      log({
        kind: "contraction",
        started_at: "2026-01-01T00:00:00Z",
        ended_at: "2026-01-01T00:01:00Z",
      }),
      log({
        kind: "contraction",
        started_at: "2026-01-01T00:05:00Z",
        ended_at: "2026-01-01T00:06:00Z",
      }),
      log({
        kind: "contraction",
        started_at: "2026-01-01T00:10:00Z",
        ended_at: "2026-01-01T00:11:00Z",
      }),
    ];
    const s = contractionStats(logs);
    expect(s.count).toBe(3);
    expect(s.avgDurationSec).toBe(60);
    expect(s.avgIntervalMin).toBe(5);
  });

  it("excludes contractions outside the recency window from latest", () => {
    // One old contraction, then two recent within 2h of the latest.
    const logs = [
      log({
        kind: "contraction",
        started_at: "2026-01-01T00:00:00Z",
        ended_at: "2026-01-01T00:01:00Z",
      }),
      log({
        kind: "contraction",
        started_at: "2026-01-01T10:00:00Z",
        ended_at: "2026-01-01T10:01:00Z",
      }),
      log({
        kind: "contraction",
        started_at: "2026-01-01T10:05:00Z",
        ended_at: "2026-01-01T10:06:00Z",
      }),
    ];
    const s = contractionStats(logs);
    expect(s.count).toBe(2); // the 00:00 one is > 2h before latest
    expect(s.avgIntervalMin).toBe(5);
  });

  it("interval null with a single recent contraction; duration null when no ended_at", () => {
    const s = contractionStats([
      log({ kind: "contraction", started_at: "2026-01-01T00:00:00Z", ended_at: null }),
    ]);
    expect(s.count).toBe(1);
    expect(s.avgIntervalMin).toBeNull();
    expect(s.avgDurationSec).toBeNull();
  });

  it("rounds average interval to one decimal", () => {
    // Intervals of 5 and 6 minutes → avg 5.5.
    const logs = [
      log({ kind: "contraction", started_at: "2026-01-01T00:00:00Z" }),
      log({ kind: "contraction", started_at: "2026-01-01T00:05:00Z" }),
      log({ kind: "contraction", started_at: "2026-01-01T00:11:00Z" }),
    ];
    const s = contractionStats(logs);
    expect(s.avgIntervalMin).toBe(5.5);
    expect(s.avgDurationSec).toBeNull(); // no ended_at anywhere
  });
});
