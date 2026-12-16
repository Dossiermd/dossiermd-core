import { cleanup, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { deliverFixtureArchive, resetArchive } from "~/test/archive";
import { THEO } from "~/test/fixtures";
import { renderSection, showMember } from "~/test/render";
import { Treatments } from "./Treatments";

beforeEach(() => {
  resetArchive();
  localStorage.clear();
});
afterEach(() => {
  cleanup();
  resetArchive();
});

const show = () => renderSection(<Treatments />, { route: "/treatments" });

describe("treatments", () => {
  it("reports the cycle day AS OF THE EXPORT, not as of today", () => {
    deliverFixtureArchive();
    show();
    // Started 2026-06-01 on 21-day cycles; the archive was exported 2026-07-21 — 50 days
    // in, which is C3D9. That number must never move again.
    expect(screen.getByText("C3D9")).toBeTruthy();
    expect(screen.getByText(/Where this regimen stood on/)).toBeTruthy();
  });

  it("lays out the planned cycles with the one it was in marked", () => {
    deliverFixtureArchive();
    show();
    expect(screen.getByText("Allergy immunotherapy")).toBeTruthy();
    expect(screen.getByText("Day 9 at export")).toBeTruthy();
    // Scoped to THIS regimen's own table: the archive holds more than one course, and
    // counting "Done" across the whole page measures the fixture rather than the layout.
    const table = screen
      .getByRole("heading", { name: "Allergy immunotherapy" })
      .closest("section")!
      .querySelector("table")!;
    const cell = (text: string) =>
      [...table.querySelectorAll("td")].filter((td) => td.textContent === text);
    expect(cell("Done")).toHaveLength(2);
    expect(cell("Not reached")).toHaveLength(3);
  });

  it("keeps a Tier-2 regimen visible in the archive but out of its report", () => {
    // An archive is the owner's own copy, so it CARRIES a "Keep private" regimen — the
    // opt-out is about egress, not about hiding data from its owner. The filter belongs on
    // the report path (`~/data/report`), which the e2e asserts in a real browser.
    deliverFixtureArchive();
    show();
    expect(screen.getByText("Private regimen")).toBeTruthy();
  });

  it("says so plainly when the archive holds none", () => {
    deliverFixtureArchive({}, ["treatment_cycles"]);
    show();
    expect(screen.getByText("No treatments in this archive")).toBeTruthy();
  });

  it("shows only the selected person's", () => {
    deliverFixtureArchive();
    showMember(THEO);
    show();
    expect(screen.getByText("No treatments in this archive")).toBeTruthy();
  });
});
