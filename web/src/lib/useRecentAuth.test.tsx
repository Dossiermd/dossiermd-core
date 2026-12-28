import { afterEach, expect, it, vi } from "vitest";
vi.unmock("@/lib/api");
vi.mock("@simplewebauthn/browser", () => ({ startAuthentication: vi.fn() }));

import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { startAuthentication } from "@simplewebauthn/browser";
import { ApiError, clearTokens } from "./api";
import { establishSession } from "./browserSession.apiTestSupport";
import { fetchUrl } from "@/test/fetchUrl";
import type { Schemas } from "./schema";
import { RecentAuthBoundary, useRecentAuth } from "./useRecentAuth";
import { admittedWith, proofOf } from "@/test/passwordProof";

vi.mock("@/lib/opaqueAccount", async (original) =>
  (await import("@/test/passwordProof")).withoutExchange(await original()));

// Exhaustive key maps: contract regeneration must also reconcile these wire checks.
const beginFields = { family_id: true, purpose: true } satisfies Record<keyof Schemas["StepUpPasskeyBeginRequest"], true>;
const completeFields = { family_id: true, purpose: true, current_password: true, totp_code: true, passkey_handle: true, credential: true, preauth_nonce: true, attempt_grant: true, opaque_ceremony_id: true, opaque_ke3: true } satisfies Record<keyof Schemas["StepUpRequest"], true>;
const familyId = "00000000-0000-0000-0000-000000000001";
const credential = { id: "abc", rawId: "abc", type: "public-key", response: { clientDataJSON: "YQ", authenticatorData: "Yg", signature: "Yw", userHandle: "ZA" }, clientExtensionResults: {} } satisfies Awaited<ReturnType<typeof startAuthentication>>;

function Download() {
  const auth = useRecentAuth();
  const [result, setResult] = useState("");
  return <><button onClick={() => void auth.run({ kind: "backup", familyId }, async () => "Admitted").then(setResult, error => setResult(error.message))}>Download</button><output>{result}</output></>;
}

afterEach(() => { cleanup(); clearTokens(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

it.each([undefined, "123456", "recovery-code"])("sends only generated DTO fields and puts factor %s on passkey completion", async code => {
  await establishSession({ access_token: "access", token_type: "bearer" });
  const calls: { path: string; body: Record<string, unknown> }[] = [];
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = fetchUrl(input).pathname.replace(/^\/api/, "");
    let body: unknown;
    if (path.endsWith("/auth/2fa/status")) body = { enabled: code !== undefined };
    else {
      calls.push({ path, body: JSON.parse(String(init?.body)) });
      body = path.endsWith("/passkey/begin") ? { handle: "handle", options: { challenge: "challenge", rpId: "example.com", userVerification: "required" } } : { step_up_token: "receipt", expires_at: "2099-01-01T00:00:00Z" };
    }
    return new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
  }));
  vi.mocked(startAuthentication).mockResolvedValue(credential);
  render(<RecentAuthBoundary familyId={familyId}><Download /></RecentAuthBoundary>);
  await userEvent.click(screen.getByRole("button", { name: "Download" }));
  if (code) await userEvent.type(await screen.findByLabelText("Authenticator or recovery code"), code);
  await userEvent.click(await screen.findByRole("button", { name: "Use a passkey" }));
  await screen.findByText("Admitted");

  expect(calls.map(call => call.path)).toEqual(["/auth/step-up/passkey/begin", "/auth/step-up"]);
  const [begin, complete] = calls.map(call => call.body);
  expect(Object.keys(begin).sort()).toEqual(Object.keys(beginFields).sort());
  expect(begin).toEqual({ purpose: "bulk_egress", family_id: familyId } satisfies Schemas["StepUpPasskeyBeginRequest"]);
  expect(Object.keys(complete).filter(key => !(key in completeFields))).toEqual([]);
  expect(complete).toEqual({ purpose: "bulk_egress", family_id: familyId, passkey_handle: "handle", credential, ...(code ? { totp_code: code } : {}) } satisfies Schemas["StepUpRequest"]);
});

