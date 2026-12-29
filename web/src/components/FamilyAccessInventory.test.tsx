import { vi } from "vitest";

// Real API module with spies (the shared setup Proxy-mocks mutation-named methods), so a call
// that never happened is a request that was never made.
vi.unmock("@/lib/api");
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
// The invite dialog has its own tests; the Users page parity case only needs the rows.
vi.mock("@/components/InviteUserDialog", () => ({ InviteUserDialog: () => null }));

const unit = vi.hoisted(() => ({ current: { id: "fam-a", role: "owner" } as { id: string; role: string } }));
vi.mock("@/providers/UnitProvider", () => ({ useUnit: () => ({ activeUnit: unit.current, units: [unit.current] }) }));

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { toast } from "sonner";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { api, ApiError } from "@/lib/api";
import type { Invitation, Membership, Role } from "@/lib/types";
import { UsersPage } from "@/pages/UsersPage";
import { FamilyAccessInventory } from "./FamilyAccessInventory";

const login = (over: Partial<Membership> = {}): Membership => ({
  user_id: "user_robin",
  display_name: "Robin Doe",
  email: "robin@example.test",
  email_status: "verified",
  role: "member",
  is_self: false,
  member_id: "mem_robin",
  ...over,
});

const invite = (over: Partial<Invitation> = {}): Invitation => ({
  id: "inv_1",
  family_id: "fam-a",
  email: "sam@example.test",
  role: "member",
  status: "pending",
  member_id: null,
  kind: "join",
  created_at: "2026-10-20T12:00:00Z",
  expires_at: "2099-01-01T00:00:00Z",
  token: null,
  ...over,
});

const self = login({ user_id: "user_me", display_name: "Me Myself", email: "me@example.test", role: "owner", is_self: true, member_id: null });

function deferred<T>() {
  let resolve!: (v: T) => void;
  let reject!: (e: unknown) => void;
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

function setUnit(id: string, role: Role) {
  unit.current = { id, role };
}

function tree(qc: QueryClient, node: React.ReactNode) {
  return (
    <QueryClientProvider client={qc}>
      <MemoryRouter>{node}</MemoryRouter>
    </QueryClientProvider>
  );
}

function mount(qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })) {
  const view = render(tree(qc, <FamilyAccessInventory familyId={unit.current.id} />));
  const rerender = () => view.rerender(tree(qc, <FamilyAccessInventory familyId={unit.current.id} />));
  return { qc, rerender };
}

beforeEach(() => {
  setUnit("fam-a", "owner");
  vi.spyOn(api, "listMemberships").mockResolvedValue([self, login({ role: "viewer" })]);
  vi.spyOn(api, "listInvitations").mockResolvedValue([invite()]);
  vi.spyOn(api, "resendInvitation").mockResolvedValue(invite({ token: "tok_new", email_delivery: "not_configured" }));
  vi.spyOn(api, "cancelInvitation").mockResolvedValue(undefined as never);
  vi.spyOn(api, "removeMembership").mockResolvedValue(undefined as never);
  vi.spyOn(api, "updateMembership").mockResolvedValue(login());
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.mocked(toast.success).mockClear();
  vi.mocked(toast.error).mockClear();
});

