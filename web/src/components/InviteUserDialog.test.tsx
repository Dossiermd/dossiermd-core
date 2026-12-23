/**
 * Invite-a-user result truthfulness: the dialog must never claim an email went out when
 * the server says it didn't, and must never say "Copied" when the browser refused the copy. The
 * result panel is the canonical InviteLinkResult (the one place the accept-invite URL is built).
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api, ApiError, SharingProofDeclined } from "@/lib/api";
import type { Invitation, Member } from "@/lib/types";
import { InviteUserDialog } from "./InviteUserDialog";

const auth = vi.hoisted(() => ({ user: { id: "u1" } as { id: string; email_configured?: boolean } }));
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: auth.user }) }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
// Keep the real ApiError so the dialog's `instanceof` mapping is exercised as in production.
vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  return {
    ...actual,
    api: { ...actual.api, listMembers: vi.fn(), inviteMember: vi.fn() },
  };
});

afterEach(() => {
  auth.user = { id: "u1" };
  cleanup();
  vi.clearAllMocks();
});

const invitation = (over: Partial<Invitation> = {}): Invitation => ({
  id: "inv_1",
  family_id: "fam_1",
  email: "sam@example.com",
  role: "member",
  status: "pending",
  member_id: null,
  kind: "join",
  created_at: "2026-09-25T10:00:00Z",
  expires_at: "2026-10-02T10:00:00Z",
  token: "tok_1",
  email_delivery: "not_configured",
  ...over,
});

/** A tracked person with no login of their own — offered in the "Who" select. */
const jamie: Member = {
  id: "mem_jamie",
  display_name: "Jamie Doe",
  relationship_label: null,
  sex: null,
  birth_year: null,
  birth_date: null,
  is_deceased: false,
  deceased_on: null,
  deceased_on_approximate: false,
  blood_type: null,
  is_self: false,
  user_id: null,
  has_photo: false,
  linked_unit_name: null,
};

const LINK = () => `${window.location.origin}/accept-invite#token=tok_1`;

function stubClipboard(writeText: ReturnType<typeof vi.fn>) {
  Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
}

function openDialog(members: Member[] = []) {
  vi.mocked(api.listMembers).mockResolvedValue(members);
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })}
    >
      <InviteUserDialog familyId="fam_1" />
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: /invite user/i }));
}

/** Fill in a new person and submit the form (by the form itself, so the test doesn't depend on
 *  the submit button's label — that has its own test). */
function submit(name = "Sam") {
  fireEvent.change(screen.getByLabelText("Name"), { target: { value: name } });
  fireEvent.change(screen.getByLabelText("Email"), { target: { value: "sam@example.com" } });
  fireEvent.submit(screen.getByLabelText("Email").closest("form")!);
}

/** Pick an existing tracked person in "Who" (the member_id path) and submit. */
async function submitExisting(member: Member) {
  await screen.findByRole("option", { name: member.display_name });
  fireEvent.change(screen.getByLabelText("Who"), { target: { value: member.id } });
  fireEvent.change(screen.getByLabelText("Email"), { target: { value: "jamie@example.com" } });
  fireEvent.submit(screen.getByLabelText("Email").closest("form")!);
}

