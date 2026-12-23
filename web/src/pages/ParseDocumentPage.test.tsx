import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, useNavigate } from "react-router-dom";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { VALID_DECIMAL_FORMS, INVALID_DECIMAL_FORMS } from "@/test/decimalForms";
import { ApiError, NetworkError } from "@/lib/api";
import { clearUserFormatPreferences, setUserFormatPreferences } from "@/lib/utils";
import { ParseDocumentPage } from "./ParseDocumentPage";
import { RouteFocusScope } from "@/test/RouteFocusScope";
import { historyPageOf } from "@/lib/historyPage";

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-10-19T08:05:00Z"));
});

const state = vi.hoisted(() => ({
  adoptMember: vi.fn(),
  extractDocument: vi.fn(),
  labExtractDocument: vi.fn(),
  createMeasurement: vi.fn(),
  updateDocument: vi.fn(),
  createLabPanel: vi.fn(),
  updateLabPanel: vi.fn(),
  getLabCatalog: vi.fn(),
  listLabPanels: vi.fn(),
  getDocument: vi.fn(),
}));

const baseDocument = (documentId: string) => ({
  id: documentId, member_id: documentId === "document-1" ? "person-1" : "person-2",
  filename: documentId === "document-1" ? "Alice.pdf" : "Bob.pdf",
  scan_status: "not_scanned", exclude_from_processing: false,
});

vi.mock("@/providers/UnitProvider", async original => ({
  ...await original<typeof import("@/providers/UnitProvider")>(),
  useUnit: () => ({ activeUnit: { id: "family-1", role: "owner" } }),
}));

vi.mock("@/providers/ActiveMemberProvider", () => ({
  useActiveMember: () => ({ adoptMember: state.adoptMember }),
}));

vi.mock("@/lib/api", async original => ({
  ...await original<typeof import("@/lib/api")>(),
  ApiError: class ApiError extends Error {},
  NetworkError: class NetworkError extends Error {},
  api: {
    listDocuments: vi.fn().mockResolvedValue([
      { id: "document-1", member_id: "person-1", filename: "Alice.pdf", scan_status: "not_scanned", exclude_from_processing: false },
      { id: "document-2", member_id: "person-2", filename: "Bob.pdf", scan_status: "not_scanned", exclude_from_processing: false },
    ]),
    getDocument: state.getDocument,
    listMembers: vi.fn().mockResolvedValue([
      { id: "person-1", display_name: "Alice" }, { id: "person-2", display_name: "Bob" },
    ]),
    getLabCatalog: state.getLabCatalog,
    listLabPanels: state.listLabPanels,
    extractDocument: state.extractDocument,
    labExtractDocument: state.labExtractDocument,
    createMeasurement: state.createMeasurement,
    updateDocument: state.updateDocument,
    createLabPanel: state.createLabPanel,
    updateLabPanel: state.updateLabPanel,
  },
}));
vi.mock("@/components/WriteGate", () => ({
  WriteGate: ({ children }: { children: ReactNode }) => children,
}));

vi.mock("@/components/DocumentViewer", () => ({ DocumentViewer: () => null }));

beforeEach(() => {
  state.getDocument.mockImplementation(async (_familyId: string, documentId: string) => baseDocument(documentId));
  state.listLabPanels.mockResolvedValue(historyPageOf([]));
  state.getLabCatalog.mockResolvedValue({
    analytes: [{ key: "hba1c", label: "HbA1c", unit: "%", ref_low: null, ref_high: 5.7 }],
    panels: [{ key: "custom", label: "Custom / other", analytes: [] }],
  });
  state.extractDocument.mockResolvedValue({
    member_id: "person-2",
    text_preview: "",
    candidates: [],
  });
  state.labExtractDocument.mockResolvedValue({
    member_id: "person-2",
    panel_type_guess: null,
    collected_on: null,
    candidates: [],
  });
});

afterEach(() => {
  state.adoptMember.mockClear();
  state.extractDocument.mockReset();
  state.labExtractDocument.mockReset();
  state.createMeasurement.mockReset();
  state.updateDocument.mockReset();
  state.createLabPanel.mockReset();
  state.updateLabPanel.mockReset();
  state.getLabCatalog.mockReset();
  state.listLabPanels.mockReset();
  state.getDocument.mockReset();
});

function RerouteDocument() {
  const navigate = useNavigate();
  return (
    <button
      type="button"
      onClick={() => navigate("/documents/extract?doc=document-2&member=person-2")}
    >
      Open Bob's document
    </button>
  );
}

