// The glucose body renders the complete server summary only — the primary target is
// the server-resolved policy, consensus bands are a separate literal table selected by unit.
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { scopeFor, summaryCase } from "@/test/measurementSummaryFixtures";
import {
  summaryForScope, SUMMARY_CONSENSUS_BANDS, SUMMARY_SPARSE, SUMMARY_UNAVAILABLE, type SummaryState,
} from "@/lib/measurementSummary";
import type { SeriesSummary } from "@/lib/types";
import { GLUCOSE_AGP_SLOTS, GlucoseAnalyticsBody } from "./GlucoseAnalyticsView";

afterEach(cleanup);

const stateOf = (s: SeriesSummary): SummaryState => summaryForScope(s, scopeFor(s));

describe("GlucoseAnalyticsBody (fed data, no fetch — the share/print/viewer half)", () => {
  it("states the delivered target share, method and estimates", () => {
    render(<GlucoseAnalyticsBody summaryState={stateOf(summaryCase("complete"))} displayUnit="mmol/L" />);
    expect(screen.getByText("Personal target 3.9–10 mmol/L")).toBeTruthy();
    expect(screen.getAllByText("75%").length).toBeGreaterThan(0);
    expect(screen.getByText("6.6%")).toBeTruthy(); // GMI from the response
    expect(screen.getByText("40%")).toBeTruthy(); // population CV
    expect(screen.getByText("Readings")).toBeTruthy();
    expect(screen.getByText(SUMMARY_CONSENSUS_BANDS)).toBeTruthy();
  });

  it("projects the target into the display unit and selects the consensus table by its own unit", () => {
    render(<GlucoseAnalyticsBody summaryState={stateOf(summaryCase("complete"))} displayUnit="mg/dL" />);
    expect(screen.getByText("Personal target 70.3–180.2 mg/dL")).toBeTruthy();
    // The literal mg/dL consensus table (70–180), never 3.9–10 mmol/L converted to 70.3–180.2.
    expect(screen.getByText(SUMMARY_CONSENSUS_BANDS)).toBeTruthy();
    expect(screen.getByText("(70–180 mg/dL)")).toBeTruthy();
    expect(screen.queryByText("(70.3–180.2 mg/dL)")).toBeNull();
  });

  it("drops the AGP and consensus table when compact", () => {
    render(<GlucoseAnalyticsBody summaryState={stateOf(summaryCase("complete"))} displayUnit="mmol/L" compact />);
    expect(screen.queryByText(SUMMARY_CONSENSUS_BANDS)).toBeNull();
    expect(screen.queryByText("Variability")).toBeNull();
    expect(screen.getByText("Avg glucose")).toBeTruthy();
  });

  it("shows no target line or share for a range nobody accepted, and keeps the suggestion off the page", () => {
    for (const name of ["glucose_suggested_only", "glucose_condition_suggested_only", "glucose_high_only"]) {
      const { unmount } = render(<GlucoseAnalyticsBody summaryState={stateOf(summaryCase(name))} displayUnit="mmol/L" />);
      expect(screen.queryByText(/in target/), name).toBeNull();
      expect(screen.queryByText(/target 3\.9/), name).toBeNull();
      expect(screen.queryByText(/General reference|Condition-based target/), name).toBeNull();
      unmount();
    }
  });

  it("withholds estimates and shares outside the full tier", () => {
    render(<GlucoseAnalyticsBody summaryState={stateOf(summaryCase("sparse_urgent"))} displayUnit="mmol/L" />);
    expect(screen.getByText(SUMMARY_SPARSE)).toBeTruthy();
    expect(screen.queryByText("GMI")).toBeNull();
    expect(screen.queryByText(/in target/)).toBeNull();
  });

  it("never renders an unavailable summary as all-clear", () => {
    render(<GlucoseAnalyticsBody summaryState={{ status: "unavailable", message: SUMMARY_UNAVAILABLE }} />);
    expect(screen.getByText(SUMMARY_UNAVAILABLE)).toBeTruthy();
    expect(screen.queryByText("No glucose readings in this range.")).toBeNull();
  });

  it("names excluded readings instead of falling back to drawing points", () => {
    render(<GlucoseAnalyticsBody summaryState={stateOf(summaryCase("excluded_only"))} displayUnit="mmol/L" />);
    expect(screen.getByText(SUMMARY_UNAVAILABLE)).toBeTruthy();
    expect(screen.getByText(/1 excluded from calculations/)).toBeTruthy();
    expect(screen.queryByText("GMI")).toBeNull();
  });

  it("pins the AGP slot count the request uses", () => {
    expect(GLUCOSE_AGP_SLOTS).toBe(48);
  });
});
