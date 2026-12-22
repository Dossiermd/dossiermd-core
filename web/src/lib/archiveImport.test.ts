import { describe, expect, it } from "vitest";
import { importLeftOut } from "./archiveImport";

// TWIN vectors: Android TwinLogicTest.kt ↔ iOS TwinLogicTests.swift.
describe("importLeftOut", () => {
  it.each([
    [0, 0, null],
    [1, 0, "Left out 1 impossible date."],
    [0, 1, "Left out 1 relationship that contradicts the family tree."],
    [
      2,
      3,
      "Left out 2 impossible dates and 3 relationships that contradict the family tree.",
    ],
  ])("%i dates, %i relationships", (dates, relationships, text) => {
    expect(
      importLeftOut({ life_dates_skipped: dates, relationships_skipped: relationships }),
    ).toBe(text);
  });

  it("says nothing when the server didn't count them", () => {
    expect(importLeftOut({ members: 3 })).toBeNull();
  });
});
