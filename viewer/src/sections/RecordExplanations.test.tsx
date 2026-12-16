import { act, cleanup, fireEvent, screen, within } from "@testing-library/react";
import { createRef, useEffect, useRef, type ReactNode } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { PageHeader } from "~/components/PageHeader";
import { ArchiveRouteFocus } from "~/shell/RouteFocus";
import { SECTIONS } from "~/registry";
import { deliverFixtureArchive, resetArchive } from "~/test/archive";
import { renderSection } from "~/test/render";

beforeEach(() => { resetArchive(); localStorage.clear(); deliverFixtureArchive(); });
afterEach(() => { cleanup(); resetArchive(); });
it("registers saved explanations separately from the live rollout flag", () => {
  const section = SECTIONS.find(s => s.id === "record_explanations");
  expect(section).toBeDefined();
  expect(section?.flag).toBeUndefined();
  renderSection(section!.element(), { route: "/record-explanations" });
  expect(screen.getByRole("heading", { name: "Saved explanations" })).toBeTruthy();
  fireEvent.click(screen.getAllByRole("button", { name: /Read saved explanation/ })[0]);
  expect(screen.getByText("Saved historical copy")).toBeTruthy();
  expect(screen.getByText(/Model configuration was not checked/)).toBeTruthy();
  expect(screen.getByText("For Maya Rivera")).toBeTruthy();
  fireEvent.click(screen.getAllByRole("button", { name: "View source 1 for Selected passage" })[0]);
  expect(screen.getByRole("dialog").textContent).toContain("The report says follow-up is planned.");
  expect(screen.queryByRole("button", { name: /Generate|Regenerate/ })).toBeNull();
});

import { ingest } from "~/data/loader";
import { FIXTURES, FIXTURE_MANIFEST } from "~/test/fixtures";
import { decodeExplanation } from "~/data/recordExplanations";
import { RecordExplanations, SavedExplanationLinks } from "./RecordExplanations";
import type { PortabilityDisposition } from "~/data/datasets";

it("keeps saved reads visible with the live rollout flag disabled", () => {
  resetArchive();
  deliverFixtureArchive({ viewer_context: { ...FIXTURE_MANIFEST.viewer_context!, flags: { record_explanations: false } } });
  renderSection(<RecordExplanations />, { route: "/record-explanations" });
  expect(screen.getAllByRole("button", { name: "Read saved explanation" })).toHaveLength(2);
});
it("rejects corrupted and unknown-version envelopes without rendering their content", () => {
  for (const edit of [(v: any) => v.schema_version = 999, (v: any) => v.result.sources = null, (v: any) => v.links[0].source.kind = "explanation", (v: any) => v.result.statements[0].text = "<script>bad</script>", (v: any) => v.result.provenance.model = "x".repeat(201)]) {
    const value = structuredClone(FIXTURES.record_explanations[0]); edit(value);
    expect(decodeExplanation(value)).toBeNull();
  }
  ingest(["record_explanations", 1, { rows: [{ schema_version: 999 }] }]);
  renderSection(<RecordExplanations />, { route: "/record-explanations" });
  expect(screen.getByRole("alert").textContent).toContain("unsupported version");
});
it("marks a missing original honestly while preserving its saved source quotation", () => {
  resetArchive(); deliverFixtureArchive({}, ["documents"]);
  renderSection(<RecordExplanations />, { route: `/record-explanations?id=${FIXTURES.record_explanations[0].id}`, path: "/record-explanations" });
  expect(screen.getByText(/Original unavailable in this archive:/)).toBeTruthy();
  fireEvent.click(screen.getAllByRole("button", { name: "View source 1 for Selected passage" })[0]);
  expect(screen.getByRole("dialog").textContent).toContain("The report says follow-up is planned.");
});
it("represents each metadata-only portability disposition", () => {
  for (const disposition of ["source_current_generation_identity_matched", "source_current_basic", "historical_retained", "generation_verification_unavailable"] as PortabilityDisposition[]) {
    const value = structuredClone(FIXTURES.record_explanations[0]);
    value.disposition = disposition;
    if (disposition === "source_current_basic") { value.result.mode = "basic"; value.result.provenance = null; value.result.statements = []; value.result.saved_question_indices = []; }
    expect(decodeExplanation(value)?.disposition).toBe(disposition);
  }
});
it("links an archived source to its saved explanations", () => {
  renderSection(<SavedExplanationLinks source={FIXTURES.record_explanations[0].links[0].source} />);
  expect(screen.getByRole("link", { name: "Saved explanations (1)" }).getAttribute("href")).toContain("?source=document:");
});

