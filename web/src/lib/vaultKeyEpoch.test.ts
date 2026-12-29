// 428 `vault_key_epoch_mismatch` (ADR-0062 capability `vault_key_epoch`): the family's keys on the
// server moved to another epoch than the bundle this browser sealed into its grant. One refresh of
// THAT family through the unlock path, one re-send, else `VAULT_KEYS_CHANGED`. Never a session end.
import { vi } from "vitest";
vi.unmock("@/lib/api");

import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { ApiError, LOCAL_PHI_CLEARED_EVENT, api, assistantChatStream, deviceId, hasSession, isSessionRejected, sessionIdentity } from "@/lib/api";
import { establishSession as saveTokens, storedSession } from "@/lib/browserSession.apiTestSupport";
import { VAULT_KEYS_CHANGED } from "@/lib/clientSignal";
import { resetOfflineState } from "@/lib/offlineState";
import {
  b64uDecode, b64uEncode, concatBytes, ed25519PublicKeyFromSeed, ed25519Sign, sha256, utf8Bytes,
  wrapKeyToXwing, wrapUserPrivateBundle, xwingDecaps, xwingKeygenDerand, type SignedGrantEpochWire,
} from "@/lib/tnoCrypto";
import {
  VAULT_LOCKED_EVENT, clearVaultCustody, familyKeyState, getUnlockedTier1ForEscrow, heldKeyEpoch, isDemoSession, markDemoSession, markOpaqueSession, notePendingFamilyKeys,
  setServerKeyConfirmHandler, storeVaultBundles, unlockFromVaultKeys,
} from "@/lib/vaultCustody";

const familyId = "11111111-2222-3333-4444-555555555555";
const otherFamilyId = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee";
const userId = "99999999-8888-7777-6666-555555555555";
const path = `/families/${familyId}/members`;
const epochKp = xwingKeygenDerand(new Uint8Array(32).fill(0x42));
const fill = (byte: number) => new Uint8Array(32).fill(byte);
const fetchMock = vi.fn();

function resp(status: number, body?: unknown) {
  return { ok: status >= 200 && status < 300, status, statusText: "STATUS_TEXT",
    headers: new Headers({ "content-type": "application/json" }), json: async () => body } as unknown as Response;
}
const u64 = (n: number) => { const b = new Uint8Array(8); new DataView(b.buffer).setBigUint64(0, BigInt(n), false); return b; };

async function signedEpoch(): Promise<SignedGrantEpochWire> {
  const issuerSeed = fill(0x41);
  const now = Math.floor(Date.now() / 1000);
  const kid = "ep_key_epoch_0001";
  const sig = await ed25519Sign(issuerSeed, concatBytes(utf8Bytes("dm-grant-epoch-v1|"), utf8Bytes(kid), u64(now - 60), u64(now + 3600), epochKp.publicKey));
  return { kid, issued_at: now - 60, expires_at: now + 3600, public_key: b64uEncode(epochKp.publicKey),
    issuer_public_key: b64uEncode(await ed25519PublicKeyFromSeed(issuerSeed)), signature: b64uEncode(sig) };
}

const bundle = (family: string, keyEpoch: number, byte: number) => ({
  familyId: family, keyEpoch, dkStandard: fill(byte), dkPrivate: null, privVaultSeed: fill(byte + 1), privVaultPrivateSeed: null,
});
const demoBundle = (family: string, keyEpoch: number, byte: number) => ({
  family_id: family, key_epoch: keyEpoch, dk_standard: b64uEncode(fill(byte)), priv_vault_seed: b64uEncode(fill(byte + 1)),
});
const mismatch = (expected = 2, actual = 1) => resp(428, { detail: {
  code: "vault_key_epoch_mismatch", message: "Vault key epoch mismatch; refresh family key material and retry.",
  family_id: familyId, expected_key_epoch: expected, actual_key_epoch: actual,
} });

