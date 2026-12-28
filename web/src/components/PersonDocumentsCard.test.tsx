import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { PersonDocumentsCard } from "./PersonDocumentsCard";
import { documentConditionOptions } from "@/lib/documentLinks";
import type { DocumentMeta, MedicalRecord, Member } from "@/lib/types";

const shared = vi.hoisted(() => ({ presets: [] as string[][] }));
vi.mock("@/lib/featureFlags", () => ({ useFeatureFlags: () => () => true, useOptionalOperatorFlag: () => null }));
vi.mock("@/providers/UnitProvider", async (original) => ({
  ...(await original<typeof import("@/providers/UnitProvider")>()),
  useUnit: () => ({ activeUnit: { id: "family-1", role: "owner" } }),
}));
vi.mock("@/components/WriteGate", () => ({
  WriteGate: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));
vi.mock("@/components/record-explanations/UnderstandRecordButton", () => ({
  UnderstandRecordButton: () => null,
}));
vi.mock("@/components/ReportShareDialog", () => ({
  ReportShareDialog: ({ presetConditionIds }: { presetConditionIds: string[] }) => {
    shared.presets.push(presetConditionIds);
    return null;
  },
}));

const alex = { id: "alex", display_name: "Alex Morgan" } as Member;
const sam = { id: "sam", display_name: "Sam Morgan" } as Member;
const record = (id: string, member_id: string, title: string, occurred_on: string | null) =>
  ({
    id,
    member_id,
    record_type: "condition",
    title,
    occurred_on,
    occurred_on_approximate: false,
  }) as MedicalRecord;
const records = [
  record("rec-alex-2020", "alex", "Asthma", "2020-04-03"),
  record("rec-alex-2021", "alex", "Asthma", "2021-05-06"),
  // Defensively returned by a server for the wrong person: must never become a chip.
  record("rec-sam", "sam", "Sam-only condition", null),
];
const doc = (id: string, name: string, linked: string[], member_id = "alex") =>
  ({
    id,
    member_id,
    collection_id: null,
    filename: `${id}.pdf`,
    display_name: name,
    content_type: "application/pdf",
    size_bytes: 10,
    scan_status: "clean",
    document_type: "letter",
    document_date: "2021-06-01",
    exclude_from_processing: false,
    parse_status: "skipped",
    extracted_count: 0,
    created_at: "2021-06-01T00:00:00Z",
    linked_record_ids: linked,
    tags: [],
  }) as DocumentMeta;
const documents = [
  doc("d1", "Alex linked letter", ["rec-alex-2020"]),
  doc("d2", "Other condition letter", ["rec-alex-2021"]),
];

const renderCard = (member: Member, docs = documents, rows = records, whole = true) => (
  <QueryClientProvider client={new QueryClient()}>
    <MemoryRouter>
      <PersonDocumentsCard
        familyId="family-1"
        member={member}
        documents={docs}
        collections={[]}
        records={rows}
        recordsWhole={whole}
      />
    </MemoryRouter>
  </QueryClientProvider>
);

describe("PersonDocumentsCard condition chips", () => {
  it("shows the library's two distinct dated labels, filters by record ID, scopes to the person", () => {
    const options = documentConditionOptions(records, [alex], alex.id);
    expect(new Set(options.map((o) => o.label)).size).toBe(2);
    const { rerender } = render(renderCard(alex));
    for (const option of options) {
      expect(screen.getByRole("button", { name: option.label })).toBeTruthy();
    }
    expect(screen.queryByRole("button", { name: /Sam-only condition/ })).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: options[0].label }));
    expect(screen.getByText("Alex linked letter")).toBeTruthy();
    expect(screen.queryByText("Other condition letter")).toBeNull();
    expect(shared.presets[shared.presets.length - 1]).toEqual(["rec-alex-2020"]);

    fireEvent.click(screen.getByRole("button", { name: options[1].label }));
    expect(screen.getByText("Other condition letter")).toBeTruthy();
    expect(shared.presets[shared.presets.length - 1]).toEqual(["rec-alex-2020", "rec-alex-2021"]);

    // Another person: the old IDs cannot hide their documents or reach their share.
    rerender(renderCard(sam, [doc("d3", "Sam letter", [], "sam")]));
    expect(screen.getByText("Sam letter")).toBeTruthy();
    expect(shared.presets[shared.presets.length - 1]).toEqual([]);
    expect(screen.getByRole("button", { name: "Sam-only condition" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: options[0].label })).toBeNull();
  });

  // None picked means everything is shared.
  it("keeps a picked condition until a whole read of the records drops it", () => {
    const { rerender } = render(renderCard(alex));
    fireEvent.click(screen.getByRole("button", { name: documentConditionOptions(records, [alex], alex.id)[0].label }));
    rerender(renderCard(alex, documents, [], false));
    expect(shared.presets[shared.presets.length - 1]).toEqual(["rec-alex-2020"]);
    // Still there to clear by hand.
    expect(screen.getByRole("button", { name: "All" })).toBeTruthy();
    rerender(renderCard(alex, documents, []));
    expect(shared.presets[shared.presets.length - 1]).toEqual([]);
  });
});
