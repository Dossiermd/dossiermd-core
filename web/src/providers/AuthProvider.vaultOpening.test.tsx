// A sign-in's session is active before its encryption keys are open. The app used to be published
// in that gap, so its first record read was answered `vault_locked` and "Unlock your encrypted
// vault" opened over a password that had just been typed correctly. Driven through the real
// provider and the real exchange, with the key read held open while /me answers at once.
import { vi } from "vitest";
vi.unmock("@/lib/api");
vi.mock("@noble/hashes/argon2.js", () => import("@/test/fastArgon2"));
const passkey = vi.hoisted(() => ({ prompt: async (): Promise<unknown> => ({ id: "cred-1" }), cancel: () => {} }));
vi.mock("@simplewebauthn/browser", () => ({ startAuthentication: () => passkey.prompt(), WebAuthnAbortService: { cancelCeremony: () => passkey.cancel() } }));

import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { useEffect } from "react";
import { toast } from "sonner";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import type { CapabilityHandle } from "@/bootstrap/capability";
import { FAMILY_KEY_UNREADABLE_TITLE } from "@/components/FamilyKeyGate";
import { api, clearTokens, type PendingOpaqueSignup } from "@/lib/api";
import { browserSession } from "@/lib/browserSession";
import { access, json } from "@/lib/browserSession.fixtures";
import { startOpaqueInvitation } from "@/lib/opaqueAccount";
import { VAULT_LOCKED_EVENT, clearVaultCustody, familyKeyState, setServerKeyConfirmHandler } from "@/lib/vaultCustody";
import * as familyKeyChange from "@/lib/familyKeyChange";
import { AuthProvider, useAuth } from "@/providers/AuthProvider";
import { FakeOpaqueServer, INVITE_HANDLE, MAILED_CODE } from "@/test/opaqueServer";

const EMAIL = "owner@example.com";
const PASSWORD = "Correct-Horse-Battery-77!";
const ACCEPTANCE = { age_confirmed: true, terms_version: "1", privacy_version: "1", health_consent: true } as never;
const PROMPT = "Unlock your encrypted vault";

let server: FakeOpaqueServer;
let auth: ReturnType<typeof useAuth>;
/** Whether each record read carried the keys. */
let reads: boolean[];
let vaultKeyReads: number;
/** While set, `GET /auth/vault-keys` waits for it. */
let keysHeld: Promise<void> | null;
let releaseKeys: () => void;

function holdKeys() {
  keysHeld = new Promise((resolve) => { releaseKeys = () => { keysHeld = null; resolve(); }; });
}

const familyOf = () => [...server.families.keys()][0];

/** The app behind the sign-in: it reads records as soon as somebody is signed in. */
function App() {
  auth = useAuth();
  const id = auth.user?.id;
  useEffect(() => { if (id) void api.listMembers(familyOf()).catch(() => {}); }, [id]);
  return <p data-testid="user">{id ?? "none"}</p>;
}

const register = () => api.opaqueRegister({ email: EMAIL, password: PASSWORD, display_name: "Owner", family_name: "Unit", country: "GB", acceptance: ACCEPTANCE }) as Promise<PendingOpaqueSignup>;
const signedInAs = () => screen.getByTestId("user").textContent;
/** Long enough for /me and a record read to have answered, had either been sent. */
const settle = () => act(() => new Promise((resolve) => setTimeout(resolve, 100)));

function open() {
  render(<AuthProvider><App /></AuthProvider>);
  // The provider installs its own server-key prompt; these tests are not about it.
  setServerKeyConfirmHandler(() => true);
}

/** An account that exists, on a browser that is signed out and holds none of its keys. */
async function existingAccount() {
  await (await register()).finish(MAILED_CODE);
  await clearVaultCustody();
  await clearTokens();
  server.requests.length = 0;
}

beforeEach(() => {
  server = new FakeOpaqueServer();
  reads = [];
  vaultKeyReads = 0;
  keysHeld = null;
  server.extra.set("/me", () => json({ id: server.current, email: EMAIL, units: [] }));
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    if (String(url).endsWith("/auth/vault-keys")) { vaultKeyReads++; await keysHeld; }
    if (String(url).endsWith("/members")) {
      const opened = new Headers(init?.headers).has("X-Vault-Grant");
      reads.push(opened);
      return opened ? json([]) : json({ detail: { code: "vault_locked", message: "locked", family_id: familyOf() } }, 428);
    }
    return server.fetch(url, init);
  }));
  setServerKeyConfirmHandler(() => true);
});
afterEach(async () => {
  releaseKeys?.();
  cleanup();
  setServerKeyConfirmHandler(null);
  await clearVaultCustody();
  await clearTokens();
  localStorage.clear();
  vi.unstubAllGlobals();
});

