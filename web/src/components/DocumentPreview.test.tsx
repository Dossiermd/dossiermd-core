import userEvent from "@testing-library/user-event";
import { act, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { DocumentPreview } from "./DocumentPreview";
import { ApiError } from "@/lib/api";
import { toast, Toaster } from "sonner";
import { UNSUPPORTED_PREVIEW_COPY } from "@/lib/fileSafety";
import type { DocumentMeta } from "@/lib/types";

vi.mock("@/lib/pdfPages", async (original) => ({
  ...await original<typeof import("@/lib/pdfPages")>(),
  openPdf: async () => { throw new Error("not a readable PDF"); },
}));
const download = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/api")>(),
  api: {downloadDocument: download},
}));
const doc = {id: "doc", filename: "letter.pdf", content_type: "application/pdf", scan_status: "clean"} as DocumentMeta;
beforeEach(() => {download.mockReset(); toast.dismiss(); vi.spyOn(toast, "error").mockClear();});
afterEach(() => vi.restoreAllMocks());

function jpegDicom(): Blob {
  const u16 = (n: number) => new Uint8Array([n & 0xff, (n >>> 8) & 0xff]);
  const u32 = (n: number) => new Uint8Array([n & 0xff, (n >>> 8) & 0xff, (n >>> 16) & 0xff, (n >>> 24) & 0xff]);
  const element = (group: number, number: number, vr: string, value: Uint8Array) => {
    const header = new Uint8Array(8 + value.length);
    header.set(u16(group), 0); header.set(u16(number), 2);
    header.set(new TextEncoder().encode(vr), 4); header.set(u16(value.length), 6); header.set(value, 8);
    return header;
  };
  const join = (...parts: Uint8Array[]) => {
    const bytes = new Uint8Array(parts.reduce((sum, part) => sum + part.length, 0));
    let offset = 0;
    for (const part of parts) { bytes.set(part, offset); offset += part.length; }
    return bytes;
  };
  const preamble = new Uint8Array(132);
  preamble.set(new TextEncoder().encode("DICM"), 128);
  const item = (tag: number, bytes: Uint8Array) => join(u16(0xfffe), u16(tag), u32(bytes.length), bytes);
  // SOI, a 1×1 baseline frame header matching the DICOM Rows × Columns below, EOI (+ even pad).
  const jpeg = new Uint8Array([0xff, 0xd8, 0xff, 0xc0, 0, 11, 8, 0, 1, 0, 1, 1, 1, 0x11, 0, 0xff, 0xd9, 0]);
  // A one-entry Basic Offset Table (frame 0 at fragment offset 0): `renderDicomToPng` reads the
  // frame through it, the way production renders an encapsulated JPEG slice.
  const fragments = join(item(0xe000, u32(0)), item(0xe000, jpeg), u16(0xfffe), u16(0xe0dd), u32(0));
  const pixelHeader = join(u16(0x7fe0), u16(0x0010), new TextEncoder().encode("OB"), new Uint8Array(2), new Uint8Array([0xff, 0xff, 0xff, 0xff]));
  const bytes = join(
    preamble,
    element(0x0002, 0x0010, "UI", new TextEncoder().encode("1.2.840.10008.1.2.4.50\0")),
    element(0x0028, 0x0010, "US", u16(1)),
    element(0x0028, 0x0011, "US", u16(1)),
    pixelHeader,
    fragments,
  );
  return new Blob([bytes.buffer as ArrayBuffer], { type: "application/dicom" });
}

it("ends loading after a failed file preview and offers current fields and download", async () => {
  download.mockRejectedValue(new Error("Offline"));
  render(<DocumentPreview familyId="fam" doc={doc} fallback={<p>Authorized current extracted text</p>} />);
  expect(await screen.findByText("Authorized current extracted text")).toBeDefined();
  expect(screen.queryByText("Decrypting…")).toBeNull();
  expect(screen.getByRole("button", {name: "Download original"})).toBeDefined();
});

