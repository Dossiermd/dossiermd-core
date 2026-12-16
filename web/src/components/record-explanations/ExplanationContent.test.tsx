import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import type { Schemas } from "@/lib/schema";
import comparisonConformance from "../../../../tests/fixtures/record_comparison_conformance_v1.json";
import { ExplanationContent, OriginalSourceFields } from "./ExplanationContent";
import { SourceEvidence } from "./SourceEvidence";

const result: Schemas["ExplanationResult"] = {
  schema_version: 1,
  mode: "explanation",
  generated_at: "2026-09-21T12:00:00Z",
  historical: false,
  provenance: null,
  sources: [
    {
      source: { kind: "record", id: "10000000-0000-4000-8000-000000000001" },
      family_id: "20000000-0000-4000-8000-000000000001",
      member_id: "30000000-0000-4000-8000-000000000001",
      record_type: "condition",
      title: "Specialist note",
      occurred_on: "2026-08-15",
      canonical: { title: "Possible condition X" },
      revision: "synthetic-revision",
      coverage: {
        scope: "structured_record",
        completeness: "complete",
        method: null,
        pages_total: null,
        pages_read: null,
        text_truncated: false,
        warnings: [],
      },
      blocks: [
        {
          id: "record:title",
          source: { kind: "record", id: "10000000-0000-4000-8000-000000000001" },
          label: "Title",
          text: "Possible condition X.",
          field_path: "/title",
        },
      ],
    },
  ],
  statements: [
    {
      section: "summary",
      text: "The note says this is a possibility, not a confirmed diagnosis.",
      evidence_ids: ["record:title"],
    },
  ],
  terms: [],
  references: [],
};

