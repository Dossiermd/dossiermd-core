// The account flows of a login whose password is never sent, driven end to end against a
// faithful in-test server half (src/test/opaqueServer.ts): real exchange, real keys, every
// request recorded. Each flow's first test is its "password never on the wire" test: it fails if
// the password (or new password, or recovery phrase) appears in any URL, header or body.
import { vi } from "vitest";
vi.unmock("@/lib/api");

import { afterEach, beforeEach, describe, expect, it } from "vitest";
import type { CapabilityHandle } from "@/bootstrap/capability";
import { api, ApiError, clearTokens, type PendingOpaqueSignup } from "@/lib/api";
import {
  accountCredentialKind,
  changeOpaquePassword,
  forgetAccountCredentialKind,
  opaqueReauthProof,
  PasswordProofRefusal,
  passwordProofFields,
  recoverFamilyBundleFromPhrase,
  RECOVERY_PHRASE_MISMATCH,
  setSecretKeyPrompt,
  shareFamilyKeyWithMember,
  startOpaqueInvitation,
  startOpaqueReset,
} from "@/lib/opaqueAccount";
import { b64uDecode, b64uEncode, resetPossessionProof } from "@/lib/tnoCrypto";
import { clearVaultCustody, hasVaultBundle, isAwaitingFamilyKey, isOpaqueSession, setServerKeyConfirmHandler } from "@/lib/vaultCustody";
import { expectNeverOnWire, FakeOpaqueServer, INVITE_HANDLE, MAILED_CODE, RESET_TOKEN } from "@/test/opaqueServer";
import vector from "@/test/resetPossessionVector.json";

const PASSWORD = "Correct-Horse-Battery-77!";
const NEW_PASSWORD = "Entirely-Different-Words-88!";
const INVITEE_PASSWORD = "A-Different-Invitee-Phrase-9!";
const EMAIL = "owner@example.com";
const ACCEPTANCE = { age_confirmed: true, terms_version: "1", privacy_version: "1", health_consent: true } as never;
const paths = (server: FakeOpaqueServer) => server.requests.map((r) => r.path);
const bodyOf = (server: FakeOpaqueServer, path: string) =>
  JSON.parse(server.requests.filter((r) => r.path === path).slice(-1)[0].body) as Record<string, unknown>;

let server: FakeOpaqueServer;
beforeEach(() => {
  server = new FakeOpaqueServer();
  vi.stubGlobal("fetch", vi.fn(server.fetch));
  setServerKeyConfirmHandler(() => true);
});
afterEach(async () => {
  setServerKeyConfirmHandler(null);
  setSecretKeyPrompt(null);
  forgetAccountCredentialKind();
  await clearVaultCustody();
  await clearTokens();
  localStorage.clear();
  vi.unstubAllGlobals();
});

async function signUp(email = EMAIL, password = PASSWORD) {
  const pending = await api.opaqueRegister({ email, password, display_name: "Owner", family_name: "Unit", country: "GB", acceptance: ACCEPTANCE });
  const done = await (pending as PendingOpaqueSignup).finish(MAILED_CODE);
  const account = server.accounts.get(email)!;
  const family = [...server.families.values()].find((f) => f.roles.get(account.user_id) === "owner")!;
  forgetAccountCredentialKind();
  return { phrase: done.recovery_code!, userId: account.user_id, familyId: family.family_id };
}

describe("the wire check", () => {
  it("fails when a password is sent, in a body, a header or a URL (so the checks below mean something)", async () => {
    const send = async (init: RequestInit, url = "/api/auth/vault-epoch") => {
      const probe = new FakeOpaqueServer();
      await probe.fetch(url, init);
      return probe;
    };
    expect(() => expectNeverOnWire(new FakeOpaqueServer(), PASSWORD)).toThrow(/no requests/);
    expect(() => expectNeverOnWire(server, PASSWORD)).toThrow(/no requests/);
    await expect(send({ method: "POST", body: JSON.stringify({ password: PASSWORD }) }).then((p) => expectNeverOnWire(p, PASSWORD))).rejects.toThrow(/appears in a request/);
    await expect(send({ headers: { "X-Share-Password": PASSWORD } }).then((p) => expectNeverOnWire(p, PASSWORD))).rejects.toThrow(/appears in a request/);
    await expect(send({}, `/api/auth/vault-epoch?p=${encodeURIComponent(PASSWORD)}`).then((p) => expectNeverOnWire(p, PASSWORD))).rejects.toThrow(/appears in a request/);
    await expect(send({ method: "POST", body: JSON.stringify({ blob: btoa(PASSWORD) }) }).then((p) => expectNeverOnWire(p, PASSWORD))).rejects.toThrow(/appears in a request/);
    await expect(send({ method: "POST", body: "{}" }).then((p) => expectNeverOnWire(p, PASSWORD))).resolves.toBeUndefined();
  });
});

