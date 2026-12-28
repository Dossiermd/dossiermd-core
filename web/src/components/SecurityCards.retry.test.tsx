import { establishSession as saveTokens } from "@/lib/browserSession.apiTestSupport";
import { vi } from "vitest";
vi.unmock("@/lib/api");
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("qrcode", () => ({ default: { toDataURL: vi.fn().mockResolvedValue("data:image/png;base64,") } }));
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it } from "vitest";
import { api, ApiError, clearTokens } from "@/lib/api";
import { AuthContext } from "@/providers/AuthProvider";
import type { Me } from "@/lib/types";
import { EmailCard, PasswordCard, PasskeysCard, TwoFactorCard } from "./SecurityCards";
import { admittedWith, changeOf, proofOf } from "@/test/passwordProof";

vi.mock("@/lib/opaqueAccount", async (original) =>
  (await import("@/test/passwordProof")).withoutExchange(await original()));

afterEach(() => { vi.restoreAllMocks(); clearTokens(); });

it("does not install a prior owner's mutation wait after a session switch", async () => {
  let reject!: (error: Error) => void;
  vi.spyOn(api, "opaqueChangePasswordFinish").mockImplementation(() => new Promise((_resolve, fail) => { reject = fail; }));
  const client = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
  const auth = { user: { id: "owner", email: "ada@example.com" } } as never;
  const card = () => <QueryClientProvider client={client}><AuthContext.Provider value={auth}><PasswordCard /></AuthContext.Provider></QueryClientProvider>;
  const { rerender } = render(card());
  for (const field of ["Current password", "New password", "Confirm new password"]) fireEvent.change(screen.getByLabelText(field), { target: { value: "long current password" } });
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "Change password" })));
  await act(async () => { await saveTokens({ access_token: "new-owner-access", refresh_token: "new-owner-refresh", token_type: "bearer" }); });
  rerender(card());
  await act(async () => reject(new ApiError(429, "raw limit")));
  expect(screen.queryByText("Too many attempts. Try again in 1 minute.")).toBeNull();
});

