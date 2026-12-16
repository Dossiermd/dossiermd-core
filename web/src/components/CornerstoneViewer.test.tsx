import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { CornerstoneViewer } from "./CornerstoneViewer";
import { api, LOCAL_PHI_CLEARED_EVENT, NetworkError, sessionEpoch } from "@/lib/api";
import type { DocumentCollectionDetail } from "@/lib/types";
import { cleanupFlagHarness, deferred, renderFlagHarness } from "@/test/featureFlagHarness";

// Cornerstone3D is WASM + web workers and never runs in jsdom. These tests stop before a
// viewport is built — they are about what the dialog says when the bytes or the engine
// never arrive.
const engine = vi.hoisted(() => ({
  coreInit: vi.fn(async () => {}), addFile: vi.fn((_blob: Blob) => "dicomfile:0"),
  purgeFiles: vi.fn(), purgeDataSets: vi.fn(), purgeCache: vi.fn(),
}));
vi.mock("@cornerstonejs/core", () => ({
  init: () => engine.coreInit(),
  cache: { purgeCache: () => engine.purgeCache() },
  RenderingEngine: class {},
  Enums: {},
}));
vi.mock("@cornerstonejs/tools", () => ({
  init: async () => {},
  addTool: () => {},
  ToolGroupManager: {},
  WindowLevelTool: {},
  ZoomTool: {},
  PanTool: {},
  StackScrollTool: {},
  Enums: {},
}));
vi.mock("@cornerstonejs/dicom-image-loader", () => ({
  default: { init: () => {}, wadouri: {
    fileManager: { add: (blob: Blob) => engine.addFile(blob), purge: () => engine.purgeFiles() },
    dataSetCacheManager: { purge: () => engine.purgeDataSets() },
  } },
}));

function renderViewer(
  target: { collectionId?: string; documentId?: string },
  Viewer: typeof CornerstoneViewer = CornerstoneViewer,
  Fixture: typeof ResolvedFlagFixture = ResolvedFlagFixture,
) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}><Fixture familyId="family-1" userId="user-a">
      <Viewer
        familyId="family-1"
        {...target}
        name="CT head"
        trigger={<button type="button">Advanced</button>}
      />
    </Fixture></QueryClientProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Advanced" }));
}

const never = () => new Promise<never>(() => {});

afterEach(() => {
  cleanupFlagHarness();
});

describe("CornerstoneViewer on a degraded network", () => {
  it("continues slice downloads when the same-scope flag recheck fails mid-load", async () => {
    const flags = vi.spyOn(api, "featureFlags").mockResolvedValue({ documents: true, imaging_viewer: true });
    vi.spyOn(api, "getCollection").mockResolvedValue({ id: "study", documents: [
      { id: "slice-1", filename: "first.dcm" }, { id: "slice-2", filename: "second.dcm" },
    ] } as DocumentCollectionDetail);
    // Each slice's verdict is re-read and its bytes checked before decoding.
    vi.spyOn(api, "getDocument").mockImplementation(async (_family, id) =>
      ({ id, filename: `${id}.dcm`, content_type: "application/dicom", scan_status: "clean" }) as never);
    const first = deferred<Blob>();
    const download = vi.spyOn(api, "downloadDocument").mockReturnValueOnce(first.promise).mockImplementation(never);
    const h = renderFlagHarness(<CornerstoneViewer familyId="family-a" collectionId="study" name="CT head"
      trigger={<button>Advanced</button>} />);
    fireEvent.click(screen.getByRole("button", { name: "Advanced" }));
    await waitFor(() => expect(download).toHaveBeenCalledTimes(1));
    const signal = download.mock.calls[0][2]!;
    flags.mockRejectedValue(new Error("unreachable"));
    await act(async () => { await h.client.invalidateQueries({ queryKey: ["feature-flags"] }); });
    expect(signal.aborted).toBe(false);
    await act(async () => first.resolve(new Blob([new Uint8Array(128), "DICM", "synthetic slice"])));
    await waitFor(() => expect(download).toHaveBeenCalledTimes(2));
    expect(download.mock.calls[1][2]!.aborted).toBe(false);
    expect(screen.queryByText(/Availability check failed|Read superseded/)).toBeNull();
    expect(await screen.findByText(/loading slice 1 of 2/i)).toBeTruthy();
  });

  it("a slice download that failed offers Try again", async () => {
    vi.spyOn(api, "getDocument").mockResolvedValue({id: "document-1", filename: "scan.dcm", content_type: "application/dicom", scan_status: "clean"} as never);
    const download = vi
      .spyOn(api, "downloadDocument")
      .mockRejectedValueOnce(new NetworkError())
      .mockImplementation(never);
    renderViewer({ documentId: "document-1" });

    expect(await screen.findByText(/can't reach dossiermd/i)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /try again/i }));

    await waitFor(() => expect(download).toHaveBeenCalledTimes(2));
    expect(await screen.findByText(/loading slice 0 of 1/i)).toBeTruthy();
  });

  it("a collection read that failed is not an endless 'Preparing viewer…'", async () => {
    const read = vi
      .spyOn(api, "getCollection")
      .mockRejectedValueOnce(new NetworkError())
      .mockImplementation(never);
    renderViewer({ collectionId: "collection-1" });

    expect(await screen.findByText(/couldn.t load this study/i)).toBeTruthy();
    expect(screen.queryByText(/preparing viewer/i)).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: /try again/i }));
    await waitFor(() => expect(read).toHaveBeenCalledTimes(2));
  });

  it("a study with no images says so without offering a retry that can't help", async () => {
    vi.spyOn(api, "getCollection").mockResolvedValue({
      id: "collection-1",
      documents: [],
    } as unknown as DocumentCollectionDetail);
    renderViewer({ collectionId: "collection-1" });

    expect(await screen.findByText(/no images to display/i)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /try again/i })).toBeNull();
  });

  it("an engine that failed to load can be retried", async () => {
    // The engine is initialised once per page load (a module-level promise), so this test takes
    // a fresh copy of the module to meet a cold engine wherever it runs in the file.
    vi.resetModules();
    const { CornerstoneViewer: ColdViewer } = await import("./CornerstoneViewer");
    const { api: coldApi } = await import("@/lib/api");
    const { ResolvedFlagFixture: ColdFixture } = await import("@/test/ResolvedFlagFixture");
    engine.coreInit.mockRejectedValueOnce(
      new TypeError("Failed to fetch dynamically imported module"),
    );
    vi.spyOn(coldApi, "getDocument").mockResolvedValue({id: "document-1", filename: "scan.dcm", content_type: "application/dicom", scan_status: "clean"} as never);
    vi.spyOn(coldApi, "downloadDocument").mockImplementation(never);
    renderViewer({ documentId: "document-1" }, ColdViewer, ColdFixture);

    await screen.findByText(/failed to fetch dynamically imported module/i);
    fireEvent.click(screen.getByRole("button", { name: /try again/i }));

    // A cached rejection would answer the retry without trying again.
    await waitFor(() => expect(engine.coreInit).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(coldApi.downloadDocument).toHaveBeenCalledTimes(1));
  });
});

