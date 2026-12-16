import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { InboxPart } from "@/lib/inbox";
import { InboxPartList } from "./InboxPartList";

const download = vi.hoisted(() => vi.fn());
const abortSignalAny = AbortSignal.any;
vi.mock("@/lib/api", async original => ({
  ...await original<typeof import("@/lib/api")>(),
  api: { downloadInboxPart: download },
  LOCAL_PHI_CLEARED_EVENT: "dm-local-phi-cleared",
}));

beforeEach(() => {
  AbortSignal.any = undefined as never; // Older browsers must still preview owned attachments.
  download.mockReset();
  vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:synthetic-part");
  vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); AbortSignal.any = abortSignalAny; });

async function openPart(filename: string, responseType: string, bytes?: string) {
  const part: InboxPart = {
    part_id: "1", filename, content_type: "text/html", size: 100,
    kind: "attachment", drop_reason: null, password_needed: false, infected: false,
    suggested_type: null, lab_hint: 0,
  };
  const blob = new Blob([bytes ?? (responseType === "application/pdf" ? "%PDF-1.7\n" : "Synthetic attachment content")], { type: responseType });
  const text = vi.spyOn(blob, "text");
  download.mockResolvedValue(blob);
  render(<QueryClientProvider client={new QueryClient()}><ResolvedFlagFixture familyId="fam"><InboxPartList familyId="fam" itemId="item" parts={[part]} previewable /></ResolvedFlagFixture></QueryClientProvider>);
  fireEvent.click(screen.getByRole("button", { name: filename }));
  return { dialog: within(await screen.findByRole("dialog")), text };
}

describe("Inbox attachment validated response type", () => {
  it.each(["synthetic.bin", "x.html", "synthetic.pdf"])(
    "keeps a downgraded response download-only despite declared HTML and filename %s",
    async (filename) => {
      const { dialog, text } = await openPart(filename, "application/octet-stream");
      expect(await dialog.findByRole("link", { name: "Download" })).toHaveProperty("href", "blob:synthetic-part");
      expect(dialog.queryByText("Synthetic attachment content")).toBeNull();
      expect(dialog.queryByTitle(filename)).toBeNull();
      expect(text).not.toHaveBeenCalled();
    },
  );

  it("refuses a PDF response with an HTML suffix", async () => {
    const { dialog, text } = await openPart("x.html", "application/pdf");
    const link = await dialog.findByRole("link", {name: "Download"});
    expect(link.getAttribute("download")).toMatch(/^[0-9a-f-]{36}\.bin$/);
    expect(dialog.queryByTitle("x.html")).toBeNull();
    expect(text).not.toHaveBeenCalled();
  });
});

it("does not promote a stored binary refusal using PDF magic", async () => {
  const {dialog} = await openPart("x.pdf", "application/octet-stream", "%PDF-1.7\n");
  const link = await dialog.findByRole("link", {name: "Download"});
  expect(link.getAttribute("download")).toMatch(/\.bin$/);
  expect(dialog.queryByTitle("x.pdf")).toBeNull();
});

// The attachment budget's 429/503 is a "try again" in the server's words, never "gone".
describe("a busy attachment download", () => {
  it.each([
    [429, "Too many attempts. Please wait a moment and try again.", "Too many attempts. Please wait a moment and try again."],
    [503, { code: "security_store_unavailable", message: "Attachments are temporarily unavailable. Try again." }, "Attachments are temporarily unavailable. Try again."],
    [503, { code: "resource_busy", message: "This is busy right now. Try again in 1 second." }, "This is busy right now. Try again in 1 second."],
  ] as const)("%s shows the server's sentence and keeps Try again", async (status, detail, copy) => {
    const { ApiError } = await import("@/lib/api");
    const part: InboxPart = {
      part_id: "1", filename: "synthetic.txt", content_type: "text/plain", size: 10,
      kind: "attachment", drop_reason: null, password_needed: false, infected: false, suggested_type: null, lab_hint: 0,
    };
    // The api layer words a security-store 503 as a sign-in check; the preview must not.
    download.mockRejectedValue(new ApiError(status, "Sign-in checks are temporarily unavailable. Try again in 5 seconds.", detail, true));
    render(<QueryClientProvider client={new QueryClient()}><ResolvedFlagFixture familyId="fam"><InboxPartList familyId="fam" itemId="item" parts={[part]} previewable /></ResolvedFlagFixture></QueryClientProvider>);
    fireEvent.click(screen.getByRole("button", { name: "synthetic.txt" }));
    const dialog = within(await screen.findByRole("dialog"));
    expect((await dialog.findByRole("alert")).textContent).toBe(copy);
    expect(dialog.getByRole("button", { name: "Try again" })).toBeTruthy();
  });
});
