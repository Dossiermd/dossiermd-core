import "@testing-library/jest-dom/vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { Report, ReportProfile } from "@/lib/types";
import { BMI_CHILD_NOTE } from "@/lib/analytics";
import { convertLabValue } from "@/lib/labs";
import { NUTRIENT_COPY, NUTRIENT_UPPER_LIMITS, UPPER_LIMIT_VERSION } from "@/lib/nutrition";
import { formatDate, today } from "@/lib/utils";
import { demographicLine, ReportView, reportFoodInterpretation } from "./ReportView";
import { clinicalRows, summaryCase } from "@/test/measurementSummaryFixtures";

// The report header is the ONE renderer behind the physician report, share links and the
// offline viewer's Report section, so a present-day age for a deceased person shows up on
// every one of them.
function profile(over: Partial<ReportProfile> = {}): ReportProfile {
  return {
    name: "Iris Vale",
    sex: "female",
    birth_year: null,
    is_deceased: false,
    deceased_on: null,
    deceased_on_approximate: false,
    blood_type: null,
    ...over,
  };
}

describe("demographicLine", () => {
  it("gives a deceased person their age at death, never a present-day age", () => {
    const line = demographicLine(
      profile({ birth_year: 1938, is_deceased: true, deceased_on: "2020-05-01" }),
    );
    expect(line).toContain("Died aged about 82 (b. 1938)");
    expect(line).not.toMatch(/Age \d/);
  });

  it("gives a deceased person with no date of death only their birth year", () => {
    const line = demographicLine(profile({ birth_year: 1938, is_deceased: true }));
    expect(line).toContain("b. 1938");
    expect(line).not.toMatch(/Age|aged/);
  });

  it("marks a living person's year-only age as approximate", () => {
    const years = Number(today().slice(0, 4)) - 1949;
    expect(demographicLine(profile({ birth_year: 1949 }))).toContain(`Age about ${years} (b. 1949)`);
  });

  it("has no age part without a birth year", () => {
    const line = demographicLine(profile({ birth_year: null }));
    expect(line).toBe("Female");
  });
});

function report(over: Partial<Report> = {}): Report {
  return {
    member_name: "Jamie Rivera",
    generated_at: "2026-09-25T10:00:00Z",
    expires_at: "2026-10-25T10:00:00Z",
    sections: [],
    window_days: null,
    profile: null,
    records: [],
    measurements: [],
    // The server always sends this count (0 by default).
    measurement_excluded_unconvertible: 0,
    labs: [],
    immunizations: [],
    hereditary: [],
    supplements: [],
    treatments: [],
    lifestyle: null,
    nutrition: [],
    exercise: [],
    sleep: null,
    assessments: [],
    documents: [],
    cycle: null,
    triggers: [],
    nutrition_note: "",
    ...over,
  };
}

describe("ReportView exact workout seconds", () => {
  it("prefers exact report seconds over legacy rounded minutes", () => {
    render(<ReportView showPrint={false} metaLine="" report={report({ sections: ["exercise"], exercise: [{
      performed_on: "2026-10-16", activity_type: "running", title: "Seconds run",
      duration_seconds: 1950, duration_minutes: 33, distance_km: 5.2, exercises: [],
    }] })} />);
    expect(screen.getByText(/32m 30s/)).toBeTruthy();
    expect(screen.getByText(/6:15 \/km/)).toBeTruthy();
  });

  it.each([undefined, null])("renders old minutes as duration without pace when seconds are %s", (duration_seconds) => {
    render(<ReportView showPrint={false} metaLine="" report={report({ sections: ["exercise"], exercise: [{
      performed_on: "2026-10-16", activity_type: "running", title: "Old run",
      duration_seconds, duration_minutes: 33, distance_km: 5.2, exercises: [],
    }] })} />);
    expect(screen.getByText(/33m/)).toBeTruthy();
    expect(screen.queryByText(/\/km/)).toBeNull();
  });

  it("keeps supplied seconds zero rather than falling back to legacy minutes", () => {
    render(<ReportView showPrint={false} metaLine="" report={report({ sections: ["exercise"], exercise: [{
      performed_on: "2026-10-16", activity_type: "running", title: "Stationary run",
      duration_seconds: 0, duration_minutes: 33, distance_km: 5.2, exercises: [],
    }] })} />);
    expect(screen.getByText(/0s/)).toBeTruthy();
    expect(screen.queryByText(/33m|\/km/)).toBeNull();
  });

  it("formats distance for display after computing pace from its full precision", () => {
    render(<ReportView showPrint={false} metaLine="" report={report({ sections: ["exercise"], exercise: [{
      performed_on: "2026-10-16", activity_type: "running", title: "Precision run",
      duration_seconds: 1947.49, duration_minutes: 32, distance_km: 5.2004, exercises: [],
    }] })} />);
    expect(screen.getByText(/5.20 km/)).toBeTruthy();
    expect(screen.getByText(/6:14 \/km/)).toBeTruthy();
    expect(screen.queryByText(/5\.2004/)).toBeNull();
  });
});

