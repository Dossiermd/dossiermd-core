import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import type { ImportIssue, ImportPreview, ImportRun, ImportSeriesSummary, Member } from "@/lib/types";
import { ImportPreviewCard } from "./ImportPreviewCard";

afterEach(cleanup);

const members: Member[] = [
  {
    id: "mem_self",
    display_name: "Jane Doe",
    relationship_label: null,
    sex: null,
    birth_year: null,
    birth_date: null,
    is_deceased: false,
    deceased_on: null,
    deceased_on_approximate: false,
    blood_type: null,
    is_self: true,
    user_id: "usr_1",
    has_photo: false,
    linked_unit_name: null,
  },
  {
    id: "mem_partner",
    display_name: "John Doe",
    relationship_label: "Partner",
    sex: null,
    birth_year: null,
    birth_date: null,
    is_deceased: false,
    deceased_on: null,
    deceased_on_approximate: false,
    blood_type: null,
    is_self: false,
    user_id: null,
    has_photo: false,
    linked_unit_name: null,
  },
];

const formats = [
  { value: "csv", label: "Generic CSV" },
  { value: "apple_health", label: "Apple Health" },
  { value: "libreview", label: "FreeStyle Libre (LibreView)" },
];

function makePreview(over: Partial<ImportPreview> = {}): ImportPreview {
  return {
    run_id: "run_1",
    member_id: "mem_self",
    format: "apple_health",
    detection: "certain",
    filename: "apple_health_export.zip",
    rows: 4208,
    staged: 4120,
    duplicates: 88,
    skipped: 12,
    truncated: 0,
    rejected: [],
    normalised_units: {},
    span_start: "2026-01-02T08:00:00Z",
    span_end: "2026-08-20T21:00:00Z",
    series: [
      {
        metric_type: "weight",
        custom_metric: null,
        label: "Weight",
        unit: "kg",
        count: 120,
        min_value: 70.2,
        max_value: 74.8,
        first_at: "2026-01-02T08:00:00Z",
        last_at: "2026-08-20T08:00:00Z",
      },
    ],
    warnings: [],
    errors: [],
    limits: { max_import_rows: 10000, max_parse_rows: 20000, max_upload_mb: 25 },
    expires_at: "2026-08-26T08:00:00Z",
    ...over,
  };
}

function makeRun(over: Partial<ImportRun> = {}): ImportRun {
  return {
    id: "run_1",
    member_id: "mem_self",
    format: "apple_health",
    filename: "apple_health_export.zip",
    status: "completed",
    rows: 4208,
    created: 4120,
    duplicates: 88,
    skipped: 12,
    truncated: 0,
    rejected_count: 0,
    source_id: null,
    created_at: "2026-08-25T09:00:00Z",
    completed_at: "2026-08-25T09:00:04Z",
    ...over,
  };
}

const noop = () => {};
const baseProps = {
  members,
  formats,
  onMemberChange: noop,
  onFormatChange: noop,
  onCommit: noop,
  onDone: noop,
};

