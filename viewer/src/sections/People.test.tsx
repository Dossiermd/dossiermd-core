/**
 * People and the person page.
 *
 * Two rules worth pinning: solo declutter (a one-seat unit has no people to manage, so the
 * page steps aside) and the record grouping, which is shared with the physician report and
 * must therefore stay the SAME grouping.
 */
import { cleanup, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import type { ViewerContext } from "~/data/contract";
import { ingest } from "~/data/loader";
import { deliverFixtureArchive, fixtureBoot, resetArchive } from "~/test/archive";
import { FIXTURES, MAYA, THEO } from "~/test/fixtures";
import { renderSection } from "~/test/render";
import { Overview } from "./Overview";
import { memberSummary, People } from "./People";
import { Person } from "./Person";

const FIXTURE_CONTEXT = fixtureBoot().viewer_context as ViewerContext;

beforeEach(() => {
  resetArchive();
  localStorage.clear();
});
afterEach(() => {
  cleanup();
  resetArchive();
});

function showPerson(id: string) {
  return renderSection(<Person />, { route: `/person/${id}`, path: "/person/:id" });
}

describe("the people page", () => {
  it("cards everyone in the archive with what it holds about them", () => {
    deliverFixtureArchive();
    renderSection(<People />, { route: "/people" });
    // Scoped to the card grid: the tree below carries a link per person too.
    const cards = within(screen.getByRole("region", { name: "Everyone in this archive" }));
    const maya = cards.getByRole("link", { name: /Maya Rivera/ });
    expect(maya.getAttribute("href")).toBe(`/person/${MAYA}`);
    expect(maya.textContent).toContain("40 readings");
    expect(cards.getByRole("link", { name: /Theo Rivera/ }).textContent).toContain("Son");
  });

  it("draws the tree the archive's relationships describe", () => {
    deliverFixtureArchive();
    renderSection(<People />, { route: "/people" });
    expect(screen.getByRole("img", { name: "Family tree diagram" })).toBeTruthy();
    // A node links at THIS app's person route, not the SPA's.
    expect(
      screen.getAllByRole("link", { name: /Theo Rivera/ }).map((a) => a.getAttribute("href")),
    ).toContain(`/person/${THEO}`);
  });

  it("steps aside for a one-seat, one-person unit", () => {
    deliverFixtureArchive({
      viewer_context: {
        ...FIXTURE_CONTEXT,
        usage: { members_used: 1, member_seats: 1, users_used: 1, user_seats: 1 },
      },
    });
    renderSection(<People />, { route: "/people" });
    expect(screen.getByTestId("route").textContent).toBe(`/person/${MAYA}`);
  });
});

describe("who a person is, in one line", () => {
  it("a deceased person's summary gives their lifespan, not a running age", () => {
    // Shared by the People cards, the Overview cards and the person page's header.
    const summary = memberSummary({
      ...FIXTURES.members[1],
      relationship_label: "Grandmother",
      birth_year: 1938,
      birth_date: null,
      is_deceased: true,
      deceased_on: "2020-05-01",
      deceased_on_approximate: false,
    });
    expect(summary).toContain("1938–2020");
    expect(summary).toContain("deceased");
    expect(summary).not.toContain("born 1938");
  });

  it("the Overview cards use the same summary, so the deceased read as a lifespan there too", () => {
    deliverFixtureArchive();
    ingest([
      "members",
      0,
      {
        rows: [
          ...FIXTURES.members,
          {
            ...FIXTURES.members[1],
            id: "33333333-3333-4333-8333-333333333333",
            display_name: "Rosa Rivera",
            relationship_label: "Grandmother",
            sex: "female",
            birth_year: 1938,
            birth_date: null,
            is_deceased: true,
            deceased_on: "2020-05-01",
            deceased_on_approximate: false,
          },
        ],
      },
    ]);
    renderSection(<Overview sections={[]} />);
    // The name and its one-line summary share a parent on the card.
    const people = within(screen.getByRole("region", { name: "People" }));
    const card = people.getByText("Rosa Rivera").parentElement;
    expect(card?.textContent).toContain("1938–2020 · deceased");
    expect(card?.textContent).not.toContain("born 1938");
  });
});

describe("a person's page", () => {
  it("groups records the way the report does", () => {
    deliverFixtureArchive();
    showPerson(MAYA);
    expect(screen.getByRole("heading", { name: "Current conditions" })).toBeTruthy();
    expect(screen.getByText("Asthma")).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Allergies & intolerances" })).toBeTruthy();
  });

  it("links each series into its chart and each file into its preview", () => {
    deliverFixtureArchive();
    showPerson(MAYA);
    expect(
      screen.getByRole("link", { name: "Weight" }).getAttribute("href"),
    ).toBe("/measurements/weight");
    expect(
      screen.getByRole("link", { name: /lipid-panel-2026-05\.pdf/ }).getAttribute("href"),
    ).toMatch(/^\/documents\//);
  });

  it("shows lifestyle status without the free-text notes that never leave the app", () => {
    deliverFixtureArchive();
    showPerson(MAYA);
    expect(screen.getByRole("heading", { name: "Lifestyle" })).toBeTruthy();
    expect(screen.getByText("Former")).toBeTruthy();
    expect(screen.queryByText(/Wine with dinner/)).toBeNull();
    expect(screen.queryByText(/cannabis/)).toBeNull();
  });

  it("explains itself when the archive lists nobody at that address", () => {
    deliverFixtureArchive();
    showPerson("00000000-0000-4000-8000-00000000dead");
    expect(screen.getByText("This archive lists nobody at that address")).toBeTruthy();
  });
});