describe("ParseDocumentPage person context", () => {
  it("registers its only h1 as the route focus target", async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(<QueryClientProvider client={qc}>
      <ResolvedFlagFixture familyId="family-1"><MemoryRouter initialEntries={["/documents/extract?doc=document-1&member=person-1"]}>
        <RouteFocusScope><ParseDocumentPage /></RouteFocusScope>
      </MemoryRouter></ResolvedFlagFixture>
    </QueryClientProvider>);
    const heading = await screen.findByRole("heading", { name: "Review document results", level: 1 });
    expect(screen.getAllByRole("heading", { level: 1 })).toEqual([heading]);
    fireEvent.click(screen.getByRole("button", { name: "Focus page heading" }));
    await waitFor(() => expect(document.activeElement).toBe(heading));
  });
  it("adopts the document owner returned by extraction instead of retaining another person", async () => {
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: Infinity } },
    });

    render(
      <QueryClientProvider client={queryClient}>
        <ResolvedFlagFixture familyId="family-1"><MemoryRouter initialEntries={["/documents/extract?doc=document-1&member=person-1"]}>
          <ParseDocumentPage />
        </MemoryRouter></ResolvedFlagFixture>
      </QueryClientProvider>,
    );

    await waitFor(() => expect(state.adoptMember).toHaveBeenLastCalledWith("person-2"));
  });

  it("switches extraction when a mounted route receives a different document query", async () => {
    state.extractDocument.mockImplementation(async (_familyId, documentId) => ({
      member_id: documentId === "document-1" ? "person-1" : "person-2",
      text_preview: "",
      candidates: [],
    }));
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: Infinity } },
    });

    render(
      <QueryClientProvider client={queryClient}>
        <ResolvedFlagFixture familyId="family-1"><MemoryRouter initialEntries={["/documents/extract?doc=document-1&member=person-1"]}>
          <RerouteDocument />
          <ParseDocumentPage />
        </MemoryRouter></ResolvedFlagFixture>
      </QueryClientProvider>,
    );

    await waitFor(() =>
      expect(state.extractDocument).toHaveBeenCalledWith(
        "family-1",
        "document-1",
        expect.any(String), expect.any(AbortSignal),
      ),
    );
    fireEvent.click(screen.getByRole("button", { name: "Open Bob's document" }));

    await waitFor(() =>
      expect(state.extractDocument).toHaveBeenCalledWith(
        "family-1",
        "document-2",
        expect.any(String), expect.any(AbortSignal),
      ),
    );
    expect((screen.getByLabelText("Document") as HTMLSelectElement).value).toBe("document-2");
    expect(state.adoptMember).toHaveBeenLastCalledWith("person-2");
  });

  it("re-adopts the authoritative owner when the same document is re-scanned", async () => {
    const extraction = { member_id: "person-2", text_preview: "", candidates: [] };
    state.extractDocument.mockResolvedValue(extraction);
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: Infinity } },
    });

    render(
      <QueryClientProvider client={queryClient}>
        <ResolvedFlagFixture familyId="family-1"><MemoryRouter initialEntries={["/documents/extract?doc=document-1&member=person-1"]}>
          <ParseDocumentPage />
        </MemoryRouter></ResolvedFlagFixture>
      </QueryClientProvider>,
    );

    const refresh = await screen.findByRole("button", { name: "Refresh suggestions" });
    await waitFor(() => expect((refresh as HTMLButtonElement).disabled).toBe(false));
    state.adoptMember.mockClear();
    fireEvent.click(screen.getByRole("button", { name: "Refresh suggestions" }));

    await waitFor(() => expect(state.extractDocument).toHaveBeenCalledTimes(2));
    expect(state.adoptMember).toHaveBeenLastCalledWith("person-2");
  });

  it("adopts the owner returned by lab extraction even when no analytes are found", async () => {
    state.extractDocument.mockResolvedValue({
      member_id: "person-1",
      text_preview: "",
      candidates: [],
    });
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: Infinity } },
    });

    render(
      <QueryClientProvider client={queryClient}>
        <ResolvedFlagFixture familyId="family-1"><MemoryRouter initialEntries={["/documents/extract?doc=document-1&member=person-1"]}>
          <ParseDocumentPage />
        </MemoryRouter></ResolvedFlagFixture>
      </QueryClientProvider>,
    );

    await screen.findByRole("button", { name: "Refresh suggestions" });
    await waitFor(() => expect(state.labExtractDocument).toHaveBeenCalledTimes(1));
    await screen.findByText("No readings found"); // the page's own read names person-1 too
    expect(state.adoptMember).toHaveBeenLastCalledWith("person-1");
    state.adoptMember.mockClear();
    fireEvent.click(screen.getByRole("button", { name: "Extract lab results" }));

    await waitFor(() => expect(state.labExtractDocument).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(state.adoptMember).toHaveBeenLastCalledWith("person-2"));
  });
});