describe("InviteUserDialog", () => {
  it("a declined sharing proof keeps the form, and the next send carries what is on screen under the same key", async () => {
    vi.mocked(api.inviteMember).mockRejectedValueOnce(new SharingProofDeclined("Sharing cancelled.")).mockResolvedValueOnce(invitation());
    openDialog();
    submit();
    expect(await screen.findByText("Sharing cancelled.")).toBeTruthy();
    expect(screen.getByLabelText("Name")).toHaveProperty("value", "Sam");
    fireEvent.change(screen.getByLabelText("Email"), { target: { value: "sam.new@example.com" } });
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
    fireEvent.submit(screen.getByLabelText("Email").closest("form")!);
    await waitFor(() => expect(api.inviteMember).toHaveBeenCalledTimes(2));
    const [first, second] = vi.mocked(api.inviteMember).mock.calls;
    expect(second[1].email).toBe("sam.new@example.com");
    expect(second[2]?.idempotencyKey).toBe(first[2]?.idempotencyKey);
  });

  it("a replayed answer names the person the saved invitation is for", async () => {
    vi.mocked(api.inviteMember).mockResolvedValue(invitation({ member_id: "mem_robin", email: "robin@example.com" }));
    openDialog([jamie, { ...jamie, id: "mem_robin", display_name: "Robin Doe" }]);
    await submitExisting(jamie);

    await screen.findByText(LINK());
    expect(screen.getByText(/share it with Robin Doe/)).toBeTruthy();
    expect(screen.queryByText(/share it with Jamie/)).toBeNull();
  });

  it("uses the canonical role labels and keeps their API values", () => {
    openDialog();
    expect(screen.getByRole("option", { name: "View only" }).getAttribute("value")).toBe("viewer");
    expect(screen.getByRole("option", { name: "Can edit" }).getAttribute("value")).toBe("member");
  });

  it("explains the email invite without setup jargon", () => {
    openDialog();
    expect(screen.getByText(/We'll email .*an invite/)).toBeTruthy();
    expect(screen.queryByText(/server|configured/)).toBeNull();
    expect(screen.getByRole("button", { name: "Create invite" })).toBeTruthy();
  });

  it("does not promise an email where this instance has none set up", () => {
    auth.user = { id: "u1", email_configured: false };
    openDialog();
    expect(screen.getByText(/Email isn't set up here, so you'll get an invite link to share with them/)).toBeTruthy();
    expect(screen.queryByText(/We'll email/)).toBeNull();
    expect(screen.queryByText(/server|configured/)).toBeNull();
  });

  it("never says it emailed when the server sends no email — it says to share the link", async () => {
    vi.mocked(api.inviteMember).mockResolvedValue(invitation({ email_delivery: "not_configured" }));
    openDialog();
    submit();

    await screen.findByText(LINK());
    expect(screen.queryByText(/We['’]ve emailed/)).toBeNull();
    expect(screen.getByText(/No email was sent to sam@example\.com/)).toBeTruthy();
    expect(screen.getByText(/share it with Sam/)).toBeTruthy();
  });

  it("names the invitee 'them' when the typed name is only spaces", async () => {
    vi.mocked(api.inviteMember).mockResolvedValue(invitation({ email_delivery: "not_configured" }));
    openDialog();
    submit("   ");

    await screen.findByText(LINK());
    expect(screen.getByText(/share it with them/)).toBeTruthy();
  });

  it("does not say Copied when the browser refuses the copy, and says to copy it by hand", async () => {
    const writeText = vi.fn().mockRejectedValue(new Error("denied"));
    stubClipboard(writeText);
    vi.mocked(api.inviteMember).mockResolvedValue(invitation());
    openDialog();
    submit();

    await screen.findByText(LINK());
    fireEvent.click(screen.getByRole("button", { name: /^copy/i }));
    // Wait for the copy attempt to settle whichever way it reports itself.
    await waitFor(() =>
      expect(screen.queryAllByText(/copied|Couldn['’]t copy/i).length).toBeGreaterThan(0),
    );

    expect(writeText).toHaveBeenCalledWith(LINK());
    // No success wording of any form ("Copied", "Invite link copied") after a refused copy.
    expect(screen.queryByText(/copied/i)).toBeNull();
    const line = screen.getByText(/Couldn['’]t copy automatically — select the invite link above/);
    expect(line.className).not.toContain("sr-only");
  });

  it("announces a successful copy", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    stubClipboard(writeText);
    vi.mocked(api.inviteMember).mockResolvedValue(invitation());
    openDialog();
    submit();

    await screen.findByText(LINK());
    fireEvent.click(screen.getByRole("button", { name: /^copy/i }));

    expect(await screen.findByText("Invite link copied")).toBeTruthy();
    expect(writeText).toHaveBeenCalledWith(LINK());
    expect(screen.queryByText(/Couldn['’]t copy/)).toBeNull();
  });

  it("names the picked existing person in the result, without claiming an email went out", async () => {
    vi.mocked(api.inviteMember).mockResolvedValue(
      invitation({ email: "jamie@example.com", member_id: "mem_jamie", email_delivery: "failed" }),
    );
    openDialog([jamie]);
    await submitExisting(jamie);

    await screen.findByText(LINK());
    expect(api.inviteMember).toHaveBeenCalledWith(
      "fam_1",
      { email: "jamie@example.com", role: "member", member_id: "mem_jamie" },
      // One Idempotency-Key per invite: a retry after a lost response replays it.
      { idempotencyKey: expect.any(String) },
    );
    expect(screen.queryByText(/We['’]ve emailed/)).toBeNull();
    expect(screen.getByText(/couldn['’]t send the invite email to jamie@example\.com/)).toBeTruthy();
    expect(screen.getByText(/share it with Jamie Doe/)).toBeTruthy();
  });

  // The server refuses with `person_reserved` only when the invite claims an existing person
  // (member_id) whose journal is sealed to an earlier login — so drive that path.
  it("explains a person_reserved refusal in plain language", async () => {
    vi.mocked(api.inviteMember).mockRejectedValue(
      new ApiError(
        409,
        "person_reserved: this person kept a private journal under their previous login, so only that login can be linked to them again",
        undefined,
        true,
      ),
    );
    openDialog([jamie]);
    await submitExisting(jamie);

    const alert = await screen.findByRole("alert");
    expect(api.inviteMember).toHaveBeenCalledWith(
      "fam_1",
      { email: "jamie@example.com", role: "member", member_id: "mem_jamie" },
      // One Idempotency-Key per invite: a retry after a lost response replays it.
      { idempotencyKey: expect.any(String) },
    );
    const shown = alert.textContent ?? "";
    expect(shown).toContain("This person kept a private journal under their previous login, so only that login can be linked to them again.");
    expect(shown).toContain("Check your saved history");
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
    expect(shown).not.toContain("person_reserved");
  });
});
