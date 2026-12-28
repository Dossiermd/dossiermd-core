import { cleanup, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { deliverFixtureArchive, resetArchive } from "~/test/archive";
import { FIXTURES, THEO } from "~/test/fixtures";
import { renderSection, showMember } from "~/test/render";
import { Assessments, toPoints } from "./Assessments";

beforeEach(() => {
  resetArchive();
  localStorage.clear();
});
afterEach(() => {
  cleanup();
  resetArchive();
});

const show = () => renderSection(<Assessments />, { route: "/assessments" });

describe("assessments", () => {
  it("groups by instrument, with the score and the band recorded at the time", () => {
    deliverFixtureArchive();
    show();
    expect(screen.getByRole("heading", { name: "PHQ9" })).toBeTruthy();
    // Newest sitting leads: 3/27, and it is the flagged one.
    expect(screen.getByText(/Most recent:/).textContent).toContain("3 / 27");
    expect(screen.getAllByText("Mild depressive symptoms").length).toBeGreaterThan(0);
    expect(screen.getAllByText("low").length).toBeGreaterThan(0);
  });

  it("carries the item-level risk flag into the archive", () => {
    // The flag is stored WITH the sitting, so a reader
    // opening this file years later sees why a 3/27 mattered — not a bare lowest-band score.
    deliverFixtureArchive();
    show();
    expect(screen.getByText("You mentioned thoughts of self-harm")).toBeTruthy();
    expect(screen.getByText(/whatever the total score says/)).toBeTruthy();
    // The severity shown is the ESCALATED one, not the band's "none".
    expect(screen.getAllByText("high").length).toBeGreaterThan(0);
  });

  it("points at emergency help rather than a crisis table it cannot carry", () => {
    // The country-keyed crisis lines are Tier-0 reference data, not exported — they would
    // be stale by the time an archive is read. The offline surface says the true thing.
    deliverFixtureArchive();
    show();
    expect(screen.getByText(/local emergency number/i)).toBeTruthy();
  });

  it("charts the sittings once there are two", () => {
    deliverFixtureArchive();
    show();
    expect(screen.getByText("PHQ9 score over time")).toBeTruthy();
    // Named from the archive's own key, not mangled by the custom-metric humaniser.
    expect(screen.queryByText("Phq 9")).toBeNull();
  });

  it("ends the chart on the last recorded of two sittings from one day", () => {
    const [sitting] = FIXTURES.assessments;
    // The archive lists the newest first, also within a day.
    const rows = [20, 5].map((score, i) => ({ ...sitting, id: `same-day-${i}`, score }));
    expect(toPoints(rows).map((p) => p.value)).toEqual([5, 20]);
  });

  it("says so plainly when the archive holds none", () => {
    deliverFixtureArchive({}, ["assessments"]);
    show();
    expect(screen.getByText("No assessments in this archive")).toBeTruthy();
  });

  it("shows only the selected person's", () => {
    deliverFixtureArchive();
    showMember(THEO);
    show();
    expect(screen.getByText("No assessments in this archive")).toBeTruthy();
  });
});