describe("DocumentPreview custom loader (email in)", () => {
  const part = { id: "item-1:2", filename: "synthetic.txt", content_type: "text/plain" };
  const textBlob = () => new Blob(["Synthetic attachment text"], { type: "text/plain" });

  beforeEach(() => {
    vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:synthetic-part");
    vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
  });
  afterEach(() => vi.restoreAllMocks());

  it.each([
    [422, "This file failed a malware scan and was not saved."],
    [503, "Couldn't scan the file for malware — please try again shortly."],
  ] as const)("shows a mapped scan refusal from HTTP %s", async (status, message) => {
    const load = vi.fn().mockRejectedValue(new ApiError(status, message));
    render(<><Toaster /><DocumentPreview familyId="fam" doc={part} load={load} /></>);
    expect(await screen.findByRole("alert")).toHaveProperty("textContent", message);
    expect(screen.getByRole("button", { name: "Try again" })).toBeDefined();
    expect(toast.error).not.toHaveBeenCalled();
  });

  it.each([
    new ApiError(503, "Fixture outage"),
    new ApiError(422, "This file failed a malware scan and was not saved. Extra detail"),
    new Error("This file failed a malware scan and was not saved."),
    new Error("Offline"),
  ])("keeps unrelated preview failures generic (%#)", async (failure) => {
    const load = vi.fn().mockRejectedValue(failure);
    render(<DocumentPreview familyId="fam" doc={part} load={load} />);
    expect(await screen.findByRole("alert")).toHaveProperty("textContent", "Couldn’t load this document.");
    expect(toast.error).toHaveBeenCalledWith("Couldn’t open this document");
  });

  it("clears a scan refusal when a retry succeeds", async () => {
    const load = vi.fn().mockRejectedValueOnce(new ApiError(503,
      "Couldn't scan the file for malware — please try again shortly.")).mockResolvedValue(textBlob());
    render(<DocumentPreview familyId="fam" doc={part} load={load} />);
    await screen.findByRole("alert");
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("Synthetic attachment text")).toBeDefined();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("shortens a very long email body and says so", async () => {
    const eml = new Blob(["Subject: Long\n\n" + "a".repeat(100_000) + "SYNTHETIC-TAIL"], { type: "message/rfc822" });
    const load = vi.fn(async (_signal: AbortSignal) => eml);
    render(<DocumentPreview familyId="fam" doc={{ ...part, filename: "long.eml", content_type: "message/rfc822" }} load={load} trustResponseType />);
    const preview = await screen.findByText(/Preview shortened\. Download the original to read all of it\./);
    expect(preview.textContent).not.toContain("SYNTHETIC-TAIL");
  });

  it("loads an Inbox attachment through the supplied loader instead of the document route", async () => {
    const load = vi.fn(async (_signal: AbortSignal) => textBlob());
    const view = render(<DocumentPreview familyId="fam" doc={part} load={load} />);
    expect(await screen.findByText("Synthetic attachment text")).toBeDefined();
    expect(load).toHaveBeenCalledTimes(1);
    expect(load.mock.calls[0][0]).toBeInstanceOf(AbortSignal);
    expect(download).not.toHaveBeenCalled();
    view.unmount();
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:synthetic-part");
  });

  it("preserves a stored binary decision even when the prefix is PDF", async () => {
    download.mockResolvedValue(new Blob(["%PDF-1.7\nSynthetic PDF"], { type: "application/octet-stream" }));
    render(<DocumentPreview familyId="fam" doc={{ ...doc, content_type: "application/octet-stream" }} />);
    expect((await screen.findByRole("link", {name: "Download"})).getAttribute("download")).toMatch(/\.bin$/);
    expect(screen.queryByTitle("letter.pdf")).toBeNull();
    const previewBlob = vi.mocked(URL.createObjectURL).mock.calls[0][0] as Blob;
    expect(previewBlob.type).toBe("application/octet-stream");
  });

  it("retries a failed custom loader with a fresh signal", async () => {
    const load = vi.fn<(_signal: AbortSignal) => Promise<Blob>>()
      .mockRejectedValueOnce(new Error("Offline")).mockResolvedValue(textBlob());
    render(<DocumentPreview familyId="fam" doc={part} load={load} />);
    expect(await screen.findByRole("alert")).toHaveProperty("textContent", "Couldn’t load this document.");
    const first = load.mock.calls[0][0];
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("Synthetic attachment text")).toBeDefined();
    expect(load).toHaveBeenCalledTimes(2);
    expect(first.aborted).toBe(true);
    expect(load.mock.calls[1][0]).not.toBe(first);
    expect(download).not.toHaveBeenCalled();
  });

  it("uses the latest inline loader without refetching on a host rerender", async () => {
    const load = vi.fn<(_signal: AbortSignal) => Promise<Blob>>().mockRejectedValue(new Error("Offline"));
    const view = render(<DocumentPreview familyId="fam" doc={part} load={load} />);
    await screen.findByRole("alert");
    const nextLoad = vi.fn(async (_signal: AbortSignal) => textBlob());
    view.rerender(<DocumentPreview familyId="fam" doc={{ ...part }} load={nextLoad} />);
    expect(nextLoad).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("Synthetic attachment text")).toBeDefined();
    expect(nextLoad).toHaveBeenCalledTimes(1);
    expect(download).not.toHaveBeenCalled();
  });

  it("downloads the original through the custom loader after a preview fetch failure", async () => {
    const load = vi.fn<(_signal: AbortSignal) => Promise<Blob>>()
      .mockRejectedValueOnce(new Error("Offline")).mockResolvedValue(textBlob());
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    render(<DocumentPreview familyId="fam" doc={part} load={load} />);
    await screen.findByRole("alert");
    await userEvent.click(screen.getByRole("button", { name: "Download original" }));
    await waitFor(() => expect(click).toHaveBeenCalledTimes(1));
    expect(load).toHaveBeenCalledTimes(2);
    expect(download).not.toHaveBeenCalled();
  });

  it("keeps the download fallback when custom-loaded bytes cannot be decoded", async () => {
    const blob = new Blob(["PK\x03\x04 broken container"], { type: "application/vnd.openxmlformats-officedocument.wordprocessingml.document" });
    const load = vi.fn(async (_signal: AbortSignal) => blob);
    render(<DocumentPreview familyId="fam" doc={{ ...part, filename: "broken.docx" }} load={load} trustResponseType />);
    expect(await screen.findByRole("link", { name: "Download" })).toHaveProperty("href", "blob:synthetic-part");
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    expect(download).not.toHaveBeenCalled();
  });

  it("offers a non-UTF-8 CDA as a download instead of rendering replacement characters", async () => {
    const xml = `<?xml version="1.0" encoding="ISO-8859-1"?><ClinicalDocument><title>Dose</title><component><structuredBody><component><section><title>Medications</title><text>5 µg</text></section></component></structuredBody></component></ClinicalDocument>`;
    const blob = new Blob([Uint8Array.from([...xml].map((c) => c.charCodeAt(0)))], { type: "application/x-cdax" });
    render(<DocumentPreview familyId="fam" doc={{ ...part, filename: "record.cdax", content_type: "application/x-cdax" }} load={async () => blob} />);
    expect(await screen.findByText("This file cannot be previewed. Download it to open it with a compatible app.")).toBeDefined();
    expect(screen.getByRole("link", { name: "Download" })).toBeDefined();
    expect(screen.queryByText(/Medications/)).toBeNull();
  });

  it("aborts a custom load on unmount and ignores its late bytes", async () => {
    let resolve!: (blob: Blob) => void;
    const load = vi.fn((_signal: AbortSignal) => new Promise<Blob>((done) => { resolve = done; }));
    const view = render(<DocumentPreview familyId="fam" doc={part} load={load} />);
    await waitFor(() => expect(load).toHaveBeenCalledTimes(1));
    const signal = load.mock.calls[0][0];
    view.unmount();
    expect(signal.aborted).toBe(true);
    await act(async () => resolve(textBlob()));
    expect(URL.createObjectURL).not.toHaveBeenCalled();
    expect(download).not.toHaveBeenCalled();
  });

  it("aborts a pending custom load on local PHI clearing and ignores late bytes", async () => {
    let resolve!: (blob: Blob) => void;
    const load = vi.fn((_signal: AbortSignal) => new Promise<Blob>((done) => { resolve = done; }));
    render(<DocumentPreview familyId="fam" doc={part} load={load} />);
    await waitFor(() => expect(load).toHaveBeenCalledTimes(1));
    act(() => window.dispatchEvent(new Event("dm-local-phi-cleared")));
    expect(load.mock.calls[0][0].aborted).toBe(true);
    await act(async () => resolve(textBlob()));
    expect(screen.queryByText("Synthetic attachment text")).toBeNull();
    expect(URL.createObjectURL).not.toHaveBeenCalled();
    expect(await screen.findByRole("alert")).toBeDefined();
  });

  it("clears a rendered custom preview and revokes its URL when local PHI clears", async () => {
    const load = vi.fn(async (_signal: AbortSignal) => textBlob());
    render(<DocumentPreview familyId="fam" doc={part} load={load} />);
    await screen.findByText("Synthetic attachment text");
    act(() => window.dispatchEvent(new Event("dm-local-phi-cleared")));
    expect(screen.queryByText("Synthetic attachment text")).toBeNull();
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:synthetic-part");
    expect(load.mock.calls[0][0].aborted).toBe(true);
  });
});

