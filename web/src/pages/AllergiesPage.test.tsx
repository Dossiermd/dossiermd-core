import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import type { MedicalRecord, Member } from "@/lib/types";
import { AllergiesPage } from "./AllergiesPage";

/**
 * Failed reads on the Allergies page. Queries do not retry, so a REJECTED read is not loading:
 * a failed records read fell through `records.data ?? []` to "No known allergies or intolerances
 * recorded" — a false clinical negative — and a failed (or still pending) people read left the
 * person as `""`, which listed EVERY family member's allergies, unnamed, under the header's name.
 */
let globalMember = "";
vi.mock("@/providers/UnitProvider", async original => ({
  ...await original<typeof import("@/providers/UnitProvider")>(),
  useUnit: () => ({ activeUnit: { id: "f1", name: "Doe", role: "owner" } }),
}));
vi.mock("@/providers/AuthProvider", async original => ({
  ...await original<typeof import("@/providers/AuthProvider")>(), useAuth: () => ({ user: { id: "u1" } }) }));
vi.mock("@/providers/ActiveMemberProvider", () => ({
  useActiveMember: () => ({
    activeMemberId: globalMember,
    adoptMember: () => {},
    setPageNavigator: () => {},
  }),
}));
vi.mock("@/components/AddRecordDialog", () => ({
  AddRecordDialog: () => <button type="button">Add record</button>,
}));
vi.mock("@/components/RecordDetailDialog", () => ({ RecordDetailDialog: () => null }));
vi.mock("@/lib/api", async (original) => {
  const actual = await original<typeof import("@/lib/api")>();
  return { ...actual, api: { ...actual.api, listMembers: vi.fn(), listRecords: vi.fn() } };
});

const jane = { id: "m1", display_name: "Jane Doe", is_self: true, user_id: "u1" } as Member;
const john = { id: "m2", display_name: "John Doe", is_self: false, user_id: null } as Member;
const allergy = (id: string, member_id: string, title: string) =>
  ({ id, member_id, record_type: "allergy", title, details: {}, ended_on: null }) as MedicalRecord;
const records = [allergy("r1", "m1", "Penicillin"), allergy("r2", "m2", "Peanuts")];
const NO_ALLERGIES = /No known allergies or intolerances recorded/;

function page() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  render(
    <QueryClientProvider client={client}><ResolvedFlagFixture familyId="f1" userId="u1">
      <MemoryRouter>
        <AllergiesPage />
      </MemoryRouter>
    </ResolvedFlagFixture></QueryClientProvider>,
  );
}

beforeEach(() => {
  globalMember = "";
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("AllergiesPage over failed reads", () => {
  it("allergiesWithUnknownMembersIsNotFamilyWide: a failed people read lists nobody's allergies", async () => {
    vi.mocked(api.listMembers).mockRejectedValue(new Error("network unavailable"));
    vi.mocked(api.listRecords).mockResolvedValue(records as never);
    page();
    const retry = await screen.findByRole("button", { name: "Try again" });
    expect(screen.getByRole("alert").textContent).toMatch(/people in this household/);
    // Neither person's allergy may be shown under a person the page cannot name…
    expect(screen.queryByText("Penicillin")).toBeNull();
    expect(screen.queryByText("Peanuts")).toBeNull();
    // …and nothing may claim there are none.
    expect(screen.queryByText(NO_ALLERGIES)).toBeNull();

    vi.mocked(api.listMembers).mockResolvedValue([jane, john] as never);
    await userEvent.click(retry);
    expect(await screen.findByText("Penicillin")).toBeTruthy();
    expect(screen.queryByText("Peanuts")).toBeNull();
  });

  it("lists nobody's allergies while the people read is still pending", async () => {
    vi.mocked(api.listMembers).mockReturnValue(new Promise(() => {}) as never);
    vi.mocked(api.listRecords).mockResolvedValue(records as never);
    page();
    await waitFor(() => expect(api.listRecords).toHaveBeenCalled());
    // Give the records read time to land and render if it were going to.
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByText("Penicillin")).toBeNull();
    expect(screen.queryByText("Peanuts")).toBeNull();
    expect(screen.queryByText(NO_ALLERGIES)).toBeNull();
  });

  it("does not say 'No known allergies' when the records read failed", async () => {
    globalMember = "m1";
    vi.mocked(api.listMembers).mockResolvedValue([jane, john] as never);
    vi.mocked(api.listRecords).mockRejectedValue(new Error("network unavailable"));
    page();
    expect(
      await screen.findByText(/We can't tell you about this person's allergies yet/),
    ).toBeTruthy();
    expect(screen.queryByText(NO_ALLERGIES)).toBeNull();

    vi.mocked(api.listRecords).mockResolvedValue([] as never);
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText(NO_ALLERGIES)).toBeTruthy();
  });

  it("does not say 'No known allergies' while the records read is pending", async () => {
    globalMember = "m1";
    vi.mocked(api.listMembers).mockResolvedValue([jane, john] as never);
    vi.mocked(api.listRecords).mockReturnValue(new Promise(() => {}) as never);
    page();
    await waitFor(() => expect(api.listRecords).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByText(NO_ALLERGIES)).toBeNull();
  });

  it("shows an allergy older than the newest 2,000 records", async () => {
    globalMember = "m1";
    vi.mocked(api.listMembers).mockResolvedValue([jane, john] as never);
    const rows = [
      ...Array.from({ length: 2_100 }, (_, i) => ({ ...allergy(`v${i}`, "m1", `Visit ${i}`), record_type: "visit" })),
      allergy("old", "m1", "Penicillin"),
    ];
    // The server's cap: 2,000 rows unless the caller asks for a later page.
    vi.mocked(api.listRecords).mockImplementation(async (_family, page) =>
      rows.slice(page?.offset ?? 0, (page?.offset ?? 0) + (page?.limit ?? 2_000)) as never);
    page();
    expect(await screen.findByText("Penicillin")).toBeTruthy();
    expect(screen.queryByText(NO_ALLERGIES)).toBeNull();
  });

  it("shows only the person's own allergies once both reads land", async () => {
    globalMember = "m2";
    vi.mocked(api.listMembers).mockResolvedValue([jane, john] as never);
    vi.mocked(api.listRecords).mockResolvedValue(records as never);
    page();
    expect(await screen.findByText("Peanuts")).toBeTruthy();
    expect(screen.queryByText("Penicillin")).toBeNull();
  });
});
