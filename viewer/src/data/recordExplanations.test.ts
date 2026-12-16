import { expect, it } from "vitest";
import fixture from "../../../tests/fixtures/record_explanations_portable_unicode.json";
import comparisonConformance from "../../../tests/fixtures/record_comparison_conformance_v1.json";
import { decodeExplanation } from "./recordExplanations";

// Exact same non-BMP envelope/cases as test_shared_non_bmp_portable_character_boundaries.
it.each(["boundary", "schema_only", "schema_over", "aggregate_over"])("matches Python character bounds: %s", (testCase) => {
  const row = structuredClone(fixture);
  expect([...row.result.statements[0].text]).toHaveLength(800);
  expect(row.result.sources.flatMap(s => s.blocks).reduce((n, b) => n + [...b.text].length, 0)).toBe(24_000);
  if (testCase === "schema_only") row.result.sources[0].blocks[0].text = "🧠";
  else if (testCase === "schema_over") row.result.statements[0].text += "🧠";
  else if (testCase === "aggregate_over") row.result.sources[0].blocks[0].text += "🧠";
  if (testCase.endsWith("_over")) expect(decodeExplanation(row)).toBeNull();
  else expect(decodeExplanation(row)).not.toBeNull();
});


it("rejects a portable connection citing only one selected source", () => {
  const row = structuredClone(fixture);
  row.result.statements[0].section = "connections";
  expect(decodeExplanation(row)).toBeNull();
});

function comparisonFixture(): any {
  const row: any = structuredClone(fixture);
  row.request.request.related_sources = row.request.request.related_sources.slice(0, 1);
  row.request.request.block_ids = row.request.request.block_ids.slice(0, 2);
  row.request.request.comparison = true;
  row.request.request.mode = "basic";
  row.request.selected_block_ids = row.request.selected_block_ids.slice(0, 2);
  row.request.revisions = row.request.revisions.slice(0, 2);
  row.links = row.links.slice(0, 2);
  row.origin.sources = row.origin.sources.slice(0, 2);
  row.result.mode = "basic";
  row.result.sources = row.result.sources.slice(0, 2);
  row.result.statements = [];
  row.result.terms = [];
  row.result.references = [];
  row.result.provenance = null;
  row.result.saved_question_indices = [];
  row.result.comparison = {
    method: "literal_fields_v1",
    items: [{
      label: "Selected records",
      status: "cannot_compare",
      reason: "incompatible_sources",
      left_evidence_ids: [row.result.sources[1].blocks[0].id],
      right_evidence_ids: [row.result.sources[0].blocks[0].id],
    }],
  };
  return row;
}

function savedQuestionFixture(): any {
  const row: any = structuredClone(fixture);
  row.result.statements.push({
    section: "questions",
    text: "What follow-up was recorded?",
    evidence_ids: [row.result.sources[0].blocks[0].id],
  });
  row.result.saved_question_indices = [1];
  return row;
}

function conformanceRow(name: string): any {
  const testCase: any = comparisonConformance.cases.find(item => item.name === name)!;
  const row: any = structuredClone(fixture);
  const sources = structuredClone(testCase.sources);
  const blocks = sources.flatMap((source: any) => source.blocks);
  row.family_id = sources[0].family_id;
  row.member_id = sources[0].member_id;
  row.origin.family_id = row.family_id;
  row.origin.member_id = row.member_id;
  row.origin.sources = sources.map((source: any, ordinal: number) => ({ source: source.source, ordinal }));
  row.request.request = {
    source: sources[0].source,
    related_sources: [sources[1].source],
    block_ids: blocks.map((block: any) => block.id),
    refresh: false,
    mode: "basic",
    comparison: true,
  };
  row.request.selected_block_ids = blocks.map((block: any) => block.id);
  row.request.revisions = sources.map((source: any) => ({ source: source.source, revision: source.revision }));
  row.links = sources.map((source: any, ordinal: number) => ({ source: source.source, ordinal }));
  row.result = {
    schema_version: 1,
    mode: "basic",
    sources,
    statements: [],
    terms: [],
    references: [],
    generated_at: "2026-09-22T12:00:00Z",
    historical: true,
    provenance: null,
    comparison: structuredClone(testCase.expected),
    saved_question_indices: [],
  };
  return row;
}

