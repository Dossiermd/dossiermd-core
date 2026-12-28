import { establishSession as saveTokens } from "@/lib/browserSession.apiTestSupport";
import { vi } from "vitest";
vi.unmock("@/lib/api");
vi.mock("@simplewebauthn/browser", () => ({ startRegistration: vi.fn(async () => ({ id: "credential" })) }));
vi.mock("qrcode", () => ({ default: { toDataURL: vi.fn(async () => "data:image/png;base64,qr") } }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, expect, it } from "vitest";
import { toast } from "sonner";
import { AuthContext } from "@/providers/AuthProvider";
import { api, ApiError, clearTokens } from "@/lib/api";
import { PasskeysCard, TwoFactorCard } from "./SecurityCards";
import { proofOf } from "@/test/passwordProof";

vi.mock("@/lib/opaqueAccount", async (original) =>
  (await import("@/test/passwordProof")).withoutExchange(await original()));

afterEach(() => { cleanup(); vi.useRealTimers(); vi.restoreAllMocks(); vi.unstubAllGlobals(); clearTokens(); });

function mount(ui: React.ReactNode) {
  return render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })}>{ui}</QueryClientProvider>);
}

it("2FA enable asks for and sends the current password and preserves the server refusal", async () => {
  vi.spyOn(api, "twofaStatus").mockResolvedValue({ enabled: false, recovery_acknowledged: false, recovery_codes_remaining: 0, has_passkey: false });
  vi.spyOn(api, "twofaSetup").mockResolvedValue({ secret: "secret", uri: "otpauth://test" });
  const enable = vi.spyOn(api, "twofaEnable").mockRejectedValue(new ApiError(400, "current password is incorrect"));
  mount(<TwoFactorCard />);
  const user = userEvent.setup();
  // Setup itself needs the password now: it is entered first and carried into Confirm & enable.
  await user.type(await screen.findByLabelText("Current password"), "current password");
  await user.click(await screen.findByRole("button", { name: "Set up two-factor authentication" }));
  expect(api.twofaSetup).toHaveBeenCalledWith({ current_password: "", ...proofOf("current password") });
  const button = await screen.findByRole("button", { name: "Confirm & enable" });
  expect((button as HTMLButtonElement).disabled).toBe(true);
  await user.type(screen.getByLabelText("Code from app"), "123456");
  await user.click(button);
  await waitFor(() => expect(enable).toHaveBeenCalledWith({ code: "123456", current_password: "", ...proofOf("current password") }));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("current password is incorrect"));
});

it.each([false, true])("passkey enrollment asks for password and enabled TOTP (%s)", async (enabled) => {
  vi.spyOn(api, "twofaStatus").mockResolvedValue({ enabled, recovery_acknowledged: false, recovery_codes_remaining: enabled ? 10 : 0, has_passkey: false });
  vi.spyOn(api, "listPasskeys").mockResolvedValue([]);
  const begin = vi.spyOn(api, "passkeyRegisterBegin").mockResolvedValue({ challenge: "challenge" });
  vi.spyOn(api, "passkeyRegisterComplete").mockResolvedValue({ id: "key", name: "This device" });
  mount(<PasskeysCard />);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Add a passkey" }));
  const confirm = await screen.findByRole("button", { name: "Confirm & add passkey" });
  expect(begin).not.toHaveBeenCalled();
  await user.type(screen.getByLabelText("Current password"), "current password");
  if (enabled) {
    expect((confirm as HTMLButtonElement).disabled).toBe(true);
    await user.type(screen.getByLabelText("Two-factor or recovery code"), "123456");
  } else expect(screen.queryByLabelText("Two-factor or recovery code")).toBeNull();
  await user.click(confirm);
  await waitFor(() => expect(begin).toHaveBeenCalledWith({ current_password: "", ...proofOf("current password"), ...(enabled ? { totp_code: "123456" } : {}) }));
  await waitFor(() => expect(screen.queryByLabelText("Current password")).toBeNull());
});

