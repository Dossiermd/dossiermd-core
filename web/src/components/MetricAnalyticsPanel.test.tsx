// The analytics panel renders ONLY the complete server summary for the window on
// screen. Tiers, figures, shares, distributions and the trend are the response's; there is
// no local reduction of drawing points, and a missing or mismatched summary says so instead.
// Vectors are the shared wire cases (tests/fixtures/measurement_summary_contract_v1.json).
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it } from "vitest";
import { BMI_CHILD_NOTE } from "@/lib/analytics";
import { scopeFor, summaryCase } from "@/test/measurementSummaryFixtures";
import {
  summaryForScope, SUMMARY_SPARSE, SUMMARY_TIME_WEIGHTED, SUMMARY_UNAVAILABLE, SUMMARY_UNSUPPORTED, type SummaryState,
} from "@/lib/measurementSummary";
import type { MetricType, SeriesSummary } from "@/lib/types";
import { MetricAnalyticsPanel } from "./MetricAnalyticsPanel";

afterEach(cleanup);

const stateOf = (s: SeriesSummary): SummaryState => summaryForScope(s, scopeFor(s));

/** The leading figure, whose unit stands in a span of its own. */
const lead = (text: string) => screen.getByText((_, el) => el?.tagName === "P" && el.textContent === text);

function panel(s: SeriesSummary | SummaryState, extra: Partial<Parameters<typeof MetricAnalyticsPanel>[0]> = {}) {
  const state = "status" in s ? s : stateOf(s);
  const summary = "status" in s ? null : s;
  return render(
    <MetricAnalyticsPanel
      summaryState={state}
      displayUnit={null}
      metric={(summary?.metric_type ?? "blood_glucose") as MetricType}
      unit={summary?.unit ?? "mmol/L"}
      cumulative={false}
      {...extra}
    />,
  );
}

describe("MetricAnalyticsPanel availability", () => {
  it("shows the unavailable or unsupported copy instead of local figures", () => {
    panel({ status: "unavailable", message: SUMMARY_UNAVAILABLE });
    expect(screen.getByRole("status").textContent).toBe(SUMMARY_UNAVAILABLE);
    cleanup();
    panel({ status: "unsupported", message: SUMMARY_UNSUPPORTED });
    expect(screen.getByRole("status").textContent).toBe(SUMMARY_UNSUPPORTED);
  });

  it("names excluded readings when nothing convertible is left", () => {
    panel(summaryCase("excluded_only"));
    expect(screen.getByText(SUMMARY_UNAVAILABLE)).toBeTruthy();
    expect(screen.getByText("1 excluded from calculations — Unit needs review.")).toBeTruthy();
  });

  it("keeps the canonical response when the display unit is unknown", () => {
    panel(summaryCase("complete"), { displayUnit: "cups" });
    // An unknown display unit leaves the canonical response untouched.
    expect(screen.getByText("5 readings")).toBeTruthy();
  });
});

describe("MetricAnalyticsPanel tiers come from the response", () => {
  it("hides the panel at one reading but keeps the coded urgent latest fact", () => {
    const { container } = panel(summaryCase("sparse_urgent"));
    expect(screen.queryByText("Analytics")).toBeNull();
    expect(container.textContent).toMatch(/^Latest reading · .+: 3\.0 mmol\/L$/);
  });

  it("converts the urgent fact into the display unit", () => {
    const { container } = panel(summaryCase("sparse_urgent"), { displayUnit: "mg/dL", unit: "mg/dL" });
    expect(container.textContent).toMatch(/: 54\.0 mg\/dL$/);
  });

  it("keeps descriptive facts and the sparse copy, withholding shares, trend and statistics", () => {
    panel({ ...summaryCase("reading_policy_day"), analytics_tier: "sparse" } as SeriesSummary);
    expect(screen.getByText(SUMMARY_SPARSE)).toBeTruthy();
    expect(screen.getByText("Latest")).toBeTruthy();
    expect(screen.queryByText(/Within your range/)).toBeNull();
    expect(screen.queryByText(SUMMARY_TIME_WEIGHTED)).toBeNull();
    expect(screen.queryByText(/Recent trend/)).toBeNull();
    expect(screen.queryByText("More statistics")).toBeNull();
    expect(screen.queryByText("Distribution & patterns")).toBeNull();
  });

  it("drops only the sparse hint when sparseHint is false", () => {
    panel({ ...summaryCase("reading_policy_day"), analytics_tier: "sparse" } as SeriesSummary, { sparseHint: false });
    expect(screen.queryByText(SUMMARY_SPARSE)).toBeNull();
    expect(screen.getByText("Latest")).toBeTruthy();
  });
});

