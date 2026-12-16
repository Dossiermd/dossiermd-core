/**
 * The nav is where three rules meet — what this build has, what the export-time snapshot
 * hid, and what the app's own nav says — so it is tested against a real fixture archive
 * with a real (partly hidden) feature snapshot rather than hand-made props.
 */
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import type { ViewerContext } from "~/data/contract";
import { SECTIONS, type SectionDef } from "~/registry";
import { deliverFixtureArchive, fixtureBoot, resetArchive } from "~/test/archive";
import { FIXTURES, MAYA } from "~/test/fixtures";
import { Nav } from "./Nav";
import { RevealProvider } from "./reveal";

/** A section registered at `path` — only its route matters to the nav. `navRoute` is the
 *  app route it fulfils, when that differs from its own address. */
const at = (path: string, navRoute?: string): SectionDef => ({
  id: path,
  path,
  navRoute,
  label: path,
  datasets: [],
  element: () => <div />,
});

const FIXTURE_CONTEXT = fixtureBoot().viewer_context as ViewerContext;

function show(sections: SectionDef[]) {
  return render(
    <MemoryRouter>
      <RevealProvider>
        <Nav sections={sections} />
      </RevealProvider>
    </MemoryRouter>,
  );
}

beforeEach(resetArchive);
afterEach(() => {
  cleanup();
  resetArchive();
});

describe("the archive nav", () => {
  it("shows an item only when this build has the page", () => {
    deliverFixtureArchive();
    show([at("/"), at("/labs")]);
    expect(screen.getByRole("link", { name: "Lab results" })).toBeTruthy();
    // Registered by no section, so the row would lead nowhere — it isn't offered.
    expect(screen.queryByRole("link", { name: "Measurements" })).toBeNull();
  });

  it("links at the section's own address, not the app route it stands in for", () => {
    deliverFixtureArchive();
    // The offline report lives at /report and fulfils the app's Reports page.
    show([at("/"), at("/report", "/reports")]);
    expect(screen.getByRole("link", { name: "Reports" }).getAttribute("href")).toBe("/report");
  });

  it("drops a group whose items are all missing, heading and all", () => {
    deliverFixtureArchive();
    show([at("/"), at("/labs")]);
    expect(screen.getByText("Records")).toBeTruthy(); // the group Lab results sits in
    expect(screen.queryByText("Sharing")).toBeNull();
    expect(screen.queryByText("Schedule")).toBeNull();
  });

  it("never offers Settings or Help — the app's pinned footer routes", () => {
    deliverFixtureArchive();
    show([at("/"), at("/settings"), at("/help")]);
    expect(screen.queryByRole("link", { name: "Settings" })).toBeNull();
    expect(screen.queryByRole("link", { name: "Help center" })).toBeNull();
  });

  it("hides what the export-time snapshot hid, and says how much", () => {
    // The fixture context has cycle flagged off and travel hidden by the user.
    deliverFixtureArchive();
    show([at("/"), at("/cycle"), at("/travel"), at("/labs")]);
    expect(screen.queryByRole("link", { name: "Cycle" })).toBeNull();
    expect(screen.queryByRole("link", { name: "Travel health" })).toBeNull();
    expect(screen.getByRole("button", { name: "2 sections hidden — show" })).toBeTruthy();
  });

  it("reveals hidden sections, badged as hidden, and hides them again", () => {
    deliverFixtureArchive();
    show([at("/"), at("/cycle"), at("/labs")]);
    fireEvent.click(screen.getByRole("button", { name: "1 section hidden — show" }));

    const cycle = screen.getByRole("link", { name: /Cycle/ });
    expect(cycle.textContent).toContain("hidden");
    // A section that was never hidden carries no badge.
    expect(screen.getByRole("link", { name: /Lab results/ }).textContent).not.toContain("hidden");

    fireEvent.click(screen.getByRole("button", { name: "Hide again" }));
    expect(screen.queryByRole("link", { name: /Cycle/ })).toBeNull();
  });

  it("shows everything when the archive carries no feature snapshot", () => {
    deliverFixtureArchive({ viewer_context: null });
    show([at("/"), at("/cycle"), at("/travel")]);
    expect(screen.getByRole("link", { name: "Cycle" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "Travel health" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: /hidden/ })).toBeNull();
  });

  it("keeps a hub as one door over the children this build has", () => {
    deliverFixtureArchive();
    show([at("/"), at("/medications")]);
    const hub = screen.getByRole("button", { name: /Regimen/ });
    expect(screen.queryByRole("link", { name: "Medications" })).toBeNull(); // collapsed
    fireEvent.click(hub);
    expect(screen.getByRole("link", { name: "Medications" })).toBeTruthy();
    // Supplements has no section here, so the hub shows only the door that opens.
    expect(screen.queryByRole("link", { name: "Supplements" })).toBeNull();
  });

  it("opens both nutrition children now that this build registers the trends page", () => {
    deliverFixtureArchive();
    show([at("/"), at("/nutrition"), at("/nutrition/trends")]);
    const hub = screen.getByRole("button", { name: /Nutrition/ });
    fireEvent.click(hub);
    expect(screen.getByRole("link", { name: "Today" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "Trends" })).toBeTruthy();
  });

  it("relabels People as My profile for a one-person unit", () => {
    deliverFixtureArchive({
      viewer_context: {
        ...FIXTURE_CONTEXT,
        usage: { members_used: 1, member_seats: 1, users_used: 1, user_seats: 1 },
      },
    });
    show([at("/"), at("/people"), at("/person/:id")]);
    const link = screen.getByRole("link", { name: "My profile" });
    expect(link.getAttribute("href")).toBe(`/person/${MAYA}`);
    expect(screen.queryByRole("link", { name: "People" })).toBeNull();
  });

  it("keeps People as People when the unit tracks a family", () => {
    deliverFixtureArchive();
    show([at("/"), at("/people"), at("/person/:id")]);
    expect(screen.getByRole("link", { name: "People" })).toBeTruthy();
  });

  it("lists the starred condition hubs the archive can actually open", () => {
    deliverFixtureArchive();
    show([at("/")]);
    expect(screen.getByText("Shortcuts")).toBeTruthy();
    // Two hubs are starred; only one is a record this archive carries.
    const starred = screen.getByRole("link", { name: FIXTURES.records[0].title });
    expect(starred.getAttribute("href")).toBe(`/hubs/${FIXTURES.records[0].id}`);
    expect(screen.getAllByRole("link", { name: /Asthma|dead/ })).toHaveLength(1);
  });

  it("drops the shortcuts when condition hubs are switched off", () => {
    deliverFixtureArchive({
      viewer_context: { ...FIXTURE_CONTEXT, hidden_features: ["condition_hubs"] },
    });
    show([at("/")]);
    expect(screen.queryByText("Shortcuts")).toBeNull();
  });
});

