import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { RenameDocumentDialog } from "./DocumentRowRenameDialog";
import { api } from "@/lib/api";
import type { DocumentMeta } from "@/lib/types";

const doc = {
  id: "document-1", member_id: "person-1", filename: "987hsdf98.pdf",
  display_name: null, content_type: "application/pdf", tags: [],
  collection_id: null, size_bytes: 1000, document_type: "sleep_study",
  document_date: null, exclude_from_processing: false, parse_status: "skipped",
  extracted_count: 0, created_at: "2026-09-01T00:00:00Z", linked_record_ids: [],
} satisfies DocumentMeta;

afterEach(() => vi.restoreAllMocks());

function show(document: DocumentMeta = doc) {
  const qc = new QueryClient();
  qc.setQueryData(["document", "family-1", document.id], document);
  qc.setQueryData(["documents", "family-1"], [document]);
  const invalidate = vi.spyOn(qc, "invalidateQueries");
  render(<QueryClientProvider client={qc}>
    <RenameDocumentDialog familyId="family-1" doc={document} />
  </QueryClientProvider>);
  fireEvent.click(screen.getByRole("button", { name: /rename/i }));
  return { qc, invalidate };
}

describe("document rename", () => {
  it("updates paged picker caches alongside array lists after a successful rename", async () => {
    const updated = { ...doc, display_name: "Sleep test results" };
    vi.spyOn(api, "updateDocument").mockResolvedValue(updated);
    const { qc } = show();
    const other = { ...doc, id: "document-2" };
    const pickerKey = ["documents", "family-1", "person-1", "explanation-picker"];
    qc.setQueryData(pickerKey, { pages: [[other], [doc]], pageParams: [0, 200] });
    fireEvent.change(screen.getByRole("textbox", { name: "Document name" }), {
      target: { value: "Sleep test results" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save name" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(screen.queryByRole("alert")).toBeNull();
    expect(qc.getQueryData(["documents", "family-1"])).toEqual([updated]);
    expect(qc.getQueryData(pickerKey)).toEqual({ pages: [[other], [updated]], pageParams: [0, 200] });
  });

  it("saves a custom name and refreshes both detail and lists without changing the filename", async () => {
    const updated = { ...doc, display_name: "Sleep test results" };
    const save = vi.spyOn(api, "updateDocument").mockResolvedValue(updated);
    const { qc, invalidate } = show();
    fireEvent.change(screen.getByRole("textbox", { name: "Document name" }), {
      target: { value: "Sleep test results" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save name" }));
    await waitFor(() => expect(save).toHaveBeenCalledWith("family-1", doc.id, {
      display_name: "Sleep test results",
    }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(qc.getQueryData(["document", "family-1", doc.id])).toEqual(updated);
    expect(qc.getQueryData(["documents", "family-1"])).toEqual([updated]);
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["documents", "family-1"] });
  });

  it("keeps the typed name and shows an inline error when saving fails", async () => {
    vi.spyOn(api, "updateDocument").mockRejectedValue(new Error("failed"));
    show({ ...doc, display_name: "Old name" });
    const input = screen.getByRole("textbox", { name: "Document name" });
    expect((input as HTMLInputElement).value).toBe("Old name");
    fireEvent.change(input, { target: { value: "Sleep results" } });
    fireEvent.click(screen.getByRole("button", { name: "Save name" }));
    expect((await screen.findByRole("alert")).textContent).toContain("Could not save the name");
    expect((input as HTMLInputElement).value).toBe("Sleep results");
    expect(screen.getByRole("dialog")).toBeTruthy();
  });

  it("does not send a blank name", () => {
    const save = vi.spyOn(api, "updateDocument");
    show();
    fireEvent.change(screen.getByRole("textbox", { name: "Document name" }), { target: { value: "  " } });
    const button = screen.getByRole("button", { name: "Save name" });
    expect((button as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(button);
    expect(save).not.toHaveBeenCalled();
  });
});
