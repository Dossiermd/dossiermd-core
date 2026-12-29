import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { CollectionPage } from "./CollectionPage";
import { api, ApiError, NetworkError } from "@/lib/api";
import { RouteFocusScope } from "@/test/RouteFocusScope";

vi.mock("@/providers/UnitProvider", async original => ({
  ...await original<typeof import("@/providers/UnitProvider")>(),
  useUnit: () => ({ activeUnit: { id: "family-1" } }),
}));
// imaging_viewer on, so the slice thumbnails render.
vi.mock("@/components/CornerstoneViewer", () => ({ CornerstoneViewer: () => null }));
vi.mock("@/components/DicomSeriesViewer", () => ({ DicomSeriesViewer: () => null }));
vi.mock("@/components/ShareLinkDialog", () => ({ ShareLinkDialog: () => null }));
vi.mock("@/components/DocumentRow", () => ({ DocumentRow: () => null }));
// The rasteriser is not under test: "ok.dcm" renders, "blank.dcm" legitimately has no preview.
vi.mock("@/lib/dicom", () => ({
  isViewableImageSlice: () => true,
  renderDicomToPng: vi.fn(async (buf: ArrayBuffer) =>
    new TextDecoder().decode(buf).endsWith("DICMok") ? new Blob(["png"], { type: "image/png" }) : null,
  ),
}));

// Thumbnails are byte-checked before decoding, so slice bytes carry the DICOM preamble.
function dicomBytes(body: string) {
  return new Blob([new Uint8Array(128), "DICM", body], { type: "application/dicom" });
}

function slice(id: string, filename: string) {
  return {
    id,
    member_id: "person-1",
    collection_id: "col-1",
    filename,
    display_name: null as string | null,
    content_type: "application/dicom",
    size_bytes: 10,
    document_type: "imaging",
    document_date: null,
    exclude_from_processing: false,
    parse_status: "none",
    extracted_count: 0,
    created_at: "2026-09-01T00:00:00Z",
    linked_record_ids: [],
    tags: [],
    scan_status: "clean" as string | null,
  };
}

function collection(documents: ReturnType<typeof slice>[] = []) {
  return {
    id: "col-1",
    member_id: "person-1",
    name: "Chest CT",
    document_type: "imaging",
    collection_date: "2026-09-01",
    document_count: documents.length,
    size_bytes: 0,
    created_at: "2026-09-01T00:00:00Z",
    linked_record_ids: [],
    documents,
  };
}

function renderPage(qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })) {
  qc.setQueryData(["members", "family-1"], []);
  render(
    <QueryClientProvider client={qc}><ResolvedFlagFixture familyId="family-1" userId="user-a">
      <MemoryRouter initialEntries={["/collections/col-1"]}>
        <RouteFocusScope>
        <Routes>
          <Route path="/collections/:collectionId" element={<CollectionPage />} />
        </Routes>
        </RouteFocusScope>
      </MemoryRouter>
    </ResolvedFlagFixture></QueryClientProvider>,
  );
  return qc;
}