describe("sign-up with email verification", () => {
  it("never puts the password on the wire, and finishes with the mailed code", async () => {
    const pending = await api.opaqueRegister({ email: EMAIL, password: PASSWORD, display_name: "Owner", family_name: "Unit", country: "GB", acceptance: ACCEPTANCE });
    expect(pending).toMatchObject({ status: "verification_sent" });
    expect(server.accounts.size).toBe(0); // nothing exists before the inbox proof
    const ceremony = pending as PendingOpaqueSignup;

    // A wrong code is refused and the same ceremony may be tried again.
    await expect(ceremony.finish("000000")).rejects.toMatchObject({ status: 400, detail: { code: "code_invalid" } });
    const done = await ceremony.finish(MAILED_CODE);
    expect(done.recovery_code!.split(" ")).toHaveLength(24);
    expect(server.accounts.get(EMAIL)).toBeDefined();

    expect(paths(server)).toEqual([
      "/auth/opaque/register/start", "/auth/vault-epoch",
      "/auth/opaque/register/finish", "/auth/opaque/register/finish",
    ]);
    // The password-era code step is never used, and the finish carries the code.
    expect(paths(server)).not.toContain("/auth/register/verify");
    const finish = bodyOf(server, "/auth/opaque/register/finish");
    expect(finish.email_code).toBe(MAILED_CODE);
    expect(Object.keys(finish)).not.toContain("password");
    expectNeverOnWire(server, PASSWORD, done.recovery_code!);
    // The session this opened is marked, and its vault is unlocked.
    const { userId, familyId } = { userId: server.accounts.get(EMAIL)!.user_id, familyId: [...server.families.keys()][0] };
    expect(isOpaqueSession(userId)).toBe(true);
    expect(await hasVaultBundle(familyId)).toBe(true);
  });

  it("a discarded ceremony cannot finish, and a spent sign-up wipes itself", async () => {
    const first = await api.opaqueRegister({ email: EMAIL, password: PASSWORD, display_name: "Owner", family_name: "Unit", country: "GB", acceptance: ACCEPTANCE }) as PendingOpaqueSignup;
    first.discard();
    const sent = server.requests.length;
    await expect(first.finish(MAILED_CODE)).rejects.toBeInstanceOf(ApiError);
    expect(server.requests).toHaveLength(sent); // nothing was sent for a wiped ceremony
  });

  it("refuses the password-era code step on a server in the new mode", async () => {
    const real = server.fetch;
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) =>
      String(input).endsWith("/auth/opaque/register/start")
        ? new Response(JSON.stringify({ status: "verification_sent" }), { status: 202, headers: { "content-type": "application/json" } })
        : real(input, init)));
    await expect(api.opaqueRegister({ email: EMAIL, password: PASSWORD, display_name: "Owner", family_name: "Unit", country: "GB", acceptance: ACCEPTANCE }))
      .rejects.toBeInstanceOf(ApiError);
    // Not in the new mode: the password-era step is the one offered (and only then).
    server.mode = "compat";
    await expect(api.opaqueRegister({ email: EMAIL, password: PASSWORD, display_name: "Owner", family_name: "Unit", country: "GB", acceptance: ACCEPTANCE }))
      .resolves.toEqual({ status: "verification_sent", legacy: true });
  });
});