describe("ParseDocumentPage lab report review", () => {
  // Both extractions of document-1 name its real owner. A preview naming another person moves
  // the page to that person, and the lab dialog then resets for the new person.
  beforeEach(() => {
    state.extractDocument.mockResolvedValue({ member_id: "person-1", text_preview: "", candidates: [] });
  });

  function renderLabReview() {
    return render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <ResolvedFlagFixture familyId="family-1"><MemoryRouter initialEntries={["/documents/extract?doc=document-1&member=person-1"]}>
          <ParseDocumentPage />
        </MemoryRouter></ResolvedFlagFixture>
      </QueryClientProvider>,
    );
  }

  it("offers lab candidates when the report contains no vital signs and saves only on confirmation", async () => {
    state.labExtractDocument.mockResolvedValue({
      member_id: "person-1", panel_type_guess: "custom", collected_on: "2025-06-05",
      candidates: [{ analyte: "hba1c", analyte_label: "HbA1c", value: 42, unit: "mmol/mol",
        ref_low: 20, ref_high: 41, context: "HbA1c 42 mmol/mol 20 - 41" }],
    });
    state.createLabPanel.mockResolvedValue({});
    renderLabReview();
    fireEvent.click(await screen.findByRole("button", { name: "Review 1 lab result" }));
    expect(await screen.findByRole("dialog")).toBeTruthy();
    expect(screen.getByDisplayValue("42")).toBeTruthy();
    expect(screen.getByDisplayValue("mmol/mol")).toBeTruthy();
    expect(state.createLabPanel).not.toHaveBeenCalled();
    expect(state.createMeasurement).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Save results" }));
    await waitFor(() => expect(state.createLabPanel).toHaveBeenCalledWith(
      "family-1", expect.objectContaining({ member_id: "person-1", document_id: "document-1",
        results: [expect.objectContaining({ analyte: "hba1c", value: 42, unit: "mmol/mol" })] }),
      expect.any(Object),
    ));
  });

  it("rounds the lab preview while keeping review inputs and the saved payload lossless", async () => {
    const candidate = { analyte: "hba1c", analyte_label: "HbA1c", value: 6.24, unit: "%",
      ref_low: 4.05, ref_high: 6.15, context: "HbA1c 6.24% 4.05–6.15" };
    state.labExtractDocument.mockResolvedValue({ member_id: "person-1", panel_type_guess: "custom",
      collected_on: "2025-06-05", candidates: [candidate] });
    state.createLabPanel.mockResolvedValue({});
    renderLabReview();
    expect(await screen.findByText("HbA1c: 6.2 %")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Review 1 lab result" }));
    expect(await screen.findByDisplayValue("6.24")).toBeTruthy();
    expect(screen.getByDisplayValue("4.05")).toBeTruthy();
    expect(screen.getByDisplayValue("6.15")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Save results" }));
    await waitFor(() => expect(state.createLabPanel).toHaveBeenCalledWith("family-1",
      expect.objectContaining({ results: [expect.objectContaining({ value: 6.24, ref_low: 4.05, ref_high: 6.15 })] }),
      expect.any(Object)));
    expect(candidate.value).toBe(6.24);
  });

  it("explains an empty result and offers linked manual lab entry", async () => {
    renderLabReview();
    expect(await screen.findByText("No results recognised")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Add lab results by hand" }));
    expect(await screen.findByRole("dialog")).toBeTruthy();
    expect(state.createLabPanel).not.toHaveBeenCalled();
  });

  it("reopens a saved report as a panel and cannot confirm the suggestions twice, including after reload", async () => {
    state.labExtractDocument.mockResolvedValue({
      member_id: "person-1", panel_type_guess: "custom", collected_on: "2025-06-05",
      candidates: [{ analyte: "hba1c", analyte_label: "HbA1c", value: 35, unit: "mmol/mol" }],
    });
    const saved = { id: "panel-1", member_id: "person-1", document_id: "document-1", panel_name: "Bloods", results: [] };
    state.createLabPanel.mockResolvedValue(saved);
    const view = renderLabReview();
    fireEvent.click(await screen.findByRole("button", { name: "Review 1 lab result" }));
    fireEvent.click(await screen.findByRole("button", { name: "Save results" }));
    expect(await screen.findByText("Saved as a lab panel")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Review 1 lab result" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Extract lab results" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Add lab results by hand" })).toBeNull();
    expect(screen.getByRole("button", { name: "Edit saved panel: Bloods" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Refresh suggestions" }));
    await waitFor(() => expect(state.extractDocument).toHaveBeenCalledTimes(2));
    expect(screen.queryByRole("button", { name: "Review 1 lab result" })).toBeNull();
    expect(state.createLabPanel).toHaveBeenCalledTimes(1);
    view.unmount();
    state.listLabPanels.mockResolvedValue(historyPageOf([saved]));
    renderLabReview();
    expect(await screen.findByText("Saved as a lab panel")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Review 1 lab result" })).toBeNull();
    expect(state.createLabPanel).toHaveBeenCalledTimes(1);
  });

  const linkedPanel = (id: string, name: string, documentId: string, memberId = "person-1") => ({
    id, member_id: memberId, document_id: documentId, panel_type: "custom", panel_name: name,
    collected_on: "2025-06-05", fasting: false, lab_name: null, notes: null,
    exclude_from_processing: false,
    results: [{ analyte: "hba1c", value: 40, unit: "mmol/mol", ref_low: null, ref_high: null }],
  });

  it("lists every panel linked to the document, from the whole family, and edits each by its own id", async () => {
    state.listLabPanels.mockResolvedValue(historyPageOf([
      linkedPanel("panel-1", "Lipids", "document-1"),
      linkedPanel("panel-2", "Kidney", "document-1", "person-2"),
      linkedPanel("panel-3", "Elsewhere", "document-2"),
    ]));
    state.updateLabPanel.mockImplementation(async (_f: string, id: string, body: object) => ({ ...linkedPanel(id, "Kidney", "document-1", "person-2"), ...body }));
    renderLabReview();
    expect(await screen.findByRole("button", { name: "Edit saved panel: Lipids" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Edit saved panel: Kidney" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Edit saved panel: Elsewhere" })).toBeNull();
    // One family-wide read, never keyed to the document's person.
    expect(state.listLabPanels).toHaveBeenCalledWith("family-1", undefined, expect.anything());
    expect(screen.queryByRole("button", { name: "Extract lab results" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Add lab results by hand" })).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Edit saved panel: Kidney" }));
    expect(await screen.findByRole("heading", { name: "Edit test results" })).toBeTruthy();
    expect(screen.getByDisplayValue("Kidney")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(state.updateLabPanel).toHaveBeenCalledWith(
      "family-1", "panel-2", expect.objectContaining({ member_id: "person-2", panel_name: "Kidney" }),
    ));
    expect(state.createLabPanel).not.toHaveBeenCalled();
    expect(state.adoptMember).not.toHaveBeenCalledWith("person-2");
  });

  it("adds another panel only as a blank manual draft once the list has loaded", async () => {
    state.listLabPanels.mockResolvedValue(historyPageOf([linkedPanel("panel-1", "Lipids", "document-1")]));
    state.labExtractDocument.mockResolvedValue({ member_id: "person-1", panel_type_guess: "custom", candidates: [
      { analyte: "hba1c", analyte_label: "HbA1c", value: 35, unit: "mmol/mol" },
    ] });
    renderLabReview();
    fireEvent.click(await screen.findByRole("button", { name: "Add another lab panel" }));
    expect(await screen.findByRole("heading", { name: "Record test results" })).toBeTruthy();
    expect(screen.queryByDisplayValue("35")).toBeNull();
    expect(screen.queryByRole("button", { name: /^Review \d+ lab result/ })).toBeNull();
  });

  it("offers Retry and no create when the linked-panel read fails", async () => {
    state.listLabPanels.mockRejectedValue(new NetworkError());
    renderLabReview();
    expect(await screen.findByText("Couldn't check saved lab panels. Try again.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Try again" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Add another lab panel" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Add lab results by hand" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Extract lab results" })).toBeNull();
  });

  it("does not offer another panel while the existing-panel lookup fails", async () => {
    state.listLabPanels.mockRejectedValue(new NetworkError());
    state.labExtractDocument.mockResolvedValue({ member_id: "person-1", candidates: [
      { analyte: "hba1c", analyte_label: "HbA1c", value: 35, unit: "mmol/mol" },
    ] });
    renderLabReview();
    expect(await screen.findByText("Couldn't check saved lab panels. Try again.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Review 1 lab result" })).toBeNull();
    expect(state.createLabPanel).not.toHaveBeenCalled();
  });

  it("shows extraction failure as a retryable read rather than an empty result", async () => {
    state.extractDocument.mockRejectedValue(new NetworkError());
    renderLabReview();
    expect(await screen.findByText("Couldn't read this document. Try again.")).toBeTruthy();
    expect(screen.queryByText("No results recognised")).toBeNull();
    expect(screen.getByRole("button", { name: "Refresh suggestions" })).toBeTruthy();
  });
});

// Idempotency keys on the document import loop. The loop creates one reading per included row, so a
// NetworkError mid-loop leaves the rows before it saved — and the row it failed on possibly
// saved, its response lost. `overwrite` guards only a dated row; an undated one is stamped with
// the server's now, so an unkeyed re-import duplicates it. Each row carries its own key, minted
// with the row, and Retry resends the frozen rows that were not acknowledged.
describe("ParseDocumentPage import keys", () => {
  it("aReImportAfterAMidLoopFailureReplaysTheRowsThatLanded", async () => {
    const candidate = (label: string, value: number) => ({
      metric_type: "weight",
      value,
      value2: null,
      unit: "kg",
      label,
      context: `${label} ${value} kg`,
      measured_at: null,
      qualifier: null,
      source: "regex",
      conflict: null,
    });
    state.extractDocument.mockResolvedValue({
      member_id: "person-1",
      text_preview: "",
      candidates: [candidate("Weight", 70), candidate("Weight", 71), candidate("Weight", 72)],
    });
    state.createMeasurement
      .mockResolvedValueOnce({ id: "r1" })
      .mockRejectedValueOnce(new NetworkError())
      .mockResolvedValue({ id: "rn" });
    state.updateDocument.mockResolvedValue({});
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: Infinity }, mutations: { retry: false } },
    });

    render(
      <QueryClientProvider client={queryClient}>
        <ResolvedFlagFixture familyId="family-1"><MemoryRouter initialEntries={["/documents/extract?doc=document-1&member=person-1"]}>
          <ParseDocumentPage />
        </MemoryRouter></ResolvedFlagFixture>
      </QueryClientProvider>,
    );

    const importButton = await screen.findByRole("button", { name: "Import 3 reading(s)" });
    fireEvent.click(importButton);
    await waitFor(() => expect(state.createMeasurement).toHaveBeenCalledTimes(2));
    // The lost answer freezes the whole import: Import stays locked and Retry resends it.
    const retry = await screen.findByRole("button", { name: "Retry" });
    expect((screen.getByRole("button", { name: "Import 2 reading(s)" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(retry);
    await waitFor(() => expect(state.createMeasurement).toHaveBeenCalledTimes(4));

    const keys = state.createMeasurement.mock.calls.map(
      (c) => (c[2] as { idempotencyKey?: string } | undefined)?.idempotencyKey,
    );
    for (const k of keys) expect(k).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    // Row 1 was acknowledged, so Retry never re-sends it; row 2 (maybe committed, response
    // lost) goes again under its original key and body — never a second row.
    expect(keys[2]).toBe(keys[1]);
    expect(state.createMeasurement.mock.calls[2][1]).toEqual(state.createMeasurement.mock.calls[1][1]);
    // One key per row: three distinct readings, never merged into one replay.
    expect(new Set([keys[0], keys[1], keys[3]]).size).toBe(3);
  });

  it("readings that landed stay saved after a refresh, and only the others are sent", async () => {
    const candidate = (value: number) => ({
      metric_type: "weight", value, value2: null, unit: "kg", label: "Weight", context: `Weight ${value} kg`,
      measured_at: null, qualifier: null, source: "regex", conflict: null,
    });
    // Two equal readings are two readings.
    state.extractDocument.mockResolvedValue({
      member_id: "person-1", text_preview: "", candidates: [candidate(70), candidate(70), candidate(72)],
    });
    const spent = Object.assign(new (ApiError as unknown as new (m: string) => Error)("Used before"), { status: 409, isApiResponse: true });
    state.createMeasurement
      .mockResolvedValueOnce({ id: "r1" }).mockResolvedValueOnce({ id: "r2" })
      .mockRejectedValueOnce(spent)
      .mockResolvedValue({ id: "rn" });
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity }, mutations: { retry: false } } })}>
        <ResolvedFlagFixture familyId="family-1"><MemoryRouter initialEntries={["/documents/extract?doc=document-1&member=person-1"]}>
          <ParseDocumentPage />
        </MemoryRouter></ResolvedFlagFixture>
      </QueryClientProvider>,
    );
    await screen.findByRole("button", { name: "Import 3 reading(s)" });
    fireEvent.change(screen.getAllByDisplayValue("70")[1], { target: { value: "71" } });
    fireEvent.click(screen.getByRole("button", { name: "Import 3 reading(s)" }));
    fireEvent.click(await screen.findByRole("button", { name: "Start a new entry" }));
    fireEvent.click(screen.getByRole("button", { name: "Start new entry" }));
    fireEvent.click(screen.getAllByRole("button", { name: "Refresh suggestions" })[0]);
    await waitFor(() => expect(state.extractDocument).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(screen.getByRole("button", { name: "Import 1 reading(s)" })).toHaveProperty("disabled", false));
    // Both are stored: they say so, show what was stored, and can't be edited into another reading.
    expect(screen.getAllByText("Saved")).toHaveLength(2);
    expect(screen.getAllByDisplayValue(/^7[01]$/).map((input) => [(input as HTMLInputElement).value, input.matches(":disabled")]))
      .toEqual([["70", true], ["71", true]]);
    fireEvent.click(screen.getByRole("button", { name: "Import 1 reading(s)" }));
    await waitFor(() => expect(state.createMeasurement).toHaveBeenCalledTimes(4));

    const sent = state.createMeasurement.mock.calls.map((c) => ({ value: c[1].value, key: c[2].idempotencyKey }));
    expect(sent.map((s) => s.value)).toEqual([70, 71, 72, 72]);
    expect(new Set(sent.slice(0, 3).map((s) => s.key)).size).toBe(3);
    expect(sent[3].key).not.toBe(sent[2].key); // refused: its key is spent
  });
});

// Review is never marked automatically. One explicit "Mark review complete" sends the
// version the review was opened at; a newer suggestion or a 409 retires it until "Refresh
// suggestions" re-reads the document and both previews. Twins: Android
// DocumentReviewScreenTest.kt (iOS has the pure DocumentReviewTests.swift only; tracked as an issue).
describe("ParseDocumentPage document review", () => {
  const weight = {
    metric_type: "weight",
    value: 80,
    value2: null,
    unit: "kg",
    label: "Weight",
    context: "Weight 80 kg",
    measured_at: null,
    qualifier: null,
    source: "regex",
    conflict: null,
  };
  const reviewable = (overrides: Record<string, unknown> = {}) => ({
    ...baseDocument("document-1"), parse_status: "parsed", extraction_review_version: 7,
    extraction_reviewed_at: null, extraction_review_method: null, ...overrides,
  });
  const reviewed = (version: number) => reviewable({
    extraction_review_version: version, extraction_reviewed_at: "2026-10-19T08:05:00Z", extraction_review_method: "explicit",
  });

  function renderReview(candidates: unknown[], meta: Record<string, unknown> = reviewable(), labCandidates: unknown[] | null = []) {
    stubReview(candidates, meta, labCandidates);
    return mountReview();
  }

  function stubReview(candidates: unknown[], meta: Record<string, unknown> = reviewable(), labCandidates: unknown[] | null = []) {
    state.getDocument.mockResolvedValue(meta);
    state.extractDocument.mockResolvedValue({ member_id: "person-1", text_preview: "", candidates, extraction_review_version: 7 });
    if (labCandidates === null) state.labExtractDocument.mockRejectedValue(new NetworkError());
    else state.labExtractDocument.mockResolvedValue({
      member_id: "person-1", panel_type_guess: "custom", collected_on: "2025-06-05", candidates: labCandidates, extraction_review_version: 7,
    });
    state.createMeasurement.mockResolvedValue({});
  }

  function mountReview() {
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: Infinity }, mutations: { retry: false } },
    });
    render(
      <QueryClientProvider client={queryClient}>
        <ResolvedFlagFixture familyId="family-1"><MemoryRouter initialEntries={["/documents/extract?doc=document-1&member=person-1"]}>
          <ParseDocumentPage />
        </MemoryRouter></ResolvedFlagFixture>
      </QueryClientProvider>,
    );
    return queryClient;
  }

  async function markButton() {
    const button = await screen.findByRole("button", { name: "Mark review complete" });
    await waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
    return button;
  }

  it("importing readings sends no document update and leaves the review open", async () => {
    renderReview([weight]);
    fireEvent.click(await screen.findByRole("button", { name: "Import 1 reading(s)" }));
    await waitFor(() => expect(state.createMeasurement).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Import 1 reading(s)" })).toBeNull());
    expect(await markButton()).toBeTruthy();
    expect(state.updateDocument).not.toHaveBeenCalled();
  });

  it("sends exactly the opened version, even with zero suggestions on a skipped document", async () => {
    state.updateDocument.mockResolvedValue(reviewed(7));
    renderReview([], reviewable({ parse_status: "skipped" }));
    expect(screen.queryByRole("button", { name: "Nothing to save" })).toBeNull();
    expect(await screen.findByText("This clears the review reminder; it does not save any more results.")).toBeTruthy();
    fireEvent.click(await markButton());
    await waitFor(() => expect(state.updateDocument).toHaveBeenCalledWith("family-1", "document-1",
      { extraction_reviewed: true, review_version: 7 }));
    expect(await screen.findByText("Review marked complete")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Reopen review" })).toBeTruthy();
    expect(state.updateDocument).toHaveBeenCalledTimes(1);
  });

  // One visibility rule on all three clients (Android DocumentReviewScreenTest, iOS
  // DocumentReviewModelTests): parsed/skipped metadata alone offers the action.
  it("offers the action on a document excluded from processing, with no preview read", async () => {
    const excluded = { parse_status: "skipped", exclude_from_processing: true };
    state.updateDocument.mockResolvedValue({ ...reviewed(7), ...excluded });
    renderReview([], reviewable(excluded));
    fireEvent.click(await markButton());
    await waitFor(() => expect(state.updateDocument).toHaveBeenCalledWith("family-1", "document-1",
      { extraction_reviewed: true, review_version: 7 }));
    expect(await screen.findByText("Review marked complete")).toBeTruthy();
    expect(state.extractDocument).not.toHaveBeenCalled();
    expect(state.labExtractDocument).not.toHaveBeenCalled();
  });

  it("keeps the action after a private-source processing refusal", async () => {
    const { ApiError } = await import("@/lib/api");
    stubReview([]);
    state.extractDocument.mockRejectedValue(Object.assign(new (ApiError as unknown as new (message: string) => Error)("Conflict"), { status: 409, detail: { code: "private_source" } }));
    state.updateDocument.mockResolvedValue(reviewed(7));
    mountReview();
    expect(await screen.findByText("This document contains private information and cannot be processed.")).toBeTruthy();
    fireEvent.click(await markButton());
    await waitFor(() => expect(state.updateDocument).toHaveBeenCalledWith("family-1", "document-1",
      { extraction_reviewed: true, review_version: 7 }));
  });

  it("shows no review action before the document is parsed", async () => {
    renderReview([], reviewable({ parse_status: "pending" }));
    await screen.findByRole("button", { name: "Refresh suggestions" });
    await waitFor(() => expect(state.extractDocument).toHaveBeenCalled());
    expect(screen.queryByRole("button", { name: "Mark review complete" })).toBeNull();
  });

  it("a suggestion stamped with another version retires the action until a refresh re-pins it", async () => {
    renderReview([], reviewable());
    await markButton();
    // The document changes; a re-read suggestion now carries version 8.
    state.getDocument.mockResolvedValue(reviewable({ extraction_review_version: 8 }));
    state.extractDocument.mockResolvedValue({ member_id: "person-1", text_preview: "", candidates: [], extraction_review_version: 8 });
    state.labExtractDocument.mockResolvedValue({
      member_id: "person-1", panel_type_guess: null, collected_on: null, candidates: [], extraction_review_version: 8,
    });
    fireEvent.click(screen.getByRole("button", { name: "Extract lab results" }));
    expect(await screen.findByText("This document changed. Refresh suggestions and review it again.")).toBeTruthy();
    const mark = screen.getByRole("button", { name: "Mark review complete" }) as HTMLButtonElement;
    expect(mark.disabled).toBe(true);
    fireEvent.click(mark);
    expect(state.updateDocument).not.toHaveBeenCalled();

    const refreshes = screen.getAllByRole("button", { name: "Refresh suggestions" });
    const documentReads = state.getDocument.mock.calls.length;
    fireEvent.click(refreshes[refreshes.length - 1]);
    await waitFor(() => expect(screen.queryByText("This document changed. Refresh suggestions and review it again.")).toBeNull());
    expect(state.getDocument.mock.calls.length).toBeGreaterThan(documentReads);
    state.updateDocument.mockResolvedValue(reviewed(8));
    fireEvent.click(await markButton());
    await waitFor(() => expect(state.updateDocument).toHaveBeenCalledWith("family-1", "document-1",
      { extraction_reviewed: true, review_version: 8 }));
  });

  it.each([
    ["extraction", "extract"],
    ["lab-preview", "labs"],
  ])("a refresh whose %s refetch fails keeps the action retired (the old suggestions stay on screen)", async (_name, failing) => {
    renderReview([], reviewable());
    await markButton();
    // The document is re-parsed to version 8; a version-8 lab preview retires the review.
    state.getDocument.mockResolvedValue(reviewable({ extraction_review_version: 8 }));
    state.labExtractDocument.mockResolvedValue({
      member_id: "person-1", panel_type_guess: null, collected_on: null, candidates: [], extraction_review_version: 8,
    });
    fireEvent.click(screen.getByRole("button", { name: "Extract lab results" }));
    expect(await screen.findByText("This document changed. Refresh suggestions and review it again.")).toBeTruthy();

    // Refresh: the document read says 8, but one preview refetch fails, so TanStack keeps that
    // preview's version-7 answer on screen. The new pin must not vouch for it.
    if (failing === "extract") {
      state.extractDocument.mockRejectedValue(new NetworkError());
    } else {
      state.extractDocument.mockResolvedValue({ member_id: "person-1", text_preview: "", candidates: [], extraction_review_version: 8 });
      state.labExtractDocument.mockRejectedValue(new NetworkError());
    }
    const documentReads = state.getDocument.mock.calls.length;
    const extractCalls = state.extractDocument.mock.calls.length;
    const labCalls = state.labExtractDocument.mock.calls.length;
    const refreshes = screen.getAllByRole("button", { name: "Refresh suggestions" });
    fireEvent.click(refreshes[refreshes.length - 1]);
    await waitFor(() => {
      expect(state.getDocument.mock.calls.length).toBeGreaterThan(documentReads);
      expect(state.extractDocument.mock.calls.length).toBeGreaterThan(extractCalls);
      expect(state.labExtractDocument.mock.calls.length).toBeGreaterThan(labCalls);
    });
    // Let the refresh settle before asserting the action is still retired.
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 50)); });
    expect(screen.getByText("This document changed. Refresh suggestions and review it again.")).toBeTruthy();
    const mark = screen.getByRole("button", { name: "Mark review complete" }) as HTMLButtonElement;
    expect(mark.disabled).toBe(true);
    fireEvent.click(mark);
    expect(state.updateDocument).not.toHaveBeenCalled();
  });

  it("a pin read that fails sends nothing and offers the re-read that pins", async () => {
    stubReview([]);
    // The metadata read lands; the review's own live read does not.
    state.getDocument.mockResolvedValueOnce(reviewable()).mockRejectedValueOnce(new NetworkError());
    mountReview();
    await waitFor(() => expect(state.getDocument).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(screen.getAllByRole("button", { name: "Refresh suggestions" })).toHaveLength(2));
    const mark = screen.getByRole("button", { name: "Mark review complete" }) as HTMLButtonElement;
    expect(mark.disabled).toBe(true);
    fireEvent.click(mark);
    expect(state.updateDocument).not.toHaveBeenCalled();
    const refreshes = screen.getAllByRole("button", { name: "Refresh suggestions" });
    fireEvent.click(refreshes[refreshes.length - 1]);
    state.updateDocument.mockResolvedValue(reviewed(7));
    fireEvent.click(await markButton());
    await waitFor(() => expect(state.updateDocument).toHaveBeenCalledWith("family-1", "document-1",
      { extraction_reviewed: true, review_version: 7 }));
  });

  it("a metadata refetch never replaces the opened version", async () => {
    const qc = renderReview([], reviewable());
    await markButton();
    state.getDocument.mockResolvedValue(reviewable({ extraction_review_version: 8 }));
    await act(async () => { await qc.invalidateQueries({ queryKey: ["document", "family-1", "document-1"] }); });
    state.updateDocument.mockResolvedValue(reviewed(7));
    fireEvent.click(await markButton());
    await waitFor(() => expect(state.updateDocument).toHaveBeenCalledWith("family-1", "document-1",
      { extraction_reviewed: true, review_version: 7 }));
  });

  it.each([
    ["document_review_changed", "This document changed. Refresh suggestions and review it again."],
    ["review_upgrade_required", "Update the app, then mark review complete."],
  ])("maps the %s refusal to its sentence and never retries", async (code, sentence) => {
    state.updateDocument.mockRejectedValue(Object.assign(new Error("Conflict"), { status: 409, detail: { code, message: "server" } }));
    renderReview([]);
    fireEvent.click(await markButton());
    expect(await screen.findByText(sentence)).toBeTruthy();
    expect(state.updateDocument).toHaveBeenCalledTimes(1);
    if (code === "document_review_changed") {
      expect((screen.getByRole("button", { name: "Mark review complete" }) as HTMLButtonElement).disabled).toBe(true);
    }
  });

  it("reopen sends only the flag and the status changes only after success", async () => {
    let finish!: (value: unknown) => void;
    state.updateDocument.mockReturnValue(new Promise(resolve => { finish = resolve; }));
    renderReview([], reviewed(7));
    expect(await screen.findByText("Review marked complete")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Reopen review" }));
    await waitFor(() => expect(state.updateDocument).toHaveBeenCalledWith("family-1", "document-1", { extraction_reviewed: false }));
    expect(screen.getByText("Review marked complete")).toBeTruthy();
    await act(async () => finish(reviewable()));
    expect(await screen.findByRole("button", { name: "Mark review complete" })).toBeTruthy();
    expect(screen.queryByText("Review marked complete")).toBeNull();
  });

  it("stays available while the lab preview fails", async () => {
    renderReview([], reviewable(), null);
    await waitFor(() => expect(state.labExtractDocument).toHaveBeenCalled());
    expect(await markButton()).toBeTruthy();
  });

  it("a saved lab panel says the review is still open and sends no document update", async () => {
    renderReview([], reviewable(), [{ analyte: "hba1c", analyte_label: "HbA1c", value: 35, unit: "mmol/mol" }]);
    state.createLabPanel.mockResolvedValue({ id: "panel-1", member_id: "person-1", document_id: "document-1", results: [] });
    fireEvent.click(await screen.findByRole("button", { name: "Review 1 lab result" }));
    fireEvent.click(await screen.findByRole("button", { name: "Save results" }));
    expect(await screen.findByText("Lab panel saved. Document review is still open.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Mark review complete" })).toBeTruthy();
    expect(state.updateDocument).not.toHaveBeenCalled();
  });
});


