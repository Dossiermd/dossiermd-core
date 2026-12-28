import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ReactNode } from "react";
import { DocumentPage } from "./DocumentPage";
import { api, ApiError, NetworkError } from "@/lib/api";
import { historyPageOf } from "@/lib/historyPage";
import type { DocumentMeta } from "@/lib/types";

vi.mock("@/providers/UnitProvider", async original => ({
  ...await original<typeof import("@/providers/UnitProvider")>(),
  useUnit: () => ({ activeUnit: { id: "family-1", role: "owner" } }),
}));
const access = vi.hoisted(() => ({ extraction: true, writes: false }));

// Master's "Understand this record" button (record explanations) reads the signed-in user.
vi.mock("@/providers/AuthProvider", async original => ({
  ...await original<typeof import("@/providers/AuthProvider")>(), useAuth: () => ({ user: { id: "user-1" } }) }));
vi.mock("@/components/WriteGate", () => ({ WriteGate: ({ children }: { children: ReactNode }) => access.writes ? children : null }));
vi.mock("@/components/record-explanations/UnderstandRecordButton", () => ({
  UnderstandRecordButton: () => null,
}));
vi.mock("@/components/DocumentViewer", () => ({ DocumentPreview: () => <div /> }));
vi.mock("@/components/ShareLinkDialog", () => ({ ShareLinkDialog: () => null }));
vi.mock("@/components/LinkRecordDialog", () => ({ LinkRecordDialog: () => null }));

const document = {
  id: "document-1",
  member_id: "person-2",
  collection_id: null,
  scan_status: "clean",
  filename: "results.pdf",
  content_type: "application/pdf",
  size_bytes: 1000,
  document_type: "lab_report",
  document_date: "2026-09-01",
  exclude_from_processing: false,
  parse_status: "parsed",
  extracted_count: 3,
  created_at: "2026-09-01T00:00:00Z",
  linked_record_ids: [],
  tags: [],
} as DocumentMeta;

function Location() {
  const location = useLocation();
  return <span>{`${location.pathname}${location.search}`}</span>;
}

