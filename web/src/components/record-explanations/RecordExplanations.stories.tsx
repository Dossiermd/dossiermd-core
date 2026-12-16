import { useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import comparisonCases from "../../../../tests/fixtures/record_comparison_conformance_v1.json";
import fixturesJson from "../../../../tests/fixtures/record_explanations_v1.json";
import { demoFeatureFlags, demoMe, demoUnit, withApp } from "../../../.storybook/withApp";
import { api, sessionIdentity } from "@/lib/api";
import { DocumentViewer } from "@/components/DocumentViewer";
import type { Schemas } from "@/lib/schema";
import type { DocumentMeta } from "@/lib/types";
import { ExplanationContent } from "./ExplanationContent";
import { RecordExplanationPanel } from "./RecordExplanationPanel";
import { RelatedRecordPicker } from "./RelatedRecordPicker";
import { SourceEvidence } from "./SourceEvidence";
import { UnderstandRecordButton } from "./UnderstandRecordButton";

interface FixtureCase {
  id: string;
  source_preview: Schemas["SourcePreviewOut"];
  explanation: Schemas["ExplanationOut"] | null;
}

const fixtures = fixturesJson as unknown as {
  cases: FixtureCase[];
  state_cases: Array<{ id: string; explanation: Schemas["ExplanationOut"] }>;
};
const byId = (id: string) => fixtures.cases.find((item) => item.id === id)!;
const stateById = (id: string) => fixtures.state_cases.find((item) => item.id === id)!.explanation;
const condition = byId("record-condition-ready");
const basic = byId("record-medication-basic");
const partial = byId("document-partial-ocr");
const historical = byId("nullable-source-historical");
const conflict = byId("source-conflict");
// Feature-gated reads must belong to withApp's active unit.
const familyId = demoUnit.id;
const primary = condition.source_preview.source!;

function ResultStory({ result }: { result: Schemas["ExplanationResult"] }) {
  const [evidence, setEvidence] = useState<Schemas["EvidenceBlock"] | null>(null);
  return (
    <div className="max-w-3xl space-y-4">
      <ExplanationContent result={result} onEvidence={setEvidence} onOpenSource={() => undefined} />
      {evidence && <SourceEvidence evidence={evidence} onClose={() => setEvidence(null)} />}
    </div>
  );
}

function RelatedPickerStory() {
  const [selected, setSelected] = useState<Schemas["SourceRef"][]>([]);
  return (
    <div className="max-w-xl">
      <RelatedRecordPicker
        primaryMemberId={primary.member_id}
        selected={selected}
        onChange={setSelected}
        options={[
          { source: { kind: "document", id: "11000000-0000-4000-8000-000000000003" }, title: "Related clinic letter", subtitle: "Document", memberId: primary.member_id },
          { source: { kind: "lab_panel", id: "12000000-0000-4000-8000-000000000001" }, title: "Lipid panel", subtitle: "Test results", memberId: primary.member_id },
          { source: { kind: "record", id: "10000000-0000-4000-8000-000000000011" }, title: "Another member's note", subtitle: "Hidden by member scope", memberId: "another-member" },
        ]}
      />
    </div>
  );
}

function seedPanel(qc: QueryClient, preview = condition.source_preview, out?: Schemas["ExplanationOut"]) {
  const sessionKey = [demoMe.id, String(sessionIdentity())];
  // withApp copies ["feature-flags"] into the session-scoped flag key after this seed runs.
  qc.setQueryData(["feature-flags"], { ...demoFeatureFlags, record_explanations: true });
  qc.setQueryData(["record-explanation-capability", familyId, ...sessionKey], {
    available: true,
    reason: null,
    basic_available: true,
    source_kinds: ["record", "document", "lab_panel", "supplement"],
    max_related_sources: 5,
    max_characters: 24_000,
    max_block_ids: 256,
  } satisfies Schemas["CapabilityOut"]);
  const ref = preview.source?.source ?? primary.source;
  qc.setQueryData(["record-explanation-source", familyId, ref.kind, ref.id, ...sessionKey], preview);
  const memberId = preview.source?.member_id ?? primary.member_id;
  qc.setQueryData(["record-explanation-source", familyId, "members", ...sessionKey], [{ id: memberId, display_name: "Morgan Example" }]);
  qc.setQueryData(["records", familyId, memberId, "explanation-picker", ...sessionKey], {pages: [[]], pageParams: [0]});
  qc.setQueryData(["documents", familyId, memberId, "explanation-picker", ...sessionKey], {pages: [[]], pageParams: [0]});
  qc.setQueryData(["lab-panels", familyId, memberId, "explanation-picker", ...sessionKey], []);
  qc.setQueryData(["supplements", familyId, memberId, "explanation-picker", ...sessionKey], []);
  if (out) {
    qc.setQueryData(["record-explanations", familyId, `${ref.kind}:${ref.id}`, ...sessionKey, "result", out.id], out);
  }
}

function SavedState({ fixture }: { fixture: FixtureCase }) {
  return (
    <div className="max-w-3xl">
      <RecordExplanationPanel
        familyId={familyId}
        source={fixture.source_preview.source?.source ?? primary.source}
        excluded={false}
        active
      />
    </div>
  );
}

const syntheticDocument: DocumentMeta = {
  id: partial.source_preview.source!.source.id,
  member_id: partial.source_preview.source!.member_id,
  collection_id: null,
  filename: "Long clinic letter.pdf",
  content_type: "application/pdf",
  // An unknown scan status is unavailable now: the viewer needs a clean, present file to open it.
  scan_status: "clean",
  file_available: true,
  size_bytes: 180,
  document_type: "letter",
  document_date: "2026-07-01",
  exclude_from_processing: false,
  parse_status: "parsed",
  extracted_count: 2,
  created_at: "2026-07-01T00:00:00Z",
  linked_record_ids: [],
  tags: [],
};

function syntheticPdfBlob() {
  const pageText = "BT /F1 18 Tf 36 90 Td (Synthetic clinic letter) Tj ET";
  const objects = [
    "<< /Type /Catalog /Pages 2 0 R >>",
    "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
    "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 144] /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
    `<< /Length ${pageText.length} >>\nstream\n${pageText}\nendstream`,
    "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
  ];
  let pdf = "%PDF-1.4\n";
  const offsets = [0];
  objects.forEach((object, index) => {
    offsets.push(pdf.length);
    pdf += `${index + 1} 0 obj\n${object}\nendobj\n`;
  });
  const xref = pdf.length;
  pdf += `xref\n0 ${objects.length + 1}\n0000000000 65535 f \n`;
  pdf += offsets.slice(1).map((offset) => `${String(offset).padStart(10, "0")} 00000 n \n`).join("");
  pdf += `trailer\n<< /Size ${objects.length + 1} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`;
  return new Blob([pdf], { type: "application/pdf" });
}

function SyntheticDocumentViewerStory() {
  const [ready, setReady] = useState(false);
  useEffect(() => {
    const download = api.downloadDocument, getDocument = api.getDocument;
    api.getDocument = async () => syntheticDocument;
    api.downloadDocument = async () => syntheticPdfBlob();
    setReady(true);
    return () => { api.downloadDocument = download; api.getDocument = getDocument; };
  }, []);
  return ready ? <DocumentViewer familyId={familyId} doc={syntheticDocument} /> : null;
}

const meta = {
  title: "Health records/Record explanations",
  component: ResultStory,
  parameters: { layout: "padded" },
} satisfies Meta<typeof ResultStory>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Ready: Story = { args: { result: condition.explanation!.result! } };
export const BasicDetails: Story = { args: { result: basic.explanation!.result! } };
export const HistoricalCopy: Story = { args: { result: historical.explanation!.result! } };
export const SourceConflict: Story = { args: { result: conflict.explanation!.result! } };
export const PartialOcr: Story = {
  args: {
    result: {
      schema_version: 1,
      mode: "basic",
      sources: [partial.source_preview.source!],
      statements: [],
      terms: [],
      references: [],
      generated_at: "2026-09-21T12:00:00Z",
      historical: false,
      provenance: null,
    },
  },
};

export const EvidencePassage: Story = {
  args: { result: condition.explanation!.result! },
  render: () => (
    <div className="max-w-md">
      <SourceEvidence evidence={primary.blocks[0]} onClose={() => undefined} />
    </div>
  ),
};

export const RelatedSources: Story = {
  args: { result: condition.explanation!.result! },
  render: () => <RelatedPickerStory />,
};

export const ActionAndSelectionPanel: Story = {
  args: { result: condition.explanation!.result! },
  decorators: [withApp((qc) => seedPanel(qc, { ...condition.source_preview, latest_result_id: null }))],
  render: () => (
    <UnderstandRecordButton familyId={familyId} source={primary.source} excluded={false} />
  ),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement.ownerDocument.body);
    await userEvent.click(canvas.getByRole("button", { name: "Understand this record" }));
    await expect(canvas.findByRole("heading", { name: "Using this record" })).resolves.toBeTruthy();
  },
};

