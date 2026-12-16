import { describe, expect, it } from "vitest";
import type { Schemas } from "@/lib/schema";
import {
  comparisonReasonText,
  recordExplanationFacts,
  recordExplanationSourceValue,
  recordExplanationEvidenceNumbers,
  recordExplanationFieldLabel,
  recordExplanationSections,
  recordExplanationTitle,
  recordExplanationDate,
  recordExplanationValue,
  showRecordExplanationField,
} from "./recordExplanationPresentation";

const source = (kind: Schemas["SourceRef"]["kind"] = "record"): Schemas["SourceSnapshot"] => ({
  source: { kind, id: "10000000-0000-4000-8000-000000000001" },
  family_id: "20000000-0000-4000-8000-000000000001",
  member_id: "30000000-0000-4000-8000-000000000001",
  record_type: kind === "record" ? "condition" : null,
  title: kind === "document" ? "2026_Clinic-letter.final.pdf" : "Recorded condition",
  occurred_on: "2026-08-15",
  canonical: kind === "document" ? { filename: "2026_Clinic-letter.final.pdf" } : {},
  revision: "fixture",
  blocks: [
    {
      id: `${kind}:source/title/0`,
      source: { kind, id: "10000000-0000-4000-8000-000000000001" },
      label: "Title",
      text: "title: Recorded condition",
      field_path: "/title",
    },
  ],
  coverage: {
    scope: kind === "document" ? "extracted_text" : "structured_record",
    completeness: "complete",
    method: null,
    pages_total: null,
    pages_read: null,
    text_truncated: false,
    warnings: [],
  },
});

describe("record explanation presentation", () => {
  it("distinguishes missing, false and zero without changing literal strings", () => {
    expect(recordExplanationValue(null)).toBe("Not recorded");
    expect(recordExplanationValue(undefined)).toBe("Not recorded");
    expect(recordExplanationValue("")).toBe("Not recorded");
    expect(recordExplanationValue(false)).toBe("No");
    expect(recordExplanationValue(true)).toBe("Yes");
    expect(recordExplanationValue(0)).toBe("0");
    expect(recordExplanationValue("1e3")).toBe("1e3");
  });

  it("uses patient labels and hides operational metadata", () => {
    expect(recordExplanationFieldLabel("ref_low")).toBe("Recorded lower reference");
    expect(recordExplanationFieldLabel("ended_on")).toBe("End date");
    expect(recordExplanationFieldLabel("intake_timing")).toBe("How it was taken");
    expect(showRecordExplanationField("status")).toBe(true);
    for (const key of ["id", "member_id", "parse_status", "exclude_from_processing", "occurred_on_approximate", "flag_source"]) {
      expect(showRecordExplanationField(key), key).toBe(false);
    }
  });

  // TWIN: Android/iOS explanation field labels.
  it("labels a lab result's range source and hides the report-flag channel", () => {
    expect(recordExplanationFieldLabel("ref_source")).toBe("Reference range source");
    expect(showRecordExplanationField("ref_source")).toBe(true);
    expect(showRecordExplanationField("report_flag")).toBe(false);
    const snapshot = source("lab_panel");
    const payload = '{"analyte":"potassium","value":6.9,"unit":"mmol/L","ref_source":"suggested","flag":"critical_high","flag_source":"user","report_flag":"critical_high"}';
    const block = { ...snapshot.blocks[0], field_path: "/results/0", text: `results: ${payload}` };
    expect(recordExplanationFacts(block, snapshot).map((f) => [f.label, f.value])).toEqual([
      ["POTASSIUM", "6.9 mmol/L"],
      ["Reference range source", "suggested"],
      ["Recorded flag", "critical_high"],
    ]);
  });

  it("humanizes only the literal document filename and keeps structured titles", () => {
    expect(recordExplanationTitle(source("document"))).toEqual({
      title: "2026 Clinic letter.final",
      exactFilename: "2026_Clinic-letter.final.pdf",
    });
    expect(recordExplanationTitle({ ...source("document"), title: ".pdf", canonical: { filename: ".pdf" } }).title).toBe("Document");
    expect(recordExplanationTitle(source())).toEqual({ title: "Recorded condition", exactFilename: null });
  });

  it("keeps a document's custom heading verbatim and its original filename available", () => {
    const doc = source("document");
    expect(recordExplanationTitle({ ...doc, canonical: { ...doc.canonical, display_name: "Sleep_test-results.final" } }))
      .toEqual({ title: "Sleep_test-results.final", exactFilename: "2026_Clinic-letter.final.pdf" });
  });

  it("keeps a selected document's saved title when the canonical metadata was omitted", () => {
    const doc = source("document");
    expect(recordExplanationTitle({ ...doc, title: "Sleep_test-results.final", canonical: {},
      coverage: { ...doc.coverage, scope: "selected_passages", completeness: "partial" } }))
      .toEqual({ title: "Sleep_test-results.final", exactFilename: null });
  });

  it("orders only populated generated sections with source-specific plan copy", () => {
    const statements: Schemas["ExplanationStatement"][] = [
      { section: "questions", text: "Question", evidence_ids: [source().blocks[0].id] },
      { section: "next_steps", text: "Plan", evidence_ids: [source().blocks[0].id] },
      { section: "summary", text: "Summary", evidence_ids: [source().blocks[0].id] },
    ];
    expect(recordExplanationSections(statements, [{ term: "Term", evidence_ids: [source().blocks[0].id], reference_id: "ref" }], "record").map(s => s.label)).toEqual([
      "What this record says",
      "Terms explained",
      "Plan recorded in this record",
      "Questions to take to an appointment",
    ]);
    expect(recordExplanationSections(statements, [], "document").map(s => s.label)).toEqual([
      "What this record says",
      "Plan recorded in the document",
      "Questions to take to an appointment",
    ]);
  });

  it("assigns stable one-based evidence numbers from source and block order", () => {
    const first = source();
    const second = { ...source("document"), source: { kind: "document" as const, id: "10000000-0000-4000-8000-000000000002" } };
    second.blocks = [
      { ...second.blocks[0], id: "document:second/text/0", source: second.source },
      { ...second.blocks[0], id: "document:second/text/20", source: second.source },
    ];
    expect([...recordExplanationEvidenceNumbers([first, second])]).toEqual([
      [first.blocks[0].id, 1],
      [second.blocks[0].id, 2],
      [second.blocks[1].id, 3],
    ]);
  });

  it("has patient copy for every frozen comparison limitation", () => {
    const reasons: Schemas["ComparisonReason"][] = [
      "chronology_unknown", "chronology_equal", "chronology_reversed", "incompatible_sources",
      "identity_not_established", "ambiguous_match", "incompatible_units", "partial_coverage",
      "unsupported_numeric_precision", "not_recorded_in_selection", "text_only",
    ];
    expect(reasons.map(comparisonReasonText)).toEqual([
      "The dates do not establish which record came earlier.",
      "The records have the same date, so they do not establish an earlier and later result.",
      "The selected earlier record is dated after the current record.",
      "These selected record types cannot be compared directly.",
      "The selected entries cannot be confirmed as the same clinical item.",
      "More than one selected item could be a match.",
      "The recorded units are different and were not converted.",
      "Only part of one or both records was selected or available.",
      "A selected number is too large for every reader to compare safely.",
      "Not recorded in this selection",
      "This compares literal selected text only.",
    ]);
  });
});


