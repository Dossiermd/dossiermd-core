import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { MAX_PIXELS, MAX_SIDE, openPdf, PdfReaderUnavailable } from "@/lib/pdfPages";
import { PdfPages } from "./PdfPages";

vi.mock("@/lib/pdfPages", async (original) => ({ ...await original<typeof import("@/lib/pdfPages")>(), openPdf: vi.fn() }));

type Seen = (entries: { isIntersecting: boolean }[]) => void;
let pages: Seen[];
const show = (index: number, isIntersecting = true) => act(async () => pages[index]([{ isIntersecting }]));

beforeEach(() => {
  pages = [];
  vi.stubGlobal("IntersectionObserver", class {
    constructor(seen: Seen) { pages.push(seen); }
    observe() {}
    disconnect() {}
  });
});
afterEach(() => { vi.unstubAllGlobals(); vi.clearAllMocks(); });

const file = new Blob(["%PDF-1.7"], { type: "application/pdf" });

function openTo({ width = 600, height = 800, render: draw = () => ({ promise: Promise.resolve(), cancel: vi.fn() }) } = {}) {
  const close = vi.fn();
  const cleanup = vi.fn();
  const getPage = vi.fn(async (n: number) => ({
    getViewport: ({ scale }: { scale: number }) => ({ width: width * scale, height: height * scale }),
    render: draw,
    getTextContent: async () => ({ items: [{ str: `Words on ${n}`, hasEOL: false }] }),
    cleanup,
  }));
  vi.mocked(openPdf).mockResolvedValue({ pdf: { numPages: 3, getPage }, close } as never);
  return { close, cleanup, getPage };
}

it("names every page, and paints one only when it comes near the screen", async () => {
  vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(300);
  const { cleanup, getPage } = openTo();
  render(<PdfPages title="letter.pdf" file={file} onFail={vi.fn()} />);
  expect(await screen.findByRole("group", { name: "letter.pdf" })).toBeTruthy();
  expect(screen.getAllByRole("img").map((page) => page.getAttribute("aria-label"))).toEqual(["Page 1 of 3", "Page 2 of 3", "Page 3 of 3"]);
  expect(getPage).not.toHaveBeenCalled();

  await show(1);
  expect(await screen.findByText("Words on 2")).toBeTruthy(); // for screen readers
  expect(getPage.mock.calls).toEqual([[2]]);
  const canvas = screen.getByRole<HTMLCanvasElement>("img", { name: "Page 2 of 3" });
  expect([canvas.width, canvas.height]).toEqual([300, 400]);

  await show(1, false);
  expect(canvas.width).toBe(0);
  expect(cleanup).toHaveBeenCalledTimes(1);
});

it("paints an enormous page within the pixel limit", async () => {
  vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(1000);
  openTo({ width: 10, height: 10_000 });
  render(<PdfPages title="scroll.pdf" file={file} onFail={vi.fn()} />);
  await screen.findByRole("group", { name: "scroll.pdf" });
  await show(0);
  await screen.findByText("Words on 1");
  const canvas = screen.getByRole<HTMLCanvasElement>("img", { name: "Page 1 of 3" });
  expect(canvas.width * canvas.height).toBeLessThanOrEqual(MAX_PIXELS);
  expect(canvas.height).toBeLessThanOrEqual(MAX_SIDE);
});

it("says which page failed, keeps the others, and takes it back when a later try works", async () => {
  const draw = vi.fn(() => ({ promise: Promise.resolve(), cancel: vi.fn() }));
  draw.mockImplementationOnce(() => ({ promise: Promise.reject(new Error("bad page")), cancel: vi.fn() }));
  openTo({ render: draw });
  render(<PdfPages title="letter.pdf" file={file} onFail={vi.fn()} />);
  await screen.findByRole("group", { name: "letter.pdf" });
  await show(0);
  expect(await screen.findByText("Page 1 of 3 can’t be shown here.")).toBeTruthy();
  expect(screen.getAllByRole("img")).toHaveLength(3);
  await show(0, false);
  await show(0);
  expect(await screen.findByText("Words on 1")).toBeTruthy();
  expect(screen.queryByText("Page 1 of 3 can’t be shown here.")).toBeNull();
});

it("reports a file that can't be opened", async () => {
  vi.mocked(openPdf).mockRejectedValue(new Error("password"));
  const onFail = vi.fn();
  render(<PdfPages title="locked.pdf" file={file} onFail={onFail} />);
  await waitFor(() => expect(onFail).toHaveBeenCalledTimes(1));
});

it("offers another try when the reader didn't load, without blaming the file", async () => {
  const onFail = vi.fn();
  openTo();
  vi.mocked(openPdf).mockRejectedValueOnce(new PdfReaderUnavailable());
  render(<PdfPages title="letter.pdf" file={file} onFail={onFail} />);
  fireEvent.click(await screen.findByRole("button", { name: "Try again" }));
  expect(await screen.findByRole("group", { name: "letter.pdf" })).toBeTruthy();
  expect(onFail).not.toHaveBeenCalled();
});

it("closes the file when the preview goes away", async () => {
  const { close } = openTo();
  const view = render(<PdfPages title="letter.pdf" file={file} onFail={vi.fn()} />);
  await screen.findByRole("group", { name: "letter.pdf" });
  view.unmount();
  expect(close).toHaveBeenCalledTimes(1);
});
