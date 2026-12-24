import { AddLabPanelDialog } from "@/components/AddLabPanelDialog";
import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { toast } from "sonner";
import { api, ApiError, LOCAL_PHI_CLEARED_EVENT, NetworkError, sessionEpoch } from "@/lib/api";
import { RequireFlag } from "@/lib/featureFlags";
import { cleanupFlagHarness, deferred, memberFixture, renderFlagHarness } from "@/test/featureFlagHarness";
import type { DocumentMeta } from "@/lib/types";
import { ParseDocumentPage } from "./ParseDocumentPage";
import { historyPageOf } from "@/lib/historyPage";

const doc = { id: "document-a", member_id: "member-a", filename: "Synthetic.txt", content_type: "text/plain", document_type: "lab_report", document_date: "2026-10-16", created_at: "2026-10-16T12:00:00Z", collection_id: null, size_bytes: 32, extracted_count: 1, linked_record_ids: [], tags: [], exclude_from_processing: false, scan_status: "not_scanned", parse_status: "parsed", extraction_review_version: 7 } as DocumentMeta;
const measurement = { member_id: "member-a", text_preview: "Synthetic source", candidates: [{ metric_type: "weight", value: 71, unit: "kg", label: "Weight", context: "Weight 71 kg", measured_at: "2026-10-16T12:00:00", source: "regex" }] } as Awaited<ReturnType<typeof api.extractDocument>>;
const labs = { member_id: "member-a", text_preview: "Synthetic source", candidates: [], collected_on: "2026-10-16", panel_type_guess: "custom" } as Awaited<ReturnType<typeof api.labExtractDocument>>;
const enabled = { documents: true, labs: true, lab_extraction: true };
function mount(wrapped = false, role: "owner" | "viewer" = "owner") {
  return renderFlagHarness(wrapped ? <RequireFlag flag="lab_extraction"><ParseDocumentPage /></RequireFlag> : <ParseDocumentPage />, {
    domains: true, path: "/documents/extract?doc=document-a", role,
    seed: client => client.setQueryData(["members", "family-a"], [memberFixture]),
  });
}
beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] }); vi.setSystemTime(new Date("2026-10-20T12:00:00Z"));
  vi.spyOn(api, "featureFlags").mockResolvedValue(enabled);
  vi.spyOn(api, "listDocuments").mockResolvedValue([doc]);
  vi.spyOn(api, "getDocument").mockResolvedValue(doc);
  vi.spyOn(api, "listMembers").mockResolvedValue([memberFixture]);
  vi.spyOn(api, "listLabPanels").mockResolvedValue(historyPageOf([]));
  vi.spyOn(api, "getLabCatalog").mockResolvedValue({ analytes: [], panels: [] });
  vi.spyOn(api, "extractDocument").mockResolvedValue(measurement);
  vi.spyOn(api, "labExtractDocument").mockResolvedValue(labs);
  vi.spyOn(api, "createMeasurement").mockRejectedValue(new Error("Unexpected write"));
  vi.spyOn(api, "createLabPanel").mockRejectedValue(new Error("Unexpected write"));
  vi.spyOn(api, "updateDocument").mockRejectedValue(new Error("Unexpected write"));
});
afterEach(() => {
  cleanupFlagHarness();
  // An unconfirmed panel is kept for the session; each test is a new one.
  window.dispatchEvent(new Event(LOCAL_PHI_CLEARED_EVENT));
});

it.each(["Refresh suggestions", "Extract lab results"])("%s remains a read during a same-scope flag error", async label => {
  const h = mount();
  await screen.findByDisplayValue("71");
  await waitFor(() => expect(api.labExtractDocument).toHaveBeenCalledTimes(1));
  vi.mocked(api.featureFlags).mockRejectedValue(new Error("unreachable"));
  await act(async () => { await h.client.invalidateQueries({ queryKey: ["feature-flags"] }); });
  await screen.findByText("Couldn't check whether this page is available. Try again.");
  fireEvent.click(screen.getByRole("button", { name: label }));
  await waitFor(() => expect(api.labExtractDocument).toHaveBeenCalledTimes(2));
  expect(api.extractDocument).toHaveBeenCalledTimes(label === "Refresh suggestions" ? 2 : 1);
  expect(api.createLabPanel).not.toHaveBeenCalled();
  expect(api.createMeasurement).not.toHaveBeenCalled();
  expect(api.updateDocument).not.toHaveBeenCalled();
});

it.each(["no readings", "all readings skipped"])("Mark review complete sends the opened version and shows completion after success: %s", async scenario => {
  let currentDoc = { ...doc, extraction_reviewed_at: null } as DocumentMeta;
  vi.mocked(api.getDocument).mockImplementation(async () => currentDoc);
  vi.mocked(api.listDocuments).mockImplementation(async () => [currentDoc]);
  if (scenario === "no readings") vi.mocked(api.extractDocument).mockResolvedValue({ ...measurement, candidates: [] });
  const update = deferred<DocumentMeta>();
  vi.mocked(api.updateDocument).mockReturnValue(update.promise);
  const h = mount();
  if (scenario === "all readings skipped") fireEvent.click(await screen.findByRole("button", { name: /Skip/ }));
  expect(await screen.findByText("This clears the review reminder; it does not save any more results.")).not.toBeNull();
  const finish = await screen.findByRole("button", { name: "Mark review complete" });
  await waitFor(() => expect(finish).toHaveProperty("disabled", false));
  fireEvent.click(finish);
  await waitFor(() => expect(api.updateDocument).toHaveBeenCalledWith("family-a", "document-a", { extraction_reviewed: true, review_version: 7 }));
  expect(screen.queryByText("Review marked complete")).toBeNull();
  expect(finish).toHaveProperty("disabled", true);
  currentDoc = { ...currentDoc, extraction_reviewed_at: "2026-10-20T12:00:00Z", extraction_review_method: "explicit" };
  await act(async () => update.resolve(currentDoc));
  expect(await screen.findByText("Review marked complete")).not.toBeNull();
  expect(screen.queryByRole("button", { name: "Mark review complete" })).toBeNull();
  expect(screen.getByRole("button", { name: "Reopen review" })).not.toBeNull();
  expect(h.client.getQueryData(["document", "family-a", "document-a"])).toEqual(currentDoc);
  await waitFor(() => expect(h.client.getQueryData(["documents", "family-a"])).toEqual([currentDoc]));
  expect(api.updateDocument).toHaveBeenCalledTimes(1);
  expect(api.createMeasurement).not.toHaveBeenCalled();
  expect(api.createLabPanel).not.toHaveBeenCalled();
});