it("rejects aggregate text overflow and a false matched-identity disposition", () => {
  const value = structuredClone(FIXTURES.record_explanations[0]);
  value.disposition = "source_current_generation_identity_matched";
  value.request.generation_identity = "b".repeat(64);
  expect(decodeExplanation(value)).toBeNull();
  const large = structuredClone(FIXTURES.record_explanations[0]);
  large.result.sources[0].blocks[0].text = "x".repeat(24_000);
  const extra = { ...large.result.sources[0].blocks[0], id: large.result.sources[0].blocks[0].id + "extra", text: "x" };
  large.result.sources[0].blocks.push(extra);
  large.request.selected_block_ids.push(extra.id);
  expect(decodeExplanation(large)).toBeNull();
});

it("rejects inconsistent accepted selection and generated-content bounds", () => {
  for (const edit of [
    (v: any) => v.request.selected_block_ids[1] = v.request.selected_block_ids[0],
    (v: any) => v.request.request.block_ids = [v.request.selected_block_ids[0]],
    (v: any) => v.request.portable_origin = v.origin,
    (v: any) => v.result.statements[0].text = "   ",
    (v: any) => v.result.statements[0].evidence_ids.push(v.result.statements[0].evidence_ids[0]),
    (v: any) => v.result.statements = Array.from({ length: 7 }, () => v.result.statements[0]),
  ]) {
    const value = structuredClone(FIXTURES.record_explanations[0]); edit(value);
    expect(decodeExplanation(value)).toBeNull();
  }
});

import { Route, Routes } from "react-router-dom";
import { History } from "./History";
import { Medications } from "./Regimen";
it.each(["record", "supplement"])("follows the saved %s original link and focuses its canonical card", (kind) => {
  const source = FIXTURES.record_explanations[0].result.sources.find(s => s.source.kind === kind)!;
  renderSection(<Routes>
    <Route path="/record-explanations" element={<RecordExplanations />} />
    <Route path="/history" element={<History />} />
    <Route path="/medications" element={<Medications />} />
  </Routes>, { route: `/record-explanations?id=${FIXTURES.record_explanations[0].id}`, path: "*" });
  fireEvent.click(screen.getByRole("link", { name: `Open archived original: ${source.title}` }));
  expect(document.activeElement?.textContent).toContain(source.title);
  expect(document.activeElement?.id).toBe(`${kind === "record" ? "record" : "item"}-${source.source.id}`);
});

it("renders selected exact details for generated saved results even when prose omits them", () => {
  const row = structuredClone(FIXTURES.record_explanations[0]);
  const block = row.result.sources[0].blocks[0];
  block.text = "Selected exact dose 0 mg; reference value unknown.";
  row.result.statements[0].text = "The selected passage contains details.";
  ingest(["record_explanations", 0, { rows: [row] }]);
  renderSection(<RecordExplanations />, { route: "/record-explanations" });
  fireEvent.click(screen.getAllByRole("button", { name: /Read saved explanation/ })[0]);
  const details = screen.getByText("Selected source details").closest("details")!;
  details.open = true; fireEvent(details, new Event("toggle", {bubbles: true}));
  expect(screen.getByText(block.text)).toBeTruthy();
  expect(screen.getByText("The selected passage contains details.")).toBeTruthy();
});

function comparisonRow(): any {
  const row: any = structuredClone(FIXTURES.record_explanations[0]);
  row.id = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb";
  row.origin.artifact_id = row.id;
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
    items: [
      {
        label: "Selected records",
        status: "cannot_compare",
        reason: "incompatible_sources",
        left_evidence_ids: [row.result.sources[1].blocks[0].id],
        right_evidence_ids: [row.result.sources[0].blocks[0].id],
      },
    ],
  };
  return row;
}