it("passes the owner admission with password and enrolled factor on the existing step-up", async () => {
  const { api } = await import("./api");
  const { AuthContext } = await import("@/providers/AuthProvider");
  vi.spyOn(api, "twofaStatus").mockResolvedValue({ enabled: true } as never);
  const exchange = vi.spyOn(api, "exchangeSigninLink").mockResolvedValue({ attempt_grant: "owner-grant", expires_in: 300 });
  const step = vi.spyOn(api, "stepUp").mockRejectedValueOnce(new ApiError(429, "Wait", { code: "rate_limited" }, true, undefined, 120)).mockResolvedValue({ step_up_token: "receipt", expires_at: "2099-01-01T00:00:00Z" });
  const auth = { user: { id: "owner", email: "a@example.com" } as never, loading: false, sessionUnverified: false, login: vi.fn(), completeTwofa: vi.fn(), loginWithPasskey: vi.fn(), logout: vi.fn(), refreshUser: vi.fn() };
  render(<AuthContext.Provider value={auth}><RecentAuthBoundary familyId={familyId}><Download /></RecentAuthBoundary></AuthContext.Provider>);
  await userEvent.click(screen.getByRole("button", { name: "Download" }));
  await userEvent.type(await screen.findByLabelText("Current password"), "correct password");
  await userEvent.type(screen.getByLabelText("Authenticator or recovery code"), "123456");
  // The emailed code only lifts a wait, so it is not offered until there is one.
  expect(screen.queryByRole("button", { name: "Enter sign-in code" })).toBeNull();
  await userEvent.click(screen.getByRole("button", { name: "Confirm" }));
  await userEvent.click(await screen.findByRole("button", { name: "Enter sign-in code" }));
  await userEvent.type(screen.getByLabelText("Sign-in code"), "00000-00000-00000-00000-000001");
  await userEvent.click(screen.getByRole("button", { name: "Continue" }));
  await screen.findByText("Sign-in code accepted. Enter your password to continue.");
  expect(step).toHaveBeenCalledTimes(1);
  await userEvent.click(screen.getByRole("button", { name: "Confirm" }));
  await screen.findByText("Admitted");
  expect(step).toHaveBeenLastCalledWith({ family_id: familyId, purpose: "bulk_egress", ...proofOf("correct password"), totp_code: "123456" });
  expect(admittedWith[admittedWith.length - 1]).toEqual({ attempt_grant: "owner-grant", preauth_nonce: exchange.mock.calls[0][0].preauth_nonce });
});