describe("MetricAnalyticsPanel full tier", () => {
  it("prints the response's count, figures, policy share and method", () => {
    panel(summaryCase("reading_policy_day"), { windowLabel: "last 14 days", forPrint: true });
    expect(screen.getByText("5 readings")).toBeTruthy();
    expect(screen.getByText("12 mmol/L")).toBeTruthy(); // latest
    expect(lead("7.6 mmol/L")).toBeTruthy(); // mean 7.58
    expect(screen.getByText("3.9–12 mmol/L")).toBeTruthy();
    expect(screen.getByText("Within your range (3.9–10)")).toBeTruthy();
    expect(screen.getByText("75%")).toBeTruthy();
    expect(screen.getByText(SUMMARY_TIME_WEIGHTED)).toBeTruthy();
    expect(screen.getByText(/Recent trend/)).toBeTruthy();
    expect(screen.getByText("Readings · last 14 days")).toBeTruthy();
  });

  it("follows a delivered personal target, not a local default", () => {
    panel(summaryCase("reading_policy_personal"));
    expect(screen.getByText("33%")).toBeTruthy();
  });

  it("projects figures and the band into the display unit once", () => {
    panel(summaryCase("reading_policy_day"), { displayUnit: "mg/dL", unit: "mg/dL" });
    expect(screen.getByText("216.2 mg/dL")).toBeTruthy();
    expect(screen.getByText("70.3–216.2 mg/dL")).toBeTruthy();
    expect(screen.getByText("Within your range (70.3–180.2)")).toBeTruthy();
  });

  it("shows no share when the response has no usable policy", () => {
    panel(summaryCase("unavailable_personal_edge"));
    expect(screen.getByText("5 readings")).toBeTruthy();
    expect(screen.queryByText(/Within your range/)).toBeNull();
  });
});

describe("MetricAnalyticsPanel blood pressure", () => {
  it("pairs Latest from one reading and never invents a missing diastolic", () => {
    const s = summaryCase("bp_components");
    panel(s, { metric: "blood_pressure", unit: "mmHg" });
    expect(screen.getByText("110/— mmHg")).toBeTruthy();
    expect(lead(`${Math.round(s.mean!)}/${Math.round(s.value2!.mean)} mmHg`)).toBeTruthy();
    expect(screen.getByText("Below 130/80")).toBeTruthy();
    expect(screen.getByText("60%")).toBeTruthy();
    expect(screen.getByText(/Systolic 90–120 · diastolic 60–80 mmHg/)).toBeTruthy();
    expect(screen.getByText("Recent trend (systolic)")).toBeTruthy();
  });

  it("withholds the mean category without a server window-mean verdict", () => {
    panel(summaryCase("bp_components"), { metric: "blood_pressure", unit: "mmHg" });
    expect(screen.queryByText("Category")).toBeNull();
  });

  it("gives the average alone when the summary withholds the adult stages, as it does under 18", () => {
    const s = summaryCase("bp_components");
    const stage = { code: "stage_1_range", severity: "warning", basis: "window_mean", method: "per_reading" };
    const adult = { ...s, mean: 132, value2: { ...s.value2!, mean: 78 }, verdicts: [stage] } as SeriesSummary;
    const { unmount } = panel(adult, { metric: "blood_pressure", unit: "mmHg" });
    expect(screen.getByText("Stage 1 hypertension")).toBeTruthy();
    unmount();
    // A verdict can still come from the child's own range.
    panel({ ...adult, bp_below_stage1: null, verdicts: [{ ...stage, code: "high_range" }] } as SeriesSummary,
      { metric: "blood_pressure", unit: "mmHg" });
    expect(lead("132/78 mmHg")).toBeTruthy();
    expect(screen.queryByText("Category")).toBeNull();
    expect(screen.queryByText("Below 130/80")).toBeNull();
  });
});

