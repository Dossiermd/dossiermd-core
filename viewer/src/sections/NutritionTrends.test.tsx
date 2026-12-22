import { act, cleanup, fireEvent, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { setDatasetState } from "~/data/store";
import { deliverFixtureArchive, resetArchive } from "~/test/archive";
import { THEO } from "~/test/fixtures";
import { expectNoAxeViolations } from "~/test/axe";
import { renderSection, showMember } from "~/test/render";
import { NutritionTrends } from "./Nutrition";

beforeEach(() => {
  resetArchive();
  localStorage.clear();
});
afterEach(() => {
  cleanup();
  resetArchive();
});

const show = () => renderSection(<NutritionTrends />, { route: "/nutrition/trends" });

describe("nutrition trends", () => {
  it("averages over the default 30-day window, anchored on the diary's own last entry", () => {
    deliverFixtureArchive();
    show();
    // Maya logged 2026-07-01 (480 kcal) and 2026-07-20 (320 + 480 kcal) — 2 of 30 days, and
    // neither day lands within 10% of the 2,100 kcal target.
    expect(screen.getByText("Logged 2 of 30 days · 0 within calorie target")).toBeTruthy();
    // (800 + 480) / 2 = 640 kcal; (49 + 22) / 2 = 35.5 g protein, rounded to 36 g.
    expect(screen.getByText("640 kcal")).toBeTruthy();
    expect(screen.getByText("36 g")).toBeTruthy();
  });

  it("shrinks the window when a shorter one is picked", () => {
    deliverFixtureArchive();
    show();
    fireEvent.click(screen.getByRole("tab", { name: "7 days" }));
    // 2026-07-01 falls outside a 7-day window ending on 2026-07-20 — only that day counts.
    expect(screen.getByText("Logged 1 of 7 days · 0 within calorie target")).toBeTruthy();
  });

  it("titles both axes of the trend chart and switches the plotted macro", () => {
    deliverFixtureArchive();
    show();
    expect(screen.getByText("Calories (kcal)")).toBeTruthy();
    expect(screen.getByText("Date")).toBeTruthy();
    fireEvent.click(screen.getByRole("tab", { name: "Protein" }));
    expect(screen.getByText("Protein (g)")).toBeTruthy();
  });

  it("surfaces the tracked nutrients running short, from food alone", () => {
    deliverFixtureArchive();
    show();
    expect(screen.getByRole("heading", { name: "Where to find it" })).toBeTruthy();
    // Iron (2.4 of an 18 mg goal-set target) and fiber (7 of a 25 mg EU reference) are the
    // only two GOAL nutrients this diary ever declares a non-zero amount for; every other
    // tracked micro is "untracked" (never logged), not "low", and limit nutrients (sodium…)
    // never appear here at all.
    expect(screen.getByText(/Iron/).closest("span")?.textContent).toContain("15.6 mg to go");
    expect(screen.getByText(/Fiber/).closest("span")?.textContent).toContain("18 g to go");
    // The omission is explained, not silent.
    expect(
      screen.getByText(/doesn.t carry the food catalog.*that lookup only works in the live app/),
    ).toBeTruthy();
  });

  it("shows only the selected person's diary", () => {
    deliverFixtureArchive();
    showMember(THEO);
    show();
    // Theo's single 95 kcal snack, against the reference intake (he has no goal of his own).
    expect(screen.getByText("Logged 1 of 30 days · 0 within calorie target")).toBeTruthy();
    expect(screen.getByText("95 kcal")).toBeTruthy();
  });

  it("never adds several people's food together under Everyone", () => {
    deliverFixtureArchive();
    showMember(null);
    show();
    // Maya and Theo both logged food on 2026-07-20: a blended day would read 895 kcal.
    expect(screen.getByText("Choose one person")).toBeTruthy();
    expect(screen.queryByText(/Avg calories|within calorie target/)).toBeNull();
    expect(screen.queryByRole("heading", { name: "Trend" })).toBeNull();
    expect(screen.queryByRole("img")).toBeNull();
  });

  it("never asks for a person when the list of people can't be read", () => {
    deliverFixtureArchive({}, ["members"]);
    show();
    act(() => setDatasetState("members", { status: "error", rows: [] }));
    expect(screen.queryByText("Choose one person")).toBeNull();
    expect(screen.getByText("Couldn’t read part of this archive")).toBeTruthy();
  });

  it("says so plainly when the archive holds no food diary", () => {
    deliverFixtureArchive({}, ["food_entries"]);
    show();
    expect(screen.getByText("No food diary in this archive")).toBeTruthy();
  });

  it("has no accessibility violations", async () => {
    deliverFixtureArchive();
    const { container } = show();
    await expectNoAxeViolations(container);
  });
});
