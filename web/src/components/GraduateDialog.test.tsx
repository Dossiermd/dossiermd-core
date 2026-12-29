/**
 * Graduation invite: result truthfulness, claim-refusal copy and the
 * keep-connected disclosure. Graduation creates a pending request; the recipient separately accepts the
 * connection and confirms the person before sharing. The scope notice previews that sharing.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { toast } from "sonner";
import { api, ApiError } from "@/lib/api";
import type { Invitation, Member } from "@/lib/types";
import { GraduateDialog } from "./GraduateDialog";

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
// Keep the real ApiError so the dialog's `instanceof` mapping is exercised as in production.
vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  return { ...actual, api: { ...actual.api, createGraduationInvite: vi.fn() } };
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

const member: Member = {
  id: "mem_teen",
  display_name: "Robin Doe",
  relationship_label: "Child",
  sex: "female",
  birth_year: 2008,
  birth_date: "2008-05-10",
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
  email: "robin@example.com",
  role: "owner",
  status: "pending",
  member_id: "mem_teen",
  kind: "graduation",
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
      <GraduateDialog familyId="fam_1" member={member} />
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: /set up their own account/i }));
  return client;
}

function submit() {
  fireEvent.change(screen.getByLabelText("Their email"), { target: { value: "robin@example.com" } });
  fireEvent.submit(screen.getByLabelText("Their email").closest("form")!);
}

describe("GraduateDialog", () => {
  it("explains the email invite without setup jargon", () => {
    openDialog();
    expect(screen.getByText(/We'll email .*an invite/)).toBeTruthy();
    expect(screen.queryByText(/server|configured/)).toBeNull();
    expect(screen.getByRole("button", { name: "Create invite" })).toBeTruthy();
  });

  it("shows the link-scope notice while keep-connected is on, and removes it when switched off", () => {
    openDialog();
    const toggle = screen.getByRole("switch", { name: "Send a connection request" });
    expect(toggle.getAttribute("aria-checked")).toBe("true"); // on by default
    expect(
      screen.getByText(
        "The other family must accept the request and confirm the person before sharing starts.",
      ),
    ).toBeTruthy();
    expect(screen.getByRole("note").textContent).toMatch(/everyone in their new family/);
    expect(screen.getByRole("note").textContent).toMatch(/now or later/);

    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-checked")).toBe("false");
    expect(screen.queryByRole("note")).toBeNull();
    expect(screen.queryByText(/everyone in their new family/)).toBeNull();

    fireEvent.click(toggle);
    expect(screen.getByRole("note").textContent).toMatch(/now or later/);
  });

  it("refreshes the pending invitations once the invite exists", async () => {
    vi.mocked(api.createGraduationInvite).mockResolvedValue(invitation());
    const client = openDialog();
    client.setQueryData(["invitations", "fam_1"], []);
    submit();

    await screen.findByText(LINK());
    expect(client.getQueryState(["invitations", "fam_1"])?.isInvalidated).toBe(true);
  });

  it("never says it emailed when the send failed — it says to share the link", async () => {
    vi.mocked(api.createGraduationInvite).mockResolvedValue(invitation({ email_delivery: "failed" }));
    openDialog();
    submit();

    await screen.findByText(LINK());
    expect(screen.queryByText(/We['’]ve emailed/)).toBeNull();
    expect(screen.getByText(/couldn['’]t send the invite email to robin@example\.com/)).toBeTruthy();
    expect(screen.getByText(/share it with Robin Doe/)).toBeTruthy();
    expect(screen.getByText("Nothing here changes until they accept.")).toBeTruthy();
  });

  it("does not say Copied when the browser refuses the copy, and says to copy it by hand", async () => {
    const writeText = vi.fn().mockRejectedValue(new Error("denied"));
    stubClipboard(writeText);
    vi.mocked(api.createGraduationInvite).mockResolvedValue(invitation());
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

  it("explains a person_reserved refusal in plain language", async () => {
    vi.mocked(api.createGraduationInvite).mockRejectedValue(
      new ApiError(
        409,
        "person_reserved: this person kept a private journal under their previous login, so only that login can be linked to them again",
      ),
    );
    openDialog();
    submit();

    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1));
    const shown = String(vi.mocked(toast.error).mock.calls[0][0]);
    expect(shown).toBe(
      "This person kept a private journal under their previous login, so only that login can be linked to them again.",
    );
    expect(shown).not.toContain("person_reserved");
  });
});