/**
 * The cases above use hand-made sections so the RULES are testable in isolation. This one
 * uses the real registry: the point is that the offline nav is
 * the app's nav, not a short excerpt of it.
 */
describe("the nav this build actually renders", () => {
  it("carries every group the app has, filled from the real registry", () => {
    deliverFixtureArchive();
    show(SECTIONS);
    for (const group of ["Track", "Records", "Schedule", "Data"]) {
      expect(screen.getByText(group), group).toBeTruthy();
    }
    // The Sharing group is entirely NA offline, so it is absent rather than empty.
    expect(screen.queryByText("Sharing")).toBeNull();
  });

  it("offers the pages the second wave added", () => {
    deliverFixtureArchive();
    show(SECTIONS);
    for (const label of [
      "Measurements",
      "Assessments",
      "Episodes",
      "Sleep",
      "Journal",
      // Nutrition is a hub (Today + Trends) like Regimen/Exercise — asserted separately above,
      // not by name here.
      "Medical history",
      "Condition hubs",
      "Immunisations",
      "Screening",
      "Care team",
      "Allergies",
      "Family history",
      "Genetics",
      "Calendar",
    ]) {
      expect(screen.getByRole("link", { name: label }), label).toBeTruthy();
    }
  });

  it("counts what the export-time snapshot held back across the whole nav", () => {
    deliverFixtureArchive();
    show(SECTIONS);
    // The fixture snapshot switches cycle off and hides travel + insurance; travel has no
    // section offline, so two of the three are pages this build would otherwise show.
    expect(screen.getByRole("button", { name: "2 sections hidden — show" })).toBeTruthy();
  });

  // Web's high-contrast selected-row rules key on `nav-row`; the nav is a shared
  // scroll surface; exactly the owning row is the current page; rows meet web's 44 px.
  it("exposes one current row, carries the shared row and scroll classes, and 44 px rows", () => {
    deliverFixtureArchive();
    render(
      <MemoryRouter initialEntries={["/journal"]}>
        <RevealProvider>
          <Nav sections={[at("/"), at("/journal"), at("/labs"), at("/medications")]} />
        </RevealProvider>
      </MemoryRouter>,
    );
    const nav = screen.getByRole("navigation", { name: "Primary" });
    expect(nav.classList.contains("dmd-scroll-surface")).toBe(true);
    const journal = screen.getByRole("link", { name: "Journal" });
    expect(journal.getAttribute("aria-current")).toBe("page");
    const current = screen.getAllByRole("link").filter((link) => link.getAttribute("aria-current"));
    expect(current).toEqual([journal]);
    for (const row of [...screen.getAllByRole("link"), screen.getByRole("button", { name: /Regimen/ })]) {
      expect(row.classList.contains("nav-row")).toBe(true);
      expect(row.classList.contains("min-h-[44px]")).toBe(true);
    }
    // A hub toggle states whether it is open; it never claims to be the current page.
    const hub = screen.getByRole("button", { name: /Regimen/ });
    expect(hub.getAttribute("aria-expanded")).toBe("false");
    expect(hub.getAttribute("aria-current")).toBeNull();
  });
});