/** Open the request's grant as the server would and return its plaintext. */
async function grantPlaintext(init: RequestInit, epoch: SignedGrantEpochWire): Promise<Uint8Array> {
  const headers = new Headers(init.headers);
  const raw = b64uDecode(headers.get("X-Vault-Grant")!);
  const bearer = (headers.get("authorization") ?? "").replace(/^Bearer\s+/i, "");
  const kidLen = utf8Bytes(epoch.kid).length;
  const kemStart = 1 + kidLen + 8;
  const ss = xwingDecaps(raw.subarray(kemStart, kemStart + 1120), epochKp);
  const aad = concatBytes(utf8Bytes("dm-vault-grant-v1|"), utf8Bytes(epoch.kid), raw.subarray(1 + kidLen, kemStart),
    await sha256(utf8Bytes(bearer)), utf8Bytes(`|GET|${path}`));
  const base = await crypto.subtle.importKey("raw", new Uint8Array(ss).buffer, "HKDF", false, ["deriveKey"]);
  const key = await crypto.subtle.deriveKey(
    { name: "HKDF", hash: "SHA-256", salt: new Uint8Array(0), info: new Uint8Array(concatBytes(utf8Bytes("dm-grant-aead-v1|"), aad)).buffer },
    base, { name: "AES-GCM", length: 256 }, false, ["decrypt"]);
  return new Uint8Array(await crypto.subtle.decrypt(
    { name: "AES-GCM", iv: new Uint8Array(raw.subarray(kemStart + 1120, kemStart + 1132)).buffer, additionalData: new Uint8Array(aad).buffer },
    key, new Uint8Array(raw.subarray(kemStart + 1132)).buffer));
}
const carries = (plaintext: Uint8Array, byte: number) => plaintext.join(",").includes(Array.from(fill(byte)).join(","));
const sendsTo = (suffix: string) => fetchMock.mock.calls.filter(([url]) => String(url).endsWith(suffix));

let epoch: SignedGrantEpochWire;
beforeEach(async () => {
  localStorage.clear();
  resetOfflineState();
  setServerKeyConfirmHandler(() => true);
  await saveTokens({ access_token: "tok-A", refresh_token: "ref-A", token_type: "bearer" });
  epoch = await signedEpoch();
  await storeVaultBundles([bundle(familyId, 1, 0x11), bundle(otherFamilyId, 4, 0x61)], epoch);
  // These refreshes take the server's unwrapped demo keys, which only a demo session does.
  markDemoSession();
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
});
afterEach(async () => {
  vi.unstubAllGlobals();
  setServerKeyConfirmHandler(null);
  await clearVaultCustody();
  localStorage.clear();
  sessionStorage.clear();
});

const vaultKeys = (demo: unknown[]) => resp(200, { user_id: userId, has_secret_key: false, family_keys: [], demo_bundles: demo, vault_epoch: epoch });

