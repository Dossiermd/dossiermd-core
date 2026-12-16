import { describe, expect, it } from "vitest";
import {
  BASELINE_MIN_DAYS,
  SUBJECTIVE_MAX,
  computeReadiness,
  computeResilience,
  sleepDurationScore,
  zToScore,
} from "./readiness";
import type { Measurement, MetricType, SleepEntry } from "./types";

// TWIN: mirror these cases in Android ui/Readiness.kt and iOS Readiness.swift when they land.

const ON = "2026-07-20";

/** N daily readings of `metric` ending the day BEFORE `ON`, newest last. */
function baseline(metric: MetricType, values: number[], custom?: string): Measurement[] {
  const end = Date.parse(`${ON}T00:00:00Z`);
  return values.map((v, i) => {
    const day = new Date(end - (values.length - i) * 86_400_000).toISOString().slice(0, 10);
    return {
      id: `${metric}-${i}`,
      member_id: "p1",
      metric_type: custom ? "other" : metric,
      custom_metric: custom ?? null,
      value: v,
      canonical_value:v, canonical_value2:null, canonical_unit: metric === "hrv" ? "ms" : "bpm", canonical_status:custom?"custom":"ready",canonical_version:1,
      value2: null,
      unit: null,
      measured_at: `${day}T06:00:00Z`,
      source: "device",
    } as Measurement;
  });
}

function onDay(metric: MetricType, value: number, custom?: string): Measurement {
  return {
    id: `${metric}-today`,
    member_id: "p1",
    metric_type: custom ? "other" : metric,
    custom_metric: custom ?? null,
    value,
    canonical_value:value, canonical_value2:null, canonical_unit: metric === "hrv" ? "ms" : "bpm", canonical_status:custom?"custom":"ready",canonical_version:1,    value2: null,
    unit: null,
    measured_at: `${ON}T06:00:00Z`,
    source: "device",
  } as Measurement;
}

function night(durationMin: number | null, nightOf = ON): SleepEntry {
  return {
    id: "s1",
    member_id: "p1",
    night_of: nightOf,
    sleep_start: `${nightOf}T23:00:00Z`,
    sleep_end: `${nightOf}T07:00:00Z`,
    duration_min: durationMin,
    duration_basis: "reported",
    quality: 4,
    latency_min: 10,
    awakenings: 1,
    nocturia: 0,
    journal: null,
    stages: null,
    source: "device",
  } as SleepEntry;
}

/** A steady 10-day HRV baseline of 50ms with a little spread, so SD > 0. */
const HRV_BASE = [48, 52, 49, 51, 50, 52, 48, 51, 49, 50];
const RHR_BASE = [55, 57, 54, 56, 55, 57, 54, 56, 55, 56];

describe("zToScore", () => {
  it("scores sitting exactly on your baseline as 'ready', not average", () => {
    expect(zToScore(0)).toBe(70);
  });

  it("is monotonic and clamped to 0-100", () => {
    expect(zToScore(1)).toBeGreaterThan(zToScore(0));
    expect(zToScore(-1)).toBeLessThan(zToScore(0));
    expect(zToScore(99)).toBe(100);
    expect(zToScore(-99)).toBe(0);
  });
});

describe("sleepDurationScore", () => {
  it("is flat at 100 from 7h up — oversleeping is not penalised", () => {
    expect(sleepDurationScore(7)).toBe(100);
    expect(sleepDurationScore(9.5)).toBe(100);
  });

  it("falls monotonically below 7h", () => {
    const hours = [6.5, 6, 5.5, 5, 4.5, 4, 3, 0];
    for (let i = 1; i < hours.length; i += 1) {
      expect(sleepDurationScore(hours[i])).toBeLessThan(sleepDurationScore(hours[i - 1]));
    }
  });

  it("never leaves 0-100", () => {
    for (const h of [-3, 0, 2, 5, 8, 24]) {
      const s = sleepDurationScore(h);
      expect(s).toBeGreaterThanOrEqual(0);
      expect(s).toBeLessThanOrEqual(100);
    }
  });
});

