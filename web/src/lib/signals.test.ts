import { describe, expect, it } from "vitest";
import {
  allClear,
  coverageSummary,
  diffSignals,
  groupByMember,
  LAB_WINDOW_DAYS,
  MEASUREMENT_WINDOW_DAYS,
  MIN_SERIES_READINGS,
  overdueEvents,
  signalCoverage,
  shiftDate,
  signalsSince,
  sweepSignals,
  type SignalInput,
} from "./signals";
import type {
  CalendarEvent,
  DocumentMeta,
  LabPanel,
  MeasurementDaily,
  Member,
  SeriesSummary,
  Supplement,
} from "./types";
import { formatDateTime, setUserMeasurementPrefs } from "@/lib/utils";
import { resolvedBand } from "@/test/measurementSummaryFixtures";

// The signal sweep is what the home briefing and the weekly digest both read, so a regression
// here silently changes what the app tells people is wrong with them. Enum values in particular
// are essential: `parse_status` is "parsed" (not "done") and criticals are split
// critical_low/critical_high — both were wrong in the first draft and both are asserted below.

const NOW = "2026-03-15";
const DAY = 86_400_000;
const t = (daysAgo: number) => new Date(new Date(`${NOW}T12:00:00`).getTime() - daysAgo * DAY);
const iso = (daysAgo: number) => t(daysAgo).toISOString();
const day = (daysAgo: number) => iso(daysAgo).slice(0, 10);

const MEMBERS: Member[] = [
  { id: "p1", display_name: "Casey" } as Member,
  { id: "p2", display_name: "Leo" } as Member,
];

function base(over: Partial<SignalInput> = {}): SignalInput {
  return { members: MEMBERS, now: NOW, ...over };
}

/** One day's heart-rate bucket: drawing input. */
function bucket(mean: number, daysAgo: number): MeasurementDaily {
  return { member_id: "p1", metric_type: "heart_rate", custom_metric: null, unit: "bpm", day: day(daysAgo), grain: "day", hour: -1,
    count: 1, mean, min: mean, max: mean, total: mean } as MeasurementDaily;
}

// Measurement verdicts come ONLY from complete server summaries of the current (and, for
// "What changed", the preceding) fourteen account days. These are server-shaped responses; the
// server owns the reduction (tests/test_measurement_summary*.py), the sweep owns the wording.
type Shares = { within: number; above?: number; below?: number };
function summary(over: Partial<SeriesSummary> & { shares?: Shares; label?: "General reference" | "Personal target" | "Condition-based target" } = {}): SeriesSummary {
  const { shares, label = "General reference", ...rest } = over;
  const n = rest.n ?? 6;
  const metric = rest.metric_type ?? "heart_rate";
  const unit = rest.unit ?? "bpm";
  const below = shares?.below ?? 0;
  const above = shares?.above ?? (shares ? 100 - shares.within - below : 0);
  return {
    metric_type: metric, custom_metric: null, unit, member_id: "p1", n, analytics_count: n,
    analytics_tier: n >= 5 ? "full" : n >= 2 ? "sparse" : "hidden",
    complete: true, policy_version: 1, canonical_version: 1, tz: "UTC", assumed_utc: false,
    window_start: `${day(13)}T00:00:00Z`, window_end_exclusive: `${shiftDate(NOW, 1)}T00:00:00Z`,
    start: iso(n), end: iso(1), mixed_units: false, covered_seconds: 0, histogram_basis: "per_reading",
    patterns_basis: "per_reading", latest_observation_excluded: false, excluded_unconvertible: 0,
    range_method: shares ? "per_reading" : "unavailable",
    percentages: shares ? { below, within: shares.within, above, denominator: n, denominator_unit: "readings" } : null,
    resolved_range: resolvedBand(unit, { low: 60, high: 100 }, label),
    latest: { id: "latest", measured_at: iso(1), value: 126, value2: null },
    mean: 100, min: 60, max: 130, trend: null, verdicts: [], daily_totals: null, profile: [],
    ...rest,
  } as SeriesSummary;
}

function event(over: Partial<CalendarEvent>): CalendarEvent {
  return {
    id: "e1",
    member_id: "p1",
    record_id: null,
    event_type: "appointment",
    scheduled_for: day(10),
    scheduled_time: null,
    status: "scheduled",
    completed_on: null,
    recurrence_interval: null,
    recurrence_unit: null,
    recurrence_weekdays: null,
    recurrence_until: null,
    recurrence_count: null,
    reminder_days_before: 1,
    title: "Cardiology",
    notes: null,
    location: null,
    metric_type: null,
    custom_metric: null,
    questionnaire_key: null,
    created_at: iso(30),
    ...over,
  } as CalendarEvent;
}

describe("overdue events", () => {
  it("raises a past appointment and says how late it is", () => {
    const s = sweepSignals(base({ events: [event({ scheduled_for: day(3) })] }));
    expect(s).toHaveLength(1);
    expect(s[0].severity).toBe("attention");
    expect(s[0].headline).toBe("Cardiology was due 3 days ago");
    expect(s[0].action?.to).toBe("/calendar/e1");
  });

  it("escalates to urgent past a month", () => {
    const s = sweepSignals(base({ events: [event({ scheduled_for: day(40) })] }));
    expect(s[0].severity).toBe("urgent");
  });

  it("ignores self-log nudges, which roll themselves forward", () => {
    // A daily "log a reading" reminder is always in the past by design — treating those as
    // overdue would bury every real signal under recurring noise.
    const s = sweepSignals(
      base({ events: [event({ event_type: "measurement", scheduled_for: day(9) })] }),
    );
    expect(s).toHaveLength(0);
  });

  it("ignores events someone already resolved", () => {
    const s = sweepSignals(
      base({ events: [event({ scheduled_for: day(9), status: "completed" })] }),
    );
    expect(s).toHaveLength(0);
  });

  it("flags an appointment inside the next week as info, not a problem", () => {
    const s = sweepSignals(base({ events: [event({ scheduled_for: day(-2) })] }));
    expect(s[0].severity).toBe("info");
    expect(s[0].headline).toContain("in 2 days");
    expect(s[0].action?.to).toBe("/calendar/e1");
    expect(allClear(s)).toBe(true);
  });
});

