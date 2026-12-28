/** ADR-0061 recipient side for a document link: the envelope is opened in memory with the
 *  fragment's key; a missing key fetches nothing; a header for another purpose is refused. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, api } from "@/lib/api";
import { frame, KDF_PARAMS, metaJson, passwordKeys, sealEnvelope, type OutwardPurpose } from "@/lib/outwardSeal";
import { LINK_KEY_MISSING } from "@/lib/outwardSharing";
import { b64uEncode, utf8Bytes } from "@/lib/tnoCrypto";
import type { ShareLinkMeta } from "@/lib/types";
import { dropCapability, landReady, TEST_HANDLE } from "@/test/capability";
import { SharedDocumentPage } from "./SharedDocumentPage";

const K_LINK = new Uint8Array(32).fill(5);
const K_B64 = b64uEncode(K_LINK);
const META: ShareLinkMeta = {
  kind: "document", requires_password: false,
  expires_at: "2026-12-12T09:00:00Z", needs_link_key: true, kdf: null,
};

const envelope = (purpose: OutwardPurpose, file = { contentType: "text/plain", filename: "note.txt", body: "SEALED NOTE TEXT" }, pwRoot: Uint8Array | null = null) =>
  sealEnvelope({
    purpose,
    blobId: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
    plaintext: frame(
      metaJson({ asOf: "2026-12-05T09:00:00Z", contentType: file.contentType, filename: file.filename, subjectLabel: null }),
      utf8Bytes(file.body),
    ),
    kLink: K_LINK,
    pwRoot,
  });

/** Every save the page triggered: the anchor's download name, at the moment it was clicked. */
function spySaves(): string[] {
  const names: string[] = [];
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
    names.push(this.download);
  });
  return names;
}
const SAFE_BIN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.bin$/;
const BIN = { contentType: "application/octet-stream", filename: "scan.raw", body: "\u0000\u0001RAW-BYTES" };

