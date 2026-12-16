import { cleanup, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { deliverFixtureArchive, fixtureBoot, resetArchive } from "~/test/archive";
import { FIXTURES, THEO } from "~/test/fixtures";
import { ingest } from "~/data/loader";
import { renderSection, showMember } from "~/test/render";
import { Cycle } from "./Cycle";

beforeEach(() => {
  resetArchive();
  localStorage.clear();
});
afterEach(() => {
  cleanup();
  resetArchive();
});

const show = () => renderSection(<Cycle />, { route: "/cycle" });

describe("the cycle page", () => {
  it("shows intimacy for someone who has no period data", () => {
    ingest(["boot", 0, fixtureBoot()]);
    ingest(["members", 0, { rows: FIXTURES.members }]);
    ingest(["cycle_logs", 0, { rows: [{
      id: "intimacy-only", member_id: THEO, logged_on: "2026-07-01",
      sexual_activity: "protected", symptoms: [],
    }] }]);
    showMember(THEO);
    show();
    expect(screen.getByRole("columnheader", { name: "Intimacy" })).toBeTruthy();
    expect(screen.getByText("Protected")).toBeTruthy();
    expect(screen.queryByText("No cycle days in this archive")).toBeNull();
  });
  it("averages the logged cycles with the app's own maths", () => {
    deliverFixtureArchive();
    show();
    // Two period starts, 2026-06-03 → 2026-07-01: a 28-day cycle, 5 days of bleeding.
    expect(screen.getByText("28 d")).toBeTruthy();
    expect(screen.getByText("5 d")).toBeTruthy();
    expect(screen.getByText("Days logged").closest("div")?.textContent).toContain("10");
  });

  it("dates its predictions from the export, and says so", () => {
    deliverFixtureArchive();
    show();
    expect(screen.getByText(/Last period started/)).toBeTruthy();
    expect(screen.getByText(/an archive has no today/)).toBeTruthy();
  });

  it("opens the calendar on the month the data ends in", () => {
    deliverFixtureArchive();
    show();
    // The last period start is 2026-07-01, not whatever month the reader opens this in.
    expect(screen.getByRole("button", { name: /July 2026.*jump to a month/ })).toBeTruthy();
  });
  it("offers one keyboard date target and names phase and flow in the read-only grid", () => {
    deliverFixtureArchive(); show();
    const grid = screen.getByRole("grid");
    expect(within(grid).getAllByRole("row")).toHaveLength(6);
    expect(within(grid).getAllByRole("button").filter(b => b.tabIndex === 0)).toHaveLength(1);
    expect(within(grid).getAllByRole("button", {name:/period/}).length).toBeGreaterThan(0);
    expect(grid.querySelector("button button")).toBeNull();
  });

  it("tints and NAMES the marked days, so the calendar isn't colour-only", () => {
    deliverFixtureArchive();
    show();
    expect(screen.getAllByText("period").length).toBeGreaterThan(1);
    expect(screen.getAllByText("fertile window").length).toBeGreaterThan(1);
  });

  it("says so plainly when the archive holds none", () => {
    deliverFixtureArchive({}, ["cycle_logs"]);
    show();
    expect(screen.getByText("No cycle days in this archive")).toBeTruthy();
  });

  it("shows only the selected person's", () => {
    deliverFixtureArchive();
    showMember(THEO);
    show();
    expect(screen.getByText("No cycle days in this archive")).toBeTruthy();
  });
});
