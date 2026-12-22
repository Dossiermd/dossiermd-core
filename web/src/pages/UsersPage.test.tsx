import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { toast } from "sonner";
import { api, ApiError } from "@/lib/api";
import type { Invitation, Membership } from "@/lib/types";
import { UsersPage } from "./UsersPage";
import { UNCONFIRMED_WRITE_MESSAGE } from "@/lib/writeOutcome";

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/providers/UnitProvider", () => ({ useUnit: () => ({ activeUnit: { id: "fam" } }) }));
vi.mock("@/lib/roles", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/roles")>(),
  useUnitRole: () => ({ role: ownerRole ? "owner" : "admin", canManage: true, isOwner: ownerRole }),
}));
// The invite dialog is its own component with its own tests; this page test is about the rows.
vi.mock("@/components/InviteUserDialog", () => ({ InviteUserDialog: () => null }));
vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  return {
    ...actual,
    api: {
      ...actual.api,
      listMemberships: vi.fn(),
      listInvitations: vi.fn(),
      resendInvitation: vi.fn(),
      removeMembership: vi.fn(),
      confirmMembershipRole: vi.fn(),
      declineMembershipRole: vi.fn(),
      updateMembership: vi.fn(),
    },
  };
});

let ownerRole = true;

const pendingInvite: Invitation = {
  id: "inv_1",
  family_id: "fam",
  email: "sam@example.com",
  role: "member",
  status: "pending",
  member_id: null,
  kind: "join",
  created_at: "2026-01-05T10:00:00Z",
  expires_at: "2099-01-01T00:00:00Z",
  token: "tok_old",
};

const loginMember: Membership = {
  user_id: "user_robin",
  display_name: "Robin Doe",
  email: "robin@example.com",
  email_status: "unchecked",
  role: "member",
  is_self: false,
  member_id: "mem_robin",
};

function renderPage() {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>
        <UsersPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  ownerRole = true;
  vi.mocked(api.listMemberships).mockResolvedValue([]);
  vi.mocked(api.listInvitations).mockResolvedValue([pendingInvite]);
  vi.mocked(api.resendInvitation).mockResolvedValue({
    ...pendingInvite,
    token: "tok_new",
    email_delivery: "not_configured",
  });
});

afterEach(() => vi.clearAllMocks());

describe("UsersPage invites", () => {
  it.each([true, false])("limits owner-role invitation actions to an owner (%s)", async (owner) => {
    ownerRole = owner;
    vi.mocked(api.listInvitations).mockResolvedValue([{ ...pendingInvite, role: "owner" }]);
    renderPage();
    await screen.findByText(pendingInvite.email);
    expect(!!screen.queryByRole("button", { name: "Resend" })).toBe(owner);
    expect(!!screen.queryByRole("button", { name: "Cancel" })).toBe(owner);
  });

  // Resending invalidates the old link server-side and returns a fresh token. On a server
  // that sends no email, dropping that token (a bare "Invite resent" toast) lost the invite.
  it("shows the new link after Resend and says the old one no longer works", async () => {
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: /resend/i }));

    const dialog = within(await screen.findByRole("dialog"));
    expect(dialog.getByRole("heading", { name: "New invite link" })).toBeTruthy();
    expect(dialog.getByText(/\/accept-invite#token=tok_new/)).toBeTruthy();
    expect(dialog.getByText(/previous link no longer works/i)).toBeTruthy();
    // Delivery is reported truthfully (nothing was emailed on this server).
    expect(dialog.getByText(/No email was sent/)).toBeTruthy();
    expect(toast.success).not.toHaveBeenCalled();
  });

  it("does not claim the old link is dead when the new email was not sent", async () => {
    vi.mocked(api.resendInvitation).mockResolvedValue({
      ...pendingInvite, token: "tok_new", email_delivery: "failed",
    });
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: /resend/i }));

    const dialog = within(await screen.findByRole("dialog"));
    expect(dialog.getByText(/earlier link may still work until it expires/i)).toBeTruthy();
    expect(dialog.queryByText(/previous link no longer works/i)).toBeNull();
  });

  // A replayed resend carries no token (only its hash is stored), so there is no link to
  // show — never an `accept-invite#token=` with nothing after it.
  it("aReplayedResendWithNoTokenShowsNoLink", async () => {
    vi.mocked(api.resendInvitation).mockResolvedValue({ ...pendingInvite, token: null });
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: /resend/i }));

    const dialog = within(await screen.findByRole("dialog"));
    expect(dialog.getByText(/its link can['’]t be shown again/)).toBeTruthy();
    expect(document.body.textContent).not.toMatch(/accept-invite#token=/);
    expect(dialog.queryByRole("button", { name: /copy invite link/i })).toBeNull();
  });

  // The row date is when the invite was created — the server can't observe a send.
  it("dates a pending invite by when it was created, not sent", async () => {
    renderPage();
    const line = await screen.findByText(/awaiting acceptance/);
    expect(line.textContent).toMatch(/awaiting acceptance · created /);
    expect(line.textContent).not.toMatch(/\bsent\b/);
  });
});

