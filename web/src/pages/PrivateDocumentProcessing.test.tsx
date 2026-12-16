import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from "vitest";
import { api, ApiError, isSessionRejected, privateEgressMessage } from "@/lib/api";
import { fetchUrl } from "@/test/fetchUrl";
import { ParseDocumentPage } from "./ParseDocumentPage";

vi.mock("@/lib/api", async (original) => original<typeof import("@/lib/api")>());
const state = vi.hoisted(() => ({ adoptMember: vi.fn() }));
vi.mock("@/providers/UnitProvider", async original => ({
  ...await original<typeof import("@/providers/UnitProvider")>(),
  useUnit: () => ({ activeUnit: { id: "family", role: "owner" } }),
}));
vi.mock("@/providers/ActiveMemberProvider", () => ({ useActiveMember: () => ({ adoptMember: state.adoptMember }) }));
vi.mock("@/components/WriteGate", () => ({ WriteGate: ({ children }: { children: ReactNode }) => children }));
vi.mock("@/components/DocumentViewer", () => ({ DocumentViewer: ({ trigger }: { trigger: ReactNode }) => trigger }));
vi.mock("@/components/AddLabPanelDialog", () => ({ AddLabPanelDialog: ({ open, seed }: { open: boolean; seed: unknown }) => open && seed ? <div role="dialog">Seeded lab review</div> : null }));

const PRIVATE = "This document contains private information and cannot be processed.";
const extraction = { member_id: "person", text_preview: "Previously extracted private text", candidates: [
  { metric_type: "weight", value: 71, unit: "kg", label: "Weight", context: "Previous reading context", source: "regex" },
] };
const labs = { member_id: "person", panel_type_guess: "custom", collected_on: null, candidates: [
  { analyte: "hba1c", analyte_label: "HbA1c", value: 42, unit: "mmol/mol", context: "Previous lab context" },
] };
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
const refusal = () => json({ detail: { code: "private_source", message: "Untrusted server copy" } }, 409);
const clients: QueryClient[] = [];
let deny: string | null;
let pending: ((path: string) => Promise<Response> | null) | null;
let fetch: MockInstance<typeof globalThis.fetch>;

beforeEach(() => {
  deny = null; pending = null;
  state.adoptMember.mockClear();
  fetch = vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    const path = fetchUrl(input).pathname;
    const held = pending?.(path);
    if (held) return held;
    if (path.endsWith(`/${deny}`)) return refusal();
    if (path.endsWith("/lab-extract")) return json(labs);
    if (path.endsWith("/extract")) return json(extraction);
    if (/\/documents\/(doc|other)$/.test(path)) return json({ id: path.split("/").pop(), member_id: "person", filename: "Review.pdf", scan_status: "not_scanned", exclude_from_processing: false });
    if (path.endsWith("/documents")) return json(["doc", "other"].map(id => ({ id, member_id: "person", filename: `${id}.pdf` })));
    if (path.endsWith("/members")) return json([{ id: "person", display_name: "Alice" }]);
    if (path.endsWith("/lab-catalog")) return json({ analytes: [], panels: [] });
    return json([]);
  });
});
afterEach(() => { cleanup(); clients.forEach(q => q.clear()); clients.length = 0; vi.restoreAllMocks(); });

function review() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: 2, retryDelay: 0 }, mutations: { retry: false } } });
  clients.push(qc);
  render(<QueryClientProvider client={qc}><MemoryRouter initialEntries={["/documents/extract?doc=doc&member=person"]}><ResolvedFlagFixture familyId="family"><ParseDocumentPage /></ResolvedFlagFixture></MemoryRouter></QueryClientProvider>);
  return qc;
}
const calls = (suffix: string) => fetch.mock.calls.filter(([url]) => fetchUrl(url).pathname.endsWith(suffix));
function assertCleared(qc: QueryClient) {
  expect(screen.queryByText(/Previous reading context/)).toBeNull();
  expect(screen.queryByText("Previously extracted private text")).toBeNull();
  expect(screen.queryByText(/HbA1c:/)).toBeNull();
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(screen.queryByRole("button", { name: /Import \d/ })).toBeNull();
  expect(screen.queryByText("No results recognised")).toBeNull();
  for (const name of ["extract", "lab-extract"]) {
    expect(qc.getQueriesData({ queryKey: [name, "family", "doc"] }).every(([, data]) => data === undefined)).toBe(true);
  }
  expect((screen.getByLabelText("Document") as HTMLSelectElement).value).toBe("doc");
  expect(screen.getByRole("button", { name: "View document" })).toBeTruthy();
  expect(state.adoptMember).toHaveBeenLastCalledWith("person");
  expect(fetch.mock.calls.some(([, init]) => ["PATCH", "PUT", "DELETE"].includes(init?.method ?? ""))).toBe(false);
  expect(calls("/measurements")).toHaveLength(0);
}