describe("CollectionPage when a read fails", () => {
  it("registers its only h1 as the route focus target", async () => {
    vi.spyOn(api, "getCollection").mockResolvedValue(collection() as never);
    renderPage();
    const heading = await screen.findByRole("heading", { name: "Chest CT", level: 1 });
    expect(screen.getAllByRole("heading", { level: 1 })).toEqual([heading]);
    fireEvent.click(screen.getByRole("button", { name: "Focus page heading" }));
    await waitFor(() => expect(document.activeElement).toBe(heading));
  });
  it("keeps its heading during same-scope revalidation and unregisters it when documents turn off", async () => {
    vi.spyOn(api, "getCollection").mockResolvedValue(collection() as never);
    let resolve!: (flags: Record<string, boolean>) => void;
    vi.spyOn(api, "featureFlags").mockImplementation(() => new Promise(done => { resolve = done; }));
    const qc = renderPage();
    const heading = await screen.findByRole("heading", { name: "Chest CT", level: 1 });
    act(() => { void qc.invalidateQueries({ queryKey: ["feature-flags"] }); });
    await waitFor(() => expect(resolve).toBeDefined());
    expect(screen.getAllByRole("heading", { level: 1 })).toEqual([heading]);
    fireEvent.click(screen.getByRole("button", { name: "Focus page heading" }));
    await waitFor(() => expect(document.activeElement).toBe(heading));

    await act(async () => resolve({ documents: false }));
    const fallback = await screen.findByRole("heading", { name: "Health record", level: 1 });
    expect(screen.queryByRole("heading", { name: "Chest CT" })).toBeNull();
    expect(screen.getAllByRole("heading", { level: 1 })).toEqual([fallback]);
    fireEvent.click(screen.getByRole("button", { name: "Focus page heading" }));
    await waitFor(() => expect(document.activeElement).toBe(fallback));
    expect(heading.isConnected).toBe(false);
  });
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("uses a custom slice name for the thumbnail's title and description", async () => {
    vi.spyOn(api, "getCollection").mockResolvedValue(
      collection([{ ...slice("s1", "original.dcm"), display_name: "Left knee scan" }]) as never,
    );
    vi.spyOn(api, "downloadDocument").mockResolvedValue(dicomBytes("ok"));
    renderPage();
    const image = await screen.findByRole("img", { name: "Left knee scan" });
    expect(image.closest("button")?.title).toBe("Left knee scan");
  });

  it("aFailedCollectionReadIsNotCouldntBeFound", async () => {
    const read = vi
      .spyOn(api, "getCollection")
      .mockRejectedValueOnce(new NetworkError())
      .mockResolvedValueOnce(collection() as never);
    renderPage();

    expect(await screen.findByText(/couldn.t load this collection/i)).toBeTruthy();
    expect(screen.queryByText(/couldn't be found/i)).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: /try again/i }));

    expect(await screen.findByRole("heading", { name: "Chest CT" })).toBeTruthy();
    expect(read).toHaveBeenCalledTimes(2);
  });

  it("only404IsNotFound", async () => {
    vi.spyOn(api, "getCollection").mockRejectedValue(new ApiError(404, "collection not found"));
    renderPage();

    expect(await screen.findByText(/couldn't be found/i)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /try again/i })).toBeNull();
  });

  it("aCachedCollectionWhoseRefetchFailsKeepsRendering", async () => {
    vi.spyOn(api, "getCollection").mockRejectedValue(new NetworkError());
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    qc.setQueryData(["collection", "family-1", "col-1"], collection());
    renderPage(qc);

    // The page mounts over stale cache, so the read re-runs and fails.
    await waitFor(() => expect(qc.getQueryState(["collection", "family-1", "col-1"])?.status).toBe("error"));
    expect(screen.getByRole("heading", { name: "Chest CT" })).toBeTruthy();
    expect(screen.queryByText(/couldn't be found/i)).toBeNull();
  });

  it("aFailedThumbnailIsNotNoPreview", async () => {
    vi.spyOn(api, "getCollection").mockResolvedValue(
      collection([slice("s1", "ok.dcm"), slice("s2", "gone.dcm"), slice("s3", "blank.dcm")]) as never,
    );
    vi.spyOn(api, "downloadDocument").mockImplementation(async (_f, id) => {
      if (id === "s2") throw new NetworkError();
      return dicomBytes(id === "s1" ? "ok" : "blank");
    });
    renderPage();

    // Said on screen AND in the button's accessible name (its aria-label replaces the content).
    const failed = await screen.findByRole("button", { name: "Slice 2 of 3, couldn't load" });
    expect(failed.textContent).toMatch(/couldn.t load/i);
    // The slice that rendered is an image; the one with no preview is NOT "couldn't load".
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Slice 1 of 3" }).querySelector("img")).toBeTruthy(),
    );
    const blank = screen.getByRole("button", { name: "Slice 3 of 3" });
    await waitFor(() => expect(blank.querySelector('[role="status"]')).toBeNull());
    expect(blank.querySelector("svg")).toBeTruthy();
    expect(blank.textContent).not.toMatch(/couldn.t load/i);
  });
});

describe("CollectionPage for a filed email", () => {
  afterEach(() => vi.restoreAllMocks());

  it("lists its files without fetching them as scan slices", async () => {
    const doc = (id: string, filename: string, content_type: string) => ({
      ...slice(id, filename), content_type, document_type: "email",
    });
    vi.spyOn(api, "getCollection").mockResolvedValue({
      ...collection([doc("e1", "message.eml", "message/rfc822"), doc("e2", "letter.pdf", "application/pdf")]),
      name: "Forwarded email · 15 Oct 2026",
      document_type: "email",
    } as never);
    const download = vi.spyOn(api, "downloadDocument").mockResolvedValue(new Blob(["x"]));
    renderPage();

    expect(await screen.findByText("Files in this collection")).toBeTruthy();
    expect(screen.queryByText("Images in this study")).toBeNull();
    expect(screen.getByText(/2 files/)).toBeTruthy();
    expect(screen.queryByText(/isn't included in your plan/)).toBeNull();
    expect(screen.queryByRole("button", { name: /^slice /i })).toBeNull();
    expect(download).not.toHaveBeenCalled();
  });
});

// A study's linked records open their own canonical detail, for every role.
vi.mock("@/components/RecordDetailDialog", () => ({
  RecordDetailDialog: ({ record }: { record: { id: string; title: string } | null }) =>
    record ? <p>Detail for {record.id}</p> : null,
}));

describe("CollectionPage linked records", () => {
  afterEach(() => vi.restoreAllMocks());

  it("lists the study's same-person linked records and opens the one picked", async () => {
    vi.spyOn(api, "getCollection").mockResolvedValue({
      ...collection(),
      linked_record_ids: ["rec-1"],
    } as never);
    vi.spyOn(api, "listRecords").mockResolvedValue([
      { id: "rec-1", member_id: "person-1", record_type: "condition", title: "Asthma" },
      // A careless server's other-person row never becomes a link here.
      { id: "rec-2", member_id: "person-9", record_type: "condition", title: "Other" },
    ] as never);
    renderPage();
    const chip = await screen.findByRole("button", { name: "Asthma · Unknown person" });
    expect(screen.queryByRole("button", { name: /Other/ })).toBeNull();
    expect(vi.mocked(api.listRecords).mock.calls[0][1]).toMatchObject({ member_id: "person-1" });
    fireEvent.click(chip);
    expect(screen.getByText("Detail for rec-1")).toBeTruthy();
  });
});