describe("ExplanationContent", () => {
  it("labels exact evidence with its saved source title and date", () => {
    render(<SourceEvidence evidence={result.sources[0].blocks[0]} source={result.sources[0]} onClose={vi.fn()} />);
    expect(screen.getByText("Specialist note · 08/15/2026")).toBeDefined();
    expect(screen.getByText(result.sources[0].blocks[0].text)).toBeDefined();
  });

  it("opens only the selected evidence without turning possibility into a diagnosis", async () => {
    const user = userEvent.setup();
    const onEvidence = vi.fn();

    render(
      <ExplanationContent
        result={result}
        onEvidence={onEvidence}
        onOpenSource={vi.fn()}
      />,
    );

    expect(screen.getByRole("heading", { name: "Specialist note", level: 1 })).toBeDefined();
    await user.click(screen.getByRole("button", { name: /view source .* for/i }));
    expect(onEvidence).toHaveBeenCalledWith(result.sources[0].blocks[0]);
    expect(screen.queryByText("X is confirmed")).toBeNull();
  });

  it.each(["basic", "explanation"] as const)("renders server-shaped structured evidence as readable selected facts in %s mode", async (mode) => {
    const user = userEvent.setup();
    const structuredBlock: Schemas["EvidenceBlock"] = {
      id: "lab:results:0",
      source: { kind: "lab_panel", id: "12000000-0000-4000-8000-000000000001" },
      label: "results",
      field_path: "/results/0",
      text: 'results: {"analyte": "ldl", "flag": "high", "id": "result-1", "notes": "Repeat fasting", "ref_high": 3.0, "ref_low": 0, "ref_text": null, "unit": "mmol/L", "value": 3.4, "value_text": "3.4 (calculated)"}',
    };
    const relatedBlock: Schemas["EvidenceBlock"] = {
      id: "regimen:dose",
      source: { kind: "supplement", id: "13000000-0000-4000-8000-000000000001" },
      label: "dose",
      field_path: "/dose",
      text: "dose: 500",
    };
    const primary = {
      ...result.sources[0],
      source: structuredBlock.source,
      record_type: null,
      title: "Lipid panel",
      canonical: { secret_unselected_value: "must stay hidden" },
      blocks: [structuredBlock],
    } satisfies Schemas["SourceSnapshot"];
    const related = {
      ...result.sources[0],
      source: relatedBlock.source,
      record_type: null,
      title: "Metformin",
      canonical: { another_unselected_value: "must also stay hidden" },
      blocks: [relatedBlock, {...relatedBlock, id: "regimen:dose-unit", label: "Dose unit", field_path: "/dose_unit", text: "dose_unit: mg"}, {...relatedBlock, id: "regimen:frequency", label: "Frequency", field_path: "/frequency", text: "frequency: once_daily"}],
    } satisfies Schemas["SourceSnapshot"];
    const basic = { ...result, mode, sources: [primary, related], statements: mode === "basic" ? [] : [{ section: "summary" as const, text: "The selected records contain results and medication details.", evidence_ids: [structuredBlock.id] }] };

    function ExactEvidenceHarness() {
      const [evidence, setEvidence] = useState<Schemas["EvidenceBlock"] | null>(null);
      return (
        <>
          <ExplanationContent result={basic} onEvidence={setEvidence} />
          {evidence && <SourceEvidence evidence={evidence} onClose={() => setEvidence(null)} />}
        </>
      );
    }

    render(<ExactEvidenceHarness />);
    if (mode === "explanation") await user.click(screen.getByText("Selected source details"));
    expect(screen.getByText("LDL")).toBeDefined();
    expect(screen.getByText("3.4 mmol/L")).toBeDefined();
    expect(screen.queryByText("result-1")).toBeNull();
    expect(screen.getByText("3.4 (calculated)")).toBeDefined();
    expect(screen.getByText("high")).toBeDefined();
    expect(screen.getByText("Repeat fasting")).toBeDefined();
    expect(screen.getByText("3.0")).toBeDefined();
    expect(screen.getByText("0")).toBeDefined();
    expect(screen.getByText("Not recorded")).toBeDefined();
    expect(screen.getByText("500")).toBeDefined();
    expect(screen.getByText("mg")).toBeDefined();
    expect(screen.getByText("Once daily")).toBeDefined();
    expect(screen.getByRole("region", {name: "Selected details: Metformin"}).textContent).toContain("500");
    expect(screen.queryByText(/must stay hidden/i)).toBeNull();
    expect(screen.queryByText(/\{"analyte"/)).toBeNull();

    await user.click(screen.getByRole("button", { name: "View source 1 for LDL" }));
    expect(screen.getByText(structuredBlock.text)).toBeDefined();
    expect(screen.getByText("This is the exact selected source field used as evidence.")).toBeDefined();
    expect(screen.queryByText(/extracted passage|original file/)).toBeNull();
  });

  it("preserves numeric and JSON-looking free text exactly", () => {
    const recordBody: Schemas["EvidenceBlock"] = {
      id: "record:body",
      source: result.sources[0].source,
      label: "body",
      field_path: "/body",
      text: "body: 1e3",
    };
    const documentPassage: Schemas["EvidenceBlock"] = {
      id: "document:page:1",
      source: { kind: "document", id: "11000000-0000-4000-8000-000000000001" },
      label: "Page 1",
      field_path: "/pages/0",
      text: '["possible", "not confirmed"]',
    };
    const literalFalse: Schemas["EvidenceBlock"] = {
      id: "record:notes",
      source: result.sources[0].source,
      label: "notes",
      field_path: "/notes",
      text: "notes: false",
    };
    render(
      <ExplanationContent
        result={{
          ...result,
          mode: "basic",
          statements: [],
          sources: [
            { ...result.sources[0], blocks: [recordBody, literalFalse] },
            {
              ...result.sources[0],
              source: documentPassage.source,
              record_type: null,
              title: "Clinic letter",
              blocks: [documentPassage],
            },
          ],
        }}
        onEvidence={vi.fn()}
      />,
    );

    expect(screen.getByText("1e3")).toBeDefined();
    expect(screen.getByText("false")).toBeDefined();
    expect(screen.queryByText("1000")).toBeNull();
    expect(screen.getByText('["possible", "not confirmed"]')).toBeDefined();
    expect(screen.queryByText('["possible","not confirmed"]')).toBeNull();
  });

  it("describes extraction coverage without inventing unreadable pages", () => {
    const cases: Array<{ coverage: Schemas["SourceCoverage"]; expected: string[] }> = [
      {
        coverage: {
          scope: "extracted_text",
          completeness: "complete",
          method: "text",
          pages_total: 8,
          pages_read: 8,
          text_truncated: true,
          warnings: ["Text was capped at the extraction limit."],
        },
        expected: ["Text was extracted from all 8 pages.", "Some extracted text was truncated.", "Text was capped at the extraction limit."],
      },
      {
        coverage: {
          scope: "selected_passages",
          completeness: "complete",
          method: "text",
          pages_total: 8,
          pages_read: 8,
          text_truncated: false,
          warnings: [],
        },
        expected: ["This explanation uses selected passages from the source."],
      },
      {
        coverage: {
          scope: "extracted_text",
          completeness: "unknown",
          method: "text",
          pages_total: 1,
          pages_read: 1,
          text_truncated: false,
          warnings: [],
        },
        expected: ["Text was extracted from all 1 pages.", "The completeness of this saved source is unknown."],
      },
      {
        coverage: {
          scope: "selected_passages",
          completeness: "unknown",
          method: "portable_import",
          pages_total: null,
          pages_read: null,
          text_truncated: false,
          warnings: ["Current source evidence is unavailable."],
        },
        expected: ["The completeness of this saved source is unknown.", "Current source evidence is unavailable."],
      },
      {
        coverage: {
          scope: "selected_passages",
          completeness: "partial",
          method: "ocr",
          pages_total: 8,
          pages_read: 3,
          text_truncated: false,
          warnings: ["Pages 4–8 did not contain readable text."],
        },
        expected: ["Readable text was extracted from 3 of 8 pages.", "Pages 4–8 did not contain readable text."],
      },
    ];

    for (const [index, item] of cases.entries()) {
      const view = render(
        <ExplanationContent
          result={{ ...result, sources: [{ ...result.sources[0], source: { ...result.sources[0].source, kind: "document" }, title: `Coverage ${index}`, coverage: item.coverage }] }}
          onEvidence={vi.fn()}
        />,
      );
      for (const copy of item.expected) expect(screen.getByText(copy)).toBeDefined();
      view.unmount();
    }
  });

  it.each(["record", "lab_panel", "supplement"] as const)("describes selected %s fields without claiming page extraction", (kind) => {
    render(<ExplanationContent result={{ ...result, sources: [{ ...result.sources[0], source: { ...result.sources[0].source, kind }, coverage: { ...result.sources[0].coverage, scope: "selected_passages", completeness: "partial" } }] }} onEvidence={vi.fn()} />);
    expect(screen.getByText("This explanation uses selected fields from the source.")).toBeDefined();
    expect(screen.queryByText(/extracted|pages|Partial extraction/i)).toBeNull();
  });

  it("distinguishes a document passage selection from its known complete page extraction", () => {
    render(<ExplanationContent result={{ ...result, sources: [{ ...result.sources[0], source: { ...result.sources[0].source, kind: "document" }, coverage: { ...result.sources[0].coverage, scope: "selected_passages", completeness: "partial", pages_total: 8, pages_read: 8, method: "text" } }] }} onEvidence={vi.fn()} />);
    expect(screen.getByText("This explanation uses selected passages from the source.")).toBeDefined();
    expect(screen.getByText("Text was extracted from all 8 pages.")).toBeDefined();
    expect(screen.queryByText(/some available pages|Partial extraction/i)).toBeNull();
  });

  it("opens term-only evidence and exposes a validated reference link", async () => {
    const user = userEvent.setup();
    const onEvidence = vi.fn();
    render(
      <ExplanationContent
        result={{
          ...result,
          statements: [],
          terms: [{ term: "Possible", evidence_ids: ["record:title"], reference_id: "ref-1" }],
          references: [{
            id: "ref-1",
            definition: "Not established as certain.",
            review_status: "clinical_reviewed",
            reviewed_on: "2026-09-01",
            source_title: "Clinical glossary",
            source_url: "https://example.test/glossary/possible",
            version: "1",
          }],
        }}
        onEvidence={onEvidence}
      />,
    );

    await user.click(screen.getByRole("button", { name: "View source 1 for Title" }));
    expect(onEvidence).toHaveBeenCalledWith(result.sources[0].blocks[0]);
    expect(screen.getByRole("link", { name: "Clinical glossary" }).getAttribute("href")).toBe(
      "https://example.test/glossary/possible",
    );
  });

});


it.each([{ pages_total: 8, pages_read: null, expected: "8 pages total." }, { pages_total: null, pages_read: 3, expected: "Readable text was extracted from 3 pages." }])("preserves independent page counts: $expected", ({pages_total, pages_read, expected}) => {
  render(<ExplanationContent result={{...result, sources: [{...result.sources[0], source: {...result.sources[0].source, kind: "document"}, coverage: {...result.sources[0].coverage, pages_total, pages_read, completeness: "unknown"}}]}} onEvidence={vi.fn()} />);
  expect(screen.getByText(expected)).toBeDefined();
});

const presentationProvenance: Schemas["GenerationProvenance"] = {
  model: "synthetic",
  model_revision: null,
  prompt_version: "record-explanation-v1",
  profile_version: "fixture",
  tokenizer_revision: "fixture",
  evidence_builder_version: "1",
  reference_versions: {},
};

function presentationSource(
  kind: Schemas["SourceRef"]["kind"],
  id: string,
  title: string,
  blocks: Schemas["EvidenceBlock"][],
  changes: Partial<Schemas["SourceSnapshot"]> = {},
): Schemas["SourceSnapshot"] {
  return {
    source: { kind, id },
    family_id: "20000000-0000-4000-8000-000000000001",
    member_id: "30000000-0000-4000-8000-000000000001",
    record_type: kind === "record" ? "condition" : null,
    title,
    occurred_on: "2026-08-15",
    canonical: {},
    revision: `fixture-${id}`,
    blocks,
    coverage: {
      scope: kind === "document" ? "extracted_text" : "structured_record",
      completeness: "complete",
      method: null,
      pages_total: null,
      pages_read: null,
      text_truncated: false,
      warnings: [],
    },
    ...changes,
  };
}

function presentationResult(
  source: Schemas["SourceSnapshot"],
  changes: Partial<Schemas["ExplanationResult"]> = {},
): Schemas["ExplanationResult"] {
  return {
    schema_version: 1,
    mode: "basic",
    sources: [source],
    statements: [],
    terms: [],
    references: [],
    generated_at: "2026-09-21T12:00:00Z",
    historical: false,
    provenance: null,
    comparison: null,
    saved_question_indices: [],
    ...changes,
  };
}

describe("guided record presentation", () => {
  it("uses honest basic copy, readable document paragraphs and byte-exact evidence", async () => {
    const ref = { kind: "document" as const, id: "11000000-0000-4000-8000-000000000001" };
    const block: Schemas["EvidenceBlock"] = {
      id: `document:${ref.id}/text/0`,
      source: ref,
      label: "Passage 1",
      text: "First recorded paragraph.\n\nSecond recorded paragraph.",
      field_path: "/text/0",
    };
    const document = presentationSource("document", ref.id, "Clinic_letter.pdf", [block], {
      source: ref,
      canonical: { filename: "Clinic_letter.pdf", parse_status: "parsed", exclude_from_processing: false },
    });
    const onEvidence = vi.fn();
    const user = userEvent.setup();
    render(<ExplanationContent result={presentationResult(document)} onEvidence={onEvidence} />);

    expect(screen.getByRole("heading", { name: "Original text and details" })).toBeDefined();
    expect(screen.getByText("A plain-language explanation isn’t available for this record yet.")).toBeDefined();
    expect(screen.getByText("First recorded paragraph.")).toBeDefined();
    expect(screen.getByText("Second recorded paragraph.")).toBeDefined();
    expect(screen.queryByRole("heading", { name: "Questions to take to an appointment" })).toBeNull();
    expect(screen.queryByText("parse_status")).toBeNull();
    expect(screen.queryByText("exclude_from_processing")).toBeNull();
    await user.click(screen.getByRole("button", { name: "View source 1 for Passage 1" }));
    expect(onEvidence).toHaveBeenCalledWith(block);
  });

  it("renders labs, condition status and regimen details without exposing technical metadata", () => {
    const labRef = { kind: "lab_panel" as const, id: "12000000-0000-4000-8000-000000000001" };
    const labBlock: Schemas["EvidenceBlock"] = {
      id: `lab_panel:${labRef.id}/results/0/0`, source: labRef, label: "results", field_path: "/results/0",
      text: 'results: {"analyte":"ldl","value":0,"value_text":null,"unit":"mmol/L","ref_low":0,"ref_high":3,"ref_text":"Target below 3","flag":"normal","fasting":false,"id":"hidden-child-id"}',
    };
    const conditionRef = { kind: "record" as const, id: "10000000-0000-4000-8000-000000000002" };
    const conditionBlocks: Schemas["EvidenceBlock"][] = [
      { id: `record:${conditionRef.id}/status/0`, source: conditionRef, label: "status", field_path: "/status", text: "status: inactive" },
      { id: `record:${conditionRef.id}/ended_on/0`, source: conditionRef, label: "ended_on", field_path: "/ended_on", text: "ended_on: null" },
      { id: `record:${conditionRef.id}/id/0`, source: conditionRef, label: "id", field_path: "/id", text: "id: hidden-top-level-id" },
      { id: `record:${conditionRef.id}/member_id/0`, source: conditionRef, label: "member id", field_path: "/member_id", text: "member_id: hidden-top-level-member" },
      { id: `record:${conditionRef.id}/exclude_from_processing/0`, source: conditionRef, label: "exclude from processing", field_path: "/exclude_from_processing", text: "exclude_from_processing: false" },
      { id: `record:${conditionRef.id}/occurred_on_approximate/0`, source: conditionRef, label: "occurred on approximate", field_path: "/occurred_on_approximate", text: "occurred_on_approximate: true" },
    ];
    const regimenRef = { kind: "supplement" as const, id: "13000000-0000-4000-8000-000000000001" };
    const regimenBlocks: Schemas["EvidenceBlock"][] = [
      { id: `supplement:${regimenRef.id}/dose/0`, source: regimenRef, label: "dose", field_path: "/dose", text: "dose: 0" },
      { id: `supplement:${regimenRef.id}/dose_unit/0`, source: regimenRef, label: "dose_unit", field_path: "/dose_unit", text: "dose_unit: mg" },
      { id: `supplement:${regimenRef.id}/frequency/0`, source: regimenRef, label: "frequency", field_path: "/frequency", text: "frequency: once_daily" },
      { id: `supplement:${regimenRef.id}/route/0`, source: regimenRef, label: "route", field_path: "/route", text: "route: oral" },
    ];
    const sources = [
      presentationSource("lab_panel", labRef.id, "Lipid panel", [labBlock], { source: labRef }),
      presentationSource("record", conditionRef.id, "Recorded condition", conditionBlocks, { source: conditionRef, canonical: { occurred_on_approximate: true, id: "hidden" } }),
      presentationSource("supplement", regimenRef.id, "Recorded medication", regimenBlocks, { source: regimenRef, occurred_on: "2026-01-01", canonical: { kind: "medication" } }),
    ];
    render(<ExplanationContent result={presentationResult(sources[0], { sources })} onEvidence={vi.fn()} />);

    const lab = screen.getByRole("region", { name: "Selected details: Lipid panel" });
    expect(within(lab).getByText("LDL")).toBeDefined();
    expect(within(lab).getByText("0 mmol/L")).toBeDefined();
    expect(within(lab).getByText("Recorded lower reference")).toBeDefined();
    expect(within(lab).getByText("Target below 3")).toBeDefined();
    expect(screen.getByText("No")).toBeDefined();
    expect(screen.getByText("Inactive")).toBeDefined();
    expect(screen.getByText("Not recorded")).toBeDefined();
    expect(screen.getByText("Dose")).toBeDefined();
    expect(screen.getByText("Once daily")).toBeDefined();
    expect(screen.queryByText("hidden-child-id")).toBeNull();
    expect(screen.queryByText("hidden-top-level-id")).toBeNull();
    expect(screen.queryByText("hidden-top-level-member")).toBeNull();
    expect(screen.queryByText("Exclude from processing")).toBeNull();
    expect(screen.queryByText("occurred_on_approximate")).toBeNull();
  });

  it("renders generated sections in the approved DOM order and omits empty sections", () => {
    const primary = presentationSource("record", result.sources[0].source.id, "Specialist note", result.sources[0].blocks);
    const relatedRef = { kind: "document" as const, id: "11000000-0000-4000-8000-000000000003" };
    const relatedBlock = { ...result.sources[0].blocks[0], id: `document:${relatedRef.id}/text/0`, source: relatedRef };
    const related = presentationSource("document", relatedRef.id, "Related letter.pdf", [relatedBlock], { source: relatedRef });
    const generated = presentationResult(primary, {
      mode: "explanation",
      provenance: presentationProvenance,
      sources: [primary, related],
      statements: [
        { section: "questions", text: "What should I ask?", evidence_ids: [primary.blocks[0].id] },
        { section: "connections", text: "The selected records differ.", evidence_ids: [primary.blocks[0].id, relatedBlock.id] },
        { section: "next_steps", text: "Review was recorded.", evidence_ids: [primary.blocks[0].id] },
        { section: "summary", text: "A possibility was recorded.", evidence_ids: [primary.blocks[0].id] },
      ],
      terms: [{ term: "Possible", evidence_ids: [primary.blocks[0].id], reference_id: "ref" }],
      references: [{ id: "ref", definition: "Not certain.", source_title: "Glossary", source_url: null, reviewed_on: "2026-09-01", version: "1", review_status: "clinical_reviewed" }],
    });
    const view = render(<ExplanationContent result={generated} onEvidence={vi.fn()} />);
    const expected = [
      "What this record says", "Terms explained", "Plan recorded in this record",
      "Questions to take to an appointment", "Related-source connections",
    ];
    const actual = [...view.container.querySelectorAll("h2")].map(node => node.textContent).filter(label => expected.includes(label ?? ""));
    expect(actual).toEqual(expected);
    expect(screen.queryByRole("heading", { name: "What remains unclear" })).toBeNull();
    expect(screen.getByText(/recorded at that time.*not a new instruction/i)).toBeDefined();
    expect(screen.getByText(/suggested questions.*not source statements/i)).toBeDefined();
    expect(screen.getAllByRole("button", { name: "View source 1 for Title" }).length).toBeGreaterThan(1);
  });

  it("uses full statement indices for saved-question controls and renders read-only saved state", async () => {
    const statements: Schemas["ExplanationStatement"][] = [
      { section: "summary", text: "Recorded information.", evidence_ids: [result.sources[0].blocks[0].id] },
      { section: "questions", text: "First question?", evidence_ids: [result.sources[0].blocks[0].id] },
      { section: "questions", text: "Second question?", evidence_ids: [result.sources[0].blocks[0].id] },
    ];
    const generated = presentationResult(result.sources[0], {
      mode: "explanation", provenance: presentationProvenance, statements, saved_question_indices: [2],
    });
    const onSaveQuestion = vi.fn();
    const user = userEvent.setup();
    const view = render(<ExplanationContent result={generated} onEvidence={vi.fn()} onSaveQuestion={onSaveQuestion} />);
    expect(screen.getByText("Saved with this explanation")).toBeDefined();
    await user.click(screen.getByRole("button", { name: "Save question: First question?" }));
    await user.click(screen.getByRole("button", { name: "Remove saved question: Second question?" }));
    expect(onSaveQuestion.mock.calls).toEqual([[1, true], [2, false]]);
    view.rerender(<ExplanationContent result={generated} onEvidence={vi.fn()} savingQuestions questionSaveError="Question selection could not be saved." />);
    expect(screen.queryByRole("button", { name: /Save question|Remove saved question/ })).toBeNull();
    expect(screen.getByRole("alert").textContent).toContain("could not be saved");
    expect(screen.getByText("Saved with this explanation")).toBeDefined();
  });

  it("renders literal comparison groups with earlier/current sided evidence", async () => {
    const rightRef = { kind: "record" as const, id: "10000000-0000-4000-8000-000000000010" };
    const leftRef = { kind: "record" as const, id: "10000000-0000-4000-8000-000000000011" };
    const rightBlocks: Schemas["EvidenceBlock"][] = [
      { id: `record:${rightRef.id}/status/0`, source: rightRef, label: "status", field_path: "/status", text: "status: active" },
      { id: `record:${rightRef.id}/dose/0`, source: rightRef, label: "dose", field_path: "/dose", text: "dose: 5" },
    ];
    const leftBlocks: Schemas["EvidenceBlock"][] = [
      { id: `record:${leftRef.id}/status/0`, source: leftRef, label: "status", field_path: "/status", text: "status: recorded" },
      { id: `record:${leftRef.id}/dose/0`, source: leftRef, label: "dose", field_path: "/dose", text: "dose: 5" },
      { id: `record:${leftRef.id}/route/0`, source: leftRef, label: "route", field_path: "/route", text: "route: oral" },
    ];
    const right = presentationSource("record", rightRef.id, "Current record", rightBlocks, { source: rightRef, occurred_on: "2026-08-15" });
    const left = presentationSource("record", leftRef.id, "Earlier record", leftBlocks, { source: leftRef, occurred_on: "2025-08-15" });
    const compared = presentationResult(right, {
      sources: [right, left],
      comparison: {
        method: "literal_fields_v1",
        items: [
          { label: "Status", status: "changed", reason: null, left_evidence_ids: [leftBlocks[0].id], right_evidence_ids: [rightBlocks[0].id] },
          { label: "Dose", status: "same", reason: null, left_evidence_ids: [leftBlocks[1].id], right_evidence_ids: [rightBlocks[1].id] },
          { label: "Route", status: "cannot_compare", reason: "not_recorded_in_selection", left_evidence_ids: [leftBlocks[2].id], right_evidence_ids: [] },
        ],
      },
    });
    const onEvidence = vi.fn();
    const user = userEvent.setup();
    render(<ExplanationContent result={compared} onEvidence={onEvidence} />);
    expect(screen.getByRole("heading", { name: "What changed" })).toBeDefined();
    expect(screen.getByRole("heading", { name: "What stayed the same" })).toBeDefined();
    expect(screen.getByRole("heading", { name: "What cannot be compared" })).toBeDefined();
    expect(screen.getByText("Earlier record · 08/15/2025")).toBeDefined();
    expect(screen.getByText("Current record · 08/15/2026")).toBeDefined();
    expect(screen.getAllByText("Not recorded in this selection")).toHaveLength(2);
    expect(screen.getAllByText("Recorded").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Active").length).toBeGreaterThan(0);
    await user.click(screen.getByRole("button", { name: "View earlier source 3 for Status" }));
    expect(onEvidence).toHaveBeenCalledWith(leftBlocks[0]);
    await user.click(screen.getByRole("button", { name: "View current source 1 for Status" }));
    expect(onEvidence).toHaveBeenCalledWith(rightBlocks[0]);
  });

  it("shows lab qualifiers and reference changes behind an equal numeric comparison", () => {
    const testCase = comparisonConformance.cases.find(item => item.name === "lab_qualifier_and_reference_change")!;
    const sources = structuredClone(testCase.sources) as Schemas["SourceSnapshot"][];
    render(<ExplanationContent result={presentationResult(sources[0], {
      sources,
      comparison: structuredClone(testCase.expected) as Schemas["RecordComparison"],
    })} onEvidence={vi.fn()} />);

    expect(screen.getAllByText(/3\.4 fasting/).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/3\.4 calculated/).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/Target below 3/).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/Expected below 4/).length).toBeGreaterThan(0);
  });
});