describe("request(): 428 vault_key_epoch_mismatch", () => {
  it("refreshes that family's bundle and re-sends once with a grant built from the new one", async () => {
    fetchMock
      .mockResolvedValueOnce(mismatch())
      // The answer also names another family, at another epoch and key: it must not be taken.
      .mockResolvedValueOnce(vaultKeys([demoBundle(familyId, 2, 0x55), demoBundle(otherFamilyId, 9, 0x71)]))
      .mockResolvedValueOnce(resp(200, []));
    expect(await api.listMembers(familyId)).toEqual([]);
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(String(fetchMock.mock.calls[1][0])).toContain("/auth/vault-keys");
    const first = await grantPlaintext(fetchMock.mock.calls[0][1] as RequestInit, epoch);
    const second = await grantPlaintext(fetchMock.mock.calls[2][1] as RequestInit, epoch);
    expect([carries(first, 0x11), carries(first, 0x55)]).toEqual([true, false]);
    expect([carries(second, 0x11), carries(second, 0x55)]).toEqual([false, true]);
    expect(await heldKeyEpoch(familyId)).toBe(2);
    // Other families' cached bundles are untouched.
    expect(await heldKeyEpoch(otherFamilyId)).toBe(4);
    expect((await getUnlockedTier1ForEscrow(otherFamilyId))?.dkStandard).toEqual(fill(0x61));
    expect(hasSession()).toBe(true);
  });

  it("fails with VAULT_KEYS_CHANGED when the refresh brings no newer wrap; session, storage and bundles stay", async () => {
    localStorage.setItem("kept", "1");
    deviceId();
    const before = { local: JSON.stringify(localStorage), owner: sessionIdentity(), token: storedSession()?.access_token };
    let cleared = 0, prompted = 0;
    const onClear = () => { cleared++; };
    const onPrompt = () => { prompted++; };
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, onClear);
    window.addEventListener(VAULT_LOCKED_EVENT, onPrompt);
    fetchMock.mockResolvedValueOnce(mismatch()).mockResolvedValueOnce(vaultKeys([]));
    try {
      const error = await api.listMembers(familyId).catch((e: unknown) => e);
      expect(error).toBeInstanceOf(ApiError);
      expect(error).toMatchObject({ status: 428, message: VAULT_KEYS_CHANGED });
      expect(isSessionRejected(error)).toBe(false);
    } finally {
      window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, onClear);
      window.removeEventListener(VAULT_LOCKED_EVENT, onPrompt);
    }
    expect(sendsTo("/members")).toHaveLength(1); // nothing re-sent
    expect(sendsTo("/auth/vault-keys")).toHaveLength(1);
    expect(cleared).toBe(0);
    expect(prompted).toBe(1); // the unlock prompt: a real login's new wrap needs its password
    expect(hasSession()).toBe(true);
    expect({ local: JSON.stringify(localStorage), owner: sessionIdentity(), token: storedSession()?.access_token }).toEqual(before);
    expect(await heldKeyEpoch(familyId)).toBe(1);
    expect(await heldKeyEpoch(otherFamilyId)).toBe(4);
  });

  it.each([
    ["the keys cannot be read", () => resp(503, { detail: "down" })],
    ["this login's wrap is still pending", () => resp(200, { user_id: userId, has_secret_key: false, family_keys: [], demo_bundles: [],
      pending_family_keys: [{ family_id: familyId, key_epoch: 2, code: "awaiting_family_key" }], vault_epoch: epoch })],
    ["a real login's wrap is there but no login key is in memory", () => resp(200, { user_id: userId, has_secret_key: false, wrapped_user_keys: "AAAA",
      family_keys: [{ family_id: familyId, key_epoch: 2, wrapped_vk: "AAAA", signature: "AAAA" }], demo_bundles: [], vault_epoch: epoch })],
    ["the refresh stops short of the epoch the server named", () => vaultKeys([demoBundle(familyId, 2, 0x55)])],
  ])("fails with VAULT_KEYS_CHANGED and sends nothing again when %s", async (_name, answer) => {
    fetchMock.mockResolvedValueOnce(mismatch(3)).mockResolvedValueOnce(answer());
    await expect(api.listMembers(familyId)).rejects.toMatchObject({ status: 428, message: VAULT_KEYS_CHANGED });
    expect(sendsTo("/members")).toHaveLength(1);
    expect(hasSession()).toBe(true);
    expect(await heldKeyEpoch(otherFamilyId)).toBe(4);
  });

  it("a second mismatch after the refresh fails with VAULT_KEYS_CHANGED: exactly two sends, never a loop", async () => {
    fetchMock.mockImplementation(async (url: string) =>
      String(url).endsWith("/auth/vault-keys") ? vaultKeys([demoBundle(familyId, 2, 0x55)]) : mismatch(2, 1));
    await expect(api.listMembers(familyId)).rejects.toMatchObject({ status: 428, message: VAULT_KEYS_CHANGED });
    expect(sendsTo("/members")).toHaveLength(2);
    expect(sendsTo("/auth/vault-keys")).toHaveLength(1);
    expect(hasSession()).toBe(true);
  });

  it("refuses a lower-epoch bundle from the server: no rollback, the held one stays", async () => {
    await storeVaultBundles([bundle(familyId, 3, 0x33)], epoch);
    fetchMock.mockResolvedValueOnce(mismatch(2, 3)).mockResolvedValueOnce(vaultKeys([demoBundle(familyId, 2, 0x55)]));
    await expect(api.listMembers(familyId)).rejects.toMatchObject({ status: 428, message: VAULT_KEYS_CHANGED });
    expect(sendsTo("/members")).toHaveLength(1);
    expect(await heldKeyEpoch(familyId)).toBe(3);
    expect((await getUnlockedTier1ForEscrow(familyId))?.dkStandard).toEqual(fill(0x33));
  });

  it("a mismatch naming another family than the one addressed is refused before any refresh", async () => {
    fetchMock.mockResolvedValueOnce(resp(428, { detail: { code: "vault_key_epoch_mismatch", family_id: otherFamilyId, expected_key_epoch: 9, actual_key_epoch: 4 } }));
    await expect(api.listMembers(familyId)).rejects.toMatchObject({ status: 428 });
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});