describe("computeReadiness", () => {
  it("returns null with no objective signal at all", () => {
    expect(computeReadiness({ on: ON })).toBeNull();
  });

  it("returns null for a subjective check-in ALONE — that is just the questionnaire", () => {
    expect(computeReadiness({ on: ON, subjective: 15 })).toBeNull();
  });

  it("scores from sleep alone when there is no wearable", () => {
    const r = computeReadiness({ on: ON, sleep: [night(480)] });
    expect(r).not.toBeNull();
    expect(r?.contributors.map((c) => c.key)).toEqual(["sleep"]);
    expect(r?.score).toBe(100); // 8h, single signal, weight renormalises to 1
  });

  it("skips a z-scored signal without enough baseline history", () => {
    const short = baseline("hrv", HRV_BASE.slice(0, BASELINE_MIN_DAYS - 1));
    const r = computeReadiness({
      on: ON,
      hrv: [...short, onDay("hrv", 60)],
      sleep: [night(480)],
    });
    // HRV is dropped rather than scored against a noisy 6-day mean.
    expect(r?.contributors.map((c) => c.key)).toEqual(["sleep"]);
  });

  it("rates HRV above baseline as good and below baseline as bad", () => {
    const high = computeReadiness({ on: ON, hrv: [...baseline("hrv", HRV_BASE), onDay("hrv", 62)] });
    const low = computeReadiness({ on: ON, hrv: [...baseline("hrv", HRV_BASE), onDay("hrv", 38)] });
    expect(high!.score).toBeGreaterThan(low!.score);
    expect(high!.contributors[0].tone).toBe("good");
    expect(low!.contributors[0].tone).toBe("bad");
  });

  it("INVERTS resting heart rate — lower than baseline is the good direction", () => {
    const lowRhr = computeReadiness({
      on: ON,
      restingHr: [...baseline("resting_heart_rate", RHR_BASE), onDay("resting_heart_rate", 49)],
    });
    const highRhr = computeReadiness({
      on: ON,
      restingHr: [...baseline("resting_heart_rate", RHR_BASE), onDay("resting_heart_rate", 63)],
    });
    expect(lowRhr!.score).toBeGreaterThan(highRhr!.score);
    expect(lowRhr!.contributors[0].tone).toBe("good");
    expect(highRhr!.contributors[0].tone).toBe("bad");
  });

  it("folds LEGACY other:hrv rows into the same series as first-class hrv", () => {
    const legacy = computeReadiness({
      on: ON,
      hrv: [...baseline("other", HRV_BASE, "hrv"), onDay("other", 62, "hrv")],
    });
    const modern = computeReadiness({ on: ON, hrv: [...baseline("hrv", HRV_BASE), onDay("hrv", 62)] });
    expect(legacy).not.toBeNull();
    expect(legacy!.score).toBe(modern!.score);
  });

  it("weights each baseline DAY equally, not each reading", () => {
    // One day that synced 20 readings must not outvote 20 ordinary days. Both series have the
    // same set of daily means, so they must score identically.
    const base = baseline("hrv", HRV_BASE);
    const dense = [
      ...base,
      // Re-log day 0's value 19 more times at other times of the same day.
      ...Array.from({ length: 19 }, (_, i) => ({ ...base[0], id: `dense-${i}` })),
    ];
    const plain = computeReadiness({ on: ON, hrv: [...base, onDay("hrv", 55)] });
    const withDense = computeReadiness({ on: ON, hrv: [...dense, onDay("hrv", 55)] });
    expect(withDense!.score).toBe(plain!.score);
  });

  it("averages several readings on the scored day", () => {
    const base = baseline("hrv", HRV_BASE);
    const one = computeReadiness({ on: ON, hrv: [...base, onDay("hrv", 50)] });
    const two = computeReadiness({
      on: ON,
      hrv: [...base, { ...onDay("hrv", 40), id: "a" }, { ...onDay("hrv", 60), id: "b" }],
    });
    expect(two!.score).toBe(one!.score); // mean(40,60) == 50
  });

  it("excludes the scored day from its own baseline", () => {
    // A wild value today must not drag the mean it is compared against.
    const r = computeReadiness({ on: ON, hrv: [...baseline("hrv", HRV_BASE), onDay("hrv", 200)] });
    expect(r!.contributors[0].score).toBe(100); // far above baseline, clamped
    expect(r!.contributors[0].detail).toContain("above your 10-day average");
  });

  it("blends signals by weight and reports every one of them", () => {
    const r = computeReadiness({
      on: ON,
      hrv: [...baseline("hrv", HRV_BASE), onDay("hrv", 50)],
      restingHr: [...baseline("resting_heart_rate", RHR_BASE), onDay("resting_heart_rate", 55.5)],
      sleep: [night(480)],
      subjective: SUBJECTIVE_MAX,
    });
    expect(r!.contributors.map((c) => c.key)).toEqual(["hrv", "resting_hr", "sleep", "subjective"]);
    expect(r!.sensors).toContain("HRV");
    // On baseline for HRV/RHR (70 each), perfect sleep (100) and perfect check-in (100).
    // 0.35*70 + 0.25*70 + 0.25*100 + 0.15*100 = 82
    expect(r!.score).toBe(82);
  });

  it("always returns a score inside 0-100 with a matching band", () => {
    const worst = computeReadiness({
      on: ON,
      hrv: [...baseline("hrv", HRV_BASE), onDay("hrv", 5)],
      restingHr: [...baseline("resting_heart_rate", RHR_BASE), onDay("resting_heart_rate", 120)],
      sleep: [night(120)],
      subjective: 0,
    });
    expect(worst!.score).toBeGreaterThanOrEqual(0);
    expect(worst!.band).toBe("take_it_easy");

    const best = computeReadiness({
      on: ON,
      hrv: [...baseline("hrv", HRV_BASE), onDay("hrv", 90)],
      restingHr: [...baseline("resting_heart_rate", RHR_BASE), onDay("resting_heart_rate", 40)],
      sleep: [night(500)],
      subjective: SUBJECTIVE_MAX,
    });
    expect(best!.score).toBeLessThanOrEqual(100);
    expect(best!.band).toBe("primed");
  });

  it("ignores a night that is not the scored day", () => {
    const r = computeReadiness({ on: ON, sleep: [night(480, "2026-07-18")] });
    expect(r).toBeNull();
  });

  it("every contributor carries an explanation — the score is never a bare number", () => {
    const r = computeReadiness({
      on: ON,
      hrv: [...baseline("hrv", HRV_BASE), onDay("hrv", 55)],
      sleep: [night(400)],
    });
    for (const c of r!.contributors) {
      expect(c.detail.length).toBeGreaterThan(0);
      expect(c.label.length).toBeGreaterThan(0);
    }
    expect(r!.headline).toMatch(/\w/);
  });
});