it("offers the extracted text and the file when a fetched PDF can't be painted", async () => {
  const create = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:synthetic-pdf");
  const revoke = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
  download.mockResolvedValue(new Blob(["%PDF-1.7\nsynthetic PDF"], {type: "application/pdf"}));
  const {unmount} = render(<DocumentPreview familyId="fam" doc={doc} fallback={<p>Authorized extracted passage</p>} />);
  expect(await screen.findByText(UNSUPPORTED_PREVIEW_COPY)).toBeDefined();
  expect(screen.getByRole("link", {name: "Download"}).querySelector("button")).toBeNull();
  await userEvent.click(screen.getByRole("button", {name: "Read extracted text"}));
  expect(screen.getByText("Authorized extracted passage")).toBeDefined();
  unmount(); expect(revoke).toHaveBeenCalledWith("blob:synthetic-pdf");
  create.mockRestore(); revoke.mockRestore();
});

describe("encapsulated JPEG DICOM URL ownership", () => {
  const dicomDoc = { ...doc, filename: "scan.dcm", content_type: "application/dicom" } as DocumentMeta;

  it("revokes both the rendered and download URLs when local PHI clears", async () => {
    const create = vi.spyOn(URL, "createObjectURL").mockReturnValueOnce("blob:dicom-download").mockReturnValueOnce("blob:dicom-rendered");
    const revoke = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
    download.mockResolvedValue(jpegDicom());
    const view = render(<DocumentPreview familyId="fam" doc={dicomDoc} />);
    expect(await screen.findByAltText("scan.dcm")).toHaveProperty("src", "blob:dicom-rendered");
    expect(create).toHaveBeenCalledTimes(2);

    act(() => window.dispatchEvent(new Event("dm-local-phi-cleared")));
    expect(revoke).toHaveBeenCalledWith("blob:dicom-download");
    expect(revoke).toHaveBeenCalledWith("blob:dicom-rendered");
    expect(screen.queryByAltText("scan.dcm")).toBeNull();
    view.unmount();
  });

  it("revokes both the rendered and download URLs on unmount", async () => {
    vi.spyOn(URL, "createObjectURL").mockReturnValueOnce("blob:dicom-download").mockReturnValueOnce("blob:dicom-rendered");
    const revoke = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
    download.mockResolvedValue(jpegDicom());
    const view = render(<DocumentPreview familyId="fam" doc={dicomDoc} />);
    expect(await screen.findByAltText("scan.dcm")).toHaveProperty("src", "blob:dicom-rendered");
    view.unmount();
    expect(revoke).toHaveBeenCalledWith("blob:dicom-download");
    expect(revoke).toHaveBeenCalledWith("blob:dicom-rendered");
  });
});