it("passkey enrollment can retry when the required two-factor status read fails", async () => {
  vi.spyOn(api, "twofaStatus").mockRejectedValueOnce(new ApiError(400, "unavailable")).mockResolvedValue({ enabled: false, recovery_acknowledged: false, recovery_codes_remaining: 0, has_passkey: false });
  vi.spyOn(api, "listPasskeys").mockResolvedValue([]);
  mount(<PasskeysCard />);
  const user = userEvent.setup();
  expect(await screen.findByText("Two-factor status couldn't be checked. Connect to the internet and try again.")).toBeTruthy();
  expect((screen.getByRole("button", { name: "Add a passkey" }) as HTMLButtonElement).disabled).toBe(true);
  await user.click(screen.getByRole("button", { name: "Retry" }));
  await waitFor(() => expect((screen.getByRole("button", { name: "Add a passkey" }) as HTMLButtonElement).disabled).toBe(false));
});

const passkey = { id: "key-1", name: "Phone", created_at: "2026-10-11T12:00:00Z", last_used_at: null };

it.each([false, true])("passkey removal confirms the password and any enabled second factor (%s)", async (enabled) => {
  vi.spyOn(api, "twofaStatus").mockResolvedValue({ enabled, recovery_acknowledged: false, recovery_codes_remaining: enabled ? 10 : 0, has_passkey: false });
  vi.spyOn(api, "listPasskeys").mockResolvedValue([passkey]);
  const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) => new Response(null, { status: 204 }));
  vi.stubGlobal("fetch", fetchMock);
  await saveTokens({ access_token: "access", refresh_token: "refresh", token_type: "bearer" });
  mount(<PasskeysCard />);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Remove" }));
  expect(fetchMock).not.toHaveBeenCalled();
  await screen.findByRole("dialog", { name: "Remove “Phone”?" });
  const confirm = screen.getByRole("button", { name: "Remove passkey" });
  expect(confirm).toHaveProperty("disabled", true);
  await user.type(screen.getByLabelText("Current password"), " current password ");
  if (enabled) {
    expect(confirm).toHaveProperty("disabled", true);
    await user.type(screen.getByLabelText("Two-factor or recovery code"), " RECOVERY-CODE ");
  } else expect(screen.queryByLabelText("Two-factor or recovery code")).toBeNull();
  await user.click(confirm);
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(fetchMock).toHaveBeenCalledTimes(1);
  expect(fetchMock.mock.calls[0][0]).toMatch(/\/auth\/passkeys\/key-1$/);
  const init = fetchMock.mock.calls[0][1] as RequestInit;
  expect(init.method).toBe("DELETE");
  expect(JSON.parse(init.body as string)).toEqual({
    current_password: "", ...proofOf(" current password "), ...(enabled ? { totp_code: "RECOVERY-CODE" } : {}),
  });
});

it("a refused passkey removal preserves the key and displays the backend error", async () => {
  vi.spyOn(api, "twofaStatus").mockResolvedValue({ enabled: false, recovery_acknowledged: false, recovery_codes_remaining: 0, has_passkey: false });
  vi.spyOn(api, "listPasskeys").mockResolvedValue([passkey]);
  vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ detail: "current password is incorrect" }), {
    status: 403, headers: { "content-type": "application/json" },
  })));
  await saveTokens({ access_token: "access", refresh_token: "refresh", token_type: "bearer" });
  mount(<PasskeysCard />);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Remove" }));
  await user.type(screen.getByLabelText("Current password"), "wrong password");
  await user.click(screen.getByRole("button", { name: "Remove passkey" }));
  expect((await screen.findByRole("alert")).textContent).toBe("current password is incorrect");
  expect(screen.getByRole("dialog", { name: "Remove “Phone”?" })).toBeTruthy();
  expect(screen.getByText("Phone")).toBeTruthy();
});