it("keeps extraction diagnostics under About this explanation while coverage stays visible", async () => {
  const docRef = {kind: "document" as const, id: "doc"};
  const source = {...result.sources[0], source: docRef, title: "clinic_letter.pdf", blocks: [{...result.sources[0].blocks[0], source: docRef}], coverage: {...result.sources[0].coverage, method: "pdf_text", pages_total: 3, pages_read: 2}};
  render(<ExplanationContent result={{...result, mode: "basic", sources: [source], statements: []}} onEvidence={vi.fn()} />);
  expect(screen.queryByText("Basic details")).toBeNull();
  expect(screen.queryByText(/PDF_TEXT/)).toBeNull();
  expect(screen.getByText("Readable text was extracted from 2 of 3 pages.")).toBeDefined();
  await userEvent.click(screen.getByText("About this explanation"));
  expect(await screen.findByText("Text method: PDF_TEXT")).toBeDefined();
});

it.each(['9007199254740993', '0.123456789012345678901'])("preserves exact selected numeric tokens %s in reader and comparison", token => {
  const source = structuredClone(result.sources[0]);
  source.source.kind = "lab_panel";
  source.blocks = [{id: "exact", source: source.source, label: "results", field_path: "/results/0", text: `results: {"analyte":"synthetic","value":${token},"unit":"mg","nested":{"value":${token}}}`}];
  const earlier = {...source, source: {...source.source, id: "earlier"}, title: "Earlier", blocks: [{...source.blocks[0], id: "earlier-exact"}]};
  render(<ExplanationContent result={presentationResult(source, {sources: [source, earlier], comparison: {method: "literal_fields_v1", items: [{label: "Synthetic", status: "cannot_compare", reason: "unsupported_numeric_precision", left_evidence_ids: ["earlier-exact"], right_evidence_ids: ["exact"]}]}})} onEvidence={vi.fn()} />);
  expect(screen.getByRole("region", {name: "Selected details: Specialist note"}).textContent).toContain(token);
  expect(screen.getByRole("region", {name: "What cannot be compared"}).textContent).toContain(token);
  expect(screen.getAllByText(`${token} mg`).length).toBeGreaterThan(0);
});

