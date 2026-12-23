import { describe, expect, it } from "vitest";
import type { ImportIssue, ImportPreview, ImportSeriesSummary } from "./types";
import {
  importIssueAction, importPreviewIssues, importPreviewWarnings,
  importSeriesText,
} from "./importPreview";

// Twins: Android ImportPreviewTest.kt ↔ iOS ImportPreviewTests.swift.
const warningPreviewJSON = `{
  "run_id": "11111111-1111-1111-1111-111111111111",
  "member_id": "22222222-2222-2222-2222-222222222222",
  "format": "csv", "detection": "unknown", "filename": "fixture.csv",
  "rows": 10000, "staged": 10000, "duplicates": 0, "skipped": 0, "truncated": 10000,
  "rejected": [], "normalised_units": {}, "span_start": null, "span_end": null,
  "series": [],
  "warnings": [
    "stopped after 20000 readings (very large export)",
    "Additional input was not counted; split the file to import the rest.",
    "only the first 10000 new readings will be imported (10000 more are ready for a second import)"
  ],
  "errors": [],
  "limits": {"max_import_rows": 10000, "max_parse_rows": 20000, "max_upload_mb": 25},
  "expires_at": "2026-10-17T12:00:00Z"
}`;
const preview = (over: Partial<ImportPreview> = {}): ImportPreview =>
  ({ ...JSON.parse(warningPreviewJSON), ...over });
const bp = (over: Partial<ImportSeriesSummary> = {}): ImportSeriesSummary => ({
  metric_type: "blood_pressure", custom_metric: null, label: "Blood pressure",
  unit: "mmHg", count: 1, min_value: 128, max_value: 128,
  min_value2: 82, max_value2: 82, value2_count: 1,
  first_at: "2026-10-16T12:00:00Z", last_at: "2026-10-16T12:00:00Z", ...over,
});
const issue: ImportIssue = {
  row: 8, column: "Value", code: "not_number", value: "abc",
  message: "Row 8: 'abc' isn't a number.",
};
const generic = "We couldn't read this file. Check its format and try again.";
const tail = "Additional input was not counted; split the file to import the rest.";