describe("DocumentPage extraction action", () => {
  it("keeps manual linked lab entry available when automatic suggestions are unavailable", async () => {
    access.extraction = false;
    access.writes = true;
    const create = vi.spyOn(api, "createLabPanel").mockResolvedValue({} as never);
    const panels = vi.spyOn(api, "listLabPanels").mockResolvedValue(historyPageOf([]));
    const pinRead = vi.spyOn(api, "getDocument").mockResolvedValue({ ...document, extracted_count: 0 });
    try {
      const queryClient = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity, retry: false } } });
      queryClient.setQueryData(["document", "family-1", "document-1"], { ...document, extracted_count: 0 });
      queryClient.setQueryData(["records", "family-1", "complete", "all"], []);
      queryClient.setQueryData(["members", "family-1"], [{ id: "person-2", display_name: "Bob" }]);
      queryClient.setQueryData(["lab-catalog", "family-1"], { analytes: [], panels: [{ key: "custom", label: "Custom / other", analytes: [] }] });
      render(<QueryClientProvider client={queryClient}><ResolvedFlagFixture familyId="family-1" userId="user-1" flags={{documents: true, labs: true, lab_extraction: access.extraction, imaging_viewer: true}}><MemoryRouter initialEntries={["/documents/document-1"]}>
        <Routes><Route path="/documents/:documentId" element={<DocumentPage />} /></Routes>
      </MemoryRouter></ResolvedFlagFixture></QueryClientProvider>);
      expect(screen.getByText("Text read")).toBeTruthy();
      expect(screen.queryByRole("button", { name: /Review.*extract/ })).toBeNull();
      fireEvent.click(await screen.findByRole("button", { name: "Add lab results by hand" }));
      const dialog = await screen.findByRole("dialog");
      expect(create).not.toHaveBeenCalled();
      fireEvent.change(within(dialog).getByPlaceholderText("Analyte name"), { target: { value: "Creatinine" } });
      fireEvent.change(within(dialog).getByLabelText("Creatinine value"), { target: { value: "82" } });
      fireEvent.click(within(dialog).getByRole("button", { name: "Save results" }));
      await waitFor(() => expect(create).toHaveBeenCalledWith("family-1", expect.objectContaining({ document_id: "document-1", member_id: "person-2" }), expect.any(Object)));
    } finally {
      access.extraction = true;
      access.writes = false;
      create.mockRestore();
      panels.mockRestore();
      pinRead.mockRestore();
    }
  });

  it("navigates to review with the document owner preserved", () => {
    const queryClient = new QueryClient({
      defaultOptions: { queries: { staleTime: Infinity, retry: false } },
    });
    queryClient.setQueryData(["document", "family-1", "document-1"], document);
    queryClient.setQueryData(["records", "family-1", "complete", "all"], []);
    queryClient.setQueryData(["members", "family-1"], []);

    render(
      <QueryClientProvider client={queryClient}><ResolvedFlagFixture familyId="family-1" userId="user-1" flags={{documents: true, labs: true, lab_extraction: access.extraction, imaging_viewer: true}}>
        <MemoryRouter initialEntries={["/documents/document-1"]}>
          <Routes>
            <Route path="/documents/:documentId" element={<DocumentPage />} />
            <Route path="/documents/extract" element={<Location />} />
          </Routes>
        </MemoryRouter>
      </ResolvedFlagFixture></QueryClientProvider>,
    );

    fireEvent.click(screen.getByRole("button", { name: /review & extract/i }));
    expect(screen.getByText("/documents/extract?doc=document-1&member=person-2")).toBeTruthy();
  });

  it("returns to the deleted document owner's list", async () => {
    // Delete is a write (gated like the other write actions).
    access.writes = true;
    vi.spyOn(api, "deleteDocument").mockResolvedValue(undefined);
    const queryClient = new QueryClient({
      defaultOptions: { queries: { staleTime: Infinity, retry: false } },
    });
    queryClient.setQueryData(["document", "family-1", "document-1"], document);
    queryClient.setQueryData(["records", "family-1", "complete", "all"], []);
    queryClient.setQueryData(["members", "family-1"], []);

    render(
      <QueryClientProvider client={queryClient}><ResolvedFlagFixture familyId="family-1" userId="user-1" flags={{documents: true, labs: true, lab_extraction: access.extraction, imaging_viewer: true}}>
        <MemoryRouter initialEntries={["/documents/document-1"]}>
          <Routes>
            <Route path="/documents/:documentId" element={<DocumentPage />} />
            <Route path="/documents" element={<Location />} />
          </Routes>
        </MemoryRouter>
      </ResolvedFlagFixture></QueryClientProvider>,
    );

    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "Delete" }));
    await waitFor(() => {
      expect(screen.getByText("/documents?member=person-2")).toBeTruthy();
    });
    access.writes = false;
  });
});

// Once the readings are reviewed the page stops asking for a review, but can still reopen it.
describe("DocumentPage after the readings are reviewed", () => {
  it("replaces the review callout with a quiet reviewed line", () => {
    const queryClient = new QueryClient({
      defaultOptions: { queries: { staleTime: Infinity, retry: false } },
    });
    queryClient.setQueryData(["document", "family-1", "document-1"], {
      ...document,
      extraction_reviewed_at: "2026-09-02T10:00:00Z",
    });
    queryClient.setQueryData(["records", "family-1", "complete", "all"], []);
    queryClient.setQueryData(["members", "family-1"], []);

    render(
      <QueryClientProvider client={queryClient}><ResolvedFlagFixture familyId="family-1" userId="user-1" flags={{documents: true, labs: true, lab_extraction: access.extraction, imaging_viewer: true}}>
        <MemoryRouter initialEntries={["/documents/document-1"]}>
          <Routes>
            <Route path="/documents/:documentId" element={<DocumentPage />} />
            <Route path="/documents/extract" element={<Location />} />
          </Routes>
        </MemoryRouter>
      </ResolvedFlagFixture></QueryClientProvider>,
    );

    expect(screen.queryByRole("button", { name: /review & extract/i })).toBeNull();
    expect(screen.queryByText(/readings detected/i)).toBeNull();
    fireEvent.click(screen.getByRole("link", { name: /3 readings reviewed/i }));
    expect(screen.getByText("/documents/extract?doc=document-1&member=person-2")).toBeTruthy();
  });
});

