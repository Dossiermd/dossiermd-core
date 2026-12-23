import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { DocumentPreview } from "./DocumentPreview";
import { api } from "@/lib/api";
import * as pendingUploads from "@/lib/pendingUploads";
import { SCAN_BLOCKED_HINT, SCAN_PENDING_HINT } from "@/lib/fileScan";
import { UNSUPPORTED_PREVIEW_COPY } from "@/lib/fileSafety";
import type { DocumentMeta } from "@/lib/types";

vi.mock("@/lib/pdfPages", async (original) => ({
  ...await original<typeof import("@/lib/pdfPages")>(),
  openPdf: async () => { throw new Error("not a readable PDF"); },
}));

const doc = (scan_status: DocumentMeta["scan_status"]) =>
  ({ id: "doc-1", filename: "notes.txt", content_type: "text/plain", scan_status }) as DocumentMeta;

const realCreate = URL.createObjectURL;
const realRevoke = URL.revokeObjectURL;
const realFetch = globalThis.fetch;

beforeEach(() => {
  URL.createObjectURL = vi.fn(() => "blob:local-notes");
  URL.revokeObjectURL = vi.fn();
});

afterEach(() => {
  pendingUploads.clear();
  URL.createObjectURL = realCreate;
  URL.revokeObjectURL = realRevoke;
  globalThis.fetch = realFetch;
  vi.restoreAllMocks();
});

describe("DocumentPreview scan gating", () => {
  it("makes no request for a pending file without a local copy", () => {
    const download = vi.spyOn(api, "downloadDocument");
    const { container } = render(<DocumentPreview familyId="fam" doc={doc("pending")} />);
    expect(screen.getByText("Checking file…")).toBeTruthy();
    expect(container.textContent).toContain(SCAN_PENDING_HINT);
    expect(download).not.toHaveBeenCalled();
  });

  it("makes no request for a blocked file", () => {
    const download = vi.spyOn(api, "downloadDocument");
    const { container } = render(<DocumentPreview familyId="fam" doc={doc("blocked")} />);
    expect(screen.getByText("Removed")).toBeTruthy();
    expect(container.textContent).toContain(SCAN_BLOCKED_HINT);
    expect(download).not.toHaveBeenCalled();
  });

  it("reads the uploader's local copy, with no request at all, while pending", async () => {
    // The production CSP's connect-src has no blob:, so fetch(blobUrl) is refused there: the
    // preview reads the stored Blob itself.
    pendingUploads.put("doc-1", new Blob(["local text"], { type: "text/plain" }));
    const download = vi.spyOn(api, "downloadDocument");
    const anyFetch = vi.fn(async () => {
      throw new TypeError("Refused to connect: blob: is not in connect-src");
    });
    globalThis.fetch = anyFetch as unknown as typeof fetch;
    render(<DocumentPreview familyId="fam" doc={doc("pending")} />);
    await waitFor(() => expect(screen.getByText("local text")).toBeTruthy());
    expect(anyFetch).not.toHaveBeenCalled();
    expect(download).not.toHaveBeenCalled();
  });
});


it("does not promote or offer a save of a pending local active file", async () => {
  pendingUploads.put("doc-1", new Blob(["<svg onload=\"alert('FS_EXEC')\"></svg>"], { type: "image/png" }));
  const download = vi.spyOn(api, "downloadDocument");
  const view = render(<DocumentPreview familyId="fam" doc={{ ...doc("pending"), filename: "active.svg", content_type: "image/png" }} />);
  expect(await screen.findByText("This file cannot be previewed. Download it to open it with a compatible app.")).toBeTruthy();
  expect(view.container.querySelector("iframe,embed,object,img,a[download]")).toBeNull();
  expect(download).not.toHaveBeenCalled();
});

it("offers only the download for a PDF that can't be read, and never frames or embeds it", async () => {
  vi.spyOn(api, "downloadDocument").mockResolvedValue(new Blob(["%PDF-1.7\n/OpenAction /JavaScript"], { type: "application/pdf" }));
  const view = render(<DocumentPreview familyId="fam" doc={{ ...doc("clean"), id: "00000000-0000-0000-0000-000000000024", filename: "actions.pdf", content_type: "application/pdf" }} />);
  expect(await screen.findByText(UNSUPPORTED_PREVIEW_COPY)).toBeTruthy();
  expect(view.container.querySelector("iframe,embed,object")).toBeNull();
  expect(screen.getByRole("link", { name: "Download" }).getAttribute("download")).toBe("00000000-0000-0000-0000-000000000024.pdf");
});

describe("DocumentPreview missing original", () => {
  it.each(["pending", "blocked", "clean"] as const)(
    "says the original was not included, never checking or removed (%s)",
    (status) => {
      const download = vi.spyOn(api, "downloadDocument");
      const { container } = render(
        <DocumentPreview familyId="fam" doc={{ ...doc(status), file_available: false }} />,
      );
      expect(container.textContent).toContain("Original file was not included in the archive.");
      expect(container.textContent).not.toContain(SCAN_PENDING_HINT);
      expect(container.textContent).not.toContain(SCAN_BLOCKED_HINT);
      expect(download).not.toHaveBeenCalled();
    },
  );
});
