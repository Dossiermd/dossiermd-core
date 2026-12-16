import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, ApiError } from "@/lib/api";
import type { ShareLinkMeta } from "@/lib/types";
import { SharedDocumentPage } from "./SharedDocumentPage";
import { dropCapability, landReady, TEST_HANDLE } from "@/test/capability";

const locked: ShareLinkMeta = {
  kind: "document", filename: null, display_name: null, content_type: null,
  requires_password: true, expires_at: "2026-12-31T00:00:00Z",
};

// The mailed fragment link is captured and lands on the tokenless route.
async function show() {
  const { cleanPath } = await landReady("/share#token=token-1");
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <MemoryRouter initialEntries={[cleanPath]}><Routes>
      <Route path="/share" element={<SharedDocumentPage />} />
    </Routes></MemoryRouter>
  </QueryClientProvider>);
}

beforeEach(() => {
  vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:shared-file");
  vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
});
afterEach(() => { dropCapability(); vi.restoreAllMocks(); });

describe("password-protected shared document names", () => {
  it.each(["document", "collection"] as const)("reveals %s names after unlocking and downloads with an opaque safe filename", async (kind) => {
    const unlocked = { ...locked, kind, filename: kind === "document" ? "987hsdf98.pdf" : "Sleep study",
      display_name: kind === "document" ? "Sleep test results" : null, content_type: "application/pdf" };
    const meta = vi.spyOn(api, "getShareMeta").mockImplementation(async (_token, ...args) =>
      args[0] === "correct" ? unlocked : { ...locked, kind },
    );
    const fetch = vi.spyOn(api, "fetchSharedFile").mockResolvedValue(new Response("%PDF-1.7\nfile", {
      headers: { "content-type": kind === "document" ? "application/pdf" : "application/zip",
        "content-disposition": kind === "document" ? "inline" : "attachment" },
    }));
    const downloads: string[] = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
      downloads.push(this.download);
    });
    await show();
    const input = await screen.findByLabelText("File password");
    expect(screen.queryByText("Sleep test results")).toBeNull();
    expect(screen.queryByText("Sleep study")).toBeNull();
    expect(fetch).not.toHaveBeenCalled();
    fireEvent.change(input, { target: { value: "correct" } });
    fireEvent.click(screen.getByRole("button", { name: "View file" }));
    expect(await screen.findByText(kind === "document" ? "Sleep test results" : "Sleep study")).toBeTruthy();
    expect(meta).toHaveBeenCalledWith(TEST_HANDLE, "correct");
    expect(fetch).toHaveBeenCalledWith(TEST_HANDLE, "correct");
    fireEvent.click(screen.getByRole("button", { name: kind === "document" ? "Download" : "Download again" }));
    expect(downloads[downloads.length - 1]).toMatch(kind === "document" ? /^[0-9a-f-]{36}\.pdf$/ : /^[0-9a-f-]{36}\.zip$/);
  });

  it("keeps names hidden and does not load bytes for a wrong password", async () => {
    vi.spyOn(api, "getShareMeta").mockImplementation(async (_token, ...args) => {
      if (args[0]) throw new ApiError(401, "password_incorrect");
      return locked;
    });
    const fetch = vi.spyOn(api, "fetchSharedFile").mockRejectedValue(new ApiError(401, "password_incorrect"));
    await show();
    fireEvent.change(await screen.findByLabelText("File password"), { target: { value: "wrong" } });
    fireEvent.click(screen.getByRole("button", { name: "View file" }));
    expect(await screen.findByText("That password didn't work. Please try again.")).toBeTruthy();
    expect(screen.queryByText("Sleep test results")).toBeNull();
    await waitFor(() => expect(fetch).not.toHaveBeenCalled());
    expect(URL.createObjectURL).not.toHaveBeenCalled();
  });
});

// A busy verifier/ZIP build keeps the entered password; Try again enables only at the
// receipt deadline, one click makes one load, and exactly one object URL is created.
it.each(["kdf_busy", "zip_busy"])("protectedFileAndCollectionRetryAdmissionWithoutDuplicateDownload %s", async (code) => {
  const unlocked = { ...locked, filename: "result.pdf", content_type: "application/pdf" };
  vi.spyOn(api, "getShareMeta").mockImplementation(async (_token, ...args) => (args[0] ? unlocked : locked));
  let calls = 0;
  const fetch = vi.spyOn(api, "fetchSharedFile").mockImplementation(async () => {
    calls += 1;
    if (calls === 1) throw new ApiError(503, "Busy.", { code, message: "Busy." }, true);
    return new Response("%PDF-1.7\nfile", { headers: { "content-type": "application/pdf", "content-disposition": "inline" } });
  });
  await show();
  fireEvent.change(await screen.findByLabelText("File password"), { target: { value: "correct" } });
  fireEvent.click(screen.getByRole("button", { name: "View file" }));
  expect(await screen.findByText("This is busy. Try again in 1 second.")).toBeTruthy();
  expect((screen.getByRole("button", { name: "Try again" }) as HTMLButtonElement).disabled).toBe(true);
  await waitFor(() => expect((screen.getByRole("button", { name: "Try again" }) as HTMLButtonElement).disabled).toBe(false), { timeout: 3000 });
  expect(fetch).toHaveBeenCalledTimes(1); // expiry alone never calls
  const retry = screen.getByRole("button", { name: "Try again" });
  fireEvent.click(retry);
  fireEvent.click(retry);
  await waitFor(() => expect(fetch).toHaveBeenCalledTimes(2));
  expect(fetch).toHaveBeenLastCalledWith(TEST_HANDLE, "correct");
  await waitFor(() => expect(URL.createObjectURL).toHaveBeenCalledTimes(1));
});

it.each(["result.svg", "result.html"])("both shared save controls keep %s inert", async filename => {
  // The fixed id comes from getRandomValues; randomUUID is absent outside a secure context
  // (a plain-http self-host), so the page must never need it.
  const id = "00000000-0000-4000-8000-000000000000";
  vi.spyOn(crypto, "getRandomValues").mockImplementation((array) => {
    new Uint8Array(array.buffer, array.byteOffset, array.byteLength).fill(0); return array;
  });
  vi.spyOn(crypto, "randomUUID").mockImplementation(() => { throw new TypeError("crypto.randomUUID is not a function"); });
  vi.spyOn(api, "getShareMeta").mockResolvedValue({ ...locked, requires_password: false, filename, content_type: "image/png" });
  const body = "<svg onload=\"alert('FS_EXEC')\"></svg>";
  vi.spyOn(api, "fetchSharedFile").mockResolvedValue(new Response(body, { headers: { "content-type": "image/png", "content-disposition": 'attachment; filename="evil.html"' } }));
  await show();
  const button = await screen.findByRole("button", { name: "Download again" });
  const clicks = vi.mocked(HTMLAnchorElement.prototype.click);
  expect((clicks.mock.contexts[0] as HTMLAnchorElement).download).toBe(`${id}.bin`);
  fireEvent.click(button);
  expect((clicks.mock.contexts[1] as HTMLAnchorElement).download).toBe(`${id}.bin`);
  const saved = vi.mocked(URL.createObjectURL).mock.calls[0][0] as Blob;
  expect(saved.type).toBe("application/octet-stream"); expect(await saved.text()).toBe(body);
});