describe("measurement signals", () => {
  it("escalates on HOW OFTEN a series is out of range, from the server's share", () => {
    const s = sweepSignals(base({ measurementSummaries: [summary({ shares: { within: 16.67 } })] }));
    const oor = s.find((x) => x.id.startsWith("oor:"));
    expect(oor?.severity).toBe("attention");
    expect(oor?.headline).toBe("Heart rate is out of range more often than not");
    expect(oor?.value).toBe("17% in range");
    expect(oor?.metric).toEqual({ value: 17, suffix: "% in range", goodDirection: "higher" });
  });

  it("does not raise an alarm when the series is mostly in range", () => {
    const s = sweepSignals(base({ measurementSummaries: [summary({ n: 10, shares: { within: 90 } })] }));
    expect(s.find((x) => x.id.startsWith("oor:"))).toBeUndefined();
  });

  it("mentions a moderately out-of-range series as a watch, not an alarm", () => {
    const s = sweepSignals(base({ measurementSummaries: [summary({ shares: { within: 66.67 } })] }));
    const oor = s.find((x) => x.id.startsWith("oor:"));
    expect(oor?.severity).toBe("watch");
    expect(oor?.headline).toBe("Heart rate is regularly above your range");
  });

  it("a dense series never inside the person's own range is still out of range, never a band blamed", () => {
    const s = sweepSignals(base({
      measurementSummaries: [summary({ n: 30, shares: { within: 0, below: 100 }, label: "Personal target" })],
    }));
    const oor = s.find((x) => x.id.startsWith("oor:"))!;
    expect(oor.severity).toBe("attention");
    expect(oor.headline).toBe("Heart rate is out of range more often than not");
  });

  it("stays quiet for a series sitting inside its target", () => {
    expect(sweepSignals(base({ measurementSummaries: [summary({ shares: { within: 100 } })] }))).toHaveLength(0);
  });

  it("says nothing outside the server's full analytics tier", () => {
    expect(sweepSignals(base({ measurementSummaries: [summary({ n: 4, shares: { within: 0 } })] }))).toHaveLength(0);
  });

  it("says nothing from readings alone — drawing points never supply a verdict", () => {
    const many = [118, 120, 122, 70, 124, 126].map((v, i) => bucket(v, 6 - i));
    expect(sweepSignals(base({ dailyReadings: many }))).toHaveLength(0);
  });

  it("ignores an incomplete or unsupported summary", () => {
    const oor = summary({ shares: { within: 0 } });
    expect(sweepSignals(base({ measurementSummaries: [{ ...oor, complete: false }] }))).toHaveLength(0);
    expect(sweepSignals(base({ measurementSummaries: [{ ...oor, policy_version: 2 }] }))).toHaveLength(0);
  });

  it("raises a watch when the server trend drifts the wrong way while still in range", () => {
    const s = sweepSignals(base({ measurementSummaries: [summary({
      shares: { within: 100 }, mean: 69.5,
      trend: { delta: 15, older_count: 3, newer_count: 3, basis: "per_reading" },
    })] }));
    const trend = s.find((x) => x.id.startsWith("trend:"));
    expect(trend?.severity).toBe("watch");
    expect(trend?.headline).toBe("Heart rate is trending up");
    expect(trend?.evidence).toContain("still in range");
  });

  it("does not claim 'still in range' for a trend on a series with no range of its own", () => {
    const s = sweepSignals(base({ measurementSummaries: [summary({
      resolved_range: null, mean: 69.5,
      trend: { delta: 15, older_count: 3, newer_count: 3, basis: "per_reading" },
    })] }));
    const trend = s.find((x) => x.id.startsWith("trend:"));
    expect(trend?.headline).toBe("Heart rate is trending up");
    expect(trend?.evidence).not.toContain("still in range");
  });

  it("agrees the verb with a plural metric name, and drops silly decimals on big counts", () => {
    const s = sweepSignals(base({ measurementSummaries: [summary({
      metric_type: "steps", unit: "steps", resolved_range: null,
      daily_totals: { basis: "daily_total", days_logged: 6, total: 39300, mean: 6550, min: 3900, max: 9200, first: 9000, last: 3900 },
      trend: { delta: -5100.4, older_count: 3, newer_count: 3, basis: "daily_total" },
    })] }));
    const trend = s.find((x) => x.id.startsWith("trend:"));
    expect(trend?.headline).toBe("Steps are trending down");
    expect(trend?.evidence).not.toMatch(/\d\.\d/);
  });

  it("credits a metric moving the right way", () => {
    const s = sweepSignals(base({ measurementSummaries: [summary({
      metric_type: "steps", unit: "steps", resolved_range: null,
      daily_totals: { basis: "daily_total", days_logged: 6, total: 37000, mean: 6166, min: 3000, max: 9500, first: 3000, last: 9200 },
      trend: { delta: 6000, older_count: 3, newer_count: 3, basis: "daily_total" },
    })] }));
    expect(s.find((x) => x.id.startsWith("trend-good:"))?.severity).toBe("good");
  });

  const PAIRED = resolvedBand("mmHg", { low: 90, high: 120, value2_low: 60, value2_high: 80 }, "Personal target");
  const bp = (sys: number, dia: number, withMeanVerdict = true, over: Partial<SeriesSummary> = {}) => summary({
    metric_type: "blood_pressure", unit: "mmHg", n: 6, mean: sys,
    value2: { n: 6, mean: dia, min: dia, max: dia, first: dia, last: dia } as SeriesSummary["value2"],
    latest: { id: "l", measured_at: iso(1), value: 150, value2: 98 },
    verdicts: withMeanVerdict ? [{ code: "normal_range", severity: "info", basis: "window_mean", method: "per_reading",
      window_start: null, window_end_exclusive: null }] : [],
    resolved_range: PAIRED,
    ...over,
  });

  it("words the blood-pressure signal in range terms against the person's own paired range", () => {
    const s = sweepSignals(base({ measurementSummaries: [bp(147.6, 96.4)] }));
    expect(s[0].headline).toBe("Blood pressure has been above your range");
    expect(s[0].severity).toBe("attention");
    expect(s[0].value).toBe("148/96");
    expect(s[0].evidence).toBe("6 readings · 14-day average 148/96 · latest 150/98");
    expect(JSON.stringify(s)).not.toMatch(/normal|stage|hypertension/i);
  });

  it("reports blood pressure within the person's range as reassurance, not silence", () => {
    const s = sweepSignals(base({ measurementSummaries: [bp(112, 70)] }));
    expect(s[0].headline).toBe("Blood pressure has been within your range");
    expect(s[0].severity).toBe("good");
    expect(allClear(s)).toBe(true);
  });

  it.each([
    ["no range of their own", null],
    ["a systolic-only range", resolvedBand("mmHg", { low: 90, high: 120 }, "Personal target")],
    ["a one-sided pair", resolvedBand("mmHg", { low: 90, high: 120, value2_high: 80 }, "Personal target")],
  ] as const)("says nothing about blood pressure with %s", (_n, range) => {
    expect(sweepSignals(base({ measurementSummaries: [bp(150, 98, true, { resolved_range: range })] }))).toHaveLength(0);
  });

  it("withholds the blood-pressure verdict without a server window-mean verdict", () => {
    expect(sweepSignals(base({ measurementSummaries: [bp(150, 98, false)] }))).toHaveLength(0);
  });

  it("keeps the very-high urgency with fixed, non-diagnostic wording even without a range", () => {
    const urgency = { basis: "latest_reading", guidance_key: "urgent_result", guidance_version: 1, observation_id: "o1",
      observed_at: iso(1), trigger: "bp_very_high", value: 184, value2: 122 } as SeriesSummary["urgency"];
    const s = sweepSignals(base({ measurementSummaries: [bp(150, 98, true, { resolved_range: null, urgency })] }));
    expect(s).toHaveLength(1);
    expect(s[0].severity).toBe("urgent");
    expect(s[0].headline).toBe("Very high reading (180/120 or above). If you feel unwell, get medical help.");
  });

  it("puts the urgent reading's date in the evidence", () => {
    const urgency = { basis: "latest_reading", guidance_key: "urgent_result", guidance_version: 1, observation_id: "o1",
      observed_at: iso(1), trigger: "bp_very_high", value: 184, value2: 122 } as SeriesSummary["urgency"];
    const s = sweepSignals(base({ measurementSummaries: [bp(150, 98, true, { resolved_range: null, urgency })] }));
    expect(s[0].evidence).toBe(`latest 184/122 mmHg · ${formatDateTime(iso(1))}`);
  });

  it("shows no urgent prompt once the latest reading is older than 48 hours", () => {
    const at = (daysAgo: number) => ({ basis: "latest_reading", guidance_key: "urgent_result", guidance_version: 1,
      observation_id: "o1", observed_at: iso(daysAgo), trigger: "bp_very_high", value: 184, value2: 122 } as SeriesSummary["urgency"]);
    const run = (daysAgo: number) => sweepSignals(base({ measurementSummaries: [bp(150, 98, true,
      { resolved_range: null, urgency: at(daysAgo) })] })).filter((x) => x.severity === "urgent");
    expect(run(1)).toHaveLength(1);
    expect(run(3)).toHaveLength(0);
    expect(run(12)).toHaveLength(0);
  });

  it("shows no urgent prompt for someone who has died", () => {
    const urgency = { basis: "latest_reading", guidance_key: "urgent_result", guidance_version: 1, observation_id: "o1",
      observed_at: iso(1), trigger: "bp_very_high", value: 184, value2: 122 } as SeriesSummary["urgency"];
    const s = sweepSignals(base({
      members: [{ ...MEMBERS[0], is_deceased: true } as Member, MEMBERS[1]],
      measurementSummaries: [bp(150, 98, true, { resolved_range: null, urgency })],
    }));
    expect(s.filter((x) => x.severity === "urgent")).toEqual([]);
  });

  it("words the very-low glucose prompt in the account's glucose unit", () => {
    setUserMeasurementPrefs(null, "US");
    const urgency = { basis: "latest_reading", guidance_key: "urgent_result", guidance_version: 1, observation_id: "o2",
      observed_at: iso(1), trigger: "glucose_very_low", value: 2.6, value2: null } as SeriesSummary["urgency"];
    const [s] = sweepSignals(base({ measurementSummaries: [summary({ metric_type: "blood_glucose", unit: "mmol/L",
      resolved_range: null, urgency })] }));
    setUserMeasurementPrefs(null, null);
    expect(s.headline).toBe("Very low reading (54 mg/dL or below). If you feel unwell, get medical help.");
    expect(s.evidence).toBe(`latest 47 mg/dL · ${formatDateTime(iso(1))}`);
  });

  it("keeps the very-low glucose urgency with fixed wording", () => {
    const urgency = { basis: "latest_reading", guidance_key: "urgent_result", guidance_version: 1, observation_id: "o2",
      observed_at: iso(1), trigger: "glucose_very_low", value: 2.6, value2: null } as SeriesSummary["urgency"];
    const s = sweepSignals(base({ measurementSummaries: [summary({ metric_type: "blood_glucose", unit: "mmol/L",
      resolved_range: null, urgency })] }));
    expect(s.find((x) => x.severity === "urgent")?.headline)
      .toBe("Very low reading (below 3.0 mmol/L). If you feel unwell, get medical help.");
  });

  it("reports excluded readings from the summary", () => {
    const s = sweepSignals(base({ measurementSummaries: [summary({ shares: { within: 100 }, excluded_unconvertible: 2 })] }));
    expect(s.find((x) => x.id.startsWith("excluded:"))?.headline).toBe("2 readings excluded from calculations");
  });
});