describe("CornerstoneViewer file-scan and feature gates", () => {
  // Earlier cases register slices; these assert that nothing reaches the loader.
  beforeEach(() => engine.addFile.mockClear());

  it.each(["pending", "blocked"])("a %s file is never downloaded and says File unavailable", async (scan_status) => {
    vi.spyOn(api, "getDocument").mockResolvedValue(
      { id: "document-1", filename: "scan.dcm", content_type: "application/dicom", scan_status } as never);
    const download = vi.spyOn(api, "downloadDocument").mockImplementation(never);
    renderViewer({ documentId: "document-1" });

    expect(await screen.findByText("File unavailable")).toBeTruthy();
    expect(download).not.toHaveBeenCalled();
    expect(engine.addFile).not.toHaveBeenCalled();
  });

  it("the documents flag turning off while getDocument is in flight downloads and renders nothing", async () => {
    vi.spyOn(api, "featureFlags").mockResolvedValue({ documents: true, imaging_viewer: true });
    const pending = deferred<never>();
    const read = vi.spyOn(api, "getDocument").mockReturnValue(pending.promise);
    const download = vi.spyOn(api, "downloadDocument").mockResolvedValue(
      new Blob([new Uint8Array(128), "DICM", "synthetic slice"]));
    const h = renderFlagHarness(<CornerstoneViewer familyId="family-a" documentId="document-1" name="CT head"
      trigger={<button>Advanced</button>} />);
    fireEvent.click(screen.getByRole("button", { name: "Advanced" }));
    await waitFor(() => expect(read).toHaveBeenCalledTimes(1));
    const signal = read.mock.calls[0][2]!;

    act(() => h.client.setQueryData(["feature-flags", "user-a", sessionEpoch(), "family-a"],
      { documents: false, imaging_viewer: true }));
    expect(signal.aborted).toBe(true);
    await act(async () => pending.resolve(
      { id: "document-1", filename: "scan.dcm", content_type: "application/dicom", scan_status: "clean" } as never));

    expect(download).not.toHaveBeenCalled();
    expect(engine.addFile).not.toHaveBeenCalled();
    expect(screen.queryByText(/loading slice|file unavailable/i)).toBeNull();
  });
});

describe("CornerstoneViewer leaves no decrypted slices behind", () => {
  beforeEach(() => {
    for (const f of [engine.addFile, engine.purgeFiles, engine.purgeDataSets, engine.purgeCache]) f.mockClear();
    vi.spyOn(api, "getDocument").mockResolvedValue(
      { id: "document-1", filename: "scan.dcm", content_type: "application/dicom", scan_status: "clean" } as never);
    vi.spyOn(api, "downloadDocument").mockResolvedValue(new Blob([new Uint8Array(128), "DICM", "synthetic slice"]));
  });
  const purged = () => [engine.purgeFiles, engine.purgeDataSets, engine.purgeCache].every((f) => f.mock.calls.length > 0);

  it("purges the loader's files, datasets and image cache when the viewer closes", async () => {
    renderViewer({ documentId: "document-1" });
    await waitFor(() => expect(engine.addFile).toHaveBeenCalledTimes(1));
    expect(purged()).toBe(false);
    cleanup();
    expect(purged()).toBe(true);
  });

  it("purges them at a session boundary", async () => {
    renderViewer({ documentId: "document-1" });
    await waitFor(() => expect(engine.addFile).toHaveBeenCalledTimes(1));
    window.dispatchEvent(new Event(LOCAL_PHI_CLEARED_EVENT));
    expect(purged()).toBe(true);
  });
});
