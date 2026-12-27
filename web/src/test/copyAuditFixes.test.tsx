import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { RECORD_TYPE_LABELS } from "@/components/RecordForm";
import { recordVocabulary } from "@/lib/records";
import { DataQualityPage } from "@/pages/DataQualityPage";
import { GeneticsPage } from "@/pages/GeneticsPage";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";

vi.mock("@/providers/AuthProvider", () => ({
  useAuth: () => ({ user: { id: "u1", display_name: "Alex Morgan" } }),
}));

vi.mock("@/providers/UnitProvider", () => ({
  useUnit: () => ({ activeUnit: { id: "f1", name: "Morgan family" } }),
}));

vi.mock("@/lib/roles", () => ({
  useUnitRole: () => ({ canEdit: true, canManage: true, role: "owner" }),
}));

vi.mock("@/lib/featureFlags", async (original) => {
  const actual = await original<typeof import("@/lib/featureFlags")>();
  return {
    ...actual,
    useFeatureFlags: () => ({ flag: () => true, raw: {} }),
    useFeatureFlagState: () => ({ flag: () => true, raw: {} }),
    useFeatureReadGate: () => ({ allowed: true, scopeKey: ["f", 0, "u1", "f1", 0], version: 0, assertCurrent: () => {} }),
  };
});

vi.mock("@/lib/api", async (original) => {
  const actual = await original<typeof import("@/lib/api")>();
  return {
    ...actual,
    api: {
      ...actual.api,
      listMembers: vi.fn().mockResolvedValue([
        { id: "m1", display_name: "Alex Morgan", is_self: true, role: "self" },
      ]),
      listGeneticVariants: vi.fn().mockResolvedValue({ items: [], has_more: false, next_cursor: null }),
      getDataQuality: vi.fn().mockResolvedValue({
        members: [],
        documents_failed: 0,
        documents_pending: 0,
        documents_unassigned: 0,
        unlinked_relatives: 0,
        missing_birth_year: 0,
        missing_sex: 0,
        overdue_reminders: 0,
      }),
    },
  };
});

afterEach(cleanup);

function wrap(ui: React.ReactElement) {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>
        <ActiveMemberProvider>{ui}</ActiveMemberProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("Track 1 copy, jargon, and spelling regressions", () => {
  it("uses British spelling Immunisation in record vocabulary and form labels", () => {
    expect(RECORD_TYPE_LABELS.immunization).toBe("Immunisation");
    expect(recordVocabulary("immunization").statusFallback).toBe("Immunisation");
  });

  it("explains freshness legend without typographic em-dash jargon", async () => {
    wrap(<DataQualityPage />);
    expect(await screen.findByText(/means not tracked yet/i)).toBeTruthy();
    expect(screen.queryByText(/em-dash/i)).toBeNull();
  });

  it("avoids leaking internal Tier-2 jargon in the Genetics add dialog", async () => {
    wrap(<GeneticsPage />);
    const addButton = await screen.findByRole("button", { name: /add variant/i });
    await userEvent.click(addButton);
    expect(await screen.findByText(/stays private/i)).toBeTruthy();
    expect(screen.queryByText(/Tier-2/i)).toBeNull();
  });
});
