// Sharing & access: the primary "Share with a doctor" flow (no person chosen for you),
// the four kinds of access, then grants → logins and invitations → privacy defaults, in that order.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import axe from "axe-core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import { ACCESS_KINDS, DOCTOR_SHARING_COPY } from "@/lib/doctorSharing";
import { REPORT_REVIEW_COPY } from "@/lib/reportReview";
import type { Member, Unit } from "@/lib/types";
import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";
import { SharingPage } from "./SharingPage";

vi.mock("@/components/SharingAccessCard", () => ({ SharingAccessCard: () => <section aria-label="grants">GRANTS</section> }));
vi.mock("@/components/FamilyAccessInventory", () => ({
  FamilyAccessInventory: ({ familyId }: { familyId: string }) => <section aria-label="inventory">INVENTORY {familyId}</section>,
}));
vi.mock("@/components/AutoSharingCard", () => ({ AutoSharingCard: () => <section aria-label="defaults">DEFAULTS</section> }));

const AMINA = { id: "mem-1", display_name: "Dr Amina 長谷川", linked_unit_name: null, is_self: false, user_id: null } as Member;

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function mount(opts: { role?: Unit["role"]; reports?: boolean; members?: Member[] | "error" } = {}) {
  const members = opts.members ?? [AMINA, { ...AMINA, id: "mem-2", display_name: "Robin" }];
  if (members === "error") vi.spyOn(api, "listMembers").mockRejectedValue(new Error("read failed"));
  else vi.spyOn(api, "listMembers").mockResolvedValue(members);
  vi.spyOn(api, "listReportLinks").mockResolvedValue([]);
  const preview = vi.spyOn(api, "previewReport");
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <ResolvedFlagFixture familyId="family-1" role={opts.role ?? "owner"} flags={{ reports: opts.reports ?? true, documents: true, labs: true }}>
          <SharingPage />
        </ResolvedFlagFixture>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { preview };
}

describe("SharingPage", () => {
  it("leads with the doctor flow, introduces the four kinds of access, then grants → logins → defaults", async () => {
    mount();
    const entry = await screen.findByRole("button", { name: DOCTOR_SHARING_COPY.ENTRY });
    const kinds = screen.getByText(ACCESS_KINDS[0].label).closest("dl")!;
    for (const kind of ACCESS_KINDS) {
      expect(within(kinds).getByText(kind.label)).toBeTruthy();
      expect(within(kinds).getByText(kind.copy)).toBeTruthy();
    }
    const order = [entry, kinds, screen.getByText("GRANTS"), screen.getByText("INVENTORY family-1"), screen.getByText("DEFAULTS")];
    for (let i = 1; i < order.length; i++) {
      expect(order[i - 1].compareDocumentPosition(order[i]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    }
    expect((await axe.run(document.body, { rules: { "color-contrast": { enabled: false }, region: { enabled: false } } })).violations).toEqual([]);
  });

  it("starts with no person chosen and reviews nothing until one is", async () => {
    const { preview } = mount();
    fireEvent.click(await screen.findByRole("button", { name: DOCTOR_SHARING_COPY.ENTRY }));
    const dialog = await screen.findByRole("dialog", { name: DOCTOR_SHARING_COPY.ENTRY });
    const person = await within(dialog).findByRole("combobox", { name: DOCTOR_SHARING_COPY.PERSON_LABEL });
    expect(person).toHaveProperty("value", "");
    fireEvent.click(within(dialog).getByRole("button", { name: DOCTOR_SHARING_COPY.CONTINUE }));
    expect(await within(dialog).findByText(DOCTOR_SHARING_COPY.PERSON_REQUIRED)).toBeTruthy();
    expect(within(dialog).queryByRole("button", { name: REPORT_REVIEW_COPY.REVIEW_ACTION })).toBeNull();
    expect(preview).not.toHaveBeenCalled();
    expect((await axe.run(dialog, { rules: { "color-contrast": { enabled: false }, region: { enabled: false } } })).violations).toEqual([]);
  });

  it("names a failed people read and keeps grant management", async () => {
    const { preview } = mount({ members: "error" });
    fireEvent.click(await screen.findByRole("button", { name: DOCTOR_SHARING_COPY.ENTRY }));
    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByText("Couldn't load the people in this family")).toBeTruthy();
    expect(within(dialog).queryByRole("button", { name: DOCTOR_SHARING_COPY.CONTINUE })).toBeNull();
    expect(screen.queryByText(DOCTOR_SHARING_COPY.NO_PERSON)).toBeNull();
    expect(preview).not.toHaveBeenCalled();
    expect(screen.getByText("GRANTS")).toBeTruthy();
  });

  it("says when there is nobody to share about", async () => {
    const { preview } = mount({ members: [] });
    fireEvent.click(await screen.findByRole("button", { name: DOCTOR_SHARING_COPY.ENTRY }));
    expect(await screen.findByText(DOCTOR_SHARING_COPY.NO_PERSON)).toBeTruthy();
    expect(preview).not.toHaveBeenCalled();
  });

  it.each([
    ["reports switched off", { reports: false }],
    ["a view-only member", { role: "viewer" as const }],
  ])("offers no doctor flow to %s and keeps the inventory", async (_name, opts) => {
    mount(opts);
    await waitFor(() => expect(screen.getByText("GRANTS")).toBeTruthy());
    expect(screen.getByText("INVENTORY family-1")).toBeTruthy();
    expect(screen.queryByRole("button", { name: DOCTOR_SHARING_COPY.ENTRY })).toBeNull();
  });
});
