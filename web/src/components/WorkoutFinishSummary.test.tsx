import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { WorkoutFinishSummary } from "./WorkoutFinishSummary";

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

it("keeps retrospective seconds in the finish summary", () => {
  render(<WorkoutFinishSummary exercises={[]} live={false} startedAtMs={null}
    durationMin={32.5} unitSystem="metric" saving={false}
    onBack={() => {}} onDone={() => {}} />);
  expect(screen.getByText("32m 30s")).toBeTruthy();
});

it("keeps live elapsed seconds in the finish summary", () => {
  vi.spyOn(Date, "now").mockReturnValue(1950250);
  render(<WorkoutFinishSummary exercises={[]} live startedAtMs={0}
    durationMin={null} unitSystem="metric" saving={false}
    onBack={() => {}} onDone={() => {}} />);
  expect(screen.getByText("32m 30s")).toBeTruthy();
});
