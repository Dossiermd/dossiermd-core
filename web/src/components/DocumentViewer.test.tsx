import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, NetworkError } from "@/lib/api";
import type { Schemas } from "@/lib/schema";
import type { DocumentMeta } from "@/lib/types";
import { clearUserFormatPreferences, setUserFormatPreferences } from "@/lib/utils";
import { DocumentPreview, DocumentViewer } from "./DocumentViewer";
import { historyPageOf } from "@/lib/historyPage";

vi.mock("@/lib/featureFlags", async (importOriginal) => {
  const { openReadGate } = await import("@/test/openReadGate");
  const gate = openReadGate("family-1", "user-1");
  return { ...await importOriginal<typeof import("@/lib/featureFlags")>(), useFeatureFlags: () => () => true, useFeatureReadGate: () => gate };
});
vi.mock("@/lib/roles", () => ({ useUnitRole: () => ({ canEdit: true }) }));
vi.mock("@/providers/AuthProvider", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/providers/AuthProvider")>(),
  useAuth: () => ({ user: { id: "user-1" } }),
}));

vi.mock("@/lib/pdfPages", async (original) => ({ ...await original<typeof import("@/lib/pdfPages")>(), openPdf: async () => ({ pdf: { numPages: 0 }, close: () => {} }) }));

// A corrupt .docx: the bytes arrive, but the decoder throws.
vi.mock("mammoth", () => ({
  convertToHtml: vi.fn(async () => {
    throw new Error("Can't find end of central directory");
  }),
}));

const notesDoc = {
  id: "document-1",
  member_id: "person-1",
  collection_id: null,
  scan_status: "clean",
  filename: "notes.txt",
  content_type: "text/plain",
  size_bytes: 12,
  document_type: "other",
  document_date: null,
  exclude_from_processing: false,
  parse_status: "parsed",
  extracted_count: 0,
  created_at: "2026-09-01T00:00:00Z",
  linked_record_ids: [],
  tags: [],
} as unknown as DocumentMeta;

const realCreateObjectURL = URL.createObjectURL;
const realRevokeObjectURL = URL.revokeObjectURL;

beforeEach(() => {
  // jsdom has no object URLs; the preview mints one for the original file's download link.
  URL.createObjectURL = vi.fn(() => "blob:document-1");
  URL.revokeObjectURL = vi.fn();
});

afterEach(() => {
  URL.createObjectURL = realCreateObjectURL;
  URL.revokeObjectURL = realRevokeObjectURL;
  vi.restoreAllMocks();
});

describe("DocumentPreview on a failed download", () => {
  it("aFailedPreviewOffersRetryInsteadOfDecryptingForever", async () => {
    const download = vi
      .spyOn(api, "downloadDocument")
      .mockRejectedValueOnce(new NetworkError())
      .mockResolvedValueOnce(new Blob(["blood pressure 120/80"], { type: "text/plain" }));

    render(<DocumentPreview familyId="family-1" doc={notesDoc} />);

    // The failure is said, with a way out — not a "Decrypting…" spinner that never ends.
    expect(await screen.findByText(/couldn.t load this document/i)).toBeTruthy();
    expect(screen.queryByText("Decrypting…")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: /try again/i }));

    expect(await screen.findByText("blood pressure 120/80")).toBeTruthy();
    expect(screen.queryByText(/couldn.t load this document/i)).toBeNull();
    expect(download).toHaveBeenCalledTimes(2);
  });
});

