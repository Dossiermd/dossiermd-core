// A preview without stored text offers ONE explicit, write-gated preparation action
// and never prepares on its own. Uses the REAL ApiError so the exact refusal is parsed.
import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, useNavigate } from "react-router-dom";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api";
import { DOCUMENT_PREPARING, EXTRACTION_NOT_READY, PREPARE_DOCUMENT } from "@/lib/documentPreparation";
import { ParseDocumentPage } from "./ParseDocumentPage";

const state = vi.hoisted(() => ({
  canEdit: true,
  extractDocument: vi.fn(),
  labExtractDocument: vi.fn(),
  reparseDocument: vi.fn(),
}));

vi.mock("@/providers/UnitProvider", async original => ({
  ...await original<typeof import("@/providers/UnitProvider")>(),
  useUnit: () => ({ activeUnit: { id: "family-1", role: "owner" } }),
}));
vi.mock("@/providers/ActiveMemberProvider", () => ({ useActiveMember: () => ({ adoptMember: vi.fn() }) }));
vi.mock("@/lib/api", async original => {
  const real = await original<typeof import("@/lib/api")>();
  return {
    ...real,
    api: {
      listDocuments: vi.fn().mockResolvedValue([]),
      getDocument: vi.fn().mockImplementation(async (_familyId: string, documentId: string) => ({
        id: documentId, member_id: "person-1", filename: `${documentId}.pdf`,
        scan_status: "not_scanned", exclude_from_processing: false, parse_status: "parsed",
      })),
      listMembers: vi.fn().mockResolvedValue([{ id: "person-1", display_name: "Alice" }]),
      getLabCatalog: vi.fn().mockResolvedValue({ analytes: [], panels: [] }),
      listLabPanels: vi.fn().mockResolvedValue([]),
      extractDocument: state.extractDocument,
      labExtractDocument: state.labExtractDocument,
      reparseDocument: state.reparseDocument,
    },
  };
});
vi.mock("@/components/WriteGate", () => ({
  WriteGate: ({ children }: { children: ReactNode }) => (state.canEdit ? children : null),
}));
vi.mock("@/components/DocumentViewer", () => ({ DocumentViewer: () => null }));

const notReady = () =>
  new ApiError(409, EXTRACTION_NOT_READY, { code: "extraction_not_ready", message: EXTRACTION_NOT_READY }, true);

function Reroute() {
  const navigate = useNavigate();
  return <button type="button" onClick={() => navigate("/documents/extract?doc=document-2")}>Open another</button>;
}

function renderPage(qc = new QueryClient({ defaultOptions: { queries: { retry: 3, retryDelay: 0 } } })) {
  render(<QueryClientProvider client={qc}>
    <ResolvedFlagFixture familyId="family-1"><MemoryRouter initialEntries={["/documents/extract?doc=document-1"]}>
      <ParseDocumentPage /><Reroute />
    </MemoryRouter></ResolvedFlagFixture>
  </QueryClientProvider>);
  return qc;
}

beforeEach(() => {
  state.canEdit = true;
  state.extractDocument.mockRejectedValue(notReady());
  state.labExtractDocument.mockRejectedValue(notReady());
  state.reparseDocument.mockResolvedValue({ id: "document-1", parse_status: "pending" });
});
afterEach(() => {
  cleanup();
  state.extractDocument.mockReset();
  state.labExtractDocument.mockReset();
  state.reparseDocument.mockReset();
});

describe("ParseDocumentPage preparation", () => {
  it("explains the missing text once, never retries the refusal and never prepares by itself", async () => {
    const qc = renderPage();
    expect(await screen.findByText(EXTRACTION_NOT_READY)).toBeTruthy();
    expect(screen.getAllByRole("button", { name: PREPARE_DOCUMENT })).toHaveLength(1);
    await waitFor(() => expect(state.extractDocument).toHaveBeenCalled());
    const extractCalls = state.extractDocument.mock.calls.length;
    expect(extractCalls).toBe(1); // no automatic retry of the exact refusal
    for (let i = 0; i < 12; i++) await act(() => qc.refetchQueries());
    expect(state.reparseDocument).not.toHaveBeenCalled();
  });

  it("prepares once on a double click and then shows the queued copy", async () => {
    let finish!: (value: unknown) => void;
    state.reparseDocument.mockReturnValue(new Promise(resolve => { finish = resolve; }));
    renderPage();
    const button = await screen.findByRole("button", { name: PREPARE_DOCUMENT });
    fireEvent.click(button);
    fireEvent.click(button);
    expect(state.reparseDocument).toHaveBeenCalledTimes(1);
    expect(state.reparseDocument).toHaveBeenCalledWith("family-1", "document-1");
    await act(async () => finish({ id: "document-1", parse_status: "pending" }));
    expect(await screen.findByText(DOCUMENT_PREPARING)).toBeTruthy();
    expect(screen.queryByRole("button", { name: PREPARE_DOCUMENT })).toBeNull();
  });

  it("shows a viewer the explanation without a write action", async () => {
    state.canEdit = false;
    renderPage();
    expect(await screen.findByText(EXTRACTION_NOT_READY)).toBeTruthy();
    expect(screen.queryByRole("button", { name: PREPARE_DOCUMENT })).toBeNull();
  });

  it("never offers preparation for another 409", async () => {
    const pending = new ApiError(409, "This file is still being checked.", { code: "file_scan_pending" }, true);
    state.extractDocument.mockRejectedValue(pending);
    state.labExtractDocument.mockRejectedValue(pending);
    renderPage(new QueryClient({ defaultOptions: { queries: { retry: false } } }));
    await waitFor(() => expect(state.extractDocument).toHaveBeenCalled());
    await waitFor(() => expect(screen.queryByText("This file is still being checked.")).toBeTruthy());
    expect(screen.queryByText(EXTRACTION_NOT_READY)).toBeNull();
    expect(screen.queryByRole("button", { name: PREPARE_DOCUMENT })).toBeNull();
  });

  it("treats a stored empty result as an answer, not a missing extraction", async () => {
    state.extractDocument.mockResolvedValue({ member_id: "person-1", text_preview: "", candidates: [], extraction_review_version: 2 });
    state.labExtractDocument.mockResolvedValue({ member_id: "person-1", text_preview: "", panel_type_guess: null, collected_on: null, candidates: [], extraction_review_version: 2 });
    renderPage();
    await waitFor(() => expect(state.extractDocument).toHaveBeenCalled());
    expect(screen.queryByText(EXTRACTION_NOT_READY)).toBeNull();
    expect(screen.queryByRole("button", { name: PREPARE_DOCUMENT })).toBeNull();
  });

  it("does not publish a late preparation into another document", async () => {
    let finish!: (value: unknown) => void;
    state.reparseDocument.mockReturnValue(new Promise(resolve => { finish = resolve; }));
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: PREPARE_DOCUMENT }));
    fireEvent.click(screen.getByRole("button", { name: "Open another" }));
    expect(await screen.findByText(EXTRACTION_NOT_READY)).toBeTruthy();
    await act(async () => finish({ id: "document-1", parse_status: "pending" }));
    expect(screen.queryByText(DOCUMENT_PREPARING)).toBeNull();
    expect(screen.getByRole("button", { name: PREPARE_DOCUMENT })).toBeTruthy();
  });
});
