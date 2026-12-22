// Driven against the in-test server half (src/test/opaqueServer.ts): real exchange, real keys.
import { vi } from "vitest";
vi.unmock("@/lib/api");

import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { api, clearTokens, type PendingOpaqueSignup } from "@/lib/api";
import {
  forgetKeyChange,
  KEY_CHANGE_COPY,
  KEY_CHANGE_FAILED,
  KEY_CHANGE_NOTICES,
  keyChangeFailure,
  pendingKeyChange,
  requestKeyChange,
  settleKeyChange,
} from "@/lib/familyKeyChange";
import { forgetAccountCredentialKind, PasswordProofRefusal } from "@/lib/opaqueAccount";
import {
  b64uDecode,
  b64uEncode,
  concatBytes,
  ed25519Verify,
  familyKeyWrapAad,
  familyKeyWrapSignedMessage,
  sha256,
  unwrapVaultFromRecoveryKey,
  utf8Bytes,
  vaultPublicKeyFromSeed,
  xwingKeygenDerand,
} from "@/lib/tnoCrypto";
import { clearVaultCustody, heldKeyEpoch, openFamilyKeyWrap, setServerKeyConfirmHandler } from "@/lib/vaultCustody";
import { json } from "@/lib/browserSession.fixtures";
import { expectNeverOnWire, FakeOpaqueServer, MAILED_CODE } from "@/test/opaqueServer";
import fixture from "../../../tests/fixtures/family_key_change_v1.json";

const PASSWORD = "Correct-Horse-Battery-77!";
const EMAIL = "owner@example.com";
const OTHER = "00000000-0000-4000-8000-00000000aaaa";
const KEYLESS = "00000000-0000-4000-8000-00000000bbbb";
const otherKeys = xwingKeygenDerand(new Uint8Array(32).fill(7));

let server: FakeOpaqueServer;
let familyId: string;
let userId: string;
let answer: () => Response;
const changePath = () => `/families/${familyId}/key-change`;
const sent = () => server.requests.filter((r) => r.path === changePath());
const attempt = (status: "pending" | "running" | "done" | "failed", error: string | null = null, id = pendingKeyChange()!.attemptId) =>
  ({ attempt_id: id, status, status_at: "2026-12-22T00:00:00Z", error }) as Parameters<typeof settleKeyChange>[0];