describe("ImportPreviewCard", () => {
  it("shows all four figures from the server's own addends and labels the button with `staged`", () => {
    render(<ImportPreviewCard {...baseProps} preview={makePreview()} />);

    // New / Already there / Unreadable / In file — "In file" = rows + truncated + skipped.
    expect(screen.getByText("New").nextElementSibling?.textContent).toMatch(/4[,.\s]?120/);
    expect(screen.getByText("Already there").nextElementSibling?.textContent).toBe("88");
    expect(screen.getByText("Unreadable").nextElementSibling?.textContent).toBe("12");
    expect(screen.getByText("In file").nextElementSibling?.textContent).toMatch(/4[,.\s]?220/);

    expect(
      screen.getByRole("button", { name: /^Import [\d,.\s]*readings$/i }).textContent,
    ).toMatch(/4[,.\s]?120/);
  });

  it("shows the unit on a per-metric range — the whole point is catching a lb/kg mis-parse before commit", () => {
    render(<ImportPreviewCard {...baseProps} preview={makePreview()} />);
    // The default fixture's series is weight, 70.2-74.8 kg. Assert the rendered TEXT, not
    // just that `unit` was passed somewhere — deleting the unit interpolation must fail this.
    expect(screen.getByText("70.2–74.8 kg")).toBeTruthy();
  });

  it("renders a per-metric range with no trailing space or stray separator when a series has no unit", () => {
    render(
      <ImportPreviewCard
        {...baseProps}
        preview={makePreview({
          series: [
            {
              metric_type: "steps",
              custom_metric: null,
              label: "Steps",
              unit: null,
              count: 30,
              min_value: 8000,
              max_value: 12000,
              first_at: "2026-01-02T08:00:00Z",
              last_at: "2026-08-20T08:00:00Z",
            },
          ],
        })}
      />,
    );
    expect(screen.getByText("8000–12000")).toBeTruthy();
  });

  it("states the dedup guarantee even when nothing was a duplicate", () => {
    render(
      <ImportPreviewCard {...baseProps} preview={makePreview({ duplicates: 0, rows: 4120 })} />,
    );
    expect(screen.getByText("Nothing here duplicates what you already have.")).toBeTruthy();
  });

  it("itemises refused readings and the tidied units (the block harvested from the retired import dialog)", () => {
    const preview = makePreview({
      rows: 4208,
      staged: 4118,
      rejected: [
        { metric: "weight", value: 940, unit: "kg", measured_at: "2026-03-04T07:00:00Z", reason: "implausible weight" },
        { metric: "heart_rate", value: 0, unit: "bpm", measured_at: null, reason: "implausible heart rate" },
      ],
      normalised_units: { Kilogrammes: "kg" },
    });
    render(<ImportPreviewCard {...baseProps} preview={preview} />);

    expect(screen.getByText("Refused as implausible")).toBeTruthy();
    expect(screen.getByText(/Units tidied:/)).toBeTruthy();
    expect(screen.getByText(/Kilogrammes → kg/)).toBeTruthy();
    expect(screen.getByText(/implausible weight/)).toBeTruthy();
    expect(screen.getByText(/won’t be duplicated/)).toBeTruthy();
  });

  it("degenerate — nothing new: no import button, offers another file", () => {
    render(
      <ImportPreviewCard
        {...baseProps}
        preview={makePreview({ rows: 4208, staged: 0, duplicates: 4208, skipped: 0 })}
      />,
    );
    expect(screen.getByText("Nothing new to import")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /^Import [\d,.\s]*readings$/i })).toBeNull();
    expect(screen.getByRole("button", { name: "Choose another file" })).toBeTruthy();
  });

  it("degenerate — nothing readable: says so and lists the row errors", () => {
    render(
      <ImportPreviewCard
        {...baseProps}
        preview={makePreview({
          rows: 0,
          staged: 0,
          duplicates: 0,
          skipped: 812,
          series: [],
          issues: [{ row: 2, column: "Date/time", code: "invalid_date", value: null,
            message: "Row 2: the date could not be read." }],
        })}
      />,
    );
    expect(screen.getByText("We couldn’t read this file")).toBeTruthy();
    expect(screen.getByRole("button", { name: /rows we couldn’t read/i })).toBeTruthy();
  });

  it("degenerate — partial parse: surfaces whole-file warnings as callouts", () => {
    render(
      <ImportPreviewCard
        {...baseProps}
        preview={makePreview({
          // truncated > 0 forces staged === the cap (10000): the server stages exactly
          // max_import_rows and reports the rest via `truncated` — it never stages a
          // partial-of-the-cap count alongside a nonzero truncated (measurement_import.py
          // plan_import: `truncated = max(0, len(kept) - max_rows)`, `staged = kept[:max_rows]`).
          rows: 10000,
          staged: 10000,
          duplicates: 0,
          skipped: 140,
          truncated: 4200,
          warnings: [
            "only the first 10000 new readings will be imported (4200 more are ready for a second import)",
          ],
        })}
      />,
    );
    expect(
      screen.getByText(
        "only the first 10000 new readings will be imported (4200 more are ready for a second import)",
      ),
    ).toBeTruthy();
    expect(screen.getByText("In file").nextElementSibling?.textContent).toMatch(/14[,.\s]?340/);
  });

  it("shows the uncounted-tail warning verbatim beside considered-prefix figures", () => {
    const warning = "Additional input was not counted; split the file to import the rest.";
    render(<ImportPreviewCard {...baseProps} preview={makePreview({
      rows: 1, staged: 1, duplicates: 0, skipped: 30, truncated: 0,
      warnings: ["stopped after 20000 readings (very large export)", warning],
      errors: Array.from({length: 25}, (_, index) => `row ${index + 2}: unreadable reading`),
    })} />);
    expect(screen.getByText(warning)).toBeTruthy();
    expect(screen.getByText("In file").nextElementSibling?.textContent).toBe("31");
  });

  it("changing the person asks the caller to re-run the preview", () => {
    const onMemberChange = vi.fn();
    render(
      <ImportPreviewCard {...baseProps} onMemberChange={onMemberChange} preview={makePreview()} />,
    );
    fireEvent.change(screen.getByLabelText("Person"), { target: { value: "mem_partner" } });
    expect(onMemberChange).toHaveBeenCalledWith("mem_partner");
  });

  it("offers the confirming format tap only when the server was not certain", () => {
    const { unmount } = render(
      <ImportPreviewCard {...baseProps} preview={makePreview({ detection: "certain" })} />,
    );
    expect(screen.queryByLabelText("Read as")).toBeNull();
    unmount();

    const onFormatChange = vi.fn();
    render(
      <ImportPreviewCard
        {...baseProps}
        onFormatChange={onFormatChange}
        preview={makePreview({ detection: "ask", format: "csv" })}
      />,
    );
    fireEvent.change(screen.getByLabelText("Read as"), { target: { value: "libreview" } });
    expect(onFormatChange).toHaveBeenCalledWith("libreview");
  });

  it("switches to the completed state, reading its figures from the run", () => {
    render(
      <ImportPreviewCard
        {...baseProps}
        preview={makePreview()}
        result={makeRun({ created: 4120 })}
      />,
    );
    expect(screen.getByText(/readings imported$/)).toBeTruthy();
    expect(screen.queryByLabelText("Person")).toBeNull();
    expect(screen.getByRole("button", { name: "Import another file" })).toBeTruthy();
  });
});