describe("a sign-in that is still opening its keys", () => {
  async function expectHeldUntilKeysOpen(signIn: () => Promise<unknown>) {
    holdKeys();
    vaultKeyReads = 0;
    let done!: Promise<unknown>;
    act(() => { done = signIn(); });
    await waitFor(() => expect(vaultKeyReads).toBe(1));
    await settle();
    expect(signedInAs()).toBe("none");
    expect(reads).toEqual([]);

    await act(async () => { releaseKeys(); await done; });
    await waitFor(() => expect(signedInAs()).toBe(server.current));
    await settle();
    expect(reads.length).toBeGreaterThan(0);
    expect(reads).not.toContain(false);
    expect(screen.queryByText(PROMPT)).toBeNull();
  }

  it("publishes nobody and asks for nothing after a correct password", async () => {
    await existingAccount();
    open();
    await expectHeldUntilKeysOpen(() => auth.login(EMAIL, PASSWORD));
  });

  it("holds the same way when an authenticator code finishes the sign-in", async () => {
    await existingAccount();
    server.extra.set("/auth/opaque/login/finish", () => json({ totp_required: true, challenge: "ch-1" }));
    server.extra.set("/auth/2fa/verify", () => json(access(1, `access-${server.current}`)));
    open();
    let challenge: unknown;
    await act(async () => { challenge = await auth.login(EMAIL, PASSWORD); });
    expect(challenge).toBe("ch-1");
    await expectHeldUntilKeysOpen(() => auth.completeTwofa("ch-1", "123456"));
  });

  /** An account whose password sign-in goes on to a passkey, with that first step done. */
  async function atPasskeyStep() {
    await existingAccount();
    server.extra.set("/auth/opaque/login/finish", () => json({ passkey_required: true, challenge: "ch-2" }));
    server.extra.set("/auth/passkey-factor/begin", () => json({ handle: "h-2", options: {} }));
    server.extra.set("/auth/passkey-factor/complete", () => json(access(1, `access-${server.current}`)));
    server.extra.set("/auth/passkeys/login/complete", () => json(access(1, `access-${server.current}`)));
    open();
    await act(async () => { await auth.login(EMAIL, PASSWORD); });
  }

  it("holds the same way when a passkey finishes the sign-in", async () => {
    await atPasskeyStep();
    await expectHeldUntilKeysOpen(() => auth.completePasskeyFactor!("ch-2"));
  });

  it("does not hold another session back while a passkey prompt waits for the person", async () => {
    await atPasskeyStep();
    const answered = passkey.prompt;
    let cancel!: () => void;
    let asked = false;
    passkey.prompt = () => new Promise((_resolve, reject) => { asked = true; cancel = () => reject(new Error("cancelled")); });
    try {
      let round!: Promise<unknown>;
      act(() => { round = auth.completePasskeyFactor!("ch-2").catch(() => {}); });
      await waitFor(() => expect(asked).toBe(true));
      await act(async () => { await api.passkeyLoginComplete({ handle: "h-1", credential: {} }); });
      await waitFor(() => expect(signedInAs()).toBe(server.current));
      await act(async () => { cancel(); await round; });
    } finally {
      passkey.prompt = answered;
    }
  });

  const sent = (path: string) => server.requests.filter((r) => r.path === path).length;

  it.each(["factor", "sign-in"])("closes the passkey prompt of a %s step and sends nothing when the person leaves", async (step) => {
    await atPasskeyStep();
    server.extra.set("/auth/passkeys/login/begin", () => json({ handle: "h-1", options: {} }));
    const answered = passkey.prompt;
    const leaving = new AbortController();
    const cancel = vi.fn();
    let answer!: (value: unknown) => void;
    passkey.cancel = cancel;
    passkey.prompt = () => new Promise((resolve) => { answer = resolve; });
    try {
      let round!: Promise<unknown>;
      act(() => {
        round = (step === "factor" ? auth.completePasskeyFactor!("ch-2", leaving.signal) : auth.loginWithPasskey(undefined, leaving.signal)).catch((e: unknown) => e);
      });
      await waitFor(() => expect(answer).toBeDefined());
      leaving.abort();
      expect(cancel).toHaveBeenCalledTimes(1);
      // A browser that answers anyway changes nothing.
      await act(async () => { answer({ id: "cred-1" }); await round; });
      expect(await round).toBe(leaving.signal.reason);
      expect(sent("/auth/passkey-factor/complete") + sent("/auth/passkeys/login/complete")).toBe(0);
      expect(signedInAs()).toBe("none");
    } finally {
      passkey.prompt = answered;
      passkey.cancel = () => {};
    }
  });

  it.each(["code", "passkey", "passkey sign-in"])("ends the session of a %s that is accepted after the person left", async (factor) => {
    await atPasskeyStep();
    const leaving = new AbortController();
    let answer!: () => void;
    const held = () => new Promise<Response>((resolve) => { answer = () => resolve(json(access(1, `access-${server.current}`))); });
    server.extra.set("/auth/passkey-factor/complete", held);
    server.extra.set("/auth/2fa/verify", held);
    server.extra.set("/auth/passkeys/login/begin", () => json({ handle: "h-1", options: {} }));
    server.extra.set("/auth/passkeys/login/complete", held);
    const warning = vi.spyOn(toast, "warning");
    vaultKeyReads = 0;
    let round!: Promise<unknown>;
    act(() => {
      round = (factor === "passkey" ? auth.completePasskeyFactor!("ch-2", leaving.signal)
        : factor === "passkey sign-in" ? auth.loginWithPasskey(undefined, leaving.signal) : auth.completeTwofa("ch-2", "123456", undefined, leaving.signal)).catch((e: unknown) => e);
    });
    await waitFor(() => expect(answer).toBeDefined());
    leaving.abort();
    await act(async () => { answer(); await round; });
    await settle();
    expect(await round).toBe(leaving.signal.reason);
    expect(browserSession.snapshot()).toBeNull();
    expect(vaultKeyReads).toBe(0);
    // They were never signed in here, so nothing tells them they were signed out.
    expect(warning).not.toHaveBeenCalled();
    warning.mockRestore();
    expect(signedInAs()).toBe("none");
    expect(reads).toEqual([]);
  });

  it("keeps the session when the page is left because the sign-in worked", async () => {
    await atPasskeyStep();
    const leaving = new AbortController();
    holdKeys();
    vaultKeyReads = 0;
    let done!: Promise<unknown>;
    act(() => { done = auth.completePasskeyFactor!("ch-2", leaving.signal); });
    await waitFor(() => expect(vaultKeyReads).toBe(1));
    leaving.abort();
    await act(async () => { releaseKeys(); await done; });
    await waitFor(() => expect(signedInAs()).toBe(server.current));
  });

  it("holds an accepted invitation until its keys are open", async () => {
    await existingAccount();
    server.invitation = { email: "sam@example.com", family_id: familyOf(), kind: "join", available: true };
    open();
    const ceremony = await startOpaqueInvitation({
      withHandle: (run) => run(INVITE_HANDLE as unknown as CapabilityHandle),
      kind: "join", email: "sam@example.com", password: PASSWORD, displayName: "Sam", country: "GB", acceptance: ACCEPTANCE,
    });
    holdKeys();
    vaultKeyReads = 0;
    let done!: Promise<unknown>;
    act(() => { done = ceremony.finish(MAILED_CODE); });
    await waitFor(() => expect(vaultKeyReads).toBe(1));
    await settle();
    expect(signedInAs()).toBe("none");
    await act(async () => { releaseKeys(); await done; });
    await waitFor(() => expect(signedInAs()).toBe(server.current));
    await settle();
    // The family's key is still to be shared by its owner: no password opens it, so none is asked.
    expect(screen.queryByText(PROMPT)).toBeNull();
  });

  it("publishes nobody after a sign-up until its recovery phrase is acknowledged", async () => {
    open();
    const pending = await register();
    await act(async () => { await pending.finish(MAILED_CODE); });
    await settle();
    expect(signedInAs()).toBe("none");
    act(() => browserSession.acknowledgeRecovery());
    await waitFor(() => expect(signedInAs()).toBe(server.current));
    await waitFor(() => expect(reads).toEqual([true]));
    expect(screen.queryByText(PROMPT)).toBeNull();
  });
});

