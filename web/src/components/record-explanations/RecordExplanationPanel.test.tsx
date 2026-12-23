import { FeatureFlagProvider } from "@/lib/featureFlags";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { PageHeader } from "@/components/PageHeader";
import { RouteFocusProvider, RouteFocusFallback } from "@/components/RouteFocus";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, NetworkError, sessionEpoch } from "@/lib/api";
import { markOffline, resetOfflineState } from "@/lib/offlineState";
import { UNCONFIRMED_WRITE_MESSAGE } from "@/lib/writeOutcome";
import type { Schemas } from "@/lib/schema";
import { UnitProvider } from "@/providers/UnitProvider";
import { UnderstandRecordButton } from "./UnderstandRecordButton";
import { historyPageOf } from "@/lib/historyPage";

// Exercise related previews, generation and comparisons on pre-AbortSignal.any browsers.
const abortSignalAny = AbortSignal.any;
beforeEach(() => { AbortSignal.any = undefined as never; });
afterEach(() => { AbortSignal.any = abortSignalAny; });

const apiMock = vi.hoisted(() => ({
  capability: vi.fn(),
  source: vi.fn(),
  create: vi.fn(),
  get: vi.fn(),
  listRecords: vi.fn(),
  listMembers: vi.fn(),
  listDocuments: vi.fn(),
  listLabPanels: vi.fn(),
  listSupplements: vi.fn(),
  sessionIdentity: vi.fn(),
  document: vi.fn(),
  saveQuestions: vi.fn(),
  savedQuestions: vi.fn(),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  // The real error vocabulary, so a test can fail a read the way request() does.
  const { ApiError, NetworkError, isUnreachable, sessionEpoch } = await importOriginal<typeof import("@/lib/api")>();
  return { ApiError, NetworkError, isUnreachable, sessionEpoch,
  api: {
    featureFlags: vi.fn().mockResolvedValue({documents: true, labs: true, record_explanations: true}),
    getDocument: apiMock.document,
    saveRecordExplanationQuestions: apiMock.saveQuestions,
    listSavedRecordExplanationQuestions: apiMock.savedQuestions,
    recordExplanationCapability: apiMock.capability,
    recordExplanationSource: apiMock.source,
    createRecordExplanation: apiMock.create,
    getRecordExplanation: apiMock.get,
    listRecords: apiMock.listRecords,
    listMembers: apiMock.listMembers,
    listDocuments: apiMock.listDocuments,
    listLabPanels: apiMock.listLabPanels,
    listSupplements: apiMock.listSupplements,
  },
  LOCAL_PHI_CLEARED_EVENT: "dm-local-phi-cleared",
  sessionIdentity: apiMock.sessionIdentity,
  };
});
vi.mock("@/components/DocumentPreview", () => ({ DocumentPreview: ({doc}: {doc: {id: string}}) => <div>Canonical document preview: {doc.id}</div> }));

let canEdit = true;
let authUserId = "user-a";
let isDemo = false;
let activeFamily = "20000000-0000-4000-8000-000000000001";
vi.mock("@/lib/roles", () => ({ useUnitRole: () => ({ canEdit }) }));
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: authUserId, is_demo: isDemo, units: [{ id: activeFamily }] } }) }));

const source: Schemas["SourceSnapshot"] = {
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
};

const result: Schemas["ExplanationResult"] = {
  schema_version: 1,
  mode: "basic",
  generated_at: "2026-09-21T12:00:00Z",
  historical: false,
  provenance: null,
  sources: [source],
  statements: [],
  terms: [],
  references: [],
};

function renderButton(
  props: { familyId?: string; sourceRef?: Schemas["SourceRef"] } = {},
) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  queryClient.setQueryData(["feature-flags", authUserId, sessionEpoch(), activeFamily], {documents: true, labs: true, record_explanations: true});
  const renderTree = (next = props) => (
    <QueryClientProvider client={queryClient}>
      <MemoryRouter><RouteFocusProvider><RouteFocusFallback /><PageHeader title="Records" /><UnitProvider><FeatureFlagProvider><UnderstandRecordButton
        familyId={next.familyId ?? source.family_id}
        source={next.sourceRef ?? source.source}
        excluded={false}
      /></FeatureFlagProvider></UnitProvider></RouteFocusProvider></MemoryRouter>
    </QueryClientProvider>
  );
  const view = render(renderTree());
  return {
    ...view,
    queryClient,
    rerenderButton: (next: typeof props) => { activeFamily = next.familyId ?? source.family_id; view.rerender(renderTree(next)); },
  };
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function enableGeneration() {
  apiMock.capability.mockResolvedValue({
    available: true,
    reason: null,
    basic_available: true,
    source_kinds: ["record", "document", "lab_panel", "supplement"],
    max_related_sources: 5,
    max_characters: 24_000,
    max_block_ids: 256,
  });
}

beforeEach(() => {
  canEdit = true;
  isDemo = false;
  apiMock.savedQuestions.mockReset().mockResolvedValue({items: [], next_cursor: null});
  apiMock.saveQuestions.mockReset();
  apiMock.document.mockReset().mockImplementation(async (_family, id) => ({id, filename: "Related original title", content_type: "application/pdf"}));
  activeFamily = source.family_id;
  authUserId = "user-a";
  apiMock.sessionIdentity.mockReset().mockImplementation(() => `session-${authUserId}`);
  apiMock.capability.mockReset().mockResolvedValue({
    available: false,
    reason: "provider_unavailable",
    basic_available: true,
    source_kinds: ["record", "document", "lab_panel", "supplement"],
    max_related_sources: 5,
    max_characters: 24_000,
    max_block_ids: 256,
  });
  apiMock.source.mockReset().mockResolvedValue({
    source,
    reason: null,
    latest_result_id: null,
    latest_historical_result_id: null,
  });
  apiMock.create.mockReset().mockResolvedValue({ id: "exp-basic", state: "basic", result });
  apiMock.get.mockReset().mockResolvedValue({ id: "exp-basic", state: "basic", result });
  apiMock.listMembers.mockReset().mockResolvedValue([{ id: source.member_id, display_name: "Morgan Example" }]);
  apiMock.listRecords.mockReset().mockResolvedValue([]);
  apiMock.listDocuments.mockReset().mockResolvedValue([]);
  apiMock.listLabPanels.mockReset().mockResolvedValue(historyPageOf([]));
  apiMock.listSupplements.mockReset().mockResolvedValue([]);
});

