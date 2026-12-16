// Twin vectors: Android ReadBudgetMessagesTest.kt ↔ iOS ReadBudgetMessagesTests.swift.
import { describe, expect, it } from "vitest";
import { readBudgetCode, readBudgetErrorMessage, readBudgetMessage } from "./readBudgetMessages";

describe("readBudgetMessage", () => {
  it.each([
    ["raw_window_too_large", "Choose a shorter date range or use hourly or daily views to show this data."],
    ["measurement_summary_too_large", "Choose a shorter date range to calculate this summary."],
    ["import_dedup_window_too_large", "This file spans too much existing history to check for duplicates. Split it into shorter date ranges and try again."],
    ["history_page_too_large", "Choose fewer items per page. You can download the full record from Your data."],
    ["invalid_history_cursor", "This list changed. Reload it from the start."],
    ["clinical_history_too_large", "There is too much lab history to calculate this estimate. Download the full record from Your data."],
    ["clinical_text_too_large", "This field is too long. Use 16 KiB or less."],
  ])("pins %s", (code, message) => {
    expect(readBudgetMessage(422, code)).toBe(message);
  });

  it("answers only an exact 422 with a known code", () => {
    expect(readBudgetMessage(503, "raw_window_too_large")).toBeNull();
    expect(readBudgetMessage(422, "catalogue_busy")).toBeNull();
    expect(readBudgetMessage(422, "toString")).toBeNull();
    expect(readBudgetMessage(422, null)).toBeNull();
  });

  it("reads the code from every wire shape", () => {
    expect(readBudgetCode({ code: "raw_window_too_large", message: "x", max_readings: 100000 })).toBe("raw_window_too_large");
    expect(readBudgetCode({ error: { code: "invalid_history_cursor" } })).toBe("invalid_history_cursor");
    expect(readBudgetCode([{ type: "missing" }, { type: "clinical_text_too_large", msg: "x" }])).toBe("clinical_text_too_large");
    expect(readBudgetCode("plain")).toBeNull();
    expect(readBudgetErrorMessage({ status: 422, detail: { code: "clinical_history_too_large" } })).toMatch(/too much lab history/);
    expect(readBudgetErrorMessage(new Error("x"))).toBeNull();
  });
});
