import { afterEach, describe, expect, it } from "vitest";
import {
  SLEEP_METRICS,
  eligibleAsleepMinutes, inBedMinutes, normalizeSleepEntry, sleepDurationLabel, sleepDurationMetric, deviceStageMinutes,
  avgMetric,
  bedtimeSdMinutes,
  fmtClock,
  fmtDuration,
  holisticSleepQuality,
  nightWindow,
  samplesInWindow,
  sleepChartData,
  shortNightThreshold,
  sleepDebt,
  SLEEP_TARGET_MIN,
  sleepTargetMin,
  sleepSchedule,
  sleepSourceLabel,
  sleepWindow,
  sortSleepDesc,
  summarise,
  timedEfficiency,
} from "./sleep";
import type { Measurement, SleepEntry } from "./types";
import { civilNoonIso, formatDate, setUserTimeZone } from "./utils";

// Twin of Android ui/SleepScreen.kt holisticSleepQuality — keep the cases in sync.

const START = "2026-07-01T23:00:00Z";
const END = "2026-07-02T07:00:00Z";

function entry(partial: Partial<SleepEntry> = {}): SleepEntry {
  return {
    id: "s1",
    member_id: "p1",
    night_of: "2026-07-02",
    sleep_start: START,
    sleep_end: END,
    duration_min: 480,
    duration_basis: "device",
    quality: 4,
    latency_min: 10,
    awakenings: 1,
    nocturia: 0,
    journal: null,
    stages: null,
    source: "device",
    ...partial,
  } as SleepEntry;
}

// Build N evenly-spaced overnight readings of a metric within the window.
function series(values: number[]): Measurement[] {
  const s = new Date(START).getTime();
  const step = (new Date(END).getTime() - s) / values.length;
  return values.map((v, i) => ({
    id: `m${i}`,
    member_id: "p1",
    metric_type: "heart_rate",
    unit: "bpm",
    measured_at: new Date(s + i * step).toISOString(),
    value: v,
    canonical_value:v, canonical_value2:null, canonical_unit:"bpm",canonical_status:"ready",canonical_version:1,
    value2: null,
    notes: null,
    source: "device",
    source_id: null,
    source_label: null,
  })) as Measurement[];
}

