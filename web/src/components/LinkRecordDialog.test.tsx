import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api, ApiError } from "@/lib/api";
import type { DocumentCollection, MedicalRecord } from "@/lib/types";
import { LinkRecordDialog } from "./LinkRecordDialog";

const toast = vi.hoisted(() => ({ error: vi.fn(), success: vi.fn() }));
vi.mock("sonner", () => ({ toast }));
const unit = vi.hoisted(() => ({ role: "member" }));
vi.mock("@/providers/UnitProvider", async (original) => ({
  ...(await original<typeof import("@/providers/UnitProvider")>()),
  useUnit: () => ({ activeUnit: { id: "family-1", role: unit.role } }),
}));

const records = [
  { id: "rec-1", member_id: "alex", record_type: "condition", title: "Asthma" },
  { id: "rec-2", member_id: "alex", record_type: "medication", title: "Inhaler" },
] as MedicalRecord[];
const study = {
  id: "study", member_id: "alex", name: "MRI study", document_type: "imaging",
  collection_date: null, document_count: 1, size_bytes: 1, created_at: "2026-10-20T00:00:00Z",
  linked_record_ids: ["rec-1"],
} as DocumentCollection;

function mount(onOpenRecord?: (r: MedicalRecord) => void) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  // A non-list entry under the shared prefix must survive the list patch.
  qc.setQueryData(["collections", "family-1", "meta"], { total: 1 });
  qc.setQueryData(["collections", "family-1"], [study]);
  render(
    <QueryClientProvider client={qc}>
      <LinkRecordDialog familyId="family-1" collection={study} records={records} onOpenRecord={onOpenRecord} />
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Records (1)" }));
  return qc;
}

afterEach(() => {
  vi.restoreAllMocks();
  toast.error.mockReset();
  unit.role = "member";
});

describe("LinkRecordDialog in collection mode", () => {
  it("links a whole study through the collection route and patches only list caches", async () => {
    vi.spyOn(api, "linkCollection").mockResolvedValue(undefined as never);
    const qc = mount();
    fireEvent.change(screen.getByRole("combobox", { name: "Record" }), { target: { value: "rec-2" } });
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Link" })));
    expect(api.linkCollection).toHaveBeenCalledWith("family-1", "study", "rec-2");
    expect(qc.getQueryData(["collections", "family-1", "meta"])).toEqual({ total: 1 });
    expect((qc.getQueryData(["collections", "family-1"]) as DocumentCollection[])[0].linked_record_ids)
      .toEqual(["rec-1", "rec-2"]);
  });

  it("keeps the link and says so when an unlink is refused", async () => {
    vi.spyOn(api, "unlinkCollection").mockRejectedValue(new ApiError(503, "Service unavailable"));
    const qc = mount();
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Unlink" })));
    await waitFor(() => expect(toast.error).toHaveBeenCalled());
    expect((qc.getQueryData(["collections", "family-1"]) as DocumentCollection[])[0].linked_record_ids)
      .toEqual(["rec-1"]);
  });

  it("closes itself before opening a linked record's detail", () => {
    const opened: string[] = [];
    mount((r) => opened.push(r.id));
    fireEvent.click(screen.getByRole("button", { name: "Asthma · Condition" }));
    expect(opened).toEqual(["rec-1"]);
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("gives a viewer the read list only: no link, unlink or picker", () => {
    unit.role = "viewer";
    const opened: string[] = [];
    mount((r) => opened.push(r.id));
    expect(screen.queryByRole("button", { name: "Unlink" })).toBeNull();
    expect(screen.queryByRole("combobox", { name: "Record" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Asthma · Condition" }));
    expect(opened).toEqual(["rec-1"]);
  });
});
