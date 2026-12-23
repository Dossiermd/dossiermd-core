import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { DicomSeriesViewer } from "./DicomSeriesViewer";
import { api, NetworkError } from "@/lib/api";
import { describeDicom, renderDicomToPng } from "@/lib/dicom";
import { UNSUPPORTED_PREVIEW_COPY } from "@/lib/fileSafety";
import type { DocumentCollectionDetail } from "@/lib/types";
import { cleanupFlagHarness, renderFlagHarness } from "@/test/featureFlagHarness";

// The rasteriser is exercised by lib/dicom's own tests; here only the viewer's handling of
// "fetched and decoded" vs "fetched, can't decode" vs "never fetched" matters.
vi.mock("@/lib/dicom", () => ({
  isViewableImageSlice: () => true,
  renderDicomToPng: vi.fn(async () => new Blob(["png"], { type: "image/png" })),
  describeDicom: vi.fn(async () => "JPEG 2000 (compressed)."),
}));

function slice(id: string) {
  return { id, filename: `${id}.dcm`, content_type: "application/dicom", scan_status: "clean" };
}

function collection(...ids: string[]) {
  return { id: "collection-1", documents: ids.map(slice) } as unknown as DocumentCollectionDetail;
}

/** A downloaded slice: the viewer only ever reads its bytes. */
function bytes(): Blob {
  return new Blob([new Uint8Array(128), "DICM"], { type: "application/dicom" });
}

function deferred<T>() {
  let resolve!: (v: T) => void;
  const promise = new Promise<T>((r) => (resolve = r));
  return { promise, resolve };
}

function renderViewer() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}><ResolvedFlagFixture familyId="family-1" userId="user-a">
      <DicomSeriesViewer
        familyId="family-1"
        collectionId="collection-1"
        name="CT head"
        trigger={<button type="button">Open series</button>}
      />
    </ResolvedFlagFixture></QueryClientProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Open series" }));
}

beforeEach(() => {
  vi.mocked(renderDicomToPng).mockReset();
  vi.mocked(renderDicomToPng).mockImplementation(async () => new Blob(["png"], { type: "image/png" }));
});

afterEach(() => {
  cleanupFlagHarness();
});

