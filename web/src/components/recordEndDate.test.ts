import { describe, expect, it } from "vitest";
import { recordEndDate } from "./recordEndDate";

describe("record editor end date", () => {
  it("preserves a condition resolution instead of clearing it on save", () => {
    expect(recordEndDate("condition", "2025-06-01")).toBe("2025-06-01");
    expect(recordEndDate("condition", "")).toBeNull();
  });
  it("preserves medication courses and does not add an end date to unrelated record types", () => {
    expect(recordEndDate("medication", "2025-06-01")).toBe("2025-06-01");
    for (const type of ["allergy", "intolerance", "incident", "procedure", "family_history"])
      expect(recordEndDate(type, "2025-06-01")).toBeNull();
  });
});