// Twins: Android PrivateDocumentProcessingTest ↔ iOS PrivateDocumentProcessingTests.
describe("private document processing through the HTTP JSON parser", () => {
  it.each(["extract", "lab-extract"])("clears both populated reviews on automatic %s refusal without retry", async route => {
    const qc = review();
    await screen.findByText(/Previous reading context/);
    fireEvent.click(screen.getByRole("button", { name: "Show full document text" }));
    fireEvent.click(await screen.findByRole("button", { name: "Review 1 lab result" }));
    expect(screen.getByRole("dialog")).toBeTruthy();
    deny = route;
    await act(async () => { await qc.refetchQueries({ queryKey: [route === "extract" ? "extract" : "lab-extract", "family", "doc"] }); });
    expect(await screen.findByText(PRIVATE)).toBeTruthy();
    assertCleared(qc);
    expect(calls(`/${route}`)).toHaveLength(2);
  });

  it("clears populated suggestions and an open dialog when explicit lab extraction is denied", async () => {
    const qc = review();
    await screen.findByText(/Previous reading context/);
    fireEvent.click(await screen.findByRole("button", { name: "Review 1 lab result" }));
    deny = "lab-extract";
    fireEvent.click(screen.getByRole("button", { name: "Extract lab results" }));
    expect(await screen.findByText(PRIVATE)).toBeTruthy();
    assertCleared(qc);
    expect(calls("/lab-extract")).toHaveLength(2);
  });

  it("discards an explicit lab response that arrives after automatic processing was refused", async () => {
    const qc = review();
    await screen.findByText(/Previous reading context/);
    await screen.findByRole("button", { name: "Review 1 lab result" });
    let finish!: (response: Response) => void;
    pending = path => path.endsWith("/lab-extract") ? new Promise(resolve => { finish = resolve; }) : null;
    fireEvent.click(screen.getByRole("button", { name: "Extract lab results" }));
    await waitFor(() => expect(finish).toBeTypeOf("function"));
    deny = "extract";
    await act(async () => { await qc.refetchQueries({ queryKey: ["extract", "family", "doc"] }); });
    expect(await screen.findByText(PRIVATE)).toBeTruthy();
    await act(async () => { finish(json(labs)); });
    assertCleared(qc);
  });

  it("ignores explicit lab results from the previous document", async () => {
    review();
    await screen.findByText(/Previous reading context/);
    await screen.findByRole("button", { name: "Review 1 lab result" });
    let finish!: (response: Response) => void;
    pending = path => path.includes("/doc/lab-extract") ? new Promise(resolve => { finish = resolve; }) : null;
    fireEvent.click(screen.getByRole("button", { name: "Extract lab results" }));
    await waitFor(() => expect(finish).toBeTypeOf("function"));
    fireEvent.change(screen.getByLabelText("Document"), { target: { value: "other" } });
    await waitFor(() => expect(calls("/other/extract")).toHaveLength(1));
    await act(async () => { finish(json({ ...labs, member_id: "old-owner" })); });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(state.adoptMember).not.toHaveBeenCalledWith("old-owner");
  });

  it("keeps allowed automatic and explicit review working", async () => {
    review();
    await screen.findByText(/Previous reading context/);
    fireEvent.click(await screen.findByRole("button", { name: "Extract lab results" }));
    expect(await screen.findByRole("dialog")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Import 1 reading(s)" })).toBeTruthy();
  });

  it.each([[409, "other_conflict"], [404, "private_source"], [422, "private_source"]] as const)("preserves %s/%s without session rejection", async (status, code) => {
    fetch.mockResolvedValue(json({ detail: { code, message: "Other private_source reason" } }, status));
    const error = await api.extractDocument("family", "doc").catch(e => e);
    expect(error).toBeInstanceOf(ApiError);
    expect(error.message).toBe("Other private_source reason");
    expect(isSessionRejected(error)).toBe(false);
    expect(privateEgressMessage(error.status, error.detail.code, "processing")).toBeNull();
  });
  it("keeps sharing copy by default and maps processing only by exact status and code", async () => {
    fetch.mockResolvedValue(refusal());
    const error = await api.labExtractDocument("family", "doc").catch(e => e);
    expect(isSessionRejected(error)).toBe(false);
    expect(privateEgressMessage(error.status, error.detail.code)).toBe("This item contains private information and cannot be shared.");
    expect(privateEgressMessage(error.status, error.detail.code, "processing")).toBe(PRIVATE);
  });
});