describe("FamilyAccessInventory — who sees what", () => {
  it.each(["member", "viewer"] as const)("a %s sees logins read-only and never requests invitations", async (role) => {
    setUnit("fam-a", role);
    mount();
    expect(await screen.findByRole("heading", { name: "Logins and invitations" })).toBeTruthy();
    expect(await screen.findByText("Robin Doe")).toBeTruthy();
    expect(screen.getByText("View only")).toBeTruthy();
    expect(api.listInvitations).not.toHaveBeenCalled();
    expect(screen.queryByText("sam@example.test")).toBeNull();
    expect(screen.queryByRole("button", { name: /Remove / })).toBeNull();
    expect(screen.queryByRole("button", { name: "Resend" })).toBeNull();
    expect(screen.queryByRole("combobox")).toBeNull();
  });

  it("an admin sees the family's invitations but cannot edit an owner or act on an owner invitation", async () => {
    setUnit("fam-a", "admin");
    vi.mocked(api.listMemberships).mockResolvedValue([
      login({ user_id: "u_owner", display_name: "Olive Owner", role: "owner", member_id: null }),
      login({ role: "member" }),
    ]);
    vi.mocked(api.listInvitations).mockResolvedValue([
      invite({ id: "inv_owner", email: "owner-to-be@example.test", role: "owner" }),
      invite({ id: "inv_member", email: "member-to-be@example.test", role: "member" }),
    ]);
    mount();
    expect(await screen.findByText("owner-to-be@example.test")).toBeTruthy();
    expect(api.listInvitations).toHaveBeenCalledTimes(1);
    expect(api.listInvitations).toHaveBeenCalledWith("fam-a");
    expect(screen.queryByRole("combobox", { name: "Role for Olive Owner" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Remove Olive Owner" })).toBeNull();
    expect(screen.getByRole("combobox", { name: "Role for Robin Doe" })).toBeTruthy();
    // Only the member-target invitation offers actions (canManageInvitation).
    expect(screen.getAllByRole("button", { name: "Resend" })).toHaveLength(1);
    expect(screen.getAllByRole("button", { name: "Cancel" })).toHaveLength(1);
  });

  it("names each person once, not again on the avatar beside the name", async () => {
    mount();
    // No linked person, so this row is plain text rather than a labelled link.
    expect(await screen.findByText("Me Myself")).toBeTruthy();
    expect(screen.queryByRole("img", { name: "Me Myself" })).toBeNull();
  });

  it("an owner keeps every existing control, including owner-target invitations", async () => {
    vi.mocked(api.listMemberships).mockResolvedValue([self, login({ role: "admin" })]);
    vi.mocked(api.listInvitations).mockResolvedValue([invite({ role: "owner" })]);
    mount();
    expect(await screen.findByRole("button", { name: "Resend" })).toBeTruthy();
    expect(screen.getByRole("combobox", { name: "Role for Robin Doe" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Remove Robin Doe" })).toBeTruthy();
    // Self is never editable, even for an owner.
    expect(screen.queryByRole("button", { name: "Remove Me Myself" })).toBeNull();
  });

  it("keeps expired, graduation and pending-elevation distinctions", async () => {
    vi.mocked(api.listMemberships).mockResolvedValue([login({ role: "viewer", pending_role: "admin", email_status: "unverified" })]);
    vi.mocked(api.listInvitations).mockResolvedValue([
      invite({ id: "inv_old", email: "old@example.test", expires_at: "2020-01-01T00:00:00Z" }),
      invite({ id: "inv_grad", email: "grad@example.test", kind: "graduation" }),
    ]);
    mount();
    expect(await screen.findByText("Expired")).toBeTruthy();
    expect(screen.getByText("Own account")).toBeTruthy();
    expect(screen.getByText(/Invited to set up their own account/)).toBeTruthy();
    expect(screen.getByText("Invited as Admin — waiting for an owner to confirm")).toBeTruthy();
    expect(screen.getByText("Email not verified yet. They need to verify it before you can confirm.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Confirm role for Robin Doe" })).toHaveProperty("disabled", true);
  });

  it("shows a resent handover link with its key, and says the previous one ended even when the email failed", async () => {
    vi.mocked(api.resendInvitation).mockResolvedValue(invite({ kind: "graduation", token: "tok_new", link_key: "key_new", email_delivery: "failed" }));
    mount();
    fireEvent.click(await screen.findByRole("button", { name: "Resend" }));
    expect(await screen.findByText(`${window.location.origin}/accept-invite#token=tok_new&gk=key_new`)).toBeTruthy();
    expect(screen.getByText("The previous link no longer works.")).toBeTruthy();
  });

  it("keeps a refused resend on the page, in plain words", async () => {
    vi.mocked(api.resendInvitation).mockRejectedValue(new ApiError(409, "person_reserved: this person kept a private journal"));
    mount();
    fireEvent.click(await screen.findByRole("button", { name: "Resend" }));
    const shown = (await screen.findByRole("alert")).textContent;
    expect(shown).toMatch(/^This person kept a private journal under their previous login/);
    expect(toast.error).not.toHaveBeenCalled();
  });

  it("asks before cancelling an invitation and keeps it on Keep", async () => {
    mount();
    fireEvent.click(await screen.findByRole("button", { name: "Cancel" }));
    const dialog = within(await screen.findByRole("dialog", { name: /Cancel this invitation\?/ }));
    expect(dialog.getByText("The invitation link will stop working.")).toBeTruthy();
    fireEvent.click(dialog.getByRole("button", { name: "Keep invitation" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(api.cancelInvitation).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Cancel invitation" }));
    await waitFor(() => expect(api.cancelInvitation).toHaveBeenCalledWith("fam-a", "inv_1"));
  });
});

describe("FamilyAccessInventory — per-group read failures", () => {
  it("a failed logins read names the group and keeps invitations usable", async () => {
    vi.mocked(api.listMemberships).mockRejectedValue(new ApiError(503, "down"));
    mount();
    expect(await screen.findByText("Couldn't load the logins for this family.")).toBeTruthy();
    expect(screen.getByRole("button", { name: /Try again|Retry/ })).toBeTruthy();
    expect(await screen.findByText("sam@example.test")).toBeTruthy();
    expect(screen.queryByText("No users yet")).toBeNull();
  });

  it("a failed invitations read names the group and keeps logins usable", async () => {
    vi.mocked(api.listInvitations).mockRejectedValue(new ApiError(503, "down"));
    mount();
    expect(await screen.findByText("Couldn't load invitations.")).toBeTruthy();
    expect(screen.getByText("Robin Doe")).toBeTruthy();
    expect(screen.queryByText("No users yet")).toBeNull();
  });

  it("never says No users yet while the invitations read has failed", async () => {
    vi.mocked(api.listMemberships).mockResolvedValue([]);
    vi.mocked(api.listInvitations).mockRejectedValue(new ApiError(503, "down"));
    mount();
    expect(await screen.findByText("Couldn't load invitations.")).toBeTruthy();
    expect(screen.queryByText("No users yet")).toBeNull();
  });

  it("keeps stale logins on screen and says the refresh failed", async () => {
    const { qc } = mount();
    expect(await screen.findByText("Robin Doe")).toBeTruthy();
    vi.mocked(api.listMemberships).mockRejectedValue(new ApiError(503, "down"));
    await qc.refetchQueries({ queryKey: ["memberships", "fam-a"] });
    expect(await screen.findByText("Couldn't refresh the login list. Showing the last information that loaded.")).toBeTruthy();
    expect(screen.getByText("Robin Doe")).toBeTruthy();
  });
});

describe("FamilyAccessInventory — owner generation", () => {
  it("a resend opened in family A that settles in B invalidates only A and shows nothing in B", async () => {
    const answer = deferred<Invitation>();
    vi.mocked(api.resendInvitation).mockReturnValue(answer.promise);
    const { qc, rerender } = mount();
    fireEvent.click(await screen.findByRole("button", { name: "Resend" }));
    await waitFor(() => expect(api.resendInvitation).toHaveBeenCalledWith("fam-a", "inv_1", expect.anything()));

    setUnit("fam-b", "owner");
    vi.mocked(api.listMemberships).mockResolvedValue([self]);
    vi.mocked(api.listInvitations).mockResolvedValue([]);
    rerender();
    await waitFor(() => expect(api.listMemberships).toHaveBeenCalledWith("fam-b"));
    await waitFor(() => expect(qc.getQueryState(["invitations", "fam-b"])?.status).toBe("success"));

    answer.resolve(invite({ token: "tok_secret", email_delivery: "not_configured" }));
    await waitFor(() => expect(qc.getQueryState(["invitations", "fam-a"])?.isInvalidated).toBe(true));
    expect(qc.getQueryState(["invitations", "fam-b"])?.isInvalidated).toBe(false);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.body.textContent).not.toMatch(/tok_secret/);
  });

  it("a removal failing after a switch to B shows no error in B", async () => {
    const answer = deferred<void>();
    vi.mocked(api.removeMembership).mockReturnValue(answer.promise);
    const { qc, rerender } = mount();
    fireEvent.click(await screen.findByRole("button", { name: "Remove Robin Doe" }));
    fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Remove access" }));
    await waitFor(() => expect(api.removeMembership).toHaveBeenCalledWith("fam-a", "user_robin"));

    // Robin is also a login in B: the row is reused by key, so only the generation fences it.
    setUnit("fam-b", "owner");
    rerender();
    await waitFor(() => expect(api.listMemberships).toHaveBeenCalledWith("fam-b"));
    expect(screen.queryByRole("dialog")).toBeNull();

    answer.reject(new ApiError(409, "You can't remove the last owner"));
    await waitFor(() => expect(qc.getMutationCache().getAll().every((m) => m.state.status !== "pending")).toBe(true));
    expect(toast.error).not.toHaveBeenCalled();
    expect(qc.getQueryState(["memberships", "fam-b"])?.isInvalidated).toBe(false);
  });

  it("a role downgrade during the invitations read discards its rows and reads no more", async () => {
    const answer = deferred<Invitation[]>();
    vi.mocked(api.listInvitations).mockReturnValue(answer.promise);
    const { qc, rerender } = mount();
    await waitFor(() => expect(api.listInvitations).toHaveBeenCalledTimes(1));

    setUnit("fam-a", "viewer");
    rerender();
    answer.resolve([invite({ email: "late@example.test" })]);
    expect(await screen.findByText("Robin Doe")).toBeTruthy();
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByText("late@example.test")).toBeNull();
    expect(screen.queryByRole("button", { name: "Resend" })).toBeNull();
    expect(qc.getQueryData(["invitations", "fam-a"])).toBeUndefined();
    expect(api.listInvitations).toHaveBeenCalledTimes(1);
  });
});

describe("FamilyAccessInventory — the Users page renders the same canonical rows", () => {
  it("shows identical rows and sends the same mutation from both callers", async () => {
    const qc1 = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const users = render(tree(qc1, <UsersPage />));
    const usersHeading = await screen.findByRole("heading", { name: "Logins and invitations" });
    await screen.findByText("sam@example.test");
    const usersText = usersHeading.closest(".p-\\[18px\\]")?.textContent;
    fireEvent.click(screen.getByRole("button", { name: "Remove Robin Doe" }));
    fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Remove access" }));
    await waitFor(() => expect(api.removeMembership).toHaveBeenCalledWith("fam-a", "user_robin"));
    users.unmount();

    vi.mocked(api.removeMembership).mockClear();
    const qc2 = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(tree(qc2, <FamilyAccessInventory familyId="fam-a" />));
    const heading = await screen.findByRole("heading", { name: "Logins and invitations" });
    await screen.findByText("sam@example.test");
    expect(heading.closest(".p-\\[18px\\]")?.textContent).toBe(usersText);
    fireEvent.click(screen.getByRole("button", { name: "Remove Robin Doe" }));
    fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Remove access" }));
    await waitFor(() => expect(api.removeMembership).toHaveBeenCalledWith("fam-a", "user_robin"));
  });

  it("introduces the Users page with the logins distinction", async () => {
    render(tree(new QueryClient({ defaultOptions: { queries: { retry: false } } }), <UsersPage />));
    expect(await screen.findByText("Give someone their own sign-in to this family’s records, with the role you choose.")).toBeTruthy();
  });

  it("never sends remove_placeholder", async () => {
    mount();
    fireEvent.click(await screen.findByRole("button", { name: "Remove Robin Doe" }));
    fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Remove access" }));
    await waitFor(() => expect(api.removeMembership).toHaveBeenCalled());
    expect(vi.mocked(api.removeMembership).mock.calls[0]).toEqual(["fam-a", "user_robin"]);
  });
});
