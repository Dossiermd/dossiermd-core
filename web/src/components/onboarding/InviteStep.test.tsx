import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api";
import type { Member } from "@/lib/types";
import { StarterDirtyContext, StarterRecapContext } from "./contexts";
import { FollowUpHost } from "./FollowUpHost";
import { InviteStep } from "./InviteStep";

const api = vi.hoisted(() => ({ inviteMember: vi.fn() }));
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  api,
}));
const state = vi.hoisted(() => ({ user: { id: "u1", email_configured: true } as Record<string, unknown>, isOwner: false }));
vi.mock("@/providers/AuthProvider", async (original) => ({
  ...(await original<typeof import("@/providers/AuthProvider")>()),
  useAuth: () => ({ user: state.user }),
}));
vi.mock("@/lib/roles", async (original) => ({
  ...(await original<typeof import("@/lib/roles")>()),
  useUnitRole: () => ({ role: "admin", canEdit: true, canManage: true, isOwner: state.isOwner }),
}));

const self = { id: "self-1", display_name: "Jamie", is_self: true } as Member;

function setup() {
  const onDone = vi.fn();
  const addRecap = vi.fn();
  const setDirty = vi.fn();
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <StarterDirtyContext.Provider value={setDirty}>
        <StarterRecapContext.Provider value={addRecap}>
          {/* As the wizard mounts it: outside its dialog, so nothing here may need one. */}
          <FollowUpHost container={document.body}>
            <InviteStep familyId="f1" self={self} onDone={onDone} />
          </FollowUpHost>
        </StarterRecapContext.Provider>
      </StarterDirtyContext.Provider>
    </QueryClientProvider>,
  );
  return { onDone, addRecap, setDirty };
}

const email = () => screen.getByRole("textbox", { name: "Email" });
const send = () => screen.getByRole("button", { name: /Create invite/ });

beforeEach(() => {
  api.inviteMember.mockReset();
  state.user = { id: "u1", email_configured: true };
  state.isOwner = false;
});
afterEach(cleanup);

describe("InviteStep", () => {
  it("disables Create invite until an email is typed", () => {
    setup();
    expect((send() as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(email(), { target: { value: "sam@example.com" } });
    expect((send() as HTMLButtonElement).disabled).toBe(false);
  });

  it("offers the Owner role only to owners", () => {
    const roles = () => Array.from((screen.getByLabelText("Role") as HTMLSelectElement).options).map((o) => o.value);
    setup();
    expect(roles()).toEqual(["viewer", "member", "admin"]);
    cleanup();
    state.isOwner = true;
    setup();
    expect(roles()).toEqual(["viewer", "member", "admin", "owner"]);
  });

  it("sends email + role, then shows the delivery message, the link, and a recap item; Done finishes", async () => {
    api.inviteMember.mockResolvedValue({ id: "i1", email: "sam@example.com", token: "tok_1", email_delivery: "sent" });
    const { addRecap, onDone } = setup();
    fireEvent.change(email(), { target: { value: "sam@example.com" } });
    fireEvent.change(screen.getByLabelText("Role"), { target: { value: "admin" } });
    fireEvent.click(send());
    await waitFor(() => expect(api.inviteMember).toHaveBeenCalledTimes(1));
    const [fid, body, opts] = api.inviteMember.mock.calls[0];
    expect(fid).toBe("f1");
    expect(body).toEqual({ email: "sam@example.com", role: "admin" });
    expect(opts.idempotencyKey).toBeTruthy();
    expect(
      await screen.findByText(
        "We've sent an invite email to sam@example.com. You can also copy the link and share it with them.",
      ),
    ).toBeTruthy();
    expect(screen.getByText(`${window.location.origin}/accept-invite#token=tok_1`)).toBeTruthy();
    expect(addRecap).toHaveBeenCalledWith({ kind: "invite", id: "i1", label: "sam@example.com", href: "/users" });
    fireEvent.click(screen.getByRole("button", { name: "Done" }));
    expect(onDone).toHaveBeenCalledTimes(1);
  });

  it("says no email was sent when the instance sends none, and explains the link up front", async () => {
    state.user = { id: "u1", email_configured: false };
    api.inviteMember.mockResolvedValue({ id: "i1", email: "sam@example.com", token: "tok_1", email_delivery: "not_configured" });
    setup();
    expect(screen.getByText(/Email isn't set up here, so you'll get an invite link to share/)).toBeTruthy();
    fireEvent.change(email(), { target: { value: "sam@example.com" } });
    fireEvent.click(send());
    expect(
      await screen.findByText("No email was sent to sam@example.com. Copy the link and share it with them."),
    ).toBeTruthy();
  });

  it("shows the server's plain message on a refusal and keeps the typed values", async () => {
    api.inviteMember.mockRejectedValue(new ApiError(403, "user limit reached (2 login seats).", undefined, true));
    const { addRecap } = setup();
    fireEvent.change(email(), { target: { value: "sam@example.com" } });
    fireEvent.click(send());
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("user limit reached (2 login seats).");
    expect((email() as HTMLInputElement).value).toBe("sam@example.com");
    expect(addRecap).not.toHaveBeenCalled();
  });

  it("disables the form while the invite is pending and sends once", async () => {
    let release: (v: unknown) => void = () => {};
    api.inviteMember.mockReturnValue(new Promise((r) => { release = r; }));
    setup();
    fireEvent.change(email(), { target: { value: "sam@example.com" } });
    fireEvent.click(send());
    await waitFor(() => expect((send() as HTMLButtonElement).disabled).toBe(true));
    fireEvent.click(send());
    expect(api.inviteMember).toHaveBeenCalledTimes(1);
    release({ id: "i1", email: "sam@example.com", token: "t", email_delivery: null });
    await screen.findByRole("button", { name: "Done" });
  });

  it("reports typed input as dirty", async () => {
    const { setDirty } = setup();
    fireEvent.change(email(), { target: { value: "sam@example.com" } });
    await waitFor(() => expect(setDirty).toHaveBeenLastCalledWith(true));
  });
});