describe("assistantChatStream(): 428 vault_key_epoch_mismatch", () => {
  const streamed = () => ({ ok: true, status: 200, headers: new Headers({ "content-type": "text/event-stream" }),
    body: new Response('data: {"type":"token","text":"Hi"}\n\ndata: {"type":"done","thread_id":"t1"}\n\n').body }) as unknown as Response;
  const asks = () => sendsTo("/assistant/chat/stream");

  it("refreshes that family's bundle and asks once more with the new key", async () => {
    fetchMock.mockResolvedValueOnce(mismatch()).mockResolvedValueOnce(vaultKeys([demoBundle(familyId, 2, 0x55)]))
      .mockResolvedValueOnce(streamed());
    const seen: string[] = [];
    await expect(assistantChatStream(familyId, { question: "q" }, (t) => seen.push(t))).resolves.toEqual({ thread_id: "t1", citations: [] });
    expect(seen).toEqual(["Hi"]);
    expect(asks()).toHaveLength(2);
    expect(await heldKeyEpoch(familyId)).toBe(2);
  });

  it("asks nothing again when the new key can't be had, and says so without ending the session", async () => {
    fetchMock.mockResolvedValueOnce(mismatch()).mockResolvedValueOnce(vaultKeys([]));
    await expect(assistantChatStream(familyId, { question: "q" }, () => {})).rejects.toMatchObject({ status: 428, message: VAULT_KEYS_CHANGED });
    expect(asks()).toHaveLength(1);
    expect(hasSession()).toBe(true);
  });

  it("never loops on a second mismatch", async () => {
    fetchMock.mockImplementation(async (url: string) =>
      String(url).endsWith("/auth/vault-keys") ? vaultKeys([demoBundle(familyId, 2, 0x55)]) : mismatch(2, 1));
    await expect(assistantChatStream(familyId, { question: "q" }, () => {})).rejects.toMatchObject({ status: 428, message: VAULT_KEYS_CHANGED });
    expect(asks()).toHaveLength(2);
  });
});