it.each([[null, 'Not recorded'], [false, 'No'], [0, '0'], ['null', 'null'], ['false', 'false']] as const)("reconciles selected scalar %s with canonical typing", (value, expected) => {
  const source = structuredClone(result.sources[0]);
  source.canonical = {notes: value, unselected: 'secret unselected'};
  source.blocks = [{...source.blocks[0], field_path: '/notes', text: `notes: ${value}`}];
  render(<ExplanationContent result={presentationResult(source)} onEvidence={vi.fn()} />);
  expect(screen.getByText(expected)).toBeDefined();
  expect(screen.queryByText('secret unselected')).toBeNull();
});
it('humanizes selected source tokens but preserves unknown prose and partial scalar strings', () => {
  const source = structuredClone(result.sources[0]);
  source.canonical = {};
  source.blocks = ['source: lab_import', 'notes: null', 'body: false'].map((text, i) => ({...source.blocks[0], id: `scalar-${i}`, field_path: `/${text.split(':')[0]}`, text}));
  render(<ExplanationContent result={presentationResult(source)} onEvidence={vi.fn()} />);
  expect(screen.getByText('Lab import')).toBeDefined();
  expect(screen.getByText('null')).toBeDefined();
  expect(screen.getByText('false')).toBeDefined();
});
it('keeps supplied basic definitions with citations and honest heading', () => {
  const onEvidence = vi.fn();
  render(<ExplanationContent result={presentationResult(result.sources[0], {terms: [{term: 'Possible', reference_id: 'ref', evidence_ids: ['record:title']}], references: [{id:'ref', definition:'Supplied definition sentinel.', source_title:'Supplied glossary', reviewed_on:'2026-09-01', source_url:null, version:'1', review_status:'clinical_reviewed'}]})} onEvidence={onEvidence} />);
  expect(screen.getByRole('heading', {name:'Original text and details'})).toBeDefined();
  expect(screen.getByRole('heading', {name:'Terms explained'})).toBeDefined();
  expect(screen.getByText('Supplied definition sentinel.')).toBeDefined();
  expect(screen.getAllByRole('button', {name: 'View source 1 for Title'})).toHaveLength(2);
});
it.each([true, false])('qualifies source dates consistently in headers and evidence (full=%s)', full => {
  const source = structuredClone(result.sources[0]);
  source.canonical = full ? {occurred_on_approximate:true} : {};
  if (!full) source.coverage.scope = 'selected_passages';
  render(<><ExplanationContent result={presentationResult(source)} onEvidence={vi.fn()} /><SourceEvidence evidence={source.blocks[0]} source={source} onClose={vi.fn()} /></>);
  const label = full ? /approximate/i : /date certainty unavailable/i;
  expect(screen.getByRole('complementary').textContent).toMatch(label);
  expect(document.querySelector('header')!.textContent).toMatch(label);
});