describe("DocumentPage when the document read fails", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  function renderPage() {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    queryClient.setQueryData(["records", "family-1", "complete", "all"], []);
    queryClient.setQueryData(["members", "family-1"], []);
    render(
      <QueryClientProvider client={queryClient}><ResolvedFlagFixture familyId="family-1" userId="user-1" flags={{documents: true, labs: true, lab_extraction: access.extraction, imaging_viewer: true}}>
        <MemoryRouter initialEntries={["/documents/document-1"]}>
          <Routes>
            <Route path="/documents/:documentId" element={<DocumentPage />} />
          </Routes>
        </MemoryRouter>
      </ResolvedFlagFixture></QueryClientProvider>,
    );
  }

  it("an unreachable server is not 'couldn't be found', and Try again reloads it", async () => {
    const read = vi
      .spyOn(api, "getDocument")
      .mockRejectedValueOnce(new NetworkError())
      .mockResolvedValue(document);
    renderPage();

    expect(await screen.findByText(/couldn.t load this document/i)).toBeTruthy();
    expect(screen.queryByText(/couldn't be found/i)).toBeNull();
    // The canonical read-failed notice: Try again is described by the read it re-runs.
    const retry = screen.getByRole("button", { name: /try again/i });
    const describedBy = retry.getAttribute("aria-describedby");
    expect(describedBy).toBeTruthy();
    expect(window.document.getElementById(describedBy!)?.textContent).toMatch(
      /couldn.t load this document/i,
    );

    fireEvent.click(retry);

    expect(await screen.findByText("results.pdf")).toBeTruthy();
    // The page read twice; the review section then makes its own live metadata read.
    await waitFor(() => expect(read).toHaveBeenCalledTimes(3));
  });

  it("a server error is not 'couldn't be found' either", async () => {
    vi.spyOn(api, "getDocument").mockRejectedValue(new ApiError(503, "busy"));
    renderPage();

    expect(await screen.findByText(/couldn.t load this document/i)).toBeTruthy();
    expect(screen.queryByText(/couldn't be found/i)).toBeNull();
  });

  it("only a 404 says the document couldn't be found", async () => {
    vi.spyOn(api, "getDocument").mockRejectedValue(new ApiError(404, "document not found"));
    renderPage();

    expect(await screen.findByText(/couldn't be found/i)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /try again/i })).toBeNull();
  });
});

it.each(["svg", "html"])("savesHostileOriginalAsOpaqueBin: %s", async (suffix) => {
  const id = "00000000-0000-0000-0000-000000000024";
  const bytes = new Blob(["<svg onload=\"alert('FS_EXEC')\"></svg>"], {type: "image/png"});
  vi.spyOn(api, "downloadDocument").mockResolvedValue(bytes);
  const url = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:safe-save");
  const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  const qc = new QueryClient({defaultOptions: {queries: {staleTime: Infinity, retry: false}}});
  qc.setQueryData(["document", "family-1", id], {...document, id, filename: `result.${suffix}`, content_type: "image/png"});
  qc.setQueryData(["records", "family-1", "complete", "all"], []); qc.setQueryData(["members", "family-1"], []);
  render(<QueryClientProvider client={qc}><ResolvedFlagFixture familyId="family-1" userId="user-1"><MemoryRouter initialEntries={[`/documents/${id}`]}>
    <Routes><Route path="/documents/:documentId" element={<DocumentPage />} /></Routes>
  </MemoryRouter></ResolvedFlagFixture></QueryClientProvider>);
  fireEvent.click(screen.getByRole("button", {name: "Download"}));
  await waitFor(() => expect(click).toHaveBeenCalledOnce());
  expect((click.mock.contexts[0] as HTMLAnchorElement).download).toBe(`${id}.bin`);
  expect((url.mock.calls[0][0] as Blob).type).toBe("application/octet-stream");
  expect(await (url.mock.calls[0][0] as Blob).text()).toBe(await bytes.text());
});

// A linked record opens its OWN canonical detail, not just its person's page.
vi.mock("@/components/RecordDetailDialog", () => ({
  RecordDetailDialog: ({ record }: { record: { id: string } | null }) =>
    record ? <p>Detail for {record.id}</p> : null,
}));

describe("DocumentPage linked records and missing originals", () => {
  afterEach(() => vi.restoreAllMocks());

  function mount(doc: DocumentMeta) {
    const qc = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity, retry: false } } });
    qc.setQueryData(["document", "family-1", doc.id], doc);
    qc.setQueryData(["records", "family-1", "complete", "all"], [
      { id: "rec-1", member_id: "person-2", record_type: "condition", title: "Asthma" },
    ]);
    qc.setQueryData(["members", "family-1"], [{ id: "person-2", display_name: "Alex Morgan" }]);
    render(<QueryClientProvider client={qc}><ResolvedFlagFixture familyId="family-1" userId="user-1"><MemoryRouter initialEntries={[`/documents/${doc.id}`]}>
      <Routes><Route path="/documents/:documentId" element={<DocumentPage />} /></Routes>
    </MemoryRouter></ResolvedFlagFixture></QueryClientProvider>);
  }

  it("opens the linked record's detail", async () => {
    mount({ ...document, linked_record_ids: ["rec-1"] });
    fireEvent.click(await screen.findByRole("button", { name: "Asthma · Alex Morgan" }));
    expect(screen.getByText("Detail for rec-1")).toBeTruthy();
  });

  it("offers no byte action for an original the archive did not carry", async () => {
    vi.spyOn(api, "downloadDocument");
    mount({ ...document, file_available: false, scan_status: "blocked" });
    expect(await screen.findByText("Original not included")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Download" })).toBeNull();
    expect(screen.queryByText("Removed")).toBeNull();
    expect(api.downloadDocument).not.toHaveBeenCalled();
  });
});

describe("DocumentPage record dialog scope and roles", () => {
  afterEach(() => vi.restoreAllMocks());

  function Go({ to }: { to: string }) {
    const navigate = useNavigate();
    return <button type="button" onClick={() => navigate(to)}>Go</button>;
  }

  function mountTwo() {
    const qc = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity, retry: false } } });
    qc.setQueryData(["document", "family-1", "document-1"], { ...document, linked_record_ids: ["rec-1", "rec-2"] });
    qc.setQueryData(["document", "family-1", "document-2"], { ...document, id: "document-2" });
    qc.setQueryData(["records", "family-1", "complete", "all"], [
      { id: "rec-1", member_id: "person-2", record_type: "condition", title: "Asthma", occurred_on: "2020-04-03" },
      { id: "rec-2", member_id: "person-2", record_type: "condition", title: "Asthma", occurred_on: null },
      // Another person's record, wrongly listed as linked, never becomes a chip.
      { id: "rec-9", member_id: "person-9", record_type: "condition", title: "Other" },
    ]);
    qc.setQueryData(["members", "family-1"], [{ id: "person-2", display_name: "Alex Morgan" }]);
    render(<QueryClientProvider client={qc}><ResolvedFlagFixture familyId="family-1" userId="user-1"><MemoryRouter initialEntries={["/documents/document-1"]}>
      <Routes><Route path="/documents/:documentId" element={<><DocumentPage /><Go to="/documents/document-2" /></>} /></Routes>
    </MemoryRouter></ResolvedFlagFixture></QueryClientProvider>);
  }

  it("disambiguates same-titled records and closes the dialog when the route changes", async () => {
    mountTwo();
    const dated = await screen.findByRole("button", { name: /^Asthma · .*2020 · Alex Morgan$/ });
    expect(screen.getByRole("button", { name: "Asthma · Date unknown · Alex Morgan" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Other/ })).toBeNull();
    fireEvent.click(dated);
    expect(screen.getByText("Detail for rec-1")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Go" }));
    await waitFor(() => expect(screen.queryByText("Detail for rec-1")).toBeNull());
  });

  it("lets a viewer read linked records, with no Delete or Share", async () => {
    access.writes = false;
    mountTwo();
    expect(await screen.findByRole("button", { name: "Asthma · Date unknown · Alex Morgan" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Delete/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /^Share/ })).toBeNull();
  });
});

