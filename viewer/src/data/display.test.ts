import { describe, expect, it } from "vitest";
import { formatDate } from "@/lib/utils";
import { recordDates } from "./display";

// The viewer lists the archive's records through the app's own range label: a year
// stays a year, an undated record says so, and an old archive's day still reads as before.
describe("recordDates", () => {
  it("keeps an old archive's day and end exactly as before", () => {
    expect(recordDates({ occurred_on: "2016-04-12", occurred_on_approximate: true, ended_on: "2023-06-01" }))
      .toBe(`~${formatDate("2016-04-12")} – ${formatDate("2023-06-01")}`);
  });

  it("shows a year as a year, never 1 January", () => {
    expect(recordDates({ date_precision: "year", occurred_year: 2015, occurred_on_approximate: true })).toBe("Around 2015");
    expect(recordDates({ date_precision: "year", occurred_year: 2015, ended_on: "2021-05-06" }))
      .toBe(`2015 – ${formatDate("2021-05-06")}`);
  });

  it("says when a record's date is unknown, end and all", () => {
    expect(recordDates({ date_precision: "unknown" })).toBe("Date unknown");
    expect(recordDates({ occurred_on: null, ended_on: "2021-05-06" })).toBe(`Date unknown – ${formatDate("2021-05-06")}`);
  });
});