describe("unlockFromVaultKeys: one family, bound to the wrap's own epoch", () => {
  const muk = () => fill(0x77);
  const xwingSeed = fill(0x12), edSeed = fill(0x23);
  const userKp = xwingKeygenDerand(new Uint8Array(xwingSeed));

  async function wrapped(family: string, boundEpoch: number, byte: number, claimedEpoch = boundEpoch) {
    const aad = utf8Bytes(`fmk:v3:${family}:${userId}:${boundEpoch}`);
    const seed = fill(byte + 1);
    const wrappedVk = await wrapKeyToXwing(userKp.publicKey, concatBytes(fill(byte), seed), aad);
    const sig = await ed25519Sign(new Uint8Array(edSeed), concatBytes(utf8Bytes("dm-fmk-sig-v3|"), aad, utf8Bytes("|"), wrappedVk));
    return { family_id: family, key_epoch: claimedEpoch, strict_tno: false, recovery_escrow_active: true, wrapped_vk: b64uEncode(wrappedVk),
      signature: b64uEncode(sig), pub_vault: b64uEncode(xwingKeygenDerand(seed).publicKey) };
  }
  async function keys(familyKeys: unknown[]) {
    return {
      user_id: userId, has_secret_key: false, pub_user_kem: b64uEncode(userKp.publicKey),
      pub_user_sign: b64uEncode(await ed25519PublicKeyFromSeed(new Uint8Array(edSeed))),
      wrapped_user_keys: b64uEncode(await wrapUserPrivateBundle({ muk: muk(), xwingSeed: new Uint8Array(xwingSeed), ed25519Seed: new Uint8Array(edSeed), userId })),
      family_keys: familyKeys, demo_bundles: [], vault_epoch: epoch,
    } as unknown as Parameters<typeof unlockFromVaultKeys>[0];
  }

  it("adopts the named family's newer wrap and leaves every other family alone", async () => {
    const vk = await keys([await wrapped(familyId, 2, 0x55), await wrapped(otherFamilyId, 9, 0x71)]);
    expect(await unlockFromVaultKeys(vk, muk(), { onlyFamily: familyId })).toBe(1);
    expect(await heldKeyEpoch(familyId)).toBe(2);
    expect((await getUnlockedTier1ForEscrow(familyId))?.dkStandard).toEqual(fill(0x55));
    expect(await heldKeyEpoch(otherFamilyId)).toBe(4);
    expect((await getUnlockedTier1ForEscrow(otherFamilyId))?.dkStandard).toEqual(fill(0x61));
  });

  it("takes no copy as old as the keys it holds", async () => {
    const vk = await keys([await wrapped(familyId, 1, 0x55)]);
    expect(await unlockFromVaultKeys(vk, muk(), { onlyFamily: familyId })).toBe(0);
    expect((await getUnlockedTier1ForEscrow(familyId))?.dkStandard).toEqual(fill(0x11));
    expect(familyKeyState(familyId)).toBeNull();
  });

  it("refuses a wrap presented at another epoch than the one it is bound to", async () => {
    const vk = await keys([await wrapped(familyId, 2, 0x55, 3)]);
    expect(await unlockFromVaultKeys(vk, muk(), { onlyFamily: familyId })).toBe(0);
    expect(familyKeyState(familyId)).toBe("unreadable");
    expect(await heldKeyEpoch(familyId)).toBe(1);
    expect((await getUnlockedTier1ForEscrow(familyId))?.dkStandard).toEqual(fill(0x11));
  });

  it("opens every family it can and names the one it can't, whatever is wrong with that one's wrap", async () => {
    await clearVaultCustody();
    const good = await wrapped(otherFamilyId, 4, 0x61);
    const fine = await wrapped(familyId, 1, 0x11);
    const badSignature = b64uDecode(fine.signature);
    badSignature[0] ^= 0xff;
    for (const bad of [
      { ...fine, wrapped_vk: "AAAA" },
      { ...fine, wrapped_vk: "" },
      { ...fine, signature: b64uEncode(badSignature) },
      { ...fine, pub_vault: good.pub_vault },
      await wrapped(familyId, 1, 0x11, 2),
    ]) {
      expect(await unlockFromVaultKeys(await keys([bad, good]), muk())).toBe(1);
      expect([await heldKeyEpoch(familyId), await heldKeyEpoch(otherFamilyId)]).toEqual([null, 4]);
      expect([familyKeyState(familyId), familyKeyState(otherFamilyId)]).toEqual(["unreadable", null]);
    }
    // A copy that opens clears it.
    expect(await unlockFromVaultKeys(await keys([fine, good]), muk())).toBe(2);
    expect(familyKeyState(familyId)).toBeNull();
    // A bad copy of a key that is already held at that epoch changes nothing.
    expect(await unlockFromVaultKeys(await keys([{ ...fine, wrapped_vk: "AAAA" }, good]), muk())).toBe(1);
    expect(await heldKeyEpoch(familyId)).toBe(1);
    expect(familyKeyState(familyId)).toBeNull();
  });

  it("still fails the whole unlock when the login's own keys do not open", async () => {
    await clearVaultCustody();
    await expect(unlockFromVaultKeys(await keys([await wrapped(familyId, 1, 0x11)]), fill(0x78))).rejects.toThrow();
    expect(await heldKeyEpoch(familyId)).toBeNull();
    expect(familyKeyState(familyId)).toBeNull();
  });

  it("forgets an unreadable family once nothing is sealed for this login any more, and at sign-out", async () => {
    await clearVaultCustody();
    const bad = { ...await wrapped(familyId, 1, 0x11), wrapped_vk: "AAAA" };
    await unlockFromVaultKeys(await keys([bad]), muk());
    notePendingFamilyKeys({ family_keys: [], pending_family_keys: [{ family_id: familyId, key_epoch: 2, code: "awaiting_family_key" }] });
    expect(familyKeyState(familyId)).toBe("waiting");
    notePendingFamilyKeys({ family_keys: [], pending_family_keys: [] });
    expect(familyKeyState(familyId)).toBeNull();
    await unlockFromVaultKeys(await keys([bad]), muk());
    expect(familyKeyState(familyId)).toBe("unreadable");
    await clearVaultCustody();
    expect(familyKeyState(familyId)).toBeNull();
  });

  it("keeps the highest epoch it adopted across sign-out: a later sign-in refuses an older wrap", async () => {
    expect(await unlockFromVaultKeys(await keys([await wrapped(familyId, 3, 0x33)]), muk())).toBe(1);
    await clearVaultCustody();
    expect(await heldKeyEpoch(familyId)).toBeNull();
    // The server hands the next sign-in the wrap from before the family's keys were rotated.
    expect(await unlockFromVaultKeys(await keys([await wrapped(familyId, 2, 0x55), await wrapped(otherFamilyId, 4, 0x61)]), muk())).toBe(1);
    expect(await heldKeyEpoch(familyId)).toBeNull();
    expect(await heldKeyEpoch(otherFamilyId)).toBe(4);
    // The same epoch again is fine.
    expect(await unlockFromVaultKeys(await keys([await wrapped(familyId, 3, 0x33)]), muk())).toBe(1);
    expect(await heldKeyEpoch(familyId)).toBe(3);
  });

  it("checks a wrap that names this login as signer (in any letter case) against this login's own key", async () => {
    const attackerSeed = fill(0x5a);
    const fk = await wrapped(familyId, 2, 0x55);
    const aad = utf8Bytes(`fmk:v3:${familyId}:${userId}:2`);
    const sig = await ed25519Sign(attackerSeed, concatBytes(utf8Bytes("dm-fmk-sig-v3|"), aad, utf8Bytes("|"), b64uDecode(fk.wrapped_vk)));
    const forged = { ...fk, signature: b64uEncode(sig), signer_user_id: userId.toUpperCase(),
      signer_pub_user_sign: b64uEncode(await ed25519PublicKeyFromSeed(attackerSeed)) };
    expect(await unlockFromVaultKeys(await keys([forged]), muk(), { onlyFamily: familyId })).toBe(0);
    expect(familyKeyState(familyId)).toBe("unreadable");
    expect(await heldKeyEpoch(familyId)).toBe(1);
  });

  it("drops a validly wrapped bundle older than the one held, on a full unlock too", async () => {
    await storeVaultBundles([bundle(familyId, 3, 0x33)], epoch);
    const vk = await keys([await wrapped(familyId, 2, 0x55), await wrapped(otherFamilyId, 4, 0x61)]);
    expect(await unlockFromVaultKeys(vk, muk())).toBe(1);
    expect(await heldKeyEpoch(familyId)).toBe(3);
    expect((await getUnlockedTier1ForEscrow(familyId))?.dkStandard).toEqual(fill(0x33));
  });
});