it("accepts valid comparison and saved-question envelopes while keeping legacy fields optional", () => {
  expect(decodeExplanation(comparisonFixture())).not.toBeNull();
  expect(decodeExplanation(savedQuestionFixture())).not.toBeNull();
  const legacy: any = structuredClone(fixture);
  delete legacy.result.comparison;
  delete legacy.result.saved_question_indices;
  delete legacy.request.request.comparison;
  expect(decodeExplanation(legacy)).not.toBeNull();
});

it("rejects comparison evidence on the wrong side, forged ids and invalid status reasons", () => {
  for (const edit of [
    (row: any) => row.result.comparison.items[0].left_evidence_ids = row.result.comparison.items[0].right_evidence_ids,
    (row: any) => row.result.comparison.items[0].right_evidence_ids = ["forged"],
    (row: any) => row.result.comparison.items[0].left_evidence_ids.push(row.result.comparison.items[0].left_evidence_ids[0]),
    (row: any) => row.result.comparison.items[0].reason = "text_only",
    (row: any) => { row.result.comparison.items[0].status = "changed"; row.result.comparison.items[0].reason = "incompatible_sources"; },
    (row: any) => { row.result.comparison.items[0].status = "same"; row.result.comparison.items[0].reason = null; row.result.comparison.items[0].left_evidence_ids = []; },
    (row: any) => row.request.request.comparison = false,
    (row: any) => row.result.mode = "explanation",
  ]) {
    const row = comparisonFixture(); edit(row);
    expect(decodeExplanation(row)).toBeNull();
  }
});

it.each([
  ["incompatible_source_kinds", (row: any) => { row.result.comparison.items[0].status = "changed"; row.result.comparison.items[0].reason = null; }],
  ["unequal_record_values", (row: any) => { row.result.comparison.items[0].status = "same"; }],
  ["unknown_chronology", (row: any) => { row.result.comparison.items[0].reason = "partial_coverage"; }],
  ["partial_coverage", (row: any) => { row.result.comparison.items[0].status = "changed"; row.result.comparison.items[0].reason = null; }],
  ["typed_numeric_representation_same", (row: any) => { row.result.comparison.items[0].status = "changed"; }],
  ["canonical_evidence_mismatch", (row: any) => { row.result.comparison.items[0].status = "changed"; row.result.comparison.items[0].reason = null; }],
  ["nested_numeric_overflow_mismatch", (row: any) => { row.result.comparison.items[0].status = "changed"; row.result.comparison.items[0].reason = null; }],
] as const)("rejects forged %s meaning even with valid sided citations", (name, forge) => {
  const row = conformanceRow(name);
  expect(decodeExplanation(row)).not.toBeNull();
  forge(row);
  expect(decodeExplanation(row)).toBeNull();
});

it("accepts the authoritative unsupported-precision limitation and preserves exact quotes", () => {
  const row = conformanceRow("unsupported_numeric_precision");
  expect(decodeExplanation(row)).not.toBeNull();
  expect(row.result.sources[0].blocks[0].text).toBe("status: 9007199254740993");
  expect(row.result.sources[1].blocks[0].text).toBe("status: 9007199254740992");
});

it("rejects saved indices that are duplicate, outside statements, non-question or basic", () => {
  for (const edit of [
    (row: any) => row.result.saved_question_indices = [1, 1],
    (row: any) => row.result.saved_question_indices = [20],
    (row: any) => row.result.saved_question_indices = [0],
    (row: any) => { row.result.mode = "basic"; row.result.provenance = null; row.result.statements = []; row.result.saved_question_indices = [0]; },
  ]) {
    const row = savedQuestionFixture(); edit(row);
    expect(decodeExplanation(row)).toBeNull();
  }
});
