import { cleanup, fireEvent, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { deliverFixtureArchive, resetArchive } from "~/test/archive";
import { FIXTURE_MANIFEST, MAYA, THEO } from "~/test/fixtures";
import { expectNoAxeViolations } from "~/test/axe";
import { renderSection, showMember } from "~/test/render";
import { Nutrition } from "./Nutrition";

beforeEach(() => {
  resetArchive();
  localStorage.clear();
});
afterEach(() => {
  cleanup();
  resetArchive();
});

const show = () => renderSection(<Nutrition />, { route: "/nutrition" });

describe("nutrition", () => {
  it("totals a day against the person's targets", () => {
    deliverFixtureArchive();
    show();
    // 320 + 480 kcal against a 2,100 target.
    expect(screen.getByRole("button", { name: /800 \/ 2,100 kcal/ })).toBeTruthy();
    expect(screen.getByText("49 / 130 g")).toBeTruthy();
  });

  it("opens a day into its meals, with each food as eaten", () => {
    deliverFixtureArchive();
    show();
    fireEvent.click(screen.getByRole("button", { name: /800 \/ 2,100 kcal/ }));
    expect(screen.getByRole("heading", { name: "Breakfast" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Lunch" })).toBeTruthy();
    // The porridge is both a diary entry and a saved meal; the diary row carries its serving.
    const row = screen.getByText("Chicken salad").closest("tr");
    expect(row?.textContent).toContain("1 plate");
    expect(row?.textContent).toContain("480");
  });

  it("resolves the reference intakes the goal names, and marks what was set by hand", () => {
    deliverFixtureArchive();
    show();
    expect(screen.getByRole("heading", { name: "Daily targets" })).toBeTruthy();
    // The fixture goal overrides iron to 18 mg on top of the EU preset.
    const iron = screen.getByText("Iron").closest("tr");
    expect(iron?.textContent).toContain("18 mg");
    expect(iron?.textContent).toContain("Set by you");
  });

  it("lists the saved meals", () => {
    deliverFixtureArchive();
    show();
    expect(screen.getByRole("heading", { name: "Saved meals" })).toBeTruthy();
    expect(screen.getByText("60 g oats, 200 ml milk, a handful of berries")).toBeTruthy();
  });

  it("says so plainly when the archive holds none", () => {
    deliverFixtureArchive({}, ["food_entries"]);
    show();
    expect(screen.getByText("No food diary in this archive")).toBeTruthy();
  });

  it("shows only the selected person's days", () => {
    deliverFixtureArchive();
    showMember(THEO);
    show();
    // Theo's single snack, not Maya's two meals — and against the REFERENCE intakes, since
    // no goal of his own is in the archive.
    const day = screen.getByRole("button", { name: /kcal/ });
    expect(day.textContent).toContain("95 / ");
    expect(day.textContent).toContain("1 item");
    expect(screen.queryByText(/800/)).toBeNull();
  });

  it("marks an estimated row and says how much of the day was guessed", () => {
    deliverFixtureArchive();
    show();
    // The estimated plate is its own day: 480 of 480 kcal are estimated.
    const day = screen.getByRole("button", { name: /480 \/ 2,100 kcal/ });
    // The share sits beside the day's macro bars, not inside the toggle button.
    expect(screen.getByText("~100% of these calories are estimated")).toBeTruthy();
    fireEvent.click(day);
    const row = screen.getByText("Chicken salad bowl").closest("tr");
    expect(row?.textContent).toContain("Approx");
    // The chip's accessible name carries the whole provenance sentence, not just "Approx".
    expect(
      screen.getByLabelText("Approximate — estimated from a photo"),
    ).toBeTruthy();
    // The plate rides the archive as a relative path, resolved like a member photo.
    const img = screen.getByAltText("Photo of Chicken salad bowl") as HTMLImageElement;
    expect(img.getAttribute("src")).toBe(
      "meal-photos/maya-rivera/aa000000-0000-4000-8000-0000000000f1.jpg",
    );
  });

  it("does not double-scale a quantity — the stored nutrients are already as eaten", () => {
    // Regression: `asEaten` used to multiply the payload by `quantity` a SECOND time, so
    // every archived row with quantity != 1 read high. This row is 1.5 × but stores 480 kcal.
    deliverFixtureArchive();
    show();
    const day = screen.getByRole("button", { name: /480 \/ 2,100 kcal/ });
    expect(day.textContent).not.toContain("720");
    fireEvent.click(day);
    const row = screen.getByText("Chicken salad bowl").closest("tr");
    expect(row?.textContent).toContain("480");
    expect(row?.textContent).toContain("1.5 bowl");
  });

  it("has no accessibility violations", async () => {
    deliverFixtureArchive();
    const { container } = show();
    await expectNoAxeViolations(container);
  });
});

// The archive's diary against the reference it was exported with —
// food only, one person, not assessed until an explicit adult choice.
describe("nutrition reference upper limits", () => {
  it("is food-only, not assessed by default, and compares after an explicit adult choice", () => {
    deliverFixtureArchive();
    showMember(MAYA);
    show();
    expect(screen.getByText("Recorded intake · Food only")).toBeTruthy();
    expect(screen.getByText("Supplement intake is not included in this view.")).toBeTruthy();
    expect(screen.getByText("Upper limit not assessed for this person")).toBeTruthy();
    expect(screen.queryByText(/Estimated from recorded doses and current label/)).toBeNull();
    // Maya's birth year (1988) is an unambiguous adult age on her diary days.
    fireEvent.click(screen.getByRole("button", { name: "Upper-limit reference" }));
    const adult = screen.getByRole("radio", { name: "Compare with general adult (19+) reference" }) as HTMLInputElement;
    expect(adult.disabled).toBe(false);
    fireEvent.click(adult);
    expect(screen.getByText("Compared with the general adult (19+) reference.")).toBeTruthy();
    // Her iron (2.4 mg/day) is far below 45 mg: no exception is shown.
    expect(screen.queryByText(/Above the reference upper limit —/)).toBeNull();
  });

  it("asks for one person instead of assessing a household", () => {
    deliverFixtureArchive();
    showMember(null);
    show();
    expect(screen.getByText("Choose one person to compare reference intakes.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Upper-limit reference" })).toBeNull();
  });

  it("says the reference is unavailable when the archive has none, never borrowing this build's", () => {
    deliverFixtureArchive({ manifest: { ...FIXTURE_MANIFEST, nutrient_reference: undefined } });
    showMember(MAYA);
    show();
    expect(screen.getByText("Upper-limit reference unavailable in this archive")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Upper-limit reference" })).toBeNull();
  });

  it("assesses age on the diary's own days, never the reader's clock", () => {
    // Theo (born 2019-06-01) is a child on his 2026 diary days. Read in 2045 he would be an
    // adult; the comparison must still be refused because the archive's days decide.
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2045-01-01T12:00:00Z"));
    try {
      deliverFixtureArchive();
      showMember(THEO);
      show();
      fireEvent.click(screen.getByRole("button", { name: "Upper-limit reference" }));
      const adult = screen.getByRole("radio", { name: "Compare with general adult (19+) reference" }) as HTMLInputElement;
      expect(adult.disabled).toBe(true);
    } finally {
      vi.useRealTimers();
    }
  });

  it("keeps food totals unchanged and never estimates doses when the intake shard is missing", () => {
    deliverFixtureArchive({}, ["supplement_intakes"]);
    showMember(MAYA);
    show();
    expect(screen.getByText("Recorded intake · Food only")).toBeTruthy();
    expect(screen.queryByText(/Estimated from recorded doses and current label/)).toBeNull();
    expect(screen.queryByText(/could not be quantified/)).toBeNull();
    // The same 800 kcal day as with the shard present.
    expect(screen.getByRole("button", { name: /800 \/ 2,100 kcal/ })).toBeTruthy();
  });

  it("never sums two people's diets into one day in the household view", () => {
    deliverFixtureArchive();
    showMember(null);
    show();
    // Maya's 800 kcal and Theo's 95 kcal on 20 July stay two separate days.
    expect(screen.getAllByRole("button", { name: /800 \/ /}).length).toBe(1);
    expect(screen.getAllByRole("button", { name: /95 \/ /}).length).toBe(1);
    expect(screen.queryByRole("button", { name: /895/ })).toBeNull();
    // One person's targets are never shown as the household's.
    expect(screen.queryByRole("heading", { name: "Daily targets" })).toBeNull();
  });
});
