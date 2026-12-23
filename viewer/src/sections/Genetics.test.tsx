import { cleanup, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { deliverFixtureArchive, resetArchive } from "~/test/archive";
import { THEO } from "~/test/fixtures";
import { renderSection, showMember } from "~/test/render";
import { Genetics } from "./Genetics";

beforeEach(() => {
  resetArchive();
  localStorage.clear();
});
afterEach(() => {
  cleanup();
  resetArchive();
});

const show = () => renderSection(<Genetics />, { route: "/genetics" });

describe("genetics", () => {
  it("shows the variant, its classification and where it was tested", () => {
    deliverFixtureArchive();
    show();
    expect(screen.getByText("BRCA2")).toBeTruthy();
    expect(screen.getByText("c.5946delT")).toBeTruthy();
    expect(screen.getByText("pathogenic")).toBeTruthy();
    expect(screen.getByText(/Zurich Genetics/)).toBeTruthy();
  });

  it("tones a pathogenic classification as concern, per the app's own map", () => {
    deliverFixtureArchive();
    show();
    expect(screen.getByText("pathogenic").className).toContain("text-destructive");
  });

  it("says it is a record of a report, not a reading of one", () => {
    deliverFixtureArchive();
    show();
    expect(screen.getByText(/not an interpretation of it/)).toBeTruthy();
  });

  it("says so plainly when the archive holds none", () => {
    deliverFixtureArchive({}, ["genetic_variants"]);
    show();
    expect(screen.getByText("No genetic variants in this archive")).toBeTruthy();
  });

  it("shows only the selected person's", () => {
    deliverFixtureArchive();
    showMember(THEO);
    show();
    expect(screen.getByText("No genetic variants in this archive")).toBeTruthy();
  });
});