describe("ReportView hereditary risk", () => {
  it("marks an approximate onset date with the app's ~ prefix", () => {
    render(
      <ReportView
        showPrint={false}
        metaLine=""
        report={report({
          sections: ["hereditary"],
          hereditary: [
            {
              title: "Breast cancer",
              relative_id: "nora",
              relative_name: null,
              relation: "Mother",
              degree: 1,
              inheritance_pattern: null,
              occurred_on: "2019-03-12",
              occurred_on_approximate: true,
            },
            {
              title: "Glaucoma",
              relative_id: "iris",
              relative_name: null,
              relation: "Grandmother",
              degree: 2,
              inheritance_pattern: null,
              occurred_on: "2011-07-04",
            },
          ],
        })}
      />,
    );
    // An older payload without onset fields reads "Onset age unknown".
    expect(screen.getByText(`Mother · ~${formatDate("2019-03-12")} · Onset age unknown`)).toBeTruthy();
    // Missing flag (an older payload) reads as exact.
    expect(screen.getByText(`Grandmother · ${formatDate("2011-07-04")} · Onset age unknown`)).toBeTruthy();
  });

  // Typed onset age, independent of any date; names and DOB stay absent.
  it.each([
    [42, "years", "Onset at age 42"],
    [42, "approximate", "Onset around age 42"],
    [null, "unknown", "Onset age unknown"],
  ] as const)("renders report onset %s/%s", (age, precision, expected) => {
    render(<ReportView showPrint={false} metaLine="" report={report({
      sections: ["hereditary"], hereditary: [{
        title: "Synthetic report condition", relative_id: "relative-onset", relative_name: null,
        relation: "Father", degree: 1, inheritance_pattern: null, occurred_on: null,
        onset_age_years: age, onset_age_precision: precision,
      }],
    })} />);
    expect(screen.getByText(new RegExp(expected))).toBeTruthy();
    expect(screen.queryByText(/1968-04-03/)).toBeNull();
  });
});