describe("record date precision on saved sources", () => {
  it.each([
    ["year", 2015, false, "2015"],
    ["year", 2015, true, "Around 2015"],
    ["unknown", null, false, "Date unknown"],
  ] as const)("shows a %s/%s/%s record source on the header, original fields and citation", async (precision, year, approximate, label) => {
    const user = userEvent.setup();
    const saved: Schemas["ExplanationResult"] = structuredClone(result);
    const primary = saved.sources[0];
    primary.occurred_on = null;
    primary.canonical = { title: "Possible condition X", date_precision: precision, occurred_year: year, occurred_on_approximate: approximate };
    function Harness() {
      const [evidence, setEvidence] = useState<Schemas["EvidenceBlock"] | null>(null);
      return <>
        <ExplanationContent result={saved} onEvidence={setEvidence} />
        <OriginalSourceFields source={primary} subjectLabel="Robin" />
        {evidence && <SourceEvidence evidence={evidence} source={primary} onClose={() => setEvidence(null)} />}
      </>;
    }
    render(<Harness />);
    expect(screen.getAllByText(new RegExp(`^${label}$`)).length).toBeGreaterThan(0);
    expect(screen.queryByText("Date not recorded")).toBeNull();
    expect(screen.queryByText("Date precision")).toBeNull();
    expect(screen.queryByText("Occurred year")).toBeNull();
    await user.click(screen.getAllByRole("button", { name: /view source .* for/i })[0]);
    expect(screen.getByText(`Specialist note · ${label}`)).toBeDefined();
  });
});