describe("regimen signals", () => {
  const supp = (over: Partial<Supplement>): Supplement =>
    ({
      id: "s1",
      member_id: "p1",
      active: true,
      course_complete: false,
      is_course: false,
      days_remaining: null,
      ended_on: null,
      name: "Metformin",
      kind: "medication",
      adherence_30d: null,
      ...over,
    }) as Supplement;

  it("flags poor adherence with the percentage behind it", () => {
    const s = sweepSignals(base({ supplements: [supp({ adherence_30d: 0.42 })] }));
    expect(s[0].severity).toBe("attention");
    expect(s[0].evidence).toBe("42% of expected doses logged in the last 30 days");
  });

  it("opens the medication page for the person named by the signal", () => {
    const s = sweepSignals(
      base({ supplements: [supp({ member_id: "p2", adherence_30d: 0.42 })] }),
    );
    expect(s[0].action?.to).toBe("/medications/p2?item=s1");
  });

  it("opens the supplement page for the person named by the signal", () => {
    const s = sweepSignals(
      base({
        supplements: [supp({ member_id: "p2", kind: "supplement", adherence_30d: 0.42 })],
      }),
    );
    expect(s[0].action?.to).toBe("/supplements/p2?item=s1");
  });

  it("treats a mild dip as a watch", () => {
    expect(sweepSignals(base({ supplements: [supp({ adherence_30d: 0.62 })] }))[0].severity).toBe(
      "watch",
    );
  });

  it("says nothing when adherence is fine or unmeasurable", () => {
    expect(sweepSignals(base({ supplements: [supp({ adherence_30d: 0.95 })] }))).toHaveLength(0);
    // as-needed items have no expectation to fall short of
    expect(sweepSignals(base({ supplements: [supp({ adherence_30d: null })] }))).toHaveLength(0);
  });

  it("ignores inactive and completed courses", () => {
    expect(sweepSignals(base({ supplements: [supp({ active: false, adherence_30d: 0.1 })] }))).toHaveLength(0);
    expect(
      sweepSignals(base({ supplements: [supp({ course_complete: true, adherence_30d: 0.1 })] })),
    ).toHaveLength(0);
  });

  it("gives a heads-up as a course runs out", () => {
    const s = sweepSignals(
      base({ supplements: [supp({ is_course: true, days_remaining: 1, name: "Amoxicillin" })] }),
    );
    expect(s[0].headline).toBe("Amoxicillin finishes in 1 day");
  });
});

