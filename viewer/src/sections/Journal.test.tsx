import { cleanup, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { deliverFixtureArchive, fixtureBoot, resetArchive } from "~/test/archive";
import { ingest } from "~/data/loader";
import { FIXTURES, MAYA, THEO } from "~/test/fixtures";
import { expectNoAxeViolations } from "~/test/axe";
import { renderSection, showMember } from "~/test/render";
import { Journal } from "./Journal";

beforeEach(() => {
  resetArchive();
  localStorage.clear();
});
afterEach(() => {
  cleanup();
  resetArchive();
});

const show = () => renderSection(<Journal />, { route: "/journal" });

describe("the journal", () => {
  it("shows every entry in full, as plain text", () => {
    deliverFixtureArchive();
    const { container } = show();
    const entry = screen.getByText(/Migraine day\./);
    expect(entry.textContent).toContain("skipped lunch");
    // A journal is what somebody typed — never rendered as markup.
    expect(entry.className).toContain("whitespace-pre-wrap");
    expect(container.querySelector("strong")).toBeNull();
  });

  it("lists a day the export had to leave out, even when it was the only one", () => {
    const boot = fixtureBoot({}, new Set(["journal_entries"]));
    ingest(["boot", 0, { ...boot, manifest: { ...boot.manifest, unreadable_days: [{
      dataset: "journal_entries", member_id: MAYA, date: "2026-07-02", reason: "damaged", private: true, person: "Maya",
    }] } }]);
    ingest(["members", 0, { rows: FIXTURES.members }]);
    show();
    expect(screen.getByText("The entry saved for this day is damaged and can't be opened.")).toBeTruthy();
    expect(screen.queryByText("No journal entries in this archive")).toBeNull();
  });

  it("uses the app's mood scale, and names the mood beside the emoji", () => {
    deliverFixtureArchive();
    show();
    expect(screen.getByText("Low")).toBeTruthy();
    expect(screen.getByText("Great")).toBeTruthy();
    expect(screen.getByText("3.5/5")).toBeTruthy();
  });

  it("names the conditions an entry was linked to", () => {
    deliverFixtureArchive();
    show();
    expect(screen.getByText("About: Asthma")).toBeTruthy();
  });

  it("reports the longest run in the archive, not a streak against today", () => {
    deliverFixtureArchive();
    show();
    expect(screen.getByText("Longest run")).toBeTruthy();
    expect(screen.getByText("1 day")).toBeTruthy();
  });

  it("withholds the mood insights until there are enough rated days on both sides", () => {
    deliverFixtureArchive();
    show();
    // Two entries is nowhere near `moodInsights`' min-n guard, and inventing a pattern from
    // them is exactly what that guard exists to prevent.
    expect(screen.queryByText("What went with a better or worse day")).toBeNull();
  });

  it("says so plainly when the archive holds none", () => {
    deliverFixtureArchive({}, ["journal_entries"]);
    show();
    expect(screen.getByText("No journal entries in this archive")).toBeTruthy();
  });

  it("shows only the selected person's", () => {
    deliverFixtureArchive();
    showMember(THEO);
    show();
    expect(screen.getByText("No journal entries in this archive")).toBeTruthy();
  });

  it("explains when diary prose is client-sealed (0x04) while keeping mood and tags intact", () => {
    const boot = fixtureBoot();
    ingest([
      "boot",
      0,
      {
        ...boot,
        datasets: boot.datasets.map((d) =>
          d.key === "journal_entries" ? { ...d, rows: 1, files: ["journal_entries-000.js"] } : d,
        ),
      },
    ]);
    ingest([
      "journal_entries",
      0,
      {
        rows: [
          {
            id: "00000000-0000-0000-0000-000000000999",
            member_id: MAYA,
            entry_date: "2026-11-30",
            text: "",
            encrypted_text: "BAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8",
            author_user_id: "00000000-0000-0000-0000-000000000111",
            mood: 4,
            tags: ["rested"],
            record_ids: [],
          },
        ],
      },
    ]);
    show();
    expect(
      screen.getByText(/Personal diary prose is sealed with the author/),
    ).toBeTruthy();
    expect(screen.getByText("Good")).toBeTruthy();
    expect(screen.getByText("rested")).toBeTruthy();
  });

  it("has no accessibility violations", async () => {
    deliverFixtureArchive();
    const { container } = show();
    await expectNoAxeViolations(container);
  });
});