beforeEach(async () => {
  server = new FakeOpaqueServer();
  vi.stubGlobal("fetch", vi.fn(server.fetch));
  setServerKeyConfirmHandler(() => true);
  const pending = await api.opaqueRegister({
    email: EMAIL, password: PASSWORD, display_name: "Owner", family_name: "Unit", country: "GB",
    acceptance: { age_confirmed: true, terms_version: "1", privacy_version: "1", health_consent: true } as never,
  });
  await (pending as PendingOpaqueSignup).finish(MAILED_CODE);
  forgetAccountCredentialKind();
  const account = server.accounts.get(EMAIL)!;
  userId = account.user_id;
  familyId = [...server.families.keys()][0];
  const member = (id: string, pub: string, has: boolean) => ({ user_id: id, pub_user_kem: pub, pub_user_sign: null, has_family_key: has });
  server.extra.set(`/units/${familyId}/member-keys/public`, () => json([
    member(userId, account.pub_user_kem, true),
    member(OTHER, b64uEncode(otherKeys.publicKey), true),
    member(KEYLESS, b64uEncode(otherKeys.publicKey), false),
  ]));
  answer = () => json({ recommended: false, attempt: null }, 202);
  server.extra.set(changePath(), (body) => server.reauthAccepted(body, "password") ?? answer());
  server.requests.length = 0;
});
afterEach(async () => {
  forgetKeyChange();
  setServerKeyConfirmHandler(null);
  forgetAccountCredentialKind();
  await clearVaultCustody();
  await clearTokens();
  localStorage.clear();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const ask = (password = PASSWORD) =>
  requestKeyChange({ familyId, email: EMAIL, password, secondFactor: async () => ({ totp_code: "123456" }) });

describe("copy", () => {
  it("is the shared fixture's", () => {
    expect(KEY_CHANGE_COPY).toEqual(fixture.copy);
    expect(KEY_CHANGE_FAILED).toEqual(fixture.failed);
    expect(KEY_CHANGE_NOTICES).toEqual(fixture.notices);
    expect(keyChangeFailure("something new")).toBe(fixture.failed.failed);
  });
});

describe("asking for the change", () => {
  it("seals the same new keys to every holder and to the new phrase, and sends no password", async () => {
    await ask();
    const phrase = pendingKeyChange()!.recoveryPhrase;
    const request = sent()[0];
    const body = JSON.parse(request.body);
    expect(body).toMatchObject({ password: "", totp_code: "123456", attempt_id: pendingKeyChange()!.attemptId, recovery_hsm_wrapped: null });
    // Exactly the holders of the current keys, not everybody in the family.
    expect(body.member_copies.map((c: { user_id: string }) => c.user_id)).toEqual([userId, OTHER]);

    const raw = await unwrapVaultFromRecoveryKey({ recoveryKey: phrase, familyId, wrapped: b64uDecode(body.recovery_wrapped) });
    const ownerSign = b64uDecode(server.accounts.get(EMAIL)!.pub_user_sign);
    const copy = body.member_copies[1];
    expect(copy.sealed_to).toBe(b64uEncode(await sha256(otherKeys.publicKey)));
    const opened = await openFamilyKeyWrap(
      { ...copy, family_id: familyId, key_epoch: 2, recovery_escrow_active: false, recovery_escrow_stale: false, strict_tno: false },
      OTHER, otherKeys, ownerSign,
    );
    expect(b64uEncode(opened)).toBe(b64uEncode(raw));
    expect(await ed25519Verify(
      ownerSign,
      familyKeyWrapSignedMessage(familyKeyWrapAad(familyId, OTHER, 2), b64uDecode(copy.wrapped_vk)),
      b64uDecode(copy.signature),
    )).toBe(true);
    const slots = [["new_pub_vault_sig", 32, 1], ["new_pub_vault_private_sig", 96, 2]] as const;
    for (const [field, at, slot] of slots) {
      const signed = concatBytes(utf8Bytes(`dm-pv-sig-v3|${familyId}|2|${slot}|`), vaultPublicKeyFromSeed(raw.slice(at, at + 32)));
      expect(await ed25519Verify(ownerSign, signed, b64uDecode(body[field]))).toBe(true);
    }
    // The current keys go in full with the first try: the same size as all four new ones.
    expect(request.headers["x-vault-grant"]).toHaveLength(body.new_keys.length);
    expectNeverOnWire(server, PASSWORD, phrase);
  });

  it("a wrong password asks for nothing", async () => {
    await expect(ask("Wrong-Horse-Battery-77!")).rejects.toMatchObject({ status: 400, message: "current password is incorrect" });
    expect(sent()).toHaveLength(0);
    expect(pendingKeyChange()).toBeNull();
  });

  it("a roster naming another key for the owner is refused before anything is sent", async () => {
    server.extra.set(`/units/${familyId}/member-keys/public`, () => json([
      { user_id: userId, pub_user_kem: b64uEncode(otherKeys.publicKey), pub_user_sign: null, has_family_key: true },
    ]));
    await expect(ask()).rejects.toThrow(new PasswordProofRefusal(KEY_CHANGE_COPY.not_prepared));
    expect(sent()).toHaveLength(0);
  });

  it("a refusal drops the new keys and is never sent twice", async () => {
    answer = () => json({ detail: { code: "key_change_members_changed", message: "Members changed." } }, 409);
    await expect(ask()).rejects.toMatchObject({ status: 409 });
    expect(sent()).toHaveLength(1);
    expect(pendingKeyChange()).toBeNull();
  });
});

describe("following the attempt", () => {
  it("offers the phrase and holds the new keys only once the change is done", async () => {
    await ask();
    expect(await settleKeyChange(attempt("running"))).toBeNull();
    expect(pendingKeyChange()!.done).toBe(false);
    expect(await heldKeyEpoch(familyId)).toBe(1);
    expect(await settleKeyChange(attempt("done"))).toBeNull();
    expect(pendingKeyChange()!.done).toBe(true);
    expect(await heldKeyEpoch(familyId)).toBe(2);
  });

  it("a failed attempt keeps the old keys and forgets the phrase", async () => {
    await ask();
    expect(await settleKeyChange(attempt("failed", "members_changed"))).toBe(fixture.failed.members_changed);
    expect(pendingKeyChange()).toBeNull();
    expect(await heldKeyEpoch(familyId)).toBe(1);
  });

  it("a lost answer keeps the phrase until the server has had time to know the attempt", async () => {
    answer = () => { throw new TypeError("connection lost"); };
    await ask();
    expect(pendingKeyChange()).not.toBeNull();
    expect(await settleKeyChange(null)).toBeNull();
    expect(pendingKeyChange()).not.toBeNull();
    vi.useFakeTimers({ now: Date.now() + 61_000, toFake: ["Date"] });
    expect(await settleKeyChange(null)).toBe(KEY_CHANGE_COPY.not_received);
    expect(pendingKeyChange()).toBeNull();
  });

  it("signing out forgets the phrase", async () => {
    await ask();
    await clearTokens();
    expect(pendingKeyChange()).toBeNull();
  });
});