describe("ParseDocumentPage account date and time fields", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-06-22T23:30:00Z"));
    setUserFormatPreferences({ country: "GB", timezone: "Asia/Kathmandu" }, { locale: "en-US", timezone: "America/New_York" });
    state.createMeasurement.mockResolvedValue({});
    state.updateDocument.mockResolvedValue({});
  });
  afterEach(() => { cleanup(); clearUserFormatPreferences(); vi.useRealTimers(); });

  function renderCandidate(measuredAt: string | null) {
    state.extractDocument.mockResolvedValue({ member_id: "person-1", text_preview: "", candidates: [{
      metric_type: "weight", value: 70, value2: null, unit: "kg", label: "Weight", context: "Weight 70 kg",
      measured_at: measuredAt, qualifier: null, source: "regex", conflict: null,
    }] });
    render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ResolvedFlagFixture familyId="family-1"><MemoryRouter initialEntries={["/documents/extract?doc=document-1&member=person-1"]}><ParseDocumentPage /></MemoryRouter></ResolvedFlagFixture>
    </QueryClientProvider>);
  }

  it("keeps the detected day and clock, updates their faces in place, and resolves the edited wall time once", async () => {
    renderCandidate("2026-06-22T08:05:00");
    const day = await screen.findByLabelText("Date (from document)") as HTMLInputElement;
    const clock = screen.getByLabelText("Time (from document)") as HTMLInputElement;
    expect(day.value).toBe("2026-06-22");
    expect(clock.value).toBe("08:05");
    expect(day.max).toBe("2026-06-23");
    expect(day.getAttribute("aria-description")).toBe("22/06/2026");
    expect(clock.getAttribute("aria-description")).toBe("08:05");
    act(() => clock.focus());
    act(() => setUserFormatPreferences({ country: "US", timezone: "Asia/Kathmandu" }, { locale: "en-GB", timezone: "UTC" }));
    expect(screen.getByLabelText("Date (from document)")).toBe(day);
    expect(screen.getByLabelText("Time (from document)")).toBe(clock);
    expect(document.activeElement).toBe(clock);
    expect(day.getAttribute("aria-description")).toBe("06/22/2026");
    expect(clock.getAttribute("aria-description")).toBe("8:05 AM");
    fireEvent.change(day, { target: { value: "2026-06-21" } });
    fireEvent.change(clock, { target: { value: "23:45" } });
    fireEvent.click(screen.getByRole("button", { name: "Import 1 reading(s)" }));
    await waitFor(() => expect(state.createMeasurement).toHaveBeenCalledWith("family-1", expect.objectContaining({
      member_id: "person-1", measured_at: "2026-06-21T18:00:00.000Z", source: "lab_import", overwrite: true,
    }), expect.any(Object)));
  });

  it("seeds an undated reading from the account day and noon and imports that wall time", async () => {
    renderCandidate(null);
    const day = await screen.findByLabelText("Date") as HTMLInputElement;
    const clock = screen.getByLabelText("Time") as HTMLInputElement;
    expect(day.value).toBe("2026-06-23");
    expect(clock.value).toBe("12:00");
    expect(day.max).toBe("2026-06-23");
    fireEvent.click(screen.getByRole("button", { name: "Import 1 reading(s)" }));
    await waitFor(() => expect(state.createMeasurement).toHaveBeenCalledWith("family-1", expect.objectContaining({
      measured_at: "2026-06-23T06:15:00.000Z",
    }), expect.any(Object)));
  });

  it.each(["Date", "Time"])("blocks an incomplete timestamp when only %s is cleared", async (field) => {
    renderCandidate("2026-06-22T08:05:00");
    const day = await screen.findByLabelText("Date (from document)") as HTMLInputElement;
    const clock = screen.getByLabelText("Time (from document)") as HTMLInputElement;
    const cleared = field === "Date" ? day : clock;
    const remaining = field === "Date" ? clock : day;
    const remainingValue = remaining.value;
    fireEvent.change(cleared, { target: { value: "" } });
    const importButton = screen.getByRole("button", { name: "Import 1 reading(s)" }) as HTMLButtonElement;
    expect(importButton.disabled).toBe(true);
    expect(remaining.value).toBe(remainingValue);
    expect(screen.getByText("Enter both a date and time, or clear both.")).toBeTruthy();
    expect(screen.queryByText("Enter a number to import this.")).toBeNull();
    expect(day.getAttribute("aria-invalid")).toBe("true");
    expect(clock.getAttribute("aria-invalid")).toBe("true");
    fireEvent.click(importButton);
    expect(state.createMeasurement).not.toHaveBeenCalled();
    fireEvent.change(cleared, { target: { value: field === "Date" ? "2026-06-22" : "08:05" } });
    expect(importButton.disabled).toBe(false);
    expect(screen.queryByText("Enter both a date and time, or clear both.")).toBeNull();
  });

  it("retains the previous empty-timestamp behavior when both date and time are cleared", async () => {
    renderCandidate("2026-06-22T08:05:00");
    const day = await screen.findByLabelText("Date (from document)") as HTMLInputElement;
    const clock = screen.getByLabelText("Time (from document)") as HTMLInputElement;
    fireEvent.change(day, { target: { value: "" } });
    fireEvent.change(clock, { target: { value: "" } });
    const importButton = screen.getByRole("button", { name: "Import 1 reading(s)" }) as HTMLButtonElement;
    expect(importButton.disabled).toBe(false);
    expect(screen.queryByText("Enter both a date and time, or clear both.")).toBeNull();
    fireEvent.click(importButton);
    await waitFor(() => expect(state.createMeasurement).toHaveBeenCalledWith("family-1", expect.objectContaining({
      measured_at: undefined,
    }), expect.any(Object)));
  });

});