describe("unlockFromVaultKeys: demo keys only in a demo session", () => {
  it("drops the demo mark at a session boundary", async () => {
    expect(isDemoSession()).toBe(true);
    window.dispatchEvent(new Event(LOCAL_PHI_CLEARED_EVENT));
    expect(isDemoSession()).toBe(false);
  });

  it("ignores demo_bundles outside a demo session this tab started", async () => {
    await clearVaultCustody(); // a session boundary drops the demo mark
    await storeVaultBundles([bundle(familyId, 1, 0x11)], epoch);
    fetchMock.mockResolvedValueOnce(mismatch()).mockResolvedValueOnce(vaultKeys([demoBundle(familyId, 2, 0x55)]));
    await expect(api.listMembers(familyId)).rejects.toMatchObject({ status: 428, message: VAULT_KEYS_CHANGED });
    expect(await heldKeyEpoch(familyId)).toBe(1);
    expect((await getUnlockedTier1ForEscrow(familyId))?.dkStandard).toEqual(fill(0x11));
  });

  it("ignores demo_bundles for a login the OPAQUE flow opened", async () => {
    markOpaqueSession(userId);
    const vk = await (await vaultKeys([demoBundle(familyId, 2, 0x55)])).json();
    expect(await unlockFromVaultKeys(vk, null, { onlyFamily: familyId })).toBe(0);
    expect(await heldKeyEpoch(familyId)).toBe(1);
  });

  it("never takes a demo bundle for a family the answer also wraps to the login", async () => {
    const vk = await (await resp(200, { user_id: userId, has_secret_key: false, demo_bundles: [demoBundle(familyId, 5, 0x55)],
      family_keys: [{ family_id: familyId, key_epoch: 2, wrapped_vk: "AAAA", signature: "AAAA" }], vault_epoch: epoch })).json();
    expect(await unlockFromVaultKeys(vk, null, { onlyFamily: familyId })).toBe(0);
    expect(await heldKeyEpoch(familyId)).toBe(1);
  });
});
