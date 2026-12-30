import { vi } from "vitest";
vi.unmock("@/lib/api");
vi.mock("sonner", () => ({ toast: Object.assign(vi.fn(), { error: vi.fn(), success: vi.fn(), warning: vi.fn() }) }));
vi.mock("@/lib/featureFlags", () => ({ useFeatureFlags: () => () => false, useOperatorFlag: () => () => false, useOperatorFlagOff: () => false }));
vi.mock("@simplewebauthn/browser", () => ({ startAuthentication: vi.fn(), startRegistration: vi.fn() }));
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { toast } from "sonner";
import { startAuthentication } from "@simplewebauthn/browser";
import { afterEach, describe, expect, it } from "vitest";
import { api, ApiError, clearTokens, hasSession } from "@/lib/api";
import { establishSession } from "@/lib/browserSession.apiTestSupport";
import { formatDate, formatDateTime } from "@/lib/utils";
import { keysReleasedNotice, RECOVERY_ESCROW_COPY, withRelease } from "@/lib/recoveryEscrow";
import type { Me } from "@/lib/types";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { demoUnit } from "../../.storybook/withApp";
import { DevicesCard, EmailCard, PasskeysCard, KeysReleasedNotice, RecoveryPhraseCard, ResetHoldBanner, SecurityActivityCard, TwoFactorCard } from "./SecurityCards";
import { proofOf } from "@/test/passwordProof";

vi.mock("@/lib/opaqueAccount", async (original) =>
  (await import("@/test/passwordProof")).withoutExchange(await original()));

afterEach(() => { cleanup(); clearTokens(); vi.restoreAllMocks(); vi.mocked(toast.error).mockClear(); vi.mocked(toast.success).mockClear(); });

const HOLD = "For your safety, this change is available 42 minutes after signing in on a new device.";
const hold = () => new ApiError(403, HOLD, { code: "security_hold", message: HOLD, retry_after_seconds: 2520 }, true);

function mount(node: ReactNode, over: Partial<Me> = {}) {
  const user = { id: "u1", email: "ada@example.com", email_status: "verified", pending_email: null, ...over } as Me;
  const auth = { user, loading: false, sessionUnverified: false, login: vi.fn(), completeTwofa: vi.fn(), loginWithPasskey: vi.fn(), logout: vi.fn(), refreshUser: vi.fn(async () => {}) };
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  render(<QueryClientProvider client={client}><AuthContext.Provider value={auth}>
    <UnitContext.Provider value={{ units: [demoUnit], activeUnit: demoUnit, setActiveUnitId: () => {} }}>
      <MemoryRouter>{node}</MemoryRouter>
    </UnitContext.Provider>
  </AuthContext.Provider></QueryClientProvider>);
  return auth;
}

const row = (id: string, action: string, over: Record<string, unknown> = {}) => ({ id, at: "2026-11-01T09:30:00Z", action, ip: "203.0.113.9", client: "Firefox on Linux", ...over });

