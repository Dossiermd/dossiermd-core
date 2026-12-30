import { act, cleanup, fireEvent, screen, within, waitFor } from "@testing-library/react";
import { clearUserFormatPreferences, setUserFormatPreferences } from "@/lib/utils";
import { ingest } from "~/data/loader";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { deliverFixtureArchive, resetArchive } from "~/test/archive";
import { FIXTURES, THEO } from "~/test/fixtures";
import { expectNoAxeViolations } from "~/test/axe";
import { renderSection, showMember } from "~/test/render";
import { Calendar } from "./Calendar";

beforeEach(() => {
  resetArchive();
  localStorage.clear();
});
afterEach(() => {
  cleanup();
  resetArchive();
  clearUserFormatPreferences();
});

const show = () => renderSection(<Calendar />, { route: "/calendar" });

describe("the calendar", () => {
  it("inspects empty dates read-only from the shared keyboard grid and restores focus", async () => {
    deliverFixtureArchive();
    show();
    const grid = screen.getByRole("grid");
    expect(within(grid).getAllByRole("row")).toHaveLength(6);
    expect(within(grid).getAllByRole("button").filter(b => b.tabIndex === 0)).toHaveLength(1);
    const date = grid.querySelector<HTMLButtonElement>('[data-date="2026-09-13"]')!;
    date.focus();
    fireEvent.click(date);
    const sheet = screen.getByRole("dialog");
    act(() => setUserFormatPreferences({country: "GB", timezone: "Asia/Kathmandu"}));
    expect(within(sheet).getByRole("heading", {name: "Sunday, 13 September 2026"})).toBeTruthy();
    act(() => setUserFormatPreferences({date_style: "ymd", timezone: "America/Los_Angeles"}));
    expect(within(sheet).getByRole("heading", {name: "Sunday, 2026 September 13"})).toBeTruthy();
    expect(within(sheet).getByText("0 events")).toBeTruthy();
    expect(within(sheet).getAllByRole("button").every(b => /Close|Go back/.test(b.textContent || b.getAttribute("aria-label") || ""))).toBe(true);
    fireEvent.click(within(sheet).getByRole("button", {name:"Go back"}));
    await waitFor(() => expect(document.activeElement).toBe(date));
  });
  it.each([["08:05", "8:05 AM"], [null, null], ["bad", "Time unavailable"]])(
    "formats a supplied scheduled clock %s and omits an absent clock", (clock, expected) => {
      deliverFixtureArchive({}, ["events"]);
      ingest(["events", 0, { rows: [{ ...FIXTURES.events[0], scheduled_time: clock }] }]);
      show();
      act(() => setUserFormatPreferences({ country: "US", timezone: "UTC" }));
      if (expected) expect(screen.getByText(text => text.includes(expected))).toBeTruthy();
      else expect(screen.queryByText(/AM|PM|Time unavailable/)).toBeNull();
      expect(screen.queryByText(/08:05 AM/)).toBeNull();
    },
  );
  it("opens on the month of the newest event, not on the reader's own month", () => {
    deliverFixtureArchive();
    showMember(null);
    show();
    // The fixture's last event is 2026-09-14.
    expect(screen.getByRole("button", { name: /September 2026.*jump to a month/ })).toBeTruthy();
  });

  it("shows an event with its type, location and what it is about", () => {
    deliverFixtureArchive();
    show();
    expect(screen.getAllByText("Asthma review with Dr Hassan").length).toBeGreaterThan(0);
    expect(screen.getByText(/Bergstrasse 4/)).toBeTruthy();
    expect(screen.getByText(/about Asthma/)).toBeTruthy();
    expect(screen.getByText("Bring the peak-flow diary.")).toBeTruthy();
  });

  it("badges the recorded status rather than measuring against today", () => {
    deliverFixtureArchive();
    showMember(null);
    show();
    expect(screen.getByText("Done")).toBeTruthy();
    expect(screen.queryByText(/overdue/i)).toBeNull();
  });

  it("says when a reminder is turned off", () => {
    deliverFixtureArchive({}, ["events"]);
    ingest(["events", 0, { rows: [{ ...FIXTURES.events[0], event_type: "measurement", is_reminder: true, remind: false }] }]);
    show();
    expect(screen.getByText("reminder off")).toBeTruthy();
    // Only in the list: it is no plan for the day, so the grid leaves it out.
    expect(screen.getAllByText(FIXTURES.events[0].title)).toHaveLength(1);
  });

  it.each(["scheduled", "completed", "missed", "cancelled"])(
    "repeats a weekly event only while it is scheduled: %s",
    (status) => {
      deliverFixtureArchive({}, ["events"]);
      const weekly = { recurrence_interval: 1, recurrence_unit: "week" };
      ingest([
        "events",
        0,
        { rows: [{ ...FIXTURES.events[0], ...weekly, scheduled_for: "2026-09-02", status }] },
      ]);
      show();
      const days = [...screen.getByRole("grid").querySelectorAll<HTMLElement>("[data-date]")]
        .filter((d) => d.getAttribute("aria-label")?.includes("Asthma review"))
        .map((d) => d.dataset.date);
      const later = ["2026-09-09", "2026-09-16", "2026-09-23", "2026-09-30", "2026-10-07"];
      expect(days).toEqual(["2026-09-02", ...(status === "scheduled" ? later : [])]);
    },
  );

  it("never lets a decrypted note close the script tag it rode in on", () => {
    deliverFixtureArchive();
    showMember(THEO);
    show();
    // The fixture note is deliberately hostile; it must render as text, not as markup.
    expect(screen.getByText('Second dose </script><!-- "after" the first.')).toBeTruthy();
  });

  it("says so plainly when the archive holds none", () => {
    deliverFixtureArchive({}, ["events"]);
    show();
    expect(screen.getByText("No events in this archive")).toBeTruthy();
  });

  it("shows only the selected person's", () => {
    deliverFixtureArchive();
    showMember(THEO);
    show();
    expect(screen.getAllByText("MMR second dose").length).toBeGreaterThan(0);
    expect(screen.queryByText("Asthma review with Dr Hassan")).toBeNull();
  });

  it("has no accessibility violations", async () => {
    deliverFixtureArchive();
    const { container } = show();
    await expectNoAxeViolations(container);
  });
});