// Twins: Android ImportPreviewScreenshotTest ↔ iOS ImportDataScreen device walkthrough.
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
const bp = (over: Partial<ImportSeriesSummary> = {}): ImportSeriesSummary => ({
  metric_type: "blood_pressure", custom_metric: null, label: "Blood pressure", unit: "mmHg",
  count: 1, min_value: 128, max_value: 128, min_value2: 82, max_value2: 82, value2_count: 1,
  first_at: "2026-10-16T12:00:00Z", last_at: "2026-10-16T12:00:00Z", ...over,
});
const rowIssue: ImportIssue = { row: 8, column: "Value", code: "not_number", value: "abc",
  message: "Row 8: 'abc' isn't a number." };
const generic = "We couldn't read this file. Check its format and try again.";

it("shows both BP values before and after commit", () => {
  const preview = makePreview({ series: [bp({})] });
  const view = render(<ImportPreviewCard {...baseProps} preview={preview} />);
  expect(screen.getByText("128/82 mmHg")).toBeTruthy();
  view.rerender(<ImportPreviewCard {...baseProps} preview={preview} result={makeRun()} />);
  expect(screen.getByText("128/82 mmHg")).toBeTruthy();
});

// An unsaved series has no range of the person's own, so the preview draws no status chip.
// (The old `importSeriesStatus` helper was dead code and is gone; Android/iOS twins follow.)
it.each([[118, 95], [85, 55], [118, 75]] as const)(
  "draws no status for %s/%s without a delivered policy, before and after commit", (sys, dia) => {
    const preview = makePreview({ series: [bp({
      min_value: sys, max_value: sys, min_value2: dia, max_value2: dia,
    })] });
    const view = render(<ImportPreviewCard {...baseProps} preview={preview} />);
    const assertNoStatus = () => {
      expect(screen.getByText(`${sys}/${dia} mmHg`)).toBeTruthy();
      expect(screen.queryByText(/^High$|^Low$|Within reference range/)).toBeNull();
    };
    assertNoStatus();
    view.rerender(<ImportPreviewCard {...baseProps} preview={preview} result={makeRun()} />);
    assertNoStatus();
  });

