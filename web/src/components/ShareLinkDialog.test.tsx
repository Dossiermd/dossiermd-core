/** ADR-0061: a sealed collection link carries exactly the files the dialog showed. If the
 *  study's files change between render and Create, nothing is prepared, sealed or uploaded
 *  until the person sees the new list and presses Create again. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import { COLLECTION_CHANGED, filesHeading } from "@/lib/outwardSharing";
import type { DocumentCollection, DocumentMeta } from "@/lib/types";

const seal = vi.hoisted(() => ({ on: true, fn: null as null | ((args: { target: unknown }) => Promise<unknown>) }));
vi.mock("@/lib/useOutwardRefresh", () => ({ useSealsOutward: () => seal.on }));
vi.mock("@/lib/outwardFlows", async (original) => {
  const real = await original<typeof import("@/lib/outwardFlows")>();
  return { ...real, sealDocumentLink: (args: { target: unknown }) => seal.fn!(args) };
});

import { rememberShareRecipient } from "@/lib/shareRecipients";
import { ShareLinkDialog } from "./ShareLinkDialog";

const doc = (id: string, filename: string) =>
  ({ id, filename, display_name: null, content_type: "application/dicom", scan_status: "clean", file_available: true }) as unknown as DocumentMeta;
const D1 = doc("11111111-1111-4111-8111-111111111111", "slice-1.dcm");
const D2 = doc("22222222-2222-4222-8222-222222222222", "slice-2.dcm");
const D3 = doc("33333333-3333-4333-8333-333333333333", "slice-3.dcm");
const collection = { id: "c0c0c0c0-c0c0-4c0c-8c0c-c0c0c0c0c0c0", name: "Head CT" } as unknown as DocumentCollection;

afterEach(() => {
  cleanup();
  seal.fn = null;
  seal.on = true;
  localStorage.clear();
  vi.restoreAllMocks();
});

it("prepares nothing when the list changed after it was shown, then seals the newly confirmed list", async () => {
  const getCollection = vi
    .spyOn(api, "getCollection")
    .mockResolvedValueOnce({ documents: [D1, D2] } as never) // what the dialog renders
    .mockResolvedValue({ documents: [D1, D2, D3] } as never); // a file was added meanwhile
  vi.spyOn(api, "listCollectionShareLinks").mockResolvedValue([]);
  const sealDocumentLink = vi.fn(async () => ({
    linkId: "l",
    url: "https://app.example/share#token=t&k=k",
    password: null,
    expiresAt: "2026-12-19T00:00:00Z",
    asOf: "2026-12-05T00:00:00Z",
  }));
  seal.fn = sealDocumentLink;
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <ShareLinkDialog familyId="family" collection={collection} scanStatus="clean" />
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Share Head CT" }));
  expect(await screen.findByText(filesHeading(2))).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: "Create link" }));
  expect(await screen.findByText(COLLECTION_CHANGED)).toBeTruthy();
  expect(await screen.findByText(filesHeading(3))).toBeTruthy();
  expect(sealDocumentLink).not.toHaveBeenCalled();

  fireEvent.click(screen.getByRole("button", { name: "Create link" }));
  await waitFor(() => expect(sealDocumentLink).toHaveBeenCalledTimes(1));
  const target = (sealDocumentLink.mock.calls[0] as unknown as [{ target: { documentIds: string[] } }])[0].target;
  expect(target.documentIds).toEqual([D1.id, D2.id, D3.id]);
  expect(getCollection).toHaveBeenCalledTimes(3);
  // The whole link is readable: wrapped, never cut off with an ellipsis.
  const shown = await screen.findByText("https://app.example/share#token=t&k=k");
  expect(shown.className).toContain("break-all");
  expect(shown.className).not.toContain("truncate");
});

it("seals the bytes the server cleaned for sharing, never the stored photo", async () => {
  vi.spyOn(api, "getCollection").mockResolvedValue({ documents: [D1] } as never);
  vi.spyOn(api, "listCollectionShareLinks").mockResolvedValue([]);
  const fetched = vi.spyOn(globalThis, "fetch").mockImplementation(async () => new Response(new Uint8Array([1, 2, 3])));
  let sealed: Uint8Array | null = null;
  seal.fn = async (args) => {
    sealed = (await (args as unknown as { readFile: (id: string) => Promise<{ bytes: Uint8Array }> }).readFile(D1.id)).bytes;
    return { linkId: "l", url: "https://app.example/share#token=t&k=k", password: null, expiresAt: "2026-12-19T00:00:00Z", asOf: "2026-12-05T00:00:00Z" };
  };
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ShareLinkDialog familyId="family" collection={collection} scanStatus="clean" />
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Share Head CT" }));
  await screen.findByText(filesHeading(1));
  fireEvent.click(screen.getByRole("button", { name: "Create link" }));
  await screen.findByText("https://app.example/share#token=t&k=k");
  expect(sealed).toEqual(new Uint8Array([1, 2, 3]));
  const reads = fetched.mock.calls.map(([url]) => String(url)).filter((url) => url.includes("/content"));
  expect(reads).toEqual([expect.stringMatching(new RegExp(`/families/family/documents/${D1.id}/content\\?for_sharing=true$`))]);
});

it("Escape closes the recipient suggestions before the dialog", async () => {
  seal.on = false;
  rememberShareRecipient("relative@example.com");
  vi.spyOn(api, "getCollection").mockResolvedValue({ documents: [D1] } as never);
  vi.spyOn(api, "listCollectionShareLinks").mockResolvedValue([]);
  vi.spyOn(api, "listCareProviders").mockResolvedValue([] as never);
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ShareLinkDialog familyId="family" collection={collection} scanStatus="clean" />
    </QueryClientProvider>,
  );
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: "Share Head CT" }));
  const field = screen.getByLabelText(/Email to recipient/) as HTMLInputElement;
  await user.type(field, "rel");
  expect(within(screen.getByRole("listbox")).getAllByRole("option")).toHaveLength(1);

  await user.keyboard("{Escape}");
  expect(screen.queryByRole("listbox")).toBeNull();
  expect(screen.getByRole("dialog")).toBeTruthy();
  expect(field.value).toBe("rel");
  // Nothing left to dismiss: the next Escape closes the dialog as usual.
  await user.keyboard("{Escape}");
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
});
