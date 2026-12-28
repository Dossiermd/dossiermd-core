/**
 * Give-login-access result truthfulness and claim-refusal copy: never claim an
 * email went out when the send failed, never say "Copied" after a refused copy, and never show
 * the server's `person_reserved:` machine code.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api, ApiError } from "@/lib/api";
import type { Invitation, Member } from "@/lib/types";
import { GiveLoginAccessDialog } from "./GiveLoginAccessDialog";

const auth = vi.hoisted(() => ({ user: { id: "u1" } as { id: string; email_configured?: boolean } }));
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: auth.user }) }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
// Keep the real ApiError so the dialog's `instanceof` mapping is exercised as in production.
vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  return { ...actual, api: { ...actual.api, inviteMember: vi.fn() } };
});

afterEach(() => {
  auth.user = { id: "u1" };
  cleanup();
  vi.clearAllMocks();
});

const member: Member = {
  id: "mem_alex",
  display_name: "Alex Doe",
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

const invitation = (over: Partial<Invitation> = {}): Invitation => ({
  id: "inv_1",
  family_id: "fam_1",
  email: "alex@example.com",
  role: "member",
  status: "pending",
  member_id: "mem_alex",
  kind: "join",
  created_at: "2026-09-25T10:00:00Z",
  expires_at: "2026-10-02T10:00:00Z",
  token: "tok_1",
  email_delivery: "failed",
  ...over,
});

const LINK = () => `${window.location.origin}/accept-invite#token=tok_1`;

function stubClipboard(writeText: ReturnType<typeof vi.fn>) {
  Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
}

function openDialog() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <GiveLoginAccessDialog familyId="fam_1" member={member} />
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: /give login access/i }));
  return client;
}

function submit() {
  fireEvent.change(screen.getByLabelText("Their email"), { target: { value: "alex@example.com" } });
  fireEvent.submit(screen.getByLabelText("Their email").closest("form")!);
}

describe("GiveLoginAccessDialog", () => {
  it("its own trigger is the same sm outline button as the other person actions, not a larger one", () => {
    render(
      <QueryClientProvider client={new QueryClient()}>
        <GiveLoginAccessDialog familyId="fam_1" member={member} />
      </QueryClientProvider>,
    );
    const trigger = screen.getByRole("button", { name: /give login access/i });
    expect(trigger.className).toContain("px-3.5"); // size="sm" (the default size is px-4)
    expect(trigger.className).not.toContain("px-4");
  });

  it("explains the invite and family privacy in plain language", () => {
    openDialog();
    expect(screen.getByText("We'll email Alex Doe an invite to set up their own login.")).toBeTruthy();
    expect(screen.getByText(
      "Everyone in your family can see and change each other's records, except private journals. For more privacy, Alex Doe can start their own family and connect it to yours.",
    )).toBeTruthy();
    expect(screen.queryByText(/server|configured|Honest note|person-level|stays with them/)).toBeNull();
  });

  it("says no email goes out, and a link is coming, when this instance has no email set up", () => {
    auth.user = { id: "u1", email_configured: false };
    openDialog();
    expect(screen.getByText(
      "Invite Alex Doe to set up their own login. Email isn't set up here, so you'll get a link to share with them.",
    )).toBeTruthy();
    expect(screen.queryByText(/We'll email/)).toBeNull();
  });

  it("refreshes the pending invitations once the invite exists", async () => {
    vi.mocked(api.inviteMember).mockResolvedValue(invitation());
    const client = openDialog();
    client.setQueryData(["invitations", "fam_1"], []);
    submit();

    await screen.findByText(LINK());
    expect(client.getQueryState(["invitations", "fam_1"])?.isInvalidated).toBe(true);
  });

  it("never says it emailed when the send failed — it says to share the link", async () => {
    vi.mocked(api.inviteMember).mockResolvedValue(invitation({ email_delivery: "failed" }));
    openDialog();
    submit();

    await screen.findByText(LINK());
    expect(screen.queryByText(/We['’]ve emailed/)).toBeNull();
    expect(screen.getByText(/couldn['’]t send the invite email to alex@example\.com/)).toBeTruthy();
    expect(screen.getByText(/share it with Alex Doe/)).toBeTruthy();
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

  it("explains a person_reserved refusal in plain language", async () => {
    vi.mocked(api.inviteMember).mockRejectedValue(
      new ApiError(
        409,
        "person_reserved: this person kept a private journal under their previous login, so only that login can be linked to them again",
        undefined,
        true,
      ),
    );
    openDialog();
    submit();

    const shown = (await screen.findByRole("alert")).textContent;
    expect(shown).toBe(
      "This person kept a private journal under their previous login, so only that login can be linked to them again." +
        " This attempt can't be retried. Check your saved history before starting a new entry.",
    );
    expect(shown).not.toContain("person_reserved");
  });
});