describe("a vault that really is locked", () => {
  it("still asks for the password when a session opens without its keys", async () => {
    await existingAccount();
    server.extra.set("/auth/passkeys/login/complete", () => json(access(1, `access-${server.current}`)));
    open();
    await act(async () => { await api.passkeyLoginComplete({ handle: "h-1", credential: {} }); });
    await waitFor(() => expect(signedInAs()).toBe(server.current));
    expect(await screen.findByText(PROMPT)).toBeTruthy();
    expect(reads).toContain(false);
  });

  it("asks before its Sign out deletes a new recovery phrase nobody has saved", async () => {
    await existingAccount();
    server.extra.set("/auth/passkeys/login/complete", () => json(access(1, `access-${server.current}`)));
    open();
    await act(async () => { await api.passkeyLoginComplete({ handle: "h-1", credential: {} }); });
    await screen.findByText(PROMPT);
    const pending = vi.spyOn(familyKeyChange, "pendingKeyChange")
      .mockReturnValue({ familyId: familyOf(), attemptId: "a", recoveryPhrase: "alpha bravo", done: false });
    fireEvent.click(screen.getByRole("button", { name: "Sign out" }));
    const dialog = await screen.findByRole("dialog", { name: "Sign out?" });
    expect(dialog.textContent).toContain(familyKeyChange.KEY_CHANGE_COPY.sign_out);
    expect(signedInAs()).toBe(server.current);
    fireEvent.click(within(dialog).getByRole("button", { name: "Sign out" }));
    await waitFor(() => expect(signedInAs()).toBe("none"));
    pending.mockRestore();
  });

  it("signs in when one family's key doesn't open, and asks for the password only when told to try again", async () => {
    await existingAccount();
    const copy = [...server.families.get(familyOf())!.wraps.values()][0];
    const good = copy.wrapped_vk;
    copy.wrapped_vk = "AAAA";
    open();
    await act(async () => { await auth.login(EMAIL, PASSWORD); });
    await waitFor(() => expect(reads).toEqual([false]));
    await settle();
    expect(signedInAs()).toBe(server.current);
    // The read was refused, but the password was typed a moment ago: asking again helps nobody.
    expect(screen.queryByText(PROMPT)).toBeNull();

    const tryAgain = async (why: object = { code: "vault_locked", asked: true }) => {
      act(() => { window.dispatchEvent(new CustomEvent(VAULT_LOCKED_EVENT, { detail: { family_id: familyOf(), ...why } })); });
      const dialog = await screen.findByRole("dialog", { name: PROMPT });
      fireEvent.change(within(dialog).getByLabelText("Password"), { target: { value: PASSWORD } });
      await act(async () => { fireEvent.submit(within(dialog).getByLabelText("Password").closest("form")!); });
      await waitFor(() => expect(screen.queryByText(PROMPT)).toBeNull(), { timeout: 5000 });
    };
    const success = vi.spyOn(toast, "success"), warning = vi.spyOn(toast, "warning");
    try {
      await tryAgain();
      expect(warning).toHaveBeenCalledWith(FAMILY_KEY_UNREADABLE_TITLE);
      expect(success).not.toHaveBeenCalled();
      copy.wrapped_vk = good;
      // The family changed its keys: the new copy may open, so the app asks by itself.
      await tryAgain({ code: "vault_key_epoch_mismatch", expected_key_epoch: 2 });
      expect(success).toHaveBeenCalledWith("Vault unlocked");
      expect(warning).toHaveBeenCalledTimes(1);
      expect(familyKeyState(familyOf())).toBeNull();
    } finally {
      success.mockRestore();
      warning.mockRestore();
    }
  });

  it("gives up the sign-in, and publishes nobody, when the keys cannot be opened", async () => {
    await existingAccount();
    server.accounts.get(EMAIL)!.wrapped_user_keys = "AAAA";
    open();
    let failure: unknown;
    await act(async () => { failure = await auth.login(EMAIL, PASSWORD).catch((e: unknown) => e); });
    expect((failure as Error).message).toBe("Couldn't unlock your encryption keys on this device. Sign in again.");
    await settle();
    expect(signedInAs()).toBe("none");
    expect(reads).toEqual([]);
  });
});