describe("DicomSeriesViewer loading a long study", () => {
  const ids = Array.from({ length: 300 }, (_, i) => `s${i + 1}`);
  const scrollTo = (index: number) => fireEvent.change(screen.getByRole("slider"), { target: { value: String(index) } });

  /** Downloads that wait to be answered, by slice id, with the signal each was given. */
  function heldDownloads() {
    const held = new Map<string, { signal: AbortSignal; land: () => Promise<void> }>();
    vi.spyOn(api, "getCollection").mockResolvedValue(collection(...ids));
    vi.spyOn(api, "downloadDocument").mockImplementation((_f, id, signal) => new Promise((resolve, reject) => {
      signal!.addEventListener("abort", () => reject(signal!.reason));
      held.set(id, { signal: signal!, land: async () => { await act(async () => resolve(bytes())); } });
    }));
    return held;
  }

  it("loads a few slices at a time, ahead of the scroll direction", async () => {
    const held = heldDownloads();
    renderViewer();
    await waitFor(() => expect([...held.keys()]).toEqual(["s1", "s2", "s3"]));
    await held.get("s2")!.land();
    await waitFor(() => expect([...held.keys()]).toEqual(["s1", "s2", "s3", "s4"]));

    scrollTo(100);
    await waitFor(() => expect([...held.keys()].slice(4)).toEqual(["s101", "s102", "s103"]));
    // Scrolling back turns the loading round.
    scrollTo(50);
    await waitFor(() => expect([...held.keys()].slice(7)).toEqual(["s51", "s50", "s49"]));
  });

  it("cancels slices scrolled past, and never reports them as failed", async () => {
    const held = heldDownloads();
    renderViewer();
    await waitFor(() => expect(held.size).toBe(3));
    const first = held.get("s1")!;
    scrollTo(100);
    expect(first.signal.aborted).toBe(true);
    scrollTo(0);
    await waitFor(() => expect(held.get("s1")).not.toBe(first));
    expect(screen.queryByText(/couldn.t load this slice/i)).toBeNull();
    await held.get("s1")!.land();
    expect(await screen.findByRole("img", { name: "s1.dcm" })).toBeTruthy();
  });

  it("loads a slice that failed ahead of time once the person scrolls to it", async () => {
    vi.spyOn(api, "getCollection").mockResolvedValue(collection("s1", "s2"));
    const again = deferred<Blob>();
    let online = false;
    vi.spyOn(api, "downloadDocument").mockImplementation(async (_f, id) => {
      if (id === "s1") return bytes();
      if (!online) throw new NetworkError();
      return again.promise;
    });
    renderViewer();
    await screen.findByRole("img", { name: "s1.dcm" });
    online = true;
    scrollTo(1);
    expect(screen.queryByText(/couldn.t load this slice/i)).toBeNull();
    again.resolve(bytes());
    expect(await screen.findByRole("img", { name: "s2.dcm" })).toBeTruthy();
  });

  it("drops a second try of a slice whose first drawing gets stuck", async () => {
    const held = heldDownloads();
    let stick!: () => void;
    vi.mocked(renderDicomToPng).mockImplementationOnce(() => new Promise((_, reject) => { stick = () => reject(new Error("too long")); }));
    renderViewer();
    await waitFor(() => expect(held.has("s2")).toBe(true));
    await held.get("s2")!.land();
    await waitFor(() => expect(renderDicomToPng).toHaveBeenCalledTimes(1));
    scrollTo(100);
    held.clear();
    scrollTo(1);
    await waitFor(() => expect(held.has("s2")).toBe(true));
    await act(async () => stick());
    expect(held.get("s2")!.signal.aborted).toBe(true);
    expect(screen.getByText(UNSUPPORTED_PREVIEW_COPY, { exact: false })).toBeTruthy();
  });

  it("never draws a stuck slice again, even one scrolled past", async () => {
    const held = heldDownloads();
    let stick!: () => void;
    vi.mocked(renderDicomToPng).mockImplementationOnce(() => new Promise((_, reject) => { stick = () => reject(new Error("too long")); }));
    renderViewer();
    await waitFor(() => expect(held.has("s2")).toBe(true));
    await held.get("s2")!.land();
    await waitFor(() => expect(renderDicomToPng).toHaveBeenCalledTimes(1));
    scrollTo(100);
    await act(async () => stick());
    for (let i = 101; i < 160; i++) { // past the image limit, which must not forget it
      scrollTo(i);
      await waitFor(() => expect(held.has(`s${i + 1}`)).toBe(true));
      await held.get(`s${i + 1}`)!.land();
    }
    held.clear();
    scrollTo(1);
    await waitFor(() => expect(held.has("s3")).toBe(true));
    expect(held.has("s2")).toBe(false);
    expect(screen.getByText(UNSUPPORTED_PREVIEW_COPY, { exact: false })).toBeTruthy();
  });

  it("keeps a bounded number of images and releases the rest", async () => {
    vi.spyOn(api, "getCollection").mockResolvedValue(collection(...ids));
    vi.spyOn(api, "downloadDocument").mockImplementation(async () => bytes());
    let made = 0;
    const live = new Set<string>();
    vi.spyOn(URL, "createObjectURL").mockImplementation(() => { const url = `blob:slice-${++made}`; live.add(url); return url; });
    vi.spyOn(URL, "revokeObjectURL").mockImplementation((url) => { live.delete(url); });
    renderViewer();
    for (let i = 0; i < 100; i += 5) {
      await screen.findByRole("img", { name: `s${i + 1}.dcm` });
      scrollTo(i + 5);
    }
    const shown = await screen.findByRole("img", { name: "s101.dcm" });
    await waitFor(() => expect(made).toBeGreaterThan(100));
    await waitFor(() => expect(live.size).toBeLessThanOrEqual(40));
    expect(live.has(shown.getAttribute("src")!)).toBe(true);
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    await waitFor(() => expect(live.size).toBe(0));
  });
});