describe("lab signals", () => {
  const panel = (over: Partial<LabPanel>): LabPanel =>
    ({
      id: "l1",
      member_id: "p1",
      document_id: null,
      panel_type: "lipid",
      panel_name: "Lipid panel",
      collected_on: day(5),
      fasting: true,
      source: "lab_import",
      lab_name: null,
      notes: null,
      results: [],
      created_at: iso(5),
      ...over,
    }) as LabPanel;

  it("formats lab values and references without changing source precision or flags", () => {
    const results: LabPanel["results"] = [
      { id: "a", analyte: "hba1c", flag: "critical_high", value: 6.24, unit: "%", ref_low: 4.05, ref_high: 6.15,
        value_text: null, ref_text: null, notes: null },
      { id: "b", analyte: "psa", flag: "high", value: 0.004, unit: "ng/mL", ref_high: 0.003,
        ref_low: null, value_text: null, ref_text: null, notes: null },
      { id: "c", analyte: "custom", flag: "abnormal", value_text: "Reactive", ref_text: "Negative",
        value: null, unit: null, ref_low: null, ref_high: null, notes: null },
    ];
    const original = structuredClone(results);
    const s = sweepSignals(base({ labPanels: [panel({ results })] }));
    expect(s[0].details).toEqual([
      { label: "hba1c", value: "6.2 %", note: "ref 4.1–6.2" },
      { label: "psa", value: "0.004 ng/mL", note: "ref ≤ 0.003" },
      { label: "custom", value: "Reactive", note: "Negative" },
    ]);
    expect(s[0].severity).toBe("urgent");
    expect(results).toEqual(original);
  });

  it("labels a suggested reference range on Home, and only a suggested one", () => {
    const results: LabPanel["results"] = [
      { id: "a", analyte: "potassium", flag: "high", value: 6.9, unit: "mmol/L", ref_low: 3.5, ref_high: 5.1,
        ref_source: "suggested", value_text: null, ref_text: null, notes: null },
      { id: "b", analyte: "sodium", flag: "high", value: 150, unit: "mmol/L", ref_low: 135, ref_high: 145,
        ref_source: "report", value_text: null, ref_text: null, notes: null },
      { id: "c", analyte: "chloride", flag: "high", value: 110, unit: "mmol/L", ref_low: 98, ref_high: 107,
        value_text: null, ref_text: null, notes: null },
    ];
    const s = sweepSignals(base({ labPanels: [panel({ results })] }));
    expect(s[0].details?.map((d) => d.note)).toEqual(["ref 3.5–5.1 (suggested)", "ref 135–145", "ref 98–107"]);
  });

  it("summarises abnormal analytes as one signal per panel", () => {
    const s = sweepSignals(
      base({
        labPanels: [
          panel({
            results: [
              { id: "a", analyte: "LDL", flag: "high" },
              { id: "b", analyte: "HDL", flag: "low" },
              { id: "c", analyte: "Total cholesterol", flag: "normal" },
            ] as never,
          }),
        ],
      }),
    );
    expect(s).toHaveLength(1);
    expect(s[0].headline).toBe("2 results outside the reference range on Lipid panel");
    // The analytes are structured `details` (so a hero can lay them out), not prose.
    expect(s[0].details?.map((d) => d.label)).toEqual(["LDL", "HDL"]);
  });

  it("carries each flagged analyte's value and reference range as detail rows", () => {
    const s = sweepSignals(
      base({
        labPanels: [
          panel({
            results: [
              { id: "a", analyte: "LDL", flag: "high", value: 4.9, unit: "mmol/L", ref_low: 0, ref_high: 3 },
            ] as never,
          }),
        ],
      }),
    );
    expect(s[0].details).toEqual([{ label: "LDL", value: "4.9 mmol/L", note: "ref 0–3" }]);
  });

  it("escalates a critical result — and matches the SPLIT critical_low/critical_high flags", () => {
    const s = sweepSignals(
      base({ labPanels: [panel({ results: [{ id: "a", analyte: "Potassium", flag: "critical_high" }] as never })] }),
    );
    expect(s[0].severity).toBe("urgent");
  });

  it("reports a repeated panel once, using the most recent — not once per draw", () => {
    // A quarterly blood count with a persistent flag would otherwise repeat the identical
    // headline for every panel and bury every other signal.
    const s = sweepSignals(
      base({
        labPanels: [
          panel({ id: "old", collected_on: day(90), results: [{ id: "a", analyte: "Hct", flag: "low" }] as never }),
          panel({ id: "new", collected_on: day(5), results: [{ id: "b", analyte: "Hct", flag: "low" }] as never }),
        ],
      }),
    );
    expect(s).toHaveLength(1);
    expect(s[0].id).toBe("lab:new");
  });

  it("keeps different panel types for the same person separate", () => {
    const s = sweepSignals(
      base({
        labPanels: [
          panel({ id: "l1", panel_type: "lipid", results: [{ id: "a", analyte: "LDL", flag: "high" }] as never }),
          panel({ id: "l2", panel_type: "cbc", panel_name: "Full blood count", results: [{ id: "b", analyte: "Hct", flag: "low" }] as never }),
        ],
      }),
    );
    expect(s).toHaveLength(2);
  });

  it("ignores normal panels and stale ones", () => {
    expect(
      sweepSignals(base({ labPanels: [panel({ results: [{ id: "a", analyte: "LDL", flag: "normal" }] as never })] })),
    ).toHaveLength(0);
    expect(
      sweepSignals(
        base({
          labPanels: [
            panel({ collected_on: day(200), results: [{ id: "a", analyte: "LDL", flag: "high" }] as never }),
          ],
        }),
      ),
    ).toHaveLength(0);
  });
});