describe("DocumentPreview on a file that downloads but will not decode", () => {
  it("aCorruptDocxFallsBackToDownloadNotRetry", async () => {
    const download = vi
      .spyOn(api, "downloadDocument")
      .mockResolvedValue(
        new Blob(["PK\x03\x04broken docx"], {
          type: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        }),
      );
    const docx = {
      ...notesDoc,
      filename: "letter.docx",
      content_type: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    } as DocumentMeta;

    render(<DocumentPreview familyId="family-1" doc={docx} />);

    // The download worked, so a retry would fail the same way: the file is offered instead.
    expect(await screen.findByText("This file cannot be previewed. Download it to open it with a compatible app.")).toBeTruthy();
    const link = screen.getByRole("link");
    expect(link.getAttribute("href")).toBe("blob:document-1");
    expect(link.getAttribute("download")).toMatch(/^[0-9a-f-]{36}\.docx$/);
    expect(screen.queryByRole("button", { name: /try again/i })).toBeNull();
    expect(screen.queryByText(/couldn.t load this document/i)).toBeNull();
    expect(download).toHaveBeenCalledTimes(1);
  });
});

const doc = {
  id: "10000000-0000-4000-8000-000000000001",
  member_id: "20000000-0000-4000-8000-000000000001",
  collection_id: null,
  scan_status: "clean",
  filename: "results.pdf",
  content_type: "application/pdf",
  size_bytes: 1000,
  document_type: "lab_report",
  document_date: "2026-09-01",
  exclude_from_processing: false,
  parse_status: "parsed",
  extracted_count: 1,
  created_at: "2026-09-01T00:00:00Z",
  linked_record_ids: [],
  tags: [],
} as DocumentMeta;

const snapshot: Schemas["SourceSnapshot"] = {
  source: { kind: "document", id: doc.id },
  family_id: "family-1",
  member_id: doc.member_id,
  record_type: null,
  title: doc.filename,
  occurred_on: doc.document_date,
  canonical: {},
  revision: "revision-1",
  coverage: {
    scope: "selected_passages",
    completeness: "complete",
    method: "text",
    pages_total: 1,
    pages_read: 1,
    text_truncated: false,
    warnings: [],
  },
  blocks: [{
    id: "document:page:1",
    source: { kind: "document", id: doc.id },
    label: "Page 1",
    text: "Exact passage from results.pdf",
    field_path: "/pages/1",
  }],
};

const result: Schemas["ExplanationResult"] = {
  schema_version: 1,
  mode: "basic",
  generated_at: "2026-09-21T12:00:00Z",
  historical: false,
  provenance: null,
  sources: [snapshot],
  statements: [],
  terms: [],
  references: [],
};

function setDesktopLayout(matches: boolean) {
  window.matchMedia = vi.fn().mockReturnValue({
    matches,
    media: "(min-width: 1024px)",
    onchange: null,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    addListener: vi.fn(),
    removeListener: vi.fn(),
    dispatchEvent: vi.fn(),
  });
}