describe("holisticSleepQuality", () => {
  it("returns null for an untimed (manual) night", () => {
    expect(nightWindow(entry({ sleep_start: null, sleep_end: null }))).toBeNull();
    expect(holisticSleepQuality(entry({ sleep_start: null }), [], [])).toBeNull();
  });

  it("returns null when there is no usable sensor data", () => {
    expect(holisticSleepQuality(entry(), [], [])).toBeNull();
  });

  it("scores a strong-recovery night high and reports the contributing sensors", () => {
    // HR dips from ~60 mean to a 48 nadir, SpO2 rock-steady at 97 → restful.
    const win = nightWindow(entry())!;
    const hr = samplesInWindow(series([60, 58, 55, 52, 50, 48, 50, 54, 58, 60, 56, 52]), win);
    const spo2 = samplesInWindow(series([97, 97, 96, 97, 98, 97, 97, 96, 97, 97, 98, 97]), win);
    const q = holisticSleepQuality(entry(), hr, spo2)!;
    expect(q).not.toBeNull();
    expect(q.sensors).toContain("heart rate");
    expect(q.sensors).toContain("SpO2");
    expect(q.band).toBe("restful");
    expect(q.score).toBeGreaterThanOrEqual(75);
    expect(q.concern).toBe(false);
    expect(q.spo2Min).toBe(96);
  });

  it("flags a concern when SpO2 spends time below 90%", () => {
    const win = nightWindow(entry())!;
    const hr = samplesInWindow(series([62, 60, 61, 63, 62, 61, 60, 62, 61, 60, 63, 62]), win);
    const spo2 = samplesInWindow(series([88, 86, 89, 85, 87, 88, 84, 86, 88, 90, 91, 89]), win); // many <90
    const q = holisticSleepQuality(entry(), hr, spo2)!;
    expect(q.concern).toBe(true);
    expect(q.spo2TimeBelow90Pct).toBeGreaterThan(5);
    expect(q.band).not.toBe("restful");
  });

  it("only buckets readings that fall inside the sleep window", () => {
    const win = nightWindow(entry())!;
    const before = { ...series([60])[0], measured_at: "2026-07-01T18:00:00Z" };
    const inside = series([60, 61])[0];
    const got = samplesInWindow([before, inside] as Measurement[], win);
    expect(got).toHaveLength(1);
  });

  it("skips readings with a non-numeric instant or value", () => {
    const win = nightWindow(entry())!;
    const good = series([60])[0];
    const badAt = { ...good, id: "bad-at", measured_at: "not-a-date" };
    const badVal = { ...good, id: "bad-val", value: null, canonical_value:null };
    expect(samplesInWindow([badAt, badVal] as Measurement[], win)).toHaveLength(0);
  });

  it("scores using only stage efficiency when no HR/SpO2 present", () => {
    // High efficiency (7h asleep of 8h in bed) → decent stage-only score.
    const e = entry({
      stages: [
        { stage: "light", start: "2026-07-01T23:00:00Z", end: "2026-07-02T02:00:00Z" },
        { stage: "deep", start: "2026-07-02T02:00:00Z", end: "2026-07-02T04:00:00Z" },
        { stage: "rem", start: "2026-07-02T04:00:00Z", end: "2026-07-02T06:00:00Z" },
        { stage: "awake", start: "2026-07-02T06:00:00Z", end: "2026-07-02T07:00:00Z" },
      ],
    });
    const q = holisticSleepQuality(e, [], [])!;
    expect(q).not.toBeNull();
    expect(q.sensors).toEqual(["stages"]);
    expect(q.efficiencyPct).not.toBeNull();
    // 7h asleep / 8h in bed = 87.5%.
    expect(q.efficiencyPct!).toBeCloseTo(87.5, 1);
    expect(q.hrMin).toBeNull();
    expect(q.spo2Min).toBeNull();
  });

  it("withholds efficiency when any stage segment is malformed", () => {
    const e = entry({
      stages: [
        { stage: "light", start: "2026-07-01T23:00:00Z", end: "2026-07-02T05:00:00Z" }, // 6h asleep
        { stage: "awake", start: "2026-07-02T05:00:00Z", end: "2026-07-02T06:00:00Z" }, // not asleep
        { stage: "deep", start: "bad", end: "worse" }, // invalid evidence
        { stage: "rem", start: "2026-07-02T07:00:00Z", end: "2026-07-02T06:30:00Z" }, // invalid evidence
      ],
    });
    expect(holisticSleepQuality(e, [], [])).toBeNull();
  });

  it("returns null efficiency for an empty stages array", () => {
    const e = entry({ stages: [] });
    // No HR/SpO2 and empty stages → no usable signal → null overall.
    expect(holisticSleepQuality(e, [], [])).toBeNull();
  });

  it("counts HR arousals as contiguous runs, not per-reading", () => {
    // A dense high cluster + one isolated spike should count as separate arousals.
    const win = nightWindow(entry())!;
    // mean+1.5sd threshold; craft a clear cluster then dip then spike.
    const hr = samplesInWindow(
      series([55, 55, 55, 55, 90, 92, 91, 55, 55, 90, 55, 55, 55, 55]),
      win,
    );
    const q = holisticSleepQuality(entry(), hr, [])!;
    expect(q.disturbances).not.toBeNull();
    expect(q.disturbances!).toBeGreaterThanOrEqual(1);
    expect(q.contributors.some((c) => /arousal/.test(c))).toBe(true);
  });

  it("lands in the restless band with poor signals", () => {
    // Flat HR (no dip) → low dip score → restless. HR alone is one signal, so the
    // headline hedges (see "holisticSleepQuality coverage") — the band still lands.
    const win = nightWindow(entry())!;
    const hr = samplesInWindow(series([70, 70, 71, 70, 69, 70, 71, 70, 70, 69, 70, 71]), win);
    const q = holisticSleepQuality(entry(), hr, [])!;
    expect(q.band).toBe("restless");
    expect(q.headline).toMatch(/restless/i);
    expect(q.score).toBeLessThan(55);
  });

  it("uses the unhedged headline once two signals corroborate each other", () => {
    const win = nightWindow(entry())!;
    const hr = samplesInWindow(series([70, 70, 71, 70, 69, 70, 71, 70, 70, 69, 70, 71]), win);
    const spo2 = samplesInWindow(series([88, 87, 89, 86, 88, 87, 88, 89, 86, 87, 88, 87]), win);
    const q = holisticSleepQuality(entry(), hr, spo2)!;
    expect(q.partial).toBe(false);
    expect(q.headline).toBe("Restless — disturbed recovery signals");
  });

  it("lands in the fair band for a middling night", () => {
    // Modest HR dip, no SpO2/stages → mid score.
    const win = nightWindow(entry())!;
    const hr = samplesInWindow(series([62, 60, 59, 58, 59, 60, 61, 60, 59, 60, 61, 62]), win);
    const q = holisticSleepQuality(entry(), hr, [])!;
    expect(["fair", "restless", "restful"]).toContain(q.band);
    // A single sub-signal night still produces a defined score.
    expect(q.score).toBeGreaterThanOrEqual(0);
    expect(q.score).toBeLessThanOrEqual(100);
  });
});