describe("re-authentication for sensitive forms", () => {
  it("never puts the password on the wire: the request carries a one-use proof and an empty password field", async () => {
    await signUp();
    server.requests.length = 0;
    const fields = await passwordProofFields("password", PASSWORD, { email: EMAIL });
    expect(fields).toEqual({ password: "", opaque_ceremony_id: expect.any(String), opaque_ke3: expect.any(String) });
    expect(paths(server)).toEqual(["/auth/vault-keys", "/auth/opaque/reauth/start"]);
    expect(Object.keys(bodyOf(server, "/auth/opaque/reauth/start"))).toEqual(["ke1"]);
    // The server accepts it exactly once.
    expect(server.reauthAccepted({ ...fields }, "password")).toBeNull();
    expect(server.reauthAccepted({ ...fields }, "password")?.status).toBe(400);
    // The two requests that refuse an empty field get no field at all.
    const omitted = await passwordProofFields("current_password", PASSWORD, { email: EMAIL }, { omit: true });
    expect(Object.keys(omitted).sort()).toEqual(["opaque_ceremony_id", "opaque_ke3"]);
    expect(server.reauthAccepted({ ...omitted }, "current_password")).toBeNull();
    expectNeverOnWire(server, PASSWORD);
  });

  it("detects a wrong password here and words it as the server does, with no proof to send", async () => {
    await signUp();
    const failure = await passwordProofFields("password", "not-the-password", { email: EMAIL }).catch((e: unknown) => e);
    expect(failure).toBeInstanceOf(ApiError);
    expect(failure).toMatchObject({ status: 400, message: "current password is incorrect" });
    expectNeverOnWire(server, "not-the-password");
  });

  it("keeps a password-hash account exactly as before, and sends nothing when the kind cannot be read", async () => {
    await signUp();
    server.current = null; // the signed-in login has no password-wrapped keys
    forgetAccountCredentialKind();
    server.requests.length = 0;
    // Downgrade: this browser signed in without sending its password and pinned the server.
    // "No keys here" is then a refusal, never a reason to post the password.
    const downgraded = await passwordProofFields("current_password", PASSWORD, { email: EMAIL }).catch((e: unknown) => e);
    expect(downgraded).toBeInstanceOf(PasswordProofRefusal);
    expect((downgraded as PasswordProofRefusal).nothingSent).toBe(true);
    expectNeverOnWire(server, PASSWORD);

    // A browser with no such evidence (a password-era session) keeps the old behaviour.
    await clearVaultCustody();
    localStorage.clear();
    forgetAccountCredentialKind();
    server.requests.length = 0;
    await expect(accountCredentialKind()).resolves.toEqual({ opaque: false, hasSecretKey: false });
    await expect(passwordProofFields("current_password", PASSWORD, { email: EMAIL })).resolves.toEqual({ current_password: PASSWORD });
    expect(paths(server)).toEqual(["/auth/vault-keys"]); // read once per session, no proof exchange

    forgetAccountCredentialKind();
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));
    const refused = await passwordProofFields("password", PASSWORD, { email: EMAIL }).catch((e: unknown) => e);
    expect(refused).toBeInstanceOf(PasswordProofRefusal);
    expect((refused as PasswordProofRefusal).nothingSent).toBe(true);
  });

  it("asks for the Secret Key through the one prompt when the account has one, and sends nothing without it", async () => {
    await signUp();
    server.accounts.get(EMAIL)!.has_secret_key = true;
    forgetAccountCredentialKind();
    server.requests.length = 0;
    await expect(passwordProofFields("password", PASSWORD, { email: EMAIL })).rejects.toBeInstanceOf(PasswordProofRefusal);
    expect(paths(server)).toEqual(["/auth/vault-keys"]);
    const prompt = vi.fn().mockResolvedValue("DM3-AAAAAA-BBBBBB-CCCCCC-DDDDDD");
    setSecretKeyPrompt(prompt);
    // The key is mixed into the exchange in this browser (so this proof fails: the record was
    // made without one), and is itself never sent.
    await expect(passwordProofFields("password", PASSWORD, { email: EMAIL })).rejects.toMatchObject({ status: 400 });
    expect(prompt).toHaveBeenCalledTimes(1);
    expectNeverOnWire(server, PASSWORD, "DM3-AAAAAA-BBBBBB-CCCCCC-DDDDDD", "DM3AAAAAABBBBBBCCCCCCDDDDDD");
  });
});