describe("ReportView measurements", () => {
  it("names an offline report's unbounded measurement history", () => {
    render(<ReportView showPrint={false} metaLine="" report={report({
      sections: ["measurements"],
      measurement_window: {start: null, end_exclusive: null, tz: "Asia/Kathmandu", assumed_utc: false},
    })} />);
    expect(screen.getByText("All history · Asia/Kathmandu")).toBeTruthy();
  });

  it("shows the report's own measurement dates and zone regardless of the viewer zone", () => {
    render(<ReportView showPrint={false} metaLine="" report={report({
      sections: ["measurements"], window_days: 7,
      measurement_window: {start: "2026-10-09T18:15:00Z", end_exclusive: "2026-10-16T10:00:00Z",
        tz: "Asia/Kathmandu", assumed_utc: false},
      measurements: [{metric_type: "heart_rate", custom_metric: null, unit: "bpm",
        measured_at: "2026-10-16T09:00:00Z", value: 72, value2: null}],
    })} />);
    expect(screen.getByText(`${formatDate("2026-10-10")} – ${formatDate("2026-10-16")} · Asia/Kathmandu`)).toBeTruthy();
  });

  it("shows the actual measurement window for an empty report and discloses assumed UTC", () => {
    render(<ReportView showPrint={false} metaLine="" report={report({
      sections: ["measurements"],
      measurement_window: {start: "2026-10-10T00:00:00Z", end_exclusive: "2026-10-16T10:00:00Z",
        tz: "UTC", assumed_utc: true},
    })} />);
    expect(screen.getByText(`${formatDate("2026-10-10")} – ${formatDate("2026-10-16")} · UTC (assumed)`)).toBeTruthy();
  });

  it("labels a midnight-exclusive report end with the last included date", () => {
    render(<ReportView showPrint={false} metaLine="" report={report({
      sections: ["measurements"],
      measurement_window: {start: "2026-10-09T18:15:00Z", end_exclusive: "2026-10-16T18:15:00Z",
        tz: "Asia/Kathmandu", assumed_utc: false},
    })} />);
    expect(screen.getByText(`${formatDate("2026-10-10")} – ${formatDate("2026-10-16")} · Asia/Kathmandu`)).toBeTruthy();
  });

  it("glucose_hub_and_report_keep_exclusions_visible", () => {
    render(<ReportView showPrint={false} metaLine="" report={report({sections:["measurements"],measurements:[
      {metric_type:"blood_glucose",custom_metric:null,unit:"mg/dL",measured_at:"2026-10-16T08:15:00Z",value:90.091,value2:null,canonical_value:5,canonical_value2:null,canonical_unit:"mmol/L",canonical_status:"ready",canonical_version:1},
      {metric_type:"blood_glucose",custom_metric:null,unit:"cups",measured_at:"2026-10-16T09:00:00Z",value:999,value2:null,canonical_value:null,canonical_value2:null,canonical_unit:null,canonical_status:"unconvertible",canonical_version:1},
    ]})} />);
    expect(screen.getByText("Measurement summary unavailable.")).toBeTruthy();
    expect(screen.getByText(/1 excluded from calculations/)).toBeTruthy();
    expect(screen.getByText("90.091 mg/dL")).toBeTruthy();
    expect(screen.queryByText("Average")).toBeNull();
    expect(screen.queryByText("Above your range")).toBeNull();
    expect(screen.queryByText(/In range/)).toBeNull();
  });
  it("lists a reading another source replaces, but leaves it out of the chart", () => {
    const steps = (value: number, counted_in_day_total: boolean) => ({metric_type: "steps" as const, custom_metric: null,
      unit: "steps", measured_at: "2026-10-16T12:00:00Z", value, value2: null, canonical_value: value,
      canonical_value2: null, canonical_unit: "steps", canonical_status: "ready" as const, canonical_version: 1, counted_in_day_total});
    render(<ReportView showPrint={false} metaLine="" report={report({sections: ["measurements"], measurements: [steps(9000, false), steps(8000, true)]})} />);
    expect(screen.getAllByText("9000 steps").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Not added: another source gives this day's total")).toHaveLength(1);
    const chart = screen.getAllByRole("img").map((el) => el.getAttribute("aria-label") ?? "").join(" ");
    expect(chart).toContain("0 steps to 8800 steps"); // the axis leaves a tenth above 8000
    expect(screen.queryByText(/excluded from calculations/)).toBeNull();
  });
  it("prints no exclusion line when the report excluded nothing", () => {
    render(<ReportView showPrint={false} metaLine="" report={report({
      sections: ["measurements"], window_days: 7,
      measurement_window: {start: "2026-10-09T18:15:00Z", end_exclusive: "2026-10-16T10:00:00Z",
        tz: "Asia/Kathmandu", assumed_utc: false},
      measurements: [{metric_type: "heart_rate", custom_metric: null, unit: "bpm",
        measured_at: "2026-10-16T09:00:00Z", value: 72, value2: null, canonical_value: 72,
        canonical_value2: null, canonical_unit: "bpm", canonical_status: "ready", canonical_version: 1}],
    })} />);
    expect(screen.getAllByText("72 bpm").length).toBeGreaterThan(0);
    expect(screen.queryByText(/excluded from calculations/)).toBeNull();
  });
  it("keeps an all-excluded measurements section and its count, as Android/iOS do", () => {
    render(<ReportView showPrint={false} metaLine="" report={report({
      sections: ["measurements"], measurement_excluded_unconvertible: 3,
    })} />);
    expect(screen.getByText(/^Measurements & vitals/)).toBeTruthy();
    expect(screen.getByText("3 excluded from calculations — Unit needs review.")).toBeTruthy();
  });
  // Report-scoped complete summaries feed the panel and each row's own flag.
  it("reads figures and per-reading flags from the report-scoped summary", () => {
    const s = summaryCase("complete");
    render(<ReportView showPrint={false} metaLine="" report={report({
      sections: ["measurements"], measurement_summaries: [s] as Report["measurement_summaries"],
      measurements: clinicalRows().map(({ metric_type, custom_metric, unit, measured_at, value, value2, canonical_value,
        canonical_value2, canonical_unit, canonical_status, canonical_version }) => ({ metric_type, custom_metric, unit,
        measured_at, value, value2, canonical_value, canonical_value2, canonical_unit, canonical_status, canonical_version })),
    })} />);
    expect(screen.queryByText("Measurement summary unavailable.")).toBeNull();
    expect(screen.getByText("5 readings")).toBeTruthy();
    expect(screen.getAllByText("Within your range")).toHaveLength(4);
    expect(screen.getAllByText("Above your range")).toHaveLength(1);
  });

  it("withholds verdicts from old drawing-only report rows", () => {
    render(<ReportView showPrint={false} metaLine="" report={report({sections:["measurements"],measurements:[{metric_type:"blood_pressure",custom_metric:null,unit:"mmHg",measured_at:"2026-10-16T08:15:00Z",value:118,value2:95}]})} />);
    expect(screen.getByText("118/95 mmHg")).toBeTruthy();
    expect(screen.getByText("Measurement summary unavailable.")).toBeTruthy();
    expect(screen.queryByText("Above your range")).toBeNull();
  });
});

describe("measurements of several people in one report", () => {
  const MAYA = "maya-id";
  const THEO = "theo-id";
  const reading = (member_id: string, value: number, hour: number) => ({
    member_id, metric_type: "blood_glucose", custom_metric: null, unit: "mmol/L",
    measured_at: `2026-10-16T0${hour}:00:00Z`, value, value2: null, canonical_value: value, canonical_value2: null,
    canonical_unit: "mmol/L", canonical_status: "ready", canonical_version: 1,
  }) as Report["measurements"][number];
  const person = (name: string, age: number) => ({ name, age, sex: "female" as const });

  it("gives each person their own named block, matched to their own summary", () => {
    const s = summaryCase("complete");
    // Interleaved, as the report's newest-first order delivers them.
    const { container } = render(<ReportView showPrint={false} metaLine="" report={report({
      sections: ["measurements"],
      people: { [MAYA]: person("Maya", 46), [THEO]: person("Theo", 44) },
      measurement_summaries: [{ ...s, member_id: MAYA, n: 41, n_total: 41, analytics_count: 41 },
        { ...s, member_id: THEO, n: 73, n_total: 73, analytics_count: 73 }] as Report["measurement_summaries"],
      measurements: [reading(MAYA, 5.137, 9), reading(THEO, 9.713, 8),
        reading(MAYA, 5.237, 7), reading(THEO, 9.813, 6)],
    })} />);
    expect(container.querySelectorAll("h4")).toHaveLength(2);
    const block = (name: string) => screen.getByRole("heading", { name, level: 4 }).parentElement!.textContent!;
    expect(block("Maya")).toContain("41 readings");
    expect(block("Maya")).not.toContain("73 readings");
    expect(block("Maya")).toContain("5.237 mmol/L");
    expect(block("Maya")).not.toMatch(/9\.[78]13/);
    expect(block("Theo")).toContain("73 readings");
    expect(block("Theo")).toContain("9.813 mmol/L");
    expect(block("Theo")).not.toMatch(/5\.[12]37/);
  });

  it("reads each person against their own age, never the first person's", () => {
    const s = summaryCase("complete");
    render(<ReportView showPrint={false} metaLine="" report={report({
      // The profile section is off: the child's age still decides, and no age or sex is printed.
      sections: ["measurements"],
      people: { [MAYA]: person("Maya", 46), [THEO]: person("Theo", 10) },
      measurement_summaries: [MAYA, THEO].map((member_id) => ({ ...s, member_id, metric_type: "bmi", unit: "kg/m²" })) as Report["measurement_summaries"],
      measurements: [MAYA, THEO].map((id) => ({ ...reading(id, 16, 8), metric_type: "bmi", unit: "kg/m²", canonical_unit: "kg/m²" }) as Report["measurements"][number]),
    })} />);
    const block = (name: string) => screen.getByRole("heading", { name, level: 4 }).parentElement!.textContent!;
    expect(block("Maya")).toContain("Underweight");
    expect(block("Theo")).not.toContain("Underweight");
    expect(block("Theo")).toContain(BMI_CHILD_NOTE);
    expect(document.body.textContent).not.toMatch(/year-old/);
  });

  it("never borrows another person's summary", () => {
    render(<ReportView showPrint={false} metaLine="" report={report({
      sections: ["measurements"],
      people: { [MAYA]: person("Maya", 46), [THEO]: person("Theo", 44) },
      measurement_summaries: [{ ...summaryCase("complete"), member_id: MAYA }] as Report["measurement_summaries"],
      measurements: [reading(THEO, 9.7, 8)],
    })} />);
    expect(screen.getByText("Measurement summary unavailable.")).toBeTruthy();
  });
});

describe("documents on the report", () => {
  const documents: Report["documents"] = [
    { filename: "scan-0001.pdf", display_name: "Knee MRI letter", document_type: "letter", document_date: "2026-07-02", size_bytes: 2048 },
    { filename: "bloods.pdf", display_name: null, document_type: "lab_report", document_date: null, size_bytes: 512 },
  ];

  it("lists each document's name, type, date and size", () => {
    render(<ReportView showPrint={false} metaLine="" report={report({ sections: ["documents"], documents })} />);
    expect(screen.getByRole("heading", { name: "Documents" })).toBeTruthy();
    expect(screen.getByText("Knee MRI letter")).toBeTruthy();
    expect(screen.queryByText("scan-0001.pdf")).toBeNull();
    expect(screen.getByText(`Letter · ${formatDate("2026-07-02")} · 2 KB`)).toBeTruthy();
    expect(screen.getByText("bloods.pdf")).toBeTruthy();
    expect(screen.getByText("Lab report · 512 B")).toBeTruthy();
  });

  it("gives an offline report's header age on the export date", () => {
    render(<ReportView showPrint={false} metaLine="" report={report({
      sections: ["profile"], generated_at: "2016-07-01T10:00:00Z", profile: profile({ birth_year: 2000 }),
      people: { a: { name: "Maya", age: 16, sex: "female" } },
    })} />);
    expect(document.body.textContent).toContain("Age about 16 (b. 2000)");
  });

  it("says whose each document is when the report covers several people", () => {
    render(<ReportView showPrint={false} metaLine="" report={report({
      sections: ["documents"],
      people: { a: { name: "Maya", age: 46, sex: "female" }, b: { name: "Theo", age: 10, sex: "male" } },
      documents: [{ ...documents[0], member_id: "a" }, { ...documents[1], member_id: "b" }],
    })} />);
    expect(screen.getByText(/^Maya · Letter/)).toBeTruthy();
    expect(screen.getByText("Theo · Lab report · 512 B")).toBeTruthy();
  });

  it.each([
    ["the section is not selected", { sections: [], documents }],
    ["there are none", { sections: ["documents"], documents: [] }],
  ] as [string, Partial<Report>][])("shows nothing when %s", (_, over) => {
    render(<ReportView showPrint={false} metaLine="" report={report(over)} />);
    expect(screen.queryByRole("heading", { name: "Documents" })).toBeNull();
  });
});

describe("a shared hub on the report", () => {
  it("renders the hub block under the header and nothing about what was left out", () => {
    const WINDOW = { start: "2026-06-30T00:00:00Z", end: "2026-09-28T00:00:00Z", preset: "90d" };
    render(
      <ReportView
        metaLine="Shared via DossierMD"
        report={report({
          sections: [],
          hub: {
            title: "Diabetes",
            unavailable: false,
            tiles: [{ id: "t1", kind: "note", width: "half", height: "short", title: "Plan", window: null, text: "Walk after dinner." }],
            data: { window: WINDOW, tz: "UTC", generated_at: WINDOW.end, tiles: [{ tile_id: "t1", kind: "note", status: "ok", window: WINDOW }] },
          } as unknown as Report["hub"],
        })}
      />,
    );
    expect(screen.getByRole("heading", { name: "Diabetes" })).toBeTruthy();
    expect(screen.getByText("Walk after dinner.")).toBeTruthy();
    expect(screen.queryByText("Left out of the shared view")).toBeNull();
  });
});


it("formats report labs without changing supplied units, qualitative text or stored flags", () => {
  render(<ReportView showPrint={false} metaLine="" numberLocale="en-GB" report={report({
    sections: ["labs"],
    labs: [{ panel_type: "hba1c", panel_name: "Lab display", collected_on: "2026-10-16", fasting: false,
      results: [
        { analyte: "hba1c", value: convertLabValue("hba1c", 62, "mmol/mol", "%"),
          unit: "%", value_text: null, ref_low: 4.05, ref_high: 6.45, flag: "critical_low" },
        { analyte: "hba1c", value: 62, unit: "mmol/mol", value_text: null,
          ref_low: null, ref_high: null, flag: "normal" },
        { analyte: "custom", value: null, value_text: "Not detected <0.004", unit: null,
          ref_low: null, ref_high: null, flag: "indeterminate" },
      ],
    }],
  })} />);
  expect(screen.getByText("7.8 %")).toBeTruthy();
  expect(screen.getByText("4.1–6.5")).toBeTruthy();
  expect(screen.getByText("Critical low")).toBeTruthy();
  expect(screen.getByText("62 mmol/mol")).toBeTruthy();
  expect(screen.getByText("Not detected <0.004")).toBeTruthy();
});


it("labels a suggested lab range in the report and only that one", () => {
  const row = (ref_low: number, ref_high: number, ref_source?: "report" | "user" | "suggested" | null) => ({
    analyte: "custom", value: 1, unit: "mg/L", value_text: null, ref_low, ref_high, flag: "normal" as const,
    ...(ref_source === undefined ? {} : { ref_source }),
  });
  render(<ReportView showPrint={false} metaLine="" numberLocale="en-GB" report={report({
    sections: ["labs"],
    labs: [{ panel_type: "custom", panel_name: "Sources", collected_on: "2026-10-16", fasting: false,
      results: [row(1, 2, "suggested"), row(3, 4, "report"), row(5, 6, "user"), row(7, 8, null), row(9, 10)] }],
  })} />);
  expect(screen.getByText("1–2 (suggested)")).toBeTruthy();
  for (const plain of ["3–4", "5–6", "7–8", "9–10"]) expect(screen.getByText(plain)).toBeTruthy();
  expect(screen.getAllByText(/\(suggested\)/)).toHaveLength(1);
});

it.each([true, false])("keeps low lab hub tiles visible and accessible in shared/print reports (showPrint=%s)", (showPrint) => {
  const window = { start: "2026-09-01T00:00:00Z", end: "2026-09-30T00:00:00Z", preset: "30d" as const };
  render(<ReportView metaLine="Shared via DossierMD" showPrint={showPrint} numberLocale="de-DE" report={report({
    hub: { title: "Lab hub", unavailable: false, tiles: [
      { id: "s", kind: "stat", title: "Latest PSA", ref: { domain: "lab", key: "psa" }, stat: "latest", compare: "none", width: "half", height: "short" },
      { id: "c", kind: "compare", refs: [{ domain: "lab", key: "psa" }], mode: "previous_period", stat: "mean", width: "half", height: "short" },
    ], data: { window, tz: "UTC", generated_at: window.end, tiles: [
      { tile_id: "s", kind: "stat", status: "ok", window, stat: { stat: "latest", value: 0.004, unit: "ng/mL", n: 5 } },
      { tile_id: "c", kind: "compare", status: "ok", window, compare: { stat: "mean", window_a: window, window_b: window, rows: [
        { ref: { domain: "lab", key: "psa" }, label: "PSA", a: 0.004, b: 0.002, a_n: 5, b_n: 5, unit: "ng/mL", withheld: false },
      ] } },
    ] } },
  })} />);
  expect(screen.getByText("0,004 ng/mL")).toBeTruthy();
  expect(screen.getByRole("group", { name: "Latest PSA: 0,004 ng/mL" })).toBeTruthy();
  expect(screen.getByText("0,004 ng/mL · n = 5")).toBeTruthy();
  expect(screen.getByRole("img", { name: "PSA: before 0,004 ng/mL (5 readings), after 0,002 ng/mL (5 readings)" })).toBeTruthy();
});

describe("report sleep meanings", () => {
  const sleep = { nights_logged: 3, eligible_nights: 0, avg_duration_min: null,
    avg_in_bed_min: 480, in_bed_nights: 3, avg_quality: 4, nights: [] };
  function showSleep(s: unknown) {
    render(<ReportView showPrint={false} metaLine="" report={report({ sections: ["sleep"], sleep: s as NonNullable<Report["sleep"]> })} />);
  }
  it("labels a manual-only fallback and its eligible-night count", () => {
    showSleep(sleep);
    expect(screen.getByText("Time in bed — asleep time not recorded")).toBeTruthy();
    expect(screen.getByText("8h")).toBeTruthy();
    expect(screen.getByText("0 eligible asleep nights · 3 timed nights")).toBeTruthy();
  });
  it("uses only the eligible asleep average in a mixed window", () => {
    showSleep({ ...sleep, eligible_nights: 2, avg_duration_min: 405 });
    expect(screen.getByText("Avg time asleep")).toBeTruthy();
    expect(screen.getByText("6h 45m")).toBeTruthy();
    expect(screen.queryByText("8h")).toBeNull();
    expect(screen.getByText("2 eligible asleep nights · 3 timed nights")).toBeTruthy();
  });
  it("withholds the mean and per-night asleep claims from old cached reports", () => {
    showSleep({ nights_logged: 1, avg_duration_min: 480, avg_quality: 4,
      nights: [{ night_of: "2026-07-02", duration_min: 480 }] });
    expect(screen.queryByText(/8h/)).toBeNull();
    expect(screen.getAllByText("Asleep time not recorded").length).toBeGreaterThan(0);
  });
  it("keeps a known inconsistent total visible and flagged, and labels legacy totals", () => {
    showSleep({ ...sleep, nights: [
      { night_of: "2026-07-02", duration_min: 600, duration_basis: "device", in_bed_min: 480 },
      { night_of: "2026-07-03", duration_min: null, duration_basis: "unknown", in_bed_min: 480, legacy_duration_min: 480 },
      { night_of: "2026-07-04", duration_min: 420, duration_basis: "reported", in_bed_min: null },
    ] });
    expect(screen.getByText("Recorded asleep 10h")).toBeTruthy();
    expect(screen.getByText("Recorded asleep time exceeds time in bed — excluded from calculations.")).toBeTruthy();
    expect(screen.getByText("Earlier recorded total 8h")).toBeTruthy();
    expect(screen.getByText("Reported asleep 7h")).toBeTruthy();
  });
  it("keeps a repaired Oura device total established alongside its earlier total", () => {
    showSleep({ ...sleep, nights: [{ night_of: "2026-07-02", duration_min: 180,
      duration_basis: "device", in_bed_min: 480, legacy_duration_min: 180 }] });
    expect(screen.getByText("Recorded asleep 3h")).toBeTruthy();
    expect(screen.getByText("Earlier recorded total 3h")).toBeTruthy();
    expect(screen.queryByText(/asleep time not established/i)).toBeNull();
  });
  it.each([[479.6, "8h"], [59.6, "1h"]])("formats a %s-minute report night with the sleep twin", (minutes, expected) => {
    showSleep({ ...sleep, nights: [{ night_of: "2026-07-02", duration_min: minutes,
      duration_basis: "device", in_bed_min: 480 }] });
    expect(screen.getByText(`Recorded asleep ${expected}`)).toBeTruthy();
  });
});

// Output-encoding preservation: report labels are React text. A markup-looking name or title is
// shown literally, with no element created and no manual escaping (no visible "&lt;").
it("renders hostile report names and hereditary titles as literal text", () => {
  const name = `Jamie <img src=x onerror="alert(1)"> &lt;b&gt;`;
  const title = "</td><script>bad()</script> & co";
  const { container } = render(
    <ReportView
      showPrint={false}
      metaLine=""
      report={report({
        member_name: name,
        sections: ["hereditary"],
        hereditary: [
          {
            title,
            relative_id: "nora",
            relative_name: null,
            relation: "Mother",
            degree: 1,
            inheritance_pattern: null,
            occurred_on: null,
            occurred_on_approximate: false,
          },
        ],
      })}
    />,
  );
  expect(container.querySelectorAll("img[src], script")).toHaveLength(0);
  expect(container.textContent).toContain(name);
  expect(container.textContent).toContain(title);
});

// Report nutrition is recorded FOOD only, says so, and compares each
// original day total only after an explicit general-adult choice. Twins: Android
// NutrientInterpretationUiTest (report block), iOS NutrientInterpretationUiTests.
describe("ReportView food-only nutrient reference", () => {
  const foodDay = (day: string, nutrients: Record<string, number>, withMeta = true) => ({
    day, entries: [{ meal: "breakfast", name: "Fortified cereal", calories: 300, protein_g: null,
      carbs_g: null, fat_g: null, source: "manual", estimated: false }],
    total_calories: 300, total_protein_g: null, total_carbs_g: null, total_fat_g: null, estimated_share: 0,
    ...(withMeta ? { nutrient_interpretation: {
      basis: "food_only" as const, reference_version: UPPER_LIMIT_VERSION,
      references: NUTRIENT_UPPER_LIMITS as unknown as never[], complete: true,
      days: [{ day, nutrients, assessments: {} }],
    } } : {}),
  });

  it("an old payload states the food-only scope without inventing a limit verdict", () => {
    render(<ReportView showPrint={false} metaLine="" report={report({ sections: ["nutrition"],
      nutrition: [foodDay("2026-10-16", {}, false)] as unknown as Report["nutrition"] })} />);
    expect(screen.getByText(NUTRIENT_COPY.foodOnlyScope)).toBeVisible();
    expect(screen.getByText(NUTRIENT_COPY.supplementsExcluded)).toBeVisible();
    expect(screen.queryByRole("button", { name: NUTRIENT_COPY.referenceTitle })).toBeNull();
  });

  it("defaults to not assessed, then compares each day total after an explicit adult choice", () => {
    render(<ReportView showPrint={false} metaLine="" report={report({ sections: ["profile", "nutrition"],
      profile: profile({ birth_year: 1980 }),
      nutrition: [
        foodDay("2026-10-16", { vitamin_d_iu: 5000, magnesium_mg: 1000, vitamin_a_ug: 900, vitamin_b12_ug: 3 }),
        foodDay("2026-10-15", { vitamin_d_iu: 4000 }),
      ] as unknown as Report["nutrition"] })} />);
    expect(screen.getByText(NUTRIENT_COPY.personUnknown)).toBeVisible();
    expect(screen.queryByText(/Above the reference upper limit —/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: NUTRIENT_COPY.referenceTitle }));
    fireEvent.click(screen.getByRole("radio", { name: NUTRIENT_COPY.adultChoice }));
    // The 5000 day is above; the exact 4000 day is not; never a window mean.
    expect(screen.getAllByText(/Above the reference upper limit —/)).toHaveLength(1);
    expect(screen.getByText(/Magnesium: This upper limit covers supplement intake only/)).toBeVisible();
    expect(screen.getByText(/Vitamin A: Upper limit needs the nutrient form/)).toBeVisible();
    expect(screen.getByText(/Vitamin B12: No upper limit established/)).toBeVisible();
  });

  it("an unknown age keeps the adult comparison disabled", () => {
    render(<ReportView showPrint={false} metaLine="" report={report({ sections: ["nutrition"],
      nutrition: [foodDay("2026-10-16", { vitamin_d_iu: 5000 })] as unknown as Report["nutrition"] })} />);
    fireEvent.click(screen.getByRole("button", { name: NUTRIENT_COPY.referenceTitle }));
    expect(screen.getByRole("radio", { name: NUTRIENT_COPY.adultChoice })).toBeDisabled();
  });

  it("labels the report's regimen list as planned, never as consumed", () => {
    render(<ReportView showPrint={false} metaLine="" report={report({ sections: ["supplements"],
      supplements: [{ name: "Vitamin D3", kind: "supplement", dose: 1, dose_unit: "tablet", frequency: "daily",
        timing: null, intake_timing: null, route: null, started_on: null, ended_on: null, active: true }] as never })} />);
    expect(screen.getByText(NUTRIENT_COPY.plannedRegimen)).toBeVisible();
  });
});