describe("computeResilience", () => {
  /** N consecutive nights of HRV ending on ON. */
  function nights(values: number[], custom?: string): Measurement[] {
    const end = Date.parse(`${ON}T00:00:00Z`);
    return values.map((v, i) => {
      const day = new Date(end - (values.length - 1 - i) * 86_400_000)
        .toISOString()
        .slice(0, 10);
      return {
        id: `n${i}`,
        member_id: "p1",
        metric_type: custom ? "other" : "hrv",
        custom_metric: custom ?? null,
        value: v,
      canonical_value:v, canonical_value2:null, canonical_unit: "ms", canonical_status:custom?"custom":"ready",canonical_version:1,
        value2: null,
        unit: "ms",
        measured_at: `${day}T06:00:00Z`,
        source: "device",
      } as Measurement;
    });
  }

  it("returns null below the minimum valid nights", () => {
    expect(computeResilience(nights([50, 52, 48, 51]), ON)).toBeNull();
  });

  it("rates a tight HRV series as steady and a swinging one as erratic", () => {
    const steady = computeResilience(nights([50, 51, 49, 50, 52, 50, 49]), ON);
    const erratic = computeResilience(nights([20, 80, 30, 95, 25, 70, 40]), ON);
    expect(steady!.band).toBe("steady");
    expect(erratic!.band).toBe("erratic");
    expect(steady!.score).toBeGreaterThan(erratic!.score);
  });

  it("is self-normalising — the same RELATIVE spread scores the same at any HRV level", () => {
    // This is the whole reason CV is the right statistic: absolute HRV isn't comparable
    // between people, so a low-HRV and a high-HRV person with equal variability must match.
    const low = computeResilience(nights([20, 22, 18, 20, 22, 18, 20]), ON);
    const high = computeResilience(nights([80, 88, 72, 80, 88, 72, 80]), ON);
    expect(low!.score).toBe(high!.score);
    expect(low!.cvPercent).toBeCloseTo(high!.cvPercent, 6);
  });

  it("reports the raw CV so the number is auditable", () => {
    const r = computeResilience(nights([50, 51, 49, 50, 52, 50, 49]), ON);
    expect(r!.cvPercent).toBeGreaterThan(0);
    expect(r!.cvPercent).toBeLessThan(10);
    expect(r!.nights).toBe(7);
  });

  it("folds legacy other:hrv rows in, like readiness does", () => {
    const legacy = computeResilience(nights([50, 51, 49, 50, 52, 50, 49], "hrv"), ON);
    const modern = computeResilience(nights([50, 51, 49, 50, 52, 50, 49]), ON);
    expect(legacy!.score).toBe(modern!.score);
  });

  it("ignores non-positive and out-of-window readings", () => {
    const withJunk = [...nights([50, 51, 49, 50, 52, 50, 49])];
    withJunk[0] = { ...withJunk[0], value: 0, canonical_value:0 };
    // Six valid nights left — still above the minimum, and the zero must not drag the mean.
    const r = computeResilience(withJunk, ON);
    expect(r!.nights).toBe(6);
    expect(r!.band).toBe("steady");
  });

  it("clamps the score to 0-100", () => {
    const wild = computeResilience(nights([1, 200, 3, 180, 2, 190, 4]), ON);
    expect(wild!.score).toBeGreaterThanOrEqual(0);
    const flat = computeResilience(nights([50, 50, 50, 50, 50, 50, 50]), ON);
    expect(flat!.score).toBe(100); // zero variation
  });
});

describe("readiness explanations", () => {
  it("keeps every contributor explained", () => {
    const r = computeReadiness({
      on: ON,
      hrv: [...baseline("hrv", HRV_BASE), onDay("hrv", 55)],
      sleep: [night(400)],
    });
    for (const c of r!.contributors) {
      expect(c.detail.length).toBeGreaterThan(0);
      expect(c.label.length).toBeGreaterThan(0);
    }
    expect(r!.headline).toMatch(/\w/);
  });
});

it("withholds unknown sleep from readiness even with a check-in", () => {
  const sleep = Array.from({length:7},(_,i)=>({...night(480,`2026-07-${20-i}`),duration_basis:"unknown" as const}));
  expect(computeReadiness({on:ON,sleep,subjective:15})).toBeNull();
  const r = computeReadiness({on:ON,sleep,subjective:15,hrv:[...baseline("hrv",HRV_BASE),onDay("hrv",50)]});
  expect(r?.contributors.map(c=>c.key)).not.toContain("sleep");
  expect(computeReadiness({on:ON,sleep:[night(420)],subjective:15})?.contributors.map(c=>c.key)).toContain("sleep");
});
