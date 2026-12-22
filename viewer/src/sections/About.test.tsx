import { cleanup, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { COVERAGE } from "~/coverage";
import { deliverFixtureArchive, fixtureBoot, resetArchive } from "~/test/archive";
import { renderSection } from "~/test/render";
import { About } from "./About";

beforeEach(() => {
  resetArchive();
  localStorage.clear();
});
afterEach(() => {
  cleanup();
  resetArchive();
});

const show = () => renderSection(<About />, { route: "/about" });

describe("about this archive", () => {
  it("says where it came from, in the manifest's own words", () => {
    deliverFixtureArchive();
    show();
    expect(screen.getByText("dossiermd.archive.v2")).toBeTruthy();
    expect(screen.getByText(/Rivera \(00000000-0000-4000-8000-0000000000f1\)/)).toBeTruthy();
    expect(screen.getByText(/1 \(this viewer speaks 1\)/)).toBeTruthy();
  });

  it("explains what each folder holds, from the archive's own layout", () => {
    deliverFixtureArchive();
    show();
    // `data/` is named in the opening paragraph too, so the layout row is found by its
    // description.
    expect(screen.getAllByText("data/").length).toBeGreaterThan(1);
    expect(
      screen.getByText(/Structured data, one JSON file per resource type/).closest("tr")
        ?.textContent,
    ).toContain("data/");
  });

  it("insists the data outlives the viewer", () => {
    deliverFixtureArchive();
    show();
    expect(screen.getByText(/Your data lives in the folders, not in this viewer\./)).toBeTruthy();
    expect(screen.getByText(/lose nothing/)).toBeTruthy();
  });

  it("answers, per resource, whether this build shows it", () => {
    deliverFixtureArchive();
    show();
    const records = screen.getByText("Records").closest("tr");
    expect(records?.textContent).toContain("Yes");
    // This build renders every archive dataset, so nothing may read as unshown.
    expect(COVERAGE.datasets_excluded).toEqual({});
    expect(screen.queryByText(/Not on any page/)).toBeNull();
  });

  it("names the sections the export-time snapshot switched off", () => {
    deliverFixtureArchive();
    show();
    // The fixture snapshot hides travel + insurance and switches cycle off.
    expect(screen.getByText(/3 sections were switched off/)).toBeTruthy();
    expect(screen.getByText(/cycle, insurance, travel/)).toBeTruthy();
  });

  it("lists what the app has and this viewer never will", () => {
    deliverFixtureArchive();
    show();
    expect(screen.getByText("/assistant")).toBeTruthy();
    expect(screen.getByText(/requires the live AI backend/)).toBeTruthy();
  });
});

it("names device formatting when no legacy context was captured", () => {
  deliverFixtureArchive({ viewer_context: null });
  show();
  expect(screen.getByText("Using this device's date and time format")).toBeTruthy();
});

it("names the owner's format when a CLI archive carries one", () => {
  const manifest = { ...fixtureBoot().manifest, viewer_context: null,
    display_format: { country: "GB", timezone: "Europe/London" } };
  deliverFixtureArchive({ viewer_context: null, manifest });
  show();
  expect(screen.getByText("Using the family owner's date and time format")).toBeTruthy();
  expect(screen.getByText("Europe/London")).toBeTruthy();
});