describe("unlocking the vault in place", () => {
  it("never puts the password on the wire: re-auth start + finish, never a sign-in start, and the charged attempt is cleared", async () => {
    const { familyId } = await signUp();
    await clearVaultCustody(); // the tab lost its keys; the session is still signed in
    expect(await hasVaultBundle(familyId)).toBe(false);
    server.charged.set(EMAIL, 0);
    server.requests.length = 0;

    await expect(api.unlockVaultInPlace({ email: EMAIL, password: PASSWORD })).resolves.toEqual({ unlocked: 1, settled: true });
    // Settled before the key is used for anything else.
    expect(paths(server)).toEqual(["/auth/opaque/reauth/start", "/auth/opaque/reauth/finish", "/auth/vault-keys"]);
    expect(paths(server)).not.toContain("/auth/opaque/login/start");
    expect(Object.keys(bodyOf(server, "/auth/opaque/reauth/finish")).sort()).toEqual(["ceremony_id", "ke3"]);
    expect(String(bodyOf(server, "/auth/opaque/reauth/finish").ke3)).toMatch(/^[A-Za-z0-9_-]{43}$/);
    expect(server.charged.get(EMAIL)).toBe(0); // the start's charge was cleared by the finish
    expect(await hasVaultBundle(familyId)).toBe(true);
    expectNeverOnWire(server, PASSWORD);

    // Five unlocks in a row used to leave five failed sign-in attempts behind.
    for (let i = 0; i < 5; i++) {
      await clearVaultCustody();
      await api.unlockVaultInPlace({ email: EMAIL, password: PASSWORD });
    }
    expect(server.charged.get(EMAIL)).toBe(0);
    expect(paths(server)).not.toContain("/auth/opaque/login/start");
    expectNeverOnWire(server, PASSWORD);
  }, 30_000);

  it("detects a wrong password here: no finish is sent and the attempt stays charged", async () => {
    await signUp();
    await clearVaultCustody();
    server.charged.set(EMAIL, 0);
    server.requests.length = 0;
    await expect(api.unlockVaultInPlace({ email: EMAIL, password: "not-the-password" }))
      .rejects.toMatchObject({ status: 401, message: "Incorrect password or Secret Key." });
    expect(paths(server)).toEqual(["/auth/opaque/reauth/start"]);
    expect(server.charged.get(EMAIL)).toBe(1);
    expectNeverOnWire(server, "not-the-password");
  });

  it("still unlocks when the finish cannot be delivered: one retry, then says it was not settled", async () => {
    const { familyId } = await signUp();
    await clearVaultCustody();
    const real = server.fetch;
    let finishes = 0;
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input).endsWith("/auth/opaque/reauth/finish")) { finishes++; throw new TypeError("Failed to fetch"); }
      return real(input, init);
    }));
    await expect(api.unlockVaultInPlace({ email: EMAIL, password: PASSWORD })).resolves.toEqual({ unlocked: 1, settled: false });
    expect(finishes).toBe(2);
    expect(await hasVaultBundle(familyId)).toBe(true);

    // A finish that is delivered on the second try settles it.
    await clearVaultCustody();
    finishes = 0;
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input).endsWith("/auth/opaque/reauth/finish") && ++finishes === 1) throw new TypeError("Failed to fetch");
      return real(input, init);
    }));
    await expect(api.unlockVaultInPlace({ email: EMAIL, password: PASSWORD })).resolves.toEqual({ unlocked: 1, settled: true });
    expect(finishes).toBe(2);

    // A finish the server answered and refused is not repeated (the ceremony is spent).
    await clearVaultCustody();
    finishes = 0;
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input).endsWith("/auth/opaque/reauth/finish")) {
        finishes++;
        return new Response(JSON.stringify({ detail: "current password is incorrect" }), { status: 400, headers: { "content-type": "application/json" } });
      }
      return real(input, init);
    }));
    await expect(api.unlockVaultInPlace({ email: EMAIL, password: PASSWORD })).resolves.toEqual({ unlocked: 1, settled: false });
    expect(finishes).toBe(1);
    expectNeverOnWire(server, PASSWORD);
  }, 30_000);
});

