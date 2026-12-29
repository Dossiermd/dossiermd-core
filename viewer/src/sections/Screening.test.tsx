import { cleanup, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { ingest } from "~/data/loader";
import { deliverFixtureArchive, resetArchive } from "~/test/archive";
import { FIXTURES, MAYA, THEO } from "~/test/fixtures";
import { renderSection, showMember } from "~/test/render";
import { Screening } from "./Screening";

beforeEach(() => {
  resetArchive();
  localStorage.clear();
});
afterEach(() => {
  cleanup();
  resetArchive();
});

const show = () => renderSection(<Screening />, { route: "/screening" });

describe("screening", () => {
  it("plans the checks that applied to this person at the export", () => {
    deliverFixtureArchive();
    showMember(MAYA);
    show();
    // Born 1988 → 38 at the 2026 export: cervical screening applies, breast screening (50+)
    // does not.
    expect(screen.getByText("Cervical screening (smear test)")).toBeTruthy();
    expect(screen.queryByText("Breast screening (mammogram)")).toBeNull();
  });

  it("says where each stands, in the app's own words", () => {
    deliverFixtureArchive();
    showMember(MAYA);
    show();
    // Maya has nothing completed and nothing booked for any check that applies to her, so the
    // pill says so rather than asserting a recall the archive has no date for.
    expect(screen.getAllByText("Nothing recorded").length).toBeGreaterThan(0);
    expect(screen.getAllByText(/No record of one yet/).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/every 3 years/).length).toBeGreaterThan(0);
  });

  it("keeps its own counsel about local programmes", () => {
    deliverFixtureArchive();
    showMember(MAYA);
    show();
    expect(screen.getByText(/not your local one/)).toBeTruthy();
  });

  it("says the archive has no birth to go on, rather than that nothing applies with age", () => {
    deliverFixtureArchive();
    ingest([
      "members",
      0,
      {
        rows: FIXTURES.members.map((m) =>
          m.id === MAYA ? { ...m, birth_year: null, birth_date: null } : m,
        ),
      },
    ]);
    showMember(MAYA);
    show();
    expect(
      screen.getByText(
        /^This archive records no date of birth or birth year for Maya Rivera, so it can['’]t tell which checks applied\.$/,
      ),
    ).toBeTruthy();
    expect(screen.queryByText(/Checks become relevant with age/)).toBeNull();
    // The heading can't claim nothing applies when the page can't tell.
    expect(screen.getByText("Age unknown")).toBeTruthy();
    expect(screen.queryByText("No routine screening applies yet")).toBeNull();
  });

  it("applies the age rules to a child, not the adult programme", () => {
    deliverFixtureArchive();
    // Theo is 7 at the export: the dental and eye checks apply, nothing adult does.
    showMember(THEO);
    show();
    expect(screen.getByText("Dental check-up")).toBeTruthy();
    expect(screen.queryByText("Cervical screening (smear test)")).toBeNull();
    expect(screen.queryByText("Bowel cancer screening")).toBeNull();
  });

  it("never credits one person with another's checks", () => {
    deliverFixtureArchive();
    ingest(["events", 0, { rows: [
      { ...FIXTURES.events[0], id: "s1", member_id: THEO, event_type: "screening", title: "Dental check-up", screening_key: "dental_check",
        status: "completed", scheduled_for: "2026-02-03", completed_on: "2026-02-03" },
    ] }]);
    showMember(MAYA);
    show();
    expect(screen.queryByText(/Last done 03\/02\/2026/)).toBeNull();
    cleanup();
    showMember(THEO);
    show();
    expect(screen.getByText(/Last done 03\/02\/2026/)).toBeTruthy();
  });

  it("shows someone who has died only the checks they had", () => {
    deliverFixtureArchive();
    ingest(["members", 0, { rows: FIXTURES.members.map((m) =>
      m.id === MAYA ? { ...m, is_deceased: true, deceased_on: "2025-01-01" } : m) }]);
    ingest(["events", 0, { rows: [
      { ...FIXTURES.events[0], id: "s1", member_id: MAYA, event_type: "screening", title: "Smear test", screening_key: "cervical_smear",
        status: "completed", scheduled_for: "2020-02-03", completed_on: "2020-02-03" },
      { ...FIXTURES.events[0], id: "s2", member_id: MAYA, event_type: "screening", title: "Dental check-up", screening_key: "dental_check",
        status: "scheduled", scheduled_for: "2027-02-03", completed_on: null },
    ] }]);
    showMember(MAYA);
    show();
    expect(screen.getByText("Maya Rivera has died.")).toBeTruthy();
    expect(screen.getByText("Cervical screening (smear test)")).toBeTruthy();
    expect(screen.getByText("Last done 03/02/2020")).toBeTruthy();
    expect(screen.queryByText("Dental check-up")).toBeNull();
    expect(screen.queryByText(/Overdue|next due|booked for|every \d|not your local one/)).toBeNull();
  });
});
