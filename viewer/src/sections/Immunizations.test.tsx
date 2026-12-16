import { cleanup, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { deliverFixtureArchive, resetArchive } from "~/test/archive";
import { MAYA, THEO } from "~/test/fixtures";
import { renderSection, showMember } from "~/test/render";
import { Immunizations } from "./Immunizations";

beforeEach(() => {
  resetArchive();
  localStorage.clear();
});
afterEach(() => {
  cleanup();
  resetArchive();
});

const show = () => renderSection(<Immunizations />, { route: "/immunizations" });

describe("immunisations", () => {
  it("names each vaccine from the bundled catalog, with its batch", () => {
    deliverFixtureArchive();
    showMember(THEO);
    show();
    expect(screen.getAllByText("MMR (measles, mumps, rubella)").length).toBeGreaterThan(0);
    expect(screen.getByText("MM-2291 · left arm")).toBeTruthy();
  });

  it("resolves the routine schedule against the child's age AT THE EXPORT", () => {
    deliverFixtureArchive();
    showMember(THEO);
    show();
    expect(screen.getByRole("heading", { name: "Routine schedule" })).toBeTruthy();
    // Born 2019-06-01, exported 2026-07-21 — 85 months old. The doses whose routine window is
    // still open for him (Hep B, polio, MMR, varicella, Hep A, flu) read overdue, and the one
    // MMR he had is credited to ITS OWN dose number.
    expect(screen.getAllByText("Given").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Overdue").length).toBeGreaterThan(0);
    expect(screen.getByText(/as of 21\/07\/2026/)).toBeTruthy();
  });

  it("drops the series whose window closed years ago rather than calling them overdue", () => {
    // Rotavirus is never given past ~8 months, so it is not a gap in an
    // 85-month-old's record and must not appear in the routine-schedule table at all.
    deliverFixtureArchive();
    showMember(THEO);
    show();
    expect(screen.queryByText("Rotavirus")).toBeNull();
    expect(screen.queryByText("Hib (Haemophilus influenzae b)")).toBeNull();
    // A vaccine whose window IS still open is unaffected.
    expect(screen.getAllByText("Polio (IPV)").length).toBeGreaterThan(0);
  });

  it("counts the records it holds, not only the ones the catalog could credit", () => {
    deliverFixtureArchive();
    showMember(THEO);
    show();
    expect(screen.getByText(/1 recorded · 1 credited against the catalog/)).toBeTruthy();
  });

  it("says what it cannot work out without a full date of birth", () => {
    deliverFixtureArchive();
    showMember(MAYA);
    show();
    expect(screen.getByText(/records no full date of birth for Maya Rivera/)).toBeTruthy();
  });

  it("says so plainly when the archive holds none", () => {
    deliverFixtureArchive({}, ["immunizations"]);
    show();
    expect(screen.getByText("No vaccinations in this archive")).toBeTruthy();
  });

  it("shows only the selected person's", () => {
    deliverFixtureArchive();
    showMember(THEO);
    show();
    expect(screen.queryByText("Pharmacy Bahnhof")).toBeNull();
  });
});