describe("UsersPage remove login", () => {
  it.each(["owner", "admin", "member", "viewer"] as const)("limits an admin's controls for a %s target", async (role) => {
    ownerRole = false;
    vi.mocked(api.listMemberships).mockResolvedValue([{ ...loginMember, role }]);
    renderPage();
    await screen.findByText(loginMember.display_name);
    const permitted = role === "member" || role === "viewer";
    expect(!!screen.queryByRole("combobox", { name: "Role for Robin Doe" })).toBe(permitted);
    expect(!!screen.queryByRole("button", { name: "Remove Robin Doe" })).toBe(permitted);
  });

  it.each(["owner", "admin"] as const)("lets an owner manage a %s target", async (role) => {
    vi.mocked(api.listMemberships).mockResolvedValue([{ ...loginMember, role }]);
    renderPage();
    expect(await screen.findByRole("combobox", { name: "Role for Robin Doe" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Remove Robin Doe" })).toBeTruthy();
  });

  // Removing a login keeps that adult's private journal closed; the dialog says so.
  it("says the private journal stays private", async () => {
    vi.mocked(api.listMemberships).mockResolvedValue([loginMember]);
    vi.mocked(api.listInvitations).mockResolvedValue([]);
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "Remove Robin Doe" }));

    const dialog = within(await screen.findByRole("dialog"));
    expect(
      dialog.getByText(
        /Their private journal stays private — nobody here can open it unless they rejoin with the same account\./,
      ),
    ).toBeTruthy();
  });
});


