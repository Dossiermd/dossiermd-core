import { act, cleanup, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { deliverFixtureArchive, fixtureBoot, resetArchive } from "~/test/archive";
import { FIXTURES, THEO } from "~/test/fixtures";
import { ingest } from "~/data/loader";
import { setDatasetState } from "~/data/store";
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
  it("lists a day the export had to leave out, and keeps the period around it whole", () => {
    const gone = FIXTURES.cycle_logs.find((c) => c.logged_on === "2026-07-02")!;
    const boot = fixtureBoot();
    ingest(["boot", 0, { ...boot, manifest: { ...boot.manifest, unreadable_days: [{
      dataset: "cycle_logs", member_id: gone.member_id, date: gone.logged_on, reason: "damaged", private: true, person: "",
    }] } }]);
    for (const [key, rows] of Object.entries(FIXTURES)) {
      if (rows.length) ingest([key, 0, { rows: key === "cycle_logs" ? FIXTURES.cycle_logs.filter((c) => c !== gone) : rows }]);
    }
    show();
    expect(screen.getByText("The entry saved for this day is damaged and can't be opened.")).toBeTruthy();
    expect(screen.getByText("28 d")).toBeTruthy();
    expect(screen.getByText("5 d")).toBeTruthy();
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

  // The export is dated 2026-07-21: day 21 of the fixture's last cycle.
  const showWith = (prefs: object[], pregnancies: object[]) => {
    ingest(["boot", 0, fixtureBoot()]);
    ingest(["members", 0, { rows: FIXTURES.members }]);
    ingest(["cycle_logs", 0, { rows: FIXTURES.cycle_logs }]);
    ingest(["cycle_preferences", 0, { rows: prefs }]);
    ingest(["pregnancies", 0, { rows: pregnancies }]);
    show();
  };
  const fertileDays = () => within(screen.getByRole("grid")).queryAllByText("fertile window");

  it("draws no fertile window over contraception that suppresses ovulation", () => {
    showWith([{ ...FIXTURES.cycle_preferences[0], suppresses_ovulation: true }], []);
    expect(fertileDays()).toHaveLength(0);
    expect(screen.getByText(/The next period was expected around/)).toBeTruthy();
  });

  it("sorts no symptom into the fertile phase over that contraception", () => {
    const rows = [
      ...["2026-06-01", "2026-06-29"].map((d) => ({ ...FIXTURES.cycle_logs[0], id: d, logged_on: d, flow: "medium", symptoms: [] })),
      ...["2026-06-11", "2026-06-12"].map((d) => ({ ...FIXTURES.cycle_logs[0], id: d, logged_on: d, flow: null, symptoms: ["headache"] })),
    ];
    const mostlyIn = (suppresses_ovulation: boolean) => {
      ingest(["boot", 0, fixtureBoot()]);
      ingest(["members", 0, { rows: FIXTURES.members }]);
      ingest(["cycle_logs", 0, { rows }]);
      ingest(["cycle_preferences", 0, { rows: [{ ...FIXTURES.cycle_preferences[0], suppresses_ovulation }] }]);
      ingest(["pregnancies", 0, { rows: [] }]);
      show();
      return within(screen.getByRole("region", { name: "Where symptoms fell" })).getAllByRole("cell").pop()?.textContent;
    };
    expect(mostlyIn(true)).toBe("Follicular");
  });

  it("pauses predictions after a birth until a period follows it", () => {
    showWith([], [{ ...FIXTURES.pregnancies[0], ended_on: "2026-07-15" }]);
    expect(fertileDays()).toHaveLength(0);
    expect(screen.getByText("postpartum")).toBeTruthy();
    expect(screen.queryByText(/The next period was expected/)).toBeNull();
  });

  it("predicts nothing when the settings or pregnancies can't be read, and says so", () => {
    deliverFixtureArchive();
    show();
    expect(fertileDays().length).toBeGreaterThan(0);
    expect(screen.getByText("Where symptoms fell")).toBeTruthy();
    act(() => setDatasetState("cycle_preferences", { status: "error", rows: [] }));
    expect(fertileDays()).toHaveLength(0);
    expect(screen.getByText(/pregnancies or cycle settings in this archive couldn't be read/)).toBeTruthy();
    expect(screen.queryByText("Where symptoms fell")).toBeNull();
    expect(screen.getByText("28 d")).toBeTruthy();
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