describe("document signals", () => {
  const doc = (over: Partial<DocumentMeta>): DocumentMeta =>
    ({
      id: "d1",
      member_id: "p1",
      collection_id: null,
      filename: "labs.pdf",
      content_type: "application/pdf",
      size_bytes: 1000,
      document_type: "lab_report",
      document_date: day(2),
      exclude_from_processing: false,
      parse_status: "parsed",
      extracted_count: 3,
      created_at: iso(2),
      linked_record_ids: [],
      tags: [],
      ...over,
    }) as DocumentMeta;

  it("surfaces readings waiting to be confirmed (parse_status is 'parsed')", () => {
    const s = sweepSignals(base({ documents: [doc({})] }));
    expect(s[0].headline).toBe("3 readings found in a document are waiting for you to confirm");
    expect(s[0].action?.to).toBe("/documents/extract?doc=d1&member=p1");
  });

  it("names the document waiting for review by its custom label", () => {
    const input = base({ documents: [doc({ display_name: "Sleep test results" })] });
    expect(sweepSignals(input)[0].evidence).toBe("Sleep test results");
    expect(diffSignals(input, 7).current[0].evidence).toBe("Sleep test results");
  });

  it("offers manual entry when extraction is unavailable, including in the historical sweep", () => {
    const input = base({ documents: [doc({})], extractionAvailable: false });
    expect(sweepSignals(input)[0].action).toEqual({ label: "Add lab results", to: "/documents/d1" });
    expect(diffSignals(input, 7).current[0].action?.to).toBe("/documents/d1");
  });

  // Regression: a reviewed document used to stay waiting forever.
  it("stops waiting once the document's readings have been reviewed", () => {
    expect(
      sweepSignals(base({ documents: [doc({ extraction_reviewed_at: iso(1) })] })),
    ).toHaveLength(0);
  });

  it("does not fire for documents with nothing extracted or still processing", () => {
    expect(sweepSignals(base({ documents: [doc({ extracted_count: 0 })] }))).toHaveLength(0);
    expect(sweepSignals(base({ documents: [doc({ parse_status: "pending" })] }))).toHaveLength(0);
  });

  // Regression: several pending documents for one person used to collapse into one row whose
  // "Review" opened the whole Documents list. Each document is its own row and opens its review.
  it("gives each pending document its own row that opens that document's review", () => {
    const s = sweepSignals(
      base({ documents: [doc({}), doc({ id: "d2", extracted_count: 1, filename: "b.pdf" })] }),
    );
    expect(s.map((signal) => [signal.headline, signal.evidence, signal.action?.to])).toEqual([
      ["3 readings found in a document are waiting for you to confirm", "labs.pdf", "/documents/extract?doc=d1&member=p1"],
      ["1 reading found in a document is waiting for you to confirm", "b.pdf", "/documents/extract?doc=d2&member=p1"],
    ]);
  });

  it("keeps pending documents for different people in separate, correctly scoped signals", () => {
    const s = sweepSignals(
      base({
        documents: [
          doc({ id: "d1", member_id: "p1" }),
          doc({ id: "d2", member_id: "p2", filename: "leo.pdf" }),
        ],
      }),
    ).filter((signal) => signal.domain === "documents");

    expect(s).toHaveLength(2);
    expect(s.map((signal) => [signal.memberId, signal.action?.to])).toEqual([
      ["p1", "/documents/extract?doc=d1&member=p1"],
      ["p2", "/documents/extract?doc=d2&member=p2"],
    ]);
  });
});