it.each(["password", "email change", "email verify", "email resend", "factor setup", "factor enable", "factor disable", "passkey add", "passkey remove"])("keeps the denied %s action and its fields until Retry", async (action) => {
  vi.spyOn(api, "twofaStatus").mockResolvedValue({ enabled: action === "factor disable", recovery_acknowledged: false, recovery_codes_remaining: action === "factor disable" ? 10 : 0, has_passkey: false });
  vi.spyOn(api, "listPasskeys").mockResolvedValue(action === "passkey remove" ? [{ id: "key", name: "Device", created_at: "2026-01-01T00:00:00Z" }] as never : []);
  vi.spyOn(api, "twofaSetup").mockResolvedValue({ secret: "secret", uri: "otpauth://totp/test" });
  const method = ({ password: "opaqueChangePasswordFinish", "email change": "changeEmail", "email verify": "startEmailVerify", "email resend": "resendEmailCode", "factor setup": "twofaSetup", "factor enable": "twofaEnable", "factor disable": "twofaDisable", "passkey add": "passkeyRegisterBegin", "passkey remove": "deletePasskey" } as const)[action];
  const denied = vi.spyOn(api, method!).mockRejectedValue(new ApiError(429, "raw limit"));
  const user = { id: "owner", email: "ada@example.com", email_status: "unverified", pending_email: action === "email resend" ? "pending@example.com" : null } as Me;
  const auth = { user, loading: false, sessionUnverified: false, login: vi.fn(), completeTwofa: vi.fn(), loginWithPasskey: vi.fn(), logout: vi.fn(), refreshUser: vi.fn(async () => {}) };
  const card = action === "password" ? <PasswordCard /> : action.startsWith("email") ? <EmailCard /> : action.startsWith("factor") ? <TwoFactorCard /> : <PasskeysCard />;
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  render(<QueryClientProvider client={client}><AuthContext.Provider value={auth}><MemoryRouter>{card}</MemoryRouter></AuthContext.Provider></QueryClientProvider>);
  let label: string;
  if (action === "password") {
    for (const field of ["Current password", "New password", "Confirm new password"]) fireEvent.change(screen.getByLabelText(field), { target: { value: "long current password" } });
    label = "Change password";
  } else if (action === "email change") {
    fireEvent.change(screen.getByLabelText("New email address"), { target: { value: "next@example.com" } });
    fireEvent.change(screen.getByLabelText("Current password"), { target: { value: "current password" } });
    label = "Change email";
  } else if (action === "email verify") label = "Verify";
  else if (action === "email resend") label = "Didn't get it? Resend";
  else if (action === "factor setup") {
    // Setup, enable and disable all carry the current password.
    fireEvent.change(await screen.findByLabelText("Current password"), { target: { value: "current password" } });
    label = "Set up two-factor authentication";
  } else if (action === "factor disable") {
    fireEvent.change(await screen.findByLabelText("Disable — enter a current code"), { target: { value: "123456" } });
    fireEvent.change(screen.getByLabelText("Current password"), { target: { value: "current password" } });
    label = "Disable";
  } else if (action === "factor enable") {
    fireEvent.change(await screen.findByLabelText("Current password"), { target: { value: "current password" } });
    fireEvent.click(await screen.findByRole("button", { name: "Set up two-factor authentication" }));
    fireEvent.change(await screen.findByLabelText("Code from app"), { target: { value: "123456" } });
    fireEvent.change(screen.getByLabelText("Current password"), { target: { value: "current password" } });
    label = "Confirm & enable";
  } else {
    await act(async () => {});
    fireEvent.click(await screen.findByRole("button", { name: action === "passkey add" ? "Add a passkey" : "Remove" }));
    fireEvent.change(await screen.findByLabelText("Current password"), { target: { value: "current password" } });
    label = action === "passkey add" ? "Confirm & add passkey" : "Remove passkey";
  }
  await act(async () => fireEvent.click(await screen.findByRole("button", { name: label })));
  expect(screen.getByText("Too many attempts. Try again in 1 minute.").getAttribute("role")).toBe("alert");
  expect(screen.getByRole("button", { name: label })).toHaveProperty("disabled", true);
  expect(denied).toHaveBeenCalledTimes(1);
  const password = screen.queryByLabelText("Current password");
  if (password && !["email verify", "email resend"].includes(action)) expect(password).not.toHaveProperty("value", "");
});