export const PrivateSource: Story = {
  args: { result: condition.explanation!.result! },
  decorators: [withApp((qc) => seedPanel(qc))],
  render: () => (
    <UnderstandRecordButton familyId={familyId} source={primary.source} excluded />
  ),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement.ownerDocument.body);
    await userEvent.click(canvas.getByRole("button", { name: "Understand this record" }));
    await expect(canvas.findByText(/marked private/i)).resolves.toBeTruthy();
  },
};

const queued = stateById("queued");
const stale = stateById("stale-source-changed");
const unavailable = stateById("failed-provider-unavailable");
const partialQueued = { ...partial, source_preview: { ...partial.source_preview, latest_result_id: queued.id } };
const staleLab = { ...byId("lab-panel-ready"), source_preview: { ...byId("lab-panel-ready").source_preview, latest_result_id: stale.id } };
const unavailableRegimen = { ...byId("regimen-medication"), source_preview: { ...byId("regimen-medication").source_preview, latest_result_id: unavailable.id } };
const documentReady = { ...partial, source_preview: { ...partial.source_preview, latest_result_id: partial.explanation!.id } };

export const Queued: Story = {
  args: { result: condition.explanation!.result! },
  decorators: [withApp((qc) => seedPanel(qc, partialQueued.source_preview, queued))],
  render: () => <SavedState fixture={partialQueued} />,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement.ownerDocument.body);
    await expect(canvas.findByText(/Preparing a source-bounded explanation/i)).resolves.toBeTruthy();
  },
};