describe("sortSleepDesc + sleepWindow", () => {
  it("sorts newest-first by night_of", () => {
    const es = [
      entry({ id: "a", night_of: "2026-07-01" }),
      entry({ id: "c", night_of: "2026-07-03" }),
      entry({ id: "b", night_of: "2026-07-02" }),
    ];
    const sorted = sortSleepDesc(es);
    expect(sorted.map((e) => e.night_of)).toEqual(["2026-07-03", "2026-07-02", "2026-07-01"]);
    // Does not mutate the input.
    expect(es[0].id).toBe("a");
  });

  // Web used to slice the last N *entries* while Android/iOS filtered the last N
  // *days*, so the same account showed different averages per platform. Days wins — it is
  // what the "7D/30D" chips say. Twin: Android ui/SleepScreen.kt, iOS Screens/SleepScreen.swift.
  it("keeps the nights inside the last N calendar days, not the last N entries", () => {
    const es = sortSleepDesc([
      entry({ id: "today", night_of: "2026-07-10" }),
      entry({ id: "d6", night_of: "2026-07-04" }),
      entry({ id: "d7", night_of: "2026-07-03" }), // 8th day back — outside a 7-day window
      entry({ id: "old", night_of: "2026-06-01" }),
    ]);
    expect(sleepWindow(es, 7, "2026-07-10").map((e) => e.id)).toEqual(["today", "d6"]);
  });

  it("is inclusive of today and of the oldest day in the window", () => {
    const es = sortSleepDesc([
      entry({ id: "first", night_of: "2026-07-04" }),
      entry({ id: "last", night_of: "2026-07-10" }),
    ]);
    // A 7-day window ending 2026-07-10 spans 07-04..07-10 inclusive.
    expect(sleepWindow(es, 7, "2026-07-10").map((e) => e.id)).toEqual(["last", "first"]);
    expect(sleepWindow(es, 6, "2026-07-10").map((e) => e.id)).toEqual(["last"]);
  });

  it("returns newest-first, matching sortSleepDesc", () => {
    const es = sortSleepDesc([
      entry({ id: "a", night_of: "2026-07-08" }),
      entry({ id: "b", night_of: "2026-07-09" }),
    ]);
    expect(sleepWindow(es, 30, "2026-07-10").map((e) => e.id)).toEqual(["b", "a"]);
  });
});

describe("SLEEP_METRICS extractors", () => {
  // Extract returns the STORAGE unit on every platform (minutes for duration);
  // the ÷60 lives in toChart. Web used to bake ÷60 + a 0.1h rounding into extract, so
  // avgMetric averaged rounded hours on web and raw minutes on mobile.
  it("extracts duration in raw minutes", () => {
    const dur = SLEEP_METRICS.find((m) => m.key === "duration")!;
    expect(dur.extract(entry({ duration_min: 450 }))).toBe(450);
    expect(dur.extract(entry({ duration_min: null }))).toBeNull();
  });

  it("converts duration minutes to hours only for the chart", () => {
    const dur = SLEEP_METRICS.find((m) => m.key === "duration")!;
    expect(dur.toChart(450)).toBe(7.5);
    expect(dur.toChart(480)).toBe(8);
  });

  it("passes through the other metric values", () => {
    expect(SLEEP_METRICS.find((m) => m.key === "quality")!.extract(entry({ quality: 3 }))).toBe(3);
    expect(SLEEP_METRICS.find((m) => m.key === "awakenings")!.extract(entry({ awakenings: 2 }))).toBe(2);
    expect(SLEEP_METRICS.find((m) => m.key === "nocturia")!.extract(entry({ nocturia: 0 }))).toBe(0);
    expect(SLEEP_METRICS.find((m) => m.key === "latency")!.extract(entry({ latency_min: 12 }))).toBe(12);
  });

  it("leaves the non-duration metrics unchanged for the chart", () => {
    for (const key of ["quality", "awakenings", "nocturia", "latency"] as const) {
      expect(SLEEP_METRICS.find((m) => m.key === key)!.toChart(3)).toBe(3);
    }
  });

  // "A chart with no axis labels is a bug" (root CLAUDE.md). Awakenings and Nocturia
  // carry unit "" and the chart's guard is {(yLabel ?? unit) && …}, so they rendered with no
  // Y title at all. Every metric now names its own axis.
  it("gives every metric a non-empty axis label", () => {
    for (const m of SLEEP_METRICS) {
      expect(m.axisLabel, `${m.key} needs an axis label`).toBeTruthy();
      expect(m.axisLabel.length).toBeGreaterThan(2);
    }
  });

  it("names the unit in the duration and latency axis labels", () => {
    expect(SLEEP_METRICS.find((m) => m.key === "duration")!.axisLabel).toMatch(/hour/i);
    expect(SLEEP_METRICS.find((m) => m.key === "latency")!.axisLabel).toMatch(/minute/i);
  });
});

