import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AddSleepDialog } from "@/components/AddSleepDialog";
import { InviteUserDialog } from "@/components/InviteUserDialog";
import { LogIntimacyDialog } from "@/components/LogIntimacyDialog";
import { MemberSelect } from "@/components/MemberSelect";
import { api } from "@/lib/api";
import { INVITE_ACCESS_NOTE } from "@/lib/roles";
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

describe("entries for the right person", () => {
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

    expect(screen.getByText(INVITE_ACCESS_NOTE)).toBeTruthy();

    fireEvent.change(screen.getByLabelText("Role"), { target: { value: "viewer" } });
    expect(screen.getByText("Reads family records")).toBeTruthy();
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

  it("keeps an unconfirmed night with the person it was for when the sleep dialog is closed and reopened", async () => {
    const create = vi.spyOn(api, "createSleep").mockRejectedValue(new TypeError("Failed to fetch"));
    wrap(
      <AddSleepDialog
        familyId={demoUnit.id}
        memberId={demoMembers[0].id}
        memberName={demoMembers[0].display_name}
        members={[demoMembers[0], childMember]}
        trigger={<button type="button">Open sleep</button>}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Open sleep" }));
    fireEvent.change(await screen.findByLabelText("Person"), { target: { value: childMember.id } });
    fireEvent.change(screen.getByLabelText(/^Notes/), { target: { value: "Woke twice" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(create).toHaveBeenCalledOnce());
    // Its own Cancel asks before it closes, like the corner button and Escape.
    await screen.findByRole("button", { name: "Retry" });
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    fireEvent.click(await screen.findByRole("button", { name: "Leave form" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    fireEvent.click(screen.getByRole("button", { name: "Open sleep" }));
    const person = (await screen.findByLabelText("Person")) as HTMLSelectElement;
    expect(person.value).toBe(childMember.id);
    const notes = () => screen.getByLabelText(/^Notes/) as HTMLTextAreaElement;
    expect(notes().value).toBe("Woke twice");
    expect(notes().matches(":disabled")).toBe(true);

    // Someone else's night can still be logged meanwhile, on a clean form.
    fireEvent.change(person, { target: { value: demoMembers[0].id } });
    expect(notes().value).toBe("");
    expect(notes().matches(":disabled")).toBe(false);

    // Closing then still asks, about the night it shows again; what was typed stays with its person.
    fireEvent.change(notes(), { target: { value: "Slept well" } });
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    fireEvent.click(await screen.findByRole("button", { name: "Keep editing" }));
    expect((screen.getByLabelText("Person") as HTMLSelectElement).value).toBe(childMember.id);
    expect(notes().value).toBe("Woke twice");
    fireEvent.change(screen.getByLabelText("Person"), { target: { value: demoMembers[0].id } });
    expect(notes().value).toBe("Slept well");
    // Only once: another look at someone else's night does not bring the older words back.
    fireEvent.change(notes(), { target: { value: "Slept well, up once" } });
    fireEvent.change(screen.getByLabelText("Person"), { target: { value: childMember.id } });
    fireEvent.change(screen.getByLabelText("Person"), { target: { value: demoMembers[0].id } });
    expect(notes().value).not.toBe("Slept well");

    // And the unconfirmed one is there again, with what was typed.
    fireEvent.change(person, { target: { value: childMember.id } });
    expect(notes().value).toBe("Woke twice");
    expect(screen.getByRole("button", { name: "Retry" })).toBeTruthy();
  });
});