describe("record explanation flow", () => {
  it.each([
    [true, "basic", false], [true, "basic", true],
    [false, "basic", false], [false, "basic", true],
    [true, "explanation", false], [true, "explanation", true],
  ] as const)("uses authenticated demo context only for saved basic copy (demo=%s, mode=%s, available=%s)", async (demo, mode, available) => {
    isDemo = demo;
    apiMock.capability.mockResolvedValue({available, basic_available: true});
    const saved = {...result, mode, statements: mode === "explanation"
      ? [{section: "summary" as const, text: "A saved generated summary.", evidence_ids: [source.blocks[0].id]}] : []};
    apiMock.source.mockResolvedValue({source, latest_result_id: "exp-basic"});
    apiMock.get.mockResolvedValue({id: "exp-basic", state: mode === "basic" ? "basic" : "ready", result: saved});
    const user = userEvent.setup();
    renderButton();
    await user.click(await screen.findByRole("button", {name: "Understand this record"}));
    await screen.findByText(mode === "basic" ? "Original text and details" : "A saved generated summary.");
    const notice = screen.queryByText("No AI explanation has been saved for this demo record. You can still explore the original record, its details and comparisons.");
    expect(screen.queryByText(/AI explanations are turned off in this demo/)).toBeNull();
    if (demo && mode === "basic") expect(notice).not.toBeNull();
    else expect(notice).toBeNull();
    if (mode === "basic") {
      expect(screen.queryByText("A plain-language explanation isn’t available for this record yet.") !== null).toBe(!demo);
      expect(screen.getByText("Possible condition X.")).toBeDefined();
      expect(screen.getByRole("button", {name: "View source 1 for Title"})).toBeDefined();
    }
    expect(screen.getByRole("button", {name: "Show original"})).toBeDefined();
  });

  it.each([24_000, 24_001])("counts %i supplementary Unicode code points for the selection budget", async (count) => {
    apiMock.source.mockResolvedValue({ source: { ...source, blocks: [{ ...source.blocks[0], text: "😀".repeat(count) }] }, reason: null });
    const user = userEvent.setup();
    renderButton();
    await user.click(await screen.findByRole("button", { name: "Understand this record" }));
    const button = await screen.findByRole("button", { name: "View basic details" });
    expect((button as HTMLButtonElement).disabled).toBe(count > 24_000);
  });

  it("prioritizes explicit same-person document links without selecting any context", async () => {
    apiMock.listRecords.mockResolvedValue([{ id: "other-record", member_id: source.member_id, title: "Unrelated record", record_type: "note" }]);
    apiMock.listDocuments.mockResolvedValue([
      { id: "unlinked", member_id: source.member_id, filename: "Unlinked document", linked_record_ids: [] },
      { id: "linked", member_id: source.member_id, filename: "opaque.pdf", display_name: "Linked document", linked_record_ids: [source.source.id] },
      { id: "foreign", member_id: "another-member", filename: "Other member link", linked_record_ids: [source.source.id] },
    ]);
    const user = userEvent.setup();
    renderButton();
    await user.click(await screen.findByRole("button", { name: "Understand this record" }));
    await user.click(await screen.findByRole("button", {name: "Add related records"}));
    await screen.findByRole("checkbox", { name: /Linked document/ });
    const choices = screen.getAllByRole("checkbox") as HTMLInputElement[];
    expect(choices.map(choice => choice.closest("label")?.querySelector(".font-medium")?.textContent)).toEqual(["Linked document", "Unrelated record", "Unlinked document"]);
    expect(screen.getByText("Linked to this record")).toBeDefined();
    expect(choices.every((choice) => !choice.checked)).toBe(true);
    expect(screen.queryByText("Other member link")).toBeNull();
  });

  it("presents selectable structured values through the readable field formatter", async () => {
    const block = { ...source.blocks[0], id: "details", label: "details", field_path: "/details", text: 'details: {"dose":"500","dose_unit":"mg"}' };
    apiMock.source.mockResolvedValue({ source: { ...source, blocks: [block] }, reason: null });
    const user = userEvent.setup(); renderButton();
    await user.click(await screen.findByRole("button", { name: "Understand this record" }));
    await user.click(await screen.findByRole("button", {name: "Choose specific parts"}));
    expect(await screen.findByRole("checkbox", { name: /Dose.*500.*Dose unit.*mg/ })).toBeDefined();
    expect(screen.queryByText(/details: \{/)).toBeNull();
  });

  it("resolves the subject from the canonical session-keyed member cache", async () => {
    apiMock.sessionIdentity.mockReturnValue(7);
    apiMock.listMembers.mockRejectedValue(new Error("Members already cached"));
    const user = userEvent.setup();
    const { queryClient } = renderButton();
    queryClient.setQueryData(["record-explanation-source", source.family_id, "members", authUserId, "7"], [{ id: source.member_id, display_name: "Cached Morgan" }]);
    queryClient.setDefaultOptions({ queries: { retry: false, staleTime: Infinity } });
    await user.click(await screen.findByRole("button", { name: "Understand this record" }));
    expect(await screen.findByText("For Cached Morgan")).toBeDefined();
  });

  it("discovers a just-created result on close and reopen even while source data is fresh", async () => {
    let latest: string | null = null;
    apiMock.source.mockImplementation(async () => ({ source, reason: null, latest_result_id: latest, latest_historical_result_id: null }));
    apiMock.create.mockImplementation(async () => { latest = "exp-basic"; return { id: latest, state: "basic", result }; });
    const user = userEvent.setup();
    const { queryClient } = renderButton();
    queryClient.setDefaultOptions({ queries: { retry: false, staleTime: Infinity } });
    await user.click(await screen.findByRole("button", { name: "Understand this record" }));
    await user.click(await screen.findByRole("button", { name: "View basic details" }));
    await screen.findByText("Original text and details");
    await user.keyboard("{Escape}");
    await user.click(await screen.findByRole("button", { name: "Understand this record" }));
    expect(await screen.findByText("Original text and details")).toBeDefined();
  });

  it("reopens a current result directly and permits a clearly separate context draft", async () => {
    enableGeneration();
    apiMock.source.mockResolvedValue({ source, latest_result_id: "exp-basic", latest_historical_result_id: null, reason: null });
    const user = userEvent.setup();
    renderButton();
    await user.click(await screen.findByRole("button", { name: "Understand this record" }));
    expect(await screen.findByText("Original text and details")).toBeDefined();
    expect(screen.getByText("For Morgan Example")).toBeDefined();
    await user.click(screen.getByRole("button", { name: "Change selected context" }));
    expect(screen.getByText("Saved result — based on the previous selection")).toBeDefined();
    expect(screen.getByRole("heading", { name: "Using this record" })).toBeDefined();
    expect(screen.getByText("Original text and details")).toBeDefined();
    await user.click(screen.getByRole("button", { name: "Generate explanation" }));
    await waitFor(() => expect(apiMock.create).toHaveBeenCalled());
    expect(await screen.findByText("Original text and details")).toBeDefined();
  });

  it.each([200, 24_001])("requires visible selection review after reopening restricted basic details with a %i-character omitted field", async (omittedLength) => {
    const omitted = { ...source.blocks[0], id: "record:omitted", label: "Unselected content", text: "x".repeat(omittedLength), field_path: "/body" };
    const primary = { ...source, blocks: [...source.blocks, omitted] };
    const relatedRef = { kind: "record" as const, id: "related-medication" };
    const context = { ...source, source: relatedRef, title: "Medication context", record_type: "medication" as const, blocks: [{ ...source.blocks[0], id: "related:dose", source: relatedRef, label: "Dose", text: "500 mg", field_path: "/dose" }] };
    const savedResult = { ...result, sources: [source, context] };
    let latest: string | null = null;
    apiMock.source.mockImplementation(async (_family, ref) => ({ source: ref.id === source.source.id ? primary : context, reason: null, latest_result_id: ref.id === source.source.id ? latest : null, latest_historical_result_id: null }));
    apiMock.listRecords.mockResolvedValue([{ id: relatedRef.id, member_id: source.member_id, title: context.title, record_type: "medication" }]);
    let requests = 0;
    apiMock.create.mockImplementation(async () => { latest = `exp-restricted-${++requests}`; return { id: latest, state: "basic", result: savedResult }; });
    apiMock.get.mockImplementation(async (_family, id) => ({ id, state: "basic", result: savedResult }));
    const user = userEvent.setup(); const { queryClient } = renderButton();
    await user.click(await screen.findByRole("button", { name: "Understand this record" }));
    await user.click(await screen.findByRole("button", {name: "Choose specific parts"}));
    await user.click(await screen.findByRole("checkbox", { name: /Recorded text/ }));
    await user.click(screen.getByRole("button", {name: "Add related records"}));
    await user.click(await screen.findByRole("checkbox", { name: /Medication context/ }));
    await waitFor(() => expect(screen.getAllByRole("button", {name: "Choose specific parts"})).toHaveLength(2));
    await user.click(screen.getAllByRole("button", {name: "Choose specific parts"})[1]);
    await screen.findByRole("checkbox", { name: /Dose.*500 mg/ });
    await user.click(screen.getByRole("button", { name: "View basic details" }));
    await screen.findByText("Original text and details");
    expect(apiMock.create.mock.calls[0][1]).toMatchObject({ block_ids: ["record:title", "related:dose"], related_sources: [relatedRef], mode: "basic" });
    await user.keyboard("{Escape}");
    enableGeneration();
    await queryClient.invalidateQueries({ queryKey: ["record-explanation-capability"] });
    await user.click(await screen.findByRole("button", { name: "Understand this record" }));
    await screen.findByText("Original text and details");
    // No hidden draft may be submitted from the saved reading view.
    expect(screen.queryByRole("button", { name: "Generate an updated explanation" })).toBeNull();
    expect(apiMock.create).toHaveBeenCalledTimes(1);
    await user.click(screen.getByRole("button", { name: "Change selected context" }));
    expect(screen.getByText("Saved result — based on the previous selection")).toBeDefined();
    expect(screen.getByRole("heading", { name: "Using this record" })).toBeDefined();
    await user.click(screen.getByRole("button", {name: "Choose specific parts"}));
    await user.click(screen.getByRole("button", {name: "Add related records"}));
    expect((screen.getByRole("checkbox", { name: /Recorded text/ }) as HTMLInputElement).checked).toBe(true);
    expect((screen.getByRole("checkbox", { name: /Medication context/ }) as HTMLInputElement).checked).toBe(false);
    const generate = await screen.findByRole("button", { name: "Generate explanation" });
    expect((generate as HTMLButtonElement).disabled).toBe(omittedLength > 24_000);
    if (omittedLength > 24_000) {
      await user.click(generate);
      expect(apiMock.create).toHaveBeenCalledTimes(1);
      expect(screen.getByText(/Choose fewer passages/)).toBeDefined();
    }
    await user.click(screen.getByRole("checkbox", { name: /Recorded text/ }));
    await user.click(screen.getByRole("checkbox", { name: /Medication context/ }));
    await waitFor(() => expect(screen.getAllByRole("button", {name: "Choose specific parts"})).toHaveLength(2));
    await user.click(screen.getAllByRole("button", {name: "Choose specific parts"})[1]);
    await screen.findByRole("checkbox", { name: /Dose.*500 mg/ });
    await user.click(await screen.findByRole("button", { name: "Generate explanation" }));
    await waitFor(() => expect(apiMock.create).toHaveBeenCalledTimes(2));
    expect(apiMock.create.mock.calls[1][1]).toMatchObject({ block_ids: ["record:title", "related:dose"], related_sources: [relatedRef], mode: "auto", refresh: true });
    await waitFor(() => expect(apiMock.get).toHaveBeenLastCalledWith(source.family_id, "exp-restricted-2", expect.any(AbortSignal)));
    expect(await screen.findByText("Original text and details")).toBeDefined();
  });

  it.each(["record", "lab_panel", "supplement"] as const)("offers the current %s original and explanation as retained mobile tabs", async (kind) => {
    const live = { ...source, source: { ...source.source, kind } };
    apiMock.source.mockResolvedValue({ source: live, latest_result_id: null, latest_historical_result_id: null, reason: null });
    const user = userEvent.setup();
    renderButton({ sourceRef: live.source });
    await user.click(await screen.findByRole("button", { name: "Understand this record" }));
    await screen.findByRole("button", { name: "View basic details" });
    await user.click(screen.getByRole("button", { name: "Show original" }));
    const original = screen.getByRole("region", { name: "Original record fields" });
    expect(original.textContent).toContain("Morgan Example");
    expect(original.textContent).toContain("Possible condition X.");
    await user.click(screen.getByRole("button", { name: "Back to record" }));
    await user.click(screen.getByRole("button", {name: "Choose specific parts"}));
    expect((screen.getByRole("checkbox", { name: /Title/ }) as HTMLInputElement).checked).toBe(true);
  });

  it.each(["family", "account"])("clears feature cache after the panel closes at a %s boundary and fences late completion", async (boundary) => {
    const user = userEvent.setup();
    const { queryClient, rerenderButton } = renderButton();
    await user.click(await screen.findByRole("button", { name: "Understand this record" }));
    await user.click(await screen.findByRole("button", { name: "View basic details" }));
    await screen.findByRole("heading", { name: "Original text and details" });
    await user.keyboard("{Escape}");
    queryClient.setQueryData(["unrelated", source.family_id], "keep");
    const late = deferred<string>();
    const pending = queryClient.fetchQuery({ queryKey: ["record-explanation-source", source.family_id, "late"], queryFn: () => late.promise }).catch(() => undefined);
    const mutation = queryClient.getMutationCache().build(queryClient, { mutationKey: ["record-explanations", source.family_id], mutationFn: () => late.promise });
    const mutating = mutation.execute(undefined);
    expect(queryClient.getQueryCache().getAll().some((q) => q.queryKey[0] === "record-explanations")).toBe(true);
    if (boundary === "account") authUserId = "user-b";
    rerenderButton({ familyId: boundary === "family" ? "family-b" : source.family_id });
    await waitFor(() => expect(queryClient.getQueryCache().getAll().filter((q) => q.queryKey[0] !== "feature-flags").map((q) => q.queryKey)).toEqual([["unrelated", source.family_id]]));
    expect(queryClient.getMutationCache().getAll()).toHaveLength(0);
    late.resolve("late private value");
    await Promise.all([pending, mutating]);
    expect(queryClient.getQueryCache().getAll().filter((q) => q.queryKey[0] !== "feature-flags").map((q) => q.queryKey)).toEqual([["unrelated", source.family_id]]);
    expect(queryClient.getMutationCache().getAll()).toHaveLength(0);
    expect(screen.queryByText("late private value")).toBeNull();
  });

  it("drops feature mutations at a session boundary and leaves the queries to the app-wide clear", async () => {
    const { queryClient } = renderButton();
    const cancelQueries = vi.spyOn(queryClient, "cancelQueries");
    const late = deferred<string>();
    const mutation = queryClient.getMutationCache().build(queryClient, { mutationKey: ["record-explanations", source.family_id], mutationFn: () => late.promise });
    const mutating = mutation.execute(undefined);
    window.dispatchEvent(new Event("dm-local-phi-cleared"));
    expect(queryClient.getMutationCache().getAll()).toHaveLength(0);
    expect(cancelQueries).not.toHaveBeenCalled();
    late.resolve("late private value");
    await mutating;
    expect(queryClient.getMutationCache().getAll()).toHaveLength(0);
  });

  it("cancels source and derived-result reads when the panel unmounts", async () => {
    const user = userEvent.setup();
    const { unmount, queryClient } = renderButton();
    const cancelQueries = vi.spyOn(queryClient, "cancelQueries");

    await user.click(await screen.findByRole("button", { name: "Understand this record" }));
    await screen.findByText("Using this record");
    unmount();

    expect(cancelQueries).toHaveBeenCalledWith({
      queryKey: ["record-explanations", source.family_id],
    });
    expect(cancelQueries).toHaveBeenCalledWith({
      queryKey: ["record-explanation-source", source.family_id],
    });
  });

  it("offers explicit basic details without sending source plaintext", async () => {
    const user = userEvent.setup();
    renderButton();

    await user.click(await screen.findByRole("button", { name: "Understand this record" }));
    expect(await screen.findByText(/generation is unavailable/i)).toBeDefined();
    await user.click(screen.getByRole("button", { name: "View basic details" }));

    await waitFor(() => expect(apiMock.create).toHaveBeenCalledTimes(1));
    expect(apiMock.create.mock.calls[0][1]).toEqual({
      source: source.source,
      related_sources: [],
      block_ids: ["record:title"],
      refresh: false,
      mode: "basic",
      comparison: false,
    });
    expect(JSON.stringify(apiMock.create.mock.calls[0][1])).not.toContain("Possible condition X");
    expect(await screen.findByText("Original text and details")).toBeDefined();
    expect(screen.getByRole("button", { name: "Open original" })).toBeDefined();
  });

  it("offers an explicit refreshed explanation when generation becomes available", async () => {
    apiMock.capability.mockResolvedValue({
      available: true,
      reason: null,
      basic_available: true,
      source_kinds: ["record", "document", "lab_panel", "supplement"],
      max_related_sources: 5,
      max_characters: 24_000,
      max_block_ids: 256,
    });
    apiMock.source.mockResolvedValue({
      source,
      reason: null,
      latest_result_id: "40000000-0000-4000-8000-000000000001",
      latest_historical_result_id: null,
    });
    apiMock.get.mockResolvedValue({ id: "exp-basic", state: "basic", result });
    const user = userEvent.setup();
    renderButton();

    await user.click(await screen.findByRole("button", { name: "Understand this record" }));
    await user.click(
      await screen.findByRole("button", { name: "Change selected context" }),
    );

    expect(apiMock.create).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Generate explanation" }));
    await waitFor(() => expect(apiMock.create).toHaveBeenCalledTimes(1));
    expect(apiMock.create.mock.calls[0][1]).toMatchObject({ mode: "auto", refresh: true });
  });

  // Without `refresh` the server answers with the same failed explanation. Twin: Android
  // explainingAgainAfterAFailedExplanationAsksForANewOne, iOS testExplainingAgainAfterAFailure….
  it.each([
    ["asks for a new explanation after a failed one", { id: "exp-failed", state: "failed", reason: "provider_unavailable", result: null }, true],
    ["does not call a first explanation a refresh", null, false],
  ])("%s", async (_name, shown, refresh) => {
    enableGeneration();
    apiMock.source.mockResolvedValue({
      source,
      reason: null,
      latest_result_id: shown ? shown.id : null,
      latest_historical_result_id: null,
    });
    if (shown) apiMock.get.mockResolvedValue(shown);
    const user = userEvent.setup();
    renderButton();

    await user.click(await screen.findByRole("button", { name: "Understand this record" }));
    if (shown) await waitFor(() => expect(apiMock.get).toHaveBeenCalled());
    await user.click(await screen.findByRole("button", { name: /Explain|Generate/ }));
    await waitFor(() => expect(apiMock.create).toHaveBeenCalledTimes(1));
    expect(apiMock.create.mock.calls[0][1]).toMatchObject({ mode: "auto", refresh });
  });

  it("keeps the authorized basic result visible when its explicit update is rejected", async () => {
    enableGeneration();
    apiMock.source.mockResolvedValue({
      source,
      reason: null,
      latest_result_id: "40000000-0000-4000-8000-000000000001",
      latest_historical_result_id: null,
    });
    apiMock.get.mockResolvedValue({ id: "exp-basic", state: "basic", result });
    apiMock.create.mockRejectedValueOnce(new Error("synthetic provider rejection"));
    const user = userEvent.setup();
    renderButton();

    await user.click(await screen.findByRole("button", { name: "Understand this record" }));
    expect(await screen.findByText("Original text and details")).toBeDefined();
    await user.click(screen.getByRole("button", { name: "Change selected context" }));
    await user.click(screen.getByRole("button", { name: "Generate explanation" }));

    expect(await screen.findByText(/could not be updated/i)).toBeDefined();
    expect(screen.getByText("Original text and details")).toBeDefined();
    expect((screen.getByRole("button", { name: "Generate explanation" }) as HTMLButtonElement).disabled).toBe(false);
  });

  it("clears a transient unavailable response before rereading a saved result", async () => {
    const unavailable = {
      id: "exp-unavailable",
      state: "failed" as const,
      reason: "provider_unavailable" as const,
      result: null,
    };
    apiMock.create.mockResolvedValue(unavailable);
    apiMock.get
      .mockResolvedValueOnce(unavailable)
      .mockResolvedValueOnce({ id: "exp-unavailable", state: "basic", result });
    const user = userEvent.setup();
    renderButton();

    await user.click(await screen.findByRole("button", { name: "Understand this record" }));
    await user.click(await screen.findByRole("button", { name: "View basic details" }));
    await user.click(await screen.findByRole("button", { name: "Reread saved explanation" }));

    expect(await screen.findByText("Original text and details")).toBeDefined();
    expect(apiMock.get).toHaveBeenCalledWith(source.family_id, "exp-unavailable", expect.any(AbortSignal));
  });

  it("lets a viewer read an existing saved explanation without showing generation controls", async () => {
    canEdit = false;
    apiMock.source.mockResolvedValue({
      source,
      reason: null,
      latest_result_id: "40000000-0000-4000-8000-000000000001",
      latest_historical_result_id: null,
    });
    apiMock.get.mockResolvedValue({ id: "exp-ready", state: "basic", result });
    const user = userEvent.setup();
    renderButton();

    await user.click(await screen.findByRole("button", { name: "Understand this record" }));

    expect(await screen.findByText("Original text and details")).toBeDefined();
    expect(screen.queryByRole("button", { name: /generate explanation/i })).toBeNull();
    expect(apiMock.create).not.toHaveBeenCalled();
  });

  it("exposes a saved historical copy independently from current generation", async () => {
    apiMock.source.mockResolvedValue({
      source: null,
      reason: "no_readable_text",
      latest_result_id: null,
      latest_historical_result_id: "50000000-0000-4000-8000-000000000001",
    });
    apiMock.get.mockResolvedValue({
      id: "exp-history",
      state: "historical",
      result: { ...result, historical: true },
    });
    const user = userEvent.setup();
    renderButton();

    await user.click(await screen.findByRole("button", { name: "Understand this record" }));
    await user.click(
      await screen.findByRole("button", { name: "View saved historical explanation" }),
    );

    expect(await screen.findByText("Saved historical copy")).toBeDefined();
    expect(apiMock.create).not.toHaveBeenCalled();
  });

  it("removes previously shown plaintext when a realtime-style refetch loses access", async () => {
    apiMock.source.mockResolvedValue({
      source,
      reason: null,
      latest_result_id: "40000000-0000-4000-8000-000000000001",
      latest_historical_result_id: null,
    });
    const revokedResult: Schemas["ExplanationResult"] = {
      ...result,
      sources: [{ ...source, blocks: [{ ...source.blocks[0], text: "Only in saved explanation." }] }],
    };
    apiMock.get.mockResolvedValueOnce({ id: "exp-ready", state: "basic", result: revokedResult });
    const user = userEvent.setup();
    const { queryClient } = renderButton();
    await user.click(await screen.findByRole("button", { name: "Understand this record" }));
    expect(await screen.findByText("Only in saved explanation.")).toBeDefined();

    apiMock.get.mockRejectedValueOnce(new Error("forbidden"));
    await queryClient.invalidateQueries({ queryKey: ["record-explanations", source.family_id] });

    await waitFor(() => expect(screen.queryByText("Only in saved explanation.")).toBeNull());
    expect(await screen.findByText(/no longer available/i)).toBeDefined();
  });

  it("reauthorizes a created basic result before showing its plaintext", async () => {
    const created = {
      id: "exp-created",
      state: "basic" as const,
      result: {
        ...result,
        sources: [{ ...source, blocks: [{ ...source.blocks[0], text: "Created secret text." }] }],
      },
    };
    apiMock.create.mockResolvedValue(created);
    const read = deferred<Schemas["ExplanationOut"]>();
    apiMock.get.mockReturnValue(read.promise);
    const user = userEvent.setup();
    renderButton();

    await user.click(await screen.findByRole("button", { name: "Understand this record" }));
    await user.click(await screen.findByRole("button", { name: "View basic details" }));

    await waitFor(() => expect(apiMock.get).toHaveBeenCalled());
    expect(screen.queryByText("Created secret text.")).toBeNull();
    read.reject(new Error("forbidden"));
    expect(await screen.findByText(/no longer available/i)).toBeDefined();
    expect(screen.queryByText("Created secret text.")).toBeNull();
  });

  it("suppresses a created cache hit while related-source reauthorization is pending", async () => {
    enableGeneration();
    const relatedSource = {
      ...source,
      source: { kind: "document" as const, id: "11000000-0000-4000-8000-000000000003" },
      title: "Related note",
      revision: "related-revision",
      blocks: [{
        ...source.blocks[0],
        id: "related:body",
        source: { kind: "document" as const, id: "11000000-0000-4000-8000-000000000003" },
        text: "Related private quotation.",
      }],
    } satisfies Schemas["SourceSnapshot"];
    const createdResult = { ...result, sources: [source, relatedSource] };
    apiMock.create.mockResolvedValue({ id: "exp-cache-hit", state: "ready", result: createdResult });
    apiMock.get.mockResolvedValueOnce({ id: "exp-cache-hit", state: "ready", result: createdResult });
    apiMock.listDocuments.mockResolvedValue([{ id: relatedSource.source.id, member_id: source.member_id, filename: "Related note", exclude_from_processing: false }]);
    apiMock.source.mockImplementation((_family: string, ref: Schemas["SourceRef"]) =>
      Promise.resolve({ source: ref.kind === "document" ? relatedSource : source, reason: null, latest_result_id: null, latest_historical_result_id: null }),
    );
    const user = userEvent.setup();
    const { queryClient } = renderButton();

    await user.click(await screen.findByRole("button", { name: "Understand this record" }));
    await user.click(await screen.findByRole("button", {name: "Add related records"}));
    await user.click(await screen.findByRole("checkbox", { name: /Related note/ }));
    await user.click(screen.getByRole("button", { name: "Generate explanation" }));
    expect(await screen.findByText("Related private quotation.")).toBeDefined();

    const denied = deferred<Schemas["ExplanationOut"]>();
    apiMock.get.mockReturnValueOnce(denied.promise);
    const invalidation = queryClient.invalidateQueries({
      queryKey: ["record-explanations", source.family_id],
    });
    await waitFor(() => expect(screen.queryByText("Related private quotation.")).toBeNull());
    denied.reject(new Error("forbidden"));
    await invalidation;
    expect(await screen.findByText(/no longer available/i)).toBeDefined();
  });

  it("drops displayed plaintext when the primary preview successfully becomes null", async () => {
    const createdResult = {
      ...result,
      sources: [{ ...source, blocks: [{ ...source.blocks[0], text: "Revoked primary text." }] }],
    };
    apiMock.create.mockResolvedValue({ id: "exp-primary", state: "basic", result: createdResult });
    apiMock.get.mockResolvedValue({ id: "exp-primary", state: "basic", result: createdResult });
    const user = userEvent.setup();
    const { queryClient } = renderButton();

    await user.click(await screen.findByRole("button", { name: "Understand this record" }));
    await user.click(await screen.findByRole("button", { name: "View basic details" }));
    expect(await screen.findByText("Revoked primary text.")).toBeDefined();

    apiMock.source.mockResolvedValue({
      source: null,
      reason: "excluded_from_processing",
      latest_result_id: null,
      latest_historical_result_id: null,
    });
    await queryClient.invalidateQueries({
      queryKey: ["record-explanation-source", source.family_id],
    });
    await waitFor(() => expect(screen.queryByText("Revoked primary text.")).toBeNull());
    expect(await screen.findByText(/marked private/i)).toBeDefined();
  });

  it.each([
    ["source", { familyId: source.family_id, sourceRef: { kind: "record" as const, id: "10000000-0000-4000-8000-000000000099" } }],
    ["family", { familyId: "20000000-0000-4000-8000-000000000099", sourceRef: source.source }],
  ])("aborts and ignores a late POST after a %s switch", async (_label, next) => {
    enableGeneration();
    const post = deferred<Schemas["ExplanationOut"]>();
    let requestSignal: AbortSignal | undefined;
    apiMock.create.mockImplementation((_family: string, _body: unknown, signal?: AbortSignal) => {
      requestSignal = signal;
      return post.promise;
    });
    const user = userEvent.setup();
    const { rerenderButton } = renderButton();
    await user.click(await screen.findByRole("button", { name: "Understand this record" }));
    await user.click(await screen.findByRole("button", { name: "Generate explanation" }));

    rerenderButton(next);
    expect(requestSignal?.aborted).toBe(true);
    post.resolve({ id: "exp-old", state: "basic", result });
    await Promise.resolve();
    expect(apiMock.get).not.toHaveBeenCalledWith(next.familyId, "exp-old", expect.anything());
    expect(screen.queryByText("Original text and details")).toBeNull();
  });

  it("aborts and ignores a late POST after the authenticated session changes", async () => {
    enableGeneration();
    const post = deferred<Schemas["ExplanationOut"]>();
    let requestSignal: AbortSignal | undefined;
    apiMock.create.mockImplementation((_family: string, _body: unknown, signal?: AbortSignal) => {
      requestSignal = signal;
      return post.promise;
    });
    const user = userEvent.setup();
    const { rerenderButton } = renderButton();
    await user.click(await screen.findByRole("button", { name: "Understand this record" }));
    await user.click(await screen.findByRole("button", { name: "Generate explanation" }));

    authUserId = "user-b";
    rerenderButton({});
    expect(requestSignal?.aborted).toBe(true);
    post.resolve({ id: "exp-old-account", state: "basic", result });
    await Promise.resolve();
    expect(screen.queryByText("Original text and details")).toBeNull();
  });

  it("aborts a POST when another tab changes the session", async () => {
    enableGeneration();
    const post = deferred<Schemas["ExplanationOut"]>();
    let requestSignal: AbortSignal | undefined;
    apiMock.create.mockImplementation((_family: string, _body: unknown, signal?: AbortSignal) => {
      requestSignal = signal;
      return post.promise;
    });
    const user = userEvent.setup();
    renderButton();
    await user.click(await screen.findByRole("button", { name: "Understand this record" }));
    await user.click(await screen.findByRole("button", { name: "Generate explanation" }));

    apiMock.sessionIdentity.mockReturnValue("session-from-other-tab");
    window.dispatchEvent(new Event("dm-local-phi-cleared"));
    expect(requestSignal?.aborted).toBe(true);
    post.resolve({ id: "exp-other-session", state: "basic", result });
    await Promise.resolve();
    expect(screen.queryByText("Original text and details")).toBeNull();
  });

  it("ignores a late POST after the selected passages change", async () => {
    enableGeneration();
    const twoBlocks = [source.blocks[0], { ...source.blocks[0], id: "record:second", label: "Second" }];
    apiMock.source.mockResolvedValue({ source: { ...source, revision: "two-selection", blocks: twoBlocks }, reason: null, latest_result_id: null, latest_historical_result_id: null });
    const post = deferred<Schemas["ExplanationOut"]>();
    apiMock.create.mockReturnValue(post.promise);
    const user = userEvent.setup();
    renderButton();
    await user.click(await screen.findByRole("button", { name: "Understand this record" }));
    await user.click(await screen.findByRole("button", {name: "Choose specific parts"}));
    const checkboxes = await screen.findAllByRole("checkbox");
    await user.click(screen.getByRole("button", { name: "Generate explanation" }));
    await user.click(checkboxes[1]);

    post.resolve({ id: "exp-old-selection", state: "basic", result });
    await Promise.resolve();
    expect(apiMock.get).not.toHaveBeenCalledWith(source.family_id, "exp-old-selection", expect.anything());
    expect(screen.queryByText("Original text and details")).toBeNull();
  });

  it("retains an empty primary selection and enforces the block-count limit", async () => {
    enableGeneration();
    const blocks = Array.from({ length: 257 }, (_, index) => ({
      ...source.blocks[0],
      id: `record:block:${index}`,
      label: `Field ${index}`,
      text: "x",
    }));
    apiMock.source.mockResolvedValue({
      source: { ...source, revision: "many-blocks", blocks },
      reason: null,
      latest_result_id: null,
      latest_historical_result_id: null,
    });
    const user = userEvent.setup();
    const { queryClient } = renderButton();
    await user.click(await screen.findByRole("button", { name: "Understand this record" }));

    expect(await screen.findByText(/at most 256 passages/i)).toBeDefined();
    expect((screen.getByRole("button", { name: "Generate explanation" }) as HTMLButtonElement).disabled).toBe(true);

    apiMock.source.mockResolvedValue({
      source: { ...source, revision: "one-block", blocks: [source.blocks[0]] },
      reason: null,
      latest_result_id: null,
      latest_historical_result_id: null,
    });
    await queryClient.invalidateQueries({
      queryKey: ["record-explanation-source", source.family_id],
    });
    await user.click(await screen.findByRole("button", {name: "Choose specific parts"}));
    await waitFor(() => expect(screen.getAllByRole("checkbox")).toHaveLength(1));
    await user.click(screen.getByRole("checkbox"));
    expect(screen.getAllByRole("checkbox").every((item) => !(item as HTMLInputElement).checked)).toBe(true);
    expect(screen.getByText(/at least one passage from the primary/i)).toBeDefined();
  });

  it("shows a rejected creation without discarding the user's choices", async () => {
    enableGeneration();
    const twoBlocks = [source.blocks[0], { ...source.blocks[0], id: "record:second", label: "Second" }];
    apiMock.source.mockResolvedValue({ source: { ...source, revision: "two", blocks: twoBlocks }, reason: null, latest_result_id: null, latest_historical_result_id: null });
    apiMock.create.mockRejectedValue(new Error("selection_required"));
    const user = userEvent.setup();
    renderButton();
    await user.click(await screen.findByRole("button", { name: "Understand this record" }));
    await user.click(await screen.findByRole("button", {name: "Choose specific parts"}));
    const checkboxes = await screen.findAllByRole("checkbox");
    await user.click(checkboxes[1]);
    await user.click(screen.getByRole("button", { name: "Generate explanation" }));

    expect(await screen.findByText(/could not be used/i)).toBeDefined();
    expect((checkboxes[0] as HTMLInputElement).checked).toBe(true);
    expect((checkboxes[1] as HTMLInputElement).checked).toBe(false);
  });

  it("lets a viewer reread a nullable-manifest historical result", async () => {
    canEdit = false;
    apiMock.source.mockResolvedValue({ source: null, reason: "no_readable_text", latest_result_id: null, latest_historical_result_id: "exp-history" });
    apiMock.get
      .mockResolvedValueOnce({ id: "exp-history", state: "failed", reason: "provider_unavailable", result: null })
      .mockResolvedValueOnce({ id: "exp-history", state: "historical", reason: null, result: { ...result, historical: true } });
    const user = userEvent.setup();
    renderButton();
    await user.click(await screen.findByRole("button", { name: "Understand this record" }));
    await user.click(await screen.findByRole("button", { name: "View saved historical explanation" }));
    await user.click(await screen.findByRole("button", { name: "Reread saved explanation" }));

    expect(await screen.findByText("Saved historical copy")).toBeDefined();
    expect(apiMock.create).not.toHaveBeenCalled();
  });

  it("polls a queued result into its terminal explanation", async () => {
    enableGeneration();
    apiMock.create.mockResolvedValue({ id: "exp-queued", state: "queued", reason: null, result: null });
    apiMock.get
      .mockResolvedValueOnce({ id: "exp-queued", state: "queued", reason: null, result: null })
      .mockResolvedValueOnce({ id: "exp-queued", state: "basic", reason: null, result });
    const user = userEvent.setup();
    renderButton();
    await user.click(await screen.findByRole("button", { name: "Understand this record" }));
    await user.click(await screen.findByRole("button", { name: "Generate explanation" }));

    expect(await screen.findByText("Original text and details", {}, { timeout: 4_000 })).toBeDefined();
    expect(apiMock.get).toHaveBeenCalledTimes(2);
  }, 6_000);
});

it.each(["record", "document", "lab_panel", "supplement"] as const)("opens a related %s original from its citation and preserves evidence on return", async (kind) => {
  canEdit = false;
  const user = userEvent.setup();
  const ref = { kind, id: "related-original" };
  const related = { ...source, source: ref, title: "Related original title", blocks: [{ ...source.blocks[0], id: "related:block", source: ref, label: "Related finding", text: "Selected related evidence" }] };
  const relatedResult = { ...result, mode: "explanation" as const, sources: [source, related], statements: [{ section: "summary" as const, text: "Related summary", evidence_ids: ["related:block"] }] };
  apiMock.source.mockImplementation(async (_family, selected) => ({ source: selected.id === ref.id ? {...related, blocks: [{...related.blocks[0], text: "Current related original field"}]} : source, latest_result_id: "exp-basic" }));
  apiMock.get.mockResolvedValue({id: "exp-basic", state: "ready", result: relatedResult});
  renderButton();
  await user.click(await screen.findByRole("button", {name: /Understand this record/}));
  await user.click(await screen.findByRole("button", {name: "View source 2 for Related finding"}));
  const evidence = screen.getByRole("complementary", {name: "Selected source text"});
  expect(evidence.textContent).toContain("Related original title");
  expect(screen.getByRole("dialog", {name: "Source evidence"}).contains(document.activeElement)).toBe(true);
  // The evidence title must stay outside the shared 44 px Close rectangle.
  const evidenceTitle = within(screen.getByRole("dialog", {name: "Source evidence"})).getByRole("heading", {name: "Source evidence"});
  expect(evidenceTitle.parentElement!.classList.contains("pr-[max(3rem,48px)]")).toBe(true);
  await user.click(within(evidence).getByRole("button", {name: "Open original"}));
  if (kind === "document") expect(await screen.findByText("Canonical document preview: related-original")).toBeDefined();
  else expect(await screen.findByText("Current related original field")).toBeDefined();
  await user.click(screen.getByRole("button", {name: "Back to record"}));
  expect(screen.getByText("Selected related evidence")).toBeDefined();
  expect(screen.getByText("Related summary")).toBeDefined();
});


describe("focused reader", () => {
  it("starts with collapsed parts and no original request", async () => {
    const user = userEvent.setup(); renderButton();
    await user.click(await screen.findByRole("button", {name: "Understand this record"}));
    expect(await screen.findByRole("heading", {name: "Using this record"})).toBeDefined();
    expect(screen.queryByRole("checkbox")).toBeNull();
    await user.click(screen.getByText("Choose specific parts"));
    expect(screen.getByRole("checkbox")).toBeDefined();
    await user.click(screen.getByRole("button", {name: "Show original"}));
    expect(await screen.findByRole("button", {name: "Back to record"})).toBeDefined();
    await user.click(screen.getByRole("button", {name: "Back to record"}));
    expect(screen.getByRole("checkbox")).toBeDefined();
    expect(document.activeElement).toBe(screen.getByRole("button", {name: "Show original"}));
  });

  it("retains reader selection and DOM across viewport and original transitions", async () => {
    const listeners = new Set<() => void>(); let wide = true;
    const previous = window.matchMedia;
    window.matchMedia = vi.fn(() => ({get matches() {return wide;}, addEventListener: (_: string, listener: () => void) => listeners.add(listener), removeEventListener: (_: string, listener: () => void) => listeners.delete(listener)})) as unknown as typeof window.matchMedia;
    try {
      apiMock.source.mockResolvedValue({source: {...source, blocks: [...source.blocks, {...source.blocks[0], id: "second", text: "Second field"}]}});
      const user = userEvent.setup(); renderButton();
      await user.click(await screen.findByRole("button", {name: "Understand this record"}));
      await screen.findByRole("heading", {name: "Using this record"});
      await user.click(screen.getByText("Choose specific parts"));
      const checkbox = screen.getAllByRole("checkbox")[1] as HTMLInputElement;
      await user.click(checkbox);
      act(() => {wide = false; listeners.forEach(listener => listener());});
      expect(screen.getAllByRole("checkbox")[1]).toBe(checkbox);
      expect(checkbox.checked).toBe(false);
      await user.click(screen.getByRole("button", {name: "Show original"}));
      await user.click(await screen.findByRole("button", {name: "Back to record"}));
      expect(screen.getAllByRole("checkbox")[1]).toBe(checkbox);
      expect(checkbox.checked).toBe(false);
    } finally {window.matchMedia = previous;}
  });

  it("offers three dated candidates, explicit inclusion, search and show more", async () => {
    apiMock.listRecords.mockResolvedValue(Array.from({length: 5}, (_, i) => ({id: `candidate-${i}`, member_id: source.member_id, title: `Candidate ${i}`, record_type: "condition", occurred_on: "2026-01-01"})));
    const user = userEvent.setup(); renderButton();
    await user.click(await screen.findByRole("button", {name: "Understand this record"}));
    await user.click(await screen.findByRole("button", {name: "Add related records"}));
    expect(screen.getAllByRole("checkbox")).toHaveLength(3);
    expect(screen.getAllByText("Same record type")).toHaveLength(3);
    expect(screen.getAllByRole("checkbox").every(e => !(e as HTMLInputElement).checked)).toBe(true);
    await user.click(screen.getByRole("button", {name: "Show more"}));
    expect(screen.getAllByRole("checkbox")).toHaveLength(5);
    await user.type(screen.getByRole("searchbox", {name: "Search related records"}), "Candidate 4");
    expect(screen.getAllByRole("checkbox")).toHaveLength(1);
  });

  it("creates an explicit basic comparison independently of ordinary related context", async () => {
    const earlier = {...source, source: {kind: "record" as const, id: "earlier"}, title: "Earlier note", occurred_on: "2026-01-01", blocks: [{...source.blocks[0], id: "earlier:title", source: {kind: "record" as const, id: "earlier"}}]};
    apiMock.source.mockImplementation(async (_family, ref) => ({source: ref.id === "earlier" ? earlier : source}));
    apiMock.listRecords.mockResolvedValue([{id: "earlier", member_id: source.member_id, title: earlier.title, record_type: "condition", occurred_on: earlier.occurred_on}]);
    const user = userEvent.setup(); renderButton();
    await user.click(await screen.findByRole("button", {name: "Understand this record"}));
    await user.click(await screen.findByRole("button", {name: "Compare with an earlier record"}));
    await user.click(await screen.findByRole("radio", {name: /Earlier note/}));
    await user.click(await screen.findByRole("button", {name: "Compare selected records"}));
    await waitFor(() => expect(apiMock.create).toHaveBeenCalled());
    expect(apiMock.create.mock.calls[0][1]).toMatchObject({comparison: true, mode: "basic", related_sources: [earlier.source], block_ids: [source.blocks[0].id, "earlier:title"]});
  });

  it("shows a year record as a year in the related and comparison pickers and their headers", async () => {
    const year = { date_precision: "year", occurred_year: 2015, occurred_on_approximate: true };
    const current = {...source, occurred_on: null, canonical: {...source.canonical, ...year}};
    const earlier = {...current, source: {kind: "record" as const, id: "earlier"}, title: "Earlier note", blocks: [{...source.blocks[0], id: "earlier:title", source: {kind: "record" as const, id: "earlier"}}]};
    apiMock.source.mockImplementation(async (_family, ref) => ({source: ref.id === "earlier" ? earlier : current}));
    apiMock.listRecords.mockResolvedValue([{id: "earlier", member_id: source.member_id, title: earlier.title, record_type: "condition", occurred_on: null, ...year}]);
    const user = userEvent.setup(); renderButton();
    await user.click(await screen.findByRole("button", {name: "Understand this record"}));
    expect(await screen.findByText("Recorded Around 2015")).toBeTruthy();
    await user.click(await screen.findByRole("button", {name: "Add related records"}));
    expect(screen.getByRole("checkbox", {name: /Earlier note.*Around 2015/})).toBeTruthy();
    expect(screen.queryByText(/Date not recorded/)).toBeNull();
  });

  it("names a year record's date on the comparison picker's current and earlier headers", async () => {
    const year = { date_precision: "year", occurred_year: 2015, occurred_on_approximate: true };
    const current = {...source, occurred_on: null, canonical: {...source.canonical, ...year}};
    const earlier = {...current, source: {kind: "record" as const, id: "earlier"}, title: "Earlier note", blocks: [{...source.blocks[0], id: "earlier:title", source: {kind: "record" as const, id: "earlier"}}]};
    apiMock.source.mockImplementation(async (_family, ref) => ({source: ref.id === "earlier" ? earlier : current}));
    apiMock.listRecords.mockResolvedValue([{id: "earlier", member_id: source.member_id, title: earlier.title, record_type: "condition", occurred_on: null, ...year}]);
    const user = userEvent.setup(); renderButton();
    await user.click(await screen.findByRole("button", {name: "Understand this record"}));
    await user.click(await screen.findByRole("button", {name: "Compare with an earlier record"}));
    expect(await screen.findByText(/^Current: .* · Around 2015$/)).toBeTruthy();
    await user.click(await screen.findByRole("radio", {name: /Earlier note/}));
    expect(screen.getByRole("radio", {name: /Earlier note.*Around 2015/})).toBeTruthy();
    expect(await screen.findByText(/^Earlier selection: Earlier note · Around 2015$/)).toBeTruthy();
  });

  it("continues an empty saved-question page and waits for confirmed removal", async () => {
    const saved = {...result, mode: "explanation" as const, statements: [{section: "summary" as const, text: "Summary", evidence_ids: [source.blocks[0].id]}, {section: "questions" as const, text: "Which detail should I discuss?", evidence_ids: [source.blocks[0].id]}], saved_question_indices: [1]};
    const artifact = {id: "older", state: "ready", result: saved};
    apiMock.savedQuestions.mockResolvedValueOnce({items: [], next_cursor: "continue"}).mockResolvedValue({items: [artifact], next_cursor: null});
    const pending = deferred<unknown>(); apiMock.saveQuestions.mockReturnValue(pending.promise);
    const user = userEvent.setup(); renderButton();
    await user.click(await screen.findByRole("button", {name: "Understand this record"}));
    await user.click(await screen.findByRole("button", {name: "Saved appointment questions"}));
    await user.click(await screen.findByRole("button", {name: "Show more saved questions"}));
    expect(await screen.findByText("Which detail should I discuss?")).toBeDefined();
    await user.click(screen.getByRole("button", {name: "Remove saved question"}));
    expect(apiMock.saveQuestions.mock.calls[0].slice(0, 3)).toEqual([source.family_id, "older", []]);
    expect(screen.getByText("Which detail should I discuss?")).toBeDefined();
    pending.reject(new Error("Denied"));
    expect((await screen.findByRole("alert")).textContent).toMatch(/could not/i);
    expect(screen.getByText("Which detail should I discuss?")).toBeDefined();
  });
});

it("restores saved comparisons separately from the ordinary explanation", async () => {
  const earlierRef = {kind: "record" as const, id: "earlier"};
  const earlier = {...source, source: earlierRef, occurred_on: "2026-01-01", title: "Earlier note", blocks: [{...source.blocks[0], id: "earlier:title", source: earlierRef}]};
  const comparison: Schemas["ExplanationResult"] = {...result, sources: [source, earlier], comparison: {method: "literal_fields_v1", items: [{label: "Selected records", status: "cannot_compare", reason: "identity_not_established", left_evidence_ids: ["earlier:title"], right_evidence_ids: [source.blocks[0].id]}]}};
  apiMock.source.mockResolvedValue({source, latest_result_id: "ordinary", latest_comparison_result_id: "comparison"});
  apiMock.get.mockImplementation(async (_family, id) => ({id, state: "basic", result: id === "comparison" ? comparison : result}));
  const user = userEvent.setup(); const view = renderButton();
  await user.click(await screen.findByRole("button", {name: "Understand this record"}));
  await user.click(await screen.findByRole("button", {name: "View saved comparison"}));
  expect(await screen.findByRole("heading", {name: "What cannot be compared"})).toBeDefined();
  const preview = view.queryClient.getQueryData<Schemas["SourcePreviewOut"]>(["record-explanation-source", source.family_id, source.source.kind, source.source.id, authUserId, `session-${authUserId}`]);
  expect(preview?.latest_result_id).toBe("ordinary");
  expect(preview?.latest_comparison_result_id).toBe("comparison");
});

it("opens a saved question's actual primary record and resets its source draft", async () => {
  const otherRef = {kind: "record" as const, id: "other-primary"};
  const other = {...source, source: otherRef, title: "Other primary record", blocks: [{...source.blocks[0], id: "other:title", source: otherRef, text: "Other current detail"}]};
  const artifact = {id: "older-other", state: "ready", result: {...result, mode: "explanation", sources: [other], statements: [{section: "questions", text: "A question about the other record", evidence_ids: ["other:title"]}], saved_question_indices: [0]}};
  apiMock.savedQuestions.mockResolvedValue({items: [artifact], next_cursor: null});
  apiMock.source.mockImplementation(async (_family, ref) => ({source: ref.id === otherRef.id ? other : source}));
  apiMock.get.mockResolvedValue(artifact);
  const user = userEvent.setup(); renderButton();
  await user.click(await screen.findByRole("button", {name: "Understand this record"}));
  await user.click(await screen.findByRole("button", {name: "Saved appointment questions"}));
  await user.click(await screen.findByRole("button", {name: "Open saved explanation"}));
  expect(await screen.findByText("A question about the other record")).toBeDefined();
  await user.click(screen.getByRole("button", {name: "Show original"}));
  expect(await screen.findByText("Other current detail")).toBeDefined();
  await user.click(screen.getByRole("button", {name: "Back to record"}));
  await user.click(screen.getByRole("button", {name: "Change selected context"}));
  await user.click(screen.getByRole("button", {name: "Choose specific parts"}));
  expect(screen.getByRole("checkbox", {name: /Other current detail/})).toBeDefined();
});

it("restores citation focus and reading scroll after evidence and original", async () => {
  apiMock.source.mockResolvedValue({source, latest_result_id: "exp-basic"});
  const user = userEvent.setup(); renderButton();
  await user.click(await screen.findByRole("button", {name: "Understand this record"}));
  const citation = await screen.findByRole("button", {name: "View source 1 for Title"});
  const reader = citation.closest<HTMLElement>("[data-record-reader]")!; reader.scrollTop = 315;
  citation.focus(); await user.keyboard("{Enter}");
  const evidence = screen.getByRole("dialog", {name: "Source evidence"});
  const original = within(evidence).getByRole("button", {name: "Open original"});
  await user.click(original);
  await user.click(await screen.findByRole("button", {name: "Back to record"}));
  expect(document.activeElement).toBe(original);
  await user.keyboard("{Escape}");
  expect(document.activeElement).toBe(citation);
  expect(reader.scrollTop).toBe(315);
});

it("hides a cached file preview while original access is being rechecked", async () => {
  const docRef = {kind: "document" as const, id: "file"};
  apiMock.source.mockResolvedValue({source: {...source, source: docRef}, latest_result_id: null});
  const user = userEvent.setup(); const view = renderButton({sourceRef: docRef});
  await user.click(await screen.findByRole("button", {name: "Understand this record"}));
  expect(apiMock.document).not.toHaveBeenCalled();
  await user.click(await screen.findByRole("button", {name: "Show original"}));
  expect(await screen.findByText("Canonical document preview: file")).toBeDefined();
  const pending = deferred<unknown>(); apiMock.document.mockReturnValue(pending.promise);
  const recheck = view.queryClient.invalidateQueries({queryKey: ["record-explanation-source", source.family_id, "original-document"]});
  await waitFor(() => expect(screen.queryByText("Canonical document preview: file")).toBeNull());
  pending.reject(new Error("forbidden")); await recheck;
  expect(await screen.findByText("The original file is unavailable.")).toBeDefined();
});

it("does not submit retained editor fields while current-source authorization is pending", async () => {
  const user = userEvent.setup(); const view = renderButton();
  await user.click(await screen.findByRole("button", {name: "Understand this record"}));
  await screen.findByRole("button", {name: "View basic details"});
  const pending = deferred<unknown>(); apiMock.source.mockReturnValue(pending.promise);
  const check = view.queryClient.invalidateQueries({queryKey: ["record-explanation-source", source.family_id, source.source.kind, source.source.id]});
  await waitFor(() => expect(screen.queryByRole("button", {name: "View basic details"})).toBeNull());
  expect(screen.queryByRole("heading", {name: source.title})).toBeNull();
  pending.resolve({source: null, reason: "excluded_from_processing"}); await check;
  expect(screen.queryByRole("button", {name: "View basic details"})).toBeNull();
});

it("drops the context draft when a source is reassigned to another person", async () => {
  const relatedRef = {kind: "record" as const, id: "old-context"};
  const context = {...source, source: relatedRef, title: "Old person's context", blocks: [{...source.blocks[0], source: relatedRef, id: "old:field"}]};
  let moved = false;
  apiMock.source.mockImplementation(async (_family, ref) => ({source: ref.id === relatedRef.id ? context : {...source, member_id: moved ? "new-person" : source.member_id, revision: moved ? "moved-revision" : source.revision}}));
  apiMock.listRecords.mockImplementation(async (_family, params) => params.member_id === source.member_id ? [{id: relatedRef.id, member_id: source.member_id, record_type: "condition", title: context.title}] : []);
  const user = userEvent.setup(); const view = renderButton();
  await user.click(await screen.findByRole("button", {name: "Understand this record"}));
  await user.click(await screen.findByRole("button", {name: "Add related records"}));
  await user.click(await screen.findByRole("checkbox", {name: /Old person's context/}));
  await waitFor(() => expect(screen.getAllByRole("button", {name: "Choose specific parts"})).toHaveLength(2));
  moved = true;
  await view.queryClient.invalidateQueries({queryKey: ["record-explanation-source", source.family_id, source.source.kind, source.source.id]});
  await user.click(await screen.findByRole("button", {name: "View basic details"}));
  await waitFor(() => expect(apiMock.create).toHaveBeenCalled());
  expect(apiMock.create.mock.calls[0][1].related_sources).toEqual([]);
});

it("reports the three-question limit without submitting an invalid fourth selection", async () => {
  const questions: Schemas["ExplanationResult"] = {...result, mode: "explanation", statements: [0, 1, 2, 3].map(index => ({section: "questions", text: `Question ${index + 1}`, evidence_ids: [source.blocks[0].id]})), saved_question_indices: [0, 1, 2]};
  apiMock.source.mockResolvedValue({source, latest_result_id: "questions"}); apiMock.get.mockResolvedValue({id: "questions", state: "ready", result: questions});
  const user = userEvent.setup(); renderButton();
  await user.click(await screen.findByRole("button", {name: "Understand this record"}));
  await user.click(await screen.findByRole("button", {name: "Save question: Question 4"}));
  expect(await screen.findByRole("alert")).toBeDefined();
  expect(apiMock.saveQuestions).not.toHaveBeenCalled();
});

it("removes a revoked related source's selected blocks before retrying the ordinary request", async () => {
  const ref = {kind: "record" as const, id: "context-to-remove"};
  const context = {...source, source: ref, title: "Context to remove", blocks: [{...source.blocks[0], source: ref, id: "remove:field"}]};
  let revoked = false;
  apiMock.source.mockImplementation(async (_family, selected) => ({source: selected.id === ref.id ? (revoked ? null : context) : source}));
  apiMock.listRecords.mockResolvedValue([{id: ref.id, member_id: source.member_id, title: context.title, record_type: "condition"}]);
  const user = userEvent.setup(); const view = renderButton();
  await user.click(await screen.findByRole("button", {name: "Understand this record"}));
  await user.click(await screen.findByRole("button", {name: "Add related records"}));
  await user.click(await screen.findByRole("checkbox", {name: /Context to remove/}));
  await waitFor(() => expect(screen.getAllByRole("button", {name: "Choose specific parts"})).toHaveLength(2));
  revoked = true; await view.queryClient.invalidateQueries({queryKey: ["record-explanation-source", source.family_id, ref.kind, ref.id]});
  await user.click(screen.getByRole("checkbox", {name: /Context to remove/}));
  await user.click(screen.getByRole("button", {name: "View basic details"}));
  await waitFor(() => expect(apiMock.create).toHaveBeenCalled());
  expect(apiMock.create.mock.calls[0][1].block_ids).toEqual([source.blocks[0].id]);
});

it("offers the saved-question view from an authorized historical explanation without a current source", async () => {
  canEdit = false;
  const historical = {...result, mode: "explanation", historical: true, statements: [{section: "questions", text: "A historical saved question", evidence_ids: [source.blocks[0].id]}], saved_question_indices: [0]};
  apiMock.source.mockResolvedValue({source: null, latest_historical_result_id: "historical"});
  apiMock.get.mockResolvedValue({id: "historical", state: "historical", result: historical});
  apiMock.savedQuestions.mockResolvedValue({items: [{id: "historical", state: "historical", result: historical}], next_cursor: null});
  const user = userEvent.setup(); renderButton();
  await user.click(await screen.findByRole("button", {name: "Understand this record"}));
  await user.click(await screen.findByRole("button", {name: "View saved historical explanation"}));
  await user.click(await screen.findByRole("button", {name: "Saved appointment questions"}));
  expect(await screen.findByText("A historical saved question")).toBeDefined();
  expect(screen.queryByRole("button", {name: "Remove saved question"})).toBeNull();
});

it("includes ended regimens among explicit earlier-record candidates", async () => {
  apiMock.listSupplements.mockImplementation(async (_family, params) => params.include_inactive ? [{id: "ended-regimen", member_id: source.member_id, name: "Previous regimen", kind: "medication", started_on: "2025-01-01", active: false}] : []);
  const user = userEvent.setup(); renderButton();
  await user.click(await screen.findByRole("button", {name: "Understand this record"}));
  await user.click(await screen.findByRole("button", {name: "Compare with an earlier record"}));
  expect(await screen.findByRole("radio", {name: /Previous regimen/})).toBeDefined();
});

it("retains a pending comparison through original-source reauthorization and return", async () => {
  const earlierRef = {kind: "record" as const, id: "earlier-pending"};
  const earlier = {...source, source: earlierRef, title: "Earlier pending note", blocks: [{...source.blocks[0], source: earlierRef, id: "earlier:pending"}]};
  const post = deferred<unknown>(); let signal: AbortSignal | undefined;
  apiMock.create.mockImplementation((_family, _body, requestSignal) => {signal = requestSignal; return post.promise;});
  apiMock.source.mockImplementation(async (_family, ref) => ({source: ref.id === earlierRef.id ? earlier : source}));
  apiMock.listRecords.mockResolvedValue([{id: earlierRef.id, member_id: source.member_id, title: earlier.title, record_type: "condition"}]);
  const user = userEvent.setup(); renderButton();
  await user.click(await screen.findByRole("button", {name: "Understand this record"}));
  await user.click(await screen.findByRole("button", {name: "Compare with an earlier record"}));
  await user.click(await screen.findByRole("radio", {name: /Earlier pending note/}));
  await user.click(await screen.findByRole("button", {name: "Compare selected records"}));
  const original = deferred<unknown>(); apiMock.source.mockReturnValue(original.promise);
  await user.click(screen.getByRole("button", {name: "Show original"}));
  expect(signal?.aborted).toBe(false);
  original.resolve({source});
  await user.click(await screen.findByRole("button", {name: "Back to record"}));
  expect(await screen.findByRole("button", {name: "Preparing comparison…"})).toBeDefined();
  expect(apiMock.create).toHaveBeenCalledTimes(1);
  post.resolve({id: "completed-comparison", state: "basic", result});
  expect(await screen.findByRole("heading", {name: "Original text and details"})).toBeDefined();
});

it("retains exact evidence while a structured original rechecks access", async () => {
  apiMock.source.mockResolvedValue({source, latest_result_id: "exp-basic"});
  const user = userEvent.setup(); renderButton();
  await user.click(await screen.findByRole("button", {name: "Understand this record"}));
  await user.click(await screen.findByRole("button", {name: "View source 1 for Title"}));
  const originalButton = within(screen.getByRole("dialog", {name: "Source evidence"})).getByRole("button", {name: "Open original"});
  const pending = deferred<unknown>(); apiMock.source.mockReturnValue(pending.promise);
  await user.click(originalButton);
  pending.resolve({source, latest_result_id: "exp-basic"});
  await user.click(await screen.findByRole("button", {name: "Back to record"}));
  expect(await screen.findByRole("dialog", {name: "Source evidence"})).toBeDefined();
  expect(document.activeElement).toBe(originalButton);
  await user.keyboard("{Escape}");
  expect(document.activeElement).toBe(screen.getByRole("button", {name: "View source 1 for Title"}));
});

it("clears owned evidence after an authorized result-null reread", async () => {
  apiMock.source.mockResolvedValue({source, latest_result_id: "exp-basic"});
  const user = userEvent.setup(); const view = renderButton();
  await user.click(await screen.findByRole("button", {name: "Understand this record"}));
  await user.click(await screen.findByRole("button", {name: "View source 1 for Title"}));
  expect(screen.getByRole("dialog", {name: "Source evidence"}).textContent).toContain("Possible condition X.");
  apiMock.get.mockResolvedValue({id: "exp-basic", state: "failed", reason: "provider_unavailable", result: null});
  await act(async () => {await view.queryClient.invalidateQueries({queryKey: ["record-explanations", source.family_id]});});
  await waitFor(() => expect(screen.queryByRole("dialog", {name: "Source evidence"})).toBeNull());
});
it.each(["null", "wrong-member"])("aborts an edited comparison after a completed %s earlier preview", async rejection => {
  const earlierRef = {kind: "record" as const, id: "earlier"};
  const earlier = {...source, source: earlierRef, title: "Earlier", blocks: [{...source.blocks[0], source: earlierRef, id: "earlier:field"}]};
  let denied = false;
  apiMock.source.mockImplementation(async (_family, ref) => ({source: ref.id === earlierRef.id ? (denied ? (rejection === "null" ? null : {...earlier, member_id: "other-member"}) : earlier) : source}));
  apiMock.listRecords.mockResolvedValue([{id: earlierRef.id, member_id: source.member_id, title: earlier.title, record_type: "condition"}]);
  const post = deferred<unknown>(); let signal: AbortSignal | undefined;
  apiMock.create.mockImplementation((_family, _body, s) => {signal = s; return post.promise;});
  const user = userEvent.setup(); const view = renderButton();
  await user.click(await screen.findByRole("button", {name: "Understand this record"}));
  await user.click(await screen.findByRole("button", {name: "Compare with an earlier record"}));
  await user.click(await screen.findByRole("radio", {name: /Earlier/}));
  await user.click(screen.getAllByRole("button", {name: "Choose specific parts"})[1]);
  const earlierBox = screen.getByRole("checkbox");
  await user.click(earlierBox); await user.click(earlierBox);
  await user.click(await screen.findByRole("button", {name: "Compare selected records"}));
  const reread = deferred<unknown>(); apiMock.source.mockReturnValueOnce(reread.promise);
  let checking!: Promise<void>;
  await act(async () => {checking = view.queryClient.invalidateQueries({queryKey: ["record-explanation-source", source.family_id, earlierRef.kind, earlierRef.id]});});
  expect(signal?.aborted).toBe(false);
  denied = true;
  await act(async () => {reread.resolve({source: rejection === "null" ? null : {...earlier, member_id: "other-member"}}); await checking;});
  await waitFor(() => expect(signal?.aborted).toBe(true));
  await act(async () => {post.resolve({id: "revoked-comparison", state: "basic", result});});
  expect(apiMock.get).not.toHaveBeenCalled();
  expect(screen.getByRole("region", {name: "Compare records"})).toBeDefined();
});

it("keeps saved-list evidence owned by its artifact and clears it when the list reauthorizes", async () => {
  const savedSource = {...source, blocks: [{...source.blocks[0], text: "Older saved evidence."}]};
  const artifact = {id: "older-question", state: "ready", result: {...result, sources: [savedSource], mode: "explanation", statements: [{section: "questions", text: "A saved question", evidence_ids: [source.blocks[0].id]}], saved_question_indices: [0]}};
  apiMock.source.mockResolvedValue({source, latest_result_id: "exp-basic"});
  apiMock.savedQuestions.mockResolvedValue({items: [artifact], next_cursor: null});
  const user = userEvent.setup(); const view = renderButton();
  await user.click(await screen.findByRole("button", {name: "Understand this record"}));
  await user.click(await screen.findByRole("button", {name: "Saved appointment questions"}));
  await user.click(await screen.findByRole("button", {name: "View source 1 for saved question"}));
  apiMock.get.mockResolvedValue({id: "exp-basic", state: "failed", reason: "provider_unavailable", result: null});
  await act(async () => {await view.queryClient.invalidateQueries({queryKey: ["record-explanations", source.family_id, `${source.source.kind}:${source.source.id}`]});});
  expect(screen.getByRole("dialog", {name: "Source evidence"}).textContent).toContain("Older saved evidence.");
  const reread = deferred<unknown>(); apiMock.savedQuestions.mockReturnValueOnce(reread.promise);
  let checking!: Promise<void>;
  await act(async () => {checking = view.queryClient.invalidateQueries({queryKey: ["record-explanations", source.family_id, "saved-questions"]});});
  await waitFor(() => expect(screen.getByRole("dialog", {name: "Source evidence"}).textContent).not.toContain("Older saved evidence."));
  await act(async () => {reread.resolve({items: [artifact], next_cursor: null}); await checking;});
  await waitFor(() => expect(screen.getByRole("dialog", {name: "Source evidence"}).textContent).toContain("Older saved evidence."));
  apiMock.savedQuestions.mockResolvedValue({items: [], next_cursor: null});
  await act(async () => {await view.queryClient.invalidateQueries({queryKey: ["record-explanations", source.family_id, "saved-questions"]});});
  await waitFor(() => expect(screen.queryByRole("dialog", {name: "Source evidence"})).toBeNull());
});

// The offline read rules: a read that never came
// back — offline, the deadline, an appliance's page, a 5xx — is not DossierMD saying no. It is an
// error with a retry, never "no longer available" / "unavailable" / "no records". And a request the
// reader itself cancelled is not a failure at all.
describe("record explanation reads on a degraded network", () => {
  const didNotLoad = (subject: string) => `We can't tell you about ${subject} yet — this didn't load. Nothing has been lost.`;

  it("offers a retry when the source read never came back, instead of calling it no longer available", async () => {
    apiMock.source.mockRejectedValueOnce(new NetworkError());
    const user = userEvent.setup(); renderButton();
    await user.click(await screen.findByRole("button", {name: "Understand this record"}));
    expect(await screen.findByText(didNotLoad("this record"))).toBeDefined();
    expect(screen.queryByText(/no longer available/i)).toBeNull();
    await user.click(screen.getByRole("button", {name: "Try again"}));
    expect(await screen.findByRole("heading", {name: "Using this record"})).toBeDefined();
  });

  it("still says the source is no longer available when DossierMD answers that it is gone", async () => {
    apiMock.source.mockRejectedValueOnce(new ApiError(404, "source_not_found"));
    const user = userEvent.setup(); renderButton();
    await user.click(await screen.findByRole("button", {name: "Understand this record"}));
    expect(await screen.findByText("This source is no longer available.")).toBeDefined();
    expect(screen.queryByRole("button", {name: "Try again"})).toBeNull();
  });

  it("offers a retry when a saved explanation's read never came back", async () => {
    apiMock.source.mockResolvedValue({source, reason: null, latest_result_id: "exp-basic", latest_historical_result_id: null});
    apiMock.get.mockRejectedValueOnce(new ApiError(503, "Service Unavailable"));
    const user = userEvent.setup(); renderButton();
    await user.click(await screen.findByRole("button", {name: "Understand this record"}));
    expect(await screen.findByText(didNotLoad("this saved explanation"))).toBeDefined();
    expect(screen.queryByText(/no longer available/i)).toBeNull();
    await user.click(screen.getByRole("button", {name: "Try again"}));
    expect(await screen.findByText("Possible condition X.")).toBeDefined();
  });

  it("does not report a failed capability read as generation being unavailable on this deployment", async () => {
    apiMock.capability.mockReset().mockRejectedValueOnce(new NetworkError()).mockResolvedValue({
      available: true, reason: null, basic_available: true, source_kinds: ["record"], max_related_sources: 5, max_characters: 24_000, max_block_ids: 256,
    });
    const user = userEvent.setup(); renderButton();
    await user.click(await screen.findByRole("button", {name: "Understand this record"}));
    expect(await screen.findByText(didNotLoad("the explanation options for this record"))).toBeDefined();
    expect(screen.queryByText(/unavailable on this deployment/i)).toBeNull();
    await user.click(screen.getByRole("button", {name: "Try again"}));
    expect(await screen.findByRole("button", {name: "Generate explanation"})).toBeDefined();
  });

  it("offers a retry when the earlier record's read never came back", async () => {
    const earlier = {...source, source: {kind: "record" as const, id: "earlier"}, title: "Earlier note", occurred_on: "2026-01-01", blocks: [{...source.blocks[0], id: "earlier:title", source: {kind: "record" as const, id: "earlier"}}]};
    let failEarlier = true;
    apiMock.source.mockImplementation(async (_family, ref) => {
      if (ref.id === "earlier" && failEarlier) { failEarlier = false; throw new NetworkError(); }
      return {source: ref.id === "earlier" ? earlier : source};
    });
    apiMock.listRecords.mockResolvedValue([{id: "earlier", member_id: source.member_id, title: earlier.title, record_type: "condition", occurred_on: earlier.occurred_on}]);
    const user = userEvent.setup(); renderButton();
    await user.click(await screen.findByRole("button", {name: "Understand this record"}));
    await user.click(await screen.findByRole("button", {name: "Compare with an earlier record"}));
    await user.click(await screen.findByRole("radio", {name: /Earlier note/}));
    expect(await screen.findByText(didNotLoad("the earlier record"))).toBeDefined();
    expect(screen.queryByText("This record is unavailable for comparison.")).toBeNull();
    await user.click(screen.getByRole("button", {name: "Try again"}));
    expect(await screen.findByText(/Earlier selection:/)).toBeDefined();
  });

  it("offers a retry when a related record's read never came back", async () => {
    const relatedRef = {kind: "record" as const, id: "context"};
    const context = {...source, source: relatedRef, title: "Context note", blocks: [{...source.blocks[0], source: relatedRef, id: "context:field"}]};
    let failContext = true;
    apiMock.source.mockImplementation(async (_family, ref) => {
      if (ref.id === relatedRef.id && failContext) { failContext = false; throw new NetworkError(); }
      return {source: ref.id === relatedRef.id ? context : source};
    });
    apiMock.listRecords.mockResolvedValue([{id: relatedRef.id, member_id: source.member_id, record_type: "condition", title: context.title}]);
    const user = userEvent.setup(); renderButton();
    await user.click(await screen.findByRole("button", {name: "Understand this record"}));
    await user.click(await screen.findByRole("button", {name: "Add related records"}));
    await user.click(await screen.findByRole("checkbox", {name: /Context note/}));
    expect(await screen.findByText(didNotLoad("a related record"))).toBeDefined();
    expect(screen.queryByText(/could not be used/i)).toBeNull();
    await user.click(screen.getByRole("button", {name: "Try again"}));
    await waitFor(() => expect(screen.getAllByRole("button", {name: "Choose specific parts"})).toHaveLength(2));
  });

  it("does not present a failed read of this person's records as no matching records", async () => {
    apiMock.listRecords.mockRejectedValueOnce(new NetworkError());
    const user = userEvent.setup(); renderButton();
    await user.click(await screen.findByRole("button", {name: "Understand this record"}));
    await user.click(await screen.findByRole("button", {name: "Add related records"}));
    expect(await screen.findByText(didNotLoad("this person's other records"))).toBeDefined();
    expect(screen.queryByText("No matching records loaded.")).toBeNull();
    apiMock.listRecords.mockResolvedValue([{id: "other-record", member_id: source.member_id, title: "Unrelated record", record_type: "note"}]);
    await user.click(screen.getByRole("button", {name: "Try again"}));
    expect(await screen.findByRole("checkbox", {name: /Unrelated record/})).toBeDefined();
  });

  it("offers a retry when the original fields' read never came back", async () => {
    const user = userEvent.setup(); renderButton();
    await user.click(await screen.findByRole("button", {name: "Understand this record"}));
    await screen.findByRole("heading", {name: "Using this record"});
    apiMock.source.mockRejectedValueOnce(new NetworkError());
    await user.click(screen.getByRole("button", {name: "Show original"}));
    const original = await screen.findByRole("region", {name: /Original source:/});
    expect(await within(original).findByText(didNotLoad("this record's original fields"))).toBeDefined();
    expect(within(original).queryByText("The original fields are unavailable.")).toBeNull();
    await user.click(within(original).getByRole("button", {name: "Try again"}));
    expect(await within(original).findByText("Possible condition X.")).toBeDefined();
  });

  it("offers a retry when the original file's read never came back", async () => {
    const docRef = {kind: "document" as const, id: "file"};
    apiMock.source.mockResolvedValue({source: {...source, source: docRef}, latest_result_id: null});
    apiMock.document.mockRejectedValueOnce(new NetworkError());
    const user = userEvent.setup(); renderButton({sourceRef: docRef});
    await user.click(await screen.findByRole("button", {name: "Understand this record"}));
    await user.click(await screen.findByRole("button", {name: "Show original"}));
    const original = await screen.findByRole("region", {name: /Original source:/});
    expect(await within(original).findByText(didNotLoad("the original file"))).toBeDefined();
    expect(within(original).queryByText("The original file is unavailable.")).toBeNull();
    await user.click(within(original).getByRole("button", {name: "Try again"}));
    expect(await within(original).findByText("Canonical document preview: file")).toBeDefined();
  });

  it("does not call the record's person unavailable when the people read failed", async () => {
    apiMock.listMembers.mockRejectedValue(new NetworkError());
    const user = userEvent.setup(); renderButton();
    await user.click(await screen.findByRole("button", {name: "Understand this record"}));
    await screen.findByRole("heading", {name: "Using this record"});
    expect(screen.queryByText(/Record subject unavailable/)).toBeNull();
    expect(screen.getByText("For Person in this family")).toBeDefined();
  });

  it("says plainly that DossierMD couldn't be reached when a create never came back", async () => {
    apiMock.create.mockRejectedValue(new NetworkError());
    const user = userEvent.setup(); renderButton();
    await user.click(await screen.findByRole("button", {name: "Understand this record"}));
    await user.click(await screen.findByRole("button", {name: "View basic details"}));
    expect(await screen.findByText("Can't reach DossierMD. You may be offline.")).toBeDefined();
    expect(screen.queryByText(/Review your choices/)).toBeNull();
  });

  it("does not report a create the reader cancelled (the record moved to another person) as a failure", async () => {
    let postSignal: AbortSignal | undefined;
    apiMock.create.mockImplementation((_family: string, _body: unknown, signal: AbortSignal) => {
      postSignal = signal;
      return new Promise((_resolve, reject) => signal.addEventListener("abort", () => reject(new DOMException("The operation was aborted.", "AbortError"))));
    });
    let moved = false;
    apiMock.source.mockImplementation(async () => ({source: {...source, member_id: moved ? "new-person" : source.member_id}}));
    const user = userEvent.setup(); const view = renderButton();
    await user.click(await screen.findByRole("button", {name: "Understand this record"}));
    await user.click(await screen.findByRole("button", {name: "View basic details"}));
    await waitFor(() => expect(postSignal).toBeDefined());
    moved = true;
    await act(async () => {await view.queryClient.invalidateQueries({queryKey: ["record-explanation-source", source.family_id, source.source.kind, source.source.id]});});
    await waitFor(() => expect(postSignal?.aborted).toBe(true));
    expect(await screen.findByRole("button", {name: "View basic details"})).toBeDefined();
    expect(screen.queryByText(/could not be used/i)).toBeNull();
  });

  // The poll rule (plan item 16): a poller whose read failed stops asking rather than hitting an
  // unreachable server every 2 s — and here each poll in flight replaced the error and its retry
  // with "Checking access…", so on a black-holed link the retry was barely ever on screen.
  it("stops polling a queued explanation once a read fails, and keeps the error and its retry on screen", async () => {
    enableGeneration();
    apiMock.create.mockResolvedValue({id: "job", state: "queued"});
    apiMock.get.mockResolvedValueOnce({id: "job", state: "queued"});
    const user = userEvent.setup(); const view = renderButton();
    await user.click(await screen.findByRole("button", {name: "Understand this record"}));
    await user.click(await screen.findByRole("button", {name: "Generate explanation"}));
    await waitFor(() => expect(apiMock.get).toHaveBeenCalledTimes(1));
    // From here every read fails the way request() fails one that hit its deadline.
    apiMock.get.mockRejectedValue(new NetworkError());
    await act(async () => {await view.queryClient.refetchQueries({queryKey: ["record-explanations", source.family_id]});});
    expect(await screen.findByText(didNotLoad("this saved explanation"))).toBeDefined();
    const reads = apiMock.get.mock.calls.length;
    await act(() => new Promise((resolve) => setTimeout(resolve, 2_600)));
    expect(apiMock.get).toHaveBeenCalledTimes(reads);
    expect(screen.getByText(didNotLoad("this saved explanation"))).toBeDefined();
    expect(screen.queryByText(/Checking access/)).toBeNull();
    // Try again re-reads, and a job that is still queued is polled again.
    apiMock.get.mockResolvedValue({id: "job", state: "queued"});
    await user.click(screen.getByRole("button", {name: "Try again"}));
    expect(await screen.findByText(/Preparing a source-bounded explanation/)).toBeDefined();
    await waitFor(() => expect(apiMock.get.mock.calls.length).toBeGreaterThan(reads + 1), {timeout: 3_000});
  }, 15_000);

  // Web's offline flag is sticky: only a request that succeeds clears it, and web has no recovery
  // loop (the phones re-probe every 2–30 s). So a flag raised by some OTHER request must not pause
  // this poll — the poll is the request that would clear it, and pausing it left a bare spinner with
  // no error and no Try again. A dead link still stops the poll, through its own failed read.
  describe("after another request raised the offline flag", () => {
    afterEach(() => resetOfflineState());

    it("keeps polling a queued explanation and shows it once DossierMD has it", async () => {
      enableGeneration();
      apiMock.create.mockResolvedValue({id: "job", state: "queued"});
      apiMock.get.mockResolvedValueOnce({id: "job", state: "queued"});
      const user = userEvent.setup(); renderButton();
      await user.click(await screen.findByRole("button", {name: "Understand this record"}));
      await user.click(await screen.findByRole("button", {name: "Generate explanation"}));
      await waitFor(() => expect(apiMock.get).toHaveBeenCalledTimes(1));
      // Some other read in the app hit its deadline (a large list on a slow link).
      act(() => markOffline());
      // DossierMD is healthy and the job has finished.
      apiMock.get.mockResolvedValue({id: "job", state: "basic", result});
      expect(await screen.findByText("Original text and details", {}, {timeout: 4_000})).toBeDefined();
      expect(apiMock.get).toHaveBeenCalledTimes(2);
      expect(screen.queryByText(/Preparing a source-bounded explanation/)).toBeNull();
    }, 15_000);
  });

  it.each([
    ["a JSON 500", new ApiError(500, "Internal Server Error")],
    ["a 429", new ApiError(429, "explanation concurrency limit reached")],
  ])("does not blame the selection when a create failed on DossierMD's side (%s)", async (_label, failure) => {
    apiMock.create.mockRejectedValue(failure);
    const user = userEvent.setup(); renderButton();
    await user.click(await screen.findByRole("button", {name: "Understand this record"}));
    await user.click(await screen.findByRole("button", {name: "View basic details"}));
    expect(await screen.findByText("Couldn't create this result. Try again.")).toBeDefined();
    expect(screen.queryByText(/Review your choices/)).toBeNull();
  });

  // A refresh from a displayed result whose answer was lost: the one message says we can't tell,
  // and nothing beside it says the update failed.
  it("does not call a refresh whose answer was lost a failed update", async () => {
    enableGeneration();
    apiMock.source.mockResolvedValue({source, reason: null, latest_result_id: "exp-basic", latest_historical_result_id: null});
    apiMock.create.mockRejectedValue(new NetworkError(UNCONFIRMED_WRITE_MESSAGE));
    const user = userEvent.setup(); renderButton();
    await user.click(await screen.findByRole("button", {name: "Understand this record"}));
    await user.click(await screen.findByRole("button", {name: "Change selected context"}));
    await user.click(await screen.findByRole("button", {name: "Generate explanation"}));
    expect(await screen.findByText(UNCONFIRMED_WRITE_MESSAGE)).toBeDefined();
    expect(screen.queryByText(/could not be updated/)).toBeNull();
    expect(screen.getByText("Original text and details")).toBeDefined();
  });

  // Once a failed read stopped the poll, Generate is offered again while the job is still queued.
  // DossierMD answers with that same job, which changes no query key — so the create itself must
  // re-read it, or the read error stays up and the poll never resumes.
  it("re-reads a queued job when Generate returns the same job after its read failed", async () => {
    enableGeneration();
    apiMock.create.mockResolvedValue({id: "job", state: "queued"});
    apiMock.get.mockResolvedValueOnce({id: "job", state: "queued"});
    const user = userEvent.setup(); const view = renderButton();
    await user.click(await screen.findByRole("button", {name: "Understand this record"}));
    await user.click(await screen.findByRole("button", {name: "Generate explanation"}));
    await waitFor(() => expect(apiMock.get).toHaveBeenCalledTimes(1));
    apiMock.get.mockRejectedValueOnce(new NetworkError());
    await act(async () => {await view.queryClient.refetchQueries({queryKey: ["record-explanations", source.family_id]});});
    expect(await screen.findByText(didNotLoad("this saved explanation"))).toBeDefined();
    apiMock.get.mockResolvedValue({id: "job", state: "basic", result});
    await user.click(screen.getByRole("button", {name: "Generate explanation"}));
    expect(await screen.findByText("Original text and details")).toBeDefined();
    expect(apiMock.create).toHaveBeenCalledTimes(2);
    expect(screen.queryByText(didNotLoad("this saved explanation"))).toBeNull();
  });

  it("still asks for a different selection when DossierMD refused the selected passages", async () => {
    apiMock.create.mockRejectedValue(new ApiError(422, "selection_required"));
    const user = userEvent.setup(); renderButton();
    await user.click(await screen.findByRole("button", {name: "Understand this record"}));
    await user.click(await screen.findByRole("button", {name: "View basic details"}));
    expect(await screen.findByText("The selected passages could not be used. Review your choices and try again.")).toBeDefined();
  });

  it.each([
    ["an answer lost at the deadline", new NetworkError(UNCONFIRMED_WRITE_MESSAGE), UNCONFIRMED_WRITE_MESSAGE],
    ["no connection", new NetworkError(), "Can't reach DossierMD. You may be offline."],
    ["DossierMD refusing it", new ApiError(422, "selection_required"), "The comparison could not be saved. Try again."],
  ])("says what happened to a comparison that failed with %s", async (_label, failure, copy) => {
    const earlier = {...source, source: {kind: "record" as const, id: "earlier"}, title: "Earlier note", occurred_on: "2026-01-01", blocks: [{...source.blocks[0], id: "earlier:title", source: {kind: "record" as const, id: "earlier"}}]};
    apiMock.source.mockImplementation(async (_family, ref) => ({source: ref.id === "earlier" ? earlier : source}));
    apiMock.listRecords.mockResolvedValue([{id: "earlier", member_id: source.member_id, title: earlier.title, record_type: "condition", occurred_on: earlier.occurred_on}]);
    apiMock.create.mockRejectedValue(failure);
    const user = userEvent.setup(); renderButton();
    await user.click(await screen.findByRole("button", {name: "Understand this record"}));
    await user.click(await screen.findByRole("button", {name: "Compare with an earlier record"}));
    await user.click(await screen.findByRole("radio", {name: /Earlier note/}));
    await screen.findByText(/Earlier selection:/);
    await user.click(screen.getByRole("button", {name: "Compare selected records"}));
    expect(await screen.findByText(copy)).toBeDefined();
    if (failure instanceof NetworkError) expect(screen.queryByText(/could not be saved/)).toBeNull();
  });

  const savedQuestion = {...result, mode: "explanation" as const, statements: [{section: "summary" as const, text: "Summary", evidence_ids: [source.blocks[0].id]}, {section: "questions" as const, text: "Which detail should I discuss?", evidence_ids: [source.blocks[0].id]}], saved_question_indices: [1]};

  it("says a saved-question change whose answer was lost may have gone through", async () => {
    apiMock.savedQuestions.mockResolvedValue({items: [{id: "older", state: "ready", result: savedQuestion}], next_cursor: null});
    apiMock.saveQuestions.mockRejectedValue(new NetworkError(UNCONFIRMED_WRITE_MESSAGE));
    const user = userEvent.setup(); renderButton();
    await user.click(await screen.findByRole("button", {name: "Understand this record"}));
    await user.click(await screen.findByRole("button", {name: "Saved appointment questions"}));
    await user.click(await screen.findByRole("button", {name: "Remove saved question"}));
    expect(await screen.findByText(UNCONFIRMED_WRITE_MESSAGE)).toBeDefined();
    expect(screen.queryByText(/could not be updated/)).toBeNull();
  });

  // Whatever the re-read failed with, the change itself went through, so the section shows no
  // error about it at all — neither "could not be updated" nor an unreachable message.
  it.each([
    ["never came back", new NetworkError()],
    ["failed on DossierMD's side", new ApiError(503, "Service Unavailable")],
  ])("does not report a saved-question change DossierMD confirmed as failed when only the re-read after it %s", async (_label, failure) => {
    apiMock.savedQuestions
      .mockResolvedValueOnce({items: [{id: "older", state: "ready", result: savedQuestion}], next_cursor: null})
      .mockResolvedValue({items: [], next_cursor: null});
    apiMock.saveQuestions.mockResolvedValue({id: "older", state: "ready", result: {...savedQuestion, saved_question_indices: []}});
    apiMock.get.mockRejectedValue(failure);
    const user = userEvent.setup(); renderButton();
    await user.click(await screen.findByRole("button", {name: "Understand this record"}));
    await user.click(await screen.findByRole("button", {name: "Saved appointment questions"}));
    await user.click(await screen.findByRole("button", {name: "Remove saved question"}));
    const section = screen.getByRole("region", {name: "Saved appointment questions"});
    expect(await within(section).findByText("No saved questions on this page.")).toBeDefined();
    expect(apiMock.saveQuestions).toHaveBeenCalledTimes(1);
    expect(within(section).queryAllByRole("alert")).toHaveLength(0);
    expect(screen.queryByText(/could not be updated/)).toBeNull();
  });

  it("does not claim there are no matching records while this person's records are still loading", async () => {
    const records = deferred<unknown[]>();
    apiMock.listRecords.mockReturnValue(records.promise);
    const user = userEvent.setup(); renderButton();
    await user.click(await screen.findByRole("button", {name: "Understand this record"}));
    await user.click(await screen.findByRole("button", {name: "Add related records"}));
    expect(await screen.findByText("Loading records…")).toBeDefined();
    expect(screen.queryByText("No matching records loaded.")).toBeNull();
    await act(async () => {records.resolve([]);});
    expect(await screen.findByText("No matching records loaded.")).toBeDefined();
  });

  // The same-id re-read lives in openSaved, so every path that lands on the explanation already
  // shown resumes a poll a failed read stopped — not only the reader's own Generate.
  it("re-reads a queued comparison when Compare returns the same comparison after its read failed", async () => {
    const earlierRef = {kind: "record" as const, id: "earlier"};
    const earlier = {...source, source: earlierRef, title: "Earlier note", occurred_on: "2026-01-01", blocks: [{...source.blocks[0], id: "earlier:title", source: earlierRef}]};
    const comparison: Schemas["ExplanationResult"] = {...result, sources: [source, earlier], comparison: {method: "literal_fields_v1", items: [{label: "Selected records", status: "cannot_compare", reason: "identity_not_established", left_evidence_ids: ["earlier:title"], right_evidence_ids: [source.blocks[0].id]}]}};
    apiMock.source.mockImplementation(async (_family, ref) => ({source: ref.id === "earlier" ? earlier : source}));
    apiMock.listRecords.mockResolvedValue([{id: "earlier", member_id: source.member_id, title: earlier.title, record_type: "condition", occurred_on: earlier.occurred_on}]);
    apiMock.create.mockResolvedValue({id: "cmp", state: "queued"});
    apiMock.get.mockResolvedValueOnce({id: "cmp", state: "queued"});
    const user = userEvent.setup(); const view = renderButton();
    await user.click(await screen.findByRole("button", {name: "Understand this record"}));
    await user.click(await screen.findByRole("button", {name: "Compare with an earlier record"}));
    await user.click(await screen.findByRole("radio", {name: /Earlier note/}));
    await screen.findByText(/Earlier selection:/);
    await user.click(screen.getByRole("button", {name: "Compare selected records"}));
    await waitFor(() => expect(apiMock.get).toHaveBeenCalledTimes(1));
    apiMock.get.mockRejectedValue(new NetworkError());
    await act(async () => {await view.queryClient.refetchQueries({queryKey: ["record-explanations", source.family_id]});});
    expect(await screen.findByText(didNotLoad("this saved explanation"))).toBeDefined();
    // DossierMD has finished it; Compare answers with the same comparison.
    apiMock.get.mockResolvedValue({id: "cmp", state: "basic", result: comparison});
    await user.click(screen.getByRole("button", {name: "Compare with an earlier record"}));
    await user.click(await screen.findByRole("button", {name: "Compare selected records"}));
    expect(await screen.findByRole("heading", {name: "What cannot be compared"})).toBeDefined();
    expect(apiMock.create).toHaveBeenCalledTimes(2);
    expect(screen.queryByText(didNotLoad("this saved explanation"))).toBeNull();
  });

  it("re-reads a queued saved comparison when View saved comparison is tapped again after its read failed", async () => {
    apiMock.source.mockResolvedValue({source, reason: null, latest_result_id: null, latest_comparison_result_id: "cmp", latest_historical_result_id: null});
    apiMock.get.mockResolvedValueOnce({id: "cmp", state: "queued"});
    const user = userEvent.setup(); const view = renderButton();
    await user.click(await screen.findByRole("button", {name: "Understand this record"}));
    await user.click(await screen.findByRole("button", {name: "View saved comparison"}));
    await waitFor(() => expect(apiMock.get).toHaveBeenCalledTimes(1));
    apiMock.get.mockRejectedValue(new NetworkError());
    await act(async () => {await view.queryClient.refetchQueries({queryKey: ["record-explanations", source.family_id]});});
    expect(await screen.findByText(didNotLoad("this saved explanation"))).toBeDefined();
    apiMock.get.mockResolvedValue({id: "cmp", state: "basic", result});
    await user.click(screen.getByRole("button", {name: "View saved comparison"}));
    expect(await screen.findByText("Original text and details")).toBeDefined();
    expect(screen.queryByText(didNotLoad("this saved explanation"))).toBeNull();
  });

  // The re-read above is for a stopped poll only. A finished result on screen is not asked for
  // again: refetch() bypasses the offline hold-back and would swap it for a read error.
  it("does not re-read a finished saved comparison when View saved comparison is tapped again", async () => {
    apiMock.source.mockResolvedValue({source, reason: null, latest_result_id: null, latest_comparison_result_id: "cmp", latest_historical_result_id: null});
    apiMock.get.mockResolvedValue({id: "cmp", state: "basic", result});
    const user = userEvent.setup(); renderButton();
    await user.click(await screen.findByRole("button", {name: "Understand this record"}));
    await user.click(await screen.findByRole("button", {name: "View saved comparison"}));
    expect(await screen.findByText("Original text and details")).toBeDefined();
    const reads = apiMock.get.mock.calls.length;
    apiMock.get.mockRejectedValue(new NetworkError());
    await user.click(screen.getByRole("button", {name: "View saved comparison"}));
    expect(screen.getByText("Original text and details")).toBeDefined();
    expect(apiMock.get).toHaveBeenCalledTimes(reads);
    expect(screen.queryByText(didNotLoad("this saved explanation"))).toBeNull();
  });

  // "Load more records" keeps the pages already read, so the list still reads as loaded: the
  // failed page must still say it didn't load, with a retry that asks for that page again.
  it("says a failed Load more records didn't load, retries that page, and never claims no matching records", async () => {
    const pageOne = Array.from({length: 200}, (_, i) => ({id: `r-${i}`, member_id: source.member_id, title: `Record ${i}`, record_type: "note"}));
    let failPageTwo = true;
    apiMock.listRecords.mockImplementation(async (_family, params: {offset: number}) => {
      if (params.offset === 0) return pageOne;
      if (failPageTwo) { failPageTwo = false; throw new NetworkError(); }
      return [{id: "page-two", member_id: source.member_id, title: "Page two record", record_type: "note"}];
    });
    const user = userEvent.setup(); renderButton();
    await user.click(await screen.findByRole("button", {name: "Understand this record"}));
    await user.click(await screen.findByRole("button", {name: "Add related records"}));
    await screen.findByRole("checkbox", {name: /Record 0/});
    await user.click(screen.getByRole("button", {name: "Load more records"}));
    expect(await screen.findByText(didNotLoad("this person's other records"))).toBeDefined();
    await user.type(screen.getByRole("searchbox", {name: "Search related records"}), "Page two");
    expect(screen.queryByText("No matching records loaded.")).toBeNull();
    await user.click(screen.getByRole("button", {name: "Try again"}));
    expect(await screen.findByRole("checkbox", {name: /Page two record/})).toBeDefined();
    expect(apiMock.listRecords.mock.calls.filter(([, params]) => params.offset === 0)).toHaveLength(1);
    expect(screen.queryByText(didNotLoad("this person's other records"))).toBeNull();
  });
});


it("returns an outer reader with a removed launcher to the route heading once", async () => {
  const user = userEvent.setup(); renderButton();
  const launcher = await screen.findByRole("button", {name: "Understand this record"});
  await user.click(launcher);
  await screen.findByRole("button", {name: "Show original"});
  const heading = screen.getByRole("heading", {name: "Records", hidden: true});
  const returned = vi.fn(); heading.addEventListener("focus", returned);
  const parent = launcher.parentElement!; launcher.remove();
  await user.keyboard("{Escape}");
  await waitFor(() => expect(document.activeElement).toBe(heading));
  expect(returned).toHaveBeenCalledTimes(1);
  expect(apiMock.create).not.toHaveBeenCalled(); expect(apiMock.saveQuestions).not.toHaveBeenCalled();
  parent.append(launcher);
});

it.each(["original", "evidence"] as const)("removed %s launcher returns inside the reader without scrolling or writing", async child => {
  apiMock.source.mockResolvedValue({source, latest_result_id: "exp-basic"});
  const user = userEvent.setup(); renderButton();
  await user.click(await screen.findByRole("button", {name: "Understand this record"}));
  const citation = await screen.findByRole("button", {name: "View source 1 for Title"});
  const reader = citation.closest<HTMLElement>("[data-record-reader]")!;
  const outer = reader.closest('[role="dialog"]')!;
  const heading = document.getElementById(outer.getAttribute("aria-labelledby")!)!;
  const returned = vi.fn(); heading.addEventListener("focus", returned);
  reader.scrollTop = 120;
  const launcher = child === "original" ? screen.getByRole("button", {name: "Show original"}) : citation;
  await user.click(launcher);
  await screen.findByRole("dialog", {name: child === "original" ? /Original ·/ : "Source evidence"});
  const parent = launcher.parentElement!; launcher.remove();
  await user.keyboard("{Escape}");
  await waitFor(() => expect(document.activeElement).toBe(heading));
  expect(returned).toHaveBeenCalledTimes(1); expect(reader.scrollTop).toBe(120);
  expect(apiMock.create).not.toHaveBeenCalled(); expect(apiMock.saveQuestions).not.toHaveBeenCalled();
  parent.append(launcher);
});

it("returns to a replacement citation with the same label/index before the reader heading", async () => {
  apiMock.source.mockResolvedValue({source, latest_result_id: "exp-basic"});
  const user = userEvent.setup(); renderButton();
  await user.click(await screen.findByRole("button", {name: "Understand this record"}));
  const citation = await screen.findByRole("button", {name: "View source 1 for Title"});
  const reader = citation.closest<HTMLElement>("[data-record-reader]")!; reader.scrollTop = 120;
  await user.click(citation);
  const replacement = citation.cloneNode(true) as HTMLButtonElement;
  citation.replaceWith(replacement);
  await user.keyboard("{Escape}");
  await waitFor(() => expect(document.activeElement).toBe(replacement));
  expect(reader.scrollTop).toBe(120); expect(apiMock.create).not.toHaveBeenCalled();
  replacement.replaceWith(citation);
});

it("a removed Open original launcher returns to the still-open evidence heading", async () => {
  apiMock.source.mockResolvedValue({source, latest_result_id: "exp-basic"});
  const user = userEvent.setup(); renderButton();
  await user.click(await screen.findByRole("button", {name: "Understand this record"}));
  const citation = await screen.findByRole("button", {name: "View source 1 for Title"});
  const reader = citation.closest<HTMLElement>("[data-record-reader]")!; reader.scrollTop = 120;
  await user.click(citation);
  const evidence = screen.getByRole("dialog", {name: "Source evidence"});
  const heading = within(evidence).getByRole("heading", {name: "Source evidence"});
  const original = within(evidence).getByRole("button", {name: "Open original"});
  await user.click(original);
  const parent = original.parentElement!; original.remove();
  await user.click(await screen.findByRole("button", {name: "Back to record"}));
  await waitFor(() => expect(document.activeElement).toBe(heading));
  expect(reader.scrollTop).toBe(120); expect(apiMock.create).not.toHaveBeenCalled();
  parent.append(original);
});