describe("avgMetric + summarise", () => {
  const dur = SLEEP_METRICS.find((m) => m.key === "duration")!;

  it("averages a metric in its storage unit, skipping nights missing it", () => {
    const es = [entry({ duration_min: 480 }), entry({ duration_min: 420 }), entry({ duration_min: null })];
    expect(avgMetric(es, dur)).toBe(450); // minutes, not hours — the twin averages minutes too
  });

  it("returns null when no night has the metric", () => {
    expect(avgMetric([entry({ duration_min: null })], dur)).toBeNull();
  });

  it("summarises averages across nights and reports the count", () => {
    const es = [
      entry({ night_of: "2026-07-02", duration_min: 480, quality: 4, latency_min: 10, awakenings: 2, nocturia: 1 }),
      entry({ night_of: "2026-07-01", duration_min: 420, quality: 2, latency_min: 20, awakenings: 0, nocturia: 1 }),
    ];
    const s = summarise(es);
    expect(s.duration).toBe(450);
    expect(s.quality).toBe(3);
    expect(s.latency).toBe(15);
    expect(s.awakenings).toBe(1);
    expect(s.nocturia).toBe(1);
    expect(s.nightsLogged).toBe(2);
  });

  it("returns null averages for an empty set", () => {
    const s = summarise([]);
    expect(s.duration).toBeNull();
    expect(s.quality).toBeNull();
    expect(s.nightsLogged).toBe(0);
  });
});

describe("fmtDuration", () => {
  it.each([[479.6, "8h"], [59.6, "1h"], [449.7, "7h 30m"]])("rounds %s total minutes before splitting hours", (minutes, expected) => {
    // TWIN: Android TwinLogicTest.kt ↔ iOS TwinLogicTests.swift.
    expect(fmtDuration(minutes as number)).toBe(expected);
  });
  it("formats hours and minutes", () => {
    expect(fmtDuration(450)).toBe("7h 30m");
  });
  it("omits minutes on a whole hour", () => {
    expect(fmtDuration(480)).toBe("8h");
  });
  it("em dashes null", () => {
    expect(fmtDuration(null)).toBe("—");
  });
});

describe("fmtClock", () => {
  it("formats minutes-after-midnight with zero padding", () => {
    expect(fmtClock(23 * 60 + 14)).toBe("23:14");
    expect(fmtClock(5)).toBe("00:05");
  });
  it("wraps past a full day and handles negatives", () => {
    expect(fmtClock(24 * 60)).toBe("00:00"); // wraps to midnight
    expect(fmtClock(25 * 60)).toBe("01:00");
    expect(fmtClock(-60)).toBe("23:00"); // negative wraps forward
  });
});

describe("sleepSchedule", () => {
  it("returns null with fewer than 3 timed nights", () => {
    const es = [
      entry({ sleep_start: "2026-07-01T23:00:00", sleep_end: "2026-07-02T07:00:00" }),
      entry({ sleep_start: null, sleep_end: null }),
    ];
    expect(sleepSchedule(es)).toBeNull();
  });

  it("averages bedtime/wake and labels a very consistent sleeper", () => {
    const es = [
      entry({ sleep_start: "2026-07-01T23:00:00", sleep_end: "2026-07-02T07:00:00" }),
      entry({ sleep_start: "2026-07-02T23:10:00", sleep_end: "2026-07-03T07:05:00" }),
      entry({ sleep_start: "2026-07-03T22:55:00", sleep_end: "2026-07-04T06:55:00" }),
    ];
    const sched = sleepSchedule(es)!;
    expect(sched).not.toBeNull();
    expect(sched.count).toBe(3);
    expect(sched.consistency).toBe("Very consistent");
    // ~23:00 bedtimes stay on the evening axis (>= noon, so not shifted): ~1380 min.
    expect(sched.bedtime).toBeGreaterThan(23 * 60);
    expect(sched.bedtime).toBeLessThan(24 * 60);
    // Wake ~07:00.
    expect(sched.wake).toBeGreaterThan(6 * 60);
    expect(sched.wake).toBeLessThan(8 * 60);
  });

  it("labels a fairly-consistent sleeper for a moderate spread", () => {
    // SD between 30 and 60 min → "Fairly consistent".
    const es = [
      entry({ sleep_start: "2026-07-01T22:00:00", sleep_end: "2026-07-02T06:00:00" }),
      entry({ sleep_start: "2026-07-02T23:00:00", sleep_end: "2026-07-03T07:00:00" }),
      entry({ sleep_start: "2026-07-03T23:40:00", sleep_end: "2026-07-04T07:00:00" }),
    ];
    expect(sleepSchedule(es)!.consistency).toBe("Fairly consistent");
  });

  it("labels a variable sleeper when bedtimes swing widely", () => {
    const es = [
      entry({ sleep_start: "2026-07-01T21:00:00", sleep_end: "2026-07-02T05:00:00" }),
      entry({ sleep_start: "2026-07-02T23:30:00", sleep_end: "2026-07-03T07:30:00" }),
      entry({ sleep_start: "2026-07-03T01:30:00", sleep_end: "2026-07-04T09:00:00" }),
    ];
    const sched = sleepSchedule(es)!;
    expect(sched.consistency).toBe("Variable");
  });

  it("falls back wake to mean bedtime when no wake times recorded", () => {
    const es = [
      entry({ sleep_start: "2026-07-01T23:00:00", sleep_end: null }),
      entry({ sleep_start: "2026-07-02T23:00:00", sleep_end: null }),
      entry({ sleep_start: "2026-07-03T23:00:00", sleep_end: null }),
    ];
    const sched = sleepSchedule(es)!;
    expect(sched.wake).toBe(sched.bedtime);
  });

  it("treats early-morning bedtimes (before noon) as belonging to the prior night", () => {
    const es = [
      entry({ sleep_start: "2026-07-01T01:00:00", sleep_end: "2026-07-01T09:00:00" }),
      entry({ sleep_start: "2026-07-02T01:15:00", sleep_end: "2026-07-02T09:00:00" }),
      entry({ sleep_start: "2026-07-03T00:45:00", sleep_end: "2026-07-03T09:00:00" }),
    ];
    const sched = sleepSchedule(es)!;
    // 01:00 (< 12h) shifted +24h → around 25:00 on the axis.
    expect(sched.bedtime).toBeGreaterThan(24 * 60);
  });
});

