/**
 * A file this archive could not read is never reported as data it does not hold.
 *
 * Drives every registered section through the real route tree, so a new section that writes its
 * own "none in this archive" without looking at the load is caught here, not by a reader.
 */
import { act, cleanup, render, screen } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { viewerRoutes } from "~/App";
import type { DatasetKey } from "~/data/contract";
import { ingest } from "~/data/loader";
import { MemberScopeProvider } from "~/data/scope";
import { setDatasetState, type DatasetStatus } from "~/data/store";
import { SECTIONS } from "~/registry";
import { RevealProvider } from "~/shell/reveal";
import { UnitSystemProvider } from "~/shell/units";
import { deliverFixtureArchive, fixtureBoot, resetArchive } from "~/test/archive";
import { expectNoAxeViolations } from "~/test/axe";
import { FIXTURES, MAYA } from "~/test/fixtures";

beforeEach(() => {
  resetArchive();
  localStorage.clear();
});
afterEach(() => {
  cleanup();
  resetArchive();
});

/** Open an address in the whole app. No viewer context, so no section is hidden. */
function open(path: string) {
  render(
    <UnitSystemProvider value="metric">
      <RevealProvider>
        <MemberScopeProvider>
          <RouterProvider router={createMemoryRouter(viewerRoutes(), { initialEntries: [path] })} />
        </MemberScopeProvider>
      </RevealProvider>
    </UnitSystemProvider>,
  );
  return screen.getByRole("main");
}

// After the render: a section's own load would overwrite a state set before it.
const settle = (keys: readonly DatasetKey[], status: DatasetStatus) =>
  act(() => {
    for (const key of keys) setDatasetState(key, { status, rows: [] });
  });

/** Every way a page says "there is none", in the words the sections use. */
const ABSENT =
  /\bNo [^.]{0,40}(in this archive|for this (person|series))|lists (no people|nobody|no files)|has no (document|study|panel|hub|weight)|No routine screening|Nothing (recorded|marked)|No record of one/;

const address = (path: string) => path.replace(/:\w+/, "not-in-this-archive");

// The report assembles nothing until asked and names the parts it couldn't read itself; About
// renders only the archive's own header.
const PAGES = SECTIONS.filter((s) => s.id !== "report" && s.id !== "about");

describe("a section whose files can't be read", () => {
  it.each(PAGES.map((s) => [s.id, s] as const))("%s says so, and never claims there is none", (_id, section) => {
    deliverFixtureArchive({ viewer_context: null });
    const main = open(section.path === "/person/:id" ? `/person/${MAYA}` : address(section.path));
    settle([...section.datasets, "members"], "error");
    expect(main.textContent).toMatch(/[Cc]ouldn[’']t (be )?(read|loaded|load)|could not be read|unavailable/);
    expect(main.textContent).toContain("This page may be incomplete.");
    expect(main.textContent).not.toMatch(ABSENT);
  });

  it.each(PAGES.map((s) => [s.id, s] as const))("%s claims nothing while they are still loading", (_id, section) => {
    deliverFixtureArchive({ viewer_context: null });
    const main = open(address(section.path));
    settle([...section.datasets, "members"], "loading");
    // Measurements lists its series from the archive's own header, which needs no file.
    if (section.id !== "measurements") {
      expect(main.textContent).toMatch(/Loading|Working out/);
    }
    expect(main.textContent).not.toMatch(ABSENT);
  });
});

describe("the people", () => {
  it.each(["/", "/people", "/growth", "/screening", "/family-history"])(
    "%s says the list couldn't be read when only it fails",
    (path) => {
      deliverFixtureArchive({ viewer_context: null });
      const main = open(path);
      settle(["members"], "error");
      expect(main.textContent).toContain("Couldn’t read part of this archive");
      expect(main.textContent).not.toMatch(/no people/);
    },
  );

  it("still says an archive lists no people when it was read and has none", () => {
    deliverFixtureArchive({ viewer_context: null }, ["members"]);
    expect(open("/people").textContent).toContain("This archive lists no people");
  });

  it("doesn't call an addressed record unavailable when the people couldn't be read", () => {
    deliverFixtureArchive({ viewer_context: null });
    const main = open(`/history?member=${MAYA}&record=${FIXTURES.records[0].id}`);
    settle(["members"], "error");
    expect(main.textContent).not.toContain("isn't available in this archive for that person");
  });
});

describe("a page that is only partly read", () => {
  it("keeps what it has and says it may be incomplete", async () => {
    deliverFixtureArchive({ viewer_context: null });
    const main = open("/allergies");
    act(() => setDatasetState("records", { status: "error", rows: [...FIXTURES.records] }));
    expect(main.textContent).toContain("This page may be incomplete.");
    expect(main.textContent).not.toContain("Couldn’t read part of this archive");
    await expectNoAxeViolations(main);
  });

  it("says nothing of the kind when everything was read", () => {
    deliverFixtureArchive({ viewer_context: null });
    expect(open("/allergies").textContent).not.toContain("may be incomplete");
  });

  it("doesn't mark a report incomplete for a file it may not use", () => {
    deliverFixtureArchive({ viewer_context: null });
    const main = open("/report");
    settle(["workouts"], "error");
    expect(main.textContent).not.toContain("may be incomplete");
    settle(["members"], "error");
    expect(main.textContent).toContain("The list of people in this archive couldn’t be read");
  });

  it("doesn't plan screening from a calendar it couldn't read", () => {
    deliverFixtureArchive({ viewer_context: null });
    const main = open("/screening");
    settle(["events"], "error");
    expect(main.textContent).toContain("Couldn’t read part of this archive");
    expect(main.textContent).not.toMatch(/Overdue|Nothing recorded/);
  });

  it("doesn't score a regimen from doses it couldn't read", () => {
    deliverFixtureArchive({ viewer_context: null });
    const main = open("/medications");
    settle(["supplement_intakes"], "error");
    expect(main.textContent).toContain("Dose history unavailable");
    expect(main.querySelector('[aria-label*="% of the doses expected"]')).toBeNull();
  });
});

describe("a dataset with no failure", () => {
  it("is still reported as none when the archive has none", () => {
    ingest(["boot", 0, fixtureBoot({ viewer_context: null }, new Set(["genetic_variants"]))]);
    expect(open("/genetics").textContent).toContain("No genetic variants in this archive");
  });
});
