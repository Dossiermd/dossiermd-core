// The forms a login whose password is never sent uses after sign-up: the shared re-auth form,
// step-up, cancelling a held reset, password change, email change, the Secret Key prompt, the
// waiting state and the owner's "Share access". Each runs against the in-test server half
// (src/test/opaqueServer.ts) and each asserts that no password appears in any request sent.
import { vi } from "vitest";
vi.unmock("@/lib/api");
vi.mock("@noble/hashes/argon2.js", () => import("@/test/fastArgon2"));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn() } }));
const unit = vi.hoisted(() => ({ active: { id: "", role: "owner" as string } }));
vi.mock("@/providers/UnitProvider", () => ({ useUnit: () => ({ activeUnit: unit.active, units: [unit.active] }) }));
vi.mock("@/lib/roles", async (original) => ({
  ...await original<typeof import("@/lib/roles")>(),
  useUnitRole: () => ({ role: unit.active.role, canManage: true, canEdit: true }),
}));

import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClientProvider } from "@tanstack/react-query";
import axe from "axe-core";
import { useState, type ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { toast } from "sonner";
import { FamilyAccessInventory, WAITING_FOR_ACCESS } from "@/components/FamilyAccessInventory";
import {
  FAMILY_KEY_CHECK_AGAIN, FAMILY_KEY_TRY_AGAIN, FAMILY_KEY_UNREADABLE_BODY, FAMILY_KEY_UNREADABLE_TITLE, FAMILY_KEY_WAITING_BODY,
  FAMILY_KEY_WAITING_STILL, FAMILY_KEY_WAITING_TITLE, FAMILY_KEY_WAITING_UNREAD, FamilyKeyGate,
} from "@/components/FamilyKeyGate";
import { ReauthFields, useReauthForm } from "@/components/ReauthFields";
import { SECRET_KEY_PROMPT_TITLE, SecretKeyPromptHost } from "@/components/SecretKeyPrompt";
import { EmailCard, PasswordCard, ResetHoldBanner } from "@/components/SecurityCards";
import { SHARE_KEY_LIMIT, SHARE_KEY_RESET_CHECK, SHARE_KEY_TITLE } from "@/components/ShareFamilyKeyDialog";
import { formatDate } from "@/lib/utils";
import { api, clearTokens, type PendingOpaqueSignup } from "@/lib/api";
import { json } from "@/lib/browserSession.fixtures";
import type { CapabilityHandle } from "@/bootstrap/capability";
import { forgetAccountNeedsSecretKey, startOpaqueInvitation } from "@/lib/opaqueAccount";
import { createQueryClient } from "@/lib/queryClient";
import type { Me } from "@/lib/types";
import { RecentAuthBoundary, useRecentAuth } from "@/lib/useRecentAuth";
import { VAULT_LOCKED_EVENT, clearVaultCustody, hasVaultBundle, notePendingFamilyKeys, setServerKeyConfirmHandler } from "@/lib/vaultCustody";
import { AuthContext } from "@/providers/AuthProvider";
import gateFixture from "../../../tests/fixtures/family_key_gate_v1.json";
import { expectNeverOnWire, FakeOpaqueServer, INVITE_HANDLE, MAILED_CODE } from "@/test/opaqueServer";

const PASSWORD = "Correct-Horse-Battery-77!";
const NEW_PASSWORD = "Entirely-Different-Words-88!";
const EMAIL = "owner@example.com";
const ACCEPTANCE = { age_confirmed: true, terms_version: "1", privacy_version: "1", health_consent: true } as never;

let server: FakeOpaqueServer;
let me: Me;
let familyId: string;
const paths = () => server.requests.map((r) => r.path);
const sent = (path: string) => JSON.parse(server.requests.filter((r) => r.path === path).slice(-1)[0].body) as Record<string, unknown>;

beforeEach(async () => {
  server = new FakeOpaqueServer();
  server.extra.set("/auth/2fa/status", () => json({ enabled: false }));
  vi.stubGlobal("fetch", vi.fn(server.fetch));
  setServerKeyConfirmHandler(() => true);
  const pending = await api.opaqueRegister({ email: EMAIL, password: PASSWORD, display_name: "Owner", family_name: "Unit", country: "GB", acceptance: ACCEPTANCE });
  await (pending as PendingOpaqueSignup).finish(MAILED_CODE);
  const account = server.accounts.get(EMAIL)!;
  familyId = [...server.families.keys()][0];
  unit.active = { id: familyId, role: "owner" };
  me = { id: account.user_id, email: EMAIL, display_name: "Owner", units: [{ id: familyId, name: "Unit", role: "owner" }], reset_hold_release_at: null } as unknown as Me;
  forgetAccountNeedsSecretKey();
  server.requests.length = 0;
  vi.mocked(toast.success).mockClear();
  vi.mocked(toast.error).mockClear();
});
afterEach(async () => {
  cleanup();
  setServerKeyConfirmHandler(null);
  forgetAccountNeedsSecretKey();
  await clearVaultCustody();
  await clearTokens();
  localStorage.clear();
  vi.unstubAllGlobals();
});

function wrap(ui: ReactNode, user: Me = me) {
  const auth = { user, loading: false, sessionUnverified: false, login: vi.fn(), completeTwofa: vi.fn(), loginWithPasskey: vi.fn(), logout: vi.fn(), refreshUser: vi.fn() };
  return (
    <MemoryRouter>
      <QueryClientProvider client={createQueryClient()}>
        <AuthContext.Provider value={auth as never}>{ui}</AuthContext.Provider>
      </QueryClientProvider>
    </MemoryRouter>
  );
}

describe("the shared re-auth form (leave, move out, delete person, new family)", () => {
  function Leave() {
    const form = useReauthForm(familyId, "test", true);
    const [result, setResult] = useState("");
    return (
      <form onSubmit={(e) => {
        e.preventDefault();
        void form.body()
          .then((body) => api.leaveFamily(familyId, { stays: "everything", take_copy: false, accept_no_owner: false, ...body }))
          .then(() => setResult("left"), (err: unknown) => setResult(form.message(err) ?? "failed"));
      }}>
        <ReauthFields id="t" form={form} disabled={false} />
        <button type="submit">Leave</button>
        <output>{result}</output>
      </form>
    );
  }

  it("never puts the password on the wire: the request carries the proof and an empty password", async () => {
    const leavePath = `/families/${familyId}/leave`;
    server.extra.set(leavePath, (body) => server.reauthAccepted(body, "password") ?? json({ erased: false, request_id: null }, 202));
    const user = userEvent.setup();
    render(wrap(<Leave />));
    // The person types into the same field as always.
    await user.type(screen.getByLabelText("Your password"), PASSWORD);
    await user.click(screen.getByRole("button", { name: "Leave" }));
    expect(await screen.findByText("left")).toBeTruthy(); // the server verified the proof
    const body = sent(leavePath);
    expect(body).toMatchObject({ password: "", opaque_ceremony_id: expect.any(String), opaque_ke3: expect.any(String) });
    expect(paths()).toContain("/auth/opaque/reauth/start");
    expectNeverOnWire(server, PASSWORD);
  });

  it("says the password didn't match without sending the sensitive request", async () => {
    const leavePath = `/families/${familyId}/leave`;
    const user = userEvent.setup();
    render(wrap(<Leave />));
    await user.type(screen.getByLabelText("Your password"), "not-my-password");
    await user.click(screen.getByRole("button", { name: "Leave" }));
    expect(await screen.findByText("That password didn't match.")).toBeTruthy();
    expect(paths()).not.toContain(leavePath);
    expectNeverOnWire(server, "not-my-password");
  });

  it("asks for the Secret Key in the one prompt, and sends nothing when it is declined", async () => {
    server.accounts.get(EMAIL)!.has_secret_key = true;
    const user = userEvent.setup();
    render(wrap(<><Leave /><SecretKeyPromptHost /></>));
    await user.type(screen.getByLabelText("Your password"), PASSWORD);
    await user.click(screen.getByRole("button", { name: "Leave" }));
    const dialog = await screen.findByRole("dialog", { name: SECRET_KEY_PROMPT_TITLE });
    expect(await axe.run(dialog, { rules: { "color-contrast": { enabled: false } } })).toMatchObject({ violations: [] });
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(await screen.findByText("This account also needs its Secret Key to confirm your password.")).toBeTruthy();
    expect(paths()).not.toContain("/auth/opaque/reauth/start");
    expectNeverOnWire(server, PASSWORD);
  });
});

describe("step-up and cancelling a held reset", () => {
  function Download() {
    const auth = useRecentAuth();
    const [result, setResult] = useState("");
    return <><button onClick={() => void auth.run({ kind: "backup", familyId }, async () => "Admitted").then(setResult, (e: Error) => setResult(e.message))}>Download</button><output>{result}</output></>;
  }

  it("step-up never puts the password on the wire: the pair in place of current_password", async () => {
    server.extra.set("/auth/step-up", (body) => server.reauthAccepted(body, "current_password") ?? json({ step_up_token: "receipt", expires_at: "2099-01-01T00:00:00Z" }));
    const user = userEvent.setup();
    render(wrap(<RecentAuthBoundary familyId={familyId}><Download /></RecentAuthBoundary>));
    await user.click(screen.getByRole("button", { name: "Download" }));
    await user.type(await screen.findByLabelText("Current password"), PASSWORD);
    await user.click(screen.getByRole("button", { name: "Confirm" }));
    expect(await screen.findByText("Admitted")).toBeTruthy();
    const body = sent("/auth/step-up");
    expect(Object.keys(body).sort()).toEqual(["family_id", "opaque_ceremony_id", "opaque_ke3", "purpose"]);
    expectNeverOnWire(server, PASSWORD);
  });

  it("cancelling a held reset never puts the password on the wire", async () => {
    server.extra.set("/auth/reset-hold", (body) => server.reauthAccepted(body, "current_password") ?? Response.json({ keys_released: false }));
    const held = { ...me, reset_hold_release_at: "2026-12-04T10:00:00Z" } as Me;
    const user = userEvent.setup();
    render(wrap(<ResetHoldBanner />, held));
    await user.click(screen.getByRole("button", { name: "Cancel reset" }));
    await user.type(await screen.findByLabelText("Current password"), PASSWORD);
    await user.click(screen.getByRole("button", { name: "Confirm" }));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Password reset cancelled"));
    expect(Object.keys(sent("/auth/reset-hold")).sort()).toEqual(["opaque_ceremony_id", "opaque_ke3"]);
    expectNeverOnWire(server, PASSWORD);
  });
});

describe("password and email cards", () => {
  it("changes the password without either password on the wire, and keeps the vault unlocked", async () => {
    const user = userEvent.setup();
    render(wrap(<PasswordCard />));
    await user.type(screen.getByLabelText("Current password"), PASSWORD);
    await user.type(screen.getByLabelText("New password"), NEW_PASSWORD);
    await user.type(screen.getByLabelText("Confirm new password"), NEW_PASSWORD);
    await user.click(screen.getByRole("button", { name: /change password/i }));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Password changed"), { timeout: 8000 });
    expect(server.accounts.get(EMAIL)!.cred_version).toBe(2);
    expect(paths()).not.toContain("/auth/change-password");
    expect(paths()).toContain("/auth/opaque/change-password/finish");
    expect(await hasVaultBundle(familyId)).toBe(true);
    expectNeverOnWire(server, PASSWORD, NEW_PASSWORD);
  });

  it("refuses a too-short new password here, since the server never sees it", async () => {
    const user = userEvent.setup();
    render(wrap(<PasswordCard />));
    await user.type(screen.getByLabelText("Current password"), PASSWORD);
    await user.type(screen.getByLabelText("New password"), "short");
    await user.type(screen.getByLabelText("Confirm new password"), "short");
    await user.click(screen.getByRole("button", { name: /change password/i }));
    expect(await screen.findByText("Use 12 to 256 characters.")).toBeTruthy();
    expect(paths()).toEqual([]);
  });

  it("changes the sign-in email by rebuilding the login under the new address; the password is never on the wire", async () => {
    const user = userEvent.setup();
    render(wrap(<EmailCard />));
    await user.type(screen.getByLabelText("New email address"), "new@example.com");
    await user.type(screen.getByLabelText("Current password"), PASSWORD);
    await user.click(screen.getByRole("button", { name: "Change email" }));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Email changed — sign in with your new address."), { timeout: 8000 });
    expect(paths()).toContain("/auth/opaque/reauth/start");
    const body = sent("/auth/change-email");
    expect(body.current_password).toBe("");
    expect(body.opaque_rebind).toMatchObject({ cred_version: 2 });
    expectNeverOnWire(server, PASSWORD);
    // The same password now signs in under the new address only, and opens the same keys.
    expect(server.accounts.has(EMAIL)).toBe(false);
    await clearVaultCustody();
    await api.opaqueLogin({ email: "new@example.com", password: PASSWORD });
    expect(await hasVaultBundle(familyId)).toBe(true);
  });

  it("changes nothing when the current password is wrong", async () => {
    const user = userEvent.setup();
    render(wrap(<EmailCard />));
    await user.type(screen.getByLabelText("New email address"), "new@example.com");
    await user.type(screen.getByLabelText("Current password"), "Not-The-Password-11!");
    await user.click(screen.getByRole("button", { name: "Change email" }));
    await waitFor(() => expect(toast.error).toHaveBeenCalled(), { timeout: 8000 });
    expect(paths()).not.toContain("/auth/change-email");
    expect(server.accounts.get(EMAIL)!.cred_version).toBe(1);
  });
});

describe("waiting for the family key, and the owner sharing it", () => {
  async function inviteSam() {
    server.invitation = { email: "sam@example.com", family_id: familyId, kind: "join", available: true };
    const ceremony = await startOpaqueInvitation({
      withHandle: (work) => work(INVITE_HANDLE as CapabilityHandle), kind: "join", email: "sam@example.com",
      password: "A-Different-Invitee-Phrase-9!", displayName: "Sam Carter", country: "GB", acceptance: ACCEPTANCE,
    });
    await ceremony.finish(MAILED_CODE);
    return server.accounts.get("sam@example.com")!;
  }

  it("shows the member a waiting state instead of the pages, and no errors", async () => {
    await inviteSam(); // this browser is now the new member's
    const user = userEvent.setup();
    const view = render(wrap(<FamilyKeyGate familyId={familyId}><p>family records</p></FamilyKeyGate>));
    expect(screen.getByRole("heading", { name: FAMILY_KEY_WAITING_TITLE })).toBeTruthy();
    expect(screen.queryByText("family records")).toBeNull();
    expect(await axe.run(view.container, { rules: { "color-contrast": { enabled: false } } })).toMatchObject({ violations: [] });
    await user.click(screen.getByRole("button", { name: "Check again" }));
    expect(await screen.findByText(FAMILY_KEY_WAITING_STILL)).toBeTruthy();
    // Once an owner has shared access the notice goes away.
    notePendingFamilyKeys({ pending_family_keys: [] });
    expect(await screen.findByText("family records")).toBeTruthy();
  });

  it("uses the copy all three clients share", () => {
    const { copy } = gateFixture;
    expect([FAMILY_KEY_WAITING_TITLE, FAMILY_KEY_WAITING_BODY, FAMILY_KEY_WAITING_STILL, FAMILY_KEY_WAITING_UNREAD, FAMILY_KEY_CHECK_AGAIN])
      .toEqual([copy.waiting_title, copy.waiting_body, copy.waiting_still, copy.check_failed, copy.check_again]);
    expect([FAMILY_KEY_UNREADABLE_TITLE, FAMILY_KEY_UNREADABLE_BODY, FAMILY_KEY_TRY_AGAIN])
      .toEqual([copy.unreadable_title, copy.unreadable_body, copy.try_again]);
  });

  it("says when a family's key doesn't open here, and asks for the password only on request", async () => {
    await clearVaultCustody();
    const shared = server.families.get(familyId)!.wraps.get(me.id)!;
    const good = shared.wrapped_vk;
    shared.wrapped_vk = "AAAA";
    // The password is right and the unlock succeeds; only this family stays closed.
    await expect(api.unlockVaultInPlace({ email: EMAIL, password: PASSWORD })).resolves.toMatchObject({ unlocked: 0 });
    const asked = vi.fn();
    window.addEventListener(VAULT_LOCKED_EVENT, asked);
    try {
      const user = userEvent.setup();
      const view = render(wrap(<FamilyKeyGate familyId={familyId}><p>family records</p></FamilyKeyGate>));
      expect(screen.getByRole("heading", { name: FAMILY_KEY_UNREADABLE_TITLE })).toBeTruthy();
      expect(screen.queryByText("family records")).toBeNull();
      expect(await axe.run(view.container, { rules: { "color-contrast": { enabled: false } } })).toMatchObject({ violations: [] });
      for (const path of ["/support", "/audit"]) {
        const open = render(<MemoryRouter initialEntries={[path]}><FamilyKeyGate familyId={familyId}><p>open page</p></FamilyKeyGate></MemoryRouter>);
        expect(screen.getByText("open page")).toBeTruthy();
        open.unmount();
      }
      expect(asked).not.toHaveBeenCalled();
      await user.click(screen.getByRole("button", { name: FAMILY_KEY_TRY_AGAIN }));
      expect(asked).toHaveBeenCalledTimes(1);
      expect((asked.mock.calls[0][0] as CustomEvent).detail).toMatchObject({ family_id: familyId, asked: true });
      shared.wrapped_vk = good;
      await api.unlockVaultInPlace({ email: EMAIL, password: PASSWORD });
      expect(await screen.findByText("family records")).toBeTruthy();
    } finally {
      window.removeEventListener(VAULT_LOCKED_EVENT, asked);
    }
  });

  it("lets an owner share access only after naming the person and an explicit click; the password stays here", async () => {
    const sam = await inviteSam();
    // Back in the owner's browser.
    server.current = me.id;
    forgetAccountNeedsSecretKey();
    server.extra.set(`/families/${familyId}/memberships`, () => json([
      { user_id: me.id, display_name: "Owner", email: EMAIL, email_status: "verified", is_self: true, role: "owner", pending_role: null, member_id: null },
      { user_id: sam.user_id, display_name: "Sam Carter", email: "sam@example.com", email_status: "verified", is_self: false, role: "member", pending_role: null, member_id: null },
    ]));
    server.extra.set(`/families/${familyId}/invitations`, () => json([]));
    const { markOpaqueSession } = await import("@/lib/vaultCustody");
    markOpaqueSession(me.id);
    server.requests.length = 0;

    const user = userEvent.setup();
    render(wrap(<FamilyAccessInventory familyId={familyId} />));
    expect(await screen.findByText(WAITING_FOR_ACCESS)).toBeTruthy();
    // Listing the roster shares nothing.
    expect(paths()).not.toContain(`/units/${familyId}/member-keys`);
    await user.click(screen.getByRole("button", { name: "Share access with Sam Carter" }));
    const dialog = await screen.findByRole("dialog", { name: SHARE_KEY_TITLE });
    // The owner is shown whom they are sharing with: name and email.
    expect(within(dialog).getByText("Sam Carter")).toBeTruthy();
    expect(within(dialog).getByText("sam@example.com")).toBeTruthy();
    // And told the limit before the click: a shared key can't be taken back.
    expect(within(dialog).getByText(SHARE_KEY_LIMIT)).toBeTruthy();
    expect(await axe.run(dialog, { rules: { "color-contrast": { enabled: false } } })).toMatchObject({ violations: [] });
    expect(paths().filter((p) => p === `/units/${familyId}/member-keys`)).toHaveLength(0);

    await user.type(within(dialog).getByLabelText("Your password"), PASSWORD);
    await user.click(within(dialog).getByRole("button", { name: "Share access" }));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Access shared with Sam Carter"), { timeout: 8000 });
    expect(server.families.get(familyId)!.wraps.has(sam.user_id)).toBe(true);
    expect(sent(`/units/${familyId}/member-keys`).user_id).toBe(sam.user_id);
    expect(paths()).toContain("/auth/opaque/reauth/finish");
    expect(paths()).not.toContain("/auth/opaque/login/start");
    expect(server.charged.get(EMAIL)).toBe(0);
    expect(toast.warning).not.toHaveBeenCalled();
    await waitFor(() => expect(screen.queryByText(WAITING_FOR_ACCESS)).toBeNull());
    expectNeverOnWire(server, PASSWORD);
  }, 30_000);

  it("tells the owner that the waiting member reset their password, and when", async () => {
    const sam = await inviteSam();
    server.current = me.id;
    forgetAccountNeedsSecretKey();
    server.extra.set(`/families/${familyId}/memberships`, () => json([
      { user_id: me.id, display_name: "Owner", email: EMAIL, email_status: "verified", is_self: true, role: "owner", pending_role: null, member_id: null },
      { user_id: sam.user_id, display_name: "Sam Carter", email: "sam@example.com", email_status: "verified", is_self: false, role: "member", pending_role: null, member_id: null },
    ]));
    server.extra.set(`/families/${familyId}/invitations`, () => json([]));
    server.extra.set(`/units/${familyId}/member-keys/public`, () => json([
      { user_id: sam.user_id, pub_user_kem: sam.pub_user_kem, pub_user_sign: sam.pub_user_sign, has_family_key: false, reset_on: "2026-12-20" },
    ]));
    const { markOpaqueSession } = await import("@/lib/vaultCustody");
    markOpaqueSession(me.id);

    const user = userEvent.setup();
    render(wrap(<FamilyAccessInventory familyId={familyId} />));
    await user.click(await screen.findByRole("button", { name: "Share access with Sam Carter" }));
    const dialog = await screen.findByRole("dialog", { name: SHARE_KEY_TITLE });
    expect(within(dialog).getByText(`Reset on ${formatDate("2026-12-20")}`)).toBeTruthy();
    expect(within(dialog).getByText(SHARE_KEY_RESET_CHECK)).toBeTruthy();
  }, 30_000);
});