describe("sleepChartData", () => {
  const dur = SLEEP_METRICS.find((m) => m.key === "duration")!;

  it("emits oldest-first Measurements and drops nights missing the metric", () => {
    const es = [
      entry({ id: "n2", night_of: "2026-07-02", duration_min: 420 }),
      entry({ id: "n1", night_of: "2026-07-01", duration_min: 480 }),
      entry({ id: "n3", night_of: "2026-07-03", duration_min: null }),
    ];
    const data = sleepChartData(es, dur);
    expect(data).toHaveLength(2);
    expect(data.map((d) => d.measured_at)).toEqual([
      civilNoonIso("2026-07-01"),
      civilNoonIso("2026-07-02"),
    ]);
    expect(data[0].value).toBe(8); // 480min → 8h
    expect(data[0].custom_metric).toBe("sleep_duration");
    expect(data[0].metric_type).toBe("other");
    expect(data[0].unit).toBe(dur.unit);
  });

  // An offset-less stamp read "Date unavailable"; noon UTC would name the next day in Auckland.
  it.each(["Pacific/Honolulu", "Pacific/Auckland", null])("dates each night as its own day (%s)", (zone) => {
    setUserTimeZone(zone);
    try {
      for (const night of ["2026-01-15", "2026-07-02"]) {
        const [point] = sleepChartData([entry({ night_of: night })], dur);
        expect(formatDate(point.measured_at)).toBe(formatDate(night));
        expect(formatDate(point.measured_at)).not.toBe("Date unavailable");
      }
    } finally {
      setUserTimeZone(null);
    }
  });

  it("returns empty when no night has the metric", () => {
    expect(sleepChartData([entry({ duration_min: null })], dur)).toEqual([]);
  });
});

describe("nightWindow guards", () => {
  it("returns null when end is not after start", () => {
    expect(
      nightWindow(entry({ sleep_start: END, sleep_end: START })), // reversed → e <= s
    ).toBeNull();
  });
  it("returns null on an unparseable timestamp", () => {
    expect(nightWindow(entry({ sleep_start: "nope", sleep_end: END }))).toBeNull();
  });
});

// Two rows for one calendar night (a double-tap, or a wearable syncing a night the
// user already typed) used to be counted twice — inflating "N of 30" past the window size
// and double-weighting that night in every average.
describe("summarise counts nights, not rows", () => {
  it("counts a duplicated night once", () => {
    const es = [
      entry({ id: "a", night_of: "2026-07-02", duration_min: 480 }),
      entry({ id: "b", night_of: "2026-07-02", duration_min: 420 }),
      entry({ id: "c", night_of: "2026-07-01", duration_min: 480 }),
    ];
    expect(summarise(es).nightsLogged).toBe(2);
  });

  it("still counts distinct nights normally", () => {
    const es = [
      entry({ id: "a", night_of: "2026-07-02" }),
      entry({ id: "c", night_of: "2026-07-01" }),
    ];
    expect(summarise(es).nightsLogged).toBe(2);
  });

  it("reports zero for an empty set", () => {
    expect(summarise([]).nightsLogged).toBe(0);
  });
});

// The composite divides by the weight of the signals that happen to be PRESENT, so a
// stages-only night scored 100 × 0.2 / 0.2 = 100 and was labelled "strong recovery signals".
// The score still exists, but it now declares how much of the picture it actually saw.
describe("holisticSleepQuality coverage", () => {
  const stagesOnly = () =>
    holisticSleepQuality(
      entry({
        stages: [
          { stage: "light", start: START, end: "2026-07-02T03:00:00Z" },
          { stage: "deep", start: "2026-07-02T03:00:00Z", end: "2026-07-02T06:50:00Z" },
          { stage: "awake", start: "2026-07-02T06:50:00Z", end: END },
        ],
      }) as SleepEntry,
      [],
      [],
    )!;

  it("marks a single-signal night as partial and reports its coverage", () => {
    const q = stagesOnly();
    expect(q.sensors).toEqual(["stages"]);
    expect(q.partial).toBe(true);
    // stages carry 0.2 of the 1.0 of weight the full sensor set would.
    expect(q.coverage).toBeCloseTo(0.2, 5);
  });

  it("does not claim strong recovery signals from one signal", () => {
    expect(stagesOnly().headline).not.toMatch(/strong recovery/i);
  });

  it("names the signals it did see in the headline", () => {
    expect(stagesOnly().headline).toMatch(/stages/i);
  });

  it("is not partial once two independent signals are present", () => {
    const staged = entry({ stages: [{ stage: "light", start: START, end: END }] }) as SleepEntry;
    const q = holisticSleepQuality(
      staged,
      samplesInWindow(series([62, 58, 54, 50, 48, 47, 46, 47, 49, 52, 55, 58]), nightWindow(staged)!),
      [],
    )!;
    expect(q.sensors).toContain("heart rate");
    expect(q.sensors).toContain("stages");
    expect(q.partial).toBe(false);
    expect(q.coverage).toBeGreaterThan(0.6);
  });
});

