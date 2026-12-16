import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { AssessmentsListView, EpisodesListView, MedicationsListView } from "./RichTileViews";

afterEach(cleanup);

describe("rich list views (fed rows — share page, print, viewer)", () => {
  it("shows only the episode kinds the tile names", () => {
    render(
      <EpisodesListView
        kinds={["migraine"]}
        episodes={[
          { id: "a", kind: "migraine", started_at: "2026-09-01T08:00:00Z", severity: 7 },
          { id: "b", kind: "asthma_attack", started_at: "2026-09-02T08:00:00Z", severity: null },
        ] as never}
      />,
    );
    expect(screen.getByText("Migraine")).toBeTruthy();
    expect(screen.getByText(/severity 7\/10/)).toBeTruthy();
    expect(screen.queryByText("Asthma attack")).toBeNull();
  });

  it("filters assessments to the tile's questionnaire", () => {
    render(
      <AssessmentsListView
        questionnaireKey="phq9"
        assessments={[
          { id: "1", questionnaire_key: "phq9", score: 8, max_score: 27, taken_on: "2026-09-01", severity: "mild", interpretation: "Mild" },
          { id: "2", questionnaire_key: "gad7", score: 3, max_score: 21, taken_on: "2026-09-01", severity: null, interpretation: null },
        ] as never}
      />,
    );
    expect(screen.getByText("PHQ9 — 8/27")).toBeTruthy();
    expect(screen.queryByText(/GAD7/)).toBeNull();
  });

  it("describes a medication's schedule, falling back to its frequency label", () => {
    render(
      <MedicationsListView
        items={[{ id: "m1", name: "Metformin", dose: 500, dose_unit: "mg", frequency: "twice_daily", schedule: null, started_on: "2026-01-01", reminder_times: [] }] as never}
      />,
    );
    expect(screen.getByText("Metformin")).toBeTruthy();
    expect(screen.getByText(/500 mg/)).toBeTruthy();
  });

  it("says so when there is nothing to list", () => {
    render(<MedicationsListView items={[]} />);
    expect(screen.getByText("No current medications.")).toBeTruthy();
  });
});
