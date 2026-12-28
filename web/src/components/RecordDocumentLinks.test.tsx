import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api, ApiError } from "@/lib/api";
import { clearPrivateOmitted, notePrivateOmitted, PRIVATE_OMITTED_MESSAGE } from "@/lib/privateOmitted";
import type { DocumentMeta } from "@/lib/types";
import { cleanupFlagHarness, renderFlagHarness } from "@/test/featureFlagHarness";
import { RecordDocumentLinks } from "./RecordDocumentLinks";

const doc = (id: string, display_name: string, extra: Partial<DocumentMeta> = {}) =>
  ({ id, member_id: "member-a", collection_id: null, filename: `${id}.pdf`, display_name,
    content_type: "application/pdf", size_bytes: 10, scan_status: "clean", document_type: "letter",
    document_date: null, exclude_from_processing: false, parse_status: "skipped", extracted_count: 0,
    created_at: "2026-10-20T00:00:00Z", linked_record_ids: ["record-a"], tags: [], ...extra }) as DocumentMeta;
const study = {
  id: "study", member_id: "member-a", name: "MRI study", document_type: "imaging",
  collection_date: "2020-04-03", document_count: 2, size_bytes: 20,
  created_at: "2026-10-20T00:00:00Z", linked_record_ids: ["record-a"],
};

function stub(read: () => Promise<unknown>) {
  vi.spyOn(api, "featureFlags").mockResolvedValue({ documents: true });
  vi.spyOn(api, "recordDocumentLinks").mockImplementation(read as never);
  vi.spyOn(api, "downloadDocument");
}

afterEach(() => {
  cleanupFlagHarness();
  clearPrivateOmitted();
});

describe("RecordDocumentLinks", () => {
  it("links each document and study to its own detail page; a linked study hides its slices", async () => {
    stub(async () => ({
      documents: [
        doc("loose-document", "Clinic letter"),
        doc("slice-001", "slice-001", { collection_id: "study" }),
        doc("missing", "Imported letter", { file_available: false, scan_status: "blocked" }),
      ],
      collections: [study],
    }));
    renderFlagHarness(<RecordDocumentLinks familyId="family-a" recordId="record-a" />);
    const letter = await screen.findByRole("link", { name: /Clinic letter/ });
    expect(letter.getAttribute("href")).toBe("/documents/loose-document");
    expect(screen.getByRole("link", { name: /MRI study/ }).getAttribute("href")).toBe("/collections/study");
    expect(screen.queryByRole("link", { name: /slice-001/ })).toBeNull();
    // A metadata-only original stays navigable, with honest copy, never "Removed".
    expect(screen.getByRole("link", { name: /Imported letter/ })).toBeTruthy();
    expect(screen.getByText("Original not included")).toBeTruthy();
    expect(screen.queryByText("Removed")).toBeNull();
    expect(api.downloadDocument).not.toHaveBeenCalled();
    expect(vi.mocked(api.recordDocumentLinks).mock.calls[0].slice(0, 2)).toEqual(["family-a", "record-a"]);
  });

  it("says a failed read failed, with Retry, never that nothing is linked", async () => {
    let fail = true;
    stub(async () => {
      if (fail) throw new ApiError(503, "unavailable");
      return { documents: [], collections: [] };
    });
    renderFlagHarness(<RecordDocumentLinks familyId="family-a" recordId="record-a" />);
    expect(await screen.findByText("Could not load linked documents. Try again.")).toBeTruthy();
    expect(screen.queryByText("No linked documents.")).toBeNull();
    fail = false;
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Retry" })));
    await waitFor(() => expect(screen.getByText("No linked documents.")).toBeTruthy());
  });

  it("says private files were left out of this record, never that nothing is linked", async () => {
    stub(async () => ({ documents: [], collections: [] }));
    const other = "/families/family-a/records/11111111-2222-3333-4444-555555555555/document-links";
    const own = "/families/family-a/records/record-a/document-links";
    notePrivateOmitted(other, true);
    renderFlagHarness(<RecordDocumentLinks familyId="family-a" recordId="record-a" />);
    expect(await screen.findByText("No linked documents.")).toBeTruthy();
    act(() => notePrivateOmitted(own, true));
    expect(screen.getByText(PRIVATE_OMITTED_MESSAGE)).toBeTruthy();
    expect(screen.queryByText("No linked documents.")).toBeNull();
  });

  it("asks nothing when the documents domain is off", async () => {
    vi.spyOn(api, "featureFlags").mockResolvedValue({ documents: false });
    vi.spyOn(api, "recordDocumentLinks");
    renderFlagHarness(<RecordDocumentLinks familyId="family-a" recordId="record-a" />);
    await act(async () => {});
    expect(api.recordDocumentLinks).not.toHaveBeenCalled();
    expect(screen.queryByText("Linked documents")).toBeNull();
  });
});