it("renders a validated literal comparison offline with source-sided archived originals", () => {
  const row = comparisonRow();
  const fetch = vi.fn();
  vi.stubGlobal("fetch", fetch);
  ingest(["record_explanations", 0, { rows: [row] }]);
  renderSection(<RecordExplanations />, { route: `/record-explanations?id=${row.id}`, path: "/record-explanations" });
  expect(screen.getByRole("heading", { name: "What cannot be compared" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: /View earlier source.*Selected records/ }));
  expect(screen.getByRole("dialog").textContent).toContain(row.result.sources[1].title);
  expect(screen.getByRole("dialog").textContent).toContain(row.result.sources[1].blocks[0].text);
  expect(screen.getByRole("link", { name: "Open archived original" }).getAttribute("href")).toContain(`/labs/${row.result.sources[1].source.id}`);
  fireEvent.keyDown(document, { key: "Escape" });
  fireEvent.click(screen.getByRole("button", { name: /View current source.*Selected records/ }));
  expect(screen.getByRole("link", { name: "Open archived original" }).getAttribute("href")).toContain(`/documents/${row.result.sources[0].source.id}`);
  expect(fetch).not.toHaveBeenCalled();
  vi.unstubAllGlobals();
});

it("renders saved generated questions read-only from an archive", () => {
  const row: any = structuredClone(FIXTURES.record_explanations[0]);
  ingest(["record_explanations", 0, { rows: [row] }]);
  renderSection(<RecordExplanations />, { route: `/record-explanations?id=${row.id}`, path: "/record-explanations" });
  expect(screen.getByText("What follow-up was recorded?")).toBeTruthy();
  expect(screen.getByText("Saved with this explanation")).toBeTruthy();
  expect(screen.queryByRole("button", { name: /Save question|Remove saved question/ })).toBeNull();
});

it('renders supplied basic definitions and qualifies legacy partial evidence dates offline', () => {
  const row: any = structuredClone(FIXTURES.record_explanations[0]);
  row.result.mode = 'basic'; row.result.provenance = null;
  row.result.statements = []; row.result.saved_question_indices = [];
  const source = row.result.sources[0];
  source.canonical = {}; source.coverage.scope = 'selected_passages';
  source.coverage.completeness = 'partial'; source.occurred_on = '2020-01-01';
  row.result.terms = [{term: 'Report', reference_id: 'supplied', evidence_ids: [source.blocks[0].id]}];
  row.result.references = [{id: 'supplied', definition: 'Supplied archive definition.', source_title: 'Supplied glossary', source_url: null, reviewed_on: '2026-09-01', review_status: 'clinical_reviewed', version: '1'}];
  expect(decodeExplanation(row)).not.toBeNull();
  ingest(['record_explanations', 0, {rows: [row]}]);
  renderSection(<RecordExplanations />, {route: `/record-explanations?id=${row.id}`, path: '/record-explanations'});
  expect(screen.getByRole('heading', {name: 'Original text and details'})).toBeTruthy();
  expect(screen.getByText('A plain-language explanation isn’t available for this record yet.')).toBeTruthy();
  expect(screen.queryByText(/No AI explanation has been saved for this demo record/)).toBeNull();
  expect(screen.getByRole('heading', {name: 'Terms explained'})).toBeTruthy();
  expect(screen.getByText('Supplied archive definition.')).toBeTruthy();
  fireEvent.click(screen.getAllByRole('button', {name: 'View source 1 for Selected passage'})[0]);
  expect(screen.getByRole('dialog').textContent).toContain('date certainty unavailable');
  expect(screen.getByRole('dialog').textContent).toContain(source.blocks[0].text);
});

// The source-passage dialog returns to its citation through the shared Dialog, falls
// back to this page's registered h1 when the citation is gone, and prevents only the return a
// navigation replaces. Route focus is the shell's (`~/shell/RouteFocus`).
const settle = () => act(() => new Promise<void>(resolve => setTimeout(() => requestAnimationFrame(() => resolve()), 0)));
function renderReader(extra: ReactNode = null) {
  const region = createRef<HTMLElement>();
  renderSection(<ArchiveRouteFocus regionRef={region}><main ref={region}><Routes>
    <Route path="/record-explanations" element={<RecordExplanations />} />
    {extra}
  </Routes></main></ArchiveRouteFocus>, { route: `/record-explanations?id=${FIXTURES.record_explanations[0].id}`, path: "*" });
}
const citation = () => screen.getAllByRole("button", { name: "View source 1 for Selected passage" })[0];