it("cancelling passkey removal clears confirmation credentials", async () => {
  vi.spyOn(api, "twofaStatus").mockResolvedValue({ enabled: true, recovery_acknowledged: false, recovery_codes_remaining: 10, has_passkey: false });
  vi.spyOn(api, "listPasskeys").mockResolvedValue([passkey]);
  const del = vi.spyOn(api, "deletePasskey").mockResolvedValue();
  mount(<PasskeysCard />);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Remove" }));
  await user.type(screen.getByLabelText("Current password"), "current password");
  await user.type(screen.getByLabelText("Two-factor or recovery code"), "123456");
  await user.click(screen.getByRole("button", { name: "Cancel" }));
  await user.click(screen.getByRole("button", { name: "Remove" }));
  expect(screen.getByLabelText("Current password")).toHaveProperty("value", "");
  expect(screen.getByLabelText("Two-factor or recovery code")).toHaveProperty("value", "");
  expect(del).not.toHaveBeenCalled();
});

it("passkey removal is unavailable until the second-factor status can be checked", async () => {
  vi.spyOn(api, "twofaStatus").mockRejectedValueOnce(new ApiError(503, "unavailable")).mockResolvedValue({ enabled: false, recovery_acknowledged: false, recovery_codes_remaining: 0, has_passkey: false });
  vi.spyOn(api, "listPasskeys").mockResolvedValue([passkey]);
  mount(<PasskeysCard />);
  const user = userEvent.setup();
  await screen.findByRole("alert");
  expect(screen.getByRole("button", { name: "Remove" })).toHaveProperty("disabled", true);
  await user.click(screen.getByRole("button", { name: "Retry" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Remove" })).toHaveProperty("disabled", false));
});

it("passkey opening refreshes cached two-factor status from another device", async () => {
  const status = vi.spyOn(api, "twofaStatus").mockResolvedValueOnce({ enabled: false, recovery_acknowledged: false, recovery_codes_remaining: 0, has_passkey: false }).mockResolvedValue({ enabled: true, recovery_acknowledged: false, recovery_codes_remaining: 10, has_passkey: false });
  vi.spyOn(api, "listPasskeys").mockResolvedValue([]);
  mount(<PasskeysCard />);
  const user = userEvent.setup();
  const open = await screen.findByRole("button", { name: "Add a passkey" });
  await waitFor(() => expect((open as HTMLButtonElement).disabled).toBe(false));
  await user.click(open);
  expect(await screen.findByLabelText("Two-factor or recovery code")).toBeTruthy();
  expect(status).toHaveBeenCalledTimes(2);
});

it.each(["invalid two-factor code", "two-factor code is required"])("a stale passkey form refreshes and reveals the code field after %s", async (detail) => {
  const status = vi.spyOn(api, "twofaStatus").mockResolvedValue({ enabled: false, recovery_acknowledged: false, recovery_codes_remaining: 0, has_passkey: false });
  vi.spyOn(api, "listPasskeys").mockResolvedValue([]);
  vi.spyOn(api, "passkeyRegisterBegin").mockRejectedValue(new ApiError(400, detail));
  mount(<PasskeysCard />);
  const user = userEvent.setup();
  const open = await screen.findByRole("button", { name: "Add a passkey" });
  await waitFor(() => expect((open as HTMLButtonElement).disabled).toBe(false));
  await user.click(open);
  await waitFor(() => expect(status).toHaveBeenCalledTimes(2));
  status.mockResolvedValue({ enabled: true, recovery_acknowledged: false, recovery_codes_remaining: 10, has_passkey: false });
  await user.type(screen.getByLabelText("Current password"), "current password");
  await user.click(screen.getByRole("button", { name: "Confirm & add passkey" }));
  expect(await screen.findByLabelText("Two-factor or recovery code")).toBeTruthy();
  expect(status).toHaveBeenCalledTimes(3);
  expect(toast.error).toHaveBeenCalledWith(detail);
});

it.each(["begin", "prompt", "complete"])("a failed passkey %s clears the code and permits a fresh attempt", async (stage) => {
  const { startRegistration } = await import("@simplewebauthn/browser");
  vi.spyOn(api, "twofaStatus").mockResolvedValue({ enabled: true, recovery_acknowledged: false, recovery_codes_remaining: 10, has_passkey: false });
  vi.spyOn(api, "listPasskeys").mockResolvedValue([]);
  const begin = vi.spyOn(api, "passkeyRegisterBegin").mockResolvedValue({ challenge: "challenge" });
  const complete = vi.spyOn(api, "passkeyRegisterComplete").mockResolvedValue({ id: "key", name: "This device" });
  if (stage === "begin") begin.mockRejectedValueOnce(new ApiError(400, "invalid two-factor code"));
  if (stage === "prompt") vi.mocked(startRegistration).mockRejectedValueOnce(new DOMException("cancelled", "NotAllowedError"));
  if (stage === "complete") complete.mockRejectedValueOnce(new ApiError(400, "That recovery code has already been used. Start again with a new code."));
  mount(<PasskeysCard />);
  const user = userEvent.setup();
  const open = await screen.findByRole("button", { name: "Add a passkey" });
  await waitFor(() => expect((open as HTMLButtonElement).disabled).toBe(false));
  await user.click(open);
  await user.type(screen.getByLabelText("Current password"), "current password");
  await user.type(screen.getByLabelText("Two-factor or recovery code"), "saved-recovery-code");
  await user.click(screen.getByRole("button", { name: "Confirm & add passkey" }));
  await waitFor(() => expect((screen.getByLabelText("Two-factor or recovery code") as HTMLInputElement).value).toBe(""));
  expect((screen.getByRole("button", { name: "Confirm & add passkey" }) as HTMLButtonElement).disabled).toBe(true);
  if (stage === "prompt") expect(toast.error).toHaveBeenCalledWith("The passkey prompt was cancelled or timed out. Try again.");
  await user.type(screen.getByLabelText("Two-factor or recovery code"), "fresh-code");
  await user.click(screen.getByRole("button", { name: "Confirm & add passkey" }));
  await waitFor(() => expect(begin).toHaveBeenLastCalledWith({ current_password: "", ...proofOf("current password"), totp_code: "fresh-code" }));
  await waitFor(() => expect(screen.queryByLabelText("Current password")).toBeNull());
});

it.each(["enable", "disable", "passkey", "password"])("%s waits after a 429 and enables an explicit Retry at the deadline", async (action) => {
  const { PasswordCard } = await import("./SecurityCards");
  vi.spyOn(api, "twofaStatus").mockResolvedValue({ enabled: action === "disable", recovery_acknowledged: false, recovery_codes_remaining: action === "disable" ? 10 : 0, has_passkey: false });
  vi.spyOn(api, "listPasskeys").mockResolvedValue([]);
  vi.spyOn(api, "twofaSetup").mockResolvedValue({ secret: "secret", uri: "otpauth://test" });
  const enable = vi.spyOn(api, "twofaEnable");
  const disable = vi.spyOn(api, "twofaDisable");
  const begin = vi.spyOn(api, "passkeyRegisterBegin");
  const change = vi.spyOn(api, "opaqueChangePasswordFinish");
  mount(action === "passkey" ? <PasskeysCard /> : action === "password" ? <AuthContext.Provider value={{ user: { id: "u1", email: "ada@example.com" } } as never}><PasswordCard /></AuthContext.Provider> : <TwoFactorCard />);
  const user = userEvent.setup();
  if (action === "enable") {
    // The password comes first (setup needs it) and stays for Confirm & enable.
    await user.type(await screen.findByLabelText("Current password"), "current password");
    await user.click(await screen.findByRole("button", { name: "Set up two-factor authentication" }));
    await user.type(await screen.findByLabelText("Code from app"), "123456");
  } else if (action === "disable") {
    await user.type(await screen.findByLabelText("Disable — enter a current code"), "123456");
  } else if (action === "passkey") {
    const open = await screen.findByRole("button", { name: "Add a passkey" });
    await waitFor(() => expect((open as HTMLButtonElement).disabled).toBe(false));
    await user.click(open);
  } else {
    await user.type(screen.getByLabelText("New password"), "a new strong password");
    await user.type(screen.getByLabelText("Confirm new password"), "a new strong password");
  }
  // Disabling also proves the password now; enabling already typed it before setup.
  if (action !== "enable") await user.type(screen.getByLabelText("Current password"), "current password");
  const label = { enable: "Confirm & enable", disable: "Disable", passkey: "Confirm & add passkey", password: "Change password" }[action];
  const denied = { enable, disable, passkey: begin, password: change }[action]!;
  vi.useFakeTimers();
  const error = new ApiError(429, "raw limit", undefined, undefined, undefined, 120, Date.now() / 1000 + 120);
  denied.mockRejectedValue(error);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: label })); });
  await act(async () => { await vi.advanceTimersByTimeAsync(0); });
  expect(screen.getByRole("alert").textContent).toBe("Too many attempts. Try again in 2 minutes.");
  expect(screen.getByRole("button", { name: label })).toHaveProperty("disabled", true);
  expect(screen.getByLabelText("Current password")).toHaveProperty("value", "current password");
  if (action === "enable") expect(screen.getByLabelText("Code from app")).toHaveProperty("value", "123456");
  if (action === "disable") expect(screen.getByLabelText("Disable — enter a current code")).toHaveProperty("value", "123456");
  if (action === "password") {
    expect(screen.getByLabelText("New password")).toHaveProperty("value", "a new strong password");
    expect(screen.getByLabelText("Confirm new password")).toHaveProperty("value", "a new strong password");
  }
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: label })); });
  await act(async () => { await vi.advanceTimersByTimeAsync(119_000); });
  expect(screen.getByRole("alert").textContent).toBe("Too many attempts. Try again in 1 second.");
  expect(screen.getByRole("button", { name: label })).toHaveProperty("disabled", true);
  expect(denied).toHaveBeenCalledTimes(1);
  await act(async () => { await vi.advanceTimersByTimeAsync(1_000); });
  expect(screen.getByRole("button", { name: "Retry" })).toHaveProperty("disabled", false);
  expect(screen.queryByRole("alert")).toBeNull();
  expect(denied).toHaveBeenCalledTimes(1);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Retry" })); });
  expect(denied).toHaveBeenCalledTimes(2);
  expect([enable, disable, begin, change].filter((spy) => spy.mock.calls.length)).toHaveLength(1);
});