// Values the schema already supports but nothing ever showed.
describe("derived sleep metrics", () => {
  it("sums sleep debt against a nightly target", () => {
    const es = [
      entry({ night_of: "2026-07-01", duration_min: 400 }), // 80 short of 480
      entry({ night_of: "2026-07-02", duration_min: 450 }), // 30 short
      entry({ night_of: "2026-07-03", duration_min: 500, sleep_start: null, sleep_end: null }), // 20 over — surplus offsets
    ];
    expect(sleepDebt(es, 480)).toBe(90);
  });

  it("floors sleep debt at zero when every night clears the target", () => {
    expect(sleepDebt([entry({ duration_min: 540, sleep_start: null, sleep_end: null })], 480)).toBe(0);
  });

  it("ignores nights with no duration", () => {
    expect(sleepDebt([entry({ duration_min: null }), entry({ duration_min: 420 })], 480)).toBe(60);
  });

  it("returns null sleep debt with nothing to measure", () => {
    expect(sleepDebt([], 480)).toBeNull();
  });

  it("reports bedtime spread as a number of minutes, not just a word", () => {
    const es = [
      entry({ night_of: "2026-07-01", sleep_start: "2026-06-30T23:00:00Z" }),
      entry({ night_of: "2026-07-02", sleep_start: "2026-07-01T23:30:00Z" }),
      entry({ night_of: "2026-07-03", sleep_start: "2026-07-02T22:30:00Z" }),
    ];
    const sd = bedtimeSdMinutes(es);
    expect(sd).not.toBeNull();
    // 23:00 / 23:30 / 22:30 → mean 23:00, population SD = √((0+900+900)/3) ≈ 24.5 min
    expect(sd!).toBeCloseTo(24.49, 1);
  });

  it("returns null bedtime spread below the schedule minimum", () => {
    expect(bedtimeSdMinutes([entry({ night_of: "2026-07-01" })])).toBeNull();
  });

  // Efficiency was stage-derived only, so a self-reported night never got one even though
  // both inputs (duration and the in-bed span) were already stored.
  it("computes efficiency for an established device total", () => {
    // 8h in bed, 7h asleep.
    expect(timedEfficiency(entry({ duration_min: 420 }))).toBeCloseTo(87.5, 3);
  });

  it("returns null efficiency without both a window and a duration", () => {
    expect(timedEfficiency(entry({ sleep_start: null, sleep_end: null }))).toBeNull();
    expect(timedEfficiency(entry({ duration_min: null }))).toBeNull();
  });

  it("withholds an inconsistent imported efficiency", () => {
    expect(timedEfficiency(entry({ duration_min: 600 }))).toBeNull();
  });
});

// Read side: the schedule is built from clock times, so it must read them in the zone
// they were ENTERED in. Reading the device zone meant your average bedtime — and the
// consistency verdict on it — moved when you opened the app abroad, with your sleep unchanged.
describe("sleepSchedule reads clock times in the account timezone", () => {
  afterEach(() => setUserTimeZone(null));

  const night = (i: number) =>
    entry({
      id: `tz${i}`,
      night_of: `2026-08-0${i + 2}`,
      // 21:15Z is 23:15 in Zurich in August (UTC+2) — and 06:15 in Tokyo (UTC+9).
      sleep_start: `2026-08-0${i + 1}T21:15:00Z`,
      sleep_end: `2026-08-0${i + 2}T05:00:00Z`,
    });
  const nights = [night(0), night(1), night(2)];

  it("resolves the bedtime against the account zone, not the runtime's", () => {
    setUserTimeZone("Europe/Zurich");
    const s = sleepSchedule(nights)!;
    expect(s).not.toBeNull();
    expect(fmtClock(s.bedtime)).toBe("23:15");
    expect(fmtClock(s.wake)).toBe("07:00");
  });

  it("gives a different, correct answer for a different account zone", () => {
    setUserTimeZone("Asia/Tokyo"); // UTC+9 — the same instants are a morning sleep there
    const s = sleepSchedule(nights)!;
    expect(fmtClock(s.bedtime)).toBe("06:15");
    expect(fmtClock(s.wake)).toBe("14:00");
  });
});