describe("password change", () => {
  it("never puts either password on the wire, keeps the key pair, the session and the unlocked vault", async () => {
    const { familyId, userId } = await signUp();
    const before = { ...server.accounts.get(EMAIL)! };
    server.requests.length = 0;
    await changeOpaquePassword({ email: EMAIL, currentPassword: PASSWORD, newPassword: NEW_PASSWORD });

    const after = server.accounts.get(EMAIL)!;
    expect(after.cred_version).toBe(2);
    expect(after.pub_user_kem).toBe(before.pub_user_kem); // the key pair stays
    expect(after.pub_user_sign).toBe(before.pub_user_sign);
    expect(after.wrapped_user_keys).not.toBe(before.wrapped_user_keys); // only the wraps change
    expect(after.wrapped_vk_journal).not.toBe(before.wrapped_vk_journal);
    expect(paths(server)).toEqual(["/auth/vault-keys", "/auth/vault-keys", "/auth/opaque/change-password/start", "/auth/opaque/change-password/finish"]);
    expect(Object.keys(bodyOf(server, "/auth/opaque/change-password/start")).sort()).toEqual(["blinded_element", "ke1"]);
    expect(Object.keys(bodyOf(server, "/auth/opaque/change-password/finish")).sort())
      .toEqual(["ceremony_id", "change_id", "cred_version", "ke3", "opaque_record", "wrapped_user_keys", "wrapped_vk_journal"]);
    expect(paths(server)).not.toContain("/auth/change-password");
    expectNeverOnWire(server, PASSWORD, NEW_PASSWORD);
    // This session keeps working with the answer's session, and the vault stays unlocked.
    expect(await hasVaultBundle(familyId)).toBe(true);
    expect(isOpaqueSession(userId)).toBe(true);
    // The new password proves the account; the old one no longer does.
    await expect(opaqueReauthProof({ email: EMAIL, password: NEW_PASSWORD })).resolves.toMatchObject({ opaque_ceremony_id: expect.any(String) });
    await expect(opaqueReauthProof({ email: EMAIL, password: PASSWORD })).rejects.toMatchObject({ status: 400 });
  });

  it("sends the enrolled second factor with the finish, built once per attempt", async () => {
    await signUp();
    server.requests.length = 0;
    const secondFactor = vi.fn(async () => ({ totp_code: "123456" }));
    await changeOpaquePassword({ email: EMAIL, currentPassword: PASSWORD, newPassword: NEW_PASSWORD, secondFactor });
    expect(secondFactor).toHaveBeenCalledTimes(1);
    expect(bodyOf(server, "/auth/opaque/change-password/finish")).toMatchObject({ totp_code: "123456" });
    expect(bodyOf(server, "/auth/opaque/change-password/start")).not.toHaveProperty("totp_code");
  });

  it("changes nothing for a wrong current password", async () => {
    await signUp();
    server.requests.length = 0;
    await expect(changeOpaquePassword({ email: EMAIL, currentPassword: "wrong-current-pw", newPassword: NEW_PASSWORD }))
      .rejects.toMatchObject({ status: 400, message: "current password is incorrect" });
    expect(paths(server)).not.toContain("/auth/opaque/change-password/finish");
    expect(server.accounts.get(EMAIL)!.cred_version).toBe(1);
    expectNeverOnWire(server, "wrong-current-pw", NEW_PASSWORD);
  });

  it("restarts once when the credential changed underneath", async () => {
    await signUp();
    const real = server.fetch;
    let stale = true;
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (stale && String(input).endsWith("/auth/opaque/change-password/finish")) {
        stale = false;
        await real(input, { ...init, body: JSON.stringify({ ...JSON.parse(String(init!.body)), cred_version: 99 }) });
        return new Response(JSON.stringify({ detail: { code: "stale_credential_version", message: "Your sign-in settings changed. Start again." } }),
          { status: 409, headers: { "content-type": "application/json" } });
      }
      return real(input, init);
    }));
    await changeOpaquePassword({ email: EMAIL, currentPassword: PASSWORD, newPassword: NEW_PASSWORD });
    expect(paths(server).filter((p) => p === "/auth/opaque/change-password/start")).toHaveLength(2);
    expect(server.accounts.get(EMAIL)!.cred_version).toBe(2);
    expectNeverOnWire(server, PASSWORD, NEW_PASSWORD);
  });
});

