import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AddSleepDialog } from "@/components/AddSleepDialog";
import { InviteUserDialog } from "@/components/InviteUserDialog";
import { LogIntimacyDialog } from "@/components/LogIntimacyDialog";
import { MemberSelect } from "@/components/MemberSelect";
import { api } from "@/lib/api";
import type { Member } from "@/lib/types";
import { InboxPage } from "@/pages/InboxPage";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { demoMe, demoMembers, demoUnit } from "../../.storybook/withApp";

vi.mock("@/lib/featureFlags", () => ({
  useFeatureFlags: () => () => true,
  useFeatureReadGate: () => ({ allowed: true, scopeKey: ["t"], version: 0, assertCurrent: () => {} }),
}));

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const deceasedGrandpa: Member = {
  ...demoMembers[0],
  id: "mem_deceased",
  display_name: "Arthur Rivera",
  is_self: false,
  user_id: null,
  is_deceased: true,
};

const childMember: Member = {
  ...demoMembers[0],
  id: "mem_child",
  display_name: "Leo Rivera",
  is_self: false,
  user_id: null,
  is_deceased: false,
};

function wrap(node: React.ReactNode, role: "owner" | "viewer" = "owner") {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <AuthContext.Provider
          value={{
            user: demoMe,
            loading: false,
            sessionUnverified: false,
            login: async () => null,
            completeTwofa: async () => {},
            loginWithPasskey: async () => {},
            logout: () => {},
            refreshUser: async () => {},
          }}
        >
          <UnitContext.Provider value={{ units: [{ ...demoUnit, role }], activeUnit: { ...demoUnit, role }, setActiveUnitId: () => {} }}>
            {node}
          </UnitContext.Provider>
        </AuthContext.Provider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("Persona 2: Stressed caregiver multi-member safety fixes", () => {
  it("sorts living members before deceased and labels deceased relatives in MemberSelect", () => {
    render(
      <MemberSelect
        id="test-member"
        members={[deceasedGrandpa, childMember]}
        value={childMember.id}
        onChange={() => {}}
      />,
    );
    const options = screen.getAllByRole("option").map((o) => o.textContent);
    expect(options).toEqual(["Leo Rivera", "Arthur Rivera (deceased)"]);
  });

  it("excludes deceased relatives from InviteUserDialog claimable options and shows role + family-wide privacy disclosures", async () => {
    vi.spyOn(api, "listMembers").mockResolvedValue([demoMembers[0], childMember, deceasedGrandpa]);
    wrap(<InviteUserDialog familyId={demoUnit.id} canGrantOwner />);
    fireEvent.click(screen.getByRole("button", { name: /Invite user/i }));

    const whoSelect = await screen.findByLabelText("Who");
    await within(whoSelect).findByRole("option", { name: "Leo Rivera" });
    const optionTexts = within(whoSelect).getAllByRole("option").map((o) => o.textContent);
    expect(optionTexts).toContain("Leo Rivera");
    expect(optionTexts).not.toContain("Arthur Rivera");
    expect(optionTexts).not.toContain("Arthur Rivera (deceased)");

    expect(
      screen.getByText("Invited logins can see all non-private records in this family (except private journals)."),
    ).toBeTruthy();

    fireEvent.change(screen.getByLabelText("Role"), { target: { value: "viewer" } });
    expect(
      screen.getByText("Can read all non-private records in this family, but cannot add or change anything."),
    ).toBeTruthy();
  });

  it("names the logged person inside LogIntimacyDialog description", () => {
    wrap(<LogIntimacyDialog familyId={demoUnit.id} member={demoMembers[0]} open onOpenChange={() => {}} />);
    expect(screen.getByText(new RegExp(`For ${demoMembers[0].display_name}\\.`))).toBeTruthy();
  });

  it("shows an explicit View-only access state on InboxPage for viewers instead of a forwarding prompt", () => {
    wrap(<InboxPage />, "viewer");
    expect(screen.getByText("View-only access")).toBeTruthy();
    expect(screen.queryByText("Nothing to file")).toBeNull();
  });

  it("renders a Person picker in AddSleepDialog when multiple local members are passed from Quick Add", () => {
    wrap(
      <AddSleepDialog
        familyId={demoUnit.id}
        memberId={childMember.id}
        memberName={childMember.display_name}
        members={[demoMembers[0], childMember, deceasedGrandpa]}
        open
        onOpenChange={() => {}}
      />,
    );
    const select = screen.getByLabelText("Person") as HTMLSelectElement;
    expect(select.value).toBe(childMember.id);
    fireEvent.change(select, { target: { value: deceasedGrandpa.id } });
    expect(screen.getByText(/Arthur Rivera is marked deceased/i)).toBeTruthy();
  });
});
