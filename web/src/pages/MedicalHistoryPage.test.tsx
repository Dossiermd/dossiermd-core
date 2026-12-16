import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import type { MedicalRecord, Member } from "@/lib/types";
import { MedicalHistoryPage } from "./MedicalHistoryPage";

/**
 * Failed reads on Medical history. The pinned "Conditions & diagnoses" summary returned null on an empty
 * list — right for a person with no diagnoses, and silently wrong over a records read that FAILED:
 * the page's problem list just vanished. And a failed roster left the page on a skeleton for good,
 * because queries do not retry and a rejected read is not loading either.
 */

vi.mock("@/providers/UnitProvider", async original => ({
  ...await original<typeof import("@/providers/UnitProvider")>(),
  useUnit: () => ({ activeUnit: { id: "f1", name: "Doe", role: "owner" } }),
}));
vi.mock("@/providers/AuthProvider", async original => ({
  ...await original<typeof import("@/providers/AuthProvider")>(), useAuth: () => ({ user: { id: "u1" } }) }));
vi.mock("@/lib/memberRoute", () => ({ useMemberRoute: () => ({ activeMember: "m1" }) }));
vi.mock("@/lib/onboarding", () => ({ useShouldShowSetup: () => false }));
// Leaves with reads of their own; PersonTimeline has its own tests (PersonReadCards.test.tsx).
vi.mock("@/components/PersonTimeline", () => ({ PersonTimeline: () => null }));
vi.mock("@/components/PageSetup", () => ({ PageSetup: () => null }));
vi.mock("@/components/AddRecordDialog", () => ({ AddRecordDialog: () => null }));
vi.mock("@/components/RecordDetailDialog", () => ({ RecordDetailDialog: () => null }));
vi.mock("@/lib/api", async (original) => {
  const actual = await original<typeof import("@/lib/api")>();
  return { ...actual, api: { ...actual.api, listMembers: vi.fn(), listRecords: vi.fn() } };
});

const me = { id: "m1", display_name: "Robin", user_id: "u1", is_self: true } as Member;
const asthma = {
  id: "r1",
  member_id: "m1",
  record_type: "condition",
  title: "Asthma",
  occurred_on: "2024-03-01",
  ended_on: null,
} as MedicalRecord;

function page() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  render(
    <QueryClientProvider client={client}><ResolvedFlagFixture familyId="f1" userId="u1">
      <MemoryRouter>
        <MedicalHistoryPage />
      </MemoryRouter>
    </ResolvedFlagFixture></QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.mocked(api.listMembers).mockReset().mockResolvedValue([me]);
  vi.mocked(api.listRecords).mockReset().mockResolvedValue([asthma]);
});
afterEach(() => cleanup());

describe("MedicalHistoryPage over failed reads", () => {
  it("says the conditions didn't load instead of silently dropping the problem list", async () => {
    vi.mocked(api.listRecords).mockRejectedValue(new Error("network unavailable"));
    page();
    const pinned = await screen.findByRole("region", { name: "Conditions and diagnoses" });
    expect(pinned.textContent).toContain(
      "We can't tell you about this person's conditions yet — this didn't load. Nothing has been lost.",
    );

    vi.mocked(api.listRecords).mockResolvedValue([asthma]);
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("Asthma")).toBeTruthy();
  });

  it("offers Try again when the roster failed, instead of a skeleton that never ends", async () => {
    vi.mocked(api.listMembers).mockRejectedValue(new Error("network unavailable"));
    page();
    expect(
      await screen.findByText(
        "We can't tell you about this medical history yet — this didn't load. Nothing has been lost.",
      ),
    ).toBeTruthy();

    vi.mocked(api.listMembers).mockResolvedValue([me]);
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("Asthma")).toBeTruthy();
  });

  it("renders no pinned section for a person whose records landed with no diagnoses", async () => {
    vi.mocked(api.listRecords).mockResolvedValue([]);
    page();
    await screen.findByRole("region", { name: "Full timeline" });
    await waitFor(() => expect(api.listRecords).toHaveBeenCalled());
    await act(async () => {}); // let the landed read render
    expect(screen.queryByRole("region", { name: "Conditions and diagnoses" })).toBeNull();
    expect(screen.queryByText(/We can't tell you about/)).toBeNull();
  });
});
