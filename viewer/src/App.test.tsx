/**
 * The whole app, over a whole (fixture) archive: boot delivered exactly the way the shard
 * scripts deliver it, then rendered at `#/`. This is the test that would have caught every
 * wiring mistake the pieces can't see on their own.
 */
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { App, viewerRoutes } from "~/App";
import { BOOT_PROTOCOL } from "~/data/contract";
import { ingest } from "~/data/loader";
import { MemberScopeProvider } from "~/data/scope";
import { SECTIONS } from "~/registry";
import { RevealProvider } from "~/shell/reveal";
import { UnitSystemProvider } from "~/shell/units";
import { deliverFixtureArchive, fixtureBoot, resetArchive } from "~/test/archive";
import { expectNoAxeViolations } from "~/test/axe";
import { FIXTURES, MAYA } from "~/test/fixtures";

beforeEach(resetArchive);
afterEach(() => {
  cleanup();
  resetArchive();
});

/**
 * A real value from THIS archive for every parameterised route, so the walk below opens the
 * pages themselves rather than each section's "no such thing here" state.
 *
 * Keyed by section id and checked for completeness by its own case: a new parameterised
 * section that forgets an entry fails loudly instead of being smoke-tested against a 404.
 */
const SAMPLE_PARAMS: Record<string, string> = {
  person: MAYA,
  measurement: "weight",
  hub: encodeURIComponent("r:0a0b0101-0000-4000-8000-000000000101:0"),
  condition: FIXTURES.records[0].id,
  document: FIXTURES.documents[0].id,
  collection: FIXTURES.collections[0].id,
  lab_panel: FIXTURES.lab_panels[0].id,
};

/** The address to visit for a section — its path, with any parameter filled in. */
const address = (section: (typeof SECTIONS)[number]) =>
  section.path.replace(/:\w+/, () => {
    const value = SAMPLE_PARAMS[section.id];
    if (!value) throw new Error(`no SAMPLE_PARAMS entry for the "${section.id}" section`);
    return value;
  });

