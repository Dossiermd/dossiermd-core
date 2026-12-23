import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { clearUserFormatPreferences, setUserFormatPreferences } from "@/lib/utils";
import { ResumeWorkoutBanner, type WorkoutDraft } from "./LiveWorkoutShell";

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-06-22T12:00:00Z"));
});
afterEach(() => { cleanup(); clearUserFormatPreferences(); vi.useRealTimers(); });

it("updates the workout resume clock from account policy independently of the device", () => {
  setUserFormatPreferences({ country: "GB", timezone: "UTC" }, { locale: "en-US", timezone: "America/New_York" });
  const draft: WorkoutDraft = {
    familyId: "f1", memberId: "m1", loggedOn: "2026-06-22", startedAtMs: Date.parse("2026-06-22T08:05:00Z"),
    activity: "running", title: "Run", notes: "", studio: "", instructor: "", exercises: [], routineId: null, savedAt: Date.now(),
  };
  const view = render(<ResumeWorkoutBanner draft={draft} onResume={vi.fn()} onDiscard={vi.fn()} />);
  expect(screen.getByText("started 22/06/2026 08:05")).toBeTruthy();
  act(() => setUserFormatPreferences({ country: "US", timezone: "UTC" }, { locale: "en-GB", timezone: "Asia/Kathmandu" }));
  expect(screen.getByText("started 06/22/2026 8:05 AM")).toBeTruthy();
  view.rerender(<ResumeWorkoutBanner draft={{ ...draft, startedAtMs: null }} onResume={vi.fn()} onDiscard={vi.fn()} />);
  expect(screen.queryByText(/started /)).toBeNull();
  view.rerender(<ResumeWorkoutBanner draft={{ ...draft, startedAtMs: NaN }} onResume={vi.fn()} onDiscard={vi.fn()} />);
  expect(screen.getByText("started Date unavailable")).toBeTruthy();
});