describe("diffSignals — what actually makes it a digest", () => {
  // The two windows are disjoint fourteen-account-day summaries.
  const diff = (current: SeriesSummary[], previous: SeriesSummary[], days = 14) =>
    diffSignals(base({ measurementSummaries: current, previousMeasurementSummaries: previous }), days);
  const within = (w: number) => summary({ shares: { within: w } });

  it("marks a finding that didn't exist a window ago as new", () => {
    expect(diff([within(17)], []).current.find((x) => x.id.startsWith("oor:"))?.change).toBe("new");
  });

  it("marks a long-standing finding as ongoing", () => {
    expect(diff([within(17)], [within(10)]).current.find((x) => x.id.startsWith("oor:"))?.change).toBe("ongoing");
  });

  it("surfaces a finding that has RESOLVED — true a window ago, not now", () => {
    const s = diff([within(95)], [within(20)]);
    expect(s.current.some((x) => x.id.startsWith("oor:"))).toBe(false);
    expect(s.resolved.some((x) => x.id.startsWith("oor:"))).toBe(true);
  });

  it("reports the MOVEMENT in a finding's headline number, toned by meaning", () => {
    const oor = diff([within(50)], [within(0)]).current.find((x) => x.id.startsWith("oor:"));
    expect(oor?.delta?.tone).toBe("good");
    expect(oor?.delta?.label).toBe("up 50 points on last window");
  });

  it("tones a worsening figure as bad even though the number went down", () => {
    const oor = diff([within(0)], [within(60)]).current.find((x) => x.id.startsWith("oor:"));
    expect(oor?.delta?.tone).toBe("bad");
    expect(oor?.delta?.label).toBe("down 60 points on last window");
  });

  it("says 'point' not 'points' for a move of one", () => {
    const oor = diff([within(41)], [within(40)]).current.find((x) => x.id.startsWith("oor:"));
    // Whatever the magnitude, it must never read "1 points".
    expect(oor?.delta?.label).not.toContain("1 points");
  });

  it("gives a brand-new finding no delta — there is nothing to compare it to", () => {
    const oor = diff([within(0)], []).current.find((x) => x.id.startsWith("oor:"));
    expect(oor?.change).toBe("new");
    expect(oor?.delta).toBeUndefined();
  });

  it("calls a sub-point move unchanged rather than manufacturing news", () => {
    const oor = diff([within(40.2)], [within(40.4)]).current.find((x) => x.id.startsWith("oor:"));
    expect(oor?.delta?.label).toBe("unchanged on last window");
    expect(oor?.delta?.tone).toBe("neutral");
  });

  it("never replays a current summary as a historical verdict", () => {
    // No previous-window summary: the earlier sweep has no measurement finding to compare.
    const s = diffSignals(base({ measurementSummaries: [within(17)] }), 7);
    expect(s.current.find((x) => x.id.startsWith("oor:"))?.change).toBe("new");
  });

  it("does not call a merely-expired upcoming appointment 'resolved'", () => {
    // An appointment ageing out of the "next 7 days" window isn't good news.
    const s = diffSignals(base({ events: [event({ scheduled_for: day(-2) })] }), 7);
    expect(s.resolved).toHaveLength(0);
  });

  it("counts an overdue appointment as resolved once it's marked done in-window", () => {
    // A row only carries its CURRENT status, so this relies on completed_on to reconstruct
    // "it was still open a week ago" — otherwise clearing something would never be celebrated.
    const past = diffSignals(base({ events: [event({ scheduled_for: day(20) })] }), 7);
    expect(past.current.some((x) => x.id === "event:e1")).toBe(true);

    const done = diffSignals(
      base({
        events: [
          event({ scheduled_for: day(20), status: "completed", completed_on: day(2) }),
        ],
      }),
      7,
    );
    expect(done.current).toHaveLength(0);
    expect(done.resolved.some((x) => x.id === "event:e1")).toBe(true);
  });

  it("does not celebrate something that was already done before the window opened", () => {
    const done = diffSignals(
      base({
        events: [
          event({ scheduled_for: day(40), status: "completed", completed_on: day(30) }),
        ],
      }),
      7,
    );
    expect(done.resolved).toHaveLength(0);
  });
});