export const Stale: Story = {
  args: { result: condition.explanation!.result! },
  decorators: [withApp((qc) => seedPanel(qc, staleLab.source_preview, stale))],
  render: () => <SavedState fixture={staleLab} />,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement.ownerDocument.body);
    await expect(canvas.findByText(/source changed after this explanation was saved/i)).resolves.toBeTruthy();
  },
};

export const TemporarilyUnavailable: Story = {
  args: { result: condition.explanation!.result! },
  decorators: [withApp((qc) => seedPanel(qc, unavailableRegimen.source_preview, unavailable))],
  render: () => <SavedState fixture={unavailableRegimen} />,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement.ownerDocument.body);
    await expect(canvas.findByText(/temporarily unavailable/i)).resolves.toBeTruthy();
  },
};

export const DocumentReadingSurface: Story = {
  args: { result: partial.explanation!.result! },
  // axe-core cannot traverse a blob-backed PDF iframe in jsdom. The play test still exercises
  // the real viewer composition; shared dialog/tab/content stories cover the HTML controls.
  parameters: { a11y: { disable: true } },
  decorators: [withApp((qc) => seedPanel(qc, documentReady.source_preview, documentReady.explanation!))],
  render: () => <SyntheticDocumentViewerStory />,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement.ownerDocument.body);
    await userEvent.click(await canvas.findByRole("button", { name: "View Long clinic letter.pdf" }));
    await userEvent.click(await canvas.findByRole("button", { name: "Understand this record" }));
    await userEvent.click(await canvas.findByRole("button", { name: "View source 1 for Passage 1" }));
    const evidence = canvas.getByRole("dialog", {name: "Source evidence"});
    await userEvent.click(within(evidence).getByRole("button", {name: "Open original"}));
    await expect(canvas.findByRole("button", {name: "Read extracted text"})).resolves.toBeTruthy();
    await userEvent.click(canvas.getByRole("button", {name: "Back to record"}));
    await expect(canvas.findByText(/Passage 1 selected-source text/i, { selector: "blockquote" })).resolves.toBeTruthy();
  },
};