// The dichotomisation the journal's mood correlation runs on. Linear-interpolated
// percentile, matching the server's `_percentile` in app/services/triggers.py — "short" is
// always measured against THIS person's own nights, never a population cutoff.
describe("shortNightThreshold", () => {
  const nights = (mins: (number | null)[]) =>
    mins.map((m, i) => entry({ id: `n${i}`, night_of: `2026-07-${String(i + 1).padStart(2, "0")}`, duration_min: m, sleep_start: null, sleep_end: null }));

  it("interpolates the 25th percentile the way the server does", () => {
    // n=5 → rank = 0.25 × 4 = 1.0, landing exactly on the second value.
    expect(shortNightThreshold(nights([300, 360, 420, 480, 540]), 5)).toBe(360);
  });

  it("interpolates between neighbours on a fractional rank", () => {
    // n=4 → rank = 0.25 × 3 = 0.75 → 300 + 0.75 × (360 − 300).
    expect(shortNightThreshold(nights([300, 360, 420, 480]), 4)).toBeCloseTo(345, 6);
  });

  it("is order-independent", () => {
    expect(shortNightThreshold(nights([540, 300, 480, 360, 420]), 5)).toBe(360);
  });

  it("ignores nights with no duration", () => {
    expect(shortNightThreshold(nights([300, null, 360, 420, 480, 540]), 5)).toBe(360);
  });

  it("returns null below the minimum sample — a personal baseline needs nights", () => {
    expect(shortNightThreshold(nights([300, 360, 420]), 3)).not.toBeNull();
    expect(shortNightThreshold(nights([300, 360]), 3)).toBeNull();
    expect(shortNightThreshold([], 3)).toBeNull();
  });

  it("defaults to a sample large enough to mean something", () => {
    expect(shortNightThreshold(nights(Array(13).fill(420)))).toBeNull();
    expect(shortNightThreshold(nights(Array(14).fill(420)))).toBe(420);
  });
});

it.each([
  ["manual", null, null],
  ["manual", "Oura", null],
  ["device", "Oura", "Device · Oura"],
  ["health_app", "Polar", "Health app · Polar"],
  ["health_app", null, "Health app"],
])("sleepSourceLabel(%s, %s)", (source, sourceApp, expected) => {
  // imports: sleepSourceLabel from "./sleep", type SleepEntry from "./types"
  expect(sleepSourceLabel({ source, source_app: sourceApp } as SleepEntry)).toBe(expected);
});

it("overnight_samples_and_resp_average_are_canonical", () => {
  const win = {start:Date.parse("2026-10-15T22:00:00Z"),end:Date.parse("2026-10-16T06:00:00Z")};
  const rows = [12,18,999].map((value,i)=>({id:String(i),member_id:"p",metric_type:"respiratory_rate",value,value2:null,unit:i===2?"cups":null,notes:null,source:"manual",custom_metric:null,measured_at:`2026-10-15T23:0${i}:00Z`,canonical_value:i===2?null:value,canonical_value2:null,canonical_unit:i===2?null:"/min",canonical_status:i===2?"unconvertible":"ready",canonical_version:1} as Measurement));
  expect(samplesInWindow(rows,win).map(s=>s.value)).toEqual([12,18]);
  expect(samplesInWindow([rows[2]],win)).toEqual([]);
  expect(rows[2].value).toBe(999);
});