describe("signal presentation data", () => {
  it("carries the series shape and the delivered band so the claim can be DRAWN, not just stated", () => {
    const many = [118, 120, 122, 70, 124, 126].map((v, i) => bucket(v, 6 - i)).reverse();
    const s = sweepSignals(base({ dailyReadings: many, measurementSummaries: [summary({ shares: { within: 16.67 } })] }));
    const oor = s.find((x) => x.id.startsWith("oor:"))!;
    expect(oor.spark).toEqual([118, 120, 122, 70, 124, 126]);
    expect(oor.band).toEqual({ low: 60, high: 100 });
    expect(oor.value).toBe("17% in range");
  });

  it("keeps the reading count, policy label and band in the evidence, the headline figure as the value", () => {
    const s = sweepSignals(base({ measurementSummaries: [summary({ shares: { within: 16.67 } })] }));
    const oor = s.find((x) => x.id.startsWith("oor:"))!;
    expect(oor.evidence).toBe("6 readings · general reference 60–100 bpm · latest 126 bpm");
  });
});

describe("ranking and helpers", () => {
  it("puts what needs you above what's merely interesting", () => {
    const s = sweepSignals(
      base({
        events: [event({ scheduled_for: day(40) }), event({ id: "e2", scheduled_for: day(-3) })],
        documents: [
          {
            id: "d1",
            member_id: "p1",
            parse_status: "parsed",
            extracted_count: 1,
            filename: "x.pdf",
            created_at: iso(1),
          } as DocumentMeta,
        ],
        supplements: [
          { id: "s1", member_id: "p1", active: true, course_complete: false, is_course: false, adherence_30d: 0.3, name: "Med", kind: "medication" } as Supplement,
        ],
      }),
    );
    expect(s.map((x) => x.severity)).toEqual(["urgent", "attention", "info", "info"]);
  });

  it("allClear is false only when something urgent or attention-level exists", () => {
    expect(allClear([])).toBe(true);
    expect(allClear(sweepSignals(base({ events: [event({ scheduled_for: day(3) })] })))).toBe(false);
  });

  it("attributes each signal to its person", () => {
    const s = sweepSignals(
      base({ events: [event({ member_id: "p2", scheduled_for: day(3), title: "Booster" })] }),
    );
    expect(s[0].memberName).toBe("Leo");
  });

  it("signalsSince keeps dateless state signals and drops older dated ones", () => {
    const s = sweepSignals(
      base({
        events: [event({ scheduled_for: day(3) }), event({ id: "e2", scheduled_for: day(60) })],
        supplements: [
          { id: "s1", member_id: "p1", active: true, course_complete: false, is_course: false, adherence_30d: 0.3, name: "Med", kind: "medication" } as Supplement,
        ],
      }),
    );
    const week = signalsSince(s, 7, NOW);
    // The 3-day-old event and the (dateless) adherence signal survive; the 60-day one doesn't.
    expect(week.some((x) => x.id === "event:e2")).toBe(false);
    expect(week.some((x) => x.id === "event:e1")).toBe(true);
    expect(week.some((x) => x.id === "adherence:s1")).toBe(true);
  });

  it("groups by member while preserving rank order", () => {
    const s = sweepSignals(
      base({
        events: [
          event({ id: "e1", member_id: "p2", scheduled_for: day(40) }),
          event({ id: "e2", member_id: "p1", scheduled_for: day(3) }),
        ],
      }),
    );
    const groups = groupByMember(s);
    expect(groups.map((g) => g.memberName)).toEqual(["Leo", "Casey"]);
  });
});

// A CGM trace judged against a fasting band read "out of range
// more often than not". The target is now the SERVER's policy (personal → eligible condition →
// general, the CGM target for a person with diabetes); the sweep reads the delivered share.
describe("glucose insights read the delivered target", () => {
  const glucose = (within: number, label: "Condition-based target" | "General reference") => summary({
    metric_type: "blood_glucose", unit: "mmol/L", n: 12, shares: { within },
    resolved_range: resolvedBand("mmol/L", label === "General reference" ? { low: 3.9, high: 7.8 } : { low: 3.9, high: 10 }, label),
  });

  it("does not flag a trace the server found in its condition target", () => {
    const s = sweepSignals(base({ measurementSummaries: [glucose(100, "Condition-based target")] }));
    expect(s.find((x) => x.id.startsWith("oor:p1:blood_glucose"))).toBeUndefined();
  });

  it("still flags genuinely high glucose, naming the target it was judged against", () => {
    const s = sweepSignals(base({ measurementSummaries: [glucose(10, "Condition-based target")] }));
    const oor = s.find((x) => x.id.startsWith("oor:p1:blood_glucose"));
    expect(oor?.evidence).toContain("condition-based target 3.9–10 mmol/L");
  });
});