describe("invitation acceptance for a new login, and the owner sharing the family key", () => {
  const INVITEE = "sam@example.com";
  const withHandle = <T,>(work: (handle: CapabilityHandle) => Promise<T>) => work(INVITE_HANDLE as CapabilityHandle);
  const start = (kind: "join" | "graduation" = "join") => startOpaqueInvitation({
    withHandle, kind, email: INVITEE, password: INVITEE_PASSWORD, displayName: "Sam", country: "GB", acceptance: ACCEPTANCE,
  });

  it("never puts the password on the wire; the member waits for the key until an owner shares it", async () => {
    const owner = await signUp();
    server.invitation = { email: INVITEE, family_id: owner.familyId, kind: "join", available: true };
    await clearVaultCustody();
    await clearTokens();
    server.requests.length = 0;

    const ceremony = await start();
    expect(server.accounts.has(INVITEE)).toBe(false); // nothing exists before the inbox proof
    await expect(ceremony.finish("000000")).rejects.toMatchObject({ detail: { code: "code_invalid" } });
    const res = await ceremony.finish(MAILED_CODE);
    expect(res.kind).toBe("accepted");

    const startBody = bodyOf(server, "/auth/opaque/invitations/start");
    expect(Object.keys(startBody).sort()).toEqual(["acceptance", "blinded_element", "ceremony_secret", "country", "display_name", "kind"]);
    expect(String(startBody.ceremony_secret)).toMatch(/^[A-Za-z0-9_-]{43}$/);
    const finishBody = bodyOf(server, "/auth/opaque/invitations/finish");
    expect(finishBody.ceremony_secret).toBe(startBody.ceremony_secret);
    expect(Object.keys(finishBody)).not.toContain("password");
    for (const r of server.requests.filter((x) => x.path.startsWith("/auth/opaque/invitations/"))) {
      expect(r.headers["x-capability-handle"]).toBe(INVITE_HANDLE);
    }
    expect(paths(server)).not.toContain("/auth/invitations/verify");
    expect(paths(server)).not.toContain("/auth/register-and-accept");
    expectNeverOnWire(server, INVITEE_PASSWORD);

    // A waiting state by code, not an error: the family is pending, not broken.
    const member = server.accounts.get(INVITEE)!;
    expect(isAwaitingFamilyKey(owner.familyId)).toBe(true);
    expect(await hasVaultBundle(owner.familyId)).toBe(false);
    expect(isOpaqueSession(member.user_id)).toBe(true);

    // The owner shares the key with an explicit call naming the member.
    server.current = owner.userId;
    forgetAccountCredentialKind();
    server.requests.length = 0;
    server.charged.set(EMAIL, 0);
    await expect(shareFamilyKeyWithMember({ familyId: owner.familyId, memberUserId: member.user_id, email: EMAIL, password: PASSWORD }))
      .resolves.toEqual({ settled: true });
    // The owner's password is proven with the re-auth exchange and settled: never a sign-in
    // start, whose charge nothing here could clear.
    expect(paths(server)).toContain("/auth/opaque/reauth/start");
    expect(paths(server)).not.toContain("/auth/opaque/login/start");
    expect(paths(server).indexOf("/auth/opaque/reauth/finish")).toBe(paths(server).indexOf("/auth/opaque/reauth/start") + 1);
    expect(paths(server).indexOf("/auth/opaque/reauth/finish")).toBeLessThan(paths(server).indexOf(`/units/${owner.familyId}/member-keys`));
    expect(server.charged.get(EMAIL)).toBe(0);
    const shared = bodyOf(server, `/units/${owner.familyId}/member-keys`);
    expect(Object.keys(shared).sort()).toEqual(["key_epoch", "signature", "user_id", "wrapped_vk"]);
    expect(shared.user_id).toBe(member.user_id);
    expect(server.families.get(owner.familyId)!.wraps.has(member.user_id)).toBe(true); // signature verified
    expectNeverOnWire(server, PASSWORD);
    // Sharing again is refused before anything is sealed: the member already holds it.
    await expect(shareFamilyKeyWithMember({ familyId: owner.familyId, memberUserId: member.user_id, email: EMAIL, password: PASSWORD }))
      .rejects.toBeInstanceOf(PasswordProofRefusal);

    // The member signs in: the shared wrap opens with their own keys, and the wait is over.
    await clearVaultCustody();
    await clearTokens();
    await api.opaqueLogin({ email: INVITEE, password: INVITEE_PASSWORD });
    expect(isAwaitingFamilyKey(owner.familyId)).toBe(false);
    expect(await hasVaultBundle(owner.familyId)).toBe(true);
  }, 30_000);

  it("refuses to share with a wrong password, and for a member whose key is not there", async () => {
    const owner = await signUp();
    server.invitation = { email: INVITEE, family_id: owner.familyId, kind: "join", available: true };
    const ceremony = await start();
    await ceremony.finish(MAILED_CODE);
    const member = server.accounts.get(INVITEE)!;
    server.current = owner.userId;
    forgetAccountCredentialKind();
    server.charged.set(EMAIL, 0);
    server.requests.length = 0;
    await expect(shareFamilyKeyWithMember({ familyId: owner.familyId, memberUserId: member.user_id, email: EMAIL, password: "not-the-owner-pw" }))
      .rejects.toMatchObject({ status: 400, message: "current password is incorrect" });
    expect(server.families.get(owner.familyId)!.wraps.has(member.user_id)).toBe(false);
    // A wrong guess sends no finish and stays charged; nothing was a sign-in start.
    expect(paths(server)).not.toContain("/auth/opaque/reauth/finish");
    expect(paths(server)).not.toContain("/auth/opaque/login/start");
    expect(server.charged.get(EMAIL)).toBe(1);
    await expect(shareFamilyKeyWithMember({ familyId: owner.familyId, memberUserId: "00000000-0000-4000-8000-000000009999", email: EMAIL, password: PASSWORD }))
      .rejects.toBeInstanceOf(PasswordProofRefusal);
    expectNeverOnWire(server, PASSWORD, "not-the-owner-pw");
  }, 30_000);

  it("gets the same start for an unavailable invitation and a plain refusal at the finish", async () => {
    server.invitation = { email: INVITEE, family_id: "00000000-0000-4000-8000-000000000001", kind: "join", available: false };
    const ceremony = await start();
    await expect(ceremony.finish(MAILED_CODE)).rejects.toMatchObject({ status: 400, detail: { code: "invitation_unavailable" } });
    expectNeverOnWire(server, INVITEE_PASSWORD);
  });

  it("runs the same ceremony for a handover (graduation) and surfaces the server's answer", async () => {
    server.invitation = { email: INVITEE, family_id: "00000000-0000-4000-8000-000000000001", kind: "graduation", available: true };
    const ceremony = await startOpaqueInvitation({
      withHandle, kind: "graduation", email: INVITEE, password: INVITEE_PASSWORD, country: "GB", acceptance: ACCEPTANCE, graduationKey: "gk-fragment-key",
    });
    const res = await ceremony.finish(MAILED_CODE);
    expect(res).toMatchObject({ kind: "graduated", recovery_code: expect.any(String) });
    expect(bodyOf(server, "/auth/opaque/invitations/start").kind).toBe("graduation");
    expect(server.requests.find((r) => r.path === "/auth/opaque/invitations/finish")!.headers["x-graduation-key"]).toBe("gk-fragment-key");
    expectNeverOnWire(server, INVITEE_PASSWORD);
  });
});