it("a viewer sees the review status but neither review action", async () => {
  vi.mocked(api.getDocument).mockResolvedValue({ ...doc, extraction_reviewed_at: "2026-10-20T12:00:00Z", extraction_review_method: "legacy_unknown" } as DocumentMeta);
  mount(false, "viewer");
  expect(await screen.findByText("Previously marked reviewed")).not.toBeNull();
  expect(screen.queryByRole("button", { name: "Mark review complete" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Reopen review" })).toBeNull();
  expect(api.updateDocument).not.toHaveBeenCalled();
});

it("a retained form submit cannot save against a replacement document", async () => {
  const editor = (documentId: string) => <AddLabPanelDialog familyId="family-a" member={memberFixture}
    catalog={{analytes: [], panels: []}} open onOpenChange={() => {}}
    seed={{panelType: "custom", documentId, collectedOn: "2026-08-14", results: [{analyte: "synthetic", analyte_label: "Synthetic", value: 1, label: "", confidence: 1, context: "", range_unread: false, source: "regex"}]}} />;
  const h = renderFlagHarness(editor("document-a"));
  await waitFor(() => expect(screen.getByRole("button", {name: "Save results"})).toHaveProperty("disabled", false));
  const form = screen.getByRole("button", {name: "Save results"}).closest("form")!;
  const key = Object.keys(form).find(name => name.startsWith("__reactProps$"))!;
  const submit = (form as unknown as Record<string, {onSubmit: (e: {preventDefault: () => void}) => void}>)[key].onSubmit;
  h.rerenderChildren(editor("document-b"));
  await act(async () => submit({preventDefault: vi.fn()}));
  expect(api.createLabPanel).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", {name: "Save results"}));
  await waitFor(() => expect(api.createLabPanel).toHaveBeenCalledTimes(1));
  expect(vi.mocked(api.createLabPanel).mock.calls[0][1].document_id).toBe("document-b");
});

it("metadata invalidation preserves corrected readings and an open lab draft", async () => {
  vi.mocked(api.labExtractDocument).mockResolvedValue({...labs, candidates: [{analyte: "synthetic", analyte_label: "Synthetic", value: 1, label: "", confidence: 1, context: "", range_unread: false, source: "regex"}]});
  const h = mount();
  fireEvent.change(await screen.findByDisplayValue("71"), {target: {value: "72"}});
  fireEvent.click(screen.getByRole("button", {name: "Extract lab results"}));
  await screen.findByRole("dialog");
  fireEvent.change(screen.getByLabelText("Notes"), {target: {value: "Unsaved correction"}});
  const metadata = deferred<DocumentMeta[]>();
  const detail = deferred<DocumentMeta>();
  vi.mocked(api.listDocuments).mockReturnValue(metadata.promise);
  vi.spyOn(api, "getDocument").mockReturnValue(detail.promise);
  act(() => {
    void h.client.invalidateQueries({queryKey: ["documents", "family-a"]});
    void h.client.invalidateQueries({queryKey: ["document", "family-a", "document-a"]});
  });
  await waitFor(() => expect(api.listDocuments).toHaveBeenCalledTimes(2));
  await act(async () => {});
  expect(screen.getByDisplayValue("72")).not.toBeNull();
  expect(screen.getByLabelText("Notes")).toHaveProperty("value", "Unsaved correction");
  await act(async () => { metadata.resolve([{...doc, filename: "Renamed.txt"}]); detail.resolve({...doc, filename: "Renamed.txt"}); });
  expect(screen.getByDisplayValue("72")).not.toBeNull();
  expect(screen.getByLabelText("Notes")).toHaveProperty("value", "Unsaved correction");
});

it("an older document absent from the list previews from its own metadata", async () => {
  vi.mocked(api.listDocuments).mockResolvedValue([]);
  const detail = vi.spyOn(api, "getDocument").mockResolvedValue(doc);
  mount();
  await screen.findByDisplayValue("71");
  expect(detail).toHaveBeenCalledWith("family-a", "document-a", expect.any(AbortSignal));
  expect(api.extractDocument).toHaveBeenCalledTimes(1);
  expect(api.labExtractDocument).toHaveBeenCalledTimes(1);
});

it.each(["pending", "error", "off", "hidden"])("direct review starts no previews while %s", async state => {
  const flags = deferred<Record<string, boolean>>();
  vi.mocked(api.featureFlags).mockReturnValue(flags.promise);
  const view = mount();
  if (state === "hidden") view.rerenderScope({ hidden: ["lab_extraction"] });
  await act(async () => {
    if (state === "error") flags.reject(new Error("Unavailable"));
    else if (state !== "pending") flags.resolve({ ...enabled, lab_extraction: state !== "off" });
  });
  expect(api.extractDocument).not.toHaveBeenCalled();
  expect(api.labExtractDocument).not.toHaveBeenCalled();
});

it("metadataBeforePreview and enabledRunsEachPreviewOnce", async () => {
  const metadata = deferred<DocumentMeta>(); vi.mocked(api.getDocument).mockReturnValue(metadata.promise);
  mount(); await act(async () => {});
  expect(api.extractDocument).not.toHaveBeenCalled(); expect(api.labExtractDocument).not.toHaveBeenCalled();
  await act(async () => metadata.resolve(doc));
  await screen.findByDisplayValue("71");
  expect(api.extractDocument).toHaveBeenCalledTimes(1); expect(api.labExtractDocument).toHaveBeenCalledTimes(1);
  expect(vi.mocked(api.extractDocument).mock.calls[0].slice(0, 2)).toEqual(["family-a", "document-a"]);
});

it.each(["private", "pending", "blocked", "missing"])("privatePendingBlockedNeverPreview: %s", async state => {
  if (state === "missing") vi.mocked(api.getDocument).mockRejectedValue(new Error("Not found"));
  else vi.mocked(api.getDocument).mockResolvedValue({ ...doc, exclude_from_processing: state === "private", scan_status: state === "private" ? "clean" : state as "pending" | "blocked" });
  mount(); await act(async () => {});
  expect(api.extractDocument).not.toHaveBeenCalled(); expect(api.labExtractDocument).not.toHaveBeenCalled();
});

it("viewerPreviewNoSave", async () => {
  mount(false, "viewer"); await screen.findByDisplayValue("71");
  expect(api.extractDocument).toHaveBeenCalledTimes(1); expect(api.labExtractDocument).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole("button", { name: /^Import/ })).toBeNull();
  expect(api.createMeasurement).not.toHaveBeenCalled(); expect(api.createLabPanel).not.toHaveBeenCalled();
});

it("labs off withholds lab reads while independently enabled measurements preview", async () => {
  vi.mocked(api.featureFlags).mockResolvedValue({ ...enabled, labs: false });
  mount(); await screen.findByDisplayValue("71");
  expect(api.listLabPanels).not.toHaveBeenCalled(); expect(api.getLabCatalog).not.toHaveBeenCalled();
  expect(api.labExtractDocument).not.toHaveBeenCalled();
});

it.each([false, true])("flagFlipDropsLateSeedsAndDialog, wrapped=%s", async wrapped => {
  const extract = deferred<typeof measurement>(); const lab = deferred<typeof labs>();
  vi.mocked(api.extractDocument).mockReturnValue(extract.promise); vi.mocked(api.labExtractDocument).mockReturnValue(lab.promise);
  const view = mount(wrapped);
  await waitFor(() => expect(api.extractDocument).toHaveBeenCalledTimes(1));
  const query = view.client.getQueryCache().find({ queryKey: ["extract", "family-a", "document-a", "member-a"] });
  const callback = query!.options.queryFn as (context: unknown) => Promise<unknown>;
  await act(async () => view.client.setQueryData(["feature-flags", "user-a", sessionEpoch(), "family-a"], { ...enabled, lab_extraction: false }));
  await act(async () => { extract.resolve(measurement); lab.resolve(labs); });
  expect(screen.queryByDisplayValue("71")).toBeNull();
  expect(view.client.getQueryData(["extract", "family-a", "document-a", "member-a"])).toBeUndefined();
  await expect(callback({ signal: new AbortController().signal })).rejects.toMatchObject({ name: "AbortError" });
  expect(api.extractDocument).toHaveBeenCalledTimes(1);
  await act(async () => view.client.setQueryData(["feature-flags", "user-a", sessionEpoch(), "family-a"], enabled));
  await expect(callback({ signal: new AbortController().signal })).rejects.toMatchObject({ name: "AbortError" });
});

it("wrappedReviewUnmountRetiresCallbacks including real lab mutation onSuccess", async () => {
  const view = mount(true); await screen.findByDisplayValue("71");
  const info = vi.spyOn(toast, "info");
  fireEvent.click(await screen.findByRole("button", { name: "Extract lab results" }));
  await waitFor(() => expect(api.labExtractDocument).toHaveBeenCalledTimes(2));
  const mutation = view.client.getMutationCache().getAll().find(m => m.options.onSuccess && m.state.status === "success")!;
  const retained = mutation.options;
  const originalCalls = vi.mocked(api.labExtractDocument).mock.calls.length;
  view.rerenderScope({ hidden: ["lab_extraction"] });
  await waitFor(() => expect(screen.queryByDisplayValue("71")).toBeNull());
  info.mockClear();
  await expect(retained.mutationFn!(undefined, {} as never)).rejects.toMatchObject({ name: "AbortError" });
  await retained.onSuccess!(labs, undefined, undefined, {} as never);
  expect(api.labExtractDocument).toHaveBeenCalledTimes(originalCalls);
  expect(info).not.toHaveBeenCalled();
  view.rerenderScope({ hidden: [] });
  await expect(retained.mutationFn!(undefined, {} as never)).rejects.toMatchObject({ name: "AbortError" });
});

it("manualLabNeedsNoExtraction and a retained save retires with labs", async () => {
  vi.mocked(api.featureFlags).mockResolvedValue({ ...enabled, lab_extraction: false });
  const saved = { id: "panel-a", member_id: "member-a", document_id: "document-a", panel_type: "custom", panel_name: "Synthetic", collected_on: "2026-10-16", fasting: false, source: "manual", lab_name: null, notes: null, exclude_from_processing: false, created_at: "2026-10-16T12:00:00Z", results: [] } as Awaited<ReturnType<typeof api.createLabPanel>>;
  const held = deferred<typeof saved>();
  vi.mocked(api.createLabPanel).mockReturnValue(held.promise);
  const onSaved = vi.fn();
  const h = renderFlagHarness(<AddLabPanelDialog familyId="family-a" member={memberFixture}
    catalog={{analytes: [], panels: []}} open onOpenChange={() => {}} onSaved={onSaved}
    seed={{panelType: "custom", documentId: "document-a", collectedOn: "2026-08-14", results: [{analyte: "synthetic", analyte_label: "Synthetic", value: 1, label: "", confidence: 1, context: "", range_unread: false, source: "regex"}]}} />);
  await waitFor(() => expect(api.featureFlags).toHaveBeenCalledTimes(1));
  await act(async () => {});
  const form = screen.getByRole("button", {name: "Save results"}).closest("form")!;
  const retained = retainedSubmit(form);
  fireEvent.submit(form);
  await waitFor(() => expect(api.createLabPanel).toHaveBeenCalledTimes(1));
  h.rerenderScope({hidden: ["labs"]});
  await act(async () => { retained({preventDefault: vi.fn()}); held.resolve(saved); });
  expect(onSaved).not.toHaveBeenCalled();
  expect(api.createLabPanel).toHaveBeenCalledTimes(1);
});

function retainedClick(button: HTMLElement): () => Promise<void> {
  const key = Object.keys(button).find(name => name.startsWith("__reactProps$"))!;
  return (button as unknown as Record<string, {onClick: () => Promise<void>}>)[key].onClick;
}
it("both preview callbacks retire when saved panels finish after the automatic previews", async () => {
  const panels = deferred<Awaited<ReturnType<typeof api.listLabPanels>>>();
  vi.mocked(api.listLabPanels).mockReturnValue(panels.promise);
  const h = mount(true);
  await screen.findByDisplayValue("71");
  await waitFor(() => expect(api.labExtractDocument).toHaveBeenCalledTimes(1));
  expect(screen.getByRole("button", {name: "Refresh suggestions"})).toHaveProperty("disabled", false);
  expect(screen.queryByRole("button", {name: "Extract lab results"})).toBeNull();
  await act(async () => panels.resolve(historyPageOf([])));
  await waitFor(() => expect(screen.getByRole("button", {name: "Extract lab results"})).toHaveProperty("disabled", false));
  const callbacks = screen.getAllByRole("button", {name: /^(Refresh suggestions|Extract lab results)$/}).map(retainedClick);
  expect(callbacks).toHaveLength(2);
  h.rerenderScope({hidden: ["lab_extraction"]});
  await act(async () => { for (const callback of callbacks) await callback(); });
  expect(api.extractDocument).toHaveBeenCalledTimes(1);
  expect(api.labExtractDocument).toHaveBeenCalledTimes(1);
  h.rerenderScope({hidden: []});
  await screen.findByDisplayValue("71");
  await waitFor(() => expect(api.labExtractDocument).toHaveBeenCalledTimes(2));
  await act(async () => { for (const callback of callbacks) await callback(); });
  expect(api.extractDocument).toHaveBeenCalledTimes(2);
  expect(api.labExtractDocument).toHaveBeenCalledTimes(2);
  expect(api.createMeasurement).not.toHaveBeenCalled();
  expect(api.createLabPanel).not.toHaveBeenCalled();
  expect(api.updateDocument).not.toHaveBeenCalled();
});
it("rescanAndLabMutationRecheckGate: a held rescan retires without an unhandled cancellation", async () => {
  const h = mount(); await screen.findByDisplayValue("71");
  const callback = retainedClick(screen.getByRole("button", {name: "Refresh suggestions"}));
  const held = deferred<typeof measurement>(); vi.mocked(api.extractDocument).mockReturnValue(held.promise);
  const rescan = callback();
  await waitFor(() => expect(api.extractDocument).toHaveBeenCalledTimes(2));
  h.rerenderScope({hidden: ["lab_extraction"]});
  await act(async () => held.resolve(measurement));
  await expect(rescan).resolves.toBeUndefined();
  await callback();
  expect(api.extractDocument).toHaveBeenCalledTimes(2);
  expect(screen.queryByDisplayValue("71")).toBeNull();
});

it("staleCacheCannotRepopulate before metadata and a fresh preview", async () => {
  const metadata = deferred<DocumentMeta>(); vi.mocked(api.getDocument).mockReturnValue(metadata.promise);
  const preview = deferred<typeof measurement>(); vi.mocked(api.extractDocument).mockReturnValue(preview.promise);
  const h = renderFlagHarness(<ParseDocumentPage />, {domains: true, path: "/documents/extract?doc=document-a", seed: client => {
    client.setQueryData(["extract", "family-a", "document-a", "member-a"], {...measurement, candidates: [{...measurement.candidates[0], value: 999}]});
  }});
  await act(async () => {});
  expect(screen.queryByDisplayValue("999")).toBeNull(); expect(api.extractDocument).not.toHaveBeenCalled();
  await act(async () => metadata.resolve(doc));
  await waitFor(() => expect(api.extractDocument).toHaveBeenCalledTimes(1));
  expect(screen.queryByDisplayValue("999")).toBeNull();
  await act(async () => preview.resolve(measurement));
  await screen.findByDisplayValue("71");
  h.rerenderScope({familyId: "family-b"});
  expect(screen.queryByDisplayValue("71")).toBeNull();
});


it("familyDocSwitchDropsRows: manual lab callback cannot write or publish the previous document", async () => {
  const held = deferred<Awaited<ReturnType<typeof api.createLabPanel>>>();
  vi.mocked(api.createLabPanel).mockReturnValue(held.promise);
  const onSaved = vi.fn();
  const editor = (documentId: string) => <AddLabPanelDialog familyId="family-a" member={memberFixture}
    catalog={{analytes: [], panels: []}} open onOpenChange={() => {}} onSaved={onSaved}
    seed={{panelType: "custom", documentId, collectedOn: "2026-08-14", results: [{analyte: "synthetic", analyte_label: "Synthetic", value: 1, label: "", confidence: 1, context: "", range_unread: false, source: "regex"}]}} />;
  const h = renderFlagHarness(editor("document-a"));
  await waitFor(() => expect(api.featureFlags).toHaveBeenCalledTimes(1));
  await act(async () => {});
  const form = screen.getByRole("button", {name: "Save results"}).closest("form")!;
  const retained = retainedSubmit(form);
  fireEvent.submit(form);
  await waitFor(() => expect(api.createLabPanel).toHaveBeenCalledTimes(1));
  h.rerenderChildren(editor("document-b"));
  const result: Awaited<ReturnType<typeof api.createLabPanel>> = {id: "panel-a", member_id: "member-a", document_id: "document-a", panel_type: "custom", panel_name: "Synthetic", collected_on: "2026-10-16", fasting: false, source: "manual", lab_name: null, notes: null, exclude_from_processing: false, created_at: "2026-10-16T12:00:00Z", results: []};
  await act(async () => held.resolve(result));
  expect(onSaved).not.toHaveBeenCalled();
  await act(async () => retained({preventDefault: vi.fn()}));
  expect(onSaved).not.toHaveBeenCalled();
  expect(api.createLabPanel).toHaveBeenCalledTimes(1);
});


it("failedFlagRetryNeverExtracts", async () => {
  vi.mocked(api.featureFlags).mockRejectedValue(new Error("Availability unavailable"));
  const h = mount(true);
  fireEvent.click(await screen.findByRole("button", {name: "Try again"}));
  await waitFor(() => expect(api.featureFlags).toHaveBeenCalledTimes(2));
  await screen.findByRole("button", {name: "Try again"});
  expect(h.location()).toBe("/documents/extract?doc=document-a");
  expect(api.listDocuments).not.toHaveBeenCalled();
  expect(api.extractDocument).not.toHaveBeenCalled();
  expect(api.labExtractDocument).not.toHaveBeenCalled();
});

it("wrappedReviewUnmountRetiresCallbacks drops a held mutation and external success after reenable", async () => {
  const h = mount(true); await screen.findByDisplayValue("71");
  const held = deferred<typeof labs>();
  vi.mocked(api.labExtractDocument).mockReturnValue(held.promise);
  const info = vi.spyOn(toast, "info");
  fireEvent.click(screen.getByRole("button", {name: "Extract lab results"}));
  await waitFor(() => expect(api.labExtractDocument).toHaveBeenCalledTimes(2));
  const retained = h.client.getMutationCache().getAll().slice(-1)[0].options;
  h.rerenderScope({hidden: ["lab_extraction"]});
  await waitFor(() => expect(screen.queryByDisplayValue("71")).toBeNull());
  info.mockClear();
  await act(async () => held.resolve(labs));
  expect(info).not.toHaveBeenCalled();
  expect(screen.queryByRole("dialog")).toBeNull();
  h.rerenderScope({hidden: []});
  await screen.findByDisplayValue("71");
  const before = vi.mocked(api.labExtractDocument).mock.calls.length;
  await expect(retained.mutationFn!(undefined, {} as never)).rejects.toMatchObject({name: "AbortError"});
  await retained.onSuccess!(labs, undefined, undefined, {} as never);
  expect(info).not.toHaveBeenCalled();
  expect(api.labExtractDocument).toHaveBeenCalledTimes(before);
  expect(screen.queryByRole("dialog")).toBeNull();
});

it.each(["Extract lab results", "Import 1 reading(s)", "Mark review complete"])("a retained %s action cannot target a replacement document", async label => {
  const second = {...doc, id: "document-b", filename: "Second.txt"};
  vi.mocked(api.listDocuments).mockResolvedValue([doc, second]);
  vi.mocked(api.getDocument).mockImplementation(async (_family, id) => id === second.id ? second : doc);
  mount();
  const button = await screen.findByRole("button", {name: label});
  await waitFor(() => expect(button).toHaveProperty("disabled", false));
  const callback = retainedClick(button);
  fireEvent.change(screen.getByLabelText("Document"), {target: {value: second.id}});
  await waitFor(() => expect(api.extractDocument).toHaveBeenCalledTimes(2));
  await screen.findByRole("button", {name: label});
  const labCalls = vi.mocked(api.labExtractDocument).mock.calls.length;
  await act(async () => { await callback(); });
  expect(api.labExtractDocument).toHaveBeenCalledTimes(labCalls);
  expect(api.createMeasurement).not.toHaveBeenCalled();
  expect(api.updateDocument).not.toHaveBeenCalled();
});

it.each(["private", "blocked", "member", "mismatched id"])("changed %s metadata retires the current draft", async change => {
  const h = mount();
  fireEvent.change(await screen.findByDisplayValue("71"), {target: {value: "72"}});
  const next = {...doc, exclude_from_processing: change === "private", scan_status: change === "blocked" ? "blocked" : "clean",
    member_id: change === "member" ? "member-b" : doc.member_id,
    id: change === "mismatched id" ? "wrong-document" : doc.id} as DocumentMeta;
  vi.mocked(api.getDocument).mockResolvedValue(next);
  if (change === "member") vi.mocked(api.extractDocument).mockReturnValue(deferred<typeof measurement>().promise);
  await act(async () => { await h.client.invalidateQueries({queryKey: ["document", "family-a", doc.id]}); });
  await waitFor(() => expect(screen.queryByDisplayValue("72")).toBeNull());
});

it("failed selected metadata offers a guarded retry before any preview", async () => {
  vi.mocked(api.getDocument).mockRejectedValueOnce(new Error("Unavailable")).mockResolvedValue(doc);
  const h = mount();
  const retry = await screen.findByRole("button", {name: "Try again"});
  expect(screen.getByText("Couldn't load this document. Try again.")).not.toBeNull();
  expect(api.extractDocument).not.toHaveBeenCalled();
  expect(api.labExtractDocument).not.toHaveBeenCalled();
  const retained = retainedClick(retry);
  fireEvent.click(retry);
  await screen.findByDisplayValue("71");
  // The metadata retry, then the review's own live read that pins its version.
  await waitFor(() => expect(api.getDocument).toHaveBeenCalledTimes(3));
  h.rerenderScope({hidden: ["documents"]});
  await act(async () => { await retained(); });
  expect(api.getDocument).toHaveBeenCalledTimes(3);
});

// same-scope availability checks must not discard an editor or a committed result.
it.each(["stale", "profile"])("%s flag revalidation preserves extraction corrections and manual lab draft", async trigger => {
  const h = mount(true);
  fireEvent.change(await screen.findByDisplayValue("71"), {target: {value: "72"}});
  fireEvent.click(screen.getByRole("button", {name: "Add lab results by hand"}));
  await screen.findByRole("dialog");
  fireEvent.change(screen.getByLabelText("Notes"), {target: {value: "Keep this draft"}});
  const refresh = deferred<Record<string, boolean>>();
  vi.mocked(api.featureFlags).mockReturnValue(refresh.promise);
  if (trigger === "stale") {
    vi.setSystemTime(new Date("2026-10-20T12:05:01Z")); h.rerenderScope({});
  } else act(() => { void h.client.invalidateQueries({queryKey: ["feature-flags"]}); });
  await waitFor(() => expect(api.featureFlags).toHaveBeenCalledTimes(2));
  expect(screen.getByDisplayValue("72")).not.toBeNull();
  expect(screen.getByLabelText("Notes")).toHaveProperty("value", "Keep this draft");
  await act(async () => refresh.resolve(enabled));
  expect(screen.getByDisplayValue("72")).not.toBeNull();
  expect(screen.getByLabelText("Notes")).toHaveProperty("value", "Keep this draft");
  expect(api.extractDocument).toHaveBeenCalledTimes(1);
});

it.each(["pending", "error"])("an in-flight lab save publishes success during flag revalidation: %s", async answer => {
  const saved = deferred<Awaited<ReturnType<typeof api.createLabPanel>>>();
  vi.mocked(api.createLabPanel).mockReturnValue(saved.promise);
  const success = vi.spyOn(toast, "success");
  const h = renderFlagHarness(<AddLabPanelDialog familyId="family-a" member={memberFixture}
    catalog={{analytes: [], panels: []}} open onOpenChange={() => {}}
    seed={{panelType: "custom", collectedOn: "2026-08-14", results: [{analyte: "synthetic", analyte_label: "Synthetic", value: 1, label: "", confidence: 1, context: "", range_unread: false, source: "regex"}]}} />);
  await waitFor(() => expect(screen.getByRole("button", {name: "Save results"})).toHaveProperty("disabled", false));
  fireEvent.click(screen.getByRole("button", {name: "Save results"}));
  await waitFor(() => expect(api.createLabPanel).toHaveBeenCalledTimes(1));
  const refresh = deferred<Record<string, boolean>>();
  vi.mocked(api.featureFlags).mockReturnValue(refresh.promise);
  act(() => { void h.client.invalidateQueries({queryKey: ["feature-flags"]}); });
  await waitFor(() => expect(api.featureFlags).toHaveBeenCalledTimes(2));
  if (answer === "error") await act(async () => refresh.reject(new Error("Unavailable")));
  await act(async () => saved.resolve({id: "saved"} as Awaited<ReturnType<typeof api.createLabPanel>>));
  await waitFor(() => expect(success).toHaveBeenCalledWith("Results saved"));
});

it("a failed flag revalidation keeps the draft and blocks new lab writes until availability Retry succeeds", async () => {
  const h = mount(true);
  fireEvent.change(await screen.findByDisplayValue("71"), {target: {value: "72"}});
  fireEvent.click(screen.getByRole("button", {name: "Add lab results by hand"}));
  await screen.findByRole("dialog");
  fireEvent.change(screen.getByLabelText("Notes"), {target: {value: "Keep this draft"}});
  fireEvent.click(screen.getByRole("button", {name: "Add analyte"}));
  fireEvent.change(screen.getAllByLabelText("Analyte name").slice(-1)[0], {target: {value: "Synthetic"}});
  fireEvent.change(screen.getByLabelText("Synthetic value"), {target: {value: "13"}});
  vi.mocked(api.featureFlags).mockRejectedValue(new Error("Unavailable"));
  await act(async () => { await h.client.invalidateQueries({queryKey: ["feature-flags"]}); });
  expect((await screen.findAllByText("Couldn't check whether this page is available. Try again.")).length).toBeGreaterThan(0);
  expect(screen.getByDisplayValue("72")).not.toBeNull();
  expect(screen.getByLabelText("Notes")).toHaveProperty("value", "Keep this draft");
  fireEvent.submit(screen.getByRole("button", {name: "Save results"}).closest("form")!);
  await act(async () => {});
  expect(api.createLabPanel).not.toHaveBeenCalled();
  vi.mocked(api.featureFlags).mockResolvedValue(enabled);
  fireEvent.click(screen.getByRole("button", {name: "Try again"}));
  await waitFor(() => expect(screen.queryByText("Couldn't check whether this page is available. Try again.")).toBeNull());
  expect(screen.getByLabelText("Notes")).toHaveProperty("value", "Keep this draft");
  fireEvent.click(screen.getByRole("button", {name: "Save results"}));
  await waitFor(() => expect(api.createLabPanel).toHaveBeenCalledTimes(1));
});

it.each(["pending", "blocked", "private"])("selected %s document explains why extraction is unavailable", async state => {
  vi.mocked(api.getDocument).mockResolvedValue({...doc, scan_status: state === "private" ? "clean" : state,
    exclude_from_processing: state === "private"} as DocumentMeta);
  mount();
  const copy = state === "private" ? "This document is excluded from processing." : state === "blocked"
    ? "This file didn't pass the security check, so it was removed. It was never shared."
    : "Every file is checked for viruses before it can be opened or shared. This usually takes a few seconds, or a minute or two if the checker was idle.";
  expect(await screen.findByText(copy)).not.toBeNull();
  expect(api.extractDocument).not.toHaveBeenCalled();
});

it("selected pending document polls with bounded backoff and starts extraction once clean", async () => {
  vi.mocked(api.getDocument).mockResolvedValue({...doc, scan_status: "pending", parse_status: "pending"});
  const h = mount();
  await waitFor(() => expect(api.getDocument).toHaveBeenCalledTimes(1));
  const query = h.client.getQueryCache().find({queryKey: ["document", "family-a", "document-a"]})!;
  const interval = (query.options as {refetchInterval?: unknown}).refetchInterval as (q: typeof query) => number | false;
  expect(interval(query)).toBe(5000);
  vi.setSystemTime(new Date("2026-10-20T12:02:01Z")); expect(interval(query)).toBe(30000);
  vi.setSystemTime(new Date("2026-10-20T12:10:01Z")); expect(interval(query)).toBe(false);
  vi.mocked(api.getDocument).mockResolvedValue({...doc, scan_status: "clean", parse_status: "pending"});
  await act(async () => { await h.client.refetchQueries({queryKey: ["document", "family-a", "document-a"]}); });
  await waitFor(() => expect(api.extractDocument).toHaveBeenCalledTimes(1));
  expect(interval(query)).toBe(false);
});

it("a revalidation answering false retires the extraction tree", async () => {
  const h = mount(true);
  fireEvent.change(await screen.findByDisplayValue("71"), {target: {value: "72"}});
  const refresh = deferred<Record<string, boolean>>();
  vi.mocked(api.featureFlags).mockReturnValue(refresh.promise);
  act(() => { void h.client.invalidateQueries({queryKey: ["feature-flags"]}); });
  await waitFor(() => expect(api.featureFlags).toHaveBeenCalledTimes(2));
  expect(screen.getByDisplayValue("72")).not.toBeNull();
  await act(async () => refresh.resolve({...enabled, lab_extraction: false}));
  await screen.findByText("Home");
  expect(screen.queryByDisplayValue("72")).toBeNull();
});

// Capture the actual form action, including its owner fence, without assuming a mutation implementation.
function retainedSubmit(form: HTMLFormElement) {
  const key = Object.keys(form).find(name => name.startsWith("__reactProps$"))!;
  return (form as unknown as Record<string, {onSubmit: (e: {preventDefault: () => void}) => void}>)[key].onSubmit;
}

it("a lost lab response survives revalidation error and hide/reopen with the exact body and key", async () => {
  vi.mocked(api.createLabPanel).mockRejectedValue(new NetworkError());
  const h = renderFlagHarness(<AddLabPanelDialog familyId="family-a" member={memberFixture}
    catalog={{analytes: [], panels: []}}
    seed={{panelType: "custom", documentId: "document-a", collectedOn: "2026-08-14", results: [{analyte: "synthetic", analyte_label: "Synthetic", value: 6.2, label: "", confidence: 1, context: "", range_unread: false, source: "regex"}]}} />);
  await waitFor(() => expect(api.featureFlags).toHaveBeenCalledTimes(1));
  fireEvent.click(screen.getByRole("button", {name: "Add results"}));
  fireEvent.change(screen.getByLabelText("Notes"), {target: {value: "Retain exact draft"}});
  fireEvent.click(screen.getByRole("switch", {name: /^Keep private/}));
  fireEvent.click(screen.getByRole("button", {name: "Save results"}));
  await screen.findByRole("button", {name: "Retry"});
  const original = vi.mocked(api.createLabPanel).mock.calls[0];
  vi.mocked(api.featureFlags).mockRejectedValue(new Error("Unavailable"));
  await act(async () => { await h.client.invalidateQueries({queryKey: ["feature-flags"]}); });
  expect(screen.getByLabelText("Notes").matches(":disabled")).toBe(true);
  fireEvent.click(screen.getByRole("button", {name: "Close"}));
  fireEvent.click(await screen.findByRole("button", {name: "Leave form"}));
  fireEvent.click(screen.getByRole("button", {name: "Add results"}));
  expect(screen.getByLabelText("Notes")).toHaveProperty("value", "Retain exact draft");
  expect(api.createLabPanel).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole("button", {name: "Retry"}));
  await waitFor(() => expect(api.createLabPanel).toHaveBeenCalledTimes(2));
  expect(vi.mocked(api.createLabPanel).mock.calls[1]).toEqual(original);
  expect(original[1]).toMatchObject({notes: "Retain exact draft", exclude_from_processing: true});
  expect(screen.getByRole("button", {name: "Save results"}).matches(":disabled")).toBe(true);
});

it("a report's unconfirmed panel comes back with its key when the report is reopened", async () => {
  vi.mocked(api.createLabPanel).mockRejectedValueOnce(new NetworkError()).mockResolvedValue({id: "panel-1"} as never);
  const seeded = <AddLabPanelDialog familyId="family-a" member={memberFixture} catalog={{analytes: [], panels: []}}
    seed={{panelType: "custom", documentId: "document-a", collectedOn: "2026-08-14", results: [{analyte: "synthetic", analyte_label: "Synthetic", value: 6.2, label: "", confidence: 1, context: "", range_unread: false, source: "regex"}]}} />;
  let view!: ReturnType<typeof renderFlagHarness>;
  const visit = async () => {
    view = renderFlagHarness(seeded, { seed: client => client.setQueryData(["usage", "family-a"], { default_private: true }) });
    fireEvent.click(await screen.findByRole("button", {name: "Add results"}));
  };
  await visit();
  fireEvent.change(await screen.findByLabelText("Synthetic value"), {target: {value: "6.4"}});
  fireEvent.change(screen.getByLabelText("Notes"), {target: {value: "Read from the report"}});
  fireEvent.click(screen.getByRole("button", {name: "Save results"}));
  await screen.findByRole("button", {name: "Retry"});
  view.unmount();

  await visit();
  // The page read the report again, but the panel already sent is what may be stored.
  expect(await screen.findByLabelText("Synthetic value")).toHaveProperty("value", "6.4");
  expect(screen.getByLabelText("Notes")).toHaveProperty("value", "Read from the report");
  // The person left "Keep private" alone, so it still shows what the family's default will store.
  expect(screen.getByRole("switch", {name: /private/i}).getAttribute("aria-checked")).toBe("true");
  expect(screen.getByRole("button", {name: "Save results"}).matches(":disabled")).toBe(true);
  fireEvent.click(screen.getByRole("button", {name: "Retry"}));
  await waitFor(() => expect(api.createLabPanel).toHaveBeenCalledTimes(2));
  const [first, second] = vi.mocked(api.createLabPanel).mock.calls;
  expect(second).toEqual(first);
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  view.unmount();

  // Confirmed, so it is not kept: the next one is a new panel.
  await visit();
  expect(await screen.findByLabelText("Synthetic value")).toHaveProperty("value", "6.2");
  fireEvent.click(screen.getByRole("button", {name: "Save results"}));
  await waitFor(() => expect(api.createLabPanel).toHaveBeenCalledTimes(3));
  expect(vi.mocked(api.createLabPanel).mock.calls[2][2]).not.toEqual(first[2]);
});

it("a report's unconfirmed panel comes back in the review it was sent from, not a closed dialog", async () => {
  vi.mocked(api.labExtractDocument).mockResolvedValue({...labs, candidates: [{analyte: "synthetic", analyte_label: "Synthetic", value: 6.2, label: "", confidence: 1, context: "", range_unread: false, source: "regex"}]} as typeof labs);
  vi.mocked(api.createLabPanel).mockRejectedValueOnce(new NetworkError()).mockResolvedValue({id: "panel-1", results: []} as never);
  const visit = async () => {
    const view = renderFlagHarness(<ParseDocumentPage />, {
      domains: true, path: "/documents/extract?doc=document-a", role: "owner",
      // Everything the hidden "by hand" dialog needs is already read.
      seed: client => { client.setQueryData(["members", "family-a"], [memberFixture]); client.setQueryData(["lab-catalog", "family-a"], {analytes: [], panels: []}); },
    });
    fireEvent.click(await screen.findByRole("button", {name: "Review 1 lab result"}));
    return view;
  };
  const first = await visit();
  fireEvent.click(await screen.findByRole("button", {name: "Save results"}));
  await screen.findByRole("button", {name: "Retry"});
  first.unmount();

  await visit();
  fireEvent.click(await screen.findByRole("button", {name: "Retry"}));
  await waitFor(() => expect(api.createLabPanel).toHaveBeenCalledTimes(2));
  const [sent, again] = vi.mocked(api.createLabPanel).mock.calls;
  expect(again).toEqual(sent);
});

it("changing whether readings replace sends none of the stored ones again", async () => {
  vi.mocked(api.extractDocument).mockResolvedValue({...measurement, candidates: [measurement.candidates[0], {...measurement.candidates[0], value: 72}]});
  const refused = new ApiError(422, "Too high", undefined, true);
  vi.mocked(api.createMeasurement).mockResolvedValueOnce({id: "r1"} as never).mockRejectedValueOnce(refused).mockResolvedValue({id: "r2"} as never);
  mount();
  fireEvent.click(await screen.findByRole("button", {name: "Import 2 reading(s)"}));
  await waitFor(() => expect(api.createMeasurement).toHaveBeenCalledTimes(2));
  const replace = await screen.findByRole("checkbox", {name: /Replace any existing reading/});
  await waitFor(() => expect(replace.matches(":disabled")).toBe(false));
  fireEvent.click(replace);
  fireEvent.click(screen.getByRole("button", {name: "Import 1 reading(s)"}));
  await waitFor(() => expect(api.createMeasurement).toHaveBeenCalledTimes(3));
  expect(vi.mocked(api.createMeasurement).mock.calls[2][1]).toMatchObject({value: 72, overwrite: false, document_id: "document-a"});
});

it("leaving a refused panel forgets it, so the report's own results are offered again", async () => {
  vi.mocked(api.labExtractDocument).mockResolvedValue({...labs, candidates: [{analyte: "synthetic", analyte_label: "Synthetic", value: 6.2, label: "", confidence: 1, context: "", range_unread: false, source: "regex"}]} as typeof labs);
  vi.mocked(api.createLabPanel).mockRejectedValue(new ApiError(422, "Each analyte may appear only once", undefined, true));
  mount();
  fireEvent.click(await screen.findByRole("button", {name: "Review 1 lab result"}));
  fireEvent.change(await screen.findByLabelText("Synthetic value"), {target: {value: "9"}});
  fireEvent.click(screen.getByRole("button", {name: "Save results"}));
  await screen.findByText(/Each analyte may appear only once/);
  fireEvent.keyDown(screen.getByRole("dialog"), {key: "Escape"});
  fireEvent.click(await screen.findByRole("button", {name: "Leave form"}));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  fireEvent.click(screen.getByRole("button", {name: "Review 1 lab result"}));
  expect(await screen.findByLabelText("Synthetic value")).toHaveProperty("value", "6.2");
});

it("previews a result printed only as a limit as the report printed it", async () => {
  vi.mocked(api.labExtractDocument).mockResolvedValue({ ...labs, candidates: [{ analyte: "crp", analyte_label: "CRP", value: null,
    value_text: "< 0.5", ref_text: "< 5", unit: "mg/L", label: "CRP", confidence: 1, context: "CRP < 0.5 mg/L (<5)", range_unread: false, source: "regex" }] });
  mount();
  expect(await screen.findByText("CRP: < 0.5 mg/L")).toBeTruthy();
});
