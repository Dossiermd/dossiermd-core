import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import fixturesJson from "../../../../tests/fixtures/record_explanations_v1.json";
import type { Schemas } from "@/lib/schema";
import { ExplanationContent } from "./ExplanationContent";
import { RelatedRecordPicker } from "./RelatedRecordPicker";

interface FixtureCase {
  id: string;
  record_type_case?: Schemas["RecordType"];
  source_preview: Schemas["SourcePreviewOut"];
  explanation: Schemas["ExplanationOut"] | null;
}

const fixtures = fixturesJson as unknown as {
  schema_version: number;
  terminal_reasons: Schemas["ExplanationReason"][];
  cases: FixtureCase[];
  state_cases: Array<{ id: string; explanation: Schemas["ExplanationOut"] }>;
  discovery_cases: FixtureCase[];
};

afterEach(cleanup);

describe("cross-client record explanation fixtures", () => {
  it("render every valid saved result across all source kinds and record types", () => {
    const recordTypes = new Set<string>();
    const sourceKinds = new Set<string>();

    for (const fixture of fixtures.cases) {
      expect(fixture.explanation?.result, `${fixture.id} must carry a renderable result`).toBeTruthy();
      const result = fixture.explanation!.result!;
      expect(result.sources.length).toBeLessThanOrEqual(6);
      for (const source of result.sources) {
        sourceKinds.add(source.source.kind);
        if (source.record_type) recordTypes.add(source.record_type);
      }
      const view = render(
        <ExplanationContent
          result={result}
          onEvidence={vi.fn()}
          onOpenSource={vi.fn()}
        />,
      );
      expect(view.container.textContent).toContain(result.sources[0].title);
      view.unmount();
    }

    expect([...recordTypes].sort()).toEqual([
      "allergy",
      "condition",
      "family_history",
      "immunization",
      "incident",
      "intolerance",
      "lab_result",
      "medication",
      "note",
      "procedure",
      "visit",
    ]);
    expect([...sourceKinds].sort()).toEqual(["document", "lab_panel", "record", "supplement"]);
  });

  it("keeps related-source conflicts visually separate and reports partial OCR", () => {
    const conflict = fixtures.cases.find((item) => item.id === "source-conflict")!.explanation!
      .result!;
    render(<ExplanationContent result={conflict} onEvidence={vi.fn()} onOpenSource={vi.fn()} />);
    expect(screen.getByRole("heading", { name: "Related-source connections" })).toBeDefined();
    expect(screen.getByText("The primary record calls condition X possible.")).toBeDefined();
    expect(screen.getByText("The primary record and related letter record different observations.")).toBeDefined();
    cleanup();

    const partial = fixtures.cases.find((item) => item.id === "document-partial-ocr")!;
    render(<ExplanationContent result={partial.explanation!.result!} onEvidence={vi.fn()} onOpenSource={vi.fn()} />);
    expect(screen.getByText("Readable text was extracted from 3 of 8 pages.")).toBeDefined();
    expect(screen.getByText("Some extracted text was truncated.")).toBeDefined();
    expect(screen.getByText("Pages 4–8 did not contain readable text.")).toBeDefined();
  });

  it("keeps another family member out of the related picker", () => {
    const selected: Schemas["SourceRef"][] = [];
    render(
      <RelatedRecordPicker
        primaryMemberId="member-a"
        selected={selected}
        onChange={vi.fn()}
        options={[
          {
            source: { kind: "record", id: "10000000-0000-4000-8000-000000000001" },
            title: "Same member",
            memberId: "member-a",
          },
          {
            source: { kind: "record", id: "10000000-0000-4000-8000-000000000002" },
            title: "Another family member",
            memberId: "member-b",
          },
        ]}
      />,
    );
    fireEvent.click(screen.getByRole("button", {name: "Add related records"}));
    expect(screen.getByText("Same member")).toBeDefined();
    expect(screen.queryByText("Another family member")).toBeNull();
  });

  it("includes the nullable historical discovery hook and complete terminal vocabulary", () => {
    const historical = fixtures.cases.find((item) => item.id === "nullable-source-historical")!;
    expect(historical.source_preview.source).toBeNull();
    expect(historical.source_preview.latest_historical_result_id).toBeTruthy();
    expect(fixtures.terminal_reasons).toEqual([
      "excluded_from_processing",
      "no_readable_text",
      "selection_required",
      "source_changed",
      "provider_unavailable",
      "invalid_model_output",
      "model_context_limit",
      "cancelled",
    ]);
    expect(new Set(fixtures.state_cases.map((item) => item.explanation.state))).toEqual(
      new Set(["queued", "working", "stale", "failed"]),
    );
    expect(fixtures.discovery_cases[0].source_preview.source).toBeNull();
    expect(fixtures.discovery_cases[0].explanation).toBeNull();
  });

  it("models long previews as a selected result subset and preserves server block shape", () => {
    const longDocument = fixtures.cases.find((item) => item.id === "document-partial-ocr")!;
    const previewBlocks = longDocument.source_preview.source!.blocks;
    const selectedBlocks = longDocument.explanation!.result!.sources[0].blocks;
    expect(previewBlocks.reduce((sum, block) => sum + block.text.length, 0)).toBeGreaterThan(24_000);
    expect(selectedBlocks.length).toBeLessThan(previewBlocks.length);
    expect(selectedBlocks.every((block) => previewBlocks.some((candidate) => candidate.id === block.id))).toBe(true);

    const lab = fixtures.cases.find((item) => item.id === "lab-panel-ready")!.explanation!.result!;
    expect(lab.sources[0].blocks[0].text).toBe(
      'results: {"analyte": "ldl", "flag": "high", "id": "22000000-0000-4000-8000-000000000001", "notes": "Repeat fasting", "ref_high": 3.0, "ref_low": 0.0, "ref_text": null, "unit": "mmol/L", "value": 3.4, "value_text": null}',
    );
    render(<ExplanationContent result={lab} onEvidence={vi.fn()} />);
    expect(screen.getByText("LDL")).toBeDefined();
    expect(screen.getByText("3.4 mmol/L")).toBeDefined();
    expect(screen.getByText("Repeat fasting")).toBeDefined();
    expect(screen.getByText("high")).toBeDefined();
    expect(screen.queryByText(/\{"analyte"/)).toBeNull();
  });

  it("uses the producer's field prefixes, raw strings, and document passage vocabulary", () => {
    for (const fixture of fixtures.cases) {
      const snapshots = [
        fixture.source_preview.source,
        ...fixture.explanation!.result!.sources,
      ].filter((source): source is Schemas["SourceSnapshot"] => source !== null);
      for (const snapshot of snapshots) {
        if (snapshot.source.kind === "document") {
          for (const block of snapshot.blocks) {
            expect(block.label).toMatch(/^Passage \d+$/);
            expect(block.field_path).toMatch(/^\/text\/\d+$/);
          }
          continue;
        }
        for (const block of snapshot.blocks) {
          const [key] = block.field_path!.split("/").filter(Boolean);
          expect(block.text.startsWith(`${key}: `), `${fixture.id} ${block.id}`).toBe(true);
          const value = snapshot.canonical[key];
          if (typeof value === "string") {
            expect(block.text, `${fixture.id} ${block.id}`).toBe(`${key}: ${value}`);
          }
        }
      }
    }

    const allergy = fixtures.cases.find((item) => item.id === "record-allergy")!;
    expect(allergy.source_preview.source!.blocks[0]).toMatchObject({
      label: "details",
      field_path: "/details",
      text: 'details: {"reaction": "Rash"}',
    });
    const rendered = render(<ExplanationContent result={allergy.explanation!.result!} onEvidence={vi.fn()} />);
    expect(screen.getByText("Reaction")).toBeDefined();
    expect(screen.getByText("Rash")).toBeDefined();
    rendered.unmount();

    const document = fixtures.cases.find((item) => item.id === "document-partial-ocr")!;
    expect(document.source_preview.source!.coverage.pages_total).toBe(8);
    expect(document.source_preview.source!.blocks).toHaveLength(40);
  });
});