describe("password reset with the reset link and the recovery phrase", () => {
  it("never puts the new password or the phrase on the wire; the staged credential opens the family after the hold", async () => {
    const owner = await signUp();
    const oldKem = server.accounts.get(EMAIL)!.pub_user_kem;
    await clearVaultCustody();
    await clearTokens();
    server.current = null;
    server.requests.length = 0;

    const ceremony = await startOpaqueReset({ email: EMAIL, authority: { reset_token: RESET_TOKEN }, newPassword: NEW_PASSWORD });
    expect(ceremony.families).toHaveLength(1);
    expect(ceremony.families[0]).toMatchObject({ family_id: owner.familyId, sole_key_holder: true });
    // A wrong phrase is caught here, before anything is sent.
    const sent = server.requests.length;
    await expect(recoverFamilyBundleFromPhrase(ceremony.families[0], "anchor ".repeat(24))).rejects.toThrow(RECOVERY_PHRASE_MISMATCH);
    expect(server.requests).toHaveLength(sent);

    const bundle = await recoverFamilyBundleFromPhrase(ceremony.families[0], owner.phrase);
    expect(bundle).toHaveLength(128);
    const out = await ceremony.finish(new Map([[owner.familyId, bundle]]));
    // The reset link only STAGES the change: nothing has changed yet.
    expect(out).toEqual({ held: true, release_at: "2026-12-04T10:00:00Z" });
    expect(server.accounts.get(EMAIL)!.pub_user_kem).toBe(oldKem);

    expect(paths(server)).toEqual(["/auth/vault-epoch", "/auth/opaque/reset/start", "/auth/opaque/reset/finish"]);
    const finish = bodyOf(server, "/auth/opaque/reset/finish");
    expect(Object.keys(finish).sort()).toEqual([
      "ceremony_id", "cred_version", "email", "family_keys", "has_secret_key", "opaque_record",
      "pub_user_kem", "pub_user_sign", "reset_token", "wrapped_user_keys", "wrapped_vk_journal",
    ]);
    expect(Object.keys((finish.family_keys as Record<string, unknown>[])[0]).sort())
      .toEqual(["family_id", "key_epoch", "possession_proof", "signature", "wrapped_vk"]);
    expect(paths(server)).not.toContain("/auth/reset-password");
    expectNeverOnWire(server, NEW_PASSWORD, owner.phrase, PASSWORD);

    // After the hold the new credential signs in and its wrap opens the family's records.
    server.releaseReset(EMAIL);
    expect(server.accounts.get(EMAIL)!.pub_user_kem).not.toBe(oldKem); // a new key pair
    await api.opaqueLogin({ email: EMAIL, password: NEW_PASSWORD });
    expect(await hasVaultBundle(owner.familyId)).toBe(true);
    await expect(api.opaqueLogin({ email: EMAIL, password: PASSWORD })).rejects.toMatchObject({ status: 401 });
  }, 30_000);

  it("is refused without the key when this login is the only holder, and for a bad link", async () => {
    const owner = await signUp();
    await clearTokens();
    const ceremony = await startOpaqueReset({ email: EMAIL, authority: { reset_token: RESET_TOKEN }, newPassword: NEW_PASSWORD });
    await expect(ceremony.finish(new Map())).rejects.toMatchObject({ status: 409, detail: { code: "recovery_key_required" } });
    expect(server.accounts.get(EMAIL)!.staged).toBeUndefined();
    await expect(startOpaqueReset({ email: EMAIL, authority: { reset_token: "not-the-token" }, newPassword: NEW_PASSWORD }))
      .rejects.toMatchObject({ status: 400, detail: { code: "reset_unavailable" } });
    expect(owner.familyId).toBeTruthy();
    expectNeverOnWire(server, NEW_PASSWORD);
  }, 30_000);

  it("lets a member who is not the only key holder reset without a key, ending in the waiting state", async () => {
    const owner = await signUp();
    server.invitation = { email: "sam@example.com", family_id: owner.familyId, kind: "join", available: true };
    const invite = await startOpaqueInvitation({
      withHandle: (work) => work(INVITE_HANDLE as CapabilityHandle), kind: "join", email: "sam@example.com",
      password: INVITEE_PASSWORD, displayName: "Sam", country: "GB", acceptance: ACCEPTANCE,
    });
    await invite.finish(MAILED_CODE);
    await clearVaultCustody();
    await clearTokens();
    server.requests.length = 0;

    const ceremony = await startOpaqueReset({ email: "sam@example.com", authority: { reset_token: RESET_TOKEN }, newPassword: NEW_PASSWORD });
    expect(ceremony.families[0]).toMatchObject({ sole_key_holder: false, recovery_wrapped: null });
    await expect(ceremony.finish(new Map())).resolves.toMatchObject({ held: true });
    expect((bodyOf(server, "/auth/opaque/reset/finish").family_keys as unknown[])).toHaveLength(0);
    server.releaseReset("sam@example.com");
    await api.opaqueLogin({ email: "sam@example.com", password: NEW_PASSWORD });
    expect(isAwaitingFamilyKey(owner.familyId)).toBe(true); // waiting for an owner to share access
    expectNeverOnWire(server, NEW_PASSWORD);
  }, 30_000);

  it("computes the possession proof the server computes (vector from app/api/opaque_auth.py)", async () => {
    const proof = await resetPossessionProof({
      possessionChallenge: b64uDecode(vector.challenge),
      privVaultSeed: Uint8Array.from({ length: 32 }, (_, i) => i),
      familyId: "11111111-2222-4333-8444-555555555555",
      userId: "99999999-8888-4777-8666-555555555555",
      keyEpoch: 3,
      pubUserKem: new Uint8Array(1216).fill(7),
      wrappedVk: new Uint8Array(1276).fill(9),
    });
    expect(b64uEncode(proof)).toBe(vector.tag);
  });
});