it.each(["password", "email"])("uses a same-session owner code for %s reauth without replacing password/factor", async kind => {
  const exchange = vi.spyOn(api, "exchangeSigninLink").mockResolvedValue({ attempt_grant: "owner-grant", expires_in: 300 });
  const change = vi.spyOn(api, kind === "password" ? "opaqueChangePasswordFinish" : "changeEmail").mockRejectedValueOnce(new ApiError(429, "limit")).mockResolvedValue(undefined);
  const user = { id: "owner", email: "ada@example.com" } as Me;
  const auth = { user, loading: false, sessionUnverified: false, login: vi.fn(), completeTwofa: vi.fn(), loginWithPasskey: vi.fn(), logout: vi.fn(), refreshUser: vi.fn(async () => {}) };
  const client = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
  render(<QueryClientProvider client={client}><AuthContext.Provider value={auth}><MemoryRouter>{kind === "password" ? <PasswordCard /> : <EmailCard />}</MemoryRouter></AuthContext.Provider></QueryClientProvider>);
  fireEvent.change(screen.getByLabelText("Current password"), { target: { value: "current password" } });
  if (kind === "password") for (const field of ["New password", "Confirm new password"]) fireEvent.change(screen.getByLabelText(field), { target: { value: "new long password" } });
  else fireEvent.change(screen.getByLabelText("New email address"), { target: { value: "next@example.com" } });
  await act(async () => fireEvent.click(screen.getByRole("button", { name: kind === "password" ? "Change password" : "Change email" })));
  await screen.findByText("Too many attempts. Try again in 1 minute.");
  fireEvent.click(screen.getByRole("button", { name: "Enter sign-in code" }));
  fireEvent.change(screen.getByLabelText("Sign-in code"), { target: { value: "00000-00000-00000-00000-000001" } });
  fireEvent.click(screen.getByRole("button", { name: "Continue" }));
  await screen.findByText("Sign-in code accepted. Enter your password to continue.");
  expect(change).toHaveBeenCalledTimes(1);
  fireEvent.change(screen.getByLabelText("Current password"), { target: { value: "current password" } });
  fireEvent.change(screen.getByLabelText("Authenticator or recovery code (if enabled)"), { target: { value: "123456" } });
  if (kind === "password") for (const field of ["New password", "Confirm new password"]) fireEvent.change(screen.getByLabelText(field), { target: { value: "new long password" } });
  else fireEvent.change(screen.getByLabelText("New email address"), { target: { value: "next@example.com" } });
  await act(async () => fireEvent.click(screen.getByRole("button", { name: kind === "password" ? "Change password" : "Change email" })));
  expect(exchange.mock.calls[0][0]).toMatchObject({ stage: "reauth", email: "ada@example.com" });
  // The grant goes with the start of the password proof, the step that waits, never with the form.
  expect(admittedWith[admittedWith.length - 1]).toEqual({ attempt_grant: "owner-grant", preauth_nonce: exchange.mock.calls[0][0].preauth_nonce });
  if (kind === "password") expect(change.mock.calls[1][0]).toMatchObject({ ...changeOf("current password", "new long password"), totp_code: "123456" });
  else {
    expect(change.mock.calls[1][2]).toMatchObject({ ...proofOf("current password"), totp_code: "123456" });
    expect(change.mock.calls[1][2]).not.toHaveProperty("attempt_grant");
  }
});

it("cannot submit credentials while its owner exchange is pending", async () => {
  vi.spyOn(api, "exchangeSigninLink").mockImplementation(() => new Promise(() => {}));
  const change = vi.spyOn(api, "opaqueChangePasswordFinish").mockResolvedValue(undefined);
  const user = { id: "owner", email: "ada@example.com" } as Me;
  const auth = { user, loading: false, sessionUnverified: false, login: vi.fn(), completeTwofa: vi.fn(), loginWithPasskey: vi.fn(), logout: vi.fn(), refreshUser: vi.fn(async () => {}) };
  const client = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
  render(<QueryClientProvider client={client}><AuthContext.Provider value={auth}><PasswordCard /></AuthContext.Provider></QueryClientProvider>);
  for (const field of ["Current password", "New password", "Confirm new password"]) fireEvent.change(screen.getByLabelText(field), { target: { value: "long current password" } });
  fireEvent.click(screen.getByRole("button", { name: "Enter sign-in code" }));
  fireEvent.change(screen.getByLabelText("Sign-in code"), { target: { value: "00000000000000000000000001" } });
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "Continue" })));
  expect(screen.getByRole("button", { name: "Change password" })).toHaveProperty("disabled", true);
  fireEvent.submit(screen.getByLabelText("Current password").closest("form")!);
  expect(change).not.toHaveBeenCalled();
});

it("requires current password before spending the protected factor-disable grant", async () => {
  vi.spyOn(api, "twofaStatus").mockResolvedValue({ enabled: true, recovery_acknowledged: true, recovery_codes_remaining: 10, has_passkey: false });
  vi.spyOn(api, "exchangeSigninLink").mockResolvedValue({ attempt_grant: "owner-grant", expires_in: 300 });
  const disable = vi.spyOn(api, "twofaDisable").mockResolvedValue(undefined);
  const user = { id: "owner", email: "ada@example.com" } as Me;
  const auth = { user, loading: false, sessionUnverified: false, login: vi.fn(), completeTwofa: vi.fn(), loginWithPasskey: vi.fn(), logout: vi.fn(), refreshUser: vi.fn(async () => {}) };
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  render(<QueryClientProvider client={client}><AuthContext.Provider value={auth}><TwoFactorCard /></AuthContext.Provider></QueryClientProvider>);
  fireEvent.change(await screen.findByLabelText("Disable — enter a current code"), { target: { value: "123456" } });
  fireEvent.click(screen.getByRole("button", { name: "Enter sign-in code" }));
  fireEvent.change(screen.getByLabelText("Sign-in code"), { target: { value: "00000000000000000000000001" } });
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "Continue" })));
  expect(screen.getByRole("button", { name: "Disable" })).toHaveProperty("disabled", true);
  expect(disable).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText("Current password"), { target: { value: "current password" } });
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "Disable" })));
  expect(disable).toHaveBeenCalledWith("123456", { current_password: "", ...proofOf("current password") });
  expect(admittedWith[admittedWith.length - 1]).toMatchObject({ attempt_grant: "owner-grant" });
});

