// The console's operator ceremony adapter over the shared coordinator.
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { OperatorFactorError } from "./operatorFactors";

const mocks = vi.hoisted(() => ({ completeSignin: vi.fn() }));
vi.mock("./browserSession", () => ({
  browserSession: {
    snapshot: () => null,
    identity: () => 0,
    state: () => "signed_out",
    completeSignin: mocks.completeSignin,
  },
}));

import { api, assertOperatorPasskey, PASSKEY_CANCELLED } from "./api";

const fetch = vi.fn();
const get = vi.fn();
const RESERVATION = { context_id: "ctx", epoch: 3, operation_id: "op", boundary_nonce: null };
const OPTIONS = { challenge: "AAAA", rpId: "admin.example.test", userVerification: "required" };
const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

beforeEach(() => {
  vi.stubGlobal("fetch", fetch);
  Object.defineProperty(navigator, "credentials", { configurable: true, value: { get } });
  // The coordinator runs the step on its reserved context and returns what the step maps to.
  mocks.completeSignin.mockImplementation(async (send) => send(RESERVATION, new AbortController().signal));
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

it("maps the password step to a challenge or the exact no-session enrollment shape", async () => {
  fetch.mockResolvedValueOnce(
    json({ next: "factor", challenge_id: "c-1", options: OPTIONS, expires_at: "2026-10-26T12:05:00Z" }),
  );
  expect(await api.operatorPassword("ops@example.com", "pw")).toEqual({ challenge_id: "c-1", options: OPTIONS });
  const [url, init] = fetch.mock.calls[0];
  expect(url).toMatch(/\/admin\/auth\/login$/);
  expect(init.headers).toMatchObject({
    "X-Session-Transport": "browser",
    "X-DossierMD-CSRF": "1",
    "X-Auth-Context-Epoch": "3",
  });
  expect(init.headers.authorization).toBeUndefined();
  fetch.mockResolvedValueOnce(json({ next: "enrollment", message: "Add a passkey" }));
  expect(await api.operatorPassword("ops@example.com", "pw")).toEqual({
    kind: "no_session",
    reason: "enrollment_required",
  });
});

it("refuses a malformed challenge", async () => {
  fetch.mockResolvedValueOnce(json({ next: "factor", challenge_id: 7, options: OPTIONS }));
  await expect(api.operatorPassword("ops@example.com", "pw")).rejects.toBeInstanceOf(OperatorFactorError);
});

it("completes enrollment without a session and sends the factor to the one issuer", async () => {
  fetch.mockResolvedValueOnce(new Response(null, { status: 204 }));
  const challenge = { challenge_id: "c-2", options: OPTIONS };
  expect(await api.operatorEnrollmentComplete(challenge, { id: "x" })).toEqual({
    kind: "no_session",
    reason: "enrolled",
  });
  fetch.mockResolvedValueOnce(json({ access_token: "a", token_type: "bearer" }));
  await api.operatorFactor(challenge, { id: "x" });
  const [url, init] = fetch.mock.calls[1];
  expect(url).toMatch(/\/admin\/auth\/factor\/complete$/);
  expect(JSON.parse(init.body)).toEqual({ challenge_id: "c-2", credential: { id: "x" } });
});

it("validates options before the authenticator and maps a cancelled ceremony", async () => {
  await expect(
    assertOperatorPasskey({ challenge_id: "c", options: { ...OPTIONS, userVerification: "preferred" } }),
  ).rejects.toBeInstanceOf(OperatorFactorError);
  expect(get).not.toHaveBeenCalled();
  get.mockRejectedValueOnce(new DOMException("denied", "NotAllowedError"));
  await expect(assertOperatorPasskey({ challenge_id: "c", options: OPTIONS })).rejects.toThrow(PASSKEY_CANCELLED);
  get.mockResolvedValueOnce(null);
  await expect(assertOperatorPasskey({ challenge_id: "c", options: OPTIONS })).rejects.toThrow(PASSKEY_CANCELLED);
  expect(get.mock.calls[0][0].publicKey.userVerification).toBe("required");
});