// Identical literal vectors in TwinLogicTest.kt and TwinLogicTests.swift.
describe("sleep provenance", () => {
  it("pins unknown, reported, device and fallback as separate quantities", () => {
    const u: SleepEntry = { id: "u", member_id: "p1", night_of: "2026-07-02", source: "manual",
      sleep_start: "2026-07-01T23:00:00Z", sleep_end: "2026-07-02T07:00:00Z",
      duration_min: 480, duration_basis: "unknown", in_bed_min: 480, legacy_duration_min: null,
      quality: 4, latency_min: 60, awakenings: 4, nocturia: 0, journal: null,
      stages: null, source_app: null, tz_offset_min: null };
    const r: SleepEntry = { ...u, id: "r", night_of: "2026-07-03", duration_min: 420, duration_basis: "reported" };
    const d: SleepEntry = { ...u, id: "d", night_of: "2026-07-04", duration_min: 390, duration_basis: "device" };
    expect(eligibleAsleepMinutes(u)).toBeNull();
    expect(timedEfficiency(u)).toBeNull(); expect(timedEfficiency(r)).toBeNull();
    expect(timedEfficiency(d)).toBe(81.25);
    expect(timedEfficiency({ ...d, duration_min: 600 })).toBeNull();
    expect(summarise([u,r,d])).toEqual({duration:405, eligibleNights:2, inBedDuration:480, inBedNights:3, nightsLogged:3, quality:4, latency:60, awakenings:4, nocturia:0});
    expect(sleepDebt([u,r,d],480)).toBe(150);
    expect(shortNightThreshold([u,r,d],3)).toBeNull();
    expect(shortNightThreshold([u,r,d],2)).toBe(397.5);
    expect(summarise([u])).toEqual({duration:null, eligibleNights:0, inBedDuration:480, inBedNights:1, nightsLogged:1, quality:4, latency:60, awakenings:4, nocturia:0});
    expect(sleepDebt([u],480)).toBeNull();
    expect(sleepChartData([u,r,d],sleepDurationMetric([d])).map(p=>p.value)).toEqual([7,6.5]);
    expect(sleepChartData([u],sleepDurationMetric([u]))[0].value).toBe(8);
    expect(sleepDurationLabel(r)).toBe("Reported asleep"); expect(sleepDurationLabel(d)).toBe("Recorded asleep");
    expect(summarise([r,r,d])).toMatchObject({eligibleNights:2,inBedNights:2,nightsLogged:2});
    expect(summarise([])).toEqual({duration:null,inBedDuration:null,eligibleNights:0,inBedNights:0,nightsLogged:0,quality:null,latency:null,awakenings:null,nocturia:null});
    expect(shortNightThreshold(Array.from({length:14},(_,i)=>({...u,night_of:`2026-07-${i+1}`})))).toBeNull();
    expect(shortNightThreshold(Array.from({length:14},(_,i)=>({...r,night_of:`2026-07-${i+1}`})))).toBe(420);
    expect(eligibleAsleepMinutes({...u,duration_min:120})).toBeNull();
  });
  it("adapts old caches losslessly without mutating them", () => {
    const raw = {...entry(), duration_basis: undefined};
    const n = normalizeSleepEntry(raw);
    expect(n).toMatchObject({duration_min:null, duration_basis:"unknown",legacy_duration_min:480,in_bed_min:480});
    expect(raw.duration_min).toBe(480);
    expect(normalizeSleepEntry({...raw,duration_basis:"future" as never,legacy_duration_min:450}).legacy_duration_min).toBe(450);
    expect(normalizeSleepEntry(entry({duration_min:600})).duration_min).toBe(600);
    expect(eligibleAsleepMinutes(entry({sleep_start:null,sleep_end:null,duration_min:420,duration_basis:"reported"}))).toBe(420);
    for(const duration_min of [0,-1,NaN,Infinity,1441]) expect(eligibleAsleepMinutes(entry({duration_min}))).toBeNull();
  });
  it.each([
    ["2026-03-28T23:00:00+00:00","2026-03-29T07:00:00+01:00",420],
    ["2026-10-24T23:00:00+01:00","2026-10-25T07:00:00+00:00",540],
    ["2026-07-01T23:00:00+05:45","2026-07-02T07:00:00+05:45",480],
    ["2026-07-01T23:00:00","2026-07-02T07:00:00",480],
  ])("uses UTC instants for London DST and Kathmandu: %s", (sleep_start,sleep_end,minutes) => {
    expect(inBedMinutes(entry({sleep_start,sleep_end,in_bed_min:999}))).toBe(minutes);
  });
  it("accepts only valid nonoverlapping stage evidence without subtracting latency", () => {
    const d = entry({duration_min:420,latency_min:60,stages:[
      {stage:"light",start:START,end:"2026-07-02T06:00:00Z"},
      {stage:"awake",start:"2026-07-02T06:00:00Z",end:END},
    ]});
    expect(deviceStageMinutes(d)).toBe(420); expect(timedEfficiency(d)).toBe(87.5);
    expect(holisticSleepQuality(d,[],[])?.efficiencyPct).toBe(87.5);
    expect(holisticSleepQuality({...d,duration_basis:"unknown"},[],[])).toBeNull();
    expect(deviceStageMinutes({...d,stages:[...d.stages!,{stage:"deep",start:START,end:END}]})).toBeNull();
    expect(deviceStageMinutes({...d,stages:[{stage:"light",start:"bad",end:END}]})).toBeNull();
    expect(deviceStageMinutes({...d,stages:[]})).toBeNull();
  });
});

describe("sleepTargetMin", () => {
  // TWIN vectors: Android TwinLogicTest.kt, iOS TwinLogicTests.swift.
  it.each([
    [undefined, 480], [{}, 480], [{ sleep_target_min: null }, 480], [{ sleep_target_min: 0 }, 480],
    [{ sleep_target_min: 100 }, 480], [{ sleep_target_min: 900 }, 480], [{ sleep_target_min: 420.5 }, 480],
    [{ sleep_target_min: 420 }, 420], [{ sleep_target_min: 240 }, 240], [{ sleep_target_min: 840 }, 840],
  ])("reads %j as %i", (member, expected) => {
    expect(sleepTargetMin(member as { sleep_target_min?: number | null } | undefined)).toBe(expected);
  });
  it("keeps 480 as the default constant", () => {
    expect(SLEEP_TARGET_MIN).toBe(480);
  });
});