it("returns a closed source passage to its connected citation, without scrolling", async () => {
  renderReader();
  const button = citation();
  document.documentElement.scrollTop = 120;
  const focus = vi.spyOn(button, "focus");
  button.focus();
  fireEvent.click(button);
  fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
  await settle();
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(document.activeElement).toBe(button);
  expect(focus).toHaveBeenLastCalledWith({ preventScroll: true });
  expect(document.documentElement.scrollTop).toBe(120);
});

it("falls back to the Saved explanations heading once when its citation is gone", async () => {
  renderReader();
  const heading = screen.getByRole("heading", { level: 1, name: "Saved explanations" });
  const arrivals = vi.fn();
  heading.addEventListener("focus", arrivals);
  const button = citation();
  button.focus();
  fireEvent.click(button);
  const dialog = screen.getByRole("dialog");
  button.remove();
  fireEvent.keyDown(dialog, { key: "Escape" });
  await settle();
  expect(document.activeElement).toBe(heading);
  expect(document.activeElement).not.toBe(document.body);
  expect(arrivals).toHaveBeenCalledTimes(1);
});

/** A destination that focuses its own exact card, as `useOriginalTarget` does. */
function ExactOriginal() {
  const card = useRef<HTMLDivElement>(null);
  useEffect(() => { card.current?.focus({ preventScroll: true }); }, []);
  return <><PageHeader title="Original document" /><div ref={card} tabIndex={-1} id="exact-original">Exact original</div></>;
}

it("leaves focus to the destination when the passage's own original link navigates", async () => {
  renderReader(<Route path="/documents/:id" element={<ExactOriginal />} />);
  fireEvent.click(citation());
  fireEvent.click(within(screen.getByRole("dialog")).getByRole("link", { name: "Open archived original" }));
  await settle();
  await settle();
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(document.activeElement?.id).toBe("exact-original");
});

it.each([
  ["year", 2015, false, "2015"],
  ["year", 2015, true, "Around 2015"],
  ["unknown", null, false, "Date unknown"],
] as const)("renders saved record %s/%s/%s dates in its citation", (precision, year, approximate, label) => {
  const row = structuredClone(FIXTURES.record_explanations[0]);
  const source = row.result.sources.find(source => source.source.kind === "record")!;
  const record = FIXTURES.records.find(record => record.id === source.source.id)!;
  source.occurred_on = null;
  source.canonical = { ...record, date_precision: precision, occurred_year: year,
    occurred_on: null, occurred_on_approximate: approximate };
  source.coverage = { scope: "structured_record", completeness: "complete",
    text_truncated: false, warnings: [] };
  source.blocks = Object.entries(source.canonical).map(([key, value]) => ({
    id: `record:${source.source.id}/${key}/0`, source: source.source,
    label: key.replaceAll("_", " "), field_path: `/${key}`,
    text: `${key}: ${typeof value === "string" ? value : JSON.stringify(value)}`,
  }));
  const accepted = row.result.sources.flatMap(source => source.blocks.map(block => block.id));
  row.request.selected_block_ids = accepted;
  row.request.request.block_ids = accepted;
  expect(decodeExplanation(row)).not.toBeNull();
  const partial = structuredClone(row);
  partial.result.sources.find(source => source.source.kind === "record")!.coverage.scope = "selected_passages";
  expect(decodeExplanation(partial)).toBeNull();
  ingest(["record_explanations", 0, { rows: [row] }]);
  renderSection(<RecordExplanations />, { route: `/record-explanations?id=${row.id}`, path: "/record-explanations" });
  const details = screen.getByText("Selected source details").closest("details")!;
  details.open = true;
  fireEvent(details, new Event("toggle", { bubbles: true }));
  expect(screen.getAllByText(new RegExp(label)).length).toBeGreaterThan(0);
  const titleBlock = source.blocks.find(block => block.field_path === "/title")!;
  const number = row.result.sources.flatMap(source => source.blocks).findIndex(block => block.id === titleBlock.id) + 1;
  fireEvent.click(screen.getAllByRole("button", { name: new RegExp(`^View source ${number} for `) })[0]);
  expect(within(screen.getByRole("dialog")).getByText(new RegExp(label))).toBeTruthy();
  expect(screen.queryByText("Date precision")).toBeNull();
  expect(screen.queryByText("Occurred year")).toBeNull();
});