async function mount(url: string) {
  const { cleanPath, open } = await landReady(url);
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={[cleanPath]}>
        <Routes>
          <Route path="/share" element={<SharedDocumentPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return open;
}

afterEach(() => {
  cleanup();
  dropCapability();
  vi.restoreAllMocks();
});

describe("a device-sealed document link", () => {
  it("opens the file in memory and sends neither key nor password", async () => {
    vi.spyOn(api, "getShareMeta").mockResolvedValue(META);
    const env = await envelope("document");
    const fetchSealed = vi.spyOn(api, "getSealedDocument").mockResolvedValue(env);
    const open = await mount(`/share#token=tok_1&k=${K_B64}`);
    expect(await screen.findByText("SEALED NOTE TEXT")).toBeTruthy();
    expect(fetchSealed).toHaveBeenCalledWith(TEST_HANDLE, 0, undefined);
    expect(JSON.stringify(open.mock.calls)).not.toContain(K_B64);
  });

  it("saves a file it can't preview under an opaque safe name, so \"Downloaded\" is true", async () => {
    vi.spyOn(api, "getShareMeta").mockResolvedValue(META);
    vi.spyOn(api, "getSealedDocument").mockResolvedValue(await envelope("document", BIN));
    const saves = spySaves();
    await mount(`/share#token=tok_1&k=${K_B64}`);
    expect(await screen.findByText("Downloaded")).toBeTruthy();
    await waitFor(() => expect(saves).toHaveLength(1));
    expect(saves[0]).toMatch(SAFE_BIN);
    expect(saves[0]).not.toContain("scan");
  });

  it("saves each file of a sealed collection once, under its own name, and never claims a .zip", async () => {
    vi.spyOn(api, "getShareMeta").mockResolvedValue({ ...META, kind: "collection", files: 2 } as ShareLinkMeta);
    vi.spyOn(api, "getSealedDocument").mockImplementation(async () => envelope("document", BIN));
    const saves = spySaves();
    await mount(`/share#token=tok_1&k=${K_B64}`);
    expect(await screen.findByText("Downloaded")).toBeTruthy();
    expect(screen.queryByText(/\.zip/)).toBeNull();
    await waitFor(() => expect(saves).toHaveLength(1));
    fireEvent.click(screen.getByRole("button", { name: "Next file" }));
    expect(await screen.findByText("File 2 of 2")).toBeTruthy();
    await waitFor(() => expect(saves).toHaveLength(2));
    expect(saves.every((n) => SAFE_BIN.test(n))).toBe(true);
    expect(saves[0]).not.toBe(saves[1]);
  });

  it("keeps the other files of a collection in reach when one of them has stopped", async () => {
    vi.spyOn(api, "getShareMeta").mockResolvedValue({ ...META, kind: "collection", files: 2 } as ShareLinkMeta);
    const env = await envelope("document");
    vi.spyOn(api, "getSealedDocument").mockImplementation(async (_handle, index) => {
      if (index === 0) throw new ApiError(404, "capability_unavailable");
      return env;
    });
    await mount(`/share#token=tok_1&k=${K_B64}`);
    expect(await screen.findByText("File unavailable")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Next file" }));
    expect(await screen.findByText("SEALED NOTE TEXT")).toBeTruthy();
    expect(screen.queryByText("File unavailable")).toBeNull();
  });

  it("says the link is unavailable when the whole collection has stopped", async () => {
    const gone = new ApiError(404, "capability_unavailable");
    vi.spyOn(api, "getShareMeta")
      .mockResolvedValueOnce({ ...META, kind: "collection", files: 2 } as ShareLinkMeta)
      .mockRejectedValue(gone);
    vi.spyOn(api, "getSealedDocument").mockRejectedValue(gone);
    await mount(`/share#token=tok_1&k=${K_B64}`);
    expect(await screen.findByText("Link unavailable")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Next file" })).toBeNull();
  });

  it("says the key is missing and fetches nothing", async () => {
    vi.spyOn(api, "getShareMeta").mockResolvedValue(META);
    const fetchSealed = vi.spyOn(api, "getSealedDocument");
    await mount("/share#token=tok_1");
    expect(await screen.findByText(LINK_KEY_MISSING)).toBeTruthy();
    expect(fetchSealed).not.toHaveBeenCalled();
  });

  it("refuses an envelope sealed for a report", async () => {
    vi.spyOn(api, "getShareMeta").mockResolvedValue(META);
    vi.spyOn(api, "getSealedDocument").mockResolvedValue(await envelope("report"));
    await mount(`/share#token=tok_1&k=${K_B64}`);
    expect(await screen.findByText("Couldn't open this file")).toBeTruthy();
    expect(screen.queryByText("SEALED NOTE TEXT")).toBeNull();
  });

  it("shows the file's name only once the password opened it, and sends a proof, never the password", async () => {
    const PASSWORD = "ABCD-EFGH-JKMN";
    const SALT = new Uint8Array(16).fill(3);
    const keys = await passwordKeys(PASSWORD, SALT);
    const proof = b64uEncode(keys.auth);
    const env = await envelope("document", undefined, keys.pwRoot);
    vi.spyOn(api, "getShareMeta").mockResolvedValue({ ...META, requires_password: true, kdf: { salt: b64uEncode(SALT), params: KDF_PARAMS } });
    const fetchSealed = vi.spyOn(api, "getSealedDocument").mockImplementation(async (_handle, _index, auth) => {
      if (auth !== proof) throw new ApiError(401, "password_incorrect");
      return env;
    });
    await mount(`/share#token=tok_1&k=${K_B64}`);
    const submit = (password: string) => {
      fireEvent.change(screen.getByLabelText("File password"), { target: { value: password } });
      fireEvent.click(screen.getByRole("button", { name: "View file" }));
    };
    await screen.findByLabelText("File password");
    expect(fetchSealed).not.toHaveBeenCalled();
    submit("ABCD-EFGH-JKMP");
    expect(await screen.findByText("That password didn't work. Please try again.", undefined, { timeout: 30_000 })).toBeTruthy();
    expect(screen.queryByText("note.txt")).toBeNull();
    submit(PASSWORD);
    expect(await screen.findByText("SEALED NOTE TEXT", undefined, { timeout: 30_000 })).toBeTruthy();
    expect(screen.getByText("note.txt")).toBeTruthy();
    expect(fetchSealed).toHaveBeenLastCalledWith(TEST_HANDLE, 0, proof);
    expect(JSON.stringify(fetchSealed.mock.calls)).not.toContain("ABCD");
  }, 60_000);

  // A busy security check enables Try again only at the receipt's deadline; one click makes one
  // load, and exactly one object URL is created.
  it("waits for an explicit retry when the server is busy", async () => {
    vi.spyOn(api, "getShareMeta").mockResolvedValue(META);
    const env = await envelope("document");
    const fetchSealed = vi.spyOn(api, "getSealedDocument")
      .mockRejectedValueOnce(new ApiError(503, "Busy.", { code: "kdf_busy", message: "Busy." }, true))
      .mockResolvedValue(env);
    const createUrl = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:shared-file");
    await mount(`/share#token=tok_1&k=${K_B64}`);
    expect(await screen.findByText("This is busy. Try again in 1 second.")).toBeTruthy();
    const retry = screen.getByRole("button", { name: "Try again" }) as HTMLButtonElement;
    expect(retry.disabled).toBe(true);
    await waitFor(() => expect(retry.disabled).toBe(false), { timeout: 3000 });
    expect(fetchSealed).toHaveBeenCalledTimes(1); // expiry alone never calls
    fireEvent.click(retry);
    fireEvent.click(retry);
    expect(await screen.findByText("SEALED NOTE TEXT")).toBeTruthy();
    expect(fetchSealed).toHaveBeenCalledTimes(2);
    expect(createUrl).toHaveBeenCalledTimes(1);
  });

  it.each(["result.svg", "result.html"])("saves %s as inert bytes, whatever type the sender named", async (filename) => {
    // randomUUID is absent outside a secure context (a plain-http self-host): never needed here.
    const body = "<svg onload=\"alert('FS_EXEC')\"></svg>";
    const env = await envelope("document", { contentType: "image/png", filename, body });
    vi.spyOn(crypto, "randomUUID").mockImplementation(() => { throw new TypeError("crypto.randomUUID is not a function"); });
    vi.spyOn(api, "getShareMeta").mockResolvedValue(META);
    vi.spyOn(api, "getSealedDocument").mockResolvedValue(env);
    const createUrl = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:shared-file");
    const saves = spySaves();
    await mount(`/share#token=tok_1&k=${K_B64}`);
    fireEvent.click(await screen.findByRole("button", { name: "Download again" }));
    expect(saves).toHaveLength(2);
    expect(saves.every((name) => SAFE_BIN.test(name))).toBe(true);
    const saved = createUrl.mock.calls[0][0] as Blob;
    expect(saved.type).toBe("application/octet-stream");
    expect(await saved.text()).toBe(body);
  });
});
