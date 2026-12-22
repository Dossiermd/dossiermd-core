import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { toast } from "sonner";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, ApiError } from "@/lib/api";
import { cleanupFlagHarness, renderFlagHarness } from "@/test/featureFlagHarness";
import type { DocumentMeta, MedicalRecord, Member } from "@/lib/types";
import { DocumentsPage } from "./DocumentsPage";

vi.mock("@/components/record-explanations/UnderstandRecordButton", () => ({
  UnderstandRecordButton: () => null,
}));

const person = (id: string, display_name: string, is_self = false) =>
  ({ id, display_name, relationship_label: null, sex: null, birth_year: null, birth_date: null,
    is_deceased: false, deceased_on: null, deceased_on_approximate: false, blood_type: null,
    is_self, user_id: is_self ? "user-a" : null, has_photo: false, linked_unit_name: null }) as Member;
const alex = person("alex", "Alex Morgan", true);
const sam = person("sam", "Sam Morgan");
const condition = (id: string, member_id: string, title = "Essential hypertension") =>
  ({ id, member_id, record_type: "condition", title, occurred_on: null,
    occurred_on_approximate: false }) as MedicalRecord;
const records = [
  condition("rec-alex", "alex"),
  condition("rec-alex-asthma", "alex", "Asthma"),
  condition("rec-sam", "sam"),
];
const letter = (id: string, member_id: string, name: string, linked: string[]) =>
  ({ id, member_id, collection_id: null, filename: `${id}.pdf`, display_name: name,
    content_type: "application/pdf", size_bytes: 10, scan_status: "clean", document_type: "letter",
    document_date: null, exclude_from_processing: false, parse_status: "skipped", extracted_count: 0,
    created_at: "2026-10-20T00:00:00Z", linked_record_ids: linked, tags: [] }) as DocumentMeta;
const letters = [
  letter("d-alex", "alex", "Alex letter", ["rec-alex"]),
  letter("d-alex-asthma", "alex", "Alex asthma letter", ["rec-alex-asthma"]),
  letter("d-sam", "sam", "Sam letter", ["rec-sam"]),
];

function stub(recordsRead?: () => Promise<MedicalRecord[]>) {
  vi.spyOn(api, "featureFlags").mockResolvedValue({ documents: true });
  vi.spyOn(api, "listMembers").mockResolvedValue([alex, sam]);
  vi.spyOn(api, "unitUsage").mockResolvedValue({ member_seats: null, user_seats: null, members: 2, users: 1 } as never);
  vi.spyOn(api, "listNotifications").mockResolvedValue([]);
  vi.spyOn(api, "listCollections").mockResolvedValue([]);
  vi.spyOn(api, "listDocuments").mockImplementation(async (_family, filters) =>
    letters.filter((d) => !filters?.member_id || d.member_id === filters.member_id));
  // A server that ignores the member filter: the page must still scope defensively.
  vi.spyOn(api, "listRecords").mockImplementation(recordsRead ?? (async () => records));
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-10-20T12:00:00Z"));
});
afterEach(cleanupFlagHarness);

describe("DocumentsPage delete", () => {
  it("removes the document from plain and paginated lists and says so", async () => {
    stub();
    const remove = vi.spyOn(api, "deleteDocument").mockResolvedValue(undefined as never);
    const success = vi.spyOn(toast, "success");
    const picker = ["documents", "family-a", "alex", "explanation-picker"];
    const { client } = renderFlagHarness(<DocumentsPage />, { domains: true, path: "/documents?member=alex",
      seed: (qc) => qc.setQueryData(picker, { pages: [[letters[1]], [letters[0]]], pageParams: [0, 200] }) });
    fireEvent.click(await screen.findByRole("button", { name: "Delete Alex letter" }));
    vi.mocked(api.listDocuments).mockReturnValue(new Promise(() => {}));
    fireEvent.click(await screen.findByRole("button", { name: "Delete" }));
    await waitFor(() => expect(success).toHaveBeenCalledWith("Document deleted"));
    expect(remove).toHaveBeenCalledWith("family-a", "d-alex");
    expect(client.getQueryData(picker)).toEqual({ pages: [[letters[1]], []], pageParams: [0, 200] });
    await waitFor(() => expect(screen.queryByText("Alex letter")).toBeNull());
    expect(screen.getByText("Alex asthma letter")).toBeTruthy();
  });
});

describe("DocumentsPage condition chips", () => {
  it("filters the addressed person's documents by record ID", async () => {
    stub();
    renderFlagHarness(<DocumentsPage />, { domains: true, path: "/documents?member=alex" });
    const chip = await screen.findByRole("button", { name: "Essential hypertension" });
    expect(await screen.findByText("Alex asthma letter")).toBeTruthy();
    // The same-titled record of another person, returned by a careless server, is no chip.
    expect(screen.getAllByRole("button", { name: "Essential hypertension" })).toHaveLength(1);
    fireEvent.click(chip);
    expect(screen.getByText("Alex letter")).toBeTruthy();
    expect(screen.queryByText("Alex asthma letter")).toBeNull();
  });

  it("asks only for the addressed person's records and never offers another person's chip", async () => {
    stub();
    renderFlagHarness(<DocumentsPage />, { domains: true, path: "/documents?member=sam" });
    expect(await screen.findByRole("button", { name: "Essential hypertension" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Alex Morgan/ })).toBeNull();
    for (const [, params] of vi.mocked(api.listRecords).mock.calls) {
      expect(params?.member_id).toBe("sam");
    }
  });

  it("shows a retry state, not an empty filter set, when the records read fails", async () => {
    let fail = true;
    stub(async () => {
      if (fail) throw new ApiError(503, "unavailable");
      return records;
    });
    renderFlagHarness(<DocumentsPage />, { domains: true, path: "/documents?member=alex" });
    expect(await screen.findByText("Could not load condition filters. Try again.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Essential hypertension/ })).toBeNull();
    fail = false;
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Retry" })));
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Essential hypertension" })).toBeTruthy(),
    );
    expect(screen.queryByText("Could not load condition filters. Try again.")).toBeNull();
  });
});