function InteractiveSurface() {
  const qc = useQueryClient();
  const [ready, setReady] = useState(false);
  useEffect(() => {
    const original = { create: api.createRecordExplanation, get: api.getRecordExplanation, preview: api.recordExplanationSource };
    const context = byId("record-medication-basic").source_preview.source!;
    const selectedContext = { ...context, family_id: familyId, member_id: primary.member_id };
    let latest = condition.explanation!;
    const sessionKey = [demoMe.id, String(sessionIdentity())];
    api.recordExplanationSource = async (_family, ref) => ({ source: ref.id === primary.source.id ? primary : selectedContext, reason: null, latest_result_id: ref.id === primary.source.id ? latest.id : null, latest_historical_result_id: null });
    api.getRecordExplanation = async () => latest;
    api.createRecordExplanation = async (_family, request) => {
      const sources = [primary, ...(request.related_sources?.length ? [selectedContext] : [])].map((source) => ({ ...source, blocks: source.blocks.filter((block) => request.block_ids?.includes(block.id)) }));
      latest = { ...condition.explanation!, id: `synthetic-${Date.now()}`, result: { ...condition.explanation!.result!, sources } };
      qc.setQueryData(["record-explanation-source", familyId, primary.source.kind, primary.source.id, ...sessionKey], { source: primary, reason: null, latest_result_id: latest.id, latest_historical_result_id: null });
      return latest;
    };
    qc.setQueryData(["records", familyId, primary.member_id, "explanation-picker", ...sessionKey], {pages: [[{ id: selectedContext.source.id, member_id: primary.member_id, title: selectedContext.title, record_type: "medication" }]], pageParams: [0]});
    qc.setQueryData(["record-explanation-source", familyId, selectedContext.source.kind, selectedContext.source.id, ...sessionKey], { source: selectedContext, reason: null, latest_result_id: null, latest_historical_result_id: null });
    setReady(true);
    return () => { api.createRecordExplanation = original.create; api.getRecordExplanation = original.get; api.recordExplanationSource = original.preview; };
  }, [qc]);
  return ready ? <UnderstandRecordButton familyId={familyId} source={primary.source} excluded={false} /> : null;
}

export const StructuredReadingSurface: Story = {
  args: { result: condition.explanation!.result! },
  decorators: [withApp((qc) => seedPanel(qc, { ...condition.source_preview, latest_result_id: condition.explanation!.id }, condition.explanation!))],
  render: () => <InteractiveSurface />,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement.ownerDocument.body);
    await userEvent.click(await canvas.findByRole("button", { name: "Understand this record" }));
    await expect(canvas.findByRole("heading", {name: "What this record says"})).resolves.toBeTruthy();
    const citation = canvas.getAllByRole("button", {name: /View source /})[0];
    citation.focus(); await userEvent.keyboard("{Enter}");
    await expect(canvas.findByRole("dialog", {name: "Source evidence"})).resolves.toBeTruthy();
    await userEvent.keyboard("{Escape}");
    await expect(citation).toHaveFocus();
  },
};

function RelatedOriginalReaderStory() {
  const [ready, setReady] = useState(false);
  useEffect(() => {
    const previous = { source: api.recordExplanationSource, get: api.getRecordExplanation, document: api.getDocument, download: api.downloadDocument };
    const medication = basic.explanation!.result!.sources[0];
    const letter = conflict.explanation!.result!.sources[1];
    const result = { ...condition.explanation!.result!, sources: [primary, medication, letter], statements: [{ section: "summary" as const, text: "These selected records contain a note, medication details and a related letter.", evidence_ids: [primary.blocks[0].id, medication.blocks[0].id, letter.blocks[0].id] }] };
    api.recordExplanationSource = async (_family, ref) => ({ source: result.sources.find(s => s.source.id === ref.id)!, reason: null, latest_result_id: condition.explanation!.id, latest_historical_result_id: null });
    api.getRecordExplanation = async () => ({ ...condition.explanation!, result });
    api.getDocument = async (_family, id) => ({ ...syntheticDocument, id, filename: "Related clinic letter.txt", content_type: "text/plain" });
    api.downloadDocument = async () => new Blob(["Current exact related document. This synthetic original belongs to the related letter."], { type: "text/plain" });
    setReady(true);
    return () => { api.recordExplanationSource = previous.source; api.getRecordExplanation = previous.get; api.getDocument = previous.document; api.downloadDocument = previous.download; };
  }, []);
  return ready ? <UnderstandRecordButton familyId={familyId} source={primary.source} excluded={false} /> : null;
}
export const RelatedOriginalReader: Story = {
  args: { result: condition.explanation!.result! },
  decorators: [withApp((qc) => seedPanel(qc, { ...condition.source_preview, latest_result_id: condition.explanation!.id }))],
  render: () => <RelatedOriginalReaderStory />,
};


const comparisonCase = comparisonCases.cases.find(item => item.name === "lab_qualifier_and_reference_change")!;
const comparisonResult = {
  ...basic.explanation!.result!, sources: comparisonCase.sources, comparison: comparisonCase.expected,
} as unknown as Schemas["ExplanationResult"];
export const Comparison: Story = {args: {result: comparisonResult}};

