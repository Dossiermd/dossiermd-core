import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { DocumentRow } from "./DocumentRow";
import type { DocumentMeta } from "@/lib/types";

const permissions = vi.hoisted(() => ({ canEdit: true }));
vi.mock("@/lib/roles", () => ({ useUnitRole: () => permissions }));
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "user-1" } }) }));
vi.mock("@/lib/featureFlags", () => ({ useFeatureFlags: () => () => false }));
vi.mock("@/components/record-explanations/UnderstandRecordButton", () => ({ UnderstandRecordButton: () => null }));

const doc = {
  id: "document-1", member_id: "person-1", filename: "987hsdf98.pdf",
  display_name: "Sleep test results", content_type: "application/pdf", tags: [],
  collection_id: null, size_bytes: 1000, document_type: "sleep_study",
  document_date: null, exclude_from_processing: false, parse_status: "skipped",
  extracted_count: 0, created_at: "2026-09-01T00:00:00Z", linked_record_ids: [],
} satisfies DocumentMeta;

function show() {
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter>
    <DocumentRow familyId="family-1" doc={doc} />
  </MemoryRouter></QueryClientProvider>);
}

beforeEach(() => { permissions.canEdit = true; });

describe("the canonical document row's name", () => {
  it("shows the custom name and opens its shared rename form", () => {
    show();
    expect(screen.getByRole("link", { name: "Sleep test results" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Rename Sleep test results" }));
    expect(screen.getByRole("dialog")).toBeTruthy();
    expect((screen.getByRole("textbox", { name: "Document name" }) as HTMLInputElement).value)
      .toBe("Sleep test results");
  });

  it("keeps rename hidden for a read-only viewer", () => {
    permissions.canEdit = false;
    show();
    expect(screen.getByRole("link", { name: "Sleep test results" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: /rename/i })).toBeNull();
  });
});