// With automatic extraction off the document page still holds the one review section and the
// linked panels, and sends no extraction request (/extract, /lab-extract, /reparse).
describe("DocumentPage review with extraction off", () => {
  const panel = {
    id: "panel-2", member_id: "person-3", document_id: "document-1", panel_type: "custom", panel_name: "Partner bloods",
    collected_on: "2026-09-01", lab_name: null, notes: null,
    results: [{ id: "r1", analyte: "hba1c", value: 40, unit: "mmol/mol", flag: "normal" }],
  };
  function setup(version: number) {
    access.extraction = false;
    access.writes = true;
    const spies = {
      read: vi.spyOn(api, "getDocument").mockResolvedValue({ ...document, extraction_review_version: version }),
      update: vi.spyOn(api, "updateDocument"),
      panels: vi.spyOn(api, "listLabPanels").mockResolvedValue(historyPageOf([panel] as never)),
      updatePanel: vi.spyOn(api, "updateLabPanel").mockResolvedValue({ ...panel, panel_name: "Partner bloods edited" } as never),
      extract: vi.spyOn(api, "extractDocument"),
      labExtract: vi.spyOn(api, "labExtractDocument"),
      reparse: vi.spyOn(api, "reparseDocument"),
    };
    const queryClient = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity, retry: false } } });
    queryClient.setQueryData(["document", "family-1", "document-1"], { ...document, extraction_review_version: version });
    queryClient.setQueryData(["records", "family-1", "complete", "all"], []);
    queryClient.setQueryData(["members", "family-1"], [{ id: "person-2", display_name: "Bob" }, { id: "person-3", display_name: "Sam" }]);
    queryClient.setQueryData(["lab-catalog", "family-1"], { analytes: [{ key: "hba1c", label: "HbA1c", unit: "mmol/mol", category: "diabetes" }], panels: [{ key: "custom", label: "Custom / other", analytes: [] }] });
    const page = () => <QueryClientProvider client={queryClient}><ResolvedFlagFixture familyId="family-1" userId="user-1" flags={{ documents: true, labs: true, lab_extraction: false, imaging_viewer: true }}><MemoryRouter initialEntries={["/documents/document-1"]}>
      <Routes><Route path="/documents/:documentId" element={<DocumentPage />} /></Routes>
    </MemoryRouter></ResolvedFlagFixture></QueryClientProvider>;
    return { spies, page };
  }
  const noExtraction = (spies: ReturnType<typeof setup>["spies"]) => {
    expect(spies.extract).not.toHaveBeenCalled();
    expect(spies.labExtract).not.toHaveBeenCalled();
    expect(spies.reparse).not.toHaveBeenCalled();
  };
  afterEach(() => { access.extraction = true; access.writes = false; vi.restoreAllMocks(); });

  it("marks review complete, reopens it after a remount and edits a linked panel", async () => {
    const { spies, page } = setup(4);
    spies.update.mockResolvedValueOnce({ ...document, extraction_review_version: 4, extraction_reviewed_at: "2026-09-02T10:00:00Z", extraction_review_method: "explicit" });
    const view = render(page());
    const mark = await screen.findByRole("button", { name: "Mark review complete" });
    await waitFor(() => expect((mark as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(mark);
    await waitFor(() => expect(spies.update).toHaveBeenCalledWith("family-1", "document-1", { extraction_reviewed: true, review_version: 4 }));
    expect(await screen.findByText("Review marked complete")).toBeTruthy();

    view.unmount();
    spies.update.mockResolvedValueOnce({ ...document, extraction_review_version: 5, extraction_reviewed_at: null, extraction_review_method: null });
    render(page());
    fireEvent.click(await screen.findByRole("button", { name: "Reopen review" }));
    await waitFor(() => expect(spies.update).toHaveBeenLastCalledWith("family-1", "document-1", { extraction_reviewed: false }));

    fireEvent.click(await screen.findByRole("button", { name: "Edit saved panel: Partner bloods" }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(spies.updatePanel).toHaveBeenCalledWith("family-1", "panel-2", expect.objectContaining({ member_id: "person-3" })));
    expect(await screen.findByRole("button", { name: "Edit saved panel: Partner bloods edited" })).toBeTruthy();
    expect(spies.panels).toHaveBeenCalledWith("family-1", undefined, expect.anything());
    noExtraction(spies);
  });

  it("after a changed review, Refresh review re-reads metadata only and then reviews at the new version", async () => {
    const { spies, page } = setup(4);
    spies.update.mockRejectedValueOnce(new ApiError(409, "changed", { code: "document_review_changed" }));
    render(page());
    const mark = await screen.findByRole("button", { name: "Mark review complete" });
    await waitFor(() => expect((mark as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(mark);
    const refresh = await screen.findByRole("button", { name: "Refresh review" });
    spies.read.mockResolvedValue({ ...document, extraction_review_version: 6 });
    const reads = spies.read.mock.calls.length;
    fireEvent.click(refresh);
    await waitFor(() => expect(spies.read.mock.calls.length).toBe(reads + 1));
    spies.update.mockResolvedValueOnce({ ...document, extraction_review_version: 6, extraction_reviewed_at: "2026-09-02T10:00:00Z", extraction_review_method: "explicit" });
    await waitFor(() => expect((screen.getByRole("button", { name: "Mark review complete" }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole("button", { name: "Mark review complete" }));
    await waitFor(() => expect(spies.update).toHaveBeenLastCalledWith("family-1", "document-1", { extraction_reviewed: true, review_version: 6 }));
    noExtraction(spies);
  });
});