describe("the viewer app", () => {
  it("opens on the overview: the family, its people and what the archive holds", () => {
    deliverFixtureArchive();
    render(<App />);

    // The shell: banner, nav, the controls an offline reader needs.
    expect(screen.getByRole("status").textContent).toContain("Read-only copy of Rivera");
    expect(screen.getByRole("navigation", { name: "Primary" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Search this archive" })).toBeTruthy();
    expect(screen.getByRole("combobox", { name: "Show data for" })).toBeTruthy();

    // The section: one card per person…
    const people = within(screen.getByRole("region", { name: "People" }));
    for (const member of FIXTURES.members) {
      expect(people.getByText(member.display_name)).toBeTruthy();
    }
    // …and the archive's own inventory, counted from the manifest.
    const contents = screen.getByRole("region", { name: "What’s in it" });
    expect(contents.textContent).toContain("Records");
    expect(contents.textContent).toContain(String(FIXTURES.records.length));
  });

  it("brands the sidebar with the boxed D, hidden beside the family name", () => {
    deliverFixtureArchive();
    render(<App />);
    // The link carries the name; the mark beside it must not announce a second one.
    const home = screen.getByRole("link", { name: "Rivera archive home" });
    expect(home.querySelector('svg[aria-hidden="true"][viewBox="0 0 100 100"]')).toBeTruthy();
    // The old letter tile is gone: no lone "D" anywhere in the brand.
    expect(within(home).queryByText("D", { exact: true })).toBeNull();
    expect(home.textContent).toBe("Riveraarchive");
  });

  it("offers every section this build has, at the address that section lives at", () => {
    deliverFixtureArchive();
    render(<App />);
    const nav = within(screen.getByRole("navigation", { name: "Primary" }));
    const href = (name: string) => nav.getByRole("link", { name }).getAttribute("href");
    expect(href("Measurements")).toBe("#/measurements");
    expect(href("People")).toBe("#/people");
    expect(href("Lab results")).toBe("#/labs");
    expect(href("Documents")).toBe("#/documents");
    // The app calls this "Reports" and routes it at /reports; offline it is one page at /report.
    expect(href("Reports")).toBe("#/report");
    // The offline nav is the app's nav, not an excerpt of it.
    expect(href("Medical history")).toBe("#/history");
    expect(href("Journal")).toBe("#/journal");
    expect(href("Calendar")).toBe("#/calendar");
    expect(href("Allergies")).toBe("#/allergies");
  });

  it("labels each count tile properly, and sends it to that data's home", () => {
    deliverFixtureArchive();
    render(<App />);
    const contents = within(screen.getByRole("region", { name: "What’s in it" }));
    // Not `titleCase("supplements")`, and not whichever page happens to list the rows first.
    expect(contents.getByRole("link", { name: /Medications & supplements/ }).getAttribute("href")).toBe(
      "#/medications",
    );
    expect(contents.getByRole("link", { name: /Records/ }).getAttribute("href")).toBe("#/history");
    // Everything else about this archive — provenance, layout, what the viewer omits.
    expect(contents.getByRole("link", { name: "About this archive" }).getAttribute("href")).toBe(
      "#/about",
    );
  });

  it("shows a real photo where the archive exported one, and a generated avatar where it didn't", () => {
    deliverFixtureArchive();
    render(<App />);
    // Maya has a photo file in the archive; Theo doesn't, so he gets the app's own fallback.
    // The name is written beside each avatar, so the avatar itself is hidden from screen readers.
    const avatarOf = (name: string) => screen.getByText(name, { selector: "span" }).parentElement?.previousElementSibling as Element;
    const maya = avatarOf(FIXTURES.members[0].display_name);
    expect(maya.getAttribute("alt")).toBe("");
    expect(maya.getAttribute("src")).toBe(`photos/${FIXTURES.members[0].id}.png`);
    expect(maya.getAttribute("src")?.startsWith("/")).toBe(false); // never absolute: file://
    const theo = avatarOf(FIXTURES.members[1].display_name);
    expect(theo.tagName).toBe("svg");
    expect(theo.getAttribute("aria-hidden")).toBe("true");
  });

  it("has a sample id for every parameterised address, and no stale ones", () => {
    const parameterised = SECTIONS.filter((s) => s.path.includes(":")).map((s) => s.id);
    expect(parameterised.sort()).toEqual(Object.keys(SAMPLE_PARAMS).sort());
  });

  /**
   * The route tree is built from the registry, so a path that looks fine in the list can
   * still fail to match (a nested `/exercise/strength` under a `/` parent, a parameterised
   * hub). Visiting every registered address is what proves it — and doing it with the
   * archive's OWN ids proves each one lands on a real page rather than on a tidy
   * "nothing here", which is the failure mode a `:id`-shaped placeholder would hide.
   */
  it("resolves every registered address to its own section, with a heading", async () => {
    deliverFixtureArchive();
    for (const section of SECTIONS) {
      const router = createMemoryRouter(viewerRoutes(), { initialEntries: [address(section)] });
      const { container, unmount } = render(
        <UnitSystemProvider value="metric">
          <RevealProvider>
            <MemberScopeProvider>
              <RouterProvider router={router} />
            </MemberScopeProvider>
          </RevealProvider>
        </UnitSystemProvider>,
      );
      expect(screen.queryByText("Nothing at this address"), section.path).toBeNull();
      // The router catches a throwing section, so an unmatched route isn't the only failure
      // this can find — a section that blows up on a real archive is the other.
      expect(screen.queryByText("This page couldn’t be shown"), section.path).toBeNull();
      // Rendering SOMETHING isn't the bar: every address must name itself, so a reader who
      // arrives by bookmark or search knows where they are. (A section the export-time
      // snapshot hid names itself too — "Cycle was hidden" — which is the point of the gate.)
      const headings = screen.getAllByRole("heading", { level: 1 });
      expect(headings, section.path).toHaveLength(1);
      expect(headings[0].textContent?.trim(), section.path).toBeTruthy();
      // The accessibility bar, over the whole app rather than a bare section: this is the one
      // place every registered page is mounted inside the real shell, so it is the cheapest
      // place to hold all 40-odd of them to the control-level rules.
      await expectNoAxeViolations(container);
      unmount();
    }
  }, 60_000);

  /**
   * The nav dropping a hidden section is only half the promise: an address is not a menu, and
   * a bookmark, a search result or a typed hash all arrive at the page itself. This pins the
   * IN-PAGE gate at a real route — `FlagGate.test` proves the component and the wiring, this
   * proves the two meet where a reader lands.
   */
  it("gates a hidden section at its own address, and opens it on request", () => {
    deliverFixtureArchive(); // the fixture snapshot has `cycle` switched off
    const router = createMemoryRouter(viewerRoutes(), { initialEntries: ["/cycle"] });
    render(
      <UnitSystemProvider value="metric">
        <RevealProvider>
          <MemberScopeProvider>
            <RouterProvider router={router} />
          </MemberScopeProvider>
        </RevealProvider>
      </UnitSystemProvider>,
    );
    expect(screen.getByRole("heading", { name: "Cycle was hidden" })).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Show it anyway" }));
    expect(screen.queryByRole("heading", { name: "Cycle was hidden" })).toBeNull();
    expect(screen.getByRole("heading", { level: 1 }).textContent).toContain("Cycle");
  });

  it("explains an archive whose viewer data never arrived, and where the data still is", () => {
    render(<App />);
    expect(screen.getByRole("heading").textContent).toContain("viewer data didn’t load");
    expect(document.body.textContent).toContain("data/");
    expect(document.body.textContent).toContain("documents/");
  });

  it("explains an archive from a newer viewer instead of failing to render it", () => {
    ingest(["boot", 0, { ...fixtureBoot(), boot_protocol: BOOT_PROTOCOL + 1 }]);
    render(<App />);
    expect(screen.getByRole("heading").textContent).toContain("newer viewer");
    expect(document.body.textContent).toContain(String(BOOT_PROTOCOL + 1));
  });
});