it("shows row, field, reason and repair guidance", () => {
  render(<ImportPreviewCard {...baseProps} preview={makePreview({
    skipped: 812, issues: [rowIssue], errors: ["row 8: ValueError PHI_SENTINEL /srv/patient.csv"],
  })} />);
  fireEvent.click(screen.getByText("812 rows we couldn’t read"));
  expect(screen.getByText("Row 8: 'abc' isn't a number.")).toBeTruthy();
  expect(screen.getByText("Value")).toBeTruthy();
  expect(screen.getByText("Replace this with a number and import the file again.")).toBeTruthy();
  expect(screen.getByText("Showing the first 1.")).toBeTruthy();
  expect(screen.queryByText(/PHI_SENTINEL|ValueError|\/srv\//)).toBeNull();
});

it("keeps the independent extrema of 128/90 and 140/82 separate and wraps partial coverage", () => {
  render(<ImportPreviewCard {...baseProps} preview={makePreview({
    series: [bp({ count: 3, max_value: 140, max_value2: 90, value2_count: 2 })],
  })} />);
  expect(screen.getByText("Systolic 128–140 mmHg · Diastolic 82–90 mmHg · 2 of 3 readings have both values")).toBeTruthy();
  expect(screen.queryByText(/128\/82|140\/90|Within reference range|^High$|^Low$/)).toBeNull();
});

it.each([0, null, undefined])("labels missing or unknown diastolic coverage (%s)", (count) => {
  render(<ImportPreviewCard {...baseProps} preview={makePreview({
    series: [bp({ min_value2: null, max_value2: null, value2_count: count })],
  })} />);
  expect(screen.getByText("Systolic 128 mmHg · Diastolic unavailable")).toBeTruthy();
  expect(screen.queryByText("Within reference range")).toBeNull();
});

it("discloses 25 of 812 issues, preserves duplicate messages and every figure", () => {
  const error = vi.spyOn(console, "error");
  render(<ImportPreviewCard {...baseProps} preview={makePreview({
    skipped: 812, issues: Array.from({ length: 25 }, () => rowIssue),
  })} />);
  fireEvent.click(screen.getByText("812 rows we couldn’t read"));
  expect(screen.getAllByText(rowIssue.message)).toHaveLength(25);
  expect(screen.getByText("Showing the first 25.")).toBeTruthy();
  expect(screen.getByText("Unreadable").nextElementSibling?.textContent).toBe("812");
  expect(screen.getByText("In file").nextElementSibling?.textContent).toBe("5,020");
  expect(error.mock.calls.flat().join(" ")).not.toMatch(/same key/);
  error.mockRestore();
});

it.each(["errors", "warnings"] as const)("renders a generic file problem for legacy %s", (field) => {
  render(<ImportPreviewCard {...baseProps} preview={makePreview({
    skipped: 0, [field]: ["ValueError PHI_SENTINEL /srv/patient.xml", "<Record PHI_SENTINEL/>"],
  })} />);
  expect(screen.getByText("File problem")).toBeTruthy();
  expect(screen.getAllByText(generic)).toHaveLength(1);
  expect(screen.queryByText(/0 rows|PHI_SENTINEL|ValueError|\/srv\//)).toBeNull();
});

it.each(["absent", "null", "empty"])("warning-only capped preview keeps its explanation: %s", (state) => {
  const preview = JSON.parse(warningPreviewJSON) as ImportPreview;
  if (state !== "absent") preview.issues = state === "null" ? null : [];
  render(<ImportPreviewCard {...baseProps} preview={preview} />);
  for (const warning of preview.warnings) expect(screen.getByText(warning)).toBeTruthy();
  expect(screen.getByText("Unreadable").nextElementSibling?.textContent).toBe("0");
  expect(screen.queryByText(generic)).toBeNull();
  expect(screen.queryByText("File problem")).toBeNull();
  expect(screen.queryByText("Replace this with a number and import the file again.")).toBeNull();
  expect(screen.queryByText("Choose the matching export format and try again.")).toBeNull();
  expect(screen.queryByRole("button", { name: /rows we couldn’t read/ })).toBeNull();
});

it("retains the safe notices beside one generic issue for a malicious legacy warning", () => {
  const preview = JSON.parse(warningPreviewJSON) as ImportPreview;
  preview.warnings.push("ValueError PHI_SENTINEL /srv/patient.xml");
  render(<ImportPreviewCard {...baseProps} preview={preview} />);
  for (const warning of preview.warnings.slice(0, 3)) expect(screen.getByText(warning)).toBeTruthy();
  expect(screen.getAllByText(generic)).toHaveLength(1);
  expect(screen.getByText("File problem")).toBeTruthy();
  expect(screen.queryByText(/PHI_SENTINEL|ValueError|\/srv\//)).toBeNull();
  expect(screen.getByText("Unreadable").nextElementSibling?.textContent).toBe("0");
});

// Twins: Android ImportPreviewScreenshotTest; iOS ImportDataScreen large-text walkthrough.
it("lets import actions wrap and grow instead of keeping the default one-line button height", () => {
  const view = render(<ImportPreviewCard {...baseProps} preview={makePreview()} />);
  const assertWrapping = (name: string) => {
    const button = screen.getByRole("button", { name });
    for (const name of ["whitespace-normal", "h-auto", "min-h-10", "max-w-full"]) {
      expect(button.classList.contains(name)).toBe(true);
    }
    for (const name of ["whitespace-nowrap", "h-10"]) {
      expect(button.classList.contains(name)).toBe(false);
    }
  };
  assertWrapping("Import 4,120 readings");
  view.rerender(<ImportPreviewCard {...baseProps} preview={makePreview({ staged: 0 })} />);
  assertWrapping("Choose another file");
  view.rerender(<ImportPreviewCard {...baseProps} preview={makePreview()} result={makeRun()} />);
  assertWrapping("Import another file");
});
