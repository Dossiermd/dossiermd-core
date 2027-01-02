import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { doseDayLooks, doseDaySummary, doseHistoryStart, doseHistorySummary, effectiveStart, gridMonthLabels, outsideRegimen, weekColumns } from "./doseHistory";
import { clearUserFormatPreferences, setUserFormatPreferences } from "./utils";

/** TWIN: Android ui/DoseHistoryTest.kt ↔ iOS DoseHistoryTests. */
const labels = (start: string, end: string) => [...gridMonthLabels(weekColumns(start, end), start, end)];

describe("dose history", () => {
  beforeEach(() => setUserFormatPreferences({ country: "GB", timezone: "Europe/London" }));
  afterEach(clearUserFormatPreferences);

  // A year back from 1 January starts on 1 January, in the week of Monday 29 December: "Dec" and "Jan" printed over each other.
  it("never prints two months on top of each other", () => {
    const year = labels("2026-01-01", "2027-01-01");
    expect(year.slice(0, 3)).toEqual([[0, "Jan"], [4, "Feb"], [8, "Mar"]]);
    expect(year[year.length - 1]).toEqual([52, "Jan"]);
    for (let i = 1; i < year.length; i++) expect(year[i][0] - year[i - 1][0]).toBeGreaterThanOrEqual(3);
    expect(labels("2026-11-29", "2026-12-20")).toEqual([[1, "Dec"]]);
    expect(labels("2026-09-01", "2026-09-07")).toEqual([[0, "Sep"]]);
  });
  it("five weeks are whole Monday weeks ending with this one", () => {
    for (const day of ["2026-12-28", "2027-01-01", "2027-01-03"]) expect(doseHistoryStart("5w", day)).toBe("2026-11-30");
    expect(doseHistoryStart("1y", "2027-01-01")).toBe("2026-01-01");
    expect(doseHistoryStart("all", "2027-01-01")).toBeNull();
  });
  it("tells a partly taken day from a missed one, and counts neither today nor the days before the start", () => {
    const item = { frequency: "twice_daily", target_per_day: 2, started_on: "2026-12-30", ended_on: null, reminder_times: [] } as never;
    const look = doseDayLooks(item, [{ taken_on: "2026-12-31" }, { taken_on: "2027-01-01" }, { taken_on: "2026-12-30", status: "skipped" }], "2027-01-01");
    expect(["2026-12-29", "2026-12-30", "2026-12-31", "2027-01-01"].map(look)).toEqual(["off", "missed", "some", "off"]);
    expect(doseDaySummary(item, [{ taken_on: "2026-12-31" }], "2026-12-31", false, "2027-01-01")).toBe("1 of 2 doses taken");
    expect(doseDaySummary(item, [], "2026-12-29", true, "2027-01-01")).toBe("0 taken · outside active period");
  });
  it("reads a weekly item with no start from the same day in the card as in the grid", () => {
    const weekly = { frequency: "weekly", started_on: null, ended_on: null, reminder_times: [] } as never;
    expect(doseDaySummary(weekly, [], "2026-12-29", false, "2027-01-01")).toBe("0 taken · not scheduled");
    expect(doseDaySummary(weekly, [], "2026-12-25", false, "2027-01-01")).toBe("0 of 1 dose taken");
  });
  it("starts an item with no start date on its first dose taken, not on a skip", () => {
    const item = { frequency: "daily", started_on: null, ended_on: "2026-12-30", reminder_times: [] } as never;
    const doses = [{ taken_on: "2026-12-28" }, { taken_on: "2026-12-25", status: "skipped" }, { taken_on: "2026-12-27" }];
    expect(effectiveStart(item, doses, "2027-01-01")).toBe("2026-12-27");
    expect(effectiveStart(item, [], "2027-01-01")).toBe("2027-01-01");
    expect(["2026-12-26", "2026-12-27", "2026-12-30", "2026-12-31"].map(day => outsideRegimen(item, "2026-12-27", day))).toEqual([true, false, false, true]);
  });
  it("leads with the days that count", () => {
    const days = [
      { day: "2026-12-29", look: "off" as const }, { day: "2026-12-30", look: "missed" as const },
      { day: "2026-12-31", look: "some" as const }, { day: "2027-01-01", look: "all" as const },
    ];
    expect(doseHistorySummary(days, false, 1, "2027-01-01")).toEqual(["1 of 3 days", "all doses taken, since 30 Dec · 1 dose skipped"]);
    expect(doseHistorySummary(days.slice(3), true, 0, "2027-01-01")).toEqual(["1 day", "with a dose, since 1 Jan"]);
    expect(doseHistorySummary(days.slice(0, 1), true, 0, "2027-01-01")).toEqual(["No doses in this period", null]);
    expect(doseHistorySummary(days.slice(0, 1), false, 0, "2027-01-01")).toEqual(["No days to count in this period", null]);
  });
});