// Merge rule (twins: Android reportFoodInterpretation, iOS reportFoodInterpretation): complete
// only when EVERY report day carries metadata and every one is complete.
describe("reportFoodInterpretation merge rule", () => {
  const day = (d: string, complete: boolean | null) => ({
    day: d, entries: [], total_calories: null, total_protein_g: null, total_carbs_g: null, total_fat_g: null,
    estimated_share: 0,
    ...(complete == null ? {} : { nutrient_interpretation: { basis: "food_only" as const, reference_version: UPPER_LIMIT_VERSION,
      references: [], complete, days: [{ day: d, nutrients: { iron_mg: 1 }, assessments: {} }] } }),
  }) as unknown as Report["nutrition"][number];

  it.each([
    ["all present and complete", [true, true], true],
    ["one older day without metadata", [true, null], false],
    ["one incomplete day", [true, false], false],
  ] as const)("%s", (_name, flags, expected) => {
    const merged = reportFoodInterpretation(flags.map((f, i) => day(`2026-10-1${5 + i}`, f)))!;
    expect(merged.complete).toBe(expected);
    expect(merged.days!.map((d) => d.day)).toEqual(flags.flatMap((f, i) => (f == null ? [] : [`2026-10-1${5 + i}`])));
  });

  it("is null when no day carries metadata", () => {
    expect(reportFoodInterpretation([day("2026-10-16", null)])).toBeNull();
  });

  it("orders days oldest first whatever order the report lists them in (newest first)", () => {
    const merged = reportFoodInterpretation([day("2026-10-16", true), day("2026-10-15", true)])!;
    expect(merged.days!.map((d) => d.day)).toEqual(["2026-10-15", "2026-10-16"]);
    expect(merged.complete).toBe(true);
  });
});