describe("DocumentViewer record explanation", () => {
  beforeEach(() => {
    setDesktopLayout(true);
    vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:results-pdf");
    vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
    vi.spyOn(api, "downloadDocument").mockResolvedValue(new Blob(["%PDF-1.7"], { type: "application/pdf" }));
    vi.spyOn(api, "getDocument").mockResolvedValue(doc);
    vi.spyOn(api, "recordExplanationCapability").mockResolvedValue({
      available: false,
      reason: "provider_unavailable",
      basic_available: true,
      source_kinds: ["record", "document", "lab_panel", "supplement"],
      max_related_sources: 5,
      max_characters: 24_000,
      max_block_ids: 256,
    });
    vi.spyOn(api, "recordExplanationSource").mockResolvedValue({
      source: snapshot,
      reason: null,
      latest_result_id: null,
      latest_historical_result_id: null,
    });
    vi.spyOn(api, "createRecordExplanation").mockResolvedValue({ id: "explanation-1", state: "basic", reason: null, result });
    vi.spyOn(api, "getRecordExplanation").mockResolvedValue({ id: "explanation-1", state: "basic", reason: null, result });
    vi.spyOn(api, "listRecords").mockResolvedValue([]);
    vi.spyOn(api, "listDocuments").mockResolvedValue([]);
    vi.spyOn(api, "listLabPanels").mockResolvedValue(historyPageOf([]));
    vi.spyOn(api, "listSupplements").mockResolvedValue([]);
  });

  // The reader is one focused dialog:
  // the original opens on demand in its own dialog, never as an eagerly loaded second pane.
  it("opens the actual document on demand from its exact selected evidence", async () => {
    const user = userEvent.setup();
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={queryClient}>
        <DocumentViewer familyId="family-1" doc={doc} />
      </QueryClientProvider>,
    );

    await user.click(screen.getByRole("button", { name: "View results.pdf" }));
    await waitFor(() => expect(screen.queryAllByRole("group", { name: "results.pdf", hidden: true })).toHaveLength(1));
    await user.click(screen.getByRole("button", { name: "Understand this record" }));
    await user.click(await screen.findByRole("button", { name: "View basic details" }));
    await user.click(await screen.findByRole("button", { name: /^View source \d+ for Page 1$/ }));

    const evidence = screen.getByRole("complementary", { name: "Selected source text" });
    expect(evidence.textContent).toContain("Exact passage from results.pdf");
    expect(screen.queryAllByRole("group", { name: "results.pdf", hidden: true })).toHaveLength(1);

    await user.click(within(evidence).getByRole("button", { name: "Open original" }));
    expect(await screen.findByRole("region", { name: /^Original source: / })).toBeDefined();
    await waitFor(() => expect(screen.queryAllByRole("group", { name: "results.pdf", hidden: true })).toHaveLength(2));
    expect(api.recordExplanationSource).toHaveBeenCalledWith(
      "family-1",
      { kind: "document", id: doc.id },
      expect.any(AbortSignal),
    );
  });

  it("returns from the original without losing the explanation", async () => {
    const user = userEvent.setup();
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={queryClient}>
        <DocumentViewer familyId="family-1" doc={doc} />
      </QueryClientProvider>,
    );

    await user.click(screen.getByRole("button", { name: "View results.pdf" }));
    await user.click(screen.getByRole("button", { name: "Understand this record" }));
    await user.click(await screen.findByRole("button", { name: "View basic details" }));
    expect(await screen.findByText("Original text and details")).toBeDefined();

    await user.click(screen.getByRole("button", { name: "Show original" }));
    expect(await screen.findByRole("region", { name: /^Original source: / })).toBeDefined();
    await user.click(screen.getByRole("button", { name: "Back to record" }));
    await waitFor(() => expect(screen.queryByRole("region", { name: /^Original source: / })).toBeNull());
    expect(screen.getByText("Original text and details")).toBeDefined();
    expect(screen.getByRole("button", { name: /^View source \d+ for Page 1$/ })).toBeDefined();
  });
});


describe("DocumentViewer account dates", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-06-22T12:00:00Z"));
    setUserFormatPreferences({ country: "GB", timezone: "Asia/Kathmandu" }, { locale: "en-US", timezone: "America/New_York" });
    vi.spyOn(api, "downloadDocument").mockResolvedValue(new Blob(["%PDF-1.7"], { type: "application/pdf" }));
  });
  afterEach(() => { cleanup(); clearUserFormatPreferences(); vi.useRealTimers(); });

  it.each([["2026-06-22", "Lab report · 22/06/2026", "Lab report · 06/22/2026"], [null, "Lab report", "Lab report"], ["2026-02-29", "Lab report · Date unavailable", "Lab report · Date unavailable"]])(
    "formats optional civil dates and updates an open viewer: %s", async (date, gb, us) => {
      const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
      render(<QueryClientProvider client={client}><DocumentViewer familyId="family-1" doc={{ ...doc, document_date: date }} /></QueryClientProvider>);
      await act(async () => { fireEvent.click(screen.getByRole("button", { name: "View results.pdf" })); });
      expect(screen.getByText(gb!)).toBeTruthy();
      act(() => setUserFormatPreferences({ country: "US", timezone: "Asia/Kathmandu" }, { locale: "en-GB", timezone: "UTC" }));
      expect(screen.getByText(us!)).toBeTruthy();
    },
  );
});
