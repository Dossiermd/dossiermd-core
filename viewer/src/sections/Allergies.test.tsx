import { cleanup, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { ingest } from "~/data/loader";
import { deliverFixtureArchive, resetArchive } from "~/test/archive";
import { FIXTURES, THEO } from "~/test/fixtures";
import { renderSection, showMember } from "~/test/render";
import { Allergies } from "./Allergies";

beforeEach(() => {
  resetArchive();
  localStorage.clear();
});
afterEach(() => {
  cleanup();
  resetArchive();
});

const show = () => renderSection(<Allergies />, { route: "/allergies" });

describe("allergies", () => {
  it("shows the allergy with its reaction and severity, from the app's own map", () => {
    deliverFixtureArchive();
    show();
    expect(screen.getByText("Penicillin")).toBeTruthy();
    expect(screen.getByText("Moderate")).toBeTruthy();
    expect(screen.getByText(/Reaction: Hives/)).toBeTruthy();
  });

  it("leaves everything that isn't an allergy or intolerance out", () => {
    deliverFixtureArchive();
    show();
    expect(screen.queryByText("Asthma")).toBeNull();
  });

  it("says so plainly when the archive holds none", () => {
    deliverFixtureArchive({}, ["records"]);
    show();
    expect(screen.getByText("No allergies in this archive")).toBeTruthy();
  });

  it("shows only the selected person's", () => {
    deliverFixtureArchive();
    showMember(THEO);
    show();
    expect(screen.getByText("No allergies in this archive")).toBeTruthy();
  });

  it.each([
    ["year", 2015, false, "2015"],
    ["year", 2015, true, "Around 2015"],
    ["unknown", null, false, "Date unknown"],
  ] as const)("shows an allergy's %s/%s/%s date", (precision, year, approximate, label) => {
    deliverFixtureArchive();
    const base = FIXTURES.records.find(row => row.record_type === "allergy")!;
    ingest(["records", 0, { rows: [{ ...base, title: "Precision allergy", occurred_on: null,
      date_precision: precision, occurred_year: year, occurred_on_approximate: approximate }] }]);
    show();
    expect(screen.getByText("Precision allergy")).toBeTruthy();
    expect(screen.getByText(new RegExp(label))).toBeTruthy();
    expect(screen.queryByText(/2015-01-01/)).toBeNull();
  });

  it("shows the archive's own year and unknown allergies", () => {
    deliverFixtureArchive();
    show();
    for (const title of ["Year allergy", "Approximate-year allergy", "Unknown-date allergy"]) {
      expect(screen.getByText(title)).toBeTruthy();
    }
    expect(screen.getByText(/Around 2015/)).toBeTruthy();
    expect(screen.getByText(/Date unknown/)).toBeTruthy();
  });
});