// "Nothing needs you" used to be said whenever the sweep came back empty — including
// on an account with nothing logged at all, and for series too thin for any detector to judge.
// Coverage names what the sweep could ACTUALLY check, using the detectors' own thresholds, so
// the reassurance can say "nothing flagged in X" — or admit there was nothing to check.
describe("signalCoverage — what the sweep could actually check", () => {
  const panel = (over: Partial<LabPanel>): LabPanel =>
    ({
      id: "l1",
      member_id: "p1",
      panel_type: "lipid",
      panel_name: "Lipid panel",
      collected_on: day(10),
      results: [{ id: "a", analyte: "LDL", flag: "normal" }],
      ...over,
    }) as LabPanel;
  const supp = (over: Partial<Supplement>): Supplement =>
    ({
      id: "s1",
      member_id: "p1",
      active: true,
      course_complete: false,
      is_course: false,
      name: "Metformin",
      kind: "medication",
      adherence_30d: 0.95,
      ...over,
    }) as Supplement;
  it("hoists the detectors' thresholds unchanged", () => {
    expect(MIN_SERIES_READINGS).toBe(3);
    expect(LAB_WINDOW_DAYS).toBe(120);
    expect(MEASUREMENT_WINDOW_DAYS).toBe(14);
  });

  // The server half is tests/test_caregiver_coverage.py `test_only_appointments_are_overdue`.
  it("calls the same events overdue as the caregiver overview", () => {
    const overdue = (event_type: string, is_reminder = false) =>
      overdueEvents(base({ events: [event({ event_type, is_reminder, scheduled_for: day(3) } as never)] }), () => "Robin").length;
    for (const type of ["appointment", "test", "screening", "vaccination", "treatment", "review", "other"]) {
      expect(overdue(type), type).toBe(1);
    }
    for (const type of ["class", "medication", "measurement"]) expect(overdue(type), type).toBe(0);
    expect(overdue("other", true), "a custom reminder").toBe(0);
  });

  it("has no sources on an empty account", () => {
    expect(signalCoverage(base(), NOW).sources).toEqual([]);
  });

  it("counts a series only once the detector can judge it", () => {
    expect(signalCoverage(base({ measurementSummaries: [summary({ n: 4 })] }), NOW).sources).toEqual([]);
    expect(signalCoverage(base({ measurementSummaries: [summary({ n: 5 })] }), NOW).sources).toEqual(["readings"]);
    // Readings without a summary were not checked.
    expect(signalCoverage(base({ dailyReadings: [bucket(70, 1)] }), NOW).sources).toEqual([]);
  });

  it("does not add up thin series across metrics or people", () => {
    const thin = [summary({ n: 2 }), summary({ n: 2, metric_type: "weight", unit: "kg" }), summary({ n: 2, member_id: "p2" })];
    expect(signalCoverage(base({ measurementSummaries: thin }), NOW).sources).toEqual([]);
  });

  it("counts lab panels only inside the lab window", () => {
    expect(
      signalCoverage(base({ labPanels: [panel({ collected_on: day(200) })] }), NOW).sources,
    ).toEqual([]);
    expect(signalCoverage(base({ labPanels: [panel({})] }), NOW).sources).toEqual(["labs"]);
  });

  it("counts a regimen only when adherence can be measured", () => {
    expect(
      signalCoverage(base({ supplements: [supp({ adherence_30d: null })] }), NOW).sources,
    ).toEqual([]);
    expect(signalCoverage(base({ supplements: [supp({})] }), NOW).sources).toEqual(["regimen"]);
    // Inactive and finished courses are skipped by the detector, so they cover nothing.
    expect(
      signalCoverage(
        base({ supplements: [supp({ active: false }), supp({ id: "s2", course_complete: true })] }),
        NOW,
      ).sources,
    ).toEqual([]);
  });

  it("counts scheduled appointments, not completed ones or self-log reminders", () => {
    expect(
      signalCoverage(base({ events: [event({ scheduled_for: day(-20) })] }), NOW).sources,
    ).toEqual(["appointments"]);
    expect(
      signalCoverage(
        base({ events: [event({ status: "completed", completed_on: day(9) })] }),
        NOW,
      ).sources,
    ).toEqual([]);
    expect(
      signalCoverage(
        base({ events: [event({ event_type: "measurement", scheduled_for: day(-1) })] }),
        NOW,
      ).sources,
    ).toEqual([]);
  });

  it("keys coverage per person, in a fixed source order", () => {
    const cov = signalCoverage(
      base({
        labPanels: [panel({ member_id: "p2" })],
        measurementSummaries: [summary({ n: 5 })],
        events: [event({ member_id: "p2", scheduled_for: day(-5) })],
      }),
      NOW,
    );
    expect(cov.sources).toEqual(["readings", "labs", "appointments"]);
    expect(cov.byMember.p1).toEqual(["readings"]);
    expect(cov.byMember.p2).toEqual(["labs", "appointments"]);
  });
});

describe("coverageSummary", () => {
  it("joins the source labels as plain English", () => {
    expect(coverageSummary(["labs"])).toBe("lab results from the last 120 days");
    expect(coverageSummary(["readings", "labs"])).toBe(
      "readings from the last 14 days and lab results from the last 120 days",
    );
    expect(coverageSummary(["readings", "labs", "regimen", "appointments"])).toBe(
      "readings from the last 14 days, lab results from the last 120 days, medication and supplement adherence and scheduled appointments",
    );
  });

  it("names sources, never a count of readings", () => {
    // The measurement payload is max_points-decimated, so any count would be a payload size.
    const cov = signalCoverage(base({ measurementSummaries: [summary({ n: 57 })] }), NOW);
    expect(coverageSummary(cov.sources)).toBe("readings from the last 14 days");
  });
});

describe("shiftDate", () => {
  // It used to parse local midnight and format with toISOString (UTC), so under any positive
  // offset — every UK summer — it landed a day early: "7 days ago" was 8, and the digest and the
  // home timeline replayed the wrong day. Pin a UTC+ zone so this holds on any machine.
  it("counts calendar days under a positive-offset timezone", () => {
    const saved = process.env.TZ;
    process.env.TZ = "Europe/Berlin";
    try {
      expect(shiftDate("2026-06-10", -7)).toBe("2026-06-03");
      expect(shiftDate("2026-03-15", 21)).toBe("2026-04-05");
    } finally {
      if (saved === undefined) delete process.env.TZ;
      else process.env.TZ = saved;
    }
  });
});