it("passkey removal refreshes second-factor status before confirming", async () => {
  const status = vi.spyOn(api, "twofaStatus").mockResolvedValueOnce({ enabled: false, recovery_acknowledged: false, recovery_codes_remaining: 0, has_passkey: false }).mockResolvedValue({ enabled: true, recovery_acknowledged: false, recovery_codes_remaining: 10, has_passkey: false });
  vi.spyOn(api, "listPasskeys").mockResolvedValue([passkey]);
  const del = vi.spyOn(api, "deletePasskey").mockResolvedValue();
  mount(<PasskeysCard />);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Remove" }));
  await user.type(screen.getByLabelText("Current password"), "current password");
  expect(await screen.findByLabelText("Two-factor or recovery code")).toBeTruthy();
  expect(status).toHaveBeenCalledTimes(2);
  expect(screen.getByRole("button", { name: "Remove passkey" })).toHaveProperty("disabled", true);
  expect(del).not.toHaveBeenCalled();
});

it.each(["invalid two-factor code", "two-factor code is required"])("passkey removal reveals a newly required factor after %s", async (detail) => {
  vi.spyOn(api, "twofaStatus").mockResolvedValue({ enabled: false, recovery_acknowledged: false, recovery_codes_remaining: 0, has_passkey: false });
  vi.spyOn(api, "listPasskeys").mockResolvedValue([passkey]);
  const del = vi.spyOn(api, "deletePasskey").mockRejectedValueOnce(new ApiError(400, detail)).mockResolvedValue();
  mount(<PasskeysCard />);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Remove" }));
  await user.type(screen.getByLabelText("Current password"), "current password");
  await user.click(screen.getByRole("button", { name: "Remove passkey" }));
  expect(await screen.findByLabelText("Two-factor or recovery code")).toHaveProperty("value", "");
  expect(screen.getByRole("button", { name: "Remove passkey" })).toHaveProperty("disabled", true);
  await user.type(screen.getByLabelText("Two-factor or recovery code"), "RECOVERY-CODE");
  await user.click(screen.getByRole("button", { name: "Remove passkey" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(del).toHaveBeenLastCalledWith("key-1", { current_password: "", ...proofOf("current password"), totp_code: "RECOVERY-CODE" });
});