const questionBase: Schemas["ExplanationResult"] = {...condition.explanation!.result!, statements: [...condition.explanation!.result!.statements, {section: "questions", text: "Which recorded detail should I discuss?", evidence_ids: [primary.blocks[0].id]}]};
const questionIndex = questionBase.statements.length - 1;
const savedQuestionResult = {...questionBase, saved_question_indices: [questionIndex]};
export const SavedQuestionsReadOnly: Story = {args: {result: savedQuestionResult}};

function QuestionControls({fail = false}: {fail?: boolean}) {
  const [result, setResult] = useState(questionBase);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string>();
  return <ExplanationContent result={result} onEvidence={() => undefined} savingQuestions={pending} questionSaveError={error} onSaveQuestion={async (index, saved) => {
    setPending(true); setError(undefined);
    await Promise.resolve();
    if (fail) setError("The saved questions could not be updated. Try again.");
    else setResult({...result, saved_question_indices: saved ? [...(result.saved_question_indices ?? []), index] : (result.saved_question_indices ?? []).filter(value => value !== index)});
    setPending(false);
  }} />;
}
export const SaveQuestion: Story = {
  args: {result: condition.explanation!.result!}, render: () => <QuestionControls />,
  play: async ({canvasElement}) => {
    const canvas = within(canvasElement);
    await userEvent.click(canvas.getAllByRole("button", {name: /^Save question:/})[0]);
    await expect(canvas.findByText("Saved with this explanation")).resolves.toBeTruthy();
    await userEvent.click(canvas.getByRole("button", {name: /^Remove saved question:/}));
    await expect(canvas.queryByText("Saved with this explanation")).toBeNull();
  },
};
export const SaveQuestionError: Story = {
  args: {result: condition.explanation!.result!}, render: () => <QuestionControls fail />,
  play: async ({canvasElement}) => {
    const canvas = within(canvasElement);
    await userEvent.click(canvas.getAllByRole("button", {name: /^Save question:/})[0]);
    await expect(canvas.findByRole("alert")).resolves.toBeTruthy();
  },
};
export const ReadOnlyReader: Story = {
  args: {result: savedQuestionResult},
  decorators: [withApp(qc => seedPanel(qc, {...condition.source_preview, latest_result_id: condition.explanation!.id}, {...condition.explanation!, result: savedQuestionResult}), {user: {...demoMe, is_demo: true}})],
  render: () => <UnderstandRecordButton familyId={familyId} source={primary.source} excluded={false} />,
  play: async ({canvasElement}) => {
    const canvas = within(canvasElement.ownerDocument.body);
    await userEvent.click(canvas.getByRole("button", {name: "Understand this record"}));
    await expect(canvas.findByText("Saved with this explanation")).resolves.toBeTruthy();
    await expect(canvas.queryByRole("button", {name: /^Remove saved question:/})).toBeNull();
    await expect(canvas.queryByRole("button", {name: "Compare with an earlier record"})).toBeNull();
  },
};

function SavedQuestionPages() {
  const [ready, setReady] = useState(false);
  useEffect(() => {
    const previous = api.listSavedRecordExplanationQuestions;
    api.listSavedRecordExplanationQuestions = async () => ({items: [{...condition.explanation!, id: "older-question-generation", result: savedQuestionResult}], next_cursor: null});
    setReady(true);
    return () => {api.listSavedRecordExplanationQuestions = previous;};
  }, []);
  return ready ? <UnderstandRecordButton familyId={familyId} source={primary.source} excluded={false} /> : null;
}
export const SavedQuestionPagesWithEmptyContinuation: Story = {
  args: {result: savedQuestionResult},
  decorators: [withApp(qc => {
    seedPanel(qc, {...condition.source_preview, latest_result_id: condition.explanation!.id}, condition.explanation!);
    qc.setQueryData(["record-explanations", familyId, "saved-questions", primary.member_id, demoMe.id, String(sessionIdentity())], {pages: [{items: [], next_cursor: "synthetic-continuation"}], pageParams: [undefined]});
  })],
  render: () => <SavedQuestionPages />,
  play: async ({canvasElement}) => {
    const canvas = within(canvasElement.ownerDocument.body);
    await userEvent.click(await canvas.findByRole("button", {name: "Understand this record"}));
    await userEvent.click(await canvas.findByRole("button", {name: "Saved appointment questions"}));
    await expect(canvas.findByText("No saved questions on this page.")).resolves.toBeTruthy();
    await userEvent.click(canvas.getByRole("button", {name: "Show more saved questions"}));
    await expect(canvas.findByText("Which recorded detail should I discuss?")).resolves.toBeTruthy();
  },
};