describe("the reset hold banner", () => {
  const at = "2026-11-09T12:00:00Z";

  it("renders nothing without a hold", () => {
    mount(<ResetHoldBanner />);
    expect(screen.queryByRole("button", { name: "Cancel reset" })).toBeNull();
  });

  it("states when the reset lands in account format, and cancels with the password", async () => {
    const cancel = vi.spyOn(api, "cancelResetHold").mockResolvedValue({ keys_released: false });
    const auth = mount(<ResetHoldBanner />, { reset_hold_release_at: at });
    expect(screen.getByText(`A password reset is waiting. It takes effect on ${formatDateTime(at)}. If this wasn't you, cancel it.`)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Cancel reset" }));
    expect(await screen.findByText("Enter your password or use a passkey to cancel the reset.")).toBeTruthy();
    expect(cancel).not.toHaveBeenCalled();
    await userEvent.type(screen.getByLabelText("Current password"), "current password");
    await userEvent.click(screen.getByRole("button", { name: "Confirm" }));
    await waitFor(() => expect(cancel).toHaveBeenCalledWith(proofOf("current password")));
    await waitFor(() => expect(auth.refreshUser).toHaveBeenCalled());
    expect(toast.success).toHaveBeenCalledWith("Password reset cancelled");
  });

  it("names a waiting 72-hour recovery and cancels it the same way", async () => {
    const cancel = vi.spyOn(api, "cancelResetHold").mockResolvedValue({ keys_released: false });
    mount(<ResetHoldBanner />, { reset_hold_release_at: at, reset_hold_kind: "recovery" });
    expect(screen.getByText(withRelease(RECOVERY_ESCROW_COPY.banner_recovery, formatDateTime(at)))).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Cancel reset" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Cancel recovery" }));
    await userEvent.type(await screen.findByLabelText("Current password"), "current password");
    await userEvent.click(screen.getByRole("button", { name: "Confirm" }));
    await waitFor(() => expect(cancel).toHaveBeenCalledWith(proofOf("current password")));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Recovery cancelled"));
  });

  it("shows a released recovery that has no release time left, so it can still be cancelled", () => {
    mount(<ResetHoldBanner />, { reset_hold_release_at: null, reset_hold_kind: "recovery_ready" });
    expect(screen.getByText(RECOVERY_ESCROW_COPY.banner_recovery_ready)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Cancel recovery" })).toBeTruthy();
  });

  it("says the keys were already released, even when the page still showed the wait", async () => {
    vi.spyOn(api, "cancelResetHold").mockResolvedValue({ keys_released: true });
    const view = mount(<ResetHoldBanner />, { reset_hold_release_at: at, reset_hold_kind: "recovery" });
    view.refreshUser.mockImplementation(async () => { view.user = { ...view.user, reset_hold_release_at: null, reset_hold_kind: null }; });
    await userEvent.click(screen.getByRole("button", { name: "Cancel recovery" }));
    await userEvent.type(await screen.findByLabelText("Current password"), "current password");
    await userEvent.click(screen.getByRole("button", { name: "Confirm" }));
    await waitFor(() => expect(view.refreshUser).toHaveBeenCalled());
    expect(toast.success).not.toHaveBeenCalled();
    expect(toast.warning).toHaveBeenCalledWith(RECOVERY_ESCROW_COPY.cancelled_keys_released);
  });

  it("tells the owner of released keys for as long as /me does", () => {
    mount(<KeysReleasedNotice />, { units: [demoUnit], keys_released: [{ family_id: demoUnit.id, released_at: at, can_change: true }] });
    expect(screen.getByRole("status").textContent).toBe(keysReleasedNotice(formatDate(at), demoUnit.name, true, true, false));
    cleanup();
    mount(<KeysReleasedNotice />);
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("cancels with a passkey assertion and no password", async () => {
    const begin = vi.spyOn(api, "stepUpPasskeyBegin").mockResolvedValue({ handle: "h1", options: {} } as never);
    vi.mocked(startAuthentication).mockResolvedValue({ id: "cred" } as never);
    const cancel = vi.spyOn(api, "cancelResetHold").mockResolvedValue({ keys_released: false });
    mount(<ResetHoldBanner />, { reset_hold_release_at: at });
    await userEvent.click(screen.getByRole("button", { name: "Cancel reset" }));
    await userEvent.click(await screen.findByRole("button", { name: "Use a passkey" }));
    await waitFor(() => expect(cancel).toHaveBeenCalledWith({ passkey_handle: "h1", passkey_assertion: { id: "cred" } }));
    expect(begin).toHaveBeenCalledWith({ purpose: "reauth", family_id: demoUnit.id });
  });

  it.each([
    [{ code: "passkey_too_new", message: "x" }, "That passkey was added after the reset was requested. Use your password or an older passkey."],
    [{ code: "reauth_required", message: "x" }, "Enter your password or use a passkey to cancel the reset."],
    [{ code: "reauth_failed", message: "x" }, "Could not confirm it's you. Try again."],
    ["current password is incorrect", "That password didn't match."],
  ])("keeps a refused cancel (%j) inline in the prompt and still re-reads /me", async (detail, copy) => {
    vi.spyOn(api, "cancelResetHold").mockRejectedValue(new ApiError(400, typeof detail === "string" ? detail : detail.message, detail, true));
    const auth = mount(<ResetHoldBanner />, { reset_hold_release_at: at });
    await userEvent.click(screen.getByRole("button", { name: "Cancel reset" }));
    await userEvent.type(await screen.findByLabelText("Current password"), "current password");
    await userEvent.click(screen.getByRole("button", { name: "Confirm" }));
    // reauth_required's copy is also the prompt's description: it then shows twice.
    const times = copy === "Enter your password or use a passkey to cancel the reset." ? 2 : 1;
    await waitFor(() => expect(within(screen.getByRole("dialog")).getAllByText(copy)).toHaveLength(times));
    expect(auth.refreshUser).toHaveBeenCalled();
  });

  it("a failed cancel says so and still re-reads /me", async () => {
    vi.spyOn(api, "cancelResetHold").mockRejectedValue(new ApiError(503, "Try later", undefined, true));
    const auth = mount(<ResetHoldBanner />, { reset_hold_release_at: at });
    await userEvent.click(screen.getByRole("button", { name: "Cancel reset" }));
    await userEvent.type(await screen.findByLabelText("Current password"), "current password");
    await userEvent.click(screen.getByRole("button", { name: "Confirm" }));
    expect(await within(screen.getByRole("dialog")).findByText("Try later")).toBeTruthy();
    expect(auth.refreshUser).toHaveBeenCalled();
  });
});

// An account with a passkey and no authenticator app proves passkey changes with the passkey.
describe("a passkey-only account", () => {
  it("removes a passkey with the password and a fresh reauth assertion", async () => {
    vi.spyOn(api, "twofaStatus").mockResolvedValue({ enabled: false, recovery_acknowledged: true, recovery_codes_remaining: 0, has_passkey: false });
    vi.spyOn(api, "listPasskeys").mockResolvedValue([{ id: "key", name: "Device", created_at: "2026-01-01T00:00:00Z", last_used_at: null }]);
    const begin = vi.spyOn(api, "stepUpPasskeyBegin").mockResolvedValue({ handle: "h9", options: {} } as never);
    vi.mocked(startAuthentication).mockResolvedValue({ id: "cred" } as never);
    const remove = vi.spyOn(api, "deletePasskey").mockResolvedValue(undefined);
    const auth = mount(<PasskeysCard />, { mfa_enrolled: true, is_demo: false, units: [demoUnit] });
    fireEvent.click(await screen.findByRole("button", { name: "Remove" }));
    expect(await screen.findByText("You'll also confirm with your passkey.")).toBeTruthy();
    fireEvent.change(await screen.findByLabelText("Current password"), { target: { value: "current password" } });
    fireEvent.click(await screen.findByRole("button", { name: "Remove passkey" }));
    await waitFor(() => expect(remove).toHaveBeenCalledWith("key", { current_password: "", ...proofOf("current password"), passkey_handle: "h9", passkey_assertion: { id: "cred" } }));
    expect(begin).toHaveBeenCalledWith({ purpose: "reauth", family_id: demoUnit.id });
    await waitFor(() => expect(auth.refreshUser).toHaveBeenCalled());
  });

  it("offers another passkey, and says which one confirms and which one is made", async () => {
    vi.spyOn(api, "twofaStatus").mockResolvedValue({ enabled: false, recovery_acknowledged: true, recovery_codes_remaining: 0, has_passkey: true });
    vi.spyOn(api, "listPasskeys").mockResolvedValue([{ id: "key", name: "Device", created_at: "2026-01-01T00:00:00Z", last_used_at: null }]);
    mount(<PasskeysCard />, { mfa_enrolled: true, is_demo: false, units: [demoUnit] });
    fireEvent.click(await screen.findByRole("button", { name: "Add another passkey" }));
    expect(await screen.findByText("You'll confirm with a passkey you already have, then create the new one.")).toBeTruthy();
    expect(screen.queryByText("You'll also confirm with your passkey.")).toBeNull();
  });

  it("learns passkey_required from an older /me and asks for the passkey on the next try", async () => {
    vi.spyOn(api, "twofaStatus").mockResolvedValue({ enabled: false, recovery_acknowledged: true, recovery_codes_remaining: 0, has_passkey: false });
    vi.spyOn(api, "listPasskeys").mockResolvedValue([{ id: "key", name: "Device", created_at: "2026-01-01T00:00:00Z", last_used_at: null }]);
    vi.spyOn(api, "deletePasskey").mockRejectedValue(new ApiError(400, "Use your passkey to confirm it's you.", { code: "passkey_required", message: "Use your passkey to confirm it's you." }, true));
    mount(<PasskeysCard />);
    fireEvent.click(await screen.findByRole("button", { name: "Remove" }));
    fireEvent.change(await screen.findByLabelText("Current password"), { target: { value: "current password" } });
    fireEvent.click(await screen.findByRole("button", { name: "Remove passkey" }));
    expect((await screen.findByText("Use your passkey to confirm it's you.")).getAttribute("role")).toBe("alert");
    expect(screen.getByText("You'll also confirm with your passkey.")).toBeTruthy();
  });
});

describe("the security activity card", () => {
  const card = () => screen.getByText("Recent activity").closest("section") ?? document.body;

  it("shows time, label, client and IP", async () => {
    vi.spyOn(api, "securityActivity").mockResolvedValue([row("a", "login_failed")]);
    mount(<SecurityActivityCard />);
    expect(await screen.findByText("Failed sign-in attempt")).toBeTruthy();
    expect(screen.getByText(formatDateTime("2026-11-01T09:30:00Z"))).toBeTruthy();
    expect(screen.getByText("Firefox on Linux")).toBeTruthy();
    expect(screen.getByText("IP 203.0.113.9")).toBeTruthy();
  });

  it("reads an unknown action as the fallback and leaves out what a worker row lacks", async () => {
    vi.spyOn(api, "securityActivity").mockResolvedValue([row("a", "brand_new", { ip: null, client: null })]);
    mount(<SecurityActivityCard />);
    expect(await screen.findByText("Account activity")).toBeTruthy();
    expect(screen.queryByText(/^IP /)).toBeNull();
  });

  it("claims nothing while loading or after a failed read, and retries", async () => {
    let release!: (rows: never[]) => void;
    const read = vi.spyOn(api, "securityActivity").mockRejectedValueOnce(new ApiError(500, "raw detail", undefined, true))
      .mockImplementationOnce(() => new Promise((resolve) => { release = resolve; }));
    mount(<SecurityActivityCard />);
    expect(screen.queryByText("No activity recorded yet.")).toBeNull();
    await screen.findByText("Couldn't load your account activity.");
    expect(screen.queryByText("No activity recorded yet.")).toBeNull();
    expect(screen.queryByText("raw detail")).toBeNull();
    fireEvent.click(within(card() as HTMLElement).getByRole("button", { name: /try again|retry/i }));
    await waitFor(() => expect(read).toHaveBeenCalledTimes(2));
    release([]);
    await screen.findByText("No activity recorded yet.");
  });

  it("pages through before, with the id of the last row, and stops on a short page", async () => {
    const full = Array.from({ length: 50 }, (_, i) => row(`id-${i}`, "login"));
    const read = vi.spyOn(api, "securityActivity").mockResolvedValueOnce(full).mockResolvedValueOnce([row("older", "logout")]);
    mount(<SecurityActivityCard />);
    await userEvent.click(await screen.findByRole("button", { name: "Show more" }));
    await screen.findByText("Signed out");
    expect(read.mock.calls[0][0]).toEqual({ limit: 50, before: undefined });
    expect(read.mock.calls[1][0]).toEqual({ limit: 50, before: "id-49" });
    expect(screen.queryByRole("button", { name: "Show more" })).toBeNull();
  });

  it("keeps the rows it has when a later page fails", async () => {
    const full = Array.from({ length: 50 }, (_, i) => row(`id-${i}`, "login"));
    vi.spyOn(api, "securityActivity").mockResolvedValueOnce(full).mockRejectedValueOnce(new ApiError(500, "raw", undefined, true));
    mount(<SecurityActivityCard />);
    await userEvent.click(await screen.findByRole("button", { name: "Show more" }));
    await screen.findByText("Couldn't load more activity.");
    expect(screen.getAllByText("Signed in")).toHaveLength(50);
  });
});

describe("a security_hold refusal", () => {
  const assertSessionKept = () => expect(hasSession()).toBe(true);
  const shows = async () => {
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(HOLD));
    assertSessionKept();
  };

  it("reaches every presenter as ApiError.message and leaves the session alone", async () => {
    await establishSession({ access_token: "access", token_type: "bearer" });
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ detail: { code: "security_hold", message: HOLD, retry_after_seconds: 2520 } }), { status: 403, headers: { "Content-Type": "application/json" } })));
    const error = await api.createApiToken({ name: "key" } as never).catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).message).toBe(HOLD);
    assertSessionKept();
    vi.unstubAllGlobals();
  });

  it("change email", async () => {
    await establishSession({ access_token: "access", token_type: "bearer" });
    vi.spyOn(api, "changeEmail").mockRejectedValue(hold());
    mount(<EmailCard />, { email: "ada@example.com" });
    fireEvent.change(screen.getByLabelText("New email address"), { target: { value: "next@example.com" } });
    fireEvent.change(screen.getByLabelText("Current password"), { target: { value: "current password" } });
    fireEvent.click(screen.getByRole("button", { name: "Change email" }));
    await shows();
  });

  it.each(["twofaSetup", "twofaDisable", "twofaEnable"] as const)("%s", async (method) => {
    await establishSession({ access_token: "access", token_type: "bearer" });
    vi.spyOn(api, "twofaStatus").mockResolvedValue({ enabled: method !== "twofaSetup", recovery_acknowledged: true, recovery_codes_remaining: 10, has_passkey: false });
    vi.spyOn(api, method).mockRejectedValue(hold());
    mount(<TwoFactorCard />);
    if (method === "twofaSetup") {
      fireEvent.change(await screen.findByLabelText("Current password"), { target: { value: "current password" } });
      fireEvent.click(screen.getByRole("button", { name: "Set up two-factor authentication" }));
    } else {
      const label = method === "twofaDisable" ? "Disable — enter a current code" : "Code for new recovery codes";
      fireEvent.change(await screen.findByLabelText(label), { target: { value: "123456" } });
      fireEvent.change(screen.getByLabelText("Current password"), { target: { value: "current password" } });
      fireEvent.click(screen.getByRole("button", { name: method === "twofaDisable" ? "Disable" : "Get new recovery codes" }));
    }
    await shows();
  });

  it("passkey add", async () => {
    await establishSession({ access_token: "access", token_type: "bearer" });
    vi.spyOn(api, "twofaStatus").mockResolvedValue({ enabled: false, recovery_acknowledged: true, recovery_codes_remaining: 0, has_passkey: false });
    vi.spyOn(api, "listPasskeys").mockResolvedValue([]);
    vi.spyOn(api, "passkeyRegisterBegin").mockRejectedValue(hold());
    mount(<PasskeysCard />);
    await act(async () => {});
    fireEvent.click(await screen.findByRole("button", { name: "Add a passkey" }));
    fireEvent.change(await screen.findByLabelText("Current password"), { target: { value: "current password" } });
    fireEvent.click(await screen.findByRole("button", { name: "Confirm & add passkey" }));
    await shows();
  });

  it("passkey delete shows it inside the dialog", async () => {
    await establishSession({ access_token: "access", token_type: "bearer" });
    vi.spyOn(api, "twofaStatus").mockResolvedValue({ enabled: false, recovery_acknowledged: true, recovery_codes_remaining: 0, has_passkey: false });
    vi.spyOn(api, "listPasskeys").mockResolvedValue([{ id: "key", name: "Device", created_at: "2026-01-01T00:00:00Z", last_used_at: null }]);
    vi.spyOn(api, "deletePasskey").mockRejectedValue(hold());
    mount(<PasskeysCard />);
    fireEvent.click(await screen.findByRole("button", { name: "Remove" }));
    fireEvent.change(await screen.findByLabelText("Current password"), { target: { value: "current password" } });
    fireEvent.click(await screen.findByRole("button", { name: "Remove passkey" }));
    expect((await screen.findByText(HOLD)).getAttribute("role")).toBe("alert");
    assertSessionKept();
  });

  it("device sign-out keeps the device list", async () => {
    await establishSession({ access_token: "access", token_type: "bearer" });
    vi.spyOn(api, "listDevices").mockResolvedValue([
      { id: "d1", label: "This laptop", current: true, platform: "web", created_at: "2026-01-01T00:00:00Z", last_seen_at: "2026-01-02T00:00:00Z" },
      { id: "d2", label: "Old phone", current: false, platform: "android", created_at: "2026-01-01T00:00:00Z", last_seen_at: "2026-01-02T00:00:00Z" },
    ] as never);
    vi.spyOn(api, "revokeDevice").mockRejectedValue(hold());
    mount(<DevicesCard />);
    fireEvent.click(await screen.findByRole("button", { name: /^Sign out Old phone/ }));
    await shows();
    expect(screen.queryByText("Could not load devices")).toBeNull();
    expect(screen.getByText("Old phone")).toBeTruthy();
  });

  it("recovery phrase reissue", async () => {
    await establishSession({ access_token: "access", token_type: "bearer" });
    vi.spyOn(api, "reissueRecoveryPhrase").mockRejectedValue(hold());
    mount(<RecoveryPhraseCard />);
    fireEvent.change(screen.getByLabelText("Confirm your password"), { target: { value: "current password" } });
    fireEvent.click(screen.getByRole("button", { name: "Reissue recovery phrase" }));
    await shows();
  });
});