it("preserves nested number tokens and escaped numeric strings without technical fields", () => {
  const snapshot = source();
  const payload = String.raw`{"nested":{"value":9007199254740993,"text":"9007199254740993","escaped":"quote \" then 123","array":[0.123456789012345678901,false,null]},"id":"hidden"}`;
  const block = {...snapshot.blocks[0], field_path: "/details", text: `details: ${payload}`};
  const facts = recordExplanationFacts(block, snapshot);
  expect(facts).toHaveLength(1);
  expect(facts[0].value).toContain('"value":9007199254740993');
  expect(facts[0].value).toContain('"text":"9007199254740993"');
  expect(facts[0].value).toContain('[0.123456789012345678901,false,null]');
});
it.each(['{"value":9007199254740993,}', '{"value":NaN}', '{"value":1}{}'])("keeps malformed selected JSON literal: %s", payload => {
  const snapshot = source();
  const block = {...snapshot.blocks[0], field_path: "/details", text: `details: ${payload}`};
  expect(recordExplanationFacts(block, snapshot)[0].value).toBe(payload);
});
it("keeps canonical numeric-looking strings literal and never reads unselected facts", () => {
  const snapshot = source(); snapshot.canonical = {value: "1e3", secret: "unselected"};
  const block = {...snapshot.blocks[0], field_path: "/value", text: "value: 1e3"};
  expect(recordExplanationFacts(block, snapshot).map(fact => fact.value)).toEqual(["1e3"]);
});

it("preserves unknown source enum text even when it names an object property", () => {
  expect(recordExplanationSourceValue("toString")).toBe("toString");
});

it('preserves a document paragraph that happens to begin like a structured field prefix', () => {
  const snapshot = source('document');
  const block = {...snapshot.blocks[0], field_path: '/text/0', text: 'text: false'};
  expect(recordExplanationFacts(block, snapshot)[0].value).toBe('text: false');
});

describe("record explanation dates", () => {
  it.each([
    ["year", 2015, false, "2015"],
    ["year", 2015, true, "Around 2015"],
    ["unknown", null, false, "Date unknown"],
  ] as const)("renders canonical %s/%s/%s without an invented day", (precision, year, approximate, label) => {
    const saved = source();
    saved.occurred_on = null;
    saved.canonical = { date_precision: precision, occurred_year: year, occurred_on_approximate: approximate };
    expect(recordExplanationDate(saved)).toBe(label);
    expect(showRecordExplanationField("date_precision")).toBe(false);
    expect(showRecordExplanationField("occurred_year")).toBe(false);
  });

  it("keeps missing legacy selection metadata qualified", () => {
    const saved = source();
    saved.canonical = {};
    saved.coverage = { ...saved.coverage, scope: "selected_passages", completeness: "partial" };
    expect(recordExplanationDate(saved)).toContain("date certainty unavailable");
  });
});