async function acceptCode() {
  vi.spyOn(api, "exchangeSigninLink").mockResolvedValue({ attempt_grant: "owner-grant", expires_in: 300 });
  fireEvent.click(screen.getByRole("button", { name: "Enter sign-in code" }));
  fireEvent.change(screen.getByLabelText("Sign-in code"), { target: { value: "00000-00000-00000-00000-000001" } });
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "Continue" })));
  await screen.findByText("Sign-in code accepted. Enter your password to continue.");
}
function card(content: React.ReactNode, user: Partial<Me> = {}) {
  const auth = { user: { id: "owner", email: "ada@example.com", ...user }, refreshUser: vi.fn(async () => {}) } as never;
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  render(<QueryClientProvider client={client}><AuthContext.Provider value={auth}><MemoryRouter>{content}</MemoryRouter></AuthContext.Provider></QueryClientProvider>);
}

it("asks for a fresh authenticator code after a mistyped password", async () => {
  const account = await import("@/lib/opaqueAccount");
  vi.spyOn(account, "opaqueEmailChangeFields").mockImplementationOnce(async ({ admission }) => {
    admission?.();
    throw new ApiError(400, "current password is incorrect");
  });
  const change = vi.spyOn(api, "changeEmail").mockResolvedValue(undefined);
  card(<EmailCard />);
  await acceptCode();
  fireEvent.change(screen.getByLabelText("New email address"), { target: { value: "next@example.com" } });
  fireEvent.change(screen.getByLabelText("Current password"), { target: { value: "mistyped" } });
  fireEvent.change(screen.getByLabelText("Authenticator or recovery code (if enabled)"), { target: { value: "123456" } });
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "Change email" })));
  const factor = screen.getByLabelText<HTMLInputElement>("Authenticator or recovery code (if enabled)");
  expect(factor.value).toBe("");
  fireEvent.change(factor, { target: { value: "654321" } });
  fireEvent.change(screen.getByLabelText("Current password"), { target: { value: "current password" } });
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "Change email" })));
  expect(change).toHaveBeenCalledTimes(1);
  expect(change.mock.calls[0][2]).toMatchObject({ totp_code: "654321" });
});

it("a cancelled passkey prompt leaves the mailed code for the next password change", async () => {
  vi.spyOn(api, "twofaStatus").mockResolvedValue({ enabled: false, recovery_acknowledged: false, recovery_codes_remaining: 0, has_passkey: true });
  const prompt = vi.spyOn(api, "stepUpPasskeyBegin").mockRejectedValue(new ApiError(503, "busy"));
  const change = vi.spyOn(api, "opaqueChangePasswordFinish").mockResolvedValue(undefined);
  card(<PasswordCard />, { mfa_enrolled: true, units: [{ id: "family" }] as never });
  await acceptCode();
  for (const field of ["Current password", "New password", "Confirm new password"]) fireEvent.change(screen.getByLabelText(field), { target: { value: "long current password" } });
  const before = admittedWith.length;
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "Change password" })));
  expect(prompt).toHaveBeenCalledTimes(1);
  expect(change).not.toHaveBeenCalled();
  expect(admittedWith).toHaveLength(before);
  expect(screen.getByText("Sign-in code accepted. Enter your password to continue.")).toBeTruthy();
});