// The server never lets a mailed code stand in for the password, so a passkey must not spend it.
// TWIN: Android RecentAuthTransportTest / iOS RecentAuthTests.
it("keeps a mailed code for the password while the passkey still waits, and keeps the enrolled factor", async () => {
  const { api } = await import("./api");
  const { AuthContext } = await import("@/providers/AuthProvider");
  vi.spyOn(api, "twofaStatus").mockResolvedValue({ enabled: true } as never);
  vi.spyOn(api, "stepUpPasskeyBegin").mockResolvedValue({ handle: "handle", options: {} });
  vi.mocked(startAuthentication).mockResolvedValue(credential);
  const exchange = vi.spyOn(api, "exchangeSigninLink").mockResolvedValue({ attempt_grant: "owner-grant", expires_in: 300 });
  const step = vi.spyOn(api, "stepUp").mockRejectedValueOnce(new ApiError(429, "Wait", { code: "rate_limited" }, true, undefined, 120))
    .mockResolvedValue({ step_up_token: "receipt", expires_at: "2099-01-01T00:00:00Z" });
  const auth = { user: { id: "owner", email: "a@example.com" } as never, loading: false, sessionUnverified: false, login: vi.fn(), completeTwofa: vi.fn(), loginWithPasskey: vi.fn(), logout: vi.fn(), refreshUser: vi.fn() };
  render(<AuthContext.Provider value={auth}><RecentAuthBoundary familyId={familyId}><Download /></RecentAuthBoundary></AuthContext.Provider>);
  await userEvent.click(screen.getByRole("button", { name: "Download" }));
  await userEvent.type(await screen.findByLabelText("Authenticator or recovery code"), "123456");
  const passkey = screen.getByRole("button", { name: "Use a passkey" });
  await userEvent.click(passkey);
  await screen.findByText("Too many attempts. Try again in 2 minutes.");
  expect(passkey).toHaveProperty("disabled", true);
  await userEvent.click(screen.getByRole("button", { name: "Enter sign-in code" }));
  await userEvent.type(screen.getByLabelText("Sign-in code"), "00000000000000000000000001");
  await userEvent.click(screen.getByRole("button", { name: "Continue" }));
  await screen.findByText("Sign-in code accepted. Enter your password to continue.");
  expect(passkey).toHaveProperty("disabled", true);
  expect(screen.getByLabelText("Authenticator or recovery code")).toHaveProperty("value", "123456");
  await userEvent.type(screen.getByLabelText("Current password"), "correct password");
  await userEvent.click(screen.getByRole("button", { name: "Confirm" }));
  await screen.findByText("Admitted");
  expect(step).toHaveBeenCalledTimes(2);
  expect(step).toHaveBeenLastCalledWith({ family_id: familyId, purpose: "bulk_egress", ...proofOf("correct password"), totp_code: "123456" });
  expect(admittedWith[admittedWith.length - 1]).toEqual({ attempt_grant: "owner-grant", preauth_nonce: exchange.mock.calls[0][0].preauth_nonce });
});

// The browser journeys found the raw "current password is incorrect" in this prompt: a
// password-never-sent account's proof builds that refusal itself (`opaqueAccount.ts`), and the
// dialog printed it as it came. It reads as the ordinary wrong-password copy (auth_messages_v1).
it("shows the ordinary wrong-password copy, never the raw refusal, for a wrong password", async () => {
  const { api } = await import("./api");
  const { REAUTH_WRONG_PASSWORD } = await import("./authMessages");
  const { AuthContext } = await import("@/providers/AuthProvider");
  vi.spyOn(api, "twofaStatus").mockResolvedValue({ enabled: false } as never);
  vi.spyOn(api, "stepUp").mockRejectedValue(new ApiError(400, "current password is incorrect", "current password is incorrect", true));
  const auth = { user: { id: "owner", email: "a@example.com" } as never, loading: false, sessionUnverified: false, login: vi.fn(), completeTwofa: vi.fn(), loginWithPasskey: vi.fn(), logout: vi.fn(), refreshUser: vi.fn() };
  render(<AuthContext.Provider value={auth}><RecentAuthBoundary familyId={familyId}><Download /></RecentAuthBoundary></AuthContext.Provider>);
  await userEvent.click(screen.getByRole("button", { name: "Download" }));
  await userEvent.type(await screen.findByLabelText("Current password"), "not the password");
  await userEvent.click(screen.getByRole("button", { name: "Confirm" }));
  expect(await screen.findByText(REAUTH_WRONG_PASSWORD)).toBeTruthy();
  expect(screen.queryByText("current password is incorrect")).toBeNull();
});

it.each([[false, false], [true, true]])("offers a passkey only to an account that has one (%s)", async (has_passkey, offered) => {
  const { api } = await import("./api");
  vi.spyOn(api, "twofaStatus").mockResolvedValue({ enabled: false, recovery_acknowledged: false, recovery_codes_remaining: 0, has_passkey });
  render(<RecentAuthBoundary familyId={familyId}><Download /></RecentAuthBoundary>);
  await userEvent.click(screen.getByRole("button", { name: "Download" }));
  await waitFor(() => expect(screen.getByLabelText("Current password")).toHaveProperty("disabled", false));
  expect(screen.queryByRole("button", { name: "Use a passkey" }) !== null).toBe(offered);
});