describe("import preview presentation", () => {
  it("shows a single pair, separate extrema and partial or unavailable diastolic coverage", () => {
    expect(importSeriesText(bp())).toBe("128/82 mmHg");
    expect(importSeriesText(bp({ count: 2, max_value: 140, max_value2: 90, value2_count: 2 })))
      .toBe("Systolic 128–140 mmHg · Diastolic 82–90 mmHg");
    expect(importSeriesText(bp({ count: 3, max_value: 140, max_value2: 90, value2_count: 2 })))
      .toBe("Systolic 128–140 mmHg · Diastolic 82–90 mmHg · 2 of 3 readings have both values");
    for (const count of [0, null, undefined]) {
      expect(importSeriesText(bp({ min_value2: null, max_value2: null, value2_count: count })))
        .toBe("Systolic 128 mmHg · Diastolic unavailable");
    }
    expect(importSeriesText(bp({ metric_type: "weight", min_value: 70, max_value: 70.25, unit: "kg" })))
      .toBe("70–70.3 kg");
    expect(importSeriesText(bp({ metric_type: "steps", min_value: 8000, max_value: 12000, unit: null })))
      .toBe("8000–12000");
  });

  it.each([
    [70.05, "70.0"], [70.15, "70.2"], [70.25, "70.3"], [70.35, "70.3"],
    [70.75, "70.8"], [0.05, "0.1"], [0.15, "0.1"],
    [-70.25, "-70.3"], [-70.35, "-70.3"], [-0.01, "-0.0"], [-0, "0"],
  ] as const)("formats the same fractional boundary on every client: %s", (value, expected) => {
    expect(importSeriesText(bp({ metric_type: "weight", unit: "kg", min_value: value, max_value: value })))
      .toBe(`${expected} kg`);
  });

  it.each(["absent", "null", "empty"])("keeps safe warnings with %s issues", (state) => {
    const p = preview();
    if (state !== "absent") p.issues = state === "null" ? null : [];
    expect(importPreviewIssues(p)).toEqual([]);
    expect(importPreviewWarnings(p)).toEqual(p.warnings);
    expect(p.skipped).toBe(0);
  });

  it("partitions mixed legacy warnings without reflecting diagnostics", () => {
    const p = preview({ warnings: [tail, "ValueError PHI_SENTINEL /srv/patient.xml"] });
    expect(importPreviewIssues(p).map((i) => i.message)).toEqual([generic]);
    expect(importPreviewWarnings(p)).toEqual([tail]);
    expect(JSON.stringify([importPreviewIssues(p), importPreviewWarnings(p)]))
      .not.toMatch(/PHI_SENTINEL|ValueError|\/srv\//);
    p.issues = [issue];
    expect(importPreviewIssues(p)).toEqual([issue]);
    expect(importPreviewWarnings(p)).toEqual([tail]);
    expect(p.skipped).toBe(0);
    p.issues = [];
    expect(importPreviewIssues(p)).toEqual([]);
  });

  it.each([
    "stopped after 20000 readings (very large export)", tail,
    "only the first 1 new readings will be imported (20000 more are ready for a second import)",
    "20000 reading(s) are already in this person's history",
    "refused 1 implausible reading(s)", "only the first 20000 readings were imported",
    "skipped 1 reading(s) already imported",
    "left out 3 reading(s) from a time when stored readings can't be read",
  ])("recognizes operational copy in either legacy channel: %s", (warning) => {
    const p = preview({ warnings: [warning], errors: [warning] });
    expect(importPreviewWarnings(p)).toEqual([warning]);
    expect(importPreviewIssues(p)).toEqual([]);
  });

  it.each([
    `${tail} extra`, `${tail}\n`, "x".repeat(241),
    "refused 0 implausible reading(s)", "refused 01 implausible reading(s)",
    "refused 20001 implausible reading(s)", "refused 99999999999999999999 implausible reading(s)",
    "refused １ implausible reading(s)", "<Record PHI_SENTINEL/>", "/srv/patient.csv",
  ])("refuses unrecognized legacy copy: %s", (warning) => {
    const p = preview({ warnings: [warning] });
    expect(importPreviewWarnings(p)).toEqual([]);
    expect(importPreviewIssues(p).map((i) => i.message)).toEqual([generic]);
  });

  it.each([
    { code: "new_code" }, { column: "PHI_SENTINEL" }, { message: "ValueError PHI_SENTINEL" },
    { value: "/srv/patient.csv" }, { value: "abc\n" }, { value: "x".repeat(81) },
    { row: 0 }, { row: 1.5 }, { row: 2147483648 },
  ])("replaces malformed structured diagnostics with one safe issue: %j", (over) => {
    const p = preview({ issues: [{ ...issue, ...over } as ImportIssue] });
    expect(importPreviewIssues(p).map((i) => i.message)).toEqual([generic]);
  });

  it("honors the supported empty list and caps disclosure without changing counts", () => {
    const p = preview({ skipped: 812, issues: Array.from({ length: 25 }, () => issue),
      errors: ["ValueError PHI_SENTINEL"] });
    expect(importPreviewIssues(p)).toHaveLength(25);
    expect(p.skipped).toBe(812);
    expect(p.rows + p.truncated + p.skipped).toBe(20812);
    expect(importPreviewIssues({ ...p, issues: [] })).toEqual([]);
    expect(importPreviewIssues({ ...p, issues: [...p.issues!, issue] }).map((i) => i.message))
      .toEqual([generic]);
  });

  it.each([
    ["not_number", "enter a number."],
    ["missing_value", "a required value is missing."],
    ["invalid_date", "the date could not be read."],
    ["invalid_bp", "enter blood pressure as two numbers, such as 128/82."],
    ["unsupported_row", "this row could not be read."],
  ] as const)("reconstructs the supported %s reason without raw input", (code, reason) => {
    const supported: ImportIssue = { row: 8, column: "Value", code, value: null, message: `Row 8: ${reason}` };
    expect(importPreviewIssues(preview({ issues: [supported] }))).toEqual([supported]);
    expect(importPreviewIssues(preview({ issues: [{ ...supported, row: null, message: reason }] }))[0].message)
      .toBe(reason);
  });

  it.each([
    ["not_number", "Replace this with a number and import the file again."],
    ["missing_value", "Fill in the missing value and import the file again."],
    ["invalid_date", "Use a date such as 2026-10-16 and import the file again."],
    ["invalid_bp", "Use two numbers separated by / and import the file again."],
    ["unsupported_row", "Check this row against the selected format and import the file again."],
    ["unreadable_file", "Choose the matching export format and try again."],
    ["unknown", "Choose the matching export format and try again."],
  ])("supplies the fixed action for %s", (code, action) => {
    expect(importIssueAction(code)).toBe(action);
  });
});