describe("pending privileged access", () => {
  it.each([["owner", "Owner"], ["admin", "Admin"]] as const)("shows the pending %s role and owner actions", async (role, label) => {
    vi.mocked(api.listMemberships).mockResolvedValue([{ ...loginMember, role: "viewer", pending_role: role }]);
    renderPage();
    expect(await screen.findByText(`Invited as ${label} — waiting for an owner to confirm`)).toBeTruthy();
    expect(screen.queryByRole("combobox", { name: "Role for Robin Doe" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Confirm role for Robin Doe" }));
    await waitFor(() => expect(api.confirmMembershipRole).toHaveBeenCalledWith("fam", "user_robin"));
    await waitFor(() => expect((screen.getByRole("button", { name: "Decline role for Robin Doe" }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole("button", { name: "Decline role for Robin Doe" }));
    await waitFor(() => expect(api.declineMembershipRole).toHaveBeenCalledWith("fam", "user_robin"));
  });

  it("shows pending access without actions to an admin", async () => {
    ownerRole = false;
    vi.mocked(api.listMemberships).mockResolvedValue([{ ...loginMember, role: "viewer", pending_role: "admin" }]);
    renderPage();
    expect(await screen.findByText("Invited as Admin — waiting for an owner to confirm")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Confirm role for Robin Doe" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Decline role for Robin Doe" })).toBeNull();
    expect(screen.queryByRole("combobox", { name: "Role for Robin Doe" })).toBeNull();
  });
});


it("disables only Confirm for an unverified pending invitee", async () => {
  vi.mocked(api.listMemberships).mockResolvedValue([{ ...loginMember, role: "viewer", pending_role: "admin", email_status: "unverified" }]);
  renderPage();
  expect(await screen.findByText("Email not verified yet. They need to verify it before you can confirm.")).toBeTruthy();
  const confirm = screen.getByRole("button", { name: "Confirm role for Robin Doe" });
  expect(confirm).toHaveProperty("disabled", true);
  fireEvent.click(confirm);
  expect(api.confirmMembershipRole).not.toHaveBeenCalled();
  const decline = screen.getByRole("button", { name: "Decline role for Robin Doe" });
  expect(decline).toHaveProperty("disabled", false);
  fireEvent.click(decline);
  await waitFor(() => expect(api.declineMembershipRole).toHaveBeenCalled());
});

it("maps a stale verified row's email_unverified refusal to the row explanation", async () => {
  vi.mocked(api.listMemberships)
    .mockResolvedValueOnce([{ ...loginMember, role: "viewer", pending_role: "admin", email_status: "verified" }])
    .mockResolvedValue([{ ...loginMember, role: "viewer", pending_role: "admin", email_status: "unverified" }]);
  vi.mocked(api.confirmMembershipRole).mockRejectedValue(new ApiError(409, "They need to verify their email address before you can confirm this role.", { code: "email_unverified" }));
  renderPage();
  fireEvent.click(await screen.findByRole("button", { name: "Confirm role for Robin Doe" }));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Email not verified yet. They need to verify it before you can confirm."));
  await waitFor(() => expect(api.listMemberships).toHaveBeenCalledTimes(2));
  expect(screen.getByRole("button", { name: "Confirm role for Robin Doe" })).toHaveProperty("disabled", true);
});

it("gives admins an unverified notice without owner-only confirmation copy", async () => {
  ownerRole = false;
  vi.mocked(api.listMemberships).mockResolvedValue([{ ...loginMember, role: "viewer", pending_role: "admin", email_status: "unverified" }]);
  renderPage();
  expect(await screen.findByText("Email not verified yet.")).toBeTruthy();
  expect(screen.queryByText("Email not verified yet. They need to verify it before you can confirm.")).toBeNull();
  expect(screen.queryByRole("button", { name: "Confirm role for Robin Doe" })).toBeNull();
});

it("asks an unverified pending member to verify their own email", async () => {
  vi.mocked(api.listMemberships).mockResolvedValue([{ ...loginMember, role: "viewer", pending_role: "owner", is_self: true, email_status: "unverified" }]);
  renderPage();
  expect(await screen.findByText("Verify your email address so an owner can confirm it.")).toBeTruthy();
  expect(screen.getByRole("link", { name: "Verify your email address so an owner can confirm it." }).getAttribute("href")).toBe("/security");
  expect(screen.getByRole("link", { name: "Open Robin Doe's profile" }).querySelector("a")).toBeNull();
});

it.each([
  [true, new Error("response lost")], [false, new ApiError(503, "proxy")],
  [true, new ApiError(409, "already resolved")], [false, new ApiError(409, "already resolved")],
] as const)("refreshes a pending-role action after an uncertain or already-resolved answer (%s, %s)", async (confirm, error) => {
  vi.mocked(api.listMemberships).mockResolvedValueOnce([{ ...loginMember, role: "viewer", pending_role: "admin" }])
    .mockResolvedValue([{ ...loginMember, pending_role: null }]);
  vi.mocked(confirm ? api.confirmMembershipRole : api.declineMembershipRole).mockRejectedValueOnce(error);
  renderPage();
  fireEvent.click(await screen.findByRole("button", { name: `${confirm ? "Confirm" : "Decline"} role for Robin Doe` }));
  await waitFor(() => expect(api.listMemberships).toHaveBeenCalledTimes(2));
  expect(toast.error).toHaveBeenCalledWith(error instanceof ApiError && error.status === 409
    ? "This role has already been confirmed or declined. The user list has been refreshed."
    : UNCONFIRMED_WRITE_MESSAGE);
  await waitFor(() => expect(screen.queryByRole("button", { name: "Confirm role for Robin Doe" })).toBeNull());
});

it.each(["member", "viewer"] as const)("does not treat a pending %s as privileged", async (pending_role) => {
  vi.mocked(api.listMemberships).mockResolvedValue([{ ...loginMember, pending_role }]);
  renderPage();
  expect(await screen.findByRole("combobox", { name: "Role for Robin Doe" })).toBeTruthy();
  expect(screen.queryByText(/waiting for an owner to confirm/)).toBeNull();
  expect(screen.queryByRole("button", { name: "Confirm role for Robin Doe" })).toBeNull();
});

// An admin's raise to admin comes back pending; an owner's raise needs a verified email.
describe("changing a role", () => {
  it("says an admin's raise was sent to an owner when the server returns pending_role", async () => {
    ownerRole = false;
    vi.mocked(api.listMemberships).mockResolvedValue([loginMember]);
    vi.mocked(api.updateMembership).mockResolvedValue({ ...loginMember, pending_role: "admin" });
    renderPage();
    fireEvent.change(await screen.findByLabelText("Role for Robin Doe"), { target: { value: "admin" } });
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Sent to an owner to confirm."));
    expect(toast.success).not.toHaveBeenCalledWith("Role updated");
  });

  it("says Role updated when the change applied", async () => {
    vi.mocked(api.listMemberships).mockResolvedValue([loginMember]);
    vi.mocked(api.updateMembership).mockResolvedValue({ ...loginMember, role: "viewer", pending_role: null });
    renderPage();
    fireEvent.change(await screen.findByLabelText("Role for Robin Doe"), { target: { value: "viewer" } });
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Role updated"));
  });

  it("maps an owner's 409 email_unverified to the pending-email copy", async () => {
    vi.mocked(api.listMemberships).mockResolvedValue([loginMember]);
    vi.mocked(api.updateMembership).mockRejectedValue(new ApiError(409, "They need to verify their email address before you can confirm this role.", { code: "email_unverified", message: "x" }, true));
    renderPage();
    fireEvent.change(await screen.findByLabelText("Role for Robin Doe"), { target: { value: "admin" } });
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Email not verified yet. They need to verify it before you can confirm."));
  });
});
