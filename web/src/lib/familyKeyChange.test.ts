// Driven against the in-test server half (src/test/opaqueServer.ts): real exchange, real keys.
import { vi } from "vitest";
vi.unmock("@/lib/api");

import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { api, clearTokens, type PendingOpaqueSignup } from "@/lib/api";
import {
  endedKeyChange,
  forgetKeyChange,
  KEY_CHANGE_COPY,
  KEY_CHANGE_FAILED,
  KEY_CHANGE_NOTICES,
  KEY_CHANGE_POLL_MS,
  keyChangeFailure,
  pendingKeyChange,
  requestKeyChange,
} from "@/lib/familyKeyChange";
import { forgetAccountNeedsSecretKey, PasswordProofRefusal } from "@/lib/opaqueAccount";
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
const sent = () => server.requests.filter((r) => r.path === changePath() && r.method === "POST");
const attempt = (status: "pending" | "running" | "done" | "failed", error: string | null = null) =>
  ({ attempt_id: pendingKeyChange()!.attemptId, status, status_at: "2026-12-22T00:00:00Z", error });
/** What the status read says, until a test changes it. */
let latest: ReturnType<typeof attempt> | null;

beforeEach(async () => {
  server = new FakeOpaqueServer();
  vi.stubGlobal("fetch", vi.fn(server.fetch));
  setServerKeyConfirmHandler(() => true);
  const pending = await api.opaqueRegister({
    email: EMAIL, password: PASSWORD, display_name: "Owner", family_name: "Unit", country: "GB",
    acceptance: { age_confirmed: true, terms_version: "1", privacy_version: "1", health_consent: true } as never,
  });
  await (pending as PendingOpaqueSignup).finish(MAILED_CODE);
  forgetAccountNeedsSecretKey();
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
  latest = null;
  server.extra.set(changePath(), (body, request) => request.method === "GET" ? json({ recommended: false, attempt: latest }) : server.reauthAccepted(body, "password") ?? answer());
  server.requests.length = 0;
});
afterEach(async () => {
  forgetKeyChange();
  setServerKeyConfirmHandler(null);
  forgetAccountNeedsSecretKey();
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

  it("makes a 72-hour copy only for a family that has one", async () => {
    const [epoch, keys] = [await api.vaultEpoch(), await api.vaultKeys()];
    vi.spyOn(api, "vaultEpoch").mockResolvedValue({ ...epoch, pub_recovery: b64uEncode(otherKeys.publicKey) });
    const vaultKeys = vi.spyOn(api, "vaultKeys");
    try {
      for (const active of [false, true]) {
        vaultKeys.mockResolvedValue({ ...keys, family_keys: keys.family_keys!.map((k) => ({ ...k, recovery_escrow_active: active })) });
        await ask();
        expect(JSON.parse(sent().slice(-1)[0].body).recovery_hsm_wrapped !== null).toBe(active);
      }
    } finally {
      vi.restoreAllMocks();
    }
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
  const poll = () => vi.advanceTimersByTimeAsync(KEY_CHANGE_POLL_MS + 50);
  const begin = async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "Date"], shouldAdvanceTime: true });
    await ask();
  };

  it("offers the phrase and holds the new keys only once the change is done", async () => {
    await begin();
    latest = attempt("running");
    await poll();
    expect(pendingKeyChange()!.done).toBe(false);
    expect(await heldKeyEpoch(familyId)).toBe(1);
    latest = attempt("done");
    await poll();
    await vi.waitFor(() => expect(pendingKeyChange()!.done).toBe(true));
    expect(await heldKeyEpoch(familyId)).toBe(2);
  });

  it("a failed attempt keeps the old keys and forgets the phrase", async () => {
    await begin();
    latest = attempt("failed", "members_changed");
    await poll();
    await vi.waitFor(() => expect(pendingKeyChange()).toBeNull());
    expect(endedKeyChange()).toEqual({ familyId, message: fixture.failed.members_changed });
    expect(await heldKeyEpoch(familyId)).toBe(1);
  });

  it("a lost answer keeps the phrase until the server has had time to know the attempt", async () => {
    answer = () => { throw new TypeError("connection lost"); };
    await begin();
    await poll();
    expect(pendingKeyChange()).not.toBeNull();
    vi.setSystemTime(Date.now() + 61_000);
    // The status read seals a grant, which takes real time between two polls.
    await vi.waitFor(async () => { await poll(); expect(pendingKeyChange()).toBeNull(); }, { timeout: 4000 });
    expect(endedKeyChange()!.message).toBe(KEY_CHANGE_COPY.not_received);
  });

  /** The family now uses the keys this page made. */
  const useNewKeys = async () => {
    const recovery = JSON.parse(sent()[0].body) as { recovery_wrapped: string };
    const raw = await unwrapVaultFromRecoveryKey({
      recoveryKey: pendingKeyChange()!.recoveryPhrase, familyId, wrapped: b64uDecode(recovery.recovery_wrapped),
    });
    const keys = await api.vaultKeys();
    const pub_vault = b64uEncode(vaultPublicKeyFromSeed(raw.slice(32, 64)));
    server.extra.set("/auth/vault-keys", () => json({
      ...keys, family_keys: keys.family_keys!.map((k) => ({ ...k, pub_vault })),
    }));
  };

  it("another owner's later attempt never drops a phrase the family now uses", async () => {
    await begin();
    await useNewKeys();
    latest = { ...attempt("failed"), attempt_id: OTHER };
    await poll();
    await vi.waitFor(() => expect(pendingKeyChange()!.done).toBe(true));
  });

  it("another attempt in its place, with other keys, ends this one", async () => {
    await begin();
    latest = { ...attempt("pending"), attempt_id: OTHER };
    await poll();
    await vi.waitFor(() => expect(endedKeyChange()?.message).toBe(fixture.failed.failed));
  });

  it("a status read that stays refused ends, unless the family uses the new keys", async () => {
    await begin();
    server.extra.set(changePath(), () => json({ detail: "owners only" }, 403));
    await poll();
    expect(pendingKeyChange()!.done).toBe(false);
    vi.setSystemTime(Date.now() + 61 * 60_000);
    await vi.waitFor(async () => { await poll(); expect(pendingKeyChange()).toBeNull(); }, { timeout: 4000 });
    expect(endedKeyChange()!.message).toBe(fixture.failed.owner_changed);

    server.extra.set(changePath(), (body, request) =>
      request.method === "GET" ? json({ detail: "owners only" }, 403) : server.reauthAccepted(body, "password") ?? answer());
    server.requests.length = 0;
    await ask();
    await useNewKeys();
    await poll();
    await vi.waitFor(() => expect(pendingKeyChange()!.done).toBe(true));
  });

  it("warns before the page closes for as long as it holds the phrase", async () => {
    const closing = () => {
      const event = new Event("beforeunload", { cancelable: true });
      window.dispatchEvent(event);
      return event.defaultPrevented;
    };
    expect(closing()).toBe(false);
    await begin();
    expect(closing()).toBe(true);
    forgetKeyChange();
    expect(closing()).toBe(false);
  });

  it("signing out forgets the phrase", async () => {
    await begin();
    await clearTokens();
    expect(pendingKeyChange()).toBeNull();
  });
});