describe("DicomSeriesViewer on a degraded network", () => {
  it("opens and renders a slice during a same-scope flag error", async () => {
    const flags = vi.spyOn(api, "featureFlags").mockResolvedValue({ documents: true, imaging_viewer: true });
    vi.spyOn(api, "getCollection").mockResolvedValue(collection("s1"));
    const download = vi.spyOn(api, "downloadDocument").mockResolvedValue(bytes());
    const h = renderFlagHarness(<DicomSeriesViewer familyId="family-a" collectionId="collection-1" name="CT head"
      trigger={<button>Open series</button>} />);
    await waitFor(() => expect(h.client.getQueriesData({ queryKey: ["feature-flags"] })[0][1]).toEqual({ documents: true, imaging_viewer: true }));
    flags.mockRejectedValue(new Error("unreachable"));
    await act(async () => { await h.client.invalidateQueries({ queryKey: ["feature-flags"] }); });
    await screen.findByText("Couldn't check whether this page is available. Try again.");
    fireEvent.click(screen.getByRole("button", { name: "Open series" }));
    expect(await screen.findByRole("img", { name: "s1.dcm" })).toBeTruthy();
    expect(download).toHaveBeenCalledTimes(1);
    expect(download.mock.calls[0][2]!.aborted).toBe(false);
    expect(screen.queryByText(/Availability check failed|Read superseded/)).toBeNull();
  });

  it("uses custom slice names in the caption and image description", async () => {
    const detail = collection("s1");
    detail.documents[0].display_name = "Left knee scan";
    vi.spyOn(api, "getCollection").mockResolvedValue(detail);
    vi.spyOn(api, "downloadDocument").mockResolvedValue(bytes());
    renderViewer();
    expect(await screen.findByRole("img", { name: "Left knee scan" })).toBeTruthy();
    expect(screen.getByText("Left knee scan")).toBeTruthy();
    expect(detail.documents[0].filename).toBe("s1.dcm");
  });

  it("a slice that failed to download is not reported as unsupported DICOM", async () => {
    vi.spyOn(api, "getCollection").mockResolvedValue(collection("s1"));
    const download = vi
      .spyOn(api, "downloadDocument")
      .mockRejectedValueOnce(new NetworkError())
      .mockResolvedValueOnce(bytes());
    renderViewer();

    expect(await screen.findByText(/couldn.t load this slice/i)).toBeTruthy();
    expect(screen.queryByText(/unsupported dicom/i)).toBeNull();
    expect(screen.queryByText(/can.t be previewed/i)).toBeNull();
    // A failure is not cached: nothing re-fetches on its own, but Try again does.
    expect(download).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole("button", { name: /try again/i }));

    expect(await screen.findByRole("img", { name: "s1.dcm" })).toBeTruthy();
    expect(download).toHaveBeenCalledTimes(2);
  });

  it("a slice that downloaded but can't be decoded still says so", async () => {
    vi.spyOn(api, "getCollection").mockResolvedValue(collection("s1"));
    vi.spyOn(api, "downloadDocument").mockResolvedValue(bytes());
    vi.mocked(renderDicomToPng).mockResolvedValue(null);
    renderViewer();

    expect(await screen.findByText(/can.t be previewed in the browser/i)).toBeTruthy();
    expect(screen.getByText(/JPEG 2000/)).toBeTruthy();
    expect(screen.queryByText(/couldn.t load this slice/i)).toBeNull();
  });

  it("a slice whose drawing got stuck is unsupported and is never drawn again", async () => {
    vi.spyOn(api, "getCollection").mockResolvedValue(collection("s1", "s2"));
    vi.spyOn(api, "downloadDocument").mockImplementation(async () => bytes());
    vi.mocked(renderDicomToPng).mockRejectedValueOnce(new Error("too long"));
    vi.mocked(describeDicom).mockClear();
    renderViewer();
    expect(await screen.findByText(UNSUPPORTED_PREVIEW_COPY, { exact: false })).toBeTruthy();
    await waitFor(() => expect(renderDicomToPng).toHaveBeenCalledTimes(2));
    fireEvent.change(screen.getByRole("slider"), { target: { value: "1" } });
    fireEvent.change(screen.getByRole("slider"), { target: { value: "0" } });
    expect(await screen.findByText(UNSUPPORTED_PREVIEW_COPY, { exact: false })).toBeTruthy();
    expect(renderDicomToPng).toHaveBeenCalledTimes(2);
    expect(describeDicom).not.toHaveBeenCalled();
  });

  it("a collection that failed to load is not called empty", async () => {
    const read = vi
      .spyOn(api, "getCollection")
      .mockRejectedValueOnce(new NetworkError())
      .mockResolvedValueOnce(collection("s1"));
    vi.spyOn(api, "downloadDocument").mockResolvedValue(bytes());
    renderViewer();

    expect(await screen.findByText(/couldn.t load this collection/i)).toBeTruthy();
    expect(screen.queryByText(/this collection is empty/i)).toBeNull();
    expect(screen.queryByText(/0 images/)).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: /try again/i }));

    expect(await screen.findByRole("img", { name: "s1.dcm" })).toBeTruthy();
    expect(read).toHaveBeenCalledTimes(2);
  });

  it("a neighbour slice finishing first does not strand the current one on a spinner", async () => {
    vi.spyOn(api, "getCollection").mockResolvedValue(collection("s1", "s2"));
    const first = deferred<Blob>();
    const second = deferred<Blob>();
    vi.spyOn(api, "downloadDocument").mockImplementation(async (_f, id) =>
      id === "s1" ? first.promise : second.promise,
    );
    renderViewer();

    await waitFor(() => expect(api.downloadDocument).toHaveBeenCalledTimes(2));
    // The neighbour lands first and re-renders the viewer; the slice on screen lands after.
    second.resolve(bytes());
    await waitFor(() => expect(renderDicomToPng).toHaveBeenCalledTimes(1));
    first.resolve(bytes());

    expect(await screen.findByRole("img", { name: "s1.dcm" })).toBeTruthy();
  });
});

it.each(["svg", "html"])("sliceDownloadUsesByteDecision: %s", async (suffix) => {
  const id = "00000000-0000-0000-0000-000000000024";
  const detail = collection(id);
  detail.documents[0].filename = `result.${suffix}`;
  const raw = new Blob(["<svg onload=\"alert('FS_EXEC')\"></svg>"], { type: "application/dicom" });
  vi.spyOn(api, "getCollection").mockResolvedValue(detail);
  vi.spyOn(api, "downloadDocument").mockResolvedValue(raw);
  vi.mocked(renderDicomToPng).mockResolvedValue(null);
  const url = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:save");
  const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  renderViewer();
  fireEvent.click(await screen.findByRole("button", { name: "Download slice" }));
  await waitFor(() => expect(click).toHaveBeenCalledOnce());
  expect((click.mock.contexts[0] as HTMLAnchorElement).download).toBe(`${id}.bin`);
  expect((url.mock.calls[0][0] as Blob).type).toBe("application/octet-stream");
  expect(await (url.mock.calls[0][0] as Blob).text()).toBe(await raw.text());
  expect(renderDicomToPng).not.toHaveBeenCalled();
});