// DECIMAL_FORM_CASE D04.value
// DECIMAL_FORM_CASE D04.value2
describe("OCR decimal approval", () => {
  function review() {
    state.extractDocument.mockResolvedValue({ member_id: "person-1", text_preview: "", candidates: [
      { metric_type: "blood_pressure", value: 120.5, value2: 80.5, unit: "mmHg", label: "BP", context: "BP" },
      { metric_type: "blood_glucose", value: 5.5, unit: "mmol/L", label: "Glucose", context: "Glucose" },
    ] });
    state.createMeasurement.mockResolvedValue({}); state.updateDocument.mockResolvedValue({});
    render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })}>
      <ResolvedFlagFixture familyId="family-1"><MemoryRouter initialEntries={["/documents/extract?doc=document-1&member=person-1"]}><ParseDocumentPage /></MemoryRouter></ResolvedFlagFixture>
    </QueryClientProvider>);
  }
  it.each(VALID_DECIMAL_FORMS)("commaAndDotReachTheRealSave %s", async (raw, expected) => {
    review(); const field = (await screen.findAllByLabelText("Value"))[1];
    fireEvent.change(field, { target: { value: raw } }); fireEvent.blur(field);
    expect(field).toHaveProperty("value", raw);
    fireEvent.click(screen.getByRole("button", { name: "Import 2 reading(s)" }));
    await waitFor(() => expect(state.createMeasurement).toHaveBeenCalledTimes(2));
    expect(state.createMeasurement.mock.calls[1][1]).toMatchObject({ member_id: "person-1", value: expected, unit: "mmol/L" });
    expect(state.createMeasurement.mock.calls[0][1]).toMatchObject({ value: 120.5, value2: 80.5, unit: "mmHg" });
  });
  it.each(["Value", "/ Diastolic"])("malformedNonblankBlocksTheRealSave %s", async label => {
    review(); await screen.findByRole("button", { name: "Import 2 reading(s)" });
    const field = screen.getAllByLabelText(label)[0];
    for (const raw of INVALID_DECIMAL_FORMS) {
      fireEvent.change(field, { target: { value: raw } });
      fireEvent.click(screen.getByRole("button", { name: "Import 2 reading(s)" }));
      expect(state.createMeasurement).not.toHaveBeenCalled(); expect(state.updateDocument).not.toHaveBeenCalled();
      expect(field).toHaveProperty("value", raw);
    }
    fireEvent.click(screen.getAllByRole("button", { name: "Skip" })[0]);
    fireEvent.click(screen.getByRole("button", { name: "Import 1 reading(s)" }));
    await waitFor(() => expect(state.createMeasurement).toHaveBeenCalledTimes(1));
    expect(state.createMeasurement.mock.calls[0][1]).toMatchObject({ value: 5.5, unit: "mmol/L" });
  });
});

afterEach(() => vi.useRealTimers());