describe("MetricAnalyticsPanel cumulative series", () => {
  it("counts logged days and reads daily totals, never per-reading figures", () => {
    panel(summaryCase("cumulative_steps"), { metric: "steps", unit: "steps", cumulative: true });
    expect(screen.getByText("5 days")).toBeTruthy();
    expect(lead("16 steps")).toBeTruthy(); // daily mean
    expect(screen.getByText("30 steps")).toBeTruthy(); // best day
    expect(screen.getByText("80 steps")).toBeTruthy(); // total
    expect(screen.queryByText("More statistics")).toBeNull();
    // The header has the count, and a day's total has no time of day.
    expect(screen.queryByText("Days logged")).toBeNull();
    expect(screen.getByRole("button", { name: "Distribution" })).toBeTruthy();
  });

  it("groups thousands and shows the weekday averages without a tap", () => {
    const s = summaryCase("cumulative_steps");
    panel({
      ...s, daily_totals: { ...s.daily_totals!, total: 464072, by_weekday: [{ weekday: 0, mean: 6032.6, n: 3 }, { weekday: 6, mean: 4100, n: 2 }] },
    } as SeriesSummary, { metric: "steps", unit: "steps", cumulative: true });
    expect(screen.getByText("464,072 steps")).toBeTruthy();
    expect(screen.getByRole("list", { name: "Average by weekday (steps)" }).textContent).toBe("Mon6,033Sun4,100");
  });
});

describe("MetricAnalyticsPanel figures", () => {
  it("shows a heart rate's extremes once, in its range", () => {
    panel({ ...summaryCase("complete"), metric_type: "heart_rate", unit: "bpm", mean: 72.4, min: 58, max: 110 } as SeriesSummary,
      { metric: "heart_rate", unit: "bpm" });
    expect(lead("72.4 bpm")).toBeTruthy();
    expect(screen.getByText("58–110 bpm")).toBeTruthy();
    expect(screen.queryByText("Lowest")).toBeNull();
    expect(screen.queryByText("Peak")).toBeNull();
  });
});

// 37 °C and 98.6 °F are one reading: a spread divided by either number is a different percentage.
describe("MetricAnalyticsPanel consistency", () => {
  const statistics = (metric_type: MetricType, unit: string) => {
    panel({ ...summaryCase("complete"), metric_type, unit, mean: 37, sd: 0.5 } as SeriesSummary, { metric: metric_type, unit });
    fireEvent.click(screen.getByRole("button", { name: "More statistics" }));
  };

  it.each(["°C", "°F"])("shows a temperature's spread but no CV in %s", (unit) => {
    statistics("temperature", unit);
    expect(screen.getByText("Spread (SD)")).toBeTruthy();
    expect(screen.queryByText(/Consistency \(CV\)/)).toBeNull();
  });

  it("keeps the CV of a weight", () => {
    statistics("weight", "kg");
    expect(screen.getByText("Consistency (CV)")).toBeTruthy();
  });
});

// The adult BMI cut-points never label a known child.
describe("MetricAnalyticsPanel BMI category", () => {
  const bmi = (value: number): SeriesSummary => {
    const s = summaryCase("complete");
    return { ...s, metric_type: "bmi", unit: "kg/m²", latest: { ...s.latest!, value } } as SeriesSummary;
  };

  it("shows the Growth note, not an adult category, for a known child", () => {
    panel(bmi(16), { adultBmiBands: false });
    expect(screen.queryByText("Underweight")).toBeNull();
    expect(screen.queryByText("Category")).toBeNull();
    expect(screen.getByRole("note").textContent).toBe(BMI_CHILD_NOTE);
    expect(screen.queryByRole("link")).toBeNull();
  });

  it("links the note to Growth when the page is reachable", () => {
    const s = bmi(16);
    render(
      <MemoryRouter>
        <MetricAnalyticsPanel summaryState={stateOf(s)} displayUnit={null} metric="bmi" unit="kg/m²"
          cumulative={false} adultBmiBands={false} growthHref="/growth/m1" />
      </MemoryRouter>,
    );
    const link = screen.getByRole("link", { name: BMI_CHILD_NOTE });
    expect(link.getAttribute("href")).toBe("/growth/m1");
  });

  it("keeps the adult category for an adult or an unknown age", () => {
    panel(bmi(16), { adultBmiBands: true });
    expect(screen.getByText("Underweight")).toBeTruthy();
    cleanup();
    panel(bmi(16));
    expect(screen.getByText("Underweight")).toBeTruthy();
    expect(screen.queryByText(BMI_CHILD_NOTE)).toBeNull();
  });
});
